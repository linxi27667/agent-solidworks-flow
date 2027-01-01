"""Offline sheet-metal DXF manufacturability (DFM) & process-routing auditor.

Pure Python standard-library core with optional ``ezdxf`` accelerator. Evaluates 2D
sheet-metal DXF profiles against universal industrial cutting standards:

1. Unclosed cut contours & micro-gaps between dangling endpoints (``DXF-DFM-OPEN-GAP``,
   ``DXF-DFM-OPEN-CONTOUR``).
2. Duplicate & partially collinear overlapping segments / duplicate circles
   (``DXF-DFM-OVERLAP-LINE``, ``DXF-DFM-DUP-CIRCLE``) that trigger double laser burns.
3. Minimum hole diameter relative to sheet thickness ``d/t`` (``DXF-DFM-MIN-HOLE``).
4. Hole-to-outer-edge web margin redline (``DXF-DFM-HOLE-EDGE``).
5. Hole-to-hole web ligament spacing redline (``DXF-DFM-HOLE-SPACING``).
6. Sheet-thickness & material thermal-cutting process routing advisory
   (fiber laser / high-power laser / HD plasma / oxy-fuel flame / waterjet).
7. Synthetic DXF test-fixture generator & zero-CDN self-contained HTML+SVG DFM report.
"""

from __future__ import annotations

import html
import importlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .sheet_metal import resolve_sheet_metal_material

DXF_DFM_FIXTURE_PRESETS: tuple[str, ...] = (
    "clean",
    "micro_gap",
    "overlapping_lines",
    "small_holes_and_margins",
    "thick_flame_plate",
    "kitchen_sink",
)

DEFAULT_NON_CUT_LAYER_TOKENS: tuple[str, ...] = (
    "BEND",
    "DIM",
    "TEXT",
    "TITLE",
    "DEFPOINT",
    "CENTER",
    "ANNOT",
    "FRAME",
    "BORDER",
    "NOTE",
    "ETCH",
    "MARK",
    "ENGRAV",
    "HATCH",
)


@dataclass(slots=True)
class DxfDfmFinding:
    """Single deterministic sheet-metal DXF DFM finding."""

    rule_id: str
    severity: str  # "error" | "warning" | "info"
    category: str
    title: str
    message: str
    suggestion: str
    layer: str = "0"
    location_mm: list[float] | None = None
    measured: float | None = None
    threshold: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_non_cut_layer(
    layer: str,
    *,
    cut_layers: set[str] | None = None,
    ignore_layers: set[str] | None = None,
) -> bool:
    norm = layer.strip().upper()
    if cut_layers is not None:
        return norm not in cut_layers
    if ignore_layers is not None and norm in ignore_layers:
        return True
    return any(tok in norm for tok in DEFAULT_NON_CUT_LAYER_TOKENS)


def classify_thermal_cutting_process(
    thickness_mm: float,
    material: str = "Q235B",
) -> dict[str, Any]:
    """Classify recommended thermal/mechanical cutting process by material family & thickness.

    Follows universal sheet-metal fabrication practice for fiber laser, HD plasma,
    oxy-fuel flame, and abrasive waterjet routing.
    """
    t = float(thickness_mm)
    if not math.isfinite(t) or t <= 0.0:
        raise ValueError(f"'thickness_mm' must be > 0, got {thickness_mm!r}.")

    mat = resolve_sheet_metal_material(material)
    cat = mat.category
    advisories: list[str] = []
    severity = "info"

    if cat in ("carbon_steel", "hsla_steel"):
        if t <= 3.0:
            route = "fiber_laser_thin"
            label = "Fiber Laser (High-Speed N2 / Compressed Air)"
            assist_gas = "N2 / Air"
            kerf_mm = 0.15
            min_dt_error = 0.70
            min_dt_warn = 1.00
            iso_tol = "ISO 9013 Range 1 (+/-0.10 mm typical)"
            advisories.append("Thin carbon steel: fiber laser yields burr-free edges and crisp small holes.")
        elif t <= 16.0:
            route = "fiber_laser_standard"
            label = "Fiber Laser (O2 Assist, 3-6 kW)"
            assist_gas = "O2"
            kerf_mm = 0.22 if t <= 8.0 else 0.30
            min_dt_error = 0.70
            min_dt_warn = 1.00
            iso_tol = "ISO 9013 Range 1-2 (+/-0.15 to +/-0.25 mm)"
            advisories.append(
                "Medium-plate carbon steel: fiber laser with O2 assist is optimal; verify lead-in clearance inside small holes."
            )
        elif t <= 25.0:
            route = "laser_or_flame_transition"
            label = "High-Power Fiber Laser (12 kW+ O2) / HD Plasma / Oxy-Fuel Flame Transition"
            assist_gas = "O2"
            kerf_mm = 0.45
            min_dt_error = 0.80
            min_dt_warn = 1.20
            iso_tol = "ISO 9013 Range 2-3 (+/-0.30 to +/-0.50 mm)"
            severity = "warning"
            advisories.append(
                f"Plate thickness {t:g} mm sits in the fiber-laser / oxy-fuel flame crossover band (16-25 mm). "
                "Confirm shop laser wattage (>=12 kW) or split heavy blanks to HD plasma / oxy-fuel flame."
            )
            advisories.append(
                "For precision bolt holes (d < 1.2*t) in thick plate, prefer pilot-mark or post-cut mechanical drilling."
            )
        else:
            route = "oxy_fuel_flame"
            label = "Oxy-Fuel Flame Cutting (or HD Plasma / Waterjet)"
            assist_gas = "O2 + Fuel Gas"
            kerf_mm = 2.50 if t <= 50.0 else 3.50
            min_dt_error = 1.00
            min_dt_warn = 1.50
            iso_tol = "ISO 9013 Range 3-4 (+/-0.60 to +/-1.20 mm, visible bevel taper)"
            severity = "warning"
            advisories.append(
                f"Heavy carbon steel {t:g} mm (>25 mm): route to oxy-fuel flame cutting (or CNC plasma/waterjet) "
                "rather than standard fiber laser; reserve >=2.5 mm kerf and preheat pierce allowance."
            )
            advisories.append(
                "Holes with d < 1.5*t should be mechanically drilled/bored after flame cutting to avoid slag & taper."
            )
    elif cat == "stainless_steel":
        if t <= 12.0:
            route = "fiber_laser_stainless"
            label = "Fiber Laser (High-Pressure N2 Oxide-Free)"
            assist_gas = "N2"
            kerf_mm = 0.18 if t <= 4.0 else 0.28
            min_dt_error = 0.80
            min_dt_warn = 1.00
            iso_tol = "ISO 9013 Range 1-2 (+/-0.15 mm)"
            advisories.append("Stainless steel <=12 mm: N2 fiber laser avoids dark oxide scale on cut edges.")
        elif t <= 25.0:
            route = "high_power_laser_or_plasma"
            label = "High-Power Fiber Laser (12 kW+ N2) or HD Plasma"
            assist_gas = "N2 / Ar-H2 Plasma"
            kerf_mm = 0.50
            min_dt_error = 0.90
            min_dt_warn = 1.25
            iso_tol = "ISO 9013 Range 2-3 (+/-0.35 mm)"
            severity = "warning"
            advisories.append(
                f"Thick stainless steel {t:g} mm: requires high-power N2 laser or HD plasma. "
                "Oxy-fuel flame cutting is incompatible with austenitic stainless steel."
            )
        else:
            route = "hd_plasma_or_waterjet"
            label = "HD Plasma or Abrasive Waterjet"
            assist_gas = "Waterjet / Plasma"
            kerf_mm = 1.20
            min_dt_error = 1.00
            min_dt_warn = 1.50
            iso_tol = "Waterjet +/-0.25 mm | Plasma ISO 9013 Range 3"
            severity = "warning"
            advisories.append(
                f"Heavy stainless steel {t:g} mm (>25 mm): route to abrasive waterjet or HD plasma; "
                "do NOT route to oxy-fuel flame."
            )
    else:  # aluminum
        if t <= 10.0:
            route = "fiber_laser_aluminum"
            label = "Fiber Laser (N2, Anti-Reflection Optics)"
            assist_gas = "N2"
            kerf_mm = 0.18 if t <= 3.0 else 0.28
            min_dt_error = 0.80
            min_dt_warn = 1.00
            iso_tol = "ISO 9013 Range 1-2 (+/-0.15 mm)"
            advisories.append("Aluminum <=10 mm: N2 fiber laser provides clean edges; manage bottom dross on >=6 mm.")
        elif t <= 20.0:
            route = "high_power_laser_or_waterjet"
            label = "High-Power Fiber Laser (N2) / Abrasive Waterjet / CNC Routing"
            assist_gas = "N2 / Waterjet"
            kerf_mm = 0.60
            min_dt_error = 0.90
            min_dt_warn = 1.25
            iso_tol = "Waterjet +/-0.20 mm | CNC +/-0.10 mm"
            severity = "warning"
            advisories.append(
                f"Thick aluminum {t:g} mm (10-20 mm): evaluate waterjet or CNC routing to avoid thermal dross; "
                "oxy-fuel flame is incompatible with aluminum."
            )
        else:
            route = "waterjet_or_cnc"
            label = "Abrasive Waterjet or CNC Milling"
            assist_gas = "Waterjet / Mechanical"
            kerf_mm = 1.10
            min_dt_error = 1.00
            min_dt_warn = 1.50
            iso_tol = "CNC +/-0.08 mm | Waterjet +/-0.25 mm"
            severity = "warning"
            advisories.append(
                f"Heavy aluminum plate {t:g} mm (>20 mm): route to waterjet blanking or CNC milling; "
                "oxy-fuel flame cannot cut aluminum."
            )

    return {
        "material": mat.name,
        "material_category": cat,
        "thickness_mm": round(t, 4),
        "recommended_process": route,
        "process_label": label,
        "assist_gas": assist_gas,
        "estimated_kerf_mm": kerf_mm,
        "tolerance_expectation": iso_tol,
        "min_hole_dt_error": min_dt_error,
        "min_hole_dt_warn": min_dt_warn,
        "advisory_severity": severity,
        "advisories": advisories,
    }


def _bulge_to_arc(
    p1: tuple[float, float],
    p2: tuple[float, float],
    bulge: float,
) -> dict[str, float] | None:
    """Convert an LWPOLYLINE vertex bulge segment into a circular arc dict."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord < 1e-9 or abs(bulge) < 1e-9:
        return None
    theta = 4.0 * math.atan(bulge)
    sin_half = math.sin(abs(theta) / 2.0)
    if sin_half < 1e-9:
        return None
    radius = chord / (2.0 * sin_half)
    mx = (p1[0] + p2[0]) * 0.5
    my = (p1[1] + p2[1]) * 0.5
    # Signed distance from chord midpoint to center along left normal (-dy/chord, dx/chord)
    d = math.sqrt(max(0.0, radius * radius - (chord * 0.5) ** 2))
    sign = 1.0 if bulge > 0.0 else -1.0
    if abs(theta) > math.pi:
        sign = -sign
    cx = mx + sign * (-dy / chord) * d
    cy = my + sign * (dx / chord) * d
    a1 = math.degrees(math.atan2(p1[1] - cy, p1[0] - cx)) % 360.0
    a2 = math.degrees(math.atan2(p2[1] - cy, p2[0] - cx)) % 360.0
    if bulge < 0.0:
        a1, a2 = a2, a1
    return {"cx": cx, "cy": cy, "r": radius, "start_deg": a1, "end_deg": a2}


def _arc_endpoints_and_length(arc: dict[str, Any]) -> tuple[tuple[float, float], tuple[float, float], float]:
    cx, cy, r = float(arc["cx"]), float(arc["cy"]), float(arc["r"])
    a1 = math.radians(float(arc["start_deg"]))
    a2 = math.radians(float(arc["end_deg"]))
    sweep = (float(arc["end_deg"]) - float(arc["start_deg"])) % 360.0
    if sweep <= 1e-9:
        sweep = 360.0
    p1 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
    p2 = (cx + r * math.cos(a2), cy + r * math.sin(a2))
    return p1, p2, r * math.radians(sweep)


def _sample_arc_points(arc: dict[str, Any], steps: int = 16) -> list[tuple[float, float]]:
    cx, cy, r = float(arc["cx"]), float(arc["cy"]), float(arc["r"])
    start = float(arc["start_deg"])
    sweep = (float(arc["end_deg"]) - start) % 360.0
    if sweep <= 1e-9:
        sweep = 360.0
    n = max(4, int(math.ceil(steps * (sweep / 90.0))))
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        ang = math.radians(start + sweep * (i / n))
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _parse_dxf_pure(path: Path) -> dict[str, Any]:
    """Pure-stdlib ASCII DXF entity extractor supporting LINE/CIRCLE/ARC/LWPOLYLINE/POLYLINE."""
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()]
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

    segments: list[dict[str, Any]] = []
    arcs: list[dict[str, Any]] = []
    circles: list[dict[str, Any]] = []
    entity_counts: Counter[str] = Counter()
    layers: Counter[str] = Counter()

    # Handle legacy POLYLINE -> VERTEX* -> SEQEND sequences
    poly_active = False
    poly_layer = "0"
    poly_closed = False
    poly_verts: list[tuple[float, float, float]] = []

    def _emit_poly_verts(verts: list[tuple[float, float, float]], closed: bool, layer: str, etype: str) -> None:
        if len(verts) < 2:
            return
        seg_count = len(verts) if closed else len(verts) - 1
        for i in range(seg_count):
            x1, y1, bulge = verts[i]
            x2, y2, _ = verts[(i + 1) % len(verts)]
            if abs(bulge) > 1e-6:
                arc = _bulge_to_arc((x1, y1), (x2, y2), bulge)
                if arc is not None:
                    arcs.append({**arc, "layer": layer, "entity_type": etype})
                    continue
            segments.append(
                {
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "layer": layer,
                    "entity_type": etype,
                }
            )

    for etype, data in entities_raw:
        if etype == "POLYLINE":
            dmap: dict[int, list[str]] = {}
            for c, v in data:
                dmap.setdefault(c, []).append(v)
            poly_active = True
            poly_layer = dmap.get(8, ["0"])[0]
            poly_closed = (int(float(dmap.get(70, ["0"])[0])) & 1) == 1
            poly_verts = []
            entity_counts[etype] += 1
            layers[poly_layer] += 1
            continue
        if poly_active and etype == "VERTEX":
            dmap = {}
            for c, v in data:
                dmap.setdefault(c, []).append(v)
            vx = float(dmap.get(10, ["0"])[0])
            vy = float(dmap.get(20, ["0"])[0])
            vb = float(dmap.get(42, ["0"])[0])
            poly_verts.append((vx, vy, vb))
            continue
        if poly_active and etype == "SEQEND":
            _emit_poly_verts(poly_verts, poly_closed, poly_layer, "POLYLINE")
            poly_active = False
            poly_verts = []
            continue

        entity_counts[etype] += 1
        dmap = {}
        for c, v in data:
            dmap.setdefault(c, []).append(v)
        layer = dmap.get(8, ["0"])[0]
        layers[layer] += 1

        if etype == "LINE":
            segments.append(
                {
                    "x1": float(dmap.get(10, ["0"])[0]),
                    "y1": float(dmap.get(20, ["0"])[0]),
                    "x2": float(dmap.get(11, ["0"])[0]),
                    "y2": float(dmap.get(21, ["0"])[0]),
                    "layer": layer,
                    "entity_type": "LINE",
                }
            )
        elif etype == "CIRCLE":
            circles.append(
                {
                    "cx": float(dmap.get(10, ["0"])[0]),
                    "cy": float(dmap.get(20, ["0"])[0]),
                    "r": float(dmap.get(40, ["0"])[0]),
                    "layer": layer,
                    "entity_type": "CIRCLE",
                }
            )
        elif etype == "ARC":
            arcs.append(
                {
                    "cx": float(dmap.get(10, ["0"])[0]),
                    "cy": float(dmap.get(20, ["0"])[0]),
                    "r": float(dmap.get(40, ["0"])[0]),
                    "start_deg": float(dmap.get(50, ["0"])[0]),
                    "end_deg": float(dmap.get(51, ["0"])[0]),
                    "layer": layer,
                    "entity_type": "ARC",
                }
            )
        elif etype == "LWPOLYLINE":
            # Parse ordered vertex tuples preserving optional bulge (42) per vertex
            verts: list[tuple[float, float, float]] = []
            cur_x: float | None = None
            cur_y: float | None = None
            cur_b = 0.0
            for c, v in data:
                if c == 10:
                    if cur_x is not None and cur_y is not None:
                        verts.append((cur_x, cur_y, cur_b))
                    cur_x = float(v)
                    cur_y = None
                    cur_b = 0.0
                elif c == 20:
                    cur_y = float(v)
                elif c == 42:
                    cur_b = float(v)
            if cur_x is not None and cur_y is not None:
                verts.append((cur_x, cur_y, cur_b))
            closed = (int(float(dmap.get(70, ["0"])[0])) & 1) == 1
            _emit_poly_verts(verts, closed, layer, "LWPOLYLINE")

    return {
        "parser_backend": "pure",
        "segments": segments,
        "arcs": arcs,
        "circles": circles,
        "entity_counts": dict(entity_counts),
        "layers": dict(layers),
    }


def _parse_dxf_ezdxf(path: Path) -> dict[str, Any]:
    """Parse DXF entities using ``ezdxf`` when installed."""
    ezdxf = importlib.import_module("ezdxf")
    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()

    segments: list[dict[str, Any]] = []
    arcs: list[dict[str, Any]] = []
    circles: list[dict[str, Any]] = []
    entity_counts: Counter[str] = Counter()
    layers: Counter[str] = Counter()

    for ent in msp:
        etype = str(ent.dxftype()).upper()
        layer = str(getattr(ent.dxf, "layer", "0"))
        entity_counts[etype] += 1
        layers[layer] += 1

        if etype == "LINE":
            s = ent.dxf.start
            e = ent.dxf.end
            segments.append(
                {
                    "x1": float(s.x),
                    "y1": float(s.y),
                    "x2": float(e.x),
                    "y2": float(e.y),
                    "layer": layer,
                    "entity_type": "LINE",
                }
            )
        elif etype == "CIRCLE":
            c = ent.dxf.center
            circles.append(
                {
                    "cx": float(c.x),
                    "cy": float(c.y),
                    "r": float(ent.dxf.radius),
                    "layer": layer,
                    "entity_type": "CIRCLE",
                }
            )
        elif etype == "ARC":
            c = ent.dxf.center
            arcs.append(
                {
                    "cx": float(c.x),
                    "cy": float(c.y),
                    "r": float(ent.dxf.radius),
                    "start_deg": float(ent.dxf.start_angle),
                    "end_deg": float(ent.dxf.end_angle),
                    "layer": layer,
                    "entity_type": "ARC",
                }
            )
        elif etype == "LWPOLYLINE":
            pts = list(ent.get_points("xyb"))
            closed = bool(getattr(ent, "closed", False))
            seg_count = len(pts) if closed else max(0, len(pts) - 1)
            for i in range(seg_count):
                x1, y1, bulge = float(pts[i][0]), float(pts[i][1]), float(pts[i][2])
                x2, y2, _ = float(pts[(i + 1) % len(pts)][0]), float(pts[(i + 1) % len(pts)][1]), 0.0
                if abs(bulge) > 1e-6:
                    arc = _bulge_to_arc((x1, y1), (x2, y2), bulge)
                    if arc is not None:
                        arcs.append({**arc, "layer": layer, "entity_type": "LWPOLYLINE"})
                        continue
                segments.append(
                    {
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "layer": layer,
                        "entity_type": "LWPOLYLINE",
                    }
                )
        elif etype == "POLYLINE":
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y), float(getattr(v.dxf, "bulge", 0.0))) for v in ent.vertices]
            closed = bool(getattr(ent, "is_closed", False))
            seg_count = len(pts) if closed else max(0, len(pts) - 1)
            for i in range(seg_count):
                x1, y1, bulge = pts[i]
                x2, y2, _ = pts[(i + 1) % len(pts)]
                if abs(bulge) > 1e-6:
                    arc = _bulge_to_arc((x1, y1), (x2, y2), bulge)
                    if arc is not None:
                        arcs.append({**arc, "layer": layer, "entity_type": "POLYLINE"})
                        continue
                segments.append(
                    {
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "layer": layer,
                        "entity_type": "POLYLINE",
                    }
                )
        elif etype == "SPLINE" and hasattr(ent, "flattening"):
            pts = [(float(p.x), float(p.y)) for p in ent.flattening(0.25)]
            for i in range(max(0, len(pts) - 1)):
                segments.append(
                    {
                        "x1": pts[i][0],
                        "y1": pts[i][1],
                        "x2": pts[i + 1][0],
                        "y2": pts[i + 1][1],
                        "layer": layer,
                        "entity_type": "SPLINE",
                    }
                )

    return {
        "parser_backend": "ezdxf",
        "segments": segments,
        "arcs": arcs,
        "circles": circles,
        "entity_counts": dict(entity_counts),
        "layers": dict(layers),
    }


def parse_dxf_geometry(
    path: str | Path,
    *,
    backend: str = "auto",
    cut_layers: Sequence[str] | None = None,
    ignore_layers: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Parse 2D DXF geometry with ``ezdxf`` (when installed) or pure-Python fallback."""
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"DXF file not found: {p}")
    if backend not in ("auto", "ezdxf", "pure"):
        raise ValueError(f"Unsupported backend '{backend}'; expected 'auto', 'ezdxf', or 'pure'.")

    raw: dict[str, Any]
    if backend == "ezdxf":
        raw = _parse_dxf_ezdxf(p)
    elif backend == "pure":
        raw = _parse_dxf_pure(p)
    else:
        try:
            raw = _parse_dxf_ezdxf(p)
        except ImportError:
            raw = _parse_dxf_pure(p)

    cut_set = {str(x).strip().upper() for x in cut_layers} if cut_layers else None
    ign_set = {str(x).strip().upper() for x in ignore_layers} if ignore_layers else None

    cut_segments: list[dict[str, Any]] = []
    ref_segments: list[dict[str, Any]] = []
    for seg in raw["segments"]:
        if _is_non_cut_layer(seg["layer"], cut_layers=cut_set, ignore_layers=ign_set):
            ref_segments.append(seg)
        else:
            cut_segments.append(seg)

    cut_arcs: list[dict[str, Any]] = []
    ref_arcs: list[dict[str, Any]] = []
    for arc in raw["arcs"]:
        if _is_non_cut_layer(arc["layer"], cut_layers=cut_set, ignore_layers=ign_set):
            ref_arcs.append(arc)
        else:
            cut_arcs.append(arc)

    cut_circles: list[dict[str, Any]] = []
    ref_circles: list[dict[str, Any]] = []
    for cir in raw["circles"]:
        if _is_non_cut_layer(cir["layer"], cut_layers=cut_set, ignore_layers=ign_set):
            ref_circles.append(cir)
        else:
            cut_circles.append(cir)

    return {
        "path": str(p),
        "name": p.name,
        "size_bytes": p.stat().st_size,
        "parser_backend": raw["parser_backend"],
        "entity_counts": raw["entity_counts"],
        "layers": raw["layers"],
        "cut_segments": cut_segments,
        "cut_arcs": cut_arcs,
        "cut_circles": cut_circles,
        "ref_segments": ref_segments,
        "ref_arcs": ref_arcs,
        "ref_circles": ref_circles,
    }


def _point_to_segment_distance(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    vx = x2 - x1
    vy = y2 - y1
    l2 = vx * vx + vy * vy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    proj_x = x1 + t * vx
    proj_y = y1 + t * vy
    return math.hypot(px - proj_x, py - proj_y)


def _segment_collinear_overlap(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    tol_mm: float = 0.05,
    min_overlap_mm: float = 0.1,
) -> dict[str, Any] | None:
    """Detect exact duplicate or partially overlapping collinear 2D line segments."""
    ax1, ay1, ax2, ay2 = float(a["x1"]), float(a["y1"]), float(a["x2"]), float(a["y2"])
    bx1, by1, bx2, by2 = float(b["x1"]), float(b["y1"]), float(b["x2"]), float(b["y2"])
    vax, vay = ax2 - ax1, ay2 - ay1
    vbx, vby = bx2 - bx1, by2 - by1
    la = math.hypot(vax, vay)
    lb = math.hypot(vbx, vby)
    if la < min_overlap_mm or lb < min_overlap_mm:
        return None

    # Quick AABB reject
    if (
        max(ax1, ax2) + tol_mm < min(bx1, bx2)
        or max(bx1, bx2) + tol_mm < min(ax1, ax2)
        or max(ay1, ay2) + tol_mm < min(by1, by2)
        or max(by1, by2) + tol_mm < min(ay1, ay2)
    ):
        return None

    # Unit direction of segment A
    ux, uy = vax / la, vay / la
    # Check parallelism via normalized cross product (sin(angle) <= ~0.015 ~ 0.86 deg)
    cross_unit = abs(ux * (vby / lb) - uy * (vbx / lb))
    if cross_unit > 0.015:
        return None

    # Perpendicular distance of B's endpoints from infinite line through A
    d1 = abs((bx1 - ax1) * uy - (by1 - ay1) * ux)
    d2 = abs((bx2 - ax1) * uy - (by2 - ay1) * ux)
    if max(d1, d2) > tol_mm:
        return None

    # Project B onto A's 1D axis [0, la]
    p1 = (bx1 - ax1) * ux + (by1 - ay1) * uy
    p2 = (bx2 - ax1) * ux + (by2 - ay1) * uy
    b_lo, b_hi = (p1, p2) if p1 <= p2 else (p2, p1)
    ov_lo = max(0.0, b_lo)
    ov_hi = min(la, b_hi)
    ov_len = ov_hi - ov_lo
    if ov_len < min_overlap_mm:
        return None

    ox1, oy1 = ax1 + ov_lo * ux, ay1 + ov_lo * uy
    ox2, oy2 = ax1 + ov_hi * ux, ay1 + ov_hi * uy
    exact = abs(ov_len - la) <= tol_mm and abs(ov_len - lb) <= tol_mm
    return {
        "kind": "exact_duplicate" if exact else "partial_overlap",
        "overlap_length_mm": round(ov_len, 4),
        "p1_mm": [round(ox1, 4), round(oy1, 4)],
        "p2_mm": [round(ox2, 4), round(oy2, 4)],
        "midpoint_mm": [round((ox1 + ox2) * 0.5, 4), round((oy1 + oy2) * 0.5, 4)],
        "layer_a": a["layer"],
        "layer_b": b["layer"],
    }


def _analyze_contour_topology(
    segments: list[dict[str, Any]],
    arcs: list[dict[str, Any]],
    *,
    snap_tol_mm: float = 0.01,
    micro_gap_max_mm: float = 2.0,
) -> dict[str, Any]:
    """Cluster endpoints, classify closed loops vs open chains, and detect micro-gaps."""
    edges: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments):
        p1 = (float(seg["x1"]), float(seg["y1"]))
        p2 = (float(seg["x2"]), float(seg["y2"]))
        length = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if length < 1e-4:
            continue
        edges.append(
            {
                "kind": "segment",
                "idx": idx,
                "p1": p1,
                "p2": p2,
                "length": length,
                "layer": seg["layer"],
                "raw": seg,
            }
        )
    for idx, arc in enumerate(arcs):
        p1, p2, length = _arc_endpoints_and_length(arc)
        if length < 1e-4:
            continue
        edges.append(
            {
                "kind": "arc",
                "idx": idx,
                "p1": p1,
                "p2": p2,
                "length": length,
                "layer": arc["layer"],
                "raw": arc,
            }
        )

    # Spatial-bucket endpoint clustering within snap_tol_mm
    cell = max(snap_tol_mm * 2.0, 1e-4)
    nodes: list[list[float]] = []  # [sum_x, sum_y, count]
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)

    def _get_node(pt: tuple[float, float]) -> int:
        gx = int(math.floor(pt[0] / cell))
        gy = int(math.floor(pt[1] / cell))
        best_id: int | None = None
        best_d = snap_tol_mm
        for ix in (gx - 1, gx, gx + 1):
            for iy in (gy - 1, gy, gy + 1):
                for nid in buckets.get((ix, iy), ()):
                    nx = nodes[nid][0] / nodes[nid][2]
                    ny = nodes[nid][1] / nodes[nid][2]
                    d = math.hypot(pt[0] - nx, pt[1] - ny)
                    if d <= best_d:
                        best_d = d
                        best_id = nid
        if best_id is not None:
            nodes[best_id][0] += pt[0]
            nodes[best_id][1] += pt[1]
            nodes[best_id][2] += 1.0
            return best_id
        nid = len(nodes)
        nodes.append([pt[0], pt[1], 1.0])
        buckets[(gx, gy)].append(nid)
        return nid

    adj: dict[int, list[int]] = defaultdict(list)
    edge_nodes: list[tuple[int, int]] = []
    for e_idx, ed in enumerate(edges):
        u = _get_node(ed["p1"])
        v = _get_node(ed["p2"])
        edge_nodes.append((u, v))
        adj[u].append(e_idx)
        adj[v].append(e_idx)

    node_coords: list[tuple[float, float]] = [(n[0] / n[2], n[1] / n[2]) for n in nodes]

    # Connected components of edges
    visited_edges: set[int] = set()
    closed_loops: list[dict[str, Any]] = []
    open_chains: list[dict[str, Any]] = []

    for start_e in range(len(edges)):
        if start_e in visited_edges:
            continue
        stack = [start_e]
        comp_edges: list[int] = []
        comp_nodes: set[int] = set()
        while stack:
            curr = stack.pop()
            if curr in visited_edges:
                continue
            visited_edges.add(curr)
            comp_edges.append(curr)
            u, v = edge_nodes[curr]
            comp_nodes.add(u)
            comp_nodes.add(v)
            for nb in adj[u]:
                if nb not in visited_edges:
                    stack.append(nb)
            for nb in adj[v]:
                if nb not in visited_edges:
                    stack.append(nb)

        deg_in_comp: Counter[int] = Counter()
        for ei in comp_edges:
            u, v = edge_nodes[ei]
            deg_in_comp[u] += 1
            deg_in_comp[v] += 1

        dangling = [nid for nid, deg in deg_in_comp.items() if deg == 1]
        xs: list[float] = []
        ys: list[float] = []
        total_len = 0.0
        comp_layers: Counter[str] = Counter()
        for ei in comp_edges:
            ed = edges[ei]
            total_len += ed["length"]
            comp_layers[ed["layer"]] += 1
            if ed["kind"] == "segment":
                xs.extend([ed["p1"][0], ed["p2"][0]])
                ys.extend([ed["p1"][1], ed["p2"][1]])
            else:
                for px, py in _sample_arc_points(ed["raw"]):
                    xs.append(px)
                    ys.append(py)
        bbox_w = max(xs) - min(xs) if xs else 0.0
        bbox_h = max(ys) - min(ys) if ys else 0.0
        primary_layer = comp_layers.most_common(1)[0][0] if comp_layers else "0"
        rec = {
            "edge_indices": comp_edges,
            "edge_count": len(comp_edges),
            "length_mm": round(total_len, 4),
            "bbox_mm": [round(min(xs), 4), round(min(ys), 4), round(max(xs), 4), round(max(ys), 4)] if xs else [0.0, 0.0, 0.0, 0.0],
            "bbox_area_mm2": round(bbox_w * bbox_h, 4),
            "layer": primary_layer,
            "dangling_node_ids": dangling,
        }
        if not dangling:
            closed_loops.append(rec)
        else:
            open_chains.append(rec)

    # Global dangling endpoints across all open chains -> greedy nearest-pair micro-gap matching
    all_dangling: list[tuple[int, str]] = []
    for ch in open_chains:
        for nid in ch["dangling_node_ids"]:
            all_dangling.append((nid, ch["layer"]))

    pair_candidates: list[tuple[float, int, int, str]] = []
    for i in range(len(all_dangling)):
        nid_a, lay_a = all_dangling[i]
        ax, ay = node_coords[nid_a]
        for j in range(i + 1, len(all_dangling)):
            nid_b, _lay_b = all_dangling[j]
            bx, by = node_coords[nid_b]
            dist = math.hypot(bx - ax, by - ay)
            if snap_tol_mm < dist <= micro_gap_max_mm:
                pair_candidates.append((dist, nid_a, nid_b, lay_a))

    pair_candidates.sort(key=lambda t: t[0])
    matched_nodes: set[int] = set()
    micro_gaps: list[dict[str, Any]] = []
    for dist, nid_a, nid_b, lay in pair_candidates:
        if nid_a in matched_nodes or nid_b in matched_nodes:
            continue
        matched_nodes.add(nid_a)
        matched_nodes.add(nid_b)
        ax, ay = node_coords[nid_a]
        bx, by = node_coords[nid_b]
        micro_gaps.append(
            {
                "gap_mm": round(dist, 4),
                "p1_mm": [round(ax, 4), round(ay, 4)],
                "p2_mm": [round(bx, 4), round(by, 4)],
                "midpoint_mm": [round((ax + bx) * 0.5, 4), round((ay + by) * 0.5, 4)],
                "layer": lay,
            }
        )

    unmatched_open_chains: list[dict[str, Any]] = []
    for ch in open_chains:
        unmatched = [nid for nid in ch["dangling_node_ids"] if nid not in matched_nodes]
        if unmatched:
            pts = [[round(node_coords[nid][0], 4), round(node_coords[nid][1], 4)] for nid in unmatched]
            unmatched_open_chains.append(
                {
                    "edge_count": ch["edge_count"],
                    "length_mm": ch["length_mm"],
                    "layer": ch["layer"],
                    "open_endpoints_mm": pts,
                }
            )

    return {
        "edges": edges,
        "closed_loops": closed_loops,
        "open_chains": open_chains,
        "micro_gaps": micro_gaps,
        "unmatched_open_chains": unmatched_open_chains,
    }


def _build_boundary_polylines(
    topo: dict[str, Any],
    circles: list[dict[str, Any]],
) -> tuple[list[tuple[float, float, float, float]], dict[str, Any] | None]:
    """Extract linearized outer boundary segments for exact hole-to-edge margin computation."""
    edges = topo["edges"]
    candidates = list(topo["closed_loops"]) or list(topo["open_chains"])
    outer_comp = max(candidates, key=lambda c: c["bbox_area_mm2"]) if candidates else None

    # Check whether a single large outer circle encloses everything (e.g., round flange blank)
    outer_circle: dict[str, Any] | None = None
    max_cir_area = 0.0
    for cir in circles:
        r = float(cir["r"])
        area = math.pi * r * r
        if area > max_cir_area:
            max_cir_area = area
            outer_circle = cir

    if outer_circle is not None and (
        outer_comp is None or max_cir_area > float(outer_comp["bbox_area_mm2"]) * 1.05
    ):
        return [], outer_circle

    boundary_segs: list[tuple[float, float, float, float]] = []
    if outer_comp is not None:
        for ei in outer_comp["edge_indices"]:
            ed = edges[ei]
            if ed["kind"] == "segment":
                boundary_segs.append((ed["p1"][0], ed["p1"][1], ed["p2"][0], ed["p2"][1]))
            else:
                pts = _sample_arc_points(ed["raw"], steps=24)
                for i in range(len(pts) - 1):
                    boundary_segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
    return boundary_segs, None


def audit_dxf_dfm(
    dxf_path: str | Path,
    *,
    thickness_mm: float = 2.0,
    material: str = "Q235B",
    backend: str = "auto",
    snap_tol_mm: float = 0.01,
    micro_gap_max_mm: float = 2.0,
    overlap_tol_mm: float = 0.05,
    min_overlap_mm: float = 0.1,
    cut_layers: Sequence[str] | None = None,
    ignore_layers: Sequence[str] | None = None,
    out_html: str | Path | None = None,
    out_json: str | Path | None = None,
) -> dict[str, Any]:
    """Run comprehensive offline sheet-metal DXF manufacturability & process-routing audit."""
    t = float(thickness_mm)
    if not math.isfinite(t) or t <= 0.0:
        raise ValueError(f"'thickness_mm' must be > 0, got {thickness_mm!r}.")

    geom = parse_dxf_geometry(
        dxf_path,
        backend=backend,
        cut_layers=cut_layers,
        ignore_layers=ignore_layers,
    )
    routing = classify_thermal_cutting_process(t, material)

    cut_segments = geom["cut_segments"]
    cut_arcs = geom["cut_arcs"]
    cut_circles = geom["cut_circles"]
    findings: list[DxfDfmFinding] = []

    # 1. Zero-length / degenerate cut entities
    valid_segments: list[dict[str, Any]] = []
    for seg in cut_segments:
        seg_len = math.hypot(seg["x2"] - seg["x1"], seg["y2"] - seg["y1"])
        if seg_len < 0.05:
            findings.append(
                DxfDfmFinding(
                    rule_id="DXF-DFM-ZERO-ENTITY",
                    severity="warning",
                    category="geometry_hygiene",
                    title="Micro-sliver or zero-length segment",
                    message=(
                        f"Cut segment on layer '{seg['layer']}' at ({seg['x1']:.3f}, {seg['y1']:.3f}) "
                        f"has length {seg_len:.4f} mm (< 0.05 mm)."
                    ),
                    suggestion="Purge zero-length sliver entities before CAM nesting to avoid erratic laser dwells.",
                    layer=seg["layer"],
                    location_mm=[round(seg["x1"], 4), round(seg["y1"], 4)],
                    measured=round(seg_len, 4),
                    threshold=0.05,
                )
            )
        else:
            valid_segments.append(seg)

    valid_circles: list[dict[str, Any]] = []
    for cir in cut_circles:
        if float(cir["r"]) <= 0.01:
            findings.append(
                DxfDfmFinding(
                    rule_id="DXF-DFM-ZERO-ENTITY",
                    severity="warning",
                    category="geometry_hygiene",
                    title="Degenerate zero-radius circle",
                    message=(
                        f"Circle on layer '{cir['layer']}' at ({cir['cx']:.3f}, {cir['cy']:.3f}) "
                        f"has radius {cir['r']:.4f} mm."
                    ),
                    suggestion="Remove degenerate circle entities from cutting layers.",
                    layer=cir["layer"],
                    location_mm=[round(cir["cx"], 4), round(cir["cy"], 4)],
                    measured=round(float(cir["r"]), 4),
                    threshold=0.01,
                )
            )
        else:
            valid_circles.append(cir)

    # 2. Overlapping / duplicate lines & duplicate circles
    overlaps: list[dict[str, Any]] = []
    for i in range(len(valid_segments)):
        for j in range(i + 1, len(valid_segments)):
            ov = _segment_collinear_overlap(
                valid_segments[i],
                valid_segments[j],
                tol_mm=overlap_tol_mm,
                min_overlap_mm=min_overlap_mm,
            )
            if ov is not None:
                overlaps.append(ov)
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-OVERLAP-LINE",
                        severity="error",
                        category="overlapping_geometry",
                        title="Duplicate or collinear overlapping cut segment",
                        message=(
                            f"Detected {ov['kind']} of {ov['overlap_length_mm']:.3f} mm near "
                            f"({ov['midpoint_mm'][0]:.2f}, {ov['midpoint_mm'][1]:.2f}) on layer '{ov['layer_a']}'."
                        ),
                        suggestion="Run OVERKILL / deduplicate geometry so the cutting head does not double-cut and burn the kerf.",
                        layer=ov["layer_a"],
                        location_mm=ov["midpoint_mm"],
                        measured=ov["overlap_length_mm"],
                        threshold=0.0,
                    )
                )

    duplicate_circle_indices: set[int] = set()
    for i in range(len(valid_circles)):
        if i in duplicate_circle_indices:
            continue
        ci = valid_circles[i]
        for j in range(i + 1, len(valid_circles)):
            if j in duplicate_circle_indices:
                continue
            cj = valid_circles[j]
            cdist = math.hypot(cj["cx"] - ci["cx"], cj["cy"] - ci["cy"])
            if cdist <= overlap_tol_mm and abs(cj["r"] - ci["r"]) <= overlap_tol_mm:
                duplicate_circle_indices.add(j)
                overlaps.append(
                    {
                        "kind": "duplicate_circle",
                        "center_mm": [round(ci["cx"], 4), round(ci["cy"], 4)],
                        "diameter_mm": round(2.0 * ci["r"], 4),
                        "layer_a": ci["layer"],
                        "layer_b": cj["layer"],
                    }
                )
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-DUP-CIRCLE",
                        severity="error",
                        category="overlapping_geometry",
                        title="Duplicate overlapping circular hole",
                        message=(
                            f"Duplicate circle D={2.0 * ci['r']:.2f} mm at ({ci['cx']:.2f}, {ci['cy']:.2f}) "
                            f"on layer '{ci['layer']}'."
                        ),
                        suggestion="Delete duplicate circle so the machine does not pierce the same hole twice.",
                        layer=ci["layer"],
                        location_mm=[round(ci["cx"], 4), round(ci["cy"], 4)],
                        measured=round(2.0 * ci["r"], 4),
                        threshold=0.0,
                    )
                )

    dedup_circles = [c for idx, c in enumerate(valid_circles) if idx not in duplicate_circle_indices]

    # 3. Contour closure & micro-gaps
    topo = _analyze_contour_topology(
        valid_segments,
        cut_arcs,
        snap_tol_mm=snap_tol_mm,
        micro_gap_max_mm=micro_gap_max_mm,
    )

    for gap in topo["micro_gaps"]:
        findings.append(
            DxfDfmFinding(
                rule_id="DXF-DFM-OPEN-GAP",
                severity="error",
                category="contour_closure",
                title="Unclosed contour micro-gap",
                message=(
                    f"Micro-gap of {gap['gap_mm']:.4f} mm between ({gap['p1_mm'][0]:.3f}, {gap['p1_mm'][1]:.3f}) "
                    f"and ({gap['p2_mm'][0]:.3f}, {gap['p2_mm'][1]:.3f}) on layer '{gap['layer']}'."
                ),
                suggestion="Close endpoints within <=0.01 mm tolerance in CAD so CAM nesting forms a watertight kerf-compensated loop.",
                layer=gap["layer"],
                location_mm=gap["midpoint_mm"],
                measured=gap["gap_mm"],
                threshold=snap_tol_mm,
            )
        )

    for chain in topo["unmatched_open_chains"]:
        loc = chain["open_endpoints_mm"][0] if chain["open_endpoints_mm"] else None
        findings.append(
            DxfDfmFinding(
                rule_id="DXF-DFM-OPEN-CONTOUR",
                severity="error",
                category="contour_closure",
                title="Open cut contour with dangling endpoints",
                message=(
                    f"Open contour chain ({chain['edge_count']} entities, length {chain['length_mm']:.2f} mm) "
                    f"on layer '{chain['layer']}' has {len(chain['open_endpoints_mm'])} unclosed endpoint(s)."
                ),
                suggestion="Close the cut profile into a loop or move reference/bend lines onto a non-cutting layer (e.g. BEND_LINES).",
                layer=chain["layer"],
                location_mm=loc,
                measured=float(len(chain["open_endpoints_mm"])),
                threshold=0.0,
            )
        )

    # 4. Compute part bounding box & total cut length
    xs: list[float] = []
    ys: list[float] = []
    total_cut_len = 0.0
    for seg in valid_segments:
        xs.extend([seg["x1"], seg["x2"]])
        ys.extend([seg["y1"], seg["y2"]])
        total_cut_len += math.hypot(seg["x2"] - seg["x1"], seg["y2"] - seg["y1"])
    for arc in cut_arcs:
        pts = _sample_arc_points(arc)
        xs.extend(p[0] for p in pts)
        ys.extend(p[1] for p in pts)
        _, _, alen = _arc_endpoints_and_length(arc)
        total_cut_len += alen
    for cir in dedup_circles:
        xs.extend([cir["cx"] - cir["r"], cir["cx"] + cir["r"]])
        ys.extend([cir["cy"] - cir["r"], cir["cy"] + cir["r"]])
        total_cut_len += 2.0 * math.pi * cir["r"]

    if xs and ys:
        bbox = {
            "min_x": round(min(xs), 4),
            "min_y": round(min(ys), 4),
            "max_x": round(max(xs), 4),
            "max_y": round(max(ys), 4),
            "width_mm": round(max(xs) - min(xs), 4),
            "height_mm": round(max(ys) - min(ys), 4),
        }
    else:
        bbox = {"min_x": 0.0, "min_y": 0.0, "max_x": 0.0, "max_y": 0.0, "width_mm": 0.0, "height_mm": 0.0}

    # 5. Hole checks: d/t ratio, hole-to-edge margin, hole-to-hole web ligament
    boundary_segs, outer_circle = _build_boundary_polylines(topo, dedup_circles)
    internal_holes = [c for c in dedup_circles if c is not outer_circle]

    min_dt_err = float(routing["min_hole_dt_error"])
    min_dt_warn = float(routing["min_hole_dt_warn"])

    hole_records: list[dict[str, Any]] = []
    for idx, cir in enumerate(internal_holes):
        cx, cy, r = float(cir["cx"]), float(cir["cy"]), float(cir["r"])
        dia = 2.0 * r
        dt_ratio = dia / t

        # Edge margin
        edge_margin: float | None = None
        if outer_circle is not None:
            dist_from_outer_center = math.hypot(cx - outer_circle["cx"], cy - outer_circle["cy"])
            edge_margin = float(outer_circle["r"]) - dist_from_outer_center - r
        elif boundary_segs:
            min_center_dist = min(
                _point_to_segment_distance(cx, cy, x1, y1, x2, y2) for x1, y1, x2, y2 in boundary_segs
            )
            edge_margin = min_center_dist - r

        # Nearest hole ligament
        min_ligament: float | None = None
        nearest_idx: int | None = None
        for j, other in enumerate(internal_holes):
            if j == idx:
                continue
            lig = math.hypot(other["cx"] - cx, other["cy"] - cy) - (r + float(other["r"]))
            if min_ligament is None or lig < min_ligament:
                min_ligament = lig
                nearest_idx = j

        status = "PASS"

        # 5a. d/t hole diameter check
        min_dia_err = max(min_dt_err * t, 1.0)
        min_dia_warn = max(min_dt_warn * t, 1.2)
        if dia + 1e-6 < min_dia_err:
            status = "FAIL"
            findings.append(
                DxfDfmFinding(
                    rule_id="DXF-DFM-MIN-HOLE",
                    severity="error",
                    category="hole_diameter",
                    title="Undersized hole diameter vs sheet thickness (d/t violation)",
                    message=(
                        f"Hole #{idx + 1} at ({cx:.2f}, {cy:.2f}) has D={dia:.2f} mm for t={t:g} mm "
                        f"(d/t={dt_ratio:.2f} < error limit {min_dt_err:.2f}, min {min_dia_err:.2f} mm)."
                    ),
                    suggestion=(
                        f"Enlarge hole to >= {min_dia_warn:.2f} mm (d/t >= {min_dt_warn:.2f}) or specify "
                        "post-cut mechanical drilling/reaming."
                    ),
                    layer=cir["layer"],
                    location_mm=[round(cx, 4), round(cy, 4)],
                    measured=round(dt_ratio, 4),
                    threshold=min_dt_err,
                )
            )
        elif dia + 1e-6 < min_dia_warn:
            status = "WARN" if status == "PASS" else status
            findings.append(
                DxfDfmFinding(
                    rule_id="DXF-DFM-MIN-HOLE",
                    severity="warning",
                    category="hole_diameter",
                    title="Tight hole diameter-to-thickness ratio (d/t)",
                    message=(
                        f"Hole #{idx + 1} at ({cx:.2f}, {cy:.2f}) has D={dia:.2f} mm for t={t:g} mm "
                        f"(d/t={dt_ratio:.2f} < recommended {min_dt_warn:.2f})."
                    ),
                    suggestion="Confirm laser pierce taper tolerance or plan secondary drilling for precision fasteners.",
                    layer=cir["layer"],
                    location_mm=[round(cx, 4), round(cy, 4)],
                    measured=round(dt_ratio, 4),
                    threshold=min_dt_warn,
                )
            )

        # 5b. Hole-to-edge margin redline
        edge_err_limit = max(1.0 * t, 0.5 * dia)
        edge_warn_limit = max(1.5 * t, 1.0 * dia)
        if edge_margin is not None:
            if edge_margin + 1e-6 < edge_err_limit:
                status = "FAIL"
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-HOLE-EDGE",
                        severity="error",
                        category="hole_edge_margin",
                        title="Hole too close to outer sheet edge (burn-through / tear-out risk)",
                        message=(
                            f"Hole #{idx + 1} (D={dia:.2f} mm) at ({cx:.2f}, {cy:.2f}) has edge margin "
                            f"{edge_margin:.2f} mm (< redline {edge_err_limit:.2f} mm = max(1.0*t, 0.5*d))."
                        ),
                        suggestion=f"Move hole inward so edge web is >= {edge_warn_limit:.2f} mm.",
                        layer=cir["layer"],
                        location_mm=[round(cx, 4), round(cy, 4)],
                        measured=round(edge_margin, 4),
                        threshold=round(edge_err_limit, 4),
                    )
                )
            elif edge_margin + 1e-6 < edge_warn_limit:
                status = "WARN" if status == "PASS" else status
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-HOLE-EDGE",
                        severity="warning",
                        category="hole_edge_margin",
                        title="Tight hole-to-edge web margin",
                        message=(
                            f"Hole #{idx + 1} (D={dia:.2f} mm) at ({cx:.2f}, {cy:.2f}) has edge margin "
                            f"{edge_margin:.2f} mm (< recommended {edge_warn_limit:.2f} mm = max(1.5*t, 1.0*d))."
                        ),
                        suggestion=f"Increase hole inset to >= {edge_warn_limit:.2f} mm to prevent thermal distortion.",
                        layer=cir["layer"],
                        location_mm=[round(cx, 4), round(cy, 4)],
                        measured=round(edge_margin, 4),
                        threshold=round(edge_warn_limit, 4),
                    )
                )

        hole_records.append(
            {
                "index": idx + 1,
                "center_mm": [round(cx, 4), round(cy, 4)],
                "diameter_mm": round(dia, 4),
                "d_over_t": round(dt_ratio, 4),
                "edge_margin_mm": round(edge_margin, 4) if edge_margin is not None else None,
                "min_hole_ligament_mm": round(min_ligament, 4) if min_ligament is not None else None,
                "nearest_hole_index": (nearest_idx + 1) if nearest_idx is not None else None,
                "layer": cir["layer"],
                "status": status,
            }
        )

    # 5c. Pairwise hole-to-hole web ligament redline (report each violating pair once)
    for i in range(len(internal_holes)):
        hi = internal_holes[i]
        d1 = 2.0 * float(hi["r"])
        for j in range(i + 1, len(internal_holes)):
            hj = internal_holes[j]
            d2 = 2.0 * float(hj["r"])
            lig = math.hypot(hj["cx"] - hi["cx"], hj["cy"] - hi["cy"]) - (float(hi["r"]) + float(hj["r"]))
            lig_err = max(1.0 * t, 1.5)
            lig_warn = max(1.5 * t, 1.0 * max(d1, d2))
            mid = [round((hi["cx"] + hj["cx"]) * 0.5, 4), round((hi["cy"] + hj["cy"]) * 0.5, 4)]
            if lig + 1e-6 < lig_err:
                hole_records[i]["status"] = "FAIL"
                hole_records[j]["status"] = "FAIL"
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-HOLE-SPACING",
                        severity="error",
                        category="hole_spacing",
                        title="Hole-to-hole web ligament below redline",
                        message=(
                            f"Holes #{i + 1} (D={d1:.2f} mm) and #{j + 1} (D={d2:.2f} mm) leave web ligament "
                            f"{lig:.2f} mm (< redline {lig_err:.2f} mm = max(1.0*t, 1.5 mm))."
                        ),
                        suggestion=f"Increase center-to-center spacing so web ligament >= {lig_warn:.2f} mm.",
                        layer=hi["layer"],
                        location_mm=mid,
                        measured=round(lig, 4),
                        threshold=round(lig_err, 4),
                    )
                )
            elif lig + 1e-6 < lig_warn:
                if hole_records[i]["status"] == "PASS":
                    hole_records[i]["status"] = "WARN"
                if hole_records[j]["status"] == "PASS":
                    hole_records[j]["status"] = "WARN"
                findings.append(
                    DxfDfmFinding(
                        rule_id="DXF-DFM-HOLE-SPACING",
                        severity="warning",
                        category="hole_spacing",
                        title="Tight hole-to-hole web ligament",
                        message=(
                            f"Holes #{i + 1} (D={d1:.2f} mm) and #{j + 1} (D={d2:.2f} mm) leave web ligament "
                            f"{lig:.2f} mm (< recommended {lig_warn:.2f} mm = max(1.5*t, 1.0*d_max))."
                        ),
                        suggestion="Verify thermal heat-affected zone distortion or widen spacing.",
                        layer=hi["layer"],
                        location_mm=mid,
                        measured=round(lig, 4),
                        threshold=round(lig_warn, 4),
                    )
                )

    # 6. Thermal-cutting process routing finding
    findings.append(
        DxfDfmFinding(
            rule_id="DXF-DFM-PROCESS-ROUTE",
            severity=str(routing["advisory_severity"]),
            category="process_routing",
            title=f"Recommended Cutting Process: {routing['process_label']}",
            message=" ".join(routing["advisories"]),
            suggestion=(
                f"Assist gas: {routing['assist_gas']} | Est. kerf: {routing['estimated_kerf_mm']:.2f} mm | "
                f"{routing['tolerance_expectation']}."
            ),
            layer="ALL",
            measured=round(t, 4),
            threshold=None,
        )
    )

    err_cnt = sum(1 for f in findings if f.severity == "error")
    warn_cnt = sum(1 for f in findings if f.severity == "warning")
    info_cnt = sum(1 for f in findings if f.severity == "info")
    verdict = "FAIL" if err_cnt > 0 else ("WARN" if warn_cnt > 0 else "PASS")

    report: dict[str, Any] = {
        "schema_version": "1.0",
        "path": geom["path"],
        "name": geom["name"],
        "parser_backend": geom["parser_backend"],
        "material": routing["material"],
        "thickness_mm": round(t, 4),
        "passed": err_cnt == 0,
        "verdict": verdict,
        "counts": {
            "error": err_cnt,
            "warning": warn_cnt,
            "info": info_cnt,
            "total": len(findings),
        },
        "summary": {
            "bbox_mm": bbox,
            "total_cut_length_mm": round(total_cut_len, 3),
            "closed_loop_count": len(topo["closed_loops"]) + (1 if outer_circle is not None else 0),
            "open_chain_count": len(topo["open_chains"]),
            "micro_gap_count": len(topo["micro_gaps"]),
            "overlap_count": len(overlaps),
            "hole_count": len(hole_records),
            "estimated_pierces": len(topo["closed_loops"]) + len(topo["open_chains"]) + len(dedup_circles),
            "entity_counts": geom["entity_counts"],
            "layers": geom["layers"],
        },
        "process_routing": routing,
        "micro_gaps": topo["micro_gaps"],
        "open_contours": topo["unmatched_open_chains"],
        "overlaps": overlaps,
        "holes": hole_records,
        "findings": [f.to_dict() for f in findings],
    }

    if out_html is not None:
        html_p = Path(out_html).resolve()
        render_dxf_dfm_html(report, geometry=geom, out_path=html_p)
        report["out_html"] = str(html_p)

    if out_json is not None:
        json_p = Path(out_json).resolve()
        json_p.parent.mkdir(parents=True, exist_ok=True)
        json_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["out_json"] = str(json_p)

    return report


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=True)


def _render_dxf_overlay_svg(report: dict[str, Any], geometry: dict[str, Any] | None) -> str:
    """Render a 2D Swiss-engineering SVG blueprint overlaying DXF entities & DFM defects."""
    bbox = report["summary"]["bbox_mm"]
    min_x, min_y = float(bbox["min_x"]), float(bbox["min_y"])
    max_x, max_y = float(bbox["max_x"]), float(bbox["max_y"])
    dx = max(max_x - min_x, 1.0)
    dy = max(max_y - min_y, 1.0)

    vb_w, vb_h = 860.0, 380.0
    pad_l, pad_r, pad_t, pad_b = 54.0, 44.0, 42.0, 46.0
    avail_w = vb_w - pad_l - pad_r
    avail_h = vb_h - pad_t - pad_b
    scale = min(avail_w / dx, avail_h / dy)
    off_x = pad_l + (avail_w - dx * scale) * 0.5
    off_y_bottom = pad_b + (avail_h - dy * scale) * 0.5

    def tx(x: float) -> float:
        return off_x + (x - min_x) * scale

    def ty(y: float) -> float:
        return vb_h - off_y_bottom - (y - min_y) * scale

    parts: list[str] = [
        f'<svg viewBox="0 0 {int(vb_w)} {int(vb_h)}" class="dxf-svg" role="img" aria-label="2D Sheet-Metal DXF DFM Overlay">',
        "<defs>",
        '<pattern id="dfmGrid" width="24" height="24" patternUnits="userSpaceOnUse">',
        '<path d="M 24 0 L 0 0 0 24" fill="none" stroke="#e2e8f0" stroke-width="0.7"/>',
        "</pattern>",
        "</defs>",
        f'<rect x="0" y="0" width="{int(vb_w)}" height="{int(vb_h)}" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1"/>',
        f'<rect x="12" y="12" width="{int(vb_w - 24)}" height="{int(vb_h - 24)}" fill="url(#dfmGrid)"/>',
        '<text x="24" y="30" font-family="ui-monospace, Consolas, monospace" font-size="11" font-weight="700" fill="#0f172a">'
        f'2D DXF CUT PROFILE &amp; DFM DEFECT OVERLAY · {dx:.1f} × {dy:.1f} mm · t={report["thickness_mm"]:g} mm ({_esc(report["material"])})</text>',
    ]

    if geometry is not None:
        # Reference / bend lines (dashed slate-blue)
        for seg in geometry.get("ref_segments", []):
            parts.append(
                f'<line x1="{tx(seg["x1"]):.2f}" y1="{ty(seg["y1"]):.2f}" '
                f'x2="{tx(seg["x2"]):.2f}" y2="{ty(seg["y2"]):.2f}" '
                'stroke="#0284c7" stroke-width="1.2" stroke-dasharray="5,4"/>'
            )
        # Cut segments (deep industrial slate)
        for seg in geometry.get("cut_segments", []):
            parts.append(
                f'<line x1="{tx(seg["x1"]):.2f}" y1="{ty(seg["y1"]):.2f}" '
                f'x2="{tx(seg["x2"]):.2f}" y2="{ty(seg["y2"]):.2f}" '
                'stroke="#0f172a" stroke-width="1.8" stroke-linecap="round"/>'
            )
        # Cut arcs
        for arc in geometry.get("cut_arcs", []):
            pts = _sample_arc_points(arc, steps=18)
            d_str = " ".join(f"{'M' if i == 0 else 'L'} {tx(px):.2f} {ty(py):.2f}" for i, (px, py) in enumerate(pts))
            parts.append(f'<path d="{d_str}" fill="none" stroke="#0f172a" stroke-width="1.8"/>')
        # Cut circles
        for cir in geometry.get("cut_circles", []):
            r_px = max(float(cir["r"]) * scale, 2.0)
            parts.append(
                f'<circle cx="{tx(cir["cx"]):.2f}" cy="{ty(cir["cy"]):.2f}" r="{r_px:.2f}" '
                'fill="#e2e8f0" fill-opacity="0.45" stroke="#0f172a" stroke-width="1.5"/>'
            )
    else:
        # Fallback bounding frame when only JSON report is provided
        parts.append(
            f'<rect x="{tx(min_x):.2f}" y="{ty(max_y):.2f}" width="{dx * scale:.2f}" height="{dy * scale:.2f}" '
            'fill="none" stroke="#0f172a" stroke-width="1.8"/>'
        )

    # Highlight hole status rings
    for h in report.get("holes", []):
        cx, cy = h["center_mm"]
        r_px = max((float(h["diameter_mm"]) * 0.5) * scale, 3.0)
        if h["status"] == "FAIL":
            parts.append(
                f'<circle cx="{tx(cx):.2f}" cy="{ty(cy):.2f}" r="{r_px + 5.0:.2f}" '
                'fill="none" stroke="#dc2626" stroke-width="2.0" stroke-dasharray="3,2"/>'
            )
        elif h["status"] == "WARN":
            parts.append(
                f'<circle cx="{tx(cx):.2f}" cy="{ty(cy):.2f}" r="{r_px + 5.0:.2f}" '
                'fill="none" stroke="#d97706" stroke-width="1.8" stroke-dasharray="3,2"/>'
            )

    # Highlight overlapping segments (thick crimson)
    for ov in report.get("overlaps", []):
        if "p1_mm" in ov and "p2_mm" in ov:
            p1, p2 = ov["p1_mm"], ov["p2_mm"]
            parts.append(
                f'<line x1="{tx(p1[0]):.2f}" y1="{ty(p1[1]):.2f}" '
                f'x2="{tx(p2[0]):.2f}" y2="{ty(p2[1]):.2f}" '
                'stroke="#dc2626" stroke-width="4.2" stroke-opacity="0.82" stroke-linecap="round"/>'
            )

    # Highlight micro-gaps (crimson callout rings)
    for gap in report.get("micro_gaps", []):
        mx, my = gap["midpoint_mm"]
        parts.append(
            f'<circle cx="{tx(mx):.2f}" cy="{ty(my):.2f}" r="9" fill="#fee2e2" fill-opacity="0.7" '
            'stroke="#b91c1c" stroke-width="2.0"/>'
        )
        parts.append(
            f'<text x="{tx(mx) + 12:.2f}" y="{ty(my) + 4:.2f}" font-family="ui-monospace, Consolas, monospace" '
            f'font-size="10" font-weight="700" fill="#991b1b">GAP {gap["gap_mm"]:.2f}mm</text>'
        )

    # Legend bar
    parts.append(
        '<g transform="translate(24, 356)" font-family="ui-monospace, Consolas, monospace" font-size="10" fill="#334155">'
        '<line x1="0" y1="-3" x2="18" y2="-3" stroke="#0f172a" stroke-width="2"/>'
        '<text x="24" y="0">Cut Profile</text>'
        '<line x1="115" y1="-3" x2="133" y2="-3" stroke="#0284c7" stroke-width="1.5" stroke-dasharray="4,3"/>'
        '<text x="139" y="0">Bend / Ref</text>'
        '<line x1="230" y1="-3" x2="248" y2="-3" stroke="#dc2626" stroke-width="3.5"/>'
        '<text x="254" y="0">Overlap</text>'
        '<circle cx="328" cy="-3" r="5" fill="#fee2e2" stroke="#b91c1c" stroke-width="1.5"/>'
        '<text x="338" y="0">Micro-Gap / Fail Hole</text>'
        '<circle cx="496" cy="-3" r="5" fill="none" stroke="#d97706" stroke-width="1.5" stroke-dasharray="2,2"/>'
        '<text x="506" y="0">Warn Hole</text>'
        "</g>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


def render_dxf_dfm_html(
    report: dict[str, Any],
    *,
    geometry: dict[str, Any] | None = None,
    title: str | None = None,
    out_path: str | Path | None = None,
) -> str:
    """Render a zero-CDN self-contained offline HTML+SVG sheet-metal DXF DFM checkup report."""
    doc_title = title or f"Sheet-Metal DXF DFM Checkup — {report['name']}"
    verdict = str(report["verdict"]).upper()
    v_cls = {"PASS": "badge-pass", "WARN": "badge-warn", "FAIL": "badge-fail"}.get(verdict, "badge-info")
    summary = report["summary"]
    bbox = summary["bbox_mm"]
    routing = report["process_routing"]
    counts = report["counts"]
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    svg_block = _render_dxf_overlay_svg(report, geometry)

    hole_rows = []
    for h in report.get("holes", []):
        h_cls = {"PASS": "badge-pass", "WARN": "badge-warn", "FAIL": "badge-fail"}.get(h["status"], "badge-info")
        em = f"{h['edge_margin_mm']:.2f}" if h["edge_margin_mm"] is not None else "-"
        lig = f"{h['min_hole_ligament_mm']:.2f}" if h["min_hole_ligament_mm"] is not None else "-"
        hole_rows.append(
            "<tr>"
            f"<td>#{h['index']}</td>"
            f"<td>({h['center_mm'][0]:.2f}, {h['center_mm'][1]:.2f})</td>"
            f"<td>{h['diameter_mm']:.2f}</td>"
            f"<td>{h['d_over_t']:.2f}</td>"
            f"<td>{em}</td>"
            f"<td>{lig}</td>"
            f"<td><code>{_esc(h['layer'])}</code></td>"
            f'<td><span class="badge {h_cls}">{_esc(h["status"])}</span></td>'
            "</tr>"
        )
    if not hole_rows:
        hole_rows.append('<tr><td colspan="8" class="muted">No internal circular holes detected.</td></tr>')

    finding_rows = []
    for f in report.get("findings", []):
        sev = str(f["severity"]).upper()
        f_cls = {"ERROR": "badge-fail", "WARNING": "badge-warn", "INFO": "badge-info"}.get(sev, "badge-info")
        loc = f"({f['location_mm'][0]:.2f}, {f['location_mm'][1]:.2f})" if f.get("location_mm") else "-"
        finding_rows.append(
            "<tr>"
            f"<td><code>{_esc(f['rule_id'])}</code></td>"
            f'<td><span class="badge {f_cls}">{_esc(sev)}</span></td>'
            f"<td><strong>{_esc(f['title'])}</strong><br><span class=\"sub\">{_esc(f['message'])}</span></td>"
            f"<td><code>{_esc(loc)}</code></td>"
            f"<td>{_esc(f['suggestion'])}</td>"
            "</tr>"
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(doc_title)}</title>
<style>
  :root {{
    --bg: #f1f5f9;
    --card: #ffffff;
    --ink: #0f172a;
    --muted: #475569;
    --line: #cbd5e1;
    --accent: #0369a1;
    --pass-bg: #dcfce7;
    --pass-fg: #166534;
    --warn-bg: #fef3c7;
    --warn-fg: #92400e;
    --fail-bg: #fee2e2;
    --fail-fg: #991b1b;
    --info-bg: #e0f2fe;
    --info-fg: #075985;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  header {{
    background: #0f172a;
    color: #f8fafc;
    padding: 20px 24px;
    border-radius: 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    border-bottom: 4px solid var(--accent);
  }}
  header h1 {{ margin: 0; font-size: 20px; letter-spacing: 0.2px; }}
  header .meta {{ font-size: 12px; color: #cbd5e1; margin-top: 4px; font-family: ui-monospace, Consolas, monospace; }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 12px;
    margin: 16px 0;
  }}
  .kpi {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 12px 14px;
  }}
  .kpi .k-lbl {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); }}
  .kpi .k-val {{ font-size: 18px; font-weight: 700; margin-top: 4px; font-family: ui-monospace, Consolas, monospace; }}
  section.card {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 18px 20px;
    margin-bottom: 16px;
  }}
  section.card h2 {{
    margin: 0 0 12px 0;
    font-size: 15px;
    text-transform: uppercase;
    letter-spacing: 0.6px;
    color: #1e293b;
    border-bottom: 1px solid #e2e8f0;
    padding-bottom: 8px;
  }}
  .dxf-svg {{ width: 100%; height: auto; display: block; border-radius: 4px; }}
  .route-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 10px;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    padding: 12px;
    font-size: 13px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
  th {{ background: #f8fafc; font-size: 11px; text-transform: uppercase; letter-spacing: 0.4px; color: var(--muted); }}
  code {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; background: #f1f5f9; padding: 1px 4px; border-radius: 3px; }}
  .sub {{ font-size: 12px; color: var(--muted); }}
  .muted {{ color: var(--muted); text-align: center; }}
  .badge {{
    display: inline-block;
    padding: 3px 9px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.5px;
    font-family: ui-monospace, Consolas, monospace;
  }}
  .badge-pass {{ background: var(--pass-bg); color: var(--pass-fg); }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .badge-fail {{ background: var(--fail-bg); color: var(--fail-fg); }}
  .badge-info {{ background: var(--info-bg); color: var(--info-fg); }}
  footer {{ font-size: 11px; color: var(--muted); text-align: right; margin-top: 12px; font-family: ui-monospace, Consolas, monospace; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{_esc(doc_title)}</h1>
      <div class="meta">Material: {_esc(report["material"])} | Thickness: {report["thickness_mm"]:g} mm | Parser: {_esc(report["parser_backend"])} | Generated: {ts}</div>
    </div>
    <div><span class="badge {v_cls}" style="font-size:14px;padding:6px 14px;">{_esc(verdict)}</span></div>
  </header>

  <div class="kpi-grid">
    <div class="kpi"><div class="k-lbl">Sheet Envelope</div><div class="k-val">{bbox["width_mm"]:.1f} × {bbox["height_mm"]:.1f} mm</div></div>
    <div class="kpi"><div class="k-lbl">Total Cut Length</div><div class="k-val">{summary["total_cut_length_mm"]:.1f} mm</div></div>
    <div class="kpi"><div class="k-lbl">Micro-Gaps / Open</div><div class="k-val">{summary["micro_gap_count"]} / {summary["open_chain_count"]}</div></div>
    <div class="kpi"><div class="k-lbl">Overlap Defects</div><div class="k-val">{summary["overlap_count"]}</div></div>
    <div class="kpi"><div class="k-lbl">Holes Audited</div><div class="k-val">{summary["hole_count"]}</div></div>
    <div class="kpi"><div class="k-lbl">Errors / Warnings</div><div class="k-val">{counts["error"]} / {counts["warning"]}</div></div>
  </div>

  <section class="card">
    <h2>1. 2D DXF Cut Profile &amp; Defect Overlay</h2>
    {svg_block}
  </section>

  <section class="card">
    <h2>2. Thermal / Mechanical Cutting Process Routing</h2>
    <div class="route-grid">
      <div><strong>Recommended Process</strong><br>{_esc(routing["process_label"])}</div>
      <div><strong>Assist Gas / Medium</strong><br>{_esc(routing["assist_gas"])}</div>
      <div><strong>Estimated Kerf</strong><br>{routing["estimated_kerf_mm"]:.2f} mm</div>
      <div><strong>Tolerance Band</strong><br>{_esc(routing["tolerance_expectation"])}</div>
      <div><strong>Min Hole d/t Gate</strong><br>Error &lt; {routing["min_hole_dt_error"]:.2f} | Warn &lt; {routing["min_hole_dt_warn"]:.2f}</div>
    </div>
  </section>

  <section class="card">
    <h2>3. Internal Hole Telemetry (d/t, Edge Margin &amp; Ligament)</h2>
    <table>
      <thead>
        <tr>
          <th>Hole</th><th>Center (mm)</th><th>Dia (mm)</th><th>d/t</th>
          <th>Edge Web (mm)</th><th>Min Ligament (mm)</th><th>Layer</th><th>Status</th>
        </tr>
      </thead>
      <tbody>
        {"".join(hole_rows)}
      </tbody>
    </table>
  </section>

  <section class="card">
    <h2>4. DFM Audit Findings</h2>
    <table>
      <thead>
        <tr><th>Rule ID</th><th>Severity</th><th>Finding</th><th>Location (mm)</th><th>Actionable Recommendation</th></tr>
      </thead>
      <tbody>
        {"".join(finding_rows)}
      </tbody>
    </table>
  </section>

  <footer>agent-solidworks-flow v{__version__} · Offline Zero-CDN Sheet-Metal DXF DFM Report</footer>
</div>
</body>
</html>
"""
    if out_path is not None:
        p = Path(out_path).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html_doc, encoding="utf-8")
    return html_doc


def _dxf_line(x1: float, y1: float, x2: float, y2: float, layer: str = "CUT_OUTER") -> str:
    return (
        "0\nLINE\n"
        f"8\n{layer}\n"
        f"10\n{x1:.4f}\n20\n{y1:.4f}\n30\n0.0\n"
        f"11\n{x2:.4f}\n21\n{y2:.4f}\n31\n0.0\n"
    )


def _dxf_circle(cx: float, cy: float, r: float, layer: str = "CUT_HOLES") -> str:
    return (
        "0\nCIRCLE\n"
        f"8\n{layer}\n"
        f"10\n{cx:.4f}\n20\n{cy:.4f}\n30\n0.0\n"
        f"40\n{r:.4f}\n"
    )


def generate_synthetic_dxf_fixture(
    preset: str,
    out_path: str | Path,
    *,
    width_mm: float = 200.0,
    height_mm: float = 120.0,
    thickness_mm: float | None = None,
) -> dict[str, Any]:
    """Generate deterministic ASCII DXF test fixtures covering all sheet-metal DFM defect classes."""
    if preset not in DXF_DFM_FIXTURE_PRESETS:
        raise ValueError(
            f"Unknown DXF fixture preset '{preset}'. Supported: {DXF_DFM_FIXTURE_PRESETS}."
        )
    w = float(width_mm)
    h = float(height_mm)
    if w <= 20.0 or h <= 20.0:
        raise ValueError("Fixture width_mm and height_mm must be > 20 mm.")

    chunks: list[str] = ["0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n"]
    notes: list[str] = []
    rec_t = 3.0 if thickness_mm is None else float(thickness_mm)

    if preset == "clean":
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h))
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        # Compliant 4 corner M8 clearance holes (D=9mm, inset 20mm) + bend reference line
        for cx, cy in ((20.0, 20.0), (w - 20.0, 20.0), (w - 20.0, h - 20.0), (20.0, h - 20.0)):
            chunks.append(_dxf_circle(cx, cy, 4.5))
        chunks.append(_dxf_line(0.0, h * 0.5, w, h * 0.5, layer="BEND_LINES"))
        notes.append("Closed rectangle with 4 compliant D=9.0 mm holes and BEND_LINES reference.")

    elif preset == "micro_gap":
        # Introduce a controlled 0.35 mm micro-gap at top-right corner
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h - 0.35))
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        chunks.append(_dxf_circle(w * 0.5, h * 0.5, 6.0))
        notes.append("Outer contour contains a 0.35 mm micro-gap at (W, H).")

    elif preset == "overlapping_lines":
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h))
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        # Exact duplicate bottom edge + partial collinear overlap on top edge + duplicate hole
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(40.0, h, 140.0, h))
        chunks.append(_dxf_circle(50.0, 50.0, 5.0))
        chunks.append(_dxf_circle(50.0, 50.0, 5.0))
        notes.append("Exact duplicate bottom edge, 100 mm partial overlap on top edge, and duplicate D=10 mm hole.")

    elif preset == "small_holes_and_margins":
        rec_t = 6.0 if thickness_mm is None else float(thickness_mm)
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h))
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        # Undersized hole D=3.0 mm for t=6.0 mm (d/t = 0.5)
        chunks.append(_dxf_circle(40.0, 60.0, 1.5))
        # Edge violation hole D=10 mm at y=7.0 -> edge margin = 2.0 mm (< 6.0 mm)
        chunks.append(_dxf_circle(100.0, 7.0, 5.0))
        # Tight hole pair D=10 mm spaced 12.0 mm center-to-center -> ligament = 2.0 mm (< 6.0 mm)
        chunks.append(_dxf_circle(150.0, 60.0, 5.0))
        chunks.append(_dxf_circle(162.0, 60.0, 5.0))
        notes.append("Contains d/t=0.5 undersized hole, 2.0 mm edge violation, and 2.0 mm hole-to-hole ligament.")

    elif preset == "thick_flame_plate":
        rec_t = 30.0 if thickness_mm is None else float(thickness_mm)
        w = max(w, 320.0)
        h = max(h, 220.0)
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h))
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        # One compliant large bore (D=50 mm) and one undersized hole (D=20 mm -> d/t=0.67 for flame plate)
        chunks.append(_dxf_circle(90.0, 110.0, 25.0))
        chunks.append(_dxf_circle(230.0, 110.0, 10.0))
        notes.append("Heavy 30 mm structural plate routing to oxy-fuel flame with one undersized D=20 mm bore.")

    elif preset == "kitchen_sink":
        rec_t = 5.0 if thickness_mm is None else float(thickness_mm)
        chunks.append(_dxf_line(0.0, 0.0, w, 0.0))
        chunks.append(_dxf_line(w, 0.0, w, h - 0.50))  # 0.50 mm micro-gap
        chunks.append(_dxf_line(w, h, 0.0, h))
        chunks.append(_dxf_line(0.0, h, 0.0, 0.0))
        chunks.append(_dxf_line(20.0, 0.0, 120.0, 0.0))  # 100 mm partial overlap
        chunks.append(_dxf_circle(40.0, 60.0, 1.2))  # D=2.4 mm (< 0.7*5)
        chunks.append(_dxf_circle(100.0, 5.5, 4.0))  # edge margin = 1.5 mm
        chunks.append(_dxf_circle(150.0, 60.0, 4.0))
        chunks.append(_dxf_circle(160.0, 60.0, 4.0))  # ligament = 2.0 mm
        chunks.append(_dxf_line(0.0, h * 0.5, w, h * 0.5, layer="BEND_LINES"))
        notes.append("Combined fixture containing micro-gap, overlap, small hole, edge violation, and tight spacing.")

    chunks.append("0\nENDSEC\n0\nEOF\n")
    p = Path(out_path).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(chunks), encoding="utf-8")

    return {
        "preset": preset,
        "out_path": str(p),
        "width_mm": w,
        "height_mm": h,
        "recommended_thickness_mm": rec_t,
        "notes": notes,
    }
