# Tasks: Qualify and Consolidate Image Libraries

**Input**: Design documents from `/specs/001-qualify-image-libraries/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/cli.md, quickstart.md

**Tests**: Included — the project constitution (Principle III) mandates test-first and SC-007 requires unit tests on fixture trees. Tests MUST be written first and FAIL before implementation.

**Organization**: Tasks grouped by user story; each story is independently implementable and testable.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (US1, US2, US3)
- Include exact file paths in descriptions

## Path Conventions

- **Single project**: `src/`, `tests/` at repository root (per plan.md Project Structure)

______________________________________________________________________

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Preserve prior work, declare dependencies, pin personal constants.

- [x] T001 Commit `lightroom-darktable-donnager-development/` per FR-015 and research R11: add a `.gitignore` exception for its notebooks (`*.ipynb` is currently ignored — add `!lightroom-darktable-donnager-development/**/*.ipynb`), exclude caches (`.ruff_cache/`, `.mypy_cache/`, `.pytest_cache/`, `__pycache__/`), commit `relevant_files.csv`, `relevant.parquet`, notebooks, `src/`, `facts/`, `smb/`, `apfs/`; push via PR flow (branch protection)
- [x] T002 [P] Add dependencies to `pyproject.toml`: `platformdirs`, `pyarrow`; add `[project.scripts]` entry point `l2d = "lightroom_2_darktable.cli:main"` (research R5)
- [x] T003 Create `src/lightroom_2_darktable/constants.py`: reference root `/Volumes/photos-new`, catalog path `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`, nas index path `lightroom-darktable-donnager-development/relevant_files.csv`, extension taxonomy per FR-002 (data-model.md `FileRecord.extension_class`), notebook excluded directories, and display-hint path mappings per FR-004 (data-model.md `PathMapping`; `/mnt/photos` → `/Volumes/photos-new`, `/home/chris/Pictures` → `/Volumes/photos-new/new-lighroom`)

**Checkpoint**: Prior data preserved in-repo; module skeleton runnable.

______________________________________________________________________

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Core read-only infrastructure all stories depend on. Tests FIRST (constitution Principle III); each test batch must fail before its implementation task runs.

### Tests (write first, verify they fail)

- [x] T004 [P] Tests for constants rules in `tests/lightroom_2_darktable/constants_test.py`: extension taxonomy classification (FR-002), excluded-dir prefix matching, display-hint mapping incl. unmappable roots (data-model.md `PathMapping`)
- [x] T005 [P] Tests for output writer in `tests/lightroom_2_darktable/outputs_test.py`: XDG run-directory creation, parquet round-trip, manifest provenance fields (data-model.md `QualificationTable` manifest)
- [x] T006 [P] Tests + fixture tree for the scanner in `tests/lightroom_2_darktable/scanner_test.py` with `tests/lightroom_2_darktable/fixtures/tree/` (seeded images, raws, sidecars, movies, archives, duplicates, an unreadable file): classification, SHA-256 hashing, `error` status + continue (data-model.md `FileRecord.readable`)
- [x] T007 [P] Tests + fixture catalog in `tests/lightroom_2_darktable/catalog_test.py` with `tests/lightroom_2_darktable/fixtures/lrcat_ddl.sql` (seed rows: in-collection, not-in-collection, pick\<0, missing-on-disk, duplicate): join derivation of `full_path` (data-model.md `LightroomImage.full_path`), `pick`, `in_collection`, and byte-identical catalog after access (SC-006)
- [x] T008 [P] Tests for the nas index loader in `tests/lightroom_2_darktable/nas_index_test.py`: loads `relevant_files.csv` shape (`paths, extensions, file_name, directory, sha`), sets `source=nas` (data-model.md `FileRecord.source`), applies display hints with `unmappable_path` flag (data-model.md `FileRecord.unmappable_path`)

### Implementation

- [x] T009 [P] Implement `src/lightroom_2_darktable/console.py` (rich console, port from donnager dev)
- [x] T010 [P] Implement `src/lightroom_2_darktable/outputs.py`: `platformdirs.user_data_dir("lightroom_2_darktable")` run dirs `runs/<UTC-timestamp>/`, parquet writer, `manifest.json` provenance, rich summary (research R4; FR-010)
- [x] T011 [P] Implement `src/lightroom_2_darktable/scanner.py`: whole-volume walk (no excluded-dir filters — `excluded_dir_match` flag only, data-model.md `FileRecord.excluded_dir_match`), extension classification, ray-parallel SHA-256 for relevant extensions (research R1), abort when root not mounted
- [x] T012 [P] Implement `src/lightroom_2_darktable/catalog.py`: immutable read-only SQLite access (`file:...?mode=ro&immutable=1`, research R3), `Adobe_images`+`AgLibraryFile`+`AgLibraryFolder`+`AgLibraryRootFolder` joins, `AgLibraryCollectionImage` collection membership, `pick` (FR-003)
- [x] T013 [P] Implement `src/lightroom_2_darktable/nas_index.py`: CSV/parquet loader to `FileRecord` shape with nas `source` and display hints (FR-015 reuse — never re-hash)
- [x] T014 Wire the typer app skeleton in `src/lightroom_2_darktable/cli/__init__.py` with `scan`, `qualify`, `replicate`, `fetch-remote-index` stubs per contracts/cli.md

**Checkpoint**: Foundation ready — `l2d --help` works; all foundational tests green.

______________________________________________________________________

## Phase 3: User Story 1 — Local completeness qualification (Priority: P1) 🎯 MVP

**Goal**: Index `/Volumes/photos-new`, join the consolidated catalog, report missing-on-disk, unknown-to-Lightroom, companions, and duplicates tables (spec US1).

**Independent Test**: `l2d scan` then `l2d qualify` on `/Volumes/photos-new` produces the four parquet tables + summary under the XDG data dir; catalog and sources byte-identical (SC-006).

### Tests for User Story 1 (write first, verify they fail)

- [x] T015 [P] [US1] Tests for qualification tables in `tests/lightroom_2_darktable/qualify_test.py` using the fixture tree + fixture catalog: missing-on-disk rows carry `pick`/`in_collection` (data-model.md `missing_on_disk`), unknown-to-lightroom covers content-class only (data-model.md `unknown_to_lightroom`), companions rule `<dir>/<stem>.xmp` both directions (research R8; data-model.md `companions`), duplicate groups flag `source` and consolidated-catalog context with nas members joined by hash→local→catalog (research R7; data-model.md `duplicates.parquet`)

### Implementation for User Story 1

- [x] T016 [US1] Implement `src/lightroom_2_darktable/qualify.py`: missing-on-disk (path match of `LightroomImage.full_path` against local index), unknown-to-lightroom, companions (R8 rule), and combined duplicates table — members `source=local|nas`, each carrying `in_consolidated_catalog`, `collection_member`, `pick` from the CURRENT consolidated catalog only (FR-007; stale notebook flags forbidden)
- [x] T017 [US1] Implement `l2d scan` command in `src/lightroom_2_darktable/cli/__init__.py` (scanner + outputs; exit codes per contracts/cli.md)
- [x] T018 [US1] Implement `l2d qualify` command in `src/lightroom_2_darktable/cli/__init__.py` (catalog + index → four tables + summary)
- [x] T019 [US1] Add SC-001 reconciliation to the scan summary: indexed + excluded + error = scanned, plus unreadable-file error count (FR-012)

**Checkpoint**: US1 fully functional — a complete missing/duplicate report for the local library, independently testable.

______________________________________________________________________

## Phase 4: User Story 2 — Replication qualification from donnager/nas (Priority: P2)

**Goal**: Score replication of the 70,554-entry nas index against the local index, hash-only, with discard-rule columns (spec US2).

**Independent Test**: `l2d replicate` produces `replication.parquet` + summary; `replicated + missing-locally` equals relevant nas entries (SC-004) with "missing-locally but expected-discarded" reported separately.

### Tests for User Story 2 (write first, verify they fail)

- [x] T020 [P] [US2] Tests in `tests/lightroom_2_darktable/replication_test.py`: hash-only status assignment `replicated|missing-locally|not-relevant` (data-model.md `replication.status`), `matched_local_paths` recorded, `hint_path_matched` (data-model.md `replication.hint_path_matched`), discard-rule columns `excluded_dir_match`/`collection_member`/`pick` with null-propagation for no-local-copy rows (research R6; data-model.md `replication.expected_discarded`), and SC-003/SC-004 arithmetic on fixtures

### Implementation for User Story 2

- [x] T021 [US2] Implement `src/lightroom_2_darktable/replication.py`: hash-only matching (paths never a matching key, FR-004), discard-rule columns computed per R6, derived `expected_discarded` and the separate "missing-locally but expected-discarded" summary count (FR-012)
- [x] T022 [US2] Implement `l2d replicate` command in `src/lightroom_2_darktable/cli/__init__.py` (nas index + local index → replication table + summary)

**Checkpoint**: US1 and US2 both work independently; the replication scorecard is complete without ever contacting the nas.

______________________________________________________________________

## Phase 5: User Story 3 — Module consolidation, XDG outputs, remote indexer (Priority: P3)

**Goal**: Notebook logic fully lives in the tested module; outputs land under XDG dirs only; the optional node-local remote indexer exists (spec US3, FR-013).

**Independent Test**: Two consecutive runs produce equivalent tables ignoring run timestamps (SC-005); `l2d fetch-remote-index --help` documents node-local execution; no writes anywhere but the XDG data dir.

### Tests for User Story 3 (write first, verify they fail)

- [x] T023 [P] [US3] Stability test in `tests/lightroom_2_darktable/outputs_test.py` (extend): run the qualification twice on the fixture tree; outputs equivalent ignoring run timestamps (SC-005)
- [x] T024 [P] [US3] Tests for the remote indexer in `tests/lightroom_2_darktable/remote_test.py`: run `src/lightroom_2_darktable/remote/indexer.py` as a subprocess against the fixture tree; CSV output has `FileRecord`-shape columns; script imports stdlib only (constitution Principle V; research R12)

### Implementation for User Story 3

- [x] T025 [US3] Implement `src/lightroom_2_darktable/remote/indexer.py`: self-contained stdlib-only indexer (`os.walk`, `hashlib`, `csv`), Python 3.13+ compatible, emits CSV for repatriation (FR-013; research R12)
- [x] T026 [US3] Implement `l2d fetch-remote-index` in `src/lightroom_2_darktable/cli/__init__.py`: ship the indexer over SSH, execute ON the node, repatriate CSV, convert to parquet under the XDG data dir; never invoked by other commands (FR-013; constitution Principle V)

**Checkpoint**: All three stories independently functional; the module replaces the notebooks.

______________________________________________________________________

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Prove the whole feature against the spec's success criteria.

- [x] T027 [P] Run the full `specs/001-qualify-image-libraries/quickstart.md` validation: fixture tests (\<1 min, SC-007), read-only proof on the real volume (SC-006), first real `l2d scan` + `l2d qualify` + `l2d replicate` run (SC-008), re-derivation check (SC-005)
- [x] T028 [P] Update `README.md` with `l2d` usage and the read-only/no-deletion guarantees
- [x] T029 Full gate pass: `make fmt`, `hatch run types:check`, `hatch test`, commit and merge via PR (branch protection: `block-ide-dirs` + `fmt` + `test`)

______________________________________________________________________

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — start immediately. T001 blocks nothing but should land first (FR-015 data preservation).
- **Foundational (Phase 2)**: Depends on Phase 1 — BLOCKS all user stories.
- **User Stories (Phases 3–5)**: All depend on Phase 2. Can run sequentially (P1 → P2 → P3) or in parallel if staffed. US2 and US3 do not depend on each other.
- **Polish (Phase 6)**: Depends on all user stories being complete.

### User Story Dependencies

- **US1 (P1)**: Starts after Phase 2. No other-story dependencies. MVP.
- **US2 (P2)**: Starts after Phase 2. Uses the same local index produced for US1 (`l2d scan` output) but is independently testable against fixtures.
- **US3 (P3)**: Starts after Phase 2. Independent of US1/US2 except the shared CLI skeleton (T014).

### Within Each User Story

- Tests MUST be written and FAIL before implementation (constitution Principle III).
- Models/entities before services; services before CLI commands.

### Parallel Opportunities

- T004–T008 (foundational tests) all touch different files — fully parallel.
- T009–T013 (foundational implementations) all touch different files — fully parallel.
- T015 (US1 tests), T020 (US2 tests), T023–T024 (US3 tests) — parallel across stories once Phase 2 lands.

______________________________________________________________________

## Parallel Example: User Story 1

```bash
# Once Phase 2 is complete, foundational tests can all be written together:
Task: "T004 constants rules in tests/lightroom_2_darktable/constants_test.py"
Task: "T005 output writer in tests/lightroom_2_darktable/outputs_test.py"
Task: "T006 scanner + fixture tree in tests/lightroom_2_darktable/scanner_test.py"
Task: "T007 catalog + fixture DDL in tests/lightroom_2_darktable/catalog_test.py"
Task: "T008 nas index loader in tests/lightroom_2_darktable/nas_index_test.py"

# Then implementations in parallel (different files):
Task: "T010 outputs.py"
Task: "T011 scanner.py"
Task: "T012 catalog.py"
Task: "T013 nas_index.py"
```

______________________________________________________________________

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1: Setup (commit donnager artifacts, deps, constants)
1. Complete Phase 2: Foundational (tests → implementations)
1. Complete Phase 3: US1
1. **STOP and VALIDATE**: `l2d scan` + `l2d qualify` on `/Volumes/photos-new`; verify catalog byte-identical; review missing/duplicate tables
1. This alone delivers the P1 goal: a complete local qualification report

### Incremental Delivery

1. Setup + Foundational → foundation ready
1. US1 → local completeness report (MVP)
1. US2 → replication scorecard (proves donnager consolidation)
1. US3 → module consolidation + optional remote indexer
1. Polish → full quickstart validation, docs, gates

______________________________________________________________________

## Notes

- Every task commits through the PR flow (branch protection requires it; the speckit git extension auto-commits after phases).
- Never cut: read-only access to sources, error handling for unreadable files, the human-only deletion guarantee, test-first ordering.
- `lightroom-darktable-donnager-development/` data is consumed via `constants.py` paths — do not merge it into `src/`.

______________________________________________________________________

## Phase 7: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T030 Harden `src/lightroom_2_darktable/scanner.py` for unreadable files per spec Edge Cases ("a file is unreadable … MUST record the file with an `error` status and continue") and SC-001 (indexed + excluded + error = scanned): wrap the per-file `full.stat()` in try/except so a dangling symlink or a file that vanishes mid-scan is recorded with `readable=False` + `error` instead of crashing the whole scan, and pass `onerror` to `os.walk` so an unreadable subdirectory is recorded/counted (and surfaced in the scan summary error count) rather than silently skipped (partial)
- [x] T031 List unmappable nas rows in the run summary per spec Edge Cases (nas index paths with an unknown root) and research R9 ("unmappable roots … are counted in the summary"): carry `unmappable_path` through to `replication.parquet` and count/list unmappable rows in the `l2d replicate` summary (and any summary that prints nas rows), so un-normalizable paths appear "rather than silently dropped" (partial)
- [x] T032 Record the tool version in `manifest.json` per data-model.md QualificationTable (manifest: "tool version, UTC timestamp, input paths, row counts per table, error count") and research R4 (manifest recording tool version, input paths, and row counts): add a `tool_version` field (from `__about__.__version__`) in `outputs.write_manifest` and assert it in `tests/lightroom_2_darktable/outputs_test.py::test_manifest_records_provenance` (partial)
- [x] T033 Align CLI error paths with contracts/cli.md ("Exit codes: 0 success; 2 bad/missing input (unmounted volume, missing catalog)"): in `l2d qualify`, catch missing/unreadable catalog, nas index, and index parquet and exit 2 with a clear message instead of an unhandled traceback (exit 1); in `l2d replicate`, fail with exit 2 when the consolidated catalog is missing instead of silently degrading to an all-null Lightroom-context scorecard (partial)

______________________________________________________________________

## Phase 8: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T034 Restore or retire the `relevant.parquet` artifact required by FR-015 and the spec's Assumptions ("`relevant_files.csv` with ~70k SHA-256 values, `relevant.parquet` ... MUST be committed and pushed") and T001: `lightroom-darktable-donnager-development/relevant.parquet/` is an empty directory — the file exists nowhere (outer git history, inner `.git-donnager` history, and the working tree all lack it) while `relevant_files.csv` is committed. Regenerate `relevant.parquet` from the committed `relevant_files.csv` (e.g. `pd.read_csv(...).to_parquet(...)`) and commit it; if it is genuinely unrecoverable, record that in the feature docs' commit message and verify nothing depends on it (`nas_index.load_nas_index` only requires a `.parquet` file when explicitly given one — the CSV path is the default) (partial)
- [x] T035 Make the `l2d scan` summary reconciliation exact per SC-001 ("reports a total file count reconciling with the index (indexed + excluded + error = scanned)"): in `src/lightroom_2_darktable/cli/__init__.py`, the printed `hashed + not-relevant + errors == scanned` claim double-counts rows with `readable=False` that are not in `RELEVANT_EXTENSIONS` and the `os.walk` `onerror` directory records (extension ""), so the sum can exceed `scanned` exactly when errors > 0 — compute the non-relevant count over rows without errors (or subtract them) so the printed equality always holds, and cover it in `tests/lightroom_2_darktable/cli_test.py` (partial)
- [x] T036 Deduplicate and correctly class the companion rows in `qualify.companions` per FR-008 and data-model.md (`companions.parquet`: `missing_sidecar` per catalog image or local relevant image lacking `<dir>/<stem>.xmp`): a catalogued, on-disk image without a sidecar is emitted twice — once by the catalog loop with hardcoded `extension_class="image"` (wrong for raw catalog images) and once by the local loop — so `companions.parquet` can carry duplicate `(path, issue)` rows; emit one row per `(path, issue)` with `extension_class` derived from the file's actual class, and assert no duplicate rows in `tests/lightroom_2_darktable/qualify_test.py` (partial)
- [x] T037 Extend the T033 CLI error-path alignment to exceptions the readers actually raise, per contracts/cli.md ("Exit codes: 0 success; 2 bad/missing input"): in `l2d qualify` and `l2d replicate`, the `pd.read_parquet` call is wrapped in `OSError` only, so a corrupt-but-present catalog (`sqlite3.DatabaseError` from `catalog.load_images`), nas index CSV/parquet (`pd.errors.ParserError`, `pyarrow.lib.ArrowInvalid`), or `file_index.parquet` escapes as a raw traceback (exit 1) instead of a clear-message exit 2 — catch these at the CLI boundary (or in a small shared helper) and exit 2 with a clear message, mirroring the existing missing-input handling and covering it in `tests/lightroom_2_darktable/cli_test.py` (partial)

______________________________________________________________________

## Phase 9: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T038 Add a covering test for `l2d fetch-remote-index` per Constitution III ("No executable path may exist without a covering test", NON-NEGOTIABLE): the `fetch_remote_index` command in `src/lightroom_2_darktable/cli/__init__.py` (shipped via T026) has no test invoking it — only the indexer script itself is covered in `tests/lightroom_2_darktable/remote_test.py`. Add a CliRunner test with `subprocess.run` mocked: assert the scp→ssh→scp→ssh call order, the repatriated CSV is loaded and written as `remote_index.parquet` under the run dir, and a failed SSH step exits 2 with a clear message (missing)
- [x] T039 Wrap the nas index load at the CLI boundary per contracts/cli.md ("Exit codes: … 2 bad/missing input") and T037: in `l2d qualify` and `l2d replicate` (`src/lightroom_2_darktable/cli/__init__.py`), `nas_index.load_nas_index(nas_path)` is called outside any try/except, so a corrupt-but-present nas CSV/parquet (`pd.errors.ParserError`, `pyarrow.lib.ArrowInvalid`, `ValueError` from the `usecols` mismatch) escapes as a raw traceback with exit 1 instead of a clear-message exit 2 — the exact exceptions T037 named but only partially handled (Phase 8 wrapped `file_index.parquet` and the catalog only; verified live: exit 1 with ValueError/ArrowInvalid). Catch these at the CLI boundary (or in the shared helper T037 implied, also covering the identical `load_nas_index` call in `l2d fetch-remote-index`), exit 2 with a clear message, and cover it in `tests/lightroom_2_darktable/cli_test.py` (partial)
- [x] T040 Align `specs/001-qualify-image-libraries/contracts/cli.md` with the implemented CLI flags per plan (contracts/cli.md is the feature's external interface): the contract documents `l2d qualify [--catalog PATH] [--nas-index PATH]` and `l2d replicate [--nas-index PATH]`, but the typer implementation exposes `--catalog-path` and `--nas-index-path` (typer's underscore→dash derivation; these are the flags used by `cli_test.py` and the README) — update the contract signatures for both commands to the implemented names (partial)

______________________________________________________________________

## Phase 10: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T041 Cover the `l2d scan` command with tests per Constitution III ("No executable path may exist without a covering test", NON-NEGOTIABLE), T017, and US1 (P1): no test in `tests/` invokes `runner.invoke(cli.app, ["scan", ...])` — the scanner module and `scanner.reconcile` are unit-tested and the T038 precedent covers prior command-level gaps, but the P1 entry point itself is untested. Add CliRunner tests in `tests/lightroom_2_darktable/cli_test.py`: (a) happy path on the fixture tree (`--root <tree> --output-dir <tmp>`) — exit 0, `file_index.parquet` written, `manifest.json` carries `tool_version` and `file_index` row count, `summary.txt` prints the `hashed + not-relevant + errors == scanned` reconciliation; (b) nonexistent `--root` exits 2; (c) a tree with an unreadable file (or monkeypatched `scanner.scan_volume` returning a frame with a `readable=False` row) exits 3 after writing outputs (missing)
- [x] T042 Make `l2d fetch-remote-index` honor the contracts/cli.md exit-code contract for a remote indexer that completes with unreadable files per FR-013, research R12, and T026: `run_ssh` in `src/lightroom_2_darktable/cli/__init__.py` raises `typer.Exit(2)` on any non-zero remote exit, but `src/lightroom_2_darktable/remote/indexer.py` returns 3 when files were unreadable while writing a complete CSV (error rows included) — so a finished node-local index (potentially hours on a NAS tree) is discarded, remote temp files are stranded (cleanup never runs), no summary is written, and exit 3 ("completed with unreadable-file errors") is never surfaced. Treat remote exit 3 from the indexer step as success-with-unreadable-files (repatriate, convert, write summary noting the unreadable count, exit 3); on any other failed SSH step, still exit 2 but surface that completed remote artifacts may remain. Cover both paths in `tests/lightroom_2_darktable/fetch_remote_test.py` (partial)
- [x] T043 Wrap the repatriated-CSV load in `l2d fetch-remote-index` per T039 (which required covering it: "also covering the identical `load_nas_index` call in `l2d fetch-remote-index`") and contracts/cli.md ("Exit codes: … 2 bad/missing input"): `nas_index.load_nas_index(local_csv)` at `src/lightroom_2_darktable/cli/__init__.py` is called outside any try/except, so a corrupt repatriated CSV escapes as a raw traceback with exit 1 instead of a clear-message exit 2 — the same failure class T037/T039 fixed for `l2d qualify` and `l2d replicate` but this call site was left unaddressed. Catch `(OSError, ValueError)` (and pyarrow's `ArrowInvalid`) at the CLI boundary (or in the shared helper T037/T039 implied), exit 2 with a clear message, and cover it in `tests/lightroom_2_darktable/fetch_remote_test.py` (partial)
- [x] T044 Add unit tests for `outputs.find_latest_table` per Constitution III and T010 (plan R4): the default `--index` selection for `l2d qualify`/`l2d replicate` (newest `file_index.parquet` across `runs/<UTC-timestamp>/`, or None when no runs exist) is untested — every CLI test passes `--index` explicitly, so an incorrect pick would silently analyze a stale index. Extend `tests/lightroom_2_darktable/outputs_test.py`: multiple run dirs with `file_index.parquet` resolve to the lexicographically newest run; returns None when the runs root is missing (missing)

______________________________________________________________________

## Phase 11: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T045 Validate parquet input schemas at the CLI boundary per contracts/cli.md ("Exit codes: … 2 bad/missing input") and the T037/T039/T043 remediation chain (partial): a schema-valid but wrong-shape parquet still escapes as a raw `KeyError` traceback with exit 1 — `l2d qualify --index <parquet missing `path`>` (KeyError at `qual.missing_on_disk`/`unknown_to_lightroom`/`companions`/`duplicates`), `l2d replicate --index <parquet missing `sha256`>` (KeyError at `replication.replication`), and `--nas-index-path <parquet missing `paths`/`extensions`/`file_name`/`directory`/`sha`>` on both commands (KeyError raised inside `nas_index.load_nas_index`'s parquet branch, which enforces no schema — only the CSV branch is protected by `usecols`). After loading the local index `pd.read_parquet` in `l2d qualify`/`l2d replicate` (`src/lightroom_2_darktable/cli/__init__.py`) and inside `nas_index.load_nas_index` (parquet branch) validate the required FileRecord columns, exit 2 with a clear message otherwise (or broaden the boundary catch to include `KeyError`), and cover the three call sites in `tests/lightroom_2_darktable/cli_test.py` (mirroring the existing corrupt-input tests)

______________________________________________________________________

## Phase 12: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T046 Close the residual wrong-shape-parquet exit path in `l2d qualify` per contracts/cli.md ("Exit codes: … 2 bad/missing input") and T045 ("validate the required FileRecord columns", which also permits "or broaden the boundary catch to include KeyError") (partial): `_REQUIRED_INDEX_COLUMNS = ("path", "sha256", "extension", "extension_class")` in `src/lightroom_2_darktable/cli/__init__.py` under-covers the local index columns dereferenced by `qual.duplicates`, which selects `source` and `display_hint_path` — so a schema-valid parquet carrying exactly the four validated columns still escapes as a raw `KeyError: ['source', 'display_hint_path'] not in index` traceback with exit 1 on the P1 command (verified live: CliRunner `qualify` against a fixture catalog + a 4-column `file_index.parquet` exits 1; `replicate` is unaffected — its local-index needs are path/sha256 only and exit 0). Extend the local-index validation (or the boundary catch) in `l2d qualify`/`l2d replicate` to cover every dereferenced FileRecord column (at minimum `source` and `display_hint_path` for the duplicates path), exit 2 with a clear message naming the missing columns otherwise, and cover both call sites in `tests/lightroom_2_darktable/cli_test.py` (mirroring the existing T045 corrupt-input tests)

______________________________________________________________________

## Phase 13: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T047 Surface sha-NaN nas rows (files unreadable at the source) in the replication scorecard per the spec Edge Case ("a file is unreadable … the summary MUST report the count of unreadable files"), FR-012, and FR-013/R12 (partial): `src/lightroom_2_darktable/remote/indexer.py` writes `sha=""` for unreadable remote files, which `nas_index.load_nas_index` parses as sha256=NaN; `replication.replication` then scores those rows `missing-locally` (via `sha=""`, matched=[]) with no distinguishing marker — so a fresh FR-013 remote index silently inflates `missing-locally`, the very number used as the evidence base for retiring the nas (fetch-time exit-3/stderr surfaces the count once, but the scorecard row and the `l2d replicate` summary carry nothing). Flag sha-NaN nas rows (e.g. an `unhashed`/`error` column or an explicit summary line) so the replication table and the replicate summary report the unreadable-at-source count separately from genuinely missing replication, keeping the SC-004 arithmetic intact and the default donnager-index behavior unchanged (zero such rows today); cover both in `tests/lightroom_2_darktable/replication_test.py` and `tests/lightroom_2_darktable/cli_test.py`
- [x] T048 Make run directory names unique per data-model.md ("Each command reads immutable inputs and writes a fresh run directory") and the Data Safety Constraints ("Reports MUST be … human-readable") (partial): `outputs.new_run_dir` in `src/lightroom_2_darktable/outputs.py` names run dirs with second-resolution `%Y%m%dT%H%M%SZ` and `mkdir(exist_ok=True)`, so two commands in the same second get the SAME directory (verified live) — the quickstart SC-005 sequence (`l2d scan && l2d qualify && l2d replicate`) on a fast tree collapses into one run dir and each later command overwrites `manifest.json` and `summary.txt`, silently losing the earlier commands' machine- and human-readable reports. Append a collision-avoiding suffix (or use finer-grained resolution) so concurrent or back-to-back commands each get a fresh directory, keeping the lexicographic ordering `find_latest_table` relies on, and cover same-second uniqueness in `tests/lightroom_2_darktable/outputs_test.py`

______________________________________________________________________

## Phase 14: Convergence

**Purpose**: Close the remaining gaps between the spec, plan, and tasks and the current implementation (appended by `/speckit.converge`; existing tasks untouched).

- [x] T049 Wire the manifest `error_count` in `l2d replicate` and `l2d fetch-remote-index` to the unreadable-at-source count instead of the hardcoded `0` per data-model.md (QualificationTable manifest: "row counts per table, error count") and `outputs.write_manifest`'s documented semantic (`error_count`: "Number of unreadable/failed files encountered"), mirroring `l2d scan` (which writes its real error count) and the T047 unhashed-source surfacing (partial): in `src/lightroom_2_darktable/cli/__init__.py`, pass `counts["unhashed-source"]` (from `replication.summarize`, already computed) as `error_count` in the `l2d replicate` `write_manifest` call, and the count of NaN-or-empty-sha rows in the repatriated frame (e.g. `frame["sha256"].isna().sum() + (frame["sha256"] == "").sum()`) as `error_count` in the `l2d fetch-remote-index` `write_manifest` call — so a fresh FR-013 remote index or a replicate run over sha-less nas rows records the true failure count in the machine-readable provenance (the human-readable summary already reports it). Cover both in `tests/lightroom_2_darktable/cli_test.py` / `tests/lightroom_2_darktable/fetch_remote_test.py`: a fixture index containing sha-less rows (exit 0/3 respectively) produces a `manifest.json` whose `error_count` equals the unhashed-source count; the default sha-complete fixture keeps `error_count == 0`

## Phase 15: Convergence

**Purpose**: User-directed amendment (2027-01-01): `*.lrdata` folders and `*.lrcat-data` are Lightroom index/metadata stores (previews only), not photo content — the qualification must treat them accordingly and the local index must be rebuilt without them.

- [ ] T050 Amend spec.md and data-model.md per the owner's clarification that `.lrdata` folders (Smart Previews, Previews, Helper) and `.lrcat-data` are Lightroom internal stores holding only previews — never "real" images: update FR-001/FR-006 scope and the FileRecord schema so Lightroom internal stores are excluded from content indexing and recorded as skipped for auditability
- [ ] T051 Skip Lightroom internal stores in `src/lightroom_2_darktable/scanner.py`: prune `*.lrdata` and `*.lrcat-data` directories from the walk (no hashing of preview DNGs), record one auditable `lightroom_internal` row per pruned directory, and add a `lightroom_internal` column to the FileRecord schema; cover with tests using a fake `.lrdata` directory in the fixture tree (files inside never indexed, unknown-to-Lightroom excludes them)
- [ ] T052 Re-index `/Volumes/photos-new` after T051 and verify: `unknown_to_lightroom` no longer contains `.lrdata` content, scan reconciliation exact, replication arithmetic unchanged, catalog byte-identical (SC-006)
