# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the qualification tables (tasks.md T015, US1)."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from lightroom_2_darktable import catalog, nas_index, qualify, scanner

if TYPE_CHECKING:
    import pathlib


def write_nas_csv(
    tmp_path: pathlib.Path, rows: list[tuple[str, str]]
) -> pathlib.Path:
    """Write a minimal relevant_files.csv and return its path.

    Args:
        tmp_path: Directory to write into.
        rows: (path, sha) tuples.

    Returns:
        Path of the written CSV.
    """
    lines = [",paths,extensions,file_name,directory,sha"]
    for i, (path, sha) in enumerate(rows, start=3):
        name = path.rsplit("/", 1)[1]
        directory = path.rsplit("/", 1)[0]
        ext = name.rsplit(".", 1)[1].lower()
        lines.append(f"{i},{path},{ext},{name},{directory},{sha}")
    csv_path = tmp_path / "nas.csv"
    csv_path.write_text("\n".join(lines) + "\n")
    return csv_path


def test_missing_on_disk(lrcat, tree) -> None:
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    missing = qualify.missing_on_disk(images, index)
    rows = missing.to_dict("records")
    assert len(rows) == 1
    row = rows[0]
    assert row["full_path"].endswith("img_missing.jpg")
    assert row["pick"] == 0.0
    assert row["in_collection"] is False


def test_unknown_to_lightroom(lrcat, tree) -> None:
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    unknown = qualify.unknown_to_lightroom(images, index)
    paths = {row["path"] for row in unknown.to_dict("records")}
    assert str(tree / "2020" / "extra.jpg") in paths
    assert str(tree / "2020" / "copy" / "img_a_copy.jpg") in paths
    assert str(tree / "2020" / "img_b.jpg") not in paths
    # only content files, never metadata companions
    assert str(tree / "2020" / "img_a.xmp") not in paths


def test_companions(lrcat, tree) -> None:
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    companions = qualify.companions(images, index)
    by_path = {row["path"]: row for row in companions.to_dict("records")}
    # catalog image without sidecar
    assert by_path[str(tree / "2020" / "img_b.jpg")]["issue"] == "missing_sidecar"
    # sidecar without companion image
    assert by_path[str(tree / "2020" / "orphan.xmp")]["issue"] == "orphan_sidecar"
    # img_a has its sidecar: neither direction reported
    assert str(tree / "2020" / "img_a.jpg") not in by_path
    assert str(tree / "2020" / "img_a.xmp") not in by_path
    # movies are not images: no sidecar expected
    assert str(tree / "movies" / "vid.mov") not in by_path


def test_companions_no_duplicate_rows(lrcat, tree) -> None:
    # T036: a catalogued on-disk image must yield exactly one companions
    # row, even though both the catalog and the local index see it.
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    companions = qualify.companions(images, index)
    rows = companions.to_dict("records")
    pairs = [(row["path"], row["issue"]) for row in rows]
    assert len(pairs) == len(set(pairs)), "duplicate companions rows"


def test_companions_classifies_raw_catalog_images(lrcat, tree) -> None:
    # T036: catalog rows carry their real extension class, not a hardcoded
    # "image".
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    companions = qualify.companions(images, index)
    by_path = {row["path"]: row for row in companions.to_dict("records")}
    assert by_path[str(tree / "2020" / "raw.cr2")]["issue"] == "missing_sidecar"
    assert by_path[str(tree / "2020" / "raw.cr2")]["extension_class"] == "raw"


def test_duplicates_combined_with_catalog_context(lrcat, tree, tree_hashes) -> None:
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    nas_csv = write_nas_csv(
        tree.parent,
        [
            (
                "/mnt/photos/2020/img_a.jpg",
                tree_hashes["2020/img_a.jpg"],
            )
        ],
    )
    nas = nas_index.load_nas_index(nas_csv)
    dupes = qualify.duplicates(index, nas, images)

    group = dupes[dupes["sha256"] == tree_hashes["2020/img_a.jpg"]]
    rows = {row["path"]: row for row in group.to_dict("records")}
    assert len(rows) == 3  # local original + local copy + nas member
    assert int(group["member_count"].iloc[0]) == 3

    local_original = rows[str(tree / "2020" / "img_a.jpg")]
    assert local_original["source"] == "local"
    assert local_original["in_consolidated_catalog"] is True
    assert local_original["collection_member"] is True
    assert local_original["pick"] == 1.0

    local_copy = rows[str(tree / "2020" / "copy" / "img_a_copy.jpg")]
    assert local_copy["in_consolidated_catalog"] is False
    assert local_copy["collection_member"] is False

    nas_member = rows["/mnt/photos/2020/img_a.jpg"]
    assert nas_member["source"] == "nas"
    # R7: nas member indexed iff its sha matches a local file the catalog
    # references; context comes from that matched record.
    assert nas_member["in_consolidated_catalog"] is True
    assert nas_member["collection_member"] is True
    assert nas_member["pick"] == 1.0


def test_unique_files_are_not_duplicates(lrcat, tree) -> None:
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    nas_csv = write_nas_csv(tree.parent, [])
    nas = nas_index.load_nas_index(nas_csv)
    dupes = qualify.duplicates(index, nas, images)
    shas = set(dupes["sha256"])
    img_b_sha = hashlib.sha256(b"content-b").hexdigest()
    assert img_b_sha not in shas
