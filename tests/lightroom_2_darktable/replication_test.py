# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the replication scorecard (tasks.md T020, US2)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from lightroom_2_darktable import catalog, nas_index, replication, scanner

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


def build_frames(
    lrcat: pathlib.Path, tree: pathlib.Path
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load catalog images and the scanned local index.

    Args:
        lrcat: Fixture catalog path.
        tree: Fixture tree root.

    Returns:
        Tuple of (images, local index).
    """
    images = catalog.load_images(lrcat)
    index = scanner.scan_volume(tree)
    return images, index


def test_replication_statuses(lrcat, tree, tree_hashes) -> None:
    images, index = build_frames(lrcat, tree)
    sha_a = tree_hashes["2020/img_a.jpg"]
    tree_hashes["2020/img_b.jpg"]
    csv = write_nas_csv(
        tree.parent,
        [
            ("/mnt/photos/2020/img_a.jpg", sha_a),
            ("/mnt/photos/2020/never_copied.jpg", "ff" * 32),
            ("/mnt/photos/2020/readme.txt", "00" * 32),
        ],
    )
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    by_path = {row["nas_path"]: row for row in result.to_dict("records")}

    replicated = by_path["/mnt/photos/2020/img_a.jpg"]
    assert replicated["status"] == "replicated"
    assert str(tree / "2020" / "img_a.jpg") in replicated["matched_local_paths"]
    # hint match is only True when a local copy sits at the hinted path;
    # the fixture tree lives in tmp, so the hint cannot match here — the
    # flag must be consistent with the recorded matches instead.
    assert replicated["hint_path_matched"] == (
        replicated["display_hint_path"] in replicated["matched_local_paths"]
    )

    missing = by_path["/mnt/photos/2020/never_copied.jpg"]
    assert missing["status"] == "missing-locally"
    assert missing["matched_local_paths"] == []
    # null-propagating context when no local copy exists (research R6)
    assert pd.isna(missing["collection_member"])
    assert pd.isna(missing["pick"])

    not_relevant = by_path["/mnt/photos/2020/readme.txt"]
    assert not_relevant["status"] == "not-relevant"


def test_replication_relocated_match(lrcat, tree, tree_hashes) -> None:
    images, index = build_frames(lrcat, tree)
    sha_a = tree_hashes["2020/img_a.jpg"]
    csv = write_nas_csv(tree.parent, [("/mnt/photos/other/a.jpg", sha_a)])
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    row = result.to_dict("records")[0]
    assert row["status"] == "replicated"
    # hash found locally but NOT at the hinted path (FR-009)
    assert row["hint_path_matched"] is False
    assert str(tree / "2020" / "img_a.jpg") in row["matched_local_paths"]


def test_replication_discard_columns(lrcat, tree, tree_hashes) -> None:
    images, index = build_frames(lrcat, tree)
    sha_b = tree_hashes["2020/img_b.jpg"]  # pick=-1, not in any collection
    sha_a = tree_hashes["2020/img_a.jpg"]  # pick=1, in collection
    csv = write_nas_csv(
        tree.parent,
        [
            ("/mnt/photos/2020/img_b.jpg", sha_b),
            ("/mnt/photos/2020/img_a.jpg", sha_a),
            ("/mnt/photos/bron-old/x.jpg", "ee" * 32),
        ],
    )
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    by_path = {row["nas_path"]: row for row in result.to_dict("records")}

    # missing-locally BUT matches the notebook discard rules (FR-009/FR-012)
    discarded = by_path["/mnt/photos/bron-old/x.jpg"]
    assert discarded["status"] == "missing-locally"
    assert discarded["excluded_dir_match"] is True
    assert discarded["expected_discarded"] is True

    kept_missing = by_path["/mnt/photos/2020/img_b.jpg"]
    assert kept_missing["collection_member"] is False
    assert kept_missing["pick"] == -1.0
    assert kept_missing["expected_discarded"] is True

    replicated_kept = by_path["/mnt/photos/2020/img_a.jpg"]
    assert replicated_kept["collection_member"] is True
    assert replicated_kept["expected_discarded"] is False


def test_replication_summary_arithmetic(lrcat, tree, tree_hashes) -> None:
    images, index = build_frames(lrcat, tree)
    sha_a = tree_hashes["2020/img_a.jpg"]
    csv = write_nas_csv(
        tree.parent,
        [
            ("/mnt/photos/2020/img_a.jpg", sha_a),
            ("/mnt/photos/2020/never.jpg", "ff" * 32),
            ("/mnt/photos/2020/notes.txt", "00" * 32),
        ],
    )
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    counts = result["status"].value_counts().to_dict()
    # SC-004: replicated + missing-locally == relevant nas entries
    assert counts["replicated"] + counts["missing-locally"] == 2
    assert counts["not-relevant"] == 1

    summary = replication.summarize(result)
    assert summary["replicated"] == 1
    assert summary["missing-locally"] == 1
    assert summary["not-relevant"] == 1
    assert summary["expected-discarded-missing"] == 0


def test_replication_every_entry_gets_one_status(lrcat, tree, tree_hashes) -> None:
    images, index = build_frames(lrcat, tree)
    csv = write_nas_csv(
        tree.parent,
        [("/mnt/photos/2020/a.jpg", tree_hashes["2020/img_a.jpg"])],
    )
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    assert len(result) == len(nas)  # SC-003


def test_replication_unmappable_paths_carried_and_counted(lrcat, tree) -> None:
    # spec Edge Case: unknown-root nas paths are shown as-is, flagged, and
    # counted in the summary rather than silently dropped (T031)
    images, index = build_frames(lrcat, tree)
    csv = write_nas_csv(
        tree.parent,
        [
            ("/srv/unknown-root/x.jpg", "aa" * 32),
            ("/mnt/photos/2020/ok.jpg", "bb" * 32),
        ],
    )
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    by_path = {row["nas_path"]: row for row in result.to_dict("records")}
    assert by_path["/srv/unknown-root/x.jpg"]["unmappable_path"] is True
    assert by_path["/mnt/photos/2020/ok.jpg"]["unmappable_path"] is False
    summary = replication.summarize(result)
    assert summary["unmappable-paths"] == 1


def test_replication_flags_unreadable_at_source(lrcat, tree) -> None:
    """T047: sha-NaN nas rows (unreadable at the source) are flagged and
    counted separately, never silently folded into missing-locally."""
    images, index = build_frames(lrcat, tree)
    csv = write_nas_csv(tree.parent, [("/mnt/photos/2020/broken.jpg", "")])
    nas = nas_index.load_nas_index(csv)
    result = replication.replication(nas, index, images)
    row = result.to_dict("records")[0]
    assert row["status"] == "missing-locally"
    assert row["unhashed_source"] is True
    summary = replication.summarize(result)
    assert summary["unhashed-source"] == 1
    # SC-004 arithmetic stays intact
    assert summary["replicated"] + summary["missing-locally"] == len(nas)
