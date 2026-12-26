# Quickstart: Qualify and Consolidate Image Libraries

Phase 1 output — a validation/run guide. Implementation detail lives in
`tasks.md` (Phase 2).

## Prerequisites

- Python 3.12, `hatch` (`pip install hatch`)
- `/Volumes/photos-new` mounted with the consolidated catalog at
  `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`
- The donnager artifacts committed at the repo root
  (`lightroom-darktable-donnager-development/relevant_files.csv`)

## Install

```shell
git checkout 001-qualify-image-libraries
hatch shell           # or: pip install -e .
l2d --help
```

## Validate with tests (no photo data touched)

```shell
hatch test             # fixture catalog + fixture tree; < 1 minute (SC-007)
hatch run types:check  # mypy
make fmt               # ruff gates
```

Expected: all tests pass against the synthetic fixture catalog and fixture
file tree (duplicates, missing files, orphan sidecars are all seeded
fixtures — see [data-model.md](data-model.md)).

## Validate read-only guarantees (SC-006)

```shell
CATALOG=/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat
stat -f '%m %z' "$CATALOG"
l2d qualify
stat -f '%m %z' "$CATALOG"
```

Expected: catalog mtime/size identical before and after; outputs only under
`~/Library/Application Support/lightroom_2_darktable/runs/<timestamp>/`.

## First real run (SC-001, SC-008)

```shell
l2d scan          # whole-volume index + hashing (target < 2h)
l2d qualify       # missing / unknown / duplicates / companions + summary
l2d replicate     # nas scorecard + expected-discarded count
```

Expected outcomes:

- Each command prints a rich summary and exits `0` (or `3` if unreadable
  files were skipped — count appears in the summary).
- `runs/<ts>/` contains `file_index.parquet`, the qualification tables,
  `replication.parquet`, `manifest.json`, `summary.txt` per command.
- Scan summary reconciles: indexed + excluded + error = scanned.
- Replication summary reconciles: replicated + missing-locally = relevant
  nas entries (SC-004), with "missing-locally but expected-discarded"
  reported separately.

## Re-derivation check (SC-005)

```shell
rm -rf ~/Library/"Application Support"/lightroom_2_darktable/runs/
l2d scan && l2d qualify && l2d replicate
```

Expected: fresh tables equivalent to the previous run ignoring run
timestamps.

## What this tool will never do

No move, rename, or delete of any source file; no NAS contact by default;
no writes outside the XDG data dir. Deletion decisions remain a separate,
explicit human action per the project constitution.
