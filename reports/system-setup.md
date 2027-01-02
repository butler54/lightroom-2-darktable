# System Setup Analysis — Photo Consolidation

Date: 2027-01-02. Snapshot of the environment the consolidation operates
in, for readers of the bucket reports.

## Machines and roles

| Machine                            | Access       | Role                                             | Python                                       |
| ---------------------------------- | ------------ | ------------------------------------------------ | -------------------------------------------- |
| Mac (this host)                    | local        | Reference set, Lightroom host, analysis runner   | 3.12 (hatch, pinned); 3.13–3.15 also present |
| `nas.story-beta.ts.net`            | `ssh root@`  | NAS photos share — source only, never written to | 3.13.5                                       |
| `donnager-linux.story-beta.ts.net` | `ssh chris@` | Linux working copy / compute node                | 3.15.2                                       |

Node-local work ships a stdlib-only indexer over SSH and repatriates only
the CSV result (constitution Principle V); no remote filesystem is
scanned over a mount or per-file SSH.

## Reference volume

- `/Volumes/photos-new` — 3.6 TiB (new disk; replaced the prior ~2.3 TiB
  volume, preserving file birthtimes).
- Lightroom catalog:
  `/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`
  (55,168 catalog images as of 2027-01-01; ~806 imported since the
  December baseline).
- Lightroom internal stores, pruned from all content analysis
  (owner directive, 2027-01-01): `consolidated Helper.lrdata`,
  `consolidated Previews.lrdata`, `consolidated Smart Previews.lrdata`
  (50,656 preview DNGs), and `consolidated.lrcat-data`. Together they
  held ~154k files that were previously mistaken for library content.
- `2026_setup/photos/` is a long-standing partial mirror of nas trees
  (`nas/chris-old`, `nas/new-collections`, `nas/bron-old`, etc., file
  birthtimes 2017–2022), not an active copy. Other trees:
  `lightroom-local-2020`, `lightroom-Nov-2025`, `old_laptop_stuff`,
  `chris-workcomputer-pictures-archive`, year folders, `post-processing`,
  `scans-downloads`, `Movies`, `test`.

## Indexes and reports (XDG data dir)

Location: `~/Library/Application Support/lightroom_2_darktable/`

- `runs/<UTC-timestamp>/` — `file_index.parquet`, qualification tables
  (`missing_on_disk`, `unknown_to_lightroom`, `companions`, `duplicates`,
  `replication`), `manifest.json` (tool version, inputs, row counts,
  error count), and `summary.txt`.
- `remote/nas-20270101.csv` + `.parquet` — fresh node-local nas index
  (70,553 files).
- `remote/donnager-20270101.csv` + `.parquet` — fresh node-local
  donnager index (72,038 files).

The repository also carries the historical
`lightroom-darktable-donnager-development/relevant_files.csv` (70,553
data rows) and its regenerated `relevant.parquet` (see T034).

## Current qualification baseline (2027-01-01)

- Local: 77,689 hashed files (100,632 scanned, 0 errors after .lrdata
  pruning).
- Catalog: 55,168 images; 40 catalog entries missing on disk (36 CR2,
  3 TIF, 1 JPG; 39 under the historical
  `/Volumes/photos-new/nas/new-collections/2018/2018-06-10` path).
- Nas: 70,553 relevant files; 25,594 (36.2%) replicated to the local
  reference set by SHA-256.
- Donnager: 72,038 relevant files; 26,284 on local. `nas_photos/` is
  70,552 files — a near-mirror of the nas share.
- Only 2,323 in-scope on-disk files are not referenced by the catalog;
  the bucket-2/3 rule proposal and adjudication list are in
  `specs/002-consolidate-known-good-state/research.md` (R8).

## Access and operational constraints

- GitHub: SSH key (YubiKey-resident) unavailable in this session;
  remote switched to HTTPS with the `gh` token. Node SSH access works.
- Git safety: `.envrc` (contains an SMB password) and `.git-donnager/`
  (preserved inner-repo metadata, history on `origin/cli`) are
  gitignored; `*.ipynb` is ignored globally with a targeted exception
  for the donnager notebooks; `.ipynb_checkpoints/` and `.opencode/`
  are never committed (the `block-ide-dirs` CI rule also blocks them).
- CI gates: `block-ide-dirs`, `fmt (3.12)` (hatch/ruff + mdformat),
  `test (3.12)`, GitGuardian, and the fullsend review agents.
- Node work: indexers are stdlib-only and must run on the node itself;
  results are repatriated to the XDG data dir. The nas index is
  `nas-20270101.csv`/`.parquet`; donnager's is `donnager-20270101.*`.

## Outstanding environment facts for reviewers

- donnager-linux was intermittently unavailable earlier in this
  session and is reachable at the time of writing.
- `uv`/`HATCH_PYTHON` in the owner shell default to Python 3.14, which
  breaks ray wheels; all commands use `hatch ... --python 3.12`.
- The photos volume is 42% full (3.6 TiB), so staging copies of
  accepted bucket-4 candidates has ample headroom.
