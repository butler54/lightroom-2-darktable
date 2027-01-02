# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Declarative exclusion rules and config loaders (tasks.md T009/T020).

All classification rules live in ``config/*.yaml`` with provenance —
never code-embedded tables (spec US4). Exclusion rules are hard
first-pass flags for classification, never scan filters (FR-001).
Disabled rules are reported in audits but never applied
(data-model.md ExclusionRule.enabled).

Matching is path-space normalized (issue #68): rule prefixes in
``config/exclusions.yaml`` stay in a single path space (the notebook's
``/mnt/photos`` view), while candidate paths are translated across
every known path space before matching (:func:`match_candidates`).
A rule therefore excludes a file recorded under ``/mnt/photos/...``
(donnager-era indexes), ``/Volumes/photos-new/...`` (fresh local
indexes), or ``/home/chris/Pictures/...`` alike. Unmappable roots
(nas-local ``/srv``, currently unverified — see
``constants.PATH_MAPPINGS``) are returned unchanged and match nothing
until the real root is recorded.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import pathlib
import typing

import yaml

from lightroom_2_darktable import constants

RULES_KEY = "rules"
MATCHER_KEYS = frozenset({"path_prefixes", "path_globs", "extensions"})
TAXONOMY_CLASSES = ("image", "raw", "movie", "metadata")
# every key a taxonomy.yaml document may carry (spec US4: data files,
# so unknown keys mean a typo or a schema drift, not forward compat)
TAXONOMY_TOP_LEVEL_KEYS = frozenset({
    "version",
    "provenance",
    "extension_classes",
    "out_of_scope",
    "lightroom_internal",
})
VERSION_KEY = "version"
SUPPORTED_VERSION = 1
AUDIT_SAMPLES = 3


class ExclusionConfigError(ValueError):
    """A declarative config file is malformed.

    The message always names the file, the offending rule (id or index),
    and the offending field, so configuration mistakes are actionable.
    """


@dataclasses.dataclass(frozen=True)
class Matcher:
    """Rule matcher: path prefixes, path globs, and/or an extension set.

    Prefixes are normalized to directory form (trailing slash) so
    ``/mnt/photos/bron-old`` never matches ``/mnt/photos/bron-oldish``.
    Globs match the full path with :func:`fnmatch.fnmatchcase` semantics
    (case-sensitive, no normalization), so a directory plus an extension
    can be targeted together (e.g. ``/photos/mohonk/*.HEIC``).
    Extensions are matched lowercased against the path suffix.
    """

    path_prefixes: tuple[str, ...] = ()
    path_globs: tuple[str, ...] = ()
    extensions: frozenset[str] = frozenset()

    def matches(self, path: str) -> bool:
        """Check whether a path matches this matcher.

        Args:
            path: Path as seen at the source node.

        Returns:
            True when a prefix matches, a glob matches, or the
            (lowercased) extension is in the extension set.
        """
        for prefix in self.path_prefixes:
            if path.startswith(prefix):
                return True
        for glob in self.path_globs:
            if fnmatch.fnmatchcase(path, glob):
                return True
        extension = pathlib.PurePosixPath(path).suffix.lstrip(".").lower()
        return extension in self.extensions


@dataclasses.dataclass(frozen=True)
class ExclusionRule:
    """One declarative exclusion rule (data-model.md ExclusionRule)."""

    id: str
    source: str
    matcher: Matcher
    enabled: bool

    def matches(self, path: str) -> bool:
        """Check whether this rule's matcher matches a path.

        Args:
            path: Path as seen at the source node.

        Returns:
            True when the rule's matcher matches the path.
        """
        return self.matcher.matches(path)


@dataclasses.dataclass(frozen=True)
class Exclusion:
    """One applied exclusion: the path and the rule that decided it."""

    path: str
    rule_id: str


@dataclasses.dataclass(frozen=True)
class RuleAudit:
    """Per-rule audit row; disabled rules are listed, never applied.

    ``match_count`` is the rule's hypothetical impact over the audited
    paths (what it *would* exclude); :func:`apply_rules` only ever
    applies enabled rules.
    """

    rule_id: str
    source: str
    enabled: bool
    match_count: int
    samples: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Taxonomy:
    """Extension taxonomy (config/taxonomy.yaml, research R9)."""

    extension_classes: dict[str, frozenset[str]]
    out_of_scope: frozenset[str]
    lightroom_internal_suffixes: frozenset[str]
    provenance: dict[str, str]


@dataclasses.dataclass(frozen=True)
class PathMappings:
    """Display-hint mappings (config/path-mappings.yaml; hints only)."""

    mappings: dict[str, str]
    provenance: dict[str, str]


def load_rules(config: pathlib.Path | str) -> list[ExclusionRule]:
    """Load ExclusionRule records from a YAML file or directory of them.

    Args:
        config: A rules file, or a directory whose ``*.yaml``/``*.yml``
            entries are all rules files (loaded in sorted name order).

    Returns:
        ExclusionRule records in load order.

    Raises:
        ExclusionConfigError: If a rule is malformed or has an unsupported version.
    """
    path = pathlib.Path(config)
    files = _rule_files(path)
    rules: list[ExclusionRule] = []
    seen: dict[str, pathlib.Path] = {}
    for file in files:
        document = _read_yaml(file)
        _check_version(file, document)
        # provenance is mandatory in every rules file (T020)
        _parse_provenance(file, document)
        raw_rules = _require_rules_list(file, document)
        for index, raw in enumerate(raw_rules):
            rule = _parse_rule(file, index, raw)
            if rule.id in seen:
                msg = (
                    f"{file}: rule '{rule.id}': duplicate rule id "
                    f"(first defined in {seen[rule.id]})"
                )
                raise ExclusionConfigError(msg)
            seen[rule.id] = file
            rules.append(rule)
    return rules


def match_candidates(path: str) -> tuple[str, ...]:
    """Translate a path into every known path space for rule matching.

    Exclusion-rule prefixes live in one path space (the notebook's
    ``/mnt/photos`` view), while candidate paths arrive as recorded at
    their source node. This returns the path, its display-hint
    translation (:func:`constants.display_hint`), and every reverse
    translation (each local root mapped back onto the remote roots that
    map onto it), so a prefix written in one path space matches rows
    recorded in any other (issue #68). Unmappable roots (e.g. nas-local
    ``/srv``) yield only the original path.

    Args:
        path: Path as seen at the source node.

    Returns:
        All renderings of the path, starting with the original.
    """
    candidates: list[str] = [path]
    hint = constants.display_hint(path)
    if hint is not None and hint != path:
        candidates.append(hint)
    index = 0
    while index < len(candidates):
        base = candidates[index]
        index += 1
        for remote_root, local_root in constants.PATH_MAPPINGS.items():
            if base == local_root or base.startswith(local_root + "/"):
                translated = remote_root + base[len(local_root) :]
                if translated not in candidates:
                    candidates.append(translated)
    return tuple(candidates)


def apply_rules(
    rules: list[ExclusionRule], paths: typing.Iterable[str]
) -> list[Exclusion]:
    """Apply enabled rules to paths; the first matching rule decides.

    Disabled rules are reported by :func:`audit_rules` but never applied
    (data-model.md ExclusionRule.enabled). Each path is first translated
    into every known path space (:func:`match_candidates`), so rules
    written in one path space match paths recorded in any other.

    Args:
        rules: Loaded ExclusionRule records.
        paths: Paths as seen at the source node.

    Returns:
        One :class:`Exclusion` per excluded path (carrying the original
        path), with the deciding rule id, in input order.
    """
    active = [rule for rule in rules if rule.enabled]
    applied: list[Exclusion] = []
    for path in paths:
        candidates = match_candidates(path)
        for rule in active:
            if any(rule.matches(candidate) for candidate in candidates):
                applied.append(Exclusion(path=path, rule_id=rule.id))
                break
    return applied


def audit_rules(
    rules: list[ExclusionRule], paths: typing.Iterable[str]
) -> list[RuleAudit]:
    """Report every rule — including disabled ones — with counts/samples.

    Args:
        rules: Loaded ExclusionRule records.
        paths: Paths as seen at the source node.

    Returns:
        One :class:`RuleAudit` per rule in rule order. Disabled rules are
        reported with their hypothetical impact but exclude nothing.
        Each path is translated across known path spaces
        (:func:`match_candidates`) exactly as in :func:`apply_rules`, so
        audits report the same impact application would have.
    """
    path_list = list(paths)
    audits: list[RuleAudit] = []
    for rule in rules:
        matches = [
            path
            for path in path_list
            if any(rule.matches(candidate) for candidate in match_candidates(path))
        ]
        audits.append(
            RuleAudit(
                rule_id=rule.id,
                source=rule.source,
                enabled=rule.enabled,
                match_count=len(matches),
                samples=tuple(matches[:AUDIT_SAMPLES]),
            )
        )
    return audits


def load_taxonomy(config: pathlib.Path | str) -> Taxonomy:
    """Load and validate config/taxonomy.yaml (research R9).

    Args:
        config: Path to the taxonomy YAML file.

    Returns:
        A :class:`Taxonomy` with provenance.

    Raises:
        ExclusionConfigError: If the taxonomy is malformed or has an unsupported version.
    """
    file = pathlib.Path(config)
    document = _read_yaml(file)
    if not isinstance(document, dict):
        msg = f"{file}: top level must be a mapping"
        raise ExclusionConfigError(msg)
    _check_version(file, document)
    unknown_keys = sorted(str(key) for key in set(document) - TAXONOMY_TOP_LEVEL_KEYS)
    if unknown_keys:
        msg = f"{file}: unknown taxonomy key(s): {', '.join(unknown_keys)}"
        raise ExclusionConfigError(msg)
    provenance = _parse_provenance(file, document)

    classes_raw = document.get("extension_classes")
    if not isinstance(classes_raw, dict):
        msg = f"{file}: field 'extension_classes' must be a mapping of class -> extension list"
        raise ExclusionConfigError(msg)
    unknown_classes = sorted(
        str(key) for key in set(classes_raw) - set(TAXONOMY_CLASSES)
    )
    if unknown_classes:
        msg = (
            f"{file}: extension_classes has unknown class name(s): "
            f"{', '.join(unknown_classes)}; expected "
            f"{'/'.join(TAXONOMY_CLASSES)}"
        )
        raise ExclusionConfigError(msg)
    classes: dict[str, frozenset[str]] = {}
    for name in TAXONOMY_CLASSES:
        raw_extensions = _string_list(
            file, "taxonomy", f"extension_classes.{name}", classes_raw.get(name)
        )
        if not raw_extensions:
            msg = f"{file}: extension_classes.{name} must list at least one extension"
            raise ExclusionConfigError(msg)
        classes[name] = frozenset(
            extension.lower().lstrip(".") for extension in raw_extensions
        )

    if "out_of_scope" not in document:
        msg = (
            f"{file}: field 'out_of_scope' is required "
            "(use an explicit empty list when nothing is out of scope)"
        )
        raise ExclusionConfigError(msg)
    out_of_scope = frozenset(
        extension.lower().lstrip(".")
        for extension in _string_list(
            file, "taxonomy", "out_of_scope", document["out_of_scope"]
        )
    )
    seen_extension: dict[str, str] = {}
    for name in TAXONOMY_CLASSES:
        for extension in sorted(classes[name]):
            if extension in seen_extension:
                msg = (
                    f"{file}: extension '{extension}' belongs to both "
                    f"extension_classes.{seen_extension[extension]} and "
                    f"extension_classes.{name}"
                )
                raise ExclusionConfigError(msg)
            seen_extension[extension] = name
    for name, extensions in classes.items():
        overlap = extensions & out_of_scope
        if overlap:
            msg = (
                f"{file}: out_of_scope overlaps extension_classes.{name}: "
                f"{', '.join(sorted(overlap))}"
            )
            raise ExclusionConfigError(msg)

    internal_raw = document.get("lightroom_internal")
    if not isinstance(internal_raw, dict):
        msg = f"{file}: field 'lightroom_internal' must be a mapping with 'store_suffixes'"
        raise ExclusionConfigError(msg)
    suffixes = _string_list(
        file,
        "taxonomy",
        "lightroom_internal.store_suffixes",
        internal_raw.get("store_suffixes"),
    )
    return Taxonomy(
        extension_classes=classes,
        out_of_scope=out_of_scope,
        lightroom_internal_suffixes=frozenset(suffixes),
        provenance=provenance,
    )


def load_path_mappings(config: pathlib.Path | str) -> PathMappings:
    """Load and validate config/path-mappings.yaml (FR-004: hints only).

    Args:
        config: Path to the path-mappings YAML file.

    Returns:
        A :class:`PathMappings` with provenance.

    Raises:
        ExclusionConfigError: If the mappings are malformed or have an unsupported version.
    """
    file = pathlib.Path(config)
    document = _read_yaml(file)
    if not isinstance(document, dict):
        msg = f"{file}: top level must be a mapping"
        raise ExclusionConfigError(msg)
    _check_version(file, document)
    provenance = _parse_provenance(file, document)

    raw = document.get("mappings")
    if not isinstance(raw, dict) or not raw:
        msg = f"{file}: field 'mappings' must be a non-empty mapping of remote -> local roots"
        raise ExclusionConfigError(msg)
    mappings: dict[str, str] = {}
    for remote_root, local_root in raw.items():
        if not isinstance(remote_root, str) or not isinstance(local_root, str):
            msg = (
                f"{file}: mappings entry '{remote_root}': must map a string remote root "
                "to a string local root"
            )
            raise ExclusionConfigError(msg)
        if not remote_root.strip() or not local_root.strip():
            msg = f"{file}: mappings entry '{remote_root}': roots must be non-empty"
            raise ExclusionConfigError(msg)
        mappings[remote_root] = local_root
    return PathMappings(mappings=mappings, provenance=provenance)


# --- Parsing helpers (all errors name file, rule, and field) ---


def _check_version(file: pathlib.Path, document: object) -> None:
    """Require a supported schema version when the key is present.

    Args:
        file: The config file being parsed (for error messages).
        document: The parsed document.

    Raises:
        ExclusionConfigError: If a ``version`` key is present and is not 1.
    """
    if not isinstance(document, dict):
        return
    if VERSION_KEY not in document:
        return
    version = document[VERSION_KEY]
    if version != SUPPORTED_VERSION:
        msg = (
            f"{file}: unsupported {VERSION_KEY} {version!r}: "
            f"expected {SUPPORTED_VERSION}"
        )
        raise ExclusionConfigError(msg)


def _rule_files(path: pathlib.Path) -> list[pathlib.Path]:
    """Collect the rules files for a config path.

    Args:
        path: A rules file or a directory of rules files.

    Returns:
        The rules files to load, in sorted name order for directories.

    Raises:
        ExclusionConfigError: If the path does not exist or a directory
            holds no rules files.
    """
    if path.is_dir():
        files = sorted(
            entry
            for entry in path.iterdir()
            if entry.is_file() and entry.suffix in {".yaml", ".yml"}
        )
        if not files:
            msg = f"{path}: no *.yaml rule files found"
            raise ExclusionConfigError(msg)
        return files
    if path.is_file():
        return [path]
    msg = f"{path}: config path does not exist"
    raise ExclusionConfigError(msg)


def _read_yaml(file: pathlib.Path) -> object:
    """Parse a YAML file.

    Args:
        file: The config file to parse.

    Returns:
        The parsed document (untyped; validated by the callers).

    Raises:
        ExclusionConfigError: If the file is not valid YAML.
    """
    try:
        with file.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
    except yaml.YAMLError as error:
        msg = f"{file}: invalid YAML: {error}"
        raise ExclusionConfigError(msg) from error
    return loaded


def _parse_provenance(file: pathlib.Path, document: object) -> dict[str, str]:
    """Require a non-empty provenance mapping (T020: provenance fields).

    Args:
        file: The config file being parsed (for error messages).
        document: The parsed document.

    Returns:
        The provenance mapping of string keys to string values.

    Raises:
        ExclusionConfigError: If the document or its provenance field is
            malformed or missing.
    """
    if not isinstance(document, dict):
        msg = f"{file}: top level must be a mapping"
        raise ExclusionConfigError(msg)
    raw = document.get("provenance")
    if not isinstance(raw, dict) or not raw:
        msg = f"{file}: field 'provenance' must be a non-empty mapping (provenance is mandatory)"
        raise ExclusionConfigError(msg)
    provenance: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            msg = f"{file}: provenance entry '{key}': must map a string key to a string value"
            raise ExclusionConfigError(msg)
        if not key.strip() or not value.strip():
            msg = f"{file}: provenance entry '{key}': key and value must be non-empty"
            raise ExclusionConfigError(msg)
        provenance[key] = value
    return provenance


def _require_rules_list(file: pathlib.Path, document: object) -> list[object]:
    """Require a top-level ``rules`` list in a rules document.

    Args:
        file: The config file being parsed (for error messages).
        document: The parsed document.

    Returns:
        The raw rule entries, validated as a list.

    Raises:
        ExclusionConfigError: If the document or its rules field is
            malformed.
    """
    if not isinstance(document, dict):
        msg = f"{file}: top level must be a mapping with a '{RULES_KEY}' list"
        raise ExclusionConfigError(msg)
    raw = document.get(RULES_KEY)
    if not isinstance(raw, list):
        msg = f"{file}: field '{RULES_KEY}' must be a list"
        raise ExclusionConfigError(msg)
    return list(raw)


def _parse_rule(file: pathlib.Path, index: int, raw: object) -> ExclusionRule:
    """Parse and validate one rule mapping.

    Args:
        file: The config file being parsed (for error messages).
        index: Zero-based position of the rule in its file.
        raw: The parsed rule entry.

    Returns:
        The validated ExclusionRule record.

    Raises:
        ExclusionConfigError: naming the rule (id or index) and the
            offending field.
    """
    where = f"rule #{index + 1}"
    if not isinstance(raw, dict):
        msg = f"{file}: {where}: must be a mapping"
        raise ExclusionConfigError(msg)
    rule_id = _string_field(file, where, raw, "id")
    where = f"rule '{rule_id}'"
    source = _string_field(file, where, raw, "source")
    matcher = _parse_matcher(file, where, raw.get("matcher"))
    enabled = raw.get("enabled")
    if not isinstance(enabled, bool):
        msg = f"{file}: {where}: field 'enabled' must be a boolean"
        raise ExclusionConfigError(msg)
    return ExclusionRule(id=rule_id, source=source, matcher=matcher, enabled=enabled)


def _string_field(
    file: pathlib.Path, where: str, raw: dict[object, object], field: str
) -> str:
    """Require a non-empty string field in a mapping.

    Args:
        file: The config file being parsed (for error messages).
        where: Rule location description (e.g. ``rule 'excluded-dirs'``).
        raw: The parsed mapping.
        field: The field name to require.

    Returns:
        The field's string value.

    Raises:
        ExclusionConfigError: If the field is missing, not a string, or
            empty.
    """
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip():
        msg = f"{file}: {where}: field '{field}' must be a non-empty string"
        raise ExclusionConfigError(msg)
    return value


def _parse_matcher(file: pathlib.Path, where: str, raw: object) -> Matcher:
    """Parse and validate a rule's matcher mapping.

    Args:
        file: The config file being parsed (for error messages).
        where: Rule location description (e.g. ``rule 'excluded-dirs'``).
        raw: The parsed matcher value.

    Returns:
        The validated Matcher.

    Raises:
        ExclusionConfigError: naming the rule and the offending matcher
            field.
    """
    if not isinstance(raw, dict):
        msg = (
            f"{file}: {where}: field 'matcher' must be a mapping with "
            f"{' and/or '.join(sorted(MATCHER_KEYS))}"
        )
        raise ExclusionConfigError(msg)
    unknown = sorted(str(key) for key in set(raw) - MATCHER_KEYS)
    if unknown:
        msg = f"{file}: {where}: matcher has unknown key(s): {', '.join(unknown)}"
        raise ExclusionConfigError(msg)
    prefixes = _string_list(
        file, where, "matcher.path_prefixes", raw.get("path_prefixes")
    )
    globs = _string_list(file, where, "matcher.path_globs", raw.get("path_globs"))
    extensions = _string_list(file, where, "matcher.extensions", raw.get("extensions"))
    if not prefixes and not globs and not extensions:
        msg = (
            f"{file}: {where}: matcher needs at least one path prefix, "
            "path glob, or extension"
        )
        raise ExclusionConfigError(msg)
    return Matcher(
        path_prefixes=tuple(_normalize_prefix(prefix) for prefix in prefixes),
        path_globs=tuple(globs),
        extensions=frozenset(extension.lower().lstrip(".") for extension in extensions),
    )


def _normalize_prefix(prefix: str) -> str:
    """Normalize a path prefix to directory form (trailing slash).

    Args:
        prefix: The configured path prefix.

    Returns:
        The prefix with a trailing slash (unless it is the root ``/``).
    """
    if prefix == "/":
        return "/"
    if prefix.endswith("/"):
        return prefix
    return prefix + "/"


def _string_list(
    file: pathlib.Path, where: str, field: str, value: object
) -> list[str]:
    """Require a list of non-empty strings (or a missing/None value).

    Args:
        file: The config file being parsed (for error messages).
        where: Location description (e.g. ``rule 'excluded-dirs'``).
        field: The field name to require.
        value: The parsed value.

    Returns:
        The string items, or an empty list when the field is absent.

    Raises:
        ExclusionConfigError: If the value is not a list of non-empty
            strings.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        msg = f"{file}: {where}: field '{field}' must be a list"
        raise ExclusionConfigError(msg)
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            msg = (
                f"{file}: {where}: field '{field}' item #{index + 1} "
                "must be a non-empty string"
            )
            raise ExclusionConfigError(msg)
        items.append(item)
    return items
