"""Open-source CAD upstream watchlist validator & read-only GitHub update checker.

Zero mandatory dependencies (pure Python 3.11+ stdlib):
1. Offline mode (`offline=True`): validates `data/upstream_watchlist.json` schema integrity,
   permissive license allowlist compliance, baseline SHA format, and local target existence.
2. Online mode (`offline=False`): read-only GitHub REST API check comparing each tracked
   repository's branch HEAD against `baseline_sha` (never mutates the local repo).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_WATCHLIST_REL = Path("data/upstream_watchlist.json")
ALLOWED_LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause"}


def load_watchlist(path: str | Path) -> dict[str, Any]:
    """Load an upstream CAD watchlist JSON file."""
    p = Path(path).resolve()
    text = p.read_text(encoding="utf-8-sig")
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("repos"), list):
        raise ValueError(f"Invalid upstream watchlist (missing 'repos' list): {p}")
    return data


def _github_get_json(url: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
    headers = {
        "User-Agent": "agent-solidworks-flow-UpstreamTracker/0.4",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_upstream_watchlist(
    watchlist_path: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
    offline: bool = True,
    fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate upstream CAD watchlist; when `offline=False`, query GitHub for commits beyond baseline_sha."""
    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[2]
    wpath = Path(watchlist_path).resolve() if watchlist_path else (root / DEFAULT_WATCHLIST_REL)
    data = load_watchlist(wpath)
    allowed = set((data.get("policy") or {}).get("allowed_code_reference_licenses") or ALLOWED_LICENSES)

    problems: list[str] = []
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    get_json = fetcher or _github_get_json

    for item in data["repos"]:
        rid = str(item.get("id") or "").strip()
        repo = str(item.get("repo") or "").strip()
        branch = str(item.get("branch") or "main").strip()
        lic = str(item.get("license") or "NONE").strip()
        base_sha = str(item.get("baseline_sha") or "").strip()
        targets = [str(t) for t in item.get("local_targets", [])]

        if not rid or rid in seen_ids:
            problems.append(f"Watchlist entry id missing or duplicated: {rid!r}")
        seen_ids.add(rid)
        if "/" not in repo:
            problems.append(f"{rid}: invalid repo format (expected 'owner/name'): {repo!r}")
        if lic not in allowed:
            problems.append(f"{rid} ({repo}): license {lic!r} is outside allowlist {sorted(allowed)}")
        if len(base_sha) < 7:
            problems.append(f"{rid} ({repo}): invalid baseline_sha {base_sha!r}")

        missing_targets = [t for t in targets if not (root / t).is_file()]
        if missing_targets:
            problems.append(f"{rid}: missing local_targets: {', '.join(missing_targets)}")

        entry: dict[str, Any] = {
            "id": rid,
            "repo": repo,
            "branch": branch,
            "license": lic,
            "baseline_sha": base_sha,
            "baseline_date": str(item.get("baseline_date") or ""),
            "absorption_mode": str(item.get("absorption_mode") or ""),
            "local_targets": targets,
            "missing_targets": missing_targets,
            "status": "offline_ok" if not missing_targets else "local_target_missing",
        }

        if not offline and "/" in repo:
            try:
                head = get_json(f"https://api.github.com/repos/{repo}/commits/{branch}")
                latest_sha = str(head.get("sha") or "")[:12]
                commit_info = head.get("commit") or {}
                latest_date = str((commit_info.get("committer") or {}).get("date") or "")[:10]
                latest_msg = str(commit_info.get("message") or "").splitlines()[0][:120]
                entry["latest_sha"] = latest_sha
                entry["latest_date"] = latest_date
                entry["latest_message"] = latest_msg
                if latest_sha.startswith(base_sha[:7]) or base_sha.startswith(latest_sha[:7]):
                    entry["status"] = "up_to_date"
                else:
                    entry["status"] = "update_available"
                    entry["compare_url"] = f"https://github.com/{repo}/compare/{base_sha}...{latest_sha}"
            except urllib.error.HTTPError as exc:
                entry["status"] = "fetch_error"
                entry["error"] = f"HTTP {exc.code}"
            except Exception as exc:  # noqa: BLE001
                entry["status"] = "fetch_error"
                entry["error"] = str(exc)[:120]

        entries.append(entry)

    updates = [e for e in entries if e["status"] == "update_available"]
    errors = [e for e in entries if e["status"] == "fetch_error"]
    return {
        "watchlist": str(wpath),
        "offline": offline,
        "total_repos": len(entries),
        "updates_available": len(updates),
        "fetch_errors": len(errors),
        "problems": problems,
        "passed": len(problems) == 0 and len(errors) == 0,
        "entries": entries,
    }
