"""Offline unit & CLI tests for sheet-metal DXF manufacturability (DFM) audit engine."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.dxf_dfm_audit import (
    DXF_DFM_FIXTURE_PRESETS,
    audit_dxf_dfm,
    classify_thermal_cutting_process,
    generate_synthetic_dxf_fixture,
    parse_dxf_geometry,
    render_dxf_dfm_html,
)
from agent_solidworks_flow.mcp_server import TOOLS


def test_clean_fixture_passes_zero_errors_and_emits_zero_cdn_html(tmp_path: Path) -> None:
    dxf_path = tmp_path / "clean_plate.dxf"
    html_path = tmp_path / "clean_report.html"
    json_path = tmp_path / "clean_report.json"

    fix = generate_synthetic_dxf_fixture("clean", dxf_path, width_mm=200.0, height_mm=120.0)
    assert Path(fix["out_path"]).is_file()

    report = audit_dxf_dfm(
        dxf_path,
        thickness_mm=3.0,
        material="Q235B",
        out_html=html_path,
        out_json=json_path,
    )
    assert report["passed"] is True
    assert report["verdict"] == "PASS"
    assert report["counts"]["error"] == 0
    assert report["counts"]["warning"] == 0
    assert report["summary"]["closed_loop_count"] == 1
    assert report["summary"]["micro_gap_count"] == 0
    assert report["summary"]["overlap_count"] == 0
    assert report["summary"]["hole_count"] == 4
    assert report["process_routing"]["recommended_process"] == "fiber_laser_thin"

    # Verify JSON & zero-CDN HTML+SVG checkup report
    parsed_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed_json["verdict"] == "PASS"

    html_txt = html_path.read_text(encoding="utf-8")
    low = html_txt.lower()
    assert "<svg" in low
    assert "http://" not in low and "https://" not in low and "<link" not in low
    assert "purple" not in low and "7c3aed" not in low and "8b5cf6" not in low
    assert "PASS" in html_txt


def test_detects_micro_gap_and_open_contour(tmp_path: Path) -> None:
    gap_dxf = tmp_path / "gap.dxf"
    generate_synthetic_dxf_fixture("micro_gap", gap_dxf)

    rep = audit_dxf_dfm(gap_dxf, thickness_mm=3.0, material="Q235B")
    assert rep["passed"] is False
    assert rep["verdict"] == "FAIL"
    assert rep["summary"]["micro_gap_count"] == 1
    assert rep["micro_gaps"][0]["gap_mm"] == pytest.approx(0.35, abs=0.01)
    rule_ids = {f["rule_id"] for f in rep["findings"]}
    assert "DXF-DFM-OPEN-GAP" in rule_ids

    # Large unclosed contour (50 mm missing edge -> unmatched open chain)
    open_dxf = tmp_path / "open_chain.dxf"
    open_dxf.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLINE\n8\nCUT_OUTER\n10\n0\n20\n0\n11\n100\n21\n0\n"
        "0\nLINE\n8\nCUT_OUTER\n10\n100\n20\n0\n11\n100\n21\n50\n"
        "0\nLINE\n8\nCUT_OUTER\n10\n100\n20\n50\n11\n0\n21\n50\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    rep_open = audit_dxf_dfm(open_dxf, thickness_mm=2.0)
    assert rep_open["passed"] is False
    assert len(rep_open["open_contours"]) == 1
    assert any(f["rule_id"] == "DXF-DFM-OPEN-CONTOUR" for f in rep_open["findings"])


def test_detects_exact_and_partial_overlapping_lines_and_duplicate_circles(tmp_path: Path) -> None:
    ov_dxf = tmp_path / "overlap.dxf"
    generate_synthetic_dxf_fixture("overlapping_lines", ov_dxf)

    rep = audit_dxf_dfm(ov_dxf, thickness_mm=3.0)
    assert rep["passed"] is False
    kinds = {ov["kind"] for ov in rep["overlaps"]}
    assert {"exact_duplicate", "partial_overlap", "duplicate_circle"} <= kinds
    rule_ids = {f["rule_id"] for f in rep["findings"]}
    assert "DXF-DFM-OVERLAP-LINE" in rule_ids
    assert "DXF-DFM-DUP-CIRCLE" in rule_ids
    # Duplicate circle must be deduplicated before hole count & spacing audit
    assert rep["summary"]["hole_count"] == 1


def test_detects_small_holes_edge_margin_and_hole_spacing_redlines(tmp_path: Path) -> None:
    dxf_path = tmp_path / "holes_bad.dxf"
    generate_synthetic_dxf_fixture("small_holes_and_margins", dxf_path)

    rep = audit_dxf_dfm(dxf_path, thickness_mm=6.0, material="Q355B")
    assert rep["passed"] is False
    err_rules = {f["rule_id"] for f in rep["findings"] if f["severity"] == "error"}
    assert "DXF-DFM-MIN-HOLE" in err_rules
    assert "DXF-DFM-HOLE-EDGE" in err_rules
    assert "DXF-DFM-HOLE-SPACING" in err_rules
    assert any(h["d_over_t"] == pytest.approx(0.5, abs=0.01) for h in rep["holes"])
    assert any(h["edge_margin_mm"] == pytest.approx(2.0, abs=0.02) for h in rep["holes"])
    assert any(h["min_hole_ligament_mm"] == pytest.approx(2.0, abs=0.02) for h in rep["holes"])


def test_thermal_cutting_process_routing_across_materials_and_thicknesses(tmp_path: Path) -> None:
    # Carbon steel progression: thin -> medium -> laser/flame transition -> oxy-fuel flame
    r_thin = classify_thermal_cutting_process(2.0, "Q235B")
    r_med = classify_thermal_cutting_process(10.0, "Q355B")
    r_trans = classify_thermal_cutting_process(20.0, "Q355B")
    r_flame = classify_thermal_cutting_process(32.0, "Q235B")
    assert r_thin["recommended_process"] == "fiber_laser_thin"
    assert r_med["recommended_process"] == "fiber_laser_standard"
    assert r_trans["recommended_process"] == "laser_or_flame_transition"
    assert r_trans["advisory_severity"] == "warning"
    assert r_flame["recommended_process"] == "oxy_fuel_flame"
    assert r_flame["advisory_severity"] == "warning"

    # Thick stainless & aluminum explicitly avoid oxy-fuel flame
    r_ss = classify_thermal_cutting_process(30.0, "304SS")
    assert r_ss["recommended_process"] == "hd_plasma_or_waterjet"
    assert "oxy-fuel flame" in " ".join(r_ss["advisories"]).lower()

    r_al = classify_thermal_cutting_process(25.0, "5052-H32")
    assert r_al["recommended_process"] == "waterjet_or_cnc"

    # Thick flame fixture triggers both oxy-fuel flame routing & undersized bore error
    flame_dxf = tmp_path / "flame30.dxf"
    generate_synthetic_dxf_fixture("thick_flame_plate", flame_dxf)
    rep = audit_dxf_dfm(flame_dxf, thickness_mm=30.0, material="Q235B")
    assert rep["process_routing"]["recommended_process"] == "oxy_fuel_flame"
    assert any(f["rule_id"] == "DXF-DFM-MIN-HOLE" and f["severity"] == "error" for f in rep["findings"])
    assert any(f["rule_id"] == "DXF-DFM-PROCESS-ROUTE" and f["severity"] == "warning" for f in rep["findings"])


def test_lwpolyline_bulge_and_optional_ezdxf_backend_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Closed LWPOLYLINE with rounded corner bulge + zero-length sliver
    dxf_path = tmp_path / "rounded.dxf"
    dxf_path.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLWPOLYLINE\n8\nCUT_OUTER\n90\n4\n70\n1\n"
        "10\n0.0\n20\n0.0\n42\n0.0\n"
        "10\n100.0\n20\n0.0\n42\n0.41421356\n"
        "10\n100.0\n20\n80.0\n42\n0.0\n"
        "10\n0.0\n20\n80.0\n42\n0.0\n"
        "0\nLINE\n8\nCUT_OUTER\n10\n50.0\n20\n40.0\n11\n50.01\n21\n40.0\n"
        "0\nCIRCLE\n8\nCUT_HOLES\n10\n45.0\n20\n40.0\n40\n5.0\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    geom = parse_dxf_geometry(dxf_path, backend="pure")
    assert geom["parser_backend"] == "pure"
    assert len(geom["cut_arcs"]) == 1
    rep = audit_dxf_dfm(dxf_path, thickness_mm=2.0, backend="pure")
    assert rep["passed"] is True
    assert any(f["rule_id"] == "DXF-DFM-ZERO-ENTITY" for f in rep["findings"])

    # Verify ezdxf backend adapter seamlessly parses via mocked ezdxf module
    class _Pt:
        def __init__(self, x: float, y: float) -> None:
            self.x = x
            self.y = y

    class _FakeEnt:
        def __init__(self, kind: str, layer: str = "CUT_OUTER", **dxf_attrs: Any) -> None:
            self._kind = kind
            self.dxf = types.SimpleNamespace(layer=layer, **dxf_attrs)

        def dxftype(self) -> str:
            return self._kind

    fake_entities = [
        _FakeEnt("LINE", start=_Pt(0.0, 0.0), end=_Pt(100.0, 0.0)),
        _FakeEnt("LINE", start=_Pt(100.0, 0.0), end=_Pt(100.0, 60.0)),
        _FakeEnt("LINE", start=_Pt(100.0, 60.0), end=_Pt(0.0, 60.0)),
        _FakeEnt("LINE", start=_Pt(0.0, 60.0), end=_Pt(0.0, 0.0)),
        _FakeEnt("CIRCLE", layer="CUT_HOLES", center=_Pt(50.0, 30.0), radius=4.0),
    ]

    class _FakeDoc:
        def modelspace(self) -> list[_FakeEnt]:
            return fake_entities

    fake_ezdxf = types.ModuleType("ezdxf")
    fake_ezdxf.readfile = lambda _p: _FakeDoc()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ezdxf", fake_ezdxf)

    rep_ez = audit_dxf_dfm(dxf_path, thickness_mm=2.0, backend="ezdxf")
    assert rep_ez["parser_backend"] == "ezdxf"
    assert rep_ez["passed"] is True
    assert rep_ez["summary"]["hole_count"] == 1


def test_kitchen_sink_cli_strict_and_mcp_schema_frozen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Verify all fixture presets exist and generate valid DXFs
    assert len(DXF_DFM_FIXTURE_PRESETS) == 6

    dxf_out = tmp_path / "sink.dxf"
    html_out = tmp_path / "sink.html"
    rc = cli_main(
        [
            "dxf-dfm",
            "--generate-fixture",
            "kitchen_sink",
            "--out-dxf",
            str(dxf_out),
            "--thickness-mm",
            "5.0",
            "--material",
            "Q235B",
            "--out-html",
            str(html_out),
            "--strict",
        ]
    )
    assert rc == 1
    env = json.loads(capsys.readouterr().out)
    assert env["ok"] is False
    data = env["data"]
    assert data["summary"]["micro_gap_count"] == 1
    assert data["summary"]["overlap_count"] == 1
    rule_ids = {f["rule_id"] for f in data["findings"]}
    assert {
        "DXF-DFM-OPEN-GAP",
        "DXF-DFM-OVERLAP-LINE",
        "DXF-DFM-MIN-HOLE",
        "DXF-DFM-HOLE-EDGE",
        "DXF-DFM-HOLE-SPACING",
    }.issubset(rule_ids)
    assert html_out.is_file()
    html_txt = html_out.read_text(encoding="utf-8")
    assert "GAP 0.50mm" in html_txt
    assert "http://" not in html_txt.lower() and "https://" not in html_txt.lower()

    # Clean fixture via CLI exits 0 even under --strict
    clean_dxf = tmp_path / "cli_clean.dxf"
    rc_ok = cli_main(
        [
            "dxf-dfm",
            "--generate-fixture",
            "clean",
            "--out-dxf",
            str(clean_dxf),
            "--thickness-mm",
            "3.0",
            "--strict",
        ]
    )
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Standalone HTML render without geometry context still works
    fallback_html = render_dxf_dfm_html(data)
    assert "<svg" in fallback_html and "DXF-DFM-OPEN-GAP" in fallback_html

    # MCP schema freeze preserved strictly at 38 tools
    assert len(TOOLS) == 38


def test_circular_flange_outer_profile_and_legacy_polyline_entities(tmp_path: Path) -> None:
    # Circular blank D=160 mm with 4 bolt holes at R=60 mm (D=10 mm) -> edge margin = 80 - 60 - 5 = 15 mm
    flange_dxf = tmp_path / "round_flange.dxf"
    flange_dxf.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nCIRCLE\n8\nCUT_OUTER\n10\n0.0\n20\n0.0\n40\n80.0\n"
        "0\nCIRCLE\n8\nCUT_HOLES\n10\n60.0\n20\n0.0\n40\n5.0\n"
        "0\nCIRCLE\n8\nCUT_HOLES\n10\n0.0\n20\n60.0\n40\n5.0\n"
        "0\nCIRCLE\n8\nCUT_HOLES\n10\n-60.0\n20\n0.0\n40\n5.0\n"
        "0\nCIRCLE\n8\nCUT_HOLES\n10\n0.0\n20\n-60.0\n40\n5.0\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    rep = audit_dxf_dfm(flange_dxf, thickness_mm=4.0, material="Q235B")
    assert rep["passed"] is True
    assert rep["summary"]["hole_count"] == 4
    assert all(h["edge_margin_mm"] == pytest.approx(15.0, abs=0.01) for h in rep["holes"])

    # Legacy POLYLINE/VERTEX/SEQEND closed rectangle
    poly_dxf = tmp_path / "legacy_poly.dxf"
    poly_dxf.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nPOLYLINE\n8\n0\n70\n1\n"
        "0\nVERTEX\n10\n0\n20\n0\n"
        "0\nVERTEX\n10\n120\n20\n0\n"
        "0\nVERTEX\n10\n120\n20\n80\n"
        "0\nVERTEX\n10\n0\n20\n80\n"
        "0\nSEQEND\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    rep_poly = audit_dxf_dfm(poly_dxf, thickness_mm=2.0)
    assert rep_poly["passed"] is True
    assert rep_poly["summary"]["closed_loop_count"] == 1
    assert rep_poly["summary"]["bbox_mm"]["width_mm"] == pytest.approx(120.0)

    with pytest.raises(ValueError):
        classify_thermal_cutting_process(0.0, "Q235B")
    with pytest.raises(ValueError):
        generate_synthetic_dxf_fixture("nonexistent", tmp_path / "x.dxf")
