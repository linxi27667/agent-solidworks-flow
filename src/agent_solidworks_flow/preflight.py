"""Pre-modeling geometric & kinematic preflight verifier (zero external dependencies).

Runs millisecond-grade pure-math checks before launching SolidWorks or running COM mutations:
1. Referenced declarative dimension table validation (`survey.check_dimension_table`);
2. Slot/opening vs mating-part clearance checks;
3. Feature geometric feasibility (fillet radius < min_edge/2, shell wall < min_dim/2,
   hole plate edge margin, and ISO M2-M30 metric fastener hole sanity via `METRIC_MATE_TABLE`);
4. General 2D scissor/linkage multi-angle kinematic closure (reachability, actuator stroke limits,
   platform leveling tolerance, and upper clearance anti-collision).

Every numeric field accepts either a literal number (mm/deg) or an `"@ID"` reference resolved
from `dimensions.csv` (automatically blocking `obsolete` and `pending` dimension rows).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .assembly_audit import METRIC_MATE_TABLE
from .survey import DimensionTable, check_dimension_table


def _resolve_val(raw: Any, dims: DimensionTable | None, label: str) -> float:
    if isinstance(raw, str) and raw.strip().startswith("@"):
        code = raw.strip()[1:]
        if dims is None:
            raise ValueError(f"Field '{label}' references '@{code}' but no 'table_csv' was provided.")
        return dims.get(code)
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Field '{label}' must be numeric or '@ID', got {raw!r}.")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"Field '{label}' contains non-finite value: {raw!r}.")
    return val


def _issue(code: str, severity: str, target: str, message: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "target": target,
        "message": message,
        "evidence": evidence or {},
    }


def _check_clearances(items: list[dict[str, Any]], dims: DimensionTable | None) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        name = str(item.get("name") or f"clearance#{idx}")
        opening = _resolve_val(item["opening_mm"], dims, f"{name}.opening_mm")
        mating = _resolve_val(item["mating_mm"], dims, f"{name}.mating_mm")
        min_gap = _resolve_val(item.get("min_clearance_mm", 0.0), dims, f"{name}.min_clearance_mm")
        gap = round(opening - mating, 4)
        if gap < min_gap - 1e-6:
            issues.append(
                _issue(
                    "PREFLIGHT_SLOT_TOO_NARROW",
                    "error",
                    name,
                    f"Opening/slot {opening:g} mm is insufficient for mating feature {mating:g} mm (gap {gap:g} mm < min {min_gap:g} mm).",
                    {"opening_mm": opening, "mating_mm": mating, "gap_mm": gap, "min_clearance_mm": min_gap},
                )
            )
    return issues


def _check_features(items: list[dict[str, Any]], dims: DimensionTable | None) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        kind = str(item.get("kind") or "").lower().strip()
        name = str(item.get("name") or f"{kind or 'feature'}#{idx}")
        if kind == "fillet":
            r = _resolve_val(item["radius_mm"], dims, f"{name}.radius_mm")
            min_edge = _resolve_val(item["min_edge_mm"], dims, f"{name}.min_edge_mm")
            if r <= 0.0 or r >= min_edge / 2.0:
                issues.append(
                    _issue(
                        "PREFLIGHT_FILLET_TOO_LARGE",
                        "error",
                        name,
                        f"Fillet R{r:g} exceeds half of shortest adjacent edge {min_edge:g} mm (limit < {min_edge / 2.0:g} mm).",
                        {"radius_mm": r, "min_edge_mm": min_edge},
                    )
                )
        elif kind == "shell":
            wall = _resolve_val(item["wall_mm"], dims, f"{name}.wall_mm")
            min_dim = _resolve_val(item["min_dim_mm"], dims, f"{name}.min_dim_mm")
            if wall <= 0.0 or wall >= min_dim / 2.0:
                issues.append(
                    _issue(
                        "PREFLIGHT_SHELL_TOO_THICK",
                        "error",
                        name,
                        f"Shell wall {wall:g} mm is >= half of minimum body span {min_dim:g} mm (self-intersection).",
                        {"wall_mm": wall, "min_dim_mm": min_dim},
                    )
                )
        elif kind == "hole":
            dia = _resolve_val(item["diameter_mm"], dims, f"{name}.diameter_mm")
            width = _resolve_val(item["plate_width_mm"], dims, f"{name}.plate_width_mm")
            margin = _resolve_val(item.get("min_edge_margin_mm", 1.5), dims, f"{name}.min_edge_margin_mm")
            remaining = (width - dia) / 2.0
            if remaining < margin - 1e-6:
                issues.append(
                    _issue(
                        "PREFLIGHT_HOLE_EXCEEDS_PLATE",
                        "error",
                        name,
                        f"Hole D={dia:g} mm in plate width {width:g} mm leaves only {remaining:.2f} mm edge margin (min {margin:g} mm).",
                        {"diameter_mm": dia, "plate_width_mm": width, "edge_margin_mm": round(remaining, 3)},
                    )
                )
        elif kind == "fastener_hole":
            fastener = str(item.get("fastener") or "").strip().upper()
            dia = _resolve_val(item["hole_diameter_mm"], dims, f"{name}.hole_diameter_mm")
            fit = str(item.get("fit") or "clearance").lower().strip()
            ref = METRIC_MATE_TABLE.get(fastener)
            if ref is None:
                issues.append(_issue("PREFLIGHT_UNKNOWN_FASTENER", "warning", name, f"Unknown metric fastener: {fastener}"))
            elif fit == "tapped":
                if abs(dia - ref["tap_drill_mm"]) > 0.4:
                    issues.append(
                        _issue(
                            "PREFLIGHT_FASTENER_MISMATCH",
                            "error",
                            name,
                            f"{fastener} tap drill expects D={ref['tap_drill_mm']} mm, got D={dia:g} mm.",
                            {"fastener": fastener, "hole_diameter_mm": dia, "expected_tap_drill_mm": ref["tap_drill_mm"]},
                        )
                    )
            else:
                if dia < ref["close_mm"] - 0.1 or dia > ref["head_diameter_mm"] - 0.5:
                    issues.append(
                        _issue(
                            "PREFLIGHT_FASTENER_MISMATCH",
                            "error",
                            name,
                            f"{fastener} clearance hole D={dia:g} mm outside valid [{ref['close_mm']}, {ref['head_diameter_mm'] - 0.5:.1f}] mm.",
                            {
                                "fastener": fastener,
                                "hole_diameter_mm": dia,
                                "close_mm": ref["close_mm"],
                                "head_mm": ref["head_diameter_mm"],
                            },
                        )
                    )
        else:
            issues.append(_issue("PREFLIGHT_UNKNOWN_FEATURE_KIND", "warning", name, f"Unknown feature kind: {kind!r}"))
    return issues


def _check_scissor_kinematics(
    cfg: dict[str, Any], dims: DimensionTable | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """2D scissor/linkage multi-angle kinematic closure check: reachability, stroke, levelness, and collision."""
    issues: list[dict[str, Any]] = []
    poses: list[dict[str, Any]] = []

    half_arm = _resolve_val(cfg["half_arm_mm"], dims, "scissor_kinematics.half_arm_mm")
    xr = _resolve_val(cfg["pivot_r_x_mm"], dims, "scissor_kinematics.pivot_r_x_mm")
    yr = _resolve_val(cfg["pivot_r_y_mm"], dims, "scissor_kinematics.pivot_r_y_mm")
    y_slide = _resolve_val(cfg["slide_y_mm"], dims, "scissor_kinematics.slide_y_mm")
    cyl_a = _resolve_val(cfg["cyl_pin_along_mm"], dims, "scissor_kinematics.cyl_pin_along_mm")
    cyl_b = _resolve_val(cfg["cyl_pin_perp_mm"], dims, "scissor_kinematics.cyl_pin_perp_mm")
    hc_lug = _resolve_val(cfg["table_lug_h_mm"], dims, "scissor_kinematics.table_lug_h_mm")
    r_roller = _resolve_val(cfg["upper_roller_r_mm"], dims, "scissor_kinematics.upper_roller_r_mm")
    cyl_min = _resolve_val(cfg["cyl_min_mm"], dims, "scissor_kinematics.cyl_min_mm") if "cyl_min_mm" in cfg else None
    cyl_max = _resolve_val(cfg["cyl_max_mm"], dims, "scissor_kinematics.cyl_max_mm") if "cyl_max_mm" in cfg else None
    rod_head_r = _resolve_val(cfg.get("cyl_head_radius_mm", 0.0), dims, "scissor_kinematics.cyl_head_radius_mm")
    max_tilt = float(cfg.get("max_level_diff_mm", 1.0))

    for raw_deg in cfg.get("angles_deg", []):
        deg = _resolve_val(raw_deg, dims, "scissor_kinematics.angles_deg")
        th_out = math.radians(deg)
        xm = xr - half_arm * math.cos(th_out)
        ym = yr + half_arm * math.sin(th_out)
        sin_in = (ym - y_slide) / half_arm
        if abs(sin_in) > 1.0:
            issues.append(
                _issue(
                    "PREFLIGHT_KINEMATIC_UNREACHABLE",
                    "error",
                    f"angle={deg:g}deg",
                    f"Outer arm angle {deg:g} deg cannot close inner linkage (sin={sin_in:.4f} outside [-1, 1]).",
                )
            )
            continue

        th_in = math.asin(sin_in)
        y_p4 = yr + 2.0 * half_arm * math.sin(th_out)
        y_p5 = ym + half_arm * math.sin(th_in)
        x_p2 = xm + cyl_a * math.cos(th_in) - cyl_b * math.sin(th_in)
        y_p2 = ym + cyl_a * math.sin(th_in) + cyl_b * math.cos(th_in)
        cyl_len = math.hypot(x_p2 - xr, y_p2 - yr)

        table_bot_right = y_p5 + hc_lug
        table_bot_left = y_p4 + r_roller
        level_diff = abs(table_bot_right - table_bot_left)
        head_top_y = y_p2 + rod_head_r

        poses.append(
            {
                "outer_deg": round(deg, 3),
                "inner_deg": round(math.degrees(th_in), 3),
                "cyl_len_mm": round(cyl_len, 2),
                "table_bot_y_mm": round(table_bot_right, 2),
                "level_diff_mm": round(level_diff, 4),
                "cyl_head_top_y_mm": round(head_top_y, 2),
            }
        )

        if level_diff > max_tilt + 1e-6:
            issues.append(
                _issue(
                    "PREFLIGHT_TABLE_TILT_EXCEEDED",
                    "error",
                    f"angle={deg:g}deg",
                    f"At {deg:g} deg, platform level difference {level_diff:.2f} mm exceeds limit {max_tilt:g} mm.",
                    {"table_bot_left_mm": round(table_bot_left, 2), "table_bot_right_mm": round(table_bot_right, 2)},
                )
            )
        if cyl_min is not None and cyl_len < cyl_min - 0.5:
            issues.append(
                _issue(
                    "PREFLIGHT_CYLINDER_STROKE_EXCEEDED",
                    "error",
                    f"angle={deg:g}deg",
                    f"At {deg:g} deg, required actuator length {cyl_len:.2f} mm < retracted minimum {cyl_min:g} mm.",
                    {"cyl_len_mm": round(cyl_len, 2), "cyl_min_mm": cyl_min},
                )
            )
        if cyl_max is not None and cyl_len > cyl_max + 0.5:
            issues.append(
                _issue(
                    "PREFLIGHT_CYLINDER_STROKE_EXCEEDED",
                    "error",
                    f"angle={deg:g}deg",
                    f"At {deg:g} deg, required actuator length {cyl_len:.2f} mm > extended maximum {cyl_max:g} mm.",
                    {"cyl_len_mm": round(cyl_len, 2), "cyl_max_mm": cyl_max},
                )
            )
        if rod_head_r > 0.0 and head_top_y > table_bot_right + 1e-6:
            issues.append(
                _issue(
                    "PREFLIGHT_KINEMATIC_COLLISION",
                    "error",
                    f"angle={deg:g}deg",
                    f"At {deg:g} deg, actuator clevis top {head_top_y:.2f} mm collides with platform underside {table_bot_right:.2f} mm (overlap {head_top_y - table_bot_right:.2f} mm).",
                    {"cyl_head_top_y_mm": round(head_top_y, 2), "table_bot_y_mm": round(table_bot_right, 2)},
                )
            )

    return issues, poses


def run_modeling_preflight(spec_or_path: dict[str, Any] | str | Path) -> dict[str, Any]:
    """Execute pre-modeling geometric & kinematic preflight checks; passed=False blocks CAD build."""
    if isinstance(spec_or_path, (str, Path)):
        spec_path = Path(spec_or_path).resolve()
        spec: dict[str, Any] = json.loads(spec_path.read_text(encoding="utf-8-sig"))
        base_dir = spec_path.parent
    else:
        spec = dict(spec_or_path)
        base_dir = Path.cwd()

    issues: list[dict[str, Any]] = []
    dims: DimensionTable | None = None
    table_check: dict[str, Any] | None = None

    raw_table = spec.get("table_csv")
    if raw_table:
        tp = Path(raw_table)
        if not tp.is_absolute():
            tp = (base_dir / tp).resolve()
        table_check = check_dimension_table(tp)
        if not table_check["passed"]:
            for prob in table_check["problems"]:
                issues.append(_issue("PREFLIGHT_TABLE_INVALID", "error", tp.name, prob))
        dims = DimensionTable(tp)

    issues.extend(_check_clearances(spec.get("clearances", []), dims))
    issues.extend(_check_features(spec.get("features", []), dims))

    kinematic_poses: list[dict[str, Any]] = []
    if spec.get("scissor_kinematics"):
        k_issues, kinematic_poses = _check_scissor_kinematics(spec["scissor_kinematics"], dims)
        issues.extend(k_issues)

    error_count = sum(1 for i in issues if i["severity"] == "error")
    warning_count = sum(1 for i in issues if i["severity"] == "warning")
    return {
        "passed": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "issues": issues,
        "table_check": table_check,
        "kinematic_poses": kinematic_poses,
    }
