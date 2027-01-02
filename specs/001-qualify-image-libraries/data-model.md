# Data Model: Qualify and Consolidate Image Libraries

Phase 1 output. Field types are logical (pandas/parquet dtypes chosen at
implementation); all tables are written under
`<data_dir>/runs/<UTC-timestamp>/`.

## Entities

### FileRecord (in-memory index; parquet: `file_index.parquet`)

One row per enumerated file. Local scan and nas index are normalized into
this shape.

| Field                | Type                                                                   | Source / Notes                                                                                                                                                        |
| -------------------- | ---------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `source`             | enum `local` \| `nas`                                                  | local scan or `relevant_files.csv`                                                                                                                                    |
| `path`               | string                                                                 | original path as seen at the source (nas paths stay `/mnt/photos/...`)                                                                                                |
| `display_hint_path`  | string                                                                 | PathMapping-applied local hint; `null` + `unmappable_path=true` if no rule matches (nas only)                                                                         |
| `file_name`          | string                                                                 |                                                                                                                                                                       |
| `directory`          | string                                                                 | parent dir of `path`                                                                                                                                                  |
| `extension`          | string                                                                 | lowercased suffix                                                                                                                                                     |
| `extension_class`    | enum `image` \| `raw` \| `metadata` \| `movie` \| `archive` \| `other` | FR-002 taxonomy; `content` = image+raw+movie (derived, not stored)                                                                                                    |
| `sha256`             | string \| null                                                         | computed for relevant extensions (local); from CSV (nas); null otherwise                                                                                              |
| `byte_size`          | int64 \| null                                                          |                                                                                                                                                                       |
| `mtime`              | timestamp \| null                                                      |                                                                                                                                                                       |
| `readable`           | bool \| null                                                           | local only; `false` + `error` detail on IO failure                                                                                                                    |
| `excluded_dir_match` | bool                                                                   | notebook excluded-dir prefixes; flag only, never a filter (FR-001)                                                                                                    |
| `lightroom_internal` | bool                                                                   | `True` only on the single audit row per pruned `*.lrdata` / `*.lrcat-data` directory (preview/index data, owner clarification 2027-01-01); contents are never indexed |
| `unmappable_path`    | bool                                                                   | true when no display-hint rule applies                                                                                                                                |

Validation: `sha256` MUST be present for `content`-class rows (local);
`readable=false` rows MUST appear in the summary error count (SC-001
reconciliation: indexed + excluded + error = scanned).

### LightroomImage (in-memory; from consolidated.lrcat, read-only)

| Field                                  | Type      | Notes                                           |
| -------------------------------------- | --------- | ----------------------------------------------- |
| `id_local`                             | int       | `Adobe_images.id_local`                         |
| `root_file` / `folder` / `root_folder` | int       | `id_local` join keys                            |
| `idx_filename`                         | string    | `AgLibraryFile.idx_filename`                    |
| `absolute_path`                        | string    | `AgLibraryRootFolder.absolutePath`              |
| `path_from_root`                       | string    | `AgLibraryFolder.pathFromRoot`                  |
| `full_path`                            | string    | `absolute_path + path_from_root + idx_filename` |
| `pick`                                 | float     | `Adobe_images.pick`                             |
| `in_collection`                        | bool      | exists in `AgLibraryCollectionImage`            |
| `collection_ids`                       | list[int] | collection membership                           |

Validation: read via `file:...?mode=ro&immutable=1`; joins validated by unit
tests against the fixture catalog; the catalog file MUST be byte-identical
before/after any operation (SC-006).

### QualificationTable (parquet outputs + run manifest)

Run directory `manifest.json`: tool version, UTC timestamp, input paths
(volume root, catalog path, nas index path), row counts per table, error
count. Tables:

**`missing_on_disk.parquet`** — catalog images whose `full_path` has no
local `FileRecord` row: `full_path`, `id_local`, `pick`, `in_collection`,
`collection_ids`.

**`unknown_to_lightroom.parquet`** — local `content`-class files whose path
is not any catalog `full_path`: all FileRecord fields.

**`duplicates.parquet`** — SHA-256 groups with ≥2 members across local+nas
sources (FR-007). One row per member:

| Field                     | Type                  | Notes                                                     |
| ------------------------- | --------------------- | --------------------------------------------------------- |
| `sha256`                  | string                | group key                                                 |
| `member_count`            | int                   | size of the group                                         |
| `source`                  | enum `local` \| `nas` |                                                           |
| `path`                    | string                | member's original path                                    |
| `in_consolidated_catalog` | bool                  | indexed in `consolidated.lrcat`                           |
| `collection_member`       | bool \| null          | from consolidated catalog; null when no local copy exists |
| `pick`                    | float \| null         | as above                                                  |

Join key for nas members (R7): nas SHA-256 → local FileRecord → catalog.
No member is ever auto-resolved or deleted.

**`companions.parquet`** — two row kinds, discriminated by `issue`:
`missing_sidecar` (catalog image or local relevant image with no
`<dir>/<stem>.xmp`) and `orphan_sidecar` (local `.xmp` with no same-dir
companion image): `path`, `issue`, `extension_class`.

**`replication.parquet`** — one row per nas index entry (FR-009):

| Field                           | Type                                                     | Notes                                                                 |
| ------------------------------- | -------------------------------------------------------- | --------------------------------------------------------------------- |
| `sha256`                        | string                                                   |                                                                       |
| `nas_path`                      | string                                                   | original `/mnt/photos/...` path                                       |
| `display_hint_path`             | string \| null                                           |                                                                       |
| `extension` / `extension_class` | string / enum                                            |                                                                       |
| `status`                        | enum `replicated` \| `missing-locally` \| `not-relevant` | hash-only: `replicated` iff sha256 found in local index               |
| `unhashed_source`               | bool                                                     | sha missing: file unreadable at the source node (T047)                |
| `matched_local_paths`           | list[string]                                             | actual local location(s) of the match                                 |
| `hint_path_matched`             | bool \| null                                             | whether any match sits at the display hint path                       |
| `excluded_dir_match`            | bool                                                     | discard input 1                                                       |
| `collection_member`             | bool \| null                                             | discard input 2 (transitive via R6)                                   |
| `pick`                          | float \| null                                            | discard input 3                                                       |
| `expected_discarded`            | bool \| null                                             | derived: excluded_dir_match OR (collection_member==false AND pick\<0) |

Validation (SC-003/SC-004): every nas entry has exactly one status;
`replicated + missing-locally` = count of relevant nas entries; summary
additionally reports "missing-locally but expected-discarded", the
unmappable-path count, and the unreadable-at-source (`unhashed-source`)
count.

### PathMapping (constants, not persisted)

Hint-only rules in `constants.py`:
`/mnt/photos` → `/Volumes/photos-new`;
`/home/chris/Pictures` → `/Volumes/photos-new/new-lighroom`.
Never used as a matching key (FR-004).

### Summary (human-readable, rich console + `summary.txt` in run dir)

Counts per table/status, error count, expected-discarded count, run
provenance reference.

## State Transitions

None — the feature is stateless analysis. Each command reads immutable
inputs and writes a fresh run directory; nothing transitions.
