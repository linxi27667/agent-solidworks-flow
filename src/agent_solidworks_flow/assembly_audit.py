"""Assembly hole-mate concentricity and fastener compatibility auditor."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

# Combined ISO 273 clearance + ISO 261/272 tap-drill & head-diameter reference (mm)
METRIC_MATE_TABLE: dict[str, dict[str, float]] = {
    "M2": {"nominal_mm": 2.0, "tap_drill_mm": 1.6, "close_mm": 2.2, "medium_mm": 2.4, "loose_mm": 2.6, "head_diameter_mm": 3.8},
    "M2.5": {"nominal_mm": 2.5, "tap_drill_mm": 2.05, "close_mm": 2.7, "medium_mm": 2.9, "loose_mm": 3.1, "head_diameter_mm": 4.5},
    "M3": {"nominal_mm": 3.0, "tap_drill_mm": 2.5, "close_mm": 3.2, "medium_mm": 3.4, "loose_mm": 3.6, "head_diameter_mm": 5.5},
    "M4": {"nominal_mm": 4.0, "tap_drill_mm": 3.3, "close_mm": 4.3, "medium_mm": 4.5, "loose_mm": 4.8, "head_diameter_mm": 7.0},
    "M5": {"nominal_mm": 5.0, "tap_drill_mm": 4.2, "close_mm": 5.3, "medium_mm": 5.5, "loose_mm": 5.8, "head_diameter_mm": 8.5},
    "M6": {"nominal_mm": 6.0, "tap_drill_mm": 5.0, "close_mm": 6.4, "medium_mm": 6.6, "loose_mm": 7.0, "head_diameter_mm": 10.0},
    "M8": {"nominal_mm": 8.0, "tap_drill_mm": 6.8, "close_mm": 8.4, "medium_mm": 9.0, "loose_mm": 10.0, "head_diameter_mm": 13.0},
    "M10": {"nominal_mm": 10.0, "tap_drill_mm": 8.5, "close_mm": 10.5, "medium_mm": 11.0, "loose_mm": 12.0, "head_diameter_mm": 16.0},
    "M12": {"nominal_mm": 12.0, "tap_drill_mm": 10.2, "close_mm": 13.0, "medium_mm": 13.5, "loose_mm": 14.5, "head_diameter_mm": 18.0},
    "M14": {"nominal_mm": 14.0, "tap_drill_mm": 12.0, "close_mm": 15.0, "medium_mm": 15.5, "loose_mm": 16.5, "head_diameter_mm": 21.0},
    "M16": {"nominal_mm": 16.0, "tap_drill_mm": 14.0, "close_mm": 17.0, "medium_mm": 17.5, "loose_mm": 18.5, "head_diameter_mm": 24.0},
    "M18": {"nominal_mm": 18.0, "tap_drill_mm": 15.5, "close_mm": 19.0, "medium_mm": 20.0, "loose_mm": 21.0, "head_diameter_mm": 27.0},
    "M20": {"nominal_mm": 20.0, "tap_drill_mm": 17.5, "close_mm": 21.0, "medium_mm": 22.0, "loose_mm": 24.0, "head_diameter_mm": 30.0},
    "M22": {"nominal_mm": 22.0, "tap_drill_mm": 19.5, "close_mm": 23.0, "medium_mm": 24.0, "loose_mm": 26.0, "head_diameter_mm": 33.0},
    "M24": {"nominal_mm": 24.0, "tap_drill_mm": 21.0, "close_mm": 25.0, "medium_mm": 26.0, "loose_mm": 28.0, "head_diameter_mm": 36.0},
    "M27": {"nominal_mm": 27.0, "tap_drill_mm": 24.0, "close_mm": 28.0, "medium_mm": 30.0, "loose_mm": 32.0, "head_diameter_mm": 40.0},
    "M30": {"nominal_mm": 30.0, "tap_drill_mm": 26.5, "close_mm": 31.0, "medium_mm": 33.0, "loose_mm": 35.0, "head_diameter_mm": 45.0},
}

_FASTENER_RE = re.compile(r"^(M\d+(?:\.\d+)?)", re.IGNORECASE)
_TAPPED_TYPES = {"threaded", "tapped", "tap", "pilot", "self_tap", "nut"}


@dataclass(slots=True)
class NormalizedHole:
    label: str
    x_mm: float
    y_mm: float
    diameter_mm: float | None = None
    fastener: str | None = None
    hole_type: str = "unspecified"

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "x_mm": round(self.x_mm, 4),
            "y_mm": round(self.y_mm, 4),
            "diameter_mm": round(self.diameter_mm, 4) if self.diameter_mm is not None else None,
            "fastener": self.fastener,
            "hole_type": self.hole_type,
        }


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


def _normalize_fastener_label(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip().upper().replace(" ", "")
    if not text:
        return None
    m = _FASTENER_RE.match(text)
    return m.group(1) if m else text


def _normalize_holes(raw_holes: Sequence[Any], prefix: str) -> list[NormalizedHole]:
    if not isinstance(raw_holes, Sequence) or isinstance(raw_holes, (str, bytes)):
        raise ValueError(f"'{prefix}' must be a sequence of hole dicts or [x, y, dia] tuples.")
    out: list[NormalizedHole] = []
    for idx, item in enumerate(raw_holes, start=1):
        lbl = f"{prefix}#{idx}"
        if isinstance(item, (list, tuple)):
            if len(item) < 2:
                raise ValueError(f"Hole {lbl} tuple/list must have at least [x_mm, y_mm].")
            x = _finite_float(item[0], f"{lbl}[0]")
            y = _finite_float(item[1], f"{lbl}[1]")
            dia = _finite_float(item[2], f"{lbl}[2]") if len(item) >= 3 and item[2] is not None else None
            if dia is not None and dia <= 0.0:
                raise ValueError(f"Hole {lbl} diameter must be > 0, got {dia}.")
            out.append(NormalizedHole(label=lbl, x_mm=x, y_mm=y, diameter_mm=dia))
            continue
        if not isinstance(item, dict):
            raise ValueError(f"Hole {lbl} must be a dict or [x, y, dia] list, got {type(item).__name__}.")

        xk = next((k for k in ("x_mm", "board_x_mm", "centered_x_mm", "x") if k in item), None)
        yk = next((k for k in ("y_mm", "board_y_mm", "centered_y_mm", "y") if k in item), None)
        if xk is None or yk is None:
            raise ValueError(f"Hole {lbl} missing x/y coordinates: {item!r}.")
        x = _finite_float(item[xk], f"{lbl}.{xk}")
        y = _finite_float(item[yk], f"{lbl}.{yk}")

        dk = next(
            (
                k
                for k in (
                    "diameter_mm",
                    "hole_diameter_mm",
                    "hole_dia_mm",
                    "dia_mm",
                    "dia",
                    "d",
                    "diameter",
                )
                if k in item and item[k] is not None
            ),
            None,
        )
        dia = _finite_float(item[dk], f"{lbl}.{dk}") if dk is not None else None
        if dia is not None and dia <= 0.0:
            raise ValueError(f"Hole {lbl} diameter must be > 0, got {dia}.")

        fastener = _normalize_fastener_label(
            item.get("fastener")
            or item.get("declared_fastener")
            or item.get("matched_fastener")
            or item.get("bolt_size")
            or item.get("screw_size")
            or item.get("thread")
            or item.get("tap")
        )
        hole_type = str(item.get("hole_type") or item.get("role") or item.get("type") or "unspecified").strip().lower()
        name = str(item.get("id") or item.get("ref") or item.get("name") or item.get("label") or lbl)
        out.append(
            NormalizedHole(
                label=name,
                x_mm=x,
                y_mm=y,
                diameter_mm=dia,
                fastener=fastener,
                hole_type=hole_type,
            )
        )
    return out


def _check_hole_pair_compatibility(
    hole_a: NormalizedHole,
    hole_b: NormalizedHole,
) -> tuple[bool, list[str]]:
    issues: list[str] = []
    fa = hole_a.fastener
    fb = hole_b.fastener
    if fa and fb and fa != fb:
        issues.append(f"Declared fastener mismatch between {hole_a.label} ({fa}) and {hole_b.label} ({fb}).")
        return False, issues

    eff_fastener = fa or fb
    da = hole_a.diameter_mm
    db = hole_b.diameter_mm

    if eff_fastener is not None:
        if eff_fastener not in METRIC_MATE_TABLE:
            issues.append(f"Unsupported metric fastener '{eff_fastener}' (supported: M2-M30).")
            return False, issues
        spec = METRIC_MATE_TABLE[eff_fastener]
        min_tap = spec["tap_drill_mm"] - 0.15
        max_clearance = min(spec["head_diameter_mm"] - 0.2, spec["loose_mm"] + 0.5)

        for hole in (hole_a, hole_b):
            if hole.diameter_mm is None:
                continue
            d = hole.diameter_mm
            if hole.hole_type in _TAPPED_TYPES:
                if d < min_tap or d > spec["nominal_mm"] + 0.05:
                    issues.append(
                        f"Tapped hole {hole.label} D={d:.3f} mm incompatible with {eff_fastener} "
                        f"(expected [{spec['tap_drill_mm']:.2f}, {spec['nominal_mm']:.2f}] mm)."
                    )
            elif hole.hole_type == "insert":
                if d < spec["nominal_mm"] or d > spec["head_diameter_mm"] - 0.2:
                    issues.append(
                        f"Insert bore {hole.label} D={d:.3f} mm out of range for {eff_fastener}."
                    )
            else:
                if d < min_tap:
                    issues.append(
                        f"Hole {hole.label} D={d:.3f} mm too small for {eff_fastener} "
                        f"(min tap drill ~{spec['tap_drill_mm']:.2f} mm)."
                    )
                elif d > max_clearance:
                    issues.append(
                        f"Hole {hole.label} D={d:.3f} mm oversized for {eff_fastener} "
                        f"(max clearance {max_clearance:.2f} mm; head D={spec['head_diameter_mm']:.1f} mm)."
                    )

        if (
            da is not None
            and db is not None
            and hole_a.hole_type not in _TAPPED_TYPES
            and hole_b.hole_type not in _TAPPED_TYPES
            and max(da, db) < spec["close_mm"] - 0.05
        ):
            issues.append(
                f"Neither hole ({da:.3f} mm, {db:.3f} mm) meets {eff_fastener} close clearance "
                f"({spec['close_mm']:.2f} mm)."
            )
    elif da is not None and db is not None:
        d_min = min(da, db)
        d_max = max(da, db)
        if d_max > d_min * 1.45 + 0.2:
            issues.append(
                f"Mating hole diameter mismatch: {hole_a.label} D={da:.3f} mm vs {hole_b.label} D={db:.3f} mm."
            )

    return len(issues) == 0, issues


def audit_mate_alignment(
    part_a_holes: Sequence[Any],
    part_b_holes: Sequence[Any],
    *,
    tolerance_mm: float = 0.15,
    max_match_distance_mm: float | None = None,
) -> dict[str, Any]:
    """Match mounting holes between two mating parts and verify concentricity + fastener compatibility."""
    tol = _finite_float(tolerance_mm, "tolerance_mm")
    if tol < 0.0:
        raise ValueError(f"'tolerance_mm' must be >= 0, got {tol}.")

    holes_a = _normalize_holes(part_a_holes, "A")
    holes_b = _normalize_holes(part_b_holes, "B")

    search_radius = (
        _finite_float(max_match_distance_mm, "max_match_distance_mm")
        if max_match_distance_mm is not None
        else max(5.0, tol * 10.0)
    )
    if search_radius < tol:
        search_radius = tol

    # Build sorted candidate distances and greedily assign 1-to-1 shortest-offset pairs
    candidates: list[tuple[float, int, int]] = []
    for i, ha in enumerate(holes_a):
        for j, hb in enumerate(holes_b):
            dist = math.hypot(hb.x_mm - ha.x_mm, hb.y_mm - ha.y_mm)
            if dist <= search_radius:
                candidates.append((dist, i, j))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))

    used_a: set[int] = set()
    used_b: set[int] = set()
    matched_pairs: list[dict[str, Any]] = []
    misaligned_pairs: list[dict[str, Any]] = []
    incompatible_pairs: list[dict[str, Any]] = []
    all_offsets: list[float] = []

    for dist, idx_a, idx_b in candidates:
        if idx_a in used_a or idx_b in used_b:
            continue
        used_a.add(idx_a)
        used_b.add(idx_b)
        ha = holes_a[idx_a]
        hb = holes_b[idx_b]
        all_offsets.append(dist)

        concentric_ok = dist <= tol + 1e-9
        fastener_ok, compat_issues = _check_hole_pair_compatibility(ha, hb)

        issues: list[str] = []
        if not concentric_ok:
            issues.append(
                f"Concentricity offset {dist:.4f} mm exceeds tolerance {tol:.4f} mm "
                f"(dx={hb.x_mm - ha.x_mm:+.4f}, dy={hb.y_mm - ha.y_mm:+.4f})."
            )
        issues.extend(compat_issues)

        pair_record = {
            "part_a_hole": ha.to_dict(),
            "part_b_hole": hb.to_dict(),
            "offset_mm": round(dist, 4),
            "dx_mm": round(hb.x_mm - ha.x_mm, 4),
            "dy_mm": round(hb.y_mm - ha.y_mm, 4),
            "tolerance_mm": round(tol, 4),
            "concentricity_ok": concentric_ok,
            "fastener_compatible": fastener_ok,
            "issues": issues,
        }

        if not concentric_ok:
            pair_record["status"] = "MISALIGNED"
            misaligned_pairs.append(pair_record)
        elif not fastener_ok:
            pair_record["status"] = "INCOMPATIBLE_FASTENER"
            incompatible_pairs.append(pair_record)
        else:
            pair_record["status"] = "MATCHED"
            matched_pairs.append(pair_record)

    orphan_a = [holes_a[i].to_dict() for i in range(len(holes_a)) if i not in used_a]
    orphan_b = [holes_b[j].to_dict() for j in range(len(holes_b)) if j not in used_b]

    passed = (
        len(misaligned_pairs) == 0
        and len(incompatible_pairs) == 0
        and len(orphan_a) == 0
        and len(orphan_b) == 0
    )

    return {
        "passed": passed,
        "tolerance_mm": round(tol, 4),
        "search_radius_mm": round(search_radius, 4),
        "part_a_hole_count": len(holes_a),
        "part_b_hole_count": len(holes_b),
        "matched_count": len(matched_pairs),
        "misaligned_count": len(misaligned_pairs),
        "incompatible_count": len(incompatible_pairs),
        "orphan_a_count": len(orphan_a),
        "orphan_b_count": len(orphan_b),
        "max_offset_mm": round(max(all_offsets), 4) if all_offsets else None,
        "matched_pairs": matched_pairs,
        "misaligned_pairs": misaligned_pairs,
        "incompatible_pairs": incompatible_pairs,
        "orphan_a": orphan_a,
        "orphan_b": orphan_b,
    }
