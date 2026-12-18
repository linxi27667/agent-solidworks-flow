"""Natural-language CAD Intent Compiler (Prompt -> Spec + Parametric Steps + VBA/CadQuery).

Supports Chinese & English mechanical engineering prompts, maps them onto verified parametric
blocks, extracts numeric dimensions/materials/holes, and compiles executable plans.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .blocks import instantiate_block
from .dfm_audit import audit_model_dfm
from .policy import AgentPolicyEngine, TrustTier
from .runner import run_batch_steps
from .sw_backend import MockSolidWorksBackend

_MATERIAL_PATTERNS: list[tuple[str, str]] = [
    (r"Q355[B]?", "Q355B"),
    (r"Q235[B]?", "Q235B"),
    (r"304|SUS304|不锈钢", "SUS304"),
    (r"6061|铝合金|铝板", "6061-T6"),
    (r"45#|45号钢", "45# Steel"),
]


def _detect_block_id(prompt: str) -> str:
    low = prompt.lower()
    if any(k in low for k in ("pcb", "外壳", "enclosure", "电路板盒", "控制盒")):
        return "pcb_enclosure_tray"
    if any(k in low for k in ("din", "导轨", "din_rail")):
        return "din_rail_bracket"
    if any(k in low for k in ("法兰", "flange", "螺栓圆", "pcd", "圆盘")):
        return "flange_ring"
    if any(k in low for k in ("折弯", "l型", "l-bracket", "支架", "钣金", "bracket")):
        return "l_bracket"
    if any(k in low for k in ("加强筋", "筋板", "gusset", "rib")):
        return "gusset_rib"
    if any(k in low for k in ("轴套", "衬套", "collar", "bushing")):
        return "shaft_collar"
    if any(k in low for k in ("耳座", "油缸", "clevis", "销轴")):
        return "clevis_mount"
    if any(k in low for k in ("方管", "矩形管", "tube")):
        return "rect_tube_frame"
    if any(k in low for k in ("腰型", "槽", "slot")):
        return "slotted_plate"
    return "mounting_plate"


def _extract_material(prompt: str) -> str:
    for pattern, mat in _MATERIAL_PATTERNS:
        if re.search(pattern, prompt, re.IGNORECASE):
            return mat
    return "Q235B"


def _extract_numeric_overrides(prompt: str, block_id: str) -> dict[str, Any]:
    overrides: dict[str, Any] = {"material": _extract_material(prompt)}

    # Match 3D dimensions like 200x120x12 or 200*120*12
    m3 = re.search(r"(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)", prompt)
    if m3:
        overrides["length_mm"] = float(m3.group(1))
        overrides["width_mm"] = float(m3.group(2))
        overrides["thickness_mm"] = float(m3.group(3))
    else:
        m2 = re.search(r"(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)", prompt)
        if m2:
            overrides["length_mm"] = float(m2.group(1))
            overrides["width_mm"] = float(m2.group(2))

    # Specific keywords: thickness / 板厚 / 厚
    mt = re.search(r"(?:板厚|厚(?:度)?|thickness|t\s*=)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:mm)?", prompt, re.IGNORECASE)
    if mt:
        overrides["thickness_mm"] = float(mt.group(1))

    # Outer / inner diameter for rotary blocks
    mod = re.search(r"(?:外径|OD|outer_diameter)\s*[:=]?\s*[Φφ]?\s*(\d+(?:\.\d+)?)", prompt, re.IGNORECASE)
    if mod and block_id in ("flange_ring", "shaft_collar"):
        overrides["outer_diameter_mm"] = float(mod.group(1))
    mid = re.search(r"(?:内径|孔径|ID|inner_diameter)\s*[:=]?\s*[Φφ]?\s*(\d+(?:\.\d+)?)", prompt, re.IGNORECASE)
    if mid and block_id in ("flange_ring", "shaft_collar"):
        overrides["inner_diameter_mm"] = float(mid.group(1))

    # Hole diameter like M10 -> 11mm clearance or Φ12 / 12mm孔
    mh = re.search(r"(?:[Φφ]|直径|孔径|hole)\s*(\d+(?:\.\d+)?)\s*(?:mm)?", prompt, re.IGNORECASE)
    if mh and block_id not in ("shaft_collar",):
        overrides["hole_diameter_mm"] = float(mh.group(1))
    else:
        mm_bolt = re.search(r"\bM(\d+)\b", prompt)
        if mm_bolt:
            bolt_size = float(mm_bolt.group(1))
            overrides["hole_diameter_mm"] = bolt_size + (1.0 if bolt_size <= 12 else 1.5)

    # Bolt count e.g. 6孔 / 8 bolts
    mbc = re.search(r"(\d+)\s*(?:个)?(?:螺栓)?(?:孔|holes|bolts)", prompt, re.IGNORECASE)
    if mbc and block_id == "flange_ring":
        overrides["bolt_count"] = int(mbc.group(1))

    # Fillet radius R6
    mr = re.search(r"(?:圆角|倒圆|R)\s*(\d+(?:\.\d+)?)", prompt)
    if mr and block_id == "mounting_plate":
        overrides["fillet_radius_mm"] = float(mr.group(1))

    return overrides


def compile_cad_from_prompt(
    prompt: str,
    *,
    part_name: str = "compiled_part_v1",
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compile natural language prompt into spec, verified mock CAD model, DFM report, and artifacts."""
    block_id = _detect_block_id(prompt)
    overrides = _extract_numeric_overrides(prompt, block_id)
    compiled = instantiate_block(block_id, overrides, part_name=part_name)

    # Run deterministic verification in MockSolidWorksBackend
    backend = MockSolidWorksBackend()
    policy = AgentPolicyEngine(tier=TrustTier.AUTONOMOUS)
    exec_result = run_batch_steps(backend, compiled["steps"], policy=policy, dry_run=False)
    snap = backend.get_snapshot()
    dfm_report = audit_model_dfm(snap)

    artifacts: dict[str, str] = {}
    if out_dir is not None:
        od = Path(out_dir).resolve()
        od.mkdir(parents=True, exist_ok=True)
        step_path = od / f"{part_name}.step"
        dxf_path = od / f"{part_name}.dxf"
        svg_path = od / f"{part_name}_preview.svg"
        vba_path = od / f"{part_name}.bas"
        cq_path = od / f"{part_name}_cadquery.py"
        spec_path = od / f"{part_name}_spec.md"

        backend.export_file(str(step_path), fmt="step")
        backend.export_file(str(dxf_path), fmt="dxf")
        backend.capture_viewport(str(svg_path), view="Isometric")
        vba_path.write_text(compiled["solidworks_vba"], encoding="utf-8")
        cq_path.write_text(compiled["cadquery_python"], encoding="utf-8")
        spec_path.write_text(
            _render_spec_markdown(prompt, part_name, block_id, compiled["params"], snap.to_dict(), dfm_report),
            encoding="utf-8",
        )
        artifacts = {
            "step": str(step_path),
            "dxf": str(dxf_path),
            "preview_svg": str(svg_path),
            "solidworks_vba": str(vba_path),
            "cadquery_py": str(cq_path),
            "spec_md": str(spec_path),
        }

    return {
        "prompt": prompt,
        "part_name": part_name,
        "selected_block": block_id,
        "resolved_params": compiled["params"],
        "batch_execution": exec_result,
        "snapshot": snap.to_dict(),
        "dfm_report": dfm_report,
        "artifacts": artifacts,
    }


def _render_spec_markdown(
    prompt: str,
    part_name: str,
    block_id: str,
    params: dict[str, Any],
    snapshot: dict[str, Any],
    dfm: dict[str, Any],
) -> str:
    mp = snapshot["mass_props"]
    lines = [
        f"# CAD Design Spec: {part_name}",
        "",
        f"- **Prompt**: {prompt}",
        f"- **Selected Block**: `{block_id}`",
        f"- **Material**: `{snapshot['material']}`",
        f"- **Estimated Mass**: `{mp['mass_kg']} kg` (`{mp['volume_mm3']} mm^3`)",
        f"- **DFM Gate**: `{'PASS' if dfm['passed'] else 'FAIL'}` (errors={dfm['error_count']}, warnings={dfm['warning_count']})",
        "",
        "## Resolved Parameters",
        "",
        "| Parameter | Value |",
        "| :--- | :--- |",
    ]
    for k, v in params.items():
        lines.append(f"| `{k}` | `{v}` |")
    return "\n".join(lines) + "\n"
