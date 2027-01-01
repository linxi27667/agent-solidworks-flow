# AGENTS.md — agent-solidworks-flow

This repository is a clean-room open-source AI Agent platform (`v0.5.0`) for SolidWorks (2020-2026), end-to-end EDA-to-2-part-enclosure assembly compilation, 1D Worst-Case/RSS/Modified-RSS tolerance stack-up analysis, ArUco photo-to-DXF contour extraction, structured reverse-engineering survey workflows, pre-modeling kinematic preflight, drawing PDF & freshness verification, hardened sheet-metal/laser quoting, and neutral CAD workflows (`STEP`/`DXF`).

## Core Engineering Guardrails
1. **Zero Mandatory Runtime Dependencies**: Core CLI, zero-dependency 38-tool stdio MCP server, end-to-end EDA 2-part enclosure assembly compiler (`eda_assembly.py`), 1D WC/RSS/Modified-RSS tolerance stack-up engine (`tolerance_stack.py`), OLE closed-file indexer, STEP/DXF/assembly/mate/BOM neutral auditors, ArUco stdlib geometry & SVG board generator, reverse-engineering survey & preflight verifiers, drawing freshness checker, sheet-metal/laser quoter, upstream watchlist validator, zero-CDN HTML+SVG signoff dossier generator, EDA-to-mechanical bridge, 10 parametric blocks, process-aware DFM engine, and mock CAD simulator must run on pure Python 3.11+ stdlib. Optional extras (`pywin32`, `opencv-contrib-python-headless`, `pillow`, `numpy`, `pymupdf`, `cadquery-ocp`) degrade gracefully when absent.
2. **Dual-Track CAD Separation**:
   - Read-heavy batch inspection, duplicate detection, ArUco contour extraction, survey table/STEP checks, preflight kinematics, drawing freshness/PDF verification, pairwise STEP AABB clearance, M2-M30 hole-mate alignment, BOM consistency, laser DXF profiling & quoting, sheet-metal bend/tonnage calculation, zero-CDN HTML+SVG showcase reports, EDA enclosure compilation, and upstream watchlist checks run headless without launching SolidWorks GUI.
   - Parametric modeling, feature updates, assembly mates, and drawing exports run via the dedicated STA COM worker (`com_worker` + `sw_backend`) with `AddToDB` snap-prevention and post-build geometry verification.
3. **No Fake Success**: Every write operation must be wrapped by policy gating (`AgentPolicyEngine`) and post-execution verification (`NoFakeSuccessVerifier`), checking rebuild errors, read errors, inertia/mass/bbox delta, and confirmed rollback on failure.
4. **Public Repo Cleanliness**: Never commit proprietary CAD binaries, internal hostnames/IPs, company-private drawings, or credentials. Always keep `tests/test_security_clean.py` passing.

## Verification Commands
```powershell
uv run ruff check .
uv run pytest -v
```
