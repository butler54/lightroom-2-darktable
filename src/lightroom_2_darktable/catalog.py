# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Read-only access to the consolidated Lightroom catalog (FR-003).

The catalog is opened with SQLite's immutable read-only URI so a running
Lightroom instance can neither be disturbed nor disturb us (research R3,
spec locked-catalog edge case).
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    import pathlib

IMAGE_QUERY = """
SELECT
    i.id_local          AS id_local,
    i.pick              AS pick,
    f.idx_filename      AS idx_filename,
    rf.absolutePath     AS absolute_path,
    fo.pathFromRoot     AS path_from_root,
    rf.absolutePath || fo.pathFromRoot || f.idx_filename AS full_path
FROM Adobe_images i
JOIN AgLibraryFile f        ON i.rootFile = f.id_local
JOIN AgLibraryFolder fo     ON f.folder = fo.id_local
JOIN AgLibraryRootFolder rf ON fo.rootFolder = rf.id_local
"""

COLLECTION_QUERY = "SELECT image, collection FROM AgLibraryCollectionImage"


def load_images(catalog_path: pathlib.Path) -> pd.DataFrame:
    """Load per-image rows from the consolidated catalog, read-only.

    Args:
        catalog_path: Path to the ``.lrcat`` SQLite database.

    Returns:
        Dataframe with the data-model.md ``LightroomImage`` columns:
        ``id_local``, ``pick``, ``idx_filename``, ``absolute_path``,
        ``path_from_root``, ``full_path``, ``in_collection``,
        ``collection_ids``.

    Raises:
        FileNotFoundError: If the catalog file does not exist.
    """
    if not catalog_path.exists():
        msg = f"catalog {catalog_path} does not exist"
        raise FileNotFoundError(msg)
    uri = f"file:{catalog_path.as_posix()}?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as conn:
        images = pd.read_sql_query(IMAGE_QUERY, conn)
        membership = pd.read_sql_query(COLLECTION_QUERY, conn)

    grouped = membership.groupby("image")["collection"].apply(list)
    images["collection_ids"] = images["id_local"].map(grouped).fillna("").apply(lambda ids: list(ids) if ids else [])
    images["in_collection"] = images["collection_ids"].apply(len) > 0
    return images
