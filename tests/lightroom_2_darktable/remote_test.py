# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the node-local remote indexer (tasks.md T024, US3)."""

from __future__ import annotations

import ast
import csv
import pathlib
import subprocess
import sys

INDEXER = (
    pathlib.Path(__file__).parent.parent.parent
    / "src"
    / "lightroom_2_darktable"
    / "remote"
    / "indexer.py"
)


def test_indexer_imports_stdlib_only() -> None:
    """Constitution Principle V: the shipped tool must be self-contained."""
    tree = ast.parse(INDEXER.read_text())
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert modules, "indexer should import something"
    non_stdlib = modules - set(sys.stdlib_module_names)
    assert not non_stdlib, f"non-stdlib imports: {non_stdlib}"


def test_indexer_runs_on_fixture_tree(tree, tree_hashes) -> None:
    out_csv = tree.parent / "remote-index.csv"
    subprocess.run(
        [sys.executable, "-S", str(INDEXER), str(tree), str(out_csv)],
        check=True,
        timeout=60,
    )
    with out_csv.open(encoding="utf-8") as handle:
        rows = {row["paths"]: row for row in csv.DictReader(handle)}

    img_a = rows[str(tree / "2020" / "img_a.jpg")]
    assert img_a["sha"] == tree_hashes["2020/img_a.jpg"]
    assert img_a["extensions"] == "jpg"
    assert img_a["file_name"] == "img_a.jpg"
    assert img_a["directory"] == str(tree / "2020")
    # only relevant extensions are emitted
    assert str(tree / "2020" / "img_a.xmp") in rows
    # walk covers nested dirs
    assert str(tree / "2020" / "copy" / "img_a_copy.jpg") in rows


def test_indexer_skips_lightroom_internal_stores(tree) -> None:
    """T051 parity: .lrdata stores are pruned by the node-local indexer
    too (owner clarification: previews on all systems)."""
    store = tree / "catalog Smart Previews.lrdata" / "0"
    store.mkdir(parents=True)
    (store / "PREVIEW.dng").write_text("fake preview dng")
    out_csv = tree.parent / "remote-index-lrdata.csv"
    try:
        subprocess.run(
            [sys.executable, "-S", str(INDEXER), str(tree), str(out_csv)],
            check=True,
            timeout=60,
        )
    finally:
        (store / "PREVIEW.dng").unlink()
        store.rmdir()
        (tree / "catalog Smart Previews.lrdata").rmdir()
    with out_csv.open(encoding="utf-8") as handle:
        paths = [row["paths"] for row in csv.DictReader(handle)]
    assert not any("lrdata" in p for p in paths)
    # real files beside the store are still indexed
    assert str(tree / "2020" / "img_a.jpg") in paths
