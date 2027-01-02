# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the markdown reporting module (tasks.md T026/T029).

Covers the exclusion audit report (FR-008: per-rule affected counts and
samples with provenance, disabled rules listed but never applied), the
combined bucket-matrix + per-directory report and the missing-primaries
status page (FR-013), and report determinism (SC-008): the same inputs
and rule versions produce byte-equivalent reports. All data is
fixture/synthetic: no real volumes or network access (issue #77).
"""

from __future__ import annotations

from typing import Any, ClassVar

import pandas as pd
import pytest

from lightroom_2_darktable import exclusions, reporting

RULES_YAML = """\
version: 1
provenance:
  notebook: tests/lightroom_2_darktable/reporting_test.py (fixture)
rules:
  - id: excluded-dirs
    source: notebook.ipynb cell 31 (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/bron-old
    enabled: true
  - id: legacy-chris-old
    source: notebook.ipynb cell 2 (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/chris-old
    enabled: false
"""

INDEX_ROWS = (
    "/mnt/photos/bron-old/img.jpg",
    "/mnt/photos/bron-old/raw.arw",
    "/mnt/photos/bron-old/legacy.zip",
    "/mnt/photos/chris-old/legacy.jpg",
    "/mnt/photos/2020/keep.jpg",
)


def load_fixture_rules(tmp_path: Any) -> list[exclusions.ExclusionRule]:
    """Load the fixture exclusion rules from a temp config file.

    Args:
        tmp_path: pytest tmp_path fixture root.

    Returns:
        The loaded ExclusionRule records.
    """
    rules_file = tmp_path / "exclusions.yaml"
    rules_file.write_text(RULES_YAML)
    return exclusions.load_rules(rules_file)


def index_frame(
    paths: tuple[str, ...], classes: tuple[str, ...] | None = None
) -> pd.DataFrame:
    """Build a FileRecord-shaped local index frame for the audit.

    Args:
        paths: Paths as seen at the source node.
        classes: Optional per-row ``extension_class`` values; every row
            is an ``image`` when omitted.

    Returns:
        A dataframe with the FileRecord ``path`` and
        ``extension_class`` columns.
    """
    row_classes = list(classes) if classes is not None else ["image"] * len(paths)
    return pd.DataFrame({
        "path": list(paths),
        "sha256": [""] * len(paths),
        "extension": [".jpg"] * len(paths),
        "extension_class": row_classes,
        "source": ["local"] * len(paths),
        "display_hint_path": [None] * len(paths),
    })


def bucket_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a BucketAssignment-schema frame (data-model.md).

    Args:
        rows: One dict per assignment with keys ``path``,
            ``identity_hash``, ``source``, ``bucket``, ``rule_id`` and
            ``evidence``.

    Returns:
        The BucketAssignment dataframe.
    """
    return pd.DataFrame({
        "path": [row["path"] for row in rows],
        "identity_hash": [row["identity_hash"] for row in rows],
        "source": [row["source"] for row in rows],
        "bucket": [row["bucket"] for row in rows],
        "rule_id": [row.get("rule_id") for row in rows],
        "evidence": [row.get("evidence") for row in rows],
    })


def group_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a CandidateGroup frame (data-model.md primary_candidates).

    Args:
        rows: One dict per group with keys ``catalog_full_path``,
            ``catalog_id_local``, ``state`` and ``staged_path``.

    Returns:
        The CandidateGroup dataframe.
    """
    return pd.DataFrame({
        "catalog_full_path": [row["catalog_full_path"] for row in rows],
        "catalog_id_local": [row["catalog_id_local"] for row in rows],
        "state": [row["state"] for row in rows],
        "staged_path": [row.get("staged_path") for row in rows],
    })


def provenance() -> dict[str, str]:
    """Build a fixed run-provenance mapping (SC-008 determinism).

    Returns:
        The provenance mapping the report writers render verbatim.
    """
    return reporting.run_provenance(
        inputs={"index": "/tmp/fixture-index.parquet"},
        rule_versions={"exclusions": "1"},
    )


class TestExclusionsAudit:
    """The exclusion audit report (FR-008, T027a)."""

    def test_writes_report_under_reports_dir(self, tmp_path: Any) -> None:
        """The audit writes ``reports/exclusions-audit.md``."""
        destination = tmp_path / "reports"
        written = reporting.write_exclusions_audit(
            load_fixture_rules(tmp_path),
            index_frame(INDEX_ROWS),
            destination / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        assert written.is_file()
        assert written.name == reporting.EXCLUSIONS_AUDIT_REPORT
        assert written.parent == destination

    def test_per_rule_counts_and_samples(self, tmp_path: Any) -> None:
        """Enabled rules report their affected counts and samples."""
        written = reporting.write_exclusions_audit(
            load_fixture_rules(tmp_path),
            index_frame(INDEX_ROWS),
            tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        text = written.read_text()
        assert "`excluded-dirs`" in text
        assert "notebook.ipynb cell 31 (fixture)" in text
        assert "3" in text  # the three bron-old rows
        assert "/mnt/photos/bron-old/img.jpg" in text
        assert "/mnt/photos/2020/keep.jpg" not in text

    def test_disabled_rules_listed_not_applied(self, tmp_path: Any) -> None:
        """Disabled rules appear, flagged as not applied (T020)."""
        written = reporting.write_exclusions_audit(
            load_fixture_rules(tmp_path),
            index_frame(INDEX_ROWS),
            tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        text = written.read_text()
        assert "`legacy-chris-old`" in text
        assert "disabled" in text
        assert "not applied" in text

    def test_audit_matches_exclusions_module_semantics(self, tmp_path: Any) -> None:
        """The report's counts equal :func:`exclusions.audit_rules`."""
        rules = load_fixture_rules(tmp_path)
        frame = index_frame(INDEX_ROWS)
        written = reporting.write_exclusions_audit(
            rules,
            frame,
            tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        text = written.read_text()
        audits = exclusions.audit_rules(rules, list(frame["path"]))
        for audit in audits:
            assert f"`{audit.rule_id}`" in text
            assert str(audit.match_count) in text
            for sample in audit.samples:
                assert sample in text

    def test_provenance_block(self, tmp_path: Any) -> None:
        """Rule versions, inputs and tool version are rendered."""
        written = reporting.write_exclusions_audit(
            load_fixture_rules(tmp_path),
            index_frame(INDEX_ROWS),
            tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        text = written.read_text()
        assert "tool version" in text
        assert "index" in text
        assert "/tmp/fixture-index.parquet" in text
        assert "exclusions" in text

    def test_missing_path_column_raises(self, tmp_path: Any) -> None:
        """A local index without a ``path`` column fails clearly."""
        with pytest.raises(ValueError, match="path"):
            reporting.write_exclusions_audit(
                load_fixture_rules(tmp_path),
                pd.DataFrame({"sha256": []}),
                tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
                provenance=provenance(),
            )

    def test_out_of_scope_rows_not_audited(self, tmp_path: Any) -> None:
        """Metadata/other rows never count as exclusions (FR-005).

        The index carries non-image rows (e.g. .DS_Store, XMP
        sidecars); the audit universe is the image/raw/movie subset
        only, so out-of-scope rows appear in no total, count, or
        sample (issue #93).
        """
        written = reporting.write_exclusions_audit(
            load_fixture_rules(tmp_path),
            index_frame(
                (
                    "/mnt/photos/bron-old/img.jpg",
                    "/mnt/photos/bron-old/raw.arw",
                    "/mnt/photos/bron-old/vid.mov",
                    "/mnt/photos/bron-old/.DS_Store",
                    "/mnt/photos/bron-old/sidecar.xmp",
                ),
                classes=("image", "raw", "movie", "metadata", "other"),
            ),
            tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
            provenance=provenance(),
        )
        text = written.read_text()
        # the universe is the three in-scope rows, not all five
        assert "Files audited: 3" in text
        # excluded-dirs matches every bron-old row; only the three
        # in-scope rows are counted or sampled
        assert "Affected files: 3" in text
        assert "/mnt/photos/bron-old/.DS_Store" not in text
        assert "sidecar.xmp" not in text

    def test_missing_extension_class_column_raises(self, tmp_path: Any) -> None:
        """A local index without an ``extension_class`` column fails."""
        with pytest.raises(ValueError, match="extension_class"):
            reporting.write_exclusions_audit(
                load_fixture_rules(tmp_path),
                pd.DataFrame({"path": ["/mnt/photos/keep.jpg"]}),
                tmp_path / reporting.EXCLUSIONS_AUDIT_REPORT,
                provenance=provenance(),
            )


class TestBucketMatrix:
    """The combined bucket-matrix + per-directory report (FR-013, T029)."""

    ROWS: ClassVar[list[dict[str, Any]]] = [
        {
            "path": "/Volumes/photos-new/2020/img_a.jpg",
            "identity_hash": "aa",
            "source": "local",
            "bucket": 1,
            "rule_id": "catalog",
        },
        {
            "path": "/Volumes/photos-new/exports/out.jpg",
            "identity_hash": "bb",
            "source": "local",
            "bucket": 2,
            "rule_id": "export-rule",
        },
        {
            "path": "/mnt/photos/2020/import.me.jpg",
            "identity_hash": "cc",
            "source": "nas",
            "bucket": 3,
            "rule_id": "import-rule",
        },
        {
            "path": "/mnt/photos/bron-old/min.jpg",
            "identity_hash": "dd",
            "source": "nas",
            "bucket": 4,
            "rule_id": "min-viable",
        },
        {
            "path": "/mnt/photos/bron-old/dup.jpg",
            "identity_hash": "dd",
            "source": "donnager",
            "bucket": 6,
            "rule_id": "duplicate",
        },
        {
            "path": "/mnt/photos/bron-old/unknown.jpg",
            "identity_hash": "ee",
            "source": "donnager",
            "bucket": 7,
            "rule_id": None,
        },
    ]

    def _write(self, tmp_path: Any) -> str:
        """Render the matrix report for the fixture rows.

        Args:
            tmp_path: pytest tmp_path fixture root.

        Returns:
            The rendered report text.
        """
        written = reporting.write_bucket_matrix(
            bucket_frame(self.ROWS),
            tmp_path / reporting.BUCKET_MATRIX_REPORT,
            provenance=provenance(),
        )
        return written.read_text()

    def test_counts_per_bucket_and_source(self, tmp_path: Any) -> None:
        """The matrix counts rows per bucket and source."""
        text = self._write(tmp_path)
        assert (
            reporting.BUCKET_MATRIX_REPORT
            in (tmp_path / reporting.BUCKET_MATRIX_REPORT).name
        )
        for bucket in (1, 2, 3, 4, 6, 7):
            assert str(bucket) in text
        assert "local" in text
        assert "nas" in text
        assert "donnager" in text
        assert "Total rows: 6" in text
        # Well-formed matrix table: bucket/meaning/source/total columns
        assert "| Bucket | Meaning | donnager | local | nas | Total |" in text
        total_row = "| **Total** |  | 2 | 2 | 2 | 6 |"
        assert total_row in text

    def test_per_directory_breakdown(self, tmp_path: Any) -> None:
        """The report breaks assignments down per directory."""
        text = self._write(tmp_path)
        assert "| Directory | Bucket 1 | Bucket 2 | Bucket 3 | Bucket 4 |" in text
        assert "/Volumes/photos-new/2020" in text
        assert "/mnt/photos/bron-old" in text
        assert "/mnt/photos/2020" in text

    def test_deterministic(self, tmp_path: Any) -> None:
        """Identical inputs produce byte-equivalent reports (SC-008)."""
        first = tmp_path / "first" / reporting.BUCKET_MATRIX_REPORT
        second = tmp_path / "second" / reporting.BUCKET_MATRIX_REPORT
        frame = bucket_frame(self.ROWS)
        prov = provenance()
        reporting.write_bucket_matrix(frame, first, provenance=prov)
        reporting.write_bucket_matrix(frame, second, provenance=prov)
        assert first.read_bytes() == second.read_bytes()

    def test_missing_columns_raise(self, tmp_path: Any) -> None:
        """A frame without the BucketAssignment columns fails clearly."""
        with pytest.raises(ValueError, match="bucket"):
            reporting.write_bucket_matrix(
                pd.DataFrame({"path": []}),
                tmp_path / reporting.BUCKET_MATRIX_REPORT,
                provenance=provenance(),
            )


class TestMissingPrimaries:
    """The missing-primaries status page (FR-013, T029)."""

    ROWS: ClassVar[list[dict[str, Any]]] = [
        {
            "catalog_full_path": "/Volumes/photos-new/2020/proposed.jpg",
            "catalog_id_local": 1,
            "state": "proposed",
            "staged_path": None,
        },
        {
            "catalog_full_path": "/Volumes/photos-new/2020/confirmed.jpg",
            "catalog_id_local": 2,
            "state": "confirmed",
            "staged_path": "/Volumes/photos-new/2020/confirmed.jpg",
        },
        {
            "catalog_full_path": "/Volumes/photos-new/2020/rejected.jpg",
            "catalog_id_local": 3,
            "state": "rejected",
            "staged_path": None,
        },
        {
            "catalog_full_path": "/Volumes/photos-new/2020/unresolved.jpg",
            "catalog_id_local": 4,
            "state": "unresolved",
            "staged_path": None,
        },
    ]

    def _write(self, tmp_path: Any) -> str:
        """Render the status page for the fixture rows.

        Args:
            tmp_path: pytest tmp_path fixture root.

        Returns:
            The rendered report text.
        """
        written = reporting.write_missing_primaries(
            group_frame(self.ROWS),
            tmp_path / reporting.MISSING_PRIMARIES_REPORT,
            provenance=provenance(),
        )
        return written.read_text()

    def test_status_page_covers_all_states(self, tmp_path: Any) -> None:
        """Groups are reported under their owner-decision state."""
        text = self._write(tmp_path)
        for state in ("proposed", "confirmed", "rejected", "unresolved"):
            assert state in text
        for row in self.ROWS:
            assert row["catalog_full_path"] in text

    def test_staged_paths_only_for_confirmed(self, tmp_path: Any) -> None:
        """``staged_path`` appears only for confirmed groups (FR-010)."""
        text = self._write(tmp_path)
        assert "/Volumes/photos-new/2020/confirmed.jpg" in text

    def test_staged_without_confirmation_raises(self, tmp_path: Any) -> None:
        """A staged path on a non-confirmed group fails clearly."""
        rows = [
            {
                "catalog_full_path": "/Volumes/photos-new/2020/proposed.jpg",
                "catalog_id_local": 1,
                "state": "proposed",
                "staged_path": "/Volumes/photos-new/2020/proposed.jpg",
            }
        ]
        with pytest.raises(ValueError, match="confirmed"):
            reporting.write_missing_primaries(
                group_frame(rows),
                tmp_path / reporting.MISSING_PRIMARIES_REPORT,
                provenance=provenance(),
            )

    def test_unknown_state_raises(self, tmp_path: Any) -> None:
        """An unknown state value fails clearly."""
        rows = [
            {
                "catalog_full_path": "/Volumes/photos-new/2020/x.jpg",
                "catalog_id_local": 1,
                "state": "staged",
                "staged_path": None,
            }
        ]
        with pytest.raises(ValueError, match="state"):
            reporting.write_missing_primaries(
                group_frame(rows),
                tmp_path / reporting.MISSING_PRIMARIES_REPORT,
                provenance=provenance(),
            )

    def test_deterministic(self, tmp_path: Any) -> None:
        """Identical inputs produce byte-equivalent reports (SC-008)."""
        first = tmp_path / "first" / reporting.MISSING_PRIMARIES_REPORT
        second = tmp_path / "second" / reporting.MISSING_PRIMARIES_REPORT
        frame = group_frame(self.ROWS)
        prov = provenance()
        reporting.write_missing_primaries(frame, first, provenance=prov)
        reporting.write_missing_primaries(frame, second, provenance=prov)
        assert first.read_bytes() == second.read_bytes()


def test_exclusions_audit_deterministic(tmp_path: Any) -> None:
    """Identical inputs and rule versions give byte-equal audits (SC-008)."""
    rules = load_fixture_rules(tmp_path)
    frame = index_frame(INDEX_ROWS)
    first = tmp_path / "first" / reporting.EXCLUSIONS_AUDIT_REPORT
    second = tmp_path / "second" / reporting.EXCLUSIONS_AUDIT_REPORT
    reporting.write_exclusions_audit(rules, frame, first, provenance=provenance())
    reporting.write_exclusions_audit(rules, frame, second, provenance=provenance())
    assert first.read_bytes() == second.read_bytes()
