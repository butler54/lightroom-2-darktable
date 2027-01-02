# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Eight-bucket classification tests (specs/002 tasks.md T015).

Fixture-only inputs (issue #63): one synthetic case per bucket 1-8
(spec US2, data-model.md BucketAssignment.bucket), the bucket-4
exclusion of re-derivable exports of local originals (FR-006), the
bucket-4 candidate-source-path requirement (SC-002), bucket 8 as the
terminal no-source-anywhere disposition (FR-005), the fail-closed
bucket-2/3 approval gate (FR-004), and the recorded
``rule_id``/``evidence`` every assignment must carry (SC-009). No real
volumes or remote nodes: all populations are synthetic index
dataframes and catalog path lists.

The bucket-6 case is the metadata-tolerant identity regression: the
nas copy carries a *different* sha256 (Lightroom rewrote its metadata)
and matches the local cataloged file only through the computed
``content_hash`` (FR-001/FR-003).
"""

from __future__ import annotations

import json
import typing

import pandas as pd
import pytest

from lightroom_2_darktable import bucket23, classify, exclusions

if typing.TYPE_CHECKING:
    import pathlib

# --- Synthetic identities (64-char hex digests, all distinct) ---

SHA_CATALOGED = "11" * 32  # local cataloged.jpg (sha-unmatched remainder)
SHA_ORIGINAL = "22" * 32  # local original.cr2
SHA_EXPORTED = "33" * 32  # local exports/exported_local.jpg
SHA_IMPORTED = "44" * 32  # local inbox/needs_import.jpg
SHA_DEFAULTED = "55" * 32  # local misc/other.jpg
SHA_MOVIE = "66" * 32  # local 2020/clip.mp4 (movie identity is sha256)
SHA_DISCARD = "77" * 32  # nas bron-old/discard.jpg
SHA_CANDIDATE = "88" * 32  # nas backup/missing_prime.cr2
SHA_UNIQUE = "99" * 32  # nas + donnager copies of unique_remote.jpg
SHA_EXPORT_COPY = "aa" * 32  # donnager 2020/original.jpg (export copy)
SHA_BROKEN = "bb" * 32  # donnager broken.jpg (hash-error row)
SHA_NAS_VARIANT = "cc" * 32  # nas 2020/cataloged.jpg (metadata rewritten)
CONTENT_CATALOGED = "dd" * 32  # computed content hash shared by the pair

# --- Fixture paths (every known path space) ---

CATALOGED = "/Volumes/photos-new/2020/cataloged.jpg"
ORIGINAL = "/Volumes/photos-new/2020/original.cr2"
EXPORTED = "/Volumes/photos-new/exports/exported_local.jpg"
IMPORTED = "/Volumes/photos-new/inbox/needs_import.jpg"
DEFAULTED = "/Volumes/photos-new/misc/other.jpg"
CLIP = "/Volumes/photos-new/2020/clip.mp4"
NEVER_BACKED = "/Volumes/photos-new/2020/never_backed_up.jpg"
MISSING_PRIME = "/Volumes/photos-new/2020/missing_prime.cr2"
SIDECAR_REF = "/Volumes/photos-new/2020/sidecar.xmp"
NAS_VARIANT = "/mnt/photos/2020/cataloged.jpg"
DISCARD = "/mnt/photos/bron-old/discard.jpg"
CANDIDATE_ROW = "/mnt/photos/backup/missing_prime.cr2"
UNIQUE_NAS = "/mnt/photos/new-vault/unique_remote.jpg"
UNIQUE_DONNAGER = "/home/chris/Pictures/new-vault/unique_remote.jpg"
EXPORT_COPY = "/mnt/photos/2020/original.jpg"
BROKEN = "/mnt/photos/2020/broken.jpg"
ZIP_LOCAL = "/Volumes/photos-new/2020/archive.zip"
SIDECAR_NAS = "/mnt/photos/2020/sidecar.xmp"

CATALOG_PATHS = (
    CATALOGED,
    ORIGINAL,
    NEVER_BACKED,
    MISSING_PRIME,
    SIDECAR_REF,  # xmp: excluded from the universe entirely (FR-015)
)

# One fixture case per bucket: (path, bucket, rule_id). SC-001: every
# known file receives exactly one assignment.
BUCKET_CASES = (
    (CATALOGED, 1, None),
    (ORIGINAL, 1, None),
    (EXPORTED, 2, "exports-dir"),
    (IMPORTED, 3, "inbox-dir"),
    (DEFAULTED, 3, "default"),
    (CLIP, 3, "default"),
    (UNIQUE_NAS, 4, None),
    (CANDIDATE_ROW, 4, None),
    (DISCARD, 5, "discard-bron-old"),
    (NAS_VARIANT, 6, None),
    (EXPORT_COPY, 7, None),
    (BROKEN, 7, None),
    (MISSING_PRIME, 7, None),
    (NEVER_BACKED, 8, None),
)

BUCKET_COUNTS = {1: 2, 2: 1, 3: 3, 4: 2, 5: 1, 6: 1, 7: 3, 8: 1}

APPROVED_BUCKET23 = """\
version: 1
approved_by: chris@thebutlers.me
provenance:
  fixture: tests/lightroom_2_darktable/classify_test.py
export_rules:
  - id: exports-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/exports
import_rules:
  - id: inbox-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/inbox
default: bucket3
"""

DRAFT_BUCKET23 = """\
version: 1
approved_by: null
provenance:
  fixture: tests/lightroom_2_darktable/classify_test.py
export_rules:
  - id: exports-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/exports
import_rules:
  - id: inbox-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/inbox
default: bucket3
"""

EXCLUSION_RULES = """\
version: 1
provenance:
  fixture: tests/lightroom_2_darktable/classify_test.py
rules:
  - id: discard-bron-old
    source: fixture discard rule (spec 002 bucket 5)
    matcher:
      path_prefixes:
        - /mnt/photos/bron-old
    enabled: true
"""


def _record(
    path: str,
    *,
    sha256: str | None,
    extension_class: str,
    source: str = "local",
    content_hash: str | None = None,
    status: str | None = "reused",
) -> dict[str, object]:
    """Build one FileRecord-shaped row.

    Args:
        path: Path as seen at the source node.
        sha256: Byte hash, when known.
        extension_class: The taxonomy class of the row.
        source: Which population the row came from.
        content_hash: Metadata-stripped content hash, when computed.
        status: The ``content_hash_status`` provenance value.

    Returns:
        A row mapping with the FileRecord columns classification reads.
    """
    return {
        "source": source,
        "path": path,
        "extension_class": extension_class,
        "sha256": sha256,
        "content_hash": content_hash,
        "content_hash_status": status,
    }


# the FileRecord columns the fixture rows carry; an empty frame keeps
# the schema so validation still passes
FRAME_COLUMNS = (
    "source",
    "path",
    "extension_class",
    "sha256",
    "content_hash",
    "content_hash_status",
)


def _frame(records: list[dict[str, object]]) -> pd.DataFrame:
    """Wrap FileRecord rows in a dataframe.

    Args:
        records: The row mappings.

    Returns:
        The index dataframe handed to the classifier.
    """
    if records:
        return pd.DataFrame.from_records(records)
    return pd.DataFrame(columns=list(FRAME_COLUMNS))


def _local_records() -> list[dict[str, object]]:
    """The photos-new index rows (bucket 1/2/3 sources plus scope exits).

    Returns:
        Local FileRecord rows.
    """
    return [
        _record(
            CATALOGED,
            sha256=SHA_CATALOGED,
            extension_class="image",
            content_hash=CONTENT_CATALOGED,
        ),
        _record(ORIGINAL, sha256=SHA_ORIGINAL, extension_class="raw"),
        _record(EXPORTED, sha256=SHA_EXPORTED, extension_class="image"),
        _record(IMPORTED, sha256=SHA_IMPORTED, extension_class="image"),
        _record(DEFAULTED, sha256=SHA_DEFAULTED, extension_class="image"),
        _record(CLIP, sha256=SHA_MOVIE, extension_class="movie", status="not-needed"),
        # out of scope: zip archives are never known files (FR-005)
        _record(ZIP_LOCAL, sha256="ee" * 32, extension_class="archive"),
    ]


def _nas_records() -> list[dict[str, object]]:
    """The nas index rows.

    Returns:
        Nas FileRecord rows.
    """
    return [
        # metadata-rewritten copy of the local cataloged file: sha
        # differs, content hash matches (the FR-001 regression case)
        _record(
            NAS_VARIANT,
            sha256=SHA_NAS_VARIANT,
            extension_class="image",
            source="nas",
            content_hash=CONTENT_CATALOGED,
            status="computed",
        ),
        _record(DISCARD, sha256=SHA_DISCARD, extension_class="image", source="nas"),
        _record(
            CANDIDATE_ROW, sha256=SHA_CANDIDATE, extension_class="raw", source="nas"
        ),
        _record(UNIQUE_NAS, sha256=SHA_UNIQUE, extension_class="image", source="nas"),
        # out of scope: xmp sidecars are never known files (FR-015)
        _record(
            SIDECAR_NAS, sha256="ff" * 32, extension_class="metadata", source="nas"
        ),
    ]


def _donnager_records() -> list[dict[str, object]]:
    """The donnager index rows.

    Returns:
        Donnager FileRecord rows.
    """
    return [
        # same content as the nas unique_remote row: one known file,
        # two candidate source paths
        _record(
            UNIQUE_DONNAGER,
            sha256=SHA_UNIQUE,
            extension_class="image",
            source="donnager",
        ),
        # export of the safe local original: re-derivable, so excluded
        # from the minimum viable set (FR-006)
        _record(
            EXPORT_COPY,
            sha256=SHA_EXPORT_COPY,
            extension_class="image",
            source="donnager",
        ),
        # hash-error row: flagged for bucket 7 (FR-005 edge case)
        _record(
            BROKEN,
            sha256=SHA_BROKEN,
            extension_class="image",
            source="donnager",
            status="error",
        ),
    ]


def _remote_frames() -> dict[str, pd.DataFrame]:
    """The remote populations in their fixed mapping order.

    Returns:
        The nas/donnager index dataframes.
    """
    return {
        "nas": _frame(_nas_records()),
        "donnager": _frame(_donnager_records()),
    }


@pytest.fixture
def approved_rule(tmp_path: pathlib.Path) -> bucket23.Bucket23Rule:
    """An owner-approved bucket-2/3 rule.

    Args:
        tmp_path: pytest temporary directory.

    Returns:
        The loaded approved rule.
    """
    rule_file = tmp_path / "bucket23.yaml"
    rule_file.write_text(APPROVED_BUCKET23, encoding="utf-8")
    return bucket23.load_bucket23_rule(rule_file)


@pytest.fixture
def draft_rule(tmp_path: pathlib.Path) -> bucket23.Bucket23Rule:
    """A draft bucket-2/3 rule (``approved_by: null``).

    Args:
        tmp_path: pytest temporary directory.

    Returns:
        The loaded draft rule.
    """
    rule_file = tmp_path / "bucket23-draft.yaml"
    rule_file.write_text(DRAFT_BUCKET23, encoding="utf-8")
    return bucket23.load_bucket23_rule(rule_file)


@pytest.fixture
def discard_rules(tmp_path: pathlib.Path) -> list[exclusions.ExclusionRule]:
    """Fixture declarative discard rules.

    Args:
        tmp_path: pytest temporary directory.

    Returns:
        The loaded ExclusionRule records.
    """
    rules_file = tmp_path / "exclusions.yaml"
    rules_file.write_text(EXCLUSION_RULES, encoding="utf-8")
    return exclusions.load_rules(rules_file)


@pytest.fixture
def result(
    approved_rule: bucket23.Bucket23Rule,
    discard_rules: list[exclusions.ExclusionRule],
) -> classify.ClassificationResult:
    """The classification of the full fixture library.

    Args:
        approved_rule: The owner-approved bucket-2/3 rule.
        discard_rules: The declarative discard rules.

    Returns:
        The classification result over the fixture populations.
    """
    return classify.classify_known_files(
        CATALOG_PATHS,
        _frame(_local_records()),
        _remote_frames(),
        exclusion_rules=discard_rules,
        bucket23_rule=approved_rule,
    )


def _by_path(
    result: classify.ClassificationResult,
) -> dict[str, classify.BucketAssignment]:
    """Index a result's assignments by their path.

    Args:
        result: A classification result.

    Returns:
        Mapping of assignment path to the assignment.
    """
    return {
        assignment.path: assignment
        for assignment in result.assignments
        if assignment.path is not None
    }


@pytest.mark.parametrize(("path", "expected_bucket", "expected_rule"), BUCKET_CASES)
def test_one_fixture_case_per_bucket(
    result: classify.ClassificationResult,
    path: str,
    expected_bucket: int,
    expected_rule: str | None,
) -> None:
    """US2: every bucket 1-8 is assigned (spec acceptance scenarios)."""
    assignment = _by_path(result)[path]
    assert assignment.bucket == expected_bucket
    assert assignment.rule_id == expected_rule


def test_every_known_file_gets_exactly_one_assignment(
    result: classify.ClassificationResult,
) -> None:
    """SC-001: one assignment per known file; counts match the matrix."""
    assert len(result.assignments) == sum(BUCKET_COUNTS.values())
    assert result.bucket_counts == BUCKET_COUNTS
    paths = [assignment.path for assignment in result.assignments]
    assert len(set(paths)) == len(paths)


def test_bucket1_assignment_records_catalog_evidence(
    result: classify.ClassificationResult,
) -> None:
    """SC-009: bucket 1 is explainable from its catalog reference."""
    assignment = _by_path(result)[CATALOGED]
    assert assignment.source == "local"
    assert assignment.evidence["catalog_refs"] == [CATALOGED]
    assert "consolidated catalog" in assignment.evidence["reason"]


def test_bucket23_rule_ids_are_recorded(
    result: classify.ClassificationResult,
) -> None:
    """SC-009: bucket 2/3 assignments cite the deciding rule id."""
    by_path = _by_path(result)
    exported = by_path[EXPORTED]
    assert exported.bucket == 2
    assert exported.rule_id == "exports-dir"
    assert exported.evidence["bucket23_version"] == 1
    defaulted = by_path[DEFAULTED]
    assert defaulted.bucket == 3
    assert defaulted.rule_id == "default"


def test_bucket5_cites_the_discard_rule(
    result: classify.ClassificationResult,
) -> None:
    """SC-005: bucket 5 cites an enabled declarative rule id."""
    assignment = _by_path(result)[DISCARD]
    assert assignment.bucket == 5
    assert assignment.rule_id == "discard-bron-old"
    assert assignment.evidence["reason"]


def test_bucket6_matches_through_content_hash(
    result: classify.ClassificationResult,
) -> None:
    """FR-001/FR-003: metadata rewrite still identifies the duplicate."""
    assignment = _by_path(result)[NAS_VARIANT]
    assert assignment.bucket == 6
    assert assignment.identity_hash == CONTENT_CATALOGED
    assert assignment.evidence["equivalent_to"] == CATALOGED


def test_bucket4_is_the_minimum_viable_set_with_candidate_paths(
    result: classify.ClassificationResult,
) -> None:
    """FR-006/SC-002: every bucket-4 member has a remote candidate source."""
    assert result.minimum_viable == tuple(
        assignment for assignment in result.assignments if assignment.bucket == 4
    )
    for assignment in result.minimum_viable:
        candidates = assignment.evidence["candidates"]
        assert isinstance(candidates, list)
        assert candidates
        for candidate in candidates:
            assert candidate["source"] in ("nas", "donnager")
            assert candidate["path"].startswith(("/mnt/", "/home/"))
    # the nas + donnager copies dedupe into one known file with both
    # paths as candidate sources
    unique = _by_path(result)[UNIQUE_NAS]
    assert {
        (candidate["path"], candidate["source"])
        for candidate in unique.evidence["candidates"]
    } == {(UNIQUE_NAS, "nas"), (UNIQUE_DONNAGER, "donnager")}


def test_rederivable_export_is_excluded_from_bucket4(
    result: classify.ClassificationResult,
) -> None:
    """FR-006: a re-derivable export of a safe original is not bucket 4."""
    assignment = _by_path(result)[EXPORT_COPY]
    assert assignment.bucket == 7
    assert assignment not in result.minimum_viable
    assert assignment.evidence["re_derivable_from"] == ORIGINAL
    # surfaced for review, never silently dropped
    assert assignment in result.re_derivable
    assert assignment in result.unknowns


def test_hash_error_rows_fall_into_bucket7(
    result: classify.ClassificationResult,
) -> None:
    """FR-005 edge case: hash-error rows are unknown, never skipped."""
    assignment = _by_path(result)[BROKEN]
    assert assignment.bucket == 7
    assert assignment.evidence["reason"].startswith("hash-error")
    assert assignment in result.unknowns


def test_missing_primary_with_candidates_is_unknown(
    result: classify.ClassificationResult,
) -> None:
    """US3: a catalog-missing file with candidates awaits owner review."""
    assignment = _by_path(result)[MISSING_PRIME]
    assert assignment.bucket == 7
    assert assignment.source == "catalog-ref"
    candidates = assignment.evidence["candidates"]
    assert {"path": CANDIDATE_ROW, "source": "nas"} in candidates


def test_bucket8_is_terminal_for_no_source_anywhere(
    result: classify.ClassificationResult,
) -> None:
    """FR-005: no copy anywhere is bucket 8 — reported, never staged."""
    assignment = _by_path(result)[NEVER_BACKED]
    assert assignment.bucket == 8
    assert assignment in result.known_missing_everywhere
    assert assignment not in result.minimum_viable
    assert "candidates" not in assignment.evidence
    # the evidence records the absence check across the populations
    assert set(assignment.evidence["absence_check"]) == {
        "photos-new",
        "nas",
        "donnager",
    }
    assert assignment.evidence["reason"].startswith("known missing everywhere")


def test_non_image_files_never_receive_assignments(
    result: classify.ClassificationResult,
) -> None:
    """FR-005/FR-015: scope excludes zips and xmp sidecars entirely."""
    paths = {assignment.path for assignment in result.assignments}
    assert ZIP_LOCAL not in paths
    assert SIDECAR_NAS not in paths
    assert SIDECAR_REF not in paths


def test_draft_rule_fails_closed(
    draft_rule: bucket23.Bucket23Rule,
    discard_rules: list[exclusions.ExclusionRule],
) -> None:
    """FR-004: a draft rule blocks all bucket 2/3 assignment."""
    result = classify.classify_known_files(
        CATALOG_PATHS,
        _frame(_local_records()),
        _remote_frames(),
        exclusion_rules=discard_rules,
        bucket23_rule=draft_rule,
    )
    assert result.bucket23_blocked is True
    assert result.bucket_counts[2] == 0
    assert result.bucket_counts[3] == 0
    # on-disk non-catalog files stay unclassified (bucket 7), not misassigned
    by_path = _by_path(result)
    for path in (EXPORTED, IMPORTED, DEFAULTED, CLIP):
        assert by_path[path].bucket == 7
        assert "not owner-approved" in by_path[path].evidence["reason"]
    # catalog-backed files are unaffected by the gate
    assert by_path[CATALOGED].bucket == 1


def test_missing_bucket23_rule_fails_closed(
    discard_rules: list[exclusions.ExclusionRule],
) -> None:
    """FR-004: no rule at all is as closed as a draft rule."""
    result = classify.classify_known_files(
        CATALOG_PATHS,
        _frame(_local_records()),
        _remote_frames(),
        exclusion_rules=discard_rules,
    )
    assert result.bucket23_blocked is True
    assert result.bucket_counts[2] == 0
    assert result.bucket_counts[3] == 0


def test_classification_is_deterministic(
    approved_rule: bucket23.Bucket23Rule,
    discard_rules: list[exclusions.ExclusionRule],
) -> None:
    """SC-008: unchanged inputs and rules yield equivalent assignments."""
    local = _frame(_local_records())
    remote = _remote_frames()
    first = classify.classify_known_files(
        CATALOG_PATHS, local, remote, discard_rules, approved_rule
    )
    second = classify.classify_known_files(
        CATALOG_PATHS, local, remote, discard_rules, approved_rule
    )
    assert first == second


def test_assignments_frame_matches_data_model(
    result: classify.ClassificationResult,
) -> None:
    """data-model.md BucketAssignment: parquet-ready column shape."""
    frame = result.assignments_frame()
    assert list(frame.columns) == [
        "path",
        "identity_hash",
        "source",
        "bucket",
        "rule_id",
        "evidence",
    ]
    assert len(frame) == len(result.assignments)
    # evidence serializes to JSON so parquet round-trips stay stable
    decoded = json.loads(str(frame.iloc[0]["evidence"]))
    assert isinstance(decoded, dict)
    # every row carries an identity (SC-001: no hash-less rows)
    assert frame["identity_hash"].notna().all()
    assert (frame["identity_hash"].str.len() > 0).all()


def test_empty_inputs_yield_empty_result(
    approved_rule: bucket23.Bucket23Rule,
) -> None:
    """An empty library classifies to zero assignments, zero counts."""
    empty = _frame([])
    result = classify.classify_known_files([], empty, {}, (), approved_rule)
    assert result.assignments == ()
    assert result.bucket_counts == {bucket: 0 for bucket in range(1, 9)}
    assert result.bucket23_blocked is False


def test_missing_required_columns_are_rejected(
    approved_rule: bucket23.Bucket23Rule,
) -> None:
    """Wrong-shape frames are a ValueError naming the frame and columns."""
    frame = pd.DataFrame({"path": [CATALOGED]})
    with pytest.raises(ValueError, match="extension_class"):
        classify.classify_known_files([], frame, {}, (), approved_rule)


def test_unknown_remote_source_is_rejected(
    approved_rule: bucket23.Bucket23Rule,
) -> None:
    """Remote populations are the data-model sources (nas/donnager)."""
    with pytest.raises(ValueError, match="nas.*donnager"):
        classify.classify_known_files(
            [],
            _frame([]),
            {"usb": _frame([])},
            (),
            approved_rule,
        )
