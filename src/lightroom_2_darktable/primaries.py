# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Missing-primaries candidate grouping and staging (FR-009/FR-010).

Groups remote candidates for catalog-missing Lightroom primaries by
filename, normalized stem, directory, and EXIF capture date (spec 002
User Story 3), drives the owner-decision state machine
``proposed -> confirmed | rejected | unresolved`` (data-model.md
CandidateGroup.state), and copies an accepted candidate to the exact
catalog path — a copy, never a move (FR-010, constitution Principle IV).

Only image/raw/movie remote rows are ever candidates (FR-015, owner
scope directive): XMP sidecars and other non-image rows are scoped out
before matching, using the row's ``extension_class`` cell when present
and the taxonomy classification of the path suffix otherwise.

Module only: the ``l2d primaries`` CLI command (contracts/cli.md) is
wired by a later integration issue and stays a thin adapter over this
API. Inputs are dataframes so that adapter can feed
``catalog.load_images`` output (via :func:`find_missing_entries`, plus
an optional ``capture_time`` column) and remote FileRecord frames
(``nas_index.load_nas_index`` / the donnager index) directly. The EXIF
capture date is matched at calendar-date granularity and is simply
absent when an input frame carries no ``capture_time`` column.
"""

from __future__ import annotations

import dataclasses
import enum
import pathlib
import re
import shutil
from typing import TYPE_CHECKING, Any

import pandas as pd

from lightroom_2_darktable import classify, constants

if TYPE_CHECKING:
    from collections.abc import Iterable

# Heuristic weights (data-model.md CandidateGroup "heuristic score"):
# exact filename is the strongest signal, then the normalized stem and
# the leaf directory, then the EXIF capture date. The stem heuristic
# fires only when the exact filename does not match, so an exact-name
# candidate always outscores a stem-only one at equal directory/date
# signals (spec US3 same-name candidates are the 36-of-40 baseline;
# issue #95 covers the edit-suffix remainder).
HEURISTIC_WEIGHTS: dict[str, int] = {
    "name": 3,
    "stem": 2,
    "directory": 2,
    "exif_date": 1,
}

# Per-group stored-candidate cap (issue #95): a directory can yield
# hundreds of same-directory rows for one missing file, and unrelated
# rows must not crowd out name/stem matches. The full match total
# stays explicit in ``CandidateGroup.candidate_count``.
MAX_CANDIDATES = 50

# Required columns of the missing-entries frame (find_missing_entries
# output shape).
MISSING_ENTRY_COLUMNS = (
    "catalog_full_path",
    "catalog_id_local",
    "file_name",
    "directory",
)
# Required columns of each remote candidate frame (FileRecord subset).
REMOTE_CANDIDATE_COLUMNS = ("path", "source", "file_name", "directory")
# Required columns of the catalog image frame (catalog.load_images shape).
CATALOG_IMAGE_COLUMNS = (
    "id_local",
    "idx_filename",
    "absolute_path",
    "path_from_root",
    "full_path",
)

# Heuristic evaluation order (strongest first), used for the stable
# ``Candidate.heuristics`` tuple and the score-tie ordering of
# candidates: exact filename, then stem, then directory, then EXIF
# capture date, then stable path order (issue #95).
_HEURISTIC_ORDER = ("name", "stem", "directory", "exif_date")

# Edit/copy suffixes stripped from a filename stem for matching
# (issue #95): trailing ``-Edit``, ``-Edit-2``, ``-2`` and repeats like
# ``-Edit-Edit-Edit``, all case-insensitive.
_EDIT_SUFFIX = re.compile(r"-edit(?:-\d+)?$", re.IGNORECASE)
_COPY_SUFFIX = re.compile(r"-\d+$")


class GroupState(enum.Enum):
    """Owner-decision state of a candidate group (data-model.md)."""

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"


class InvalidStateTransitionError(ValueError):
    """A CandidateGroup transition violated the state machine."""


class StagingError(ValueError):
    """Staging a candidate copy failed its preconditions (FR-010)."""


@dataclasses.dataclass(frozen=True)
class Candidate:
    """One remote candidate match for a missing catalog primary.

    Attributes:
        path: Remote file path, as recorded in its source index.
        source: Which remote population the row came from
            (``nas`` | ``donnager``).
        score: Sum of the matched heuristic weights.
        heuristics: Which signals matched, strongest first.
    """

    path: str
    source: str
    score: int
    heuristics: tuple[str, ...]


@dataclasses.dataclass
class CandidateGroup:
    """A missing catalog primary plus its proposed remote candidates.

    Data-model.md ``CandidateGroup`` (parquet:
    ``primary_candidates.parquet``): the group starts ``proposed``; the
    owner records exactly one decision (``confirmed``, ``rejected``, or
    ``unresolved`` — bucket 8, known missing everywhere, terminal);
    ``staged_path`` is set only after confirmation and staging
    (FR-009/FR-010).

    Attributes:
        catalog_full_path: The path Lightroom expects (exact copy target).
        catalog_id_local: The catalog's ``Adobe_images.id_local``.
        candidates: Matched remote candidates, best score first, capped
            to :data:`MAX_CANDIDATES` per group.
        representative_path: Shown in visual review; the best candidate
            (highest score, strongest heuristic on ties, then stable
            path order).
        state: The owner-decision state.
        staged_path: Set only after a confirmed candidate is staged.
        candidate_count: Total matched candidates before the
            :data:`MAX_CANDIDATES` cap; ``None`` means the group was
            built without truncation (then equal to ``len(candidates)``)
            — e.g. groups rebuilt from an older state parquet.
    """

    catalog_full_path: str
    catalog_id_local: int
    candidates: list[Candidate]
    representative_path: str | None
    state: GroupState = GroupState.PROPOSED
    staged_path: str | None = None
    candidate_count: int | None = None


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], label: str) -> None:
    """Raise a clear error when a frame is missing required columns.

    Args:
        frame: The input dataframe to validate.
        columns: Required column names.
        label: Human-readable frame description for the error text.

    Raises:
        ValueError: If any required column is absent.
    """
    absent = [column for column in columns if column not in frame.columns]
    if absent:
        msg = (
            f"{label} is missing required columns: {absent} (expected {list(columns)})"
        )
        raise ValueError(msg)


def _leaf_name(directory: str) -> str:
    """Return the last path component of a POSIX directory string.

    Args:
        directory: Directory path as recorded in an index or catalog.

    Returns:
        The leaf directory name; empty for a root or empty string.
    """
    return directory.rstrip("/").rsplit("/", 1)[-1]


def _capture_date(value: Any) -> Any:
    """Normalize a capture-time cell to a calendar date.

    Args:
        value: A timestamp, ISO string, or null cell.

    Returns:
        The ``datetime.date`` for the value, or None when the cell is
        null or unparseable (the EXIF-date heuristic then never fires).
    """
    if value is None or pd.isna(value):
        return None
    stamp = pd.to_datetime(value, errors="coerce")
    if pd.isna(stamp):
        return None
    return stamp.date()


def find_missing_entries(images: pd.DataFrame) -> pd.DataFrame:
    """Filter catalog image rows whose file is absent on disk.

    Args:
        images: ``catalog.load_images`` output (CATALOG_IMAGE_COLUMNS);
            an optional ``capture_time`` column is passed through.

    Returns:
        Missing-entries frame with MISSING_ENTRY_COLUMNS (plus
        ``capture_time`` when the input carries it), one row per
        catalog entry with no file at ``full_path``.

    """
    _require_columns(images, CATALOG_IMAGE_COLUMNS, "catalog image frame")
    missing = images[
        ~images["full_path"].map(lambda path: pathlib.Path(str(path)).is_file())
    ]
    missing = missing.reset_index(drop=True)
    frame = pd.DataFrame({
        "catalog_full_path": missing["full_path"].map(str),
        "catalog_id_local": missing["id_local"],
        "file_name": missing["idx_filename"],
        "directory": missing["absolute_path"].map(str)
        + missing["path_from_root"].map(str),
    })
    if "capture_time" in images.columns:
        frame["capture_time"] = missing["capture_time"].reset_index(drop=True)
    return frame


def _normalized_stem(file_name: str) -> str:
    """Normalize a filename for stem matching (issue #95).

    Strips the extension, then repeatedly strips trailing edit/copy
    suffixes (``-Edit``, ``-Edit-2``, ``-2``, case-insensitive) so
    edit-chain variants share one stem: ``IMG_4871-Edit-Edit-Edit.tif``,
    ``IMG_4871-Edit-2.tif``, and ``IMG_4871.CR2`` all normalize to
    ``IMG_4871``. Comparison is case-insensitive (photo libraries live
    on case-insensitive filesystems).

    Args:
        file_name: A file name (or path) with its extension.

    Returns:
        The normalized stem, case-folded for comparison.
    """
    stem = pathlib.PurePosixPath(file_name).stem
    while True:
        stripped = _EDIT_SUFFIX.sub("", stem, count=1)
        if stripped == stem:
            stripped = _COPY_SUFFIX.sub("", stem, count=1)
        if stripped == stem:
            return stem.casefold()
        stem = stripped


def _in_scope(record: dict[Any, Any]) -> bool:
    """Check a remote row against the image/raw/movie candidate scope.

    Uses the row's ``extension_class`` cell when present (FileRecord
    indexes carry it), else the taxonomy classification of the path
    suffix. XMP sidecars and other non-image rows are never candidates
    (FR-015, owner scope directive 2027-01-02).

    Args:
        record: A remote candidate frame row.

    Returns:
        True when the row is an image, raw, or movie file.
    """
    extension_class = record.get("extension_class")
    if isinstance(extension_class, str) and extension_class:
        return extension_class.lower() in classify.IN_SCOPE_CLASSES
    name = str(record.get("file_name") or record.get("path") or "")
    extension = pathlib.PurePosixPath(name).suffix.lstrip(".").lower()
    return constants.classify_extension(extension) in classify.IN_SCOPE_CLASSES


def _match(
    entry: dict[Any, Any], record: dict[Any, Any]
) -> tuple[int, tuple[str, ...]]:
    """Score one (missing entry, remote row) pair across the heuristics.

    Args:
        entry: A missing-entries frame row.
        record: A remote candidate frame row.

    Returns:
        ``(score, matched_heuristics)``; score 0 means no match.
    """
    entry_date = _capture_date(entry.get("capture_time"))
    record_date = _capture_date(record.get("capture_time"))
    entry_leaf = _leaf_name(str(entry.get("directory") or ""))
    record_leaf = _leaf_name(str(record.get("directory") or ""))
    entry_name = str(entry.get("file_name") or "")
    record_name = str(record.get("file_name") or "")
    name_matched = bool(entry_name) and entry_name == record_name
    entry_stem = _normalized_stem(entry_name)
    record_stem = _normalized_stem(record_name)
    matched = {
        "name": name_matched,
        # The stem heuristic only fires without an exact-name match, so
        # exact-name candidates always keep their weight-3 score alone.
        "stem": not name_matched and bool(entry_stem) and entry_stem == record_stem,
        "directory": bool(entry_leaf) and entry_leaf == record_leaf,
        "exif_date": entry_date is not None and entry_date == record_date,
    }
    heuristics = tuple(name for name in _HEURISTIC_ORDER if matched[name])
    score = sum(HEURISTIC_WEIGHTS[name] for name in heuristics)
    return score, heuristics


def _candidate_order(candidate: Candidate) -> tuple[int, tuple[int, ...], str]:
    """Order candidates deterministically (issue #95).

    Best score first; on ties the stronger heuristic wins (exact
    filename, then stem, then directory, then EXIF date), then stable
    path order. A representative is therefore never an arbitrary
    same-directory file when a name/stem candidate exists.

    Args:
        candidate: The candidate to sort.

    Returns:
        The sort key.
    """
    return (
        -candidate.score,
        tuple(_HEURISTIC_ORDER.index(name) for name in candidate.heuristics),
        candidate.path,
    )


def group_candidates(
    missing: pd.DataFrame,
    remote_indexes: Iterable[pd.DataFrame],
) -> list[CandidateGroup]:
    """Group remote candidates for catalog-missing primaries (FR-009).

    Each missing entry is matched against the union of the remote
    indexes by exact filename, normalized stem (edit/copy suffixes
    stripped), leaf directory name, and EXIF capture date (calendar-day
    granularity). Rows outside the image/raw/movie scope (XMP
    sidecars, non-image files) are never candidates (FR-015); rows
    matching at least one heuristic become :class:`Candidate` entries
    scored by ``HEURISTIC_WEIGHTS``, best score first with stronger
    heuristics breaking score ties and path order breaking the rest,
    capped to :data:`MAX_CANDIDATES` stored candidates with the full
    total in ``candidate_count``. Every group starts ``proposed`` —
    including groups with no candidates, whose resolution is the
    owner's bucket-8 ``unresolved`` decision (SC-006).

    Args:
        missing: MISSING_ENTRY_COLUMNS frame (``find_missing_entries``
            output shape); an optional ``capture_time`` column enables
            the EXIF-date heuristic.
        remote_indexes: FileRecord-subset frames
            (REMOTE_CANDIDATE_COLUMNS) with optional ``capture_time``
            and ``extension_class`` columns.

    Returns:
        One :class:`CandidateGroup` per missing entry, candidates
        sorted best score first (capped to :data:`MAX_CANDIDATES`),
        ``representative_path`` set to the best candidate (None when
        there is none).

    """
    _require_columns(missing, MISSING_ENTRY_COLUMNS, "missing-entries frame")
    remotes: list[dict[Any, Any]] = []
    for index, frame in enumerate(remote_indexes):
        _require_columns(frame, REMOTE_CANDIDATE_COLUMNS, f"remote index {index}")
        remotes.extend(
            record for record in frame.to_dict("records") if _in_scope(record)
        )

    groups: list[CandidateGroup] = []
    for entry in missing.to_dict("records"):
        best: dict[tuple[str, str], Candidate] = {}
        for record in remotes:
            score, heuristics = _match(entry, record)
            if score == 0:
                continue
            candidate = Candidate(
                path=str(record["path"]),
                source=str(record["source"]),
                score=score,
                heuristics=heuristics,
            )
            key = (candidate.source, candidate.path)
            if key not in best or best[key].score < candidate.score:
                best[key] = candidate
        candidates = sorted(best.values(), key=_candidate_order)
        groups.append(
            CandidateGroup(
                catalog_full_path=str(entry["catalog_full_path"]),
                catalog_id_local=int(entry["catalog_id_local"]),
                candidates=candidates[:MAX_CANDIDATES],
                representative_path=candidates[0].path if candidates else None,
                candidate_count=len(candidates),
            )
        )
    return groups


def _decide(
    group: CandidateGroup, target: GroupState, *, require_candidate: bool = False
) -> None:
    """Apply one owner decision, enforcing the state machine.

    Args:
        group: The group being decided.
        target: The decision state.
        require_candidate: Also require at least one candidate.

    Raises:
        InvalidStateTransitionError: If the group is not ``proposed``
            (decisions start only from proposed; rejected and
            unresolved are terminal) or ``require_candidate`` is set
            and the group has no candidates.
    """
    if group.state is not GroupState.PROPOSED:
        msg = (
            f"group {group.catalog_full_path} cannot move "
            f"{group.state.value} -> {target.value}: decisions only start from proposed "
            "(data-model.md CandidateGroup.state)"
        )
        raise InvalidStateTransitionError(msg)
    if require_candidate and not group.candidates:
        msg = f"group {group.catalog_full_path} has no candidates to confirm"
        raise InvalidStateTransitionError(msg)
    group.state = target


def confirm_group(group: CandidateGroup) -> None:
    """Record the owner's confirmation of a proposed group.

    Args:
        group: The group whose candidate is accepted.

    """
    _decide(group, GroupState.CONFIRMED, require_candidate=True)


def reject_group(group: CandidateGroup) -> None:
    """Record the owner's rejection of a proposed group (no copy).

    Args:
        group: The group being discarded from consideration.

    """
    _decide(group, GroupState.REJECTED)


def mark_unresolved(group: CandidateGroup) -> None:
    """Record the terminal bucket-8 decision: known missing everywhere.

    Args:
        group: The group the owner declares unresolvable (SC-006).

    """
    _decide(group, GroupState.UNRESOLVED)


def stage_group(group: CandidateGroup, source_path: str | None = None) -> str:
    """Copy the accepted candidate to the exact catalog path (FR-010).

    Staging requires an explicit confirmed state — no file is copied
    for proposed, rejected, or unresolved groups — and is a copy, never
    a move: the candidate source is left untouched. On success the
    group's ``staged_path`` records the staged copy.

    Args:
        group: The confirmed group to stage.
        source_path: The accepted candidate to copy; defaults to the
            group's representative. Must be one of the group's
            candidates.

    Returns:
        The staged path (the group's exact ``catalog_full_path``).

    Raises:
        InvalidStateTransitionError: If the group is not confirmed.
        StagingError: If the group is already staged, the source is not
            one of the group's candidates, the source file is missing,
            or a file already exists at the catalog path.
    """
    if group.state is not GroupState.CONFIRMED:
        msg = (
            f"group {group.catalog_full_path} is {group.state.value}; "
            "only a confirmed group may be staged"
        )
        raise InvalidStateTransitionError(msg)
    if group.staged_path is not None:
        msg = (
            f"group {group.catalog_full_path} is already staged at {group.staged_path}"
        )
        raise StagingError(msg)
    chosen = source_path if source_path is not None else group.representative_path
    if chosen is None or chosen not in {
        candidate.path for candidate in group.candidates
    }:
        msg = f"staging source {chosen!r} is not a candidate of group {group.catalog_full_path}"
        raise StagingError(msg)
    source = pathlib.Path(chosen)
    if not source.is_file():
        msg = f"candidate source {chosen} does not exist or is not a file"
        raise StagingError(msg)
    destination = pathlib.Path(group.catalog_full_path)
    if destination.exists():
        msg = (
            f"catalog path {group.catalog_full_path} already exists; "
            "refusing to overwrite (constitution Principle IV)"
        )
        raise StagingError(msg)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    group.staged_path = str(destination)
    return group.staged_path
