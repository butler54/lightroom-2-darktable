# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the volume scanner (tasks.md T006)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from lightroom_2_darktable import scanner

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def scan(rows: Sequence[Mapping[Any, Any]]) -> dict[Any, Mapping[Any, Any]]:
    """Index scan rows by path for assertions.

    Args:
        rows: Records from ``DataFrame.to_dict("records")``.

    Returns:
        Mapping of path to record.
    """
    return {row["path"]: row for row in rows}


def test_scan_classifies_and_hashes(tree, tree_hashes) -> None:
    frame = scanner.scan_volume(tree)
    rows = scan(frame.to_dict("records"))
    img_a = rows[str(tree / "2020" / "img_a.jpg")]
    assert img_a["extension_class"] == "image"
    assert img_a["sha256"] == tree_hashes["2020/img_a.jpg"]
    assert img_a["readable"] is True
    assert img_a["source"] == "local"
    assert rows[str(tree / "2020" / "raw.cr2")]["extension_class"] == "raw"
    assert rows[str(tree / "movies" / "vid.mov")]["extension_class"] == "movie"
    assert rows[str(tree / "archives" / "z.zip")]["extension_class"] == "archive"
    assert rows[str(tree / "2020" / "img_a.xmp")]["extension_class"] == "metadata"


def test_scan_hashes_relevant_only(tree) -> None:
    frame = scanner.scan_volume(tree)
    rows = scan(frame.to_dict("records"))
    assert rows[str(tree / "2020" / "img_a.jpg")]["sha256"] is not None
    # metadata companions are relevant-set members and hashed too (FR-002)
    assert rows[str(tree / "2020" / "img_a.xmp")]["sha256"] is not None


def test_scan_missing_root_aborts(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        scanner.scan_volume(tmp_path / "not-mounted")


def test_scan_unreadable_file_records_error(tree, tree_hashes) -> None:
    locked = tree / "2020" / "img_a.jpg"
    os.chmod(locked, 0o000)
    try:
        frame = scanner.scan_volume(tree)
    finally:
        os.chmod(locked, 0o644)
    rows = scan(frame.to_dict("records"))
    bad = rows[str(locked)]
    assert bad["readable"] is False
    assert bad["sha256"] is None
    # other files still scanned (edge case: error status + continue)
    assert rows[str(tree / "2020" / "img_b.jpg")]["sha256"] == tree_hashes["2020/img_b.jpg"]


def test_scan_reconciles_counts(tree) -> None:
    frame = scanner.scan_volume(tree)
    files = {p for p in tree.rglob("*") if p.is_file()}
    assert len(frame) == len(files)


def test_scan_dangling_symlink_records_error(tree) -> None:
    # spec Edge Case: unreadable/vanished file MUST be recorded with an
    # `error` status and the scan MUST continue (T030)
    link = tree / "2020" / "dangling.jpg"
    link.symlink_to(tree / "2020" / "does-not-exist.jpg")
    try:
        frame = scanner.scan_volume(tree)
    finally:
        link.unlink()
    rows = scan(frame.to_dict("records"))
    bad = rows[str(link)]
    assert bad["readable"] is False
    assert bad["error"] is not None
    # other files still scanned
    assert rows[str(tree / "2020" / "img_b.jpg")]["readable"] is True


def test_scan_unreadable_directory_counts_error(tree) -> None:
    # spec Edge Case: an unreadable subdirectory MUST surface in the scan
    # summary error count rather than being silently skipped (T030)
    locked_dir = tree / "locked"
    locked_dir.mkdir()
    (locked_dir / "hidden.jpg").write_text("secret")
    os.chmod(locked_dir, 0o000)
    try:
        frame = scanner.scan_volume(tree)
        errors = int((frame["readable"] == False).sum())  # noqa: E712
        dir_errors = int(
            ((frame["path"] == locked_dir.as_posix())
             & (frame["readable"] == False))  # noqa: E712
            .sum()
        )
    finally:
        os.chmod(locked_dir, 0o755)
    assert dir_errors == 1
    assert errors >= 1
    # the readable file outside the locked dir is still fine
    rows = scan(frame.to_dict("records"))
    assert rows[str(tree / "2020" / "img_b.jpg")]["readable"] is True


def test_reconcile_categories_are_exclusive(tree) -> None:
    # SC-001 (T035): hashed + not-relevant + errors == scanned with
    # mutually exclusive categories, including errored non-relevant files
    # and unreadable-directory records.
    links = [
        tree / "2020" / "dangling.jpg",  # relevant extension, unreadable
        tree / "2020" / "dangling.txt",  # non-relevant extension, unreadable
    ]
    for i, link in enumerate(links):
        link.symlink_to(tree / "2020" / f"does-not-exist-{i}")
    try:
        frame = scanner.scan_volume(tree)
    finally:
        for link in links:
            link.unlink()
    counts = scanner.reconcile(frame)
    assert counts["scanned"] == len(frame)
    assert (
        counts["hashed"] + counts["not-relevant"] + counts["errors"]
        == counts["scanned"]
    )
    assert counts["errors"] == 2
    assert counts["hashed"] == int(frame["sha256"].notna().sum())


def test_scan_skips_lightroom_internal_stores(tree, tree_hashes) -> None:
    """T051: .lrdata folders are Lightroom preview stores, not content —
    files inside are never indexed; the store itself is recorded."""
    store = tree / "catalog Smart Previews.lrdata" / "0" / "0000"
    store.mkdir(parents=True)
    preview = store / "PREVIEW.dng"
    preview.write_text("fake preview dng")
    try:
        frame = scanner.scan_volume(tree)
    finally:
        preview.unlink()
        store.rmdir()
        (tree / "catalog Smart Previews.lrdata" / "0").rmdir()
        (tree / "catalog Smart Previews.lrdata").rmdir()

    paths = set(frame["path"])
    assert str(preview) not in paths  # contents never indexed
    store_root = tree / "catalog Smart Previews.lrdata"
    assert str(store_root) in paths  # the store is auditable
    row = scan(frame.to_dict("records"))[str(store_root)]
    assert row["lightroom_internal"] is True
    # every other row is flagged False
    normal = scan(frame.to_dict("records"))[str(tree / "2020" / "img_a.jpg")]
    assert normal["lightroom_internal"] is False
    # real images are unaffected
    assert normal["sha256"] == tree_hashes["2020/img_a.jpg"]
