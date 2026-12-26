# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the XDG output writer (tasks.md T005)."""

import json
import pathlib

import pandas as pd

from lightroom_2_darktable import outputs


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
