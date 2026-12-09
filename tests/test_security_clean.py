"""Public open-source repository security gate: zero private company info or secrets."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PATTERNS = [
    re.compile(r"gaochang", re.IGNORECASE),
    re.compile(r"GcCarLifts", re.IGNORECASE),
    re.compile(r"高昌"),
    re.compile(r"金蝶|k3cloud|GC202508", re.IGNORECASE),
    re.compile(r"10\.1\.\d+\.\d+"),
    re.compile(r"GZDZ\d{4}", re.IGNORECASE),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
]


def test_zero_private_company_data_or_secrets() -> None:
    offenders: list[str] = []
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in (".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "out") for part in path.parts):
            continue
        if path.name == "test_security_clean.py":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pat in FORBIDDEN_PATTERNS:
            if pat.search(text):
                offenders.append(f"{path.relative_to(REPO_ROOT)} matched {pat.pattern}")
    assert offenders == [], f"Private or secret patterns leaked: {offenders}"
