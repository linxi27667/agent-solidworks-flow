"""Zero-CDN self-contained HTML+SVG mechanical engineering showcase report generator.

Produces a crisp Swiss-engineering industrial metrology & CAD verification report in a single
offline HTML5 document with inline multi-view SVG geometry preview, mass/bbox/DFM scorecard,
EDA-to-enclosure clearance summary, sheet-metal & laser quote tables, mate alignment audit,
and BOM consistency table. Zero external scripts, fonts, CDNs, or purple gradients.
"""

from __future__ import annotations

import html
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .neutral_audit import audit_bom_consistency
from .protocol import ModelSnapshot


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=True)


def _fmt_num(val: Any, digits: int = 3, suffix: str = "") -> str:
    if val is None or isinstance(val, bool):
        return "-"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return _esc(val)
    if not math.isfinite(num):
        return "-"
    txt = f"{num:,.{digits}f}" if digits > 0 else f"{num:,.0f}"
    return f"{txt}{suffix}"


def _status_badge(label: str, state: str = "neutral") -> str:
    cls = {
        "pass": "badge badge-pass",
        "warn": "badge badge-warn",
        "fail": "badge badge-fail",
    }.get(state, "badge badge-neutral")
    return f'<span class="{cls}">{_esc(label)}</span>'


def _normalize_snapshot(snapshot: ModelSnapshot | dict[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    if isinstance(snapshot, ModelSnapshot):
        return snapshot.to_dict()
    if isinstance(snapshot, dict):
        return snapshot.get("snapshot", snapshot) if "snapshot" in snapshot and "mass_props" not in snapshot else snapshot
    raise ValueError(f"Unsupported snapshot type: {type(snapshot).__name__}.")


def _extract_geometry_context(
    snapshot: dict[str, Any] | None,
    eda_result: dict[str, Any] | None,
    laser_quote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized 3D bounds, holes, cylinders, flanges, and EDA outlines for SVG."""
    dx, dy, dz = 100.0, 80.0, 10.0
    holes: list[tuple[float, float, float]] = []
    cylinders: list[tuple[float, float]] = []
    has_flange = False
    flange_height = 0.0
    plate_t = 10.0

    if snapshot is None and eda_result is None and laser_quote:
        pbox = laser_quote.get("part_bbox_mm") or []
        if len(pbox) >= 2 and float(pbox[0]) > 0 and float(pbox[1]) > 0:
            dx = max(float(pbox[0]), 1.0)
            dy = max(float(pbox[1]), 1.0)
        dz = max(float(laser_quote.get("thickness_mm", dz)), 0.5)
        plate_t = dz

    if snapshot:
        mp = snapshot.get("mass_props") or {}
        bbox = mp.get("bbox") or {}
        size = bbox.get("size_mm") or []
        if len(size) >= 3:
            dx = max(float(size[0]), 1.0)
            dy = max(float(size[1]), 1.0)
            dz = max(float(size[2]), 0.5)
        plate_t = dz
        dims = snapshot.get("dimensions") or {}
        for feat in snapshot.get("features", []):
            ftype = str(feat.get("feature_type", ""))
            fname = str(feat.get("name", ""))
            params = feat.get("params") or {}
            if ftype == "HolePattern":
                dia = float((dims.get(f"diameter@{fname}") or {}).get("value_mm") or params.get("diameter_mm") or 4.0)
                for pt in params.get("positions_mm", []):
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        holes.append((float(pt[0]), float(pt[1]), dia))
            elif ftype == "BossExtrudeCylinder":
                od = float((dims.get(f"outer_diameter@{fname}") or {}).get("value_mm") or 50.0)
                id_mm = float((dims.get(f"inner_diameter@{fname}") or {}).get("value_mm") or 0.0)
                cylinders.append((od, id_mm))
            elif ftype == "SheetMetalFlange":
                has_flange = True
                flange_height = float((dims.get(f"flange_length@{fname}") or {}).get("value_mm") or 20.0)
                plate_t = float((dims.get(f"thickness@{fname}") or {}).get("value_mm") or plate_t)

    pcb_box: tuple[float, float] | None = None
    inner_box: tuple[float, float] | None = None
    standoff_h = 0.0
    pcb_t = 0.0
    max_top = 0.0
    if eda_result:
        enc = eda_result.get("enclosure") or (eda_result.get("clearance_audit") or {}).get("enclosure") or {}
        board = eda_result.get("board") or {}
        if enc:
            dx = max(float(enc.get("outer_length_mm", dx)), 1.0)
            dy = max(float(enc.get("outer_width_mm", dy)), 1.0)
            dz = max(float(enc.get("total_tray_height_mm", dz)), 1.0)
            il = float(enc.get("inner_length_mm", dx - 4.0))
            iw = float(enc.get("inner_width_mm", dy - 4.0))
            inner_box = (il, iw)
            plate_t = float(enc.get("base_thickness_mm", 2.0))
            standoff_h = float(enc.get("standoff_height_mm", 4.0))
            if not holes:
                for h in enc.get("holes", []):
                    holes.append(
                        (
                            float(h.get("centered_x_mm", 0.0)),
                            float(h.get("centered_y_mm", 0.0)),
                            float(h.get("diameter_mm", 3.2)),
                        )
                    )
        if board:
            bw = float(board.get("width_mm", 0.0))
            bh = float(board.get("height_mm", 0.0))
            if bw > 0.0 and bh > 0.0:
                pcb_box = (bw, bh)
            pcb_t = float(board.get("pcb_thickness_mm", 1.6))
            max_top = float(board.get("max_top_height_mm", 0.0))

    return {
        "dx": dx,
        "dy": dy,
        "dz": dz,
        "plate_t": plate_t,
        "holes": holes,
        "cylinders": cylinders,
        "has_flange": has_flange,
        "flange_height": flange_height,
        "pcb_box": pcb_box,
        "inner_box": inner_box,
        "standoff_h": standoff_h,
        "pcb_t": pcb_t,
        "max_top": max_top,
    }


def _render_multiview_svg(ctx: dict[str, Any]) -> str:
    dx, dy, dz = ctx["dx"], ctx["dy"], ctx["dz"]
    holes = ctx["holes"]
    cylinders = ctx["cylinders"]
    pcb_box = ctx["pcb_box"]
    inner_box = ctx["inner_box"]

    svg_parts: list[str] = [
        '<svg viewBox="0 0 960 330" class="cad-svg" role="img" aria-label="Multi-view CAD geometry preview">',
        "<defs>",
        '<pattern id="cadGrid" width="20" height="20" patternUnits="userSpaceOnUse">',
        '<path d="M 20 0 L 0 0 0 20" fill="none" stroke="#e5e7eb" stroke-width="0.7"/>',
        "</pattern>",
        "</defs>",
        '<rect x="0" y="0" width="960" height="330" fill="#fafafa" stroke="#d1d5db" stroke-width="1"/>',
        '<rect x="10" y="10" width="940" height="310" fill="url(#cadGrid)"/>',
    ]

    # Panel frames: Top (XY), Front (XZ), Isometric 2.5D
    panels = [
        (20, 20, 290, 290, "VIEW A · TOP (XY)"),
        (335, 20, 290, 290, "VIEW B · FRONT ELEVATION (XZ)"),
        (650, 20, 290, 290, "VIEW C · ISOMETRIC 3D"),
    ]
    for px, py, pw, ph, label in panels:
        svg_parts.append(
            f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" fill="#ffffff" fill-opacity="0.88" '
            f'stroke="#cbd5e1" stroke-width="1"/>'
        )
        svg_parts.append(
            f'<rect x="{px}" y="{py}" width="{pw}" height="24" fill="#f1f5f9" stroke="#cbd5e1" stroke-width="1"/>'
        )
        svg_parts.append(
            f'<text x="{px + 10}" y="{py + 16}" font-family="ui-monospace, Consolas, monospace" '
            f'font-size="10.5" font-weight="700" fill="#1e293b">{_esc(label)}</text>'
        )

    # --- Panel 1: TOP VIEW (XY) ---
    cx1, cy1 = 165.0, 172.0
    scale1 = min(195.0 / max(dx, 1.0), 175.0 / max(dy, 1.0))
    rw = dx * scale1
    rh = dy * scale1

    # Centerlines
    svg_parts.append(
        f'<line x1="{cx1 - rw / 2 - 14:.1f}" y1="{cy1:.1f}" x2="{cx1 + rw / 2 + 14:.1f}" y2="{cy1:.1f}" '
        f'stroke="#94a3b8" stroke-width="0.8" stroke-dasharray="6,3,2,3"/>'
    )
    svg_parts.append(
        f'<line x1="{cx1:.1f}" y1="{cy1 - rh / 2 - 14:.1f}" x2="{cx1:.1f}" y2="{cy1 + rh / 2 + 14:.1f}" '
        f'stroke="#94a3b8" stroke-width="0.8" stroke-dasharray="6,3,2,3"/>'
    )

    if cylinders and not inner_box:
        od, id_mm = cylinders[0]
        r_out = (od / 2.0) * scale1
        svg_parts.append(
            f'<circle cx="{cx1:.1f}" cy="{cy1:.1f}" r="{r_out:.2f}" fill="#e0ecf7" '
            f'stroke="#0f4c81" stroke-width="1.8"/>'
        )
        if id_mm > 0.0:
            r_in = (id_mm / 2.0) * scale1
            svg_parts.append(
                f'<circle cx="{cx1:.1f}" cy="{cy1:.1f}" r="{r_in:.2f}" fill="#ffffff" '
                f'stroke="#0f4c81" stroke-width="1.4"/>'
            )
    else:
        svg_parts.append(
            f'<rect x="{cx1 - rw / 2:.2f}" y="{cy1 - rh / 2:.2f}" width="{rw:.2f}" height="{rh:.2f}" '
            f'fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.8"/>'
        )

    if inner_box:
        iw_px = inner_box[0] * scale1
        ih_px = inner_box[1] * scale1
        svg_parts.append(
            f'<rect x="{cx1 - iw_px / 2:.2f}" y="{cy1 - ih_px / 2:.2f}" width="{iw_px:.2f}" height="{ih_px:.2f}" '
            f'fill="#f8fafc" stroke="#475569" stroke-width="1.1"/>'
        )
    if pcb_box:
        pw_px = pcb_box[0] * scale1
        ph_px = pcb_box[1] * scale1
        svg_parts.append(
            f'<rect x="{cx1 - pw_px / 2:.2f}" y="{cy1 - ph_px / 2:.2f}" width="{pw_px:.2f}" height="{ph_px:.2f}" '
            f'fill="#dcfce7" fill-opacity="0.45" stroke="#15803d" stroke-width="1.3" stroke-dasharray="4,2"/>'
        )

    for hx, hy, hd in holes[:48]:
        px_h = cx1 + hx * scale1
        py_h = cy1 - hy * scale1
        r_px = max((hd / 2.0) * scale1, 2.2)
        svg_parts.append(
            f'<circle cx="{px_h:.2f}" cy="{py_h:.2f}" r="{r_px:.2f}" fill="#ffffff" '
            f'stroke="#b91c1c" stroke-width="1.3"/>'
        )
        svg_parts.append(
            f'<line x1="{px_h - r_px - 2:.2f}" y1="{py_h:.2f}" x2="{px_h + r_px + 2:.2f}" y2="{py_h:.2f}" '
            f'stroke="#b91c1c" stroke-width="0.7"/>'
        )
        svg_parts.append(
            f'<line x1="{px_h:.2f}" y1="{py_h - r_px - 2:.2f}" x2="{px_h:.2f}" y2="{py_h + r_px + 2:.2f}" '
            f'stroke="#b91c1c" stroke-width="0.7"/>'
        )

    # Top-view dimension callouts
    dim_y = cy1 + rh / 2 + 20
    svg_parts.append(
        f'<line x1="{cx1 - rw / 2:.1f}" y1="{dim_y:.1f}" x2="{cx1 + rw / 2:.1f}" y2="{dim_y:.1f}" '
        f'stroke="#334155" stroke-width="1"/>'
    )
    svg_parts.append(
        f'<text x="{cx1:.1f}" y="{dim_y + 13:.1f}" text-anchor="middle" '
        f'font-family="ui-monospace, Consolas, monospace" font-size="10" fill="#0f172a">{dx:g} mm</text>'
    )
    dim_x = cx1 + rw / 2 + 18
    svg_parts.append(
        f'<line x1="{dim_x:.1f}" y1="{cy1 - rh / 2:.1f}" x2="{dim_x:.1f}" y2="{cy1 + rh / 2:.1f}" '
        f'stroke="#334155" stroke-width="1"/>'
    )
    svg_parts.append(
        f'<text x="{dim_x + 4:.1f}" y="{cy1 + 3:.1f}" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="10" fill="#0f172a">{dy:g}</text>'
    )

    # --- Panel 2: FRONT ELEVATION (XZ) ---
    cx2, base_y2 = 480.0, 248.0
    scale2 = min(200.0 / max(dx, 1.0), 150.0 / max(dz, 1.0))
    fw = dx * scale2
    fh = max(dz * scale2, 8.0)

    if inner_box:
        # Tray cross-section showing floor + walls + standoff + PCB stack
        wall_px = max(((dx - inner_box[0]) / 2.0) * scale2, 4.0)
        base_px = max(ctx["plate_t"] * scale2, 4.0)
        svg_parts.append(
            f'<rect x="{cx2 - fw / 2:.2f}" y="{base_y2 - fh:.2f}" width="{fw:.2f}" height="{fh:.2f}" '
            f'fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.6"/>'
        )
        cav_h = max(fh - base_px, 4.0)
        svg_parts.append(
            f'<rect x="{cx2 - fw / 2 + wall_px:.2f}" y="{base_y2 - fh:.2f}" '
            f'width="{max(fw - 2 * wall_px, 4.0):.2f}" height="{cav_h:.2f}" '
            f'fill="#ffffff" stroke="#475569" stroke-width="1"/>'
        )
        if pcb_box:
            pcb_w2 = pcb_box[0] * scale2
            pcb_t2 = max(ctx["pcb_t"] * scale2, 2.5)
            pcb_bottom_y = base_y2 - base_px - ctx["standoff_h"] * scale2
            svg_parts.append(
                f'<rect x="{cx2 - pcb_w2 / 2:.2f}" y="{pcb_bottom_y - pcb_t2:.2f}" '
                f'width="{pcb_w2:.2f}" height="{pcb_t2:.2f}" fill="#16a34a" stroke="#14532d" stroke-width="0.9"/>'
            )
            if ctx["max_top"] > 0:
                comp_h2 = min(ctx["max_top"] * scale2, max(pcb_bottom_y - pcb_t2 - (base_y2 - fh) - 2, 2.0))
                svg_parts.append(
                    f'<rect x="{cx2 - pcb_w2 * 0.25:.2f}" y="{pcb_bottom_y - pcb_t2 - comp_h2:.2f}" '
                    f'width="{pcb_w2 * 0.5:.2f}" height="{comp_h2:.2f}" fill="#f59e0b" fill-opacity="0.45" '
                    f'stroke="#b45309" stroke-width="1" stroke-dasharray="3,2"/>'
                )
    elif ctx["has_flange"]:
        t_px = max(ctx["plate_t"] * scale2, 4.0)
        fl_px = fh
        l_pts = (
            f"{cx2 - fw / 2:.2f},{base_y2:.2f} "
            f"{cx2 + fw / 2:.2f},{base_y2:.2f} "
            f"{cx2 + fw / 2:.2f},{base_y2 - fl_px:.2f} "
            f"{cx2 + fw / 2 - t_px:.2f},{base_y2 - fl_px:.2f} "
            f"{cx2 + fw / 2 - t_px:.2f},{base_y2 - t_px:.2f} "
            f"{cx2 - fw / 2:.2f},{base_y2 - t_px:.2f}"
        )
        svg_parts.append(
            f'<polygon points="{l_pts}" fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.6"/>'
        )
    else:
        svg_parts.append(
            f'<rect x="{cx2 - fw / 2:.2f}" y="{base_y2 - fh:.2f}" width="{fw:.2f}" height="{fh:.2f}" '
            f'fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.8"/>'
        )

    svg_parts.append(
        f'<line x1="{cx2 - fw / 2:.1f}" y1="{base_y2 + 18:.1f}" x2="{cx2 + fw / 2:.1f}" y2="{base_y2 + 18:.1f}" '
        f'stroke="#334155" stroke-width="1"/>'
    )
    svg_parts.append(
        f'<text x="{cx2:.1f}" y="{base_y2 + 31:.1f}" text-anchor="middle" '
        f'font-family="ui-monospace, Consolas, monospace" font-size="10" fill="#0f172a">X = {dx:g} mm</text>'
    )
    svg_parts.append(
        f'<line x1="{cx2 + fw / 2 + 14:.1f}" y1="{base_y2 - fh:.1f}" x2="{cx2 + fw / 2 + 14:.1f}" y2="{base_y2:.1f}" '
        f'stroke="#334155" stroke-width="1"/>'
    )
    svg_parts.append(
        f'<text x="{cx2 + fw / 2 + 18:.1f}" y="{base_y2 - fh / 2 + 3:.1f}" '
        f'font-family="ui-monospace, Consolas, monospace" font-size="10" fill="#0f172a">Z={dz:g}</text>'
    )

    # --- Panel 3: ISOMETRIC 2.5D PROJECTION ---
    cos30 = math.cos(math.radians(30.0))
    sin30 = math.sin(math.radians(30.0))
    iso_raw_w = (dx + dy) * cos30
    iso_raw_h = (dx + dy) * sin30 + dz
    scale3 = min(190.0 / max(iso_raw_w, 1.0), 175.0 / max(iso_raw_h, 1.0))

    def _iso_raw(x: float, y: float, z: float) -> tuple[float, float]:
        sx = (x - y) * cos30 * scale3
        sy = ((x + y) * sin30 - z) * scale3
        return sx, sy

    corners_3d = [
        _iso_raw(x, y, z)
        for x in (-dx / 2.0, dx / 2.0)
        for y in (-dy / 2.0, dy / 2.0)
        for z in (0.0, dz)
    ]
    min_ix = min(p[0] for p in corners_3d)
    max_ix = max(p[0] for p in corners_3d)
    min_iy = min(p[1] for p in corners_3d)
    max_iy = max(p[1] for p in corners_3d)
    off_x = 795.0 - (min_ix + max_ix) / 2.0
    off_y = 175.0 - (min_iy + max_iy) / 2.0

    def _iso(x: float, y: float, z: float) -> tuple[float, float]:
        sx, sy = _iso_raw(x, y, z)
        return off_x + sx, off_y + sy

    # Visible faces: top (z=dz), front-right (x=+dx/2), front-left (y=+dy/2)
    p001 = _iso(-dx / 2, -dy / 2, dz)
    p101 = _iso(dx / 2, -dy / 2, dz)
    p111 = _iso(dx / 2, dy / 2, dz)
    p011 = _iso(-dx / 2, dy / 2, dz)
    p100 = _iso(dx / 2, -dy / 2, 0.0)
    p110 = _iso(dx / 2, dy / 2, 0.0)
    p010 = _iso(-dx / 2, dy / 2, 0.0)

    def _poly(pts: list[tuple[float, float]]) -> str:
        return " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)

    svg_parts.append(
        f'<polygon points="{_poly([p011, p111, p110, p010])}" fill="#dce6f2" stroke="#0f4c81" stroke-width="1.4"/>'
    )
    svg_parts.append(
        f'<polygon points="{_poly([p101, p111, p110, p100])}" fill="#c6d7eb" stroke="#0f4c81" stroke-width="1.4"/>'
    )
    svg_parts.append(
        f'<polygon points="{_poly([p001, p101, p111, p011])}" fill="#f1f6fb" stroke="#0f4c81" stroke-width="1.6"/>'
    )

    for hx, hy, hd in holes[:16]:
        ix, iy = _iso(hx, hy, dz)
        rx = max((hd / 2.0) * scale3 * 0.9, 2.0)
        ry = max(rx * 0.58, 1.3)
        svg_parts.append(
            f'<ellipse cx="{ix:.2f}" cy="{iy:.2f}" rx="{rx:.2f}" ry="{ry:.2f}" '
            f'fill="#ffffff" stroke="#b91c1c" stroke-width="1.1"/>'
        )

    # Isometric axis triad in bottom-left of View C
    ax_ox, ax_oy = 674.0, 290.0
    svg_parts.append(
        f'<line x1="{ax_ox}" y1="{ax_oy}" x2="{ax_ox + 22}" y2="{ax_oy + 12}" stroke="#b91c1c" stroke-width="1.4"/>'
    )
    svg_parts.append(
        f'<text x="{ax_ox + 24}" y="{ax_oy + 15}" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9" fill="#b91c1c">X</text>'
    )
    svg_parts.append(
        f'<line x1="{ax_ox}" y1="{ax_oy}" x2="{ax_ox - 22}" y2="{ax_oy + 12}" stroke="#15803d" stroke-width="1.4"/>'
    )
    svg_parts.append(
        f'<text x="{ax_ox - 31}" y="{ax_oy + 15}" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9" fill="#15803d">Y</text>'
    )
    svg_parts.append(
        f'<line x1="{ax_ox}" y1="{ax_oy}" x2="{ax_ox}" y2="{ax_oy - 24}" stroke="#0f4c81" stroke-width="1.4"/>'
    )
    svg_parts.append(
        f'<text x="{ax_ox - 3}" y="{ax_oy - 27}" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9" fill="#0f4c81">Z</text>'
    )

    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _render_tolerance_svg(tolerance_stack: dict[str, Any]) -> str:
    """Render an inline Swiss-engineering SVG tolerance margin chart (WC vs RSS vs Target)."""
    loops = tolerance_stack.get("loops") or []
    if not loops:
        return ""
    row_h = 34
    top_pad = 36
    bot_pad = 30
    height = top_pad + len(loops) * row_h + bot_pad
    left_w = 240
    right_w = 195
    chart_w = 960 - left_w - right_w

    vals: list[float] = [0.0]
    for lp in loops:
        wc = lp.get("worst_case") or {}
        vals.extend([float(wc.get("min_mm", 0.0)), float(wc.get("max_mm", 0.0))])
        if lp.get("target_min_mm") is not None:
            vals.append(float(lp["target_min_mm"]))
        if lp.get("target_max_mm") is not None:
            vals.append(float(lp["target_max_mm"]))
    v_min = min(vals) - 0.35
    v_max = max(vals) + 0.35
    span = max(v_max - v_min, 1.0)

    def _x(val: float) -> float:
        return left_w + ((val - v_min) / span) * chart_w

    x_zero = _x(0.0)
    parts: list[str] = [
        f'<svg viewBox="0 0 960 {height}" class="cad-svg" role="img" aria-label="1D Tolerance Stack-Up Margin Chart">',
        f'<rect x="0" y="0" width="960" height="{height}" fill="#fafafa" stroke="#d1d5db" stroke-width="1"/>',
        '<rect x="0" y="0" width="960" height="26" fill="#f1f5f9" stroke="#cbd5e1" stroke-width="1"/>',
        '<text x="12" y="17" font-family="ui-monospace, Consolas, monospace" font-size="10.5" font-weight="700" fill="#1e293b">'
        '1D TOLERANCE STACK-UP ENVELOPE (LIGHT = WORST-CASE · DARK = RSS 3-SIGMA · DOT = MEAN)</text>',
        # Zero interference reference zone
        f'<rect x="{left_w}" y="27" width="{max(0.0, x_zero - left_w):.1f}" height="{height - 27 - bot_pad}" fill="#fee2e2" fill-opacity="0.45"/>',
        f'<line x1="{x_zero:.1f}" y1="27" x2="{x_zero:.1f}" y2="{height - bot_pad}" stroke="#b91c1c" stroke-width="1.4" stroke-dasharray="4,3"/>',
        f'<text x="{x_zero:.1f}" y="{height - 10}" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" font-size="9.5" font-weight="700" fill="#b91c1c">0.0 mm CLASH</text>',
        f'<text x="{left_w + 4}" y="{height - 10}" font-family="ui-monospace, Consolas, monospace" font-size="9.5" fill="#475569">{v_min:.2f} mm</text>',
        f'<text x="{left_w + chart_w - 4}" y="{height - 10}" text-anchor="end" font-family="ui-monospace, Consolas, monospace" font-size="9.5" fill="#475569">{v_max:.2f} mm</text>',
    ]

    for idx, lp in enumerate(loops):
        cy = top_pad + idx * row_h + row_h / 2.0
        wc = lp.get("worst_case") or {}
        rss = lp.get("rss") or {}
        mean_v = float(lp.get("mean_gap_mm", 0.0))
        passed = bool(lp.get("passed", True))
        bar_col = "#0f4c81" if passed else "#b91c1c"
        wc_col = "#bfdbfe" if passed else "#fecaca"

        if idx % 2 == 1:
            parts.append(
                f'<rect x="1" y="{top_pad + idx * row_h}" width="958" height="{row_h}" fill="#f8fafc" fill-opacity="0.65"/>'
            )

        lid_txt = str(lp.get("loop_id", f"LOOP-{idx + 1}"))[:26]
        parts.append(
            f'<text x="12" y="{cy + 4:.1f}" font-family="ui-monospace, Consolas, monospace" font-size="10.5" '
            f'font-weight="700" fill="#0f172a">{_esc(lid_txt)}</text>'
        )

        x_wc1, x_wc2 = _x(float(wc.get("min_mm", mean_v))), _x(float(wc.get("max_mm", mean_v)))
        x_r1, x_r2 = _x(float(rss.get("min_mm", mean_v))), _x(float(rss.get("max_mm", mean_v)))
        x_m = _x(mean_v)

        parts.append(
            f'<rect x="{min(x_wc1, x_wc2):.1f}" y="{cy - 8:.1f}" width="{max(abs(x_wc2 - x_wc1), 2.0):.1f}" '
            f'height="16" fill="{wc_col}" stroke="{bar_col}" stroke-width="0.9"/>'
        )
        parts.append(
            f'<rect x="{min(x_r1, x_r2):.1f}" y="{cy - 4.5:.1f}" width="{max(abs(x_r2 - x_r1), 2.0):.1f}" '
            f'height="9" fill="{bar_col}"/>'
        )
        parts.append(f'<circle cx="{x_m:.1f}" cy="{cy:.1f}" r="3.2" fill="#ffffff" stroke="#0f172a" stroke-width="1.3"/>')

        cap = lp.get("capability") or {}
        cpk_val = cap.get("cpk")
        cpk_txt = f"Cpk {cpk_val:.2f}" if isinstance(cpk_val, (int, float)) else "Cpk -"
        status_txt = "PASS" if passed else "FAIL"
        st_col = "#065f46" if passed else "#991b1b"
        parts.append(
            f'<text x="{left_w + chart_w + 10}" y="{cy + 4:.1f}" font-family="ui-monospace, Consolas, monospace" '
            f'font-size="10" fill="{st_col}" font-weight="700">{status_txt} · {float(rss.get("min_mm", 0.0)):+.2f}..{float(wc.get("min_mm", 0.0)):+.2f} ({cpk_txt})</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def _render_assembly_flat_svg(assembly_result: dict[str, Any]) -> str:
    """Render an inline 3-panel SVG of Base Flat Pattern, Lid Flat Pattern, and Matched 2-Part Z-Section."""
    base_tray = assembly_result.get("base_tray") or {}
    enc = base_tray.get("enclosure") or {}
    lid = assembly_result.get("top_lid") or {}
    board = assembly_result.get("board") or {}
    fab = assembly_result.get("fabrication") or {}
    base_flat = fab.get("base_flat_blank_mm") or {}
    lid_flat = fab.get("lid_flat_blank_mm") or {}
    cutouts = assembly_result.get("connector_cutouts") or []

    bf_w = max(float(base_flat.get("flat_width_mm", enc.get("outer_length_mm", 120.0))), 10.0)
    bf_h = max(float(base_flat.get("flat_height_mm", enc.get("outer_width_mm", 100.0))), 10.0)
    lf_w = max(float(lid_flat.get("flat_width_mm", lid.get("outer_length_mm", 120.0))), 10.0)
    lf_h = max(float(lid_flat.get("flat_height_mm", lid.get("outer_width_mm", 100.0))), 10.0)

    parts: list[str] = [
        '<svg viewBox="0 0 960 310" class="cad-svg" role="img" aria-label="2-Part Assembly Flat Patterns and Section">',
        '<rect x="0" y="0" width="960" height="310" fill="#fafafa" stroke="#d1d5db" stroke-width="1"/>',
    ]
    panels = [
        (16, 16, 298, 278, "BASE TRAY · UNFOLDED FLAT DXF"),
        (331, 16, 298, 278, "TOP LID · UNFOLDED FLAT DXF"),
        (646, 16, 298, 278, "MATCHED 2-PART Z-STACK SECTION"),
    ]
    for px, py, pw, ph, lbl in panels:
        parts.append(f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" fill="#ffffff" stroke="#cbd5e1"/>')
        parts.append(f'<rect x="{px}" y="{py}" width="{pw}" height="24" fill="#f1f5f9" stroke="#cbd5e1"/>')
        parts.append(
            f'<text x="{px + 10}" y="{py + 16}" font-family="ui-monospace, Consolas, monospace" '
            f'font-size="10.2" font-weight="700" fill="#1e293b">{_esc(lbl)}</text>'
        )

    # Panel 1: Base Flat Pattern
    cx1, cy1 = 165.0, 162.0
    s1 = min(230.0 / bf_w, 195.0 / bf_h)
    bx_line = float(base_flat.get("bend_line_x_mm", float(enc.get("outer_length_mm", 100.0)) / 2.0))
    by_line = float(base_flat.get("bend_line_y_mm", float(enc.get("outer_width_mm", 80.0)) / 2.0))
    # Horizontal & vertical cross arms
    parts.append(
        f'<rect x="{cx1 - bf_w * s1 / 2:.1f}" y="{cy1 - by_line * s1:.1f}" '
        f'width="{bf_w * s1:.1f}" height="{2 * by_line * s1:.1f}" fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.3"/>'
    )
    parts.append(
        f'<rect x="{cx1 - bx_line * s1:.1f}" y="{cy1 - bf_h * s1 / 2:.1f}" '
        f'width="{2 * bx_line * s1:.1f}" height="{bf_h * s1:.1f}" fill="#e8f0f8" stroke="#0f4c81" stroke-width="1.3"/>'
    )
    # Bend box
    parts.append(
        f'<rect x="{cx1 - bx_line * s1:.1f}" y="{cy1 - by_line * s1:.1f}" '
        f'width="{2 * bx_line * s1:.1f}" height="{2 * by_line * s1:.1f}" '
        f'fill="#f8fafc" stroke="#b45309" stroke-width="1.1" stroke-dasharray="4,3"/>'
    )
    for h in enc.get("holes", [])[:16]:
        hx = cx1 + float(h.get("centered_x_mm", 0.0)) * s1
        hy = cy1 - float(h.get("centered_y_mm", 0.0)) * s1
        parts.append(f'<circle cx="{hx:.1f}" cy="{hy:.1f}" r="2.6" fill="#ffffff" stroke="#b91c1c" stroke-width="1.2"/>')
    for c in cutouts[:12]:
        fx1, fy1, fx2, fy2 = c.get("flat_rect_mm", [0, 0, 0, 0])
        rx1 = cx1 + min(fx1, fx2) * s1
        ry1 = cy1 - max(fy1, fy2) * s1
        rw = max(abs(fx2 - fx1) * s1, 3.0)
        rh = max(abs(fy2 - fy1) * s1, 3.0)
        parts.append(f'<rect x="{rx1:.1f}" y="{ry1:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="#fef3c7" stroke="#b45309" stroke-width="1.1"/>')
    parts.append(
        f'<text x="{cx1:.1f}" y="282" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9.8" fill="#334155">Blank {bf_w:.1f} × {bf_h:.1f} mm · {len(cutouts)} I/O Cutouts</text>'
    )

    # Panel 2: Lid Flat Pattern
    cx2, cy2 = 480.0, 162.0
    s2 = min(230.0 / lf_w, 195.0 / lf_h)
    lx_line = float(lid_flat.get("bend_line_x_mm", float(lid.get("outer_length_mm", 104.0)) / 2.0))
    ly_line = float(lid_flat.get("bend_line_y_mm", float(lid.get("outer_width_mm", 84.0)) / 2.0))
    parts.append(
        f'<rect x="{cx2 - lf_w * s2 / 2:.1f}" y="{cy2 - ly_line * s2:.1f}" '
        f'width="{lf_w * s2:.1f}" height="{2 * ly_line * s2:.1f}" fill="#f1f5f9" stroke="#334155" stroke-width="1.3"/>'
    )
    parts.append(
        f'<rect x="{cx2 - lx_line * s2:.1f}" y="{cy2 - lf_h * s2 / 2:.1f}" '
        f'width="{2 * lx_line * s2:.1f}" height="{lf_h * s2:.1f}" fill="#f1f5f9" stroke="#334155" stroke-width="1.3"/>'
    )
    parts.append(
        f'<rect x="{cx2 - lx_line * s2:.1f}" y="{cy2 - ly_line * s2:.1f}" '
        f'width="{2 * lx_line * s2:.1f}" height="{2 * ly_line * s2:.1f}" '
        f'fill="#ffffff" stroke="#0f4c81" stroke-width="1.1" stroke-dasharray="4,3"/>'
    )
    for h in lid.get("holes", [])[:16]:
        hx = cx2 + float(h.get("x_mm", 0.0)) * s2
        hy = cy2 - float(h.get("y_mm", 0.0)) * s2
        parts.append(f'<circle cx="{hx:.1f}" cy="{hy:.1f}" r="2.8" fill="#ffffff" stroke="#065f46" stroke-width="1.3"/>')
    parts.append(
        f'<text x="{cx2:.1f}" y="282" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9.8" fill="#334155">Blank {lf_w:.1f} × {lf_h:.1f} mm · Skirt {float(lid.get("skirt_height_mm", 0.0)):.1f} mm</text>'
    )

    # Panel 3: Matched 2-Part Z Cross-Section
    cx3, y_base = 795.0, 245.0
    ol = max(float(enc.get("outer_length_mm", 100.0)), 10.0)
    bh = max(float(enc.get("total_tray_height_mm", 25.0)), 8.0)
    lid_t = float(lid.get("thickness_mm", 1.5))
    lid_sk = float(lid.get("skirt_height_mm", 10.0))
    lid_ol = max(float(lid.get("outer_length_mm", ol + 4.0)), ol)
    total_z = bh + lid_t
    s3 = min(220.0 / lid_ol, 150.0 / max(total_z, 10.0))
    bw3 = ol * s3
    bh3 = bh * s3
    bt3 = max(float(enc.get("base_thickness_mm", 1.5)) * s3, 3.5)
    wt3 = max(float(enc.get("wall_thickness_mm", 1.5)) * s3, 3.5)
    # Base tray U-section
    parts.append(
        f'<rect x="{cx3 - bw3 / 2:.1f}" y="{y_base - bh3:.1f}" width="{bw3:.1f}" height="{bh3:.1f}" '
        f'fill="#dbeafe" stroke="#0f4c81" stroke-width="1.5"/>'
    )
    parts.append(
        f'<rect x="{cx3 - bw3 / 2 + wt3:.1f}" y="{y_base - bh3:.1f}" '
        f'width="{max(bw3 - 2 * wt3, 6.0):.1f}" height="{max(bh3 - bt3, 4.0):.1f}" fill="#ffffff" stroke="#64748b" stroke-width="0.9"/>'
    )
    # Top lid inverted U-cap
    lw3 = lid_ol * s3
    lt3 = max(lid_t * s3, 3.5)
    lsk3 = max(lid_sk * s3, 8.0)
    y_lid_top = y_base - bh3 - lt3
    parts.append(
        f'<rect x="{cx3 - lw3 / 2:.1f}" y="{y_lid_top:.1f}" width="{lw3:.1f}" height="{lt3:.1f}" '
        f'fill="#94a3b8" stroke="#0f172a" stroke-width="1.3"/>'
    )
    parts.append(
        f'<rect x="{cx3 - lw3 / 2:.1f}" y="{y_lid_top + lt3:.1f}" width="{wt3:.1f}" height="{lsk3:.1f}" '
        f'fill="#94a3b8" stroke="#0f172a" stroke-width="1.1"/>'
    )
    parts.append(
        f'<rect x="{cx3 + lw3 / 2 - wt3:.1f}" y="{y_lid_top + lt3:.1f}" width="{wt3:.1f}" height="{lsk3:.1f}" '
        f'fill="#94a3b8" stroke="#0f172a" stroke-width="1.1"/>'
    )
    # Standoffs + PCB + Top Component
    pcb_w3 = float(board.get("width_mm", ol * 0.85)) * s3
    pcb_t3 = max(float(board.get("pcb_thickness_mm", 1.6)) * s3, 3.0)
    st_h3 = float(enc.get("standoff_height_mm", 5.0)) * s3
    y_pcb_bot = y_base - bt3 - st_h3
    parts.append(f'<rect x="{cx3 - pcb_w3 * 0.42:.1f}" y="{y_pcb_bot:.1f}" width="6" height="{st_h3:.1f}" fill="#cbd5e1" stroke="#334155"/>')
    parts.append(f'<rect x="{cx3 + pcb_w3 * 0.42 - 6:.1f}" y="{y_pcb_bot:.1f}" width="6" height="{st_h3:.1f}" fill="#cbd5e1" stroke="#334155"/>')
    parts.append(
        f'<rect x="{cx3 - pcb_w3 / 2:.1f}" y="{y_pcb_bot - pcb_t3:.1f}" width="{pcb_w3:.1f}" height="{pcb_t3:.1f}" '
        f'fill="#16a34a" stroke="#14532d" stroke-width="1"/>'
    )
    top_h = float(board.get("max_top_height_mm", 0.0))
    if top_h > 0:
        ch3 = min(top_h * s3, max(y_pcb_bot - pcb_t3 - (y_lid_top + lt3) - 2.0, 4.0))
        parts.append(
            f'<rect x="{cx3 - pcb_w3 * 0.22:.1f}" y="{y_pcb_bot - pcb_t3 - ch3:.1f}" width="{pcb_w3 * 0.44:.1f}" '
            f'height="{ch3:.1f}" fill="#fef3c7" stroke="#b45309" stroke-width="1.1"/>'
        )
    parts.append(
        f'<text x="{cx3:.1f}" y="282" text-anchor="middle" font-family="ui-monospace, Consolas, monospace" '
        f'font-size="9.8" fill="#334155">Total Z = {total_z:.1f} mm · Fit Gap {float(lid.get("fit_clearance_mm", 0.35)):.2f} mm</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def generate_mechanical_showcase(
    *,
    title: str = "Mechanical Engineering Verification Report",
    part_name: str | None = None,
    snapshot: ModelSnapshot | dict[str, Any] | None = None,
    dfm_report: dict[str, Any] | None = None,
    eda_result: dict[str, Any] | None = None,
    sheet_metal_report: dict[str, Any] | None = None,
    laser_quote: dict[str, Any] | None = None,
    mate_audit: dict[str, Any] | None = None,
    clearance_audit: dict[str, Any] | None = None,
    bom_rows: Sequence[dict[str, Any]] | None = None,
    bom_audit: dict[str, Any] | None = None,
    tolerance_stack: dict[str, Any] | None = None,
    assembly_result: dict[str, Any] | None = None,
    report_data: dict[str, Any] | None = None,
    out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate a zero-CDN self-contained single-file HTML+SVG Swiss-engineering report."""
    bundle = report_data if isinstance(report_data, dict) else {}

    eff_assy = assembly_result or (
        bundle if ("base_tray" in bundle and "top_lid" in bundle and "tolerance_stack" in bundle) else bundle.get("assembly_result")
    )
    eff_tol = tolerance_stack or bundle.get("tolerance_stack") or (eff_assy or {}).get("tolerance_stack")
    eff_eda = eda_result or bundle.get("eda_result")
    if eff_eda is None and eff_assy is not None:
        eff_eda = {
            "board": eff_assy.get("board"),
            "enclosure": (eff_assy.get("base_tray") or {}).get("enclosure"),
            "clearance_audit": eff_assy.get("clearance_audit"),
        }
    if eff_eda is None and "clearance_audit" in bundle and "enclosure" in bundle:
        eff_eda = bundle
    eff_snap = _normalize_snapshot(
        snapshot
        if snapshot is not None
        else (
            bundle.get("snapshot")
            or ((eff_assy or {}).get("base_tray") or {}).get("snapshot")
            or (eff_eda or {}).get("snapshot")
        )
    )
    eff_dfm = dfm_report or bundle.get("dfm_report") or (eff_assy or {}).get("dfm_report") or (eff_eda or {}).get("dfm_report")
    eff_sm = sheet_metal_report or bundle.get("sheet_metal_report") or ((eff_assy or {}).get("fabrication") or {}).get("base_bend_x")
    eff_laser = laser_quote or bundle.get("laser_quote") or ((eff_assy or {}).get("fabrication") or {}).get("combined_laser_quote")
    eff_mate = mate_audit or bundle.get("mate_audit") or (eff_assy or {}).get("mate_audit")
    eff_clr = clearance_audit or (
        bundle.get("clearance_audit") if "pair_count" in (bundle.get("clearance_audit") or {}) else None
    )

    raw_bom_rows = bom_rows if bom_rows is not None else (bundle.get("bom_rows") or (eff_assy or {}).get("bom_rows"))
    eff_bom_rows: list[dict[str, Any]] = list(raw_bom_rows) if raw_bom_rows is not None else []
    if not eff_bom_rows and eff_snap is not None:
        cp = eff_snap.get("custom_properties") or {}
        eff_bom_rows = [
            {
                "PartNo": cp.get("PartNo") or eff_snap.get("doc_name") or "Part1",
                "Material": cp.get("Material") or eff_snap.get("material") or "Q235B",
                "Qty": 1,
                "Description": f"{eff_snap.get('doc_type', 'PART')} ({cp.get('BlockTemplate', 'CAD')})",
            }
        ]
    eff_bom_audit = bom_audit or bundle.get("bom_audit")
    if eff_bom_audit is None and eff_bom_rows:
        eff_bom_audit = audit_bom_consistency(eff_bom_rows)

    resolved_part = (
        part_name
        or bundle.get("part_name")
        or (eff_eda or {}).get("part_name")
        or (eff_snap or {}).get("doc_name")
        or "CAD_Assembly_v1"
    )
    resolved_material = (
        (eff_snap or {}).get("material")
        or ((eff_eda or {}).get("enclosure") or {}).get("material")
        or ((eff_sm or {}).get("material") or {}).get("name")
        or (eff_laser or {}).get("material")
        or "N/A"
    )

    gates: list[bool] = []
    if eff_dfm is not None:
        gates.append(bool(eff_dfm.get("passed", True)))
    if eff_eda is not None and "clearance_audit" in eff_eda:
        gates.append(bool(eff_eda["clearance_audit"].get("passed", True)))
    if eff_sm is not None:
        gates.append(bool(eff_sm.get("flange_gate_passed", True)))
    if eff_mate is not None:
        gates.append(bool(eff_mate.get("passed", True)))
    if eff_clr is not None:
        gates.append(bool(eff_clr.get("passed", True)))
    if eff_bom_audit is not None:
        gates.append(bool(eff_bom_audit.get("passed", True)))
    if eff_tol is not None:
        gates.append(bool(eff_tol.get("passed", True)))
    if eff_assy is not None:
        gates.append(bool(eff_assy.get("overall_passed", True)))
    overall_passed = all(gates) if gates else True

    ctx = _extract_geometry_context(eff_snap, eff_eda, eff_laser)
    svg_block = _render_multiview_svg(ctx)

    mp = (eff_snap or {}).get("mass_props") or {}
    bbox = mp.get("bbox") or {}
    size_mm = bbox.get("size_mm") or [ctx["dx"], ctx["dy"], ctx["dz"]]
    com = mp.get("center_of_mass_mm") or [0.0, 0.0, 0.0]
    display_mass_kg = mp.get("mass_kg") if mp.get("mass_kg") is not None else (eff_laser or {}).get("net_mass_kg")
    display_vol_mm3 = mp.get("volume_mm3")
    if display_vol_mm3 is None and eff_laser and eff_laser.get("net_area_mm2"):
        display_vol_mm3 = float(eff_laser["net_area_mm2"]) * float(eff_laser.get("thickness_mm", 0.0))

    # Build DFM findings HTML
    if eff_dfm:
        dfm_badge = _status_badge("PASS" if eff_dfm.get("passed") else "FAIL", "pass" if eff_dfm.get("passed") else "fail")
        dfm_meta = (
            f"Process: <code>{_esc(eff_dfm.get('process', 'general'))}</code> · "
            f"Errors: <strong>{int(eff_dfm.get('error_count', 0))}</strong> · "
            f"Warnings: <strong>{int(eff_dfm.get('warning_count', 0))}</strong>"
        )
        findings = eff_dfm.get("findings") or []
        if findings:
            rows_html = "".join(
                f"<tr><td><code>{_esc(f.get('rule_id', ''))}</code></td>"
                f"<td>{_status_badge(str(f.get('severity', 'info')).upper(), 'fail' if f.get('severity') == 'error' else ('warn' if f.get('severity') == 'warning' else 'neutral'))}</td>"
                f"<td>{_esc(f.get('title', ''))}</td>"
                f"<td>{_esc(f.get('message', ''))}</td>"
                f"<td>{_esc(f.get('suggestion', ''))}</td></tr>"
                for f in findings
            )
            dfm_table = (
                "<table><thead><tr><th>Rule ID</th><th>Severity</th><th>Rule</th><th>Observation</th><th>Remediation</th></tr></thead>"
                f"<tbody>{rows_html}</tbody></table>"
            )
        else:
            dfm_table = '<p class="muted-note">All checked DFM & metadata gates passed with 0 findings.</p>'
    else:
        dfm_badge = _status_badge("NO DATA", "neutral")
        dfm_meta = "No DFM report supplied."
        dfm_table = '<p class="muted-note">Attach a `dfm_report` to display rule-level DFM diagnostics.</p>'

    # Build EDA-to-Enclosure clearance section
    eda_clr = (eff_eda or {}).get("clearance_audit") or (
        eff_eda if eff_eda and "checks" in eff_eda and "enclosure" in eff_eda else None
    )
    if eda_clr:
        checks = eda_clr.get("checks") or {}
        enc = eda_clr.get("enclosure") or {}
        board = (eff_eda or {}).get("board") or {}
        eda_badge = _status_badge("PASS" if eda_clr.get("passed") else "FAIL", "pass" if eda_clr.get("passed") else "fail")
        eda_rows = [
            ("PCB Envelope", f"{_fmt_num(board.get('width_mm'), 2)} × {_fmt_num(board.get('height_mm'), 2)} × {_fmt_num(checks.get('pcb_thickness_mm'), 2)} mm", "—", "info"),
            ("Enclosure Outer Tray", f"{_fmt_num(enc.get('outer_length_mm'), 2)} × {_fmt_num(enc.get('outer_width_mm'), 2)} × {_fmt_num(enc.get('total_tray_height_mm'), 2)} mm", "—", "info"),
            ("PCB-to-Wall Clearance", f"{_fmt_num(checks.get('pcb_wall_gap_mm'), 3)} mm", f">= {_fmt_num(checks.get('min_pcb_wall_gap_mm'), 2)} mm", "pass" if (checks.get("pcb_wall_gap_mm", 0) >= checks.get("min_pcb_wall_gap_mm", 1.5)) else "fail"),
            ("Standoff Height", f"{_fmt_num(checks.get('standoff_height_mm'), 3)} mm", f">= {_fmt_num(checks.get('required_standoff_height_mm'), 2)} mm", "pass" if (checks.get("standoff_height_mm", 0) >= checks.get("required_standoff_height_mm", 0)) else "fail"),
            ("Lid Interior Height", f"{_fmt_num(checks.get('lid_interior_height_mm'), 3)} mm", f">= {_fmt_num(checks.get('required_lid_interior_height_mm'), 2)} mm", "pass" if (checks.get("lid_interior_height_mm", 0) >= checks.get("required_lid_interior_height_mm", 0)) else "fail"),
            ("Mounting Holes", str(checks.get("hole_count", 0)), "ISO 273 + Boss >= D+2.4", "pass" if eda_clr.get("passed") else "warn"),
        ]
        eda_html = (
            f'<div class="sec-head"><h2>EDA-to-Enclosure Clearance Summary</h2>{eda_badge}</div>'
            "<table><thead><tr><th>Check Item</th><th>Actual</th><th>Requirement</th><th>Gate</th></tr></thead><tbody>"
            + "".join(
                f"<tr><td>{_esc(k)}</td><td class=\"num\">{_esc(act)}</td><td class=\"num\">{_esc(req)}</td>"
                f"<td>{_status_badge('OK' if st == 'pass' else ('CHECK' if st == 'warn' else ('FAIL' if st == 'fail' else 'INFO')), st if st in ('pass', 'warn', 'fail') else 'neutral')}</td></tr>"
                for k, act, req, st in eda_rows
            )
            + "</tbody></table>"
        )
    else:
        eda_html = (
            '<div class="sec-head"><h2>EDA-to-Enclosure Clearance Summary</h2>'
            f'{_status_badge("STANDBY", "neutral")}</div>'
            '<p class="muted-note">No `eda_result` payload supplied for this standalone part report.</p>'
        )

    # Build Sheet-Metal & Laser Quote table
    sm_html_parts: list[str] = ['<div class="sec-head"><h2>Sheet-Metal Bending &amp; Laser Fabrication</h2>']
    sm_badge_state = "neutral"
    sm_badge_text = "STANDBY"
    if eff_sm:
        sm_badge_state = "pass" if eff_sm.get("flange_gate_passed", True) else "fail"
        sm_badge_text = "GATE PASS" if eff_sm.get("flange_gate_passed", True) else "FLANGE WARN"
    elif eff_laser:
        sm_badge_state = "pass"
        sm_badge_text = "QUOTED"
    sm_html_parts.append(f"{_status_badge(sm_badge_text, sm_badge_state)}</div>")

    if eff_sm or eff_laser:
        sm_html_parts.append('<div class="grid-2">')
        if eff_sm:
            sm_mat = eff_sm.get("material") or {}
            bends_rows = "".join(
                f"<tr><td class=\"num\">#{int(b.get('index', 1))}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('angle_deg'), 1)}°</td>"
                f"<td class=\"num\">{_fmt_num(b.get('inside_radius_mm'), 2)}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('k_factor'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('bend_allowance_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('bend_deduction_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('outside_setback_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(b.get('press_force_kn'), 2)} kN ({_fmt_num(b.get('press_force_tonnes'), 2)} t)</td></tr>"
                for b in (eff_sm.get("bends") or [])
            )
            sm_html_parts.append(
                '<div class="subcard">'
                f"<h3>Press-Brake &amp; Unfold ({_esc(sm_mat.get('name', 'Sheet'))}, t={_fmt_num(eff_sm.get('thickness_mm'), 2)} mm, "
                f"V={_fmt_num(eff_sm.get('v_die_mm'), 2)} mm, Min Flange={_fmt_num(eff_sm.get('min_flange_mm'), 2)} mm)</h3>"
                "<table><thead><tr><th>Bend</th><th>Angle</th><th>Ri</th><th>K</th><th>BA</th><th>BD</th><th>OSSB</th><th>Force</th></tr></thead>"
                f"<tbody>{bends_rows}</tbody></table>"
                + (
                    f'<p class="kpi-line">Flat Developed Length: <strong>{_fmt_num(eff_sm.get("developed_length_mm"), 3)} mm</strong></p>'
                    if eff_sm.get("developed_length_mm") is not None
                    else ""
                )
                + "</div>"
            )
        if eff_laser:
            cb = eff_laser.get("cost_breakdown") or {}
            cur = _esc(eff_laser.get("currency", "CNY"))
            sm_html_parts.append(
                '<div class="subcard">'
                f"<h3>Laser Cutting Quote ({_esc(eff_laser.get('material', ''))} · "
                f"{_fmt_num(eff_laser.get('thickness_mm'), 2)} mm · Qty {int(eff_laser.get('quantity', 1))})</h3>"
                "<table><thead><tr><th>Metric / Cost Line</th><th>Value</th></tr></thead><tbody>"
                f"<tr><td>Cut Length / Pierces</td><td class=\"num\">{_fmt_num(eff_laser.get('cut_length_mm'), 2)} mm / {int(eff_laser.get('pierces', 0))} hits</td></tr>"
                f"<tr><td>Pierce Time / Cut Time</td><td class=\"num\">{_fmt_num(eff_laser.get('pierce_time_s'), 2)} s / {_fmt_num(eff_laser.get('cut_time_s'), 2)} s</td></tr>"
                f"<tr><td>Gross Sheet Area / Mass</td><td class=\"num\">{_fmt_num(eff_laser.get('sheet_area_m2'), 4)} m² / {_fmt_num(eff_laser.get('gross_mass_kg'), 3)} kg</td></tr>"
                f"<tr><td>Material Cost</td><td class=\"num\">{_fmt_num(cb.get('material_cost'), 2)} {cur}</td></tr>"
                f"<tr><td>Laser Run + Pierce + Gas</td><td class=\"num\">{_fmt_num(float(cb.get('cutting_cost', 0)) + float(cb.get('pierce_cost', 0)) + float(cb.get('assist_gas_cost', 0)), 2)} {cur}</td></tr>"
                f"<tr><td><strong>Unit / Total Cost</strong></td><td class=\"num\"><strong>{_fmt_num(cb.get('unit_cost'), 2)} / {_fmt_num(cb.get('total_cost'), 2)} {cur}</strong></td></tr>"
                "</tbody></table></div>"
            )
        sm_html_parts.append("</div>")
    else:
        sm_html_parts.append(
            '<p class="muted-note">No sheet-metal bend calculation or DXF laser quote supplied.</p>'
        )
    sm_html = "\n".join(sm_html_parts)

    # Build Mate Alignment & Assembly Clearance section (rendered when supplied)
    mate_html = ""
    if eff_mate or eff_clr:
        parts_m: list[str] = ['<section class="panel"><div class="sec-head"><h2>Assembly Mate &amp; Interference Audit</h2>']
        sub_pass = (eff_mate.get("passed", True) if eff_mate else True) and (eff_clr.get("passed", True) if eff_clr else True)
        parts_m.append(f"{_status_badge('PASS' if sub_pass else 'FAIL', 'pass' if sub_pass else 'fail')}</div>")
        if eff_mate:
            parts_m.append(
                f"<p class=\"kpi-line\">Hole Mate Tolerance: <strong>{_fmt_num(eff_mate.get('tolerance_mm'), 3)} mm</strong> · "
                f"Matched: <strong>{int(eff_mate.get('matched_count', 0))}</strong> · "
                f"Misaligned: <strong>{int(eff_mate.get('misaligned_count', 0))}</strong> · "
                f"Incompatible: <strong>{int(eff_mate.get('incompatible_count', 0))}</strong> · "
                f"Orphans (A/B): <strong>{int(eff_mate.get('orphan_a_count', 0))}/{int(eff_mate.get('orphan_b_count', 0))}</strong></p>"
            )
        if eff_clr:
            cnts = eff_clr.get("counts") or {}
            parts_m.append(
                f"<p class=\"kpi-line\">STEP AABB Pairs: <strong>{int(eff_clr.get('pair_count', 0))}</strong> · "
                f"Interference: <strong>{int(cnts.get('INTERFERENCE', 0))}</strong> · "
                f"Tight: <strong>{int(cnts.get('TIGHT_CLEARANCE', 0))}</strong> · "
                f"Clear: <strong>{int(cnts.get('CLEAR', 0))}</strong></p>"
            )
        parts_m.append("</section>")
        mate_html = "\n".join(parts_m)

    # Build 2-Part Assembly Flat-Pattern & Gate Summary section (when supplied)
    assy_html = ""
    if eff_assy:
        assy_gates = eff_assy.get("gates") or {}
        gate_badges = " ".join(
            _status_badge(
                f"{k.upper()}: {'PASS' if ok else 'FAIL'}",
                "pass" if ok else "fail",
            )
            for k, ok in assy_gates.items()
        )
        assy_svg = _render_assembly_flat_svg(eff_assy)
        assy_html = (
            '<section class="panel"><div class="sec-head">'
            '<h2>2-Part Matched Enclosure Assembly &amp; Flat Patterns</h2>'
            f'{_status_badge("ALL 6 GATES PASS" if eff_assy.get("overall_passed") else "GATE FAILURE", "pass" if eff_assy.get("overall_passed") else "fail")}'
            '</div>'
            f'<p class="kpi-line">{gate_badges}</p>'
            f'<div class="svg-stage">{assy_svg}</div>'
            '</section>'
        )

    # Build 1D Tolerance Stack-Up section (when supplied)
    tol_html = ""
    if eff_tol:
        tol_passed = bool(eff_tol.get("passed", True))
        tol_badge = _status_badge(
            f"TOLERANCE PASS ({eff_tol.get('pass_criterion', 'wc').upper()})"
            if tol_passed
            else f"TOLERANCE OVERFLOW ({int(eff_tol.get('failed_count', 0))} FAIL)",
            "pass" if tol_passed else "fail",
        )
        tol_svg = _render_tolerance_svg(eff_tol)
        tol_rows = []
        for lp in eff_tol.get("loops") or []:
            wc = lp.get("worst_case") or {}
            rss = lp.get("rss") or {}
            mrss = lp.get("modified_rss") or {}
            cap = lp.get("capability") or {}
            drv = lp.get("top_driver") or {}
            drv_txt = (
                f"{drv.get('name', '-')} ({_fmt_num(drv.get('rss_variance_share_pct'), 1, '%')})"
                if drv
                else "-"
            )
            tol_rows.append(
                f"<tr><td><code>{_esc(lp.get('loop_id', ''))}</code><br><span class=\"muted-note\">{_esc(lp.get('title', ''))}</span></td>"
                f"<td class=\"num\">{_fmt_num(lp.get('nominal_gap_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(wc.get('min_mm'), 3)} .. {_fmt_num(wc.get('max_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(rss.get('min_mm'), 3)} .. {_fmt_num(rss.get('max_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(mrss.get('min_mm'), 3)} .. {_fmt_num(mrss.get('max_mm'), 3)}</td>"
                f"<td class=\"num\">{_fmt_num(cap.get('cpk'), 2)} / {_fmt_num(cap.get('defect_ppm'), 0)} ppm</td>"
                f"<td>{_esc(drv_txt)}</td>"
                f"<td>{_status_badge('PASS' if lp.get('passed') else 'FAIL', 'pass' if lp.get('passed') else 'fail')}</td></tr>"
            )
        recs = eff_tol.get("recommendations") or []
        rec_html = (
            "<ul class=\"muted-note\">"
            + "".join(f"<li>{_esc(r)}</li>" for r in recs)
            + "</ul>"
            if recs
            else '<p class="muted-note">All tolerance loops clear Worst-Case, RSS 3σ, and Modified-RSS targets.</p>'
        )
        tol_html = (
            '<section class="panel"><div class="sec-head">'
            '<h2>1D Worst-Case &amp; RSS Tolerance Stack-Up Audit</h2>'
            f'{tol_badge}</div>'
            f'<p class="kpi-line">Loops: <strong>{int(eff_tol.get("loop_count", 0))}</strong> · '
            f'Criterion: <code>{_esc(eff_tol.get("pass_criterion", "worst_case"))}</code> · '
            f'Worst Margin: <strong>{_fmt_num(eff_tol.get("worst_margin_mm"), 3, " mm")}</strong> · '
            f'Min Cpk: <strong>{_fmt_num(eff_tol.get("min_cpk"), 2)}</strong> · '
            f'Max Defect Rate: <strong>{_fmt_num(eff_tol.get("max_defect_ppm"), 1, " ppm")}</strong></p>'
            f'<div class="svg-stage" style="margin-bottom:12px;">{tol_svg}</div>'
            '<table><thead><tr><th>Loop</th><th class="num">Nom (mm)</th><th class="num">Worst-Case</th>'
            '<th class="num">RSS (±3σ)</th><th class="num">Mod-RSS</th><th class="num">Cpk / PPM</th>'
            '<th>Top Variance Driver</th><th>Gate</th></tr></thead>'
            f'<tbody>{"".join(tol_rows)}</tbody></table>'
            f'{rec_html}</section>'
        )

    # Build BOM table
    bom_badge = (
        _status_badge(
            "BOM PASS" if eff_bom_audit.get("passed") else "BOM FAIL",
            "pass" if eff_bom_audit.get("passed") else "fail",
        )
        if eff_bom_audit
        else _status_badge("EMPTY", "neutral")
    )
    if eff_bom_rows:
        bom_trs = "".join(
            f"<tr><td class=\"num\">{idx}</td>"
            f"<td><code>{_esc(r.get('PartNo', ''))}</code></td>"
            f"<td>{_esc(r.get('Description', r.get('Desc', r.get('PartName', '-'))))}</td>"
            f"<td>{_esc(r.get('Material', ''))}</td>"
            f"<td class=\"num\">{_esc(r.get('Qty', ''))}</td></tr>"
            for idx, r in enumerate(eff_bom_rows, start=1)
        )
        bom_table = (
            "<table><thead><tr><th>#</th><th>PartNo</th><th>Description</th><th>Material</th><th>Qty</th></tr></thead>"
            f"<tbody>{bom_trs}</tbody></table>"
        )
    else:
        bom_table = '<p class="muted-note">No BOM rows supplied.</p>'

    timestamp_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    sections = [
        "scorecard",
        "multiview_svg",
        "eda_clearance",
        "sheet_metal_laser",
        "bom_table",
    ]
    if mate_html:
        sections.append("mate_assembly_audit")
    if assy_html:
        sections.append("enclosure_assembly_flat_patterns")
    if tol_html:
        sections.append("tolerance_stackup")

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} — {_esc(resolved_part)}</title>
<style>
  :root {{
    --bg: #f4f5f7;
    --surface: #ffffff;
    --ink: #111827;
    --ink-sub: #4b5563;
    --line: #d1d5db;
    --accent: #0f4c81;
    --signal: #b91c1c;
    --pass-bg: #ecfdf5;
    --pass-ink: #065f46;
    --pass-bd: #a7f3d0;
    --warn-bg: #fffbeb;
    --warn-ink: #92400e;
    --warn-bd: #fde68a;
    --fail-bg: #fef2f2;
    --fail-ink: #991b1b;
    --fail-bd: #fecaca;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    font-size: 13.5px;
    line-height: 1.5;
  }}
  .sheet {{
    max-width: 1120px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }}
  .header-band {{
    background: #111827;
    color: #f9fafb;
    padding: 20px 24px;
    border-top: 4px solid var(--accent);
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 16px;
    flex-wrap: wrap;
  }}
  .header-band h1 {{
    margin: 4px 0 6px;
    font-size: 20px;
    letter-spacing: -0.01em;
    font-weight: 700;
  }}
  .eyebrow {{
    font-family: var(--mono);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #93c5fd;
  }}
  .meta-line {{
    font-family: var(--mono);
    font-size: 12px;
    color: #d1d5db;
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--line);
    padding: 18px 20px;
  }}
  .sec-head {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid var(--line);
    padding-bottom: 8px;
    margin-bottom: 14px;
  }}
  h2 {{
    margin: 0;
    font-size: 14px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--ink);
  }}
  h3 {{
    margin: 0 0 10px;
    font-size: 13px;
    font-weight: 600;
    color: var(--accent);
  }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 10px;
    margin-bottom: 14px;
  }}
  .kpi {{
    border: 1px solid #e5e7eb;
    background: #f9fafb;
    padding: 10px 12px;
  }}
  .kpi-label {{
    font-family: var(--mono);
    font-size: 10.5px;
    text-transform: uppercase;
    color: var(--ink-sub);
  }}
  .kpi-val {{
    font-family: var(--mono);
    font-size: 15px;
    font-weight: 700;
    margin-top: 2px;
    font-variant-numeric: tabular-nums;
  }}
  .grid-2 {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
    gap: 14px;
  }}
  .subcard {{
    border: 1px solid #e5e7eb;
    padding: 12px;
    background: #fcfcfd;
  }}
  .svg-stage {{
    width: 100%;
    overflow-x: auto;
  }}
  .cad-svg {{
    width: 100%;
    height: auto;
    display: block;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
  }}
  th, td {{
    border-bottom: 1px solid #e5e7eb;
    padding: 7px 8px;
    text-align: left;
    vertical-align: top;
  }}
  th {{
    background: #f8fafc;
    font-family: var(--mono);
    font-size: 11px;
    text-transform: uppercase;
    color: #374151;
    border-top: 1px solid #e5e7eb;
  }}
  td.num, th.num {{
    text-align: right;
    font-family: var(--mono);
    font-variant-numeric: tabular-nums;
  }}
  code {{
    font-family: var(--mono);
    font-size: 11.5px;
    background: #f3f4f6;
    padding: 1px 4px;
    border: 1px solid #e5e7eb;
  }}
  .badge {{
    display: inline-block;
    font-family: var(--mono);
    font-size: 11px;
    font-weight: 700;
    padding: 2px 8px;
    border: 1px solid var(--line);
    background: #f3f4f6;
    color: #374151;
    letter-spacing: 0.03em;
  }}
  .badge-pass {{ background: var(--pass-bg); color: var(--pass-ink); border-color: var(--pass-bd); }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-ink); border-color: var(--warn-bd); }}
  .badge-fail {{ background: var(--fail-bg); color: var(--fail-ink); border-color: var(--fail-bd); }}
  .kpi-line {{ margin: 10px 0 4px; font-size: 12.5px; color: var(--ink-sub); }}
  .muted-note {{ margin: 4px 0; color: var(--ink-sub); font-size: 12.5px; }}
  footer {{
    font-family: var(--mono);
    font-size: 11px;
    color: var(--ink-sub);
    display: flex;
    justify-content: space-between;
    padding: 4px 2px;
  }}
  @media print {{
    body {{ background: #ffffff; padding: 0; }}
    .panel {{ break-inside: avoid; }}
  }}
</style>
</head>
<body>
<div class="sheet">
  <header class="header-band">
    <div>
      <div class="eyebrow">agent-solidworks-flow · Swiss Engineering Metrology Dossier</div>
      <h1>{_esc(title)}</h1>
      <div class="meta-line">PART: {_esc(resolved_part)} · MATERIAL: {_esc(resolved_material)} · GENERATED: {_esc(timestamp_utc)}</div>
    </div>
    <div>{_status_badge("RELEASE READY" if overall_passed else "ACTION REQUIRED", "pass" if overall_passed else "fail")}</div>
  </header>

  <section class="panel">
    <div class="sec-head">
      <h2>Mass, Bounding Box &amp; DFM Scorecard</h2>
      {dfm_badge}
    </div>
    <div class="kpi-grid">
      <div class="kpi"><div class="kpi-label">Mass</div><div class="kpi-val">{_fmt_num(display_mass_kg, 4, ' kg')}</div></div>
      <div class="kpi"><div class="kpi-label">Volume</div><div class="kpi-val">{_fmt_num(display_vol_mm3, 1, ' mm³')}</div></div>
      <div class="kpi"><div class="kpi-label">Bounding Box (mm)</div><div class="kpi-val">{_fmt_num(size_mm[0], 1)} × {_fmt_num(size_mm[1], 1)} × {_fmt_num(size_mm[2], 1)}</div></div>
      <div class="kpi"><div class="kpi-label">Surface Area</div><div class="kpi-val">{_fmt_num(mp.get('surface_area_mm2'), 1, ' mm²')}</div></div>
      <div class="kpi"><div class="kpi-label">Center of Mass (mm)</div><div class="kpi-val">({_fmt_num(com[0], 1)}, {_fmt_num(com[1], 1)}, {_fmt_num(com[2], 1)})</div></div>
      <div class="kpi"><div class="kpi-label">Features</div><div class="kpi-val">{int((eff_snap or {}).get('feature_count', 0))}</div></div>
    </div>
    <p class="kpi-line">{dfm_meta}</p>
    {dfm_table}
  </section>

  <section class="panel">
    <div class="sec-head">
      <h2>Multi-View Geometry Preview (Top · Front · Isometric)</h2>
      {_status_badge("INLINE VECTOR SVG", "neutral")}
    </div>
    <div class="svg-stage">
      {svg_block}
    </div>
  </section>

  {assy_html}

  <section class="panel">
    {eda_html}
  </section>

  {tol_html}

  <section class="panel">
    {sm_html}
  </section>

  {mate_html}

  <section class="panel">
    <div class="sec-head">
      <h2>Bill of Materials &amp; Consistency Audit</h2>
      {bom_badge}
    </div>
    {bom_table}
  </section>

  <footer>
    <span>agent-solidworks-flow v{_esc(__version__)} · Offline Self-Contained HTML+SVG</span>
    <span>Zero-CDN · Zero External Assets</span>
  </footer>
</div>
</body>
</html>
"""

    written_path: str | None = None
    if out_path is not None:
        out_p = Path(out_path).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(html_doc, encoding="utf-8")
        written_path = str(out_p)

    return {
        "title": title,
        "part_name": resolved_part,
        "material": resolved_material,
        "overall_passed": overall_passed,
        "out_path": written_path,
        "bytes": len(html_doc.encode("utf-8")),
        "sections": sections,
        "html": html_doc,
    }
