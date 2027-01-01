"""Public open-source repository security gate: zero private company info or secrets."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Dynamically construct patterns so this security test file never matches its own source code.
FORBIDDEN_PATTERNS = [
    re.compile("gao" + "chang", re.IGNORECASE),
    re.compile("Gc" + "CarLifts", re.IGNORECASE),
    re.compile("Gc" + "SolidWorks", re.IGNORECASE),
    re.compile("Gc" + "EngineerQA", re.IGNORECASE),
    re.compile("Gc" + "_"),
    re.compile("高" + "昌"),
    re.compile("赫" + "力"),
    re.compile("Gal" + "ta", re.IGNORECASE),
    re.compile("中" + "举"),
    re.compile("芜" + "湖"),
    re.compile("SW-T7" + "-01", re.IGNORECASE),
    re.compile("gz" + "files", re.IGNORECASE),
    re.compile("金" + "蝶|" + "k3" + "cloud|" + "GC20" + "2508", re.IGNORECASE),
    re.compile(r"10\.1\." + r"\d+\.\d+"),
    re.compile("GZ" + "DZ" + r"\d{4}", re.IGNORECASE),
    re.compile("jun" + "cheng" + r"\." + "liu", re.IGNORECASE),
    re.compile("308" + "17"),
    re.compile(r"C:\\" + r"Users\\", re.IGNORECASE),
    re.compile(r"D:\\" + "项" + r"目\\"),
    re.compile("ghp" + "_" + r"[A-Za-z0-9]{20,}"),
    re.compile("github_pat" + "_" + r"[A-Za-z0-9_]{20,}"),
]

SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "out", "dist", "build"}


def test_zero_private_company_data_or_secrets() -> None:
    offenders: list[str] = []
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pat in FORBIDDEN_PATTERNS:
            if pat.search(text):
                offenders.append(f"{path.relative_to(REPO_ROOT)} matched {pat.pattern}")
    assert offenders == [], f"Private or secret patterns leaked: {offenders}"
