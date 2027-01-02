# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: DOC201
"""Identity-index builder tests (specs/002 tasks.md T007/T010).

The index reuses existing SHA-256 matches (FR-002, research R7),
computes content hashes only for the unmatched image/raw remainder,
records ``hash-error`` rows for bucket 7 (FR-005, research R5), and
writes ``content_hash.parquet`` in the FileRecord shape plus the two
content-hash columns (data-model.md). All data is fixture/synthetic
(issue #62).
"""

from __future__ import annotations

import hashlib
import pathlib
import struct

import pandas as pd
import pytest

from lightroom_2_darktable import content_hash, content_index
from tests.lightroom_2_darktable.fixtures import tiff_builder

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "content"


def _sha256(data: bytes) -> str:
    """Hash fixture bytes the way the scanner does.

    Args:
        data: File contents.

    Returns:
        The sha256 hex digest.
    """
    return hashlib.sha256(data).hexdigest()


def _exif_app1() -> bytes:
    """Build a minimal EXIF APP1 segment (a metadata-only JPEG mutation)."""
    entry = struct.pack("<HHI", 274, 3, 1) + struct.pack("<H", 6).ljust(4, b"\x00")
    tiff = (
        b"II\x2a\x00"
        + struct.pack("<I", 8)
        + struct.pack("<H", 1)
        + entry
        + struct.pack("<I", 0)
    )
    return b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\x00\x00" + tiff


def _record(
    path: pathlib.Path,
    *,
    sha256: str | None = None,
    extension_class: str = "image",
) -> dict[str, object]:
    """Build one FileRecord-shaped row.

    Args:
        path: The file's path (its contents are hashed by the builder).
        sha256: The row's byte hash, when known.
        extension_class: The taxonomy class.

    Returns:
        A row mapping with the required index columns.
    """
    return {
        "source": "local",
        "path": path.as_posix(),
        "extension": path.suffix.lstrip(".").lower(),
        "extension_class": extension_class,
        "sha256": sha256,
    }


def _frame(records: list[dict[str, object]]) -> pd.DataFrame:
    """Wrap rows in a dataframe.

    Args:
        records: The row mappings.

    Returns:
        The index dataframe.
    """
    return pd.DataFrame.from_records(records)


@pytest.fixture
def files(tmp_path: pathlib.Path) -> pathlib.Path:
    """Write the identity fixture files and return their directory.

    Returns:
        The directory holding a.jpg, variant.jpg (metadata-mutated),
        broken.jpg (truncated), raw.tif, clip.mp4, and sidecar.xmp.
    """
    base = (FIXTURES / "base.jpg").read_bytes()
    (tmp_path / "a.jpg").write_bytes(base)
    (tmp_path / "variant.jpg").write_bytes(base[:2] + _exif_app1() + base[2:])
    (tmp_path / "broken.jpg").write_bytes(base[:-2])
    (tmp_path / "raw.tif").write_bytes(tiff_builder.build_tiff())
    (tmp_path / "clip.mp4").write_bytes(b"\x00\x00\x00\x20ftypmp42" + bytes(12))
    (tmp_path / "sidecar.xmp").write_bytes(b"<x:xmpmeta/>")
    return tmp_path


def test_matched_rows_are_reused(files: pathlib.Path) -> None:
    base = (files / "a.jpg").read_bytes()
    movie = (files / "clip.mp4").read_bytes()
    frame = _frame([
        _record(files / "a.jpg", sha256=_sha256(base)),
        _record(files / "clip.mp4", sha256=_sha256(movie), extension_class="movie"),
    ])
    result = content_index.build_content_hash_index(
        frame, matched_shas={_sha256(base), _sha256(movie)}
    )
    assert result["content_hash_status"].tolist() == ["reused", "reused"]
    assert result["content_hash"].isna().all()


def test_unmatched_image_rows_are_computed(files: pathlib.Path) -> None:
    base = (files / "a.jpg").read_bytes()
    raw = (files / "raw.tif").read_bytes()
    frame = _frame([
        _record(files / "a.jpg", sha256=_sha256(base)),
        _record(
            files / "variant.jpg", sha256=_sha256((files / "variant.jpg").read_bytes())
        ),
        _record(files / "raw.tif", sha256=_sha256(raw), extension_class="raw"),
    ])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].tolist() == ["computed"] * 3
    expected = content_hash.content_hash(base)
    assert result["content_hash"].tolist() == [
        expected,
        expected,  # metadata-mutated copy shares identity (FR-001)
        content_hash.content_hash(raw),
    ]


def test_hash_error_rows_are_flagged_for_bucket_7(files: pathlib.Path) -> None:
    frame = _frame([
        _record(files / "a.jpg"),
        _record(
            files / "broken.jpg", sha256=_sha256((files / "broken.jpg").read_bytes())
        ),
    ])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].tolist() == ["computed", "error"]
    assert result.loc[1, "content_hash"] is None
    # The bucket-7 selection (FR-005) finds exactly the damaged row.
    assert content_index.error_paths(result) == [(files / "broken.jpg").as_posix()]


def test_missing_file_is_an_error(files: pathlib.Path) -> None:
    frame = _frame([_record(files / "ghost.jpg")])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].tolist() == ["error"]
    assert content_index.error_paths(result) == [(files / "ghost.jpg").as_posix()]


def test_movie_rows_are_not_needed(files: pathlib.Path) -> None:
    frame = _frame([
        _record(files / "clip.mp4", extension_class="movie"),
    ])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].tolist() == ["not-needed"]
    assert result["content_hash"].isna().all()


def test_non_content_rows_have_null_status(files: pathlib.Path) -> None:
    frame = _frame([
        _record(files / "sidecar.xmp", extension_class="metadata"),
    ])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].isna().all()
    assert result["content_hash"].isna().all()


def test_null_sha256_rows_are_still_hashed(files: pathlib.Path) -> None:
    frame = _frame([_record(files / "a.jpg", sha256=None)])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert result["content_hash_status"].tolist() == ["computed"]
    assert result["content_hash"].tolist() == [
        content_hash.content_hash((files / "a.jpg").read_bytes())
    ]


def test_columns_and_order_preserved(files: pathlib.Path) -> None:
    frame = _frame([
        _record(files / "a.jpg"),
        _record(files / "clip.mp4", extension_class="movie"),
        _record(files / "broken.jpg"),
    ])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    assert list(result.columns) == [
        *frame.columns,
        "content_hash",
        "content_hash_status",
    ]
    assert result["path"].tolist() == frame["path"].tolist()


def test_load_index_roundtrip(tmp_path: pathlib.Path) -> None:
    index_path = tmp_path / "file_index.parquet"
    frame = _frame([_record(tmp_path / "a.jpg", sha256="0" * 64)])
    frame.to_parquet(index_path, index=False)
    loaded = content_index.load_index(index_path)
    pd.testing.assert_frame_equal(loaded, frame)


def test_load_index_missing_file_raises(tmp_path: pathlib.Path) -> None:
    with pytest.raises(FileNotFoundError):
        content_index.load_index(tmp_path / "absent.parquet")


def test_load_index_wrong_shape_raises(tmp_path: pathlib.Path) -> None:
    index_path = tmp_path / "wrong_shape.parquet"
    pd.DataFrame({"path": []}).to_parquet(index_path, index=False)
    with pytest.raises(ValueError, match="extension_class"):
        content_index.load_index(index_path)


def test_write_content_hash_index(tmp_path: pathlib.Path) -> None:
    frame = _frame([_record(tmp_path / "a.jpg")])
    result = content_index.build_content_hash_index(frame, matched_shas=set())
    run = tmp_path / "run"
    run.mkdir()
    written = content_index.write_content_hash_index(result, run)
    assert written == run / "content_hash.parquet"
    assert written.exists()
    pd.testing.assert_frame_equal(pd.read_parquet(written), result)


def test_error_paths_without_status_column_raises(tmp_path: pathlib.Path) -> None:
    frame = _frame([_record(tmp_path / "a.jpg")])
    with pytest.raises(ValueError, match="content_hash_status"):
        content_index.error_paths(frame)
