# agent-solidworks-flow

**Unified AI Agent CLI & Zero-Dependency MCP Platform (v0.3.0) for SolidWorks 2020–2026, EDA-to-Mechanical Enclosure Bridging, Sheet-Metal/Laser Quoting, Mate Auditing, Zero-CDN Reports, and Headless Neutral CAD (`STEP` / `DXF`).**

[中文文档](./README.md)

## Key Capabilities

1. **STA COM Worker + Modal Dialog Guard (`com_worker.py`)**: Dedicated Single-Threaded Apartment COM worker with bounded call timeouts returning `DIALOG_BLOCKING` instead of deadlocking.
2. **No-Fake-Success Verification & Auto-Rollback (`verifier.py`)**: Every modeling mutation runs inside a single SolidWorks Undo block, compares before/after mass, bounding box, feature tree, and `What's Wrong` rebuild errors, and rolls back automatically on failure.
3. **AgentPolicyEngine (`policy.py`)**: Four trust tiers (`read_only`, `plan_only`, `assisted`, `autonomous`), review-before-run execution plans, and protected-directory/released-file guards.
4. **Closed-File OLE2/CFBF Indexer (`ole_indexer.py`)**: Pure-Python scanner for `.SLDPRT` / `.SLDASM` / `.SLDDRW` libraries without launching SolidWorks (3D/2D pairing coverage, orphan drawings, temp lock files, exact byte duplicates).
5. **Headless STEP, DXF, Assembly Clearance & BOM Auditors (`neutral_audit.py`)**: Zero-dependency ISO-10303-21 STEP parser & dedup, DXF laser profile analyzer, pairwise STEP AABB interference/clearance check (`audit_assembly_clearance`), and BOM consistency validator (`audit_bom_consistency`).
6. **EDA-to-Mechanical Enclosure Bridge (`eda_bridge.py`)**: Parses `agent-eda-flow` PCB geometry JSON, validates wall gap (`>= 1.5 mm`), standoff height, lid interior height, boss OD (`>= hole_dia + 2.4`), and `M2`/`M2.5`/`M3`/`M4` fastener clearances, and compiles batch steps, SolidWorks VBA, CadQuery Python, and audit-ready DXF cutout drawings.
7. **Process-Aware DFM Rules & 10 Parametric Blocks (`dfm_audit.py`, `blocks.py`, `intent_compiler.py`)**: Supports `general`, `sheet_metal`, `cnc`, and `fdm_3d` DFM rules (hole-to-bend `2t+R`, K-factor, laser kerf, web spacing, CNC corner radius & deep pocket ratio, M2–M16 fastener sanity) and 10 blocks including `pcb_enclosure_tray` and `din_rail_bracket`.
8. **Sheet-Metal Kinematics, Press-Brake Tonnage & Laser Quoting (`sheet_metal.py`)**: Exact K-factor `BA`/`BD`/`OSSB` and multi-bend developed lengths, curated materials (`Q235B`, `Q355B`, `304SS`, `5052-H32`, `6061-T6`), air-bending force (`1.42 * Rm * L * t^2 / (1000 * V)`) + `0.7*V` minimum flange gate, and DXF-driven laser pierce/cut time & cost breakdowns.
9. **Assembly Mate Alignment Auditor (`assembly_audit.py`)**: Matches mounting holes between two mating parts (e.g., PCB vs enclosure standoffs), checks concentricity `<= tolerance_mm`, flags orphan holes, and validates metric fastener/diameter compatibility.
10. **Zero-CDN HTML+SVG Mechanical Showcase (`showcase.py`)**: Self-contained offline single-file HTML5 engineering report in crisp Swiss-engineering style with embedded multi-view SVG geometry preview, mass/bbox/DFM scorecard, EDA clearance summary, sheet-metal/laser tables, and BOM table.
11. **Curated SolidWorks COM API Knowledge Base (`knowledge.py`) & 30-Tool Stdio MCP (`mcp_server.py`)**: Pure Python 3.11+ stdlib core (`pywin32` optional on Windows for live COM), cross-platform deterministic `MockSolidWorksBackend` for CI.

## Quick Start

```bash
uv run agent-sw env
uv run agent-sw design --prompt "220x140x12mm Q355B mounting plate with M12 holes and R6 fillets" --out-dir ./out/demo
uv run agent-sw eda-enclosure ./board.json --out-dir ./out/enclosure
uv run agent-sw sheet-metal-calc --thickness-mm 3 --material Q355B --legs-mm 50 100 50 --bend-length-mm 250
uv run agent-sw laser-quote ./out/demo/compiled_part_v1.dxf --material Q355B --thickness-mm 12
uv run agent-sw audit-mates ./mates.json --tolerance-mm 0.15
uv run agent-sw showcase --block din_rail_bracket --out ./out/report.html
uv run agent-sw audit-clearance ./out/a.step ./out/b.step --min-clearance-mm 0.5
uv run agent-sw audit-bom ./bom.json
uv run agent-sw dfm-audit --block din_rail_bracket --process sheet_metal
uv run agent-sw mcp --mode mock
```

## License

MIT
