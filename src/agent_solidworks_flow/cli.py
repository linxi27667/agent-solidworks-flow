"""Command-line interface (`agent-sw`) for agent-solidworks-flow."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .aruco_to_dxf import contours_to_dxf, extract_contour_to_dxf, generate_calibration_board
from .assembly_audit import audit_mate_alignment
from .blocks import instantiate_block, list_blocks
from .dfm_audit import VALID_DFM_PROCESSES, audit_model_dfm
from .drawing_verify import check_delivery_freshness, save_freshness_manifest, verify_drawing_pdf
from .dxf_dfm_audit import (
    DXF_DFM_FIXTURE_PRESETS,
    audit_dxf_dfm,
    generate_synthetic_dxf_fixture,
)
from .eda_assembly import VALID_ENCLOSURE_STYLES, compile_eda_assembly
from .eda_bridge import compile_eda_enclosure
from .env_detect import detect_host_env
from .intent_compiler import compile_cad_from_prompt
from .knowledge import search_api_knowledge
from .mcp_server import serve_stdio
from .neutral_audit import (
    audit_assembly_clearance,
    audit_bom_consistency,
    audit_dxf_file,
    audit_step_file,
    dedup_step_directory,
)
from .ole_indexer import index_cad_directory, inspect_sw_file_closed
from .policy import AgentPolicyEngine, TrustTier
from .preflight import run_modeling_preflight
from .protocol import (
    BoundingBox,
    DimensionSpec,
    FeatureInfo,
    MassProperties,
    ModelSnapshot,
    RebuildIssue,
    make_envelope,
    make_error,
)
from .runner import run_batch_steps
from .sheet_metal import calculate_sheet_metal_bend, estimate_laser_quote
from .showcase import generate_mechanical_showcase
from .survey import (
    check_dimension_table,
    check_step_against_table,
    compare_measurement_csvs,
    import_survey_measurements,
    init_survey_project,
    summarize_step_solids,
)
from .sw_backend import MockSolidWorksBackend, create_backend
from .tolerance_stack import VALID_PASS_CRITERIA, analyze_tolerance_stack
from .upstream_tracker import check_upstream_watchlist


def _emit(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        print(text)
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2))


def _snapshot_from_dict(raw: dict[str, Any]) -> ModelSnapshot:
    snap_dict = raw.get("snapshot", raw)
    mp_raw = snap_dict.get("mass_props") or {}
    bbox_raw = mp_raw.get("bbox")
    bbox: BoundingBox | None = None
    if isinstance(bbox_raw, dict) and "min" in bbox_raw and "max" in bbox_raw:
        bmin, bmax = bbox_raw["min"], bbox_raw["max"]
        bbox = BoundingBox(
            float(bmin[0]),
            float(bmin[1]),
            float(bmin[2]),
            float(bmax[0]),
            float(bmax[1]),
            float(bmax[2]),
        )
    com_raw = mp_raw.get("center_of_mass_mm") or [0.0, 0.0, 0.0]
    mass_props = MassProperties(
        volume_mm3=float(mp_raw.get("volume_mm3", 0.0)),
        surface_area_mm2=float(mp_raw.get("surface_area_mm2", 0.0)),
        mass_kg=float(mp_raw.get("mass_kg", 0.0)),
        density_kg_m3=float(mp_raw.get("density_kg_m3", 7850.0)),
        center_of_mass_mm=(float(com_raw[0]), float(com_raw[1]), float(com_raw[2])),
        bbox=bbox,
    )
    features = [
        FeatureInfo(
            name=str(f.get("name", "")),
            feature_type=str(f.get("feature_type", "")),
            suppressed=bool(f.get("suppressed", False)),
            error_code=int(f.get("error_code", 0)),
            error_message=str(f.get("error_message", "")),
            params=dict(f.get("params") or {}),
        )
        for f in snap_dict.get("features", [])
    ]
    dims = {
        k: DimensionSpec(
            name=str(v.get("name", k)),
            value_mm=float(v["value_mm"]),
            role=str(v.get("role", "")),
            feature=str(v.get("feature", "")),
            tolerance_plus_mm=v.get("tolerance_plus_mm"),
            tolerance_minus_mm=v.get("tolerance_minus_mm"),
        )
        for k, v in (snap_dict.get("dimensions") or {}).items()
    }
    issues = [
        RebuildIssue(
            feature_name=str(i.get("feature_name", "")),
            severity=str(i.get("severity", "error")),
            code=int(i.get("code", 0)),
            message=str(i.get("message", "")),
        )
        for i in snap_dict.get("rebuild_issues", [])
    ]
    return ModelSnapshot(
        doc_name=str(snap_dict.get("doc_name", "Part1")),
        doc_type=str(snap_dict.get("doc_type", "PART")),
        file_path=str(snap_dict.get("file_path", "")),
        material=str(snap_dict.get("material", "Q235B")),
        feature_count=int(snap_dict.get("feature_count", len(features))),
        features=features,
        dimensions=dims,
        custom_properties={str(k): str(v) for k, v in (snap_dict.get("custom_properties") or {}).items()},
        mass_props=mass_props,
        rebuild_issues=issues,
    )


def _load_bom_rows(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        raw = json.loads(sys.stdin.read())
    elif path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            return [dict(row) for row in csv.DictReader(fh)]
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(raw, dict):
        rows = raw.get("bom_rows", raw.get("rows"))
        if not isinstance(rows, list):
            raise ValueError("BOM JSON object must contain a 'bom_rows' or 'rows' list.")
        return rows
    if isinstance(raw, list):
        return raw
    raise ValueError("BOM input must be a JSON array, a JSON object with 'rows', or a CSV file.")


def _resolve_step_paths(raw_paths: list[str]) -> list[Path]:
    resolved: list[Path] = []
    for raw in raw_paths:
        p = Path(raw)
        if p.is_dir():
            resolved.extend(sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in (".step", ".stp")))
        else:
            resolved.append(p)
    return resolved


def _unwrap_cli_envelope(payload: Any) -> Any:
    if isinstance(payload, dict) and "command" in payload and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


def _extract_holes_list(raw: Any, label: str) -> list[Any]:
    raw = _unwrap_cli_envelope(raw)
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        if isinstance(raw.get("holes"), list):
            return raw["holes"]
        if isinstance(raw.get("mounting_holes_mm"), list):
            return raw["mounting_holes_mm"]
        if isinstance(raw.get("enclosure"), dict) and isinstance(raw["enclosure"].get("holes"), list):
            return raw["enclosure"]["holes"]
        if isinstance(raw.get("board"), dict) and isinstance(raw["board"].get("mounting_holes_mm"), list):
            return raw["board"]["mounting_holes_mm"]
    raise ValueError(f"Could not extract hole list from {label}.")


def _load_json_arg(raw_path: str | None) -> dict[str, Any] | None:
    if not raw_path:
        return None
    data = _unwrap_cli_envelope(json.loads(Path(raw_path).read_text(encoding="utf-8")))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in '{raw_path}'.")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-sw",
        description="Unified AI Agent CLI & MCP platform for SolidWorks 2020-2026 and neutral CAD.",
    )
    parser.add_argument("--version", action="version", version=f"agent-solidworks-flow {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("env", help="Detect local SolidWorks COM installs, pywin32, and capabilities.")

    p_ole = sub.add_parser("ole-index", help="Closed-file OLE2 index of .SLDPRT/.SLDASM/.SLDDRW directory.")
    p_ole.add_argument("target", help="SolidWorks file or root directory")
    p_ole.add_argument("--no-recursive", action="store_true")

    p_step = sub.add_parser("audit-step", help="Headless ISO-10303-21 STEP geometry & fingerprint audit.")
    p_step.add_argument("path", help="Path to .step / .stp file")

    p_dedup = sub.add_parser("dedup-step", help="Detect geometrically duplicate STEP parts in directory.")
    p_dedup.add_argument("root_dir", help="Directory containing .step / .stp files")
    p_dedup.add_argument("--no-recursive", action="store_true")

    p_dxf = sub.add_parser("audit-dxf", help="Headless DXF 2D cut perimeter & pierce audit.")
    p_dxf.add_argument("path", help="Path to .dxf file")

    p_dxf_dfm = sub.add_parser(
        "dxf-dfm",
        help=(
            "Offline sheet-metal DXF manufacturability (DFM) audit: micro-gaps, overlapping lines, "
            "d/t hole limits, hole-to-edge & hole spacing redlines, laser/flame process routing, "
            "synthetic DXF fixture generator, and zero-CDN HTML+SVG checkup report."
        ),
    )
    p_dxf_dfm.add_argument("path", nargs="?", help="Path to .dxf file to audit")
    p_dxf_dfm.add_argument("--thickness-mm", type=float, default=2.0, help="Sheet thickness in mm (default: 2.0)")
    p_dxf_dfm.add_argument("--material", default="Q235B", help="Q235B | Q355B | 304SS | 5052-H32 | 6061-T6")
    p_dxf_dfm.add_argument("--backend", choices=("auto", "ezdxf", "pure"), default="auto")
    p_dxf_dfm.add_argument("--snap-tol-mm", type=float, default=0.01)
    p_dxf_dfm.add_argument("--micro-gap-mm", type=float, default=2.0)
    p_dxf_dfm.add_argument("--overlap-tol-mm", type=float, default=0.05)
    p_dxf_dfm.add_argument("--cut-layers", nargs="+", default=None)
    p_dxf_dfm.add_argument("--ignore-layers", nargs="+", default=None)
    p_dxf_dfm.add_argument("--out-html", default=None, help="Output path for zero-CDN HTML+SVG checkup report")
    p_dxf_dfm.add_argument("--out-json", default=None, help="Output path for structured JSON audit report")
    p_dxf_dfm.add_argument(
        "--generate-fixture",
        choices=list(DXF_DFM_FIXTURE_PRESETS),
        default=None,
        help="Generate a synthetic DXF test fixture into --out-dxf (and audit it unless --no-audit is set)",
    )
    p_dxf_dfm.add_argument("--out-dxf", default=None, help="Output path for --generate-fixture")
    p_dxf_dfm.add_argument("--no-audit", action="store_true", help="Only generate synthetic fixture without auditing")
    p_dxf_dfm.add_argument("--strict", action="store_true", help="Exit non-zero if DFM errors are detected")

    p_clr = sub.add_parser(
        "audit-clearance",
        help="Offline pairwise STEP AABB interference and clearance check across multiple parts.",
    )
    p_clr.add_argument("paths", nargs="+", help="Two or more .step/.stp file paths or a directory")
    p_clr.add_argument("--min-clearance-mm", type=float, default=0.5)

    p_bom = sub.add_parser(
        "audit-bom",
        help="Audit BOM JSON/CSV for missing fields, conflicting duplicate PartNo metadata, and Qty <= 0.",
    )
    p_bom.add_argument("path", nargs="?", help="Path to .json or .csv BOM file")
    p_bom.add_argument("--file", dest="file_path", help="Alternative path flag to BOM file")
    p_bom.add_argument(
        "--required-fields",
        nargs="+",
        default=["PartNo", "Material", "Qty"],
        help="Required BOM column names (default: PartNo Material Qty)",
    )

    p_dfm = sub.add_parser(
        "dfm-audit",
        help="Run process-aware mechanical DFM rules on a snapshot JSON, batch steps, block, prompt, or live model.",
    )
    p_dfm.add_argument("target", nargs="?", help="Snapshot JSON, batch steps JSON, or .SLDPRT/.SLDASM file")
    p_dfm.add_argument("--file", dest="file_path", help="Alternative path flag to snapshot/steps JSON")
    p_dfm.add_argument("--block", dest="block_id", help="Instantiate and audit a parametric block")
    p_dfm.add_argument("--params-json", help="JSON overrides when auditing a parametric block")
    p_dfm.add_argument("--prompt", help="Compile a natural-language prompt and audit with target process")
    p_dfm.add_argument("--process", choices=list(VALID_DFM_PROCESSES), default="general")
    p_dfm.add_argument("--min-wall-thickness-mm", type=float, default=1.5)
    p_dfm.add_argument("--required-properties", nargs="+", default=["Material", "PartNo"])
    p_dfm.add_argument("--mode", choices=["mock", "live"], default="mock")

    p_eda = sub.add_parser(
        "eda-enclosure",
        help="Compile agent-eda-flow PCB geometry JSON into enclosure clearance audit, VBA, CadQuery & DXF.",
    )
    p_eda.add_argument("input_path", nargs="?", help="Path to agent-eda-flow board geometry JSON")
    p_eda.add_argument("--input", dest="input_flag", help="Path to board geometry JSON (or '-' for stdin)")
    p_eda.add_argument("--part-name", default="pcb_enclosure_v1")
    p_eda.add_argument("--out-dir", help="Optional output directory to write DXF/STEP/VBA/CadQuery/Spec")
    p_eda.add_argument("--params-json", help="Optional JSON overrides for enclosure clearances/thickness")
    p_eda.add_argument("--strict", action="store_true", help="Exit non-zero if clearance validation fails")

    p_eda_assy = sub.add_parser(
        "eda-assembly",
        help=(
            "End-to-end EDA-to-2-part-enclosure assembly compiler: generates matched Base Tray + Top Lid, "
            "flat-pattern DXFs, CadQuery, SolidWorks VBA, BOM, and 6-gate closed-loop verification + HTML+SVG dossier."
        ),
    )
    p_eda_assy.add_argument("input_path", nargs="?", help="Path to PCB board envelope JSON")
    p_eda_assy.add_argument("--input", dest="input_flag", help="Alternative path flag (or '-' for stdin)")
    p_eda_assy.add_argument("--assembly-name", default="pcb_enclosure_assy_v1")
    p_eda_assy.add_argument("--style", choices=list(VALID_ENCLOSURE_STYLES), default="sheet_metal_2pc")
    p_eda_assy.add_argument("--material", default=None, help="5052-H32 | 6061-T6 | Q235B | Q355B | 304SS")
    p_eda_assy.add_argument("--thickness-mm", type=float, default=None)
    p_eda_assy.add_argument("--params-json", help="JSON overrides for enclosure clearances/standoff/lid interior")
    p_eda_assy.add_argument("--lid-params-json", help="JSON overrides for lid fit clearance, skirt, fastener, or offset")
    p_eda_assy.add_argument("--tolerance-preset", default=None, help="sheet_metal_standard | sheet_metal_tight | cnc_precision")
    p_eda_assy.add_argument("--tolerance-overrides-json", help="JSON overrides for individual tolerance parameters")
    p_eda_assy.add_argument("--criterion", choices=list(VALID_PASS_CRITERIA), default="rss")
    p_eda_assy.add_argument("--mate-tolerance-mm", type=float, default=0.15)
    p_eda_assy.add_argument("--rate-sheet", default=None, help="Optional sourced laser rate sheet JSON")
    p_eda_assy.add_argument("--quantity", type=int, default=1)
    p_eda_assy.add_argument("--currency", default="CNY")
    p_eda_assy.add_argument("--out-dir", help="Output directory for Base/Lid STEP & flat DXFs, CadQuery, VBA, BOM & dossier")
    p_eda_assy.add_argument("--strict", action="store_true", help="Exit non-zero if any of the 6 closed-loop gates fail")

    p_tol = sub.add_parser(
        "tolerance-stack",
        help="Run 1D Worst-Case, RSS (3-sigma), and Modified-RSS (Bender) tolerance stack-up analysis with Cpk & PPM.",
    )
    p_tol.add_argument("input_path", nargs="?", help="Path to tolerance stack-up JSON spec (or '-' for stdin)")
    p_tol.add_argument("--file", dest="file_path", help="Alternative path flag to tolerance stack JSON")
    p_tol.add_argument("--criterion", choices=list(VALID_PASS_CRITERIA), default="worst_case")
    p_tol.add_argument("--sigma-level", type=float, default=3.0)
    p_tol.add_argument("--bender-factor", type=float, default=1.5)
    p_tol.add_argument("--out-html", default=None, help="Optional zero-CDN HTML+SVG tolerance report path")
    p_tol.add_argument("--strict", action="store_true", help="Exit non-zero if any tolerance loop fails")

    p_blocks = sub.add_parser("blocks", help="List or instantiate parametric mechanical blocks.")
    p_blocks.add_argument("--id", dest="block_id", help="Block ID to instantiate")
    p_blocks.add_argument("--name", dest="part_name", help="Output part name")
    p_blocks.add_argument("--params-json", help="JSON object overriding default parameters")

    p_design = sub.add_parser("design", help="Compile natural language prompt into CAD model, VBA, CadQuery, STEP/DXF & DFM.")
    p_design.add_argument("--prompt", required=True, help="Chinese or English mechanical design prompt")
    p_design.add_argument("--part-name", default="compiled_part_v1")
    p_design.add_argument("--out-dir", help="Optional output directory to write STEP/DXF/VBA/CadQuery/Spec")

    p_batch = sub.add_parser("batch", help="Execute a JSON step pipeline under AgentPolicyEngine.")
    p_batch.add_argument("--file", help="Path to JSON steps array (omit to read stdin)")
    p_batch.add_argument("--mode", choices=["mock", "live"], default="mock")
    p_batch.add_argument("--tier", choices=[t.value for t in TrustTier], default=TrustTier.ASSISTED.value)
    p_batch.add_argument("--dry-run", action="store_true")

    p_docs = sub.add_parser("api-docs", help="Search curated SolidWorks COM API signatures & gotchas.")
    p_docs.add_argument("query", nargs="*", help="Search keywords")
    p_docs.add_argument("--limit", type=int, default=6)

    p_sm = sub.add_parser(
        "sheet-metal-calc",
        help="Calculate sheet-metal K-factor BA/BD/OSSB, multi-bend flat length, V-die flange gate, and press-brake tonnage.",
    )
    p_sm.add_argument("--thickness-mm", type=float, required=True, help="Sheet thickness in mm")
    p_sm.add_argument("--material", default="Q235B", help="Q235B | Q355B | 304SS | 5052-H32 | 6061-T6")
    p_sm.add_argument("--inside-radius-mm", type=float, default=None)
    p_sm.add_argument("--angle-deg", type=float, default=90.0)
    p_sm.add_argument("--k-factor", type=float, default=None)
    p_sm.add_argument("--bend-length-mm", type=float, default=100.0)
    p_sm.add_argument("--v-die-mm", type=float, default=None)
    p_sm.add_argument("--legs-mm", nargs="+", type=float, default=None, help="OML leg lengths in mm")
    p_sm.add_argument("--bends-json", default=None, help="Path or JSON array of per-bend specs")
    p_sm.add_argument("--flange-lengths-mm", nargs="+", type=float, default=None)

    p_laser = sub.add_parser(
        "laser-quote",
        help="Estimate fiber laser cutting pierce/cut time, sheet area, and hardened cost breakdown.",
    )
    p_laser.add_argument("dxf_path", nargs="?", help="Path to .dxf file")
    p_laser.add_argument("--file", "--dxf", dest="file_path", help="Alternative path flag to .dxf file")
    p_laser.add_argument("--material", default=None)
    p_laser.add_argument("--thickness-mm", type=float, default=None)
    p_laser.add_argument("--cut-length-mm", type=float, default=None)
    p_laser.add_argument("--pierces", type=int, default=None)
    p_laser.add_argument("--width-mm", type=float, default=None)
    p_laser.add_argument("--height-mm", type=float, default=None)
    p_laser.add_argument("--quantity", type=int, default=1)
    p_laser.add_argument("--hourly-rate", type=float, default=None)
    p_laser.add_argument("--material-price-per-kg", type=float, default=None)
    p_laser.add_argument("--scrap-factor", type=float, default=1.15)
    p_laser.add_argument("--setup-cost", type=float, default=0.0)
    p_laser.add_argument("--currency", default="CNY")
    p_laser.add_argument("--rate-sheet", default=None, help="Path to sourced rate sheet JSON")
    p_laser.add_argument("--part-props", default=None, help="Path to CAD part properties JSON for cross-checks")
    p_laser.add_argument("--quantity-breaks", nargs="+", type=int, default=None)
    p_laser.add_argument(
        "--strict-meta",
        action="store_true",
        help="Do not fall back to default Q235B / 2.0mm when material or thickness is omitted",
    )

    p_aruco = sub.add_parser(
        "aruco-dxf",
        help="ArUco calibration board generation and 1:1 mm contour/photo-to-DXF extraction.",
    )
    aruco_sub = p_aruco.add_subparsers(dest="aruco_action", required=True)
    p_ab = aruco_sub.add_parser("board", help="Generate printable 1:1 mm A4/A3 ArUco calibration board (SVG + optional PNG/PDF).")
    p_ab.add_argument("--paper", choices=("a4", "a3"), default="a4")
    p_ab.add_argument("--dpi", type=int, default=300)
    p_ab.add_argument("--out-dir", required=True)
    p_ab.add_argument("--require-raster", action="store_true")

    p_ae = aruco_sub.add_parser("extract", help="Extract 1:1 mm DXF contour & holes from an ArUco-calibrated photo.")
    p_ae.add_argument("image", help="Path to calibrated photo (JPG/PNG/HEIC)")
    p_ae.add_argument("--paper", choices=("a4", "a3"), default="a4")
    p_ae.add_argument("--out-dxf", required=True)
    p_ae.add_argument("--preview", default=None)
    p_ae.add_argument("--px-per-mm", type=float, default=10.0)
    p_ae.add_argument("--simplify-mm", type=float, default=0.25)
    p_ae.add_argument("--min-area-mm2", type=float, default=25.0)
    p_ae.add_argument("--threshold", type=int, default=None)
    p_ae.add_argument("--invert", action="store_true")

    p_aj = aruco_sub.add_parser("from-json", help="Pure-stdlib contour/homography JSON to 1:1 mm DXF pipeline.")
    p_aj.add_argument("contours_json", help="JSON file with outer_contour, optional hole_contours & marker_px_by_id")
    p_aj.add_argument("--out-dxf", required=True)
    p_aj.add_argument("--paper", choices=("a4", "a3"), default="a4")
    p_aj.add_argument("--simplify-mm", type=float, default=0.25)

    p_survey = sub.add_parser(
        "survey",
        help="Structured reverse-engineering / survey modeling workspace, measurement form, and STEP verification.",
    )
    survey_sub = p_survey.add_subparsers(dest="survey_action", required=True)
    p_si = survey_sub.add_parser("init", help="Initialize standard reverse-engineering workspace and dimensions.csv.")
    p_si.add_argument("root")
    p_sc = survey_sub.add_parser("check-table", help="Validate declarative dimensions.csv table.")
    p_sc.add_argument("table_csv")
    p_smf = survey_sub.add_parser("import-form", help="Validate and merge field measurement form CSV into dimensions.csv.")
    p_smf.add_argument("form_csv")
    p_smf.add_argument("table_csv")
    p_smf.add_argument("--apply", action="store_true", help="Write changes to table_csv after timestamped backup")
    p_smf.add_argument("--review-diff-threshold-mm", type=float, default=1.0)
    p_smf.add_argument("--repeat-spread-tol-mm", type=float, default=0.5)
    p_scmp = survey_sub.add_parser("compare-csv", help="Compare two independent measurement/OCR CSVs cell by cell.")
    p_scmp.add_argument("csv_a")
    p_scmp.add_argument("csv_b")
    p_svs = survey_sub.add_parser("verify-step", help="Verify STEP solids independently against dimensions.csv + checklist.")
    p_svs.add_argument("step_path")
    p_svs.add_argument("table_csv")
    p_svs.add_argument("checklist_csv")
    p_svs.add_argument("--tolerance-mm", type=float, default=0.05)
    p_svs.add_argument("--volume-tolerance-rel", type=float, default=0.01)
    p_svs.add_argument("--backend", choices=("auto", "regex", "ocp"), default="auto")
    p_ssum = survey_sub.add_parser("summarize-step", help="Summarize STEP solids grouped by part name.")
    p_ssum.add_argument("step_path")
    p_ssum.add_argument("--backend", choices=("auto", "regex", "ocp"), default="auto")

    p_pre = sub.add_parser(
        "preflight",
        help="Run zero-dependency pre-modeling clearance, feature limit, and 2D kinematic preflight checks.",
    )
    p_pre.add_argument("spec_json", help="Path to preflight JSON specification")

    p_drv = sub.add_parser(
        "drawing-verify",
        help="Verify exported drawing PDF freshness, legibility, required/forbidden tokens, and dimensions.",
    )
    p_drv.add_argument("pdf_path", help="Path to exported drawing PDF")
    p_drv.add_argument("--require-token", action="append", default=[], dest="required_tokens")
    p_drv.add_argument("--forbid-token", action="append", default=[], dest="forbidden_tokens")
    p_drv.add_argument("--table-csv", default=None, help="Optional dimensions.csv for dimension cross-check")
    p_drv.add_argument("--require-dim", action="append", default=[], dest="required_dim_ids")
    p_drv.add_argument("--previous-sha256", default=None)

    p_fresh = sub.add_parser(
        "freshness-check",
        help="Verify deliverable files exist, are non-empty, and changed relative to baseline SHA-256 manifest.",
    )
    p_fresh.add_argument("paths", nargs="+", help="Deliverable file paths to verify")
    p_fresh.add_argument("--baseline-json", default=None, help="Optional baseline SHA-256 manifest JSON")
    p_fresh.add_argument("--save-manifest", default=None, help="Optional path to save refreshed SHA-256 manifest")

    p_up = sub.add_parser(
        "upstream-check",
        help="Validate open-source CAD upstream watchlist and optionally check GitHub HEAD commits.",
    )
    p_up.add_argument("--watchlist", default=None, help="Path to upstream_watchlist.json")
    p_up.add_argument("--repo-root", default=None, help="Repository root for local_targets check")
    p_up.add_argument("--online", action="store_true", help="Query GitHub REST API (default is offline validation)")

    p_mates = sub.add_parser(
        "audit-mates",
        help="Verify mounting-hole concentricity and fastener compatibility between two mating parts.",
    )
    p_mates.add_argument("input_path", nargs="?", help="Optional JSON file containing part_a_holes and part_b_holes")
    p_mates.add_argument("--part-a", dest="part_a_path", help="JSON file for Part A holes (or EDA board JSON)")
    p_mates.add_argument("--part-b", dest="part_b_path", help="JSON file for Part B holes (or enclosure JSON)")
    p_mates.add_argument("--tolerance-mm", type=float, default=0.15)

    p_show = sub.add_parser(
        "showcase",
        help="Generate a zero-CDN self-contained single-file HTML+SVG mechanical engineering report.",
    )
    p_show.add_argument("input_path", nargs="?", help="Optional JSON bundle/report path (or '-' for stdin)")
    p_show.add_argument("--out", "-o", dest="out_path", help="Output HTML file path")
    p_show.add_argument("--title", default="Mechanical Engineering Verification Report")
    p_show.add_argument("--part-name", default=None)
    p_show.add_argument("--snapshot-json", default=None)
    p_show.add_argument("--dfm-json", default=None)
    p_show.add_argument("--eda-json", default=None)
    p_show.add_argument("--sheet-metal-json", default=None)
    p_show.add_argument("--laser-quote-json", default=None)
    p_show.add_argument("--mate-audit-json", default=None)
    p_show.add_argument("--clearance-json", default=None)
    p_show.add_argument("--bom-json", default=None)
    p_show.add_argument("--tolerance-json", default=None)
    p_show.add_argument("--assembly-json", default=None)
    p_show.add_argument("--block", dest="block_id", default=None, help="Instantiate block and render showcase")
    p_show.add_argument("--prompt", default=None, help="Compile natural-language design prompt and render showcase")

    p_mcp = sub.add_parser("mcp", help="Launch zero-dependency JSON-RPC stdio MCP server.")
    p_mcp.add_argument("--mode", choices=["mock", "live"], default="mock")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "env":
            _emit(make_envelope("env", data=detect_host_env()))
            return 0
        if args.command == "ole-index":
            target = Path(args.target)
            data = (
                inspect_sw_file_closed(target)
                if target.is_file()
                else index_cad_directory(target, recursive=not args.no_recursive)
            )
            _emit(make_envelope("ole-index", data=data))
            return 0
        if args.command == "audit-step":
            _emit(make_envelope("audit-step", data=audit_step_file(args.path)))
            return 0
        if args.command == "dedup-step":
            _emit(
                make_envelope(
                    "dedup-step",
                    data=dedup_step_directory(args.root_dir, recursive=not args.no_recursive),
                )
            )
            return 0
        if args.command == "audit-dxf":
            _emit(make_envelope("audit-dxf", data=audit_dxf_file(args.path)))
            return 0
        if args.command == "dxf-dfm":
            target_dxf = args.path
            fixture_info: dict[str, Any] | None = None
            if args.generate_fixture:
                out_dxf = args.out_dxf or target_dxf
                if not out_dxf:
                    raise ValueError("Provide --out-dxf (or positional path) when using --generate-fixture.")
                fixture_info = generate_synthetic_dxf_fixture(
                    args.generate_fixture,
                    out_dxf,
                    thickness_mm=args.thickness_mm,
                )
                target_dxf = fixture_info["out_path"]
                if args.no_audit:
                    _emit(make_envelope("dxf-dfm", data={"fixture": fixture_info}))
                    return 0
            if not target_dxf:
                raise ValueError("Provide a DXF file path or --generate-fixture.")
            res_dfm = audit_dxf_dfm(
                target_dxf,
                thickness_mm=args.thickness_mm,
                material=args.material,
                backend=args.backend,
                snap_tol_mm=args.snap_tol_mm,
                micro_gap_max_mm=args.micro_gap_mm,
                overlap_tol_mm=args.overlap_tol_mm,
                cut_layers=args.cut_layers,
                ignore_layers=args.ignore_layers,
                out_html=args.out_html,
                out_json=args.out_json,
            )
            if fixture_info is not None:
                res_dfm["fixture"] = fixture_info
            _emit(make_envelope("dxf-dfm", ok=bool(res_dfm["passed"]), data=res_dfm))
            return 0 if (res_dfm["passed"] or not args.strict) else 1
        if args.command == "audit-clearance":
            step_files = _resolve_step_paths(args.paths)
            data = audit_assembly_clearance(step_files, min_clearance_mm=args.min_clearance_mm)
            _emit(make_envelope("audit-clearance", data=data))
            return 0
        if args.command == "audit-bom":
            raw_path = args.file_path or args.path
            bom_rows = _load_bom_rows(Path(raw_path) if raw_path else None)
            req_fields = tuple(
                item.strip()
                for raw_f in args.required_fields
                for item in raw_f.split(",")
                if item.strip()
            )
            data = audit_bom_consistency(bom_rows, required_fields=req_fields or ("PartNo", "Material", "Qty"))
            _emit(make_envelope("audit-bom", data=data))
            return 0
        if args.command == "dfm-audit":
            req_props = tuple(args.required_properties)
            if args.prompt:
                compiled = compile_cad_from_prompt(args.prompt)
                snap = _snapshot_from_dict(compiled["snapshot"])
            elif args.block_id:
                overrides = json.loads(args.params_json) if args.params_json else None
                compiled_blk = instantiate_block(args.block_id, overrides)
                backend = MockSolidWorksBackend()
                run_batch_steps(backend, compiled_blk["steps"], policy=AgentPolicyEngine(tier=TrustTier.AUTONOMOUS))
                snap = backend.get_snapshot()
            else:
                src_path = args.file_path or args.target
                if src_path:
                    p = Path(src_path)
                    if p.suffix.lower() == ".json":
                        payload = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(payload, list):
                            backend = MockSolidWorksBackend()
                            run_batch_steps(backend, payload, policy=AgentPolicyEngine(tier=TrustTier.AUTONOMOUS))
                            snap = backend.get_snapshot()
                        elif isinstance(payload, dict) and isinstance(payload.get("steps"), list) and "mass_props" not in payload:
                            backend = MockSolidWorksBackend()
                            run_batch_steps(backend, payload["steps"], policy=AgentPolicyEngine(tier=TrustTier.AUTONOMOUS))
                            snap = backend.get_snapshot()
                        else:
                            snap = _snapshot_from_dict(payload)
                    else:
                        backend = create_backend(mode=args.mode)
                        snap = backend.open_document(str(p), read_only=True)
                else:
                    backend = create_backend(mode=args.mode)
                    snap = backend.get_snapshot()
            report = audit_model_dfm(
                snap,
                required_properties=req_props,
                min_wall_thickness_mm=args.min_wall_thickness_mm,
                process=args.process,
            )
            _emit(make_envelope("dfm-audit", data=report))
            return 0
        if args.command == "eda-enclosure":
            raw_in = args.input_flag or args.input_path
            if raw_in and raw_in != "-":
                eda_raw = Path(raw_in).read_text(encoding="utf-8")
            else:
                eda_raw = sys.stdin.read()
            enc_overrides = json.loads(args.params_json) if args.params_json else None
            res = compile_eda_enclosure(
                eda_raw,
                enclosure_params=enc_overrides,
                part_name=args.part_name,
                out_dir=args.out_dir,
                strict=args.strict,
            )
            _emit(make_envelope("eda-enclosure", data=res))
            return 0
        if args.command == "eda-assembly":
            raw_in = args.input_flag or args.input_path
            if raw_in and raw_in != "-":
                eda_raw = Path(raw_in).read_text(encoding="utf-8-sig")
            else:
                eda_raw = sys.stdin.read()
            enc_overrides = json.loads(args.params_json) if args.params_json else None
            lid_overrides = json.loads(args.lid_params_json) if args.lid_params_json else None
            tol_overrides = json.loads(args.tolerance_overrides_json) if args.tolerance_overrides_json else None
            res = compile_eda_assembly(
                eda_raw,
                assembly_name=args.assembly_name,
                enclosure_style=args.style,
                material=args.material,
                sheet_thickness_mm=args.thickness_mm,
                enclosure_params=enc_overrides,
                lid_params=lid_overrides,
                tolerance_preset=args.tolerance_preset,
                tolerance_overrides=tol_overrides,
                tolerance_criterion=args.criterion,
                mate_tolerance_mm=args.mate_tolerance_mm,
                rate_sheet=args.rate_sheet,
                quantity=args.quantity,
                currency=args.currency,
                out_dir=args.out_dir,
                strict=args.strict,
            )
            _emit(make_envelope("eda-assembly", ok=bool(res["overall_passed"]), data=res))
            return 0 if (res["overall_passed"] or not args.strict) else 1
        if args.command == "tolerance-stack":
            raw_src = args.file_path or args.input_path
            if raw_src and raw_src != "-":
                spec_input: Any = Path(raw_src)
            else:
                spec_input = sys.stdin.read()
            res_tol = analyze_tolerance_stack(
                spec_input,
                default_pass_criterion=args.criterion,
                default_sigma_level=args.sigma_level,
                default_bender_factor=args.bender_factor,
            )
            if args.out_html:
                dossier = generate_mechanical_showcase(
                    title=f"1D Tolerance Stack-Up Report — {res_tol['assembly_name']}",
                    part_name=res_tol["assembly_name"],
                    tolerance_stack=res_tol,
                    out_path=args.out_html,
                )
                res_tol["out_html"] = dossier["out_path"]
            _emit(make_envelope("tolerance-stack", ok=bool(res_tol["passed"]), data=res_tol))
            return 0 if (res_tol["passed"] or not args.strict) else 1
        if args.command == "blocks":
            if not args.block_id:
                _emit(make_envelope("blocks", data={"blocks": list_blocks()}))
            else:
                overrides = json.loads(args.params_json) if args.params_json else None
                _emit(
                    make_envelope(
                        "blocks",
                        data=instantiate_block(args.block_id, overrides, part_name=args.part_name),
                    )
                )
            return 0
        if args.command == "design":
            res = compile_cad_from_prompt(
                args.prompt,
                part_name=args.part_name,
                out_dir=args.out_dir,
            )
            _emit(make_envelope("design", data=res))
            return 0
        if args.command == "batch":
            raw = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
            steps = json.loads(raw)
            backend = create_backend(mode=args.mode)
            policy = AgentPolicyEngine(tier=TrustTier(args.tier))
            res = run_batch_steps(backend, steps, policy=policy, dry_run=args.dry_run)
            _emit(make_envelope("batch", ok=bool(res.get("executed") or res.get("dry_run")), data=res))
            return 0
        if args.command == "api-docs":
            query = " ".join(args.query)
            _emit(
                make_envelope(
                    "api-docs",
                    data={"query": query, "entries": search_api_knowledge(query, limit=args.limit)},
                )
            )
            return 0
        if args.command == "sheet-metal-calc":
            bends_list = None
            if args.bends_json:
                raw_bj = args.bends_json.strip()
                if raw_bj.startswith("[") or raw_bj.startswith("{"):
                    parsed_b = json.loads(raw_bj)
                else:
                    parsed_b = json.loads(Path(raw_bj).read_text(encoding="utf-8"))
                bends_list = parsed_b if isinstance(parsed_b, list) else [parsed_b]
            res_sm = calculate_sheet_metal_bend(
                thickness_mm=args.thickness_mm,
                material=args.material,
                inside_radius_mm=args.inside_radius_mm,
                angle_deg=args.angle_deg,
                k_factor=args.k_factor,
                bend_length_mm=args.bend_length_mm,
                v_die_mm=args.v_die_mm,
                legs_mm=args.legs_mm,
                bends=bends_list,
                flange_lengths_mm=args.flange_lengths_mm,
            )
            _emit(make_envelope("sheet-metal-calc", data=res_sm))
            return 0
        if args.command == "laser-quote":
            dxf_src = args.file_path or args.dxf_path
            eff_mat = args.material if (args.material is not None or args.strict_meta) else "Q235B"
            eff_t = args.thickness_mm if (args.thickness_mm is not None or args.strict_meta) else 2.0
            res_lq = estimate_laser_quote(
                dxf_path=dxf_src,
                cut_length_mm=args.cut_length_mm,
                pierces=args.pierces,
                width_mm=args.width_mm,
                height_mm=args.height_mm,
                material=eff_mat,
                thickness_mm=eff_t,
                quantity=args.quantity,
                machine_hourly_rate=args.hourly_rate,
                material_price_per_kg=args.material_price_per_kg,
                scrap_factor=args.scrap_factor,
                setup_cost=args.setup_cost,
                currency=args.currency,
                rate_sheet=args.rate_sheet,
                quantities=args.quantity_breaks,
                part_props=args.part_props,
            )
            _emit(make_envelope("laser-quote", ok=bool(res_lq.get("quotable", True)), data=res_lq))
            return 0 if res_lq.get("quotable", True) else 1
        if args.command == "aruco-dxf":
            if args.aruco_action == "board":
                data = generate_calibration_board(
                    args.out_dir,
                    paper=args.paper,
                    dpi=args.dpi,
                    require_raster=args.require_raster,
                )
            elif args.aruco_action == "extract":
                data = extract_contour_to_dxf(
                    args.image,
                    args.out_dxf,
                    paper=args.paper,
                    px_per_mm=args.px_per_mm,
                    simplify_mm=args.simplify_mm,
                    min_area_mm2=args.min_area_mm2,
                    threshold=args.threshold,
                    invert=args.invert,
                    preview_path=args.preview,
                )
            else:
                payload = json.loads(Path(args.contours_json).read_text(encoding="utf-8-sig"))
                data = contours_to_dxf(
                    payload["outer_contour"],
                    payload.get("hole_contours", ()),
                    args.out_dxf,
                    marker_px_by_id=payload.get("marker_px_by_id"),
                    paper=str(payload.get("paper") or args.paper),
                    simplify_mm=float(payload.get("simplify_mm", args.simplify_mm)),
                )
            _emit(make_envelope(f"aruco-dxf:{args.aruco_action}", data=data))
            return 0
        if args.command == "survey":
            if args.survey_action == "init":
                data = init_survey_project(args.root)
                _emit(make_envelope("survey:init", data=data))
                return 0
            if args.survey_action == "check-table":
                data = check_dimension_table(args.table_csv)
                _emit(make_envelope("survey:check-table", ok=bool(data["passed"]), data=data))
                return 0 if data["passed"] else 1
            if args.survey_action == "import-form":
                data = import_survey_measurements(
                    args.form_csv,
                    args.table_csv,
                    apply=args.apply,
                    review_diff_threshold_mm=args.review_diff_threshold_mm,
                    repeat_spread_tol_mm=args.repeat_spread_tol_mm,
                )
                ok = bool(data["post_check"]["passed"]) and not data["ambiguous"]
                _emit(make_envelope("survey:import-form", ok=ok, data=data))
                return 0 if ok else 1
            if args.survey_action == "compare-csv":
                data = compare_measurement_csvs(args.csv_a, args.csv_b)
                _emit(make_envelope("survey:compare-csv", ok=bool(data["passed"]), data=data))
                return 0 if data["passed"] else 1
            if args.survey_action == "verify-step":
                data = check_step_against_table(
                    args.step_path,
                    args.table_csv,
                    args.checklist_csv,
                    tolerance_mm=args.tolerance_mm,
                    volume_tolerance_rel=args.volume_tolerance_rel,
                    backend=args.backend,
                )
                _emit(make_envelope("survey:verify-step", ok=bool(data["passed"]), data=data))
                return 0 if data["passed"] else 1
            data = summarize_step_solids(args.step_path, backend=args.backend)
            _emit(make_envelope("survey:summarize-step", data=data))
            return 0
        if args.command == "preflight":
            data = run_modeling_preflight(args.spec_json)
            _emit(make_envelope("preflight", ok=bool(data["passed"]), data=data))
            return 0 if data["passed"] else 1
        if args.command == "drawing-verify":
            data = verify_drawing_pdf(
                args.pdf_path,
                required_tokens=args.required_tokens,
                forbidden_tokens=args.forbidden_tokens,
                table_csv=args.table_csv,
                required_dim_ids=args.required_dim_ids,
                previous_sha256=args.previous_sha256,
            )
            _emit(make_envelope("drawing-verify", ok=bool(data["passed"]), data=data))
            return 0 if data["passed"] else 1
        if args.command == "freshness-check":
            baseline = (
                json.loads(Path(args.baseline_json).read_text(encoding="utf-8-sig"))
                if args.baseline_json
                else None
            )
            data = check_delivery_freshness(args.paths, baseline_hashes=baseline)
            if args.save_manifest and data["passed"]:
                data["saved_manifest"] = args.save_manifest
                save_freshness_manifest(args.paths, args.save_manifest)
            _emit(make_envelope("freshness-check", ok=bool(data["passed"]), data=data))
            return 0 if data["passed"] else 1
        if args.command == "upstream-check":
            data = check_upstream_watchlist(
                args.watchlist,
                repo_root=args.repo_root,
                offline=not args.online,
            )
            _emit(make_envelope("upstream-check", ok=bool(data["passed"]), data=data))
            return 0 if data["passed"] else 1
        if args.command == "audit-mates":
            if args.part_a_path and args.part_b_path:
                raw_a = json.loads(Path(args.part_a_path).read_text(encoding="utf-8"))
                raw_b = json.loads(Path(args.part_b_path).read_text(encoding="utf-8"))
                holes_a = _extract_holes_list(raw_a, args.part_a_path)
                holes_b = _extract_holes_list(raw_b, args.part_b_path)
            elif args.input_path:
                payload = json.loads(Path(args.input_path).read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or "part_a_holes" not in payload or "part_b_holes" not in payload:
                    raise ValueError("Input JSON must contain 'part_a_holes' and 'part_b_holes'.")
                holes_a = payload["part_a_holes"]
                holes_b = payload["part_b_holes"]
            else:
                payload = json.loads(sys.stdin.read())
                if not isinstance(payload, dict) or "part_a_holes" not in payload or "part_b_holes" not in payload:
                    raise ValueError("Provide --part-a & --part-b or JSON with 'part_a_holes' and 'part_b_holes'.")
                holes_a = payload["part_a_holes"]
                holes_b = payload["part_b_holes"]
            res_mate = audit_mate_alignment(holes_a, holes_b, tolerance_mm=args.tolerance_mm)
            _emit(make_envelope("audit-mates", data=res_mate))
            return 0
        if args.command == "showcase":
            bundle: dict[str, Any] | None = None
            if args.input_path == "-":
                bundle = _unwrap_cli_envelope(json.loads(sys.stdin.read()))
            elif args.input_path:
                bundle = _unwrap_cli_envelope(json.loads(Path(args.input_path).read_text(encoding="utf-8")))

            snap_data = _load_json_arg(args.snapshot_json)
            dfm_data = _load_json_arg(args.dfm_json)
            eda_data = _load_json_arg(args.eda_json)
            sm_data = _load_json_arg(args.sheet_metal_json)
            lq_data = _load_json_arg(args.laser_quote_json)
            mate_data = _load_json_arg(args.mate_audit_json)
            clr_data = _load_json_arg(args.clearance_json)
            tol_data = _load_json_arg(args.tolerance_json)
            assy_data = _load_json_arg(args.assembly_json)
            bom_rows_data = _load_bom_rows(Path(args.bom_json)) if args.bom_json else None

            if args.prompt:
                compiled = compile_cad_from_prompt(args.prompt, part_name=args.part_name or "compiled_part_v1")
                snap_data = snap_data or compiled["snapshot"]
                dfm_data = dfm_data or compiled["dfm_report"]
            elif args.block_id:
                compiled_blk = instantiate_block(args.block_id, part_name=args.part_name)
                backend = MockSolidWorksBackend()
                run_batch_steps(backend, compiled_blk["steps"], policy=AgentPolicyEngine(tier=TrustTier.AUTONOMOUS))
                snap = backend.get_snapshot()
                snap_data = snap_data or snap.to_dict()
                dfm_data = dfm_data or audit_model_dfm(snap)

            res_show = generate_mechanical_showcase(
                title=args.title,
                part_name=args.part_name,
                snapshot=snap_data,
                dfm_report=dfm_data,
                eda_result=eda_data,
                sheet_metal_report=sm_data,
                laser_quote=lq_data,
                mate_audit=mate_data,
                clearance_audit=clr_data,
                bom_rows=bom_rows_data,
                tolerance_stack=tol_data,
                assembly_result=assy_data,
                report_data=bundle,
                out_path=args.out_path,
            )
            emit_show = dict(res_show)
            if args.out_path:
                emit_show.pop("html", None)
            _emit(make_envelope("showcase", data=emit_show))
            return 0
        if args.command == "mcp":
            serve_stdio(mode=args.mode)
            return 0
    except Exception as exc:  # noqa: BLE001
        _emit(make_envelope(args.command, ok=False, error=make_error(type(exc).__name__, str(exc))))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
