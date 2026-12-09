---
name: agent-solidworks-flow
description: Unified AI Agent CLI & MCP skill for SolidWorks 2020-2026 parametric modeling, closed-file OLE indexing, STEP/DXF geometry auditing & deduplication, and mechanical DFM sign-off.
---

# agent-solidworks-flow Skill

## Core Architecture Rule (Dual-Track CAD)
- **Read / Audit / Dedup / Laser Profile**: Always prefer headless zero-license tools (`ole-index`, `audit-step`, `dedup-step`, `audit-dxf`) before opening SolidWorks GUI.
- **Parametric Edit / Modeling / Export**: Use STA COM (`--mode live`) or deterministic simulator (`--mode mock`), always wrapped by `AgentPolicyEngine` (`read_only` / `plan_only` / `assisted` / `autonomous`) and `NoFakeSuccessVerifier`.

## Quick Commands
```powershell
# 1. Detect local SolidWorks 2020-2026 COM & headless capabilities
uv run agent-sw env

# 2. Closed-file OLE2 index of a SolidWorks folder (zero SW license consumed)
uv run agent-sw ole-index "D:\CAD_Library"

# 3. Headless STEP duplicate detection & DXF laser cut audit
uv run agent-sw dedup-step "D:\STEP_Exports"
uv run agent-sw audit-dxf "D:\DXF_Laser\bracket.dxf"

# 4. Natural language -> verified parametric CAD + STEP/DXF + SolidWorks VBA + CadQuery + DFM
uv run agent-sw design --prompt "设计一块 220x140x12mm Q355B 安装底板，四角M12过孔，倒圆角R6" --part-name base_plate_v1 --out-dir "./out/base_plate"

# 5. Search curated SolidWorks COM API signatures before writing custom COM macros
uv run agent-sw api-docs "FeatureExtrusion2 units"

# 6. Start stdio MCP server for Claude / Cursor / Codex / Antigravity
uv run agent-sw mcp --mode mock
```
