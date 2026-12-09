"""Closed-file OLE2 / CFBF SolidWorks library indexer (zero SolidWorks GUI required).

Inspired by `Kadenvh/adze-cad`'s closed-file OLE indexer: scans thousands of `.SLDPRT`,
`.SLDASM`, and `.SLDDRW` files in seconds without consuming a SolidWorks license.
Pure Python 3.11+ standard library implementation.
"""

from __future__ import annotations

import hashlib
import re
import struct
from collections import Counter
from pathlib import Path
from typing import Any

SW_EXTENSIONS = {".SLDPRT": "PART", ".SLDASM": "ASSEMBLY", ".SLDDRW": "DRAWING"}
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
SW_COMP_VERSION_TAG = b"\x00\x00\x00\x04"  # Bytes [4:8] of SolidWorks 2015-2026 compressed storage

# Common custom property keys embedded inside SolidWorks OLE streams (UTF-16LE or ASCII)
KNOWN_PROP_KEYS = (
    "Material",
    "PartNo",
    "Description",
    "Weight",
    "Thickness",
    "DrawingNo",
    "Revision",
    "Author",
    "CheckedBy",
    "SurfaceFinish",
)


def is_ole2_compound_file(path: Path) -> bool:
    """Check whether a file starts with the Microsoft CFBF / OLE2 header signature."""
    try:
        with path.open("rb") as f:
            return f.read(8) == OLE2_MAGIC
    except OSError:
        return False


def _read_ole2_directory_names(raw: bytes) -> list[str]:
    """Parse OLE2 / CFBF header and extract top-level stream/storage names using stdlib only."""
    if len(raw) < 512 or raw[:8] != OLE2_MAGIC:
        return []
    try:
        sector_shift = struct.unpack_from("<H", raw, 30)[0]
        sector_size = 1 << sector_shift
        first_dir_sector = struct.unpack_from("<I", raw, 48)[0]
        dir_offset = (first_dir_sector + 1) * sector_size
        if dir_offset >= len(raw):
            return []
        names: list[str] = []
        # Read up to 64 directory entries (128 bytes each)
        max_entries = min(64, (len(raw) - dir_offset) // 128)
        for i in range(max_entries):
            entry_off = dir_offset + i * 128
            name_len = struct.unpack_from("<H", raw, entry_off + 64)[0]
            obj_type = raw[entry_off + 66]
            if obj_type == 0 or name_len < 2 or name_len > 64:
                continue
            name_bytes = raw[entry_off : entry_off + name_len - 2]
            decoded = name_bytes.decode("utf-16le", errors="ignore").strip("\x00").strip()
            if decoded:
                names.append(decoded)
        return names
    except Exception:
        return []


def _extract_sw_hints_from_bytes(raw: bytes) -> dict[str, Any]:
    """Extract SolidWorks version markers and UTF-16LE / ASCII custom property hints."""
    # Look for SW version markers such as SW2024 / SOLIDWORKS 2026
    sw_ver_match = re.search(rb"SOLIDWORKS\s+20\d{2}|SW20\d{2}", raw[:65536])
    sw_version_hint = sw_ver_match.group(0).decode("ascii", errors="ignore") if sw_ver_match else ""

    props: dict[str, str] = {}
    sample = raw[:262144]  # Bound scan window to 256 KB per file for high speed
    # Decode UTF-16LE runs and ASCII runs for simple Key=Value or Key\x00Value patterns
    ascii_text = sample.decode("latin-1", errors="ignore")
    for key in KNOWN_PROP_KEYS:
        m = re.search(rf"{re.escape(key)}\s*[:=]\s*([A-Za-z0-9_.\-/ ]{{1,48}})", ascii_text)
        if m:
            props[key] = m.group(1).strip()

    return {"sw_version_hint": sw_version_hint, "extracted_properties": props}


def inspect_sw_file_closed(path: Path, *, compute_sha256: bool = True) -> dict[str, Any]:
    """Inspect a single closed SolidWorks file without launching SolidWorks."""
    stat = path.stat()
    ext = path.suffix.upper()
    doc_type = SW_EXTENSIONS.get(ext, "OTHER")
    raw_head = b""
    sha256_hex = ""

    h = hashlib.sha256() if compute_sha256 else None
    with path.open("rb") as f:
        chunk = f.read(262144)
        raw_head = chunk
        if h is not None:
            while chunk:
                h.update(chunk)
                chunk = f.read(1048576)
            sha256_hex = h.hexdigest()

    is_ole2 = raw_head[:8] == OLE2_MAGIC
    is_zip_opc = raw_head[:4] == ZIP_MAGIC
    is_sw_comp = len(raw_head) >= 16 and raw_head[4:8] == SW_COMP_VERSION_TAG and stat.st_size >= 4096
    is_valid_container = is_ole2 or is_zip_opc or is_sw_comp
    if is_ole2:
        streams = _read_ole2_directory_names(raw_head)
        container_fmt = "OLE2_CFBF"
    elif is_sw_comp:
        streams = ["SW_COMPRESSED_STORAGE"]
        container_fmt = "SW_2015_PLUS_COMPRESSED"
    elif is_zip_opc:
        streams = ["ZIP_OPC_CONTAINER"]
        container_fmt = "SW_ZIP_OPC"
    else:
        streams = []
        container_fmt = "INVALID"
    hints = _extract_sw_hints_from_bytes(raw_head)

    return {
        "path": str(path),
        "name": path.name,
        "stem": path.stem,
        "doc_type": doc_type,
        "size_bytes": stat.st_size,
        "mtime_epoch": int(stat.st_mtime),
        "sha256": sha256_hex,
        "is_ole2_valid": is_valid_container,
        "container_format": container_fmt,
        "ole_streams": streams[:20],
        "sw_version_hint": hints["sw_version_hint"],
        "extracted_properties": hints["extracted_properties"],
    }


def index_cad_directory(
    root_dir: str | Path,
    *,
    recursive: bool = True,
    compute_sha256: bool = True,
) -> dict[str, Any]:
    """Scan a SolidWorks library directory and audit pairing, duplicates, and temp lock files."""
    root = Path(root_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Directory not found: {root}")

    pattern = "**/*" if recursive else "*"
    records: list[dict[str, Any]] = []
    temp_lock_files: list[str] = []
    type_counts: Counter[str] = Counter()
    parts_stems: set[str] = set()
    asm_stems: set[str] = set()
    drw_stems: set[str] = set()
    hash_groups: dict[str, list[str]] = {}

    for p in sorted(root.glob(pattern)):
        if not p.is_file():
            continue
        ext = p.suffix.upper()
        if ext not in SW_EXTENSIONS:
            continue
        if p.name.startswith("~$"):
            temp_lock_files.append(str(p))
            continue
        rec = inspect_sw_file_closed(p, compute_sha256=compute_sha256)
        records.append(rec)
        dt = rec["doc_type"]
        type_counts[dt] += 1
        stem_key = p.stem.upper()
        if dt == "PART":
            parts_stems.add(stem_key)
        elif dt == "ASSEMBLY":
            asm_stems.add(stem_key)
        elif dt == "DRAWING":
            drw_stems.add(stem_key)
        if rec["sha256"]:
            hash_groups.setdefault(rec["sha256"], []).append(str(p))

    models_3d = parts_stems | asm_stems
    models_without_drawing = sorted(models_3d - drw_stems)
    orphan_drawings = sorted(drw_stems - models_3d)
    exact_duplicates = [paths for paths in hash_groups.values() if len(paths) > 1]
    corrupt_ole_files = [r["path"] for r in records if not r["is_ole2_valid"]]

    return {
        "root_dir": str(root),
        "total_sw_files": len(records),
        "counts_by_type": dict(type_counts),
        "temp_lock_files": temp_lock_files,
        "corrupt_or_non_ole2_files": corrupt_ole_files,
        "pairing_audit": {
            "total_3d_models": len(models_3d),
            "total_2d_drawings": len(drw_stems),
            "paired_count": len(models_3d & drw_stems),
            "models_without_drawing": models_without_drawing,
            "orphan_drawings": orphan_drawings,
        },
        "exact_byte_duplicate_groups": exact_duplicates,
        "files": records,
    }
