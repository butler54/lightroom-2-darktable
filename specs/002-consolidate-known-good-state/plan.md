# Implementation Plan: Consolidate a Known-Good Photo State on /Volumes/photos-new

**Branch**: `002-consolidate-known-good-state` | **Date**: 2027-01-02 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/002-consolidate-known-good-state/spec.md`

## Summary

Build on the existing `lightroom_2_darktable` qualification module to
produce a defensible **known-good state** for `/Volumes/photos-new`:

1. **Bucket classification**: every in-scope image/movie (union of the
   consolidated catalog, local disk index, nas index, and donnager index,
   deduped by content identity) is assigned to exactly one of **eight
   buckets** — (1) in consolidated Lightroom, (2) correctly exported on
   disk, (3) on disk needing import, (4) minimum-viable backfill set,
   (5) discard-marked, (6) duplicate, (7) unknown (drive to zero),
   (8) known-missing-everywhere (terminal, never actionable). Bucket 4 is
   the **minimum viable set** of unbacked, non-re-derivable content to
   bring to photos-new; exports whose original is safe locally are
   excluded.
1. **Metadata-tolerant identity**: files already matched by SHA-256 keep
   their matches; the unmatched remainder is re-hashed with a
   metadata-stripped content hash (JPEG, TIFF, PNG, DNG, CR2, ARW) so
   Lightroom metadata rewrites don't fake "missing" content. Remote
   hashing runs on the source nodes (constitution Principle V).
1. **Missing-primary recovery**: the ~40 catalog-missing entries (36 CR2,
   3 TIF, 1 JPG) get remote candidates by filename/directory/EXIF
   heuristics, then group-level visual confirmation before any copy to the
   exact catalog path.
1. **Declarative exclusions + audit**: notebook exclusion knowledge is
   extracted to `config/*.yaml` with provenance and a per-rule audit
   report; reports live under `reports/`.

Execution is staged so fullsend can execute via GitHub issues; interactive
visual-confirmation checkpoints stay with the owner.

## Technical Context

**Language/Version**: Python 3.12 (hatch env + CI matrix; local work runs
`hatch --python 3.12`).

**Primary Dependencies**:

- Existing: `typer`, `rich`, `pandas`, `pyarrow`, `platformdirs`, `ray[all]`,
  stdlib `sqlite3` (immutable read-only catalog), `hashlib`
- Metadata-stripped hashing: stdlib-only byte-level parsing (research
  R1–R5); **no new runtime dependency** (validated against Pillow,
  tifffile, rawpy, exiftool, jpegtran, and libvips alternatives)
- Test: pytest via `hatch test` (3.12)

**Storage**: parquet intermediates and run manifests under
`platformdirs.user_data_dir("lightroom_2_darktable")` (FR/XDG outputs);
committed markdown reports under `reports/`; declarative exclusion and
mapping rules under `config/`.

**Testing**: pytest via `hatch test` (fixture tree with .lrdata store, a
fixture catalog, and metadata-only-mutated JPEGs as the identity
regression set — the wedding spot-check pairs are the canonical
fixture); `hatch run types:check` (mypy); `hatch check code`/`fmt`
(ruff) gates in CI.

**Target Platform**: macOS (Chris's Mac) plus node-local execution on
donnager and the nas (Python 3.13+/3.15, stdlib-only indexer scripts).

**Project Type**: library + CLI (`l2d` extended with new commands;
feature 001's commands remain).

**Performance Goals**: Content-hash only the unmatched remainder, not the
whole library; on-node hashing avoids per-file network reads and respects
the NAS's limited CPU. Local scan path stays fast (~9 min on the new
volume with lrdata pruned).

**Constraints**: Read-only against all sources (SC-007); no writes
outside XDG data dir and repo `reports/`/`config/`; metadata stripping
must never touch image-data bytes; XMP sidecars and non-image files are
out of the universe entirely (owner directive 2027-01-02).

**Scale/Scope**: 55,168 catalog images; 77,689 local hashed files;
nas 70,553; donnager 72,038. Only ~45k remote rows are unmatched by
existing SHA-256 matches; the non-catalog in-scope local population
for the bucket-2/3 rule is just 2,323 files (398 clear exports, 82
clear imports, 897 owner-review, 946 non-photo exclusions).

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle                                       | Gate                                                                                                                                    | Status |
| ----------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | ------ |
| I. Lightroom source of truth                    | `consolidated.lrcat` is the only catalog authority; opened immutable read-only; missing-catalog entries are adjudicated, never invented | PASS   |
| II. De-duplicate and rationalize                | Identity is content-based; metadata rewrites must not fracture identity; duplicates are reported, never auto-resolved                   | PASS   |
| III. Test first; document second; execute third | Every rule (hash, bucket, exclusion) lands with tests written first; new executable paths have covering tests                           | PASS   |
| IV. Human-only deletion                         | No delete/move/rename code paths anywhere; copies only; bucket 8 terminal, never a delete trigger                                       | PASS   |
| V. Remote collection on the source node         | Any remote re-hash runs on the node and repatriates results; the feature never reads remote filesystems per file over SSH/mounts        | PASS   |
| Data Safety Constraints                         | Writes confined to XDG data dir + repo `reports/`/`config/`; machine- and human-readable reports                                        | PASS   |
| Governance / workflow                           | Spec-driven; bucket 8 is a new bucket, not a silent discard; no weakening of I–V                                                        | PASS   |

No violations — Complexity Tracking not required.

**Post-design re-check (Phase 1)**: PASS. The design keeps catalog
access immutable read-only, identity and bucket assignment fully
report-only, writes confined to XDG data dirs plus repo
`reports/`/`config/`, no delete/move paths, remote hashing node-local
only, and bucket 8 terminal rather than a hidden discard. The new
`.lrdata` audit rows and `tool_version`/error provenance strengthen the
data-safety constraints.

## Project Structure

### Documentation (this feature)

```text
specs/002-consolidate-known-good-state/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/
│   └── cli.md           # Phase 1 output: extended CLI contract
├── checklists/
│   └── requirements.md
└── tasks.md             # Phase 2 output (/speckit.tasks - NOT created yet)
```

### Source Code (repository root)

```text
src/lightroom_2_darktable/
├── (existing 001 module: catalog, constants, scanner, nas_index,
│   outputs, qualify, replication, remote, cli)
├── content_hash.py      # NEW: metadata-stripped hashing per format
├── exclusions.py        # NEW: config-driven exclusion/discard rules
├── classify.py          # NEW: seven-bucket -> eight-bucket assignment
├── bucket23.py          # NEW: owner-approved export-vs-import rule
├── primaries.py         # NEW: missing-primary heuristics + staging
└── reporting.py         # NEW: bucket matrix, audits, markdown reports

config/                  # NEW: declarative YAML (exclusions, path maps,
│                        #       taxonomy, bucket-2/3 rule) with provenance
├── exclusions.yaml
├── path-mappings.yaml
├── taxonomy.yaml
└── bucket23.yaml

reports/                 # NEW: committed markdown reports

tests/lightroom_2_darktable/
├── (existing 001 tests)
├── content_hash_test.py # metadata-only change => equal hash;
│                        # re-encode/crop => different; cross-format
│                        # equality NOT claimed; corrupt => hash-error
├── exclusions_test.py   # rule loading + provenance + audit counts
├── classify_test.py     # all eight buckets; minimum-viable set;
│                        # source-flag; unknown=zero
├── bucket23_test.py     # approved-rule application, unapproved refusal
├── primaries_test.py    # candidate grouping; exact-path staging
└── reporting_test.py    # bucket matrix, per-rule audit

lightroom-darktable-donnager-development/  # reference source for rules
```

**Structure Decision**: Extend the existing single-project module. The
001 feature's scanner, catalog access, nas index, outputs, and CLI are
reused rather than duplicated; new modules are siblings. Declarative
rules live in `config/` (not code), and reports in `reports/` (committed
per the owner's request); bulky parquet stays under XDG.

## Complexity Tracking

> None — Constitution Check has no violations to justify.

## Task Organization (owner directive, 2027-01-02)

`tasks.md` MUST split work into two explicitly-labeled execution classes
rather than interleaving them:

- **Code-only tasks** — pure code/tests with no dependency on real data,
  real volumes, remote access, or the owner's machine. These are
  dispatchable to the fullsend harness via GitHub issues.
- **Environment-dependent tasks** — anything that must run against the
  actual library/volumes/remote nodes (real indexing runs, the
  bucket-2/3 rule derivation and approval, visual-confirmation loops,
  staging copies, final report generation). These run in the owner's
  session context, never in CI or fullsend.

Each task in tasks.md carries an explicit `execution: code` or
`execution: local` marker, and the dependency graph identifies which
local tasks block on code tasks (and vice versa).
