"""Comprehensive v0.2.0 unit & integration tests for EDA bridge, DFM rules, assembly/BOM audits, CLI, and MCP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_solidworks_flow.blocks import instantiate_block, list_blocks
from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.dfm_audit import audit_model_dfm
from agent_solidworks_flow.eda_bridge import (
    METRIC_FASTENER_CLEARANCE,
    compile_eda_enclosure,
    parse_eda_board_json,
    validate_eda_clearances,
)
from agent_solidworks_flow.mcp_server import TOOLS, SolidWorksMcpRuntime, handle_jsonrpc_message
from agent_solidworks_flow.neutral_audit import (
    audit_assembly_clearance,
    audit_bom_consistency,
    audit_dxf_file,
)
from agent_solidworks_flow.policy import AgentPolicyEngine, TrustTier
from agent_solidworks_flow.protocol import DimensionSpec, FeatureInfo
from agent_solidworks_flow.runner import run_batch_steps
from agent_solidworks_flow.sw_backend import MockSolidWorksBackend


def _sample_eda_board() -> dict:
    return {
        "board_mm": {"width_mm": 100.0, "height_mm": 80.0},
        "pcb_thickness_mm": 1.6,
        "mounting_holes_mm": [
            {"x_mm": 5.0, "y_mm": 5.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 95.0, "y_mm": 5.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 95.0, "y_mm": 75.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 5.0, "y_mm": 75.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
        ],
        "tall_components_mm": [
            {"ref": "C_BULK", "side": "top", "height_mm": 14.0},
            {"ref": "U_BOT", "side": "bottom", "height_mm": 2.5},
        ],
        "edge_connectors_mm": [
            {"ref": "J_USB", "edge": "left", "offset_mm": 40.0, "width_mm": 10.0, "height_mm": 4.0},
            {"ref": "J_ETH", "edge": "bottom", "offset_mm": 60.0, "width_mm": 16.0, "height_mm": 13.5},
        ],
    }


def _write_step_box(path: Path, name: str, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float) -> Path:
    pts = [
        (x1, y1, z1),
        (x2, y1, z1),
        (x2, y2, z1),
        (x1, y2, z1),
        (x1, y1, z2),
        (x2, y1, z2),
        (x2, y2, z2),
        (x1, y2, z2),
    ]
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('test'),'2;1');",
        f"FILE_NAME('{path.name}','2026-12-18T00:00:00',('agent'),(''),'','','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        "ENDSEC;",
        "DATA;",
        f"#1=PRODUCT('{name}','{name}','',(#2));",
        "#2=MANIFOLD_SOLID_BREP('Body1',#3);",
        "#3=CLOSED_SHELL('',(#4));",
        "#4=ADVANCED_FACE('',(),#5,.T.);",
        "#5=PLANE('',#6);",
    ]
    for idx, (x, y, z) in enumerate(pts, start=10):
        lines.append(f"#{idx}=CARTESIAN_POINT('P{idx}',({x:.4f},{y:.4f},{z:.4f}));")
    lines.extend(["ENDSEC;", "END-ISO-10303-21;"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. EDA -> Mechanical PCB Enclosure Bridge Tests
# ---------------------------------------------------------------------------


def test_eda_bridge_flexible_schemas_and_invalid_input_rejection() -> None:
    # Polygon outline schema + summary dict tall_components + list mounting holes
    poly_eda = {
        "outline_mm": [[0.0, 0.0], [120.0, 0.0], [120.0, 90.0], [0.0, 90.0]],
        "pcb_thickness_mm": 2.0,
        "mounting_holes_mm": [[6.0, 6.0, 2.7], [114.0, 84.0, 2.7]],
        "tall_components_mm": {"top_mm": 11.0, "bottom_mm": 1.8},
        "edge_connectors_mm": [{"name": "PWR", "x_mm": 120.0, "y_mm": 45.0, "width_mm": 8.0, "height_mm": 6.0}],
    }
    parsed = parse_eda_board_json(poly_eda)
    assert parsed.width_mm == 120.0
    assert parsed.height_mm == 90.0
    assert parsed.pcb_thickness_mm == 2.0
    assert parsed.max_top_height_mm == 11.0
    assert parsed.max_bottom_height_mm == 1.8
    assert parsed.edge_connectors[0].edge == "right"

    # Reject missing board/outline and non-positive dimensions
    for bad in [
        {},
        {"board_mm": {"width_mm": 0.0, "height_mm": 80.0}},
        {"board_mm": {"width_mm": 100.0, "height_mm": -10.0}},
        {"board_mm": {"width_mm": 100.0, "height_mm": 80.0}, "pcb_thickness_mm": 0.0},
        {"board_mm": {"width_mm": 100.0, "height_mm": 80.0}, "mounting_holes_mm": [{"x_mm": 5, "y_mm": 5, "diameter_mm": -2}]},
        {"board_mm": {"width_mm": 100.0, "height_mm": 80.0}, "tall_components_mm": [{"ref": "X", "height_mm": -1.0}]},
    ]:
        with pytest.raises(ValueError):
            parse_eda_board_json(bad)


def test_eda_bridge_compile_and_dxf_audit_roundtrip(tmp_path: Path) -> None:
    assert set(["M2", "M2.5", "M3", "M4"]).issubset(METRIC_FASTENER_CLEARANCE)
    for m_size in ("M2", "M2.5", "M3", "M4"):
        spec = METRIC_FASTENER_CLEARANCE[m_size]
        assert spec["clearance_close_mm"] > spec["nominal_mm"]
        assert spec["min_boss_od_mm"] >= spec["clearance_close_mm"] + 2.4
    eda = _sample_eda_board()
    res = compile_eda_enclosure(
        eda,
        enclosure_params={
            "pcb_wall_gap_mm": 2.0,
            "wall_thickness_mm": 2.0,
            "base_thickness_mm": 2.0,
            "standoff_height_mm": 4.0,
            "lid_interior_height_mm": 18.0,
        },
        part_name="ctrl_box_v1",
        out_dir=tmp_path,
    )
    assert res["clearance_audit"]["passed"] is True
    assert res["batch_execution"]["executed"] is True
    assert res["dfm_report"]["passed"] is True
    assert "Sub main()" in res["solidworks_vba"]
    assert "import cadquery as cq" in res["cadquery_python"]

    dxf_path = Path(res["artifacts"]["dxf"])
    assert dxf_path.is_file()
    dxf_audit = audit_dxf_file(dxf_path)
    # 100 + 2*(2+2) = 108.0; 80 + 2*(2+2) = 88.0
    assert dxf_audit["width_mm"] == 108.0
    assert dxf_audit["height_mm"] == 88.0
    assert dxf_audit["circle_hole_diameters_mm"] == [3.2, 3.2, 3.2, 3.2]
    assert set(["CUT_OUTER", "PCB_OUTLINE", "MOUNTING_HOLES", "CONNECTOR_SLOTS"]).issubset(
        dxf_audit["layers"]
    )
    assert dxf_audit["estimated_pierces"] == 5
    assert dxf_audit["total_cut_length_mm"] > 400.0


def test_eda_bridge_detects_all_clearance_violations() -> None:
    eda = _sample_eda_board()
    # Violate wall gap (<1.5), standoff (<2.5+0.5=3.0), lid (<14+1.6+0.5=16.1), boss OD (<3.2+2.4=5.6)
    eda["mounting_holes_mm"][0]["boss_od_mm"] = 4.8
    # Undersized M3 hole (<3.2)
    eda["mounting_holes_mm"][1]["diameter_mm"] = 2.6

    audit = validate_eda_clearances(
        eda,
        {
            "pcb_wall_gap_mm": 0.8,
            "standoff_height_mm": 2.0,
            "lid_interior_height_mm": 12.0,
        },
    )
    assert audit["passed"] is False
    rule_ids = {f["rule_id"] for f in audit["findings"]}
    assert "EDA-CLR-WALL-001" in rule_ids
    assert "EDA-CLR-STANDOFF-001" in rule_ids
    assert "EDA-CLR-LID-001" in rule_ids
    assert "EDA-CLR-BOSS-001" in rule_ids
    assert "EDA-CLR-FASTENER-001" in rule_ids

    with pytest.raises(ValueError, match="clearance validation failed"):
        compile_eda_enclosure(eda, enclosure_params={"pcb_wall_gap_mm": 0.8}, strict=True)


# ---------------------------------------------------------------------------
# 2. Upgraded Process-Aware DFM Rules
# ---------------------------------------------------------------------------


def test_dfm_sheet_metal_hole_bend_kfactor_and_kerf_rules() -> None:
    backend = MockSolidWorksBackend()
    backend.new_part("SheetBracketBad", material="Q235B")
    backend.extrude_box(name="BasePlate", length_mm=100.0, width_mm=80.0, thickness_mm=4.0)
    backend.add_sheet_metal_flange(
        name="EdgeFlange",
        flange_length_mm=30.0,
        thickness_mm=4.0,
        bend_radius_mm=4.0,
        k_factor=0.18,  # out of [0.25, 0.50]
    )
    # Hole diameter 2.5 < 0.8*4 = 3.2 (kerf), and close to edge/bend (< 2*4 + 4 = 12)
    backend.add_hole_pattern(
        name="SmallCloseHoles",
        diameter_mm=2.5,
        depth_mm=4.0,
        positions_mm=[(44.0, 0.0)],
    )
    report = audit_model_dfm(backend.get_snapshot(), process="sheet_metal")
    rule_ids = {f["rule_id"] for f in report["findings"]}
    assert "DFM-SM-HOLE-BEND-001" in rule_ids
    assert "DFM-SM-KFACTOR-001" in rule_ids
    assert "DFM-SM-KERF-001" in rule_ids

    # Under CNC process, sheet metal kerf/k-factor rules do not fire
    cnc_report = audit_model_dfm(backend.get_snapshot(), process="cnc")
    cnc_rules = {f["rule_id"] for f in cnc_report["findings"]}
    assert "DFM-SM-KFACTOR-001" not in cnc_rules
    assert "DFM-SM-KERF-001" not in cnc_rules


def test_dfm_hole_spacing_cnc_fillet_deep_pocket_and_fastener_rules() -> None:
    backend = MockSolidWorksBackend()
    backend.new_part("CncHousing", material="6061-T6")
    backend.extrude_box(name="HousingBody", length_mm=120.0, width_mm=80.0, thickness_mm=10.0)
    # Adjacent holes: center dist = 10mm, D=8mm => web ligament = 2mm < max(8, 15) = 15mm
    # Also declare bolt_size=M10 => nominal 10mm > 8mm hole -> error
    backend.add_hole_pattern(
        name="TightBoltHoles",
        diameter_mm=8.0,
        depth_mm=10.0,
        positions_mm=[(-5.0, 0.0), (5.0, 0.0)],
    )
    backend.add_fillet(name="InternalCorner", radius_mm=0.5, edge_query="internal_corner")
    backend.set_custom_properties({"bolt_size": "M10"})

    snap = backend.get_snapshot()
    # Add pocket depth dimension to test DFM-CNC-DEEP-POCKET-001 (depth 18 / R 2 = 9.0 > 6.0)
    snap.features.append(
        FeatureInfo(
            name="MainPocket",
            feature_type="Pocket",
            params={"pocket_depth_mm": 18.0, "corner_radius_mm": 2.0},
        )
    )
    snap.dimensions["pocket_depth@MainPocket"] = DimensionSpec("pocket_depth@MainPocket", 18.0, "pocket_depth", "MainPocket")
    snap.dimensions["pocket_radius@MainPocket"] = DimensionSpec("pocket_radius@MainPocket", 2.0, "pocket_radius", "MainPocket")

    report = audit_model_dfm(snap, process="cnc")
    assert report["passed"] is False
    rule_ids = {f["rule_id"] for f in report["findings"]}
    assert "DFM-HOLE-SPACING-001" in rule_ids
    assert "DFM-CNC-FILLET-001" in rule_ids
    assert "DFM-CNC-DEEP-POCKET-001" in rule_ids
    assert "DFM-FASTENER-001" in rule_ids

    with pytest.raises(ValueError, match="Unknown DFM process"):
        audit_model_dfm(snap, process="forging")


# ---------------------------------------------------------------------------
# 3. Assembly Clearance & BOM Consistency Audits
# ---------------------------------------------------------------------------


def test_assembly_clearance_detects_interference_tight_and_clear(tmp_path: Path) -> None:
    p_base = _write_step_box(tmp_path / "base.step", "BASE", 0, 0, 0, 100, 80, 10)
    p_clash = _write_step_box(tmp_path / "clash.step", "CLASH", 50, 20, 5, 90, 60, 25)
    p_tight = _write_step_box(tmp_path / "tight.step", "TIGHT", 100.2, 0, 0, 140, 80, 10)
    p_clear = _write_step_box(tmp_path / "clear.step", "CLEAR", 200, 0, 0, 250, 80, 10)

    res = audit_assembly_clearance([p_base, p_clash, p_tight, p_clear], min_clearance_mm=0.5)
    assert res["part_count"] == 4
    assert res["pair_count"] == 6
    assert res["passed"] is False
    assert res["counts"]["INTERFERENCE"] == 1
    assert res["counts"]["TIGHT_CLEARANCE"] == 1
    assert res["counts"]["CLEAR"] == 4
    assert res["assembly_bbox"]["size_mm"] == [250.0, 80.0, 25.0]

    pair_map = {(p["part_a"], p["part_b"]): p for p in res["pairs"]}
    assert pair_map[("base.step", "clash.step")]["status"] == "INTERFERENCE"
    assert pair_map[("base.step", "clash.step")]["overlap_volume_mm3"] == 8000.0
    assert pair_map[("base.step", "tight.step")]["status"] == "TIGHT_CLEARANCE"
    assert abs(pair_map[("base.step", "tight.step")]["clearance_mm"] - 0.2) < 1e-4
    assert pair_map[("base.step", "clear.step")]["status"] == "CLEAR"


def test_bom_consistency_audit() -> None:
    clean_bom = [
        {"PartNo": "SW-1001", "Material": "Q235B", "Qty": 2, "Description": "Base Plate"},
        {"PartNo": "SW-1001", "Material": "Q235B", "Qty": 1, "Description": "Base Plate"},
        {"PartNo": "SW-1002", "Material": "SUS304", "Qty": 4, "Description": "DIN Bracket"},
    ]
    ok_res = audit_bom_consistency(clean_bom)
    assert ok_res["passed"] is True
    assert ok_res["issue_count"] == 0
    assert ok_res["unmerged_duplicate_part_nos"] == ["SW-1001"]

    bad_bom = [
        {"PartNo": "SW-1001", "Material": "Q235B", "Qty": 2, "Description": "Base Plate"},
        {"PartNo": "SW-1001", "Material": "SUS304", "Qty": 1, "Description": "Base Plate Rev2"},
        {"PartNo": "SW-1002", "Material": "", "Qty": 0},
        {"PartNo": "SW-1003", "Material": "6061-T6", "Qty": -3},
    ]
    bad_res = audit_bom_consistency(bad_bom)
    assert bad_res["passed"] is False
    assert bad_res["missing_field_count"] >= 1
    assert bad_res["invalid_qty_count"] == 2
    assert bad_res["conflicting_duplicate_count"] == 2
    types = {i["type"] for i in bad_res["issues"]}
    assert types == {"MISSING_FIELD", "INVALID_QTY", "CONFLICTING_DUPLICATE"}


# ---------------------------------------------------------------------------
# 4. New Blocks (10 total) + CLI + 27 MCP Tools
# ---------------------------------------------------------------------------


def test_new_blocks_run_through_mock_backend_and_dfm() -> None:
    assert len(list_blocks()) == 10
    for block_id in ("pcb_enclosure_tray", "din_rail_bracket"):
        compiled = instantiate_block(block_id, part_name=f"unit_{block_id}")
        backend = MockSolidWorksBackend()
        res = run_batch_steps(
            backend,
            compiled["steps"],
            policy=AgentPolicyEngine(tier=TrustTier.AUTONOMOUS),
        )
        assert res["executed"] is True
        process = "sheet_metal" if block_id == "din_rail_bracket" else "fdm_3d"
        dfm = audit_model_dfm(backend.get_snapshot(), process=process)
        assert dfm["passed"] is True


def test_new_cli_commands_and_mcp_tools(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # CLI: eda-enclosure
    eda_file = tmp_path / "board.json"
    eda_file.write_text(json.dumps(_sample_eda_board()), encoding="utf-8")
    out_dir = tmp_path / "enclosure_out"
    assert cli_main(["eda-enclosure", str(eda_file), "--out-dir", str(out_dir)]) == 0
    eda_out = json.loads(capsys.readouterr().out)
    assert eda_out["ok"] is True
    assert eda_out["data"]["clearance_audit"]["passed"] is True
    assert Path(eda_out["data"]["artifacts"]["dxf"]).is_file()

    # CLI: audit-clearance
    s1 = _write_step_box(tmp_path / "a.step", "A", 0, 0, 0, 10, 10, 10)
    s2 = _write_step_box(tmp_path / "b.step", "B", 20, 0, 0, 30, 10, 10)
    assert cli_main(["audit-clearance", str(s1), str(s2)]) == 0
    clr_out = json.loads(capsys.readouterr().out)
    assert clr_out["data"]["passed"] is True
    assert clr_out["data"]["counts"]["CLEAR"] == 1

    # CLI: audit-bom (JSON and CSV)
    bom_file = tmp_path / "bom.json"
    bom_file.write_text(json.dumps([{"PartNo": "P1", "Material": "Q235B", "Qty": 1}]), encoding="utf-8")
    assert cli_main(["audit-bom", str(bom_file)]) == 0
    bom_out = json.loads(capsys.readouterr().out)
    assert bom_out["data"]["passed"] is True

    bom_csv = tmp_path / "bom.csv"
    bom_csv.write_text("PartNo,Material,Qty\nP1,Q235B,2\nP2,SUS304,0\n", encoding="utf-8")
    assert cli_main(["audit-bom", str(bom_csv)]) == 0
    bom_csv_out = json.loads(capsys.readouterr().out)
    assert bom_csv_out["data"]["passed"] is False
    assert bom_csv_out["data"]["invalid_qty_count"] == 1

    # CLI: dfm-audit
    assert cli_main(["dfm-audit", "--block", "din_rail_bracket", "--process", "sheet_metal"]) == 0
    dfm_out = json.loads(capsys.readouterr().out)
    assert dfm_out["data"]["passed"] is True
    assert dfm_out["data"]["process"] == "sheet_metal"

    # MCP: 30 tools + v0.2.0 tools dispatch roundtrip
    rt = SolidWorksMcpRuntime(mode="mock")
    list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 10, "method": "tools/list"}, rt)
    assert list_resp is not None
    assert len(list_resp["result"]["tools"]) == len(TOOLS) == 30

    r_eda = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "sw_compile_eda_enclosure",
                "arguments": {"eda_spec": _sample_eda_board(), "part_name": "mcp_box"},
            },
        },
        rt,
    )
    assert r_eda is not None and r_eda["result"]["isError"] is False
    assert json.loads(r_eda["result"]["content"][0]["text"])["clearance_audit"]["passed"] is True

    r_clr = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "sw_audit_assembly_clearance",
                "arguments": {"step_paths": [str(s1), str(s2)], "min_clearance_mm": 0.5},
            },
        },
        rt,
    )
    assert r_clr is not None and r_clr["result"]["isError"] is False
    assert json.loads(r_clr["result"]["content"][0]["text"])["counts"]["CLEAR"] == 1

    r_bom = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "sw_audit_bom_consistency",
                "arguments": {"bom_rows": [{"PartNo": "P1", "Material": "Q235B", "Qty": 2}]},
            },
        },
        rt,
    )
    assert r_bom is not None and r_bom["result"]["isError"] is False
    assert json.loads(r_bom["result"]["content"][0]["text"])["passed"] is True
