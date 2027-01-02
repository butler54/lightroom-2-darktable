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

GOOD_HASH_CSV = "path,content_hash,status\n/mnt/photos/a.jpg,cafe,computed\n"

HASH_ERROR_CSV = (
    "path,content_hash,status\n"
    "/mnt/photos/a.jpg,cafe,computed\n"
    "/mnt/photos/broken.jpg,,error\n"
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
    # issue #102: the scp source must resolve to the real script in the
    # package layout (the old cli/remote/indexer.py path did not exist).
    assert pathlib.Path(calls[0][2]).is_file()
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


def test_fetch_remote_index_missing_indexer_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #102: a missing local indexer exits 2 before any SSH/SCP."""
    fake_run, calls = fake_run_factory([(0, "")] * 4)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    # point the package root at a scratch tree with no remote/ scripts
    monkeypatch.setattr(cli, "_PACKAGE_ROOT", tmp_path)
    result = runner.invoke(
        cli.app,
        ["fetch-remote-index", "--host", "user@example", "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2
    assert calls == []  # nothing is shipped
    # the error names the expected path (rich may wrap it, so compare
    # against the whitespace-stripped output)
    collapsed = "".join(result.output.split())
    assert "doesnotexist" in collapsed
    assert (tmp_path / "remote" / "indexer.py").as_posix() in collapsed


# --- l2d content-hash-remote (issue #89, FR-011) ---


def _compare_parquet(path: pathlib.Path, shas: list[str]) -> pathlib.Path:
    """Write a compare-index parquet holding matched sha256 digests.

    Args:
        path: Destination parquet path.
        shas: Matched SHA-256 digests.

    Returns:
        The written path.
    """
    pd.DataFrame({"sha256": shas}).to_parquet(path)
    return path


def test_content_hash_remote_happy_path(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89/#102: set up, scp x3, ssh run, scp back, clean up."""
    compare = _compare_parquet(tmp_path / "compare.parquet", ["aa" * 32])

    def on_call(index: int, args: list[str]) -> None:
        # the sixth step (index 5) is the repatriating scp: materialize
        # the CSV at the local destination.
        if index == 5:
            pathlib.Path(args[3]).write_text(GOOD_HASH_CSV, encoding="utf-8")

    fake_run, calls = fake_run_factory([(0, "")] * 7, on_call=on_call)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output

    # order: ssh mkdir, scp hasher, scp parser, scp matched shas, ssh
    # run, scp csv back, ssh cleanup — remote files are never read per
    # file. The per-run remote directory keeps the loader's required
    # ``content_hasher.py``/``content_hash.py`` basenames isolated.
    prefixes = [call[0] for call in calls]
    assert prefixes == ["ssh", "scp", "scp", "scp", "ssh", "scp", "ssh"]
    assert calls[0][:3] == ["ssh", "user@example", "mkdir"]
    remote_dir = calls[0][3]
    assert remote_dir.startswith("/tmp/l2d-content-hash-")
    assert calls[1][3] == f"user@example:{remote_dir}/content_hasher.py"
    assert calls[2][3] == f"user@example:{remote_dir}/content_hash.py"
    assert calls[3][3] == f"user@example:{remote_dir}/matched_shas.txt"
    # issue #102: every shipped source must resolve to a real file in
    # the package layout (the old cli/remote/... and cli/content_hash.py
    # paths did not exist).
    assert pathlib.Path(calls[1][2]).is_file()
    assert pathlib.Path(calls[2][2]).is_file()
    assert pathlib.Path(calls[3][2]).is_file()
    # the SAME stdlib-only parser used locally is shipped to the node
    assert calls[2][2].endswith("content_hash.py")
    # the matched-sha file shipped to the node carries the compare
    # index's digest (only the unmatched remainder is hashed there)
    matched_text = pathlib.Path(calls[3][2]).read_text(encoding="utf-8")
    assert "aa" * 32 in matched_text.split()
    # the hasher runs on the node itself, against the node's own index
    assert calls[4][1] == "user@example"
    assert calls[4][2] == "python3"
    assert calls[4][3] == f"{remote_dir}/content_hasher.py"
    assert calls[4][4] == "/tmp/node-index.csv"
    assert calls[4][5] == f"{remote_dir}/matched_shas.txt"
    assert calls[4][6] == f"{remote_dir}/content_hashes.csv"
    # cleanup removes the whole per-run remote directory
    assert calls[6][2:] == ["rm", "-r", remote_dir]

    # the repatriated CSV became a parquet table in the run dir
    runs = sorted((tmp_path / "runs").iterdir())
    table = runs[-1] / "remote_content_hash.parquet"
    assert table.exists()
    frame = pd.read_parquet(table)
    assert len(frame) == 1
    assert frame.iloc[0]["content_hash"] == "cafe"
    assert frame.iloc[0]["status"] == "computed"


def test_content_hash_remote_missing_scripts_exit_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #102: missing local scripts exit 2 before any SSH/SCP."""
    fake_run, calls = fake_run_factory([(0, "")] * 6)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    # point the package root at a scratch tree with no remote/ scripts
    monkeypatch.setattr(cli, "_PACKAGE_ROOT", tmp_path)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert calls == []  # nothing is shipped
    assert not (tmp_path / "runs").exists()  # no run-dir side effect
    # the error names the expected path (rich may wrap it, so compare
    # against the whitespace-stripped output)
    collapsed = "".join(result.output.split())
    assert "doesnotexist" in collapsed
    assert (tmp_path / "remote" / "content_hasher.py").as_posix() in collapsed


def test_content_hash_remote_hash_errors_exit_3(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89: remote exit 3 (hash-error rows) still repatriates and exits 3."""

    def on_call(index: int, args: list[str]) -> None:
        if index == 5:
            pathlib.Path(args[3]).write_text(HASH_ERROR_CSV, encoding="utf-8")

    fake_run, _calls = fake_run_factory(
        [(0, "")] * 4
        + [
            (3, "l2d-content-hasher: hash error for /mnt/photos/broken.jpg\n"),
            (0, ""),
            (0, ""),
        ],
        on_call=on_call,
    )
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 3
    runs = sorted((tmp_path / "runs").iterdir())
    assert (runs[-1] / "remote_content_hash.parquet").exists()
    manifest = json.loads((runs[-1] / "manifest.json").read_text())
    assert manifest["error_count"] == 1


def test_content_hash_remote_without_compare_index_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89: no --compare-index refuses before anything is shipped."""
    fake_run, calls = fake_run_factory([(0, "")] * 6)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert calls == []  # nothing is shipped


def test_content_hash_remote_missing_remote_index_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89: --remote-index is a required input (exit 2 when absent)."""
    fake_run, calls = fake_run_factory([(0, "")] * 6)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert calls == []


def test_content_hash_remote_ssh_failure_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89: a failed remote step exits 2 with a clear message."""
    fake_run, calls = fake_run_factory([(0, ""), (1, "ssh: connect failed\n")])
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert len(calls) == 2  # no further steps after the failure
    assert "may remain" in result.output


def test_content_hash_remote_corrupt_repatriated_csv_exits_2(
    tmp_path: pathlib.Path, monkeypatch: Any
) -> None:
    """Issue #89: a wrong-shape repatriated CSV exits 2, not a pandas traceback."""

    def on_call(index: int, args: list[str]) -> None:
        if index == 5:
            pathlib.Path(args[3]).write_text("foo,bar\n1,2\n", encoding="utf-8")

    fake_run, _calls = fake_run_factory([(0, "")] * 7, on_call=on_call)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash-remote",
            "--host",
            "user@example",
            "--remote-index",
            "/tmp/node-index.csv",
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "missing required columns" in " ".join(result.output.split())
