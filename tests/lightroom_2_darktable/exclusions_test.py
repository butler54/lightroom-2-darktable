# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutters.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the declarative exclusion-rule config (tasks.md T006/T009/T020).

Covers the ExclusionRule loader/validator, application semantics (rule id

recorded per exclusion, disabled rules reported but never applied),
path-space normalization before matching (issue #68), malformed-config
errors that name file/rule/field, and the production ``config/`` files'
schema + provenance (research R9 taxonomy values, the notebook's
excluded directories, display-hint mappings). All data is

recorded per exclusion with first-match-wins attribution, disabled rules
reported but never applied), strict schema validation (version, unknown
taxonomy keys, disjoint extension classes, required out_of_scope),
malformed-config errors that name file/rule/field, and the production
``config/`` files' schema + provenance (research R9 taxonomy values, the
notebook's excluded directories, display-hint mappings). All data is

fixture/synthetic: no /Volumes/photos-new or remote access (issue #56).

The agreement tests (issue #67) additionally gate ``constants.py``'s
extension taxonomy against the production ``config/taxonomy.yaml``
(research R11): the YAML is the single source of truth, so editing
either file alone must fail these tests.
"""

from __future__ import annotations

import pathlib

import pytest

from lightroom_2_darktable import constants, exclusions

REPO_ROOT = pathlib.Path(__file__).parents[2]
CONFIG_DIR = REPO_ROOT / "config"

FIXTURE_RULES = """\
version: 1
provenance:
  notebook: tests/lightroom_2_darktable/exclusions_test.py (fixture)
rules:
  - id: excluded-dirs
    source: notebook.ipynb cell 31 (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/bron-old
        - /mnt/photos/2024-staging
    enabled: true
  - id: archive-extensions
    source: notebook.ipynb cell 5 (fixture)
    matcher:
      extensions: [zip, pano]
    enabled: true
  - id: legacy-chris-old
    source: notebook.ipynb cell 2 (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/chris-old
    enabled: false
"""

SYNTHETIC_PATHS = (
    "/mnt/photos/bron-old/img.jpg",
    "/mnt/photos/2024-staging/raw.arw",
    "/mnt/photos/chris-old/legacy.jpg",
    "/mnt/photos/2020/keep.jpg",
    "/mnt/photos/2020/arch.zip",
    "/mnt/photos/2020/pano.pano",
)

# Two enabled rules that both match /mnt/photos/bron-old/archive.zip;
# used (in both file orders) to prove the first listed rule decides.
OVERLAP_RULE_BLOCKS = {
    "prefix-rule": """\
  - id: prefix-rule
    source: fixture (matches by path prefix)
    matcher:
      path_prefixes: [/mnt/photos/bron-old]
    enabled: true
""",
    "extension-rule": """\
  - id: extension-rule
    source: fixture (matches by extension)
    matcher:
      extensions: [zip]
    enabled: true
""",
}

VALID_TAXONOMY = """\
version: 1
provenance:
  research: tests/lightroom_2_darktable/exclusions_test.py (fixture)
extension_classes:
  image: [jpg]
  raw: [arw]
  movie: [mp4]
  metadata: [xmp]
out_of_scope: [zip]
lightroom_internal:
  store_suffixes: [.lrdata]
"""

VALID_PATH_MAPPINGS = """\
version: 1
provenance:
  notebook: tests/lightroom_2_darktable/exclusions_test.py (fixture)
mappings:
  /mnt/photos: /Volumes/photos-new
"""


@pytest.fixture
def rules_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """A fixture directory of rule files loadable by the loader.

    Returns:
        The directory holding ``rules.yaml``.
    """
    (tmp_path / "rules.yaml").write_text(FIXTURE_RULES, encoding="utf-8")
    return tmp_path


def test_load_rules_honors_fields(rules_dir: pathlib.Path) -> None:
    rules = exclusions.load_rules(rules_dir)
    by_id = {rule.id: rule for rule in rules}
    assert set(by_id) == {"excluded-dirs", "archive-extensions", "legacy-chris-old"}

    dirs = by_id["excluded-dirs"]
    assert dirs.source == "notebook.ipynb cell 31 (fixture)"
    assert dirs.enabled is True
    # path prefixes are normalized to directory form (no false prefix hits)
    assert dirs.matcher.path_prefixes == (
        "/mnt/photos/bron-old/",
        "/mnt/photos/2024-staging/",
    )

    archive = by_id["archive-extensions"]
    assert archive.enabled is True
    assert archive.matcher.extensions == frozenset({"zip", "pano"})

    legacy = by_id["legacy-chris-old"]
    assert legacy.enabled is False


def test_apply_rules_excludes_matching_paths(rules_dir: pathlib.Path) -> None:
    rules = exclusions.load_rules(rules_dir)
    applied = exclusions.apply_rules(rules, SYNTHETIC_PATHS)
    by_path = {exclusion.path: exclusion.rule_id for exclusion in applied}

    assert by_path == {
        "/mnt/photos/bron-old/img.jpg": "excluded-dirs",
        "/mnt/photos/2024-staging/raw.arw": "excluded-dirs",
        "/mnt/photos/2020/arch.zip": "archive-extensions",
        "/mnt/photos/2020/pano.pano": "archive-extensions",
    }
    # the disabled rule excludes nothing even though its prefix matches
    assert "/mnt/photos/chris-old/legacy.jpg" not in by_path
    assert "/mnt/photos/2020/keep.jpg" not in by_path


def test_prefix_match_does_not_hit_similar_names(rules_dir: pathlib.Path) -> None:
    rules = exclusions.load_rules(rules_dir)
    applied = exclusions.apply_rules(rules, ["/mnt/photos/bron-oldish/img.jpg"])
    assert applied == []


def test_glob_matcher_targets_extension_within_directory(
    tmp_path: pathlib.Path,
) -> None:
    """path_globs match the full path with fnmatchcase semantics (issue #94).

    A glob-only matcher can target one file group inside a directory:
    the mohonk ``*.HEIC`` originals match while the ``.jpg`` exports in
    the same directory do not. fnmatchcase is case-sensitive, so a
    lowercased ``.heic`` suffix does not match either.
    """
    glob_rules = """\
version: 1
provenance:
  notebook: tests/lightroom_2_darktable/exclusions_test.py (fixture)
rules:
  - id: mohonk-heic-originals
    source: owner adjudication (fixture)
    matcher:
      path_globs:
        - /photos/mohonk/*.HEIC
    enabled: true
"""
    rules_file = tmp_path / "glob-rules.yaml"
    rules_file.write_text(glob_rules, encoding="utf-8")

    rules = exclusions.load_rules(rules_file)
    rule = rules[0]
    assert rule.matcher.path_globs == ("/photos/mohonk/*.HEIC",)
    assert rule.matcher.path_prefixes == ()
    assert rule.matcher.extensions == frozenset()

    applied = exclusions.apply_rules(
        rules,
        [
            "/photos/mohonk/IMG_0001.HEIC",
            "/photos/mohonk/IMG_0001.jpg",
            "/photos/mohonk/IMG_0001.heic",
            "/photos/elsewhere/IMG_0001.HEIC",
        ],
    )
    excluded = [exclusion.path for exclusion in applied]
    assert excluded == ["/photos/mohonk/IMG_0001.HEIC"]
    assert applied[0].rule_id == "mohonk-heic-originals"


def test_matcher_or_semantics_includes_globs(tmp_path: pathlib.Path) -> None:
    """A matcher matches when ANY prefix OR glob OR extension matches."""
    glob_rules = """\
version: 1
provenance:
  notebook: tests/lightroom_2_darktable/exclusions_test.py (fixture)
rules:
  - id: mixed-matcher
    source: fixture
    matcher:
      path_prefixes: [/mnt/photos/other]
      path_globs: ["/mnt/photos/storm-king/*.dng"]
      extensions: [zip]
    enabled: true
"""
    rules_file = tmp_path / "glob-rules.yaml"
    rules_file.write_text(glob_rules, encoding="utf-8")

    rules = exclusions.load_rules(rules_file)
    applied = exclusions.apply_rules(
        rules,
        [
            "/mnt/photos/other/export.jpg",  # prefix matches
            "/mnt/photos/storm-king/dsc_0001.dng",  # glob matches
            "/mnt/photos/2020/arch.zip",  # extension matches
            "/mnt/photos/storm-king/export.jpg",  # nothing matches
        ],
    )
    assert {exclusion.path for exclusion in applied} == {
        "/mnt/photos/other/export.jpg",
        "/mnt/photos/storm-king/dsc_0001.dng",
        "/mnt/photos/2020/arch.zip",
    }
    assert all(exclusion.rule_id == "mixed-matcher" for exclusion in applied)



def test_apply_rules_translates_path_spaces(rules_dir: pathlib.Path) -> None:
    """Rules match paths recorded in any known path space (issue #68).

    Rule prefixes live in the notebook's /mnt/photos space; candidates
    recorded locally (/Volumes/photos-new) are translated before
    matching, while unmappable /srv roots (the unverified nas-local
    share) match nothing. The recorded exclusion keeps the original
    path.
    """
    rules = exclusions.load_rules(rules_dir)
    applied = exclusions.apply_rules(
        rules,
        [
            "/Volumes/photos-new/bron-old/img.jpg",
            "/Volumes/photos-new/2024-staging/raw.arw",
            "/srv/dev-disk-by-label/photos/bron-old/img.jpg",
        ],
    )
    assert [(exclusion.path, exclusion.rule_id) for exclusion in applied] == [
        ("/Volumes/photos-new/bron-old/img.jpg", "excluded-dirs"),
        ("/Volumes/photos-new/2024-staging/raw.arw", "excluded-dirs"),
    ]

@pytest.mark.parametrize(
    ("first_id", "second_id"),
    [
        ("prefix-rule", "extension-rule"),
        ("extension-rule", "prefix-rule"),
    ],
)
def test_apply_rules_first_match_wins(
    tmp_path: pathlib.Path, first_id: str, second_id: str
) -> None:
    """A path matching two enabled rules is decided once, by the first rule.

    The deciding ``rule_id`` is the audit trail's primary key, so the
    file-order-first rule must win in both orderings, and the doubly-matched
    path must yield exactly one Exclusion (no duplicate rows).
    """
    (tmp_path / "rules.yaml").write_text(
        "version: 1\n"
        "provenance:\n"
        "  notebook: fixture\n"
        "rules:\n" + OVERLAP_RULE_BLOCKS[first_id] + OVERLAP_RULE_BLOCKS[second_id],
        encoding="utf-8",
    )
    rules = exclusions.load_rules(tmp_path)

    applied = exclusions.apply_rules(rules, ["/mnt/photos/bron-old/archive.zip"])

    assert len(applied) == 1
    assert applied[0] == exclusions.Exclusion(
        path="/mnt/photos/bron-old/archive.zip", rule_id=first_id
    )



def test_disabled_rules_reported_but_not_applied(rules_dir: pathlib.Path) -> None:
    rules = exclusions.load_rules(rules_dir)
    audits = {
        audit.rule_id: audit for audit in exclusions.audit_rules(rules, SYNTHETIC_PATHS)
    }

    legacy = audits["legacy-chris-old"]
    assert legacy.enabled is False
    assert legacy.source == "notebook.ipynb cell 2 (fixture)"
    # reported: the audit lists the disabled rule with its hypothetical impact
    assert legacy.match_count == 1
    assert legacy.samples == ("/mnt/photos/chris-old/legacy.jpg",)

    # not applied: the matching path is excluded by no rule at all
    applied = exclusions.apply_rules(rules, SYNTHETIC_PATHS)
    assert all(exclusion.rule_id != "legacy-chris-old" for exclusion in applied)

    enabled = audits["excluded-dirs"]
    assert enabled.enabled is True
    assert enabled.match_count == 2


MALFORMED_CASES = {
    "missing-id": """
provenance:
  notebook: fixture
rules:
  - source: notebook
    matcher: {extensions: [zip]}
    enabled: true
""",
    "empty-id": """
provenance:
  notebook: fixture
rules:
  - id: ""
    source: notebook
    matcher: {extensions: [zip]}
    enabled: true
""",
    "missing-source": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    matcher: {extensions: [zip]}
    enabled: true
""",
    "missing-matcher": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    enabled: true
""",
    "matcher-not-mapping": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher: zip
    enabled: true
""",
    "matcher-empty": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher: {}
    enabled: true
""",
    "matcher-unknown-key": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher:
      globs: ["*.zip"]
    enabled: true
""",
    "matcher-prefixes-not-list": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher:
      path_prefixes: /mnt/photos
    enabled: true
""",
    "matcher-prefix-not-string": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher:
      path_prefixes: ["/mnt/photos", 42]
    enabled: true
""",
    "matcher-globs-not-list": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher:
      path_globs: "*.zip"
    enabled: true
""",
    "matcher-glob-not-string": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher:
      path_globs: ["*.zip", 42]
    enabled: true
""",
    "enabled-not-bool": """
provenance:
  notebook: fixture
rules:
  - id: rule-a
    source: notebook
    matcher: {extensions: [zip]}
    enabled: sometimes
""",
    "rule-not-mapping": """
provenance:
  notebook: fixture
rules:
  - just a string
""",
    "missing-rules-key": """
provenance:
  notebook: fixture
""",
    "missing-provenance": """
rules:
  - id: rule-a
    source: notebook
    matcher: {extensions: [zip]}
    enabled: true
""",
}


@pytest.mark.parametrize("case_name", sorted(MALFORMED_CASES))
def test_malformed_config_raises_clear_error(
    tmp_path: pathlib.Path, case_name: str
) -> None:
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text(MALFORMED_CASES[case_name].lstrip(), encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_rules(bad_file)

    message = str(excinfo.value)
    # the error names the file ...
    assert "broken.yaml" in message
    # ... the offending field (or rule structure) ...
    expected_field = {
        "missing-id": "id",
        "empty-id": "id",
        "missing-source": "source",
        "missing-matcher": "matcher",
        "matcher-not-mapping": "matcher",
        "matcher-empty": "matcher",
        "matcher-unknown-key": "globs",
        "matcher-prefixes-not-list": "path_prefixes",
        "matcher-prefix-not-string": "path_prefixes",
        "matcher-globs-not-list": "path_globs",
        "matcher-glob-not-string": "path_globs",
        "enabled-not-bool": "enabled",
        "rule-not-mapping": "rule",
        "missing-rules-key": "rules",
        "missing-provenance": "provenance",
    }[case_name]
    assert expected_field in message


def test_malformed_config_names_rule_id(tmp_path: pathlib.Path) -> None:
    bad_file = tmp_path / "broken.yaml"
    bad_file.write_text(
        "provenance:\n  notebook: fixture\n"
        "rules:\n  - id: named-rule\n    source: notebook\n    enabled: true\n",
        encoding="utf-8",
    )
    with pytest.raises(exclusions.ExclusionConfigError, match="named-rule"):
        exclusions.load_rules(bad_file)


def test_duplicate_rule_ids_error(tmp_path: pathlib.Path) -> None:
    for name in ("a.yaml", "b.yaml"):
        (tmp_path / name).write_text(
            "provenance:\n  notebook: fixture\n"
            "rules:\n  - id: same-rule\n    source: notebook\n"
            "    matcher: {extensions: [zip]}\n    enabled: true\n",
            encoding="utf-8",
        )
    with pytest.raises(exclusions.ExclusionConfigError, match="same-rule"):
        exclusions.load_rules(tmp_path)


def test_load_rules_directory_merges_sorted(tmp_path: pathlib.Path) -> None:
    (tmp_path / "b.yaml").write_text(
        "provenance:\n  notebook: fixture\n"
        "rules:\n  - id: rule-b\n    source: notebook\n"
        "    matcher: {extensions: [b]}\n    enabled: true\n",
        encoding="utf-8",
    )
    (tmp_path / "a.yaml").write_text(
        "provenance:\n  notebook: fixture\n"
        "rules:\n  - id: rule-a\n    source: notebook\n"
        "    matcher: {extensions: [a]}\n    enabled: true\n",
        encoding="utf-8",
    )
    rules = exclusions.load_rules(tmp_path)
    assert [rule.id for rule in rules] == ["rule-a", "rule-b"]


# --- Production config/*.yaml (tasks.md T020) ---


def test_real_exclusions_config_loads() -> None:
    rules = exclusions.load_rules(CONFIG_DIR / "exclusions.yaml")
    assert rules, "production exclusions.yaml must contain rules"
    for rule in rules:
        assert rule.id
        assert rule.source
        assert isinstance(rule.enabled, bool)
        assert rule.matcher.path_prefixes or rule.matcher.extensions
    assert "excluded-dirs" in {rule.id for rule in rules}


def test_real_exclusions_match_notebook_dirs() -> None:
    rules = exclusions.load_rules(CONFIG_DIR / "exclusions.yaml")
    applied = {
        exclusion.path: exclusion.rule_id
        for exclusion in exclusions.apply_rules(
            rules,
            [
                "/mnt/photos/bron-old/x.jpg",
                "/mnt/photos/new-lighroom/2024/2024-03-14/y.arw",
                "/mnt/photos/chris-workcomputer-pictures-archive/IBM/z.tif",
                "/mnt/photos/new/.dtrash/deleted.jpg",
                "/mnt/photos/2020/genuine-import.jpg",
            ],
        )
    }
    assert "/mnt/photos/bron-old/x.jpg" in applied
    assert "/mnt/photos/new-lighroom/2024/2024-03-14/y.arw" in applied
    assert "/mnt/photos/chris-workcomputer-pictures-archive/IBM/z.tif" in applied
    assert "/mnt/photos/new/.dtrash/deleted.jpg" in applied
    # genuine imports are never excluded (R8: 2024 had real per-year imports)
    assert "/mnt/photos/2020/genuine-import.jpg" not in applied


def test_real_exclusions_have_disabled_rule_reported() -> None:
    """The production config carries a disabled notebook-era rule."""
    rules = exclusions.load_rules(CONFIG_DIR / "exclusions.yaml")
    disabled = [rule for rule in rules if not rule.enabled]
    assert disabled, "expected at least one disabled (reported, not applied) rule"
    audits = {
        audit.rule_id: audit
        for audit in exclusions.audit_rules(rules, ["/mnt/photos/chris-old/a.jpg"])
    }
    for rule in disabled:
        assert audits[rule.id].enabled is False


def test_real_taxonomy_schema_and_provenance() -> None:
    taxonomy = exclusions.load_taxonomy(CONFIG_DIR / "taxonomy.yaml")

    assert taxonomy.provenance, "taxonomy.yaml must carry provenance"
    assert set(taxonomy.extension_classes) == {"image", "raw", "movie", "metadata"}
    for name, extensions in taxonomy.extension_classes.items():
        assert extensions, f"class {name} must not be empty"

    # research R9: mp4 joins the movie taxonomy, psd is in scope (image)
    assert "mp4" in taxonomy.extension_classes["movie"]
    assert "psd" in taxonomy.extension_classes["image"]
    # xmp sidecars are metadata (ignored), never content
    assert "xmp" in taxonomy.extension_classes["metadata"]
    # ai/pano/zip stay out of scope entirely
    assert {"ai", "pano", "zip"} <= taxonomy.out_of_scope
    # Lightroom internal stores are pruned, not content
    assert taxonomy.lightroom_internal_suffixes == frozenset({".lrdata", ".lrcat-data"})


def test_real_taxonomy_classes_disjoint() -> None:
    taxonomy = exclusions.load_taxonomy(CONFIG_DIR / "taxonomy.yaml")
    seen: dict[str, str] = {}
    for name, extensions in taxonomy.extension_classes.items():
        for extension in extensions:
            assert extension not in seen, (
                f"{extension} in both {seen.get(extension)} and {name}"
            )
            seen[extension] = name
            assert extension not in taxonomy.out_of_scope


def test_real_path_mappings_schema_and_provenance() -> None:
    mappings = exclusions.load_path_mappings(CONFIG_DIR / "path-mappings.yaml")

    assert mappings.provenance, "path-mappings.yaml must carry provenance"
    assert mappings.mappings, "path-mappings.yaml must carry mappings"
    for remote_root, local_root in mappings.mappings.items():
        assert remote_root.startswith("/")
        assert local_root.startswith("/")
    # the notebook's /mnt/photos view and the Pictures tree map onto
    # /Volumes/photos-new (notebook.ipynb cell 8, reversed direction)
    assert mappings.mappings["/mnt/photos"] == "/Volumes/photos-new"
    assert (
        mappings.mappings["/home/chris/Pictures"] == "/Volumes/photos-new/new-lighroom"
    )


def test_malformed_taxonomy_and_mappings_error(tmp_path: pathlib.Path) -> None:
    (tmp_path / "taxonomy.yaml").write_text(
        "extension_classes:\n  image: [jpg]\nprovenance:\n  research: R9\n",
        encoding="utf-8",
    )
    with pytest.raises(exclusions.ExclusionConfigError, match="raw"):
        exclusions.load_taxonomy(tmp_path / "taxonomy.yaml")

    (tmp_path / "mappings.yaml").write_text(
        "mappings: []\nprovenance:\n  notebook: cell 8\n", encoding="utf-8"
    )
    with pytest.raises(exclusions.ExclusionConfigError, match="mappings"):
        exclusions.load_path_mappings(tmp_path / "mappings.yaml")



def test_real_exclusions_cover_translated_prefixes() -> None:
    """Every code-side excluded prefix is matched by an enabled rule.

    constants.EXCLUDED_PREFIXES unions the notebook's /mnt/photos
    excluded dirs with their display-hint translations; the declarative
    config stays in the /mnt/photos space and relies on normalize-before
    match (exclusions.match_candidates, issue #68), so this fails if
    either the YAML prefixes or the translation logic regress.
    """
    rules = exclusions.load_rules(CONFIG_DIR / "exclusions.yaml")
    for prefix in sorted(constants.EXCLUDED_PREFIXES):
        applied = exclusions.apply_rules(rules, [prefix + "x.dng"])
        assert applied, f"no enabled rule matches excluded prefix {prefix}"
        assert applied[0].rule_id, "the deciding rule id must be recorded"


def test_real_exclusions_dry_run_local_hint_paths() -> None:
    """Dry run over synthetic rows recorded in non-/mnt path spaces.

    Issue #68: a /Volumes/photos-new row (and its /home/chris/Pictures
    rendering of the same new-lighroom tree) is excluded with the
    deciding rule id even though the YAML carries only /mnt/photos
    prefixes; genuine imports and unmappable /srv rows are not.
    """
    rules = exclusions.load_rules(CONFIG_DIR / "exclusions.yaml")
    applied = exclusions.apply_rules(
        rules,
        [
            "/Volumes/photos-new/bron-old/x.dng",
            "/home/chris/Pictures/2024/2024-03-13/y.arw",
            "/Volumes/photos-new/2020/genuine-import.dng",
            "/srv/dev-disk-by-label/photos/bron-old/z.dng",
        ],
    )
    assert [(exclusion.path, exclusion.rule_id) for exclusion in applied] == [
        ("/Volumes/photos-new/bron-old/x.dng", "excluded-dirs"),
        ("/home/chris/Pictures/2024/2024-03-13/y.arw", "excluded-dirs"),
    ]


def test_path_mappings_match_constants() -> None:
    """config/path-mappings.yaml mirrors constants.PATH_MAPPINGS exactly.

    The two must stay byte-identical (issue #68): the declarative file
    is the provenance record of the code-embedded mappings.
    """
    mappings = exclusions.load_path_mappings(CONFIG_DIR / "path-mappings.yaml")
    assert mappings.mappings == dict(constants.PATH_MAPPINGS)


# --- Cross-file agreement: config/taxonomy.yaml <-> constants.py (issue #67) ---
#
# config/taxonomy.yaml is the single source of truth for the extension
# taxonomy (spec US4, research R11). constants.py keeps feature-001
# reporting sets, but their membership must mirror the YAML: these tests
# fail when either file is edited alone.


@pytest.fixture(scope="module")
def production_taxonomy() -> exclusions.Taxonomy:
    """The production taxonomy.yaml, loaded once for the agreement tests.

    Returns:
        The parsed taxonomy from config/taxonomy.yaml.
    """
    return exclusions.load_taxonomy(CONFIG_DIR / "taxonomy.yaml")


CONSTANTS_SETS_BY_TAXONOMY_CLASS = {
    "image": "IMAGE",
    "raw": "RAW",
    "movie": "MOVIE",
    "metadata": "METADATA",
}


def test_constants_extension_sets_mirror_taxonomy_yaml(
    production_taxonomy: exclusions.Taxonomy,
) -> None:
    """Every constants.py extension set equals its taxonomy.yaml counterpart."""
    taxonomy = production_taxonomy
    for class_name, set_name in CONSTANTS_SETS_BY_TAXONOMY_CLASS.items():
        assert set(getattr(constants, f"{set_name}_EXTENSIONS")) == set(
            taxonomy.extension_classes[class_name]
        ), f"constants.{set_name}_EXTENSIONS disagrees with taxonomy.yaml {class_name}"
    assert set(taxonomy.out_of_scope) == constants.OUT_OF_SCOPE_EXTENSIONS, (
        "constants.OUT_OF_SCOPE_EXTENSIONS disagrees with taxonomy.yaml out_of_scope"
    )
    # zip keeps a feature-001 reporting class, but is still out of scope
    assert constants.ARCHIVE_EXTENSIONS <= constants.OUT_OF_SCOPE_EXTENSIONS


@pytest.mark.parametrize(
    ("set_name", "extension"),
    [
        (set_name, extension)
        for set_name in ("IMAGE", "RAW", "MOVIE", "METADATA", "ARCHIVE", "OUT_OF_SCOPE")
        for extension in sorted(getattr(constants, f"{set_name}_EXTENSIONS"))
    ],
)
def test_extension_classification_agrees_with_taxonomy_yaml(
    production_taxonomy: exclusions.Taxonomy, set_name: str, extension: str
) -> None:
    """classify_extension and scope membership follow config/taxonomy.yaml.

    In-scope classes (image/raw/movie/metadata) classify as their YAML
    class and only Lightroom-manageable classes are content. Metadata
    and out-of-scope extensions are report-only: flagged via
    RELEVANT_EXTENSIONS, never bucketed.
    """
    taxonomy = production_taxonomy
    in_scope_class = next(
        (
            name
            for name, extensions in taxonomy.extension_classes.items()
            if extension in extensions
        ),
        None,
    )
    out_of_scope = extension in taxonomy.out_of_scope
    # every extension sits in exactly one YAML bucket
    assert not (in_scope_class is not None and out_of_scope)

    if set_name in CONSTANTS_SETS_BY_TAXONOMY_CLASS.values():
        assert in_scope_class == set_name.lower()
        assert constants.classify_extension(extension) == in_scope_class
        # only Lightroom-manageable content is in the known-file universe
        if set_name == "METADATA":
            assert extension not in constants.CONTENT_EXTENSIONS
        else:
            assert extension in constants.CONTENT_EXTENSIONS
    else:
        # ARCHIVE / OUT_OF_SCOPE: report-only companions, never content
        assert out_of_scope
        assert constants.classify_extension(extension) not in set(
            taxonomy.extension_classes
        )
        assert extension not in constants.CONTENT_EXTENSIONS
    # report-only or content: every classified extension is reported
    assert extension in constants.RELEVANT_EXTENSIONS


def test_relevant_extensions_mirror_taxonomy_membership(
    production_taxonomy: exclusions.Taxonomy,
) -> None:
    """RELEVANT_EXTENSIONS is exactly the YAML's full extension universe.

    Feature-001's hashing/reporting set covers all in-scope classes plus
    the report-only companions (metadata, out_of_scope).
    """
    taxonomy = production_taxonomy
    yaml_extensions = set(taxonomy.out_of_scope)
    for extensions in taxonomy.extension_classes.values():
        yaml_extensions |= set(extensions)
    assert yaml_extensions == constants.RELEVANT_EXTENSIONS


def test_lightroom_internal_stores_are_not_extensions(
    production_taxonomy: exclusions.Taxonomy,
) -> None:
    """YAML store suffixes (.lrdata) never appear in any extension set."""
    taxonomy = production_taxonomy
    for suffix in taxonomy.lightroom_internal_suffixes:
        assert suffix.lstrip(".") not in constants.RELEVANT_EXTENSIONS

# --- Loader strict validation (issue #69) ---


CLASS_PAIRS = [
    ("image", "raw"),
    ("image", "movie"),
    ("image", "metadata"),
    ("raw", "movie"),
    ("raw", "metadata"),
    ("movie", "metadata"),
]


@pytest.mark.parametrize(("first", "second"), CLASS_PAIRS)
def test_taxonomy_extension_in_two_classes_rejected(
    tmp_path: pathlib.Path, first: str, second: str
) -> None:
    """An extension in two classes fails loudly, naming it and both classes."""
    text = VALID_TAXONOMY.replace(f"  {first}: [", f"  {first}: [dupe, ")
    text = text.replace(f"  {second}: [", f"  {second}: [dupe, ")
    file = tmp_path / "taxonomy.yaml"
    file.write_text(text, encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_taxonomy(file)

    message = str(excinfo.value)
    assert "taxonomy.yaml" in message
    assert "dupe" in message
    assert f"extension_classes.{first}" in message
    assert f"extension_classes.{second}" in message


def test_taxonomy_unknown_class_rejected(tmp_path: pathlib.Path) -> None:
    text = VALID_TAXONOMY.replace(
        "out_of_scope: [zip]", "  document: [pdf]\nout_of_scope: [zip]"
    )
    file = tmp_path / "taxonomy.yaml"
    file.write_text(text, encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_taxonomy(file)

    message = str(excinfo.value)
    assert "taxonomy.yaml" in message
    assert "document" in message


def test_taxonomy_unknown_top_level_key_rejected(tmp_path: pathlib.Path) -> None:
    text = VALID_TAXONOMY.replace(
        "out_of_scope: [zip]", "unknown_key: true\nout_of_scope: [zip]"
    )
    file = tmp_path / "taxonomy.yaml"
    file.write_text(text, encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_taxonomy(file)

    message = str(excinfo.value)
    assert "taxonomy.yaml" in message
    assert "unknown_key" in message


def test_taxonomy_missing_out_of_scope_rejected(tmp_path: pathlib.Path) -> None:
    text = VALID_TAXONOMY.replace("out_of_scope: [zip]\n", "")
    file = tmp_path / "taxonomy.yaml"
    file.write_text(text, encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_taxonomy(file)

    message = str(excinfo.value)
    assert "taxonomy.yaml" in message
    assert "out_of_scope" in message


def test_taxonomy_empty_out_of_scope_is_explicit_and_ok(tmp_path: pathlib.Path) -> None:
    text = VALID_TAXONOMY.replace("out_of_scope: [zip]", "out_of_scope: []")
    file = tmp_path / "taxonomy.yaml"
    file.write_text(text, encoding="utf-8")

    taxonomy = exclusions.load_taxonomy(file)

    assert taxonomy.out_of_scope == frozenset()


BAD_VERSIONS = ["2", "'1'", "null"]


@pytest.mark.parametrize("bad_version", BAD_VERSIONS)
def test_taxonomy_unsupported_version_rejected(
    tmp_path: pathlib.Path, bad_version: str
) -> None:
    file = tmp_path / "taxonomy.yaml"
    file.write_text(
        VALID_TAXONOMY.replace("version: 1", f"version: {bad_version}"),
        encoding="utf-8",
    )

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_taxonomy(file)

    message = str(excinfo.value)
    assert "taxonomy.yaml" in message
    assert "version" in message


def test_rules_unsupported_version_rejected(tmp_path: pathlib.Path) -> None:
    file = tmp_path / "rules.yaml"
    file.write_text(FIXTURE_RULES.replace("version: 1", "version: 2"), encoding="utf-8")

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_rules(file)

    message = str(excinfo.value)
    assert "rules.yaml" in message
    assert "version" in message


def test_path_mappings_unsupported_version_rejected(tmp_path: pathlib.Path) -> None:
    file = tmp_path / "mappings.yaml"
    file.write_text(
        VALID_PATH_MAPPINGS.replace("version: 1", "version: 2"), encoding="utf-8"
    )

    with pytest.raises(exclusions.ExclusionConfigError) as excinfo:
        exclusions.load_path_mappings(file)

    message = str(excinfo.value)
    assert "mappings.yaml" in message
    assert "version" in message


def test_missing_version_key_is_allowed(tmp_path: pathlib.Path) -> None:
    """Only a wrong version is rejected; the key itself is optional."""
    taxonomy_file = tmp_path / "taxonomy.yaml"
    taxonomy_file.write_text(
        VALID_TAXONOMY.replace("version: 1\n", ""), encoding="utf-8"
    )
    taxonomy = exclusions.load_taxonomy(taxonomy_file)
    assert taxonomy.out_of_scope == frozenset({"zip"})

    mappings_file = tmp_path / "mappings.yaml"
    mappings_file.write_text(
        VALID_PATH_MAPPINGS.replace("version: 1\n", ""), encoding="utf-8"
    )
    mappings = exclusions.load_path_mappings(mappings_file)
    assert mappings.mappings == {"/mnt/photos": "/Volumes/photos-new"}
