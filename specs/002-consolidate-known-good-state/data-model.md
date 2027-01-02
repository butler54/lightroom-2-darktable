# Data Model: Consolidate a Known-Good Photo State

Phase 1 output. Logical types (pandas/parquet dtypes chosen at
implementation). Large parquet intermediates live under
`<XDG data dir>/runs/<UTC-timestamp>/`; report markdown lives under
`reports/`.

## Entities

### FileRecord (extended from feature 001; parquet: `file_index.parquet`)

One row per in-scope image/movie file (local, nas, donnager). The
known-file universe is the image/movie SUBSET of the union of the
consolidated catalog references, the local index, and both remote
indexes (clarification 2027-01-02). Non-image files and XMP sidecars are
out of scope and never receive rows here.

| Field                     | Type                                                           | Notes                                                                           |
| ------------------------- | -------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `source`                  | enum `local` \| `nas` \| `donnager`                            | which population the row came from                                              |
| `path`                    | string                                                         | original path as seen at the source                                             |
| `display_hint_path`       | string \| null                                                 | local hint for remote rows (PathMapping)                                        |
| `file_name`               | string                                                         |                                                                                 |
| `directory`               | string                                                         |                                                                                 |
| `extension`               | string                                                         | lowercased suffix                                                               |
| `extension_class`         | enum `image` \| `raw` \| `metadata` \| `movie` \| `other`      | psd in scope (image); ai/pano/zip out; xmp ignored                              |
| `sha256`                  | string \| null                                                 | byte hash (existing); null when unreadable                                      |
| `content_hash`            | string \| null                                                 | metadata-stripped hash (new); null for SHA-matched files (reused) or hash-error |
| `content_hash_status`     | enum `reused` \| `computed` \| `not-needed` \| `error` \| null | provenance of identity; `error` rows go to bucket 7 (hash-error)                |
| `readable`                | bool \| null                                                   | false + `error` detail on IO failure                                            |
| `excluded_dir_match`      | bool                                                           | notebook exclusion flag only (never a scan filter)                              |
| `lightroom_internal`      | bool                                                           | true only on the audit row per pruned `*.lrdata`/`*.lrcat-data` store           |
| `in_consolidated_catalog` | bool \| null                                                   | set during classification                                                       |

### CatalogImage (from consolidated.lrcat, read-only)

As in feature 001: `id_local`, `full_path`, `pick`, `in_collection`,
`collection_ids`, `missing` (no local `FileRecord` for `full_path`).
`full_path` is built via the real schema join
(`AgLibraryFolder.rootFolder`, not `AgLibraryFile`).

### ExclusionRule (declarative, config/\*.yaml)

| Field     | Type   | Notes                                                         |
| --------- | ------ | ------------------------------------------------------------- |
| `id`      | string | stable id, e.g. `excluded-dirs`, `pick-negative`              |
| `source`  | string | provenance: notebook path + cell                              |
| `matcher` | object | path prefix list / glob list / extension set (any match wins) |
| `enabled` | bool   | disabled rules are reported but not applied                   |

### Bucket23Rule (owner-approved, config/)

| Field          | Type                                     | Notes                                                                    |
| -------------- | ---------------------------------------- | ------------------------------------------------------------------------ |
| `version`      | int                                      | bumped on every rule change                                              |
| `approved_by`  | string \| null                           | null until the owner approves the proposal                               |
| `export_rules` | list                                     | path/glob/extension matchers for bucket 2 (correctly on disk, not in LR) |
| `import_rules` | list                                     | path/glob/extension matchers for bucket 3 (needs import)                 |
| `default`      | enum `bucket2` \| `bucket3` \| `unknown` | where unmatched on-disk non-catalog files fall (owner decides)           |

No file is bucketed 2 or 3 while `approved_by` is null (FR-004).

### BucketAssignment (parquet: `buckets.parquet`)

| Field           | Type                                                 | Notes                                                      |
| --------------- | ---------------------------------------------------- | ---------------------------------------------------------- |
| `path`          | string \| null                                       | local path when present                                    |
| `identity_hash` | string                                               | sha256 for matched/byte-identical files, else content_hash |
| `source`        | enum `local` \| `nas` \| `donnager` \| `catalog-ref` |                                                            |
| `bucket`        | int 1–8                                              | see spec US2                                               |
| `rule_id`       | string \| null                                       | ExclusionRule or Bucket23Rule id that decided it           |
| `evidence`      | object                                               | catalog ref / content hash / candidate path / EXIF date    |

Exactly one row per known file (SC-001). Bucket 8 is terminal: no
source exists anywhere; it is reported but is not a copy source.

### CandidateGroup (missing-primaries; parquet: `primary_candidates.parquet`)

| Field                 | Type                                                         | Notes                                              |
| --------------------- | ------------------------------------------------------------ | -------------------------------------------------- |
| `catalog_full_path`   | string                                                       | the path Lightroom expects                         |
| `catalog_id_local`    | int                                                          |                                                    |
| `candidates`          | list[Candidate]                                              | remote path, source, heuristic score; best 50 kept |
| `candidate_count`     | int \| null                                                  | total matches before the 50-candidate cap          |
| `representative_path` | string \| null                                               | shown in visual review                             |
| `state`               | enum `proposed` \| `confirmed` \| `rejected` \| `unresolved` | owner decision                                     |
| `staged_path`         | string \| null                                               | set only after confirmation                        |

Candidate heuristics produce the group: exact name (weight 3),
normalized stem (2, edit/copy suffixes stripped; fires only without an
exact-name match), leaf directory (2), and EXIF capture date (1).
Candidates are image/raw/movie rows only (FR-015: XMP and non-image
rows are never candidates) and are ordered by score, then strongest
heuristic (name, stem, directory, date), then path; only a confirmed
group is copied to the exact catalog path (FR-009/FR-010).

### QualificationReport (markdown under `reports/`)

Bucket matrix (counts per bucket and source), per-directory breakdown,
exclusion audit (per-rule counts + samples), missing-primaries
resolution, and run provenance (tool version, inputs, rule versions).

## State Transitions

- `BucketAssignment`: files may move buckets between runs as indexes and
  rules change (e.g., catalog re-import moves bucket 3 → 1). No
  in-place state is mutated; each run writes a fresh report.
- `CandidateGroup`: `proposed → confirmed → staged`; `proposed → rejected`; `proposed → unresolved (bucket 8)` when no candidate
  exists.
- Bucket 7 (`unknown`) must reach empty for completion; bucket 8 is
  terminal but requires a recorded owner decision.
