"""v0.3.0 tests for sheet-metal kinematics, laser quote, mate alignment, zero-CDN HTML+SVG showcase, CLI, and 30 MCP tools."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

from agent_solidworks_flow.assembly_audit import audit_mate_alignment
from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.eda_bridge import compile_eda_enclosure
from agent_solidworks_flow.mcp_server import TOOLS, SolidWorksMcpRuntime, handle_jsonrpc_message
from agent_solidworks_flow.neutral_audit import audit_dxf_file
from agent_solidworks_flow.sheet_metal import (
    SHEET_METAL_MATERIALS,
    calculate_sheet_metal_bend,
    estimate_laser_quote,
    list_sheet_metal_materials,
    resolve_sheet_metal_material,
)
from agent_solidworks_flow.showcase import generate_mechanical_showcase


def _write_sample_dxf(path: Path) -> Path:
    dxf = """0
SECTION
2
ENTITIES
0
LINE
8
CUT_OUTER
10
0.0
20
0.0
11
200.0
21
0.0
0
LINE
8
CUT_OUTER
10
200.0
20
0.0
11
200.0
21
100.0
0
LINE
8
CUT_OUTER
10
200.0
20
100.0
11
0.0
21
100.0
0
LINE
8
CUT_OUTER
10
0.0
20
100.0
11
0.0
21
0.0
0
CIRCLE
8
HOLES
10
20.0
20
20.0
40
4.0
0
CIRCLE
8
HOLES
10
180.0
20
80.0
40
4.0
0
ENDSEC
0
EOF
"""
    path.write_text(dxf, encoding="utf-8")
    return path


def _sample_eda_payload() -> dict:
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
            {"ref": "C_MAIN", "side": "top", "height_mm": 12.0},
            {"ref": "U_BOT", "side": "bottom", "height_mm": 2.0},
        ],
        "edge_connectors_mm": [
            {"ref": "J_USB", "edge": "left", "offset_mm": 40.0, "width_mm": 10.0, "height_mm": 4.0},
        ],
    }


# ---------------------------------------------------------------------------
# 1. Sheet-Metal Math, Curated Materials, Tonnage & V-Die Gate
# ---------------------------------------------------------------------------


def test_curated_sheet_metal_materials_and_aliases() -> None:
    expected = {"Q235B", "Q355B", "304SS", "5052-H32", "6061-T6"}
    assert set(SHEET_METAL_MATERIALS) == expected
    assert len(list_sheet_metal_materials()) == 5
    for name, mat in SHEET_METAL_MATERIALS.items():
        assert mat.tensile_strength_rm_mpa > 150.0
        assert 0.25 <= mat.default_k_factor <= 0.50
        assert mat.min_inner_radius_ratio >= 1.0
        assert 6.0 <= mat.recommended_v_die_ratio <= 10.0
        assert resolve_sheet_metal_material(name).name == name

    assert resolve_sheet_metal_material("SUS304").name == "304SS"
    assert resolve_sheet_metal_material("Aluminum 6061").name == "6061-T6"
    with pytest.raises(ValueError, match="Unsupported sheet-metal material"):
        resolve_sheet_metal_material("Unobtanium")


def test_sheet_metal_exact_ba_bd_ossb_and_multi_bend_developed_length() -> None:
    # Single 90 deg bend: t=2.0, Ri=2.0, K=0.44, legs=[50, 30]
    res_90 = calculate_sheet_metal_bend(
        thickness_mm=2.0,
        material="Q235B",
        inside_radius_mm=2.0,
        angle_deg=90.0,
        k_factor=0.44,
        legs_mm=[50.0, 30.0],
        bend_length_mm=1000.0,
        v_die_mm=16.0,
    )
    expected_ba = math.radians(90.0) * (2.0 + 0.44 * 2.0)
    expected_ossb = math.tan(math.radians(45.0)) * (2.0 + 2.0)
    expected_bd = 2.0 * expected_ossb - expected_ba
    assert abs(res_90["bend_allowance_mm"] - expected_ba) < 1e-3
    assert abs(res_90["outside_setback_mm"] - expected_ossb) < 1e-3
    assert abs(res_90["bend_deduction_mm"] - expected_bd) < 1e-3
    assert abs(res_90["developed_length_mm"] - (80.0 - expected_bd)) < 1e-3
    assert abs(sum(res_90["flat_segments_mm"]) + res_90["bend_allowance_mm"] - res_90["developed_length_mm"]) < 1e-2

    # Exact tonnage check: F_kN = 1.42 * 410 * 1000 * 2^2 / (1000 * 16) = 145.55 kN
    expected_kn = 1.42 * 410.0 * 1000.0 * (2.0**2) / (1000.0 * 16.0)
    assert abs(res_90["press_force_kn"] - expected_kn) < 0.05
    assert abs(res_90["press_force_tonnes"] - expected_kn / 9.80665) < 0.02
    assert res_90["flange_gate_passed"] is True
    assert res_90["min_flange_mm"] == pytest.approx(0.7 * 16.0, abs=1e-4)

    # Multi-bend custom angles & inside radii: 3 legs, 2 bends (60 deg R=3, 120 deg R=4)
    multi = calculate_sheet_metal_bend(
        thickness_mm=3.0,
        material="304SS",
        legs_mm=[45.0, 120.0, 55.0],
        bends=[
            {"angle_deg": 60.0, "inside_radius_mm": 3.0, "bend_length_mm": 300.0},
            {"angle_deg": 120.0, "inside_radius_mm": 4.0, "bend_length_mm": 400.0},
        ],
    )
    assert multi["bend_count"] == 2
    b1_ba = math.radians(60.0) * (3.0 + 0.45 * 3.0)
    b1_ossb = math.tan(math.radians(30.0)) * (3.0 + 3.0)
    b1_bd = 2.0 * b1_ossb - b1_ba
    b2_ba = math.radians(120.0) * (4.0 + 0.45 * 3.0)
    b2_ossb = math.tan(math.radians(60.0)) * (4.0 + 3.0)
    b2_bd = 2.0 * b2_ossb - b2_ba
    expected_dev = 45.0 + 120.0 + 55.0 - (b1_bd + b2_bd)
    assert abs(multi["developed_length_mm"] - expected_dev) < 1e-2
    assert abs(sum(multi["flat_segments_mm"]) + multi["bend_allowance_mm"] - multi["developed_length_mm"]) < 1e-2


def test_v_die_minimum_flange_gate_and_tight_radius_warning() -> None:
    # t=4mm Q235B => default V=32mm (8t), min_flange = 0.7 * 32 = 22.4 mm; leg 14mm must warn!
    short_flange = calculate_sheet_metal_bend(
        thickness_mm=4.0,
        material="Q235B",
        legs_mm=[14.0, 100.0],
    )
    assert short_flange["v_die_mm"] == 32.0
    assert short_flange["min_flange_mm"] == pytest.approx(22.4, abs=1e-3)
    assert short_flange["flange_gate_passed"] is False
    assert any(w["code"] == "V_DIE_MIN_FLANGE" for w in short_flange["warnings"])

    # 6061-T6 requires R >= 2.0*t; passing R=1.5mm on t=3.0mm triggers TIGHT_INNER_RADIUS
    tight_al = calculate_sheet_metal_bend(
        thickness_mm=3.0,
        material="6061-T6",
        inside_radius_mm=1.5,
        legs_mm=[40.0, 40.0],
    )
    assert any(w["code"] == "TIGHT_INNER_RADIUS" for w in tight_al["warnings"])


def test_laser_quote_consumes_audit_dxf_metrics(tmp_path: Path) -> None:
    dxf_path = _write_sample_dxf(tmp_path / "bracket_flat.dxf")
    dxf_metrics = audit_dxf_file(dxf_path)
    quote_thin = estimate_laser_quote(
        dxf_metrics=dxf_metrics,
        material="304SS",
        thickness_mm=2.0,
        quantity=10,
    )
    quote_thick = estimate_laser_quote(
        dxf_path=dxf_path,
        material="304SS",
        thickness_mm=8.0,
        quantity=10,
    )
    assert quote_thin["pierces"] == dxf_metrics["estimated_pierces"] == 3
    assert quote_thin["cut_length_mm"] == pytest.approx(dxf_metrics["total_cut_length_mm"], abs=1e-2)
    assert quote_thin["sheet_area_m2"] > 0.02
    assert quote_thin["pierce_time_s"] > 0.0
    assert quote_thin["cut_time_s"] > 0.0
    cb = quote_thin["cost_breakdown"]
    sum_parts = cb["material_cost"] + cb["cutting_cost"] + cb["pierce_cost"] + cb["assist_gas_cost"] + cb["setup_cost_amortized"]
    assert abs(sum_parts - cb["unit_cost"]) < 0.01
    assert abs(cb["unit_cost"] * 10 - cb["total_cost"]) < 0.05
    # Thicker plate takes strictly longer and costs more
    assert quote_thick["total_time_s"] > quote_thin["total_time_s"]
    assert quote_thick["cost_breakdown"]["unit_cost"] > quote_thin["cost_breakdown"]["unit_cost"]


# ---------------------------------------------------------------------------
# 2. Assembly Hole-Mate Alignment Auditor
# ---------------------------------------------------------------------------


def test_mate_alignment_passes_valid_pcb_to_standoff_and_catches_errors() -> None:
    pcb_holes = [
        {"id": "MH1", "x_mm": 5.0, "y_mm": 5.0, "diameter_mm": 3.2, "fastener": "M3"},
        {"id": "MH2", "x_mm": 95.0, "y_mm": 5.0, "diameter_mm": 3.2, "fastener": "M3"},
        {"id": "MH3", "x_mm": 95.0, "y_mm": 75.0, "diameter_mm": 3.2, "fastener": "M3"},
        {"id": "MH4", "x_mm": 5.0, "y_mm": 75.0, "diameter_mm": 3.2, "fastener": "M3"},
    ]
    standoff_holes_ok = [
        {"id": "ST1", "x_mm": 5.05, "y_mm": 5.02, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
        {"id": "ST2", "x_mm": 94.96, "y_mm": 5.03, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
        {"id": "ST3", "x_mm": 95.01, "y_mm": 74.98, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
        {"id": "ST4", "x_mm": 5.00, "y_mm": 75.04, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
    ]
    ok_res = audit_mate_alignment(pcb_holes, standoff_holes_ok, tolerance_mm=0.15)
    assert ok_res["passed"] is True
    assert len(ok_res["matched_pairs"]) == 4
    assert ok_res["misaligned_pairs"] == []
    assert ok_res["incompatible_pairs"] == []
    assert ok_res["orphan_a"] == []
    assert ok_res["orphan_b"] == []

    # Introduce concentricity shift (0.45mm > 0.15mm), fastener mismatch (M6 vs M3), and orphans
    standoff_holes_bad = [
        {"id": "ST1", "x_mm": 5.45, "y_mm": 5.0, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
        {"id": "ST2", "x_mm": 95.0, "y_mm": 5.0, "diameter_mm": 6.6, "fastener": "M6"},
        {"id": "ST3", "x_mm": 95.0, "y_mm": 75.0, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"},
        # MH4 missing -> orphan_a; extra ST_ROGUE at (50, 40) -> orphan_b
        {"id": "ST_ROGUE", "x_mm": 50.0, "y_mm": 40.0, "diameter_mm": 3.2, "fastener": "M3"},
    ]
    bad_res = audit_mate_alignment(pcb_holes, standoff_holes_bad, tolerance_mm=0.15)
    assert bad_res["passed"] is False
    assert len(bad_res["matched_pairs"]) == 1
    assert len(bad_res["misaligned_pairs"]) == 1
    assert bad_res["misaligned_pairs"][0]["offset_mm"] == pytest.approx(0.45, abs=1e-3)
    assert len(bad_res["incompatible_pairs"]) == 1
    assert len(bad_res["orphan_a"]) == 1 and bad_res["orphan_a"][0]["label"] == "MH4"
    assert len(bad_res["orphan_b"]) == 1 and bad_res["orphan_b"][0]["label"] == "ST_ROGUE"


# ---------------------------------------------------------------------------
# 3. Zero-CDN Self-Contained HTML+SVG Mechanical Showcase Generator
# ---------------------------------------------------------------------------


def test_zero_cdn_html_svg_showcase_generation(tmp_path: Path) -> None:
    eda = _sample_eda_payload()
    eda_res = compile_eda_enclosure(eda, part_name="ctrl_box_v3", out_dir=tmp_path / "eda")
    dxf_metrics = audit_dxf_file(eda_res["artifacts"]["dxf"])
    sm_res = calculate_sheet_metal_bend(thickness_mm=2.0, material="5052-H32", legs_mm=[40.0, 108.0, 40.0])
    lq_res = estimate_laser_quote(dxf_metrics=dxf_metrics, material="5052-H32", thickness_mm=2.0, quantity=5)
    mate_res = audit_mate_alignment(eda["mounting_holes_mm"], eda_res["enclosure"]["holes"], tolerance_mm=0.15)
    bom = [
        {"PartNo": "ctrl_box_v3", "Material": "5052-H32", "Qty": 1, "Description": "Controller Tray"},
        {"PartNo": "M3-STANDOFF-4MM", "Material": "Brass", "Qty": 4, "Description": "Hex Standoff"},
    ]
    out_html = tmp_path / "showcase_report.html"
    report = generate_mechanical_showcase(
        title="Controller Enclosure <Sign-Off>",
        eda_result=eda_res,
        sheet_metal_report=sm_res,
        laser_quote=lq_res,
        mate_audit=mate_res,
        bom_rows=bom,
        out_path=out_html,
    )
    assert out_html.is_file()
    html_text = out_html.read_text(encoding="utf-8")
    assert html_text == report["html"]

    # Hard Zero-CDN & Zero-external-URL assertions
    lowered = html_text.lower()
    assert "cdn." not in lowered
    assert "googleapis" not in lowered
    assert "http://" not in lowered
    assert "https://" not in lowered
    assert "<script" not in lowered
    assert "<link" not in lowered
    assert "purple" not in lowered
    assert "7c3aed" not in lowered and "8b5cf6" not in lowered

    # Valid inline multi-view SVG & required engineering sections present
    assert "<svg" in html_text and "</svg>" in html_text
    assert re.search(r"<svg[^>]*viewBox=", html_text)
    assert "VIEW A" in html_text and "VIEW B" in html_text and "VIEW C" in html_text
    assert "Mass, Bounding Box" in html_text
    assert "EDA-to-Enclosure Clearance Summary" in html_text
    assert "Sheet-Metal Bending" in html_text
    assert "Bill of Materials" in html_text
    assert "M3-STANDOFF-4MM" in html_text
    # Ensure HTML-escaped title (no raw <Sign-Off> tag injection)
    assert "&lt;Sign-Off&gt;" in html_text


# ---------------------------------------------------------------------------
# 4. CLI Commands & 30-Tool MCP Server Roundtrip
# ---------------------------------------------------------------------------


def test_v03_cli_commands_and_30_mcp_tools(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dxf_path = _write_sample_dxf(tmp_path / "plate.dxf")

    # CLI: sheet-metal-calc
    assert (
        cli_main(
            [
                "sheet-metal-calc",
                "--thickness-mm",
                "3",
                "--material",
                "Q355B",
                "--legs-mm",
                "50",
                "100",
                "50",
                "--bend-length-mm",
                "250",
            ]
        )
        == 0
    )
    sm_out = json.loads(capsys.readouterr().out)
    assert sm_out["ok"] is True
    assert sm_out["data"]["bend_count"] == 2
    assert sm_out["data"]["flange_gate_passed"] is True

    # CLI: laser-quote
    assert cli_main(["laser-quote", str(dxf_path), "--material", "Q235B", "--thickness-mm", "3", "--quantity", "4"]) == 0
    lq_out = json.loads(capsys.readouterr().out)
    assert lq_out["ok"] is True
    assert lq_out["data"]["pierces"] == 3
    assert lq_out["data"]["cost_breakdown"]["total_cost"] > 0

    # CLI: audit-mates
    mates_json = tmp_path / "mates.json"
    mates_json.write_text(
        json.dumps(
            {
                "part_a_holes": [{"x_mm": 10, "y_mm": 10, "diameter_mm": 3.2, "fastener": "M3"}],
                "part_b_holes": [{"x_mm": 10.05, "y_mm": 10.0, "diameter_mm": 2.5, "fastener": "M3", "hole_type": "tapped"}],
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["audit-mates", str(mates_json), "--tolerance-mm", "0.15"]) == 0
    mates_out = json.loads(capsys.readouterr().out)
    assert mates_out["ok"] is True
    assert mates_out["data"]["passed"] is True

    # CLI: showcase
    html_out = tmp_path / "cli_showcase.html"
    assert cli_main(["showcase", "--block", "din_rail_bracket", "--out", str(html_out)]) == 0
    show_out = json.loads(capsys.readouterr().out)
    assert show_out["ok"] is True
    assert html_out.is_file()
    assert "http://" not in html_out.read_text(encoding="utf-8").lower()

    # MCP: 36 tools total + dispatch roundtrip for sheet-metal/mates/showcase tools
    rt = SolidWorksMcpRuntime(mode="mock")
    list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 100, "method": "tools/list"}, rt)
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    assert len(tools) == len(TOOLS) == 36
    names = {t["name"] for t in tools}
    assert {"sw_sheet_metal_calc", "sw_audit_mate_alignment", "sw_generate_showcase"}.issubset(names)

    r_sm = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "sw_sheet_metal_calc",
                "arguments": {
                    "thickness_mm": 2.0,
                    "material": "Q235B",
                    "legs_mm": [40.0, 80.0],
                    "dxf_path": str(dxf_path),
                    "quantity": 2,
                },
            },
        },
        rt,
    )
    assert r_sm is not None and r_sm["result"]["isError"] is False
    sm_payload = json.loads(r_sm["result"]["content"][0]["text"])
    assert sm_payload["flange_gate_passed"] is True
    assert sm_payload["laser_quote"]["pierces"] == 3

    r_mate = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {
                "name": "sw_audit_mate_alignment",
                "arguments": {
                    "part_a_holes": [[10, 10, 3.2], [90, 10, 3.2]],
                    "part_b_holes": [[10.05, 10.0, 3.4], [90.5, 10.0, 3.4]],
                    "tolerance_mm": 0.15,
                },
            },
        },
        rt,
    )
    assert r_mate is not None and r_mate["result"]["isError"] is False
    mate_payload = json.loads(r_mate["result"]["content"][0]["text"])
    assert mate_payload["passed"] is False
    assert len(mate_payload["matched_pairs"]) == 1
    assert len(mate_payload["misaligned_pairs"]) == 1

    mcp_html = tmp_path / "mcp_showcase.html"
    r_show = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {
                "name": "sw_generate_showcase",
                "arguments": {
                    "title": "MCP Showcase Report",
                    "sheet_metal_report": sm_payload,
                    "mate_audit": mate_payload,
                    "out_path": str(mcp_html),
                },
            },
        },
        rt,
    )
    assert r_show is not None and r_show["result"]["isError"] is False
    assert mcp_html.is_file()
    mcp_html_txt = mcp_html.read_text(encoding="utf-8")
    assert "<svg" in mcp_html_txt and "https://" not in mcp_html_txt.lower()


def test_cli_envelope_piping_for_audit_mates_and_showcase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    board_path = tmp_path / "board.json"
    board_path.write_text(json.dumps(_sample_eda_payload()), encoding="utf-8")
    enc_dir = tmp_path / "enc_out"

    assert cli_main(["eda-enclosure", str(board_path), "--out-dir", str(enc_dir)]) == 0
    eda_env_text = capsys.readouterr().out
    eda_env_path = tmp_path / "eda_env.json"
    eda_env_path.write_text(eda_env_text, encoding="utf-8")

    # Pipe board JSON vs enveloped eda-enclosure JSON into audit-mates
    assert cli_main(["audit-mates", "--part-a", str(board_path), "--part-b", str(eda_env_path)]) == 0
    mate_env = json.loads(capsys.readouterr().out)
    assert mate_env["ok"] is True
    assert mate_env["data"]["passed"] is True
    assert mate_env["data"]["matched_count"] == 4

    # Pipe enveloped eda-enclosure JSON directly into showcase
    env_html = tmp_path / "env_showcase.html"
    assert cli_main(["showcase", str(eda_env_path), "--out", str(env_html)]) == 0
    show_env = json.loads(capsys.readouterr().out)
    assert show_env["ok"] is True
    assert show_env["data"]["overall_passed"] is True
    html_txt = env_html.read_text(encoding="utf-8")
    assert "PCB-to-Wall Clearance" in html_txt
    assert "http://" not in html_txt.lower() and "https://" not in html_txt.lower()

