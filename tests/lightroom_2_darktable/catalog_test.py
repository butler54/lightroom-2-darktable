# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for read-only Lightroom catalog access (tasks.md T007)."""

from __future__ import annotations

import hashlib

import pytest

from lightroom_2_darktable import catalog


def test_load_images_joins_full_path(lrcat, tree) -> None:
    images = catalog.load_images(lrcat)
    rows = {row["full_path"]: row for row in images.to_dict("records")}
    img_a = rows[str(tree / "2020" / "img_a.jpg")]
    assert img_a["pick"] == 1.0
    assert img_a["in_collection"] is True
    assert img_a["collection_ids"] == [100]
    img_b = rows[str(tree / "2020" / "img_b.jpg")]
    assert img_b["pick"] == -1.0
    assert img_b["in_collection"] is False
    assert img_b["collection_ids"] == []
    assert str(tree / "2020" / "img_missing.jpg") in rows


def test_catalog_is_read_only(lrcat) -> None:
    before = hashlib.sha256(lrcat.read_bytes()).hexdigest()
    mtime = lrcat.stat().st_mtime
    catalog.load_images(lrcat)
    assert hashlib.sha256(lrcat.read_bytes()).hexdigest() == before
    assert lrcat.stat().st_mtime == mtime


def test_missing_catalog_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        catalog.load_images(tmp_path / "nope.lrcat")
