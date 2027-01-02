# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Eight-bucket classification of the known-good state (tasks.md T017).

Assigns every known file exactly one bucket (spec 002 US2, FR-005,
SC-001). The known-file universe is the image/movie subset of
``consolidated.lrcat`` references, the local photos-new index, and the
nas/donnager indexes; non-image files and XMP sidecars are excluded
from the universe before bucketing and receive no assignment at all
(owner directive 2027-01-02, FR-015).

Buckets (spec US2):

1. referenced by the consolidated catalog and present on photos-new.
2. on photos-new, absent from the catalog, classified as a legitimate
   export by the owner-approved bucket-2/3 rule
   (:mod:`lightroom_2_darktable.bucket23`). While that rule is a draft
   (or absent) every on-disk non-catalog file fails closed into
   bucket 7 — never misassigned (FR-004).
3. on photos-new, absent from the catalog, classified as needing
   import by the approved rule.
4. the minimum viable set (FR-006): no content copy on photos-new and
   not re-derivable from a local original; every member carries
   candidate source paths on the remotes (SC-002). Report-only: the
   feature never copies bucket-4 files.
5. absent from photos-new and covered by an enabled declarative
   discard rule (:mod:`lightroom_2_darktable.exclusions`); the deciding
   rule id is recorded (SC-005). Exclusions are hard first-pass rules
   and are applied only to files with no copy on photos-new, which is
   bucket 5's definition.
6. absent from photos-new but content-equivalent to content that is
   present on photos-new (identity is ``content_hash`` when computed,
   else sha256 — FR-001/FR-003).
7. unknown — surfaced for review and never silently dropped: hash-error
   rows (``content_hash_status`` ``error``, FR-005 edge case), on-disk
   non-catalog files while the bucket-2/3 rule is unapproved, and
   re-derivable exports of safe local originals, which FR-006 excludes
   from the minimum viable set and leaves to owner review.
8. known missing everywhere (terminal): absent from photos-new with no
   copy on any remote; the evidence records the absence check. Bucket 8
   members never carry candidate paths (SC-002).

Deduplication semantics (SC-001 "deduplicated by content identity"):
copies of one content identity *within* the local population, or
*across* the remote populations, collapse into one known file (the
representative path is the first row; alternates are kept in
evidence). A remote copy of content that exists on photos-new is
deliberately kept as its own known file — that duplicate is bucket 6,
and collapsing it into the local file would erase the bucket.

Catalog references with no local file are their own path-keyed known
files until the owner adjudicates them through the missing-primaries
flow (spec US3, :mod:`lightroom_2_darktable.primaries`): a reference
with remote candidates (by translated path or filename) is bucket 7
awaiting owner review — never auto-accepted — and a reference with no
copy or candidate anywhere is bucket 8. Re-derivability is detected
from the local originals by directory + filename stem across the
known path spaces (:func:`lightroom_2_darktable.constants.display_hint`).

Inputs are index dataframes (FileRecord-shaped rows) and catalog
paths, so tests run in CI without real volumes or remote nodes; the
CLI wiring (`l2d classify`, contracts/cli.md) is a separate
integration task (T019).
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
from typing import TYPE_CHECKING, Any

import pandas as pd

from lightroom_2_darktable import bucket23, constants, content_index, exclusions

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# --- Buckets (spec 002 US2; data-model.md BucketAssignment.bucket) ---

BUCKET_IN_CATALOG = 1
BUCKET_EXPORTED = 2
BUCKET_IMPORT = 3
BUCKET_MINIMUM_VIABLE = 4
BUCKET_DISCARD = 5
BUCKET_DUPLICATE = 6
BUCKET_UNKNOWN = 7
BUCKET_MISSING_EVERYWHERE = 8
BUCKETS = tuple(range(BUCKET_IN_CATALOG, BUCKET_MISSING_EVERYWHERE + 1))

# --- Sources (data-model.md BucketAssignment.source) ---

SOURCE_LOCAL = "local"
SOURCE_CATALOG_REF = "catalog-ref"
REMOTE_SOURCES = ("nas", "donnager")
# The photos-new population as named in bucket-8 absence evidence.
SOURCE_LOCAL_DISPLAY = "photos-new"

# The image/movie universe (FR-005): everything else is excluded from
# the universe entirely and never bucketed.
IN_SCOPE_CLASSES = frozenset({"image", "raw", "movie"})

# Minimum FileRecord columns the classifier dereferences; wrong-shape
# frames are a ValueError (exit 2 at the CLI boundary, matching
# content_index.load_index).
REQUIRED_FRAME_COLUMNS = ("path", "extension_class")

# data-model.md BucketAssignment parquet shape (evidence serialized
# as sorted JSON so parquet round-trips stay stable).
ASSIGNMENT_COLUMNS = (
    "path",
    "identity_hash",
    "source",
    "bucket",
    "rule_id",
    "evidence",
)

# Reasons recorded in every assignment's evidence (SC-009: no
# "because the tool said so" rows).
REASON_IN_CATALOG = "referenced by the consolidated catalog and present on photos-new"
REASON_EXPORTED = (
    "on-disk non-catalog file classified as a legitimate export by the "
    "approved bucket-2/3 rule"
)
REASON_IMPORT = (
    "on-disk non-catalog file classified as needing import by the "
    "approved bucket-2/3 rule"
)
REASON_RULE_DEFAULT_UNKNOWN = (
    "the approved bucket-2/3 rule default leaves the file unknown (owner review)"
)
REASON_UNAPPROVED = (
    "bucket-2/3 rule not owner-approved (FR-004); the on-disk non-catalog "
    "file stays unclassified rather than misassigned"
)
REASON_MINIMUM_VIABLE = (
    "no content copy on photos-new and not re-derivable from a local "
    "original; remote copies are candidate sources"
)
REASON_DISCARD = "absent from photos-new and covered by a declarative discard rule"
REASON_DUPLICATE = "content-equivalent to a file present on photos-new; no copy needed"
REASON_HASH_ERROR = "hash-error: content identity could not be computed (FR-005)"
REASON_REDERIVABLE = (
    "re-derivable export of a safe local original; excluded from the "
    "minimum viable set (FR-006)"
)
REASON_PRIMARY_CANDIDATES = (
    "catalog-missing primary with unconfirmed remote candidates; awaiting "
    "owner review (FR-009)"
)
REASON_MISSING_EVERYWHERE = (
    "known missing everywhere: no copy on photos-new and none on any remote"
)


@dataclasses.dataclass(frozen=True)
class BucketAssignment:
    """One known file's bucket decision (data-model.md BucketAssignment).

    Exactly one row per known file (SC-001). ``rule_id`` names the
    ExclusionRule or Bucket23Rule entry that decided the assignment
    (SC-005/SC-009), or None when a rule did not decide it. ``evidence``
    always carries a human-readable ``reason`` plus the supporting
    facts: catalog references, candidate source paths, the equivalent
    local path, the local original a file is re-derivable from, or the
    bucket-8 absence check. ``identity_hash`` is the content identity
    (``content_hash`` when computed, else sha256); rows with no content
    hash at all fall back to a ``path:``-keyed identity, and
    catalog-only references carry a ``catalog-ref:``-keyed one, since
    no content exists to identify them by.
    """

    path: str | None
    identity_hash: str
    source: str
    bucket: int
    rule_id: str | None
    evidence: dict[str, Any]


@dataclasses.dataclass(frozen=True)
class ClassificationResult:
    """The outcome of classifying every known file (SC-001).

    ``bucket23_blocked`` is True when no owner-approved bucket-2/3
    rule was available (draft or absent): the files needing that rule
    sit in bucket 7, never misassigned (FR-004).
    """

    assignments: tuple[BucketAssignment, ...]
    bucket23_blocked: bool

    def by_bucket(self, bucket: int) -> tuple[BucketAssignment, ...]:
        """List one bucket's assignments, in assignment order.

        Args:
            bucket: The bucket number (1-8).

        Returns:
            The assignments whose bucket matches.
        """
        return tuple(
            assignment for assignment in self.assignments if assignment.bucket == bucket
        )

    @property
    def minimum_viable(self) -> tuple[BucketAssignment, ...]:
        """The bucket-4 minimum viable set (FR-006), with candidate sources."""
        return self.by_bucket(BUCKET_MINIMUM_VIABLE)

    @property
    def re_derivable(self) -> tuple[BucketAssignment, ...]:
        """The bucket-7 re-derivable exports (reported, excluded from bucket 4)."""
        return tuple(
            assignment
            for assignment in self.assignments
            if assignment.bucket == BUCKET_UNKNOWN
            and "re_derivable_from" in assignment.evidence
        )

    @property
    def unknowns(self) -> tuple[BucketAssignment, ...]:
        """The bucket-7 assignments that must be reviewed and driven to zero."""
        return self.by_bucket(BUCKET_UNKNOWN)

    @property
    def known_missing_everywhere(self) -> tuple[BucketAssignment, ...]:
        """The terminal bucket-8 assignments (recorded, never actionable)."""
        return self.by_bucket(BUCKET_MISSING_EVERYWHERE)

    @property
    def bucket_counts(self) -> dict[int, int]:
        """Assignments per bucket, with all eight keys always present.

        Returns:
            Mapping of bucket number to assignment count.
        """
        counts = {bucket: 0 for bucket in BUCKETS}
        for assignment in self.assignments:
            counts[assignment.bucket] += 1
        return counts

    def assignments_frame(self) -> pd.DataFrame:
        """Return the assignments as a parquet-ready dataframe.

        Columns match data-model.md BucketAssignment
        (:data:`ASSIGNMENT_COLUMNS`); ``evidence`` is serialized to
        sorted JSON so parquet round-trips stay stable.

        Returns:
            The assignments dataframe, one row per known file.
        """
        return pd.DataFrame({
            "path": [assignment.path for assignment in self.assignments],
            "identity_hash": [
                assignment.identity_hash for assignment in self.assignments
            ],
            "source": [assignment.source for assignment in self.assignments],
            "bucket": [assignment.bucket for assignment in self.assignments],
            "rule_id": [assignment.rule_id for assignment in self.assignments],
            "evidence": [
                json.dumps(assignment.evidence, sort_keys=True)
                for assignment in self.assignments
            ],
        })


def classify_known_files(
    catalog_paths: Iterable[str],
    local: pd.DataFrame,
    remote: Mapping[str, pd.DataFrame] | None = None,
    exclusion_rules: Iterable[exclusions.ExclusionRule] = (),
    bucket23_rule: bucket23.Bucket23Rule | None = None,
) -> ClassificationResult:
    """Classify every known file into exactly one bucket (FR-005, SC-001).

    The known-file universe is the image/movie subset of the union of
    the catalog references, the local photos-new index, and the
    nas/donnager indexes, deduplicated per the module docstring.
    Assignment is deterministic (SC-008): local files are assigned in
    frame order, remote files in source-then-frame order, and unmatched
    catalog references in input order.

    Args:
        catalog_paths: ``full_path`` values from
            :func:`lightroom_2_darktable.catalog.load_images` (the
            consolidated catalog is the sole authority).
        local: The photos-new FileRecord index.
        remote: Remote FileRecord indexes keyed by their population
            (``nas`` and/or ``donnager``).
        exclusion_rules: Loaded declarative rules
            (:func:`lightroom_2_darktable.exclusions.load_rules`);
            enabled discard rules assign bucket 5.
        bucket23_rule: The owner-approved (or draft) bucket-2/3 rule;
            None fails closed exactly like a draft (FR-004).

    Returns:
        The :class:`ClassificationResult` with one
        :class:`BucketAssignment` per known file.

    Raises:
        ValueError: A frame is missing required columns, a remote
            population is not ``nas``/``donnager``, or a row has no
            usable path.
    """
    rules = list(exclusion_rules)
    local_frame = _validate_frame(local, SOURCE_LOCAL)
    remote_frames = _validate_remote(remote)

    local_records = _scoped_records(local_frame, SOURCE_LOCAL)
    remote_records = [
        (source, record)
        for source, frame in remote_frames.items()
        for record in _scoped_records(frame, source)
    ]

    # --- Local known files: one per content identity (SC-001) ---
    local_known: list[_Known] = []
    local_by_identity: dict[str, _Known] = {}
    local_renderings: dict[str, str] = {}
    local_stems: dict[tuple[str, str], str] = {}
    for record in local_records:
        row = _row_of(record)
        identity = _identity(record)
        known = local_by_identity.get(identity)
        if known is None:
            known = _Known(source=SOURCE_LOCAL, path=row.path, identity=identity)
            local_by_identity[identity] = known
            local_known.append(known)
        known.rows.append(row)
        for rendering in exclusions.match_candidates(row.path):
            local_renderings.setdefault(rendering, identity)
        local_stems.setdefault(_stem_key(_local_view(row.path)), row.path)

    # --- Catalog references: merge with local rows or hold for review ---
    unmatched_refs: list[str] = []
    for reference in (str(path) for path in catalog_paths):
        if not _in_scope_reference(reference):
            continue  # scope exclusion: never a known file (FR-015)
        local_identity = local_renderings.get(reference)
        if local_identity is None:
            unmatched_refs.append(reference)
        else:
            local_by_identity[local_identity].catalog_refs.append(reference)

    # --- Remote known files: one per identity across nas + donnager ---
    remote_known: list[_Known] = []
    remote_by_identity: dict[str, _Known] = {}
    remote_by_rendering: dict[str, list[_Row]] = {}
    remote_by_filename: dict[str, list[_Row]] = {}
    for source, record in remote_records:
        row = _row_of(record)
        identity = _identity(record)
        known = remote_by_identity.get(identity)
        if known is None:
            known = _Known(source=source, path=row.path, identity=identity)
            remote_by_identity[identity] = known
            remote_known.append(known)
        known.rows.append(row)
        name = pathlib.PurePosixPath(row.path).name
        remote_by_filename.setdefault(name, []).append(row)
        for rendering in exclusions.match_candidates(row.path):
            remote_by_rendering.setdefault(rendering, []).append(row)

    # --- Assign buckets (fail closed without approval, FR-004) ---
    blocked = bucket23_rule is None or bucket23_rule.approved_by is None
    decisions: dict[str, bucket23.Assignment] = {}
    if not blocked and bucket23_rule is not None:
        pending = [known for known in local_known if not known.catalog_refs]
        applied = bucket23.apply_rule(bucket23_rule, [known.path for known in pending])
        decisions = {decision.path: decision for decision in applied.assignments}

    assignments: list[BucketAssignment] = []
    for known in local_known:
        assignments.append(_local_assignment(known, bucket23_rule, decisions))
    for known in remote_known:
        assignments.append(
            _remote_assignment(known, rules, local_by_identity, local_stems)
        )
    populations = [SOURCE_LOCAL_DISPLAY, *remote_frames.keys()]
    for reference in unmatched_refs:
        assignments.append(
            _reference_assignment(
                reference, rules, remote_by_rendering, remote_by_filename, populations
            )
        )
    return ClassificationResult(
        assignments=tuple(assignments),
        bucket23_blocked=blocked,
    )


@dataclasses.dataclass(frozen=True)
class _Row:
    """One index row folded into a known file (internal)."""

    path: str
    source: str
    content_hash_status: str | None


@dataclasses.dataclass
class _Known:
    """A known file under construction (internal, mutable)."""

    source: str
    path: str
    identity: str
    rows: list[_Row] = dataclasses.field(default_factory=list)
    catalog_refs: list[str] = dataclasses.field(default_factory=list)


# --- Assignment helpers ---


def _local_assignment(
    known: _Known,
    rule: bucket23.Bucket23Rule | None,
    decisions: Mapping[str, bucket23.Assignment],
) -> BucketAssignment:
    """Assign one local known file (buckets 1/2/3, else 7 fail-closed).

    Args:
        known: The local known file.
        rule: The bucket-2/3 rule (approved or draft/None).
        decisions: Approved-rule decisions by path (empty when blocked).

    Returns:
        The bucket assignment.
    """
    if known.catalog_refs:
        evidence: dict[str, object] = {
            "reason": REASON_IN_CATALOG,
            "catalog_refs": list(known.catalog_refs),
        }
        _note_alternates(known, evidence)
        return _assignment(known, BUCKET_IN_CATALOG, None, evidence)
    if rule is None or rule.approved_by is None:
        # fail closed (FR-004): unclassified, never misassigned
        evidence = {"reason": REASON_UNAPPROVED}
        _note_alternates(known, evidence)
        return _assignment(known, BUCKET_UNKNOWN, None, evidence)
    decision = decisions.get(known.path)
    if decision is None or decision.bucket is None:
        evidence = {
            "reason": REASON_RULE_DEFAULT_UNKNOWN,
            "bucket23_version": rule.version,
        }
        _note_alternates(known, evidence)
        rule_id = None if decision is None else decision.rule_id
        return _assignment(known, BUCKET_UNKNOWN, rule_id, evidence)
    reason = REASON_EXPORTED if decision.bucket == BUCKET_EXPORTED else REASON_IMPORT
    evidence = {"reason": reason, "bucket23_version": rule.version}
    _note_alternates(known, evidence)
    return _assignment(known, decision.bucket, decision.rule_id, evidence)


def _remote_assignment(
    known: _Known,
    rules: list[exclusions.ExclusionRule],
    local_by_identity: Mapping[str, _Known],
    local_stems: Mapping[tuple[str, str], str],
) -> BucketAssignment:
    """Assign one remote known file (buckets 5/6/4, else 7).

    Precedence (deterministic): hash-error rows are unknown (FR-005
    edge case); enabled discard rules are a hard first-pass (bucket 5);
    content present on photos-new makes the copy a duplicate (bucket
    6); a re-derivable export of a safe local original is excluded
    from the minimum viable set and left to owner review (FR-006);
    otherwise the content is minimum-viable (bucket 4) with its remote
    candidate source paths (SC-002).

    Args:
        known: The remote known file.
        rules: Loaded exclusion rules.
        local_by_identity: Local known files by content identity.
        local_stems: Local row paths by (directory, stem) view.

    Returns:
        The bucket assignment.
    """
    if any(row.content_hash_status == content_index.STATUS_ERROR for row in known.rows):
        return _assignment(known, BUCKET_UNKNOWN, None, {"reason": REASON_HASH_ERROR})
    paths = [row.path for row in known.rows]
    excluded = exclusions.apply_rules(rules, paths)
    if excluded:
        return _assignment(
            known, BUCKET_DISCARD, excluded[0].rule_id, {"reason": REASON_DISCARD}
        )
    twin = local_by_identity.get(known.identity)
    if twin is not None:
        return _assignment(
            known,
            BUCKET_DUPLICATE,
            None,
            {"reason": REASON_DUPLICATE, "equivalent_to": twin.path},
        )
    for row in known.rows:
        original = local_stems.get(_stem_key(_local_view(row.path)))
        if original is not None:
            return _assignment(
                known,
                BUCKET_UNKNOWN,
                None,
                {"reason": REASON_REDERIVABLE, "re_derivable_from": original},
            )
    candidates = [{"path": row.path, "source": row.source} for row in known.rows]
    return _assignment(
        known,
        BUCKET_MINIMUM_VIABLE,
        None,
        {"reason": REASON_MINIMUM_VIABLE, "candidates": candidates},
    )


def _reference_assignment(
    reference: str,
    rules: list[exclusions.ExclusionRule],
    remote_by_rendering: Mapping[str, list[_Row]],
    remote_by_filename: Mapping[str, list[_Row]],
    populations: list[str],
) -> BucketAssignment:
    """Assign one catalog reference with no local file (buckets 5/7/8).

    A discard rule wins first (hard first-pass). Remote rows matching
    the reference by translated path or filename are unconfirmed
    candidates: the reference stays unknown (bucket 7) until the owner
    adjudicates it through the missing-primaries flow (FR-009/SC-006).
    With no candidate anywhere the reference is terminally known
    missing everywhere (bucket 8), and the evidence records the
    absence check across the populations searched (FR-005/FR-006).

    Args:
        reference: The catalog ``full_path`` with no local match.
        rules: Loaded exclusion rules.
        remote_by_rendering: Remote rows by every path-space rendering.
        remote_by_filename: Remote rows by file name.
        populations: The populations the absence check covered.

    Returns:
        The bucket assignment.
    """
    identity = f"catalog-ref:{reference}"
    excluded = exclusions.apply_rules(rules, [reference])
    if excluded:
        evidence: dict[str, object] = {"reason": REASON_DISCARD}
        return BucketAssignment(
            path=reference,
            identity_hash=identity,
            source=SOURCE_CATALOG_REF,
            bucket=BUCKET_DISCARD,
            rule_id=excluded[0].rule_id,
            evidence=evidence,
        )
    candidates = _reference_candidates(
        reference, remote_by_rendering, remote_by_filename
    )
    if candidates:
        evidence = {
            "reason": REASON_PRIMARY_CANDIDATES,
            "candidates": candidates,
        }
        return BucketAssignment(
            path=reference,
            identity_hash=identity,
            source=SOURCE_CATALOG_REF,
            bucket=BUCKET_UNKNOWN,
            rule_id=None,
            evidence=evidence,
        )
    evidence = {
        "reason": REASON_MISSING_EVERYWHERE,
        "absence_check": list(populations),
    }
    return BucketAssignment(
        path=reference,
        identity_hash=identity,
        source=SOURCE_CATALOG_REF,
        bucket=BUCKET_MISSING_EVERYWHERE,
        rule_id=None,
        evidence=evidence,
    )


def _assignment(
    known: _Known, bucket: int, rule_id: str | None, evidence: dict[str, object]
) -> BucketAssignment:
    """Build the assignment for a known file.

    Args:
        known: The known file (its representative path and identity).
        bucket: The assigned bucket.
        rule_id: The deciding rule id, when one decided it.
        evidence: The recorded evidence (SC-009).

    Returns:
        The bucket assignment.
    """
    return BucketAssignment(
        path=known.path,
        identity_hash=known.identity,
        source=known.source,
        bucket=bucket,
        rule_id=rule_id,
        evidence=evidence,
    )


def _note_alternates(known: _Known, evidence: dict[str, object]) -> None:
    """Record same-population duplicate paths in the evidence.

    Args:
        known: A local known file.
        evidence: The evidence mapping to update in place.
    """
    if len(known.rows) > 1:
        evidence["local_copies"] = [row.path for row in known.rows]


def _reference_candidates(
    reference: str,
    remote_by_rendering: Mapping[str, list[_Row]],
    remote_by_filename: Mapping[str, list[_Row]],
) -> list[dict[str, str]]:
    """Collect the remote candidate rows for a catalog-missing reference.

    Candidates are remote rows matching the reference in any known
    path space (:func:`exclusions.match_candidates`) or by file name
    (spec US3 heuristics; confirmation stays with the owner).

    Args:
        reference: The catalog ``full_path``.
        remote_by_rendering: Remote rows by path-space rendering.
        remote_by_filename: Remote rows by file name.

    Returns:
        Candidate mappings with ``path`` and ``source``, in row order.
    """
    seen: dict[tuple[str, str], dict[str, str]] = {}
    for rendering in exclusions.match_candidates(reference):
        for row in remote_by_rendering.get(rendering, []):
            seen.setdefault(
                (row.path, row.source), {"path": row.path, "source": row.source}
            )
    for row in remote_by_filename.get(pathlib.PurePosixPath(reference).name, []):
        seen.setdefault(
            (row.path, row.source), {"path": row.path, "source": row.source}
        )
    return list(seen.values())


# --- Frame and record helpers ---


def _validate_frame(frame: pd.DataFrame, name: str) -> pd.DataFrame:
    """Check a FileRecord frame carries the columns classification reads.

    Args:
        frame: The index dataframe.
        name: The population name (for error messages).

    Returns:
        The frame, unchanged.

    Raises:
        ValueError: The frame is missing required columns.
    """
    missing = [
        column for column in REQUIRED_FRAME_COLUMNS if column not in frame.columns
    ]
    if missing:
        msg = (
            f"{name} index is missing required columns: {missing} "
            f"(expected at least {list(REQUIRED_FRAME_COLUMNS)})"
        )
        raise ValueError(msg)
    return frame


def _validate_remote(
    remote: Mapping[str, pd.DataFrame] | None,
) -> dict[str, pd.DataFrame]:
    """Validate the remote populations.

    Args:
        remote: Remote indexes keyed by population name.

    Returns:
        The validated mapping, in input order.

    Raises:
        ValueError: A population name is not ``nas``/``donnager`` or a
            frame is missing required columns.
    """
    if remote is None:
        return {}
    frames: dict[str, pd.DataFrame] = {}
    for source, frame in remote.items():
        if source not in REMOTE_SOURCES:
            msg = (
                f"unknown remote source {source!r}: expected one of "
                f"{list(REMOTE_SOURCES)} (FR-005 populations)"
            )
            raise ValueError(msg)
        frames[source] = _validate_frame(frame, source)
    return frames


def _scoped_records(frame: pd.DataFrame, source: str) -> list[dict[str, object]]:
    """Extract the in-scope image/movie rows, tagged with their source.

    Non-image rows and XMP sidecars are excluded from the universe
    before bucketing (FR-005): they are dropped here, never assigned.

    Args:
        frame: The index dataframe.
        source: The population the rows came from.

    Returns:
        Row mappings with a ``source`` key added.

    Raises:
        ValueError: A row has no usable path.
    """
    records: list[dict[str, object]] = []
    for record in frame.to_dict("records"):
        row: dict[str, object] = dict(record)
        if _text(row.get("extension_class")) not in IN_SCOPE_CLASSES:
            continue
        row["source"] = source
        records.append(row)
    return records


def _row_of(record: Mapping[str, object]) -> _Row:
    """Build the internal row view of a scoped record.

    Args:
        record: A scoped row mapping.

    Returns:
        The internal row.

    Raises:
        ValueError: The row has no usable path.
    """
    path = _text(record.get("path"))
    if path is None:
        msg = "index row without a usable path"
        raise ValueError(msg)
    source = _text(record.get("source")) or ""
    return _Row(
        path=path,
        source=source,
        content_hash_status=_text(record.get("content_hash_status")),
    )


def _identity(record: Mapping[str, object]) -> str:
    """The content identity of a row (data-model.md identity_hash).

    Identity is the metadata-stripped ``content_hash`` when computed,
    else the sha256 byte hash (movie identity and SHA-matched rows,
    FR-002), else a ``path:``-keyed fallback for rows with no content
    hash at all.

    Args:
        record: A scoped row mapping with a usable path.

    Returns:
        The identity key.
    """
    content_hash = _text(record.get("content_hash"))
    if content_hash is not None:
        return content_hash
    sha256 = _text(record.get("sha256"))
    if sha256 is not None:
        return sha256
    return f"path:{_text(record.get('path'))}"


def _in_scope_reference(reference: str) -> bool:
    """Check a catalog reference against the image/movie universe.

    Args:
        reference: The catalog ``full_path``.

    Returns:
        True when the reference is an in-scope image/movie.
    """
    extension = pathlib.PurePosixPath(reference).suffix.lstrip(".").lower()
    return constants.classify_extension(extension) in IN_SCOPE_CLASSES


def _stem_key(path: str) -> tuple[str, str]:
    """The (directory, filename-stem) key used for re-derivability.

    Args:
        path: A local-view path.

    Returns:
        The directory and stem pair.
    """
    pure = pathlib.PurePosixPath(path)
    return (str(pure.parent), pure.stem)


def _local_view(path: str) -> str:
    """Translate a path into the photos-new path space when possible.

    Args:
        path: Path as seen at the source node.

    Returns:
        The display-hint path, or the original when unmappable.
    """
    hint = constants.display_hint(path)
    return hint if hint is not None else path


def _text(value: Any) -> str | None:
    """Return a value as a non-empty string, else None.

    Guards against NaN/null parquet round-trips.

    Args:
        value: The raw cell value.

    Returns:
        The string value, or None when empty/not a string.
    """
    if isinstance(value, str) and value:
        return value
    return None
