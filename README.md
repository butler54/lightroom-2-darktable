# lightroom-2-darktable

A personal project to help transition from Adobe Lightroom to darktable. Build for the particular issues I have in mind.

**THIS IS CURRENTLY A WORK IN PROGRESS**

## Why?

I've used lightroom for many years. It's a great tool. However, I'm not getting as much value as I like from it for a number of reasons:

1. Lightroom classic can't sync to my iPad anymore
1. I'm using it sporadically
1. I barely use photoshop.

99% of my edits are in lightroom or in external effects (DXO labs film effects). I don't get value from photoshop today.

This has led to a desire to migrate to [darktable](https://www.darktable.org/) which is FOSS. However, I need to deal with the legacy of multiple lightroom catalogs and a bit of a mess.

## Questions that need to be answered:

### Single catalog questions

1. Has lightroom generated xmp sidecars for all the images xmp sidecars exist for? and list the ones it has not done so?
1. Which images are in lightroom but not in a collection?
1. Which images are in mulitiple collections?
1. Which images are missing?
1. Which images are in lightroom's directory tree but NOT in the lightroom database?
1. Have duplicate images being imported duplicate as measured by image hash.

### Multiple catalog questions

1. Are any collection names, excluding a reference list, duplicated
1. Are any images duplicated across catalogs?
1. Across multiple catalogs are images duplicated?

### Import actions:

1. For a lightroom collection create a folder tree, including `xmp` sidecars for that collection using copy.
1. For a set of lightroom collections create a folder tree for each as above.
1. For a set of lightroom collections do the same, however, moving files opportunistically and therefore guaranteeing no duplicates and skipping over files
1. For any of the above, do so, however, exclude images that have been flagged negatively

## Assumptions

### Design assumptions based on my environment

1. Multiple lightroom catalogs
1. File trees have been moved; potentially multiple times.
1. No Windows considered. Assume that this is been run on a mac or linux.
1. Don't rely on file system dates.

### Version assumptions

1. Lightroom classic only. Tested against catalog v 13 versions.

## Design choices:

1. Python: Why? I'm most comfortable with it.
1. Make the collections ready for Darktable but import into darktable using darktable native interfaces: Keep the moving parts down

## Qualification tooling (`l2d`)

Read-only analysis of the photo library against the current Lightroom
catalog. It never moves, renames, or deletes anything — all outputs are
parquet tables plus summaries written under the XDG data directory
(`~/Library/Application Support/lightroom_2_darktable/runs/<timestamp>/`),
plus markdown reports committed under `reports/`.
Final deletion always remains an explicit human action (project
constitution, `.specify/memory/constitution.md`).

```shell
hatch shell
l2d scan               # index /Volumes/photos-new and hash relevant files (ray-parallel)
l2d qualify            # missing-on-disk, unknown-to-Lightroom, companions, duplicates
l2d replicate          # score the nas index (relevant_files.csv) replication by sha256
l2d content-hash       # metadata-stripped content hashes for the unmatched remainder
l2d bucket23 propose   # draft the bucket-2/3 rule from the on-disk trees (approved_by: null)
l2d bucket23 approve   # stamp owner approval + version on the reviewed draft
l2d classify           # assign every known file to exactly one bucket (needs the approved rule)
l2d primaries          # group remote candidates for catalog-missing primaries (--confirm/--copy)
l2d exclusions audit   # per-rule exclusion audit -> reports/exclusions-audit.md
```

Optional (never run by default; only when a gap is discovered):

```shell
l2d fetch-remote-index --host chris@donnager-linux.story-beta.ts.net
```

Runs the stdlib-only indexer ON the remote node and repatriates only the
resulting CSV (constitution Principle V: remote collection runs on the
source node).

Exit codes: `0` success, `2` bad/missing input (e.g. volume not mounted,
missing catalog/index/rules, or an unapproved bucket-2/3 rule),
`3` completed but some files were unreadable (count in the summary).

### The eight-bucket model (`l2d classify`)

Every known file (image/raw/movie) is assigned to exactly one bucket
(spec 002 US2):

1. correctly in the consolidated Lightroom catalog and present on photos-new
1. on photos-new, not in Lightroom — a legitimate export per the approved rule
1. on photos-new, not in Lightroom — needs import per the approved rule
1. not on photos-new — the minimum viable set, with remote candidate sources
1. not on photos-new — covered by an enabled declarative discard rule
1. not on photos-new, but content-equivalent to a file that is (no copy needed)
1. unknown — surfaced for owner review and driven to zero
1. known missing everywhere (terminal; requires a recorded owner decision)

The bucket-2/3 rule (`config/bucket23.yaml`) is owner-approved declarative
data: `l2d bucket23 propose` inventories the tree and writes a **draft**
(`approved_by: null`); nothing is assigned to bucket 2 or 3 until the
owner runs `l2d bucket23 approve` (FR-004). `l2d classify` fails closed
(exit 2) while the rule is missing or a draft, writes `buckets.parquet`
plus `reports/bucket-matrix.md` per run.

`l2d primaries` groups remote candidates for the ~40 catalog-missing
primaries by filename + directory + EXIF capture date. Decisions are
owner-driven: `--confirm GROUP [--copy]` copies (never moves) an accepted
candidate to the exact catalog path, `--reject GROUP` discards it, and
`--unresolved GROUP` records the terminal bucket-8 decision.

## License

`lightroom-2-darktable` is distributed under the terms of the [Apache-2.0](https://spdx.org/licenses/Apache-2.0.html) license.
