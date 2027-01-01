---
name: agent-solidworks-flow
description: Unified AI Agent CLI & 38-tool MCP skill (v0.5.0) for SolidWorks 2020-2026 parametric modeling (AddToDB snap-guard + No-Fake-Success rollback), end-to-end EDA-to-2-part-enclosure assembly compilation (`eda-assembly`), 1D Worst-Case/RSS/Modified-RSS tolerance stack-up (`tolerance-stack`), ArUco photo-to-DXF, reverse-engineering survey validation, pre-modeling kinematic preflight, drawing PDF & freshness verification, hardened sheet-metal/laser quoting, hole-mate alignment (M2-M30), zero-CDN HTML+SVG signoff dossiers, closed-file OLE indexing, STEP/DXF/assembly/BOM auditing, and process-aware DFM sign-off.
---

# agent-solidworks-flow Skill (v0.5.0)

## Core Architecture Rule (Dual-Track CAD)
- **Headless Zero-License Track**: Always prefer zero-license tools (`eda-assembly`, `tolerance-stack`, `ole-index`, `audit-step`, `dedup-step`, `audit-dxf`, `audit-clearance`, `audit-mates`, `audit-bom`, `aruco-dxf`, `survey`, `preflight`, `drawing-verify`, `freshness-check`, `sheet-metal-calc`, `laser-quote`, `showcase`, `eda-enclosure`, `dfm-audit`, `upstream-check`) before opening SolidWorks GUI.
- **Guarded STA COM Track**: Parametric edits, feature modeling, and CAD exports run via `--mode live` or `--mode mock`, protected by `AgentPolicyEngine`, `AddToDB` sketch snap-prevention, post-build bbox/volume checks, and `NoFakeSuccessVerifier` with confirmed undo rollback.

## Quick Commands
```powershell
# 1. Detect local SolidWorks 2020-2026 COM & headless capabilities
uv run agent-sw env

# 2. ArUco calibration board (1:1 mm SVG + optional PNG/PDF) & contour-to-DXF
uv run agent-sw aruco-dxf board --paper a4 --out-dir "./out/aruco"
uv run agent-sw aruco-dxf from-json "./contours.json" --out-dxf "./out/part.dxf"

# 3. Reverse-engineering survey workspace, dimensions.csv check, form merge & STEP verification
uv run agent-sw survey init "./survey_job"
uv run agent-sw survey check-table "./survey_job/dimensions.csv"
uv run agent-sw survey import-form "./round1.csv" "./survey_job/dimensions.csv" --apply
uv run agent-sw survey verify-step "./part.step" "./survey_job/dimensions.csv" "./checklist.csv"

# 4. Pre-modeling kinematic/clearance/feature preflight & drawing freshness/PDF gates
uv run agent-sw preflight "./preflight_spec.json"
uv run agent-sw freshness-check "./out/part.step" "./out/part.pdf" --save-manifest "./out/manifest.json"
uv run agent-sw drawing-verify "./out/part.pdf" --require-token "PART-101" --forbid-token "APPROVED"

# 5. Sheet-metal bend math / tonnage & hardened laser quote (sourced rate sheet + fallback guards)
uv run agent-sw sheet-metal-calc --thickness-mm 3 --material Q355B --legs-mm 50 100 50 --bend-length-mm 250
uv run agent-sw laser-quote "D:\DXF_Laser\bracket.dxf" --material Q355B --thickness-mm 3 --rate-sheet "./rates.json"

# 6. End-to-end EDA 2-part enclosure assembly compiler, 1D tolerance stack-up, headless audits & upstream watchlist
uv run agent-sw eda-assembly "D:\EDA\board.json" --assembly-name ctrl_box_v1 --style sheet_metal_2pc --material 5052-H32 --thickness-mm 1.5 --out-dir "./out/ctrl_assy"
uv run agent-sw tolerance-stack "D:\Tol\loops.json" --criterion worst_case --out-html "./out/tol_report.html"
uv run agent-sw ole-index "D:\CAD_Library"
uv run agent-sw dedup-step "D:\STEP_Exports"
uv run agent-sw audit-clearance "D:\STEP_Exports\part_a.step" "D:\STEP_Exports\part_b.step" --min-clearance-mm 0.5
uv run agent-sw audit-mates "D:\Mates\pcb_vs_enclosure.json" --tolerance-mm 0.15
uv run agent-sw eda-enclosure "D:\EDA\board.json" --part-name ctrl_box_v1 --out-dir "./out/ctrl_box"
uv run agent-sw dfm-audit --block din_rail_bracket --process sheet_metal
uv run agent-sw showcase --block din_rail_bracket --out "./out/din_rail_report.html"
uv run agent-sw upstream-check

# 7. Start 38-tool UTF-8 stdio MCP server
uv run agent-sw mcp --mode mock
```
