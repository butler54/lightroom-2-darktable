# Quickstart: Consolidate a Known-Good Photo State

Phase 1 output — a validation/run guide. Implementation detail lives in
`tasks.md` (Phase 2).

## Prerequisites

- Python 3.12, `hatch` (`pip install hatch`)
- The reference volume `/Volumes/photos-new` mounted with the
  consolidated catalog present
- The nas index and donnager index under the XDG data dir
  (`~/Library/Application Support/lightroom_2_darktable/remote/`),
  refreshed as needed; nas/donnager reachable by SSH for node-local
  indexing (nothing requires it by default)
- Feature 001 module and its 71-test suite passing

## Install

```shell
git checkout 002-consolidate-known-good-state
hatch shell
l2d --help
```

## Validate with tests (no photo data touched)

```shell
hatch test --python 3.12   # fixtures only; includes metadata-only
                           # JPEG mutations and hash-regression tests
hatch run types:check      # mypy
make fmt                   # ruff gates
```

Expected: all tests pass, including:

- metadata-only JPEG/TIFF/PNG mutations hash equal;
- re-encoded/differently-cropped exports hash differently;
- cross-format JPEG/TIFF pairs do NOT match (owner decision);
- corrupt/unsupported containers return hash-error;
- each bucket assignment rule has a fixture test.

## Validate bucket-rule approval gate (FR-004)

```shell
l2d classify --rules-dir config --bucket23 config/bucket23.yaml \
  --index <local file_index.parquet> --nas-index <nas parquet> \
  --donnager-index <donnager parquet> --output-dir /tmp/xdg-test
```

Expected (before the rule is approved): exit 2 with a clear
"bucket23 rule not approved" message; no bucket 2/3 assignments are
made; the rest classify normally.

## Owner workflow: derive and approve the bucket-2/3 rule

```shell
l2d bucket23 propose --root /Volumes/photos-new \
  --write config/bucket23.yaml
```

Expected: a draft rule file with `approved_by: null` and empty
`export_rules`/`import_rules`, plus a distribution report enumerating
content files per top-level directory (Lightroom `*.lrdata`/`*.lrcat-data`
stores are pruned from the inventory). The report is the evidence the
owner uses to hand-author the export/import rules; the owner reviews the
draft, edits it to add those rules, then:

```shell
l2d bucket23 approve --file config/bucket23.yaml
l2d classify ...   # now bucket 2/3 assignments are enabled
```

## Owner workflow: missing-primaries recovery

```shell
l2d primaries --index <file_index> --nas-index <nas parquet> \
  --donnager-index <donnager parquet> --output-dir /tmp/xdg
```

Expected: candidate groups written to `primary_candidates.parquet`,
one per catalog-missing entry, with heuristic scores. For each group,
review the representative image(s) and the candidates side-by-side, then:

```shell
l2d primaries --confirm GROUP-ID --copy   # accepted: copy to catalog path
l2d primaries --reject GROUP-ID           # no copy, recorded
l2d primaries --unresolved GROUP-ID       # terminal bucket 8
```

Expected: confirmed candidates are copied (never moved) to the exact
catalog path; the source files are untouched; each group's state is
recorded for the resolution report.

## Full classification run

```shell
l2d classify --rules-dir config --bucket23 config/bucket23.yaml \
  --index <local file_index.parquet> --nas-index <nas parquet> \
  --donnager-index <donnager parquet>
```

Expected: `buckets.parquet` (one row per known file) and a markdown
report under `reports/` with the eight-bucket matrix, per-directory
breakdown, per-rule exclusion audit, and missing-primaries status.

## Verify completion

```shell
l2d exclusions audit --rules-dir config --index <local file_index.parquet>
```

Expected:

- bucket matrix sums to the known-file universe;
- bucket 7 count is 0 (or the remaining unknowns are explicitly listed
  for review);
- bucket 4 members each have a candidate source path;
- bucket 8 entries are recorded with the owner decision;
- every bucket-5 assignment cites an enabled rule id.

## What this feature will never do

No move, rename, or delete of any source file; no Lightroom import
without an explicit owner step; no writes outside the XDG data dir and
repo `reports/`/`config/`. Deletion remains a separate, explicit human
action per the constitution.
