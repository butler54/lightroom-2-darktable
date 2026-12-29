# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Replication scorecard: nas index vs local reference set (US2, FR-009).

Matching is by SHA-256 alone; paths are display hints, never keys. The
notebook's discard-rule inputs are recorded as columns so intentional
discards stay distinguishable from failed replication (research R6).
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from lightroom_2_darktable import constants


def _catalog_context_by_sha(
    local_index: pd.DataFrame, images: pd.DataFrame
) -> dict[str, tuple[bool | None, float | None]]:
    """Map each local sha to its consolidated-catalog context (research R7).

    Prefers a catalog-referenced local record when several share a sha.

    Args:
        local_index: Local FileRecord rows.
        images: LightroomImage rows from the consolidated catalog.

    Returns:
        Mapping of sha256 to (collection_member, pick).
    """
    catalog_paths = set(images["full_path"])
    local = (
        local_index[local_index["sha256"].notna()]
        .sort_values("path")
        .reset_index(drop=True)
    )
    ctx = images[["full_path", "in_collection", "pick"]]
    merged = local.merge(ctx, left_on="path", right_on="full_path", how="left")
    merged["in_catalog"] = merged["path"].isin(catalog_paths)

    context: dict[str, tuple[bool | None, float | None]] = {}
    for row in merged.sort_values(
        ["sha256", "in_catalog"], ascending=[True, False]
    ).to_dict("records"):
        sha = str(row["sha256"])
        if sha not in context:
            member = bool(row["in_collection"]) if row["in_catalog"] else False
            pick = float(row["pick"]) if row["in_catalog"] else None
            context[sha] = (member, pick)
    return context


def replication(
    nas_index: pd.DataFrame, local_index: pd.DataFrame, images: pd.DataFrame
) -> pd.DataFrame:
    """Score replication of every nas index entry against the local index.

    Args:
        nas_index: Nas FileRecord rows (source="nas", sha256 precomputed —
            FR-015; the nas is never contacted).
        local_index: Local FileRecord rows.
        images: LightroomImage rows from the consolidated catalog.

    Returns:
        One row per nas entry (SC-003): ``nas_path``, ``sha256``,
        ``display_hint_path``, ``unmappable_path`` (nas path matched no
        PathMapping root, T031), ``extension``, ``extension_class``,
        ``status`` (``replicated`` | ``missing-locally`` |
        ``not-relevant``), ``unhashed_source`` (sha missing — file was
        unreadable at the source node, T047), ``matched_local_paths``,
        ``hint_path_matched``, ``excluded_dir_match``,
        ``collection_member``, ``pick``, ``expected_discarded``
        (data-model.md replication).
    """
    local_paths_by_sha: dict[str, list[str]] = {}
    for row in local_index[local_index["sha256"].notna()].to_dict("records"):
        sha = str(row["sha256"])
        local_paths_by_sha.setdefault(sha, []).append(str(row["path"]))
    for paths in local_paths_by_sha.values():
        paths.sort()

    context = _catalog_context_by_sha(local_index, images)

    records: list[dict[str, Any]] = []
    for row in nas_index.to_dict("records"):
        sha = str(row["sha256"]) if not pd.isna(row["sha256"]) else ""
        relevant = str(row["extension"]) in constants.RELEVANT_EXTENSIONS
        matched = local_paths_by_sha.get(sha, []) if sha else []
        hint = row["display_hint_path"]

        if not relevant:
            status = "not-relevant"
        elif matched:
            status = "replicated"
        else:
            status = "missing-locally"

        # T047: sha missing means the file was unreadable at the source
        # node — flag it so the scorecard never silently folds source
        # errors into genuine replication gaps.
        unhashed_source = not sha

        member, pick = (
            context.get(sha, (None, None)) if matched and sha else (None, None)
        )
        excluded = bool(row["excluded_dir_match"])
        if excluded:
            expected_discarded: bool | None = True
        elif member is None:
            expected_discarded = None
        else:
            expected_discarded = (not member) and (pick is not None and pick < 0)

        records.append(
            {
                "nas_path": row["path"],
                "sha256": sha,
                "display_hint_path": hint,
                # spec Edge Case: unknown-root nas paths stay visible and
                # counted rather than silently dropped (T031)
                "unmappable_path": bool(row["unmappable_path"]),
                "extension": row["extension"],
                "extension_class": row["extension_class"],
                "status": status,
                "unhashed_source": unhashed_source,
                "matched_local_paths": matched,
                "hint_path_matched": (hint in matched) if matched else False,
                "excluded_dir_match": excluded,
                "collection_member": member,
                "pick": pick,
                "expected_discarded": expected_discarded,
            }
        )
    return pd.DataFrame.from_records(
        records,
        columns=[
            "nas_path",
            "sha256",
            "display_hint_path",
            "unmappable_path",
            "extension",
            "extension_class",
            "status",
            "unhashed_source",
            "matched_local_paths",
            "hint_path_matched",
            "excluded_dir_match",
            "collection_member",
            "pick",
            "expected_discarded",
        ],
    )


def summarize(frame: pd.DataFrame) -> dict[str, int]:
    """Derive summary counts including the expected-discarded breakout.

    Args:
        frame: Result of :func:`replication`.

    Returns:
        Counts per status plus ``expected-discarded-missing`` — the
        missing-locally rows matching the notebook discard rules
        (FR-012) — ``unmappable-paths`` (nas paths matching no
        PathMapping root) and ``unhashed-source`` (rows whose sha was
        missing because the file was unreadable at the source node,
        T047).
    """
    counts = frame["status"].value_counts().to_dict()
    discarded_missing = int(
        (
            (frame["status"] == "missing-locally") & (frame["expected_discarded"] == True)  # noqa: E712
        ).sum()
    )
    summary = {status: int(counts.get(status, 0)) for status in ("replicated", "missing-locally", "not-relevant")}
    summary["expected-discarded-missing"] = discarded_missing
    summary["unmappable-paths"] = int(frame["unmappable_path"].eq(True).sum())
    summary["unhashed-source"] = int(frame["unhashed_source"].eq(True).sum())
    return summary
