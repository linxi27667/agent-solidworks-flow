"""Command-line interface (`agent-sw`) for agent-solidworks-flow."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .blocks import instantiate_block, list_blocks
from .dfm_audit import VALID_DFM_PROCESSES, audit_model_dfm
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
from .sw_backend import MockSolidWorksBackend, create_backend


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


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
        if args.command == "mcp":
            serve_stdio(mode=args.mode)
            return 0
    except Exception as exc:  # noqa: BLE001
        _emit(make_envelope(args.command, ok=False, error=make_error(type(exc).__name__, str(exc))))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
