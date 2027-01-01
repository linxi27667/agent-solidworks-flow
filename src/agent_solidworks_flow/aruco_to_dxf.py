"""ArUco-calibrated photo-to-DXF 1:1 mm contour extraction utility.

Core geometry pipeline runs on pure Python 3.11+ stdlib with zero mandatory dependencies:
- Exact 1:1 mm SVG ArUco (DICT_4X4_50) A4/A3 calibration board generator (`generate_calibration_board_svg`)
- Pure-Python projective homography solver (8x8 DLT), reprojection error evaluator,
  Ramer-Douglas-Peucker polygon simplifier, Kasa least-squares circle fitter, and
  1:1 mm ASCII DXF writer (`CUT_OUTER` / `CUT_HOLES` layers, `$INSUNITS = 4`).
- Mockable contour-to-DXF pipeline (`contours_to_dxf`) usable offline in CI or headless workflows.

Optional vision extras (`opencv-contrib-python-headless`, `pillow`, `numpy`) unlock:
- Printable 300 DPI PNG + 1:1 PDF board generation (`generate_calibration_board`)
- Direct photo rectification and automatic contour/hole extraction (`extract_contour_to_dxf`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# Physical paper dimensions & 4-corner ArUco marker layout (mm, origin top-left, X right, Y down).
# Marker ID order: 0=top-left, 1=top-right, 2=bottom-right, 3=bottom-left.
PAPER_SPECS: dict[str, dict[str, float]] = {
    "a4": {"width_mm": 210.0, "height_mm": 297.0, "margin_mm": 12.0, "marker_mm": 24.0},
    "a3": {"width_mm": 297.0, "height_mm": 420.0, "margin_mm": 15.0, "marker_mm": 32.0},
}
MARKER_IDS: tuple[int, int, int, int] = (0, 1, 2, 3)

# Authentic OpenCV DICT_4X4_50 base rotation (0 deg) 2-byte payloads for marker IDs 0..3.
# Each 16-bit integer encodes row-major 4x4 inner cells (1=white, 0=black), framed by a 1-cell black border.
ARUCO_4X4_50_BYTES: dict[int, tuple[int, int]] = {
    0: (181, 50),
    1: (15, 154),
    2: (51, 45),
    3: (153, 70),
}


def marker_centers_mm(paper: str = "a4") -> dict[int, tuple[float, float]]:
    """Return physical center coordinates (mm, origin top-left) for the 4 corner ArUco markers."""
    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    spec = PAPER_SPECS[key]
    w, h, m, s = spec["width_mm"], spec["height_mm"], spec["margin_mm"], spec["marker_mm"]
    half = s / 2.0
    return {
        0: (m + half, m + half),
        1: (w - m - half, m + half),
        2: (w - m - half, h - m - half),
        3: (m + half, h - m - half),
    }


def working_box_mm(paper: str = "a4") -> tuple[float, float, float, float]:
    """Return safe inner part placement box `(x0, y0, x1, y1)` in mm, excluding corner markers."""
    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    spec = PAPER_SPECS[key]
    w, h, m, s = spec["width_mm"], spec["height_mm"], spec["margin_mm"], spec["marker_mm"]
    pad = m + s + 4.0
    return (pad, pad, w - pad, h - pad)


def aruco_marker_grid(marker_id: int) -> list[list[int]]:
    """Return 6x6 binary grid (0=black, 1=white) for OpenCV DICT_4X4_50 marker IDs 0..3."""
    if marker_id not in ARUCO_4X4_50_BYTES:
        raise ValueError(f"Unsupported built-in marker_id {marker_id}; expected one of {sorted(ARUCO_4X4_50_BYTES)}.")
    b0, b1 = ARUCO_4X4_50_BYTES[marker_id]
    bits = [(b0 >> (7 - i)) & 1 for i in range(8)] + [(b1 >> (7 - i)) & 1 for i in range(8)]
    grid: list[list[int]] = [[0] * 6 for _ in range(6)]
    for r in range(4):
        for c in range(4):
            grid[r + 1][c + 1] = bits[r * 4 + c]
    return grid


def generate_calibration_board_svg(
    out_svg: str | Path,
    *,
    paper: str = "a4",
) -> dict[str, Any]:
    """Generate a 1:1 exact-millimeter printable SVG ArUco (DICT_4X4_50) calibration board (pure stdlib)."""
    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    spec = PAPER_SPECS[key]
    w, h, m, s = spec["width_mm"], spec["height_mm"], spec["margin_mm"], spec["marker_mm"]
    wx0, wy0, wx1, wy1 = working_box_mm(key)
    centers = marker_centers_mm(key)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:g}mm" height="{h:g}mm" viewBox="0 0 {w:g} {h:g}">',
        f'  <rect x="0" y="0" width="{w:g}" height="{h:g}" fill="#ffffff"/>',
        f'  <rect x="{wx0:.2f}" y="{wy0:.2f}" width="{wx1 - wx0:.2f}" height="{wy1 - wy0:.2f}" '
        f'fill="none" stroke="#cbd5e1" stroke-width="0.4" stroke-dasharray="3,2"/>',
        f'  <text x="{w / 2:.2f}" y="{m + 6.0:.2f}" text-anchor="middle" '
        f'font-family="Arial, Helvetica, sans-serif" font-size="4.4" font-weight="600" fill="#0f172a">'
        f'agent-solidworks-flow ArUco Calibration Board ({key.upper()} - Print at 100% Scale)</text>',
    ]

    cell = s / 6.0
    for mid, (cx, cy) in centers.items():
        x0 = cx - s / 2.0
        y0 = cy - s / 2.0
        grid = aruco_marker_grid(mid)
        parts.append(f'  <g id="aruco-id-{mid}">')
        parts.append(f'    <rect x="{x0:.3f}" y="{y0:.3f}" width="{s:.3f}" height="{s:.3f}" fill="#000000"/>')
        for r in range(6):
            for c in range(6):
                if grid[r][c] == 1:
                    parts.append(
                        f'    <rect x="{x0 + c * cell:.3f}" y="{y0 + r * cell:.3f}" '
                        f'width="{cell:.3f}" height="{cell:.3f}" fill="#ffffff"/>'
                    )
        parts.append(
            f'    <text x="{cx:.2f}" y="{y0 + s + 3.2:.2f}" text-anchor="middle" '
            f'font-family="monospace" font-size="2.6" fill="#475569">ID {mid}</text>'
        )
        parts.append("  </g>")

    # 100.0 mm physical print verification scale bar
    scale_len = 100.0
    sx0 = (w - scale_len) / 2.0
    sy = h - m - 8.0
    parts.append(f'  <line x1="{sx0:.2f}" y1="{sy:.2f}" x2="{sx0 + scale_len:.2f}" y2="{sy:.2f}" stroke="#000000" stroke-width="0.45"/>')
    for tick in range(0, 101, 10):
        tx = sx0 + tick
        th = 4.0 if tick % 50 == 0 else 2.5
        parts.append(f'  <line x1="{tx:.2f}" y1="{sy - th:.2f}" x2="{tx:.2f}" y2="{sy + th:.2f}" stroke="#000000" stroke-width="0.35"/>')
    parts.append(
        f'  <text x="{w / 2:.2f}" y="{sy - 5.8:.2f}" text-anchor="middle" '
        f'font-family="Arial, Helvetica, sans-serif" font-size="3.0" fill="#1e293b">'
        f'Verification Ruler: 100.0 mm (Verify with steel ruler before capture; place part inside dashed box)</text>'
    )
    parts.append("</svg>\n")

    target = Path(out_svg).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(parts), encoding="utf-8")
    return {
        "paper": key.upper(),
        "width_mm": w,
        "height_mm": h,
        "working_box_mm": [wx0, wy0, wx1, wy1],
        "marker_centers_mm": {str(k): [round(v[0], 3), round(v[1], 3)] for k, v in centers.items()},
        "svg_path": str(target),
    }


def _vision_deps_status() -> dict[str, bool]:
    status = {}
    for mod in ("cv2", "PIL", "numpy"):
        try:
            __import__(mod)
            status[mod] = True
        except ImportError:
            status[mod] = False
    return status


def generate_calibration_board(
    out_dir: str | Path,
    *,
    paper: str = "a4",
    dpi: int = 300,
    require_raster: bool = False,
) -> dict[str, Any]:
    """Generate 1:1 mm ArUco calibration board (always SVG; adds PNG + 1:1 PDF when cv2 & Pillow are installed)."""
    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    dest = Path(out_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    svg_path = dest / f"agent-sw-aruco-board-{key.upper()}.svg"
    result = generate_calibration_board_svg(svg_path, paper=key)
    result["dpi"] = dpi
    result["png_path"] = None
    result["pdf_path"] = None
    result["raster_skipped_reason"] = None

    try:
        import cv2
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        msg = (
            "Optional vision dependencies ('opencv-contrib-python-headless', 'pillow') not installed; "
            "generated exact 1:1 mm SVG board only. Install extras to also export PNG/PDF."
        )
        if require_raster:
            raise RuntimeError(msg) from exc
        result["raster_skipped_reason"] = msg
        return result

    spec = PAPER_SPECS[key]
    px_per_mm = dpi / 25.4
    w_px = round(spec["width_mm"] * px_per_mm)
    h_px = round(spec["height_mm"] * px_per_mm)
    marker_px = round(spec["marker_mm"] * px_per_mm)

    canvas = Image.new("RGB", (w_px, h_px), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)

    centers = marker_centers_mm(key)
    for mid, (cx_mm, cy_mm) in centers.items():
        m_img = cv2.aruco.generateImageMarker(aruco_dict, mid, marker_px)
        pil_m = Image.fromarray(m_img).convert("RGB")
        x0 = round(cx_mm * px_per_mm - marker_px / 2.0)
        y0 = round(cy_mm * px_per_mm - marker_px / 2.0)
        canvas.paste(pil_m, (x0, y0))

    wx0, wy0, wx1, wy1 = working_box_mm(key)
    draw.rectangle(
        [round(wx0 * px_per_mm), round(wy0 * px_per_mm), round(wx1 * px_per_mm), round(wy1 * px_per_mm)],
        outline=(200, 205, 212),
        width=max(2, round(0.4 * px_per_mm)),
    )

    font_default = ImageFont.load_default()
    draw.text(
        (round(w_px / 2), round((spec["margin_mm"] + 2.0) * px_per_mm)),
        f"agent-solidworks-flow ArUco Board ({key.upper()} - Print 100% Scale)",
        fill=(20, 24, 32),
        font=font_default,
        anchor="mt",
    )

    scale_len_mm = 100.0
    sx0_mm = (spec["width_mm"] - scale_len_mm) / 2.0
    sy_mm = spec["height_mm"] - spec["margin_mm"] - 8.0
    sx0, sx1, sy = round(sx0_mm * px_per_mm), round((sx0_mm + scale_len_mm) * px_per_mm), round(sy_mm * px_per_mm)
    draw.line([(sx0, sy), (sx1, sy)], fill=(0, 0, 0), width=max(2, round(0.5 * px_per_mm)))
    for tick in range(0, 101, 10):
        tx = round((sx0_mm + tick) * px_per_mm)
        tick_h = round((4.0 if tick % 50 == 0 else 2.5) * px_per_mm)
        draw.line([(tx, sy - tick_h), (tx, sy + tick_h)], fill=(0, 0, 0), width=max(2, round(0.4 * px_per_mm)))

    png_path = dest / f"agent-sw-aruco-board-{key.upper()}.png"
    pdf_path = dest / f"agent-sw-aruco-board-{key.upper()}.pdf"
    canvas.save(png_path, dpi=(dpi, dpi))
    canvas.save(pdf_path, "PDF", resolution=float(dpi))
    result["png_path"] = str(png_path)
    result["pdf_path"] = str(pdf_path)
    return result


# ---------------------------------------------------------------------------
# Pure-stdlib 2D projective geometry, contour simplification & DXF writer
# ---------------------------------------------------------------------------


def _solve_linear_system(a_mat: list[list[float]], b_vec: list[float]) -> list[float]:
    """Solve Ax = b via Gaussian elimination with partial pivoting (pure stdlib)."""
    n = len(b_vec)
    aug = [list(a_mat[i]) + [b_vec[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            raise ValueError("Singular linear system; check point configuration.")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        piv_val = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= piv_val
        for r in range(n):
            if r != col and abs(aug[r][col]) > 1e-15:
                factor = aug[r][col]
                for j in range(col, n + 1):
                    aug[r][j] -= factor * aug[col][j]
    return [aug[i][n] for i in range(n)]


def solve_homography_dlt(
    src_pts: Sequence[tuple[float, float]],
    dst_pts: Sequence[tuple[float, float]],
) -> list[list[float]]:
    """Compute exact 3x3 projective homography H mapping 4 source points -> 4 destination points."""
    if len(src_pts) != 4 or len(dst_pts) != 4:
        raise ValueError("solve_homography_dlt requires exactly 4 source and 4 destination 2D points.")
    a_rows: list[list[float]] = []
    b_vals: list[float] = []
    for (x, y), (u, v) in zip(src_pts, dst_pts, strict=True):
        a_rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        b_vals.append(u)
        a_rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        b_vals.append(v)
    h = _solve_linear_system(a_rows, b_vals)
    return [
        [h[0], h[1], h[2]],
        [h[3], h[4], h[5]],
        [h[6], h[7], 1.0],
    ]


def apply_homography(
    h_mat: Sequence[Sequence[float]],
    pts: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Project 2D points through a 3x3 homography matrix."""
    out: list[tuple[float, float]] = []
    for x, y in pts:
        denom = h_mat[2][0] * x + h_mat[2][1] * y + h_mat[2][2]
        if abs(denom) < 1e-12:
            raise ValueError("Degenerate homography projection (w == 0).")
        u = (h_mat[0][0] * x + h_mat[0][1] * y + h_mat[0][2]) / denom
        v = (h_mat[1][0] * x + h_mat[1][1] * y + h_mat[1][2]) / denom
        out.append((u, v))
    return out


def compute_reprojection_error_mm(
    h_mat: Sequence[Sequence[float]],
    src_pts: Sequence[tuple[float, float]],
    dst_mm: Sequence[tuple[float, float]],
) -> float:
    """Return maximum Euclidean reprojection error (mm) across calibration correspondences."""
    projected = apply_homography(h_mat, src_pts)
    return max(
        (math.hypot(px - dx, py - dy) for (px, py), (dx, dy) in zip(projected, dst_mm, strict=True)),
        default=0.0,
    )


def _point_to_segment_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    seg_sq = dx * dx + dy * dy
    if seg_sq < 1e-15:
        return math.hypot(pt[0] - ax, pt[1] - ay)
    t = max(0.0, min(1.0, ((pt[0] - ax) * dx + (pt[1] - ay) * dy) / seg_sq))
    return math.hypot(pt[0] - (ax + t * dx), pt[1] - (ay + t * dy))


def _rdp_open(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    max_d = -1.0
    split_idx = 0
    for i in range(1, len(pts) - 1):
        d = _point_to_segment_dist(pts[i], pts[0], pts[-1])
        if d > max_d:
            max_d = d
            split_idx = i
    if max_d > eps:
        left = _rdp_open(pts[: split_idx + 1], eps)
        right = _rdp_open(pts[split_idx:], eps)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def simplify_polygon_rdp(
    points: Sequence[tuple[float, float]],
    epsilon_mm: float = 0.25,
) -> list[tuple[float, float]]:
    """Simplify a closed 2D polygon using Ramer-Douglas-Peucker tolerance `epsilon_mm`."""
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) > 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9:
        pts = pts[:-1]
    if len(pts) <= 3 or epsilon_mm <= 0.0:
        return pts
    # Split at farthest vertex from index 0 to keep closed-loop simplification symmetric.
    far_idx = max(range(1, len(pts)), key=lambda i: math.hypot(pts[i][0] - pts[0][0], pts[i][1] - pts[0][1]))
    first_half = _rdp_open(pts[: far_idx + 1], epsilon_mm)
    second_half = _rdp_open(pts[far_idx:] + [pts[0]], epsilon_mm)
    merged = first_half[:-1] + second_half[:-1]
    return merged if len(merged) >= 3 else pts


def polygon_area_and_perimeter(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """Return `(area_mm2, perimeter_mm)` for a closed 2D polygon."""
    pts = [(float(p[0]), float(p[1])) for p in points]
    n = len(pts)
    if n < 3:
        return 0.0, 0.0
    area2 = 0.0
    perim = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area2 += x1 * y2 - x2 * y1
        perim += math.hypot(x2 - x1, y2 - y1)
    return abs(area2) * 0.5, perim


def fit_circle_least_squares(
    points_mm: Sequence[tuple[float, float]],
) -> tuple[tuple[float, float], float, float] | None:
    """Fit a circle via Kasa least squares (pure stdlib), returning `((cx, cy), radius, max_radial_err_mm)`."""
    pts = [(float(p[0]), float(p[1])) for p in points_mm]
    if len(pts) < 6:
        return None
    # Normal equations for A * [cx, cy, c0]^T = b where row_i = [2*x_i, 2*y_i, 1], b_i = x_i^2 + y_i^2
    s_aa = [[0.0, 0.0, 0.0] for _ in range(3)]
    s_ab = [0.0, 0.0, 0.0]
    for x, y in pts:
        row = (2.0 * x, 2.0 * y, 1.0)
        b = x * x + y * y
        for i in range(3):
            s_ab[i] += row[i] * b
            for j in range(3):
                s_aa[i][j] += row[i] * row[j]
    try:
        cx, cy, c0 = _solve_linear_system(s_aa, s_ab)
    except ValueError:
        return None
    r_sq = c0 + cx * cx + cy * cy
    if r_sq <= 1e-6:
        return None
    r = math.sqrt(r_sq)
    max_err = max(abs(math.hypot(x - cx, y - cy) - r) for x, y in pts)
    return ((cx, cy), r, max_err)


def write_contour_dxf(
    out_dxf: str | Path,
    outer_poly_mm: Sequence[tuple[float, float]],
    holes: Sequence[dict[str, Any]] = (),
) -> Path:
    """Write a 1:1 mm ASCII DXF (`$INSUNITS=4`, layers `CUT_OUTER` / `CUT_HOLES`) using pure stdlib."""
    if len(outer_poly_mm) < 3:
        raise ValueError("outer_poly_mm must contain at least 3 vertices.")

    lines: list[str] = [
        "0", "SECTION",
        "2", "HEADER",
        "9", "$ACADVER",
        "1", "AC1024",
        "9", "$INSUNITS",
        "70", "4",
        "0", "ENDSEC",
        "0", "SECTION",
        "2", "ENTITIES",
        "0", "LWPOLYLINE",
        "8", "CUT_OUTER",
        "90", str(len(outer_poly_mm)),
        "70", "1",
    ]
    for x, y in outer_poly_mm:
        lines.extend(["10", f"{float(x):.4f}", "20", f"{float(y):.4f}"])

    for h_item in holes:
        if h_item.get("kind") == "circle":
            cx, cy = h_item["center_mm"]
            r = float(h_item["diameter_mm"]) / 2.0
            lines.extend(
                [
                    "0", "CIRCLE",
                    "8", "CUT_HOLES",
                    "10", f"{float(cx):.4f}",
                    "20", f"{float(cy):.4f}",
                    "40", f"{r:.4f}",
                ]
            )
        else:
            pts = h_item.get("points_mm") or []
            if len(pts) >= 3:
                lines.extend(
                    [
                        "0", "LWPOLYLINE",
                        "8", "CUT_HOLES",
                        "90", str(len(pts)),
                        "70", "1",
                    ]
                )
                for px, py in pts:
                    lines.extend(["10", f"{float(px):.4f}", "20", f"{float(py):.4f}"])

    lines.extend(["0", "ENDSEC", "0", "EOF"])
    target = Path(out_dxf).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def contours_to_dxf(
    outer_contour: Sequence[Sequence[float]],
    hole_contours: Sequence[Sequence[Sequence[float]]] = (),
    out_dxf: str | Path = "part.dxf",
    *,
    marker_px_by_id: dict[int, Sequence[float]] | None = None,
    paper: str = "a4",
    simplify_mm: float = 0.25,
    circularity_threshold: float = 0.80,
    min_hole_area_mm2: float = 2.0,
) -> dict[str, Any]:
    """Pure-stdlib geometry pipeline: optional ArUco homography -> CAD coords -> circle fit -> 1:1 mm DXF.

    When `marker_px_by_id` is supplied (mapping marker IDs `{0, 1, 2, 3}` to pixel `(x, y)` centers),
    `outer_contour` and `hole_contours` are interpreted as raw image pixel coordinates, rectified via
    projective homography into paper millimeters, flipped into right-handed CAD coordinates (Y up),
    and translated so the outer bounding box bottom-left sits at `(0, 0)`.

    When `marker_px_by_id` is `None`, contours are treated as already-calibrated millimeter coordinates.
    """
    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    spec = PAPER_SPECS[key]

    reproj_err_mm = 0.0
    h_mat: list[list[float]] | None = None
    if marker_px_by_id is not None:
        normalized_markers = {int(k): (float(v[0]), float(v[1])) for k, v in marker_px_by_id.items()}
        missing = [mid for mid in MARKER_IDS if mid not in normalized_markers]
        if missing:
            raise ValueError(f"Missing ArUco calibration markers: {missing}; all 4 corner IDs (0..3) are required.")
        centers = marker_centers_mm(key)
        src_pts = [normalized_markers[mid] for mid in MARKER_IDS]
        dst_mm = [centers[mid] for mid in MARKER_IDS]
        h_mat = solve_homography_dlt(src_pts, dst_mm)
        reproj_err_mm = compute_reprojection_error_mm(h_mat, src_pts, dst_mm)

    def _to_cad_mm(raw_pts: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
        pts = [(float(p[0]), float(p[1])) for p in raw_pts]
        if h_mat is None:
            return pts
        warped_mm = apply_homography(h_mat, pts)
        # Convert image Y-down paper coordinates to right-handed CAD Y-up coordinates
        return [(x, spec["height_mm"] - y) for x, y in warped_mm]

    outer_mm = _to_cad_mm(outer_contour)
    if len(outer_mm) < 3:
        raise ValueError("Outer contour must contain at least 3 points.")

    xs = [p[0] for p in outer_mm]
    ys = [p[1] for p in outer_mm]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    shifted_outer = [(x - min_x, y - min_y) for x, y in outer_mm]
    outer_poly = simplify_polygon_rdp(shifted_outer, epsilon_mm=simplify_mm)

    holes_out: list[dict[str, Any]] = []
    for raw_hole in hole_contours:
        h_mm = [(x - min_x, y - min_y) for x, y in _to_cad_mm(raw_hole)]
        area_mm2, perim_mm = polygon_area_and_perimeter(h_mm)
        if area_mm2 < min_hole_area_mm2:
            continue
        circularity = (4.0 * math.pi * area_mm2 / (perim_mm * perim_mm)) if perim_mm > 1e-6 else 0.0
        fitted = fit_circle_least_squares(h_mm) if circularity >= circularity_threshold else None
        if fitted is not None and fitted[2] <= max(0.6, simplify_mm * 2.5):
            (cx, cy), r, r_err = fitted
            holes_out.append(
                {
                    "kind": "circle",
                    "center_mm": [round(cx, 3), round(cy, 3)],
                    "diameter_mm": round(2.0 * r, 3),
                    "fit_error_mm": round(r_err, 3),
                }
            )
        else:
            h_poly = simplify_polygon_rdp(h_mm, epsilon_mm=simplify_mm)
            holes_out.append(
                {
                    "kind": "polyline",
                    "points_mm": [[round(p[0], 3), round(p[1], 3)] for p in h_poly],
                    "area_mm2": round(area_mm2, 2),
                }
            )

    dxf_target = write_contour_dxf(out_dxf, outer_poly, holes_out)
    return {
        "paper": key.upper(),
        "dxf_path": str(dxf_target),
        "outer_bbox_mm": [round(max_x - min_x, 2), round(max_y - min_y, 2)],
        "outer_vertices": len(outer_poly),
        "holes": holes_out,
        "reprojection_error_mm": round(reproj_err_mm, 4),
        "pipeline_mode": "homography_stdlib" if h_mat is not None else "direct_mm_stdlib",
    }


def extract_contour_to_dxf(
    image_path: str | Path,
    out_dxf: str | Path,
    *,
    paper: str = "a4",
    px_per_mm: float = 10.0,
    simplify_mm: float = 0.25,
    min_area_mm2: float = 25.0,
    threshold: int | None = None,
    invert: bool = False,
    preview_path: str | Path | None = None,
    contour_provider: Callable[[Path, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract 1:1 mm DXF contour & holes from an ArUco-calibrated photo.

    Pass `contour_provider` for deterministic offline/mockable execution without OpenCV/PIL;
    otherwise uses optional `cv2` + `PIL` + `numpy` and raises a clear install error if absent.
    """
    img_path = Path(image_path).resolve()
    if not img_path.is_file():
        raise FileNotFoundError(f"Input image not found: {img_path}")

    if contour_provider is not None:
        supplied = contour_provider(img_path, paper)
        res = contours_to_dxf(
            supplied["outer_contour"],
            supplied.get("hole_contours", ()),
            out_dxf,
            marker_px_by_id=supplied.get("marker_px_by_id"),
            paper=paper,
            simplify_mm=simplify_mm,
        )
        res["image"] = str(img_path)
        res["preview_path"] = None
        return res

    try:
        import cv2
        import numpy as np
        from PIL import Image, ImageOps
    except ImportError as exc:
        deps = _vision_deps_status()
        missing = [k for k, ok in deps.items() if not ok]
        raise RuntimeError(
            f"Optional vision dependencies missing ({', '.join(missing)}) for photo extraction. "
            "Install `opencv-contrib-python-headless`, `pillow`, and `numpy`, or use `contours_to_dxf()` / "
            "`aruco-dxf from-json` for pure-stdlib contour processing."
        ) from exc

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass

    key = paper.lower().strip()
    if key not in PAPER_SPECS:
        raise ValueError(f"Unsupported paper size '{paper}'; expected one of {sorted(PAPER_SPECS)}.")
    spec = PAPER_SPECS[key]

    pil_im = ImageOps.exif_transpose(Image.open(img_path)).convert("RGB")
    rgb = np.array(pil_im)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    detector = cv2.aruco.ArucoDetector(aruco_dict, cv2.aruco.DetectorParameters())
    corners, ids, _ = detector.detectMarkers(gray)
    detected: dict[int, tuple[float, float]] = {}
    if ids is not None:
        for c, mid_val in zip(corners, np.asarray(ids).reshape(-1), strict=True):
            mid = int(mid_val)
            if mid in MARKER_IDS:
                pts = np.asarray(c).reshape(-1, 2)
                detected[mid] = (float(np.mean(pts[:, 0])), float(np.mean(pts[:, 1])))

    missing_ids = [mid for mid in MARKER_IDS if mid not in detected]
    if missing_ids:
        raise ValueError(f"Could not detect all 4 corner ArUco markers (missing IDs: {missing_ids}).")

    centers = marker_centers_mm(key)
    src_pts = np.array([detected[mid] for mid in MARKER_IDS], dtype=np.float64)
    dst_pts = np.array(
        [[centers[mid][0] * px_per_mm, centers[mid][1] * px_per_mm] for mid in MARKER_IDS],
        dtype=np.float64,
    )
    h_mat, _ = cv2.findHomography(src_pts, dst_pts, method=0)
    if h_mat is None:
        raise ValueError("Homography matrix estimation failed; check marker layout.")

    proj = cv2.perspectiveTransform(src_pts.reshape(-1, 1, 2), h_mat).reshape(-1, 2)
    reproj_err_mm = float(np.max(np.linalg.norm(proj - dst_pts, axis=1)) / px_per_mm)

    warp_w = round(spec["width_mm"] * px_per_mm)
    warp_h = round(spec["height_mm"] * px_per_mm)
    rectified = cv2.warpPerspective(bgr, h_mat, (warp_w, warp_h))

    wx0_mm, wy0_mm, wx1_mm, wy1_mm = working_box_mm(key)
    x0, y0 = round(wx0_mm * px_per_mm), round(wy0_mm * px_per_mm)
    x1, y1 = round(wx1_mm * px_per_mm), round(wy1_mm * px_per_mm)
    roi = rectified[y0:y1, x0:x1]
    roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(roi_gray, (5, 5), 0)

    flag = cv2.THRESH_BINARY if invert else cv2.THRESH_BINARY_INV
    if threshold is not None:
        _, mask = cv2.threshold(blurred, int(threshold), 255, flag)
    else:
        _, mask = cv2.threshold(blurred, 0, 255, flag | cv2.THRESH_OTSU)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)

    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours or hierarchy is None:
        raise ValueError("No part contour detected inside the calibration working box.")

    min_area_px = min_area_mm2 * (px_per_mm**2)
    hier = hierarchy[0]
    outer_candidates = [
        (cv2.contourArea(contours[i]), i)
        for i in range(len(contours))
        if hier[i][3] == -1 and cv2.contourArea(contours[i]) >= min_area_px
    ]
    if not outer_candidates:
        raise ValueError(f"No outer part contour with area >= {min_area_mm2} mm^2 found.")
    outer_candidates.sort(key=lambda item: item[0], reverse=True)
    outer_idx = outer_candidates[0][1]

    def _roi_px_to_mm(cnt: Any) -> list[tuple[float, float]]:
        pts = cnt.reshape(-1, 2).astype(np.float64)
        return [(float(p[0] / px_per_mm), float((roi.shape[0] - p[1]) / px_per_mm)) for p in pts]

    outer_mm = _roi_px_to_mm(contours[outer_idx])
    hole_contours_mm: list[list[tuple[float, float]]] = []
    child = int(hier[outer_idx][2])
    while child != -1:
        if cv2.contourArea(contours[child]) >= max(9.0, 2.0 * (px_per_mm**2)):
            hole_contours_mm.append(_roi_px_to_mm(contours[child]))
        child = int(hier[child][0])

    res = contours_to_dxf(
        outer_mm,
        hole_contours_mm,
        out_dxf,
        marker_px_by_id=None,
        paper=key,
        simplify_mm=simplify_mm,
    )
    res["image"] = str(img_path)
    res["reprojection_error_mm"] = round(reproj_err_mm, 4)
    res["pipeline_mode"] = "opencv_rectified"

    preview_str: str | None = None
    if preview_path is not None:
        vis = roi.copy()
        approx_outer = cv2.approxPolyDP(contours[outer_idx], simplify_mm * px_per_mm, True)
        cv2.drawContours(vis, [approx_outer], -1, (0, 210, 0), 3)
        child = int(hier[outer_idx][2])
        while child != -1:
            if cv2.contourArea(contours[child]) >= max(9.0, 2.0 * (px_per_mm**2)):
                cv2.drawContours(vis, [contours[child]], -1, (255, 200, 0), 3)
            child = int(hier[child][0])
        bbox_w, bbox_h = res["outer_bbox_mm"]
        cv2.putText(
            vis,
            f"BBox: {bbox_w:.2f} x {bbox_h:.2f} mm | Holes: {len(res['holes'])} | ReprojErr: {reproj_err_mm:.3f}mm",
            (20, 42),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (20, 40, 220),
            2,
            cv2.LINE_AA,
        )
        p_target = Path(preview_path).resolve()
        p_target.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)).save(p_target)
        preview_str = str(p_target)

    res["preview_path"] = preview_str
    return res
