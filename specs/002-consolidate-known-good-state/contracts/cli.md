# CLI Contract: `l2d` (feature 002 additions)

Phase 1 output. Extends feature 001's contract (see
`specs/001-qualify-image-libraries/contracts/cli.md`). All global
invariants from that contract hold: read-only against inputs; writes
confined to the XDG data dir (runs/tables) and repo `reports/`/`config/`;
no file moved, renamed, or deleted; NAS/donnager contacted only via the
node-local `fetch-remote-index` path.

## Global invariants (unchanged)

- **Read-only**: the only writes are under
  `platformdirs.user_data_dir("lightroom_2_darktable")/runs/<timestamp>/`
  plus `reports/` and `config/` in the repository.
- **Exit codes**: `0` success; `2` bad/missing input (unmounted volume,
  missing catalog/index/rules, wrong-shape parquet); `3` completed with
  unreadable-file errors.
- **Never deletes**, even in staging: accepted candidate files are
  *copied* to the catalog path; sources stay untouched.

## `l2d content-hash`

Build metadata-stripped content hashes for the unmatched remainder
(research R7: reuse existing SHA-256 matches; hash only unmatched rows).

```text
l2d content-hash [--index PATH] [--compare-index PATH]...
                 [--source local|nas|donnager] [--output-dir PATH]
```

- `--compare-index` (repeatable, **required**): the matched SHA-256
  digests are the union of the `sha256` column across the given
  indexes. Rows whose `sha256` is in that set are `reused` (never
  re-hashed); only the unmatched remainder is hashed per
  `content_hash.py` (research R1–R5). Omitting `--compare-index`
  exits 2 — a full-index hash is not a mode we use.
- Writes `content_hash.parquet` (FileRecord columns + `content_hash`,
  `content_hash_status`) + manifest into a new run dir.
- `hash-error` rows carry `content_hash_status=error` and flow to
  bucket 7 (FR-005).

## `l2d content-hash-remote`

Content-hash the unmatched remainder ON the remote node
(constitution Principle V, FR-011).

```text
l2d content-hash-remote --host HOST --remote-index PATH
                        [--compare-index PATH]... [--output-dir PATH]
```

- Ships the stdlib-only `content_hash` parser plus a file holding the
  matched SHA-256 set (the union of the `--compare-index` `sha256`
  columns) to the node; `--remote-index` names the node's own CSV index
  (`relevant_files.csv` shape) ON the node. Omitting `--compare-index`
  exits 2, same rule as `content-hash`.
- On the node, rows whose `sha` is in the matched set are skipped and
  the unmatched image/raw remainder is hashed with the SAME parser the
  local path uses; only the small CSV result (`path`, `content_hash`,
  `status`) is repatriated and converted to `remote_content_hash.parquet`
  under the XDG data dir. Remote files are never read over SSH/mounts
  per file.
- Exit codes: `0` success; `2` bad/missing inputs or failed SSH/SCP;
  `3` the remote hasher completed with hash-error rows (the CSV is
  still repatriated and converted).

## `l2d classify`

Assign every known file to exactly one bucket (1–8) using declarative
rules.

```text
l2d classify [--catalog-path PATH] [--index PATH] [--nas-index PATH]
             [--donnager-index PATH] [--rules-dir PATH]
             [--bucket23 PATH] [--output-dir PATH]
```

- Inputs: consolidated catalog, local index, nas index, optional
  donnager index, the exclusion rules (default
  `--rules-dir config/exclusions.yaml`, the rules file itself — a
  directory may be passed explicitly, in which case every `*.yaml`
  entry in it must be a rules file), and the owner-approved
  `config/bucket23.yaml` (default `--bucket23 config/bucket23.yaml`).
- **Fails closed (exit 2)**: a missing or draft (`approved_by: null`)
  bucket-2/3 rule blocks classification before any assignment — files
  requiring the rule stay unclassified rather than misassigned
  (FR-004). `config/` rule provenance is echoed into the run.
- Produces `buckets.parquet` (one row per known file with `bucket`,
  `rule_id`, `evidence`) plus the bucket matrix markdown under
  `reports/bucket-matrix.md`.
- Bucket 8 (known missing everywhere) is terminal and reported;
  bucket 7 must be empty for the completion signal.

## `l2d bucket23`

Derive and approve the bucket-2/3 rule (US2 flow).

```text
l2d bucket23 propose [--root PATH] [--write PATH]
l2d bucket23 approve --file PATH [--by NAME]
```

- `propose` inventories the on-disk trees and writes a **draft** rule
  file (`--write`, default `config/bucket23.yaml`) with
  `approved_by: null` plus a distribution report of what each proposed
  matcher covers (written next to the draft as
  `<stem>-distribution.md`). It never overwrites an already-approved
  rule (exit 2). Nothing is classified with it yet.
- `approve` stamps `approved_by` (`--by`, defaulting to the repo's git
  `user.email`) and bumps `version` after the owner reviews the
  proposal (validate_edit enforces version-bump-on-edit); it refuses
  (exit 2) an already-approved rule. Only then does `l2d classify` use
  the rule.

## `l2d primaries`

Heuristic candidate generation + visual confirmation for the ~40
catalog-missing entries.

```text
l2d primaries [--catalog-path PATH] [--index PATH]
              [--nas-index PATH] [--donnager-index PATH]
              [--state PATH] [--output-dir PATH]
l2d primaries --confirm GROUP [--copy] [--reject GROUP] [--unresolved GROUP]
              [--state PATH]
```

- Generates `primary_candidates.parquet`: candidate groups by
  filename + directory + EXIF capture date, each with a
  `representative_path` for visual comparison and a `state`
  (`proposed`). With `--state PATH` the table is also pinned there.
- Decision flags record the owner's decisions against the candidate
  parquet (`--state`, defaulting to the latest run's
  `primary_candidates.parquet`); GROUP is the group's exact
  `catalog_full_path`. `--confirm GROUP` records the confirmation;
  with `--copy` it copies (never moves) the accepted candidate to the
  exact catalog path — `--copy` without `--confirm` exits 2;
  `--reject GROUP` removes the group from consideration without
  copying; `--unresolved GROUP` records the terminal bucket-8
  decision. Decisions only start from `proposed` (invalid transitions
  exit 2).
- Interactive review (which groups to confirm/reject) is owner-driven;
  the CLI only records decisions.

## `l2d exclusions`

Audit the declarative exclusion rules.

```text
l2d exclusions audit [--rules-dir PATH] [--index PATH]
```

- Reports per-rule affected counts and samples across the local index
  (the rules are hard first-pass exclusions for classification) into
  `reports/exclusions-audit.md`. `--rules-dir` defaults to
  `config/exclusions.yaml` (the rules file itself); a directory may be
  passed explicitly, in which case every `*.yaml` entry in it must be a
  rules file. Only in-scope image/raw/movie rows are audited (FR-005);
  metadata and other rows (e.g. `.DS_Store`) are never exclusion
  candidates. The report-writer API requires both the `path` and
  `extension_class` columns: path-only frames are rejected rather than
  audited without the FR-005 scope.

## Existing commands reused

- `l2d scan` — local index (now with `.lrdata` pruning, microsecond run
  dirs, error reconciliation).
- `l2d qualify`, `l2d replicate` — feature 001 scorecards, still
  available; the bucket matrix supersedes them for decision-making but
  does not replace them.
- `l2d fetch-remote-index` — node-local index collection; the shipped
  indexer is stdlib-only and now also prunes Lightroom stores.
