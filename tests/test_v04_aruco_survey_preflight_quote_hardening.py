"""v0.4.0 offline test suite covering ArUco-to-DXF, survey modeling, COM AddToDB/verifier
hardening, STEP hole signatures, preflight kinematics, drawing PDF freshness, hardened laser
quoting, upstream watchlist tracking, GitHub Pages zero-CDN showcase, CLI, and 36 MCP tools.
"""

from __future__ import annotations

import builtins
import csv
import json
import math
from pathlib import Path
from typing import Any

import pytest

from agent_solidworks_flow import __version__
from agent_solidworks_flow.aruco_to_dxf import (
    apply_homography,
    aruco_marker_grid,
    contours_to_dxf,
    extract_contour_to_dxf,
    generate_calibration_board,
    marker_centers_mm,
    solve_homography_dlt,
)
from agent_solidworks_flow.assembly_audit import METRIC_MATE_TABLE, audit_mate_alignment
from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.com_worker import ComWorkerError
from agent_solidworks_flow.drawing_verify import (
    check_delivery_freshness,
    file_sha256,
    save_freshness_manifest,
    verify_drawing_pdf,
)
from agent_solidworks_flow.mcp_server import TOOLS, SolidWorksMcpRuntime, handle_jsonrpc_message
from agent_solidworks_flow.neutral_audit import (
    audit_dxf_file,
    audit_step_file,
    dedup_step_directory,
)
from agent_solidworks_flow.preflight import run_modeling_preflight
from agent_solidworks_flow.protocol import BoundingBox, DimensionSpec, MassProperties, ModelSnapshot
from agent_solidworks_flow.sheet_metal import estimate_laser_quote
from agent_solidworks_flow.survey import (
    CHECK_COLUMNS,
    TABLE_COLUMNS,
    DimensionTable,
    check_dimension_table,
    check_step_against_table,
    compare_measurement_csvs,
    import_survey_measurements,
    init_survey_project,
    read_step_solids,
    summarize_step_solids,
)
from agent_solidworks_flow.sw_backend import LiveSolidWorksBackend, MockSolidWorksBackend
from agent_solidworks_flow.upstream_tracker import check_upstream_watchlist
from agent_solidworks_flow.verifier import NoFakeSuccessVerifier

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_csv(path: Path, header: tuple[str, ...] | list[str], rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def _dim_row(
    code: str,
    value: str,
    status: str = "measured",
    basis: str = "",
    replaced_by: str = "",
) -> list[str]:
    return [code, "Bracket", "Dim", value, status, basis, "R1", replaced_by, ""]


def _sourced_rate_sheet() -> dict[str, Any]:
    return {
        "materials": {
            "Q355B": {"value": 6.4, "basis": "purchase", "ref": "PO-2026-001", "date": "2026-12-20"},
            "Q235B": {"value": 5.6, "basis": "supplier_quote", "ref": "SQ-2026-014", "date": "2026-12-22"},
        },
        "machine_hourly_rate": {"value": 240.0, "basis": "standard_cost", "ref": "COST-LASER-2026"},
        "gas_hourly_rate": {
            "O2": {"value": 18.0, "basis": "standard_cost", "ref": "COST-GAS-O2"},
            "N2": {"value": 42.0, "basis": "standard_cost", "ref": "COST-GAS-N2"},
        },
        "nozzle_wear_per_pierce": {"value": 0.03, "basis": "standard_cost", "ref": "COST-NOZZLE-2026"},
    }


def _write_rect_dxf(path: Path, w: float = 200.0, h: float = 100.0) -> Path:
    dxf = f"""0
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
{w:.4f}
21
0.0
0
LINE
8
CUT_OUTER
10
{w:.4f}
20
0.0
11
{w:.4f}
21
{h:.4f}
0
LINE
8
CUT_OUTER
10
{w:.4f}
20
{h:.4f}
11
0.0
21
{h:.4f}
0
LINE
8
CUT_OUTER
10
0.0
20
{h:.4f}
11
0.0
21
0.0
0
ENDSEC
0
EOF
"""
    path.write_text(dxf, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. ArUco Calibration Board & Pure-Stdlib Homography -> DXF Pipeline
# ---------------------------------------------------------------------------


def test_aruco_board_svg_homography_and_dxf_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert __version__ == "0.4.0"

    # Authentic DICT_4X4_50 grids have 1-cell black border around 4x4 interior
    for mid in (0, 1, 2, 3):
        grid = aruco_marker_grid(mid)
        assert len(grid) == 6 and all(len(r) == 6 for r in grid)
        assert all(cell == 0 for cell in grid[0])
        assert all(cell == 0 for cell in grid[5])

    board_res = generate_calibration_board(tmp_path / "board", paper="a4")
    svg_path = Path(board_res["svg_path"])
    assert svg_path.is_file()
    svg_text = svg_path.read_text(encoding="utf-8")
    assert 'width="210mm"' in svg_text and 'height="297mm"' in svg_text
    assert "aruco-id-0" in svg_text and "aruco-id-3" in svg_text
    assert "100.0 mm" in svg_text

    # Simulate an oblique projective camera transform of the A4 calibration board
    centers = marker_centers_mm("a4")

    def _fake_camera(x_mm: float, y_mm: float) -> tuple[float, float]:
        # Projective warp: scale + shear + mild perspective denominator
        denom = 1.0 + 0.0004 * x_mm + 0.0003 * y_mm
        u = (120.0 + 5.2 * x_mm + 0.35 * y_mm) / denom
        v = (80.0 - 0.25 * x_mm + 5.1 * y_mm) / denom
        return (u, v)

    marker_px = {mid: _fake_camera(cx, cy) for mid, (cx, cy) in centers.items()}

    # Verify pure-stdlib 8x8 DLT recovers exact inverse homography
    h_mat = solve_homography_dlt([marker_px[i] for i in (0, 1, 2, 3)], [centers[i] for i in (0, 1, 2, 3)])
    recovered = apply_homography(h_mat, [marker_px[0]])[0]
    assert math.hypot(recovered[0] - centers[0][0], recovered[1] - centers[0][1]) < 1e-4

    # 80 x 50 mm rectangular part inside working box with a 12 mm circular hole
    part_outer_mm = [(60.0, 90.0), (140.0, 90.0), (140.0, 140.0), (60.0, 140.0)]
    hole_mm = [
        (100.0 + 6.0 * math.cos(2.0 * math.pi * k / 24), 115.0 + 6.0 * math.sin(2.0 * math.pi * k / 24))
        for k in range(24)
    ]
    outer_px = [_fake_camera(x, y) for x, y in part_outer_mm]
    hole_px = [_fake_camera(x, y) for x, y in hole_mm]

    dxf_out = tmp_path / "extracted_part.dxf"
    res = contours_to_dxf(outer_px, [hole_px], dxf_out, marker_px_by_id=marker_px, paper="a4")
    assert dxf_out.is_file()
    assert res["outer_bbox_mm"] == [pytest.approx(80.0, abs=0.1), pytest.approx(50.0, abs=0.1)]
    assert res["reprojection_error_mm"] < 1e-3
    assert len(res["holes"]) == 1
    assert res["holes"][0]["kind"] == "circle"
    assert res["holes"][0]["diameter_mm"] == pytest.approx(12.0, abs=0.1)

    # Confirm our pure-stdlib DXF is cleanly readable by audit_dxf_file()
    dxf_audit = audit_dxf_file(dxf_out)
    assert dxf_audit["width_mm"] == pytest.approx(80.0, abs=0.1)
    assert dxf_audit["height_mm"] == pytest.approx(50.0, abs=0.1)
    assert dxf_audit["circle_hole_diameters_mm"] == [pytest.approx(12.0, abs=0.1)]

    # Mockable contour_provider path for extract_contour_to_dxf
    fake_img = tmp_path / "photo.jpg"
    fake_img.write_bytes(b"fake-jpeg")
    prov_res = extract_contour_to_dxf(
        fake_img,
        tmp_path / "provider.dxf",
        contour_provider=lambda _p, _paper: {
            "outer_contour": outer_px,
            "hole_contours": [hole_px],
            "marker_px_by_id": marker_px,
        },
    )
    assert prov_res["outer_bbox_mm"] == [pytest.approx(80.0, abs=0.1), pytest.approx(50.0, abs=0.1)]

    # Graceful error when optional OpenCV is absent
    real_import = builtins.__import__

    def _block_cv2(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "cv2":
            raise ImportError("cv2 blocked in test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_cv2)
    with pytest.raises(RuntimeError, match="Optional vision dependencies missing"):
        extract_contour_to_dxf(fake_img, tmp_path / "fail.dxf")


# ---------------------------------------------------------------------------
# 2. Reverse-Engineering Survey Module & Independent STEP Verification
# ---------------------------------------------------------------------------


TWO_HOLE_STEP = r"""ISO-10303-21;
HEADER;
ENDSEC;
DATA;
#1 = ( LENGTH_UNIT ( ) NAMED_UNIT ( * ) SI_UNIT ( .MILLI., .METRE. ) ) ;
#2 = PRODUCT ( 'S1-Arm', '', '', ( ) ) ;
#3 = PRODUCT_DEFINITION_FORMATION ( '', '', #2 ) ;
#4 = PRODUCT_DEFINITION ( '', '', #3, #1 ) ;
#5 = PRODUCT_DEFINITION_SHAPE ( '', '', #4 ) ;
#6 = SHAPE_REPRESENTATION ( '', ( #1 ), #1 ) ;
#7 = SHAPE_DEFINITION_REPRESENTATION ( #5, #6 ) ;
#8 = ADVANCED_BREP_SHAPE_REPRESENTATION ( '', ( #10, #110 ), #1 ) ;
#9 = SHAPE_REPRESENTATION_RELATIONSHIP ( '', '', #6, #8 ) ;
#10 = MANIFOLD_SOLID_BREP ( 'a', #11 ) ;
#11 = CLOSED_SHELL ( 'NONE', ( #20, #21, #30, #40 ) ) ;
#20 = VERTEX_POINT ( 'NONE', #22 ) ;
#21 = VERTEX_POINT ( 'NONE', #23 ) ;
#22 = CARTESIAN_POINT ( 'NONE', ( -320.0, 0.0, -50.0 ) ) ;
#23 = CARTESIAN_POINT ( 'NONE', ( 320.0, 14.0, 50.0 ) ) ;
#24 = CARTESIAN_POINT ( 'NONE', ( -300.0, 0.0, 0.0 ) ) ;
#25 = CARTESIAN_POINT ( 'NONE', ( 300.0, 0.0, 0.0 ) ) ;
#26 = AXIS2_PLACEMENT_3D ( 'NONE', #24, #22, #23 ) ;
#27 = AXIS2_PLACEMENT_3D ( 'NONE', #25, #22, #23 ) ;
#30 = CYLINDRICAL_SURFACE ( 'NONE', #26, 17.0 ) ;
#40 = CYLINDRICAL_SURFACE ( 'NONE', #27, 17.0 ) ;
#110 = MANIFOLD_SOLID_BREP ( 'b', #11 ) ;
ENDSEC;
END-ISO-10303-21;
"""


def test_survey_workspace_form_import_ocr_diff_and_step_verify(tmp_path: Path) -> None:
    proj = tmp_path / "rev_eng_job"
    r1 = init_survey_project(proj)
    assert "dimensions.csv" in r1["created"]
    assert init_survey_project(proj)["created"] == []  # idempotent

    # Dimension table validation & tolerance bounds check
    bad_table = _write_csv(
        tmp_path / "bad_dims.csv",
        [*TABLE_COLUMNS, "min_mm", "max_mm"],
        [
            [*_dim_row("D01", "100", "estimated", basis=""), "90", "110"],  # missing basis
            [*_dim_row("D02", "150", "measured"), "90", "110"],  # exceeds max_mm
            [*_dim_row("D03", "", "obsolete", replaced_by="MISSING"), "", ""],  # missing replacement
        ],
    )
    bad_chk = check_dimension_table(bad_table)
    assert bad_chk["passed"] is False
    assert len(bad_chk["problems"]) >= 3

    # Form import with 3-pass averaging, spread alert, sub-rows, range obsolete & review diff
    table_csv = _write_csv(
        tmp_path / "dimensions.csv",
        TABLE_COLUMNS,
        [
            _dim_row("E01", "100", "estimated", basis="initial sketch"),
            _dim_row("E10", "50", "estimated", basis="old estimate"),
            _dim_row("E11a", "", "pending"),
            _dim_row("E11b", "", "pending"),
            _dim_row("S01", "600", "measured"),
            _dim_row("S02", "2", "measured"),
            _dim_row("S03", "640", "measured"),
            _dim_row("S04", "500000", "calculated", basis="volume est"),
        ],
    )
    form_csv = _write_csv(
        tmp_path / "form.csv",
        ["id", "m1_mm", "m2_mm", "m3_mm", "replaces_id", "round", "notes"],
        [
            ["E11", "12.0/24.0", "12.2/24.0", "12.1/24.9", "E10", "R2", "caliper"],
            ["E01", "102.5", "102.5", "", "review:E01", "R2", "re-check"],
        ],
    )
    dry_res = import_survey_measurements(form_csv, table_csv, apply=False, repeat_spread_tol_mm=0.5)
    assert dry_res["applied"] is False
    assert dry_res["summary"]["updated_rows"] == 3
    assert dry_res["summary"]["obsoleted_rows"] == 1
    assert dry_res["summary"]["spread_alerts"] == 1  # E11b spread = 0.9 > 0.5
    assert dry_res["summary"]["review_alerts_over_threshold"] == 1  # |102.5 - 100| = 2.5 > 1.0

    applied = import_survey_measurements(form_csv, table_csv, apply=True)
    assert applied["applied"] is True
    assert applied["backup_path"] is not None and Path(applied["backup_path"]).is_file()
    assert applied["post_check"]["passed"] is True

    dtbl = DimensionTable(table_csv)
    assert dtbl["E11a"] == pytest.approx(12.1, abs=1e-3)
    with pytest.raises(ValueError, match="obsolete"):
        _ = dtbl["E10"]

    # Dual-pass CSV diff
    csv_a = _write_csv(tmp_path / "ocr_a.csv", ["id", "m1_mm", "notes"], [["E01", "102.5", "ok"]])
    csv_b = _write_csv(tmp_path / "ocr_b.csv", ["id", "m1_mm", "notes"], [["E01", "103.5", "ok"]])
    cmp_res = compare_measurement_csvs(csv_a, csv_b)
    assert cmp_res["passed"] is False and cmp_res["diff_count"] == 1

    # Independent STEP solid verification (hole_distance, count, size1, honest regex volume gate)
    step = tmp_path / "arm.step"
    step.write_text(TWO_HOLE_STEP, encoding="latin-1")
    solids = read_step_solids(step, backend="regex")
    assert len(solids) == 2 and solids[0]["hole_distances_mm"] == [600.0]

    chk_ok = _write_csv(
        tmp_path / "chk.csv",
        CHECK_COLUMNS,
        [["S1-Arm", "hole_distance", "S01"], ["S1-Arm", "count", "S02"], ["S1-Arm", "size1", "S03"]],
    )
    assert check_step_against_table(step, table_csv, chk_ok, backend="regex")["passed"] is True
    chk_vol = _write_csv(tmp_path / "chk_vol.csv", CHECK_COLUMNS, [["S1-Arm", "volume", "S04"]])
    vol_res = check_step_against_table(step, table_csv, chk_vol, backend="regex")
    assert vol_res["passed"] is False and "cadquery-ocp" in vol_res["failed"][0]["reason"]
    summary = summarize_step_solids(step, backend="regex")
    assert summary["parts"]["S1-Arm"]["solid_count"] == 2


# ---------------------------------------------------------------------------
# 3. SolidWorks COM AddToDB / Post-Build Hardening, Verifier & STEP Hole Sig
# ---------------------------------------------------------------------------


class _FakeFeature:
    def __init__(self, name: str, ftype: str, nxt: _FakeFeature | None = None) -> None:
        self.Name = name
        self.GetTypeName2 = ftype
        self.GetNextFeature = nxt
        self.GetFirstDisplayDimension = None

    def Select2(self, _append: bool, _mark: int) -> bool:
        return True

    def GetErrorCode2(self, _warn_flag: Any) -> int:
        return 0


class _FakeSketchManager:
    def __init__(self, *, raise_on_rect: bool = False) -> None:
        self.AddToDB = False
        self.DisplayWhenAdded = True
        self.observed: tuple[bool, bool] | None = None
        self._raise = raise_on_rect

    def InsertSketch(self, _flag: bool) -> None:
        pass

    def CreateCenterRectangle(self, *_args: Any) -> tuple[object, ...]:
        self.observed = (self.AddToDB, self.DisplayWhenAdded)
        if self._raise:
            raise RuntimeError("sketch failure")
        return (object(), object(), object(), object())


class _FakePartDoc:
    def __init__(
        self,
        *,
        doc_type: int = 1,
        box_mm: tuple[float, float, float] | None = (100.0, 60.0, 20.0),
        volume_mm3: float | None = None,
        raise_on_rect: bool = False,
        dim_type: int = 0,
    ) -> None:
        self.GetType = doc_type
        self.GetTitle = "Part1"
        self.GetPathName = "Part1.SLDPRT"
        self.SketchManager = _FakeSketchManager(raise_on_rect=raise_on_rect)
        self._box_mm = box_mm
        self._vol_mm3 = (box_mm[0] * box_mm[1] * box_mm[2]) if (volume_mm3 is None and box_mm) else (volume_mm3 or 0.0)
        self._has_body = False
        self._dim_type = dim_type
        self.FirstFeature = _FakeFeature("Front Plane", "RefPlane")
        self.FeatureManager = self
        self.Extension = self
        self.ConfigurationManager = self
        self.ActiveConfiguration = self
        self.Name = "Default"

    def GetBodies2(self, _btype: int, _vis: bool) -> tuple[object, ...]:
        return (object(),) if self._has_body else ()

    def FeatureExtrusion2(self, *_args: Any) -> _FakeFeature:
        self._has_body = True
        return _FakeFeature("Extrude1", "Extrusion")

    def ForceRebuild3(self, _top_only: bool) -> bool:
        return True

    def GetPartBox(self, _use_solid: bool) -> tuple[float, ...] | None:
        if self._box_mm is None:
            return None
        dx, dy, dz = self._box_mm
        return (-dx / 2000.0, -dy / 2000.0, 0.0, dx / 2000.0, dy / 2000.0, dz / 1000.0)

    def CustomPropertyManager(self, _scope: str) -> Any:
        return type("_Cpm", (), {"GetNames": lambda _s: ()})()

    @property
    def CreateMassProperty2(self) -> Any:
        vol_m3 = self._vol_mm3 * 1e-9
        return type(
            "_Mp",
            (),
            {
                "UseSystemUnits": True,
                "Volume": vol_m3,
                "SurfaceArea": 0.01,
                "Mass": vol_m3 * 7850.0,
                "Density": 7850.0,
                "CenterOfMass": (0.0, 0.0, 0.01),
                "PrincipalMomentsOfInertia": (0.001, 0.002, 0.003),
                "Recalculate": lambda _s: None,
            },
        )()

    def Parameter(self, _name: str) -> Any:
        return type("_Dim", (), {"GetType": self._dim_type, "SystemValue": 0.05})()


def test_live_backend_addtodb_snap_guard_post_build_verify_and_verifier_guards() -> None:
    backend = LiveSolidWorksBackend(timeout_s=5.0)
    try:
        # 1. Valid box: AddToDB=True & DisplayWhenAdded=False during sketch, restored afterward
        doc_ok = _FakePartDoc(box_mm=(100.0, 60.0, 20.0))
        backend._sw_app = type("_App", (), {"ActiveDoc": doc_ok})()
        snap = backend.extrude_box(name="Base", length_mm=100.0, width_mm=60.0, thickness_mm=20.0)
        assert doc_ok.SketchManager.observed == (True, False)
        assert doc_ok.SketchManager.AddToDB is False
        assert doc_ok.SketchManager.DisplayWhenAdded is True
        assert snap.mass_props.inertia_kg_mm2 is not None

        # 2. Exception during sketch still restores AddToDB & DisplayWhenAdded
        doc_err = _FakePartDoc(raise_on_rect=True)
        backend._sw_app = type("_App", (), {"ActiveDoc": doc_err})()
        with pytest.raises(RuntimeError, match="sketch failure"):
            backend.extrude_box(name="Fail", length_mm=100.0, width_mm=60.0, thickness_mm=20.0)
        assert doc_err.SketchManager.AddToDB is False
        assert doc_err.SketchManager.DisplayWhenAdded is True

        # 3. Post-build dimension mismatch fails loud (e.g. snapped to wrong geometry)
        doc_snap_drift = _FakePartDoc(box_mm=(95.0, 60.0, 20.0))
        backend._sw_app = type("_App", (), {"ActiveDoc": doc_snap_drift})()
        with pytest.raises(ComWorkerError) as exc_dim:
            backend.extrude_box(name="Snapped", length_mm=100.0, width_mm=60.0, thickness_mm=20.0)
        assert exc_dim.value.code == "EXTRUDE_BOX_DIM_MISMATCH"

        # 4. Post-build volume mismatch fails loud
        doc_vol_bad = _FakePartDoc(box_mm=(100.0, 60.0, 20.0), volume_mm3=90000.0)
        backend._sw_app = type("_App", (), {"ActiveDoc": doc_vol_bad})()
        with pytest.raises(ComWorkerError) as exc_vol:
            backend.extrude_box(name="VolBad", length_mm=100.0, width_mm=60.0, thickness_mm=20.0)
        assert exc_vol.value.code == "EXTRUDE_BOX_VOLUME_MISMATCH"

        # 5. Angular dimension rejected by set_dimension
        doc_ang = _FakePartDoc(dim_type=1)
        backend._sw_app = type("_App", (), {"ActiveDoc": doc_ang})()
        with pytest.raises(ComWorkerError) as exc_ang:
            backend.set_dimension("D1@Sketch1", 45.0)
        assert exc_ang.value.code == "DIM_NOT_LINEAR"
    finally:
        backend._worker.close()

    # Verifier: inertia-only shift passes; read_errors blocks verification
    verifier = NoFakeSuccessVerifier(MockSolidWorksBackend())
    base_snap = ModelSnapshot(
        doc_name="P1",
        doc_type="PART",
        file_path="P1.SLDPRT",
        material="Q235B",
        feature_count=1,
        features=[],
        dimensions={"D1@Sketch1": DimensionSpec("D1@Sketch1", 40.0)},
        custom_properties={},
        mass_props=MassProperties(
            volume_mm3=10000.0,
            surface_area_mm2=2000.0,
            mass_kg=0.0785,
            bbox=BoundingBox(0, 0, 0, 100, 50, 2),
            inertia_kg_mm2=(100.0, 200.0, 300.0),
        ),
    )
    shifted_inertia = ModelSnapshot(
        doc_name="P1",
        doc_type="PART",
        file_path="P1.SLDPRT",
        material="Q235B",
        feature_count=1,
        features=[],
        dimensions={"D1@Sketch1": DimensionSpec("D1@Sketch1", 50.0)},
        custom_properties={},
        mass_props=MassProperties(
            volume_mm3=10000.0,
            surface_area_mm2=2000.0,
            mass_kg=0.0785,
            bbox=BoundingBox(0, 0, 0, 100, 50, 2),
            inertia_kg_mm2=(112.0, 200.0, 312.0),
        ),
    )
    assert verifier.compare(base_snap, shifted_inertia).verified is True

    unreadable = ModelSnapshot(
        doc_name="P1",
        doc_type="PART",
        file_path="P1.SLDPRT",
        material="Q235B",
        feature_count=1,
        features=[],
        dimensions={},
        custom_properties={},
        mass_props=base_snap.mass_props,
        read_errors=["mass: unreadable"],
    )
    diff_err = verifier.compare(base_snap, unreadable)
    assert diff_err.verified is False and "unreadable" in diff_err.reason


def test_step_hole_pattern_signature_distinguishes_shifted_holes_and_heavy_metric_mates(tmp_path: Path) -> None:
    tpl = """ISO-10303-21;
HEADER;
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1=PRODUCT('{name}','{name}','',(#2));
#2=MANIFOLD_SOLID_BREP('Body1',#3);
#10=CARTESIAN_POINT('P0',(0.0,0.0,0.0));
#11=CARTESIAN_POINT('P1',(200.0,100.0,12.0));
#20=CARTESIAN_POINT('H1',(20.0,20.0,0.0));
#21=CARTESIAN_POINT('H2',({h2x},20.0,0.0));
#30=AXIS2_PLACEMENT_3D('A1',#20,#10,#11);
#31=AXIS2_PLACEMENT_3D('A2',#21,#10,#11);
#40=CIRCLE('C1',#30,6.5);
#41=CIRCLE('C2',#31,6.5);
ENDSEC;
END-ISO-10303-21;
"""
    pa = tmp_path / "PLATE_A.step"
    pb = tmp_path / "PLATE_B.step"
    pa.write_text(tpl.format(name="PLATE_A", h2x=140.0), encoding="utf-8")
    pb.write_text(tpl.format(name="PLATE_B", h2x=180.0), encoding="utf-8")
    ra = audit_step_file(pa)
    rb = audit_step_file(pb)
    assert ra["hole_count"] == 2 and rb["hole_count"] == 2
    assert ra["hole_pattern_signature"] != rb["hole_pattern_signature"]
    assert ra["geometry_fingerprint"] != rb["geometry_fingerprint"]
    assert dedup_step_directory(tmp_path)["duplicate_cluster_count"] == 0

    # Heavy metric M18-M30 fastener support
    for sz in ("M18", "M20", "M22", "M24", "M27", "M30"):
        assert sz in METRIC_MATE_TABLE
    mate_m24 = audit_mate_alignment(
        [{"x_mm": 0, "y_mm": 0, "diameter_mm": 26.0, "fastener": "M24"}],
        [{"x_mm": 0.05, "y_mm": 0.0, "diameter_mm": 21.0, "fastener": "M24", "hole_type": "tapped"}],
    )
    assert mate_m24["passed"] is True


# ---------------------------------------------------------------------------
# 4. Preflight, Drawing Verification & Delivery Freshness
# ---------------------------------------------------------------------------


def test_preflight_and_drawing_pdf_freshness_gates(tmp_path: Path) -> None:
    table = _write_csv(
        tmp_path / "dimensions.csv",
        TABLE_COLUMNS,
        [
            _dim_row("T05b", "11", "measured"),
            _dim_row("X03", "13", "estimated", basis="round1"),
            _dim_row("S01", "300", "measured"),
            _dim_row("G67", "20", "calculated", basis="kinematic offset"),
            _dim_row("G92", "21", "measured"),
        ],
    )
    bad = run_modeling_preflight(
        {
            "table_csv": str(table),
            "clearances": [{"name": "slot_vs_head", "opening_mm": "@T05b", "mating_mm": "@X03", "min_clearance_mm": 0.5}],
            "features": [
                {"kind": "fillet", "name": "big_fillet", "radius_mm": 12.0, "min_edge_mm": 20.0},
                {"kind": "shell", "name": "thick_shell", "wall_mm": 15.0, "min_dim_mm": 25.0},
                {"kind": "fastener_hole", "name": "m24_bad", "fastener": "M24", "hole_diameter_mm": 18.0},
            ],
            "scissor_kinematics": {
                "half_arm_mm": "@S01",
                "pivot_r_x_mm": 641.0,
                "pivot_r_y_mm": 24.0,
                "slide_y_mm": 23.0,
                "cyl_pin_along_mm": 95.0,
                "cyl_pin_perp_mm": 40.0,
                "table_lug_h_mm": "@G67",
                "upper_roller_r_mm": "@G92",
                "cyl_head_radius_mm": 25.0,
                "angles_deg": [10.0, 12.5, 28.2],
            },
        }
    )
    assert bad["passed"] is False
    codes = {i["code"] for i in bad["issues"]}
    assert {
        "PREFLIGHT_SLOT_TOO_NARROW",
        "PREFLIGHT_FILLET_TOO_LARGE",
        "PREFLIGHT_SHELL_TOO_THICK",
        "PREFLIGHT_FASTENER_MISMATCH",
        "PREFLIGHT_KINEMATIC_COLLISION",
    }.issubset(codes)

    good = run_modeling_preflight(
        {
            "table_csv": str(table),
            "clearances": [{"name": "slot_ok", "opening_mm": 11.0, "mating_mm": 10.0, "min_clearance_mm": 0.5}],
            "features": [
                {"kind": "fillet", "name": "ok_fillet", "radius_mm": 5.0, "min_edge_mm": 20.0},
                {"kind": "fastener_hole", "name": "m24_ok", "fastener": "M24", "hole_diameter_mm": 26.0},
            ],
            "scissor_kinematics": {
                "half_arm_mm": "@S01",
                "pivot_r_x_mm": 641.0,
                "pivot_r_y_mm": 24.0,
                "slide_y_mm": 23.0,
                "cyl_pin_along_mm": 95.0,
                "cyl_pin_perp_mm": 40.0,
                "table_lug_h_mm": "@G67",
                "upper_roller_r_mm": "@G92",
                "cyl_head_radius_mm": 25.0,
                "angles_deg": [12.5, 28.2, 38.6],
            },
        }
    )
    assert good["passed"] is True
    assert len(good["kinematic_poses"]) == 3

    # Delivery freshness gate & manifest
    out_pdf = tmp_path / "PART-101.pdf"
    out_pdf.write_bytes(b"%PDF-1.4 round1")
    manifest_path = tmp_path / "manifest.json"
    hashes = save_freshness_manifest([out_pdf], manifest_path)
    assert check_delivery_freshness([out_pdf], baseline_hashes=hashes)["passed"] is False
    out_pdf.write_bytes(b"%PDF-1.4 round2-regenerated")
    assert check_delivery_freshness([out_pdf], baseline_hashes=hashes)["passed"] is True

    # Drawing PDF readback with mock extractor
    ok_pdf = verify_drawing_pdf(
        out_pdf,
        required_tokens=["PART-101"],
        forbidden_tokens=["APPROVED"],
        table_csv=table,
        required_dim_ids=["S01", "T05b"],
        previous_sha256="0" * 64,
        page_extractor=lambda _p: [{"page": 1, "text": "PART-101  300.00  11.0  DRAFT"}],
    )
    assert ok_pdf["passed"] is True

    bad_pdf = verify_drawing_pdf(
        out_pdf,
        required_tokens=["PART-101"],
        forbidden_tokens=["APPROVED"],
        table_csv=table,
        required_dim_ids=["S01"],
        previous_sha256=file_sha256(out_pdf),
        page_extractor=lambda _p: [{"page": 1, "text": "APPROVED \ufffd"}],
    )
    assert bad_pdf["passed"] is False
    bad_codes = {i["code"] for i in bad_pdf["issues"]}
    assert {
        "DELIVERY_STALE_UNCHANGED",
        "DRAWING_GARBLED_TEXT",
        "DRAWING_FORBIDDEN_TOKEN",
        "DRAWING_MISSING_TOKEN",
        "DRAWING_MISSING_DIMENSION",
    }.issubset(bad_codes)


# ---------------------------------------------------------------------------
# 5. Hardened Laser Quote Fallback Rules & Upstream Watchlist
# ---------------------------------------------------------------------------


def test_hardened_laser_quote_fallback_rules(tmp_path: Path) -> None:
    dxf_path = _write_rect_dxf(tmp_path / "plate_200x100.dxf", w=200.0, h=100.0)
    rates = _sourced_rate_sheet()

    # 1. Sourced rate sheet + measured DXF bbox + matching model mass => CONFIRMED
    # Net area 200x100=20,000 mm^2, t=5mm, Q355B 7850 kg/m^3 => net_mass = 0.785 kg
    confirmed = estimate_laser_quote(
        dxf_path=dxf_path,
        material="Q355B",
        thickness_mm=5.0,
        rate_sheet=rates,
        part_props={"name": "P-01", "mass_kg": 0.75, "thickness_mm": 5.0, "material": "Q355B"},
        quantities=[1, 10, 50],
        setup_cost=50.0,
    )
    assert confirmed["quotable"] is True
    assert confirmed["price_status"] == "confirmed"
    assert confirmed["bbox_source"] == "measured"
    assert len(confirmed["quantity_breaks"]) == 3

    # 2. Missing outer frame (no width/height -> square estimate) => downgraded to PLACEHOLDER
    no_frame = estimate_laser_quote(
        dxf_metrics={"name": "no_bbox.dxf", "total_cut_length_mm": 600.0, "estimated_pierces": 1},
        material="Q355B",
        thickness_mm=5.0,
        rate_sheet=rates,
    )
    assert no_frame["price_status"] == "placeholder"
    assert no_frame["bbox_source"] == "cut_length_square_estimate"
    assert any("missing outer frame" in d for d in no_frame["price_doubts"])

    # 3. Abnormal weight ratio 3.1x (2.5x..5.0x) => multi-part warning & PLACEHOLDER
    multi_part = estimate_laser_quote(
        dxf_path=dxf_path,
        material="Q355B",
        thickness_mm=5.0,
        rate_sheet=rates,
        part_props={"name": "P-01", "mass_kg": 0.25, "thickness_mm": 5.0, "material": "Q355B"},
    )
    assert multi_part["price_status"] == "placeholder"
    assert multi_part["part_props_status"] == "suspected_multi_part"

    # 4. Abnormal weight ratio > 5.0x => nested full-sheet rejection & PLACEHOLDER
    nested = estimate_laser_quote(
        dxf_path=dxf_path,
        material="Q355B",
        thickness_mm=5.0,
        rate_sheet=rates,
        part_props={"name": "P-01", "mass_kg": 0.10, "thickness_mm": 5.0, "material": "Q355B"},
    )
    assert nested["price_status"] == "placeholder"
    assert nested["part_props_status"] == "suspected_nested_sheet"

    # 5. Failed part property read => downgraded to PLACEHOLDER
    failed_props = estimate_laser_quote(
        dxf_path=dxf_path,
        material="Q355B",
        thickness_mm=5.0,
        rate_sheet=rates,
        part_props={"failed_count": 2, "parts": []},
    )
    assert failed_props["price_status"] == "placeholder"
    assert any("failed read" in d for d in failed_props["price_doubts"])

    # 6. Explicit missing material/thickness => not_quotable, no fabricated cost
    unquotable = estimate_laser_quote(dxf_path=dxf_path, material=None, thickness_mm=None)
    assert unquotable["quotable"] is False
    assert unquotable["price_status"] == "not_quotable"
    assert unquotable["cost_breakdown"] is None


def test_upstream_watchlist_offline_and_mock_online(tmp_path: Path) -> None:
    # Repo's real data/upstream_watchlist.json passes offline check with zero missing targets
    offline = check_upstream_watchlist(repo_root=REPO_ROOT, offline=True)
    assert offline["passed"] is True
    assert offline["total_repos"] >= 8
    assert offline["problems"] == []

    # Mock online fetcher detects both up_to_date and update_available
    online = check_upstream_watchlist(
        repo_root=REPO_ROOT,
        offline=False,
        fetcher=lambda url: {
            "sha": "097a56c35784ffff" if "solidworks-automation-skill" in url else "deadbeef12345678",
            "commit": {"committer": {"date": "2027-01-01T00:00:00Z"}, "message": "upstream commit"},
        },
    )
    assert online["passed"] is True
    assert online["updates_available"] == online["total_repos"] - 1

    # Disallowed license rejected
    bad_wl = tmp_path / "bad_watchlist.json"
    bad_wl.write_text(
        json.dumps(
            {
                "repos": [
                    {
                        "id": "gpl-repo",
                        "repo": "example/gpl-cad",
                        "license": "GPL-3.0",
                        "baseline_sha": "abcdef1234",
                        "local_targets": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    bad_res = check_upstream_watchlist(bad_wl, repo_root=REPO_ROOT, offline=True)
    assert bad_res["passed"] is False
    assert any("allowlist" in p for p in bad_res["problems"])


# ---------------------------------------------------------------------------
# 6. CLI, 36-Tool MCP Server & Zero-CDN GitHub Pages Showcase Gate
# ---------------------------------------------------------------------------


def test_v04_cli_subcommands_mcp_36_tools_and_pages_showcase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CLI: aruco-dxf board & from-json
    assert cli_main(["aruco-dxf", "board", "--paper", "a4", "--out-dir", str(tmp_path / "aruco")]) == 0
    board_env = json.loads(capsys.readouterr().out)
    assert board_env["ok"] is True and Path(board_env["data"]["svg_path"]).is_file()

    c_json = tmp_path / "contours.json"
    c_json.write_text(
        json.dumps({"outer_contour": [[0, 0], [100, 0], [100, 60], [0, 60]], "hole_contours": []}),
        encoding="utf-8",
    )
    assert cli_main(["aruco-dxf", "from-json", str(c_json), "--out-dxf", str(tmp_path / "cli_part.dxf")]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["outer_bbox_mm"] == [100.0, 60.0]

    # CLI: survey init & check-table
    sroot = tmp_path / "survey_cli"
    assert cli_main(["survey", "init", str(sroot)]) == 0
    capsys.readouterr()
    assert cli_main(["survey", "check-table", str(sroot / "dimensions.csv")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # CLI: preflight
    spec_path = tmp_path / "pf.json"
    spec_path.write_text(
        json.dumps({"clearances": [{"name": "c1", "opening_mm": 12.0, "mating_mm": 10.0, "min_clearance_mm": 1.0}]}),
        encoding="utf-8",
    )
    assert cli_main(["preflight", str(spec_path)]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["passed"] is True

    # CLI: freshness-check
    f1 = tmp_path / "deliverable.step"
    f1.write_text("ISO-10303-21;v1", encoding="utf-8")
    man = tmp_path / "fresh.json"
    assert cli_main(["freshness-check", str(f1), "--save-manifest", str(man)]) == 0
    capsys.readouterr()
    assert cli_main(["freshness-check", str(f1), "--baseline-json", str(man)]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # CLI: upstream-check (offline)
    assert cli_main(["upstream-check"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["passed"] is True

    # MCP: verify 36 tools registered and dispatch new tools cleanly
    rt = SolidWorksMcpRuntime(mode="mock")
    list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, rt)
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    assert len(tools) == len(TOOLS) == 36
    names = {t["name"] for t in tools}
    assert {
        "sw_aruco_to_dxf",
        "sw_survey_validate",
        "sw_modeling_preflight",
        "sw_verify_drawing_pdf",
        "sw_check_delivery_freshness",
        "sw_check_upstream_watchlist",
    }.issubset(names)

    for idx, (tname, targs) in enumerate(
        [
            ("sw_aruco_to_dxf", {"action": "board", "paper": "a4", "out_dir": str(tmp_path / "mcp_board")}),
            ("sw_survey_validate", {"action": "check_table", "table_csv": str(sroot / "dimensions.csv")}),
            ("sw_modeling_preflight", {"spec": {"features": [{"kind": "fillet", "radius_mm": 3, "min_edge_mm": 20}]}}),
            ("sw_check_delivery_freshness", {"paths": [str(f1)]}),
            ("sw_check_upstream_watchlist", {"offline": True}),
        ],
        start=10,
    ):
        resp = handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {"name": tname, "arguments": targs}},
            rt,
        )
        assert resp is not None and resp["result"]["isError"] is False

    # GitHub Pages showcase: zero CDN, no purple gradients, inline SVG, v0.4.0, .nojekyll present
    pages_html = REPO_ROOT / "docs" / "index.html"
    assert pages_html.is_file()
    assert (REPO_ROOT / "docs" / ".nojekyll").is_file()
    html_txt = pages_html.read_text(encoding="utf-8")
    lowered = html_txt.lower()
    assert "cdn." not in lowered and "googleapis" not in lowered and "unpkg" not in lowered
    assert "<link" not in lowered
    assert "purple" not in lowered and "7c3aed" not in lowered and "8b5cf6" not in lowered
    assert "<svg" in html_txt and "v0.4.0" in html_txt and "36" in html_txt
