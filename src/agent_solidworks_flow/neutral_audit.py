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

    # Orientation-invariant sorted bbox dimensions (rounded to 0.5mm bucket) + topology signature
    sorted_dims = sorted([bbox.dx, bbox.dy, bbox.dz]) if bbox else [0.0, 0.0, 0.0]
    dim_bucket = [round(d * 2.0) / 2.0 for d in sorted_dims]
    fp_payload = (
        f"dims={dim_bucket}|brep={entities.get('MANIFOLD_SOLID_BREP', 0)}|"
        f"faces={entities.get('ADVANCED_FACE', 0)}|cyl={entities.get('CYLINDRICAL_SURFACE', 0)}|"
        f"circles={len(circle_radii)}"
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
