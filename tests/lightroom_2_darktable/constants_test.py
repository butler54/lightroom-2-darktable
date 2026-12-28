# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the personal constants module (tasks.md T004)."""

from lightroom_2_darktable import constants


def test_taxonomy_images() -> None:
    assert constants.classify_extension("jpg") == "image"
    assert constants.classify_extension("jpeg") == "image"
    assert constants.classify_extension("hdr") == "image"


def test_taxonomy_raw_metadata_movie_archive() -> None:
    assert constants.classify_extension("cr2") == "raw"
    assert constants.classify_extension("xmp") == "metadata"
    assert constants.classify_extension("mov") == "movie"
    assert constants.classify_extension("zip") == "archive"


def test_taxonomy_other() -> None:
    assert constants.classify_extension("txt") == "other"
    assert constants.classify_extension("") == "other"


def test_content_and_relevant_sets() -> None:
    assert "xmp" not in constants.CONTENT_EXTENSIONS
    assert "cr2" in constants.CONTENT_EXTENSIONS
    assert "mov" in constants.CONTENT_EXTENSIONS
    assert "xmp" in constants.RELEVANT_EXTENSIONS
    assert (
        constants.IMAGE_EXTENSIONS | constants.RAW_EXTENSIONS | constants.MOVIE_EXTENSIONS
        == constants.CONTENT_EXTENSIONS
    )


def test_display_hint_mapping() -> None:
    assert constants.display_hint("/mnt/photos/2018/IMG.JPG") == "/Volumes/photos-new/2018/IMG.JPG"
    assert (
        constants.display_hint("/home/chris/Pictures/to_sort/x.jpg") == "/Volumes/photos-new/new-lighroom/to_sort/x.jpg"
    )


def test_display_hint_root_edge() -> None:
    assert constants.display_hint("/mnt/photos") == "/Volumes/photos-new"


def test_display_hint_unmappable() -> None:
    assert constants.display_hint("/srv/unknown/x.jpg") is None


def test_excluded_dir_match() -> None:
    assert constants.excluded_dir_match("/mnt/photos/bron-old/x.jpg")
    assert constants.excluded_dir_match("/mnt/photos/new-lighroom/2024/2024-03-16/y.jpg")
    # fresh nas-local paths match via their hint translation
    assert constants.excluded_dir_match(
        "/srv/dev-disk-by-uuid-b2ba6950-2f88-441c-b297-959b469c8b9c/photos/bron-old/x.jpg"
    )


def test_excluded_dir_no_match() -> None:
    assert not constants.excluded_dir_match("/mnt/photos/2018/x.jpg")
    assert not constants.excluded_dir_match("/mnt/photos/bron-oldish/x.jpg")
