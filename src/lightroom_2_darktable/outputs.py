# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Parquet output writer with XDG run directories and run provenance."""

from __future__ import annotations

import datetime
import json
import pathlib
from typing import TYPE_CHECKING, Any

import platformdirs

from lightroom_2_darktable.__about__ import __version__

if TYPE_CHECKING:
    import pandas as pd


def new_run_dir(base: pathlib.Path | None = None) -> pathlib.Path:
    """Create and return a fresh timestamped run directory.

    Args:
        base: Output root. Defaults to the application's XDG data dir
            (``platformdirs.user_data_dir("lightroom_2_darktable")``).

    Returns:
        The created ``runs/<UTC-timestamp>`` directory (FR-010). Names use
        microsecond resolution so back-to-back commands never collapse
        into one run dir (T048), and a counter suffix guards the
        pathological same-microsecond case — both preserve the
        lexicographic ordering ``find_latest_table`` relies on.
    """
    root = base or pathlib.Path(platformdirs.user_data_dir("lightroom_2_darktable"))
    runs = root / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    run = runs / stamp
    counter = 1
    while run.exists():
        run = runs / f"{stamp}-{counter}"
        counter += 1
    run.mkdir()
    return run


def write_table(frame: pd.DataFrame, name: str, run: pathlib.Path) -> pathlib.Path:
    """Write a dataframe as ``<name>.parquet`` inside the run directory.

    Args:
        frame: Table to persist.
        name: Table name (e.g. ``missing_on_disk``).
        run: Run directory from :func:`new_run_dir`.

    Returns:
        Path of the written parquet file.
    """
    path = run / f"{name}.parquet"
    frame.to_parquet(path, index=False)
    return path


def write_manifest(
    run: pathlib.Path,
    *,
    inputs: dict[str, str],
    row_counts: dict[str, int],
    error_count: int,
) -> pathlib.Path:
    """Write the run manifest recording provenance (data-model.md manifest).

    Args:
        run: Run directory.
        inputs: Mapping of input name to absolute path.
        row_counts: Row count per output table.
        error_count: Number of unreadable/failed files encountered.

    Returns:
        Path of the written ``manifest.json``.
    """
    manifest: dict[str, Any] = {
        "tool_version": __version__,
        "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
        "inputs": inputs,
        "row_counts": row_counts,
        "error_count": error_count,
    }
    path = run / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return path


def find_latest_table(name: str, base: pathlib.Path | None = None) -> pathlib.Path | None:
    """Locate the most recent run's ``<name>.parquet``.

    Args:
        name: Table name (e.g. ``file_index``).
        base: Output root; defaults to the XDG data dir.

    Returns:
        Path of the newest matching table across runs, or None.
    """
    root = base or pathlib.Path(platformdirs.user_data_dir("lightroom_2_darktable"))
    runs_root = root / "runs"
    if not runs_root.exists():
        return None
    for run in sorted(runs_root.iterdir(), reverse=True):
        candidate = run / f"{name}.parquet"
        if candidate.exists():
            return candidate
    return None


def write_summary(text: str, run: pathlib.Path) -> pathlib.Path:
    """Write the human-readable run summary next to the tables.

    Args:
        text: Rendered summary text.
        run: Run directory.

    Returns:
        Path of the written ``summary.txt``.
    """
    path = run / "summary.txt"
    path.write_text(text)
    return path
