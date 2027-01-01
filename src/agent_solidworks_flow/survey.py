"""Structured reverse-engineering & survey modeling form, validation, and independent STEP audit.

Zero mandatory dependencies (pure Python 3.11+ stdlib core; optional `OCP` OpenCASCADE backend
for exact B-Rep volume verification):
1. Standardized workspace scaffolding (`init_survey_project`).
2. Single-source-of-truth declarative dimension table (`dimensions.csv`) validation (`check_dimension_table`)
   and modeling-safe lookup (`DimensionTable` / `DimTable`) blocking `obsolete` and `pending` IDs.
3. Field measurement form import (`import_survey_measurements`) with multi-pass averaging,
   repeatability spread tolerance checks, sub-row expansion, obsolete range tracking,
   review/re-verification diffs, and atomic backup-before-write.
4. Dual-pass transcription/OCR CSV comparison (`compare_measurement_csvs`).
5. Independent STEP solid verification (`read_step_solids`, `summarize_step_solids`,
   `check_step_against_table`) directly inspecting STEP geometry instead of trusting build scripts.
"""

from __future__ import annotations

import copy
import csv
import datetime as dt
import math
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

SURVEY_DIRS = (
    "photos",
    "measurements",
    "models/scripts",
    "models/cad",
    "models/step",
    "models/renders",
    "reports",
    "archive",
)

TABLE_NAME = "dimensions.csv"
TABLE_COLUMNS = ("id", "part", "name", "value", "status", "basis", "round", "replaced_by", "notes")
STATUSES = ("measured", "calculated", "estimated", "placeholder", "pending", "obsolete")
CHECK_COLUMNS = ("part", "check", "id")
CHECK_KINDS = ("size1", "size2", "size3", "diameter", "hole_distance", "count", "volume")
FORM_REQUIRED_COLUMNS = ("id", "m1_mm", "m2_mm", "m3_mm", "replaces_id")
_MEASURE_COLS = ("m1_mm", "m2_mm", "m3_mm")

# Transparent bilingual alias maps so both English and Chinese engineering CSVs work seamlessly.
_TABLE_COL_ALIASES: dict[str, str] = {
    "id": "id",
    "编号": "id",
    "part": "part",
    "零件": "part",
    "name": "name",
    "名称": "name",
    "value": "value",
    "数值": "value",
    "status": "status",
    "状态": "status",
    "basis": "basis",
    "依据": "basis",
    "round": "round",
    "轮次": "round",
    "replaced_by": "replaced_by",
    "被谁替代": "replaced_by",
    "notes": "notes",
    "备注": "notes",
    "tol_plus_mm": "tol_plus_mm",
    "上公差mm": "tol_plus_mm",
    "tol_minus_mm": "tol_minus_mm",
    "下公差mm": "tol_minus_mm",
    "min_mm": "min_mm",
    "max_mm": "max_mm",
}

_STATUS_ALIASES: dict[str, str] = {
    "measured": "measured",
    "实测": "measured",
    "calculated": "calculated",
    "计算": "calculated",
    "estimated": "estimated",
    "估算": "estimated",
    "placeholder": "placeholder",
    "占位": "placeholder",
    "pending": "pending",
    "待量": "pending",
    "obsolete": "obsolete",
    "作废": "obsolete",
}

_FORM_COL_ALIASES: dict[str, str] = {
    "id": "id",
    "编号": "id",
    "m1_mm": "m1_mm",
    "第1次mm": "m1_mm",
    "第1次": "m1_mm",
    "m2_mm": "m2_mm",
    "第2次mm": "m2_mm",
    "第2次": "m2_mm",
    "m3_mm": "m3_mm",
    "第3次mm": "m3_mm",
    "第3次": "m3_mm",
    "replaces_id": "replaces_id",
    "替换旧编号": "replaces_id",
    "fields": "fields",
    "填写格": "fields",
    "round": "round",
    "批次": "round",
    "轮次": "round",
    "notes": "notes",
    "备注": "notes",
}

_CHECK_COL_ALIASES: dict[str, str] = {
    "part": "part",
    "零件": "part",
    "check": "check",
    "检查": "check",
    "id": "id",
    "编号": "id",
}

_CHECK_KIND_ALIASES: dict[str, str] = {
    "size1": "size1",
    "外形1": "size1",
    "size2": "size2",
    "外形2": "size2",
    "size3": "size3",
    "外形3": "size3",
    "diameter": "diameter",
    "直径": "diameter",
    "hole_distance": "hole_distance",
    "孔距": "hole_distance",
    "count": "count",
    "件数": "count",
    "volume": "volume",
    "体积": "volume",
}

_PURE_NUM_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?$")
_AMBIGUOUS_HINT_RE = re.compile(r"[~～?？±约大概左右待无]")
_LETTER_RANGE_RE = re.compile(r"^([A-Za-z0-9_]+?)([a-z])[~～]\1?([a-z])$")
_NUM_RANGE_RE = re.compile(r"^([A-Za-z0-9_]*?[A-Za-z_])(\d+)[~～](?:[A-Za-z_]*?)(\d+)$")

_README_TEMPLATE = """# {name}

- **Current Stage**:
- **Single Source of Truth**: `{table}` (all other tables are raw measurement logs)
- **Native CAD / STEP Models**: `models/cad` and `models/step`
- **Verification Reports**: latest dated file in `reports/`

| Folder | Purpose |
| --- | --- |
| `photos/` | Original inspection photos (uncompressed, original filenames) |
| `measurements/` | Field survey forms, transcription CSVs, and diff logs |
| `models/` | Modeling scripts, native CAD files, exported STEP, and renders |
| `reports/` | Preflight, STEP audit, and drawing verification reports |
| `archive/` | Superseded revisions (read-only archive) |
"""


def init_survey_project(root: str | Path) -> dict[str, Any]:
    """Scaffold standard reverse-engineering workspace directories and `dimensions.csv` (idempotent)."""
    base = Path(root).resolve()
    created: list[str] = []
    for rel in SURVEY_DIRS:
        p = base / rel
        if not p.exists():
            p.mkdir(parents=True)
            created.append(rel)
    table = base / TABLE_NAME
    if not table.exists():
        with table.open("w", encoding="utf-8-sig", newline="") as fh:
            csv.writer(fh).writerow(TABLE_COLUMNS)
        created.append(TABLE_NAME)
    readme = base / "README.md"
    if not readme.exists():
        readme.write_text(_README_TEMPLATE.format(name=base.name, table=TABLE_NAME), encoding="utf-8")
        created.append("README.md")
    return {"root": str(base), "created": created}


def _read_mapped_csv(
    path: Path,
    required: Iterable[str],
    col_aliases: dict[str, str],
) -> tuple[list[dict[str, str]], list[str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        raw_fields = [(c or "").lstrip("\ufeff").strip() for c in (reader.fieldnames or [])]
        canonical_map: dict[str, str] = {}
        for raw_c in raw_fields:
            canon = col_aliases.get(raw_c, col_aliases.get(raw_c.lower(), raw_c))
            canonical_map[raw_c] = canon
        present = set(canonical_map.values())
        missing = [c for c in required if c not in present]
        if missing:
            raise ValueError(f"{path.name} missing required column(s): {', '.join(missing)}")
        rows: list[dict[str, str]] = []
        for raw_row in reader:
            row: dict[str, str] = {}
            for raw_k, raw_v in raw_row.items():
                if raw_k is None:
                    continue
                k_clean = raw_k.lstrip("\ufeff").strip()
                canon_k = canonical_map.get(k_clean, k_clean)
                val = (raw_v or "").strip()
                if canon_k not in row or (not row[canon_k] and val):
                    row[canon_k] = val
            rows.append(row)
        return rows, raw_fields


def _number(text: str) -> float | None:
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _norm_status(raw: str) -> str:
    s = str(raw or "").strip()
    return _STATUS_ALIASES.get(s, _STATUS_ALIASES.get(s.lower(), s))


def _validate_table_rows(rows: Sequence[dict[str, Any]], path_label: str) -> dict[str, Any]:
    norm_rows: list[dict[str, str]] = []
    for raw in rows:
        item: dict[str, str] = {}
        for k, v in raw.items():
            ck = _TABLE_COL_ALIASES.get(str(k).strip(), _TABLE_COL_ALIASES.get(str(k).strip().lower(), str(k).strip()))
            item[ck] = "" if v is None else str(v).strip()
        for col in TABLE_COLUMNS:
            item.setdefault(col, "")
        norm_rows.append(item)

    counts = Counter(r["id"] for r in norm_rows)
    problems: list[str] = []
    status_counts: Counter[str] = Counter()

    for line, r in enumerate(norm_rows, 2):
        rid = r["id"]
        tag = f"Row {line} ({rid or 'missing-id'})"
        if not rid:
            problems.append(f"{tag}: missing dimension id.")
        elif counts[rid] > 1:
            problems.append(f"{tag}: duplicate dimension id.")

        status = _norm_status(r["status"])
        status_counts[status or "missing"] += 1
        if status not in STATUSES:
            problems.append(f"{tag}: invalid status '{r['status']}' (allowed: {'/'.join(STATUSES)}).")

        num = _number(r["value"])
        if status in ("measured", "calculated", "estimated", "placeholder") and num is None:
            problems.append(f"{tag}: value '{r['value']}' is not a single finite number; split multi-values into separate rows.")

        if status in ("estimated", "placeholder", "calculated") and not r["basis"]:
            problems.append(f"{tag}: status '{status}' requires a non-empty 'basis' explanation.")

        if status == "obsolete" and not r["replaced_by"]:
            problems.append(f"{tag}: status 'obsolete' requires 'replaced_by' referencing active ID(s).")

        for new_id in re.split(r"[、,，;\s]+", r["replaced_by"]):
            if new_id and new_id not in counts:
                problems.append(f"{tag}: replacement id '{new_id}' not found in dimension table.")

        # Optional tolerance / bounds validation when columns are supplied
        tol_plus = _number(r.get("tol_plus_mm", ""))
        tol_minus = _number(r.get("tol_minus_mm", ""))
        if r.get("tol_plus_mm", "") and (tol_plus is None or tol_plus < 0.0):
            problems.append(f"{tag}: tol_plus_mm '{r['tol_plus_mm']}' must be a finite number >= 0.")
        if r.get("tol_minus_mm", "") and tol_minus is None:
            problems.append(f"{tag}: tol_minus_mm '{r['tol_minus_mm']}' must be a finite number.")
        if tol_plus is not None and tol_minus is not None and tol_minus > tol_plus:
            problems.append(f"{tag}: tol_minus_mm ({tol_minus:g}) exceeds tol_plus_mm ({tol_plus:g}).")

        min_v = _number(r.get("min_mm", ""))
        max_v = _number(r.get("max_mm", ""))
        if min_v is not None and max_v is not None and min_v > max_v:
            problems.append(f"{tag}: min_mm ({min_v:g}) exceeds max_mm ({max_v:g}).")
        if num is not None:
            if min_v is not None and num < min_v - 1e-9:
                problems.append(f"{tag}: value {num:g} is below min_mm ({min_v:g}).")
            if max_v is not None and num > max_v + 1e-9:
                problems.append(f"{tag}: value {num:g} exceeds max_mm ({max_v:g}).")

    return {
        "path": path_label,
        "total": len(norm_rows),
        "by_status": dict(status_counts),
        "problems": problems,
        "passed": not problems,
    }


def check_dimension_table(path_or_rows: str | Path | Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Validate declarative dimension table CSV or in-memory row list; passed=True gates modeling."""
    if isinstance(path_or_rows, (str, Path)):
        p = Path(path_or_rows)
        rows, _ = _read_mapped_csv(p, TABLE_COLUMNS, _TABLE_COL_ALIASES)
        return _validate_table_rows(rows, str(p))
    return _validate_table_rows(path_or_rows, "<inline>")


class DimensionTable:
    """Read-only lookup for `dimensions.csv` that blocks `obsolete` and `pending` entries."""

    def __init__(self, csv_path: str | Path) -> None:
        self.csv_path = Path(csv_path)
        self.rows: dict[str, dict[str, str]] = {}
        rows, _ = _read_mapped_csv(self.csv_path, TABLE_COLUMNS, _TABLE_COL_ALIASES)
        for row in rows:
            code = row.get("id", "")
            if code:
                row["status"] = _norm_status(row.get("status", ""))
                self.rows[code] = row

    def get(self, code: str) -> float:
        if code not in self.rows:
            raise KeyError(f"Dimension id not found in table: '{code}'")
        row = self.rows[code]
        status = row["status"]
        if status in ("obsolete", "pending"):
            replaced = row.get("replaced_by", "")
            hint = f" (replaced by: {replaced})" if replaced else ""
            raise ValueError(f"Refusing to use '{status}' dimension id '{code}'{hint}.")
        val = _number(row.get("value", ""))
        if val is None:
            raise ValueError(f"Dimension '{code}' does not have a valid numeric value: {row.get('value')!r}")
        return val

    def __getitem__(self, code: str) -> float:
        return self.get(code)

    def status(self, code: str) -> str:
        if code not in self.rows:
            raise KeyError(f"Dimension id not found in table: '{code}'")
        return self.rows[code]["status"]

    def row(self, code: str) -> dict[str, str]:
        if code not in self.rows:
            raise KeyError(f"Dimension id not found in table: '{code}'")
        return dict(self.rows[code])

    def ids_by_status(self, status: str) -> list[str]:
        target = _norm_status(status)
        return [code for code, r in self.rows.items() if r["status"] == target]


DimTable = DimensionTable


def compare_measurement_csvs(
    csv_a: str | Path,
    csv_b: str | Path,
    *,
    id_col: str | None = None,
    sub_col: str | None = None,
    value_cols: tuple[str, ...] = (
        "m1_mm",
        "m2_mm",
        "m3_mm",
        "第1次",
        "第2次",
        "第3次",
        "第1次mm",
        "第2次mm",
        "第3次mm",
        "notes",
        "备注",
    ),
) -> dict[str, Any]:
    """Compare two independent measurement/OCR transcription CSVs cell by cell."""
    path_a = Path(csv_a)
    path_b = Path(csv_b)

    def _load(p: Path) -> tuple[list[str], dict[str, dict[str, str]]]:
        with p.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = [(c or "").lstrip("\ufeff").strip() for c in (reader.fieldnames or [])]
            eff_id = id_col or ("id" if "id" in fieldnames else ("编号" if "编号" in fieldnames else "id"))
            if eff_id not in fieldnames:
                raise ValueError(f"{p.name} missing identifier column: '{eff_id}'")
            eff_sub = sub_col or ("fields" if "fields" in fieldnames else ("填写格" if "填写格" in fieldnames else ""))
            has_sub = bool(eff_sub and eff_sub in fieldnames)
            order: list[str] = []
            by_id: dict[str, dict[str, str]] = {}
            seen_counts: Counter[str] = Counter()
            for raw_row in reader:
                clean = {
                    (k or "").lstrip("\ufeff").strip(): (v or "").strip()
                    for k, v in raw_row.items()
                    if k is not None
                }
                base_id = clean.get(eff_id, "")
                if not base_id:
                    continue
                sub_val = clean.get(eff_sub, "") if has_sub else ""
                key = f"{base_id}::{sub_val}" if sub_val else base_id
                seen_counts[key] += 1
                if seen_counts[key] > 1:
                    key = f"{key}#{seen_counts[key]}"
                order.append(key)
                by_id[key] = clean
            return order, by_id

    order_a, map_a = _load(path_a)
    order_b, map_b = _load(path_b)
    only_in_a = [k for k in order_a if k not in map_b]
    only_in_b = [k for k in order_b if k not in map_a]
    common_ids = [k for k in order_a if k in map_b]

    def _norm(val: str) -> str:
        return re.sub(r"\s+", " ", val.strip())

    diffs: list[dict[str, str]] = []
    total_cells = 0
    for rid in common_ids:
        ra, rb = map_a[rid], map_b[rid]
        for col in value_cols:
            if col not in ra and col not in rb:
                continue
            total_cells += 1
            va, vb = _norm(ra.get(col, "")), _norm(rb.get(col, ""))
            if va != vb:
                diffs.append({"id": rid, "column": col, "value_a": va, "value_b": vb})

    return {
        "csv_a": str(path_a),
        "csv_b": str(path_b),
        "rows_a": len(order_a),
        "rows_b": len(order_b),
        "common_rows": len(common_ids),
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "total_cells": total_cells,
        "matched_cells": total_cells - len(diffs),
        "diff_count": len(diffs),
        "diffs": diffs,
        "passed": not only_in_a and not only_in_b and not diffs,
        "reminder": "Agreement between two transcriptions does not replace spot-checking critical dimensions against assembly closure.",
    }


def _format_num(value: float) -> str:
    rounded = round(float(value), 4)
    if abs(rounded) < 1e-9:
        return "0"
    text = f"{rounded:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _strip_known_label(part: str, labels: list[str]) -> str:
    s = part.strip()
    if not s:
        return ""
    for sep in (":", "："):
        if sep in s:
            head, tail = s.split(sep, 1)
            head_s = head.strip()
            if not labels or head_s in labels or any(head_s in lbl for lbl in labels):
                return tail.strip()
    return s


def _parse_cell_numbers(raw: str, labels: list[str]) -> tuple[list[float] | None, str]:
    text = raw.strip()
    if not text:
        return [], ""
    if _AMBIGUOUS_HINT_RE.search(text):
        return None, f"contains ambiguous or non-numeric notation: {text}"

    primary_parts = [p.strip() for p in re.split(r"[/／,，、;；\n]+", text) if p.strip()]
    tokens: list[str] = []
    for part in primary_parts:
        cleaned = _strip_known_label(part, labels)
        if not cleaned:
            return None, f"missing numeric value in segment '{part}'"
        sub_parts = [sp.strip() for sp in re.split(r"[\s×xX*]+", cleaned) if sp.strip()]
        tokens.extend(sub_parts)

    if not tokens:
        return None, f"no numeric value parsed from '{text}'"

    nums: list[float] = []
    for tok in tokens:
        no_unit = re.sub(r"mm$", "", tok, flags=re.IGNORECASE).strip()
        if not _PURE_NUM_RE.fullmatch(no_unit):
            return None, f"cannot unambiguously parse token '{tok}' in '{text}'"
        nums.append(float(no_unit))
    return nums, ""


def _find_target_rows(code: str, table_rows: list[dict[str, str]]) -> tuple[list[dict[str, str]], str]:
    exact = [r for r in table_rows if r["id"] == code]
    sub_re = re.compile(rf"^{re.escape(code)}([a-z])$")
    subs = sorted(
        (r for r in table_rows if sub_re.match(r["id"])),
        key=lambda r: r["id"][len(code) :],
    )
    if exact and subs:
        return [], f"table contains both '{code}' and sub-rows ({', '.join(r['id'] for r in subs)})"
    if exact:
        return exact, ""
    if subs:
        return subs, ""
    return [], f"dimension id '{code}' not found in table"


def _expand_old_code_token(token: str, table_ids: list[str]) -> list[str]:
    id_set = set(table_ids)

    def _match_one(base: str) -> list[str]:
        if base in id_set:
            return [base]
        sub_re = re.compile(rf"^{re.escape(base)}[a-z]$")
        return [tid for tid in table_ids if sub_re.match(tid)]

    m_let = _LETTER_RANGE_RE.match(token)
    if m_let:
        prefix, start_c, end_c = m_let.group(1), m_let.group(2), m_let.group(3)
        if ord(start_c) <= ord(end_c):
            hits: list[str] = []
            for code_ord in range(ord(start_c), ord(end_c) + 1):
                hits.extend(_match_one(f"{prefix}{chr(code_ord)}"))
            return list(dict.fromkeys(hits))

    m_num = _NUM_RANGE_RE.match(token)
    if m_num:
        prefix, start_s, end_s = m_num.group(1), m_num.group(2), m_num.group(3)
        start_i, end_i = int(start_s), int(end_s)
        width = len(start_s)
        if start_i <= end_i:
            hits = []
            for num in range(start_i, end_i + 1):
                hits.extend(_match_one(f"{prefix}{num:0{width}d}"))
            return list(dict.fromkeys(hits))

    return _match_one(token)


def _resolve_old_ids(ref_text: str, table_ids: list[str]) -> tuple[list[str], list[str]]:
    cleaned = re.sub(r"(?i)\breview\s*:?", "", ref_text).replace("复核", "").strip()
    tokens = [t.strip() for t in re.split(r"[、,，;；\s]+", cleaned) if t.strip()]
    resolved: list[str] = []
    unresolved: list[str] = []
    for tok in tokens:
        hits = _expand_old_code_token(tok, table_ids)
        if hits:
            for h in hits:
                if h not in resolved:
                    resolved.append(h)
        else:
            unresolved.append(tok)
    return resolved, unresolved


def _backup_file(path: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}.bak-{stamp}")
    idx = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.bak-{stamp}-{idx}")
        idx += 1
    shutil.copy2(path, candidate)
    return candidate


def import_survey_measurements(
    form_csv_path: str | Path,
    table_csv_path: str | Path,
    *,
    apply: bool = False,
    review_diff_threshold_mm: float = 1.0,
    repeat_spread_tol_mm: float = 0.5,
) -> dict[str, Any]:
    """Merge a field measurement form CSV into `dimensions.csv` (dry-run by default; backup when apply=True)."""
    form_path = Path(form_csv_path)
    table_path = Path(table_csv_path)
    form_rows, _ = _read_mapped_csv(form_path, FORM_REQUIRED_COLUMNS, _FORM_COL_ALIASES)
    orig_table, orig_headers = _read_mapped_csv(table_path, TABLE_COLUMNS, _TABLE_COL_ALIASES)
    updated_table = copy.deepcopy(orig_table)
    for row in updated_table:
        row["status"] = _norm_status(row.get("status", ""))
    orig_by_id = {r["id"]: r for r in orig_table if r.get("id")}
    row_by_id = {r["id"]: r for r in updated_table if r.get("id")}
    table_ids = [r["id"] for r in updated_table if r.get("id")]

    updates: list[dict[str, Any]] = []
    obsoletes: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    spread_alerts: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    warnings: list[str] = []
    skipped_empty = 0

    for form_row in form_rows:
        code = form_row.get("id", "")
        filled_raw = {col: form_row[col] for col in _MEASURE_COLS if form_row.get(col, "").strip()}
        if not filled_raw:
            skipped_empty += 1
            continue

        targets, target_err = _find_target_rows(code, updated_table)
        if target_err:
            ambiguous.append({"source_id": code, "raw_values": filled_raw, "target_ids": [], "reason": target_err})
            continue
        target_ids = [t["id"] for t in targets]

        blank_labels = [b.strip() for b in re.split(r"[/／]", form_row.get("fields", "")) if b.strip()]
        parsed_per_col: list[list[float]] = []
        parse_error = ""
        for col_name, raw_val in filled_raw.items():
            nums, err = _parse_cell_numbers(raw_val, blank_labels)
            if err or nums is None:
                parse_error = f"{col_name}: {err}"
                break
            if len(nums) != len(targets):
                parse_error = (
                    f"{col_name} parsed {len(nums)} value(s) ({raw_val}), "
                    f"but table maps to {len(targets)} row(s) ({', '.join(target_ids)}); refusing to guess."
                )
                break
            parsed_per_col.append(nums)

        if parse_error:
            ambiguous.append(
                {"source_id": code, "raw_values": filled_raw, "target_ids": target_ids, "reason": parse_error}
            )
            continue

        averaged: list[float] = []
        for idx, target_row in enumerate(targets):
            readings = [col_vals[idx] for col_vals in parsed_per_col]
            avg = sum(readings) / len(readings)
            averaged.append(avg)
            spread = round(max(readings) - min(readings), 4)
            if len(readings) >= 2 and spread > repeat_spread_tol_mm + 1e-9:
                spread_alerts.append(
                    {
                        "id": target_row["id"],
                        "source_id": code,
                        "readings_mm": readings,
                        "spread_mm": spread,
                        "repeat_spread_tol_mm": repeat_spread_tol_mm,
                    }
                )
                warnings.append(
                    f"{target_row['id']}: repeated measurement spread {spread:g} mm exceeds tolerance {repeat_spread_tol_mm:g} mm ({readings})."
                )

        batch_name = form_row.get("round", "").strip() or "field"
        form_note = form_row.get("notes", "").strip()

        for target_row, val in zip(targets, averaged, strict=True):
            old_val = target_row.get("value", "")
            old_status = target_row.get("status", "")
            new_val_str = _format_num(val)
            target_row["value"] = new_val_str
            target_row["status"] = "measured"
            if not target_row.get("basis"):
                target_row["basis"] = f"{batch_name} field measurement"
            if form_note and form_note not in target_row.get("notes", ""):
                prev_note = target_row.get("notes", "")
                target_row["notes"] = f"{prev_note}; {form_note}" if prev_note else form_note
            updates.append(
                {
                    "id": target_row["id"],
                    "source_id": code,
                    "old_value": old_val,
                    "new_value": new_val_str,
                    "old_status": old_status,
                    "new_status": "measured",
                }
            )

        ref_text = form_row.get("replaces_id", "").strip()
        if not ref_text:
            continue
        is_review = ("review" in ref_text.lower()) or ("复核" in ref_text)
        old_ids, unresolved = _resolve_old_ids(ref_text, table_ids)
        for bad_tok in unresolved:
            warnings.append(f"{code}: replacement id '{bad_tok}' not found in table; skipped.")

        if is_review:
            pairs: list[tuple[str, float, str]] = []
            if len(old_ids) == len(target_ids):
                pairs = [(tid, val, oid) for tid, val, oid in zip(target_ids, averaged, old_ids, strict=True)]
            elif len(old_ids) == 1:
                pairs = [(target_ids[0], averaged[0], old_ids[0])]
                if len(target_ids) > 1:
                    warnings.append(f"{code}: reviewing single id {old_ids[0]} against multi-row target; comparing first item {target_ids[0]}.")
            else:
                for tid, val, oid in zip(target_ids, averaged, old_ids, strict=False):
                    pairs.append((tid, val, oid))
                warnings.append(f"{code}: review id count mismatch; comparing sequentially.")

            for new_id, new_num, old_id in pairs:
                old_row = orig_by_id.get(old_id, row_by_id[old_id])
                old_num = _number(old_row.get("value", ""))
                if old_num is None:
                    warnings.append(f"{code}: prior value '{old_row.get('value')}' for {old_id} is non-numeric; cannot compute diff.")
                    continue
                diff = round(new_num - old_num, 4)
                reviews.append(
                    {
                        "source_id": code,
                        "new_id": new_id,
                        "old_id": old_id,
                        "old_value": old_num,
                        "new_value": round(new_num, 4),
                        "diff_mm": diff,
                        "over_threshold": abs(diff) > review_diff_threshold_mm,
                    }
                )
        else:
            for old_id in old_ids:
                old_row = row_by_id[old_id]
                prev_status = old_row["status"]
                existing_by = [x for x in re.split(r"[、,，;\s]+", old_row.get("replaced_by", "")) if x]
                merged_by = list(dict.fromkeys([*existing_by, *target_ids]))
                old_row["status"] = "obsolete"
                old_row["replaced_by"] = ", ".join(merged_by)
                obsoletes.append(
                    {
                        "id": old_id,
                        "source_id": code,
                        "old_status": prev_status,
                        "new_status": "obsolete",
                        "replaced_by": old_row["replaced_by"],
                    }
                )

    backup_path: str | None = None
    if apply:
        backup_path = str(_backup_file(table_path))
        extra_cols = [
            _TABLE_COL_ALIASES.get(h, h)
            for h in orig_headers
            if _TABLE_COL_ALIASES.get(h, h) not in TABLE_COLUMNS
        ]
        out_cols = [*TABLE_COLUMNS, *dict.fromkeys(extra_cols)]
        with table_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=out_cols)
            writer.writeheader()
            for r in updated_table:
                writer.writerow({k: r.get(k, "") for k in out_cols})

    post_check = _validate_table_rows(updated_table, str(table_path))
    review_alerts = [r for r in reviews if r["over_threshold"]]
    return {
        "form_csv": str(form_path),
        "table_csv": str(table_path),
        "applied": apply,
        "backup_path": backup_path,
        "review_diff_threshold_mm": review_diff_threshold_mm,
        "repeat_spread_tol_mm": repeat_spread_tol_mm,
        "summary": {
            "updated_rows": len(updates),
            "obsoleted_rows": len(obsoletes),
            "reviewed_items": len(reviews),
            "review_alerts_over_threshold": len(review_alerts),
            "spread_alerts": len(spread_alerts),
            "ambiguous_rows": len(ambiguous),
            "skipped_empty_rows": skipped_empty,
        },
        "updates": updates,
        "obsoletes": obsoletes,
        "reviews": reviews,
        "review_alerts": review_alerts,
        "spread_alerts": spread_alerts,
        "ambiguous": ambiguous,
        "warnings": warnings,
        "post_check": post_check,
    }


_ENTITY_RE = re.compile(r"#(\d+)\s*=\s*(.*?);\s*(?=#\d+\s*=|ENDSEC)", re.S)
_REF_RE = re.compile(r"#(\d+)")
_XYZ_RE = re.compile(r"\(\s*([-+\d.eE]+)\s*,\s*([-+\d.eE]+)\s*,\s*([-+\d.eE]+)\s*\)")
_X2_RE = re.compile(r"\\X2\\([0-9A-Fa-f]+)\\X0\\")


def _unique_hole_distances_mm(centers_mm: list[tuple[float, float, float]]) -> list[float]:
    deduped: list[tuple[float, float, float]] = []
    for pt in centers_mm:
        if not any(math.dist(pt, prev) < 0.05 for prev in deduped):
            deduped.append(pt)
    dists: set[float] = set()
    for i in range(len(deduped)):
        for j in range(i + 1, len(deduped)):
            d = round(math.dist(deduped[i], deduped[j]), 3)
            if d > 0.05:
                dists.add(d)
    return sorted(dists)


def _read_step_solids_ocp(path: Path) -> list[dict[str, Any]]:
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepGProp import BRepGProp
        from OCP.GeomAbs import GeomAbs_Cylinder
        from OCP.GProp import GProp_GProps
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_Reader
        from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS
    except ImportError as exc:
        raise RuntimeError(
            "Optional OpenCASCADE Python bindings ('cadquery-ocp' / OCP) are not installed; "
            "use backend='regex' or install cadquery-ocp."
        ) from exc

    reader = STEPControl_Reader()
    status = reader.ReadFile(str(path))
    if status != IFSelect_RetDone:
        raise ValueError(f"OCP could not read STEP file: {path}")
    reader.TransferRoots()
    shape = reader.OneShape()

    regex_names = [s["part"] for s in _read_step_solids_regex(path)]
    solids: list[dict[str, Any]] = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    idx = 0
    while exp.More():
        solid = TopoDS.Solid_s(exp.Current())
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(solid, box)
        xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
        size = sorted((round(xmax - xmin, 3), round(ymax - ymin, 3), round(zmax - zmin, 3)), reverse=True)

        gprops = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, gprops)
        vol_mm3 = round(float(gprops.Mass()), 3)

        diameters: set[float] = set()
        centers: list[tuple[float, float, float]] = []
        fexp = TopExp_Explorer(solid, TopAbs_FACE)
        while fexp.More():
            face = TopoDS.Face_s(fexp.Current())
            surf = BRepAdaptor_Surface(face, True)
            if surf.GetType() == GeomAbs_Cylinder:
                cyl = surf.Cylinder()
                diameters.add(round(2.0 * float(cyl.Radius()), 3))
                loc = cyl.Location()
                centers.append((float(loc.X()), float(loc.Y()), float(loc.Z())))
            fexp.Next()

        part_name = regex_names[idx] if idx < len(regex_names) else f"SOLID_{idx + 1}"
        solids.append(
            {
                "part": part_name,
                "size_mm": size,
                "diameters_mm": sorted(diameters),
                "hole_distances_mm": _unique_hole_distances_mm(centers),
                "volume_mm3": vol_mm3,
                "backend": "ocp",
            }
        )
        idx += 1
        exp.Next()
    return solids


def _read_step_solids_regex(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="latin-1")
    if "ISO-10303-21" not in text[:512]:
        raise ValueError(f"Not a valid ISO-10303-21 STEP file: {path}")
    if not re.search(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)", text):
        raise ValueError(f"STEP length unit is not millimeters: {path}")
    ent = {int(m[1]): m[2].strip() for m in _ENTITY_RE.finditer(text)}
    refs = {k: [int(x) for x in _REF_RE.findall(v)] for k, v in ent.items()}

    def reach(start: int) -> set[int]:
        seen, todo = {start}, [start]
        while todo:
            for r in refs.get(todo.pop(), ()):
                if r in ent and r not in seen:
                    seen.add(r)
                    todo.append(r)
        return seen

    def kind(k: int) -> str:
        return re.split(r"[\s(]", ent[k], maxsplit=1)[0]

    def axis_origin(axis_id: int) -> tuple[float, float, float] | None:
        if axis_id not in ent or kind(axis_id) != "AXIS2_PLACEMENT_3D":
            return None
        ax_refs = refs.get(axis_id, ())
        if not ax_refs:
            return None
        pt_id = ax_refs[0]
        if pt_id not in ent:
            return None
        m = _XYZ_RE.search(ent[pt_id])
        if not m:
            return None
        return (float(m.group(1)), float(m.group(2)), float(m.group(3)))

    rep_name: dict[int, str] = {}
    for k in ent:
        if kind(k) == "SHAPE_DEFINITION_REPRESENTATION":
            definition, rep = refs[k][:2]
            for r in reach(definition):
                if kind(r) == "PRODUCT":
                    raw = re.search(r"'(.*?)'", ent[r], re.S)
                    if raw:
                        rep_name[rep] = _X2_RE.sub(lambda m: bytes.fromhex(m[1]).decode("utf-16-be"), raw[1])
    owner: dict[int, str] = {}
    for rep, name in rep_name.items():
        for item in refs.get(rep, ()):
            owner[item] = name
    for k in ent:
        if kind(k) == "SHAPE_REPRESENTATION_RELATIONSHIP":
            a, b = refs[k][:2]
            name = rep_name.get(a) or rep_name.get(b)
            if name:
                for item in (*refs.get(a, ()), *refs.get(b, ())):
                    owner.setdefault(item, name)

    solids = []
    for k in ent:
        if kind(k) not in ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS"):
            continue
        points: list[list[float]] = []
        diameters: set[float] = set()
        cyl_centers: list[tuple[float, float, float]] = []
        for r in reach(k):
            rk = kind(r)
            if rk == "VERTEX_POINT":
                m = _XYZ_RE.search(ent[refs[r][0]])
                if m:
                    points.append([float(v) for v in m.groups()])
            elif rk == "CYLINDRICAL_SURFACE":
                diameters.add(round(2 * float(ent[r].rsplit(",", 1)[1].strip(" )")), 3))
                if refs.get(r):
                    origin = axis_origin(refs[r][0])
                    if origin is not None:
                        cyl_centers.append(origin)
        size = sorted((round(max(c) - min(c), 3) for c in zip(*points, strict=True)), reverse=True) if points else []
        solids.append(
            {
                "part": owner.get(k, ""),
                "size_mm": size,
                "diameters_mm": sorted(diameters),
                "hole_distances_mm": _unique_hole_distances_mm(cyl_centers),
                "volume_mm3": None,
                "backend": "regex",
            }
        )
    return solids


def read_step_solids(path: str | Path, *, backend: str = "auto") -> list[dict[str, Any]]:
    """Extract solid part names, bounding dimensions, cylinder diameters, hole distances, and optional volume."""
    p = Path(path)
    mode = backend.lower().strip()
    if mode == "regex":
        return _read_step_solids_regex(p)
    if mode == "ocp":
        return _read_step_solids_ocp(p)
    if mode == "auto":
        try:
            return _read_step_solids_ocp(p)
        except RuntimeError:
            return _read_step_solids_regex(p)
    raise ValueError(f"Unsupported STEP backend '{backend}'; expected 'auto', 'regex', or 'ocp'.")


def check_step_against_table(
    step_path: str | Path,
    table_path: str | Path,
    checklist_path: str | Path,
    *,
    tolerance_mm: float = 0.05,
    volume_tolerance_rel: float = 0.01,
    backend: str = "auto",
) -> dict[str, Any]:
    """Independently verify STEP solids against `dimensions.csv` using a declarative checklist CSV."""
    table_rows, _ = _read_mapped_csv(Path(table_path), TABLE_COLUMNS, _TABLE_COL_ALIASES)
    table = {r["id"]: {**r, "status": _norm_status(r.get("status", ""))} for r in table_rows}
    checklist_rows, _ = _read_mapped_csv(Path(checklist_path), CHECK_COLUMNS, _CHECK_COL_ALIASES)

    solids = read_step_solids(step_path, backend=backend)
    actual_backend = solids[0]["backend"] if solids else backend
    results = []
    for r in checklist_rows:
        chk = _CHECK_KIND_ALIASES.get(r["check"], _CHECK_KIND_ALIASES.get(r["check"].lower(), r["check"]))
        row = table.get(r["id"])
        want = _number(row["value"]) if row else None
        hits = [s for s in solids if r["part"] and r["part"] in s["part"]]
        reason, actual = "", None

        if chk not in CHECK_KINDS:
            reason = f"Unsupported check kind '{r['check']}'; allowed: {'/'.join(CHECK_KINDS)}"
        elif row is None or want is None:
            reason = "Dimension id missing or non-numeric in table."
        elif row["status"] == "obsolete":
            reason = "Dimension id is obsolete and cannot be used for acceptance."
        elif chk == "count":
            actual = float(len(hits))
            if abs(actual - want) > 1e-6:
                reason = f"Solid count mismatch (actual {int(actual)}, expected {int(round(want))})."
        elif not hits:
            reason = f"Part '{r['part']}' not found in STEP solids."
        elif chk == "volume":
            vols = [s.get("volume_mm3") for s in hits]
            if any(v is None for v in vols):
                reason = "Pure regex backend cannot compute exact B-Rep volume; install cadquery-ocp and use backend='ocp'."
            else:
                tol = max(1.0, abs(want) * volume_tolerance_rel)
                bad = [v for v in vols if v is None or abs(v - want) > tol]
                actual = bad[0] if bad else vols[0]
                reason = "Volume mismatch." if bad else ""
        else:
            per_part = []
            for s in hits:
                if chk == "diameter":
                    per_part.append(min(s["diameters_mm"], key=lambda d: abs(d - want), default=None))
                elif chk == "hole_distance":
                    per_part.append(min(s.get("hole_distances_mm") or [], key=lambda d: abs(d - want), default=None))
                else:
                    idx_dim = int(chk[-1]) - 1
                    per_part.append(s["size_mm"][idx_dim] if idx_dim < len(s["size_mm"]) else None)
            bad = [v for v in per_part if v is None or abs(v - want) > tolerance_mm]
            actual = bad[0] if bad else per_part[0]
            reason = "Dimension mismatch." if bad else ""

        results.append(
            {
                "part": r["part"],
                "check": chk,
                "id": r["id"],
                "status": row["status"] if row else "",
                "expected_mm": want,
                "actual_mm": actual,
                "ok": not reason,
                "reason": reason,
            }
        )
    failed = [x for x in results if not x["ok"]]
    return {
        "step": str(step_path),
        "backend": actual_backend,
        "solids": len(solids),
        "checked": len(results),
        "failed": failed,
        "results": results,
        "passed": bool(results) and not failed,
    }


def summarize_step_solids(step_path: str | Path, *, backend: str = "auto") -> dict[str, Any]:
    """Summarize STEP solids grouped by part name (counts, sizes, diameters, hole distances, optional volumes)."""
    solids = read_step_solids(step_path, backend=backend)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in solids:
        grouped[s["part"]].append(s)

    parts: dict[str, dict[str, Any]] = {}
    for name in sorted(grouped):
        items = grouped[name]
        unique_sizes = sorted({tuple(it["size_mm"]) for it in items})
        unique_diams = sorted({d for it in items for d in it["diameters_mm"]})
        unique_dists = sorted({d for it in items for d in (it.get("hole_distances_mm") or [])})
        vols = [it["volume_mm3"] for it in items if it.get("volume_mm3") is not None]
        parts[name] = {
            "solid_count": len(items),
            "unique_sizes_mm": [list(sz) for sz in unique_sizes],
            "unique_diameters_mm": unique_diams,
            "unique_hole_distances_mm": unique_dists,
            "volumes_mm3": vols or None,
            "is_heterogeneous_multibody": len(unique_sizes) > 1,
        }
    return {
        "step": str(step_path),
        "backend": solids[0]["backend"] if solids else backend,
        "total_solids": len(solids),
        "unique_part_names": len(parts),
        "parts": parts,
    }
