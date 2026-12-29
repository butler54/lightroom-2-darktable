# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""CLI contract tests: exit codes per contracts/cli.md (tasks.md T033)."""

from __future__ import annotations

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
    pd.DataFrame({"path": [], "sha256": []}).to_parquet(path)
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


def test_qualify_corrupt_catalog_exits_2(tmp_path: pathlib.Path) -> None:
    # T037: a corrupt-but-present catalog exits 2, not a sqlite traceback.
    index = _fake_index(tmp_path)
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


def test_qualify_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    # T039: a corrupt-but-present nas CSV exits 2, not a pandas traceback.
    index = _fake_index(tmp_path)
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


def test_replicate_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    # T039: same boundary for replicate, with a parquet-flavored input.
    index = _fake_index(tmp_path)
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
