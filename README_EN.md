# agent-solidworks-flow

**Unified AI Agent CLI & 36-Tool Zero-Dependency MCP Platform (v0.4.0) for SolidWorks 2020–2026, ArUco Photo-to-DXF, Reverse-Engineering Survey Validation, Pre-Modeling Kinematic Preflight, Drawing PDF Freshness Verification, Hardened Laser Quoting, EDA-to-Mechanical Enclosure Bridging, and Headless Neutral CAD (`STEP` / `DXF`).**

[中文文档](./README.md) · [Interactive Showcase (GitHub Pages)](https://linxi27667.github.io/agent-solidworks-flow/)

## Key Capabilities (v0.4.0)

1. **STA COM Worker + `AddToDB` Snap-Guard & Post-Build Verification (`com_worker.py`, `sw_backend.py`)**: Dedicated Single-Threaded Apartment COM worker with modal timeout protection (`DIALOG_BLOCKING`), `AddToDB=True` / `DisplayWhenAdded=False` sketch snap-prevention, post-build bounding-box & volume verification, linear-dimension type guards, and STA re-entrancy deadlock protection.
2. **Hardened No-Fake-Success Verification & Confirmed Rollback (`verifier.py`, `protocol.py`)**: Every mutation runs inside a single SolidWorks Undo block, diffs volume, surface area, centroid, bounding box, and principal moments of inertia, blocks on `read_errors` or active-document switches, and verifies rollback actually restored prior model state.
3. **ArUco-Calibrated Photo-to-DXF (`aruco_to_dxf.py`)**: Pure-stdlib 1:1 mm `DICT_4X4_50` A4/A3 SVG calibration boards, 8x8 DLT homography solver, RDP contour simplification, Kasa least-squares circle fitting, and 1:1 mm `CUT_OUTER`/`CUT_HOLES` DXF output, with optional OpenCV/PIL raster photo rectification.
4. **Structured Reverse-Engineering / Survey Modeling (`survey.py`)**: Workspace scaffolding (`init_survey_project`), declarative `dimensions.csv` validation, `DimensionTable` lockout on `obsolete`/`pending` IDs, 3-pass field measurement import with repeatability spread alerts, dual-transcription CSV diffing, and independent STEP solid verification (`regex` stdlib or optional OpenCASCADE `ocp`).
5. **Pre-Modeling Geometric & Kinematic Preflight (`preflight.py`)**: Millisecond zero-dependency checks before opening SolidWorks covering dimension-table integrity, slot/mating clearances, fillet/shell/hole/ISO M2–M30 fastener limits, and 2D scissor/linkage multi-angle stroke, leveling, and anti-collision closure.
6. **Drawing PDF Readback & Delivery Freshness Gates (`drawing_verify.py`)**: SHA-256 freshness manifests preventing stale deliverables plus drawing PDF readback checks for empty pages, garbled text, required/forbidden tokens, and dimension-table cross-verification (optional `pymupdf` or mockable extractor).
7. **Sheet-Metal Kinematics & Hardened Laser Quoting (`sheet_metal.py`, `quote_basis.py`)**: Exact K-factor `BA`/`BD`/`OSSB`, press-brake tonnage, `0.7*V` minimum flange gate, rate provenance (`purchase`, `supplier_quote`, `standard_cost`, `placeholder`), quantity breaks, and hardened fallback rules downgrading missing outer frames, abnormal drawing-to-model mass ratios (`2.5x–5x` multi-part warning, `>5x` nested-sheet rejection), or failed part-property reads to unconfirmed `placeholder`.
8. **Closed-File OLE2 Indexer & Headless STEP/DXF/Mate/BOM Auditors (`ole_indexer.py`, `neutral_audit.py`, `assembly_audit.py`)**: Zero-license `.SLDPRT/.SLDASM/.SLDDRW` library indexing, ISO-10303-21 STEP parsing with translation/rotation-invariant hole-pattern signatures, pairwise AABB clearance checks, ISO M2–M30 hole-mate concentricity checks, and BOM consistency audits.
9. **EDA-to-Mechanical Bridge, Process-Aware DFM & Zero-CDN HTML+SVG Reports (`eda_bridge.py`, `dfm_audit.py`, `showcase.py`, `blocks.py`)**: Compiles PCB JSON into validated enclosures, audits 4 manufacturing processes (`general`, `sheet_metal`, `cnc`, `fdm_3d`), provides 10 parametric blocks, and renders self-contained Swiss-engineering HTML+SVG reports.
10. **Open-Source CAD Upstream Tracker (`upstream_tracker.py`, `data/upstream_watchlist.json`) & 36-Tool Stdio MCP (`mcp_server.py`)**: Validates permissive SPDX license allowlists and local targets offline (with optional read-only GitHub HEAD inspection), exposed alongside 35 other tools over UTF-8 JSON-RPC 2.0 stdio MCP.

## Quick Start

```bash
uv run agent-sw env
uv run agent-sw aruco-dxf board --paper a4 --out-dir ./out/aruco
uv run agent-sw aruco-dxf from-json ./contours.json --out-dxf ./out/part.dxf
uv run agent-sw survey init ./survey_job
uv run agent-sw survey check-table ./survey_job/dimensions.csv
uv run agent-sw preflight ./preflight_spec.json
uv run agent-sw freshness-check ./out/part.step ./out/part.pdf --save-manifest ./out/manifest.json
uv run agent-sw design --prompt "220x140x12mm Q355B mounting plate with M12 holes and R6 fillets" --out-dir ./out/demo
uv run agent-sw laser-quote ./out/demo/compiled_part_v1.dxf --material Q355B --thickness-mm 12 --rate-sheet ./rates.json
uv run agent-sw showcase --block din_rail_bracket --out ./out/report.html
uv run agent-sw upstream-check
uv run agent-sw mcp --mode mock
```

## Development & Testing

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest -v
```

## License

MIT
