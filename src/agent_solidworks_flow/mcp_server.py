"""Zero-dependency JSON-RPC 2.0 stdio MCP Server for `agent-solidworks-flow` (38 tools).

Supports Claude Desktop, Claude Code, Cursor, Codex, and Antigravity without external MCP SDK deps.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .aruco_to_dxf import contours_to_dxf, extract_contour_to_dxf, generate_calibration_board
from .assembly_audit import audit_mate_alignment
from .blocks import instantiate_block, list_blocks
from .dfm_audit import VALID_DFM_PROCESSES, audit_model_dfm
from .drawing_verify import check_delivery_freshness, verify_drawing_pdf
from .eda_assembly import VALID_ENCLOSURE_STYLES, compile_eda_assembly
from .eda_bridge import compile_eda_enclosure
from .env_detect import detect_host_env
from .intent_compiler import compile_cad_from_prompt
from .knowledge import search_api_knowledge
from .neutral_audit import (
    audit_assembly_clearance,
    audit_bom_consistency,
    audit_dxf_file,
    audit_step_file,
    dedup_step_directory,
)
from .ole_indexer import index_cad_directory, inspect_sw_file_closed
from .policy import ActionClass, AgentPolicyEngine, TrustTier
from .preflight import run_modeling_preflight
from .runner import run_batch_steps
from .sheet_metal import calculate_sheet_metal_bend, estimate_laser_quote
from .showcase import generate_mechanical_showcase
from .survey import (
    check_dimension_table,
    check_step_against_table,
    compare_measurement_csvs,
    import_survey_measurements,
    init_survey_project,
    summarize_step_solids,
)
from .sw_backend import SolidWorksBackend, create_backend
from .tolerance_stack import VALID_PASS_CRITERIA, analyze_tolerance_stack
from .upstream_tracker import check_upstream_watchlist
from .verifier import NoFakeSuccessVerifier

TOOLS: list[dict[str, Any]] = [
    {
        "name": "sw_detect_env",
        "description": "Detect local SolidWorks 2020-2026 installs, COM ProgIDs, pywin32, and headless CAD capabilities.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sw_connect",
        "description": "Connect to live SolidWorks COM session or deterministic mock CAD simulator.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["mock", "live"], "default": "mock"},
                "launch_if_closed": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "sw_set_policy",
        "description": "Configure AgentPolicyEngine trust tier (read_only, plan_only, assisted, autonomous) and protected dirs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tier": {"type": "string", "enum": ["read_only", "plan_only", "assisted", "autonomous"]},
                "protected_directories": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["tier"],
        },
    },
    {
        "name": "sw_new_part",
        "description": "Create a new parametric SolidWorks part with material and part number metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "Part1"},
                "material": {"type": "string", "default": "Q235B"},
            },
        },
    },
    {
        "name": "sw_open_doc",
        "description": "Open an existing .SLDPRT/.SLDASM/.SLDDRW document silently (defaults to read_only=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "read_only": {"type": "boolean", "default": True},
            },
            "required": ["path"],
        },
    },
    {
        "name": "sw_get_snapshot",
        "description": "Read active document feature tree, named dimensions, custom properties, mass properties, and What's Wrong errors.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sw_extrude_box",
        "description": "Create a verified rectangular boss-extrude feature with No-Fake-Success mass/bbox verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "BasePlate"},
                "length_mm": {"type": "number"},
                "width_mm": {"type": "number"},
                "thickness_mm": {"type": "number"},
                "sketch_plane": {"type": "string", "default": "Front Plane"},
            },
            "required": ["length_mm", "width_mm", "thickness_mm"],
        },
    },
    {
        "name": "sw_extrude_cylinder",
        "description": "Create a verified cylindrical/ring boss-extrude feature (OD, optional ID, height).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "CylinderBody"},
                "outer_diameter_mm": {"type": "number"},
                "height_mm": {"type": "number"},
                "inner_diameter_mm": {"type": "number", "default": 0.0},
            },
            "required": ["outer_diameter_mm", "height_mm"],
        },
    },
    {
        "name": "sw_add_hole_pattern",
        "description": "Cut verified circular holes at (x, y) millimeter coordinates with automatic rollback on invalid cut.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "HolePattern1"},
                "diameter_mm": {"type": "number"},
                "depth_mm": {"type": "number"},
                "positions_mm": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                },
                "through_all": {"type": "boolean", "default": True},
            },
            "required": ["diameter_mm", "depth_mm", "positions_mm"],
        },
    },
    {
        "name": "sw_add_fillet",
        "description": "Apply verified edge fillet by geometric query with auto-rollback if radius exceeds span.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "CornerFillet"},
                "radius_mm": {"type": "number"},
                "edge_query": {"type": "string", "default": "outer_vertical"},
            },
            "required": ["radius_mm"],
        },
    },
    {
        "name": "sw_add_sheet_metal_flange",
        "description": "Add a verified sheet-metal edge flange with K-factor and bend radius constraints.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "EdgeFlange1"},
                "flange_length_mm": {"type": "number"},
                "thickness_mm": {"type": "number"},
                "bend_radius_mm": {"type": "number"},
                "angle_deg": {"type": "number", "default": 90.0},
                "k_factor": {"type": "number", "default": 0.44},
            },
            "required": ["flange_length_mm", "thickness_mm", "bend_radius_mm"],
        },
    },
    {
        "name": "sw_set_dimension",
        "description": "Parametrically update a named driving dimension (e.g., length@BasePlate) and verify rebuild.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dim_name": {"type": "string"},
                "value_mm": {"type": "number"},
            },
            "required": ["dim_name", "value_mm"],
        },
    },
    {
        "name": "sw_set_custom_properties",
        "description": "Update SolidWorks custom metadata properties (Material, PartNo, Thickness, etc.).",
        "inputSchema": {
            "type": "object",
            "properties": {"properties": {"type": "object"}},
            "required": ["properties"],
        },
    },
    {
        "name": "sw_check_interference",
        "description": "Run interference detection and rebuild error diagnostics on the active model.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sw_dfm_audit",
        "description": "Run process-aware mechanical DFM & metadata compliance rules (rebuild errors, metadata, wall thickness, sheet metal, CNC, fasteners).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "min_wall_thickness_mm": {"type": "number", "default": 1.5},
                "process": {
                    "type": "string",
                    "enum": list(VALID_DFM_PROCESSES),
                    "default": "general",
                },
            },
        },
    },
    {
        "name": "sw_export",
        "description": "Export active model to neutral format (STEP, DXF, PDF, STL).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {"type": "string"},
                "fmt": {"type": "string"},
            },
            "required": ["output_path"],
        },
    },
    {
        "name": "sw_capture_viewport",
        "description": "Capture an isometric/orthographic viewport image for multimodal visual inspection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {"type": "string"},
                "view": {"type": "string", "default": "Isometric"},
            },
            "required": ["output_path"],
        },
    },
    {
        "name": "sw_ole_index",
        "description": "Closed-file OLE2 indexer: scan a directory of .SLDPRT/.SLDASM/.SLDDRW without launching SolidWorks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root_dir": {"type": "string"},
                "recursive": {"type": "boolean", "default": True},
            },
            "required": ["root_dir"],
        },
    },
    {
        "name": "sw_audit_step",
        "description": "Headless ISO-10303-21 STEP parser: extract schema, B-Rep counts, bounding box, and geometry fingerprint.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "sw_dedup_step",
        "description": "Scan a directory of STEP files to detect geometrically identical duplicate part numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root_dir": {"type": "string"},
                "recursive": {"type": "boolean", "default": True},
            },
            "required": ["root_dir"],
        },
    },
    {
        "name": "sw_audit_dxf",
        "description": "Headless DXF parser: extract 2D sheet bbox, total laser cut length, pierce count, and hole diameters.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "sw_blocks_list",
        "description": "List all parametric mechanical component templates (plate, flange, L-bracket, gusset, clevis, collar, etc.).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sw_design_prompt",
        "description": "Compile a natural language mechanical prompt into verified parametric CAD model, DFM report, STEP/DXF, VBA macro, and CadQuery script.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "part_name": {"type": "string", "default": "compiled_part_v1"},
                "out_dir": {"type": "string"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "sw_api_docs",
        "description": "Search curated SolidWorks 2020-2026 COM API signatures, unit rules, and gotchas to prevent hallucinations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "sw_compile_eda_enclosure",
        "description": "Parse agent-eda-flow PCB geometry JSON, validate enclosure/standoff/lid/boss/fastener clearances, and compile batch steps, VBA macro, CadQuery script, and DXF cutout drawing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "eda_spec": {
                    "type": "object",
                    "description": "PCB board geometry JSON (board_mm/outline_mm, mounting_holes_mm, tall_components_mm, edge_connectors_mm, pcb_thickness_mm).",
                },
                "enclosure_params": {
                    "type": "object",
                    "description": "Optional enclosure clearance/thickness overrides.",
                },
                "part_name": {"type": "string", "default": "pcb_enclosure_v1"},
                "out_dir": {"type": "string"},
                "strict": {"type": "boolean", "default": False},
            },
            "required": ["eda_spec"],
        },
    },
    {
        "name": "sw_audit_assembly_clearance",
        "description": "Offline pairwise STEP AABB interference and clearance check across multiple STEP part files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_paths": {"type": "array", "items": {"type": "string"}},
                "min_clearance_mm": {"type": "number", "default": 0.5},
            },
            "required": ["step_paths"],
        },
    },
    {
        "name": "sw_audit_bom_consistency",
        "description": "Audit BOM rows for missing required fields, conflicting duplicate PartNo Material/description, and invalid Qty <= 0.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bom_rows": {"type": "array", "items": {"type": "object"}},
                "required_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["PartNo", "Material", "Qty"],
                },
            },
            "required": ["bom_rows"],
        },
    },
    {
        "name": "sw_sheet_metal_calc",
        "description": (
            "Calculate sheet-metal K-factor BA/BD/OSSB, multi-bend flat length, press-brake tonnage, "
            "V-die min flange gate, and optional DXF laser cutting time & cost quote."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "thickness_mm": {"type": "number"},
                "material": {"type": "string", "default": "Q235B"},
                "inside_radius_mm": {"type": "number"},
                "angle_deg": {"type": "number", "default": 90.0},
                "k_factor": {"type": "number"},
                "bend_length_mm": {"type": "number", "default": 100.0},
                "v_die_mm": {"type": "number"},
                "legs_mm": {"type": "array", "items": {"type": "number"}},
                "bends": {"type": "array", "items": {"type": "object"}},
                "flange_lengths_mm": {"type": "array", "items": {"type": "number"}},
                "dxf_path": {"type": "string"},
                "dxf_metrics": {"type": "object"},
                "cut_length_mm": {"type": "number"},
                "pierces": {"type": "integer"},
                "width_mm": {"type": "number"},
                "height_mm": {"type": "number"},
                "quantity": {"type": "integer", "default": 1},
                "hourly_rate": {"type": "number"},
                "rate_sheet": {"type": ["object", "string"]},
                "part_props": {"type": ["object", "string"]},
                "quantities": {"type": "array", "items": {"type": "integer"}},
                "currency": {"type": "string", "default": "CNY"},
            },
            "required": ["thickness_mm"],
        },
    },
    {
        "name": "sw_audit_mate_alignment",
        "description": (
            "Match mounting holes between two mating parts, verify concentricity offset <= tolerance_mm, "
            "and check hole diameter / metric fastener compatibility."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_a_holes": {"type": "array"},
                "part_b_holes": {"type": "array"},
                "tolerance_mm": {"type": "number", "default": 0.15},
            },
            "required": ["part_a_holes", "part_b_holes"],
        },
    },
    {
        "name": "sw_generate_showcase",
        "description": (
            "Generate a zero-CDN self-contained single-file HTML+SVG Swiss-engineering report with multi-view SVG, "
            "mass/bbox/DFM scorecard, EDA clearance summary, sheet-metal/laser table, and BOM table."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "default": "Mechanical Engineering Verification Report"},
                "part_name": {"type": "string"},
                "out_path": {"type": "string"},
                "include_active_snapshot": {"type": "boolean", "default": True},
                "snapshot": {"type": "object"},
                "dfm_report": {"type": "object"},
                "eda_result": {"type": "object"},
                "sheet_metal_report": {"type": "object"},
                "laser_quote": {"type": "object"},
                "mate_audit": {"type": "object"},
                "clearance_audit": {"type": "object"},
                "bom_rows": {"type": "array", "items": {"type": "object"}},
                "bom_audit": {"type": "object"},
                "tolerance_stack": {"type": "object"},
                "assembly_result": {"type": "object"},
            },
        },
    },
    {
        "name": "sw_aruco_to_dxf",
        "description": (
            "Generate a 1:1 mm ArUco (DICT_4X4_50) A4/A3 calibration board (SVG + optional PNG/PDF), "
            "convert calibrated pixel/mm contours into 1:1 mm DXF (pure stdlib), or rectify a photo with optional OpenCV."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["board", "contours_to_dxf", "extract"], "default": "board"},
                "paper": {"type": "string", "enum": ["a4", "a3"], "default": "a4"},
                "out_dir": {"type": "string"},
                "out_dxf": {"type": "string"},
                "image_path": {"type": "string"},
                "preview_path": {"type": "string"},
                "outer_contour": {"type": "array"},
                "hole_contours": {"type": "array"},
                "marker_px_by_id": {"type": "object"},
                "simplify_mm": {"type": "number", "default": 0.25},
                "dpi": {"type": "integer", "default": 300},
            },
            "required": ["action"],
        },
    },
    {
        "name": "sw_survey_validate",
        "description": (
            "Structured reverse-engineering / survey workflow: scaffold workspace (`init`), validate "
            "`dimensions.csv` (`check_table`), merge field measurement form (`import_form`), diff two CSVs "
            "(`compare_csv`), or independently verify/summarize STEP solids (`verify_step`, `summarize_step`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["init", "check_table", "import_form", "compare_csv", "verify_step", "summarize_step"],
                    "default": "check_table",
                },
                "root": {"type": "string"},
                "table_csv": {"type": "string"},
                "table_rows": {"type": "array", "items": {"type": "object"}},
                "form_csv": {"type": "string"},
                "apply": {"type": "boolean", "default": False},
                "review_diff_threshold_mm": {"type": "number", "default": 1.0},
                "repeat_spread_tol_mm": {"type": "number", "default": 0.5},
                "csv_a": {"type": "string"},
                "csv_b": {"type": "string"},
                "step_path": {"type": "string"},
                "checklist_csv": {"type": "string"},
                "tolerance_mm": {"type": "number", "default": 0.05},
                "backend": {"type": "string", "enum": ["auto", "regex", "ocp"], "default": "auto"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "sw_modeling_preflight",
        "description": (
            "Run zero-dependency pre-modeling clearance, feature limit (fillet/shell/hole/M2-M30 fastener), "
            "dimension-table, and 2D scissor/linkage kinematic closure preflight verification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "object", "description": "Inline preflight specification object"},
                "spec_path": {"type": "string", "description": "Path to preflight JSON file"},
            },
        },
    },
    {
        "name": "sw_verify_drawing_pdf",
        "description": (
            "Read back an exported drawing PDF and verify SHA-256 freshness, non-empty pages, "
            "garbled text absence, required/forbidden tokens, and dimension-table cross-checks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_path": {"type": "string"},
                "required_tokens": {"type": "array", "items": {"type": "string"}},
                "forbidden_tokens": {"type": "array", "items": {"type": "string"}},
                "table_csv": {"type": "string"},
                "required_dim_ids": {"type": "array", "items": {"type": "string"}},
                "previous_sha256": {"type": "string"},
            },
            "required": ["pdf_path"],
        },
    },
    {
        "name": "sw_check_delivery_freshness",
        "description": "Verify deliverable files exist, are non-empty, and changed relative to baseline SHA-256 digests.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "baseline_hashes": {"type": "object"},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "sw_check_upstream_watchlist",
        "description": "Validate open-source CAD upstream watchlist (license allowlist & local targets) and optionally check GitHub commits.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watchlist_path": {"type": "string"},
                "repo_root": {"type": "string"},
                "offline": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "sw_tolerance_stack",
        "description": (
            "Run 1D Worst-Case, RSS (3-sigma), and Modified-RSS (Bender) mechanical tolerance stack-up analysis "
            "with asymmetric mean shift, ISO 2768-1 / shop-floor presets, Cpk/PPM yield estimation, "
            "variance Pareto contributor ranking, and optional zero-CDN HTML+SVG report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": ["object", "array"], "description": "Inline tolerance stack spec object or list of loops"},
                "spec_path": {"type": "string", "description": "Path to tolerance stack JSON file"},
                "pass_criterion": {
                    "type": "string",
                    "enum": list(VALID_PASS_CRITERIA),
                    "default": "worst_case",
                },
                "sigma_level": {"type": "number", "default": 3.0},
                "bender_factor": {"type": "number", "default": 1.5},
                "out_html": {"type": "string"},
            },
        },
    },
    {
        "name": "sw_compile_eda_assembly",
        "description": (
            "End-to-end EDA-to-2-part-enclosure assembly compiler: generates matched Base Tray + Top Lid, "
            "true unfolded Base & Lid flat-pattern DXFs, CadQuery assembly script, SolidWorks VBA, hardware BOM, "
            "6-gate closed-loop verification (clearances, dual mates, DFM, sheet-metal/laser quote, 1D WC/RSS "
            "tolerance stack-up, BOM), and zero-CDN HTML+SVG engineering signoff dossier."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "eda_spec": {"type": "object", "description": "PCB board geometry JSON"},
                "assembly_name": {"type": "string", "default": "pcb_enclosure_assy_v1"},
                "enclosure_style": {
                    "type": "string",
                    "enum": list(VALID_ENCLOSURE_STYLES),
                    "default": "sheet_metal_2pc",
                },
                "material": {"type": "string"},
                "sheet_thickness_mm": {"type": "number"},
                "enclosure_params": {"type": "object"},
                "lid_params": {"type": "object"},
                "tolerance_preset": {"type": "string"},
                "tolerance_overrides": {"type": "object"},
                "tolerance_criterion": {
                    "type": "string",
                    "enum": list(VALID_PASS_CRITERIA),
                    "default": "rss",
                },
                "mate_tolerance_mm": {"type": "number", "default": 0.15},
                "rate_sheet": {"type": ["object", "string"]},
                "quantity": {"type": "integer", "default": 1},
                "currency": {"type": "string", "default": "CNY"},
                "out_dir": {"type": "string"},
                "strict": {"type": "boolean", "default": False},
            },
            "required": ["eda_spec"],
        },
    },
]


class SolidWorksMcpRuntime:
    """Stateful MCP tool dispatcher sharing one SolidWorks backend session and policy engine."""

    def __init__(self, *, mode: str = "mock") -> None:
        self.backend: SolidWorksBackend = create_backend(mode=mode)
        self.policy = AgentPolicyEngine(tier=TrustTier.ASSISTED)

    def _check_policy(self, name: str, a_class: ActionClass, target_path: str | None = None) -> None:
        decision = self.policy.evaluate(name, a_class, target_path=target_path)
        if not decision.allowed:
            raise PermissionError(decision.reason)

    def dispatch(self, tool_name: str, args: dict[str, Any]) -> Any:
        if tool_name == "sw_detect_env":
            return detect_host_env()
        if tool_name == "sw_connect":
            mode = str(args.get("mode", "mock"))
            self.backend = create_backend(mode=mode)
            return self.backend.connect(launch_if_closed=bool(args.get("launch_if_closed", False)))
        if tool_name == "sw_set_policy":
            self.policy.tier = TrustTier(str(args["tier"]))
            if "protected_directories" in args:
                self.policy.protected_directories = [str(p) for p in args["protected_directories"]]
            return {"tier": self.policy.tier.value, "protected_directories": self.policy.protected_directories}
        if tool_name == "sw_new_part":
            self._check_policy(tool_name, ActionClass.MODEL_MUTATION)
            return self.backend.new_part(
                name=str(args.get("name", "Part1")),
                material=str(args.get("material", "Q235B")),
            ).to_dict()
        if tool_name == "sw_open_doc":
            return self.backend.open_document(
                str(args["path"]), read_only=bool(args.get("read_only", True))
            ).to_dict()
        if tool_name == "sw_get_snapshot":
            return self.backend.get_snapshot().to_dict()
        if tool_name in (
            "sw_extrude_box",
            "sw_extrude_cylinder",
            "sw_add_hole_pattern",
            "sw_add_fillet",
            "sw_add_sheet_metal_flange",
            "sw_set_dimension",
            "sw_set_custom_properties",
        ):
            self._check_policy(tool_name, ActionClass.MODEL_MUTATION)
            verifier = NoFakeSuccessVerifier(self.backend)
            method_name = tool_name.removeprefix("sw_")
            method = getattr(self.backend, method_name)
            call_args = dict(args)
            if method_name == "add_hole_pattern":
                call_args["positions_mm"] = [(float(p[0]), float(p[1])) for p in call_args["positions_mm"]]
            return verifier.execute_verified(
                label=tool_name,
                mutate_fn=lambda: method(**call_args),
                expect_geometry_change=(method_name != "set_custom_properties"),
                auto_rollback=True,
            )
        if tool_name == "sw_check_interference":
            return self.backend.check_interference()
        if tool_name == "sw_dfm_audit":
            return audit_model_dfm(
                self.backend.get_snapshot(),
                min_wall_thickness_mm=float(args.get("min_wall_thickness_mm", 1.5)),
                process=str(args.get("process", "general")),
            )
        if tool_name == "sw_export":
            self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(args["output_path"]))
            return self.backend.export_file(str(args["output_path"]), fmt=args.get("fmt"))
        if tool_name == "sw_capture_viewport":
            self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(args["output_path"]))
            return self.backend.capture_viewport(
                str(args["output_path"]), view=str(args.get("view", "Isometric"))
            )
        if tool_name == "sw_ole_index":
            target = Path(str(args["root_dir"]))
            if target.is_file():
                return inspect_sw_file_closed(target)
            return index_cad_directory(target, recursive=bool(args.get("recursive", True)))
        if tool_name == "sw_audit_step":
            return audit_step_file(str(args["path"]))
        if tool_name == "sw_dedup_step":
            return dedup_step_directory(str(args["root_dir"]), recursive=bool(args.get("recursive", True)))
        if tool_name == "sw_audit_dxf":
            return audit_dxf_file(str(args["path"]))
        if tool_name == "sw_blocks_list":
            return {"blocks": list_blocks()}
        if tool_name == "sw_design_prompt":
            return compile_cad_from_prompt(
                str(args["prompt"]),
                part_name=str(args.get("part_name", "compiled_part_v1")),
                out_dir=args.get("out_dir"),
            )
        if tool_name == "sw_api_docs":
            return {"entries": search_api_knowledge(str(args.get("query", "")), limit=int(args.get("limit", 6)))}
        if tool_name == "sw_compile_eda_enclosure":
            out_dir = args.get("out_dir")
            if out_dir:
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(out_dir))
            eda_raw = args["eda_spec"]
            return compile_eda_enclosure(
                eda_raw,
                enclosure_params=args.get("enclosure_params"),
                part_name=str(args.get("part_name", "pcb_enclosure_v1")),
                out_dir=out_dir,
                strict=bool(args.get("strict", False)),
            )
        if tool_name == "sw_audit_assembly_clearance":
            return audit_assembly_clearance(
                list(args["step_paths"]),
                min_clearance_mm=float(args.get("min_clearance_mm", 0.5)),
            )
        if tool_name == "sw_audit_bom_consistency":
            req_fields = tuple(str(f) for f in args.get("required_fields", ("PartNo", "Material", "Qty")))
            return audit_bom_consistency(
                list(args["bom_rows"]),
                required_fields=req_fields,
            )
        if tool_name == "sw_sheet_metal_calc":
            sm_res = calculate_sheet_metal_bend(
                thickness_mm=float(args["thickness_mm"]),
                material=str(args.get("material", "Q235B")),
                inside_radius_mm=args.get("inside_radius_mm"),
                angle_deg=float(args.get("angle_deg", 90.0)),
                k_factor=args.get("k_factor"),
                bend_length_mm=float(args.get("bend_length_mm", 100.0)),
                v_die_mm=args.get("v_die_mm"),
                legs_mm=args.get("legs_mm"),
                bends=args.get("bends"),
                flange_lengths_mm=args.get("flange_lengths_mm"),
            )
            if any(k in args and args[k] is not None for k in ("dxf_path", "dxf_metrics", "cut_length_mm")):
                sm_res["laser_quote"] = estimate_laser_quote(
                    dxf_metrics=args.get("dxf_metrics"),
                    dxf_path=args.get("dxf_path"),
                    cut_length_mm=args.get("cut_length_mm"),
                    pierces=args.get("pierces"),
                    width_mm=args.get("width_mm"),
                    height_mm=args.get("height_mm"),
                    material=str(args.get("material", "Q235B")),
                    thickness_mm=float(args["thickness_mm"]),
                    quantity=int(args.get("quantity", 1)),
                    machine_hourly_rate=args.get("hourly_rate"),
                    rate_sheet=args.get("rate_sheet"),
                    part_props=args.get("part_props"),
                    quantities=args.get("quantities"),
                    currency=str(args.get("currency", "CNY")),
                )
            return sm_res
        if tool_name == "sw_audit_mate_alignment":
            return audit_mate_alignment(
                list(args["part_a_holes"]),
                list(args["part_b_holes"]),
                tolerance_mm=float(args.get("tolerance_mm", 0.15)),
            )
        if tool_name == "sw_generate_showcase":
            out_path = args.get("out_path")
            if out_path:
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(out_path))
            snap_arg = args.get("snapshot")
            dfm_arg = args.get("dfm_report")
            eda_arg = args.get("eda_result")
            if snap_arg is None and eda_arg is None and bool(args.get("include_active_snapshot", True)):
                active_snap = self.backend.get_snapshot()
                if active_snap.feature_count > 0:
                    snap_arg = active_snap.to_dict()
                    if dfm_arg is None:
                        dfm_arg = audit_model_dfm(active_snap)
            res_show = generate_mechanical_showcase(
                title=str(args.get("title", "Mechanical Engineering Verification Report")),
                part_name=args.get("part_name"),
                snapshot=snap_arg,
                dfm_report=dfm_arg,
                eda_result=eda_arg,
                sheet_metal_report=args.get("sheet_metal_report"),
                laser_quote=args.get("laser_quote"),
                mate_audit=args.get("mate_audit"),
                clearance_audit=args.get("clearance_audit"),
                bom_rows=args.get("bom_rows"),
                bom_audit=args.get("bom_audit"),
                tolerance_stack=args.get("tolerance_stack"),
                assembly_result=args.get("assembly_result"),
                out_path=out_path,
            )
            if out_path:
                res_show = {k: v for k, v in res_show.items() if k != "html"}
            return res_show
        if tool_name == "sw_aruco_to_dxf":
            action = str(args.get("action", "board"))
            paper = str(args.get("paper", "a4"))
            if action == "board":
                out_dir = str(args["out_dir"])
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=out_dir)
                return generate_calibration_board(out_dir, paper=paper, dpi=int(args.get("dpi", 300)))
            if action == "contours_to_dxf":
                out_dxf = str(args["out_dxf"])
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=out_dxf)
                return contours_to_dxf(
                    args["outer_contour"],
                    args.get("hole_contours", ()),
                    out_dxf,
                    marker_px_by_id=args.get("marker_px_by_id"),
                    paper=paper,
                    simplify_mm=float(args.get("simplify_mm", 0.25)),
                )
            if action == "extract":
                out_dxf = str(args["out_dxf"])
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=out_dxf)
                return extract_contour_to_dxf(
                    str(args["image_path"]),
                    out_dxf,
                    paper=paper,
                    simplify_mm=float(args.get("simplify_mm", 0.25)),
                    preview_path=args.get("preview_path"),
                )
            raise ValueError(f"Unsupported sw_aruco_to_dxf action: {action!r}")
        if tool_name == "sw_survey_validate":
            action = str(args.get("action", "check_table"))
            if action == "init":
                root = str(args["root"])
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=root)
                return init_survey_project(root)
            if action == "check_table":
                target = args.get("table_rows") if args.get("table_rows") is not None else str(args["table_csv"])
                return check_dimension_table(target)
            if action == "import_form":
                apply_flag = bool(args.get("apply", False))
                if apply_flag:
                    self._check_policy(tool_name, ActionClass.FILE_SAVE, target_path=str(args["table_csv"]))
                return import_survey_measurements(
                    str(args["form_csv"]),
                    str(args["table_csv"]),
                    apply=apply_flag,
                    review_diff_threshold_mm=float(args.get("review_diff_threshold_mm", 1.0)),
                    repeat_spread_tol_mm=float(args.get("repeat_spread_tol_mm", 0.5)),
                )
            if action == "compare_csv":
                return compare_measurement_csvs(str(args["csv_a"]), str(args["csv_b"]))
            if action == "verify_step":
                return check_step_against_table(
                    str(args["step_path"]),
                    str(args["table_csv"]),
                    str(args["checklist_csv"]),
                    tolerance_mm=float(args.get("tolerance_mm", 0.05)),
                    backend=str(args.get("backend", "auto")),
                )
            if action == "summarize_step":
                return summarize_step_solids(str(args["step_path"]), backend=str(args.get("backend", "auto")))
            raise ValueError(f"Unsupported sw_survey_validate action: {action!r}")
        if tool_name == "sw_modeling_preflight":
            target_spec = args.get("spec") if args.get("spec") is not None else str(args["spec_path"])
            return run_modeling_preflight(target_spec)
        if tool_name == "sw_verify_drawing_pdf":
            return verify_drawing_pdf(
                str(args["pdf_path"]),
                required_tokens=list(args.get("required_tokens") or ()),
                forbidden_tokens=list(args.get("forbidden_tokens") or ()),
                table_csv=args.get("table_csv"),
                required_dim_ids=list(args.get("required_dim_ids") or ()),
                previous_sha256=args.get("previous_sha256"),
            )
        if tool_name == "sw_check_delivery_freshness":
            return check_delivery_freshness(
                list(args["paths"]),
                baseline_hashes=args.get("baseline_hashes"),
            )
        if tool_name == "sw_check_upstream_watchlist":
            return check_upstream_watchlist(
                args.get("watchlist_path"),
                repo_root=args.get("repo_root"),
                offline=bool(args.get("offline", True)),
            )
        if tool_name == "sw_tolerance_stack":
            target_spec = args.get("spec") if args.get("spec") is not None else str(args["spec_path"])
            res_tol = analyze_tolerance_stack(
                target_spec,
                default_pass_criterion=str(args.get("pass_criterion", "worst_case")),
                default_sigma_level=float(args.get("sigma_level", 3.0)),
                default_bender_factor=float(args.get("bender_factor", 1.5)),
            )
            out_html = args.get("out_html")
            if out_html:
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(out_html))
                dossier = generate_mechanical_showcase(
                    title=f"1D Tolerance Stack-Up Report — {res_tol['assembly_name']}",
                    part_name=res_tol["assembly_name"],
                    tolerance_stack=res_tol,
                    out_path=str(out_html),
                )
                res_tol["out_html"] = dossier["out_path"]
            return res_tol
        if tool_name == "sw_compile_eda_assembly":
            out_dir = args.get("out_dir")
            if out_dir:
                self._check_policy(tool_name, ActionClass.EXPORT, target_path=str(out_dir))
            return compile_eda_assembly(
                args["eda_spec"],
                assembly_name=str(args.get("assembly_name", "pcb_enclosure_assy_v1")),
                enclosure_style=str(args.get("enclosure_style", "sheet_metal_2pc")),
                material=args.get("material"),
                sheet_thickness_mm=args.get("sheet_thickness_mm"),
                enclosure_params=args.get("enclosure_params"),
                lid_params=args.get("lid_params"),
                tolerance_preset=args.get("tolerance_preset"),
                tolerance_overrides=args.get("tolerance_overrides"),
                tolerance_criterion=str(args.get("tolerance_criterion", "rss")),
                mate_tolerance_mm=float(args.get("mate_tolerance_mm", 0.15)),
                rate_sheet=args.get("rate_sheet"),
                quantity=int(args.get("quantity", 1)),
                currency=str(args.get("currency", "CNY")),
                out_dir=out_dir,
                strict=bool(args.get("strict", False)),
            )
        if tool_name == "sw_batch":
            return run_batch_steps(
                self.backend,
                list(args.get("steps", [])),
                policy=self.policy,
                dry_run=bool(args.get("dry_run", False)),
            )
        if tool_name == "sw_block_instantiate":
            return instantiate_block(
                str(args["block_id"]),
                args.get("overrides"),
                part_name=args.get("part_name"),
            )
        raise KeyError(f"Unknown MCP tool: {tool_name}")


def handle_jsonrpc_message(
    msg: dict[str, Any],
    runtime: SolidWorksMcpRuntime,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return response dict (or None for notifications)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agent-solidworks-flow", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = dict(params.get("arguments") or {})
        try:
            res = runtime.dispatch(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}
                    ],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(*, mode: str = "mock") -> None:
    """Run line-delimited JSON-RPC stdio MCP server loop (UTF-8 enforced)."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    runtime = SolidWorksMcpRuntime(mode=mode)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_jsonrpc_message(msg, runtime)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
