# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the node-local fetch-remote-index command (tasks.md T038)."""

from __future__ import annotations

import json
import pathlib
import subprocess
from typing import Any

import pandas as pd
from typer.testing import CliRunner

from lightroom_2_darktable import cli

runner = CliRunner()

GOOD_CSV = (
    ",paths,extensions,file_name,directory,sha\n"
    "3,/mnt/photos/a.jpg,jpg,a.jpg,/mnt/photos,aa\n"
)


def fake_run_factory(
    scripts: list[tuple[int, str]],
    on_call: Any = None,
) -> tuple[Any, list[list[str]]]:
    """Build a subprocess.run stand-in with scripted results per call.

    Args:
        scripts: (returncode, stderr) per call, in order.
        on_call: Optional callback (call_index, args) before returning.

    Returns:
        Tuple of the fake callable and the recorded call list.
    """
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: Any) -> Any:
        calls.append(args)
        code, stderr = scripts[len(calls) - 1]
        if on_call is not None:
            on_call(len(calls) - 1, args)
        return subprocess.CompletedProcess(args=args, returncode=code, stdout="", stderr=stderr)

    return fake_run, calls


def test_fetch_remote_index_happy_path(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T038: scp -> ssh (run) -> scp (back) -> ssh (cleanup), CSV to parquet."""

    def on_call(index: int, args: list[str]) -> None:
        # the third step (index 2) is the repatriating scp: materialize
        # the CSV at the local destination.
        if index == 2:
            pathlib.Path(args[3]).write_text(GOOD_CSV, encoding="utf-8")

    fake_run, calls = fake_run_factory(
        [(0, ""), (0, ""), (0, ""), (0, "")], on_call=on_call
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output

    # order: scp script, ssh run, scp csv back, ssh cleanup
    prefixes = [call[0] for call in calls]
    assert prefixes == ["scp", "ssh", "scp", "ssh"]
    assert calls[1][2] == "python3"  # the indexer runs on the node itself
    assert calls[1][1] == "user@example"

    # the repatriated CSV became a parquet table in the run dir
    runs = sorted((tmp_path / "runs").iterdir())
    table = runs[-1] / "remote_index.parquet"
    assert table.exists()
    frame = pd.read_parquet(table)
    assert len(frame) == 1
    assert frame.iloc[0]["sha256"] == "aa"


def test_fetch_remote_index_ssh_failure_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T038: a failed remote step exits 2 with a clear message."""
    fake_run, calls = fake_run_factory([(0, ""), (1, "ssh: connect failed\n")])
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2
    assert len(calls) == 2  # no further steps after the failure


def test_fetch_remote_index_traceback_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T038: a zero-exit ssh whose stderr carries a traceback still fails."""
    fake_run, _calls = fake_run_factory(
        [(0, ""), (0, "Traceback (most recent call last): boom\n")]
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2


def test_fetch_remote_index_remote_exit_3_passes_through(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T042: remote exit 3 (unreadable files) still repatriates and exits 3."""

    def on_call(index: int, args: list[str]) -> None:
        if index == 2:
            pathlib.Path(args[3]).write_text(GOOD_CSV, encoding="utf-8")

    fake_run, calls = fake_run_factory(
        [(0, ""), (3, "l2d-indexer: 2 files were unreadable\n"), (0, ""), (0, "")],
        on_call=on_call,
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    # the completed index is NOT discarded: all four steps ran
    assert len(calls) == 4
    runs = sorted((tmp_path / "runs").iterdir())
    assert (runs[-1] / "remote_index.parquet").exists()
    assert (runs[-1] / "summary.txt").exists()
    assert result.exit_code == 3
    assert "unreadable" in (runs[-1] / "summary.txt").read_text()


def test_fetch_remote_index_failure_warns_about_remote_artifacts(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T042: hard failures still exit 2 but surface stranded remote artifacts."""
    fake_run, _calls = fake_run_factory([(0, ""), (1, "ssh: boom\n")])
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2
    assert "may remain" in result.output


def test_fetch_remote_index_corrupt_repatriated_csv_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T043: a corrupt repatriated CSV exits 2, not a pandas traceback."""

    def on_call(index: int, args: list[str]) -> None:
        if index == 2:
            pathlib.Path(args[3]).write_text(
                "paths;extensions;;broken;;columns;;\x00\x01", encoding="utf-8"
            )

    fake_run, _calls = fake_run_factory(
        [(0, ""), (0, ""), (0, ""), (0, "")], on_call=on_call
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2
    # T043 (issue #34): the exit-2 path must carry the clear message,
    # not just a different exit code from a pandas traceback.
    assert "cannot read repatriated index" in result.output


def test_fetch_remote_index_manifest_error_count(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """T049: sha-less repatriated rows land in the manifest error_count."""

    def on_call(index: int, args: list[str]) -> None:
        if index == 2:
            # one valid row, one sha-less row (unreadable at the source)
            pathlib.Path(args[3]).write_text(
                GOOD_CSV
                + "4,/mnt/photos/broken.jpg,jpg,broken.jpg,/mnt/photos,\n", encoding="utf-8"
            )

    fake_run, _calls = fake_run_factory(
        [(0, ""), (3, "l2d-indexer: 1 files were unreadable\n"), (0, ""), (0, "")],
        on_call=on_call,
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 3
    runs = sorted((tmp_path / "runs").iterdir())
    manifest = json.loads((runs[-1] / "manifest.json").read_text())
    assert manifest["error_count"] == 1
