# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Bucket-2/3 rule engine with an owner-approval gate (tasks.md T018).

The rule is owner-approved declarative data (``config/bucket23.yaml``),
never code-embedded tables (spec US4): path/extension matchers for
bucket 2 (correctly on disk, not in LR) and bucket 3 (needs import),
plus the owner-chosen default for unmatched on-disk non-catalog files
(data-model.md Bucket23Rule). While ``approved_by`` is null the rule
is a draft: it MUST block all bucket-2/3 assignment and fail closed
(FR-004) — files requiring the rule stay unclassified rather than
misassigned. Application is deterministic and ordered:
``export_rules`` first, then ``import_rules``, then ``default``
(research R8 precedence), so re-running on unchanged inputs and rules
yields equivalent assignments (SC-008). Every rule change MUST bump
``version``.
"""

from __future__ import annotations

import dataclasses
import pathlib
import typing

import yaml

from lightroom_2_darktable.exclusions import MATCHER_KEYS, Matcher

BUCKET_EXPORT = 2
BUCKET_IMPORT = 3
DEFAULT_BUCKET2 = "bucket2"
DEFAULT_BUCKET3 = "bucket3"
DEFAULT_UNKNOWN = "unknown"
DEFAULT_CHOICES = (DEFAULT_BUCKET2, DEFAULT_BUCKET3, DEFAULT_UNKNOWN)
DEFAULT_RULE_ID = "default"


class Bucket23ConfigError(ValueError):
    """A bucket23 rule file is malformed.

    The message always names the file, the offending rule (id or
    index), and the offending field, so configuration mistakes are
    actionable.
    """


@dataclasses.dataclass(frozen=True)
class RuleEntry:
    """One id'd matcher inside ``export_rules`` or ``import_rules``.

    The id is recorded as assignment evidence (SC-009: every bucket
    assignment is explainable from a recorded rule id).
    """

    id: str
    matcher: Matcher

    def matches(self, path: str) -> bool:
        """Check whether this entry's matcher matches a path.

        Args:
            path: Path as seen at the source node.

        Returns:
            True when the entry's matcher matches the path.
        """
        return self.matcher.matches(path)


@dataclasses.dataclass(frozen=True)
class Bucket23Rule:
    """An owner-approved (or draft) bucket-2/3 rule (data-model.md).

    A draft (``approved_by`` is null) assigns nothing and fails closed
    (FR-004). ``version`` MUST be bumped on every rule change.
    """

    version: int
    approved_by: str | None
    export_rules: tuple[RuleEntry, ...]
    import_rules: tuple[RuleEntry, ...]
    default: str
    provenance: dict[str, str]

    @property
    def approved(self) -> bool:
        """Whether the owner has approved this rule.

        Returns:
            True when ``approved_by`` is set; False for a draft.
        """
        return self.approved_by is not None


@dataclasses.dataclass(frozen=True)
class Assignment:
    """One bucket-2/3 decision: the path, the bucket, the deciding rule.

    ``bucket`` is None when the rule leaves the file unclassified
    (``default: unknown``); ``rule_id`` is the id of the deciding
    entry, or ``default`` when the owner-chosen default decided it.
    """

    path: str
    bucket: int | None
    rule_id: str | None


@dataclasses.dataclass(frozen=True)
class Bucket23Result:
    """The outcome of applying a Bucket23Rule to a set of paths.

    When the rule is a draft (``blocked`` is True), ``assignments`` is
    empty: no file is assigned to bucket 2 or 3 under an unapproved
    rule (FR-004).
    """

    blocked: bool
    version: int
    approved_by: str | None
    assignments: tuple[Assignment, ...]


def load_bucket23_rule(config: pathlib.Path | str) -> Bucket23Rule:
    """Load and validate a Bucket23Rule from a YAML file.

    Args:
        config: Path to the rule file (e.g. ``config/bucket23.yaml``).

    Returns:
        The validated :class:`Bucket23Rule`.

    Raises:
        Bucket23ConfigError: naming the file, rule, and offending field.
    """
    file = pathlib.Path(config)
    document = _read_yaml(file)
    if not isinstance(document, dict):
        msg = f"{file}: top level must be a mapping"
        raise Bucket23ConfigError(msg)
    provenance = _parse_provenance(file, document)
    version = _parse_version(file, document.get("version"))
    approved_by = _parse_approved_by(file, document)
    export_rules = _parse_entries(file, "export_rules", document.get("export_rules"))
    import_rules = _parse_entries(file, "import_rules", document.get("import_rules"))
    _reject_duplicate_ids(file, export_rules + import_rules)
    default = _parse_default(file, document.get("default"))
    return Bucket23Rule(
        version=version,
        approved_by=approved_by,
        export_rules=export_rules,
        import_rules=import_rules,
        default=default,
        provenance=provenance,
    )


def apply_rule(rule: Bucket23Rule, paths: typing.Iterable[str]) -> Bucket23Result:
    """Apply a Bucket23Rule to paths, deterministically and fail-closed.

    Precedence per path: ``export_rules`` first, then
    ``import_rules``, then the owner-chosen ``default`` (research R8).
    When the rule is a draft (``approved_by`` is null) no assignment is
    made at all and the result is blocked (FR-004).

    Args:
        rule: A loaded Bucket23Rule (approved or draft).
        paths: Paths as seen at the source node.

    Returns:
        A :class:`Bucket23Result`; ``assignments`` is empty when the
        rule is a draft, otherwise one :class:`Assignment` per path in
        input order.
    """
    if rule.approved_by is None:
        return Bucket23Result(
            blocked=True,
            version=rule.version,
            approved_by=None,
            assignments=(),
        )
    assignments: list[Assignment] = []
    for path in paths:
        bucket, rule_id = _classify(rule, path)
        assignments.append(Assignment(path=path, bucket=bucket, rule_id=rule_id))
    return Bucket23Result(
        blocked=False,
        version=rule.version,
        approved_by=rule.approved_by,
        assignments=tuple(assignments),
    )


def validate_edit(previous: Bucket23Rule, updated: Bucket23Rule) -> None:
    """Enforce version-bump-on-edit (data-model.md Bucket23Rule.version).

    A rule whose content changed without a version bump is rejected;
    a no-op edit (unchanged content) needs no bump.

    Args:
        previous: The rule as previously loaded/approved.
        updated: The edited rule.

    Raises:
        Bucket23ConfigError: If the rule content changed and the
            version was not bumped above the previous one.
    """
    if _content(previous) == _content(updated):
        return
    if updated.version <= previous.version:
        msg = (
            "bucket23 rule changed but version was not bumped "
            f"(previous version {previous.version}, updated version {updated.version}); "
            "every rule change MUST bump version "
            "(data-model.md Bucket23Rule.version)"
        )
        raise Bucket23ConfigError(msg)


def _classify(rule: Bucket23Rule, path: str) -> tuple[int | None, str]:
    """Decide one path's bucket-2/3 assignment under an approved rule.

    Args:
        rule: The approved rule to apply.
        path: Path as seen at the source node.

    Returns:
        The bucket (2, 3, or None when the default is ``unknown``) and
        the deciding rule id (``default`` for the owner-chosen default).
    """
    for entry in rule.export_rules:
        if entry.matches(path):
            return BUCKET_EXPORT, entry.id
    for entry in rule.import_rules:
        if entry.matches(path):
            return BUCKET_IMPORT, entry.id
    if rule.default == DEFAULT_BUCKET2:
        return BUCKET_EXPORT, DEFAULT_RULE_ID
    if rule.default == DEFAULT_BUCKET3:
        return BUCKET_IMPORT, DEFAULT_RULE_ID
    return None, DEFAULT_RULE_ID


def _content(rule: Bucket23Rule) -> tuple[object, ...]:
    """The rule content that a version bump must cover.

    Args:
        rule: The rule to summarize.

    Returns:
        A comparable tuple of every content field (version excluded).
    """
    return (rule.approved_by, rule.export_rules, rule.import_rules, rule.default)


# --- Parsing helpers (all errors name file, rule, and field) ---


def _read_yaml(file: pathlib.Path) -> object:
    """Parse a YAML file.

    Args:
        file: The rule file to parse.

    Returns:
        The parsed document (untyped; validated by the callers).

    Raises:
        Bucket23ConfigError: If the file is not valid YAML.
    """
    try:
        with file.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
    except yaml.YAMLError as error:
        msg = f"{file}: invalid YAML: {error}"
        raise Bucket23ConfigError(msg) from error
    except OSError as error:
        msg = f"{file}: config file cannot be read: {error}"
        raise Bucket23ConfigError(msg) from error
    return loaded


def _parse_provenance(
    file: pathlib.Path, document: dict[object, object]
) -> dict[str, str]:
    """Require a non-empty provenance mapping (provenance is mandatory).

    Args:
        file: The config file being parsed (for error messages).
        document: The parsed document.

    Returns:
        The provenance mapping of string keys to string values.

    Raises:
        Bucket23ConfigError: If the provenance field is malformed or
            missing.
    """
    raw = document.get("provenance")
    if not isinstance(raw, dict) or not raw:
        msg = f"{file}: field 'provenance' must be a non-empty mapping (provenance is mandatory)"
        raise Bucket23ConfigError(msg)
    provenance: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            msg = f"{file}: provenance entry '{key}': must map a string key to a string value"
            raise Bucket23ConfigError(msg)
        if not key.strip() or not value.strip():
            msg = f"{file}: provenance entry '{key}': key and value must be non-empty"
            raise Bucket23ConfigError(msg)
        provenance[key] = value
    return provenance


def _parse_version(file: pathlib.Path, value: object) -> int:
    """Require a positive integer version.

    Args:
        file: The config file being parsed (for error messages).
        value: The parsed version value.

    Returns:
        The rule version.

    Raises:
        Bucket23ConfigError: If the version is missing or not a
            positive integer.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = (
            f"{file}: field 'version' must be a positive integer "
            "(bumped on every rule change)"
        )
        raise Bucket23ConfigError(msg)
    return value


def _parse_approved_by(
    file: pathlib.Path, document: dict[object, object]
) -> str | None:
    """Require an explicit ``approved_by`` (string or null draft marker).

    Args:
        file: The config file being parsed (for error messages).
        document: The parsed document.

    Returns:
        The approver identity, or None while the rule is a draft.

    Raises:
        Bucket23ConfigError: If the field is missing or not a non-empty
            string/null.
    """
    if "approved_by" not in document:
        msg = (
            f"{file}: field 'approved_by' is required (null while the rule is a draft)"
        )
        raise Bucket23ConfigError(msg)
    value = document["approved_by"]
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        msg = f"{file}: field 'approved_by' must be a non-empty string or null"
        raise Bucket23ConfigError(msg)
    return value


def _parse_entries(
    file: pathlib.Path, field: str, value: object
) -> tuple[RuleEntry, ...]:
    """Parse and validate one matcher-entry list (export or import).

    Args:
        file: The config file being parsed (for error messages).
        field: The field name (``export_rules`` or ``import_rules``).
        value: The parsed value.

    Returns:
        The validated RuleEntry records in file order (may be empty).

    Raises:
        Bucket23ConfigError: naming the entry (id or index) and the
            offending field.
    """
    if not isinstance(value, list):
        msg = f"{file}: field '{field}' must be a list of rule entries"
        raise Bucket23ConfigError(msg)
    entries: list[RuleEntry] = []
    for index, raw in enumerate(value):
        where = f"{field} entry #{index + 1}"
        if not isinstance(raw, dict):
            msg = f"{file}: {where}: must be a mapping with 'id' and 'matcher'"
            raise Bucket23ConfigError(msg)
        entry_id = _string_field(file, where, raw, "id")
        where = f"{field} rule '{entry_id}'"
        matcher = _parse_matcher(file, where, raw.get("matcher"))
        entries.append(RuleEntry(id=entry_id, matcher=matcher))
    return tuple(entries)


def _reject_duplicate_ids(file: pathlib.Path, entries: tuple[RuleEntry, ...]) -> None:
    """Reject an id used by more than one entry.

    Args:
        file: The config file being parsed (for error messages).
        entries: All export and import entries.

    Raises:
        Bucket23ConfigError: naming the duplicated rule id.
    """
    seen: set[str] = set()
    for entry in entries:
        if entry.id in seen:
            msg = f"{file}: rule '{entry.id}': duplicate rule id"
            raise Bucket23ConfigError(msg)
        seen.add(entry.id)


def _parse_default(file: pathlib.Path, value: object) -> str:
    """Require a valid default choice.

    Args:
        file: The config file being parsed (for error messages).
        value: The parsed default value.

    Returns:
        The default choice (``bucket2``, ``bucket3``, or ``unknown``).

    Raises:
        Bucket23ConfigError: If the default is missing or not one of
            the allowed choices.
    """
    if not isinstance(value, str) or value not in DEFAULT_CHOICES:
        msg = (
            f"{file}: field 'default' must be one of: {', '.join(DEFAULT_CHOICES)} "
            "(where unmatched on-disk non-catalog files fall; the owner decides)"
        )
        raise Bucket23ConfigError(msg)
    return value


def _string_field(
    file: pathlib.Path, where: str, raw: dict[object, object], field: str
) -> str:
    """Require a non-empty string field in a mapping.

    Args:
        file: The config file being parsed (for error messages).
        where: Entry location description (e.g. ``export_rules rule 'x'``).
        raw: The parsed mapping.
        field: The field name to require.

    Returns:
        The field's string value.

    Raises:
        Bucket23ConfigError: If the field is missing, not a string, or
            empty.
    """
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip():
        msg = f"{file}: {where}: field '{field}' must be a non-empty string"
        raise Bucket23ConfigError(msg)
    return value


def _parse_matcher(file: pathlib.Path, where: str, raw: object) -> Matcher:
    """Parse and validate an entry's matcher mapping.

    Args:
        file: The config file being parsed (for error messages).
        where: Entry location description (e.g. ``export_rules rule 'x'``).
        raw: The parsed matcher value.

    Returns:
        The validated Matcher.

    Raises:
        Bucket23ConfigError: naming the entry and the offending matcher
            field.
    """
    if not isinstance(raw, dict):
        msg = (
            f"{file}: {where}: field 'matcher' must be a mapping with "
            f"{' and/or '.join(sorted(MATCHER_KEYS))}"
        )
        raise Bucket23ConfigError(msg)
    unknown = sorted(str(key) for key in set(raw) - MATCHER_KEYS)
    if unknown:
        msg = f"{file}: {where}: matcher has unknown key(s): {', '.join(unknown)}"
        raise Bucket23ConfigError(msg)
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
        raise Bucket23ConfigError(msg)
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
        where: Entry location description (e.g. ``export_rules rule 'x'``).
        field: The field name to require.
        value: The parsed value.

    Returns:
        The string items, or an empty list when the field is absent.

    Raises:
        Bucket23ConfigError: If the value is not a list of non-empty
            strings.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        msg = f"{file}: {where}: field '{field}' must be a list"
        raise Bucket23ConfigError(msg)
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            msg = (
                f"{file}: {where}: field '{field}' item #{index + 1} "
                "must be a non-empty string"
            )
            raise Bucket23ConfigError(msg)
        items.append(item)
    return items
