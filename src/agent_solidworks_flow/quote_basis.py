"""Manufacturing rate provenance and quantity-break calculations.

A bare number without a documented source is always classified as a placeholder,
never a confirmed manufacturing price.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

PLACEHOLDER = "placeholder"

BASIS_LABELS: dict[str, str] = {
    "purchase": "purchase_order",
    "supplier_quote": "supplier_quote",
    "standard_cost": "standard_cost",
    PLACEHOLDER: "placeholder",
}

RATE_LABELS: dict[str, str] = {
    "material_price_per_kg": "material_price_per_kg",
    "machine_hourly_rate": "machine_hourly_rate",
    "gas_hourly_rate": "gas_hourly_rate",
    "nozzle_wear_per_pierce": "nozzle_wear_per_pierce",
}

_DATED_BASES = {"purchase", "supplier_quote"}
_SHEET_KEYS = {"materials", "machine_hourly_rate", "gas_hourly_rate", "nozzle_wear_per_pierce"}


@dataclass(frozen=True, slots=True)
class Rate:
    """Single manufacturing cost rate with explicit provenance."""

    name: str
    value: float
    basis: str = PLACEHOLDER
    ref: str = ""
    dated: str = ""

    @property
    def confirmed(self) -> bool:
        return self.basis != PLACEHOLDER

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": round(self.value, 4),
            "basis": self.basis,
            "basis_label": BASIS_LABELS[self.basis],
            "ref": self.ref or None,
            "date": self.dated or None,
            "confirmed": self.confirmed,
        }


def _parse_rate(name: str, raw: Any) -> Rate:
    if not isinstance(raw, dict) or "value" not in raw:
        raise ValueError(f"Rate sheet entry '{name}' must be an object containing at least 'value', 'basis', 'ref'.")
    value = raw["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"Rate sheet '{name}.value' must be a non-negative finite number, got {value!r}.")
    basis = str(raw.get("basis") or PLACEHOLDER)
    if basis not in BASIS_LABELS:
        raise ValueError(f"Rate sheet '{name}.basis'={basis!r} is invalid; expected one of {sorted(BASIS_LABELS)}.")
    ref = str(raw.get("ref") or "").strip()
    dated = str(raw.get("date") or "").strip()
    if basis != PLACEHOLDER and not ref:
        raise ValueError(f"Rate sheet '{name}' with basis '{basis}' must provide a non-empty 'ref' citation.")
    if basis in _DATED_BASES and not dated:
        raise ValueError(f"Rate sheet '{name}' with basis '{basis}' must provide an ISO 'date' (YYYY-MM-DD).")
    if dated:
        try:
            date.fromisoformat(dated)
        except ValueError as exc:
            raise ValueError(f"Rate sheet '{name}.date'={dated!r} is not a valid YYYY-MM-DD date.") from exc
    return Rate(name, float(value), basis, ref, dated)


def load_rate_sheet(source: dict[str, Any] | str | Path | None) -> dict[str, Any]:
    """Load and validate a rate sheet dict or JSON file (fail loud on typos)."""
    if source is None:
        return {}
    raw = source if isinstance(source, dict) else json.loads(Path(source).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("Rate sheet top-level structure must be a JSON object.")
    unknown = set(raw) - _SHEET_KEYS
    if unknown:
        raise ValueError(f"Unknown rate sheet key(s): {sorted(unknown)}; allowed: {sorted(_SHEET_KEYS)}.")
    sheet: dict[str, Any] = {}
    for group, label in (("materials", "material_price_per_kg"), ("gas_hourly_rate", "gas_hourly_rate")):
        entries = raw.get(group) or {}
        if not isinstance(entries, dict):
            raise ValueError(f"Rate sheet '{group}' must be a mapping of key -> rate object.")
        sheet[group] = {str(k).upper(): _parse_rate(f"{label}[{k}]", v) for k, v in entries.items()}
    for key in ("machine_hourly_rate", "nozzle_wear_per_pierce"):
        if raw.get(key) is not None:
            sheet[key] = _parse_rate(key, raw[key])
    return sheet


def pick_rate(name: str, *, sourced: Rate | None, override: float | None, default: float) -> Rate:
    """Prefer a sourced rate; an unsourced manual override or builtin default remains a placeholder."""
    if sourced is not None and override is not None:
        raise ValueError(f"Rate '{name}' was given both a rate sheet entry and a manual override; provide only one.")
    if sourced is not None:
        return sourced
    if override is not None:
        return Rate(name, float(override), ref="manual_override_unsourced")
    return Rate(name, float(default), ref="builtin_default")


def quantity_breaks(
    quantities: list[int] | None, *, processing_unit_cost: float, setup_cost: float
) -> list[dict[str, Any]]:
    """Compute amortized unit and total cost across requested batch quantities."""
    rows: list[dict[str, Any]] = []
    for qty in quantities or []:
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            raise ValueError(f"Quantity break must be an integer >= 1, got {qty!r}.")
        setup_each = setup_cost / qty
        rows.append(
            {
                "quantity": qty,
                "processing_unit_cost": round(processing_unit_cost, 4),
                "setup_cost_amortized": round(setup_each, 4),
                "unit_cost": round(processing_unit_cost + setup_each, 4),
                "total_cost": round(processing_unit_cost * qty + setup_cost, 4),
            }
        )
    return rows
