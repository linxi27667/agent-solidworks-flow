"""Command-line interface (`agent-sw`) for agent-solidworks-flow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .blocks import instantiate_block, list_blocks
from .env_detect import detect_host_env
from .intent_compiler import compile_cad_from_prompt
from .knowledge import search_api_knowledge
from .mcp_server import serve_stdio
from .neutral_audit import audit_dxf_file, audit_step_file, dedup_step_directory
from .ole_indexer import index_cad_directory, inspect_sw_file_closed
from .policy import AgentPolicyEngine, TrustTier
from .protocol import make_envelope, make_error
from .runner import run_batch_steps
from .sw_backend import create_backend


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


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
