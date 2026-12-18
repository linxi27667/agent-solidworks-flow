"""Parametric Mechanical Component Blocks Library (Code-CAD + SolidWorks Macro + Batch Steps).

Provides 10 reusable industrial mechanical blocks that compile deterministically into:
1. Executable `agent-solidworks-flow` batch steps (Live COM or Mock simulator)
2. Ready-to-run SolidWorks VBA macro (`.swp` / `.bas` source)
3. Headless CadQuery Python script (for STEP generation without SolidWorks GUI)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class MechanicalBlock:
    """Parametric mechanical component template with defaults and engineering constraints."""

    block_id: str
    title: str
    category: str  # "plate" | "sheet_metal" | "weldment" | "rotary" | "bracket" | "enclosure"
    description: str
    default_params: dict[str, Any] = field(default_factory=dict)
    required_params: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "block_id": self.block_id,
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "default_params": dict(self.default_params),
            "required_params": list(self.required_params),
        }


MECHANICAL_BLOCKS: dict[str, MechanicalBlock] = {
    "mounting_plate": MechanicalBlock(
        block_id="mounting_plate",
        title="Rectangular Mounting Plate",
        category="plate",
        description="Rectangular steel mounting plate with 4 symmetric corner bolt holes and optional corner fillets.",
        default_params={
            "length_mm": 200.0,
            "width_mm": 120.0,
            "thickness_mm": 12.0,
            "hole_diameter_mm": 11.0,
            "hole_inset_mm": 20.0,
            "fillet_radius_mm": 5.0,
            "material": "Q235B",
        },
        required_params=("length_mm", "width_mm", "thickness_mm"),
    ),
    "flange_ring": MechanicalBlock(
        block_id="flange_ring",
        title="Circular Bolt-Circle Flange Ring",
        category="rotary",
        description="Circular flange with central bore and N evenly spaced bolt-circle mounting holes.",
        default_params={
            "outer_diameter_mm": 160.0,
            "inner_diameter_mm": 60.0,
            "thickness_mm": 16.0,
            "pcd_mm": 120.0,
            "bolt_count": 6,
            "hole_diameter_mm": 13.0,
            "material": "Q355B",
        },
        required_params=("outer_diameter_mm", "thickness_mm"),
    ),
    "l_bracket": MechanicalBlock(
        block_id="l_bracket",
        title="Sheet-Metal L-Bracket",
        category="sheet_metal",
        description="90-degree bent sheet-metal L-bracket with K-factor bend allowance and mounting holes.",
        default_params={
            "length_mm": 120.0,
            "width_mm": 60.0,
            "flange_height_mm": 50.0,
            "thickness_mm": 4.0,
            "bend_radius_mm": 4.0,
            "k_factor": 0.44,
            "hole_diameter_mm": 9.0,
            "material": "Q235B",
        },
        required_params=("length_mm", "width_mm", "flange_height_mm", "thickness_mm"),
    ),
    "gusset_rib": MechanicalBlock(
        block_id="gusset_rib",
        title="Welded Structural Gusset Rib",
        category="weldment",
        description="Triangular structural stiffening gusset plate with corner weld-relief chamfer.",
        default_params={
            "length_mm": 100.0,
            "width_mm": 100.0,
            "thickness_mm": 10.0,
            "weld_relief_mm": 12.0,
            "material": "Q355B",
        },
        required_params=("length_mm", "width_mm", "thickness_mm"),
    ),
    "shaft_collar": MechanicalBlock(
        block_id="shaft_collar",
        title="Precision Shaft Collar / Bushing",
        category="rotary",
        description="Cylindrical shaft sleeve/collar with bore tolerance specification.",
        default_params={
            "outer_diameter_mm": 55.0,
            "inner_diameter_mm": 30.0,
            "height_mm": 28.0,
            "material": "45# Steel",
        },
        required_params=("outer_diameter_mm", "inner_diameter_mm", "height_mm"),
    ),
    "clevis_mount": MechanicalBlock(
        block_id="clevis_mount",
        title="Hydraulic / Pin Clevis Base Mount",
        category="bracket",
        description="Heavy-duty base plate with twin pin-hole lug geometry parameters for actuator mounting.",
        default_params={
            "length_mm": 140.0,
            "width_mm": 90.0,
            "thickness_mm": 16.0,
            "pin_diameter_mm": 25.0,
            "hole_diameter_mm": 13.0,
            "hole_inset_mm": 20.0,
            "material": "Q355B",
        },
        required_params=("length_mm", "width_mm", "thickness_mm", "pin_diameter_mm"),
    ),
    "rect_tube_frame": MechanicalBlock(
        block_id="rect_tube_frame",
        title="Rectangular Structural Tube Segment",
        category="weldment",
        description="Hollow rectangular steel structural member with end mounting holes.",
        default_params={
            "length_mm": 600.0,
            "width_mm": 80.0,
            "thickness_mm": 60.0,
            "wall_thickness_mm": 5.0,
            "hole_diameter_mm": 12.0,
            "material": "Q355B",
        },
        required_params=("length_mm", "width_mm", "thickness_mm"),
    ),
    "slotted_plate": MechanicalBlock(
        block_id="slotted_plate",
        title="Slotted Adjustment Base Plate",
        category="plate",
        description="Laser-cut base plate with symmetric mounting bolt holes for field alignment.",
        default_params={
            "length_mm": 240.0,
            "width_mm": 100.0,
            "thickness_mm": 10.0,
            "hole_diameter_mm": 12.0,
            "hole_inset_mm": 25.0,
            "material": "Q235B",
        },
        required_params=("length_mm", "width_mm", "thickness_mm"),
    ),
    "pcb_enclosure_tray": MechanicalBlock(
        block_id="pcb_enclosure_tray",
        title="PCB Enclosure Tray with Standoffs",
        category="enclosure",
        description="Electronics enclosure bottom tray with PCB-to-wall clearance, mounting standoffs, and corner fillets.",
        default_params={
            "board_length_mm": 100.0,
            "board_width_mm": 80.0,
            "pcb_thickness_mm": 1.6,
            "pcb_wall_gap_mm": 2.0,
            "wall_thickness_mm": 2.0,
            "base_thickness_mm": 2.0,
            "standoff_height_mm": 5.0,
            "lid_interior_height_mm": 18.0,
            "hole_diameter_mm": 3.2,
            "boss_od_mm": 6.0,
            "hole_inset_mm": 4.0,
            "fillet_radius_mm": 2.0,
            "material": "Aluminum 6061",
        },
        required_params=("board_length_mm", "board_width_mm", "base_thickness_mm"),
    ),
    "din_rail_bracket": MechanicalBlock(
        block_id="din_rail_bracket",
        title="35mm DIN Rail Mounting Bracket",
        category="sheet_metal",
        description="EN 60715 / 35mm top-hat DIN rail clip mounting bracket with 90-deg flange and M4 attachment holes.",
        default_params={
            "length_mm": 60.0,
            "width_mm": 45.0,
            "rail_width_mm": 35.0,
            "thickness_mm": 2.0,
            "flange_height_mm": 12.0,
            "bend_radius_mm": 2.0,
            "k_factor": 0.44,
            "hole_diameter_mm": 4.5,
            "hole_spacing_mm": 40.0,
            "material": "SUS304",
        },
        required_params=("length_mm", "width_mm", "thickness_mm"),
    ),
}


def list_blocks() -> list[dict[str, Any]]:
    return [b.to_dict() for b in MECHANICAL_BLOCKS.values()]


def get_block(block_id: str) -> MechanicalBlock:
    if block_id not in MECHANICAL_BLOCKS:
        raise KeyError(f"Unknown block '{block_id}'. Available: {sorted(MECHANICAL_BLOCKS)}")
    return MECHANICAL_BLOCKS[block_id]


def instantiate_block(
    block_id: str,
    overrides: dict[str, Any] | None = None,
    *,
    part_name: str | None = None,
) -> dict[str, Any]:
    """Resolve parameters and compile a block into batch steps, VBA macro, and CadQuery code."""
    block = get_block(block_id)
    params = dict(block.default_params)
    if overrides:
        params.update({k: v for k, v in overrides.items() if v is not None})

    resolved_name = part_name or f"{block.block_id}_v1"
    material = str(params.get("material", "Q235B"))
    steps: list[dict[str, Any]] = [
        {"action": "new_part", "params": {"name": resolved_name, "material": material}},
    ]

    if block_id in ("mounting_plate", "slotted_plate", "clevis_mount"):
        lx = float(params["length_mm"])
        ly = float(params["width_mm"])
        t = float(params["thickness_mm"])
        d = float(params.get("hole_diameter_mm", 11.0))
        inset = float(params.get("hole_inset_mm", 20.0))
        hx = max(lx / 2.0 - inset, d)
        hy = max(ly / 2.0 - inset, d)
        steps.append(
            {
                "action": "extrude_box",
                "params": {"name": "BasePlate", "length_mm": lx, "width_mm": ly, "thickness_mm": t},
            }
        )
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "MountingHoles",
                    "diameter_mm": d,
                    "depth_mm": t,
                    "positions_mm": [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)],
                    "through_all": True,
                },
            }
        )
        fillet_r = float(params.get("fillet_radius_mm", 0.0))
        if fillet_r > 0:
            steps.append(
                {
                    "action": "add_fillet",
                    "params": {"name": "CornerFillet", "radius_mm": fillet_r, "edge_query": "outer_vertical"},
                }
            )
    elif block_id == "flange_ring":
        od = float(params["outer_diameter_mm"])
        id_mm = float(params.get("inner_diameter_mm", 0.0))
        t = float(params["thickness_mm"])
        pcd = float(params.get("pcd_mm", (od + id_mm) / 2.0))
        n_bolts = max(1, int(params.get("bolt_count", 6)))
        hd = float(params.get("hole_diameter_mm", 12.0))
        positions = [
            (
                round((pcd / 2.0) * math.cos(2.0 * math.pi * i / n_bolts), 4),
                round((pcd / 2.0) * math.sin(2.0 * math.pi * i / n_bolts), 4),
            )
            for i in range(n_bolts)
        ]
        steps.append(
            {
                "action": "extrude_cylinder",
                "params": {
                    "name": "FlangeBody",
                    "outer_diameter_mm": od,
                    "inner_diameter_mm": id_mm,
                    "height_mm": t,
                },
            }
        )
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "BoltCircle",
                    "diameter_mm": hd,
                    "depth_mm": t,
                    "positions_mm": positions,
                    "through_all": True,
                },
            }
        )
    elif block_id == "l_bracket":
        lx = float(params["length_mm"])
        ly = float(params["width_mm"])
        fh = float(params["flange_height_mm"])
        t = float(params["thickness_mm"])
        br = float(params.get("bend_radius_mm", t))
        kf = float(params.get("k_factor", 0.44))
        hd = float(params.get("hole_diameter_mm", 9.0))
        steps.append(
            {
                "action": "extrude_box",
                "params": {"name": "BaseFlange", "length_mm": lx, "width_mm": ly, "thickness_mm": t},
            }
        )
        steps.append(
            {
                "action": "add_sheet_metal_flange",
                "params": {
                    "name": "EdgeFlange90",
                    "flange_length_mm": fh,
                    "thickness_mm": t,
                    "bend_radius_mm": br,
                    "angle_deg": 90.0,
                    "k_factor": kf,
                },
            }
        )
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "BaseHoles",
                    "diameter_mm": hd,
                    "depth_mm": t,
                    "positions_mm": [(-lx / 4.0, 0.0), (lx / 4.0, 0.0)],
                    "through_all": True,
                },
            }
        )
    elif block_id == "shaft_collar":
        steps.append(
            {
                "action": "extrude_cylinder",
                "params": {
                    "name": "CollarBody",
                    "outer_diameter_mm": float(params["outer_diameter_mm"]),
                    "inner_diameter_mm": float(params["inner_diameter_mm"]),
                    "height_mm": float(params["height_mm"]),
                },
            }
        )
    elif block_id == "pcb_enclosure_tray":
        ovr = overrides or {}
        gap = float(params.get("pcb_wall_gap_mm", 2.0))
        wall_t = float(params.get("wall_thickness_mm", 2.0))
        base_t = float(ovr.get("base_thickness_mm", ovr.get("thickness_mm", params.get("base_thickness_mm", 2.0))))
        if "length_mm" in ovr and "board_length_mm" not in ovr:
            outer_lx = float(ovr["length_mm"])
            board_l = max(outer_lx - 2.0 * (gap + wall_t), 20.0)
            params["board_length_mm"] = round(board_l, 4)
        else:
            board_l = float(params["board_length_mm"])
            outer_lx = float(ovr["length_mm"]) if "length_mm" in ovr else board_l + 2.0 * (gap + wall_t)
        if "width_mm" in ovr and "board_width_mm" not in ovr:
            outer_ly = float(ovr["width_mm"])
            board_w = max(outer_ly - 2.0 * (gap + wall_t), 20.0)
            params["board_width_mm"] = round(board_w, 4)
        else:
            board_w = float(params["board_width_mm"])
            outer_ly = float(ovr["width_mm"]) if "width_mm" in ovr else board_w + 2.0 * (gap + wall_t)

        hd = float(params.get("hole_diameter_mm", 3.2))
        inset = float(params.get("hole_inset_mm", 4.0))
        fillet_r = float(params.get("fillet_radius_mm", 2.0))

        params["base_thickness_mm"] = base_t
        params["outer_length_mm"] = round(outer_lx, 4)
        params["outer_width_mm"] = round(outer_ly, 4)

        hx = max(board_l / 2.0 - inset, hd)
        hy = max(board_w / 2.0 - inset, hd)
        steps.append(
            {
                "action": "extrude_box",
                "params": {
                    "name": "EnclosureTrayBase",
                    "length_mm": outer_lx,
                    "width_mm": outer_ly,
                    "thickness_mm": base_t,
                },
            }
        )
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "PcbMountingHoles",
                    "diameter_mm": hd,
                    "depth_mm": base_t,
                    "positions_mm": [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)],
                    "through_all": True,
                },
            }
        )
        if fillet_r > 0 and fillet_r < min(outer_lx, outer_ly) / 2.0:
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
    elif block_id == "din_rail_bracket":
        lx = float(params["length_mm"])
        ly = float(params["width_mm"])
        t = float(params["thickness_mm"])
        fh = float(params.get("flange_height_mm", 12.0))
        br = float(params.get("bend_radius_mm", t))
        kf = float(params.get("k_factor", 0.44))
        hd = float(params.get("hole_diameter_mm", 4.5))
        hs = float(params.get("hole_spacing_mm", 40.0))
        hx = min(hs / 2.0, max(lx / 2.0 - max(1.2 * hd, 2.0 * t + br) - hd / 2.0, 1.0))
        steps.append(
            {
                "action": "extrude_box",
                "params": {"name": "BracketSpine", "length_mm": lx, "width_mm": ly, "thickness_mm": t},
            }
        )
        steps.append(
            {
                "action": "add_sheet_metal_flange",
                "params": {
                    "name": "DinClipFlange",
                    "flange_length_mm": fh,
                    "thickness_mm": t,
                    "bend_radius_mm": br,
                    "angle_deg": 90.0,
                    "k_factor": kf,
                },
            }
        )
        steps.append(
            {
                "action": "add_hole_pattern",
                "params": {
                    "name": "BracketMountHoles",
                    "diameter_mm": hd,
                    "depth_mm": t,
                    "positions_mm": [(-hx, 0.0), (hx, 0.0)],
                    "through_all": True,
                },
            }
        )
    else:
        # gusset_rib, rect_tube_frame
        lx = float(params["length_mm"])
        ly = float(params["width_mm"])
        t = float(params["thickness_mm"])
        steps.append(
            {
                "action": "extrude_box",
                "params": {"name": "StructuralBody", "length_mm": lx, "width_mm": ly, "thickness_mm": t},
            }
        )

    steps.append(
        {
            "action": "set_custom_properties",
            "params": {
                "properties": {
                    "PartNo": resolved_name,
                    "Material": material,
                    "BlockTemplate": block_id,
                    "Category": block.category,
                }
            },
        }
    )

    vba_macro = _generate_sw_vba_macro(resolved_name, block_id, params)
    cadquery_code = _generate_cadquery_script(resolved_name, block_id, params)

    return {
        "block_id": block_id,
        "part_name": resolved_name,
        "category": block.category,
        "params": params,
        "steps": steps,
        "solidworks_vba": vba_macro,
        "cadquery_python": cadquery_code,
    }


def _generate_sw_vba_macro(part_name: str, block_id: str, params: dict[str, Any]) -> str:
    """Emit a deterministic SolidWorks VBA macro using metric (meter) COM units."""
    if block_id == "pcb_enclosure_tray":
        board_l = float(params["board_length_mm"])
        board_w = float(params["board_width_mm"])
        gap = float(params.get("pcb_wall_gap_mm", 2.0))
        wall_t = float(params.get("wall_thickness_mm", 2.0))
        base_t = float(params.get("base_thickness_mm", 2.0))
        standoff_h = float(params.get("standoff_height_mm", 5.0))
        lid_h = float(params.get("lid_interior_height_mm", 18.0))
        ol_m = float(params.get("outer_length_mm", board_l + 2.0 * (gap + wall_t))) / 1000.0
        ow_m = float(params.get("outer_width_mm", board_w + 2.0 * (gap + wall_t))) / 1000.0
        il_m = max(ol_m - 2.0 * wall_t / 1000.0, 0.005)
        iw_m = max(ow_m - 2.0 * wall_t / 1000.0, 0.005)
        total_h_m = (base_t + standoff_h + lid_h) / 1000.0
        cavity_m = max(total_h_m - base_t / 1000.0, 0.002)
        material = str(params.get("material", "Aluminum 6061"))
        return (
            f"' Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
            "Option Explicit\n"
            "Sub main()\n"
            "    Dim swApp As SldWorks.SldWorks\n"
            "    Dim swModel As SldWorks.ModelDoc2\n"
            "    Set swApp = Application.SldWorks\n"
            "    Set swModel = swApp.ActiveDoc\n"
            "    If swModel Is Nothing Then Exit Sub\n"
            '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0\n'
            "    swModel.SketchManager.InsertSketch True\n"
            f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {ol_m / 2.0:.6f}, {ow_m / 2.0:.6f}, 0\n"
            "    swModel.SketchManager.InsertSketch True\n"
            f"    swModel.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, {total_h_m:.6f}, 0, "
            "False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False\n"
            '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0\n'
            "    swModel.SketchManager.InsertSketch True\n"
            f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {il_m / 2.0:.6f}, {iw_m / 2.0:.6f}, 0\n"
            "    swModel.SketchManager.InsertSketch True\n"
            f"    swModel.FeatureManager.FeatureCut3 True, False, True, 0, 0, {cavity_m:.6f}, 0, "
            "False, False, False, False, 0, 0, False, False, False, False, False, True, True, True, True, False, 0, 0, False\n"
            f'    swModel.Extension.CustomPropertyManager("").Add3 "Material", 30, "{material}", 2\n'
            f'    swModel.Extension.CustomPropertyManager("").Add3 "PartNo", 30, "{part_name}", 2\n'
            "    swModel.ForceRebuild3 False\n"
            "End Sub\n"
        )

    lx = float(params.get("length_mm", params.get("outer_diameter_mm", 100.0))) / 1000.0
    ly = float(params.get("width_mm", params.get("outer_diameter_mm", 100.0))) / 1000.0
    lz = float(params.get("thickness_mm", params.get("height_mm", 10.0))) / 1000.0
    material = str(params.get("material", "Q235B"))
    return (
        f"' Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
        "Option Explicit\n"
        "Sub main()\n"
        "    Dim swApp As SldWorks.SldWorks\n"
        "    Dim swModel As SldWorks.ModelDoc2\n"
        "    Set swApp = Application.SldWorks\n"
        "    Set swModel = swApp.ActiveDoc\n"
        "    If swModel Is Nothing Then Exit Sub\n"
        '    swModel.Extension.SelectByID2 "Front Plane", "PLANE", 0, 0, 0, False, 0, Nothing, 0\n'
        "    swModel.SketchManager.InsertSketch True\n"
        f"    swModel.SketchManager.CreateCenterRectangle 0, 0, 0, {lx / 2.0:.6f}, {ly / 2.0:.6f}, 0\n"
        "    swModel.SketchManager.InsertSketch True\n"
        f"    swModel.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, {lz:.6f}, 0, "
        "False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False\n"
        f'    swModel.Extension.CustomPropertyManager("").Add3 "Material", 30, "{material}", 2\n'
        f'    swModel.Extension.CustomPropertyManager("").Add3 "PartNo", 30, "{part_name}", 2\n'
        "    swModel.ForceRebuild3 False\n"
        "End Sub\n"
    )


def _generate_cadquery_script(part_name: str, block_id: str, params: dict[str, Any]) -> str:
    """Emit a headless CadQuery script for STEP generation without SolidWorks GUI."""
    if block_id in ("flange_ring", "shaft_collar"):
        od = float(params["outer_diameter_mm"])
        id_mm = float(params.get("inner_diameter_mm", 0.0))
        h = float(params.get("thickness_mm", params.get("height_mm", 16.0)))
        return (
            f"# Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
            "import cadquery as cq\n\n"
            f"result = cq.Workplane('XY').circle({od / 2.0:.3f}).circle({id_mm / 2.0:.3f}).extrude({h:.3f})\n"
            f"cq.exporters.export(result, '{part_name}.step')\n"
        )
    if block_id == "pcb_enclosure_tray":
        board_l = float(params["board_length_mm"])
        board_w = float(params["board_width_mm"])
        gap = float(params.get("pcb_wall_gap_mm", 2.0))
        wall_t = float(params.get("wall_thickness_mm", 2.0))
        base_t = float(params.get("base_thickness_mm", 2.0))
        standoff_h = float(params.get("standoff_height_mm", 5.0))
        lid_h = float(params.get("lid_interior_height_mm", 18.0))
        ol = float(params.get("outer_length_mm", board_l + 2.0 * (gap + wall_t)))
        ow = float(params.get("outer_width_mm", board_w + 2.0 * (gap + wall_t)))
        il = max(ol - 2.0 * wall_t, 5.0)
        iw = max(ow - 2.0 * wall_t, 5.0)
        total_h = base_t + standoff_h + lid_h
        pocket_depth = max(total_h - base_t, 1.0)
        boss_r = float(params.get("boss_od_mm", 6.0)) / 2.0
        hole_d = float(params.get("hole_diameter_mm", 3.2))
        inset = float(params.get("hole_inset_mm", 4.0))
        hx = max(board_l / 2.0 - inset, hole_d)
        hy = max(board_w / 2.0 - inset, hole_d)
        return (
            f"# Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
            "import cadquery as cq\n\n"
            f"result = cq.Workplane('XY').box({ol:.3f}, {ow:.3f}, {total_h:.3f}, centered=(True, True, False))\n"
            f"result = result.faces('>Z').workplane().rect({il:.3f}, {iw:.3f}).cutBlind(-{pocket_depth:.3f})\n"
            f"for hx, hy in [({-hx:.3f}, {-hy:.3f}), ({hx:.3f}, {-hy:.3f}), ({hx:.3f}, {hy:.3f}), ({-hx:.3f}, {hy:.3f})]:\n"
            f"    result = result.workplane(offset={base_t:.3f}).center(hx, hy).circle({boss_r:.3f}).extrude({standoff_h:.3f})\n"
            f"    result = result.workplane(offset={base_t + standoff_h:.3f}).center(hx, hy).hole({hole_d:.3f}, {base_t + standoff_h:.3f})\n"
            f"cq.exporters.export(result, '{part_name}.step')\n"
        )
    if block_id == "din_rail_bracket":
        lx = float(params["length_mm"])
        ly = float(params["width_mm"])
        t = float(params["thickness_mm"])
        fh = float(params.get("flange_height_mm", 12.0))
        hd = float(params.get("hole_diameter_mm", 4.5))
        hs = float(params.get("hole_spacing_mm", 40.0))
        hx = min(hs / 2.0, max(lx / 2.0 - 5.0, 1.0))
        return (
            f"# Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
            "import cadquery as cq\n\n"
            f"result = cq.Workplane('XY').box({lx:.3f}, {ly:.3f}, {t:.3f}, centered=(True, True, False))\n"
            f"result = result.workplane(offset={t:.3f}).center(0.0, {ly / 2.0 - t / 2.0:.3f}).rect({lx:.3f}, {t:.3f}).extrude({fh:.3f})\n"
            f"result = result.faces('<Z').workplane().pushPoints([({-hx:.3f}, 0.0), ({hx:.3f}, 0.0)]).hole({hd:.3f})\n"
            f"cq.exporters.export(result, '{part_name}.step')\n"
        )
    lx = float(params.get("length_mm", params.get("outer_diameter_mm", 100.0)))
    ly = float(params.get("width_mm", params.get("outer_diameter_mm", 100.0)))
    lz = float(params.get("thickness_mm", params.get("height_mm", 10.0)))
    return (
        f"# Auto-generated by agent-solidworks-flow ({block_id}: {part_name})\n"
        "import cadquery as cq\n\n"
        f"result = cq.Workplane('XY').box({lx:.3f}, {ly:.3f}, {lz:.3f})\n"
        f"cq.exporters.export(result, '{part_name}.step')\n"
    )
