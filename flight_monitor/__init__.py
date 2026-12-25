"""Installable Python package shim for Flight Monitor (`uvx` / `pip` / console scripts)."""
from __future__ import annotations

from pathlib import Path
import sys

__version__ = "1.3.0"


def ensure_scripts_on_path() -> Path:
    """Resolve runtime scripts directory in both source checkout and wheel installations."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = [
        pkg_dir.parent / ".agents" / "skills" / "flight-monitor" / "scripts",
        pkg_dir / "_runtime" / "scripts",
    ]
    for cand in candidates:
        if (cand / "flight_cli.py").is_file():
            s = str(cand)
            if s not in sys.path:
                sys.path.insert(0, s)
            return cand
    raise FileNotFoundError("Flight Monitor scripts directory not found")
