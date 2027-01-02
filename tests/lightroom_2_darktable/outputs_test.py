# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the XDG output writer (tasks.md T005)."""

import datetime
import json
import pathlib

import pandas as pd
import pytest

from lightroom_2_darktable import catalog, outputs, qualify, scanner
from lightroom_2_darktable.__about__ import __version__


def test_run_dir_is_under_data_home(tmp_path: pathlib.Path) -> None:
    run = outputs.new_run_dir(tmp_path)
    # data-model.md: outputs live under <data_dir>/runs/<UTC-timestamp>/
    assert run.parent == tmp_path / "runs"
    assert run.exists()
    assert run.name[:1].isdigit()  # UTC-timestamped directory name


def test_write_table_round_trip(tmp_path: pathlib.Path) -> None:
    run = outputs.new_run_dir(tmp_path)
    frame = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    path = outputs.write_table(frame, "missing_on_disk", run)
    assert path.name == "missing_on_disk.parquet"
    loaded = pd.read_parquet(path)
    pd.testing.assert_frame_equal(loaded, frame)


def test_manifest_records_provenance(tmp_path: pathlib.Path) -> None:
    run = outputs.new_run_dir(tmp_path)
    manifest = outputs.write_manifest(
        run,
        inputs={"catalog": "/tmp/cat.lrcat"},
        row_counts={"missing_on_disk": 3},
        error_count=1,
    )
    assert manifest.exists()
    assert manifest == run / "manifest.json"
    data = json.loads(manifest.read_text())
    assert data["inputs"]["catalog"] == "/tmp/cat.lrcat"
    assert data["row_counts"]["missing_on_disk"] == 3
    assert data["error_count"] == 1
    assert "timestamp" in data
    # data-model.md manifest: tool version is provenance (T032)
    assert data["tool_version"] == __version__


def test_qualification_outputs_stable(tree, lrcat) -> None:
    """SC-005: two full runs produce equivalent tables (ignoring timestamps)."""

    run_a = outputs.new_run_dir(tree.parent / "out-a")
    run_b = outputs.new_run_dir(tree.parent / "out-b")
    for run in (run_a, run_b):
        index = scanner.scan_volume(tree)
        outputs.write_table(index, "file_index", run)
        images = catalog.load_images(lrcat)
        outputs.write_table(qualify.missing_on_disk(images, index), "missing_on_disk", run)
        outputs.write_table(
            qualify.unknown_to_lightroom(images, index), "unknown_to_lightroom", run
        )

    for name in ("file_index", "missing_on_disk", "unknown_to_lightroom"):
        frame_a = pd.read_parquet(run_a / f"{name}.parquet")
        frame_b = pd.read_parquet(run_b / f"{name}.parquet")
        pd.testing.assert_frame_equal(frame_a, frame_b)


def _make_run(base: pathlib.Path, name: str) -> pathlib.Path:
    run = base / "runs" / name
    run.mkdir(parents=True)
    return run


def test_find_latest_table_picks_newest_run(tmp_path: pathlib.Path) -> None:
    """T044: default --index resolution picks the newest run's table."""
    frame = pd.DataFrame({"path": [], "sha256": []})
    outputs.write_table(frame, "file_index", _make_run(tmp_path, "20260101T000000Z"))
    newest = _make_run(tmp_path, "20260102T000000Z")
    outputs.write_table(frame, "file_index", newest)
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == newest


def test_find_latest_table_none_when_no_runs(tmp_path: pathlib.Path) -> None:
    """T044: no runs root means no default index (None)."""
    assert outputs.find_latest_table("file_index", tmp_path) is None


def test_find_latest_table_skips_runs_without_table(tmp_path: pathlib.Path) -> None:
    """T044: a run missing the table does not hide older runs that have it."""
    with_table = _make_run(tmp_path, "20260101T000000Z")
    outputs.write_table(
        pd.DataFrame({"path": [], "sha256": []}), "file_index", with_table
    )
    _make_run(tmp_path, "20260102T000000Z")  # newer run, no parquet inside
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == with_table


def test_new_run_dir_same_timestamp_unique(tmp_path: pathlib.Path) -> None:
    """T048: same-timestamp calls never collapse into one run directory."""
    frozen = datetime.datetime(2026, 12, 29, 4, 30, 15, 123456, tzinfo=datetime.UTC)
    first = outputs.new_run_dir(tmp_path, now=frozen)
    second = outputs.new_run_dir(tmp_path, now=frozen)
    stamp = frozen.strftime("%Y%m%dT%H%M%S%fZ")
    assert first.name == stamp
    assert second.name == f"{stamp}-1"
    assert first.exists()
    assert second.exists()


def test_new_run_dir_retries_after_competing_creator(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T048: a competing creator's FileExistsError advances the suffix."""
    frozen = datetime.datetime(2026, 12, 29, 4, 30, 15, 123456, tzinfo=datetime.UTC)
    stamp = frozen.strftime("%Y%m%dT%H%M%S%fZ")
    target = tmp_path / "runs" / stamp
    real_mkdir = pathlib.Path.mkdir
    competed = False

    def competing_mkdir(self: pathlib.Path, *args, **kwargs) -> None:
        nonlocal competed
        if self == target and not competed:
            competed = True
            real_mkdir(self, *args, **kwargs)
            raise FileExistsError(self)
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "mkdir", competing_mkdir)
    run = outputs.new_run_dir(tmp_path, now=frozen)
    assert run.name == f"{stamp}-1"
    assert run.is_dir()
    assert target.is_dir()


def test_new_run_dir_collision_beyond_nine(tmp_path: pathlib.Path) -> None:
    """T048: >9 same-timestamp collisions still yield fresh, ordered dirs."""
    frozen = datetime.datetime(2026, 12, 29, 4, 30, 15, tzinfo=datetime.UTC)
    run_dirs = [outputs.new_run_dir(tmp_path, now=frozen) for _ in range(12)]
    names = [run.name for run in run_dirs]
    assert len(set(names)) == 12
    assert names[-1] == f"{frozen.strftime('%Y%m%dT%H%M%S%fZ')}-11"
    # Put tables in -9, -10, and -11 so lexicographic ordering would
    # incorrectly select -9 instead of the numerically newest -11.
    frame = pd.DataFrame({"path": [], "sha256": []})
    for index in (9, 10, 11):
        outputs.write_table(frame, "file_index", run_dirs[index])
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == run_dirs[11]


def test_find_latest_table_mixed_legacy_and_new_names(tmp_path: pathlib.Path) -> None:
    """T048/T044: legacy `...SSZ` and microsecond names order by time."""
    frame = pd.DataFrame({"path": [], "sha256": []})
    legacy = _make_run(tmp_path, "20260101T000000Z")
    outputs.write_table(frame, "file_index", legacy)
    new = _make_run(tmp_path, "20260101T000000123456Z")
    outputs.write_table(frame, "file_index", new)
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == new


def test_find_latest_table_zero_microsecond_beats_legacy(
    tmp_path: pathlib.Path,
) -> None:
    """T048: an explicit zero-fraction microsecond name outranks legacy."""
    frame = pd.DataFrame({"path": [], "sha256": []})
    legacy = _make_run(tmp_path, "20260101T000000Z")
    outputs.write_table(frame, "file_index", legacy)
    new = _make_run(tmp_path, "20260101T000000000000Z")
    outputs.write_table(frame, "file_index", new)
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == new


def test_find_latest_table_ignores_invalid_timestamps(tmp_path: pathlib.Path) -> None:
    """T048: timestamp-shaped invalid names do not abort run lookup."""
    frame = pd.DataFrame({"path": [], "sha256": []})
    for name in ("20261301T000000Z", "20260230T000000Z"):
        invalid = _make_run(tmp_path, name)
        outputs.write_table(frame, "file_index", invalid)
    valid = _make_run(tmp_path, "20260101T000000123456Z")
    outputs.write_table(frame, "file_index", valid)
    found = outputs.find_latest_table("file_index", tmp_path)
    assert found is not None
    assert found.parent == valid
