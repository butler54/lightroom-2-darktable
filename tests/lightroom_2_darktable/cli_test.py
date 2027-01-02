# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""CLI contract tests: exit codes per contracts/cli.md (tasks.md T033)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pandas as pd
from typer.testing import CliRunner

from lightroom_2_darktable import cli
from lightroom_2_darktable import outputs as outputs_mod

if TYPE_CHECKING:
    import pathlib

runner = CliRunner()


def _fake_index(tmp_path: pathlib.Path) -> pathlib.Path:
    run = outputs_mod.new_run_dir(tmp_path)
    path = run / "file_index.parquet"
    pd.DataFrame(
        {
            "path": [],
            "sha256": [],
            "extension": [],
            "extension_class": [],
            "source": [],
            "display_hint_path": [],
        }
    ).to_parquet(path)
    return path


def _wrong_shape_parquet(tmp_path: pathlib.Path, columns: list[str]) -> pathlib.Path:
    """A schema-valid parquet missing required FileRecord columns (T045).

    Args:
        tmp_path: Directory to write into.
        columns: The columns the malformed parquet carries.

    Returns:
        Path of the written parquet file.
    """
    run = outputs_mod.new_run_dir(tmp_path)
    path = run / "wrong-shape.parquet"
    pd.DataFrame({column: [] for column in columns}).to_parquet(path)
    return path


def test_qualify_missing_index_exits_2(tmp_path: pathlib.Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    result = runner.invoke(
        cli.app,
        ["qualify", "--index", str(empty_dir / "nope.parquet"), "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2


def test_qualify_missing_catalog_exits_2(tmp_path: pathlib.Path) -> None:
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(tmp_path / "missing.lrcat"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_missing_nas_index_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(tmp_path / "no-nas.csv"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_replicate_missing_catalog_exits_2(tmp_path: pathlib.Path) -> None:
    # contracts/cli.md: a missing catalog is a bad input (exit 2), not a
    # silent degradation to an all-null scorecard (T033)
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--nas-index-path",
            str(nas),
            "--catalog-path",
            str(tmp_path / "missing.lrcat"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_corrupt_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    # T037: a corrupt-but-present parquet index exits 2 with a clear
    # message, not a raw pyarrow traceback (exit 1).
    corrupt = tmp_path / "corrupt.parquet"
    corrupt.write_text("this is not a parquet file")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(corrupt),
            "--catalog-path",
            str(lrcat),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T037 (issue #30): the boundary must print the clear message too.
    assert "cannot read index" in result.output


def test_qualify_corrupt_catalog_exits_2(
    tmp_path: pathlib.Path, schema_valid_index: pathlib.Path
) -> None:
    # T037: a corrupt-but-present catalog exits 2, not a sqlite traceback.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt.lrcat"
    corrupt.write_text("this is not a sqlite database")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(corrupt),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T037 (issue #30): the boundary must print the clear message too.
    assert "cannot read catalog" in result.output


def test_qualify_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path,
    lrcat: pathlib.Path,
    schema_valid_index: pathlib.Path,
) -> None:
    # T039: a corrupt-but-present nas CSV exits 2, not a pandas traceback.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt-nas.csv"
    corrupt.write_text("paths;extensions;;broken;;columns;;\x00\x01")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(corrupt),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T039 (issue #30): assert the message, not just the exit code.
    assert "cannot read nas index" in result.output


def test_replicate_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path,
    lrcat: pathlib.Path,
    schema_valid_index: pathlib.Path,
) -> None:
    # T039: same boundary for replicate, with a parquet-flavored input.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt-nas.parquet"
    corrupt.write_text("this is not a parquet file")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--nas-index-path",
            str(corrupt),
            "--catalog-path",
            str(lrcat),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T039 (issue #30): assert the message, not just the exit code.
    assert "cannot read nas index" in result.output


def test_scan_happy_path_writes_run(tree, tmp_path: pathlib.Path) -> None:
    """T041: scan exit 0, outputs written, manifest + summary correct."""
    result = runner.invoke(
        cli.app, ["scan", "--root", str(tree), "--output-dir", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    run = runs[-1]
    assert (run / "file_index.parquet").exists()
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["tool_version"]
    assert manifest["row_counts"]["file_index"] == len(
        list(tree.rglob("*"))
    ) - len([p for p in tree.rglob("*") if p.is_dir()])
    summary = (run / "summary.txt").read_text()
    assert "== scanned" in summary


def test_scan_missing_root_exits_2(tmp_path: pathlib.Path) -> None:
    """T041: an unmounted root is a bad input (exit 2)."""
    result = runner.invoke(
        cli.app,
        ["scan", "--root", str(tmp_path / "not-mounted"), "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2


def test_scan_unreadable_file_exits_3_after_outputs(tree, tmp_path: pathlib.Path) -> None:
    """T041: unreadable files exit 3 but outputs are still written."""
    locked = tree / "2020" / "img_a.jpg"
    locked.chmod(0o000)
    try:
        result = runner.invoke(
            cli.app, ["scan", "--root", str(tree), "--output-dir", str(tmp_path)]
        )
    finally:
        locked.chmod(0o644)
    assert result.exit_code == 3, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    run = runs[-1]
    assert (run / "file_index.parquet").exists()
    assert (run / "summary.txt").exists()
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["error_count"] == 1


def test_qualify_wrong_shape_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    """T045: a parquet missing required columns exits 2, not a KeyError."""
    index = _wrong_shape_parquet(tmp_path, ["path"])
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_four_column_index_still_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T046: the four T045-validated columns are not enough — duplicates
    also dereferences source and display_hint_path."""
    index = _wrong_shape_parquet(
        tmp_path, ["path", "sha256", "extension", "extension_class"]
    )
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "source" in result.output


def test_replicate_wrong_shape_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    """T045: same boundary for replicate (needs sha256 among others)."""
    index = _wrong_shape_parquet(tmp_path, ["path", "extension"])
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_wrong_shape_nas_parquet_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T045: the nas parquet branch enforces the relevant_files schema."""
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.parquet"
    pd.DataFrame({"paths": [], "sha": []}).to_parquet(nas)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_replicate_summary_counts_unreadable_at_source(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T047: the replicate summary surfaces the unreadable-at-source count."""
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n3,/mnt/photos/x.jpg,jpg,x.jpg,/mnt/photos,\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    summary = (runs[-1] / "summary.txt").read_text()
    assert "unreadable at source: 1" in summary
    # T049: the machine-readable provenance carries the same count
    manifest = json.loads((runs[-1] / "manifest.json").read_text())
    assert manifest["error_count"] == 1
