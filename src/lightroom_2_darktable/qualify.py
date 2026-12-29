# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Qualification tables: missing, unknown, companions, duplicates (US1).

All functions are pure dataframe transformations over read-only inputs —
no writes, no moves, no deletions (constitution Principles III/IV).
"""

from __future__ import annotations

import pandas as pd

from lightroom_2_darktable import constants

SIDECAR_CLASSES = {"image", "raw"}
CONTENT_CLASSES = {"image", "raw", "movie"}
# A duplicate group needs at least two known copies (data-model.md duplicates).
MIN_DUPLICATE_GROUP = 2


def missing_on_disk(images: pd.DataFrame, index: pd.DataFrame) -> pd.DataFrame:
    """Catalog images with no matching file on disk (FR-005).

    Args:
        images: LightroomImage rows from :func:`catalog.load_images`.
        index: Local FileRecord rows from :func:`scanner.scan_volume`.

    Returns:
        Rows of images whose ``full_path`` is absent from the local index,
        carrying ``full_path``, ``id_local``, ``pick``, ``in_collection``,
        and ``collection_ids`` (data-model.md missing_on_disk).
    """
    on_disk = set(index["path"])
    missing = images[~images["full_path"].isin(on_disk)]
    return missing[
        ["full_path", "id_local", "pick", "in_collection", "collection_ids"]
    ].reset_index(drop=True)


def unknown_to_lightroom(images: pd.DataFrame, index: pd.DataFrame) -> pd.DataFrame:
    """Content files on disk not referenced by the catalog (FR-006).

    Args:
        images: LightroomImage rows.
        index: Local FileRecord rows.

    Returns:
        Local content-class (image/raw/movie) FileRecord rows whose path is
        not any catalog ``full_path``.
    """
    known = set(images["full_path"])
    content = index[index["extension_class"].isin(CONTENT_CLASSES)]
    return content[~content["path"].isin(known)].reset_index(drop=True)


def companions(images: pd.DataFrame, index: pd.DataFrame) -> pd.DataFrame:
    """Report XMP sidecar gaps in both directions (FR-008, research R8).

    A sidecar for image ``X`` is expected at ``<dir>/<stem>.xmp``.

    Args:
        images: LightroomImage rows.
        index: Local FileRecord rows.

    Returns:
        Rows with ``path``, ``issue`` (``missing_sidecar`` or
        ``orphan_sidecar``), and ``extension_class``.
    """
    local_paths = set(index["path"])
    # same-directory files by stem, for companion lookups
    stems: dict[str, set[str]] = {}
    for row in index.to_dict("records"):
        path = row["path"]
        stem = str(path.rsplit("/", 1)[-1]).rsplit(".", 1)[0]
        directory = str(path.rsplit("/", 1)[0])
        stems.setdefault(f"{directory}/{stem}", set()).add(str(row["extension_class"]))

    issues: list[dict[str, object]] = []
    # T036: catalogued paths reported by the catalog loop so the local
    # loop does not emit a duplicate row for the same file.
    catalog_reported: set[str] = set()

    catalog_images = images[
        images["full_path"].map(
            lambda p: str(p).rsplit(".", 1)[-1].lower()
            in constants.IMAGE_EXTENSIONS | constants.RAW_EXTENSIONS
        )
    ]
    for row in catalog_images.to_dict("records"):
        full_path = str(row["full_path"])
        stem = full_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        sidecar = f"{full_path.rsplit('/', 1)[0]}/{stem}.xmp"
        if sidecar not in local_paths:
            # T036: real class, not a hardcoded "image"
            extension = full_path.rsplit(".", 1)[-1].lower()
            issues.append(
                {
                    "path": full_path,
                    "issue": "missing_sidecar",
                    "extension_class": constants.classify_extension(extension),
                }
            )
            catalog_reported.add(full_path)

    for row in index.to_dict("records"):
        path = str(row["path"])
        extension_class = str(row["extension_class"])
        if extension_class not in SIDECAR_CLASSES:
            continue
        if path in catalog_reported:
            continue
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        sidecar = f"{path.rsplit('/', 1)[0]}/{stem}.xmp"
        if sidecar not in local_paths:
            issues.append(
                {"path": path, "issue": "missing_sidecar", "extension_class": extension_class}
            )

    for row in index.to_dict("records"):
        path = str(row["path"])
        if str(row["extension"]) != "xmp":
            continue
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        directory = path.rsplit("/", 1)[0]
        key = f"{directory}/{stem}"
        if not stems.get(key, set()) & SIDECAR_CLASSES:
            issues.append(
                {"path": path, "issue": "orphan_sidecar", "extension_class": "metadata"}
            )

    return pd.DataFrame(issues, columns=["path", "issue", "extension_class"])


def duplicates(
    local_index: pd.DataFrame, nas_index: pd.DataFrame, images: pd.DataFrame
) -> pd.DataFrame:
    """Group known copies by SHA-256 across local and nas sources (FR-007).

    Every member is flagged ``source=local|nas`` and carries
    consolidated-catalog context. Nas members are joined by hash to local
    files and then to the catalog (research R7); members with no local copy
    get null catalog context.

    Args:
        local_index: Local FileRecord rows.
        nas_index: Nas FileRecord rows (source="nas").
        images: LightroomImage rows from the consolidated catalog only —
            the notebook's stale flags are never used.

    Returns:
        Rows with ``sha256``, ``member_count``, ``source``, ``path``,
        ``display_hint_path``, ``in_consolidated_catalog``,
        ``collection_member``, and ``pick`` (data-model.md duplicates).
    """
    local = (
        local_index[local_index["sha256"].notna()]
        .sort_values("path")
        .reset_index(drop=True)
    )
    nas = nas_index[nas_index["sha256"].notna()].reset_index(drop=True)

    catalog_paths = set(images["full_path"])
    ctx = images[["full_path", "in_collection", "pick"]].copy()

    local = local.merge(
        ctx, left_on="path", right_on="full_path", how="left"
    ).drop(columns=["full_path"])
    local["in_consolidated_catalog"] = local["path"].isin(catalog_paths)
    # NaN-safe: catalogued rows take their value, others are False.
    local["collection_member"] = local["in_collection"].eq(True)
    local["pick"] = local["pick"].where(local["in_consolidated_catalog"])

    # R7 join key: nas member context comes from a local record sharing its
    # sha; prefer a catalog-referenced match over a non-catalogued one.
    ctx_cols = ["sha256", "in_consolidated_catalog", "collection_member", "pick"]
    ordered = local.sort_values(
        ["sha256", "in_consolidated_catalog"], ascending=[True, False]
    )
    nas_ctx = ordered[ctx_cols].drop_duplicates("sha256")
    nas = nas.merge(nas_ctx, on="sha256", how="left")
    nas["in_consolidated_catalog"] = nas["in_consolidated_catalog"].eq(True)

    members = pd.concat(
        [
            local[
                [
                    "sha256",
                    "source",
                    "path",
                    "display_hint_path",
                    "in_consolidated_catalog",
                    "collection_member",
                    "pick",
                ]
            ],
            nas[
                [
                    "sha256",
                    "source",
                    "path",
                    "display_hint_path",
                    "in_consolidated_catalog",
                    "collection_member",
                    "pick",
                ]
            ],
        ],
        ignore_index=True,
    )
    counts = members.groupby("sha256")["path"].transform("count")
    members = members[counts >= MIN_DUPLICATE_GROUP].copy()
    members.insert(1, "member_count", counts[members.index].astype("int64"))
    return members.sort_values(["sha256", "source", "path"]).reset_index(drop=True)
