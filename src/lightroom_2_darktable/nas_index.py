# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Loader for the nas index produced on donnager (FR-015: reused as-is).

The nas is never contacted: this module only reads the committed
``relevant_files.csv`` (or a parquet variant) and normalizes it into the
FileRecord shape with ``source="nas"``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from lightroom_2_darktable import constants

if TYPE_CHECKING:
    import pathlib

CSV_COLUMNS = ["paths", "extensions", "file_name", "directory", "sha"]


def load_nas_index(index_path: pathlib.Path) -> pd.DataFrame:
    """Load a nas-side index into the FileRecord shape.

    Args:
        index_path: Path to ``relevant_files.csv`` (columns ``paths``,
            ``extensions``, ``file_name``, ``directory``, ``sha``) or an
            equivalent parquet file.

    Returns:
        Dataframe with FileRecord columns, ``source="nas"``, display hints
        applied (``display_hint_path`` null + ``unmappable_path`` true when
        no mapping matches — data-model.md FileRecord).

    Raises:
        FileNotFoundError: If the index file does not exist.
        ValueError: If a parquet index is missing required columns (T045).
    """
    if not index_path.exists():
        msg = f"nas index {index_path} does not exist"
        raise FileNotFoundError(msg)
    if index_path.suffix == ".parquet":
        raw = pd.read_parquet(index_path)
        # T045: the parquet branch has no usecols protection — enforce the
        # relevant_files schema explicitly so a wrong-shape file raises a
        # clear ValueError (exit 2 at the CLI boundary) instead of KeyError.
        missing = [column for column in CSV_COLUMNS if column not in raw.columns]
        if missing:
            msg = (
                f"nas index {index_path} is missing required columns: {missing} "
                f"(expected {CSV_COLUMNS})"
            )
            raise ValueError(msg)
    else:
        raw = pd.read_csv(index_path, usecols=CSV_COLUMNS)

    return pd.DataFrame({
        "source": "nas",
        "path": raw["paths"],
        "display_hint_path": raw["paths"].map(constants.display_hint),
        "unmappable_path": raw["paths"].map(constants.display_hint).isna(),
        "file_name": raw["file_name"],
        "directory": raw["directory"],
        "extension": raw["extensions"].str.lower(),
        "extension_class": raw["extensions"].str.lower().map(constants.classify_extension),
        "sha256": raw["sha"],
        "byte_size": None,
        "mtime": None,
        "readable": None,
        "excluded_dir_match": raw["paths"].map(constants.excluded_dir_match),
        "error": None,
    })
