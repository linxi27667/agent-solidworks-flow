"""EDA-to-Mechanical Bridge: compile `agent-eda-flow` PCB geometry into verified enclosures.

Parses PCB board outlines, mounting holes, tall components, edge connectors, and board thickness;
validates mechanical clearances (wall gap, standoff height, lid interior height, boss OD, and
metric M2/M2.5/M3/M4 fastener clearances); and deterministically compiles:
1. A `pcb_enclosure_tray` batch step plan compatible with `runner.py` / `blocks.py`
2. SolidWorks VBA macro source (`.bas`)
3. Headless CadQuery Python script
4. Valid ASCII DXF bottom-plate cutout drawing (compatible with `audit_dxf_file()`)
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .dfm_audit import audit_model_dfm
from .policy import AgentPolicyEngine, TrustTier
from .runner import run_batch_steps
from .sw_backend import MockSolidWorksBackend

# ISO 273 metric fastener clearance table (mm) for PCB standoffs and mounting holes
METRIC_FASTENER_CLEARANCE: dict[str, dict[str, float]] = {
    "M2": {
        "nominal_mm": 2.0,
        "clearance_close_mm": 2.2,
        "clearance_medium_mm": 2.4,
        "clearance_loose_mm": 2.6,
        "head_diameter_mm": 4.0,
        "min_boss_od_mm": 4.6,
    },
    "M2.5": {
        "nominal_mm": 2.5,
        "clearance_close_mm": 2.7,
        "clearance_medium_mm": 2.9,
        "clearance_loose_mm": 3.1,
        "head_diameter_mm": 5.0,
        "min_boss_od_mm": 5.1,
    },
    "M3": {
        "nominal_mm": 3.0,
        "clearance_close_mm": 3.2,
        "clearance_medium_mm": 3.4,
        "clearance_loose_mm": 3.6,
        "head_diameter_mm": 6.0,
        "min_boss_od_mm": 5.6,
    },
    "M4": {
        "nominal_mm": 4.0,
        "clearance_close_mm": 4.3,
        "clearance_medium_mm": 4.5,
        "clearance_loose_mm": 4.8,
        "head_diameter_mm": 8.0,
        "min_boss_od_mm": 6.7,
    },
}

MIN_PCB_WALL_GAP_MM = 1.5
MIN_BOTTOM_STANDOFF_CLEARANCE_MM = 0.5
MIN_LID_TOP_CLEARANCE_MM = 0.5
MIN_BOSS_WALL_RADIAL_SUM_MM = 2.4  # boss_od_mm >= hole_dia + 2.4

_SIDE_ALIASES: dict[str, str] = {
    "top": "top",
    "front": "top",
    "f": "top",
    "f.cu": "top",
    "f.fab": "top",
    "t": "top",
    "bottom": "bottom",
    "bot": "bottom",
    "back": "bottom",
    "b": "bottom",
    "b.cu": "bottom",
    "b.fab": "bottom",
}

_EDGE_ALIASES: dict[str, str] = {
    "left": "left",
    "west": "left",
    "x_min": "left",
    "xmin": "left",
    "right": "right",
    "east": "right",
    "x_max": "right",
    "xmax": "right",
    "bottom": "bottom",
    "south": "bottom",
    "y_min": "bottom",
    "ymin": "bottom",
    "top": "top",
    "north": "top",
    "y_max": "top",
    "ymax": "top",
}


@dataclass(slots=True)
class PcbHoleSpec:
    x_mm: float
    y_mm: float
    diameter_mm: float
    fastener: str | None = None
    boss_od_mm: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TallComponentSpec:
    ref: str
    side: str  # "top" | "bottom"
    height_mm: float
    x_mm: float | None = None
    y_mm: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EdgeConnectorSpec:
    ref: str
    edge: str  # "left" | "right" | "top" | "bottom"
    offset_mm: float
    width_mm: float
    height_mm: float
    z_offset_mm: float = 0.0
    clearance_mm: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ParsedEdaBoard:
    width_mm: float
    height_mm: float
    pcb_thickness_mm: float
    bounds_mm: tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y)
    outline_points_mm: list[tuple[float, float]]
    mounting_holes: list[PcbHoleSpec] = field(default_factory=list)
    tall_components: list[TallComponentSpec] = field(default_factory=list)
    edge_connectors: list[EdgeConnectorSpec] = field(default_factory=list)
    max_top_height_mm: float = 0.0
    max_bottom_height_mm: float = 0.0
    embedded_enclosure: dict[str, Any] = field(default_factory=dict)

    @property
    def center_mm(self) -> tuple[float, float]:
        min_x, min_y, max_x, max_y = self.bounds_mm
        return ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "width_mm": round(self.width_mm, 4),
            "height_mm": round(self.height_mm, 4),
            "pcb_thickness_mm": round(self.pcb_thickness_mm, 4),
            "bounds_mm": [round(v, 4) for v in self.bounds_mm],
            "outline_points_mm": [[round(x, 4), round(y, 4)] for x, y in self.outline_points_mm],
            "mounting_holes_mm": [h.to_dict() for h in self.mounting_holes],
            "tall_components_mm": [c.to_dict() for c in self.tall_components],
            "edge_connectors_mm": [e.to_dict() for e in self.edge_connectors],
            "max_top_height_mm": round(self.max_top_height_mm, 4),
            "max_bottom_height_mm": round(self.max_bottom_height_mm, 4),
        }


def _to_finite_float(val: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"'{label}' must be a numeric value, got {val!r}.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{label}' must be a valid number, got {val!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"'{label}' must be finite, got {val!r}.")
    if allow_zero:
        if num < 0.0:
            raise ValueError(f"'{label}' must be >= 0, got {num}.")
    else:
        if num <= 0.0:
            raise ValueError(f"'{label}' must be > 0, got {num}.")
    return num


def _to_any_finite_float(val: Any, label: str) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"'{label}' must be a numeric value, got {val!r}.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{label}' must be a valid number, got {val!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"'{label}' must be finite, got {val!r}.")
    return num


def _extract_xy_point(raw: Any, label: str) -> tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return (
            _to_any_finite_float(raw[0], f"{label}[0]"),
            _to_any_finite_float(raw[1], f"{label}[1]"),
        )
    if isinstance(raw, dict):
        xk = next((k for k in ("x_mm", "x") if k in raw), None)
        yk = next((k for k in ("y_mm", "y") if k in raw), None)
        if xk is not None and yk is not None:
            return (
                _to_any_finite_float(raw[xk], f"{label}.{xk}"),
                _to_any_finite_float(raw[yk], f"{label}.{yk}"),
            )
    raise ValueError(f"Invalid 2D point in '{label}': {raw!r}.")


def _extract_rect_dims(mapping: dict[str, Any], label: str) -> tuple[float, float, tuple[float, float, float, float]]:
    if all(k in mapping for k in ("min_x", "min_y", "max_x", "max_y")):
        min_x = _to_any_finite_float(mapping["min_x"], f"{label}.min_x")
        min_y = _to_any_finite_float(mapping["min_y"], f"{label}.min_y")
        max_x = _to_any_finite_float(mapping["max_x"], f"{label}.max_x")
        max_y = _to_any_finite_float(mapping["max_y"], f"{label}.max_y")
        w = _to_finite_float(max_x - min_x, f"{label} width")
        h = _to_finite_float(max_y - min_y, f"{label} height")
        return w, h, (min_x, min_y, max_x, max_y)
    if all(k in mapping for k in ("min_x_mm", "min_y_mm", "max_x_mm", "max_y_mm")):
        min_x = _to_any_finite_float(mapping["min_x_mm"], f"{label}.min_x_mm")
        min_y = _to_any_finite_float(mapping["min_y_mm"], f"{label}.min_y_mm")
        max_x = _to_any_finite_float(mapping["max_x_mm"], f"{label}.max_x_mm")
        max_y = _to_any_finite_float(mapping["max_y_mm"], f"{label}.max_y_mm")
        w = _to_finite_float(max_x - min_x, f"{label} width")
        h = _to_finite_float(max_y - min_y, f"{label} height")
        return w, h, (min_x, min_y, max_x, max_y)

    if "length_mm" in mapping and "width_mm" in mapping and "height_mm" not in mapping:
        w = _to_finite_float(mapping["length_mm"], f"{label}.length_mm")
        h = _to_finite_float(mapping["width_mm"], f"{label}.width_mm")
        return w, h, (0.0, 0.0, w, h)
    if "length" in mapping and "width" in mapping and "height" not in mapping:
        w = _to_finite_float(mapping["length"], f"{label}.length")
        h = _to_finite_float(mapping["width"], f"{label}.width")
        return w, h, (0.0, 0.0, w, h)

    w_key = next((k for k in ("width_mm", "width", "x_mm", "dx_mm", "dx") if k in mapping), None)
    h_key = next((k for k in ("height_mm", "height", "y_mm", "dy_mm", "dy") if k in mapping), None)
    if w_key and h_key:
        w = _to_finite_float(mapping[w_key], f"{label}.{w_key}")
        h = _to_finite_float(mapping[h_key], f"{label}.{h_key}")
        ox = _to_any_finite_float(mapping.get("origin_x_mm", 0.0), f"{label}.origin_x_mm")
        oy = _to_any_finite_float(mapping.get("origin_y_mm", 0.0), f"{label}.origin_y_mm")
        return w, h, (ox, oy, ox + w, oy + h)

    raise ValueError(f"'{label}' is missing positive width/height dimensions: {mapping!r}.")


def _parse_outline_and_board(
    data: dict[str, Any],
) -> tuple[float, float, tuple[float, float, float, float], list[tuple[float, float]]]:
    board_raw = data.get("board_mm")
    outline_raw = data.get("outline_mm")

    if board_raw is None and outline_raw is None:
        raise ValueError(
            "EDA board JSON must contain 'board_mm' or 'outline_mm' with positive dimensions."
        )

    board_dims: tuple[float, float, tuple[float, float, float, float]] | None = None
    if board_raw is not None:
        if isinstance(board_raw, (list, tuple)) and len(board_raw) >= 2:
            w = _to_finite_float(board_raw[0], "board_mm[0]")
            h = _to_finite_float(board_raw[1], "board_mm[1]")
            board_dims = (w, h, (0.0, 0.0, w, h))
        elif isinstance(board_raw, dict):
            board_dims = _extract_rect_dims(board_raw, "board_mm")
        else:
            raise ValueError(f"Invalid 'board_mm' schema: {board_raw!r}.")

    outline_points: list[tuple[float, float]] = []
    outline_dims: tuple[float, float, tuple[float, float, float, float]] | None = None
    if outline_raw is not None:
        raw_pts: Any = None
        if isinstance(outline_raw, list):
            raw_pts = outline_raw
        elif isinstance(outline_raw, dict):
            for pk in ("points", "points_mm", "vertices", "polygon", "polygon_mm"):
                if pk in outline_raw:
                    raw_pts = outline_raw[pk]
                    break
            if raw_pts is None:
                outline_dims = _extract_rect_dims(outline_raw, "outline_mm")
        else:
            raise ValueError(f"Invalid 'outline_mm' schema: {outline_raw!r}.")

        if raw_pts is not None:
            if not isinstance(raw_pts, list) or len(raw_pts) < 3:
                raise ValueError("'outline_mm' polygon must contain at least 3 points.")
            outline_points = [_extract_xy_point(pt, f"outline_mm[{i}]") for i, pt in enumerate(raw_pts)]
            xs = [p[0] for p in outline_points]
            ys = [p[1] for p in outline_points]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            w = _to_finite_float(max_x - min_x, "outline_mm width")
            h = _to_finite_float(max_y - min_y, "outline_mm height")
            outline_dims = (w, h, (min_x, min_y, max_x, max_y))

    chosen = outline_dims or board_dims
    assert chosen is not None
    width_mm, height_mm, bounds = chosen
    if not outline_points:
        min_x, min_y, max_x, max_y = bounds
        outline_points = [
            (min_x, min_y),
            (max_x, min_y),
            (max_x, max_y),
            (min_x, max_y),
        ]
    return width_mm, height_mm, bounds, outline_points


def _normalize_fastener(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().upper().replace(" ", "")
    return s or None


def parse_eda_board_json(eda_spec: dict[str, Any] | str) -> ParsedEdaBoard:
    """Parse flexible `agent-eda-flow` PCB geometry JSON into a validated `ParsedEdaBoard`."""
    if isinstance(eda_spec, str):
        try:
            data = json.loads(eda_spec)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid EDA JSON string: {exc}") from exc
    else:
        data = eda_spec

    if not isinstance(data, dict):
        raise ValueError(f"EDA board specification must be a JSON object, got {type(data).__name__}.")

    width_mm, height_mm, bounds, outline_points = _parse_outline_and_board(data)

    raw_pcb_t = data.get("pcb_thickness_mm", data.get("board_thickness_mm"))
    if raw_pcb_t is None and isinstance(data.get("board_mm"), dict):
        raw_pcb_t = data["board_mm"].get("thickness_mm", data["board_mm"].get("pcb_thickness_mm"))
    pcb_thickness_mm = (
        1.6 if raw_pcb_t is None else _to_finite_float(raw_pcb_t, "pcb_thickness_mm")
    )

    # Mounting holes
    raw_holes = data.get("mounting_holes_mm", [])
    if raw_holes is None:
        raw_holes = []
    if not isinstance(raw_holes, list):
        raise ValueError("'mounting_holes_mm' must be a list.")

    mounting_holes: list[PcbHoleSpec] = []
    for idx, item in enumerate(raw_holes):
        lbl = f"mounting_holes_mm[{idx}]"
        if isinstance(item, (list, tuple)):
            if len(item) < 3:
                raise ValueError(f"'{lbl}' tuple/list must be [x_mm, y_mm, diameter_mm].")
            hx = _to_any_finite_float(item[0], f"{lbl}[0]")
            hy = _to_any_finite_float(item[1], f"{lbl}[1]")
            hd = _to_finite_float(item[2], f"{lbl}[2]")
            mounting_holes.append(PcbHoleSpec(x_mm=hx, y_mm=hy, diameter_mm=hd))
        elif isinstance(item, dict):
            hx, hy = _extract_xy_point(item, lbl)
            fastener = _normalize_fastener(
                item.get("fastener") or item.get("bolt_size") or item.get("screw_size")
            )
            d_key = next(
                (
                    k
                    for k in (
                        "diameter_mm",
                        "hole_diameter_mm",
                        "hole_dia_mm",
                        "dia_mm",
                        "dia",
                        "d",
                        "diameter",
                    )
                    if k in item
                ),
                None,
            )
            if d_key is not None:
                hd = _to_finite_float(item[d_key], f"{lbl}.{d_key}")
            elif fastener and fastener in METRIC_FASTENER_CLEARANCE:
                hd = METRIC_FASTENER_CLEARANCE[fastener]["clearance_close_mm"]
            else:
                raise ValueError(f"'{lbl}' is missing positive hole diameter ('diameter_mm').")
            raw_boss = item.get("boss_od_mm", item.get("standoff_od_mm"))
            boss_od = _to_finite_float(raw_boss, f"{lbl}.boss_od_mm") if raw_boss is not None else None
            mounting_holes.append(
                PcbHoleSpec(
                    x_mm=hx,
                    y_mm=hy,
                    diameter_mm=hd,
                    fastener=fastener,
                    boss_od_mm=boss_od,
                )
            )
        else:
            raise ValueError(f"Invalid mounting hole entry at '{lbl}': {item!r}.")

    # Tall components
    raw_comps = data.get("tall_components_mm", [])
    if raw_comps is None:
        raw_comps = []
    tall_components: list[TallComponentSpec] = []
    if isinstance(raw_comps, dict):
        for side_key, val in raw_comps.items():
            norm_side = _SIDE_ALIASES.get(
                str(side_key).strip().lower().removesuffix("_mm").removesuffix("_height")
            )
            if norm_side is None:
                if "bottom" in str(side_key).lower():
                    norm_side = "bottom"
                elif "top" in str(side_key).lower():
                    norm_side = "top"
            if norm_side is None:
                raise ValueError(f"Unknown component side in 'tall_components_mm': {side_key!r}.")
            h_val = _to_finite_float(val, f"tall_components_mm.{side_key}", allow_zero=True)
            tall_components.append(TallComponentSpec(ref=f"MAX_{norm_side.upper()}", side=norm_side, height_mm=h_val))
    elif isinstance(raw_comps, list):
        for idx, item in enumerate(raw_comps):
            lbl = f"tall_components_mm[{idx}]"
            if not isinstance(item, dict):
                raise ValueError(f"'{lbl}' must be an object.")
            ref = str(item.get("ref") or item.get("designator") or item.get("name") or f"COMP_{idx + 1}")
            side_raw = str(item.get("side") or item.get("layer") or "top").strip().lower()
            side = _SIDE_ALIASES.get(side_raw)
            if side is None:
                raise ValueError(f"'{lbl}' has unsupported side/layer {side_raw!r}; expected 'top' or 'bottom'.")
            h_key = next((k for k in ("height_mm", "max_height_mm", "height", "z_mm") if k in item), None)
            if h_key is None:
                raise ValueError(f"'{lbl}' is missing 'height_mm'.")
            ch = _to_finite_float(item[h_key], f"{lbl}.{h_key}", allow_zero=True)
            cx = _to_any_finite_float(item["x_mm"], f"{lbl}.x_mm") if "x_mm" in item else None
            cy = _to_any_finite_float(item["y_mm"], f"{lbl}.y_mm") if "y_mm" in item else None
            tall_components.append(TallComponentSpec(ref=ref, side=side, height_mm=ch, x_mm=cx, y_mm=cy))
    else:
        raise ValueError("'tall_components_mm' must be a list or summary dict.")

    max_top = max((c.height_mm for c in tall_components if c.side == "top"), default=0.0)
    max_bottom = max((c.height_mm for c in tall_components if c.side == "bottom"), default=0.0)

    # Edge connectors
    raw_conns = data.get("edge_connectors_mm", [])
    if raw_conns is None:
        raw_conns = []
    if not isinstance(raw_conns, list):
        raise ValueError("'edge_connectors_mm' must be a list.")

    min_x, min_y, max_x, max_y = bounds
    edge_connectors: list[EdgeConnectorSpec] = []
    for idx, item in enumerate(raw_conns):
        lbl = f"edge_connectors_mm[{idx}]"
        if not isinstance(item, dict):
            raise ValueError(f"'{lbl}' must be an object.")
        ref = str(item.get("ref") or item.get("name") or f"CONN_{idx + 1}")
        w_key = next((k for k in ("width_mm", "span_mm", "width") if k in item), None)
        h_key = next((k for k in ("height_mm", "height") if k in item), None)
        if w_key is None or h_key is None:
            raise ValueError(f"'{lbl}' must specify positive 'width_mm' and 'height_mm'.")
        cw = _to_finite_float(item[w_key], f"{lbl}.{w_key}")
        ch = _to_finite_float(item[h_key], f"{lbl}.{h_key}")
        z_off = _to_any_finite_float(item.get("z_offset_mm", 0.0), f"{lbl}.z_offset_mm")
        clr = _to_finite_float(item.get("clearance_mm", 0.5), f"{lbl}.clearance_mm", allow_zero=True)

        raw_edge = item.get("edge") or item.get("side")
        if raw_edge is not None:
            edge = _EDGE_ALIASES.get(str(raw_edge).strip().lower())
            if edge is None:
                raise ValueError(f"'{lbl}' has invalid edge {raw_edge!r}; expected left/right/top/bottom.")
            if "offset_mm" in item:
                offset = _to_any_finite_float(item["offset_mm"], f"{lbl}.offset_mm")
            elif edge in ("left", "right") and ("y_mm" in item or "y" in item):
                y_val = _to_any_finite_float(item.get("y_mm", item.get("y")), f"{lbl}.y_mm")
                offset = y_val - min_y
            elif edge in ("top", "bottom") and ("x_mm" in item or "x" in item):
                x_val = _to_any_finite_float(item.get("x_mm", item.get("x")), f"{lbl}.x_mm")
                offset = x_val - min_x
            else:
                offset = (height_mm / 2.0) if edge in ("left", "right") else (width_mm / 2.0)
        elif ("x_mm" in item or "x" in item) and ("y_mm" in item or "y" in item):
            px, py = _extract_xy_point(item, lbl)
            dists = {
                "left": abs(px - min_x),
                "right": abs(max_x - px),
                "bottom": abs(py - min_y),
                "top": abs(max_y - py),
            }
            edge = min(dists, key=lambda k: dists[k])
            offset = (py - min_y) if edge in ("left", "right") else (px - min_x)
        else:
            raise ValueError(f"'{lbl}' must provide 'edge' (left/right/top/bottom) or (x_mm, y_mm).")

        edge_connectors.append(
            EdgeConnectorSpec(
                ref=ref,
                edge=edge,
                offset_mm=offset,
                width_mm=cw,
                height_mm=ch,
                z_offset_mm=z_off,
                clearance_mm=clr,
            )
        )

    embedded_enc = {}
    for ek in ("enclosure", "enclosure_mm", "mechanical"):
        if isinstance(data.get(ek), dict):
            embedded_enc.update(data[ek])

    return ParsedEdaBoard(
        width_mm=width_mm,
        height_mm=height_mm,
        pcb_thickness_mm=pcb_thickness_mm,
        bounds_mm=bounds,
        outline_points_mm=outline_points,
        mounting_holes=mounting_holes,
        tall_components=tall_components,
        edge_connectors=edge_connectors,
        max_top_height_mm=max_top,
        max_bottom_height_mm=max_bottom,
        embedded_enclosure=embedded_enc,
    )


def _match_metric_fastener(diameter_mm: float) -> str | None:
    best: tuple[float, str] | None = None
    for name, spec in METRIC_FASTENER_CLEARANCE.items():
        if spec["clearance_close_mm"] <= diameter_mm <= spec["clearance_loose_mm"] + 0.5:
            diff = abs(diameter_mm - spec["clearance_medium_mm"])
            if best is None or diff < best[0]:
                best = (diff, name)
    return best[1] if best else None


def _resolve_enclosure_params(
    board: ParsedEdaBoard,
    enclosure_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(board.embedded_enclosure)
    if enclosure_params:
        merged.update({k: v for k, v in enclosure_params.items() if v is not None})

    wall_t = _to_finite_float(merged.get("wall_thickness_mm", 2.0), "wall_thickness_mm")
    base_t = _to_finite_float(merged.get("base_thickness_mm", 2.0), "base_thickness_mm")
    default_fastener = _normalize_fastener(merged.get("fastener") or merged.get("bolt_size"))

    if "enclosure_outer_mm" in merged:
        outer = merged["enclosure_outer_mm"]
        if not isinstance(outer, (list, tuple)) or len(outer) < 2:
            raise ValueError("'enclosure_outer_mm' must be [outer_length_mm, outer_width_mm].")
        outer_l = _to_finite_float(outer[0], "enclosure_outer_mm[0]")
        outer_w = _to_finite_float(outer[1], "enclosure_outer_mm[1]")
        gap_x = (outer_l - 2.0 * wall_t - board.width_mm) / 2.0
        gap_y = (outer_w - 2.0 * wall_t - board.height_mm) / 2.0
        pcb_wall_gap = min(gap_x, gap_y)
    elif "inner_length_mm" in merged and "inner_width_mm" in merged:
        inner_l = _to_finite_float(merged["inner_length_mm"], "inner_length_mm")
        inner_w = _to_finite_float(merged["inner_width_mm"], "inner_width_mm")
        gap_x = (inner_l - board.width_mm) / 2.0
        gap_y = (inner_w - board.height_mm) / 2.0
        pcb_wall_gap = min(gap_x, gap_y)
        outer_l = inner_l + 2.0 * wall_t
        outer_w = inner_w + 2.0 * wall_t
    else:
        pcb_wall_gap = _to_any_finite_float(merged.get("pcb_wall_gap_mm", 2.0), "pcb_wall_gap_mm")
        outer_l = board.width_mm + 2.0 * (pcb_wall_gap + wall_t)
        outer_w = board.height_mm + 2.0 * (pcb_wall_gap + wall_t)

    standoff_default = max(4.0, round(board.max_bottom_height_mm + 1.5, 3))
    standoff_h = _to_any_finite_float(
        merged.get("standoff_height_mm", standoff_default), "standoff_height_mm"
    )

    lid_default = round(board.max_top_height_mm + board.pcb_thickness_mm + 2.0, 3)
    lid_h = _to_any_finite_float(
        merged.get("lid_interior_height_mm", lid_default), "lid_interior_height_mm"
    )

    global_boss_od = (
        _to_any_finite_float(merged["boss_od_mm"], "boss_od_mm")
        if "boss_od_mm" in merged
        else None
    )
    fillet_r = _to_finite_float(merged.get("fillet_radius_mm", 2.0), "fillet_radius_mm", allow_zero=True)
    material = str(merged.get("material", "Aluminum 6061"))

    resolved_holes: list[dict[str, Any]] = []
    cx, cy = board.center_mm
    for idx, hole in enumerate(board.mounting_holes):
        eff_fastener = hole.fastener or default_fastener
        inferred = eff_fastener or _match_metric_fastener(hole.diameter_mm)
        min_boss_for_fastener = (
            METRIC_FASTENER_CLEARANCE[inferred]["min_boss_od_mm"]
            if inferred in METRIC_FASTENER_CLEARANCE
            else hole.diameter_mm + MIN_BOSS_WALL_RADIAL_SUM_MM
        )
        eff_boss_od = (
            hole.boss_od_mm
            if hole.boss_od_mm is not None
            else (
                global_boss_od
                if global_boss_od is not None
                else max(round(hole.diameter_mm + 3.0, 3), min_boss_for_fastener)
            )
        )
        resolved_holes.append(
            {
                "index": idx + 1,
                "board_x_mm": round(hole.x_mm, 4),
                "board_y_mm": round(hole.y_mm, 4),
                "centered_x_mm": round(hole.x_mm - cx, 4),
                "centered_y_mm": round(hole.y_mm - cy, 4),
                "diameter_mm": round(hole.diameter_mm, 4),
                "declared_fastener": eff_fastener,
                "matched_fastener": inferred,
                "boss_od_mm": round(eff_boss_od, 4),
                "min_boss_od_mm": round(hole.diameter_mm + MIN_BOSS_WALL_RADIAL_SUM_MM, 4),
            }
        )

    return {
        "pcb_wall_gap_mm": round(pcb_wall_gap, 4),
        "wall_thickness_mm": round(wall_t, 4),
        "base_thickness_mm": round(base_t, 4),
        "standoff_height_mm": round(standoff_h, 4),
        "lid_interior_height_mm": round(lid_h, 4),
        "outer_length_mm": round(outer_l, 4),
        "outer_width_mm": round(outer_w, 4),
        "inner_length_mm": round(outer_l - 2.0 * wall_t, 4),
        "inner_width_mm": round(outer_w - 2.0 * wall_t, 4),
        "total_tray_height_mm": round(base_t + standoff_h + lid_h, 4),
        "fillet_radius_mm": round(fillet_r, 4),
        "material": material,
        "default_fastener": default_fastener,
        "holes": resolved_holes,
    }


def validate_eda_clearances(
    board: ParsedEdaBoard | dict[str, Any] | str,
    enclosure_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate all mechanical, standoff, lid, boss, and fastener clearances for a PCB enclosure."""
    parsed = board if isinstance(board, ParsedEdaBoard) else parse_eda_board_json(board)
    enc = _resolve_enclosure_params(parsed, enclosure_params)

    findings: list[dict[str, Any]] = []

    def _add(rule_id: str, severity: str, title: str, message: str, suggestion: str) -> None:
        findings.append(
            {
                "rule_id": rule_id,
                "severity": severity,
                "title": title,
                "message": message,
                "suggestion": suggestion,
            }
        )

    # 1. PCB-to-wall gap >= 1.5 mm
    gap = enc["pcb_wall_gap_mm"]
    if gap < MIN_PCB_WALL_GAP_MM:
        _add(
            "EDA-CLR-WALL-001",
            "error",
            "Insufficient PCB-to-wall clearance",
            f"PCB-to-wall gap {gap:.3f} mm is below minimum {MIN_PCB_WALL_GAP_MM:.2f} mm.",
            f"Increase tray inner dimensions or pcb_wall_gap_mm to >= {MIN_PCB_WALL_GAP_MM:.1f} mm.",
        )

    # 2. Standoff height >= max_bottom_height_mm + 0.5 mm
    req_standoff = round(parsed.max_bottom_height_mm + MIN_BOTTOM_STANDOFF_CLEARANCE_MM, 4)
    if enc["standoff_height_mm"] < req_standoff:
        _add(
            "EDA-CLR-STANDOFF-001",
            "error",
            "Standoff height too low for bottom PCB components",
            (
                f"standoff_height_mm ({enc['standoff_height_mm']:.3f} mm) < "
                f"max_bottom_height_mm ({parsed.max_bottom_height_mm:.3f} mm) + "
                f"{MIN_BOTTOM_STANDOFF_CLEARANCE_MM:.2f} mm = {req_standoff:.3f} mm."
            ),
            f"Increase standoff_height_mm to >= {req_standoff:.2f} mm.",
        )

    # 3. Lid interior height >= tallest top component + PCB thickness (+ 0.5 mm safety gap)
    min_no_crash = round(parsed.max_top_height_mm + parsed.pcb_thickness_mm, 4)
    req_lid = round(min_no_crash + MIN_LID_TOP_CLEARANCE_MM, 4)
    if enc["lid_interior_height_mm"] < req_lid:
        _add(
            "EDA-CLR-LID-001",
            "error",
            "Lid interior height conflicts with tallest top component + PCB thickness",
            (
                f"lid_interior_height_mm ({enc['lid_interior_height_mm']:.3f} mm) < "
                f"tallest top component ({parsed.max_top_height_mm:.3f} mm) + "
                f"PCB thickness ({parsed.pcb_thickness_mm:.3f} mm) + "
                f"{MIN_LID_TOP_CLEARANCE_MM:.2f} mm = {req_lid:.3f} mm."
            ),
            f"Increase lid_interior_height_mm to >= {req_lid:.2f} mm.",
        )

    # 4 & 5. Mounting hole boss OD + Metric fastener clearance table (M2, M2.5, M3, M4)
    min_x, min_y, max_x, max_y = parsed.bounds_mm
    for h in enc["holes"]:
        hd = h["diameter_mm"]
        boss_od = h["boss_od_mm"]
        req_boss_od = h["min_boss_od_mm"]
        if boss_od < req_boss_od:
            _add(
                "EDA-CLR-BOSS-001",
                "error",
                "Mounting hole standoff boss OD too thin",
                (
                    f"Hole #{h['index']} at ({h['board_x_mm']}, {h['board_y_mm']}) "
                    f"boss_od_mm ({boss_od:.3f} mm) < hole_dia ({hd:.3f} mm) + "
                    f"{MIN_BOSS_WALL_RADIAL_SUM_MM:.1f} mm = {req_boss_od:.3f} mm."
                ),
                f"Increase boss_od_mm to >= {req_boss_od:.2f} mm (1.2 mm min radial wall).",
            )

        bx, by = h["board_x_mm"], h["board_y_mm"]
        if not (min_x <= bx <= max_x and min_y <= by <= max_y):
            _add(
                "EDA-HOLE-BOUNDS-001",
                "error",
                "Mounting hole lies outside PCB outline bounds",
                f"Hole #{h['index']} at ({bx}, {by}) is outside board bounds {parsed.bounds_mm}.",
                "Verify coordinate origin alignment between board outline and mounting_holes_mm.",
            )

        declared = h["declared_fastener"]
        if declared is not None:
            if declared not in METRIC_FASTENER_CLEARANCE:
                _add(
                    "EDA-CLR-FASTENER-001",
                    "error",
                    "Unsupported PCB metric fastener size",
                    f"Hole #{h['index']} specifies '{declared}', supported PCB fasteners: {sorted(METRIC_FASTENER_CLEARANCE)}.",
                    "Use M2, M2.5, M3, or M4 from METRIC_FASTENER_CLEARANCE.",
                )
            else:
                spec = METRIC_FASTENER_CLEARANCE[declared]
                if hd < spec["clearance_close_mm"]:
                    _add(
                        "EDA-CLR-FASTENER-001",
                        "error",
                        "PCB mounting hole too small for metric fastener",
                        (
                            f"Hole #{h['index']} D={hd:.3f} mm is below {declared} close clearance "
                            f"({spec['clearance_close_mm']:.2f} mm)."
                        ),
                        f"Enlarge hole diameter to {spec['clearance_medium_mm']:.1f} mm (ISO 273 medium fit for {declared}).",
                    )
                elif hd > spec["clearance_loose_mm"] + 0.6:
                    _add(
                        "EDA-CLR-FASTENER-002",
                        "warning",
                        "Oversized PCB mounting hole for metric fastener",
                        (
                            f"Hole #{h['index']} D={hd:.3f} mm exceeds {declared} loose clearance "
                            f"({spec['clearance_loose_mm']:.2f} mm)."
                        ),
                        f"Reduce hole diameter to <= {spec['clearance_loose_mm']:.1f} mm or add flat washer.",
                    )
        elif hd < METRIC_FASTENER_CLEARANCE["M2"]["clearance_close_mm"]:
            _add(
                "EDA-CLR-FASTENER-002",
                "warning",
                "Mounting hole smaller than standard M2 clearance",
                f"Hole #{h['index']} D={hd:.3f} mm is smaller than M2 close clearance (2.2 mm).",
                "Confirm custom pin/rivet intent or enlarge to >= 2.2 mm for M2 screw mounting.",
            )

    if not enc["holes"]:
        _add(
            "EDA-INFO-NO-HOLES",
            "warning",
            "No PCB mounting holes defined",
            "PCB JSON contains 0 mounting holes; tray relies on perimeter slot/edge retention.",
            "Add M2/M2.5/M3/M4 mounting holes in mounting_holes_mm for rigid standoff fastening.",
        )

    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]

    return {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "checks": {
            "pcb_wall_gap_mm": enc["pcb_wall_gap_mm"],
            "min_pcb_wall_gap_mm": MIN_PCB_WALL_GAP_MM,
            "standoff_height_mm": enc["standoff_height_mm"],
            "required_standoff_height_mm": req_standoff,
            "lid_interior_height_mm": enc["lid_interior_height_mm"],
            "required_lid_interior_height_mm": req_lid,
            "pcb_thickness_mm": parsed.pcb_thickness_mm,
            "max_top_component_mm": parsed.max_top_height_mm,
            "max_bottom_component_mm": parsed.max_bottom_height_mm,
            "hole_count": len(enc["holes"]),
            "fastener_table": METRIC_FASTENER_CLEARANCE,
        },
        "enclosure": enc,
        "findings": findings,
        "violations": errors,
    }


def _connector_cutout_rect(
    conn: EdgeConnectorSpec,
    board: ParsedEdaBoard,
    enc: dict[str, Any],
) -> tuple[float, float, float, float]:
    """Return centered (x_min, y_min, x_max, y_max) bottom-plate/wall slot bounds for a connector."""
    min_x, min_y, max_x, max_y = board.bounds_mm
    cx, cy = board.center_mm
    half_ol = enc["outer_length_mm"] / 2.0
    half_ow = enc["outer_width_mm"] / 2.0
    slot_depth = enc["wall_thickness_mm"] + enc["pcb_wall_gap_mm"] + 0.5
    half_span = conn.width_mm / 2.0 + conn.clearance_mm

    if conn.edge == "left":
        x1 = -half_ol
        x2 = min(-half_ol + slot_depth, half_ol)
        y_mid = (min_y + conn.offset_mm) - cy
        return (x1, y_mid - half_span, x2, y_mid + half_span)
    if conn.edge == "right":
        x1 = max(half_ol - slot_depth, -half_ol)
        x2 = half_ol
        y_mid = (min_y + conn.offset_mm) - cy
        return (x1, y_mid - half_span, x2, y_mid + half_span)
    if conn.edge == "bottom":
        y1 = -half_ow
        y2 = min(-half_ow + slot_depth, half_ow)
        x_mid = (min_x + conn.offset_mm) - cx
        return (x_mid - half_span, y1, x_mid + half_span, y2)
    # top
    y1 = max(half_ow - slot_depth, -half_ow)
    y2 = half_ow
    x_mid = (min_x + conn.offset_mm) - cx
    return (x_mid - half_span, y1, x_mid + half_span, y2)


def _lwpolyline_lines(layer: str, pts: list[tuple[float, float]], *, closed: bool = True) -> list[str]:
    out = [
        "0",
        "LWPOLYLINE",
        "8",
        layer,
        "90",
        str(len(pts)),
        "70",
        "1" if closed else "0",
    ]
    for x, y in pts:
        out.extend(["10", f"{x:.4f}", "20", f"{y:.4f}"])
    return out


def render_enclosure_dxf(board: ParsedEdaBoard, resolved_enclosure: dict[str, Any]) -> str:
    """Render an ASCII R12/R2000 DXF bottom-plate cutout drawing compatible with `audit_dxf_file()`."""
    half_l = resolved_enclosure["outer_length_mm"] / 2.0
    half_w = resolved_enclosure["outer_width_mm"] / 2.0
    cx, cy = board.center_mm

    lines: list[str] = [
        "0", "SECTION", "2", "HEADER",
        "9", "$INSUNITS", "70", "4",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
    ]

    # 1. Outer enclosure bottom-plate contour
    lines.extend(
        _lwpolyline_lines(
            "CUT_OUTER",
            [(-half_l, -half_w), (half_l, -half_w), (half_l, half_w), (-half_l, half_w)],
            closed=True,
        )
    )

    # 2. Centered PCB reference outline
    pcb_pts = [(x - cx, y - cy) for x, y in board.outline_points_mm]
    lines.extend(_lwpolyline_lines("PCB_OUTLINE", pcb_pts, closed=True))

    # 3. Mounting holes as DXF CIRCLEs
    for h in resolved_enclosure["holes"]:
        lines.extend(
            [
                "0", "CIRCLE",
                "8", "MOUNTING_HOLES",
                "10", f"{h['centered_x_mm']:.4f}",
                "20", f"{h['centered_y_mm']:.4f}",
                "40", f"{h['diameter_mm'] / 2.0:.4f}",
            ]
        )

    # 4. Edge connector cutout slots
    for conn in board.edge_connectors:
        x1, y1, x2, y2 = _connector_cutout_rect(conn, board, resolved_enclosure)
        lines.extend(
            _lwpolyline_lines(
                "CONNECTOR_SLOTS",
                [(x1, y1), (x2, y1), (x2, y2), (x1, y2)],
                closed=True,
            )
        )

    lines.extend(["0", "ENDSEC", "0", "EOF"])
    return "\n".join(lines) + "\n"


def build_enclosure_steps(
    part_name: str,
    board: ParsedEdaBoard,
    resolved_enclosure: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compile a deterministic `pcb_enclosure_tray` batch step list for `runner.py`."""
    outer_l = float(resolved_enclosure["outer_length_mm"])
    outer_w = float(resolved_enclosure["outer_width_mm"])
    base_t = float(resolved_enclosure["base_thickness_mm"])
    material = str(resolved_enclosure["material"])
    fillet_r = float(resolved_enclosure["fillet_radius_mm"])
    holes = resolved_enclosure["holes"]

    steps: list[dict[str, Any]] = [
        {"action": "new_part", "params": {"name": part_name, "material": material}},
        {
            "action": "extrude_box",
            "params": {
                "name": "EnclosureTrayBase",
                "length_mm": outer_l,
                "width_mm": outer_w,
                "thickness_mm": base_t,
            },
        },
    ]

    if holes:
        avg_dia = sum(float(h["diameter_mm"]) for h in holes) / len(holes)
        positions = [(float(h["centered_x_mm"]), float(h["centered_y_mm"])) for h in holes]
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "PcbMountingHoles",
                    "diameter_mm": round(avg_dia, 4),
                    "depth_mm": base_t,
                    "positions_mm": positions,
                    "through_all": True,
                },
            }
        )

    if fillet_r > 0 and fillet_r < min(outer_l, outer_w) / 2.0:
        steps.append(
            {
                "action": "add_fillet",
                "params": {
                    "name": "TrayCornerFillet",
                    "radius_mm": fillet_r,
                    "edge_query": "outer_vertical",
                },
            }
        )

    steps.append(
        {
            "action": "set_custom_properties",
            "params": {
                "properties": {
                    "PartNo": part_name,
                    "Material": material,
                    "BlockTemplate": "pcb_enclosure_tray",
                    "Category": "enclosure",
                    "PcbSizeMm": f"{board.width_mm:g}x{board.height_mm:g}x{board.pcb_thickness_mm:g}",
                    "PcbWallGapMm": f"{resolved_enclosure['pcb_wall_gap_mm']:g}",
                    "StandoffHeightMm": f"{resolved_enclosure['standoff_height_mm']:g}",
                    "LidInteriorHeightMm": f"{resolved_enclosure['lid_interior_height_mm']:g}",
                }
            },
        }
    )
    return steps


def build_enclosure_vba(
    part_name: str,
    board: ParsedEdaBoard,
    resolved_enclosure: dict[str, Any],
) -> str:
    """Emit a deterministic SolidWorks VBA macro building the tray, cavity, standoffs, and holes."""
    ol_m = resolved_enclosure["outer_length_mm"] / 1000.0
    ow_m = resolved_enclosure["outer_width_mm"] / 1000.0
    il_m = resolved_enclosure["inner_length_mm"] / 1000.0
    iw_m = resolved_enclosure["inner_width_mm"] / 1000.0
    base_m = resolved_enclosure["base_thickness_mm"] / 1000.0
    standoff_m = resolved_enclosure["standoff_height_mm"] / 1000.0
    total_h_m = resolved_enclosure["total_tray_height_mm"] / 1000.0
    cavity_depth_m = max(total_h_m - base_m, 0.001)
    material = str(resolved_enclosure["material"])

    lines = [
        f"' Auto-generated PCB Enclosure Tray VBA macro ({part_name})",
        f"' PCB: {board.width_mm}x{board.height_mm}x{board.pcb_thickness_mm} mm | "
        f"Gap: {resolved_enclosure['pcb_wall_gap_mm']} mm | Standoff: {resolved_enclosure['standoff_height_mm']} mm",
        "Option Explicit",
        "Sub main()",
        "    Dim swApp As SldWorks.SldWorks",
        "    Dim swModel As SldWorks.ModelDoc2",
        "    Set swApp = Application.SldWorks",
        "    Set swModel = swApp.ActiveDoc",
        "    If swModel Is Nothing Then Exit Sub",
        '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0',
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {ol_m / 2.0:.6f}, {ow_m / 2.0:.6f}, 0",
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, {total_h_m:.6f}, 0, "
        "False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False",
        "    ' Cut inner enclosure pocket",
        '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0',
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {il_m / 2.0:.6f}, {iw_m / 2.0:.6f}, 0",
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.FeatureManager.FeatureCut3 True, False, True, 0, 0, {cavity_depth_m:.6f}, 0, "
        "False, False, False, False, 0, 0, False, False, False, False, False, True, True, True, True, False, 0, 0, False",
    ]

    if resolved_enclosure["holes"]:
        lines.append("    ' Create standoff bosses and PCB mounting holes")
        lines.append('    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0')
        lines.append("    swModel.SketchManager.InsertSketch True")
        for h in resolved_enclosure["holes"]:
            xm = h["centered_x_mm"] / 1000.0
            ym = h["centered_y_mm"] / 1000.0
            rm_boss = (h["boss_od_mm"] / 1000.0) / 2.0
            lines.append(f"    swModel.SketchManager.CreateCircleByRadius {xm:.6f}, {ym:.6f}, 0, {rm_boss:.6f}")
        lines.append("    swModel.SketchManager.InsertSketch True")
        lines.append(
            f"    swModel.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, {base_m + standoff_m:.6f}, 0, "
            "False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False"
        )
        lines.append('    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0')
        lines.append("    swModel.SketchManager.InsertSketch True")
        for h in resolved_enclosure["holes"]:
            xm = h["centered_x_mm"] / 1000.0
            ym = h["centered_y_mm"] / 1000.0
            rm_hole = (h["diameter_mm"] / 1000.0) / 2.0
            lines.append(f"    swModel.SketchManager.CreateCircleByRadius {xm:.6f}, {ym:.6f}, 0, {rm_hole:.6f}")
        lines.append("    swModel.SketchManager.InsertSketch True")
        lines.append(
            "    swModel.FeatureManager.FeatureCut3 True, False, False, 1, 1, 0, 0, "
            "False, False, False, False, 0, 0, False, False, False, False, False, True, True, True, True, False, 0, 0, False"
        )

    lines.extend(
        [
            f'    swModel.Extension.CustomPropertyManager("").Add3 "Material", 30, "{material}", 2',
            f'    swModel.Extension.CustomPropertyManager("").Add3 "PartNo", 30, "{part_name}", 2',
            '    swModel.Extension.CustomPropertyManager("").Add3 "BlockTemplate", 30, "pcb_enclosure_tray", 2',
            "    swModel.ForceRebuild3 False",
            "End Sub",
        ]
    )
    return "\n".join(lines) + "\n"


def build_enclosure_cadquery(
    part_name: str,
    board: ParsedEdaBoard,
    resolved_enclosure: dict[str, Any],
) -> str:
    """Emit a deterministic headless CadQuery Python script for the PCB enclosure tray."""
    ol = resolved_enclosure["outer_length_mm"]
    ow = resolved_enclosure["outer_width_mm"]
    il = resolved_enclosure["inner_length_mm"]
    iw = resolved_enclosure["inner_width_mm"]
    base_t = resolved_enclosure["base_thickness_mm"]
    standoff_h = resolved_enclosure["standoff_height_mm"]
    total_h = resolved_enclosure["total_tray_height_mm"]
    pocket_depth = max(total_h - base_t, 1.0)
    fillet_r = resolved_enclosure["fillet_radius_mm"]

    lines = [
        f"# Auto-generated PCB Enclosure Tray CadQuery script ({part_name})",
        "import cadquery as cq",
        "",
        f"result = cq.Workplane('XY').box({ol:.3f}, {ow:.3f}, {total_h:.3f}, centered=(True, True, False))",
        (
            f"result = result.faces('>Z').workplane().rect({il:.3f}, {iw:.3f})"
            f".cutBlind(-{pocket_depth:.3f})"
        ),
    ]
    if fillet_r > 0 and fillet_r < min(ol, ow) / 2.0:
        lines.append(f"result = result.edges('|Z').fillet({fillet_r:.3f})")

    for h in resolved_enclosure["holes"]:
        hx = h["centered_x_mm"]
        hy = h["centered_y_mm"]
        boss_r = h["boss_od_mm"] / 2.0
        hole_d = h["diameter_mm"]
        lines.append(
            f"result = result.workplane(offset={base_t:.3f}).center({hx:.3f}, {hy:.3f})"
            f".circle({boss_r:.3f}).extrude({standoff_h:.3f})"
        )
        lines.append(
            f"result = result.workplane(offset={base_t + standoff_h:.3f}).center({hx:.3f}, {hy:.3f})"
            f".hole({hole_d:.3f}, {base_t + standoff_h:.3f})"
        )

    for conn in board.edge_connectors:
        x1, y1, x2, y2 = _connector_cutout_rect(conn, board, resolved_enclosure)
        cx_slot = (x1 + x2) / 2.0
        cy_slot = (y1 + y2) / 2.0
        sx = abs(x2 - x1)
        sy = abs(y2 - y1)
        z_floor = base_t + standoff_h + board.pcb_thickness_mm + conn.z_offset_mm
        cut_h = conn.height_mm + 2.0 * conn.clearance_mm
        lines.append(
            f"result = result.workplane(offset={z_floor:.3f}).center({cx_slot:.3f}, {cy_slot:.3f})"
            f".rect({sx:.3f}, {sy:.3f}).cutBlind({cut_h:.3f})"
        )

    lines.append(f"cq.exporters.export(result, '{part_name}.step')")
    return "\n".join(lines) + "\n"


def _render_enclosure_spec_md(
    part_name: str,
    board: ParsedEdaBoard,
    clearance_audit: dict[str, Any],
    dfm_report: dict[str, Any],
) -> str:
    enc = clearance_audit["enclosure"]
    checks = clearance_audit["checks"]
    lines = [
        f"# EDA-to-Mechanical PCB Enclosure Spec: {part_name}",
        "",
        f"- **PCB Size**: `{board.width_mm} x {board.height_mm} x {board.pcb_thickness_mm} mm`",
        f"- **Tray Outer Size**: `{enc['outer_length_mm']} x {enc['outer_width_mm']} x {enc['total_tray_height_mm']} mm`",
        f"- **Material**: `{enc['material']}`",
        f"- **Clearance Gate**: `{'PASS' if clearance_audit['passed'] else 'FAIL'}` "
        f"(errors={clearance_audit['error_count']}, warnings={clearance_audit['warning_count']})",
        f"- **DFM Gate**: `{'PASS' if dfm_report['passed'] else 'FAIL'}`",
        "",
        "## Mechanical Clearances",
        "",
        "| Check | Actual (mm) | Requirement (mm) |",
        "| :--- | ---: | ---: |",
        f"| PCB-to-wall gap | `{checks['pcb_wall_gap_mm']}` | `>= {checks['min_pcb_wall_gap_mm']}` |",
        f"| Standoff height | `{checks['standoff_height_mm']}` | `>= {checks['required_standoff_height_mm']}` |",
        f"| Lid interior height | `{checks['lid_interior_height_mm']}` | `>= {checks['required_lid_interior_height_mm']}` |",
    ]
    return "\n".join(lines) + "\n"


def compile_eda_enclosure(
    eda_spec: dict[str, Any] | str,
    *,
    enclosure_params: dict[str, Any] | None = None,
    part_name: str = "pcb_enclosure_v1",
    out_dir: str | Path | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Compile an `agent-eda-flow` PCB JSON into clearance validation, steps, VBA, CadQuery, and DXF."""
    board = parse_eda_board_json(eda_spec)
    clearance_audit = validate_eda_clearances(board, enclosure_params)
    if strict and not clearance_audit["passed"]:
        first_err = clearance_audit["violations"][0]["message"]
        raise ValueError(f"EDA mechanical clearance validation failed: {first_err}")

    enc = clearance_audit["enclosure"]
    steps = build_enclosure_steps(part_name, board, enc)
    vba_macro = build_enclosure_vba(part_name, board, enc)
    cadquery_code = build_enclosure_cadquery(part_name, board, enc)
    dxf_content = render_enclosure_dxf(board, enc)

    backend = MockSolidWorksBackend()
    policy = AgentPolicyEngine(tier=TrustTier.AUTONOMOUS)
    exec_result = run_batch_steps(backend, steps, policy=policy, dry_run=False)
    snap = backend.get_snapshot()
    dfm_report = audit_model_dfm(snap)

    artifacts: dict[str, str] = {}
    if out_dir is not None:
        od = Path(out_dir).resolve()
        od.mkdir(parents=True, exist_ok=True)
        step_path = od / f"{part_name}.step"
        dxf_path = od / f"{part_name}.dxf"
        svg_path = od / f"{part_name}_preview.svg"
        vba_path = od / f"{part_name}.bas"
        cq_path = od / f"{part_name}_cadquery.py"
        spec_path = od / f"{part_name}_spec.md"

        backend.export_file(str(step_path), fmt="step")
        dxf_path.write_text(dxf_content, encoding="utf-8")
        backend.capture_viewport(str(svg_path), view="Isometric")
        vba_path.write_text(vba_macro, encoding="utf-8")
        cq_path.write_text(cadquery_code, encoding="utf-8")
        spec_path.write_text(
            _render_enclosure_spec_md(part_name, board, clearance_audit, dfm_report),
            encoding="utf-8",
        )
        artifacts = {
            "step": str(step_path),
            "dxf": str(dxf_path),
            "preview_svg": str(svg_path),
            "solidworks_vba": str(vba_path),
            "cadquery_py": str(cq_path),
            "spec_md": str(spec_path),
        }

    return {
        "part_name": part_name,
        "block_id": "pcb_enclosure_tray",
        "board": board.to_dict(),
        "enclosure": enc,
        "clearance_audit": clearance_audit,
        "steps": steps,
        "batch_execution": exec_result,
        "snapshot": snap.to_dict(),
        "dfm_report": dfm_report,
        "solidworks_vba": vba_macro,
        "cadquery_python": cadquery_code,
        "dxf_content": dxf_content,
        "artifacts": artifacts,
    }
