---
name: agent-solidworks-flow
description: Unified AI Agent CLI & 30-tool MCP skill for SolidWorks 2020-2026 parametric modeling, EDA-to-mechanical PCB enclosure compilation, sheet-metal bending & laser quoting, hole-mate alignment, zero-CDN HTML+SVG reporting, closed-file OLE indexing, STEP/DXF/assembly/BOM auditing, and process-aware DFM sign-off.
---

# agent-solidworks-flow Skill

## Core Architecture Rule (Dual-Track CAD)
- **Read / Audit / Dedup / Clearance / Mates / BOM / Sheet-Metal & Laser Quote / Report / EDA Bridge**: Always prefer headless zero-license tools (`ole-index`, `audit-step`, `dedup-step`, `audit-dxf`, `audit-clearance`, `audit-mates`, `audit-bom`, `sheet-metal-calc`, `laser-quote`, `showcase`, `eda-enclosure`, `dfm-audit`) before opening SolidWorks GUI.
- **Parametric Edit / Modeling / Export**: Use STA COM (`--mode live`) or deterministic simulator (`--mode mock`), always wrapped by `AgentPolicyEngine` (`read_only` / `plan_only` / `assisted` / `autonomous`) and `NoFakeSuccessVerifier`.

## Quick Commands
```powershell
# 1. Detect local SolidWorks 2020-2026 COM & headless capabilities
uv run agent-sw env

# 2. Closed-file OLE2 index of a SolidWorks folder (zero SW license consumed)
uv run agent-sw ole-index "D:\CAD_Library"

# 3. Headless STEP duplicate detection, assembly clearance, hole-mate check, BOM check & DXF laser cut audit
uv run agent-sw dedup-step "D:\STEP_Exports"
uv run agent-sw audit-clearance "D:\STEP_Exports\part_a.step" "D:\STEP_Exports\part_b.step" --min-clearance-mm 0.5
uv run agent-sw audit-mates "D:\Mates\pcb_vs_enclosure.json" --tolerance-mm 0.15
uv run agent-sw audit-bom "D:\BOM\assembly_bom.json"
uv run agent-sw audit-dxf "D:\DXF_Laser\bracket.dxf"

# 4. Sheet-metal bend math / tonnage / V-die flange gate + DXF laser cutting time & cost quote
uv run agent-sw sheet-metal-calc --thickness-mm 3 --material Q355B --legs-mm 50 100 50 --bend-length-mm 250
uv run agent-sw laser-quote "D:\DXF_Laser\bracket.dxf" --material Q355B --thickness-mm 3 --quantity 10

# 5. EDA -> Mechanical PCB enclosure clearance check + VBA/CadQuery/DXF compilation
uv run agent-sw eda-enclosure "D:\EDA\board.json" --part-name ctrl_box_v1 --out-dir "./out/ctrl_box"

# 6. Process-aware DFM audit (general | sheet_metal | cnc | fdm_3d) & Zero-CDN HTML+SVG engineering report
uv run agent-sw dfm-audit --block din_rail_bracket --process sheet_metal
uv run agent-sw showcase --block din_rail_bracket --out "./out/din_rail_report.html"

# 7. Natural language -> verified parametric CAD + STEP/DXF + SolidWorks VBA + CadQuery + DFM
uv run agent-sw design --prompt "设计一块 220x140x12mm Q355B 安装底板，四角M12过孔，倒圆角R6" --part-name base_plate_v1 --out-dir "./out/base_plate"

# 8. Search curated SolidWorks COM API signatures before writing custom COM macros
uv run agent-sw api-docs "FeatureExtrusion2 units"

# 9. Start 30-tool stdio MCP server for Claude / Cursor / Codex / Antigravity
uv run agent-sw mcp --mode mock
```
