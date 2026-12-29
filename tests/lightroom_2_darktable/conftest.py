# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Shared test fixtures: fixture tree copies and a synthetic Lightroom catalog."""

from __future__ import annotations

import hashlib
import pathlib
import shutil
import sqlite3

import pandas as pd
import pytest

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
TREE = FIXTURES / "tree"
DDL = FIXTURES / "lrcat_ddl.sql"


def sha256_of(data: bytes) -> str:
    """Return the hex sha256 of bytes.

    Args:
        data: Content to hash.

    Returns:
        Hex digest, matching scanner.py's hashing of file contents.
    """
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """Copy the committed fixture tree into tmp_path and return the copy.

    Returns:
        The copied tree root under tmp_path.
    """
    dest = tmp_path / "tree"
    shutil.copytree(TREE, dest)
    return dest


@pytest.fixture
def schema_valid_index(tmp_path: pathlib.Path) -> pathlib.Path:
    """Write an empty local index with all required FileRecord columns.

    Returns:
        Path to the schema-valid parquet index.
    """
    path = tmp_path / "schema-valid-index.parquet"
    pd.DataFrame({
        "path": [],
        "sha256": [],
        "extension": [],
        "extension_class": [],
        "source": [],
        "display_hint_path": [],
    }).to_parquet(path)
    return path


@pytest.fixture
def tree_hashes() -> dict[str, str]:
    """Hashes of the fixture tree's file contents keyed by relative path.

    Returns:
        Mapping of fixture-relative posix path to sha256 hex digest.
    """
    hashes: dict[str, str] = {}
    for path in sorted(TREE.rglob("*")):
        if path.is_file():
            hashes[str(path.relative_to(TREE))] = sha256_of(path.read_bytes())
    return hashes


@pytest.fixture
def lrcat(tree: pathlib.Path, tmp_path: pathlib.Path) -> pathlib.Path:
    """Build a synthetic catalog whose roots point into the fixture tree.

    Seed cases: in-collection + picked image with sidecar (img_a), a
    not-in-collection + rejected image (img_b), an image missing on disk
    (img_missing), and content unknown to the catalog (extra.jpg).

    Returns:
        Path to the built ``fixture.lrcat``.
    """
    catalog_path = tmp_path / "fixture.lrcat"
    conn = sqlite3.connect(catalog_path)
    conn.executescript(DDL.read_text())

    root = tree.resolve().as_posix()
    conn.executemany(
        "INSERT INTO AgLibraryRootFolder (id_local, absolutePath) VALUES (?, ?)",
        [
            (1, root + "/"),
        ],
    )
    conn.executemany(
        "INSERT INTO AgLibraryFolder (id_local, rootFolder, pathFromRoot) VALUES (?, ?, ?)",
        [(1, 1, "2020/")],
    )
    conn.executemany(
        "INSERT INTO AgLibraryFile (id_local, folder, idx_filename) VALUES (?, ?, ?)",
        [
            (1, 1, "img_a.jpg"),
            (2, 1, "img_b.jpg"),
            (3, 1, "img_missing.jpg"),
            (4, 1, "raw.cr2"),
        ],
    )
    conn.executemany(
        "INSERT INTO Adobe_images (id_local, rootFile, pick) VALUES (?, ?, ?)",
        [
            (10, 1, 1.0),
            (11, 2, -1.0),
            (12, 3, 0.0),
            (13, 4, 0.0),
        ],
    )
    conn.executemany(
        "INSERT INTO AgLibraryCollection (id_local, name) VALUES (?, ?)",
        [(100, "Trip")],
    )
    conn.executemany(
        "INSERT INTO AgLibraryCollectionImage (id_local, collection, image) VALUES (?, ?, ?)",
        [(1000, 100, 10)],
    )
    conn.commit()
    conn.close()
    return catalog_path
