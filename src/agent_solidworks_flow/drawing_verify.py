"""Exported drawing PDF evidence readback and delivery freshness gates.

Core functionality uses zero mandatory dependencies (pure Python 3.11+ stdlib).
PDF text extraction uses optional `pymupdf` (`fitz`) or an injectable `page_extractor`
callback for offline deterministic testing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .survey import DimensionTable

_GARBLED_RE = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f]")


def file_sha256(path: str | Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_delivery_freshness(
    paths: Sequence[str | Path],
    *,
    baseline_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify deliverable files exist, are non-empty, and changed relative to baseline SHA-256."""
    prev = {str(Path(k).resolve()).lower(): v for k, v in (baseline_hashes or {}).items()}
    entries: list[dict[str, Any]] = []
    problems: list[str] = []

    for raw in paths:
        p = Path(raw).resolve()
        key = str(p).lower()
        if not p.is_file():
            entries.append({"path": str(p), "status": "missing", "sha256": None, "size_bytes": 0})
            problems.append(f"Missing deliverable file: {p.name}")
            continue
        size = p.stat().st_size
        if size == 0:
            entries.append({"path": str(p), "status": "empty", "sha256": None, "size_bytes": 0})
            problems.append(f"Empty deliverable file: {p.name}")
            continue
        digest = file_sha256(p)
        old_digest = prev.get(key) or (baseline_hashes or {}).get(p.name)
        if old_digest and old_digest.lower() == digest.lower():
            entries.append({"path": str(p), "status": "stale_unchanged", "sha256": digest, "size_bytes": size})
            problems.append(f"Deliverable is byte-identical to previous baseline (stale): {p.name}")
        else:
            entries.append({"path": str(p), "status": "fresh", "sha256": digest, "size_bytes": size})

    return {
        "passed": bool(entries) and not problems,
        "checked": len(entries),
        "entries": entries,
        "problems": problems,
    }


def _extract_pdf_pages_pymupdf(pdf_path: Path) -> list[dict[str, Any]]:
    try:
        import pymupdf
    except ImportError as exc:
        raise RuntimeError(
            "Optional dependency 'pymupdf' is required to extract text from PDF drawings. "
            "Install with `pip install pymupdf` or run with `uv run --with pymupdf ...`, "
            "or pass a custom `page_extractor` callback."
        ) from exc

    pages: list[dict[str, Any]] = []
    with pymupdf.open(pdf_path) as doc:
        for idx, page in enumerate(doc, start=1):
            text = page.get_text("text") or ""
            words = page.get_text("words") or []
            pages.append(
                {
                    "page": idx,
                    "width_pt": round(float(page.rect.width), 2),
                    "height_pt": round(float(page.rect.height), 2),
                    "text": text,
                    "word_count": len(words),
                }
            )
    return pages


def _format_dim_tokens(val: float) -> list[str]:
    """Generate common drawing annotation representations for a numeric dimension (e.g. 120, 120.0, 120.00)."""
    rounded = round(val, 4)
    tokens = [f"{rounded:g}"]
    if abs(rounded - round(rounded)) < 1e-6:
        i = int(round(rounded))
        tokens.extend([str(i), f"{i}.0", f"{i}.00"])
    else:
        tokens.extend([f"{rounded:.1f}", f"{rounded:.2f}"])
    return list(dict.fromkeys(tokens))


def verify_drawing_pdf(
    pdf_path: str | Path,
    *,
    required_tokens: Sequence[str] = (),
    forbidden_tokens: Sequence[str] = (),
    table_csv: str | Path | None = None,
    required_dim_ids: Sequence[str] = (),
    previous_sha256: str | None = None,
    page_extractor: Callable[[Path], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Read back an exported drawing PDF and verify freshness, legibility, tokens, and dimensions."""
    p = Path(pdf_path).resolve()
    if not p.is_file() or p.stat().st_size == 0:
        return {
            "pdf": str(p),
            "passed": False,
            "sha256": None,
            "pages": 0,
            "checked_dims": [],
            "issues": [{"code": "DRAWING_FILE_MISSING", "message": f"Drawing PDF missing or empty: {p}"}],
        }

    digest = file_sha256(p)
    issues: list[dict[str, Any]] = []

    if previous_sha256 and previous_sha256.strip().lower() == digest.lower():
        issues.append(
            {
                "code": "DELIVERY_STALE_UNCHANGED",
                "message": "Exported PDF SHA-256 matches previous baseline; file appears not freshly regenerated.",
            }
        )

    extractor = page_extractor or _extract_pdf_pages_pymupdf
    pages = extractor(p)
    if not pages:
        issues.append({"code": "DRAWING_EMPTY_PDF", "message": "Drawing PDF contains 0 pages."})

    full_text_parts: list[str] = []
    for pg in pages:
        txt = str(pg.get("text") or "")
        full_text_parts.append(txt)
        if not txt.strip():
            issues.append(
                {
                    "code": "DRAWING_EMPTY_PAGE",
                    "message": f"Page {pg.get('page')} has no extractable text or annotations.",
                }
            )
        if _GARBLED_RE.search(txt):
            issues.append(
                {
                    "code": "DRAWING_GARBLED_TEXT",
                    "message": f"Page {pg.get('page')} contains replacement or control characters (check font embedding).",
                }
            )

    full_text = "\n".join(full_text_parts)

    for raw_forbid in forbidden_tokens:
        ft = str(raw_forbid).strip()
        if not ft:
            continue
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(ft)}(?![A-Za-z0-9])", full_text):
            issues.append(
                {
                    "code": "DRAWING_FORBIDDEN_TOKEN",
                    "message": f"Forbidden stamp/token '{ft}' detected in unapproved drawing PDF.",
                    "token": ft,
                }
            )

    missing_tokens: list[str] = []
    for tok in required_tokens:
        t = str(tok).strip()
        if t and t not in full_text:
            missing_tokens.append(t)
    if missing_tokens:
        issues.append(
            {
                "code": "DRAWING_MISSING_TOKEN",
                "message": f"Drawing PDF is missing required text/part numbers: {', '.join(missing_tokens)}",
                "missing": missing_tokens,
            }
        )

    checked_dims: list[dict[str, Any]] = []
    if required_dim_ids:
        if table_csv is None:
            raise ValueError("`table_csv` must be provided when `required_dim_ids` is non-empty.")
        dims = DimensionTable(table_csv)
        for code in required_dim_ids:
            val = dims.get(code)
            candidates = _format_dim_tokens(val)
            matched = next((c for c in candidates if re.search(rf"(?<![0-9.]){re.escape(c)}(?![0-9])", full_text)), None)
            checked_dims.append({"id": code, "expected_mm": val, "matched_token": matched, "ok": matched is not None})
            if matched is None:
                issues.append(
                    {
                        "code": "DRAWING_MISSING_DIMENSION",
                        "message": f"Dimension {code}={val:g} mm from dimension table not found in drawing PDF.",
                        "id": code,
                        "expected_mm": val,
                    }
                )

    return {
        "pdf": str(p),
        "sha256": digest,
        "pages": len(pages),
        "checked_dims": checked_dims,
        "issues": issues,
        "passed": len(issues) == 0,
    }


def save_freshness_manifest(paths: Sequence[str | Path], manifest_path: str | Path) -> dict[str, str]:
    """Save SHA-256 digests of deliverable files to a JSON manifest for next-round freshness checks."""
    hashes = {Path(raw).name: file_sha256(raw) for raw in paths if Path(raw).is_file() and Path(raw).stat().st_size > 0}
    target = Path(manifest_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(hashes, ensure_ascii=False, indent=2), encoding="utf-8")
    return hashes
