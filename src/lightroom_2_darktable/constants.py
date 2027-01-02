# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Personal constants for the lightroom-2-darktable qualification tool.

Everything here is specific to Chris's machines and libraries; minimal
abstraction is deliberate (spec: "encode pathing / names with minimal
abstraction").
"""

from __future__ import annotations

import pathlib

# --- Fixed paths (constitution Principle I: read-only inputs) ---

REFERENCE_ROOT = pathlib.Path("/Volumes/photos-new")
CATALOG_PATH = REFERENCE_ROOT / "2026_setup" / "consolidated" / "consolidated.lrcat"
# Repo-relative nas index produced on donnager (FR-015: reused, never re-hashed).
NAS_INDEX_PATH = pathlib.Path("lightroom-darktable-donnager-development/relevant_files.csv")

# --- Extension taxonomy (owner scope directive 2027-01-02; spec 002
# Clarifications, research R9/R11, tasks.md T002) ---
#
# config/taxonomy.yaml is the single source of truth (spec US4: no
# code-embedded rule tables; research R11, issue #67). These sets must
# stay in agreement with it, gated by the parametrized agreement test
# in tests/lightroom_2_darktable/exclusions_test.py.
#
# In scope (the known-file universe, spec 002 data-model.md
# FileRecord) is Lightroom-manageable content only: images (incl.
# psd), raws, and movies (incl. mp4). The notebook's "metadata
# companions" (pano, ai) and zip archives stay out of scope; xmp
# sidecars are the only metadata class and are ignored (FR-015: never
# indexed as known files, never bucketed). Out-of-scope extensions
# never enter CONTENT_EXTENSIONS.

IMAGE_EXTENSIONS = {"jpg", "tif", "tiff", "png", "heic", "bmp", "gif", "jpeg", "hdr", "psd"}
RAW_EXTENSIONS = {"cr2", "arw", "dng"}
METADATA_EXTENSIONS = {"xmp"}
MOVIE_EXTENSIONS = {"mov", "m4v", "avi", "mp4"}
# Out of scope entirely (research R11): no FileRecord rows. Carried here
# only so feature-001 reports can flag these files, never bucket them.
OUT_OF_SCOPE_EXTENSIONS = {"ai", "pano", "zip"}
# Reporting class for the out-of-scope zip archives.
ARCHIVE_EXTENSIONS = {"zip"}

CONTENT_EXTENSIONS = IMAGE_EXTENSIONS | RAW_EXTENSIONS | MOVIE_EXTENSIONS
# FileRecord.extension_class values forming the in-scope known-file
# universe (FR-005): images, raws, and movies. This is the class-level
# counterpart of CONTENT_EXTENSIONS and the single definition shared by
# classification, qualification, and reporting.
IN_SCOPE_CLASSES = frozenset({"image", "raw", "movie"})
# Feature-001 hashing/reporting set: content plus the report-only
# companions above (out-of-scope files are flagged, never bucketed).
RELEVANT_EXTENSIONS = (
    CONTENT_EXTENSIONS | METADATA_EXTENSIONS | ARCHIVE_EXTENSIONS | OUT_OF_SCOPE_EXTENSIONS
)

# --- Notebook discard rules (flags only — never scan filters, FR-001) ---

EXCLUDED_DIRS = (
    "/mnt/photos/chris-workcomputer-pictures-archive/IBM",
    "/mnt/photos/new/.dtrash/",
    "/mnt/photos/bron-old/",
    "/mnt/photos/new-lighroom/2024/2024-03-16/",
    "/mnt/photos/new-lighroom/2024/2024-03-14/",
    "/mnt/photos/new-lighroom/2024/2024-03-13/",
    "/mnt/photos/new-lighroom/2024/2024-03-15/",
)

# --- Display-hint mappings (FR-004: hints only, NEVER matching keys) ---
# On donnager the photos-new drive was mounted at /mnt/apfs; /mnt/photos was
# the nas. These mappings render plausible local hint paths for reports.

PATH_MAPPINGS = {
    "/mnt/photos": "/Volumes/photos-new",
    "/home/chris/Pictures": "/Volumes/photos-new/new-lighroom",
}
# The nas-local view of the same share (/srv/dev-disk-<id>/photos) is
# UNVERIFIED: the notebook only ever recorded it as an abbreviated
# placeholder that can never match a real path, so it is deliberately
# absent — never ship an unmatchable literal (issue #68). Nas-local
# /srv paths therefore surface as unmappable_path until the real root
# is confirmed and added here and in config/path-mappings.yaml
# (the two must stay byte-identical).


# Exclusion prefixes in every known path space: the notebook's original
# /mnt/photos view plus their display-hint (local) translations, so both
# old donnager-era indexes and fresh local indexes match.
# (Defined after display_hint below.)


def classify_extension(extension: str) -> str:
    """Classify a lowercased file extension into the notebook taxonomy.

    Args:
        extension: Lowercased extension without a leading dot.

    Returns:
        One of "image", "raw", "metadata", "movie", "archive", or "other"
        per data-model.md FileRecord.extension_class. Out-of-scope
        extensions (ai, pano) fall through to "other"; zip keeps its
        "archive" reporting class (out-of-scope files are flagged,
        never bucketed).
    """
    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in RAW_EXTENSIONS:
        return "raw"
    if extension in METADATA_EXTENSIONS:
        return "metadata"
    if extension in MOVIE_EXTENSIONS:
        return "movie"
    if extension in ARCHIVE_EXTENSIONS:
        return "archive"
    return "other"


def display_hint(path: str) -> str | None:
    """Translate a remote path into a local display-hint path.

    Args:
        path: Original path as seen at the source node (e.g. /mnt/photos/...).

    Returns:
        The best-guess local path, or None when no mapping rule matches
        (data-model.md FileRecord.unmappable_path).
    """
    for remote_root, local_root in PATH_MAPPINGS.items():
        if path == remote_root or path.startswith(remote_root + "/"):
            return local_root + path[len(remote_root) :]
    return None


def excluded_dir_match(path: str) -> bool:
    """Check whether a path falls under a notebook excluded directory.

    Matches the raw path OR its display-hint translation, because excluded
    directories are recorded in the notebook's ``/mnt/photos`` view while
    fresh locally-gathered indexes use ``/Volumes/photos-new`` paths that
    only align after translation. Nas-local ``/srv`` roots are unverified
    (see PATH_MAPPINGS above) and therefore never match.

    Args:
        path: Path as seen at the source node.

    Returns:
        True when any excluded-directory prefix matches (a discard-rule
        flag only; it MUST NOT be used as a scan filter — FR-001).
    """
    hint = display_hint(path) or path
    candidates = (path, hint)
    return any(
        candidate.startswith(prefix)
        for candidate in candidates
        for prefix in EXCLUDED_PREFIXES
    )

# Exclusion prefixes in every known path space (must follow display_hint).
EXCLUDED_PREFIXES = frozenset(
    d.rstrip("/") + "/"
    for d in list(EXCLUDED_DIRS)
    + [hint for hint in map(display_hint, EXCLUDED_DIRS) if hint is not None]
)
