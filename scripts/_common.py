"""Shared helpers for scan.py and cut.py.

Kept small on purpose: only put things here that both scripts actually use.
If a helper has only one caller, leave it inline in that script.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import numpy as np


# Locate defaults.toml next to the repo root (one level up from this file's
# parent directory: scripts/_common.py -> scripts/ -> repo root).
_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = _REPO_ROOT / "defaults.toml"


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Read a TOML config file. Returns {} if the file doesn't exist.

    Both scripts treat the config as a source of *defaults*. CLI flags
    override whatever's in here.
    """
    config_path = path or DEFAULT_CONFIG_PATH
    if not config_path.exists():
        return {}
    with config_path.open("rb") as f:
        return tomllib.load(f)


def parse_time(time_str: str) -> float:
    """Parse "MM:SS.mmm", "HH:MM:SS.mmm", or "SS.mmm" into seconds."""
    parts = time_str.strip().split(":")
    if len(parts) == 1:
        return float(parts[0])
    if len(parts) == 2:
        return float(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"bad time format: {time_str!r}")


def fmt_time(t: float) -> str:
    """Format seconds as MM:SS.mmm."""
    m = int(t // 60)
    s = t % 60
    return f"{m:02d}:{s:06.3f}"


def db(x: np.ndarray | float, eps: float = 1e-10) -> np.ndarray | float:
    """Convert amplitude to dBFS-ish (relative). Clips zeros to eps to avoid log(0)."""
    return 20.0 * np.log10(np.maximum(x, eps))
