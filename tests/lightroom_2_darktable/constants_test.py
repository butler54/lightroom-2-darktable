# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the personal constants module (tasks.md T002)."""

from lightroom_2_darktable import classify, constants


def test_taxonomy_images() -> None:
    assert constants.classify_extension("jpg") == "image"
    assert constants.classify_extension("jpeg") == "image"
    assert constants.classify_extension("hdr") == "image"
    # T002: psd is Lightroom-manageable, so it is in scope as an image
    assert constants.classify_extension("psd") == "image"


def test_taxonomy_raw_metadata_movie_archive() -> None:
    assert constants.classify_extension("cr2") == "raw"
    # xmp is ignored: "metadata" is a reporting class only — sidecars
    # are never indexed as known files and never bucketed (FR-015)
    assert constants.classify_extension("xmp") == "metadata"
    assert constants.classify_extension("mov") == "movie"
    # T002: mp4 is Lightroom-manageable, so it is in scope as a movie
    assert constants.classify_extension("mp4") == "movie"
    # zip stays out of scope; "archive" is a reporting class only
    assert constants.classify_extension("zip") == "archive"


def test_taxonomy_other() -> None:
    assert constants.classify_extension("txt") == "other"
    assert constants.classify_extension("") == "other"
    # ai/pano are out of scope (taxonomy.yaml, research R11): they get
    # no in-scope reporting class, so they classify as "other"
    assert constants.classify_extension("ai") == "other"
    assert constants.classify_extension("pano") == "other"


def test_in_scope_classes_have_one_shared_definition() -> None:
    # classify.IN_SCOPE_CLASSES remains a compatibility alias for callers
    # (including primaries) that import the universe from classify.
    assert classify.IN_SCOPE_CLASSES is constants.IN_SCOPE_CLASSES


def test_scope_content_is_the_known_file_universe() -> None:
    # spec 002 data-model.md FileRecord: the known-file universe is the
    # in-scope image/movie subset only — images (incl. psd), raws, and
    # movies (incl. mp4).
    assert "psd" in constants.IMAGE_EXTENSIONS
    assert "mp4" in constants.MOVIE_EXTENSIONS
    assert "cr2" in constants.CONTENT_EXTENSIONS
    assert "mov" in constants.CONTENT_EXTENSIONS
    # ai/pano/zip are out of scope and xmp is ignored: never content,
    # never known files, never bucketed
    for extension in ("ai", "pano", "zip", "xmp"):
        assert extension not in constants.CONTENT_EXTENSIONS
    # psd moved out of the (report-only) metadata companions
    assert "psd" not in constants.METADATA_EXTENSIONS


def test_content_and_relevant_sets() -> None:
    assert (
        constants.IMAGE_EXTENSIONS | constants.RAW_EXTENSIONS | constants.MOVIE_EXTENSIONS
        == constants.CONTENT_EXTENSIONS
    )
    # feature-001 hashing/reporting set: content plus the report-only
    # companions (metadata sidecars, out-of-scope archives/extensions)
    assert (
        constants.CONTENT_EXTENSIONS
        | constants.METADATA_EXTENSIONS
        | constants.ARCHIVE_EXTENSIONS
        | constants.OUT_OF_SCOPE_EXTENSIONS
        == constants.RELEVANT_EXTENSIONS
    )
    # the reconciliation (issue #67) keeps RELEVANT_EXTENSIONS membership
    # unchanged: xmp/ai/pano/zip stay report-only, never content
    for extension in ("xmp", "ai", "pano", "zip"):
        assert extension in constants.RELEVANT_EXTENSIONS
        assert extension not in constants.CONTENT_EXTENSIONS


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
    # fresh local paths match via their display-hint translation
    assert constants.excluded_dir_match("/Volumes/photos-new/bron-old/x.jpg")


def test_excluded_dir_no_match() -> None:
    assert not constants.excluded_dir_match("/mnt/photos/2018/x.jpg")
    assert not constants.excluded_dir_match("/mnt/photos/bron-oldish/x.jpg")
    # nas-local roots are unverified (issue #68): the unmatchable
    # placeholder mapping is gone, so /srv paths match nothing
    assert not constants.excluded_dir_match("/srv/dev-disk-b.../photos/bron-old/x.jpg")
