# Research: Qualify and Consolidate Image Libraries

Phase 0 output. Every NEEDS CLARIFICATION is resolved; each entry records
decision, rationale, and alternatives considered.

## R1. Parallel hashing strategy (SC-008: ~70k+ files, < 2h)

- **Decision**: Use `ray` remote tasks for SHA-256 hashing of scanned files,
  chunked per directory.
- **Rationale**: `ray[all]` is already a declared project dependency and the
  notebook hashed the identical 70k-file workload with ray on donnager —
  proven at exactly this scale, no new pattern to invent. Per-directory
  chunks give natural resume boundaries and one error record per unreadable
  file (edge case: `error` status + continue).
- **Alternatives**: `concurrent.futures.ProcessPoolExecutor` (stdlib, but no
  existing pattern in this repo and we'd rebuild progress/error handling);
  sequential hashing (too slow for SC-008 on spinning-disk volumes);
  modin distributed dataframes (adds nondeterminism in tests for no gain —
  hashing, not dataframe ops, is the bottleneck).

## R2. DataFrame layer

- **Decision**: plain `pandas` with `pyarrow` for parquet I/O. Modin stays a
  declared dependency but is not used by the module.
- **Rationale**: Deterministic, testable table operations (SC-005 requires
  stable re-derivable outputs); modin's distributed engine only pays off
  beyond local scale and complicates fixtures. pyarrow must be added to
  dependencies for parquet.
- **Alternatives**: modin.pandas as in the notebook (unnecessary here);
  polars (new dependency, violates "use what's installed").

## R3. Read-only Lightroom catalog access (locked-catalog edge case)

- **Decision**: stdlib `sqlite3` opened with
  `sqlite3.connect("file:<path>?mode=ro&immutable=1", uri=True)`.
- **Rationale**: Verified against
  `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`
  (54,362 `Adobe_images`, 46,621 `AgLibraryCollectionImage` rows read
  successfully). `immutable=1` bypasses locking entirely — a running
  Lightroom instance cannot be disturbed and cannot disturb us, satisfying
  the locked-catalog edge case by construction (no lock check needed).
  Joins (`Adobe_images` + `AgLibraryFile` + `AgLibraryFolder` +
  `AgLibraryRootFolder`) are the same ones validated by `stuff.sql` and the
  notebook. `rootFile`/`folder`/`rootFolder` are `id_local` joins;
  `full_path = absolutePath + pathFromRoot + idx_filename`.
- **Alternatives**: copy the catalog then open (writes ~GBs, violates the
  spirit of FR-011); `mode=ro` without `immutable=1` (still touches locks);
  ray.data.read_sql (used by the donnager `table_utils.py` but overkill for
  six small tables).

## R4. XDG output locations

- **Decision**: `platformdirs.user_data_dir("lightroom_2_darktable")` for
  parquet outputs, run manifests, and any fetched nas index;
  `user_config_dir` for future runtime config. Runs are written to
  `<data_dir>/runs/<UTC-timestamp>/` with a `manifest.json` recording tool
  version, input paths, and row counts (FR/SC provenance).
- **Rationale**: `platformdirs` is the de-facto standard, tiny, and resolves
  the macOS path (`~/Library/Application Support/lightroom_2_darktable/`)
  the spec's acceptance scenario names. Run-scoped subdirectories make
  re-derivation (SC-005) trivially verifiable.
- **Alternatives**: XDG env vars by hand (reinvents platformdirs);
  repo-local outputs (explicitly forbidden by FR-010).

## R5. CLI surface

- **Decision**: typer app exposed as `l2d` (new `[project.scripts]` entry)
  with three commands mapping 1:1 to the spec's user stories:
  `l2d scan` (local index), `l2d qualify` (catalog joins → missing/unknown/
  companions/dedup), `l2d replicate` (nas index scorecard). Plus optional
  `l2d fetch-remote-index` (FR-013, executes the indexer on the remote
  node over SSH, never run by default; see R12). Defaults come
  from `constants.py` (personal hardcoded paths per spec); every option is
  overridable for fixtures.
- **Rationale**: typer + rich are declared deps; one command per
  independently-testable user story keeps each runnable/demonstrable alone.
- **Alternatives**: single `qualify` mega-command (couples the stories;
  re-runs everything when only replication is needed); argparse (typer
  already in stack).

## R6. Discard-rule columns for the replication table (FR-009/FR-012)

- **Decision**: Compute the three discard inputs per nas entry as:
  - `excluded_dir_match`: path-prefix match against the notebook's excluded
    directories (pure path logic, from `constants.py`).
  - `collection_member` and `pick`: derived transitively — nas SHA-256 →
    matching local `FileRecord` → consolidated-catalog lookup. When no local
    copy exists, both are `null` (no catalog context can exist by
    definition — the clarify session flagged this and the plan records it).
  - `expected_discarded`: derived boolean = excluded_dir_match OR
    (collection_member == false AND pick < 0), null-propagating.
- **Rationale**: The notebook's actual per-file discard analysis was never
  saved as data (`relevant_files.csv` holds only path/ext/name/dir/sha), and
  the old catalog (`catalog-2-v13.lrcat`) is out of scope per the spec —
  so the inputs must be recomputed. The transitive derivation uses only
  in-scope sources and is fully testable on fixtures. The summary reports
  "missing-locally but expected-discarded" as a derived count (FR-012),
  keeping SC-004 arithmetic untouched.
- **Alternatives**: unzip the old catalogs from
  `2026_setup/consolidated/Old Lightroom Catalogs/` (out of scope per spec
  FR-007/assumptions); parse notebook outputs (not persisted as data);
  skip the columns (violates FR-009).

## R7. Combined dedup join key (deferred from clarify)

- **Decision**: A nas-sourced duplicate member "is indexed" iff its SHA-256
  matches at least one local `FileRecord` referenced by the consolidated
  catalog; that member's collection/pick context comes from the same
  matched local record. Nas members with no local copy are `in_catalog =
  false`, `collection_member`/`pick` = null.
- **Rationale**: Only the consolidated catalog is the Lightroom authority
  (constitution Principle I; FR-007); hash-only matching (clarify Q1)
  leaves this as the only consistent definition.
- **Alternatives**: path-based membership (matching is hash-only by
  decision); old-catalog flags (forbidden).

## R8. XMP companion rule (deferred from clarify)

- **Decision**: A sidecar for image `X` is expected at
  `<directory>/<basename-stem>.xmp` (same directory, same stem). Both
  directions are reported: catalog images (and local relevant images)
  without a sidecar at that location, and local `.xmp` files whose stem has
  no companion image in the same directory.
- **Rationale**: Matches Lightroom's own sidecar convention and the
  notebook's file layout; simplest rule that satisfies FR-008; unit-testable
  on the fixture tree.
- **Alternatives**: recursive/recursive-glob sidecar search (unexpected
  false positives); embedding-aware checks (out of scope).

## R9. Display-hint path mapping (FR-004)

- **Decision**: `constants.py` holds two hint-only mappings:
  `/mnt/photos` → `/Volumes/photos-new` and `/home/chris/Pictures` →
  `/Volumes/photos-new/new-lighroom`. Unmappable roots render the original
  path plus an `unmappable-path` flag and are counted in the summary
  (edge case in spec). Matching is never path-based.
- **Rationale**: User clarified `/mnt/apfs` was photos-new on donnager and
  `/mnt/photos` is NAS data; the mappings are cosmetic report hints only,
  so a best-guess prefix swap is sufficient and honest.
- **Alternatives**: exact notebook mappings to nonexistent volumes
  (misleading hints); no mapping at all (loses useful context for the
  common case).

## R10. Test fixture catalog

- **Decision**: `tests/fixtures/lrcat_ddl.sql` builds a synthetic SQLite
  catalog with the six required tables and a handful of seed rows
  (in-collection, not-in-collection, pick<0, missing-on-disk, duplicate
  cases); tests copy it to a temp `.lrcat` and point `constants`/CLI args
  at a fixture tree.
- **Rationale**: SC-007 requires a fixture catalog; the real catalog is
  private and 54k rows; DDL reuses the verified schema subset.
- **Alternatives**: commit a stripped real catalog (private data + size);
  mock sqlite (doesn't test SQL joins).

## R11. Committing the donnager artifacts (FR-015)

- **Decision**: First implementation task: commit
  `lightroom-darktable-donnager-development/` as-is (notebooks, src,
  `relevant_files.csv`, `relevant.parquet`, `facts/`, `smb/`, `apfs/`),
  excluding caches (`.ruff_cache/`, `.mypy_cache/`, `.pytest_cache/`,
  `__pycache__/`) and honoring `.gitignore`'s `*.ipynb` exclusion — the
  notebooks need a force-add or a gitignore exception since
  `*.ipynb` is currently ignored. Push via the PR flow (branch protection
  requires it).
- **Rationale**: Spec FR-015 mandates preservation of the ~70k precomputed
  hashes; caches must not enter history; the repo's `block-ide-dirs` rule
  and ruff excludes already cover the rest.
- **Alternatives**: move data into `src/` (reference data, not code);
  store hashes only (loses notebooks' decision context).

## R12. Remote index collection runs node-local (clarified post-plan)

- **Decision**: When a fresh index from donnager or the nas is needed
  (FR-013, gap-discovery only), the tool ships a self-contained indexer
  script over SSH, executes it ON the node with the node's own Python
  (both nodes run 3.13+), and repatriates the resulting index file
  (CSV written by the remote script; converted to parquet locally on
  arrival). The remote indexer is stdlib-only (`os.walk`, `hashlib`,
  `csv`) so no dependency installation is needed on either node.
- **Rationale**: Hashing a NAS-sized tree over a mount or per-file SSH
  round-trips is network-bound and fragile; running compute where the data
  lives moves only a small results file (~70k rows ≈ MBs). A stdlib-only
  script sidesteps install/venv setup on the nodes and the notebook's
  modin-on-3.13 issues are irrelevant remotely.
- **Alternatives**: sshfs/mount + local scanner (per-file network IO,
  what the user explicitly rejected); repeated `ssh host sha256sum ...`
  calls (per-file round-trips); installing the full module on the node
  (dependency burden on a NAS; unnecessary for a walk+hash+emit job);
  rsyncing the tree locally (copies everything, defeats the purpose).
