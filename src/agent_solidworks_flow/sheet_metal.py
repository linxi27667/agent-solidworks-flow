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

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .neutral_audit import audit_dxf_file

STANDARD_GRAVITY_M_S2 = 9.80665
AIR_BEND_FORCE_COEFF = 1.42
MIN_FLANGE_V_DIE_RATIO = 0.7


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


def estimate_laser_quote(
    *,
    dxf_metrics: dict[str, Any] | None = None,
    dxf_path: str | Path | None = None,
    cut_length_mm: float | None = None,
    pierces: int | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    material: str = "Q235B",
    thickness_mm: float = 2.0,
    quantity: int = 1,
    machine_hourly_rate: float = 240.0,
    material_price_per_kg: float | None = None,
    scrap_factor: float = 1.15,
    nozzle_wear_per_pierce: float = 0.03,
    setup_cost: float = 0.0,
    currency: str = "CNY",
) -> dict[str, Any]:
    """Estimate laser cutting pierce time, cut time, sheet area, mass, and cost breakdown."""
    if dxf_metrics is None and dxf_path is not None:
        dxf_metrics = audit_dxf_file(dxf_path)

    mat = resolve_sheet_metal_material(material)
    t = _positive_float(thickness_mm, "thickness_mm")
    qty = int(quantity)
    if qty < 1:
        raise ValueError(f"'quantity' must be >= 1, got {quantity}.")
    sf = _positive_float(scrap_factor, "scrap_factor")
    if sf < 1.0:
        raise ValueError(f"'scrap_factor' must be >= 1.0, got {sf}.")
    hourly_rate = _positive_float(machine_hourly_rate, "machine_hourly_rate", allow_zero=True)
    setup_val = _positive_float(setup_cost, "setup_cost", allow_zero=True)
    wear_per_pierce = _positive_float(nozzle_wear_per_pierce, "nozzle_wear_per_pierce", allow_zero=True)

    raw_cut = cut_length_mm if cut_length_mm is not None else (dxf_metrics or {}).get("total_cut_length_mm")
    raw_pierces = pierces if pierces is not None else (dxf_metrics or {}).get("estimated_pierces", 1)
    if raw_cut is None:
        raise ValueError("Must provide 'dxf_metrics', 'dxf_path', or explicit 'cut_length_mm'.")

    eff_cut_len = _positive_float(raw_cut, "cut_length_mm")
    eff_pierces = int(raw_pierces)
    if eff_pierces < 0:
        raise ValueError(f"'pierces' must be >= 0, got {eff_pierces}.")

    eff_w = float(width_mm if width_mm is not None else (dxf_metrics or {}).get("width_mm", 0.0))
    eff_h = float(height_mm if height_mm is not None else (dxf_metrics or {}).get("height_mm", 0.0))
    if eff_w > 0.0 and eff_h > 0.0:
        net_area_mm2 = eff_w * eff_h
    elif dxf_metrics and float(dxf_metrics.get("bbox_area_mm2", 0.0)) > 0.0:
        net_area_mm2 = float(dxf_metrics["bbox_area_mm2"])
    else:
        # Approximate square blank perimeter fallback if no bbox provided
        side = eff_cut_len / 4.0
        eff_w = side
        eff_h = side
        net_area_mm2 = side * side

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

    mat_price_kg = (
        mat.default_price_per_kg
        if material_price_per_kg is None
        else _positive_float(material_price_per_kg, "material_price_per_kg", allow_zero=True)
    )
    material_cost = gross_mass_kg * mat_price_kg
    cutting_cost = (cut_time_s / 3600.0) * hourly_rate
    pierce_cost = (pierce_time_s / 3600.0) * hourly_rate + eff_pierces * wear_per_pierce
    assist_gas_cost = (total_time_s / 3600.0) * mat.gas_hourly_rate
    setup_amortized = setup_val / qty
    unit_cost = material_cost + cutting_cost + pierce_cost + assist_gas_cost + setup_amortized
    total_cost = unit_cost * qty

    return {
        "material": mat.name,
        "material_category": mat.category,
        "assist_gas": mat.assist_gas,
        "thickness_mm": round(t, 4),
        "quantity": qty,
        "currency": currency,
        "source_dxf": (dxf_metrics or {}).get("name"),
        "cut_length_mm": round(eff_cut_len, 3),
        "pierces": eff_pierces,
        "cut_speed_mm_per_min": round(cut_speed_mm_min, 2),
        "cut_speed_mm_per_s": round(cut_speed_mm_s, 3),
        "pierce_time_per_hit_s": round(pierce_time_per_hit_s, 4),
        "pierce_time_s": round(pierce_time_s, 3),
        "cut_time_s": round(cut_time_s, 3),
        "total_time_s": round(total_time_s, 3),
        "part_bbox_mm": [round(eff_w, 3), round(eff_h, 3)],
        "net_area_mm2": round(net_area_mm2, 2),
        "gross_sheet_area_mm2": round(gross_area_mm2, 2),
        "sheet_area_m2": round(sheet_area_m2, 6),
        "net_mass_kg": round(net_mass_kg, 5),
        "gross_mass_kg": round(gross_mass_kg, 5),
        "rates": {
            "machine_hourly_rate": round(hourly_rate, 2),
            "material_price_per_kg": round(mat_price_kg, 2),
            "gas_hourly_rate": round(mat.gas_hourly_rate, 2),
            "scrap_factor": round(sf, 3),
        },
        "cost_breakdown": {
            "material_cost": round(material_cost, 4),
            "cutting_cost": round(cutting_cost, 4),
            "pierce_cost": round(pierce_cost, 4),
            "assist_gas_cost": round(assist_gas_cost, 4),
            "setup_cost_amortized": round(setup_amortized, 4),
            "unit_cost": round(unit_cost, 4),
            "total_cost": round(total_cost, 4),
        },
    }
