# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Markdown report writers for the qualification report pack (T027a/T029).

Renders the markdown half of data-model.md ``QualificationReport``
(FR-013): the exclusion audit (``reports/exclusions-audit.md``), the
combined bucket-matrix + per-directory report
(``reports/bucket-matrix.md``), and the missing-primaries status page
(``reports/missing-primaries.md``). Reports are pure renderers over
dataframe inputs — exclusion audits come from
:func:`exclusions.audit_rules` over a local index frame; the matrix
consumes a BucketAssignment-schema frame; the status page consumes a
CandidateGroup-schema frame — so the CLI wiring (a separate integration
issue) stays a thin adapter over this API. Parquet intermediates stay
in the XDG data dir; only these markdown reports are committed under
``reports/``.

Everything is deterministic (SC-008): identical inputs and rule
versions produce byte-equivalent reports, ordering is always explicit,
and no timestamps appear anywhere outside the caller-supplied run
provenance block (:func:`run_provenance` records the tool version,
inputs, and rule versions).
"""

from __future__ import annotations

import posixpath
import typing

import pandas as pd

from lightroom_2_darktable import exclusions
from lightroom_2_darktable.__about__ import __version__
from lightroom_2_darktable.primaries import GroupState

if typing.TYPE_CHECKING:
    import pathlib
    from collections.abc import Iterable, Mapping

EXCLUSIONS_AUDIT_REPORT = "exclusions-audit.md"
BUCKET_MATRIX_REPORT = "bucket-matrix.md"
MISSING_PRIMARIES_REPORT = "missing-primaries.md"

# Required columns of the BucketAssignment frame (data-model.md).
BUCKET_ASSIGNMENT_COLUMNS = (
    "path",
    "identity_hash",
    "source",
    "bucket",
    "rule_id",
    "evidence",
)
# Required columns of the CandidateGroup frame (data-model.md); the
# ``representative_path`` and ``candidates`` columns are optional.
CANDIDATE_GROUP_COLUMNS = (
    "catalog_full_path",
    "catalog_id_local",
    "state",
    "staged_path",
)
# Required columns of the local index frame audited for exclusions; the
# ``extension_class`` column scopes the audit to the image/movie
# universe (FR-005), so wrong-shape frames fail clearly instead of
# auditing out-of-scope rows.
INDEX_PATH_COLUMNS = ("path", "extension_class")
# The audited universe (FR-005 owner scope directive): exclusion rules
# only ever target in-scope content, so metadata/other rows (e.g.
# ``.DS_Store``, XMP sidecars — FR-015) are dropped before counting.
AUDIT_SCOPE_CLASSES = frozenset({"image", "raw", "movie"})

MIN_BUCKET = 1
MAX_BUCKET = 8

# Bucket meanings (spec 002 US2), rendered beside the matrix counts.
BUCKET_MEANINGS: dict[int, str] = {
    1: "Correctly in consolidated Lightroom",
    2: "Correctly on disk, not in Lightroom (exported)",
    3: "Incorrectly on disk, not in Lightroom (needs import)",
    4: "Not on disk, should come to photos-new (minimum viable set)",
    5: "Not on disk, marked discard",
    6: "Not on disk, duplicate",
    7: "Unknown",
    8: "Known missing everywhere",
}

# Owner-decision states (data-model.md CandidateGroup.state), in the
# order the status page renders them; only a confirmed group may carry
# a staged path (FR-010).
_GROUP_STATE_ORDER: tuple[GroupState, ...] = (
    GroupState.PROPOSED,
    GroupState.CONFIRMED,
    GroupState.REJECTED,
    GroupState.UNRESOLVED,
)


def run_provenance(
    inputs: Mapping[str, str] | None = None,
    rule_versions: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the run-provenance mapping rendered into every report.

    The provenance block is the only report content allowed to vary
    between runs; callers pass it in so reports stay byte-equivalent
    for identical inputs and rule versions (SC-008).

    Args:
        inputs: Mapping of input name to the path it was read from.
        rule_versions: Mapping of rule/config name to its version.

    Returns:
        A string-to-string provenance mapping (tool version included).
    """
    provenance = {"tool version": __version__}
    for name, value in sorted((inputs or {}).items()):
        provenance[f"input {name}"] = str(value)
    for name, value in sorted((rule_versions or {}).items()):
        provenance[f"rule version {name}"] = str(value)
    return provenance


def write_exclusions_audit(
    rules: list[exclusions.ExclusionRule],
    index: pd.DataFrame,
    destination: pathlib.Path,
    *,
    provenance: Mapping[str, str],
) -> pathlib.Path:
    """Write the exclusion audit report (FR-008, T027a).

    Args:
        rules: Loaded ExclusionRule records.
        index: Local index frame (FileRecord shape); only in-scope
            image/raw/movie rows (``extension_class``, FR-005) are
            audited — metadata/other rows are never exclusion
            candidates.
        destination: Report path (conventionally ``reports/``).
        provenance: Run provenance (e.g. :func:`run_provenance` output).

    Returns:
        Path of the written ``exclusions-audit.md``.
    """
    _require_columns(index, INDEX_PATH_COLUMNS, "local index frame")
    scoped = index[index["extension_class"].isin(AUDIT_SCOPE_CLASSES)]
    paths = [str(path) for path in scoped["path"].tolist()]
    audits = exclusions.audit_rules(rules, paths)
    lines = [
        "# Exclusions audit",
        "",
        "Per-rule affected counts and samples for the declarative",
        "exclusion rules (FR-008). Disabled rules are listed but never",
        "applied (data-model.md ExclusionRule.enabled). Only in-scope",
        "image/raw/movie rows are audited (FR-005); metadata and other",
        "rows (e.g. .DS_Store) are never exclusion candidates.",
        "",
    ]
    lines.extend(_provenance_block(provenance))
    lines.extend([
        "## Summary",
        "",
        f"- Files audited: {len(paths)} (in-scope image/raw/movie rows)",
        f"- Rules: {len(rules)} ({sum(1 for rule in rules if rule.enabled)} enabled,"
        f" {sum(1 for rule in rules if not rule.enabled)} disabled)",
        "",
        "## Rules",
        "",
    ])
    for audit in audits:
        lines.extend(_render_rule_audit(audit))
    return _write_report(destination, lines)


def write_bucket_matrix(
    assignments: pd.DataFrame,
    destination: pathlib.Path,
    *,
    provenance: Mapping[str, str],
) -> pathlib.Path:
    """Write the combined bucket-matrix + per-directory report (T029).

    Args:
        assignments: BucketAssignment-schema frame
            (BUCKET_ASSIGNMENT_COLUMNS; data-model.md ``buckets.parquet``
            shape).
        destination: Report path (conventionally ``reports/``).
        provenance: Run provenance (e.g. :func:`run_provenance` output).

    Returns:
        Path of the written ``bucket-matrix.md``.

    Raises:
        ValueError: If required columns are missing or a bucket is
            outside 1-8.
    """
    _require_columns(assignments, BUCKET_ASSIGNMENT_COLUMNS, "bucket assignment frame")
    rows = assignments.to_dict("records")
    for row in rows:
        bucket = row["bucket"]
        if bucket is None or pd.isna(bucket) or int(bucket) not in BUCKET_MEANINGS:
            msg = f"bucket assignment has invalid bucket {bucket!r}: expected 1-8"
            raise ValueError(msg)
    sources = sorted({str(row["source"]) for row in rows})
    buckets = list(range(MIN_BUCKET, MAX_BUCKET + 1))
    lines = [
        "# Bucket matrix",
        "",
        "Counts per bucket and source for the known-file universe",
        "(FR-013), plus a per-directory breakdown. Buckets follow",
        "spec 002 US2.",
        "",
    ]
    lines.extend(_provenance_block(provenance))
    lines.extend(["## Summary", "", f"- Total rows: {len(rows)}", ""])
    header_cells = ["Bucket", "Meaning", *sources, "Total"]
    lines.extend(("| " + " | ".join(header_cells) + " |", "| " + " | ".join(["---"] * len(header_cells)) + " |"))
    matrix: dict[tuple[int, str], int] = {}
    for row in rows:
        key = (int(row["bucket"]), str(row["source"]))
        matrix[key] = matrix.get(key, 0) + 1
    for bucket in buckets:
        cells = [str(matrix.get((bucket, source), 0)) for source in sources]
        lines.append(
            "| "
            + " | ".join(
                [str(bucket), BUCKET_MEANINGS[bucket], *cells, str(sum(int(c) for c in cells))]
            )
            + " |"
        )
    row_totals = [
        str(sum(matrix.get((bucket, source), 0) for bucket in buckets))
        for source in sources
    ]
    lines.extend(("| " + " | ".join(["**Total**", "", *row_totals, str(sum(int(c) for c in row_totals))]) + " |", ""))
    lines.extend(_per_directory_breakdown(rows, buckets))
    return _write_report(destination, lines)


def write_missing_primaries(
    groups: pd.DataFrame,
    destination: pathlib.Path,
    *,
    provenance: Mapping[str, str],
) -> pathlib.Path:
    """Write the missing-primaries status page (FR-013, T029).

    Args:
        groups: CandidateGroup-schema frame (CANDIDATE_GROUP_COLUMNS;
            data-model.md ``primary_candidates.parquet`` shape). A
            ``representative_path`` column is shown when present.
        destination: Report path (conventionally ``reports/``).
        provenance: Run provenance (e.g. :func:`run_provenance` output).

    Returns:
        Path of the written ``missing-primaries.md``.

    Raises:
        ValueError: If required columns are missing, a state is not a
            CandidateGroup state, or a staged path appears on a group
            that is not confirmed (FR-010).
    """
    _require_columns(groups, CANDIDATE_GROUP_COLUMNS, "candidate group frame")
    rows = groups.to_dict("records")
    for row in rows:
        state = _group_state(row["state"])
        if _is_present(row["staged_path"]) and state is not GroupState.CONFIRMED:
            msg = (
                f"group {row['catalog_full_path']} is {state.value} but has a"
                " staged path; only a confirmed group may be staged (FR-010)"
            )
            raise ValueError(msg)
    lines = [
        "# Missing primaries",
        "",
        "Owner-decision status for catalog-missing Lightroom primaries",
        "(FR-009/FR-010). States follow data-model.md CandidateGroup:",
        "``proposed -> confirmed | rejected | unresolved`` (bucket 8).",
        "",
    ]
    lines.extend(_provenance_block(provenance))
    lines.extend(["## Summary", ""])
    by_state = _partition_groups(rows)
    lines.extend(("| State | Groups |", "| --- | --- |"))
    lines.extend(f"| {state.value} | {len(by_state[state])} |" for state in _GROUP_STATE_ORDER)
    lines.append("")
    for state in _GROUP_STATE_ORDER:
        lines.extend(_render_group_section(state, by_state[state], groups.columns))
    return _write_report(destination, lines)


# --- Rendering helpers ---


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


def _is_present(value: typing.Any) -> bool:
    """Whether a dataframe cell holds a real (non-null, non-NaN) value.

    Args:
        value: The cell to test.

    Returns:
        False for None/NaN/NA cells, True otherwise.
    """
    if value is None:
        return False
    return not bool(pd.isna(value))


def _provenance_block(provenance: Mapping[str, str]) -> list[str]:
    """Render the run provenance as a sorted key/value table.

    Args:
        provenance: Caller-supplied provenance mapping.

    Returns:
        Markdown lines for the provenance section.
    """
    lines = ["## Run provenance", "", "| Key | Value |", "| --- | --- |"]
    lines.extend(f"| {key} | {provenance[key]} |" for key in sorted(provenance))
    lines.append("")
    return lines


def _render_rule_audit(audit: exclusions.RuleAudit) -> list[str]:
    """Render one rule's audit section.

    Args:
        audit: The per-rule audit row.

    Returns:
        Markdown lines for the rule section.
    """
    status = "enabled" if audit.enabled else "disabled (reported, not applied)"
    count_label = "Affected files" if audit.enabled else "Would affect"
    lines = [
        f"### `{audit.rule_id}`",
        "",
        f"- Status: {status}",
        f"- Source: {audit.source}",
        f"- {count_label}: {audit.match_count}",
        "",
    ]
    if audit.samples:
        lines.extend(("Samples:", ""))
        lines.extend(f"- `{sample}`" for sample in audit.samples)
    else:
        lines.append("No matching files.")
    lines.append("")
    return lines


def _per_directory_breakdown(
    rows: list[dict[typing.Any, typing.Any]], buckets: list[int]
) -> list[str]:
    """Render the per-directory section of the bucket-matrix report.

    Rows without a path (e.g. catalog-only references) are counted in
    the matrix only and noted here.

    Args:
        rows: BucketAssignment records.
        buckets: The bucket columns to render, in order.

    Returns:
        Markdown lines for the per-directory section.
    """
    directories: dict[str, dict[int, int]] = {}
    unpathed = 0
    for row in rows:
        path = row["path"]
        if not _is_present(path) or not str(path):
            unpathed += 1
            continue
        directory = posixpath.dirname(str(path))
        counts = directories.setdefault(directory, dict.fromkeys(buckets, 0))
        counts[int(row["bucket"])] += 1
    lines = ["## Per-directory breakdown", ""]
    if unpathed:
        lines.extend((f"Rows without a path ({unpathed}) are counted in the matrix only.", ""))
    present_buckets = [
        bucket
        for bucket in buckets
        if any(counts.get(bucket) for counts in directories.values())
    ]
    header_cells = ["Directory"] + [f"Bucket {b}" for b in present_buckets] + ["Total"]
    lines.extend(("| " + " | ".join(header_cells) + " |", "| " + " | ".join(["---"] * len(header_cells)) + " |"))
    for directory in sorted(directories):
        counts = directories[directory]
        cells = [str(counts.get(bucket, 0)) for bucket in present_buckets]
        lines.append(
            "| "
            + " | ".join([directory, *cells, str(sum(int(c) for c in cells))])
            + " |"
        )
    lines.append("")
    return lines


def _group_state(value: typing.Any) -> GroupState:
    """Resolve a CandidateGroup state cell to a GroupState.

    Args:
        value: The state cell from a CandidateGroup frame.

    Returns:
        The matching GroupState.

    Raises:
        ValueError: If the cell is not a CandidateGroup state.
    """
    try:
        return GroupState(value)
    except ValueError:
        states = ", ".join(state.value for state in _GROUP_STATE_ORDER)
        msg = (
            f"candidate group state {value!r} is not a CandidateGroup state ({states})"
        )
        raise ValueError(msg) from None


def _partition_groups(
    rows: list[dict[typing.Any, typing.Any]],
) -> dict[GroupState, list[dict[typing.Any, typing.Any]]]:
    """Split CandidateGroup records by state, deterministically ordered.

    Args:
        rows: CandidateGroup records.

    Returns:
        A mapping of state to its records, each sorted by catalog path.
    """
    by_state: dict[GroupState, list[dict[typing.Any, typing.Any]]] = {
        state: [] for state in _GROUP_STATE_ORDER
    }
    for row in rows:
        by_state[_group_state(row["state"])].append(row)
    for state_rows in by_state.values():
        state_rows.sort(key=lambda group: str(group["catalog_full_path"]))
    return by_state


def _render_group_section(
    state: GroupState,
    rows: list[dict[typing.Any, typing.Any]],
    columns: pd.Index,
) -> list[str]:
    """Render one state's section of the missing-primaries page.

    Args:
        state: The owner-decision state being rendered.
        rows: The state's CandidateGroup records.
        columns: The input frame's columns (optional columns are
            rendered only when present).

    Returns:
        Markdown lines for the state section.
    """
    labels = {
        GroupState.PROPOSED: "Proposed (pending owner review)",
        GroupState.CONFIRMED: "Confirmed (staged)",
        GroupState.REJECTED: "Rejected",
        GroupState.UNRESOLVED: "Unresolved (bucket 8, terminal)",
    }
    lines = [f"## {labels[state]}", ""]
    if not rows:
        lines.extend(("No groups.", ""))
        return lines
    if state is GroupState.CONFIRMED:
        lines.extend(("| Catalog path | Catalog id | Staged path |", "| --- | --- | --- |"))
    elif "representative_path" in columns:
        lines.extend(("| Catalog path | Catalog id | Representative |", "| --- | --- | --- |"))
    else:
        lines.extend(("| Catalog path | Catalog id |", "| --- | --- |"))
    for row in rows:
        path = str(row["catalog_full_path"])
        identifier = str(row["catalog_id_local"])
        if state is GroupState.CONFIRMED:
            lines.append(f"| {path} | {identifier} | {row['staged_path']} |")
        elif "representative_path" in columns:
            lines.append(f"| {path} | {identifier} | {row['representative_path']} |")
        else:
            lines.append(f"| {path} | {identifier} |")
    lines.append("")
    return lines


def _write_report(destination: pathlib.Path, lines: Iterable[str]) -> pathlib.Path:
    """Write report lines to their destination, creating parents.

    Args:
        destination: Report path (conventionally under ``reports/``).
        lines: The rendered markdown lines.

    Returns:
        The path of the written report.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    return destination
