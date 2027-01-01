# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Whole-volume scanner: walk, classify, and hash the reference set.

Read-only by construction (constitution Principle I/IV): the scanner only
enumerates and reads; the only writes are its returned dataframe.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys

import pandas as pd
import ray

from lightroom_2_darktable import constants

COLUMNS = [
    "source",
    "path",
    "display_hint_path",
    "unmappable_path",
    "file_name",
    "directory",
    "extension",
    "extension_class",
    "sha256",
    "byte_size",
    "mtime",
    "readable",
    "excluded_dir_match",
    "lightroom_internal",
    "error",
]

_HASH_CHUNK = 1024 * 1024
# ray.wait batch size and progress-report cadence (every ~10k files).
_RAY_WAIT_BATCH = 1000
_PROGRESS_EVERY = 10000
# Lightroom internal stores: preview/index data, never real images
# (owner clarification 2027-01-01). Pruned from the walk; one auditable
# row is recorded per store directory.
LRDATA_SUFFIXES = (".lrdata", ".lrcat-data")


def _hash_file(path: str) -> tuple[str, str | None, str | None]:
    """Hash one file's content.

    Args:
        path: Absolute file path.

    Returns:
        Tuple of (path, sha256 hex digest or None, error message or None).
    """
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(_HASH_CHUNK):
                digest.update(chunk)
    except OSError as exc:
        return path, None, str(exc)
    return path, digest.hexdigest(), None


@ray.remote
def _hash_remote(path: str) -> tuple[str, str | None, str | None]:
    """Ray task wrapper around :func:`_hash_file` (research R1).

    Args:
        path: Absolute file path.

    Returns:
        Tuple of (path, sha256 hex digest or None, error message or None).
    """
    return _hash_file(path)


def reconcile(frame: pd.DataFrame) -> dict[str, int]:
    """Derive mutually exclusive SC-001 reconciliation counts (T035).

    Args:
        frame: Result of :func:`scan_volume`.

    Returns:
        Counts where ``hashed + not-relevant + errors == scanned`` holds
        even when errors > 0: errored rows are counted once, never also
        as hashed or not-relevant.
    """
    errored = frame["readable"].eq(False)
    hashed = frame["sha256"].notna()
    return {
        "scanned": len(frame),
        "hashed": int(hashed.sum()),
        "not-relevant": int((~hashed & ~errored).sum()),
        "errors": int(errored.sum()),
    }


def scan_volume(root: pathlib.Path) -> pd.DataFrame:
    """Index every file under ``root`` (FR-001).

    Walks the WHOLE volume — excluded directories are recorded as flags,
    never filters. Relevant-extension files are SHA-256 hashed in parallel
    via ray; other files are enumerated but not hashed.

    Args:
        root: Reference set root (e.g. ``/Volumes/photos-new``).

    Returns:
        Dataframe with the data-model.md ``FileRecord`` columns,
        ``source="local"``.

    Raises:
        FileNotFoundError: If ``root`` does not exist (abort rather than
            treating an unmounted volume as empty — spec edge case).
    """
    if not root.exists():
        msg = f"reference root {root} does not exist (volume not mounted?)"
        raise FileNotFoundError(msg)

    records: list[dict[str, object]] = []
    hash_targets: list[str] = []

    def base_record(path_str: str, filename: str) -> dict[str, object]:
        full = pathlib.Path(path_str)
        extension = full.suffix.lstrip(".").lower()
        return {
            "source": "local",
            "path": path_str,
            "display_hint_path": path_str,
            "unmappable_path": False,
            "file_name": filename,
            "directory": full.parent.as_posix(),
            "extension": extension,
            "extension_class": constants.classify_extension(extension),
            "sha256": None,
            "byte_size": None,
            "mtime": None,
            "readable": None,
            "excluded_dir_match": constants.excluded_dir_match(path_str),
            "lightroom_internal": False,
            "error": None,
        }

    def record_internal_store(dir_path: str) -> None:
        # T051: one auditable row per pruned Lightroom store directory.
        record = base_record(dir_path, pathlib.Path(dir_path).name)
        record["lightroom_internal"] = True
        record["readable"] = True
        record["extension_class"] = "other"
        records.append(record)

    def record_dir_error(err: OSError) -> None:
        # spec Edge Case: an unreadable directory MUST be recorded/counted
        # rather than silently skipped (T030).
        path = getattr(err, "filename", None)
        if path is None:
            return
        record = base_record(str(path), pathlib.Path(str(path)).name)
        record["readable"] = False
        record["error"] = str(err)
        records.append(record)

    for dirpath, dirnames, filenames in os.walk(root, onerror=record_dir_error):
        # T051: Lightroom internal stores hold only previews — prune them
        # from the walk (no hashing) but record each store directory.
        internal = [
            name for name in dirnames if name.endswith(LRDATA_SUFFIXES)
        ]
        for name in internal:
            record_internal_store((pathlib.Path(dirpath) / name).as_posix())
        dirnames[:] = [name for name in dirnames if name not in internal]
        for filename in filenames:
            full = pathlib.Path(dirpath) / filename
            path_str = full.as_posix()
            record = base_record(path_str, filename)
            records.append(record)
            try:
                stat = full.stat()
            except OSError as exc:
                # spec Edge Case: unreadable file (dangling symlink,
                # vanished mid-scan) → `error` status, scan continues.
                record["readable"] = False
                record["error"] = str(exc)
                continue
            record["byte_size"] = stat.st_size
            record["mtime"] = stat.st_mtime
            if record["extension"] in constants.RELEVANT_EXTENSIONS:
                hash_targets.append(path_str)

    if hash_targets:
        ray.init(ignore_reinit_error=True, include_dashboard=False, log_to_driver=False)
        refs = [_hash_remote.remote(p) for p in hash_targets]
        results: list[tuple[str, str | None, str | None]] = []
        pending = list(refs)
        total = len(pending)
        while pending:
            ready, pending = ray.wait(
                pending, num_returns=min(_RAY_WAIT_BATCH, len(pending))
            )
            results.extend(ray.get(ready))
            # Progress on stderr: a multi-hour volume scan must be auditable.
            # print() rather than rich: this runs inside ray-adjacent driver
            # code where a bare stderr write is the least machinery.
            if len(results) % _PROGRESS_EVERY < _RAY_WAIT_BATCH or not pending:
                sys.stderr.write(
                    f"l2d: hashed {len(results)}/{total} files\n"
                )
    else:
        results = []

    by_path = {record["path"]: record for record in records}
    for path, sha, error in results:
        record = by_path[path]
        if sha is not None:
            record["sha256"] = sha
            record["readable"] = True
        else:
            record["readable"] = False
            record["error"] = error
    # Deterministic order so re-runs produce equivalent tables (SC-005).
    records.sort(key=lambda record: str(record["path"]))
    return pd.DataFrame.from_records(records, columns=COLUMNS)
