"""v0.5.0 offline test suite: 1D Tolerance Stack-Up Engine & End-to-End EDA 2-Part Enclosure Assembly Compiler."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from agent_solidworks_flow import __version__
from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.eda_assembly import compile_eda_assembly
from agent_solidworks_flow.mcp_server import TOOLS, SolidWorksMcpRuntime, handle_jsonrpc_message
from agent_solidworks_flow.neutral_audit import audit_dxf_file, audit_step_file
from agent_solidworks_flow.showcase import generate_mechanical_showcase
from agent_solidworks_flow.tolerance_stack import (
    analyze_tolerance_loop,
    analyze_tolerance_stack,
    lookup_iso2768_linear_tol,
    resolve_process_tolerance_mm,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _rich_pcb_spec(*, connector_clearance_mm: float = 0.65) -> dict[str, Any]:
    return {
        "board_mm": {"width_mm": 120.0, "height_mm": 85.0},
        "pcb_thickness_mm": 1.6,
        "mounting_holes_mm": [
            {"x_mm": 6.0, "y_mm": 6.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 114.0, "y_mm": 6.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 114.0, "y_mm": 79.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
            {"x_mm": 6.0, "y_mm": 79.0, "diameter_mm": 3.2, "fastener": "M3", "boss_od_mm": 6.4},
        ],
        "tall_components_mm": [
            {"ref": "C_BULK1", "side": "top", "height_mm": 16.0},
            {"ref": "L_BUCK", "side": "top", "height_mm": 10.5},
            {"ref": "U_BOT_TVS", "side": "bottom", "height_mm": 2.2},
        ],
        "edge_connectors_mm": [
            {
                "ref": "J_USBC",
                "edge": "left",
                "offset_mm": 28.0,
                "width_mm": 9.2,
                "height_mm": 3.5,
                "clearance_mm": connector_clearance_mm,
            },
            {
                "ref": "J_RJ45",
                "edge": "left",
                "offset_mm": 60.0,
                "width_mm": 16.0,
                "height_mm": 13.5,
                "clearance_mm": connector_clearance_mm,
            },
            {
                "ref": "J_SMA",
                "edge": "right",
                "offset_mm": 42.5,
                "width_mm": 8.0,
                "height_mm": 8.0,
                "clearance_mm": connector_clearance_mm,
            },
            {
                "ref": "J_PWR_TB",
                "edge": "bottom",
                "offset_mm": 60.0,
                "width_mm": 20.0,
                "height_mm": 10.0,
                "clearance_mm": connector_clearance_mm,
            },
        ],
    }


def _sourced_aluminum_rates() -> dict[str, Any]:
    return {
        "materials": {
            "5052-H32": {"value": 25.5, "basis": "purchase", "ref": "PO-2026-AL-01", "date": "2026-12-20"},
            "6061-T6": {"value": 27.0, "basis": "supplier_quote", "ref": "SQ-2026-AL-02", "date": "2026-12-21"},
        },
        "machine_hourly_rate": {"value": 240.0, "basis": "standard_cost", "ref": "COST-LASER-01"},
        "gas_hourly_rate": {
            "N2": {"value": 42.0, "basis": "standard_cost", "ref": "COST-N2-01"},
        },
        "nozzle_wear_per_pierce": {"value": 0.03, "basis": "standard_cost", "ref": "COST-NZ-01"},
    }


# ---------------------------------------------------------------------------
# 1. 1D Tolerance Stack-Up Engine Tests (WC, RSS, Modified-RSS, Cpk, PPM)
# ---------------------------------------------------------------------------


def test_tolerance_loop_exact_wc_rss_mrss_and_asymmetric_mean_shift() -> None:
    # Asymmetric tolerances:
    # A: 50.0 (+0.20 / -0.00) -> mean = 50.10, half_band = 0.10 (+1)
    # B: 48.0 (+0.10 / -0.30) -> mean = 47.90, half_band = 0.20 (-1)
    # C:  1.0 (+0.30 / -0.30) -> mean =  1.00, half_band = 0.30 (-1)
    # Nominal gap = 50 - 48 - 1 = 1.00 mm
    # Shifted mean gap = 50.10 - 47.90 - 1.00 = 1.20 mm (+0.20 shift)
    # WC half_band = 0.10 + 0.20 + 0.30 = 0.60 mm -> WC [0.60, 1.80]
    # RSS (3-sigma) half_band = sqrt(0.1^2 + 0.2^2 + 0.3^2) = sqrt(0.14) = 0.374166 mm
    # Modified-RSS (k=1.5) = min(1.5 * 0.374166, 0.60) = 0.561249 mm
    res = analyze_tolerance_loop(
        [
            {"name": "Housing_Cavity", "nominal_mm": 50.0, "tol_plus_mm": 0.20, "tol_minus_mm": 0.00, "direction": "+1"},
            {"name": "Insert_Block", "nominal_mm": 48.0, "tol_plus_mm": 0.10, "tol_minus_mm": 0.30, "direction": "-1"},
            {"name": "Shim_Plate", "nominal_mm": 1.0, "bilateral_tol_mm": 0.30, "direction": "-1"},
        ],
        loop_id="TOL-ASYM-1",
        axis="X",
        target_min_mm=0.0,
        target_max_mm=2.5,
        pass_criterion="worst_case",
    )
    assert res["passed"] is True
    assert res["nominal_gap_mm"] == pytest.approx(1.0, abs=1e-4)
    assert res["mean_gap_mm"] == pytest.approx(1.2, abs=1e-4)
    assert res["mean_shift_mm"] == pytest.approx(0.2, abs=1e-4)
    assert res["worst_case"]["half_band_mm"] == pytest.approx(0.6, abs=1e-4)
    assert res["worst_case"]["min_mm"] == pytest.approx(0.6, abs=1e-4)
    assert res["worst_case"]["max_mm"] == pytest.approx(1.8, abs=1e-4)

    expected_rss = math.sqrt(0.14)
    assert res["rss"]["half_band_mm"] == pytest.approx(expected_rss, abs=1e-4)
    assert res["modified_rss"]["half_band_mm"] == pytest.approx(1.5 * expected_rss, abs=1e-4)

    # Top variance contributor must be Shim_Plate (0.09 / 0.14 = 64.29%)
    assert res["top_driver"]["name"] == "Shim_Plate"
    assert res["top_driver"]["rss_variance_share_pct"] == pytest.approx(0.09 / 0.14 * 100.0, abs=0.05)


def test_tolerance_exact_gaussian_cpk_ppm_and_process_presets() -> None:
    # Single contributor: mean = 0.90 mm, tol = +/-0.90 mm at 3-sigma -> sigma = 0.30 mm.
    # With LSL = 0.0 -> Z_lower = 0.90 / 0.30 = 3.0 -> Cpk = 1.000, one-sided tail = 1349.9 ppm
    res = analyze_tolerance_loop(
        [{"name": "Gap", "nominal_mm": 0.90, "bilateral_tol_mm": 0.90, "direction": "+1"}],
        target_min_mm=0.0,
        target_max_mm=None,
        pass_criterion="rss",
    )
    assert res["capability"]["z_lower"] == pytest.approx(3.0, abs=1e-3)
    assert res["capability"]["cpk"] == pytest.approx(1.0, abs=1e-3)
    assert res["capability"]["defect_ppm"] == pytest.approx(1349.9, abs=1.0)
    assert res["capability"]["yield_pct"] == pytest.approx(99.865, abs=0.002)

    # ISO 2768-1 lookup + process presets + sensitivity lever
    assert lookup_iso2768_linear_tol(25.0, "m") == 0.20
    assert lookup_iso2768_linear_tol(100.0, "f") == 0.15
    assert lookup_iso2768_linear_tol(250.0, "c") == 1.20
    assert resolve_process_tolerance_mm("iso2768_m", 100.0) == 0.30
    assert resolve_process_tolerance_mm("press_brake_bend") == 0.25

    lever_res = analyze_tolerance_loop(
        [
            {"name": "Slot", "nominal_mm": 20.0, "process_grade": "iso2768_m", "sensitivity": 1.0},
            {"name": "PinPair", "min_mm": 9.4, "max_mm": 9.6, "sensitivity": -2.0},
        ],
        target_min_mm=0.0,
        pass_criterion="worst_case",
    )
    # Slot: 20 +/-0.20; PinPair: mean 9.5 +/-0.10 * (-2) -> -19.0 +/-0.20 -> nominal=1.0, WC=0.40 -> min=0.60
    assert lever_res["nominal_gap_mm"] == pytest.approx(1.0, abs=1e-4)
    assert lever_res["worst_case"]["half_band_mm"] == pytest.approx(0.4, abs=1e-4)
    assert lever_res["passed"] is True


def test_tolerance_overflow_recommendations_and_validation_errors() -> None:
    stack = analyze_tolerance_stack(
        {
            "assembly_name": "Connector_Fit_Failure",
            "pass_criterion": "worst_case",
            "loops": [
                {
                    "loop_id": "USB-Z",
                    "title": "USB-C Cutout Z Alignment",
                    "axis": "Z",
                    "target_min_mm": 0.0,
                    "contributors": [
                        {"name": "Cutout_Clearance", "nominal_mm": 0.40, "bilateral_tol_mm": 0.15, "direction": "+1"},
                        {"name": "Bend_Z_Drift", "nominal_mm": 0.0, "bilateral_tol_mm": 0.35, "direction": "-1"},
                        {"name": "PCB_Thickness", "nominal_mm": 0.0, "bilateral_tol_mm": 0.16, "direction": "-1"},
                    ],
                },
                {
                    "loop_id": "LID-MAX-RATTLE",
                    "title": "Max Lid Rattle Bound",
                    "axis": "X",
                    "target_min_mm": 0.05,
                    "target_max_mm": 0.60,
                    "contributors": [
                        {"name": "Lid_Gap", "nominal_mm": 0.50, "bilateral_tol_mm": 0.25, "direction": "+1"},
                    ],
                },
            ],
        }
    )
    assert stack["passed"] is False
    assert stack["failed_count"] == 2
    assert set(stack["failed_loop_ids"]) == {"USB-Z", "LID-MAX-RATTLE"}
    assert stack["loops"][0]["worst_case"]["min_mm"] == pytest.approx(0.40 - 0.66, abs=1e-4)
    assert stack["loops"][0]["top_driver"]["name"] == "Bend_Z_Drift"
    assert any("Bend_Z_Drift" in r for r in stack["recommendations"])
    assert any("Reduce nominal gap" in r for r in stack["recommendations"])

    # Invalid inputs fail loud
    with pytest.raises(ValueError):
        analyze_tolerance_loop([])
    with pytest.raises(ValueError):
        analyze_tolerance_loop([{"name": "X", "nominal_mm": 10.0, "bilateral_tol_mm": 0.1, "sensitivity": 0.0}])
    with pytest.raises(ValueError):
        analyze_tolerance_loop([{"name": "X", "min_mm": 10.0, "max_mm": 5.0}])
    with pytest.raises(ValueError):
        resolve_process_tolerance_mm("nonexistent_process")


# ---------------------------------------------------------------------------
# 2. End-to-End EDA-to-2-Part-Enclosure Assembly Compiler Tests
# ---------------------------------------------------------------------------


def test_eda_assembly_full_happy_path_6_gates_and_all_artifacts(tmp_path: Path) -> None:
    out_dir = tmp_path / "ctrl_enclosure"
    res = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.90),
        assembly_name="ctrl_box_v5",
        enclosure_style="sheet_metal_2pc",
        material="5052-H32",
        sheet_thickness_mm=1.5,
        tolerance_criterion="worst_case",
        rate_sheet=_sourced_aluminum_rates(),
        quantity=10,
        out_dir=out_dir,
        strict=True,
    )
    assert res["overall_passed"] is True
    assert all(res["gates"].values())
    assert len(res["gates"]) == 6

    # Verify dual mates (4 PCB<->Base + 4 Base<->Lid = 8 matched holes, 0 faults)
    assert res["mate_audit"]["passed"] is True
    assert res["mate_audit"]["pcb_to_base"]["matched_count"] == 4
    assert res["mate_audit"]["base_to_lid"]["matched_count"] == 4
    assert res["mate_audit"]["matched_count"] == 8

    # Verify DFM passed on both Base Tray and Top Lid
    assert res["dfm_report"]["passed"] is True
    assert res["dfm_report"]["base_tray"]["passed"] is True
    assert res["dfm_report"]["top_lid"]["passed"] is True

    # Verify sheet-metal unfolded flat dimensions match exact L + 2*H - 2*BD
    base_enc = res["base_tray"]["enclosure"]
    bd = res["fabrication"]["base_bend_x"]["bends"][0]["bend_deduction_mm"]
    expected_flat_x = base_enc["outer_length_mm"] + 2.0 * base_enc["total_tray_height_mm"] - 2.0 * bd
    assert res["base_tray"]["flat_blank_mm"]["flat_width_mm"] == pytest.approx(expected_flat_x, abs=0.01)

    # Verify confirmed rate-sheet pricing (sourced rates -> confirmed, not placeholder)
    assert res["fabrication"]["combined_laser_quote"]["price_status"] == "confirmed"
    assert res["fabrication"]["combined_laser_quote"]["cost_breakdown"]["unit_cost"] > 0.0

    # Verify tolerance stack includes Z-TOP, Z-BOT, XY-WALL, LID-FIT + 2 loops per connector (4*2 = 8) = 12 loops
    assert res["tolerance_stack"]["passed"] is True
    assert res["tolerance_stack"]["loop_count"] == 12
    assert res["tolerance_stack"]["worst_case_passed"] is True

    # Verify BOM contains Base, Lid, Standoffs, PCB screws, Lid screws, PCBA and passes consistency audit
    assert res["bom_audit"]["passed"] is True
    assert len(res["bom_rows"]) == 6
    part_nos = {r["PartNo"] for r in res["bom_rows"]}
    assert "ctrl_box_v5-BASE" in part_nos
    assert "ctrl_box_v5-LID" in part_nos
    assert any("STANDOFF" in p for p in part_nos)

    # Verify all 9 files exist and pass independent parsers
    assert len(res["artifacts"]) == 9
    for p_str in res["artifacts"].values():
        assert Path(p_str).is_file()

    base_step_audit = audit_step_file(res["artifacts"]["base_step"])
    lid_step_audit = audit_step_file(res["artifacts"]["lid_step"])
    assert base_step_audit["solid_brep_count"] >= 1
    assert lid_step_audit["solid_brep_count"] >= 1

    base_dxf_audit = audit_dxf_file(res["artifacts"]["base_flat_dxf"])
    lid_dxf_audit = audit_dxf_file(res["artifacts"]["lid_flat_dxf"])
    assert "CUT_OUTER" in base_dxf_audit["layers"]
    assert "BEND_LINES" in base_dxf_audit["layers"]
    assert "CONNECTOR_CUTOUTS" in base_dxf_audit["layers"]
    assert "MOUNTING_HOLES" in base_dxf_audit["layers"]
    assert "LID_MOUNT_HOLES" in lid_dxf_audit["layers"]
    assert base_dxf_audit["width_mm"] == pytest.approx(expected_flat_x, abs=0.05)

    # Verify emitted CadQuery Python is syntactically valid and contains Assembly + cutouts
    cq_src = Path(res["artifacts"]["cadquery_py"]).read_text(encoding="utf-8")
    compile(cq_src, "ctrl_box_v5_assembly_cadquery.py", "exec")
    assert "cq.Assembly(" in cq_src and "J_USBC" in cq_src and "J_RJ45" in cq_src

    vba_src = Path(res["artifacts"]["solidworks_vba"]).read_text(encoding="utf-8")
    assert "Sub main()" in vba_src and "ctrl_box_v5-LID" in vba_src

    # Verify zero-CDN HTML+SVG signoff dossier
    html_txt = Path(res["artifacts"]["signoff_dossier_html"]).read_text(encoding="utf-8")
    low = html_txt.lower()
    assert "http://" not in low and "https://" not in low and "<link" not in low
    assert "purple" not in low and "7c3aed" not in low
    assert "1D Worst-Case &amp; RSS Tolerance Stack-Up Audit" in html_txt
    assert "2-Part Matched Enclosure Assembly &amp; Flat Patterns" in html_txt
    assert "TOL-CONN-J_USBC-Z" in html_txt
    assert f"v{__version__}" in html_txt


def test_eda_assembly_catches_tolerance_overflow_mate_offset_and_flange_failure() -> None:
    # Case A: Tight 0.15 mm connector clearance -> fails BOTH RSS and Worst-Case tolerance stack!
    res_overflow = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.15),
        assembly_name="tight_conn_box",
        tolerance_criterion="rss",
    )
    assert res_overflow["overall_passed"] is False
    assert res_overflow["gates"]["tolerance_stack"] is False
    assert res_overflow["tolerance_stack"]["rss_passed"] is False
    assert any("TOL-CONN-J_USBC-Z" in fid for fid in res_overflow["tolerance_stack"]["failed_loop_ids"])
    assert res_overflow["fabrication"]["combined_laser_quote"]["price_status"] == "placeholder"

    with pytest.raises(ValueError, match="tolerance_stack"):
        compile_eda_assembly(
            _rich_pcb_spec(connector_clearance_mm=0.15),
            tolerance_criterion="rss",
            strict=True,
        )

    # Case B: Nominal 0.50 mm connector clearance passes 3-sigma RSS but FAILS Worst-Case!
    res_rss_ok = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.50),
        tolerance_criterion="rss",
    )
    assert res_rss_ok["gates"]["tolerance_stack"] is True
    assert res_rss_ok["tolerance_stack"]["worst_case_passed"] is False

    res_wc_fail = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.50),
        tolerance_criterion="worst_case",
    )
    assert res_wc_fail["gates"]["tolerance_stack"] is False
    assert res_wc_fail["overall_passed"] is False

    # Case C: Lid hole pattern shifted by 0.45 mm -> caught by Gate 2 (Base<->Lid mate alignment)!
    res_mate_fail = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.90),
        lid_params={"hole_offset_mm": [0.45, 0.0]},
        tolerance_criterion="rss",
    )
    assert res_mate_fail["gates"]["mate_alignment"] is False
    assert res_mate_fail["mate_audit"]["base_to_lid"]["misaligned_count"] == 4
    assert res_mate_fail["overall_passed"] is False

    # Case D: Lid skirt too short for V-die (3.0 mm < 0.7 * 9.0 = 6.3 mm) -> caught by Gate 4!
    res_flange_fail = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.90),
        lid_params={"skirt_height_mm": 3.0},
        tolerance_criterion="rss",
    )
    assert res_flange_fail["gates"]["sheet_metal_flange"] is False
    assert res_flange_fail["overall_passed"] is False

    # Case D2: Sheet-metal lid slip fit too tight (0.25 mm < 0.354 mm RSS press-brake stack) -> caught by TOL-LID-FIT!
    res_lid_bind = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.90),
        lid_params={"lid_fit_clearance_mm": 0.25},
        tolerance_criterion="rss",
    )
    assert res_lid_bind["gates"]["tolerance_stack"] is False
    assert "TOL-LID-FIT" in res_lid_bind["tolerance_stack"]["failed_loop_ids"]

    # Case F: Connector z_offset pushes cutout above wall top + tight lid interior crashes tall capacitor
    tall_conn_spec = _rich_pcb_spec(connector_clearance_mm=0.90)
    tall_conn_spec["edge_connectors_mm"][0]["z_offset_mm"] = 18.0
    res_z_crash = compile_eda_assembly(
        tall_conn_spec,
        enclosure_params={"lid_interior_height_mm": 17.5},
        tolerance_criterion="rss",
    )
    assert res_z_crash["gates"]["eda_clearances"] is False
    assert res_z_crash["gates"]["tolerance_stack"] is False
    assert "TOL-Z-TOP" in res_z_crash["tolerance_stack"]["failed_loop_ids"]
    assert any(w["code"] == "CONN_EXCEEDS_WALL_TOP" for w in res_z_crash["connector_warnings"])
    assert res_z_crash["overall_passed"] is False

    # Case E: CNC 2-piece enclosure style passes with tight CNC tolerances even under worst_case at 0.55 mm
    res_cnc = compile_eda_assembly(
        _rich_pcb_spec(connector_clearance_mm=0.55),
        assembly_name="cnc_box_v1",
        enclosure_style="cnc_2pc",
        tolerance_criterion="worst_case",
    )
    assert res_cnc["enclosure_style"] == "cnc_2pc"
    assert res_cnc["tolerance_preset"] == "cnc_precision"
    assert res_cnc["dfm_report"]["process"] == "cnc"
    assert res_cnc["overall_passed"] is True


# ---------------------------------------------------------------------------
# 3. CLI, 38-Tool MCP Server & GitHub Pages v0.5.0 Showcase Gate
# ---------------------------------------------------------------------------


def test_v05_cli_mcp_38_tools_and_pages_showcase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert __version__ == "0.5.0"

    # CLI: tolerance-stack with HTML output + strict failure exit code
    tol_spec = tmp_path / "tol_spec.json"
    tol_spec.write_text(
        json.dumps(
            {
                "assembly_name": "CLI_Stack",
                "loops": [
                    {
                        "loop_id": "L1",
                        "title": "Shaft Endplay",
                        "axis": "X",
                        "target_min_mm": 0.05,
                        "contributors": [
                            {"name": "Housing", "nominal_mm": 40.5, "bilateral_tol_mm": 0.10, "direction": "+1"},
                            {"name": "Shaft", "nominal_mm": 40.0, "bilateral_tol_mm": 0.10, "direction": "-1"},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    tol_html = tmp_path / "tol_report.html"
    assert cli_main(["tolerance-stack", str(tol_spec), "--out-html", str(tol_html), "--strict"]) == 0
    tol_env = json.loads(capsys.readouterr().out)
    assert tol_env["ok"] is True
    assert tol_html.is_file()
    assert "1D TOLERANCE STACK-UP ENVELOPE" in tol_html.read_text(encoding="utf-8")

    # CLI: eda-assembly full artifact generation + strict failure exit code
    board_ok = tmp_path / "board_ok.json"
    board_ok.write_text(json.dumps(_rich_pcb_spec(connector_clearance_mm=0.90)), encoding="utf-8")
    assy_dir = tmp_path / "cli_assy"
    assert (
        cli_main(
            [
                "eda-assembly",
                str(board_ok),
                "--assembly-name",
                "cli_ctrl_v1",
                "--criterion",
                "worst_case",
                "--out-dir",
                str(assy_dir),
                "--strict",
            ]
        )
        == 0
    )
    assy_env = json.loads(capsys.readouterr().out)
    assert assy_env["ok"] is True
    assert Path(assy_env["data"]["artifacts"]["signoff_dossier_html"]).is_file()

    board_bad = tmp_path / "board_bad.json"
    board_bad.write_text(json.dumps(_rich_pcb_spec(connector_clearance_mm=0.10)), encoding="utf-8")
    assert cli_main(["eda-assembly", str(board_bad), "--criterion", "rss", "--strict"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Standalone showcase with tolerance_stack payload
    tol_only_html = tmp_path / "standalone_tol.html"
    show_res = generate_mechanical_showcase(
        title="Standalone Tolerance Dossier",
        tolerance_stack=tol_env["data"],
        out_path=tol_only_html,
    )
    assert show_res["overall_passed"] is True
    assert "tolerance_stackup" in show_res["sections"]

    # MCP: 38 tools registered & new v0.5.0 tools dispatch cleanly
    rt = SolidWorksMcpRuntime(mode="mock")
    list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, rt)
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    assert len(tools) == len(TOOLS) == 38
    names = {t["name"] for t in tools}
    assert {"sw_tolerance_stack", "sw_compile_eda_assembly"}.issubset(names)

    r_tol = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "sw_tolerance_stack",
                "arguments": {"spec_path": str(tol_spec), "pass_criterion": "worst_case"},
            },
        },
        rt,
    )
    assert r_tol is not None and r_tol["result"]["isError"] is False
    assert json.loads(r_tol["result"]["content"][0]["text"])["passed"] is True

    mcp_assy_dir = tmp_path / "mcp_assy"
    r_assy = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "sw_compile_eda_assembly",
                "arguments": {
                    "eda_spec": _rich_pcb_spec(connector_clearance_mm=0.90),
                    "assembly_name": "mcp_ctrl_v5",
                    "tolerance_criterion": "worst_case",
                    "out_dir": str(mcp_assy_dir),
                },
            },
        },
        rt,
    )
    assert r_assy is not None and r_assy["result"]["isError"] is False
    assy_payload = json.loads(r_assy["result"]["content"][0]["text"])
    assert assy_payload["overall_passed"] is True
    assert Path(assy_payload["artifacts"]["signoff_dossier_html"]).is_file()

    # GitHub Pages showcase: v0.5.0, 38 tools, tolerance sandbox, zero CDN, zero purple
    pages_html = (REPO_ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    lowered = pages_html.lower()
    assert "cdn." not in lowered and "googleapis" not in lowered and "unpkg" not in lowered
    assert "<link" not in lowered
    assert "purple" not in lowered and "7c3aed" not in lowered and "8b5cf6" not in lowered
    assert "<svg" in pages_html and "v0.5.0" in pages_html and "38" in pages_html
    assert "sw_compile_eda_assembly" in pages_html and "sw_tolerance_stack" in pages_html
