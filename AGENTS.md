# AGENTS.md — agent-solidworks-flow

This repository is a clean-room open-source AI Agent platform for SolidWorks (2020-2026) and neutral CAD workflows (`STEP`/`DXF`).

## Core Engineering Guardrails
1. **Zero Mandatory Runtime Dependencies**: Core CLI, zero-dependency stdio MCP server, OLE closed-file indexer, STEP/DXF neutral auditor, parametric block compiler, DFM engine, and mock CAD simulator must run on pure Python 3.11+ stdlib. Windows COM live control optionally uses `pywin32`.
2. **Dual-Track CAD Separation**:
   - Read-heavy batch inspection, duplicate detection, laser DXF profiling, and metadata indexing run headless (`ole_indexer`, `neutral_audit`) without launching SolidWorks GUI.
   - Parametric modeling, feature updates, assembly mates, and drawing exports run via the dedicated STA COM worker (`com_worker` + `sw_backend`).
3. **No Fake Success**: Every write operation must be wrapped by policy gating (`AgentPolicyEngine`) and post-execution verification (`NoFakeSuccessVerifier`), checking rebuild errors and geometric/mass delta with automatic rollback on failure.
4. **Public Repo Cleanliness**: Never commit proprietary CAD binaries, internal hostnames/IPs, company-private drawings, or credentials. Always keep `tests/test_security_clean.py` passing.

## Verification Commands
```powershell
uv run ruff check src tests
uv run pytest -v
```
