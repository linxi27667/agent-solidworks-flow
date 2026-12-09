# agent-solidworks-flow

**Unified AI Agent CLI & Zero-Dependency MCP Platform for SolidWorks 2020–2026 and Headless Neutral CAD (`STEP` / `DXF`).**

[中文文档](./README.md)

## Key Capabilities (Synthesized Best Practices)

1. **STA COM Worker + Modal Dialog Guard (`com_worker.py`)**: Dedicated Single-Threaded Apartment COM worker with bounded call timeouts returning `DIALOG_BLOCKING` instead of deadlocking.
2. **No-Fake-Success Verification & Auto-Rollback (`verifier.py`)**: Every modeling mutation runs inside a single SolidWorks Undo block, compares before/after mass, bounding box, feature tree, and `What's Wrong` rebuild errors, and rolls back automatically on failure.
3. **AgentPolicyEngine (`policy.py`)**: Four trust tiers (`read_only`, `plan_only`, `assisted`, `autonomous`), review-before-run execution plans, and protected-directory/released-file guards.
4. **Closed-File OLE2/CFBF Indexer (`ole_indexer.py`)**: Pure-Python scanner for `.SLDPRT` / `.SLDASM` / `.SLDDRW` libraries without launching SolidWorks (3D/2D pairing coverage, orphan drawings, temp lock files, exact byte duplicates).
5. **Headless STEP & DXF Auditor (`neutral_audit.py`)**: Zero-dependency ISO-10303-21 STEP parser (bounding box, B-Rep topology counts, geometry fingerprinting & duplicate part-number clustering) and DXF laser-cutting profile analyzer (cut perimeter, pierce count, hole inventory).
6. **Parametric Mechanical Blocks & Intent Compiler (`blocks.py`, `intent_compiler.py`, `dfm_audit.py`)**: 8 reusable industrial blocks compiling simultaneously into verified batch steps, SolidWorks VBA macros, CadQuery scripts, STEP/DXF exports, and DFM compliance reports.
7. **Curated SolidWorks COM API Knowledge Base (`knowledge.py`) & 24-Tool Stdio MCP (`mcp_server.py`)**: Pure Python 3.11+ stdlib core (`pywin32` optional on Windows for live COM), cross-platform deterministic `MockSolidWorksBackend` for CI.

## Quick Start

```bash
uv run agent-sw env
uv run agent-sw design --prompt "220x140x12mm Q355B mounting plate with M12 holes and R6 fillets" --out-dir ./out/demo
uv run agent-sw dedup-step ./out/demo
uv run agent-sw mcp --mode mock
```

## License

MIT
