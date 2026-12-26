# Implementation Plan: Qualify and Consolidate Image Libraries

**Branch**: `001-qualify-image-libraries` | **Date**: 2026-12-26 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/001-qualify-image-libraries/spec.md`

## Summary

Build a read-only qualification tool in the `lightroom_2_darktable` module that
(1) indexes and SHA-256-hashes the whole `/Volumes/photos-new` volume,
(2) joins the consolidated Lightroom catalog (read-only) to report missing,
unknown, companion-gap, and duplicate tables, and
(3) scores replication of the 70,554-entry nas index (`relevant_files.csv`)
against the local index by hash only. All outputs are parquet tables plus a
human-readable summary under the XDG data directory. No file is ever moved,
renamed, or deleted; the nas is never contacted by default.

## Technical Context

**Language/Version**: Python 3.12 (hatch env + CI matrix; local 3.14 exists
but modin/ray are notebook-proven on 3.12 — the notebook itself notes modin
breaks on 3.13+).

**Primary Dependencies**:

- `typer` + `rich` — CLI and console output (already declared in pyproject)
- `ray[all]` — parallel hashing and catalog table scans (already declared;
  notebook-proven at exactly this scale: 70k files hashed on donnager)
- `pandas` + `pyarrow` — table manipulation and parquet I/O (pyarrow must be
  added; pandas arrives via modin but is used directly)
- `platformdirs` — XDG data/config dirs (must be added)
- stdlib `sqlite3` — read-only catalog access via `file:...?mode=ro&immutable=1`
  URI (verified working against `consolidated.lrcat`)

**Storage**: Parquet tables under
`platformdirs.user_data_dir("lightroom_2_darktable")` → on macOS
`~/Library/Application Support/lightroom_2_darktable/`. Inputs are the local
volume, the Lightroom catalog (read-only), and `relevant_files.csv` (nas
index, reused as-is per FR-015). No database, no writes outside the XDG dir.

**Testing**: pytest via `hatch test` (matrix 3.12, run in CI). Fixture
strategy: a synthetic Lightroom catalog built by test fixtures from minimal
DDL (subset of `Adobe_images`, `AgLibraryFile`, `AgLibraryFolder`,
`AgLibraryRootFolder`, `AgLibraryCollection`, `AgLibraryCollectionImage`) plus
a small fixture file tree. Static typing via `hatch run types:check` (mypy).

**Target Platform**: macOS (Chris's Mac, `/Volumes/photos-new` local volume).
No cross-platform abstraction required — personal paths are hardcoded
constants (per spec).

**Project Type**: library + CLI (`l2d` entry point, typer).

**Performance Goals**: Full-volume qualification in a single working session,
target under 2 hours for ~70k+ relevant files (SC-008), dominated by SHA-256
hashing; ray parallelism across cores; resumable per-directory scan chunks.

**Constraints**: Strictly read-only against all sources (SC-006);
nas unreachable by default (FR-013); no writes outside the XDG data dir
(FR-010/FR-011); hatch `fmt` (ruff) and mypy gates must pass in CI.
Remote collection (when explicitly requested) runs node-local: the
stdlib-only indexer executes on the target node's own Python 3.13+ and
only results are repatriated (R12).

**Scale/Scope**: ~70,554 nas index rows; 54,362 catalog images; whole-volume
local scan (relevant extensions only hashed; all files enumerated).

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle                                         | Gate                                                                                                                                                                                                                 | Status |
| ------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ |
| I. Lightroom source of truth                      | Catalog opened read-only/immutable; `consolidated.lrcat` is the only Lightroom authority; notebook-era flags (old `catalog-2-v13.lrcat`) MUST NOT be reused for Lightroom context                                    | PASS   |
| II. De-duplicate and rationalize                  | SHA-256 grouping across local + nas indexes; duplicate results reported, never auto-resolved                                                                                                                         | PASS   |
| III. Test first; document second; execute third   | Tasks will order tests before implementation; every notebook rule (extension taxonomy, excluded dirs, pick filter, path mappings) gets a unit test; the feature is entirely analysis — there is no write mode at all | PASS   |
| IV. Final deletion requires explicit human action | No delete/move/rename code path exists anywhere in the feature; outputs are reports only                                                                                                                             | PASS   |
| Data Safety Constraints                           | Writes confined to XDG data dir; machine + human readable reports before any future action                                                                                                                           | PASS   |
| Governance / workflow                             | Spec-driven via Spec Kit; no weakening of Principles I or IV anywhere downstream                                                                                                                                     | PASS   |

No violations — Complexity Tracking not required.

## Project Structure

### Documentation (this feature)

```text
specs/001-qualify-image-libraries/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/
│   └── cli.md           # Phase 1 output: CLI command contract
├── checklists/
│   └── requirements.md
└── tasks.md             # Phase 2 output (/speckit.tasks - NOT created yet)
```

### Source Code (repository root)

```text
src/lightroom_2_darktable/
├── __about__.py            # exists
├── console.py              # rich console (port from donnager dev)
├── constants.py            # personal paths, extension taxonomy, excluded
│                           # dirs, display-hint path mappings (hardcoded,
│                           # minimal abstraction per spec)
├── catalog.py              # read-only lrcat access: images, collections,
│                           # pick flags (sqlite3 immutable URI)
├── scanner.py              # volume walk, extension classification,
│                           # ray-parallel SHA-256 hashing
├── nas_index.py            # load relevant_files.csv / relevant.parquet
├── qualify.py              # missing-on-disk, unknown-to-lightroom,
│                           # companions, combined dedup
├── replication.py          # replication scorecard + discard-rule columns
├── outputs.py              # parquet writer, run manifest, rich summary
├── remote/
│   └── indexer.py          # self-contained, stdlib-only indexer shipped
│                           # over SSH and run ON remote nodes (donnager/
│                           # nas, Python 3.13+); emits CSV, repatriated
│                           # and converted to parquet locally (R12)
└── cli/
    └── __init__.py         # typer app: l2d scan | qualify | replicate
                            # (+ optional fetch-remote-index, FR-013)

tests/lightroom_2_darktable/
├── fixtures/
│   ├── lrcat_ddl.sql       # minimal synthetic catalog schema + seed rows
│   └── tree/               # small fixture file tree (images, sidecars,
│                           # duplicates, missing files)
├── constants_test.py       # taxonomy / mapping / exclusion rules
├── catalog_test.py         # joins, collection/pick derivation, read-only
├── scanner_test.py         # classification, hashing, error/edge handling
├── qualify_test.py         # missing/unknown/companions/dedup tables
├── replication_test.py     # statuses, discard columns, summary math
└── outputs_test.py         # XDG paths, parquet round-trip, provenance

lightroom-darktable-donnager-development/   # committed early per FR-015
```

**Structure Decision**: Single-project layout (repo default). The donnager
development directory is committed as-is at the repo root (FR-015) — it is
reference data (`relevant_files.csv`, `relevant.parquet`, notebooks) consumed
via a constants path, not merged into `src/`.

## Complexity Tracking

> None — Constitution Check has no violations to justify.
