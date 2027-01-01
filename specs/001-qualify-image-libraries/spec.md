# Feature Specification: Qualify and Consolidate Image Libraries

**Feature Branch**: `001-qualify-image-libraries`

**Created**: 2026-12-26

**Status**: Draft

**Input**: User description: "Qualify and consolidate my libraries. /volumes/photos-new is the reference set with the current lightroom repository at /Volumes/photos-new/2026_setup/consolidated. The donnager development directory represents efforts to measure and consolidate repositories; the notebooks within it represent data on /Volumes/photos-new and the data on the nas. The notebooks also represent decisions on where to discard photos. Build a plan to qualify all the images: (1) qualify where there is missing data locally on /Volumes/photos-new, (2) qualify what has been replicated from donnager successfully, (3) output parquet or similar tables for further analysis. Do not move or delete files. Consolidate outputs into the actual python module rather than ipython notebooks (use XDG dirs) to store data as appropriate. Assume this project is specific to me and we can encode pathing / names with minimal abstraction."

## Clarifications

### Session 2026-12-26

- Q: When qualifying replication from the nas/donnager index against the local reference set, how should a nas file be matched to a local file? → A: Hash-only matching: match any nas file to any local file with identical SHA-256 regardless of path; path used only as a display hint.
- Q: Since the notebook path mappings reference `/Volumes/photos`/`/mnt/photos` and the reference volume here is `/Volumes/photos-new`, how should nas paths be translated into local hint paths for display? → A: On donnager, the photos-new drive (this Mac's `/Volumes/photos-new`) was mounted at `/mnt/apfs`; `/mnt/photos` was the NAS. `relevant_files.csv` (~70.5k rows) is NAS-measured data only. Do not reach out to the NAS by default; touch it only if a gap is discovered based on the characterization in `./lightroom-darktable-donnager-development`.
- Additional input: De-duplication is an explicit, first-class goal (not a side output). The prior hashing/notebook work in `lightroom-darktable-donnager-development/` (notebooks, `src/lightroom_2_darktable`, `relevant_files.csv` with ~70k SHA-256 values, `relevant.parquet`) is precomputed data to preserve and reuse: the directory MUST be committed/pushed to the repository as part of the feature phasing, and the existing nas-side SHA-256 index MUST be reused rather than recomputed.
- Q: How should the replication report distinguish intentional discards (notebook discard rules: not in any collection, pick < 0, excluded dirs) from genuinely failed replication? → A: Keep the hash-based status taxonomy unchanged (`replicated` / `missing-locally` / `not-relevant`); record the notebook's discard-rule inputs (collection membership, pick flag, excluded-dir match) as columns on each replication row, and emit a derived "missing-locally but expected-discarded" count in the summary.
- Q: What should the local scan of `/Volumes/photos-new` cover, and do the notebook's excluded directories apply locally? → A: Scan the whole `/Volumes/photos-new` volume; hash only files in the relevant extension set; do NOT apply the notebook's excluded directories as local scan filters — record discard rules as flag columns on rows only, consistent with the replication handling.
- Q: What scope should the duplicate-detection output cover, now that de-duplication is a first-class goal? → A: Combined scope: the dedup table includes nas-index entries as additional members (flagged `source=nas`) alongside local files (flagged `source=local`), so duplicate groups show every known copy across both roots.
- Additional refinement: The combined dedup table MUST carry Lightroom-comparison context derived from the CURRENT consolidated catalog (`/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`) — indexed yes/no plus collection membership and pick flag per member (local or nas-sourced) — NOT the notebook's stale in-Lightroom flags (computed from the old `catalog-2-v13.lrcat`); the consolidated catalog is the only Lightroom authority for this feature.
- Additional input: Remote data collection MUST run locally on the source node — SSH to the node, execute the indexer there with its own Python, and repatriate the results — rather than interrogating the remote filesystem over SSH/mounts file-by-file. This applies to both donnager (`chris@donnager-linux.story-beta.ts.net`) and the nas (`root@nas.story-beta.ts.net`); both run Python 3.13+.

### Session 2027-01-01

- Additional input: `*.lrdata` folders (Smart Previews, Previews, Helper) and `*.lrcat-data` are Lightroom internal index/metadata stores that hold only previews — never real images (owner clarification). The scanner AND the node-local remote indexer (FR-013/R12) MUST prune them from the walk (no hashing of preview DNGs) — the scanner records one auditable row per store directory; content qualification (unknown-to-Lightroom, duplicates, companions, replication) MUST never treat their contents as photo content.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Local completeness qualification of the reference set (Priority: P1)

Chris runs the qualification tool against the reference set `/Volumes/photos-new`
and the current Lightroom catalog at
`/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`. The tool
indexes every relevant file on disk, reads the Lightroom catalog read-only,
and produces tables that answer: which Lightroom images are missing on disk,
which disk files are unknown to Lightroom, which content files lack expected
companions (e.g., XMP sidecars), and which files are duplicated by content
hash. No file is moved, renamed, or deleted.

**Why this priority**: Before any migration or consolidation can be trusted,
the owner needs to know the reference set itself is complete and consistent.
Everything else builds on this.

**Independent Test**: Run the tool on `/Volumes/photos-new`; it produces
parquet tables in the tool's data directory and a human-readable summary.
Delivers value on its own: a full missing/duplicate report for the local
library.

**Acceptance Scenarios**:

1. **Given** the reference set and its Lightroom catalog, **When** the
   qualification runs, **Then** every image indexed from
   `/Volumes/photos-new` is classified (image, raw, metadata, movie,
   archive), hashed (SHA-256), and recorded in a parquet table.
1. **Given** an image present in the Lightroom catalog but absent from disk,
   **When** qualification completes, **Then** the image appears in a
   "missing on disk" table with its catalog path and collection membership.
1. **Given** a file on disk that is content (image/raw/movie) but not
   referenced by the Lightroom catalog, **When** qualification completes,
   **Then** the file appears in an "unknown to Lightroom" table.
1. **Given** two or more known copies (local files and/or nas-index
   entries) with identical SHA-256 hashes, **When** qualification
   completes, **Then** each duplicate group is reported with all members
   (flagged `source=local` / `source=nas`) and each member flagged against
   the consolidated Lightroom catalog: indexed yes/no, plus collection
   membership and pick flag for indexed members.
1. **Given** the qualification runs, **Then** the Lightroom catalog file and
   all source files remain byte-identical (read-only access; verified by
   comparing sizes/mtimes before and after).
1. **Given** qualification completes, **Then** every output table carries a
   run timestamp and the exact set of paths it was derived from.

### User Story 2 - Replication qualification from donnager/nas (Priority: P2)

Chris compares the nas/donnager file index (the `relevant_files.csv`
measurement produced on donnager — NAS-measured data, `/mnt/photos`) against
the local reference set `/Volumes/photos-new` (which on donnager was mounted
at `/mnt/apfs`), using SHA-256 content hashes (paths are used only as a
display hint, never as a matching key). The tool reports which
nas files have been replicated locally by content hash, which are missing
locally, and where each hash-matched file was actually found. The NAS is
NOT contacted by default; it is touched only if a gap is discovered based on
the characterization in `./lightroom-darktable-donnager-development`.

**Why this priority**: The consolidation from donnager must be proven
complete before the nas copies can ever be considered redundant — this is
the evidence base for any later human-led cleanup.

**Independent Test**: Run the replication-qualification command with the
donnager index; it produces a parquet table joining nas entries to local
files by SHA-256 with per-file status (replicated, missing-locally,
not-relevant). Delivers value on its own: a replication
scorecard.

**Acceptance Scenarios**:

1. **Given** a nas index entry whose SHA-256 exists anywhere in the local
   index, **When** replication qualification completes, **Then** the file is
   marked `replicated` and the actual local path(s) of the match are
   recorded (same normalized path or relocated elsewhere).
1. **Given** a nas index entry whose SHA-256 does not exist anywhere in the
   local index, **When** replication qualification completes, **Then** the
   file is marked `missing-locally`.
1. **Given** a nas index entry whose extension is not in the relevant set
   (per the notebook's extension classification), **When** replication
   qualification completes, **Then** the file is marked `not-relevant` and
   excluded from the replication totals.
1. **Given** a nas index entry matching the notebook discard rules
   (not in any collection AND pick < 0, or in an excluded directory),
   **When** replication qualification completes, **Then** its status is
   still assigned by hash only, the discard-rule columns record the
   decision inputs, and the summary reports the derived expected-discarded
   count separately from genuinely failed replication.
1. **Given** path roots that differ between the nas measurement
   (`/mnt/photos`, `/home/chris/Pictures`) and the local volume
   (`/Volumes/photos-new`), **When** replication qualification runs,
   **Then** paths are normalized only to render a display hint; matching
   between nas and local entries is by SHA-256 alone.

### User Story 3 - Consolidation into the python module with XDG-stored outputs (Priority: P3)

Chris runs the qualification as module/CLI commands in
`lightroom_2_darktable` instead of notebooks. The notebook logic (extension
classification, path normalization, catalog joins, duplicate detection,
collection analysis) lives in the module, and all generated tables and
reports are written under the platform's XDG data directories (not the
repository, not the photo volumes). Hardcoded personal paths/names are
acceptable.

**Why this priority**: The notebooks are one-shot experiments; the module
makes the qualification repeatable and testable, which the project
constitution (test-first) requires.

**Independent Test**: Invoke the CLI (e.g., a `qualify` command) on a small
fixture tree; outputs land under the XDG data dir and match expected
fixtures. Delivers value on its own: a reusable, tested tool.

**Acceptance Scenarios**:

1. **Given** the module is installed, **When** Chris runs the qualification
   CLI, **Then** all tables/reports are written under
   `XDG_DATA_HOME/lightroom_2_darktable/` (resolving to
   `~/Library/Application Support/lightroom_2_darktable/` on macOS) and no
   output is written into the photo volumes or the repository.
1. **Given** the qualification logic, **When** it is executed twice on
   unchanged input, **Then** outputs are stable apart from run timestamps.
1. **Given** a personal path constant (reference set root, catalog path,
   nas index location), **When** configured, **Then** the module uses it
   directly without an abstraction layer (a single constants/config module
   is acceptable).
1. **Given** the notebook decision logic (extension sets, excluded
   directories, `pick >= 0` filter, collection membership), **When** the
   module implements it, **Then** each rule is covered by a unit test.

### Edge Cases

- What happens when the Lightroom catalog is locked by a running Lightroom
  instance? The tool MUST fail with a clear message rather than copying or
  modifying the catalog (opening SQLite read-only/immutable).
- What happens when a file is unreadable (permission denied, IO error)?
  The tool MUST record the file with an `error` status and continue, and
  the summary MUST report the count of unreadable files.
- What happens when the same content hash appears in more than one
  directory root (expected duplicates)? All members are reported; no
  automatic resolution.
- What happens when the nas index contains paths that normalize to nothing
  locally (unknown root)? The file is still matched by SHA-256; the
  un-normalizable path is shown as-is (or flagged) as the display hint and
  listed in the summary rather than silently dropped.
- What happens when an XMP sidecar exists without its companion image, or
  an image in the relevant set has no XMP sidecar? Both directions are
  reported in the companion-analysis table.
- What happens when `/Volumes/photos-new` is not mounted? The tool MUST
  abort before scanning rather than treating the volume as empty.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST index all files under the reference set root
  (`/Volumes/photos-new`, i.e. the whole volume, including non-Lightroom
  trees such as Movies, archives, scans-downloads, and post-processing
  directories), recording path, file name, directory, extension, and
  SHA-256 hash for every file in the relevant extension set. Lightroom
  internal stores (`*.lrdata`, `*.lrcat-data`) are preview/index data,
  not photo content (owner clarification 2027-01-01): their contents
  MUST NOT be indexed or hashed, and each store directory MUST be
  recorded as one auditable `lightroom_internal` row. The notebook's
  excluded directories MUST NOT be applied as local scan filters; they are
  recorded only as flag columns on indexed rows (as with replication
  discard rules).
- **FR-002**: The system MUST classify files using the extension taxonomy
  from the notebook: images (jpg, tif, tiff, png, heic, bmp, gif, jpeg,
  hdr), raw (cr2, arw, dng), metadata companions (pano, xmp, psd, ai),
  movies (mov, m4v, avi), and archives (zip), and MUST treat content files
  as images + raw + movies.
- **FR-003**: The system MUST read the Lightroom catalog
  (`/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`)
  read-only and MUST derive per-image full paths by joining
  `Adobe_images`, `AgLibraryFile`, `AgLibraryFolder`, and
  `AgLibraryRootFolder`.
- **FR-004**: The system MUST normalize nas-index paths (using the
  notebook's root translation rules) only to render a display hint for
  local path comparison in reports; matching between nas and local entries
  MUST be by SHA-256 alone, independent of path.
- **FR-005**: The system MUST produce a "missing on disk" table: images in
  the catalog with no matching file on disk, including collection
  membership and pick flag.
- **FR-006**: The system MUST produce an "unknown to Lightroom" table:
  content files on disk not referenced by the catalog.
- **FR-007**: The system MUST produce a duplicate table grouping known
  copies by SHA-256 across BOTH the local index and the nas index; every
  member MUST be flagged `source=local` or `source=nas`. Every member
  (local or nas-sourced) MUST carry Lightroom-comparison context derived
  from the CURRENT consolidated catalog
  (`/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`):
  indexed yes/no, plus collection membership and pick flag for indexed
  members. The notebook's in-Lightroom flags (computed from the old
  `catalog-2-v13.lrcat`) MUST NOT be reused; old catalogs are out of
  scope. No member is automatically resolved or deleted.
- **FR-008**: The system MUST produce a companion table reporting images
  in the catalog without XMP sidecars, and sidecars without images.
- **FR-009**: The system MUST produce a replication table comparing the
  donnager/nas index against the local reference set with per-file status:
  `replicated` (SHA-256 found anywhere locally; actual local path recorded,
  noting whether it matches the normalized hint path or was relocated),
  `missing-locally` (SHA-256 not found locally), `not-relevant`. Matching
  MUST be hash-only; paths MUST NOT be used as a matching key. Each
  replication row MUST also carry the notebook's discard-rule inputs as
  columns: collection membership (`image_in_collection` /
  `has_copy_in_collection`), pick flag, and excluded-directory match, so
  intentional discards are distinguishable from failed replication by
  filtering columns rather than by a separate status.
- **FR-010**: The system MUST write all tables in parquet format under the
  XDG data directory for the application, and MUST NOT write into the
  photo volumes, the Lightroom catalog directory, or the repository.
- **FR-011**: The system MUST NOT move, rename, modify, or delete any
  source file; the only writes allowed are to the XDG data directory.
- **FR-012**: The system MUST emit a human-readable summary (counts per
  status/table) alongside the parquet outputs, including a derived
  "missing-locally but expected-discarded" count computed from the discard-
  rule columns (not-in-collection AND pick < 0, or excluded-directory
  match).
- **FR-013**: The system MUST support, as an optional path only, collecting a
  fresh index from a remote node (donnager or the nas) by running the
  indexer ON the node over SSH — shipping a self-contained indexer to the
  node, executing it there with the node's own Python (3.13+), and
  repatriating the resulting index (stored alongside the outputs in the
  XDG data directory) — rather than reading remote filesystems over
  SSH/mounts. The default nas index remains the existing
  `relevant_files.csv`; a remote collection is used ONLY if a gap is
  discovered based on the characterization in
  `./lightroom-darktable-donnager-development`; a first run MUST NOT
  contact any remote node.
- **FR-014**: The qualification logic MUST be implemented in the
  `lightroom_2_darktable` module as reusable, unit-tested code, not in
  notebooks.
- **FR-015**: The system MUST reuse the existing nas-side SHA-256 index in
  `relevant_files.csv` for replication qualification and de-duplication
  analysis instead of re-measuring or re-hashing the NAS; the
  `lightroom-darktable-donnager-development/` artifacts (notebooks,
  `src/lightroom_2_darktable`, `relevant_files.csv`, `relevant.parquet`)
  MUST be committed and pushed to the repository as part of this feature's
  phasing so the prior hashing work is preserved and available.

### Key Entities *(include if feature involves data)*

- **FileRecord**: one row per indexed file — path, file name, directory,
  extension, extension class, SHA-256, byte size, mtime, readability
  status, excluded-directory match flag, Lightroom internal store flag
  (`False` for real files; `True` only for the single row recorded per
  pruned `*.lrdata`/`*.lrcat-data` directory), source flag
  (`local` | `nas`). Source: local scan or nas index.
- **LightroomImage**: one row per catalog image — catalog identifiers,
  root/folder/path-from-root joined to a full path, collection membership
  flag, pick flag, missing flag. Read-only from the catalog.
- **QualificationTable**: a named parquet output (missing-on-disk,
  unknown-to-lightroom, duplicates, companions, replication) with a run
  timestamp and provenance of inputs. Duplicate-table members are flagged
  `source=local` / `source=nas` and each carries consolidated-catalog
  comparison context (indexed yes/no, collection membership, pick flag).
  Replication rows additionally carry
  discard-rule columns (collection membership, pick flag, excluded-dir
  match).
- **PathMapping**: the fixed nas↔local root translation rules (from the
  notebook), applied only to render a display hint path in reports; never
  used as a matching key (matching is SHA-256 only).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A full qualification of `/Volumes/photos-new` completes
  without manual intervention and reports a total file count reconciling
  with the index (indexed + excluded + error = scanned).
- **SC-002**: 100% of catalog images are classified as present or missing
  on disk; the missing count is exact and reproducible across runs on
  unchanged data.
- **SC-003**: Every relevant file in the nas index receives exactly one
  replication status; counts sum to the index size.
- **SC-004**: The replication report identifies the number of nas files
  successfully replicated (hash-matched) such that "replicated +
  missing-locally" equals the count of relevant nas
  entries.
- **SC-005**: All outputs are re-derivable: deleting the XDG output
  directory and re-running produces equivalent tables (ignoring run
  timestamps).
- **SC-006**: Zero source files are modified during any run, verifiable by
  comparing catalog and file mtimes/hashes before and after a run.
- **SC-007**: The qualification logic is exercised by unit tests on small
  fixture trees (including a fixture Lightroom catalog) that run in under
  a minute.
- **SC-008**: A first-time run produces a complete qualification of the
  reference set (whole `/Volumes/photos-new` volume, relevant extensions
  hashed) in a single working session (target: under 2 hours for
  ~70k+ relevant files, most of which is hashing).

## Assumptions

- The reference set root is `/Volumes/photos-new`; the current catalog is
  `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`. Old
  catalogs are archived as zips in the same directory and are out of scope
  for this feature.
- The existing `relevant_files.csv` (70,554 rows, produced on donnager)
  is the authoritative nas index for replication qualification until a
  fresh SSH-collected index is needed (only if a gap is discovered,
  FR-013).
- Extension taxonomy, path mappings, excluded directories, the
  `pick >= 0` rule, and collection-based discard decisions are taken from
  the notebook as-is; they are personal constants, encoded with minimal
  abstraction.
- "XDG dirs" means the platform's standard application directories
  (via `platformdirs`): parquet outputs and fetched indexes under
  `XDG_DATA_HOME/lightroom_2_darktable/`, any runtime config under
  `XDG_CONFIG_HOME`. No data products go into the repo or photo volumes.
- SSH access to `chris@donnager-linux.story-beta.ts.net` and
  `root@nas.story-beta.ts.net` is available if a gap is later discovered,
  but is not required for a first run and MUST NOT be used by default.
  When remote collection is used, the indexer runs on the node itself
  (both nodes have Python 3.13+) and only the resulting index is
  repatriated; the tool never scans remote filesystems over SSH/mounts.
- The untracked `lightroom-darktable-donnager-development/` directory in the
  repository (notebooks, module source, `relevant_files.csv` with ~70k
  SHA-256 values, `relevant.parquet`, `facts/`, `smb/`, `apfs/`) MUST be
  committed and pushed to the repository as part of this feature's phasing.
  Its nas-side hashes are reused as-is; de-duplication builds on them.
- On donnager, the photos-new drive (this Mac's `/Volumes/photos-new`) was
  mounted at `/mnt/apfs`; `/mnt/photos` is NAS-side data. The notebook's
  `/mnt/photos` ↔ `/Volumes/photos` and `/mnt/photos/new-lighroom` ↔
  `/Users/chris/Pictures` path mappings are display-hint translations only
  (see FR-004); no such volumes are required locally.
- Per the project constitution: Lightroom is the source of truth for human
  input; this feature only reports, never acts — final deletion always
  remains an explicit human action outside this tool.
- De-duplication is by content hash (SHA-256), matching the notebook's
  approach; filename similarity alone is not evidence.
