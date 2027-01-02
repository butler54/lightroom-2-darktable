# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutters.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the missing-primaries candidate module (tasks.md T023/T024).

Covers candidate grouping by filename, normalized stem, directory, and
EXIF capture date (FR-009), the image/raw/movie candidate scope
(FR-015: XMP and non-image rows are never candidates), the 50-entry
stored-candidate cap with its explicit ``candidate_count`` (issue #95),
representative selection, the ``CandidateGroup`` state machine
``proposed -> confirmed | rejected | unresolved`` (data-model.md), and
staging semantics (FR-010): a copy to the exact catalog path only after
explicit confirmation, never a move, with rejected/unresolved groups
leaving no files (bucket 8 is terminal). All data is fixture/synthetic:
no real volumes or network access (issue #65).
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from lightroom_2_darktable import catalog, primaries


def missing_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a catalog-missing entries frame for ``group_candidates``.

    Args:
        rows: One dict per missing catalog entry with keys
            ``catalog_full_path``, ``catalog_id_local``, ``file_name``,
            ``directory`` and optionally ``capture_time``.

    Returns:
        The missing-entries dataframe.
    """
    frame = pd.DataFrame({
        "catalog_full_path": [row["catalog_full_path"] for row in rows],
        "catalog_id_local": [row["catalog_id_local"] for row in rows],
        "file_name": [row["file_name"] for row in rows],
        "directory": [row["directory"] for row in rows],
    })
    frame["capture_time"] = [row.get("capture_time") for row in rows]
    return frame


def remote_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a remote index frame (FileRecord subset) for ``group_candidates``.

    Args:
        rows: One dict per remote file with keys ``path``, ``file_name``,
            ``directory`` and optionally ``source`` (default ``nas``),
            ``capture_time`` and ``extension_class``.

    Returns:
        The remote-candidates dataframe.
    """
    frame = pd.DataFrame({
        "source": [row.get("source", "nas") for row in rows],
        "path": [row["path"] for row in rows],
        "file_name": [row["file_name"] for row in rows],
        "directory": [row["directory"] for row in rows],
    })
    frame["capture_time"] = [row.get("capture_time") for row in rows]
    frame["extension_class"] = [row.get("extension_class") for row in rows]
    return frame


def candidate_of(
    missing: dict[str, Any],
    remotes: list[dict[str, Any]],
) -> primaries.CandidateGroup:
    """Group a single missing entry against remote rows and return its group.

    Args:
        missing: One missing-entry row for ``missing_frame``.
        remotes: Remote rows for ``remote_frame``.

    Returns:
        The single resulting ``CandidateGroup``.
    """
    groups = primaries.group_candidates(
        missing_frame([missing]), [remote_frame(remotes)]
    )
    assert len(groups) == 1
    return groups[0]


def staging_group(
    tmp_path: Any,
    *,
    extra_candidate: bool = False,
) -> tuple[primaries.CandidateGroup, Any, Any]:
    """Build one proposed group whose candidate source exists on disk.

    Args:
        tmp_path: pytest tmp directory holding the synthetic catalog root
            and the remote candidate file.
        extra_candidate: Also propose a second, lower-scoring candidate.

    Returns:
        The group, the candidate source path, and the catalog path.
    """
    source = tmp_path / "remote" / "img_missing.jpg"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"remote candidate bytes")
    catalog_path = tmp_path / "catalog-root" / "2020" / "img_missing.jpg"
    remotes: list[dict[str, Any]] = [
        {
            "source": "nas",
            "path": str(source),
            "file_name": "img_missing.jpg",
            "directory": "/mnt/photos/2020",
            "capture_time": "2018-06-10 14:32:05",
        }
    ]
    if extra_candidate:
        other = tmp_path / "remote" / "2018-06-10" / "renamed.jpg"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b"other candidate bytes")
        remotes.append({
            "source": "donnager",
            "path": str(other),
            "file_name": "renamed.jpg",
            "directory": str(tmp_path / "remote" / "2018-06-10"),
            "capture_time": "2018-06-10 14:32:05",
        })
    group = candidate_of(
        {
            "catalog_full_path": str(catalog_path),
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": str(tmp_path / "catalog-root" / "2020"),
            "capture_time": "2018-06-10 09:15:00",
        },
        remotes,
    )
    return group, source, catalog_path


def test_find_missing_entries_from_fixture_catalog(lrcat: Any, tree: Any) -> None:
    """T024: catalog rows whose file is absent on disk become missing entries."""
    images = catalog.load_images(lrcat)
    missing = primaries.find_missing_entries(images)
    assert list(missing["catalog_full_path"]) == [
        str(tree / "2020" / "img_missing.jpg")
    ]
    row = missing.to_dict("records")[0]
    assert row["catalog_id_local"] == 12
    assert row["file_name"] == "img_missing.jpg"
    assert row["directory"] == f"{tree.resolve().as_posix()}/2020/"


def test_group_candidates_by_filename() -> None:
    """FR-009: a same-named remote file is a name-match candidate."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2020/img_missing.jpg",
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": "/catalog/2020/",
        },
        [
            {
                "source": "nas",
                "path": "/mnt/photos/2018/2018-06-10/img_missing.jpg",
                "file_name": "img_missing.jpg",
                "directory": "/mnt/photos/2018/2018-06-10",
            }
        ],
    )
    assert group.state is primaries.GroupState.PROPOSED
    assert group.staged_path is None
    assert len(group.candidates) == 1
    candidate = group.candidates[0]
    assert candidate.path == "/mnt/photos/2018/2018-06-10/img_missing.jpg"
    assert candidate.source == "nas"
    assert candidate.heuristics == ("name",)
    assert candidate.score == primaries.HEURISTIC_WEIGHTS["name"]
    assert group.representative_path == candidate.path
    assert group.candidate_count == 1


def test_group_candidates_ignores_out_of_scope_rows() -> None:
    """FR-015: XMP and non-image remote rows are never candidates."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2018/IMG_4878.CR2",
            "catalog_id_local": 12,
            "file_name": "IMG_4878.CR2",
            "directory": "/catalog/2018/",
        },
        [
            # extension_class present: metadata and archive rows scoped out.
            {
                "path": "/mnt/photos/2018-06-10/IMG_4878.xmp",
                "file_name": "IMG_4878.xmp",
                "directory": "/mnt/photos/2018-06-10",
                "extension_class": "metadata",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4878.zip",
                "file_name": "IMG_4878.zip",
                "directory": "/mnt/photos/2018-06-10",
                "extension_class": "archive",
            },
            # no extension_class: the suffix taxonomy classifies the row.
            {
                "path": "/mnt/photos/2018-06-10/IMG_4878.txt",
                "file_name": "IMG_4878.txt",
                "directory": "/mnt/photos/2018-06-10",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4878.tif",
                "file_name": "IMG_4878.tif",
                "directory": "/mnt/photos/2018-06-10",
            },
        ],
    )
    assert [candidate.path for candidate in group.candidates] == [
        "/mnt/photos/2018-06-10/IMG_4878.tif"
    ]
    assert group.candidates[0].heuristics == ("stem",)
    assert group.representative_path == "/mnt/photos/2018-06-10/IMG_4878.tif"


def test_group_candidates_stem_match_across_directories() -> None:
    """Issue #95: a missing raw surfaces a same-stem remote in another directory."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2018/IMG_4878.CR2",
            "catalog_id_local": 12,
            "file_name": "IMG_4878.CR2",
            "directory": "/catalog/2018/",
        },
        [
            {
                "path": "/mnt/photos/2018/2018-06-10/IMG_4878.tif",
                "file_name": "IMG_4878.tif",
                "directory": "/mnt/photos/2018/2018-06-10",
            },
            {
                "path": "/mnt/nas/elsewhere/IMG_4878.jpg",
                "file_name": "IMG_4878.jpg",
                "directory": "/mnt/nas/elsewhere",
            },
        ],
    )
    assert sorted(candidate.path for candidate in group.candidates) == [
        "/mnt/nas/elsewhere/IMG_4878.jpg",
        "/mnt/photos/2018/2018-06-10/IMG_4878.tif",
    ]
    for candidate in group.candidates:
        assert candidate.heuristics == ("stem",)
        assert candidate.score == primaries.HEURISTIC_WEIGHTS["stem"]
    assert group.representative_path == "/mnt/nas/elsewhere/IMG_4878.jpg"


def test_group_candidates_ranks_exact_name_above_stem() -> None:
    """Issue #95: exact-name candidates outrank same-stem edit-chain variants."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2018/IMG_4871-Edit.tif",
            "catalog_id_local": 12,
            "file_name": "IMG_4871-Edit.tif",
            "directory": "/catalog/2018/",
        },
        [
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871-Edit.tif",
                "file_name": "IMG_4871-Edit.tif",
                "directory": "/mnt/photos/2018-06-10",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871.CR2",
                "file_name": "IMG_4871.CR2",
                "directory": "/mnt/photos/2018-06-10",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871-Edit-2.tif",
                "file_name": "IMG_4871-Edit-2.tif",
                "directory": "/mnt/photos/2018-06-10",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871-Edit-Edit-Edit.tif",
                "file_name": "IMG_4871-Edit-Edit-Edit.tif",
                "directory": "/mnt/photos/2018-06-10",
            },
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871-EDIT-2.tif",
                "file_name": "IMG_4871-EDIT-2.tif",
                "directory": "/mnt/photos/2018-06-10",
            },
            # FR-015: the XMP sidecar of the same edit chain is never a candidate.
            {
                "path": "/mnt/photos/2018-06-10/IMG_4871-Edit.xmp",
                "file_name": "IMG_4871-Edit.xmp",
                "directory": "/mnt/photos/2018-06-10",
                "extension_class": "metadata",
            },
        ],
    )
    # The exact-name candidate ranks first; every other in-scope member
    # of the edit chain is a stem-only match; the XMP never appears.
    assert group.candidates[0].path == "/mnt/photos/2018-06-10/IMG_4871-Edit.tif"
    assert group.candidates[0].heuristics == ("name",)
    assert group.candidates[0].score == primaries.HEURISTIC_WEIGHTS["name"]
    assert sorted(candidate.path for candidate in group.candidates[1:]) == [
        "/mnt/photos/2018-06-10/IMG_4871-EDIT-2.tif",
        "/mnt/photos/2018-06-10/IMG_4871-Edit-2.tif",
        "/mnt/photos/2018-06-10/IMG_4871-Edit-Edit-Edit.tif",
        "/mnt/photos/2018-06-10/IMG_4871.CR2",
    ]
    for candidate in group.candidates[1:]:
        assert candidate.heuristics == ("stem",)
        assert candidate.score == primaries.HEURISTIC_WEIGHTS["stem"]
    assert group.representative_path == "/mnt/photos/2018-06-10/IMG_4871-Edit.tif"


def test_group_candidates_caps_stored_candidates() -> None:
    """Issue #95: 399 same-directory rows cannot crowd out the exact-name match."""
    remotes: list[dict[str, Any]] = [
        {
            "source": "nas",
            "path": f"/mnt/photos/2020/filler_{index:03d}.jpg",
            "file_name": f"filler_{index:03d}.jpg",
            "directory": "/mnt/photos/2020",
        }
        for index in range(399)
    ]
    remotes.append({
        "source": "nas",
        "path": "/mnt/nas/elsewhere/IMG_0001.CR2",
        "file_name": "IMG_0001.CR2",
        "directory": "/mnt/nas/elsewhere",
    })
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2020/IMG_0001.CR2",
            "catalog_id_local": 12,
            "file_name": "IMG_0001.CR2",
            "directory": "/catalog/2020/",
        },
        remotes,
    )
    # The stored list is capped to the best 50 by (score, path); the
    # full match total stays explicit in candidate_count.
    assert len(group.candidates) == primaries.MAX_CANDIDATES
    assert group.candidate_count == 400
    assert group.candidates[0].path == "/mnt/nas/elsewhere/IMG_0001.CR2"
    assert group.candidates[0].heuristics == ("name",)
    assert group.representative_path == "/mnt/nas/elsewhere/IMG_0001.CR2"
    for candidate in group.candidates[1:]:
        assert candidate.heuristics == ("directory",)
    # The cap keeps the best-scoring rows: the exact-name candidate and
    # the first 49 fillers by path order.
    assert group.candidates[1].path == "/mnt/photos/2020/filler_000.jpg"
    assert group.candidates[-1].path == "/mnt/photos/2020/filler_048.jpg"


def test_group_candidates_by_directory() -> None:
    """FR-009: a same-directory remote file matches on the leaf directory."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2020/lost.jpg",
            "catalog_id_local": 7,
            "file_name": "lost.jpg",
            "directory": "/catalog/2020/",
        },
        [
            {
                "path": "/mnt/photos/2020/renamed.jpg",
                "file_name": "renamed.jpg",
                "directory": "/mnt/photos/2020",
            }
        ],
    )
    assert [candidate.heuristics for candidate in group.candidates] == [("directory",)]
    assert group.candidates[0].score == primaries.HEURISTIC_WEIGHTS["directory"]


def test_group_candidates_by_exif_capture_date() -> None:
    """FR-009: a different-name/same-capture-date remote file matches."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2018/img_missing.jpg",
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": "/catalog/2018/",
            "capture_time": "2018-06-10 09:15:00",
        },
        [
            {
                "path": "/mnt/photos/2018/2018-06-10/DSC_0001.jpg",
                "file_name": "DSC_0001.jpg",
                "directory": "/mnt/photos/2018/2018-06-10",
                "capture_time": pd.Timestamp("2018-06-10 14:32:05"),
            }
        ],
    )
    assert [candidate.heuristics for candidate in group.candidates] == [("exif_date",)]
    assert group.candidates[0].score == primaries.HEURISTIC_WEIGHTS["exif_date"]


def test_group_candidates_exif_date_requires_same_day() -> None:
    """FR-009: a different capture date is not a candidate at all."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2018/img_missing.jpg",
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": "/catalog/2018/",
            "capture_time": "2018-06-10 09:15:00",
        },
        [
            {
                "path": "/mnt/photos/2018/other/DSC_0001.jpg",
                "file_name": "DSC_0001.jpg",
                "directory": "/mnt/photos/2018/other",
                "capture_time": "2018-06-11 09:15:00",
            }
        ],
    )
    assert group.candidates == []
    assert group.representative_path is None


def test_group_candidates_without_capture_time_column() -> None:
    """FR-009: no ``capture_time`` column means no EXIF-date heuristic."""
    missing = pd.DataFrame({
        "catalog_full_path": ["/catalog/2018/img_missing.jpg"],
        "catalog_id_local": [12],
        "file_name": ["img_missing.jpg"],
        "directory": ["/catalog/2018/"],
    })
    remote = pd.DataFrame({
        "source": ["nas"],
        "path": ["/mnt/photos/2018/2018-06-10/img_missing.jpg"],
        "file_name": ["img_missing.jpg"],
        "directory": ["/mnt/photos/2018/2018-06-10"],
        "capture_time": [pd.Timestamp("2018-06-10 14:32:05")],
    })
    groups = primaries.group_candidates(missing, [remote])
    assert [candidate.heuristics for candidate in groups[0].candidates] == [("name",)]


def test_representative_is_highest_scored_candidate() -> None:
    """FR-009: the representative is the best multi-signal match."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2020/img_missing.jpg",
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": "/catalog/2020/",
            "capture_time": "2018-06-10 09:15:00",
        },
        [
            {
                "path": "/mnt/nas/elsewhere/img_missing.jpg",
                "file_name": "img_missing.jpg",
                "directory": "/mnt/nas/elsewhere",
            },
            {
                "path": "/mnt/photos/2020/img_missing.jpg",
                "file_name": "img_missing.jpg",
                "directory": "/mnt/photos/2020",
                "capture_time": "2018-06-10 14:32:05",
            },
        ],
    )
    scores = [candidate.score for candidate in group.candidates]
    assert scores == sorted(scores, reverse=True)
    best = (
        primaries.HEURISTIC_WEIGHTS["name"] + primaries.HEURISTIC_WEIGHTS["directory"]
    )
    best += primaries.HEURISTIC_WEIGHTS["exif_date"]
    assert group.candidates[0].path == "/mnt/photos/2020/img_missing.jpg"
    assert group.candidates[0].score == best
    assert group.representative_path == "/mnt/photos/2020/img_missing.jpg"


def test_group_candidates_no_match_stays_proposed() -> None:
    """FR-009: a group with no candidates stays proposed (unresolved is a decision)."""
    group = candidate_of(
        {
            "catalog_full_path": "/catalog/2020/img_missing.jpg",
            "catalog_id_local": 12,
            "file_name": "img_missing.jpg",
            "directory": "/catalog/2020/",
        },
        [
            {
                "path": "/mnt/photos/2017/unrelated.jpg",
                "file_name": "unrelated.jpg",
                "directory": "/mnt/photos/2017",
            }
        ],
    )
    assert group.candidates == []
    assert group.representative_path is None
    assert group.state is primaries.GroupState.PROPOSED
    assert group.staged_path is None


def test_fixture_catalog_candidate_and_staging(lrcat: Any, tree: Any) -> None:
    """T024/T025 flow: fixture catalog -> grouping -> confirm -> staged copy."""
    images = catalog.load_images(lrcat)
    missing = primaries.find_missing_entries(images)
    remote = remote_frame([
        {
            "source": "nas",
            "path": str(tree / "2020" / "extra.jpg"),
            "file_name": "extra.jpg",
            "directory": str(tree / "2020"),
        }
    ])
    groups = primaries.group_candidates(missing, [remote])
    assert len(groups) == 1
    group = groups[0]
    assert group.catalog_full_path == str(tree / "2020" / "img_missing.jpg")
    assert group.catalog_id_local == 12
    assert group.representative_path == str(tree / "2020" / "extra.jpg")
    primaries.confirm_group(group)
    staged = primaries.stage_group(group)
    assert staged == str(tree / "2020" / "img_missing.jpg")
    assert group.staged_path == str(tree / "2020" / "img_missing.jpg")
    staged_bytes = (tree / "2020" / "img_missing.jpg").read_bytes()
    assert staged_bytes == (tree / "2020" / "extra.jpg").read_bytes()
    # FR-010: copied, never moved — the candidate source is untouched.
    assert (tree / "2020" / "extra.jpg").read_bytes() == staged_bytes


def test_confirm_then_stage_copies_to_exact_catalog_path(tmp_path: Any) -> None:
    """FR-010: a confirmed group stages a copy at the exact catalog path."""
    group, source, catalog_path = staging_group(tmp_path)
    primaries.confirm_group(group)
    assert group.state is primaries.GroupState.CONFIRMED
    assert not group.staged_path
    staged = primaries.stage_group(group)
    assert staged == str(catalog_path)
    assert group.staged_path == str(catalog_path)
    assert catalog_path.read_bytes() == b"remote candidate bytes"
    # FR-010: the source file still exists (copied, never moved).
    assert source.read_bytes() == b"remote candidate bytes"


def test_stage_explicit_source_candidate(tmp_path: Any) -> None:
    """FR-010: staging an explicit accepted candidate copies that one."""
    group, _source, catalog_path = staging_group(tmp_path, extra_candidate=True)
    primaries.confirm_group(group)
    other = tmp_path / "remote" / "2018-06-10" / "renamed.jpg"
    primaries.stage_group(group, source_path=str(other))
    assert catalog_path.read_bytes() == b"other candidate bytes"


def test_stage_before_confirmation_copies_nothing(tmp_path: Any) -> None:
    """FR-010: no file is copied without an explicit confirmed state."""
    group, _source, catalog_path = staging_group(tmp_path)
    with pytest.raises(primaries.InvalidStateTransitionError):
        primaries.stage_group(group)
    assert not catalog_path.exists()
    assert group.staged_path is None


def test_stage_rejects_unknown_source(tmp_path: Any) -> None:
    """FR-010: staging a path outside the group's candidates fails."""
    group, _source, catalog_path = staging_group(tmp_path)
    primaries.confirm_group(group)
    outsider = tmp_path / "elsewhere.jpg"
    outsider.write_bytes(b"not a candidate")
    with pytest.raises(primaries.StagingError):
        primaries.stage_group(group, source_path=str(outsider))
    assert not catalog_path.exists()
    assert group.staged_path is None


def test_stage_refuses_to_overwrite_existing_catalog_path(tmp_path: Any) -> None:
    """FR-012: staging never overwrites a file that appeared at the catalog path."""
    group, _source, catalog_path = staging_group(tmp_path)
    primaries.confirm_group(group)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_bytes(b"appeared meanwhile")
    with pytest.raises(primaries.StagingError):
        primaries.stage_group(group)
    assert catalog_path.read_bytes() == b"appeared meanwhile"
    assert group.staged_path is None


def test_stage_is_one_shot(tmp_path: Any) -> None:
    """data-model: proposed -> confirmed -> staged happens exactly once."""
    group, _source, catalog_path = staging_group(tmp_path)
    primaries.confirm_group(group)
    primaries.stage_group(group)
    with pytest.raises(primaries.StagingError):
        primaries.stage_group(group)
    assert catalog_path.read_bytes() == b"remote candidate bytes"


def test_rejected_group_leaves_no_files(tmp_path: Any) -> None:
    """FR-010: a rejected group never stages; rejection is terminal."""
    group, _source, catalog_path = staging_group(tmp_path)
    primaries.reject_group(group)
    assert group.state is primaries.GroupState.REJECTED
    with pytest.raises(primaries.InvalidStateTransitionError):
        primaries.stage_group(group)
    assert not catalog_path.exists()
    assert group.staged_path is None
    for action in (
        primaries.confirm_group,
        primaries.reject_group,
        primaries.mark_unresolved,
    ):
        with pytest.raises(primaries.InvalidStateTransitionError, match="proposed"):
            action(group)


def test_unresolved_is_terminal_bucket_8(tmp_path: Any) -> None:
    """SC-006: unresolved records the terminal bucket-8 decision."""
    group, _source, catalog_path = staging_group(tmp_path)
    primaries.mark_unresolved(group)
    assert group.state is primaries.GroupState.UNRESOLVED
    with pytest.raises(primaries.InvalidStateTransitionError):
        primaries.stage_group(group)
    assert not catalog_path.exists()
    assert group.staged_path is None
    for action in (
        primaries.confirm_group,
        primaries.reject_group,
        primaries.mark_unresolved,
    ):
        with pytest.raises(primaries.InvalidStateTransitionError, match="proposed"):
            action(group)


def test_confirm_requires_a_candidate() -> None:
    """data-model: an empty group cannot be confirmed, only rejected/unresolved."""
    group = primaries.CandidateGroup(
        catalog_full_path="/catalog/2020/img_missing.jpg",
        catalog_id_local=12,
        candidates=[],
        representative_path=None,
    )
    with pytest.raises(primaries.InvalidStateTransitionError, match="candidate"):
        primaries.confirm_group(group)
    primaries.mark_unresolved(group)
    assert group.state is primaries.GroupState.UNRESOLVED


def test_decisions_only_start_from_proposed(tmp_path: Any) -> None:
    """data-model: each group takes exactly one proposed -> decision transition."""
    group, _source, _catalog_path = staging_group(tmp_path)
    primaries.confirm_group(group)
    for action in (
        primaries.confirm_group,
        primaries.reject_group,
        primaries.mark_unresolved,
    ):
        with pytest.raises(primaries.InvalidStateTransitionError, match="proposed"):
            action(group)
    assert group.state is primaries.GroupState.CONFIRMED


def test_group_candidates_requires_columns() -> None:
    """Wrong-shape inputs raise a clear error (exit 2 at the CLI boundary)."""
    with pytest.raises(ValueError, match="required columns") as error:
        primaries.group_candidates(pd.DataFrame({"path": []}), [])
    assert "catalog_full_path" in str(error.value)
    with pytest.raises(ValueError, match="required columns") as error:
        primaries.group_candidates(
            missing_frame([
                {
                    "catalog_full_path": "/catalog/2020/img_missing.jpg",
                    "catalog_id_local": 12,
                    "file_name": "img_missing.jpg",
                    "directory": "/catalog/2020/",
                }
            ]),
            [pd.DataFrame({"path": []})],
        )
    assert "source" in str(error.value)
