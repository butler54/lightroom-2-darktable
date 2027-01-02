# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Content-hash index builder (specs/002 tasks.md T010, FR-001/FR-002).

Reads a FileRecord index (parquet), keeps every row already matched by
SHA-256 as-is (research R7: ``reused`` — no re-hash of ~270k matched
files), computes the metadata-stripped content hash for the unmatched
image/raw remainder, and writes ``content_hash.parquet`` with the
FileRecord columns plus ``content_hash`` and ``content_hash_status``
(data-model.md FileRecord.content_hash, FileRecord.content_hash_status).

Statuses:

- ``reused`` — the row's ``sha256`` is already matched in the compared
  population; ``content_hash`` stays null (the SHA match is identity).
- ``computed`` — the content hash was computed.
- ``not-needed`` — movie rows: identity is the existing SHA-256 byte
  hash (spec 002 Assumptions; FR-001 covers image formats only).
- ``error`` — unsupported/damaged container or unreadable file
  (research R5 ``hash-error``); these rows are flagged for bucket 7
  (FR-005).
- null — rows outside the image/raw/movie universe never receive an
  identity here.

The CLI wiring (``l2d content-hash``, contracts/cli.md) is a separate
integration task; this module is the engine it delegates to.
"""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING

import pandas as pd

from lightroom_2_darktable import content_hash, outputs

if TYPE_CHECKING:
    from collections.abc import Iterable

# Minimum FileRecord columns the content-hash path dereferences;
# wrong-shape parquet inputs are a ValueError (exit 2 at the CLI
# boundary, matching nas_index.py's T045 pattern).
REQUIRED_INDEX_COLUMNS = ("path", "sha256", "extension_class")

# Output columns added to the FileRecord shape (data-model.md).
CONTENT_HASH_COLUMN = "content_hash"
CONTENT_HASH_STATUS_COLUMN = "content_hash_status"
CONTENT_HASH_TABLE = "content_hash"

# Classes that participate in content identity.
_IMAGE_CLASSES = frozenset({"image", "raw"})
_MOVIE_CLASS = "movie"

STATUS_REUSE = "reused"
STATUS_COMPUTED = "computed"
STATUS_NOT_NEEDED = "not-needed"
STATUS_ERROR = "error"


def load_index(index_path: pathlib.Path | str) -> pd.DataFrame:
    """Read and validate a FileRecord parquet index.

    Args:
        index_path: Path to the ``file_index.parquet`` (or equivalent)
            written by :func:`scanner.scan_volume` or a remote index
            loader.

    Returns:
        The index dataframe.

    Raises:
        FileNotFoundError: The index file does not exist.
        ValueError: The parquet is missing required FileRecord columns.
    """
    path = pathlib.Path(index_path)
    if not path.exists():
        msg = f"index {path} does not exist"
        raise FileNotFoundError(msg)
    frame = pd.read_parquet(path)
    missing = [
        column for column in REQUIRED_INDEX_COLUMNS if column not in frame.columns
    ]
    if missing:
        msg = f"index {path} is missing required columns: {missing} (expected at least {list(REQUIRED_INDEX_COLUMNS)})"
        raise ValueError(msg)
    return frame


def build_content_hash_index(
    frame: pd.DataFrame, matched_shas: Iterable[str] = ()
) -> pd.DataFrame:
    """Add ``content_hash`` + ``content_hash_status`` to a FileRecord index.

    Rows whose ``sha256`` appears in ``matched_shas`` keep their SHA
    match as identity (FR-002, research R7). Unmatched image/raw rows
    are hashed with :func:`content_hash.content_hash_file`; movies stay
    on the SHA-256 byte hash (``not-needed``); unsupported/damaged or
    unreadable inputs record ``error`` (research R5) — the flag bucket
    7 selects on (FR-005). Non-content rows record null status.

    Args:
        frame: FileRecord rows; ``path`` values are opened and read
            (read-only, constitution Principle I).
        matched_shas: SHA-256 digests already matched in the compared
            population; those rows are reused, never re-hashed.

    Returns:
        A copy of ``frame`` with the two content-hash columns appended,
        in input row order.
    """
    matched = set(matched_shas)
    hashes: list[str | None] = []
    statuses: list[str | None] = []
    records: list[dict[str, object]] = frame.to_dict("records")
    for record in records:
        extension_class = record.get("extension_class")
        class_name = str(extension_class) if extension_class is not None else ""
        sha256 = record.get("sha256")
        sha_hex = sha256 if isinstance(sha256, str) else None
        if class_name not in _IMAGE_CLASSES and class_name != _MOVIE_CLASS:
            hashes.append(None)  # outside the image/movie universe
            statuses.append(None)
        elif sha_hex is not None and sha_hex in matched:
            hashes.append(None)  # identity reused from the SHA-256 match
            statuses.append(STATUS_REUSE)
        elif class_name == _MOVIE_CLASS:
            hashes.append(None)  # movie identity is the SHA-256 byte hash
            statuses.append(STATUS_NOT_NEEDED)
        else:
            path = record.get("path")
            path_str = str(path) if path is not None else ""
            try:
                hashes.append(content_hash.content_hash_file(path_str))
                statuses.append(STATUS_COMPUTED)
            except content_hash.ContentHashError:
                hashes.append(None)  # hash-error: flagged for bucket 7 (FR-005)
                statuses.append(STATUS_ERROR)
    result = frame.copy()
    result[CONTENT_HASH_COLUMN] = hashes
    result[CONTENT_HASH_STATUS_COLUMN] = statuses
    return result


def write_content_hash_index(frame: pd.DataFrame, run: pathlib.Path) -> pathlib.Path:
    """Write ``content_hash.parquet`` into a run directory.

    Args:
        frame: The dataframe returned by
            :func:`build_content_hash_index`.
        run: Run directory (e.g. from :func:`outputs.new_run_dir`).

    Returns:
        Path of the written ``content_hash.parquet``.
    """
    return outputs.write_table(frame, CONTENT_HASH_TABLE, run)


def error_paths(frame: pd.DataFrame) -> list[str]:
    """List the paths of ``hash-error`` rows (bucket 7 input, FR-005).

    Args:
        frame: A dataframe with ``content_hash_status``.

    Returns:
        Paths of rows whose status is ``error``, in row order.

    Raises:
        ValueError: The frame has no ``content_hash_status`` column.
    """
    if CONTENT_HASH_STATUS_COLUMN not in frame.columns:
        msg = f"frame has no {CONTENT_HASH_STATUS_COLUMN} column"
        raise ValueError(msg)
    flagged = frame.loc[frame[CONTENT_HASH_STATUS_COLUMN].eq(STATUS_ERROR), "path"]
    return [str(path) for path in flagged.tolist()]
