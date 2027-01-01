"""1D Worst-Case, RSS (3-sigma), and Modified-RSS (Bender) Tolerance Stack-Up Engine.

Pure Python stdlib mechanical tolerance analysis supporting:
1. Symmetric and asymmetric bilateral tolerances (exact mean-shift handling).
2. General linear sensitivity coefficients (+1 / -1 or custom geometric levers).
3. ISO 2768-1 linear tolerance tables (`f`, `m`, `c`, `v`) and curated fabrication presets
   (laser cut, press-brake bend, CNC milling, PCB outline/SMT, machined standoff, FDM 3D).
4. Exact Gaussian tail probability (`math.erf`) for Cpk, yield %, and defect PPM.
5. Variance Pareto contributor ranking and actionable margin remediation suggestions.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

VALID_PASS_CRITERIA: tuple[str, ...] = ("worst_case", "rss", "modified_rss")

# ISO 2768-1 linear dimension tolerance brackets: (upper_limit_mm, {class: +/- tol_mm})
ISO_2768_LINEAR_TABLE: tuple[tuple[float, dict[str, float]], ...] = (
    (3.0, {"f": 0.05, "m": 0.10, "c": 0.20, "v": 0.50}),
    (6.0, {"f": 0.05, "m": 0.10, "c": 0.30, "v": 0.50}),
    (30.0, {"f": 0.10, "m": 0.20, "c": 0.50, "v": 1.00}),
    (120.0, {"f": 0.15, "m": 0.30, "c": 0.80, "v": 1.50}),
    (400.0, {"f": 0.20, "m": 0.50, "c": 1.20, "v": 2.50}),
    (1000.0, {"f": 0.30, "m": 0.80, "c": 2.00, "v": 4.00}),
    (2000.0, {"f": 0.50, "m": 1.20, "c": 3.00, "v": 6.00}),
    (4000.0, {"f": 0.80, "m": 2.00, "c": 4.00, "v": 8.00}),
)

# Practical shop-floor process bilateral tolerances (+/- mm) used when process_grade is given
PROCESS_TOLERANCE_PRESETS_MM: dict[str, float] = {
    "cnc_precision": 0.05,
    "cnc_standard": 0.10,
    "standoff_machined": 0.10,
    "pcb_hole_pos": 0.10,
    "laser_cut": 0.15,
    "pcb_outline": 0.15,
    "pcb_smt_placement": 0.15,
    "connector_body": 0.15,
    "sheet_thickness": 0.10,
    "press_brake_bend": 0.25,
    "tall_component": 0.25,
    "fdm_3d": 0.30,
    "weldment": 0.50,
}


@dataclass(slots=True)
class ToleranceContributor:
    """Single 1D contributor in a mechanical tolerance loop."""

    name: str
    nominal_mm: float
    tol_plus_mm: float
    tol_minus_mm: float
    sensitivity: float = 1.0
    sigma_level: float = 3.0
    process: str = "custom"
    notes: str = ""

    @property
    def mean_mm(self) -> float:
        """Midpoint of asymmetric tolerance zone: nominal + (tol_plus - tol_minus) / 2."""
        return self.nominal_mm + (self.tol_plus_mm - self.tol_minus_mm) / 2.0

    @property
    def half_band_mm(self) -> float:
        """Half-width of total tolerance band: (tol_plus + tol_minus) / 2."""
        return (self.tol_plus_mm + self.tol_minus_mm) / 2.0

    @property
    def std_dev_mm(self) -> float:
        """Effective 1-sigma contribution to the loop gap."""
        return abs(self.sensitivity) * self.half_band_mm / self.sigma_level

    @property
    def wc_contribution_mm(self) -> float:
        """Worst-case half-band contribution to the loop gap."""
        return abs(self.sensitivity) * self.half_band_mm

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _finite_float(val: Any, label: str) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"'{label}' must be numeric, got {val!r}.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{label}' must be a valid number, got {val!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"'{label}' must be finite, got {val!r}.")
    return num


def _non_negative_float(val: Any, label: str) -> float:
    num = _finite_float(val, label)
    if num < 0.0:
        raise ValueError(f"'{label}' must be >= 0, got {num}.")
    return num


def _positive_float(val: Any, label: str) -> float:
    num = _finite_float(val, label)
    if num <= 0.0:
        raise ValueError(f"'{label}' must be > 0, got {num}.")
    return num


def lookup_iso2768_linear_tol(nominal_mm: float, tol_class: str = "m") -> float:
    """Return ISO 2768-1 bilateral tolerance (+/- mm) for a nominal dimension and class (f/m/c/v)."""
    cls = str(tol_class).strip().lower()
    if cls not in ("f", "m", "c", "v"):
        raise ValueError(f"Unsupported ISO 2768-1 class '{tol_class}'. Expected f, m, c, or v.")
    span = abs(_finite_float(nominal_mm, "nominal_mm"))
    for upper, table in ISO_2768_LINEAR_TABLE:
        if span <= upper:
            return table[cls]
    return ISO_2768_LINEAR_TABLE[-1][1][cls]


def resolve_process_tolerance_mm(process_grade: str, nominal_mm: float = 0.0) -> float:
    """Resolve a preset process grade or `iso2768_<f|m|c|v>` string into +/- mm tolerance."""
    key = str(process_grade).strip().lower().replace("-", "_")
    if key.startswith("iso2768_"):
        return lookup_iso2768_linear_tol(nominal_mm, key.removeprefix("iso2768_"))
    if key in PROCESS_TOLERANCE_PRESETS_MM:
        return PROCESS_TOLERANCE_PRESETS_MM[key]
    raise ValueError(
        f"Unknown tolerance process_grade '{process_grade}'. "
        f"Supported presets: {sorted(PROCESS_TOLERANCE_PRESETS_MM)} or iso2768_f/m/c/v."
    )


def _normal_cdf(z: float) -> float:
    """Exact standard normal CDF via pure-stdlib math.erf."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _parse_contributor(raw: ToleranceContributor | dict[str, Any], index: int) -> ToleranceContributor:
    if isinstance(raw, ToleranceContributor):
        return raw
    if not isinstance(raw, dict):
        raise ValueError(f"Contributor #{index} must be a dict or ToleranceContributor.")

    name = str(raw.get("name") or raw.get("id") or f"DIM_{index}").strip()
    if not name:
        name = f"DIM_{index}"

    # Direction / sensitivity sign
    if "sensitivity" in raw and raw["sensitivity"] is not None:
        sensitivity = _finite_float(raw["sensitivity"], f"{name}.sensitivity")
        if sensitivity == 0.0:
            raise ValueError(f"'{name}.sensitivity' cannot be 0.")
    elif "direction" in raw and raw["direction"] is not None:
        d_raw = raw["direction"]
        if isinstance(d_raw, str):
            d_txt = d_raw.strip().lower()
            if d_txt in ("+", "+1", "pos", "positive", "add", "increase"):
                sensitivity = 1.0
            elif d_txt in ("-", "-1", "neg", "negative", "sub", "subtract", "decrease"):
                sensitivity = -1.0
            else:
                sensitivity = _finite_float(d_raw, f"{name}.direction")
        else:
            sensitivity = _finite_float(d_raw, f"{name}.direction")
        if sensitivity == 0.0:
            raise ValueError(f"'{name}.direction' cannot be 0.")
    elif "sign" in raw and raw["sign"] is not None:
        sensitivity = _finite_float(raw["sign"], f"{name}.sign")
        if sensitivity == 0.0:
            raise ValueError(f"'{name}.sign' cannot be 0.")
    else:
        sensitivity = 1.0

    # Sigma / process capability assumption
    if "cp" in raw and raw["cp"] is not None:
        cp_val = _positive_float(raw["cp"], f"{name}.cp")
        sigma_level = 3.0 * cp_val
    elif "sigma_level" in raw and raw["sigma_level"] is not None:
        sigma_level = _positive_float(raw["sigma_level"], f"{name}.sigma_level")
    else:
        sigma_level = 3.0

    process_label = str(raw.get("process") or raw.get("process_grade") or "custom").strip()
    notes = str(raw.get("notes") or "").strip()

    # Extract nominal + tolerance band (min/max OR bilateral OR plus/minus OR process_grade)
    if "min_mm" in raw and "max_mm" in raw and raw["min_mm"] is not None and raw["max_mm"] is not None:
        lo = _finite_float(raw["min_mm"], f"{name}.min_mm")
        hi = _finite_float(raw["max_mm"], f"{name}.max_mm")
        if hi < lo:
            raise ValueError(f"'{name}' max_mm ({hi}) < min_mm ({lo}).")
        nominal = (
            _finite_float(raw["nominal_mm"], f"{name}.nominal_mm")
            if raw.get("nominal_mm") is not None
            else (lo + hi) / 2.0
        )
        tol_plus = max(0.0, hi - nominal)
        tol_minus = max(0.0, nominal - lo)
        if nominal < lo - 1e-9 or nominal > hi + 1e-9:
            # Nominal outside [lo, hi] still defines valid mean & half-band via exact lo/hi:
            # represent as asymmetric deviation around nominal
            tol_plus = hi - nominal
            tol_minus = nominal - lo
    else:
        nominal = _finite_float(raw.get("nominal_mm", 0.0), f"{name}.nominal_mm")
        if raw.get("tol_plus_mm") is not None or raw.get("tol_minus_mm") is not None:
            tol_plus = _non_negative_float(raw.get("tol_plus_mm", 0.0), f"{name}.tol_plus_mm")
            tol_minus = _non_negative_float(raw.get("tol_minus_mm", 0.0), f"{name}.tol_minus_mm")
        elif raw.get("bilateral_tol_mm") is not None or raw.get("tol_mm") is not None:
            bt = _non_negative_float(
                raw["bilateral_tol_mm"] if raw.get("bilateral_tol_mm") is not None else raw["tol_mm"],
                f"{name}.bilateral_tol_mm",
            )
            tol_plus = bt
            tol_minus = bt
        elif raw.get("process_grade") is not None:
            bt = resolve_process_tolerance_mm(str(raw["process_grade"]), nominal)
            tol_plus = bt
            tol_minus = bt
        else:
            raise ValueError(
                f"Contributor '{name}' must define 'bilateral_tol_mm'/'tol_mm', "
                "'tol_plus_mm'/'tol_minus_mm', 'min_mm'/'max_mm', or 'process_grade'."
            )

    return ToleranceContributor(
        name=name,
        nominal_mm=nominal,
        tol_plus_mm=tol_plus,
        tol_minus_mm=tol_minus,
        sensitivity=sensitivity,
        sigma_level=sigma_level,
        process=process_label,
        notes=notes,
    )


def analyze_tolerance_loop(
    contributors: Sequence[ToleranceContributor | dict[str, Any]],
    *,
    loop_id: str = "LOOP-1",
    title: str = "1D Mechanical Tolerance Loop",
    axis: str = "X",
    target_min_mm: float | None = 0.0,
    target_max_mm: float | None = None,
    sigma_level: float = 3.0,
    bender_factor: float = 1.5,
    pass_criterion: str = "worst_case",
) -> dict[str, Any]:
    """Run 1D Worst-Case, RSS (3-sigma), and Modified-RSS (Bender) analysis on one tolerance chain."""
    if not contributors:
        raise ValueError(f"Tolerance loop '{loop_id}' must contain at least one contributor.")
    if pass_criterion not in VALID_PASS_CRITERIA:
        raise ValueError(
            f"Unsupported pass_criterion '{pass_criterion}'. Expected one of {VALID_PASS_CRITERIA}."
        )
    z_eval = _positive_float(sigma_level, "sigma_level")
    k_bender = _positive_float(bender_factor, "bender_factor")
    if k_bender < 1.0:
        raise ValueError(f"'bender_factor' must be >= 1.0, got {k_bender}.")

    lsl = _finite_float(target_min_mm, "target_min_mm") if target_min_mm is not None else None
    usl = _finite_float(target_max_mm, "target_max_mm") if target_max_mm is not None else None
    if lsl is not None and usl is not None and usl < lsl:
        raise ValueError(f"Loop '{loop_id}' target_max_mm ({usl}) < target_min_mm ({lsl}).")

    parsed = [_parse_contributor(c, idx) for idx, c in enumerate(contributors, start=1)]

    nominal_gap = sum(c.sensitivity * c.nominal_mm for c in parsed)
    mean_gap = sum(c.sensitivity * c.mean_mm for c in parsed)

    wc_half = sum(c.wc_contribution_mm for c in parsed)
    variance_sum = sum(c.std_dev_mm ** 2 for c in parsed)
    sigma_gap = math.sqrt(variance_sum)
    rss_half = z_eval * sigma_gap
    mrss_half = min(k_bender * rss_half, wc_half)

    wc_min, wc_max = mean_gap - wc_half, mean_gap + wc_half
    rss_min, rss_max = mean_gap - rss_half, mean_gap + rss_half
    mrss_min, mrss_max = mean_gap - mrss_half, mean_gap + mrss_half

    eps = 1e-9

    def _eval_bounds(lo: float, hi: float) -> tuple[bool, float]:
        margins: list[float] = []
        if lsl is not None:
            margins.append(lo - lsl)
        if usl is not None:
            margins.append(usl - hi)
        if not margins:
            return True, 0.0
        min_margin = min(margins)
        return min_margin >= -eps, min_margin

    wc_passed, wc_margin = _eval_bounds(wc_min, wc_max)
    rss_passed, rss_margin = _eval_bounds(rss_min, rss_max)
    mrss_passed, mrss_margin = _eval_bounds(mrss_min, mrss_max)

    # Exact Gaussian Cpk, yield, and PPM defect rate
    z_lower: float | None = None
    z_upper: float | None = None
    p_below = 0.0
    p_above = 0.0

    if sigma_gap > 1e-12:
        if lsl is not None:
            z_lower = (mean_gap - lsl) / sigma_gap
            p_below = _normal_cdf(-z_lower)
        if usl is not None:
            z_upper = (usl - mean_gap) / sigma_gap
            p_above = _normal_cdf(-z_upper)
        z_sides = [z for z in (z_lower, z_upper) if z is not None]
        min_z = min(z_sides) if z_sides else None
        cpk = (min_z / 3.0) if min_z is not None else None
    else:
        # Zero-tolerance deterministic gap
        if lsl is not None and mean_gap < lsl - eps:
            p_below = 1.0
            z_lower = -99.0
        elif lsl is not None:
            z_lower = 99.0
        if usl is not None and mean_gap > usl + eps:
            p_above = 1.0
            z_upper = -99.0
        elif usl is not None:
            z_upper = 99.0
        cpk = None if (lsl is None and usl is None) else (0.0 if (p_below + p_above) > 0 else 99.0)

    p_defect = min(1.0, max(0.0, p_below + p_above))
    defect_ppm = p_defect * 1_000_000.0
    yield_pct = (1.0 - p_defect) * 100.0

    # Variance Pareto contributor breakdown
    contributor_rows: list[dict[str, Any]] = []
    for c in parsed:
        wc_c = c.wc_contribution_mm
        var_c = c.std_dev_mm ** 2
        wc_share = (wc_c / wc_half * 100.0) if wc_half > 1e-12 else 0.0
        var_share = (var_c / variance_sum * 100.0) if variance_sum > 1e-12 else 0.0
        contributor_rows.append(
            {
                "name": c.name,
                "nominal_mm": round(c.nominal_mm, 4),
                "mean_mm": round(c.mean_mm, 4),
                "tol_plus_mm": round(c.tol_plus_mm, 4),
                "tol_minus_mm": round(c.tol_minus_mm, 4),
                "half_band_mm": round(c.half_band_mm, 4),
                "sensitivity": round(c.sensitivity, 4),
                "sigma_level": round(c.sigma_level, 3),
                "std_dev_mm": round(c.std_dev_mm, 5),
                "wc_contribution_mm": round(wc_c, 4),
                "wc_share_pct": round(wc_share, 2),
                "rss_variance_share_pct": round(var_share, 2),
                "process": c.process,
                "notes": c.notes,
            }
        )

    ranked = sorted(
        contributor_rows,
        key=lambda r: (r["rss_variance_share_pct"], r["wc_share_pct"]),
        reverse=True,
    )
    top_driver = ranked[0] if ranked else None

    criterion_map = {
        "worst_case": (wc_passed, wc_margin),
        "rss": (rss_passed, rss_margin),
        "modified_rss": (mrss_passed, mrss_margin),
    }
    passed, active_margin = criterion_map[pass_criterion]

    # Actionable engineering recommendations
    recommendations: list[str] = []
    if not passed:
        shortfall = abs(active_margin)
        if lsl is not None and (
            (pass_criterion == "worst_case" and wc_min < lsl - eps)
            or (pass_criterion == "rss" and rss_min < lsl - eps)
            or (pass_criterion == "modified_rss" and mrss_min < lsl - eps)
        ):
            recommendations.append(
                f"[{loop_id}] Increase nominal gap by >= {shortfall:.3f} mm (from {nominal_gap:.3f} mm to "
                f">= {nominal_gap + shortfall:.3f} mm) to clear {pass_criterion} minimum bound {lsl:.3f} mm."
            )
        if usl is not None and (
            (pass_criterion == "worst_case" and wc_max > usl + eps)
            or (pass_criterion == "rss" and rss_max > usl + eps)
            or (pass_criterion == "modified_rss" and mrss_max > usl + eps)
        ):
            recommendations.append(
                f"[{loop_id}] Reduce nominal gap by >= {shortfall:.3f} mm to stay within {pass_criterion} "
                f"upper bound {usl:.3f} mm."
            )
        if top_driver is not None and top_driver["rss_variance_share_pct"] > 0.0:
            recommendations.append(
                f"[{loop_id}] Primary tolerance driver is '{top_driver['name']}' "
                f"({top_driver['rss_variance_share_pct']:.1f}% of RSS variance, "
                f"{top_driver['wc_share_pct']:.1f}% of WC band, +/-{top_driver['half_band_mm']:.3f} mm). "
                "Tighten this feature or switch to a locating datum/dowel."
            )
    elif not wc_passed and pass_criterion != "worst_case":
        recommendations.append(
            f"[{loop_id}] Passes {pass_criterion} (margin {active_margin:+.3f} mm, yield {yield_pct:.3f}%), "
            f"but Worst-Case shows {wc_margin:+.3f} mm interference; add {abs(wc_margin):.3f} mm clearance "
            "for zero-risk 100% interchangeability."
        )

    return {
        "loop_id": loop_id,
        "title": title,
        "axis": str(axis).upper(),
        "pass_criterion": pass_criterion,
        "passed": passed,
        "active_margin_mm": round(active_margin, 4),
        "target_min_mm": round(lsl, 4) if lsl is not None else None,
        "target_max_mm": round(usl, 4) if usl is not None else None,
        "nominal_gap_mm": round(nominal_gap, 4),
        "mean_gap_mm": round(mean_gap, 4),
        "mean_shift_mm": round(mean_gap - nominal_gap, 4),
        "sigma_gap_mm": round(sigma_gap, 5),
        "sigma_level": round(z_eval, 3),
        "bender_factor": round(k_bender, 3),
        "worst_case": {
            "half_band_mm": round(wc_half, 4),
            "min_mm": round(wc_min, 4),
            "max_mm": round(wc_max, 4),
            "margin_mm": round(wc_margin, 4),
            "passed": wc_passed,
        },
        "rss": {
            "half_band_mm": round(rss_half, 4),
            "min_mm": round(rss_min, 4),
            "max_mm": round(rss_max, 4),
            "margin_mm": round(rss_margin, 4),
            "passed": rss_passed,
        },
        "modified_rss": {
            "half_band_mm": round(mrss_half, 4),
            "min_mm": round(mrss_min, 4),
            "max_mm": round(mrss_max, 4),
            "margin_mm": round(mrss_margin, 4),
            "passed": mrss_passed,
        },
        "capability": {
            "z_lower": round(z_lower, 3) if z_lower is not None else None,
            "z_upper": round(z_upper, 3) if z_upper is not None else None,
            "cpk": round(cpk, 3) if cpk is not None else None,
            "yield_pct": round(yield_pct, 4),
            "defect_ppm": round(defect_ppm, 1),
        },
        "contributor_count": len(contributor_rows),
        "top_driver": top_driver,
        "contributors": contributor_rows,
        "pareto_contributors": ranked,
        "recommendations": recommendations,
    }


def analyze_tolerance_stack(
    spec: dict[str, Any] | Sequence[dict[str, Any]] | str | Path,
    *,
    default_pass_criterion: str = "worst_case",
    default_sigma_level: float = 3.0,
    default_bender_factor: float = 1.5,
) -> dict[str, Any]:
    """Analyze one or more 1D mechanical tolerance stack-up loops from dict, list, JSON string, or file."""
    if isinstance(spec, Path):
        raw: Any = json.loads(spec.read_text(encoding="utf-8-sig"))
    elif isinstance(spec, str):
        stripped = spec.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            raw = json.loads(stripped)
        else:
            raw = json.loads(Path(spec).read_text(encoding="utf-8-sig"))
    else:
        raw = spec

    assembly_name = "Tolerance_Stackup_Study"
    eff_criterion = default_pass_criterion
    eff_sigma = default_sigma_level
    eff_bender = default_bender_factor

    if isinstance(raw, list):
        loop_specs = raw
    elif isinstance(raw, dict):
        assembly_name = str(raw.get("assembly_name") or raw.get("name") or assembly_name)
        if raw.get("pass_criterion"):
            eff_criterion = str(raw["pass_criterion"])
        if raw.get("sigma_level") is not None:
            eff_sigma = float(raw["sigma_level"])
        if raw.get("bender_factor") is not None:
            eff_bender = float(raw["bender_factor"])
        if isinstance(raw.get("loops"), list):
            loop_specs = raw["loops"]
        elif isinstance(raw.get("contributors"), list):
            loop_specs = [raw]
        else:
            raise ValueError("Tolerance stack spec object must contain a 'loops' or 'contributors' list.")
    else:
        raise ValueError(f"Unsupported tolerance stack spec type: {type(raw).__name__}.")

    if not loop_specs:
        raise ValueError("Tolerance stack spec must contain at least one loop.")

    results: list[dict[str, Any]] = []
    for idx, item in enumerate(loop_specs, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Loop entry #{idx} must be a dict.")
        res = analyze_tolerance_loop(
            item.get("contributors", []),
            loop_id=str(item.get("loop_id") or item.get("id") or f"LOOP-{idx}"),
            title=str(item.get("title") or item.get("name") or f"Tolerance Loop #{idx}"),
            axis=str(item.get("axis") or "X"),
            target_min_mm=item["target_min_mm"] if "target_min_mm" in item else 0.0,
            target_max_mm=item.get("target_max_mm"),
            sigma_level=float(item.get("sigma_level", eff_sigma)),
            bender_factor=float(item.get("bender_factor", eff_bender)),
            pass_criterion=str(item.get("pass_criterion") or eff_criterion),
        )
        results.append(res)

    passed_count = sum(1 for r in results if r["passed"])
    failed_loops = [r["loop_id"] for r in results if not r["passed"]]
    wc_passed_all = all(r["worst_case"]["passed"] for r in results)
    rss_passed_all = all(r["rss"]["passed"] for r in results)
    mrss_passed_all = all(r["modified_rss"]["passed"] for r in results)

    cpk_values = [r["capability"]["cpk"] for r in results if r["capability"]["cpk"] is not None]
    min_cpk = min(cpk_values) if cpk_values else None
    max_ppm = max((r["capability"]["defect_ppm"] for r in results), default=0.0)
    worst_loop = min(results, key=lambda r: r["active_margin_mm"])
    all_recs = [rec for r in results for rec in r["recommendations"]]

    return {
        "assembly_name": assembly_name,
        "pass_criterion": eff_criterion,
        "passed": len(failed_loops) == 0,
        "worst_case_passed": wc_passed_all,
        "rss_passed": rss_passed_all,
        "modified_rss_passed": mrss_passed_all,
        "loop_count": len(results),
        "passed_count": passed_count,
        "failed_count": len(failed_loops),
        "failed_loop_ids": failed_loops,
        "worst_margin_mm": worst_loop["active_margin_mm"],
        "worst_loop_id": worst_loop["loop_id"],
        "min_cpk": round(min_cpk, 3) if min_cpk is not None else None,
        "max_defect_ppm": round(max_ppm, 1),
        "recommendations": all_recs,
        "loops": results,
    }
