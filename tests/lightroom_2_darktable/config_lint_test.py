# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Config lint: reject unmatchable placeholder literals (issue #68).

The nas-local share root once shipped as the abbreviated mapping key
``/srv/dev-disk-b.../photos`` — a literal that can never match a real
path (neither as a key nor as a value). This lint walks every
``config/*.yaml`` document — recursively, over both keys and string
values — and fails on any literal ``...`` placeholder, so that class of
bug cannot ship again. It runs with the normal pytest suite (``make
test``), which CI already executes on every PR and push to main.
"""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    import collections.abc

REPO_ROOT = pathlib.Path(__file__).parents[2]
CONFIG_DIR = REPO_ROOT / "config"
PLACEHOLDER = "..."


def _string_scalars(node: object) -> collections.abc.Iterator[str]:
    """Yield every string key and string value in a parsed YAML document.

    Args:
        node: A parsed YAML node (document, mapping, list, or scalar).

    Yields:
        Each string scalar found in keys and values, recursively.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield key
            yield from _string_scalars(value)
    elif isinstance(node, list):
        for item in node:
            yield from _string_scalars(item)
    elif isinstance(node, str):
        yield node


def test_config_yaml_has_no_placeholder_ellipsis() -> None:
    files = sorted(CONFIG_DIR.glob("*.yaml"))
    assert files, "expected config/*.yaml files to lint"
    offenders: list[tuple[pathlib.Path, str]] = []
    for file in files:
        with file.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        offenders.extend(
            (file, scalar)
            for scalar in _string_scalars(document)
            if PLACEHOLDER in scalar
        )
    assert not offenders, (
        "config/*.yaml must never carry the unmatchable '...' placeholder "
        f"literal (issue #68): {offenders}"
    )
