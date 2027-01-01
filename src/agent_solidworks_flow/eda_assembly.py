"""End-to-End EDA-to-Multi-Part-Enclosure Assembly Compiler (`eda-assembly`).

Compiles a PCB board envelope JSON (`agent-eda-flow` or standalone spec) into a matched
2-part mechanical enclosure assembly (Base Tray + Top Lid + Standoffs + Sidewall I/O
Cutouts + Hardware BOM), emits parametric CadQuery Python, SolidWorks VBA, true unfolded
2D flat-pattern DXFs (base & lid), STEP files, and BOM JSON, and automatically executes
a 6-gate closed-loop verification pipeline:
1. EDA mechanical clearance audit (`validate_eda_clearances`)
2. Dual mate concentricity & ISO M2-M30 fastener audit (`audit_mate_alignment`: PCB<->Base & Base<->Lid)
3. Process-aware DFM audit (`audit_model_dfm` on both Base Tray and Top Lid)
4. Sheet-metal K-factor bend unfold, V-die flange gate, press-brake tonnage & hardened laser quote
5. 1D Worst-Case / RSS (3-sigma) / Modified-RSS tolerance stack-up (Z-height, XY-wall, connector cutouts)
6. Hardware BOM consistency audit (`audit_bom_consistency`)

Everything is rendered into a single zero-CDN HTML+SVG engineering signoff dossier.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .assembly_audit import METRIC_MATE_TABLE, audit_mate_alignment
from .dfm_audit import audit_model_dfm
from .eda_bridge import (
    ParsedEdaBoard,
    parse_eda_board_json,
    validate_eda_clearances,
)
from .neutral_audit import audit_bom_consistency, audit_dxf_file
from .policy import AgentPolicyEngine, TrustTier
from .runner import run_batch_steps
from .sheet_metal import (
    calculate_sheet_metal_bend,
    estimate_laser_quote,
    resolve_sheet_metal_material,
)
from .showcase import generate_mechanical_showcase
from .sw_backend import MockSolidWorksBackend
from .tolerance_stack import VALID_PASS_CRITERIA, analyze_tolerance_stack

VALID_ENCLOSURE_STYLES: tuple[str, ...] = ("sheet_metal_2pc", "cnc_2pc")

TOLERANCE_PRESETS: dict[str, dict[str, float]] = {
    "sheet_metal_standard": {
        "pcb_outline_tol_mm": 0.15,
        "pcb_hole_pos_tol_mm": 0.10,
        "pcb_thickness_tol_pct": 0.10,
        "standoff_height_tol_mm": 0.10,
        "standoff_pos_tol_mm": 0.15,
        "bend_position_tol_mm": 0.25,
        "cutout_laser_tol_mm": 0.15,
        "connector_smt_tol_mm": 0.15,
        "connector_body_tol_mm": 0.15,
        "tall_component_tol_mm": 0.25,
        "floor_flatness_tol_mm": 0.15,
    },
    "sheet_metal_tight": {
        "pcb_outline_tol_mm": 0.10,
        "pcb_hole_pos_tol_mm": 0.08,
        "pcb_thickness_tol_pct": 0.08,
        "standoff_height_tol_mm": 0.05,
        "standoff_pos_tol_mm": 0.08,
        "bend_position_tol_mm": 0.15,
        "cutout_laser_tol_mm": 0.08,
        "connector_smt_tol_mm": 0.10,
        "connector_body_tol_mm": 0.10,
        "tall_component_tol_mm": 0.15,
        "floor_flatness_tol_mm": 0.08,
    },
    "cnc_precision": {
        "pcb_outline_tol_mm": 0.12,
        "pcb_hole_pos_tol_mm": 0.08,
        "pcb_thickness_tol_pct": 0.08,
        "standoff_height_tol_mm": 0.05,
        "standoff_pos_tol_mm": 0.05,
        "bend_position_tol_mm": 0.08,
        "cutout_laser_tol_mm": 0.05,
        "connector_smt_tol_mm": 0.12,
        "connector_body_tol_mm": 0.12,
        "tall_component_tol_mm": 0.20,
        "floor_flatness_tol_mm": 0.05,
    },
}


def _lwpolyline(layer: str, pts: list[tuple[float, float]], *, closed: bool = True) -> list[str]:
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


def _dxf_line(layer: str, x1: float, y1: float, x2: float, y2: float) -> list[str]:
    return [
        "0",
        "LINE",
        "8",
        layer,
        "10",
        f"{x1:.4f}",
        "20",
        f"{y1:.4f}",
        "11",
        f"{x2:.4f}",
        "21",
        f"{y2:.4f}",
    ]


def _dxf_circle(layer: str, cx: float, cy: float, radius: float) -> list[str]:
    return [
        "0",
        "CIRCLE",
        "8",
        layer,
        "10",
        f"{cx:.4f}",
        "20",
        f"{cy:.4f}",
        "40",
        f"{radius:.4f}",
    ]


def _compute_sidewall_connector_cutouts(
    board: ParsedEdaBoard,
    enc: dict[str, Any],
    *,
    base_wall_height_mm: float,
    bend_deduction_mm: float,
    lid_skirt_mm: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute exact 3D sidewall & unfolded 2D flat-pattern cutout boxes for every edge connector."""
    min_x, min_y, _, _ = board.bounds_mm
    cx, cy = board.center_mm
    half_ol = enc["outer_length_mm"] / 2.0
    half_ow = enc["outer_width_mm"] / 2.0
    base_t = enc["base_thickness_mm"]
    standoff_h = enc["standoff_height_mm"]

    cutouts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for conn in board.edge_connectors:
        cut_w = conn.width_mm + 2.0 * conn.clearance_mm
        cut_h = conn.height_mm + 2.0 * conn.clearance_mm
        z_bottom = base_t + standoff_h + board.pcb_thickness_mm + conn.z_offset_mm - conn.clearance_mm
        z_top = z_bottom + cut_h

        # Flat-pattern outward coordinate from tray center along the unfolded flap:
        # at z = base_wall_height_mm, flat_r = half_span + base_wall_height_mm - bd (outer flap edge)
        if conn.edge in ("left", "right"):
            along_center = (min_y + conn.offset_mm) - cy
            sign = -1.0 if conn.edge == "left" else 1.0
            r_in = half_ol - bend_deduction_mm + z_bottom
            r_out = half_ol - bend_deduction_mm + z_top
            if sign < 0:
                fx1, fx2 = -r_out, -r_in
            else:
                fx1, fx2 = r_in, r_out
            fy1, fy2 = along_center - cut_w / 2.0, along_center + cut_w / 2.0
        else:
            along_center = (min_x + conn.offset_mm) - cx
            sign = -1.0 if conn.edge == "bottom" else 1.0
            r_in = half_ow - bend_deduction_mm + z_bottom
            r_out = half_ow - bend_deduction_mm + z_top
            fx1, fx2 = along_center - cut_w / 2.0, along_center + cut_w / 2.0
            if sign < 0:
                fy1, fy2 = -r_out, -r_in
            else:
                fy1, fy2 = r_in, r_out

        lid_skirt_bottom_z = base_wall_height_mm - lid_skirt_mm
        lid_notch_required = z_top > lid_skirt_bottom_z - 0.5
        exceeds_wall_top = z_top > base_wall_height_mm + 1e-6
        below_base_floor = z_bottom < base_t - 1e-6

        if exceeds_wall_top:
            warnings.append(
                {
                    "code": "CONN_EXCEEDS_WALL_TOP",
                    "severity": "error",
                    "ref": conn.ref,
                    "message": (
                        f"Connector {conn.ref} cutout top Z={z_top:.2f} mm exceeds base wall height "
                        f"{base_wall_height_mm:.2f} mm."
                    ),
                }
            )
        if below_base_floor:
            warnings.append(
                {
                    "code": "CONN_BELOW_FLOOR",
                    "severity": "error",
                    "ref": conn.ref,
                    "message": (
                        f"Connector {conn.ref} cutout bottom Z={z_bottom:.2f} mm cuts below base floor "
                        f"{base_t:.2f} mm."
                    ),
                }
            )
        if lid_notch_required and not exceeds_wall_top:
            warnings.append(
                {
                    "code": "CONN_LID_SKIRT_NOTCH",
                    "severity": "warning",
                    "ref": conn.ref,
                    "message": (
                        f"Connector {conn.ref} top Z={z_top:.2f} mm enters lid skirt zone "
                        f"(Z >= {lid_skirt_bottom_z:.2f} mm); auto-relieved on lid skirt flat pattern."
                    ),
                }
            )

        cutouts.append(
            {
                "ref": conn.ref,
                "edge": conn.edge,
                "along_center_mm": round(along_center, 4),
                "connector_width_mm": round(conn.width_mm, 4),
                "connector_height_mm": round(conn.height_mm, 4),
                "clearance_mm": round(conn.clearance_mm, 4),
                "cutout_width_mm": round(cut_w, 4),
                "cutout_height_mm": round(cut_h, 4),
                "z_bottom_mm": round(z_bottom, 4),
                "z_top_mm": round(z_top, 4),
                "flat_rect_mm": [round(fx1, 4), round(fy1, 4), round(fx2, 4), round(fy2, 4)],
                "lid_notch_required": lid_notch_required,
                "exceeds_wall_top": exceeds_wall_top,
                "below_base_floor": below_base_floor,
            }
        )

    return cutouts, warnings


def _render_cruciform_flat_dxf(
    *,
    outer_l: float,
    outer_w: float,
    flange_h: float,
    bd: float,
    ossb: float,
    mounting_holes: list[dict[str, Any]],
    lid_holes: list[dict[str, Any]],
    connector_cutouts: list[dict[str, Any]],
    pcb_outline_centered: list[tuple[float, float]] | None = None,
    corner_relief_mm: float = 1.5,
) -> tuple[str, dict[str, float]]:
    """Render an exact unfolded cruciform sheet-metal flat-pattern ASCII DXF."""
    # Exact developed span: flat_span = outer_span + 2 * flange_h - 2 * bd
    half_flat_x = outer_l / 2.0 + flange_h - bd
    half_flat_y = outer_w / 2.0 + flange_h - bd
    bend_x = max(outer_l / 2.0 - ossb + (2.0 * ossb - bd) / 2.0, 1.0)  # outer_l/2 - bd/2
    bend_y = max(outer_w / 2.0 - ossb + (2.0 * ossb - bd) / 2.0, 1.0)
    # Corner notch inner step stops at bend zone with small bend relief
    notch_x = max(bend_x - corner_relief_mm, 2.0)
    notch_y = max(bend_y - corner_relief_mm, 2.0)

    # 12-vertex cruciform outer contour (CCW)
    outer_pts: list[tuple[float, float]] = [
        (-notch_x, -half_flat_y),
        (notch_x, -half_flat_y),
        (notch_x, -notch_y),
        (half_flat_x, -notch_y),
        (half_flat_x, notch_y),
        (notch_x, notch_y),
        (notch_x, half_flat_y),
        (-notch_x, half_flat_y),
        (-notch_x, notch_y),
        (-half_flat_x, notch_y),
        (-half_flat_x, -notch_y),
        (-notch_x, -notch_y),
    ]

    lines: list[str] = [
        "0", "SECTION", "2", "HEADER",
        "9", "$ACADVER", "1", "AC1024",
        "9", "$INSUNITS", "70", "4",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
    ]
    lines.extend(_lwpolyline("CUT_OUTER", outer_pts, closed=True))

    # 4 Bend lines on BEND_LINES layer (not cut contours)
    lines.extend(_dxf_line("BEND_LINES", -notch_x, -bend_y, notch_x, -bend_y))
    lines.extend(_dxf_line("BEND_LINES", -notch_x, bend_y, notch_x, bend_y))
    lines.extend(_dxf_line("BEND_LINES", -bend_x, -notch_y, -bend_x, notch_y))
    lines.extend(_dxf_line("BEND_LINES", bend_x, -notch_y, bend_x, notch_y))

    if pcb_outline_centered:
        lines.extend(_lwpolyline("PCB_REF", pcb_outline_centered, closed=True))

    for h in mounting_holes:
        lines.extend(_dxf_circle("MOUNTING_HOLES", float(h["x_mm"]), float(h["y_mm"]), float(h["diameter_mm"]) / 2.0))

    for h in lid_holes:
        lines.extend(_dxf_circle("LID_MOUNT_HOLES", float(h["x_mm"]), float(h["y_mm"]), float(h["diameter_mm"]) / 2.0))

    for c in connector_cutouts:
        fx1, fy1, fx2, fy2 = c["flat_rect_mm"]
        lines.extend(
            _lwpolyline(
                "CONNECTOR_CUTOUTS",
                [(fx1, fy1), (fx2, fy1), (fx2, fy2), (fx1, fy2)],
                closed=True,
            )
        )

    lines.extend(["0", "ENDSEC", "0", "EOF"])
    meta = {
        "flat_width_mm": round(2.0 * half_flat_x, 4),
        "flat_height_mm": round(2.0 * half_flat_y, 4),
        "bend_line_x_mm": round(bend_x, 4),
        "bend_line_y_mm": round(bend_y, 4),
    }
    return "\n".join(lines) + "\n", meta


def _render_flat_plate_dxf(
    *,
    outer_l: float,
    outer_w: float,
    mounting_holes: list[dict[str, Any]],
    lid_holes: list[dict[str, Any]],
    pcb_outline_centered: list[tuple[float, float]] | None = None,
) -> tuple[str, dict[str, float]]:
    """Render a CNC flat-plate 2D DXF contour (no folded flaps)."""
    hx, hy = outer_l / 2.0, outer_w / 2.0
    lines: list[str] = [
        "0", "SECTION", "2", "HEADER",
        "9", "$ACADVER", "1", "AC1024",
        "9", "$INSUNITS", "70", "4",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
    ]
    lines.extend(_lwpolyline("CUT_OUTER", [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)], closed=True))
    if pcb_outline_centered:
        lines.extend(_lwpolyline("PCB_REF", pcb_outline_centered, closed=True))
    for h in mounting_holes:
        lines.extend(_dxf_circle("MOUNTING_HOLES", float(h["x_mm"]), float(h["y_mm"]), float(h["diameter_mm"]) / 2.0))
    for h in lid_holes:
        lines.extend(_dxf_circle("LID_MOUNT_HOLES", float(h["x_mm"]), float(h["y_mm"]), float(h["diameter_mm"]) / 2.0))
    lines.extend(["0", "ENDSEC", "0", "EOF"])
    return "\n".join(lines) + "\n", {
        "flat_width_mm": round(outer_l, 4),
        "flat_height_mm": round(outer_w, 4),
    }


def _build_assembly_tolerance_loops(
    board: ParsedEdaBoard,
    enc: dict[str, Any],
    *,
    base_wall_height_mm: float,
    lid_fit_clearance_mm: float,
    tols: dict[str, float],
    pass_criterion: str,
) -> list[dict[str, Any]]:
    """Synthesize real physical 1D tolerance stack-up loops from PCB & enclosure geometry."""
    loops: list[dict[str, Any]] = []
    base_t = float(enc["base_thickness_mm"])
    standoff_h = float(enc["standoff_height_mm"])
    inner_cavity_h = base_wall_height_mm - base_t  # = standoff_h + lid_interior_h
    pcb_t = float(board.pcb_thickness_mm)
    pcb_t_tol = round(pcb_t * tols["pcb_thickness_tol_pct"], 4)

    # Compute worst radial screw-to-hole float across mounting holes
    radial_floats: list[float] = []
    for h in enc["holes"]:
        f_key = h.get("declared_fastener") or h.get("matched_fastener") or "M3"
        nom_d = METRIC_MATE_TABLE.get(f_key, METRIC_MATE_TABLE["M3"])["nominal_mm"]
        radial_floats.append(max(0.0, (float(h["diameter_mm"]) - nom_d) / 2.0))
    fastener_float_mm = round(max(radial_floats), 4) if radial_floats else 0.15

    # 1. Z-Axis Top Component-to-Lid Clearance Loop (Floor datum -> Lid underside vs Floor -> Standoff -> PCB -> Top Comp)
    loops.append(
        {
            "loop_id": "TOL-Z-TOP",
            "title": "Z-Axis Top Component to Lid Underside Clearance",
            "axis": "Z",
            "target_min_mm": 0.0,
            "pass_criterion": pass_criterion,
            "contributors": [
                {
                    "name": "Enclosure Inner Cavity Height",
                    "nominal_mm": round(inner_cavity_h, 4),
                    "bilateral_tol_mm": tols["bend_position_tol_mm"],
                    "direction": "+1",
                    "process": "enclosure_wall_z",
                },
                {
                    "name": "PCB Standoff Height",
                    "nominal_mm": round(standoff_h, 4),
                    "bilateral_tol_mm": tols["standoff_height_tol_mm"],
                    "direction": "-1",
                    "process": "standoff_machined",
                },
                {
                    "name": "PCB Laminate Thickness",
                    "nominal_mm": round(pcb_t, 4),
                    "bilateral_tol_mm": pcb_t_tol,
                    "direction": "-1",
                    "process": "pcb_fab",
                },
                {
                    "name": "Tallest Top Component Height",
                    "nominal_mm": round(board.max_top_height_mm, 4),
                    "bilateral_tol_mm": tols["tall_component_tol_mm"] if board.max_top_height_mm > 0 else 0.0,
                    "direction": "-1",
                    "process": "tall_component",
                },
                {
                    "name": "Lid Flatness / Bow",
                    "nominal_mm": 0.0,
                    "bilateral_tol_mm": tols["floor_flatness_tol_mm"],
                    "direction": "-1",
                    "process": "sheet_flatness",
                },
            ],
        }
    )

    # 2. Z-Axis Bottom Component-to-Base Floor Clearance Loop (when bottom components exist)
    if board.max_bottom_height_mm > 0.0:
        loops.append(
            {
                "loop_id": "TOL-Z-BOT",
                "title": "Z-Axis Bottom Component to Base Floor Clearance",
                "axis": "Z",
                "target_min_mm": 0.0,
                "pass_criterion": pass_criterion,
                "contributors": [
                    {
                        "name": "PCB Standoff Height",
                        "nominal_mm": round(standoff_h, 4),
                        "bilateral_tol_mm": tols["standoff_height_tol_mm"],
                        "direction": "+1",
                        "process": "standoff_machined",
                    },
                    {
                        "name": "Tallest Bottom Component / Lead",
                        "nominal_mm": round(board.max_bottom_height_mm, 4),
                        "bilateral_tol_mm": tols["tall_component_tol_mm"],
                        "direction": "-1",
                        "process": "tall_component",
                    },
                    {
                        "name": "Base Floor Flatness",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["floor_flatness_tol_mm"],
                        "direction": "-1",
                        "process": "sheet_flatness",
                    },
                ],
            }
        )

    # 3. XY Per-Side PCB Edge-to-Inner-Wall Clearance Loop
    loops.append(
        {
            "loop_id": "TOL-XY-WALL",
            "title": "XY Per-Side PCB Edge to Enclosure Inner Wall Clearance",
            "axis": "X",
            "target_min_mm": 0.0,
            "pass_criterion": pass_criterion,
            "contributors": [
                {
                    "name": "Enclosure Half-Inner Span",
                    "nominal_mm": round(enc["inner_length_mm"] / 2.0, 4),
                    "bilateral_tol_mm": tols["bend_position_tol_mm"],
                    "direction": "+1",
                    "process": "press_brake_bend",
                },
                {
                    "name": "PCB Half-Outline Width",
                    "nominal_mm": round(board.width_mm / 2.0, 4),
                    "bilateral_tol_mm": tols["pcb_outline_tol_mm"],
                    "direction": "-1",
                    "process": "pcb_outline",
                },
                {
                    "name": "Base Standoff Hole Position",
                    "nominal_mm": 0.0,
                    "bilateral_tol_mm": tols["standoff_pos_tol_mm"],
                    "direction": "-1",
                    "process": "laser_cut",
                },
                {
                    "name": "PCB Mounting Hole Position",
                    "nominal_mm": 0.0,
                    "bilateral_tol_mm": tols["pcb_hole_pos_tol_mm"],
                    "direction": "-1",
                    "process": "pcb_hole_pos",
                },
                {
                    "name": "PCB Screw-to-Hole Radial Float",
                    "nominal_mm": 0.0,
                    "bilateral_tol_mm": fastener_float_mm,
                    "direction": "-1",
                    "process": "fastener_float",
                },
            ],
        }
    )

    # 4. Lid-to-Base Radial Slip Fit Loop
    loops.append(
        {
            "loop_id": "TOL-LID-FIT",
            "title": "Top Lid Skirt to Base Outer Wall Per-Side Slip Fit",
            "axis": "X",
            "target_min_mm": 0.0,
            "pass_criterion": pass_criterion,
            "contributors": [
                {
                    "name": "Lid Inner Half-Span",
                    "nominal_mm": round(enc["outer_length_mm"] / 2.0 + lid_fit_clearance_mm, 4),
                    "bilateral_tol_mm": tols["bend_position_tol_mm"],
                    "direction": "+1",
                    "process": "press_brake_bend",
                },
                {
                    "name": "Base Outer Half-Span",
                    "nominal_mm": round(enc["outer_length_mm"] / 2.0, 4),
                    "bilateral_tol_mm": tols["bend_position_tol_mm"],
                    "direction": "-1",
                    "process": "press_brake_bend",
                },
            ],
        }
    )

    # 5. Per-Edge-Connector Cutout Alignment Loops (Lateral + Vertical Z)
    for conn in board.edge_connectors:
        lat_axis = "Y" if conn.edge in ("left", "right") else "X"
        loops.append(
            {
                "loop_id": f"TOL-CONN-{conn.ref}-LAT",
                "title": f"Connector {conn.ref} ({conn.edge}) Lateral Cutout Alignment",
                "axis": lat_axis,
                "target_min_mm": 0.0,
                "pass_criterion": pass_criterion,
                "contributors": [
                    {
                        "name": f"{conn.ref} Wall Cutout Half-Width",
                        "nominal_mm": round(conn.width_mm / 2.0 + conn.clearance_mm, 4),
                        "bilateral_tol_mm": tols["cutout_laser_tol_mm"],
                        "direction": "+1",
                        "process": "laser_cut",
                    },
                    {
                        "name": f"{conn.ref} Connector Body Half-Width",
                        "nominal_mm": round(conn.width_mm / 2.0, 4),
                        "bilateral_tol_mm": tols["connector_body_tol_mm"],
                        "direction": "-1",
                        "process": "connector_body",
                    },
                    {
                        "name": f"{conn.ref} SMT/THT Placement on PCB",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["connector_smt_tol_mm"],
                        "direction": "-1",
                        "process": "pcb_smt_placement",
                    },
                    {
                        "name": "PCB Mounting Hole Position",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["pcb_hole_pos_tol_mm"],
                        "direction": "-1",
                        "process": "pcb_hole_pos",
                    },
                    {
                        "name": "PCB Screw-to-Hole Radial Float",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": fastener_float_mm,
                        "direction": "-1",
                        "process": "fastener_float",
                    },
                    {
                        "name": "Base Standoff Hole Position",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["standoff_pos_tol_mm"],
                        "direction": "-1",
                        "process": "laser_cut",
                    },
                ],
            }
        )
        loops.append(
            {
                "loop_id": f"TOL-CONN-{conn.ref}-Z",
                "title": f"Connector {conn.ref} ({conn.edge}) Vertical Z Cutout Alignment",
                "axis": "Z",
                "target_min_mm": 0.0,
                "pass_criterion": pass_criterion,
                "contributors": [
                    {
                        "name": f"{conn.ref} Cutout Half-Height",
                        "nominal_mm": round(conn.height_mm / 2.0 + conn.clearance_mm, 4),
                        "bilateral_tol_mm": tols["cutout_laser_tol_mm"],
                        "direction": "+1",
                        "process": "laser_cut",
                    },
                    {
                        "name": f"{conn.ref} Connector Body Half-Height",
                        "nominal_mm": round(conn.height_mm / 2.0, 4),
                        "bilateral_tol_mm": tols["connector_body_tol_mm"],
                        "direction": "-1",
                        "process": "connector_body",
                    },
                    {
                        "name": "Sidewall Bend Z-Position",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["bend_position_tol_mm"],
                        "direction": "-1",
                        "process": "press_brake_bend",
                    },
                    {
                        "name": "PCB Standoff Height",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": tols["standoff_height_tol_mm"],
                        "direction": "-1",
                        "process": "standoff_machined",
                    },
                    {
                        "name": "PCB Laminate Thickness",
                        "nominal_mm": 0.0,
                        "bilateral_tol_mm": pcb_t_tol,
                        "direction": "-1",
                        "process": "pcb_fab",
                    },
                ],
            }
        )

    return loops


def _build_assembly_cadquery(
    assembly_name: str,
    board: ParsedEdaBoard,
    enc: dict[str, Any],
    lid: dict[str, Any],
    cutouts: list[dict[str, Any]],
) -> str:
    """Emit a headless multi-part CadQuery Python assembly script (Base Tray + Top Lid + Standoffs + Cutouts)."""
    ol = enc["outer_length_mm"]
    ow = enc["outer_width_mm"]
    il = enc["inner_length_mm"]
    iw = enc["inner_width_mm"]
    base_t = enc["base_thickness_mm"]
    wall_t = enc["wall_thickness_mm"]
    standoff_h = enc["standoff_height_mm"]
    base_h = enc["total_tray_height_mm"]
    pocket_d = max(base_h - base_t, 1.0)

    lid_ol = lid["outer_length_mm"]
    lid_ow = lid["outer_width_mm"]
    lid_il = lid["inner_length_mm"]
    lid_iw = lid["inner_width_mm"]
    lid_t = lid["thickness_mm"]
    lid_skirt = lid["skirt_height_mm"]
    lid_total_h = lid_t + lid_skirt
    lid_z_origin = base_h - lid_skirt

    lines = [
        f"# Auto-generated 2-Part PCB Enclosure Assembly CadQuery Script ({assembly_name})",
        "import cadquery as cq",
        "",
        "# 1. Base Tray (with integral cavity, standoffs, mounting holes, and sidewall I/O cutouts)",
        f"base = cq.Workplane('XY').box({ol:.3f}, {ow:.3f}, {base_h:.3f}, centered=(True, True, False))",
        f"base = base.faces('>Z').workplane().rect({il:.3f}, {iw:.3f}).cutBlind(-{pocket_d:.3f})",
    ]
    for h in enc["holes"]:
        hx, hy = h["centered_x_mm"], h["centered_y_mm"]
        br = h["boss_od_mm"] / 2.0
        hd = h["diameter_mm"]
        lines.append(
            f"base = base.workplane(offset={base_t:.3f}).center({hx:.3f}, {hy:.3f})"
            f".circle({br:.3f}).extrude({standoff_h:.3f})"
        )
        lines.append(
            f"base = base.workplane(offset={base_t + standoff_h:.3f}).center({hx:.3f}, {hy:.3f})"
            f".hole({hd:.3f}, {base_t + standoff_h:.3f})"
        )

    for c in cutouts:
        cut_w = c["cutout_width_mm"]
        cut_h = c["cutout_height_mm"]
        zc = (c["z_bottom_mm"] + c["z_top_mm"]) / 2.0
        along = c["along_center_mm"]
        depth = wall_t + enc["pcb_wall_gap_mm"] + 1.0
        if c["edge"] == "left":
            lines.append(
                f"# Cutout {c['ref']} on LEFT wall\n"
                f"base = base.cut(cq.Workplane('XY').workplane(offset={zc:.3f})"
                f".center({-ol / 2.0 + depth / 2.0 - 0.5:.3f}, {along:.3f})"
                f".box({depth:.3f}, {cut_w:.3f}, {cut_h:.3f}))"
            )
        elif c["edge"] == "right":
            lines.append(
                f"# Cutout {c['ref']} on RIGHT wall\n"
                f"base = base.cut(cq.Workplane('XY').workplane(offset={zc:.3f})"
                f".center({ol / 2.0 - depth / 2.0 + 0.5:.3f}, {along:.3f})"
                f".box({depth:.3f}, {cut_w:.3f}, {cut_h:.3f}))"
            )
        elif c["edge"] == "bottom":
            lines.append(
                f"# Cutout {c['ref']} on BOTTOM wall\n"
                f"base = base.cut(cq.Workplane('XY').workplane(offset={zc:.3f})"
                f".center({along:.3f}, {-ow / 2.0 + depth / 2.0 - 0.5:.3f})"
                f".box({cut_w:.3f}, {depth:.3f}, {cut_h:.3f}))"
            )
        else:
            lines.append(
                f"# Cutout {c['ref']} on TOP wall\n"
                f"base = base.cut(cq.Workplane('XY').workplane(offset={zc:.3f})"
                f".center({along:.3f}, {ow / 2.0 - depth / 2.0 + 0.5:.3f})"
                f".box({cut_w:.3f}, {depth:.3f}, {cut_h:.3f}))"
            )

    lines.extend(
        [
            "",
            "# 2. Matched Top Lid (wrap-around skirt + aligned lid mounting holes)",
            f"lid = cq.Workplane('XY').box({lid_ol:.3f}, {lid_ow:.3f}, {lid_total_h:.3f}, centered=(True, True, False))",
            f"lid = lid.faces('<Z').workplane().rect({lid_il:.3f}, {lid_iw:.3f}).cutBlind(-{lid_skirt:.3f})",
        ]
    )
    if lid["holes"]:
        pts = ", ".join(f"({h['x_mm']:.3f}, {h['y_mm']:.3f})" for h in lid["holes"])
        ld = lid["holes"][0]["diameter_mm"]
        lines.append(f"lid = lid.faces('>Z').workplane().pushPoints([{pts}]).hole({ld:.3f}, {lid_t:.3f})")

    lines.extend(
        [
            "",
            "# 3. Reference PCB Envelope",
            f"pcb = cq.Workplane('XY').box({board.width_mm:.3f}, {board.height_mm:.3f}, {board.pcb_thickness_mm:.3f}, centered=(True, True, False))",
            "",
            "# 4. Matched Multi-Part Assembly Export",
            f"assy = cq.Assembly(name='{assembly_name}')",
            "assy.add(base, name='BaseTray', color=cq.Color('lightgray'))",
            f"assy.add(lid, name='TopLid', loc=cq.Location((0, 0, {lid_z_origin:.3f})), color=cq.Color('steelblue'))",
            f"assy.add(pcb, name='PCB_Ref', loc=cq.Location((0, 0, {base_t + standoff_h:.3f})), color=cq.Color('forestgreen'))",
            f"cq.exporters.export(base, '{assembly_name}_base.step')",
            f"cq.exporters.export(lid, '{assembly_name}_lid.step')",
            f"assy.save('{assembly_name}_assembly.step')",
        ]
    )
    return "\n".join(lines) + "\n"


def _build_assembly_vba(
    assembly_name: str,
    board: ParsedEdaBoard,
    enc: dict[str, Any],
    lid: dict[str, Any],
) -> str:
    """Emit a deterministic SolidWorks VBA macro for the matched 2-part PCB enclosure."""
    ol_m = enc["outer_length_mm"] / 1000.0
    ow_m = enc["outer_width_mm"] / 1000.0
    il_m = enc["inner_length_mm"] / 1000.0
    iw_m = enc["inner_width_mm"] / 1000.0
    base_h_m = enc["total_tray_height_mm"] / 1000.0
    cav_m = max(base_h_m - enc["base_thickness_mm"] / 1000.0, 0.001)
    lid_ol_m = lid["outer_length_mm"] / 1000.0
    lid_ow_m = lid["outer_width_mm"] / 1000.0
    lid_h_m = (lid["thickness_mm"] + lid["skirt_height_mm"]) / 1000.0
    material = str(enc["material"])

    lines = [
        f"' Auto-generated 2-Part PCB Enclosure Assembly VBA Macro ({assembly_name})",
        f"' PCB: {board.width_mm}x{board.height_mm}x{board.pcb_thickness_mm} mm | Base + Lid Material: {material}",
        "Option Explicit",
        "Sub main()",
        "    Dim swApp As SldWorks.SldWorks",
        "    Dim swModel As SldWorks.ModelDoc2",
        "    Set swApp = Application.SldWorks",
        "    Set swModel = swApp.ActiveDoc",
        "    If swModel Is Nothing Then Exit Sub",
        "    ' Base Tray Outer Solid (meters)",
        '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0',
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {ol_m / 2.0:.6f}, {ow_m / 2.0:.6f}, 0",
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, {base_h_m:.6f}, 0, "
        "False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False",
        "    ' Base Tray Inner Cavity Cut",
        '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0',
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {il_m / 2.0:.6f}, {iw_m / 2.0:.6f}, 0",
        "    swModel.SketchManager.InsertSketch True",
        f"    swModel.FeatureManager.FeatureCut3 True, False, True, 0, 0, {cav_m:.6f}, 0, "
        "False, False, False, False, 0, 0, False, False, False, False, False, True, True, True, True, False, 0, 0, False",
        f"    ' Matched Top Lid Envelope Reference: {lid_ol_m * 1000.0:.2f} x {lid_ow_m * 1000.0:.2f} x {lid_h_m * 1000.0:.2f} mm",
        f'    swModel.Extension.CustomPropertyManager("").Add3 "Material", 30, "{material}", 2',
        f'    swModel.Extension.CustomPropertyManager("").Add3 "PartNo", 30, "{assembly_name}-BASE", 2',
        f'    swModel.Extension.CustomPropertyManager("").Add3 "MatchedLidNo", 30, "{assembly_name}-LID", 2',
        "    swModel.ForceRebuild3 False",
        "End Sub",
    ]
    return "\n".join(lines) + "\n"


def _build_mock_part_snapshot(
    part_name: str,
    *,
    length_mm: float,
    width_mm: float,
    thickness_mm: float,
    material: str,
    holes: list[dict[str, Any]],
    flange_height_mm: float | None = None,
    bend_radius_mm: float | None = None,
    k_factor: float | None = None,
    role: str = "base",
) -> tuple[MockSolidWorksBackend, dict[str, Any]]:
    """Build a deterministic MockSolidWorksBackend part for DFM audit and STEP export."""
    steps: list[dict[str, Any]] = [
        {"action": "new_part", "params": {"name": part_name, "material": material}},
        {
            "action": "extrude_box",
            "params": {
                "name": f"{role.title()}Plate",
                "length_mm": length_mm,
                "width_mm": width_mm,
                "thickness_mm": thickness_mm,
            },
        },
    ]
    if flange_height_mm is not None and flange_height_mm > 0.0:
        steps.append(
            {
                "action": "add_sheet_metal_flange",
                "params": {
                    "name": f"{role.title()}WallFlange",
                    "flange_length_mm": flange_height_mm,
                    "thickness_mm": thickness_mm,
                    "bend_radius_mm": bend_radius_mm if bend_radius_mm is not None else thickness_mm,
                    "angle_deg": 90.0,
                    "k_factor": k_factor if k_factor is not None else 0.42,
                },
            }
        )
    if holes:
        avg_dia = sum(float(h["diameter_mm"]) for h in holes) / len(holes)
        positions = [(float(h["x_mm"]), float(h["y_mm"])) for h in holes]
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": f"{role.title()}MountHoles",
                    "diameter_mm": round(avg_dia, 4),
                    "depth_mm": thickness_mm,
                    "positions_mm": positions,
                    "through_all": True,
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
                    "Role": role,
                }
            },
        }
    )

    backend = MockSolidWorksBackend()
    policy = AgentPolicyEngine(tier=TrustTier.AUTONOMOUS)
    exec_res = run_batch_steps(backend, steps, policy=policy, dry_run=False)
    return backend, exec_res


def compile_eda_assembly(
    eda_spec: dict[str, Any] | str,
    *,
    assembly_name: str = "pcb_enclosure_assy_v1",
    enclosure_style: str = "sheet_metal_2pc",
    material: str | None = None,
    sheet_thickness_mm: float | None = None,
    enclosure_params: dict[str, Any] | None = None,
    lid_params: dict[str, Any] | None = None,
    tolerance_preset: str | None = None,
    tolerance_overrides: dict[str, float] | None = None,
    tolerance_criterion: str = "rss",
    mate_tolerance_mm: float = 0.15,
    rate_sheet: dict[str, Any] | str | Path | None = None,
    quantity: int = 1,
    currency: str = "CNY",
    out_dir: str | Path | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Compile a PCB spec into a matched 2-part enclosure assembly with 6-gate closed-loop verification."""
    if enclosure_style not in VALID_ENCLOSURE_STYLES:
        raise ValueError(
            f"Unsupported enclosure_style '{enclosure_style}'. Expected one of {VALID_ENCLOSURE_STYLES}."
        )
    if tolerance_criterion not in VALID_PASS_CRITERIA:
        raise ValueError(
            f"Unsupported tolerance_criterion '{tolerance_criterion}'. Expected one of {VALID_PASS_CRITERIA}."
        )

    board = parse_eda_board_json(eda_spec)
    is_sheet_metal = enclosure_style == "sheet_metal_2pc"

    # Resolve material and thickness with clean defaults
    eff_material_raw = (
        material
        or (enclosure_params or {}).get("material")
        or board.embedded_enclosure.get("material")
        or ("5052-H32" if is_sheet_metal else "6061-T6")
    )
    mat_spec = resolve_sheet_metal_material(str(eff_material_raw))
    eff_t = float(
        sheet_thickness_mm
        if sheet_thickness_mm is not None
        else (enclosure_params or {}).get(
            "sheet_thickness_mm",
            (enclosure_params or {}).get(
                "wall_thickness_mm",
                1.5 if is_sheet_metal else 2.0,
            ),
        )
    )
    if eff_t <= 0.0:
        raise ValueError(f"'sheet_thickness_mm' must be > 0, got {eff_t}.")

    merged_enc_params: dict[str, Any] = dict(enclosure_params or {})
    merged_enc_params["material"] = mat_spec.name
    merged_enc_params.setdefault("wall_thickness_mm", eff_t)
    merged_enc_params.setdefault("base_thickness_mm", eff_t)
    merged_enc_params.setdefault("pcb_wall_gap_mm", 2.5 if is_sheet_metal else 2.0)
    merged_enc_params.setdefault("standoff_height_mm", max(5.0, round(board.max_bottom_height_mm + 2.0, 3)))
    merged_enc_params.setdefault(
        "lid_interior_height_mm",
        round(board.max_top_height_mm + board.pcb_thickness_mm + 3.0, 3),
    )

    # Gate 1: EDA mechanical clearances
    clearance_audit = validate_eda_clearances(board, merged_enc_params)
    enc = clearance_audit["enclosure"]
    base_outer_l = float(enc["outer_length_mm"])
    base_outer_w = float(enc["outer_width_mm"])
    base_wall_h = float(enc["total_tray_height_mm"])

    # Sheet-metal bend calculations for Base Tray
    inside_r = round(eff_t * mat_spec.min_inner_radius_ratio, 4)
    v_die_rec = round(mat_spec.recommended_v_die_ratio * eff_t, 4)
    min_flange_v = round(0.7 * v_die_rec, 4)

    base_bend_x = calculate_sheet_metal_bend(
        thickness_mm=eff_t,
        material=mat_spec.name,
        inside_radius_mm=inside_r,
        angle_deg=90.0,
        bend_length_mm=base_outer_w,
        legs_mm=[base_wall_h, base_outer_l, base_wall_h],
    )
    base_bend_y = calculate_sheet_metal_bend(
        thickness_mm=eff_t,
        material=mat_spec.name,
        inside_radius_mm=inside_r,
        angle_deg=90.0,
        bend_length_mm=base_outer_l,
        legs_mm=[base_wall_h, base_outer_w, base_wall_h],
    )
    bd_base = float(base_bend_x["bends"][0]["bend_deduction_mm"])
    ossb_base = float(base_bend_x["bends"][0]["outside_setback_mm"])

    # Matched Top Lid specification
    lp = dict(lid_params or {})
    lid_fit_clr = float(lp.get("lid_fit_clearance_mm", 0.55 if is_sheet_metal else 0.20))
    lid_t = float(lp.get("thickness_mm", eff_t))
    default_skirt = max(round(min_flange_v + 2.0, 2), 10.0) if is_sheet_metal else 6.0
    lid_skirt = float(lp.get("skirt_height_mm", min(default_skirt, max(base_wall_h - eff_t - 1.0, 6.0))))
    lid_fastener = str(lp.get("fastener", enc.get("default_fastener") or "M3")).strip().upper()
    if lid_fastener not in METRIC_MATE_TABLE:
        lid_fastener = "M3"
    lid_fast_spec = METRIC_MATE_TABLE[lid_fastener]

    lid_outer_l = round(base_outer_l + 2.0 * (lid_fit_clr + lid_t), 4)
    lid_outer_w = round(base_outer_w + 2.0 * (lid_fit_clr + lid_t), 4)
    lid_inner_l = round(lid_outer_l - 2.0 * lid_t, 4)
    lid_inner_w = round(lid_outer_w - 2.0 * lid_t, 4)

    lid_bend_x = calculate_sheet_metal_bend(
        thickness_mm=lid_t,
        material=mat_spec.name,
        inside_radius_mm=round(lid_t * mat_spec.min_inner_radius_ratio, 4),
        angle_deg=90.0,
        bend_length_mm=lid_outer_w,
        legs_mm=[lid_skirt, lid_outer_l, lid_skirt],
    )
    bd_lid = float(lid_bend_x["bends"][0]["bend_deduction_mm"])
    ossb_lid = float(lid_bend_x["bends"][0]["outside_setback_mm"])

    # Lid-to-base corner mounting holes (4 symmetric corner tabs, inset safely past bend zone)
    lid_clear_dia = lid_fast_spec["medium_mm"]
    base_tap_dia = lid_fast_spec["tap_drill_mm"]
    default_lid_inset = round(max(7.0, 2.0 * lid_t + inside_r + lid_clear_dia / 2.0 + 1.5), 3)
    lid_inset = float(lp.get("hole_inset_mm", default_lid_inset))
    lid_hx = round(max(lid_outer_l / 2.0 - lid_inset, lid_clear_dia), 4)
    lid_hy = round(max(lid_outer_w / 2.0 - lid_inset, lid_clear_dia), 4)

    # Optional simulated lid hole shift for misalignment/failure verification
    lid_offset_raw = lp.get("hole_offset_mm", [0.0, 0.0])
    lid_dx = float(lid_offset_raw[0]) if isinstance(lid_offset_raw, (list, tuple)) and len(lid_offset_raw) >= 2 else 0.0
    lid_dy = float(lid_offset_raw[1]) if isinstance(lid_offset_raw, (list, tuple)) and len(lid_offset_raw) >= 2 else 0.0

    base_lid_mount_holes = [
        {
            "id": f"LID_MNT_{i}",
            "x_mm": round(sx * lid_hx, 4),
            "y_mm": round(sy * lid_hy, 4),
            "diameter_mm": base_tap_dia,
            "fastener": lid_fastener,
            "hole_type": "tapped",
        }
        for i, (sx, sy) in enumerate([(-1, -1), (1, -1), (1, 1), (-1, 1)], start=1)
    ]
    lid_mount_holes = [
        {
            "id": f"LID_CLR_{i}",
            "x_mm": round(sx * lid_hx + lid_dx, 4),
            "y_mm": round(sy * lid_hy + lid_dy, 4),
            "diameter_mm": lid_clear_dia,
            "fastener": lid_fastener,
            "hole_type": "clearance",
        }
        for i, (sx, sy) in enumerate([(-1, -1), (1, -1), (1, 1), (-1, 1)], start=1)
    ]

    lid_spec: dict[str, Any] = {
        "part_name": f"{assembly_name}_lid",
        "outer_length_mm": lid_outer_l,
        "outer_width_mm": lid_outer_w,
        "inner_length_mm": lid_inner_l,
        "inner_width_mm": lid_inner_w,
        "thickness_mm": round(lid_t, 4),
        "skirt_height_mm": round(lid_skirt, 4),
        "fit_clearance_mm": round(lid_fit_clr, 4),
        "fastener": lid_fastener,
        "hole_inset_mm": round(lid_inset, 4),
        "holes": lid_mount_holes,
        "material": mat_spec.name,
    }

    # Connector cutouts on sidewalls + unfolded flaps
    cutouts, connector_warnings = _compute_sidewall_connector_cutouts(
        board,
        enc,
        base_wall_height_mm=base_wall_h,
        bend_deduction_mm=bd_base,
        lid_skirt_mm=lid_skirt,
    )
    connector_errors = [w for w in connector_warnings if w["severity"] == "error"]

    # Gate 2: Dual Hole-Mate Concentricity Audits (PCB <-> Base Standoffs, Base <-> Top Lid)
    cx, cy = board.center_mm
    pcb_centered_holes = [
        {
            "id": f"PCB_H{i}",
            "x_mm": round(h.x_mm - cx, 4),
            "y_mm": round(h.y_mm - cy, 4),
            "diameter_mm": round(h.diameter_mm, 4),
            "fastener": h.fastener or enc.get("default_fastener"),
            "hole_type": "clearance",
        }
        for i, h in enumerate(board.mounting_holes, start=1)
    ]
    base_standoff_holes = [
        {
            "id": f"BASE_H{h['index']}",
            "x_mm": h["centered_x_mm"],
            "y_mm": h["centered_y_mm"],
            "diameter_mm": (
                METRIC_MATE_TABLE[h["matched_fastener"]]["tap_drill_mm"]
                if h.get("matched_fastener") in METRIC_MATE_TABLE
                else h["diameter_mm"]
            ),
            "fastener": h.get("declared_fastener") or h.get("matched_fastener"),
            "hole_type": "tapped" if h.get("matched_fastener") in METRIC_MATE_TABLE else "unspecified",
        }
        for h in enc["holes"]
    ]
    pcb_base_mate = audit_mate_alignment(
        pcb_centered_holes,
        base_standoff_holes,
        tolerance_mm=mate_tolerance_mm,
    )
    base_lid_mate = audit_mate_alignment(
        base_lid_mount_holes,
        lid_mount_holes,
        tolerance_mm=mate_tolerance_mm,
    )
    mate_audit_combined = {
        "passed": bool(pcb_base_mate["passed"] and base_lid_mate["passed"]),
        "tolerance_mm": round(mate_tolerance_mm, 4),
        "matched_count": pcb_base_mate["matched_count"] + base_lid_mate["matched_count"],
        "misaligned_count": pcb_base_mate["misaligned_count"] + base_lid_mate["misaligned_count"],
        "incompatible_count": pcb_base_mate["incompatible_count"] + base_lid_mate["incompatible_count"],
        "orphan_a_count": pcb_base_mate["orphan_a_count"] + base_lid_mate["orphan_a_count"],
        "orphan_b_count": pcb_base_mate["orphan_b_count"] + base_lid_mate["orphan_b_count"],
        "pcb_to_base": pcb_base_mate,
        "base_to_lid": base_lid_mate,
    }

    # Gate 3: Mock CAD Models + Process-Aware DFM Audits (Base Tray & Top Lid)
    dfm_process = "sheet_metal" if is_sheet_metal else "cnc"
    base_holes_for_mock = [
        {"x_mm": h["centered_x_mm"], "y_mm": h["centered_y_mm"], "diameter_mm": h["diameter_mm"]}
        for h in enc["holes"]
    ]
    base_backend, base_exec = _build_mock_part_snapshot(
        f"{assembly_name}_base",
        length_mm=base_outer_l,
        width_mm=base_outer_w,
        thickness_mm=eff_t,
        material=mat_spec.name,
        holes=base_holes_for_mock,
        flange_height_mm=base_wall_h if is_sheet_metal else None,
        bend_radius_mm=inside_r if is_sheet_metal else None,
        k_factor=mat_spec.default_k_factor if is_sheet_metal else None,
        role="base",
    )
    lid_backend, lid_exec = _build_mock_part_snapshot(
        f"{assembly_name}_lid",
        length_mm=lid_outer_l,
        width_mm=lid_outer_w,
        thickness_mm=lid_t,
        material=mat_spec.name,
        holes=lid_mount_holes,
        flange_height_mm=lid_skirt if is_sheet_metal else None,
        bend_radius_mm=round(lid_t * mat_spec.min_inner_radius_ratio, 4) if is_sheet_metal else None,
        k_factor=mat_spec.default_k_factor if is_sheet_metal else None,
        role="lid",
    )
    base_snap = base_backend.get_snapshot()
    lid_snap = lid_backend.get_snapshot()
    min_wall_dfm = min(eff_t, 1.0) if eff_t >= 1.0 else 1.5
    base_dfm = audit_model_dfm(base_snap, process=dfm_process, min_wall_thickness_mm=min_wall_dfm)
    lid_dfm = audit_model_dfm(lid_snap, process=dfm_process, min_wall_thickness_mm=min_wall_dfm)
    dfm_combined = {
        "doc_name": assembly_name,
        "process": dfm_process,
        "passed": bool(base_dfm["passed"] and lid_dfm["passed"]),
        "error_count": base_dfm["error_count"] + lid_dfm["error_count"],
        "warning_count": base_dfm["warning_count"] + lid_dfm["warning_count"],
        "base_tray": base_dfm,
        "top_lid": lid_dfm,
        "findings": [
            {**f, "title": f"[Base] {f['title']}"} for f in base_dfm["findings"]
        ] + [
            {**f, "title": f"[Lid] {f['title']}"} for f in lid_dfm["findings"]
        ],
    }

    # Gate 4: True Unfolded 2D Flat-Pattern DXFs + Headless DXF Audit + Hardened Laser Quotes
    pcb_outline_centered = [(x - cx, y - cy) for x, y in board.outline_points_mm]
    if is_sheet_metal:
        base_dxf_text, base_flat_meta = _render_cruciform_flat_dxf(
            outer_l=base_outer_l,
            outer_w=base_outer_w,
            flange_h=base_wall_h,
            bd=bd_base,
            ossb=ossb_base,
            mounting_holes=base_holes_for_mock,
            lid_holes=[],
            connector_cutouts=cutouts,
            pcb_outline_centered=pcb_outline_centered,
        )
        lid_dxf_text, lid_flat_meta = _render_cruciform_flat_dxf(
            outer_l=lid_outer_l,
            outer_w=lid_outer_w,
            flange_h=lid_skirt,
            bd=bd_lid,
            ossb=ossb_lid,
            mounting_holes=[],
            lid_holes=lid_mount_holes,
            connector_cutouts=[],
            pcb_outline_centered=None,
        )
    else:
        base_dxf_text, base_flat_meta = _render_flat_plate_dxf(
            outer_l=base_outer_l,
            outer_w=base_outer_w,
            mounting_holes=base_holes_for_mock,
            lid_holes=[],
            pcb_outline_centered=pcb_outline_centered,
        )
        lid_dxf_text, lid_flat_meta = _render_flat_plate_dxf(
            outer_l=lid_outer_l,
            outer_w=lid_outer_w,
            mounting_holes=[],
            lid_holes=lid_mount_holes,
            pcb_outline_centered=None,
        )

    # Audit generated DXF files via neutral_audit.audit_dxf_file() and run hardened laser quote
    with tempfile.TemporaryDirectory() as tmp_d:
        tmp_base_dxf = Path(tmp_d) / f"{assembly_name}_base_flat.dxf"
        tmp_lid_dxf = Path(tmp_d) / f"{assembly_name}_lid_flat.dxf"
        tmp_base_dxf.write_text(base_dxf_text, encoding="utf-8")
        tmp_lid_dxf.write_text(lid_dxf_text, encoding="utf-8")
        base_dxf_audit = audit_dxf_file(tmp_base_dxf)
        lid_dxf_audit = audit_dxf_file(tmp_lid_dxf)

    base_quote = estimate_laser_quote(
        dxf_metrics=base_dxf_audit,
        material=mat_spec.name,
        thickness_mm=eff_t,
        quantity=quantity,
        rate_sheet=rate_sheet,
        currency=currency,
    )
    lid_quote = estimate_laser_quote(
        dxf_metrics=lid_dxf_audit,
        material=mat_spec.name,
        thickness_mm=lid_t,
        quantity=quantity,
        rate_sheet=rate_sheet,
        currency=currency,
    )

    base_cb = base_quote.get("cost_breakdown") or {}
    lid_cb = lid_quote.get("cost_breakdown") or {}
    combined_unit_cost = round(float(base_cb.get("unit_cost", 0.0)) + float(lid_cb.get("unit_cost", 0.0)), 4)
    combined_total_cost = round(float(base_cb.get("total_cost", 0.0)) + float(lid_cb.get("total_cost", 0.0)), 4)
    combined_quote_status = (
        "confirmed"
        if base_quote.get("price_status") == "confirmed" and lid_quote.get("price_status") == "confirmed"
        else "placeholder"
    )
    sheet_metal_passed = (
        bool(
            base_bend_x["flange_gate_passed"]
            and base_bend_y["flange_gate_passed"]
            and lid_bend_x["flange_gate_passed"]
        )
        if is_sheet_metal
        else True
    )
    fabrication_summary = {
        "style": enclosure_style,
        "material": mat_spec.name,
        "thickness_mm": round(eff_t, 4),
        "sheet_metal_passed": sheet_metal_passed,
        "base_flat_blank_mm": base_flat_meta,
        "lid_flat_blank_mm": lid_flat_meta,
        "base_bend_x": base_bend_x,
        "base_bend_y": base_bend_y,
        "lid_bend_x": lid_bend_x,
        "base_dxf_audit": base_dxf_audit,
        "lid_dxf_audit": lid_dxf_audit,
        "base_laser_quote": base_quote,
        "lid_laser_quote": lid_quote,
        "combined_laser_quote": {
            "material": mat_spec.name,
            "thickness_mm": round(eff_t, 4),
            "quantity": quantity,
            "currency": currency,
            "price_status": combined_quote_status,
            "cut_length_mm": round(
                float(base_quote.get("cut_length_mm", 0.0)) + float(lid_quote.get("cut_length_mm", 0.0)), 3
            ),
            "pierces": int(base_quote.get("pierces", 0)) + int(lid_quote.get("pierces", 0)),
            "pierce_time_s": round(
                float(base_quote.get("pierce_time_s", 0.0)) + float(lid_quote.get("pierce_time_s", 0.0)), 3
            ),
            "cut_time_s": round(
                float(base_quote.get("cut_time_s", 0.0)) + float(lid_quote.get("cut_time_s", 0.0)), 3
            ),
            "sheet_area_m2": round(
                float(base_quote.get("sheet_area_m2", 0.0)) + float(lid_quote.get("sheet_area_m2", 0.0)), 5
            ),
            "net_mass_kg": round(
                float(base_quote.get("net_mass_kg", 0.0)) + float(lid_quote.get("net_mass_kg", 0.0)), 4
            ),
            "gross_mass_kg": round(
                float(base_quote.get("gross_mass_kg", 0.0)) + float(lid_quote.get("gross_mass_kg", 0.0)), 4
            ),
            "cost_breakdown": {
                "material_cost": round(
                    float(base_cb.get("material_cost", 0.0)) + float(lid_cb.get("material_cost", 0.0)), 4
                ),
                "cutting_cost": round(
                    float(base_cb.get("cutting_cost", 0.0)) + float(lid_cb.get("cutting_cost", 0.0)), 4
                ),
                "pierce_cost": round(
                    float(base_cb.get("pierce_cost", 0.0)) + float(lid_cb.get("pierce_cost", 0.0)), 4
                ),
                "assist_gas_cost": round(
                    float(base_cb.get("assist_gas_cost", 0.0)) + float(lid_cb.get("assist_gas_cost", 0.0)), 4
                ),
                "unit_cost": combined_unit_cost,
                "total_cost": combined_total_cost,
            },
        },
    }

    # Gate 5: 1D Worst-Case & RSS Tolerance Stack-Up Audit
    eff_preset_name = tolerance_preset or ("sheet_metal_standard" if is_sheet_metal else "cnc_precision")
    if eff_preset_name not in TOLERANCE_PRESETS:
        raise ValueError(
            f"Unsupported tolerance_preset '{eff_preset_name}'. Expected one of {sorted(TOLERANCE_PRESETS)}."
        )
    resolved_tols = dict(TOLERANCE_PRESETS[eff_preset_name])
    if tolerance_overrides:
        for k, v in tolerance_overrides.items():
            if k not in resolved_tols:
                raise ValueError(f"Unknown tolerance override '{k}'. Allowed: {sorted(resolved_tols)}.")
            resolved_tols[k] = float(v)

    tol_loops = _build_assembly_tolerance_loops(
        board,
        enc,
        base_wall_height_mm=base_wall_h,
        lid_fit_clearance_mm=lid_fit_clr,
        tols=resolved_tols,
        pass_criterion=tolerance_criterion,
    )
    tolerance_stack = analyze_tolerance_stack(
        {
            "assembly_name": assembly_name,
            "pass_criterion": tolerance_criterion,
            "loops": tol_loops,
        }
    )

    # Gate 6: Multi-Part + Fastener BOM Generation & Consistency Audit
    pcb_fastener = next(
        (h.get("declared_fastener") or h.get("matched_fastener") for h in enc["holes"] if h.get("declared_fastener") or h.get("matched_fastener")),
        "M3",
    )
    bom_rows: list[dict[str, Any]] = [
        {
            "PartNo": f"{assembly_name}-BASE",
            "Description": (
                f"Enclosure Base Tray ({base_outer_l:g}x{base_outer_w:g}x{base_wall_h:g} mm, "
                f"flat {base_flat_meta['flat_width_mm']:g}x{base_flat_meta['flat_height_mm']:g} mm)"
            ),
            "Material": mat_spec.name,
            "Qty": 1,
            "Process": "Laser Cut + Press Brake" if is_sheet_metal else "CNC Mill",
        },
        {
            "PartNo": f"{assembly_name}-LID",
            "Description": (
                f"Matched Enclosure Top Lid ({lid_outer_l:g}x{lid_outer_w:g}x{lid_t + lid_skirt:g} mm, "
                f"skirt {lid_skirt:g} mm)"
            ),
            "Material": mat_spec.name,
            "Qty": 1,
            "Process": "Laser Cut + Press Brake" if is_sheet_metal else "CNC Mill",
        },
    ]
    if enc["holes"]:
        st_h = enc["standoff_height_mm"]
        bom_rows.append(
            {
                "PartNo": f"HW-STANDOFF-{pcb_fastener}-H{st_h:g}",
                "Description": f"Hex Threaded PCB Standoff {pcb_fastener} x {st_h:g} mm",
                "Material": "Brass C36000 / Ni-Plated",
                "Qty": len(enc["holes"]),
                "Process": "COTS Hardware",
            }
        )
        bom_rows.append(
            {
                "PartNo": f"HW-SCREW-ISO7045-{pcb_fastener}x6",
                "Description": f"Pan-Head Machine Screw {pcb_fastener} x 6 mm (PCB Mount)",
                "Material": "SUS304",
                "Qty": len(enc["holes"]),
                "Process": "COTS Hardware",
            }
        )
    bom_rows.append(
        {
            "PartNo": f"HW-SCREW-ISO10642-{lid_fastener}x6",
            "Description": f"Countersunk Screw {lid_fastener} x 6 mm (Lid Fastener)",
            "Material": "SUS304",
            "Qty": len(lid_mount_holes),
            "Process": "COTS Hardware",
        }
    )
    bom_rows.append(
        {
            "PartNo": f"{assembly_name}-PCBA",
            "Description": f"PCB Assembly Reference ({board.width_mm:g}x{board.height_mm:g}x{board.pcb_thickness_mm:g} mm)",
            "Material": "FR4-TG170",
            "Qty": 1,
            "Process": "PCBA Reference",
        }
    )
    bom_audit = audit_bom_consistency(bom_rows)

    # Parametric CAD Scripts (CadQuery + SolidWorks VBA)
    cadquery_code = _build_assembly_cadquery(assembly_name, board, enc, lid_spec, cutouts)
    vba_code = _build_assembly_vba(assembly_name, board, enc, lid_spec)

    # Unified 6-Gate Verdict
    gates = {
        "eda_clearances": bool(clearance_audit["passed"] and len(connector_errors) == 0),
        "mate_alignment": bool(mate_audit_combined["passed"]),
        "dfm_audit": bool(dfm_combined["passed"]),
        "sheet_metal_flange": bool(sheet_metal_passed),
        "tolerance_stack": bool(tolerance_stack["passed"]),
        "bom_consistency": bool(bom_audit["passed"]),
    }
    overall_passed = all(gates.values())

    if strict and not overall_passed:
        failed_gates = [k for k, ok in gates.items() if not ok]
        raise ValueError(f"EDA enclosure assembly closed-loop signoff failed gates: {failed_gates}")

    result: dict[str, Any] = {
        "assembly_name": assembly_name,
        "enclosure_style": enclosure_style,
        "overall_passed": overall_passed,
        "gates": gates,
        "board": board.to_dict(),
        "base_tray": {
            "part_name": f"{assembly_name}_base",
            "enclosure": enc,
            "flat_blank_mm": base_flat_meta,
            "batch_execution": base_exec,
            "snapshot": base_snap.to_dict(),
        },
        "top_lid": {
            **lid_spec,
            "flat_blank_mm": lid_flat_meta,
            "batch_execution": lid_exec,
            "snapshot": lid_snap.to_dict(),
        },
        "connector_cutouts": cutouts,
        "connector_warnings": connector_warnings,
        "clearance_audit": clearance_audit,
        "mate_audit": mate_audit_combined,
        "dfm_report": dfm_combined,
        "fabrication": fabrication_summary,
        "tolerance_preset": eff_preset_name,
        "tolerance_stack": tolerance_stack,
        "bom_rows": bom_rows,
        "bom_audit": bom_audit,
        "solidworks_vba": vba_code,
        "cadquery_python": cadquery_code,
        "base_dxf_content": base_dxf_text,
        "lid_dxf_content": lid_dxf_text,
        "artifacts": {},
    }

    # Build zero-CDN HTML+SVG engineering signoff dossier
    dossier_out = (Path(out_dir).resolve() / f"{assembly_name}_signoff_dossier.html") if out_dir else None
    dossier = generate_mechanical_showcase(
        title=f"EDA-to-Enclosure 2-Part Assembly Signoff Dossier — {assembly_name}",
        part_name=assembly_name,
        snapshot=base_snap,
        dfm_report=dfm_combined,
        eda_result={"board": board.to_dict(), "enclosure": enc, "clearance_audit": clearance_audit},
        sheet_metal_report=base_bend_x,
        laser_quote=fabrication_summary["combined_laser_quote"],
        mate_audit=mate_audit_combined,
        bom_rows=bom_rows,
        bom_audit=bom_audit,
        tolerance_stack=tolerance_stack,
        assembly_result=result,
        out_path=dossier_out,
    )
    result["signoff_dossier_summary"] = {
        "overall_passed": dossier["overall_passed"],
        "bytes": dossier["bytes"],
        "sections": dossier["sections"],
        "out_path": dossier["out_path"],
    }

    if out_dir is not None:
        od = Path(out_dir).resolve()
        od.mkdir(parents=True, exist_ok=True)
        base_step = od / f"{assembly_name}_base.step"
        lid_step = od / f"{assembly_name}_lid.step"
        base_dxf_path = od / f"{assembly_name}_base_flat.dxf"
        lid_dxf_path = od / f"{assembly_name}_lid_flat.dxf"
        cq_path = od / f"{assembly_name}_assembly_cadquery.py"
        vba_path = od / f"{assembly_name}_assembly.bas"
        bom_path = od / f"{assembly_name}_bom.json"
        tol_path = od / f"{assembly_name}_tolerance_stack.json"

        base_backend.export_file(str(base_step), fmt="step")
        lid_backend.export_file(str(lid_step), fmt="step")
        base_dxf_path.write_text(base_dxf_text, encoding="utf-8")
        lid_dxf_path.write_text(lid_dxf_text, encoding="utf-8")
        cq_path.write_text(cadquery_code, encoding="utf-8")
        vba_path.write_text(vba_code, encoding="utf-8")
        bom_path.write_text(json.dumps(bom_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tol_path.write_text(json.dumps(tolerance_stack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        result["artifacts"] = {
            "base_step": str(base_step),
            "lid_step": str(lid_step),
            "base_flat_dxf": str(base_dxf_path),
            "lid_flat_dxf": str(lid_dxf_path),
            "cadquery_py": str(cq_path),
            "solidworks_vba": str(vba_path),
            "bom_json": str(bom_path),
            "tolerance_stack_json": str(tol_path),
            "signoff_dossier_html": str(dossier_out),
        }

    return result
