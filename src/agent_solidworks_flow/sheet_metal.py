"""Sheet-metal bending kinematics, press-brake tonnage estimator, and laser-cutting quoter.

Zero-dependency engineering calculations covering:
1. Exact K-factor Bend Allowance (BA), Outside Setback (OSSB), Bend Deduction (BD),
   and multi-bend flat-pattern developed length.
2. Curated sheet-metal material library (`Q235B`, `Q355B`, `304SS`, `5052-H32`, `6061-T6`)
   with tensile strength `Rm`, default K-factor, min inner bend radius ratio, and V-die range (`6t..10t`).
3. Air-bending press-brake force (`F_kN = 1.42 * Rm * L_mm * t^2 / (1000 * V_mm)` and metric tons)
   plus V-die minimum flange gate (`min_flange_mm >= 0.7 * V_mm`).
4. Laser cutting time and cost breakdown directly consuming `audit_dxf_file()` metrics.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .neutral_audit import audit_dxf_file
from .quote_basis import (
    PLACEHOLDER,
    RATE_LABELS,
    load_rate_sheet,
    pick_rate,
    quantity_breaks,
)

STANDARD_GRAVITY_M_S2 = 9.80665
AIR_BEND_FORCE_COEFF = 1.42
MIN_FLANGE_V_DIE_RATIO = 0.7
PLACEHOLDER_NOTICE = "Placeholder estimate (unconfirmed)"
SUSPECTED_MULTI_PART_MASS_RATIO = 2.5
SUSPECTED_NESTED_SHEET_MASS_RATIO = 5.0
_THICKNESS_TOL_MM = 0.01


@dataclass(frozen=True, slots=True)
class SheetMetalMaterial:
    """Curated industrial sheet-metal mechanical and fabrication specification."""

    name: str
    category: str
    tensile_strength_rm_mpa: float
    yield_strength_mpa: float
    density_kg_m3: float
    default_k_factor: float
    min_inner_radius_ratio: float
    recommended_v_die_ratio: float
    v_die_min_ratio: float
    v_die_max_ratio: float
    laser_speed_factor: float
    laser_pierce_factor: float
    assist_gas: str
    gas_hourly_rate: float
    default_price_per_kg: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


SHEET_METAL_MATERIALS: dict[str, SheetMetalMaterial] = {
    "Q235B": SheetMetalMaterial(
        name="Q235B",
        category="carbon_steel",
        tensile_strength_rm_mpa=410.0,
        yield_strength_mpa=235.0,
        density_kg_m3=7850.0,
        default_k_factor=0.42,
        min_inner_radius_ratio=1.0,
        recommended_v_die_ratio=8.0,
        v_die_min_ratio=6.0,
        v_die_max_ratio=10.0,
        laser_speed_factor=1.00,
        laser_pierce_factor=1.00,
        assist_gas="O2",
        gas_hourly_rate=18.0,
        default_price_per_kg=5.5,
    ),
    "Q355B": SheetMetalMaterial(
        name="Q355B",
        category="hsla_steel",
        tensile_strength_rm_mpa=520.0,
        yield_strength_mpa=355.0,
        density_kg_m3=7850.0,
        default_k_factor=0.43,
        min_inner_radius_ratio=1.2,
        recommended_v_die_ratio=8.0,
        v_die_min_ratio=6.0,
        v_die_max_ratio=10.0,
        laser_speed_factor=0.95,
        laser_pierce_factor=1.05,
        assist_gas="O2",
        gas_hourly_rate=18.0,
        default_price_per_kg=6.2,
    ),
    "304SS": SheetMetalMaterial(
        name="304SS",
        category="stainless_steel",
        tensile_strength_rm_mpa=580.0,
        yield_strength_mpa=210.0,
        density_kg_m3=7930.0,
        default_k_factor=0.45,
        min_inner_radius_ratio=1.0,
        recommended_v_die_ratio=10.0,
        v_die_min_ratio=6.0,
        v_die_max_ratio=10.0,
        laser_speed_factor=0.85,
        laser_pierce_factor=1.25,
        assist_gas="N2",
        gas_hourly_rate=42.0,
        default_price_per_kg=18.5,
    ),
    "5052-H32": SheetMetalMaterial(
        name="5052-H32",
        category="aluminum",
        tensile_strength_rm_mpa=230.0,
        yield_strength_mpa=193.0,
        density_kg_m3=2680.0,
        default_k_factor=0.40,
        min_inner_radius_ratio=1.0,
        recommended_v_die_ratio=6.0,
        v_die_min_ratio=6.0,
        v_die_max_ratio=10.0,
        laser_speed_factor=0.82,
        laser_pierce_factor=1.15,
        assist_gas="N2",
        gas_hourly_rate=42.0,
        default_price_per_kg=24.0,
    ),
    "6061-T6": SheetMetalMaterial(
        name="6061-T6",
        category="aluminum",
        tensile_strength_rm_mpa=310.0,
        yield_strength_mpa=276.0,
        density_kg_m3=2700.0,
        default_k_factor=0.42,
        min_inner_radius_ratio=2.0,
        recommended_v_die_ratio=8.0,
        v_die_min_ratio=6.0,
        v_die_max_ratio=10.0,
        laser_speed_factor=0.78,
        laser_pierce_factor=1.20,
        assist_gas="N2",
        gas_hourly_rate=42.0,
        default_price_per_kg=26.0,
    ),
}

_MATERIAL_ALIASES: dict[str, str] = {
    "q235": "Q235B",
    "q235b": "Q235B",
    "q355": "Q355B",
    "q355b": "Q355B",
    "304": "304SS",
    "304ss": "304SS",
    "sus304": "304SS",
    "ss304": "304SS",
    "aisi304": "304SS",
    "aisi 304": "304SS",
    "5052": "5052-H32",
    "5052h32": "5052-H32",
    "5052-h32": "5052-H32",
    "al5052": "5052-H32",
    "6061": "6061-T6",
    "6061t6": "6061-T6",
    "6061-t6": "6061-T6",
    "al6061": "6061-T6",
    "aluminum 6061": "6061-T6",
}


def list_sheet_metal_materials() -> list[dict[str, Any]]:
    """Return all curated sheet-metal material records."""
    return [m.to_dict() for m in SHEET_METAL_MATERIALS.values()]


def resolve_sheet_metal_material(material: str) -> SheetMetalMaterial:
    """Resolve a material name or alias into a curated `SheetMetalMaterial`."""
    raw = str(material or "").strip()
    if raw in SHEET_METAL_MATERIALS:
        return SHEET_METAL_MATERIALS[raw]
    key = raw.lower()
    canonical = _MATERIAL_ALIASES.get(key)
    if canonical is None:
        compact = key.replace("_", "").replace(" ", "")
        canonical = _MATERIAL_ALIASES.get(compact)
    if canonical and canonical in SHEET_METAL_MATERIALS:
        return SHEET_METAL_MATERIALS[canonical]
    raise ValueError(
        f"Unsupported sheet-metal material '{material}'. "
        f"Supported: {list(SHEET_METAL_MATERIALS)}."
    )


def _positive_float(val: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"'{label}' must be numeric, got {val!r}.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{label}' must be a valid number, got {val!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"'{label}' must be finite, got {val!r}.")
    if allow_zero:
        if num < 0.0:
            raise ValueError(f"'{label}' must be >= 0, got {num}.")
    else:
        if num <= 0.0:
            raise ValueError(f"'{label}' must be > 0, got {num}.")
    return num


def compute_bend_geometry(
    *,
    thickness_mm: float,
    inside_radius_mm: float,
    angle_deg: float = 90.0,
    k_factor: float = 0.42,
) -> dict[str, float]:
    """Compute exact Bend Allowance (BA), Outside Setback (OSSB), and Bend Deduction (BD)."""
    t = _positive_float(thickness_mm, "thickness_mm")
    r_in = _positive_float(inside_radius_mm, "inside_radius_mm", allow_zero=True)
    ang = _positive_float(angle_deg, "angle_deg")
    if ang >= 180.0:
        raise ValueError(f"'angle_deg' must be in (0, 180) degrees, got {ang}.")
    k = _positive_float(k_factor, "k_factor")
    if k > 1.0:
        raise ValueError(f"'k_factor' must be in (0, 1.0], got {k}.")

    ang_rad = math.radians(ang)
    ba_mm = ang_rad * (r_in + k * t)
    ossb_mm = math.tan(ang_rad / 2.0) * (r_in + t)
    bd_mm = 2.0 * ossb_mm - ba_mm
    return {
        "bend_allowance_mm": ba_mm,
        "outside_setback_mm": ossb_mm,
        "bend_deduction_mm": bd_mm,
    }


def estimate_air_bending_force(
    *,
    tensile_strength_rm_mpa: float,
    bend_length_mm: float,
    thickness_mm: float,
    v_die_mm: float,
) -> dict[str, float]:
    """Estimate air-bending press-brake force in kN and metric tonnes."""
    rm = _positive_float(tensile_strength_rm_mpa, "tensile_strength_rm_mpa")
    length = _positive_float(bend_length_mm, "bend_length_mm")
    t = _positive_float(thickness_mm, "thickness_mm")
    v_die = _positive_float(v_die_mm, "v_die_mm")

    force_kn = AIR_BEND_FORCE_COEFF * rm * length * (t**2) / (1000.0 * v_die)
    force_tonnes = force_kn / STANDARD_GRAVITY_M_S2
    return {
        "press_force_kn": force_kn,
        "press_force_tonnes": force_tonnes,
    }


def calculate_sheet_metal_bend(
    *,
    thickness_mm: float,
    material: str = "Q235B",
    inside_radius_mm: float | None = None,
    angle_deg: float = 90.0,
    k_factor: float | None = None,
    bend_length_mm: float = 100.0,
    v_die_mm: float | None = None,
    legs_mm: Sequence[float] | None = None,
    bends: Sequence[dict[str, Any]] | None = None,
    flange_lengths_mm: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compute sheet-metal bend math, flat-pattern developed length, V-die flange gate, and tonnage."""
    mat = resolve_sheet_metal_material(material)
    t = _positive_float(thickness_mm, "thickness_mm")
    default_k = mat.default_k_factor if k_factor is None else _positive_float(k_factor, "k_factor")
    default_r = (
        round(t * mat.min_inner_radius_ratio, 4)
        if inside_radius_mm is None
        else _positive_float(inside_radius_mm, "inside_radius_mm", allow_zero=True)
    )
    default_angle = _positive_float(angle_deg, "angle_deg")
    default_bend_len = _positive_float(bend_length_mm, "bend_length_mm")

    v_min_6t = round(mat.v_die_min_ratio * t, 4)
    v_max_10t = round(mat.v_die_max_ratio * t, 4)
    v_rec = round(mat.recommended_v_die_ratio * t, 4)
    eff_v_die = v_rec if v_die_mm is None else _positive_float(v_die_mm, "v_die_mm")
    min_flange_req = round(MIN_FLANGE_V_DIE_RATIO * eff_v_die, 4)
    min_inner_r_req = round(mat.min_inner_radius_ratio * t, 4)

    parsed_legs: list[float] | None = None
    if legs_mm is not None:
        if len(legs_mm) < 1:
            raise ValueError("'legs_mm' must contain at least 1 leg length when provided.")
        parsed_legs = [_positive_float(v, f"legs_mm[{i}]") for i, v in enumerate(legs_mm)]

    bend_specs: list[dict[str, Any]] = []
    if bends is not None:
        if len(bends) == 0 and (parsed_legs is None or len(parsed_legs) > 1):
            raise ValueError("'bends' must contain at least one bend specification.")
        if parsed_legs is not None and len(parsed_legs) != len(bends) + 1:
            raise ValueError(
                f"'legs_mm' count ({len(parsed_legs)}) must equal len(bends) + 1 ({len(bends) + 1})."
            )
        for idx, raw_b in enumerate(bends):
            if not isinstance(raw_b, dict):
                raise ValueError(f"bends[{idx}] must be a dict.")
            bend_specs.append(dict(raw_b))
    else:
        bend_count = (len(parsed_legs) - 1) if (parsed_legs is not None and len(parsed_legs) >= 2) else 1
        bend_specs = [
            {
                "angle_deg": default_angle,
                "inside_radius_mm": default_r,
                "k_factor": default_k,
                "bend_length_mm": default_bend_len,
                "v_die_mm": eff_v_die,
            }
            for _ in range(bend_count)
        ]

    warnings: list[dict[str, str]] = []
    computed_bends: list[dict[str, Any]] = []
    v_dies_used: list[float] = []

    for idx, spec in enumerate(bend_specs, start=1):
        b_ang = _positive_float(spec.get("angle_deg", default_angle), f"bends[{idx - 1}].angle_deg")
        b_rad = _positive_float(
            spec.get("inside_radius_mm", default_r),
            f"bends[{idx - 1}].inside_radius_mm",
            allow_zero=True,
        )
        b_k = _positive_float(spec.get("k_factor", default_k), f"bends[{idx - 1}].k_factor")
        b_len = _positive_float(
            spec.get("bend_length_mm", default_bend_len), f"bends[{idx - 1}].bend_length_mm"
        )
        b_v = _positive_float(spec.get("v_die_mm", eff_v_die), f"bends[{idx - 1}].v_die_mm")
        v_dies_used.append(b_v)

        geom = compute_bend_geometry(
            thickness_mm=t,
            inside_radius_mm=b_rad,
            angle_deg=b_ang,
            k_factor=b_k,
        )
        force = estimate_air_bending_force(
            tensile_strength_rm_mpa=mat.tensile_strength_rm_mpa,
            bend_length_mm=b_len,
            thickness_mm=t,
            v_die_mm=b_v,
        )
        b_warns: list[str] = []
        if b_rad + 1e-9 < min_inner_r_req:
            msg = (
                f"Bend #{idx} inside radius {b_rad:.3f} mm < material minimum "
                f"{min_inner_r_req:.3f} mm ({mat.min_inner_radius_ratio:g}*t for {mat.name})."
            )
            b_warns.append(msg)
            warnings.append({"code": "TIGHT_INNER_RADIUS", "severity": "warning", "message": msg})
        if b_v + 1e-9 < v_min_6t or b_v - 1e-9 > v_max_10t:
            msg = (
                f"Bend #{idx} V-die {b_v:.3f} mm is outside recommended 6t..10t range "
                f"[{v_min_6t:.3f}, {v_max_10t:.3f}] mm."
            )
            b_warns.append(msg)
            warnings.append({"code": "V_DIE_OUT_OF_RANGE", "severity": "warning", "message": msg})

        computed_bends.append(
            {
                "index": idx,
                "angle_deg": round(b_ang, 4),
                "inside_radius_mm": round(b_rad, 4),
                "k_factor": round(b_k, 4),
                "bend_length_mm": round(b_len, 4),
                "v_die_mm": round(b_v, 4),
                "min_flange_mm": round(MIN_FLANGE_V_DIE_RATIO * b_v, 4),
                "bend_allowance_mm": round(geom["bend_allowance_mm"], 4),
                "bend_deduction_mm": round(geom["bend_deduction_mm"], 4),
                "outside_setback_mm": round(geom["outside_setback_mm"], 4),
                "press_force_kn": round(force["press_force_kn"], 3),
                "press_force_tonnes": round(force["press_force_tonnes"], 3),
                "warnings": b_warns,
            }
        )

    # Check V-die minimum flange gate against provided flange lengths or OML legs
    flange_checks: list[float] | None = None
    if flange_lengths_mm is not None:
        flange_checks = [
            _positive_float(v, f"flange_lengths_mm[{i}]")
            for i, v in enumerate(flange_lengths_mm)
        ]
    elif parsed_legs is not None:
        flange_checks = list(parsed_legs)

    flange_gate_passed = True
    flange_violations: list[dict[str, Any]] = []
    if flange_checks is not None:
        max_min_flange = max(MIN_FLANGE_V_DIE_RATIO * v for v in v_dies_used) if v_dies_used else min_flange_req
        for f_idx, fl_val in enumerate(flange_checks, start=1):
            if fl_val + 1e-9 < max_min_flange:
                flange_gate_passed = False
                msg = (
                    f"Flange #{f_idx} length {fl_val:.3f} mm < V-die minimum flange "
                    f"{max_min_flange:.3f} mm (0.7 * V)."
                )
                flange_violations.append(
                    {"flange_index": f_idx, "flange_mm": round(fl_val, 4), "min_flange_mm": round(max_min_flange, 4)}
                )
                warnings.append({"code": "V_DIE_MIN_FLANGE", "severity": "warning", "message": msg})

    # Compute multi-bend developed length & per-leg straight segments
    developed_length_mm: float | None = None
    flat_segments_mm: list[float] | None = None
    if parsed_legs is not None:
        total_bd_raw = sum(
            compute_bend_geometry(
                thickness_mm=t,
                inside_radius_mm=b["inside_radius_mm"],
                angle_deg=b["angle_deg"],
                k_factor=b["k_factor"],
            )["bend_deduction_mm"]
            for b in computed_bends
        )
        developed_length_mm = round(sum(parsed_legs) - total_bd_raw, 4)

        flat_segments_mm = []
        for idx, leg_val in enumerate(parsed_legs):
            left_ossb = computed_bends[idx - 1]["outside_setback_mm"] if idx > 0 and idx - 1 < len(computed_bends) else 0.0
            right_ossb = computed_bends[idx]["outside_setback_mm"] if idx < len(computed_bends) else 0.0
            seg = round(leg_val - left_ossb - right_ossb, 4)
            flat_segments_mm.append(seg)
            if seg < -1e-6:
                warnings.append(
                    {
                        "code": "NEGATIVE_FLAT_SEGMENT",
                        "severity": "warning",
                        "message": (
                            f"Leg #{idx + 1} ({leg_val:.3f} mm) is shorter than adjacent "
                            f"outside setbacks ({left_ossb + right_ossb:.3f} mm)."
                        ),
                    }
                )

    total_ba = round(sum(b["bend_allowance_mm"] for b in computed_bends), 4)
    total_bd = round(sum(b["bend_deduction_mm"] for b in computed_bends), 4)
    primary_ossb = computed_bends[0]["outside_setback_mm"] if computed_bends else 0.0
    total_ossb = round(sum(b["outside_setback_mm"] for b in computed_bends), 4)
    peak_force_kn = max((b["press_force_kn"] for b in computed_bends), default=0.0)
    peak_force_tonnes = max((b["press_force_tonnes"] for b in computed_bends), default=0.0)
    total_force_kn = round(sum(b["press_force_kn"] for b in computed_bends), 3)

    return {
        "material": mat.to_dict(),
        "thickness_mm": round(t, 4),
        "k_factor": round(default_k, 4),
        "v_die_mm": round(eff_v_die, 4),
        "v_die_range_mm": {
            "min_6t_mm": v_min_6t,
            "max_10t_mm": v_max_10t,
            "recommended_mm": v_rec,
        },
        "min_inner_radius_mm": min_inner_r_req,
        "min_flange_mm": min_flange_req,
        "flange_gate_passed": flange_gate_passed,
        "flange_violations": flange_violations,
        "bend_count": len(computed_bends),
        "bends": computed_bends,
        "bend_allowance_mm": total_ba,
        "bend_deduction_mm": total_bd,
        "outside_setback_mm": primary_ossb,
        "total_outside_setback_mm": total_ossb,
        "legs_mm": [round(x, 4) for x in parsed_legs] if parsed_legs is not None else None,
        "flat_segments_mm": flat_segments_mm,
        "developed_length_mm": developed_length_mm,
        "press_force_kn": round(peak_force_kn, 3),
        "press_force_tonnes": round(peak_force_tonnes, 3),
        "total_bend_force_kn": total_force_kn,
        "warnings": warnings,
        "warning_count": len(warnings),
        "passed": flange_gate_passed and len(warnings) == 0,
    }


def _coerce_positive_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0.0 else None


def _inspect_part_props_input(
    part_props: dict[str, Any] | str | Path | None,
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """Normalize optional CAD part-property metadata and extract hard read failures & cautions.

    Accepts either a single part record dict (with optional `mass_kg`, `thickness_mm`, `material`,
    `read_errors`, `issues`) or a batch summary dict/JSON path (`failed_count`, `failed`,
    `incomplete_reasons`, `parts`).
    """
    if part_props is None:
        return None, [], []
    raw = (
        json.loads(Path(part_props).read_text(encoding="utf-8-sig"))
        if isinstance(part_props, (str, Path))
        else dict(part_props)
    )
    if not isinstance(raw, dict):
        raise ValueError("`part_props` must be a dict or JSON file path.")

    doubts: list[str] = []
    warnings: list[str] = []

    failed_count = int(raw.get("failed_count") or 0)
    failed_list = raw.get("failed")
    if isinstance(failed_list, list):
        failed_count = max(failed_count, len(failed_list))
    if failed_count > 0:
        msg = f"Part property batch has {failed_count} failed read(s); downgrading quote to placeholder."
        doubts.append(msg)
        warnings.append(msg)

    incomplete = [str(r).strip() for r in (raw.get("incomplete_reasons") or []) if str(r).strip()]
    if incomplete or bool(raw.get("is_incomplete")):
        detail = "; ".join(incomplete) if incomplete else "incomplete part property scan"
        msg = f"Part property scan is incomplete ({detail}); downgrading quote to placeholder."
        doubts.append(msg)
        warnings.append(msg)

    read_errors = [str(e).strip() for e in (raw.get("read_errors") or []) if str(e).strip()]
    if read_errors:
        msg = f"Part property read failed ({read_errors[0]}); rejecting model properties and downgrading quote to placeholder."
        doubts.append(msg)
        warnings.append(msg)
        return None, doubts, warnings

    if raw.get("ok") is False or str(raw.get("status") or "").lower() in ("failed", "error", "read_failed"):
        err_msg = str(raw.get("error") or raw.get("reason") or "part property read failed").strip()
        msg = f"Part property record failed ({err_msg}); rejecting model properties and downgrading quote to placeholder."
        doubts.append(msg)
        warnings.append(msg)
        return None, doubts, warnings

    part_record = raw
    if isinstance(raw.get("part"), dict):
        part_record = raw["part"]
    elif isinstance(raw.get("parts"), list) and len(raw["parts"]) == 1 and isinstance(raw["parts"][0], dict):
        part_record = raw["parts"][0]
        rec_errs = [str(e).strip() for e in (part_record.get("read_errors") or []) if str(e).strip()]
        if rec_errs:
            msg = f"Matched part property record has read errors ({rec_errs[0]}); downgrading quote to placeholder."
            doubts.append(msg)
            warnings.append(msg)
            return None, doubts, warnings

    return part_record, doubts, warnings


def estimate_laser_quote(
    *,
    dxf_metrics: dict[str, Any] | None = None,
    dxf_path: str | Path | None = None,
    cut_length_mm: float | None = None,
    pierces: int | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    material: str | None = "Q235B",
    thickness_mm: float | None = 2.0,
    quantity: int = 1,
    machine_hourly_rate: float | None = None,
    material_price_per_kg: float | None = None,
    scrap_factor: float = 1.15,
    nozzle_wear_per_pierce: float | None = None,
    setup_cost: float = 0.0,
    currency: str = "CNY",
    rate_sheet: dict[str, Any] | str | Path | None = None,
    quantities: list[int] | None = None,
    part_props: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """Estimate laser cutting pierce time, cut time, sheet area, mass, and cost breakdown.

    Hardened fallback rules (v0.4.0):
    - Unsourced rates, missing outer frame (square-from-perimeter fallback), abnormal
      drawing-vs-model weight ratios (2.5x..5.0x multi-part warning, >5.0x nested-sheet
      rejection), or failed/incomplete part property reads automatically downgrade
      `price_status` to `"placeholder"` instead of `"confirmed"`.
    - Explicit `material=None` or `thickness_mm=None` (when not inferable) returns
      `quotable=False`, `price_status="not_quotable"`, and `cost_breakdown=None`.
    """
    if dxf_metrics is None and dxf_path is not None:
        dxf_metrics = audit_dxf_file(dxf_path)

    sheet = load_rate_sheet(rate_sheet)
    qty = int(quantity)
    if qty < 1:
        raise ValueError(f"'quantity' must be >= 1, got {quantity}.")
    sf = _positive_float(scrap_factor, "scrap_factor")
    if sf < 1.0:
        raise ValueError(f"'scrap_factor' must be >= 1.0, got {sf}.")
    for label, val in (
        ("machine_hourly_rate", machine_hourly_rate),
        ("nozzle_wear_per_pierce", nozzle_wear_per_pierce),
        ("material_price_per_kg", material_price_per_kg),
    ):
        if val is not None:
            _positive_float(val, label, allow_zero=True)
    setup_val = _positive_float(setup_cost, "setup_cost", allow_zero=True)

    raw_cut = cut_length_mm if cut_length_mm is not None else (dxf_metrics or {}).get("total_cut_length_mm")
    raw_pierces = pierces if pierces is not None else (dxf_metrics or {}).get("estimated_pierces", 1)
    if raw_cut is None:
        raise ValueError("Must provide 'dxf_metrics', 'dxf_path', or explicit 'cut_length_mm'.")

    eff_cut_len = _positive_float(raw_cut, "cut_length_mm")
    eff_pierces = int(raw_pierces)
    if eff_pierces < 0:
        raise ValueError(f"'pierces' must be >= 0, got {eff_pierces}.")

    raw_w = _coerce_positive_float(width_mm if width_mm is not None else (dxf_metrics or {}).get("width_mm"))
    raw_h = _coerce_positive_float(height_mm if height_mm is not None else (dxf_metrics or {}).get("height_mm"))
    bbox_area_val = _coerce_positive_float((dxf_metrics or {}).get("bbox_area_mm2")) if dxf_metrics else None
    has_real_bbox = False
    if raw_w is not None and raw_h is not None:
        eff_w = raw_w
        eff_h = raw_h
        net_area_mm2 = eff_w * eff_h
        has_real_bbox = True
    elif bbox_area_val is not None:
        eff_w = raw_w or 0.0
        eff_h = raw_h or 0.0
        net_area_mm2 = bbox_area_val
        has_real_bbox = True
    else:
        # Approximate square blank perimeter fallback if no bbox provided
        side = eff_cut_len / 4.0
        eff_w = side
        eff_h = side
        net_area_mm2 = side * side

    matched_part, model_doubts, part_props_warnings = _inspect_part_props_input(part_props)
    part_props_status = "not_provided" if part_props is None else ("matched" if matched_part is not None else "part_read_failed")
    mass_ratio: float | None = None

    if matched_part is not None:
        nested_reasons: list[str] = []
        multi_part_warning: str | None = None
        border_count = int((dxf_metrics or {}).get("sheet_border_count") or 0)
        if border_count > 0:
            nested_reasons.append(f"drawing contains {border_count} full-sheet border(s)")

        part_label = str(matched_part.get("name") or matched_part.get("part_no") or "model_part").strip()
        model_mass = _coerce_positive_float(matched_part.get("mass_kg"))
        cand_t = _coerce_positive_float(thickness_mm) if thickness_mm is not None else _coerce_positive_float(matched_part.get("thickness_mm"))
        cand_mat_name = material or matched_part.get("material") or matched_part.get("material_assigned")
        cand_density: float | None = 7850.0
        if cand_mat_name:
            try:
                cand_density = resolve_sheet_metal_material(str(cand_mat_name)).density_kg_m3
            except ValueError:
                cand_density = None

        if has_real_bbox and model_mass is not None and cand_t is not None and cand_density is not None:
            est_drawing_mass_kg = (net_area_mm2 * cand_t * 1e-9) * cand_density
            mass_ratio = round(est_drawing_mass_kg / model_mass, 3)
            if mass_ratio > SUSPECTED_NESTED_SHEET_MASS_RATIO + 1e-9:
                nested_reasons.append(
                    f"estimated drawing mass {est_drawing_mass_kg:.2f} kg is {mass_ratio:.1f}x model part '{part_label}' "
                    f"({model_mass:g} kg), exceeding {SUSPECTED_NESTED_SHEET_MASS_RATIO:g}x threshold"
                )
            elif mass_ratio > SUSPECTED_MULTI_PART_MASS_RATIO + 1e-9:
                multi_part_warning = (
                    f"Suspected multi-part drawing: estimated mass {est_drawing_mass_kg:.2f} kg is {mass_ratio:.1f}x "
                    f"model part '{part_label}' ({model_mass:g} kg), exceeding {SUSPECTED_MULTI_PART_MASS_RATIO:g}x threshold; "
                    "downgrading quote to placeholder."
                )

        if nested_reasons:
            warn_msg = f"Suspected nested full-sheet drawing ({'; '.join(nested_reasons)}); rejecting single-part model properties."
            part_props_status = "suspected_nested_sheet"
            matched_part = None
            part_props_warnings.append(warn_msg)
            model_doubts.append(warn_msg)
        elif multi_part_warning:
            part_props_status = "suspected_multi_part"
            part_props_warnings.append(multi_part_warning)
            model_doubts.append(multi_part_warning)

    blockers: list[dict[str, str]] = []
    verdict = (dxf_metrics or {}).get("verdict")
    if verdict is not None and (verdict != "PASS" or (dxf_metrics or {}).get("lost_contour")):
        blockers.append({"code": "DRAWING_NOT_PASSED", "message": f"Drawing inspection verdict is {verdict}."})

    eff_mat_raw = material
    if eff_mat_raw is None and matched_part is not None:
        eff_mat_raw = matched_part.get("material") or matched_part.get("material_assigned")
    mat: SheetMetalMaterial | None = None
    if eff_mat_raw is None:
        blockers.append({"code": "MATERIAL_MISSING", "message": "Material is missing and cannot be inferred."})
    else:
        mat = resolve_sheet_metal_material(str(eff_mat_raw))

    eff_t_val = thickness_mm
    if eff_t_val is None and matched_part is not None:
        eff_t_val = _coerce_positive_float(matched_part.get("thickness_mm"))
    t: float | None = None
    if eff_t_val is None:
        blockers.append({"code": "THICKNESS_MISSING", "message": "Sheet thickness_mm is missing and cannot be inferred."})
    else:
        t = _positive_float(eff_t_val, "thickness_mm")
        if matched_part is not None:
            model_t = _coerce_positive_float(matched_part.get("thickness_mm"))
            if model_t is not None and abs(t - model_t) > _THICKNESS_TOL_MM:
                msg = f"Specified thickness {t:g} mm conflicts with model part thickness {model_t:g} mm; downgrading quote to placeholder."
                part_props_warnings.append(msg)
                model_doubts.append(msg)

    cut_length_source = (
        "manual"
        if cut_length_mm is not None
        else str((dxf_metrics or {}).get("cut_length_source") or "measured")
    )
    bbox_source = "measured" if has_real_bbox else "cut_length_square_estimate"

    if mat is None or t is None or blockers:
        reasons = "; ".join(b["message"] for b in blockers)
        return {
            "quotable": False,
            "price_status": "not_quotable",
            "price_notice": f"Not quotable: {reasons}.",
            "price_doubts": [b["message"] for b in blockers],
            "blockers": blockers,
            "material": mat.name if mat else None,
            "thickness_mm": round(t, 4) if t is not None else None,
            "quantity": qty,
            "currency": currency,
            "source_dxf": (dxf_metrics or {}).get("name"),
            "cut_length_mm": round(eff_cut_len, 3),
            "cut_length_source": cut_length_source,
            "pierces": eff_pierces,
            "part_bbox_mm": [round(eff_w, 3), round(eff_h, 3)],
            "bbox_source": bbox_source,
            "part_props_status": part_props_status,
            "part_props_mass_ratio": mass_ratio,
            "part_props_warnings": part_props_warnings,
            "cost_breakdown": None,
            "quantity_breaks": [],
        }

    rates = {
        "material_price_per_kg": pick_rate(
            "material_price_per_kg",
            sourced=(sheet.get("materials") or {}).get(mat.name.upper()),
            override=material_price_per_kg,
            default=mat.default_price_per_kg,
        ),
        "machine_hourly_rate": pick_rate(
            "machine_hourly_rate",
            sourced=sheet.get("machine_hourly_rate"),
            override=machine_hourly_rate,
            default=240.0,
        ),
        "gas_hourly_rate": pick_rate(
            "gas_hourly_rate",
            sourced=(sheet.get("gas_hourly_rate") or {}).get(mat.assist_gas.upper()),
            override=None,
            default=mat.gas_hourly_rate,
        ),
        "nozzle_wear_per_pierce": pick_rate(
            "nozzle_wear_per_pierce",
            sourced=sheet.get("nozzle_wear_per_pierce"),
            override=nozzle_wear_per_pierce,
            default=0.03,
        ),
    }
    hourly_rate = rates["machine_hourly_rate"].value
    wear_per_pierce = rates["nozzle_wear_per_pierce"].value
    mat_price_kg = rates["material_price_per_kg"].value
    gas_rate = rates["gas_hourly_rate"].value

    unsourced = [RATE_LABELS[name] for name, rate in rates.items() if not rate.confirmed]
    doubts: list[str] = []
    if unsourced:
        doubts.append(f"unsourced rate(s): {', '.join(unsourced)}")
    if cut_length_source == "bbox_perimeter_estimate":
        doubts.append("cut length estimated from bounding box perimeter")
    elif cut_length_source == "manual":
        doubts.append("cut length supplied manually")
    if not has_real_bbox:
        doubts.append("missing outer frame bbox; material area estimated as square from cut perimeter")
    if int((dxf_metrics or {}).get("dangling_endpoint_count") or 0) > 0:
        doubts.append(
            f"drawing has {int((dxf_metrics or {})['dangling_endpoint_count'])} dangling endpoint(s); cut length may include non-cut lines"
        )
    if int((dxf_metrics or {}).get("sheet_border_count") or 0) > 0:
        doubts.append(
            f"drawing contains {int((dxf_metrics or {})['sheet_border_count'])} full-sheet border(s)"
        )
    doubts.extend(model_doubts)

    price_status = PLACEHOLDER if doubts else "confirmed"
    price_notice = f"{PLACEHOLDER_NOTICE}: {'; '.join(doubts)}" if doubts else ""

    gross_area_mm2 = net_area_mm2 * sf
    sheet_area_m2 = gross_area_mm2 / 1_000_000.0
    net_mass_kg = (net_area_mm2 * t * 1e-9) * mat.density_kg_m3
    gross_mass_kg = (gross_area_mm2 * t * 1e-9) * mat.density_kg_m3

    # Fiber laser speed & pierce time curves (strictly monotonic with thickness)
    base_speed_mm_min = max(250.0, min(14000.0, 14000.0 / (t**1.05)))
    cut_speed_mm_min = base_speed_mm_min * mat.laser_speed_factor
    cut_speed_mm_s = cut_speed_mm_min / 60.0

    pierce_time_per_hit_s = (0.12 + 0.045 * (t**1.45)) * mat.laser_pierce_factor
    pierce_time_s = eff_pierces * pierce_time_per_hit_s
    cut_time_s = eff_cut_len / cut_speed_mm_s
    total_time_s = pierce_time_s + cut_time_s

    material_cost = gross_mass_kg * mat_price_kg
    cutting_cost = (cut_time_s / 3600.0) * hourly_rate
    pierce_cost = (pierce_time_s / 3600.0) * hourly_rate + eff_pierces * wear_per_pierce
    assist_gas_cost = (total_time_s / 3600.0) * gas_rate
    setup_amortized = setup_val / qty
    processing_unit_cost = material_cost + cutting_cost + pierce_cost + assist_gas_cost
    unit_cost = processing_unit_cost + setup_amortized
    total_cost = unit_cost * qty

    return {
        "quotable": True,
        "price_status": price_status,
        "price_notice": price_notice,
        "price_doubts": doubts,
        "blockers": [],
        "material": mat.name,
        "material_category": mat.category,
        "assist_gas": mat.assist_gas,
        "thickness_mm": round(t, 4),
        "quantity": qty,
        "currency": currency,
        "source_dxf": (dxf_metrics or {}).get("name"),
        "cut_length_mm": round(eff_cut_len, 3),
        "cut_length_source": cut_length_source,
        "pierces": eff_pierces,
        "cut_speed_mm_per_min": round(cut_speed_mm_min, 2),
        "cut_speed_mm_per_s": round(cut_speed_mm_s, 3),
        "pierce_time_per_hit_s": round(pierce_time_per_hit_s, 4),
        "pierce_time_s": round(pierce_time_s, 3),
        "cut_time_s": round(cut_time_s, 3),
        "total_time_s": round(total_time_s, 3),
        "part_bbox_mm": [round(eff_w, 3), round(eff_h, 3)],
        "bbox_source": bbox_source,
        "part_props_status": part_props_status,
        "part_props_mass_ratio": mass_ratio,
        "part_props_warnings": part_props_warnings,
        "net_area_mm2": round(net_area_mm2, 2),
        "gross_sheet_area_mm2": round(gross_area_mm2, 2),
        "sheet_area_m2": round(sheet_area_m2, 6),
        "net_mass_kg": round(net_mass_kg, 5),
        "gross_mass_kg": round(gross_mass_kg, 5),
        "rates": {
            "machine_hourly_rate": round(hourly_rate, 2),
            "material_price_per_kg": round(mat_price_kg, 2),
            "gas_hourly_rate": round(gas_rate, 2),
            "scrap_factor": round(sf, 3),
        },
        "rates_basis": {name: rate.to_dict() for name, rate in rates.items()},
        "cost_breakdown": {
            "material_cost": round(material_cost, 4),
            "cutting_cost": round(cutting_cost, 4),
            "pierce_cost": round(pierce_cost, 4),
            "assist_gas_cost": round(assist_gas_cost, 4),
            "processing_unit_cost": round(processing_unit_cost, 4),
            "setup_cost_total": round(setup_val, 4),
            "setup_cost_amortized": round(setup_amortized, 4),
            "unit_cost": round(unit_cost, 4),
            "total_cost": round(total_cost, 4),
        },
        "quantity_breaks": quantity_breaks(
            quantities, processing_unit_cost=processing_unit_cost, setup_cost=setup_val
        ),
    }
