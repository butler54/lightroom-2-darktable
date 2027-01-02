# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the bucket-2/3 rule engine with approval gate (tasks.md T016).

Covers the owner-approval gate (FR-004: a draft rule with
``approved_by: null`` assigns nothing and fails closed), the
export → import → default precedence (data-model.md Bucket23Rule),
deterministic reclassification on unchanged inputs and rules
(SC-008), the version-bump-on-edit requirement, and malformed-config
errors that name the file, rule, and field. All rule data is
fixture/synthetic: the production ``config/bucket23.yaml`` is an
owner-approval local task and is intentionally NOT created here.
"""

from __future__ import annotations

import typing

import pytest
import yaml

from lightroom_2_darktable import bucket23

if typing.TYPE_CHECKING:
    import pathlib

DRAFT_RULES = """\
version: 1
approved_by: null
provenance:
  notebook: tests/lightroom_2_darktable/bucket23_test.py (fixture)
  research: specs/002-consolidate-known-good-state/research.md (R8)
export_rules:
  - id: staging-exports
    matcher:
      path_prefixes:
        - /mnt/photos/2026-staging
      extensions: [tif]
  - id: scan-exports
    matcher:
      path_prefixes:
        - /mnt/photos/scans
import_rules:
  - id: sync-imports
    matcher:
      path_prefixes:
        - /mnt/photos/sync
  - id: raw-imports
    matcher:
      extensions: [arw, cr2]
default: bucket3
"""

APPROVED_RULES = """\
version: 2
approved_by: chris@thebutlers.me
provenance:
  notebook: tests/lightroom_2_darktable/bucket23_test.py (fixture)
  research: specs/002-consolidate-known-good-state/research.md (R8)
export_rules:
  - id: staging-exports
    matcher:
      path_prefixes:
        - /mnt/photos/2026-staging
      extensions: [tif]
  - id: scan-exports
    matcher:
      path_prefixes:
        - /mnt/photos/scans
import_rules:
  - id: sync-imports
    matcher:
      path_prefixes:
        - /mnt/photos/sync
  - id: raw-imports
    matcher:
      extensions: [arw, cr2]
default: bucket3
"""

CHANGED_RULES = """\
version: 3
approved_by: chris@thebutlers.me
provenance:
  notebook: tests/lightroom_2_darktable/bucket23_test.py (fixture)
  research: specs/002-consolidate-known-good-state/research.md (R8)
export_rules:
  - id: staging-exports
    matcher:
      path_prefixes:
        - /mnt/photos/2026-staging
      extensions: [tif]
import_rules:
  - id: scan-imports
    matcher:
      path_prefixes:
        - /mnt/photos/scans
  - id: sync-imports
    matcher:
      path_prefixes:
        - /mnt/photos/sync
  - id: raw-imports
    matcher:
      extensions: [arw, cr2]
default: unknown
"""

SYNTHETIC_PATHS = (
    "/mnt/photos/2026-staging/staged.jpg",
    "/mnt/photos/2020/export.tif",
    # matches an export prefix AND an import extension: export wins
    "/mnt/photos/2026-staging/raw.arw",
    "/mnt/photos/scans/scan.jpg",
    "/mnt/photos/sync/synced.jpg",
    "/mnt/photos/2020/import.cr2",
    # unmatched: falls to the owner-chosen default
    "/mnt/photos/2020/keep.jpg",
)


def _write_rule(tmp_path: pathlib.Path, text: str, name: str = "bucket23.yaml") -> None:
    """Write a fixture rule file into a temp directory.

    Args:
        tmp_path: pytest temporary directory.
        text: The rule file content.
        name: The file name to write.
    """
    (tmp_path / name).write_text(text, encoding="utf-8")


def _load(
    tmp_path: pathlib.Path, text: str, name: str = "bucket23.yaml"
) -> bucket23.Bucket23Rule:
    """Write and load a fixture rule file.

    Args:
        tmp_path: pytest temporary directory.
        text: The rule file content.
        name: The file name to write.

    Returns:
        The loaded Bucket23Rule.
    """
    _write_rule(tmp_path, text, name)
    return bucket23.load_bucket23_rule(tmp_path / name)


def _by_path(
    result: bucket23.Bucket23Result,
) -> dict[str, tuple[int | None, str | None]]:
    """Index a result's assignments by path as (bucket, rule_id) pairs.

    Args:
        result: An apply_rule result.

    Returns:
        Mapping of path to (bucket, rule_id).
    """
    return {
        assignment.path: (assignment.bucket, assignment.rule_id)
        for assignment in result.assignments
    }


@pytest.fixture
def draft_rule(tmp_path: pathlib.Path) -> bucket23.Bucket23Rule:
    """A draft (unapproved) rule: approved_by is null.

    Args:
        tmp_path: pytest temporary directory.

    Returns:
        The loaded draft rule.
    """
    return _load(tmp_path, DRAFT_RULES)


@pytest.fixture
def approved_rule(tmp_path: pathlib.Path) -> bucket23.Bucket23Rule:
    """An owner-approved rule.

    Args:
        tmp_path: pytest temporary directory.

    Returns:
        The loaded approved rule.
    """
    return _load(tmp_path, APPROVED_RULES)


def test_load_rule_honors_fields(approved_rule: bucket23.Bucket23Rule) -> None:
    assert approved_rule.version == 2
    assert approved_rule.approved_by == "chris@thebutlers.me"
    assert approved_rule.approved is True
    assert approved_rule.default == "bucket3"
    assert approved_rule.provenance["research"].startswith("specs/002")

    assert [entry.id for entry in approved_rule.export_rules] == [
        "staging-exports",
        "scan-exports",
    ]
    assert [entry.id for entry in approved_rule.import_rules] == [
        "sync-imports",
        "raw-imports",
    ]

    staging = approved_rule.export_rules[0]
    # path prefixes are normalized to directory form (no false prefix hits)
    assert staging.matcher.path_prefixes == ("/mnt/photos/2026-staging/",)
    assert staging.matcher.extensions == frozenset({"tif"})

    raw_imports = approved_rule.import_rules[1]
    assert raw_imports.matcher.extensions == frozenset({"arw", "cr2"})


def test_draft_rule_fails_closed(draft_rule: bucket23.Bucket23Rule) -> None:
    """FR-004: a draft rule assigns nothing — no bucket 2/3 at all."""
    assert draft_rule.approved_by is None
    assert draft_rule.approved is False

    result = bucket23.apply_rule(draft_rule, SYNTHETIC_PATHS)

    assert result.blocked is True
    assert result.approved_by is None
    assert result.version == draft_rule.version
    # assigns nothing: files stay unclassified rather than misassigned
    assert result.assignments == ()


def test_approved_rule_applies_export_import_default(
    approved_rule: bucket23.Bucket23Rule,
) -> None:
    """Precedence: export_rules, then import_rules, then default."""
    result = bucket23.apply_rule(approved_rule, SYNTHETIC_PATHS)

    assert result.blocked is False
    assert result.approved_by == "chris@thebutlers.me"
    assert result.version == 2
    # one decision per path, in input order (SC-008)
    assert [assignment.path for assignment in result.assignments] == list(
        SYNTHETIC_PATHS
    )

    assert _by_path(result) == {
        "/mnt/photos/2026-staging/staged.jpg": (2, "staging-exports"),
        "/mnt/photos/2020/export.tif": (2, "staging-exports"),
        # export wins over a matching import extension
        "/mnt/photos/2026-staging/raw.arw": (2, "staging-exports"),
        "/mnt/photos/scans/scan.jpg": (2, "scan-exports"),
        "/mnt/photos/sync/synced.jpg": (3, "sync-imports"),
        "/mnt/photos/2020/import.cr2": (3, "raw-imports"),
        # unmatched falls to the owner-chosen default, citing it as evidence
        "/mnt/photos/2020/keep.jpg": (3, "default"),
    }


def test_default_unknown_leaves_unmatched_unclassified(
    tmp_path: pathlib.Path,
) -> None:
    """default: unknown keeps unmatched files unclassified, not misassigned."""
    text = APPROVED_RULES.replace("default: bucket3", "default: unknown")
    rule = _load(tmp_path, text, name="unknown-default.yaml")

    result = bucket23.apply_rule(rule, ["/mnt/photos/2020/keep.jpg"])

    assert result.blocked is False
    assert _by_path(result) == {"/mnt/photos/2020/keep.jpg": (None, "default")}


GLOB_SPLIT_RULES = """\
version: 1
approved_by: chris@thebutlers.me
provenance:
  notebook: tests/lightroom_2_darktable/bucket23_test.py (fixture)
  research: specs/002-consolidate-known-good-state/research.md (R8)
export_rules:
  - id: mohonk-jpg-exports
    matcher:
      path_globs:
        - /mnt/photos/mohonk/*.jpg
  - id: storm-king-jpg-exports
    matcher:
      path_globs:
        - /mnt/photos/storm-king/*.jpg
import_rules:
  - id: mohonk-heic-originals
    matcher:
      path_globs:
        - /mnt/photos/mohonk/*.HEIC
  - id: storm-king-dng-originals
    matcher:
      path_globs:
        - /mnt/photos/storm-king/*.dng
default: unknown
"""

GLOB_SPLIT_PATHS = (
    "/mnt/photos/mohonk/IMG_0001.HEIC",
    "/mnt/photos/mohonk/IMG_0001.jpg",
    "/mnt/photos/storm-king/dsc_0001.dng",
    "/mnt/photos/storm-king/dsc_0001.jpg",
)


def test_glob_rules_split_originals_from_exports(tmp_path: pathlib.Path) -> None:
    """path_globs express the owner's mohonk/storm-king split (issue #94).

    One directory holds both originals and exports; glob rules assign
    the ``.HEIC``/``.dng`` originals to bucket 3 while the ``.jpg``
    exports in the same directories land in bucket 2 — no code tables.
    """
    rule = _load(tmp_path, GLOB_SPLIT_RULES, name="glob-split.yaml")

    assert [entry.matcher.path_globs for entry in rule.export_rules] == [
        ("/mnt/photos/mohonk/*.jpg",),
        ("/mnt/photos/storm-king/*.jpg",),
    ]
    assert [entry.matcher.path_globs for entry in rule.import_rules] == [
        ("/mnt/photos/mohonk/*.HEIC",),
        ("/mnt/photos/storm-king/*.dng",),
    ]

    result = bucket23.apply_rule(rule, GLOB_SPLIT_PATHS)

    assert result.blocked is False
    assert _by_path(result) == {
        "/mnt/photos/mohonk/IMG_0001.HEIC": (3, "mohonk-heic-originals"),
        "/mnt/photos/mohonk/IMG_0001.jpg": (2, "mohonk-jpg-exports"),
        "/mnt/photos/storm-king/dsc_0001.dng": (3, "storm-king-dng-originals"),
        "/mnt/photos/storm-king/dsc_0001.jpg": (2, "storm-king-jpg-exports"),
    }


def test_application_is_deterministic(
    approved_rule: bucket23.Bucket23Rule,
) -> None:
    """SC-008: unchanged inputs and rules produce equivalent assignments."""
    first = bucket23.apply_rule(approved_rule, SYNTHETIC_PATHS)
    second = bucket23.apply_rule(approved_rule, SYNTHETIC_PATHS)
    assert first == second


def test_rule_change_reclassifies_deterministically(
    tmp_path: pathlib.Path, approved_rule: bucket23.Bucket23Rule
) -> None:
    """An edited rule reclassifies; repeated runs agree (SC-008)."""
    changed = _load(tmp_path, CHANGED_RULES, name="changed.yaml")

    first = bucket23.apply_rule(changed, SYNTHETIC_PATHS)
    second = bucket23.apply_rule(changed, SYNTHETIC_PATHS)
    assert first == second

    decisions = _by_path(first)
    # the scans prefix moved export → import
    assert decisions["/mnt/photos/scans/scan.jpg"] == (3, "scan-imports")
    # the default changed to unknown: unmatched files are now unclassified
    assert decisions["/mnt/photos/2020/keep.jpg"] == (None, "default")
    # untouched rule entries keep their assignments
    assert decisions["/mnt/photos/2026-staging/staged.jpg"] == (2, "staging-exports")

    # the edit bumped the version, so it validates
    bucket23.validate_edit(approved_rule, changed)


def test_validate_edit_requires_version_bump(
    tmp_path: pathlib.Path, approved_rule: bucket23.Bucket23Rule
) -> None:
    """version MUST change on edit; a no-op edit needs no bump."""
    # unchanged content at the same version is a no-op, not an error
    bucket23.validate_edit(approved_rule, approved_rule)

    changed_text = APPROVED_RULES.replace("default: bucket3", "default: unknown")
    same_version = _load(tmp_path, changed_text, name="same-version.yaml")
    with pytest.raises(bucket23.Bucket23ConfigError, match="version"):
        bucket23.validate_edit(approved_rule, same_version)

    lower_version = _load(
        tmp_path,
        changed_text.replace("version: 2", "version: 1"),
        name="lower-version.yaml",
    )
    with pytest.raises(bucket23.Bucket23ConfigError, match="version"):
        bucket23.validate_edit(approved_rule, lower_version)


def _base_document() -> dict[str, typing.Any]:
    """A minimal valid bucket23 document to mutate per failure case.

    Returns:
        A fresh mapping with every required field present and valid.
    """
    return {
        "version": 2,
        "approved_by": "chris@thebutlers.me",
        "provenance": {"notebook": "fixture"},
        "export_rules": [{"id": "export-a", "matcher": {"extensions": ["tif"]}}],
        "import_rules": [{"id": "import-a", "matcher": {"extensions": ["arw"]}}],
        "default": "bucket3",
    }


def _mutate_missing_version(document: dict[str, typing.Any]) -> None:
    del document["version"]


def _mutate_version_not_int(document: dict[str, typing.Any]) -> None:
    document["version"] = "soon"


def _mutate_version_bool(document: dict[str, typing.Any]) -> None:
    document["version"] = True


def _mutate_version_zero(document: dict[str, typing.Any]) -> None:
    document["version"] = 0


def _mutate_approved_by_missing(document: dict[str, typing.Any]) -> None:
    del document["approved_by"]


def _mutate_approved_by_not_string(document: dict[str, typing.Any]) -> None:
    document["approved_by"] = 42


def _mutate_approved_by_empty(document: dict[str, typing.Any]) -> None:
    document["approved_by"] = "  "


def _mutate_default_missing(document: dict[str, typing.Any]) -> None:
    del document["default"]


def _mutate_default_invalid(document: dict[str, typing.Any]) -> None:
    document["default"] = "everywhere"


def _mutate_export_missing(document: dict[str, typing.Any]) -> None:
    del document["export_rules"]


def _mutate_export_not_list(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = "yes"


def _mutate_import_missing(document: dict[str, typing.Any]) -> None:
    del document["import_rules"]


def _mutate_entry_not_mapping(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = ["just a string"]


def _mutate_entry_missing_id(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [{"matcher": {"extensions": ["tif"]}}]


def _mutate_entry_missing_matcher(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [{"id": "export-a"}]


def _mutate_matcher_not_mapping(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [{"id": "export-a", "matcher": "tif"}]


def _mutate_matcher_empty(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [{"id": "export-a", "matcher": {}}]


def _mutate_matcher_unknown_key(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [{"id": "export-a", "matcher": {"globs": ["*.tif"]}}]


def _mutate_matcher_prefix_not_string(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [
        {"id": "export-a", "matcher": {"path_prefixes": ["/mnt/photos", 42]}}
    ]


def _mutate_matcher_glob_not_string(document: dict[str, typing.Any]) -> None:
    document["export_rules"] = [
        {"id": "export-a", "matcher": {"path_globs": ["*.tif", 42]}}
    ]


def _mutate_missing_provenance(document: dict[str, typing.Any]) -> None:
    del document["provenance"]


MALFORMED_CASES: dict[
    str, tuple[typing.Callable[[dict[str, typing.Any]], None], str]
] = {
    "missing-version": (_mutate_missing_version, "version"),
    "version-not-int": (_mutate_version_not_int, "version"),
    "version-bool": (_mutate_version_bool, "version"),
    "version-zero": (_mutate_version_zero, "version"),
    "approved-by-missing": (_mutate_approved_by_missing, "approved_by"),
    "approved-by-not-string": (_mutate_approved_by_not_string, "approved_by"),
    "approved-by-empty": (_mutate_approved_by_empty, "approved_by"),
    "default-missing": (_mutate_default_missing, "default"),
    "default-invalid": (_mutate_default_invalid, "default"),
    "export-missing": (_mutate_export_missing, "export_rules"),
    "export-not-list": (_mutate_export_not_list, "export_rules"),
    "import-missing": (_mutate_import_missing, "import_rules"),
    "entry-not-mapping": (_mutate_entry_not_mapping, "entry"),
    "entry-missing-id": (_mutate_entry_missing_id, "id"),
    "entry-missing-matcher": (_mutate_entry_missing_matcher, "matcher"),
    "matcher-not-mapping": (_mutate_matcher_not_mapping, "matcher"),
    "matcher-empty": (_mutate_matcher_empty, "matcher"),
    "matcher-unknown-key": (_mutate_matcher_unknown_key, "globs"),
    "matcher-prefix-not-string": (_mutate_matcher_prefix_not_string, "path_prefixes"),
    "matcher-glob-not-string": (_mutate_matcher_glob_not_string, "path_globs"),
    "missing-provenance": (_mutate_missing_provenance, "provenance"),
}


@pytest.mark.parametrize("case_name", sorted(MALFORMED_CASES))
def test_malformed_config_raises_clear_error(
    tmp_path: pathlib.Path, case_name: str
) -> None:
    mutate, expected_field = MALFORMED_CASES[case_name]
    document = _base_document()
    mutate(document)
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(bucket23.Bucket23ConfigError) as excinfo:
        bucket23.load_bucket23_rule(bad_file)

    message = str(excinfo.value)
    # the error names the file ...
    assert "broken.yaml" in message
    # ... and the offending field (or rule structure)
    assert expected_field in message


def test_malformed_config_names_rule_id(tmp_path: pathlib.Path) -> None:
    document = _base_document()
    document["export_rules"] = [{"id": "named-rule", "matcher": "tif"}]
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(bucket23.Bucket23ConfigError, match="named-rule"):
        bucket23.load_bucket23_rule(bad_file)


def test_duplicate_entry_ids_error(tmp_path: pathlib.Path) -> None:
    document = _base_document()
    document["import_rules"] = [{"id": "export-a", "matcher": {"extensions": ["arw"]}}]
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(bucket23.Bucket23ConfigError, match="export-a"):
        bucket23.load_bucket23_rule(bad_file)


def test_top_level_not_mapping(tmp_path: pathlib.Path) -> None:
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text("- just a list\n", encoding="utf-8")

    with pytest.raises(bucket23.Bucket23ConfigError, match="top level"):
        bucket23.load_bucket23_rule(bad_file)


def test_invalid_yaml_raises(tmp_path: pathlib.Path) -> None:
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text("version: [unclosed\n", encoding="utf-8")

    with pytest.raises(bucket23.Bucket23ConfigError, match="invalid YAML"):
        bucket23.load_bucket23_rule(bad_file)


def test_missing_file_raises(tmp_path: pathlib.Path) -> None:
    """A missing rule file fails closed with an actionable error."""
    with pytest.raises(bucket23.Bucket23ConfigError, match="cannot be read"):
        bucket23.load_bucket23_rule(tmp_path / "absent.yaml")
