# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the nas index loader (tasks.md T008)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lightroom_2_darktable import nas_index

if TYPE_CHECKING:
    import pathlib


def write_csv(path: pathlib.Path, rows: list[tuple[str, str]]) -> pathlib.Path:
    lines = [",paths,extensions,file_name,directory,sha"]
    for i, (p, sha) in enumerate(rows, start=3):
        name = p.rsplit("/", 1)[1]
        directory = p.rsplit("/", 1)[0]
        ext = name.rsplit(".", 1)[1].lower()
        lines.append(f"{i},{p},{ext},{name},{directory},{sha}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_load_nas_index(tmp_path) -> None:
    csv = write_csv(
        tmp_path / "relevant_files.csv",
        [("/mnt/photos/2018/a.jpg", "aa" * 32), ("/mnt/photos/2018/b.mov", "bb" * 32)],
    )
    frame = nas_index.load_nas_index(csv)
    records = {row["path"]: row for row in frame.to_dict("records")}
    a = records["/mnt/photos/2018/a.jpg"]
    assert a["source"] == "nas"
    assert a["sha256"] == "aa" * 32
    assert a["extension_class"] == "image"
    assert a["display_hint_path"] == "/Volumes/photos-new/2018/a.jpg"
    assert a["unmappable_path"] is False


def test_load_nas_index_unmappable(tmp_path) -> None:
    csv = write_csv(tmp_path / "relevant_files.csv", [("/srv/weird/c.jpg", "cc" * 32)])
    frame = nas_index.load_nas_index(csv)
    row = frame.to_dict("records")[0]
    assert row["display_hint_path"] is None
    assert row["unmappable_path"] is True


def test_load_nas_index_excluded_flag(tmp_path) -> None:
    csv = write_csv(
        tmp_path / "relevant_files.csv",
        [("/mnt/photos/bron-old/d.jpg", "dd" * 32)],
    )
    frame = nas_index.load_nas_index(csv)
    assert frame.to_dict("records")[0]["excluded_dir_match"] is True
