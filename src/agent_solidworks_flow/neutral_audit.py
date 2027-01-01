"""Headless zero-dependency STEP (ISO-10303-21) & DXF neutral CAD auditor and deduplicator.

Enables batch geometric analysis, bounding-box extraction, geometry fingerprinting for
duplicate part detection, and laser-cutting DXF perimeter/pierce profiling without opening
SolidWorks GUI.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .protocol import BoundingBox

_STEP_SCHEMA_RE = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.IGNORECASE)
_STEP_PRODUCT_RE = re.compile(r"PRODUCT\s*\(\s*'([^']*)'", re.IGNORECASE)
_STEP_ENTITY_RE = re.compile(r"#\d+\s*=\s*([A-Z0-9_]+)\s*\(")
_STEP_POINT_RE = re.compile(
    r"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*\)"
)
_STEP_CIRCLE_RE = re.compile(
    r"CIRCLE\s*\(\s*'[^']*'\s*,\s*#\d+\s*,\s*([-+0-9.eE]+)\s*\)"
)
_STEP_POINT_MAP_RE = re.compile(
    r"#(\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*\)"
)
_STEP_AXIS_MAP_RE = re.compile(
    r"#(\d+)\s*=\s*AXIS2_PLACEMENT_3D\s*\(\s*'[^']*'\s*,\s*#(\d+)"
)
_STEP_CIRCLE_REF_RE = re.compile(
    r"CIRCLE\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*,\s*([-+0-9.eE]+)\s*\)"
)


def _round_half_mm(val: float) -> float:
    return round(val * 2.0) / 2.0


def extract_hole_pattern_signature(step_text: str) -> dict[str, Any]:
    """Compute a translation/rotation-invariant hole-pattern signature from STEP CIRCLE centers.

    Resolves CIRCLE -> AXIS2_PLACEMENT_3D -> CARTESIAN_POINT so two plates with identical outer
    bounding boxes but shifted hole spacings receive distinct signatures and are never merged.
    """
    points: dict[str, tuple[float, float, float]] = {
        m.group(1): (float(m.group(2)), float(m.group(3)), float(m.group(4)))
        for m in _STEP_POINT_MAP_RE.finditer(step_text)
    }
    axis_to_pt: dict[str, str] = {
        m.group(1): m.group(2)
        for m in _STEP_AXIS_MAP_RE.finditer(step_text)
    }
    unique_holes: set[tuple[float, float, float, float]] = set()
    for m in _STEP_CIRCLE_REF_RE.finditer(step_text):
        axis_id = m.group(1)
        radius = float(m.group(2))
        pt_id = axis_to_pt.get(axis_id)
        if pt_id is None or pt_id not in points:
            continue
        x, y, z = points[pt_id]
        unique_holes.add((_round_half_mm(x), _round_half_mm(y), _round_half_mm(z), _round_half_mm(radius)))

    holes = sorted(unique_holes)
    radii_bucket = sorted(h[3] for h in holes)
    distances: list[float] = []
    for i in range(len(holes)):
        x1, y1, z1, _ = holes[i]
        for j in range(i + 1, len(holes)):
            x2, y2, z2, _ = holes[j]
            dist = math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2 + (z2 - z1) ** 2)
            distances.append(_round_half_mm(dist))
    distances.sort()
    payload = f"holes={len(holes)}|radii={radii_bucket}|dists={distances}"
    sig = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16] if holes else "NO_HOLES"
    return {
        "hole_count": len(holes),
        "hole_radii_mm": radii_bucket[:32],
        "hole_center_distances_mm": distances[:64],
        "hole_pattern_signature": sig,
    }


def audit_step_file(path: str | Path) -> dict[str, Any]:
    """Parse an ISO-10303-21 STEP file to extract schema, topology counts, bbox, and fingerprint."""
    p = Path(path).resolve()
    text = p.read_text(encoding="utf-8", errors="ignore")
    if "ISO-10303-21" not in text[:512]:
        raise ValueError(f"File is not a valid ISO-10303-21 STEP file: {p}")

    schema_m = _STEP_SCHEMA_RE.search(text)
    product_m = _STEP_PRODUCT_RE.search(text)
    entities = Counter(_STEP_ENTITY_RE.findall(text))

    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for mx, my, mz in _STEP_POINT_RE.findall(text):
        xs.append(float(mx))
        ys.append(float(my))
        zs.append(float(mz))

    bbox: BoundingBox | None = None
    if xs:
        bbox = BoundingBox(min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

    circle_radii = sorted(round(float(r), 3) for r in _STEP_CIRCLE_RE.findall(text))

    # Orientation-invariant sorted bbox dimensions (rounded to 0.5mm bucket) + topology + hole-pattern signature
    hole_info = extract_hole_pattern_signature(text)
    sorted_dims = sorted([bbox.dx, bbox.dy, bbox.dz]) if bbox else [0.0, 0.0, 0.0]
    dim_bucket = [_round_half_mm(d) for d in sorted_dims]
    fp_payload = (
        f"dims={dim_bucket}|brep={entities.get('MANIFOLD_SOLID_BREP', 0)}|"
        f"faces={entities.get('ADVANCED_FACE', 0)}|cyl={entities.get('CYLINDRICAL_SURFACE', 0)}|"
        f"circles={len(circle_radii)}|hole_sig={hole_info['hole_pattern_signature']}"
    )
    geo_fingerprint = hashlib.sha256(fp_payload.encode("utf-8")).hexdigest()[:16]

    return {
        "path": str(p),
        "name": p.name,
        "schema": schema_m.group(1) if schema_m else "UNKNOWN",
        "product_name": product_m.group(1) if product_m else p.stem,
        "size_bytes": p.stat().st_size,
        "point_count": len(xs),
        "solid_brep_count": entities.get("MANIFOLD_SOLID_BREP", 0),
        "advanced_face_count": entities.get("ADVANCED_FACE", 0),
        "cylindrical_surface_count": entities.get("CYLINDRICAL_SURFACE", 0),
        "plane_count": entities.get("PLANE", 0),
        "circle_radii_mm": circle_radii[:32],
        "hole_count": hole_info["hole_count"],
        "hole_center_distances_mm": hole_info["hole_center_distances_mm"],
        "hole_pattern_signature": hole_info["hole_pattern_signature"],
        "bbox": bbox.to_dict() if bbox else None,
        "sorted_size_mm": [round(v, 3) for v in sorted_dims],
        "geometry_fingerprint": geo_fingerprint,
        "top_entities": dict(entities.most_common(10)),
    }


def dedup_step_directory(root_dir: str | Path, *, recursive: bool = True) -> dict[str, Any]:
    """Find geometrically identical or near-identical STEP parts (duplicate part-number detection)."""
    root = Path(root_dir).resolve()
    pattern = "**/*" if recursive else "*"
    audited: list[dict[str, Any]] = []
    groups: dict[str, list[dict[str, Any]]] = {}

    for p in sorted(root.glob(pattern)):
        if p.is_file() and p.suffix.lower() in (".step", ".stp"):
            rec = audit_step_file(p)
            audited.append(rec)
            groups.setdefault(rec["geometry_fingerprint"], []).append(rec)

    dup_clusters = [
        {
            "geometry_fingerprint": fp,
            "sorted_size_mm": items[0]["sorted_size_mm"],
            "count": len(items),
            "files": [i["path"] for i in items],
        }
        for fp, items in groups.items()
        if len(items) > 1
    ]

    return {
        "root_dir": str(root),
        "total_step_files": len(audited),
        "duplicate_cluster_count": len(dup_clusters),
        "duplicate_clusters": dup_clusters,
        "files": audited,
    }


def audit_dxf_file(path: str | Path) -> dict[str, Any]:
    """Parse an ASCII DXF file to extract 2D sheet bbox, cut perimeter, pierce count, and layers."""
    p = Path(path).resolve()
    lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()]
    pairs: list[tuple[int, str]] = []
    idx = 0
    while idx + 1 < len(lines):
        try:
            code = int(lines[idx])
        except ValueError:
            idx += 1
            continue
        pairs.append((code, lines[idx + 1]))
        idx += 2

    in_entities = False
    current_type: str | None = None
    current_data: list[tuple[int, str]] = []
    entities_raw: list[tuple[str, list[tuple[int, str]]]] = []

    for code, val in pairs:
        if code == 2 and val.upper() == "ENTITIES":
            in_entities = True
            continue
        if in_entities and code == 0 and val.upper() == "ENDSEC":
            if current_type:
                entities_raw.append((current_type, current_data))
                current_type = None
                current_data = []
            in_entities = False
            continue
        if not in_entities:
            continue
        if code == 0:
            if current_type:
                entities_raw.append((current_type, current_data))
            current_type = val.upper()
            current_data = []
        elif current_type:
            current_data.append((code, val))

    xs: list[float] = []
    ys: list[float] = []
    layers: Counter[str] = Counter()
    entity_counts: Counter[str] = Counter()
    total_cut_length_mm = 0.0
    circle_holes: list[float] = []

    for etype, data in entities_raw:
        entity_counts[etype] += 1
        dmap: dict[int, list[str]] = {}
        for c, v in data:
            dmap.setdefault(c, []).append(v)
        layer = dmap.get(8, ["0"])[0]
        layers[layer] += 1

        if etype == "LINE":
            x1 = float(dmap.get(10, ["0"])[0])
            y1 = float(dmap.get(20, ["0"])[0])
            x2 = float(dmap.get(11, ["0"])[0])
            y2 = float(dmap.get(21, ["0"])[0])
            xs.extend([x1, x2])
            ys.extend([y1, y2])
            total_cut_length_mm += math.hypot(x2 - x1, y2 - y1)

        elif etype == "CIRCLE":
            cx = float(dmap.get(10, ["0"])[0])
            cy = float(dmap.get(20, ["0"])[0])
            r = float(dmap.get(40, ["0"])[0])
            xs.extend([cx - r, cx + r])
            ys.extend([cy - r, cy + r])
            total_cut_length_mm += 2.0 * math.pi * r
            circle_holes.append(round(2.0 * r, 3))

        elif etype == "ARC":
            cx = float(dmap.get(10, ["0"])[0])
            cy = float(dmap.get(20, ["0"])[0])
            r = float(dmap.get(40, ["0"])[0])
            a1 = float(dmap.get(50, ["0"])[0])
            a2 = float(dmap.get(51, ["0"])[0])
            sweep = (a2 - a1) % 360.0
            if sweep == 0:
                sweep = 360.0
            xs.extend([cx - r, cx + r])
            ys.extend([cy - r, cy + r])
            total_cut_length_mm += r * math.radians(sweep)

        elif etype == "LWPOLYLINE":
            pxs = [float(v) for v in dmap.get(10, [])]
            pys = [float(v) for v in dmap.get(20, [])]
            closed = (int(dmap.get(70, ["0"])[0]) & 1) == 1
            xs.extend(pxs)
            ys.extend(pys)
            for i in range(min(len(pxs), len(pys)) - 1):
                total_cut_length_mm += math.hypot(pxs[i + 1] - pxs[i], pys[i + 1] - pys[i])
            if closed and len(pxs) >= 2 and len(pys) >= 2:
                total_cut_length_mm += math.hypot(pxs[0] - pxs[-1], pys[0] - pys[-1])

    width_mm = round(max(xs) - min(xs), 3) if xs else 0.0
    height_mm = round(max(ys) - min(ys), 3) if ys else 0.0
    bbox_area_mm2 = round(width_mm * height_mm, 2)
    # Estimate laser pierces: 1 outer contour + internal circle holes
    estimated_pierces = (1 if entity_counts else 0) + len(circle_holes)

    return {
        "path": str(p),
        "name": p.name,
        "size_bytes": p.stat().st_size,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "bbox_area_mm2": bbox_area_mm2,
        "total_cut_length_mm": round(total_cut_length_mm, 3),
        "estimated_pierces": estimated_pierces,
        "circle_hole_diameters_mm": sorted(circle_holes),
        "entity_counts": dict(entity_counts),
        "layers": dict(layers),
    }


def audit_assembly_clearance(
    step_paths: Sequence[str | Path],
    *,
    min_clearance_mm: float = 0.5,
) -> dict[str, Any]:
    """Run offline pairwise STEP AABB interference and clearance verification across parts."""
    if not step_paths:
        raise ValueError("step_paths must contain at least one STEP file path.")
    if min_clearance_mm < 0.0:
        raise ValueError(f"min_clearance_mm must be >= 0, got {min_clearance_mm}.")

    audited_parts: list[dict[str, Any]] = []
    boxes: list[tuple[float, float, float, float, float, float]] = []
    for raw_path in step_paths:
        rec = audit_step_file(raw_path)
        bbox_dict = rec.get("bbox")
        if not bbox_dict:
            raise ValueError(f"STEP file has no bounding-box geometry: {rec['path']}")
        bmin = bbox_dict["min"]
        bmax = bbox_dict["max"]
        boxes.append((float(bmin[0]), float(bmin[1]), float(bmin[2]), float(bmax[0]), float(bmax[1]), float(bmax[2])))
        audited_parts.append(
            {
                "name": rec["name"],
                "path": rec["path"],
                "product_name": rec["product_name"],
                "bbox": bbox_dict,
            }
        )

    overall_bbox = BoundingBox(
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        min(b[2] for b in boxes),
        max(b[3] for b in boxes),
        max(b[4] for b in boxes),
        max(b[5] for b in boxes),
    )

    pairs: list[dict[str, Any]] = []
    counts = {"INTERFERENCE": 0, "TIGHT_CLEARANCE": 0, "CLEAR": 0}
    eps = 1e-6

    for i in range(len(boxes)):
        ax1, ay1, az1, ax2, ay2, az2 = boxes[i]
        for j in range(i + 1, len(boxes)):
            bx1, by1, bz1, bx2, by2, bz2 = boxes[j]
            ov_x = min(ax2, bx2) - max(ax1, bx1)
            ov_y = min(ay2, by2) - max(ay1, by1)
            ov_z = min(az2, bz2) - max(az1, bz1)

            gap_x = max(0.0, max(ax1 - bx2, bx1 - ax2))
            gap_y = max(0.0, max(ay1 - by2, by1 - ay2))
            gap_z = max(0.0, max(az1 - bz2, bz1 - az2))

            if ov_x > eps and ov_y > eps and ov_z > eps:
                status = "INTERFERENCE"
                overlap_vol = ov_x * ov_y * ov_z
                clearance_mm = -min(ov_x, ov_y, ov_z)
            else:
                overlap_vol = 0.0
                clearance_mm = math.sqrt(gap_x**2 + gap_y**2 + gap_z**2)
                status = "TIGHT_CLEARANCE" if clearance_mm < min_clearance_mm else "CLEAR"

            counts[status] += 1
            pairs.append(
                {
                    "part_a": audited_parts[i]["name"],
                    "part_b": audited_parts[j]["name"],
                    "part_a_path": audited_parts[i]["path"],
                    "part_b_path": audited_parts[j]["path"],
                    "status": status,
                    "clearance_mm": round(clearance_mm, 4),
                    "overlap_volume_mm3": round(overlap_vol, 4),
                    "axis_gaps_mm": [round(gap_x, 4), round(gap_y, 4), round(gap_z, 4)],
                }
            )

    min_observed = min((p["clearance_mm"] for p in pairs), default=None)
    return {
        "part_count": len(audited_parts),
        "pair_count": len(pairs),
        "min_clearance_mm": min_clearance_mm,
        "min_observed_clearance_mm": min_observed,
        "passed": counts["INTERFERENCE"] == 0,
        "assembly_bbox": overall_bbox.to_dict(),
        "counts": counts,
        "interference_count": counts["INTERFERENCE"],
        "tight_clearance_count": counts["TIGHT_CLEARANCE"],
        "clear_count": counts["CLEAR"],
        "parts": audited_parts,
        "pairs": pairs,
    }


def _is_missing_bom_value(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        stripped = val.strip()
        return not stripped or stripped.lower() in ("unknown", "tbd", "none", "n/a")
    return False


def audit_bom_consistency(
    bom_rows: Sequence[dict[str, Any]],
    *,
    required_fields: tuple[str, ...] = ("PartNo", "Material", "Qty"),
) -> dict[str, Any]:
    """Audit BOM rows for missing fields, conflicting duplicate PartNo metadata, and Qty <= 0."""
    if not isinstance(bom_rows, Sequence) or isinstance(bom_rows, (str, bytes)):
        raise ValueError("bom_rows must be a sequence of BOM row objects.")

    issues: list[dict[str, Any]] = []
    by_part: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    missing_count = 0
    invalid_qty_count = 0
    conflict_count = 0

    for idx, row in enumerate(bom_rows, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"BOM row #{idx} must be a dict, got {type(row).__name__}.")
        part_no = str(row.get("PartNo", "")).strip()

        for field_name in required_fields:
            if field_name not in row or _is_missing_bom_value(row[field_name]):
                missing_count += 1
                issues.append(
                    {
                        "type": "MISSING_FIELD",
                        "severity": "error",
                        "row_index": idx,
                        "part_no": part_no,
                        "field": field_name,
                        "message": f"Row #{idx} ({part_no or 'UNKNOWN'}) is missing required field '{field_name}'.",
                    }
                )

        if "Qty" in row and not _is_missing_bom_value(row["Qty"]):
            raw_qty = row["Qty"]
            qty_ok = False
            qty_num = 0.0
            if not isinstance(raw_qty, bool):
                try:
                    qty_num = float(raw_qty)
                    qty_ok = math.isfinite(qty_num) and qty_num > 0.0
                except (TypeError, ValueError):
                    qty_ok = False
            if not qty_ok:
                invalid_qty_count += 1
                issues.append(
                    {
                        "type": "INVALID_QTY",
                        "severity": "error",
                        "row_index": idx,
                        "part_no": part_no,
                        "field": "Qty",
                        "value": raw_qty,
                        "message": f"Row #{idx} ({part_no or 'UNKNOWN'}) has invalid Qty={raw_qty!r}; must be > 0.",
                    }
                )

        if part_no and not _is_missing_bom_value(part_no):
            by_part.setdefault(part_no, []).append((idx, row))

    unmerged_duplicates: list[str] = []
    desc_fields = ("Description", "Desc", "PartName", "Name", "Spec")
    for part_no, entries in sorted(by_part.items()):
        if len(entries) <= 1:
            continue
        unmerged_duplicates.append(part_no)
        row_indices = [r_idx for r_idx, _ in entries]
        materials = {
            str(r.get("Material", "")).strip()
            for _, r in entries
            if "Material" in r and not _is_missing_bom_value(r.get("Material"))
        }
        if len(materials) > 1:
            conflict_count += 1
            issues.append(
                {
                    "type": "CONFLICTING_DUPLICATE",
                    "severity": "error",
                    "row_indices": row_indices,
                    "part_no": part_no,
                    "field": "Material",
                    "values": sorted(materials),
                    "message": (
                        f"Duplicate PartNo '{part_no}' (rows {row_indices}) has conflicting Material values: "
                        f"{sorted(materials)}."
                    ),
                }
            )
        for df in desc_fields:
            vals = {
                str(r.get(df, "")).strip()
                for _, r in entries
                if df in r and not _is_missing_bom_value(r.get(df))
            }
            if len(vals) > 1:
                conflict_count += 1
                issues.append(
                    {
                        "type": "CONFLICTING_DUPLICATE",
                        "severity": "error",
                        "row_indices": row_indices,
                        "part_no": part_no,
                        "field": df,
                        "values": sorted(vals),
                        "message": (
                            f"Duplicate PartNo '{part_no}' (rows {row_indices}) has conflicting {df} values: "
                            f"{sorted(vals)}."
                        ),
                    }
                )

    return {
        "total_rows": len(bom_rows),
        "unique_part_count": len(by_part),
        "passed": len(issues) == 0,
        "issue_count": len(issues),
        "missing_field_count": missing_count,
        "invalid_qty_count": invalid_qty_count,
        "conflicting_duplicate_count": conflict_count,
        "unmerged_duplicate_part_nos": unmerged_duplicates,
        "issues": issues,
    }
