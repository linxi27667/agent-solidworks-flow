# AGENTS.md — agent-solidworks-flow

This repository is a clean-room open-source AI Agent platform (`v0.2.0`) for SolidWorks (2020-2026), EDA-to-mechanical PCB enclosure bridging, and neutral CAD workflows (`STEP`/`DXF`).

## Core Engineering Guardrails
1. **Zero Mandatory Runtime Dependencies**: Core CLI, zero-dependency 27-tool stdio MCP server, OLE closed-file indexer, STEP/DXF/assembly/BOM neutral auditor, EDA-to-mechanical bridge, 10 parametric blocks, process-aware DFM engine, and mock CAD simulator must run on pure Python 3.11+ stdlib. Windows COM live control optionally uses `pywin32`.
2. **Dual-Track CAD Separation**:
   - Read-heavy batch inspection, duplicate detection, pairwise STEP AABB clearance, BOM consistency, laser DXF profiling, EDA enclosure compilation, and metadata indexing run headless (`ole_indexer`, `neutral_audit`, `eda_bridge`) without launching SolidWorks GUI.
   - Parametric modeling, feature updates, assembly mates, and drawing exports run via the dedicated STA COM worker (`com_worker` + `sw_backend`).
3. **No Fake Success**: Every write operation must be wrapped by policy gating (`AgentPolicyEngine`) and post-execution verification (`NoFakeSuccessVerifier`), checking rebuild errors and geometric/mass delta with automatic rollback on failure.
4. **Public Repo Cleanliness**: Never commit proprietary CAD binaries, internal hostnames/IPs, company-private drawings, or credentials. Always keep `tests/test_security_clean.py` passing.

## Verification Commands
```powershell
uv run ruff check src tests
uv run python -m pytest -v
```
