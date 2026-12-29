# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Parquet output writer with XDG run directories and run provenance."""

from __future__ import annotations

import datetime
import json
import pathlib
import re
from typing import TYPE_CHECKING, Any

import platformdirs

from lightroom_2_darktable.__about__ import __version__

if TYPE_CHECKING:
    import pandas as pd


_RUN_NAME = re.compile(r"^(\d{8}T\d{6})(\d{6})?Z(?:-(\d+))?$")


def _run_sort_key(name: str) -> tuple[datetime.datetime, int, int]:
    """Order run-dir names by creation time (timestamp, then collision suffix).

    Tolerates legacy second-resolution ``...SSZ`` names, which sort after
    the newer microsecond ``...SSffffffZ`` names under plain string
    ordering and would otherwise shadow them in ``find_latest_table``.
    When timestamp and suffix are equal, an explicit microsecond-format
    name sorts after a legacy name (the precision tie-breaker), so a
    zero-fraction ``...SS000000Z`` name still wins over ``...SSZ``.
    Non-matching names and timestamp-shaped names with invalid calendar
    values sort oldest.

    Args:
        name: Run directory name to order.

    Returns:
        The parsed timestamp, numeric collision suffix, and format
        precision (0 for legacy second-resolution names, 1 for explicit
        microsecond names), or the oldest sentinel key when the name
        cannot be parsed.
    """
    oldest = (datetime.datetime.min.replace(tzinfo=datetime.UTC), -1, -1)
    match = _RUN_NAME.match(name)
    if match is None:
        return oldest
    try:
        stamp = datetime.datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(
            tzinfo=datetime.UTC, microsecond=int(match.group(2) or 0)
        )
        suffix = int(match.group(3) or 0)
    except ValueError:
        return oldest
    precision = 1 if match.group(2) is not None else 0
    return (stamp, suffix, precision)


def new_run_dir(
    base: pathlib.Path | None = None, *, now: datetime.datetime | None = None
) -> pathlib.Path:
    """Create and return a fresh timestamped run directory.

    Args:
        base: Output root. Defaults to the application's XDG data dir
            (``platformdirs.user_data_dir("lightroom_2_darktable")``).
        now: Timestamp to name the run after; defaults to the current
            UTC time. Tests inject a fixed value to force collisions.

    Returns:
        The created ``runs/<UTC-timestamp>`` directory (FR-010). Names use
        microsecond resolution so back-to-back commands never collapse
        into one run dir (T048), and a counter suffix guards the
        pathological same-microsecond case — creation is atomic
        (``mkdir()`` first, advancing the suffix on ``FileExistsError``;
        no check-then-create race). ``find_latest_table`` orders run
        names — including legacy second-resolution ones — by creation
        time rather than raw string order.
    """
    root = base or pathlib.Path(platformdirs.user_data_dir("lightroom_2_darktable"))
    runs = root / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.datetime.now(datetime.UTC)).strftime("%Y%m%dT%H%M%S%fZ")
    run = runs / stamp
    counter = 1
    while True:
        try:
            run.mkdir()
        except FileExistsError:
            run = runs / f"{stamp}-{counter}"
            counter += 1
            continue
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
        Path of the newest matching table across runs, or None. Runs are
        ordered by creation time (parsed from the directory name), so
        legacy second-resolution ``...SSZ`` names order correctly against
        newer microsecond names and against suffixed collisions (T048).
    """
    root = base or pathlib.Path(platformdirs.user_data_dir("lightroom_2_darktable"))
    runs_root = root / "runs"
    if not runs_root.exists():
        return None
    for run in sorted(
        runs_root.iterdir(), key=lambda path: _run_sort_key(path.name), reverse=True
    ):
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
