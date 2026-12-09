"""Local host environment and SolidWorks 2020-2026 installation/COM detector."""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# SolidWorks major COM version number -> release year mapping
SW_COM_MAJOR_TO_YEAR: dict[int, int] = {
    28: 2020,
    29: 2021,
    30: 2022,
    31: 2023,
    32: 2024,
    33: 2025,
    34: 2026,
    35: 2027,
}


def _detect_windows_com_progids() -> list[str]:
    if sys.platform != "win32":
        return []
    import winreg

    candidates = [
        "SldWorks.Application",
        *[f"SldWorks.Application.{major}" for major in range(28, 36)],
        "SwDocumentMgr.SwDMClassFactory",
    ]
    found: list[str] = []
    for progid in candidates:
        try:
            key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid)
            winreg.CloseKey(key)
            found.append(progid)
        except OSError:
            continue
    return found


def _detect_solidworks_installs() -> list[dict[str, str]]:
    if sys.platform != "win32":
        return []
    installs: list[dict[str, str]] = []
    roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SOLIDWORKS Corp",
    ]
    for root in roots:
        if not root.exists():
            continue
        for child in sorted(root.iterdir()):
            exe = child / "SLDWORKS.exe"
            if exe.is_file():
                installs.append({"folder": child.name, "exe_path": str(exe)})
    return installs


def _detect_running_solidworks() -> list[int]:
    if sys.platform != "win32":
        return []
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        pids: list[int] = []
        for line in proc.stdout.splitlines():
            if "SLDWORKS.exe" in line:
                parts = [p.strip().strip('"') for p in line.split(",")]
                if len(parts) >= 2 and parts[1].isdigit():
                    pids.append(int(parts[1]))
        return pids
    except Exception:
        return []


def detect_host_env() -> dict[str, Any]:
    """Return a clean summary of local Python, SolidWorks COM, and headless CAD capabilities."""
    progids = _detect_windows_com_progids()
    detected_years: list[int] = []
    for pid in progids:
        if pid.startswith("SldWorks.Application."):
            suffix = pid.rsplit(".", 1)[-1]
            if suffix.isdigit() and int(suffix) in SW_COM_MAJOR_TO_YEAR:
                detected_years.append(SW_COM_MAJOR_TO_YEAR[int(suffix)])

    has_pywin32 = (
        importlib.util.find_spec("win32com") is not None
        and importlib.util.find_spec("pythoncom") is not None
    )
    has_cadquery = importlib.util.find_spec("cadquery") is not None
    has_build123d = importlib.util.find_spec("build123d") is not None
    has_ezdxf = importlib.util.find_spec("ezdxf") is not None
    has_pillow = importlib.util.find_spec("PIL") is not None

    can_run_live_com = (
        sys.platform == "win32" and has_pywin32 and "SldWorks.Application" in progids
    )
    running_pids = _detect_running_solidworks()

    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "uv_available": shutil.which("uv") is not None,
        "solidworks_installs": _detect_solidworks_installs(),
        "com_progids": progids,
        "detected_sw_years": sorted(set(detected_years)),
        "running_sldworks_pids": running_pids,
        "capabilities": {
            "live_com_ready": can_run_live_com,
            "pywin32": has_pywin32,
            "document_manager_com": "SwDocumentMgr.SwDMClassFactory" in progids,
            "headless_ole_indexer": True,
            "headless_step_dxf_audit": True,
            "mock_cad_simulator": True,
            "optional_cadquery": has_cadquery,
            "optional_build123d": has_build123d,
            "optional_ezdxf": has_ezdxf,
            "optional_pillow": has_pillow,
        },
        "recommended_backend": "live" if can_run_live_com else "mock",
    }
