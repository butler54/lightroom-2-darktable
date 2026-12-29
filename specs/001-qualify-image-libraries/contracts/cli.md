# CLI Contract: `l2d`

Phase 1 output. The project's only external interface is the `l2d` typer
CLI (entry point declared in `pyproject.toml`
`[project.scripts] l2d = "lightroom_2_darktable.cli:main"`). Console output
via `rich`; parquet outputs per [data-model.md](../data-model.md).

## Global invariants (all commands)

- **Read-only**: commands never move, rename, modify, or delete any input;
  the only writes are under
  `platformdirs.user_data_dir("lightroom_2_darktable")/runs/<UTC-timestamp>/`
  (FR-010/FR-011).
- **Defaults from `constants.py`**: reference root
  `/Volumes/photos-new`, catalog
  `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`, nas
  index `lightroom-darktable-donnager-development/relevant_files.csv`.
  Every path option is overridable (fixture/test use).
- **Aborts before scanning** when the reference root is not mounted
  (existence check, not emptiness check).
- **Exit codes**: `0` success; `2` bad/missing input (unmounted volume,
  missing catalog); `3` completed with unreadable-file errors (details in
  summary); `1` unexpected failure.

## `l2d scan`

Build the local `FileRecord` index.

```text
l2d scan [--root PATH] [--output-dir PATH]
```

- Walks the whole volume root (no excluded-dir filters — flags only).
- Enumerates all files; classifies extensions (FR-002); SHA-256-hashes
  relevant extensions via ray.
- Writes `file_index.parquet` + `manifest.json` to a new run dir.
- Summary: scanned / relevant / hashed / error counts (SC-001
  reconciliation).

## `l2d qualify`

Catalog joins and dedup (requires a prior `scan` run or `--index`).

```text
l2d qualify [--catalog-path PATH] [--index PATH] [--nas-index-path PATH] [--output-dir PATH]
```

- Reads the consolidated catalog via immutable read-only SQLite (R3).
- Produces `missing_on_disk.parquet`, `unknown_to_lightroom.parquet`,
  `duplicates.parquet` (combined local+nas members per FR-007),
  `companions.parquet`, plus `summary.txt`.
- Duplicate members carry consolidated-catalog context
  (`in_consolidated_catalog`, `collection_member`, `pick`).

## `l2d replicate`

Replication scorecard (requires `scan` output + nas index).

```text
l2d replicate [--nas-index-path PATH] [--index PATH] [--catalog-path PATH] [--output-dir PATH]
```

- Loads the nas index (`relevant_files.csv` or `relevant.parquet`) —
  reuses existing hashes, never contacts the NAS (FR-013/FR-015).
- Produces `replication.parquet` (statuses, matched local paths,
  discard-rule columns, unmappable-path flag, unreadable-at-source
  flag) + `summary.txt` with the SC-004 arithmetic, the derived
  "missing-locally but expected-discarded" count (FR-012), the
  unmappable-path count, and the unreadable-at-source
  (`unhashed-source`) count (T047).
- A missing catalog is a bad input (exit 2) — never a silent degradation
  to an all-null scorecard (T033).

## `l2d fetch-remote-index` (optional, never default)

```text
l2d fetch-remote-index --host USER@HOST [--root PATH]
```

- Collects a fresh index from a remote node — donnager
  (`chris@donnager-linux.story-beta.ts.net`) or the nas
  (`root@nas.story-beta.ts.net`) — by running the indexer ON the node:
  ship the self-contained (stdlib-only, Python 3.13+ compatible) indexer
  script over SSH, execute it there, and repatriate the resulting CSV,
  converting it to parquet in the XDG data dir on arrival (R12).
- The tool never scans remote filesystems over SSH/mounts; only the small
  results file crosses the network.
- Documented but not invoked by any other command; a first run MUST NOT
  contact any remote node (spec FR-013). Used only when a gap is
  discovered against the characterization in
  `lightroom-darktable-donnager-development/`.
