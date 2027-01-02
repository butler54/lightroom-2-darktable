# Feature Specification: Consolidate a Known-Good Photo State on /Volumes/photos-new

**Feature Branch**: `002-consolidate-known-good-state`

**Created**: 2027-01-02

**Status**: Draft

**Input**: User description: "Consolidate a 'known good' state on /Volumes/photos-new which can drive future state backups out of band with the existing copies on donnager-linux / the nas. Bucket every photo as: (1) correctly in the consolidated Lightroom, (2) correctly on disk but not in Lightroom as exported, (3) incorrectly on disk and not in the consolidated Lightroom, needing import, (4) not on disk and should be moved into (2) or (3), (5) not on disk and marked discard, (6) not on disk and a duplicate, (7) unknown — drive to zero. Follow the exclusions built into the notebooks in lightroom-darktable-donnager-development. Extend hashing to check image content only (metadata may be updated by Lightroom). Use heuristic matching (e.g. directories) to find potential matches for the ~40 missing primary files. Consolidate discard/lookup tables into declarative configuration files (YAML). Out of scope: removing duplicates from the Lightroom catalog, XMP metadata. DO use interactive visual comparison loops, GitHub-issue delegation to fullsend, iterative code, sub-agent delegation, remote execution on nas/donnager, and thorough review at every stage. NEVER delete files."

## Clarifications

### Session 2027-01-02

- Q: Is a RAW file and its JPEG/TIFF export the same photo for duplicate purposes? → A: No. Pixel/render-identical image content only; a RAW and its export are distinct files. An unbacked RAW still counts as missing even when its export exists locally.
- Q: How is the metadata-independent content hash computed? → A: Metadata-stripped byte hash — strip EXIF/XMP/metadata segments from the compressed bytes of every supported format (JPEG, TIFF, PNG, DNG, CR2, ARW) and hash the remaining image-data bytes. This is not a decode-and-render hash; re-encoded or differently-cropped exports are different content.
- Q: How much re-indexing is required? → A: Files already matched by existing SHA-256 hashes keep their matches and are NOT re-hashed. Metadata-stripped content hashes are computed only for the currently unmatched remainder, on both the local and remote sides.
- Q: Does bucket 4 (must come to photos-new) include exports whose original is safe locally? → A: No. The minimum viable set is unbacked content only — a file with no copy on photos-new and not re-derivable from a local original. Missing exports of safe originals are reported but excluded from the minimum set.
- Q: What makes an on-disk file "correctly exported" (bucket 2) vs "needs import" (bucket 3)? → A: Derive a candidate rule from the actual directory trees and present it for owner approval before any classification; no file is auto-classified from an unapproved rule.
- Q: How authoritative are the notebook exclusions? → A: Apply them as hard first-pass rules, extracted into `config/` as declarative YAML with provenance (notebook, cell), accompanied by a report of exactly what each rule excludes so individual rules can be audited or retired.
- Q: How are the ~40 catalog-missing primaries found? → A: Candidates by filename + directory + EXIF capture date; acceptance by representative visual comparison per group (interactive), never by filename alone; accepted candidates are staged for copy to the catalog's exact expected path for Lightroom relinking.
- Q: Is "missing on the nas" a concept? → A: No. Nothing is retired or declared missing on the remotes. The goal is a known-good state on /Volumes/photos-new; the remotes are sources for filling gaps and future backup targets.
- Q: Beyond classifying and reporting, which actions does this feature itself perform? → A: The feature copies only confirmed missing-primary candidates (FR-009/FR-010). Buckets 3 and 4 are classify-and-report only — the owner performs any Lightroom imports and any backfill copies; the feature never imports into Lightroom.
- Q: What counts as a "known file" for the 100%-classification target (SC-001)? → A: The union of consolidated.lrcat references ∪ local disk index ∪ nas index ∪ donnager index, deduplicated by content identity; every member receives exactly one bucket assignment.
- Q: Files absent from photos-new with no copy anywhere on any remote (never backed up) have no valid bucket — which bucket? → A: A new bucket 8, "known missing everywhere" — recorded and reported, a terminal state that counts as classified (satisfies SC-001), is not bucket 7, and is explicitly excluded from the minimum viable set (bucket 4). Unresolvable missing-primary decisions also land in bucket 8.
- Additional input: Scope is images and movies only (Lightroom-manageable content). Non-image files are immediately discarded from consideration; XMP sidecars are ignored. "Immediately discarded" means excluded from the feature's universe — NOT deleted from disk (Constitution IV unaffected) and NOT bucket 5 (bucket 5 is a photo-level human discard decision; this is a scope exclusion). Non-image files never become known files and never enter bucket assignment. XMP sidecars are excluded from the universe and from all bucket/duplicate/companion analysis. Documented taxonomy default (owner may override): images (jpg, tif, tiff, png, heic, bmp, gif, jpeg, hdr), raw (cr2, arw, dng), `psd` (Lightroom-manageable image), and movies (mov, m4v, avi) are IN scope; `ai`, `pano` (the notebook's "metadata companions"), `zip` archives, documents, and other non-image files are OUT of scope; `xmp` ignored. Movie identity uses the existing SHA-256 byte hash — the metadata-stripped content hash (FR-001) applies to image formats only.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Metadata-tolerant content identity (Priority: P1)

Chris runs a content-hash index over the unmatched remainder of the library
(after the SHA-256 matched population is excluded) so that files whose
metadata Lightroom has rewritten still match their true copies, while files
with genuinely different image content (different export, crop, or
rendering) stay distinct.

**Why this priority**: Every bucket decision depends on identity. If
metadata changes look like different photos, the missing sets are
inflated and the known-good state can never be trustworthy. The earlier
wedding-cataloged case (same pixels, different embedded XMP) proves the
failure mode exists.

**Independent Test**: On a fixture set containing (a) a JPEG with
rewritten EXIF/XMP metadata, (b) the same JPEG unmodified, (c) the same
pixels re-exported as TIFF, (d) the same photo re-encoded with different
settings — the content hash matches a↔b, and does NOT match a↔c or a↔d.
Delivers value on its own: a trustworthy identity index.

**Acceptance Scenarios**:

1. **Given** a JPEG and a byte-identical copy with an updated embedded XMP
   packet, **When** the content hash is computed, **Then** both hashes are
   equal.
1. **Given** the same JPEG re-encoded with different quality/size, **When**
   the content hash is computed, **Then** the hashes differ (different
   image data) and the files remain distinct photos.
1. **Given** a JPEG and a TIFF encoding of the same pixels, **When** the
   content hash is computed, **Then** the hashes differ and the files are
   distinct files of one photo; cross-format identity is not claimed.
1. **Given** any RAW container (DNG/CR2/ARW), **When** metadata is
   stripped, **Then** the hash covers only the image-data payload and is
   stable across metadata writes.
1. **Given** a file already matched by SHA-256, **When** the content index
   is built, **Then** it is not re-hashed and its existing match is
   reused.

### User Story 2 - Eight-bucket classification of the consolidated state (Priority: P1)

Chris classifies every known file into exactly one of eight buckets with
the goal of driving bucket 7 (unknown) to zero. The known-file universe
is IMAGES AND MOVIES ONLY — content Lightroom can manage. Non-image,
non-movie files and XMP sidecars are excluded from the universe entirely
and are never bucketed (this is a scope exclusion, not bucket 5, and
nothing is deleted from disk — Constitution IV):

1. **Correctly in consolidated Lightroom**: referenced by
   `consolidated.lrcat` and present on `/Volumes/photos-new`.
1. **Correctly on disk, not in Lightroom (exported)**: present on disk,
   absent from the catalog, and classified as a legitimate export by the
   owner-approved bucket 2/3 rule.
1. **Incorrectly on disk, not in Lightroom (needs import)**: present on
   disk, absent from the catalog, and classified as needing import.
1. **Not on disk, should come to photos-new (minimum viable set)**: no
   content copy on photos-new, not re-derivable from a local original;
   remote copies are candidate sources for the owner to act on.
1. **Not on disk, marked discard**: no copy on photos-new, covered by a
   declarative exclusion rule.
1. **Not on disk, duplicate**: no copy on photos-new but content-equivalent
   to a file in buckets 1–3.
1. **Unknown**: must be reviewed and driven to zero.
1. **Known missing everywhere**: absent from photos-new and no copy on
   any remote (e.g., a catalog reference that was never backed up
   anywhere). Recorded and reported, but never actionable — no copy is
   possible. A terminal state: it IS classified (satisfies the SC-001
   100% bar) and it is NOT bucket 7, so it does not block the
   unknown-zero goal. Explicitly excluded from the minimum viable set
   (bucket 4), whose members all have a candidate source path.

Bucket 4 is the minimum viable set for future backup; buckets 5 and 6
require no copy. Remote files are never described as "missing" — they are
evidence and candidate sources only. Bucket 8 is not "missing" either —
it is "known missing everywhere", a recorded, terminal disposition. This
feature is classify-and-report
for buckets 2–6 and 8: it copies only confirmed missing-primary candidates
(FR-009/FR-010) and performs no other transfers, no backfill copies, and
no Lightroom imports — those are owner-executed.

**Why this priority**: This is the deliverable the whole exercise exists
for — a defensible known-good state and a minimal, actionable transfer
list.

**Independent Test**: On a fixture library with one file in each bucket,
the classification assigns all eight correctly and reports bucket 4 as
the minimum viable set. Delivers value on its own: a complete,
reproducible account of the library.

**Acceptance Scenarios**:

1. **Given** a file referenced by `consolidated.lrcat` that is present on
   disk, **When** classification runs, **Then** it is bucket 1.
1. **Given** a file on disk matching the owner-approved export rule,
   **When** classification runs, **Then** it is bucket 2.
1. **Given** a file on disk matching neither catalog nor export rule,
   **When** classification runs, **Then** it is bucket 3.
1. **Given** a file absent locally whose only copies are on remotes, with
   no local original, **When** classification runs, **Then** it is in
   bucket 4 (minimum viable set) with its candidate source paths.
1. **Given** a file absent locally whose original RAW exists on
   photos-new, **When** classification runs, **Then** it is reported as
   re-derivable and is NOT in the minimum viable set.
1. **Given** a file covered by a YAML discard rule and absent locally,
   **When** classification runs, **Then** it is bucket 5 and the
   authorizing rule id is recorded.
1. **Given** a file absent locally but content-equivalent to a
   bucket-1/2/3 file, **When** classification runs, **Then** it is
   bucket 6.
1. **Given** a file matching no rule, **When** classification runs,
   **Then** it is bucket 7 and appears in the unknowns report.
1. **Given** a file absent from photos-new with no copy on any remote and
   no owner discard decision, **When** classification runs, **Then** it is
   bucket 8 — reported as its own bucket, excluded from the minimum viable
   set, and never staged for copy.

### User Story 3 - Recover the catalog-missing primaries (Priority: P2)

Chris resolves the ~40 catalog entries that reference files absent on disk
(36 CR2, 3 TIFF, 1 JPEG in the 2026-12-27 baseline; 39 under the historical
`new-collections/2018/2018-06-10` path). Candidate matches are gathered
from remote indexes by filename and directory, presented in groups with
representative visual side-by-side comparison, and accepted candidates
are staged/copied to the exact paths the catalog expects.

**Why this priority**: These are files Lightroom believes it manages —
the integrity of the known-good state depends on closing them, but they
are a bounded set behind the two P1 foundations.

**Independent Test**: For a fixture catalog with a missing raw file and a
same-named remote candidate, the tool proposes the candidate group,
awaits confirmation, and copies the accepted file to the exact catalog
path. Delivers value on its own: the missing-primaries report.

**Acceptance Scenarios**:

1. **Given** a missing catalog entry, **When** heuristics run, **Then**
   candidate remote files are found by filename and directory
   (36 of 40 in the baseline have a same-named remote candidate).
1. **Given** a missing catalog entry with no candidate anywhere and an
   owner decision that it is unresolvable, **When** classification
   runs, **Then** it is bucket 8 (known missing everywhere), reported
   as its own bucket, and never staged.
1. **Given** a candidate group, **When** review is presented, **Then** a
   representative visual comparison is shown for the group, never a
   filename-only auto-accept.
1. **Given** a confirmed candidate, **When** staging completes, **Then**
   the file is copied to the exact catalog path (never moved), leaving
   the source untouched.
1. **Given** an unconfirmed candidate, **When** staging completes,
   **Then** nothing is copied and the group remains in review state.

### User Story 4 - Declarative exclusions and audit reporting (Priority: P2)

Chris consolidates the notebook-era exclusion knowledge (excluded
directories, discard rules, path mappings, extension taxonomy) into
reviewable declarative configuration files, and every classification run
emits reports showing what each rule excluded and why.

**Why this priority**: The notebooks are the source of truth for discard
intent but are opaque; classification results must be explainable and
the rules must be maintainable outside notebooks.

**Independent Test**: A classification run reports per-rule excluded
counts with provenance, and changing a rule file changes the bucket
assignment deterministically. Delivers value on its own: a transparent,
auditable exclusion policy.

**Acceptance Scenarios**:

1. **Given** a notebook exclusion, **When** extraction runs, **Then** a
   declarative rule exists with notebook/cell provenance.
1. **Given** an applied classification run, **When** the exclusion
   report is inspected, **Then** each rule lists the count of files it
   affected and a sample, so individual rules can be retired.

### Edge Cases

- What happens when metadata stripping encounters an unsupported or
  damaged container? The file is reported as `hash-error` and falls into
  bucket 7 (unknown) rather than being silently skipped. This applies
  only to in-scope image formats (JPEG, TIFF, PNG, DNG, CR2, ARW and
  other in-scope images); movies are not content-hashed (see
  Assumptions), and non-image files/XMP sidecars are never hashed or
  bucketed — they are excluded from the universe entirely.
- What happens when a RAW and its export exist but the RAW's metadata
  was updated by Lightroom? Both remain distinct files (not duplicates
  under the identity rule); the RAW is still coverage-eligible.
- What happens when the same bytes exist in three formats? They are
  three files of one photo; format-level identity is not claimed, but
  bucket 6 deduplication of exact image-data matches still holds.
- What happens when a bucket-4 candidate on a remote is unreadable? The
  candidate is reported with an `unreadable-source` flag and is not
  staged; it remains visible in the minimum viable set until a readable
  copy is found, the owner marks it discarded, or no readable copy exists
  anywhere — in which case it is recorded as bucket 8 (known missing
  everywhere) and leaves the minimum viable set.
- What happens when the owner approves a bucket 2/3 rule change? The
  affected files are reclassified deterministically; previous rule
  versions remain in config history.
- What happens when a file matches no rule and no candidate exists
  anywhere (photos-new, nas, donnager)? It is bucket 8 (known missing
  everywhere) once recorded — reported as its own bucket, never staged.
  Bucket 7 is reserved for files whose disposition is genuinely unknown
  and still requires owner review; bucket 7 membership blocks the
  "unknown zero" completion signal, bucket 8 does not.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST compute a metadata-stripped content hash
  for JPEG, TIFF, PNG, DNG, CR2, and ARW files by stripping metadata
  segments/chunks and hashing the remaining image-data bytes.
- **FR-002**: The system MUST reuse existing SHA-256 matches and compute
  content hashes only for files not already matched by SHA-256.
- **FR-003**: The system MUST preserve the identity distinction that
  RAW files and their exports are distinct files (never merged as one
  photo), while metadata-only rewrites of the same image data are
  identical for bucket 6.
- **FR-004**: The system MUST derive a proposed bucket-2/3 classification
  rule from the actual directory trees and present it for owner approval;
  no file may be assigned to bucket 2 or 3 under an unapproved rule.
- **FR-005**: The system MUST classify every known file into exactly one
  bucket (1–8) defined by the approved rules, and MUST report bucket 7
  membership; bucket 7 completion requires zero unclassified files.
  Bucket 8 (known missing everywhere) is a valid terminal assignment for
  files absent from photos-new with no copy on any remote; it counts as
  classified and does NOT block the unknown-zero goal.
  "Known file" means the union of consolidated.lrcat references ∪ the
  local disk index ∪ the nas index ∪ the donnager index, deduplicated by
  content identity — restricted to IMAGES AND MOVIES (content Lightroom
  can manage). Non-image, non-movie files (e.g., zip archives, documents,
  `ai`, `pano`) and XMP sidecars are excluded from the universe before
  bucketing and receive NO bucket assignment; `psd` is treated as an
  in-scope image; `mov`, `m4v`, `avi` are in scope as movies. Every
  member of the in-scope subset receives exactly one bucket assignment.
- **FR-006**: The system MUST compute the minimum viable set (bucket 4)
  as: no content copy on photos-new AND not re-derivable from a local
  original; re-derivable exports of safe originals are excluded and
  reported separately. Bucket 4 is report-only: the feature MUST NOT
  copy bucket-4 files to photos-new; it reports the minimum viable set
  with candidate source paths for the owner to act on. Bucket 8 members
  are excluded from bucket 4 by definition — they have no candidate
  source path on any remote.
- **FR-007**: The system MUST extract notebook exclusions into
  declarative YAML files under `config/` with provenance (notebook,
  cell, rationale), applied as hard first-pass rules.
- **FR-008**: The system MUST emit an exclusion audit report showing,
  per rule, affected file counts and samples, so rules can be retired.
- **FR-009**: The system MUST generate candidate matches for
  catalog-missing primaries using filename, directory, and EXIF capture
  date, and MUST stage copies only after group-level visual
  confirmation.
- **FR-010**: Accepted candidates MUST be copied (never moved) to the
  exact catalog path; unconfirmed candidates MUST NOT be copied.
- **FR-011**: The system MUST run all remote hashing on the source node
  (donnager/nas) per constitution Principle V, shipping the self-contained
  indexer and repatriating results; no per-file network reads.
- **FR-012**: The system MUST NOT delete, move, or modify any source
  file; outputs are confined to the XDG data dir and the repository's
  `reports/` directory.
- **FR-013**: The system MUST produce markdown reports (bucket matrix,
  per-directory breakdown, exclusion audit, missing-primaries
  resolution) and MAY produce notebook reports for interactive visual
  comparison.
- **FR-014**: Reports and classification runs MUST be reproducible: the
  same inputs and rule version produce equivalent outputs.
- **FR-015**: XMP sidecar management is out of scope; the feature MUST
  NOT alter or depend on XMP sidecars beyond noting their presence.
  Furthermore, XMP sidecars are excluded from the known-file universe
  entirely — they receive no bucket assignment and no
  duplicate/companion analysis; the earlier feature-001 companion
  analysis is NOT inherited by this feature.
- **FR-016**: Removing duplicates from the Lightroom catalog is out of
  scope and MUST NOT be performed.

### Key Entities *(include if feature involves data)*

- **ContentHash**: metadata-stripped hash of image-data bytes, per
  supported format; the identity key for bucket 6 and for the
  minimum viable set.
- **FileRecord**: one row per indexed file (local, nas, donnager) that
  is an in-scope image or movie — path,
  name, directory, extension, extension class, sha256, content hash,
  source flags, unreachable/unhashable flags. Non-image files and XMP
  sidecars are not indexed as known files for bucketing.
- **BucketAssignment**: one row per known file — bucket (1–8, where 8 is
  known missing everywhere), rule id
  authorizing the assignment, evidence (catalog reference, content
  hash, candidate path, EXIF capture date). For bucket 8 the evidence
  field records the absence check across photos-new, nas, and donnager.
- **ExclusionRule**: declarative YAML rule with provenance (notebook,
  cell), matcher (path prefix, extension, etc.), and enabled flag.
- **Bucket23Rule**: the owner-approved mapping used to split on-disk
  non-catalog files into "correctly exported" vs "needs import".
- **CandidateGroup**: a set of remote candidate files for one
  catalog-missing entry, with heuristic evidence, a representative
  visual comparison, and a review state.
- **QualificationReport**: markdown artifact (bucket matrix, directory
  breakdown, exclusion audit, missing-primaries resolution) with run
  provenance.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of known files — the IMAGE/MOVIE SUBSET of the union
  of consolidated.lrcat references ∪ the local disk index ∪ the nas
  index ∪ the donnager index, deduplicated by content identity —
  receive exactly one bucket assignment; bucket 7 reaches zero before
  the feature is considered complete. The denominator excludes
  non-image, non-movie files and XMP sidecars (scope exclusion, not
  bucket 5). Bucket 8 (known missing everywhere) assignments count
  toward the 100% bar and are reported as their own bucket.
- **SC-002**: The minimum viable set (bucket 4) contains only files with
  no copy on photos-new that are not re-derivable from a local
  original; every member has a candidate source path on a remote.
  Bucket 8 (recorded no-source-anywhere files) is explicitly excluded
  from the minimum viable set and never has a candidate path.
- **SC-003**: The metadata-stripped hash matches files whose only
  difference is metadata (verified by the wedding-cataloged spot-check
  fixture: 3 same-named JPG pairs, differing only in embedded XMP, all
  content-hash equal).
- **SC-004**: Files that differ in image-data bytes (re-encoded or
  differently cropped exports) are never reported as duplicates
  (zero false positives on the fixture suite).
- **SC-005**: Every bucket-5 assignment cites an enabled declarative
  rule id; the exclusion audit reports per-rule counts.
- **SC-006**: Every catalog-missing primary group resolves to either a
  staged confirmed copy at the exact catalog path or an owner-recorded
  decision (unresolvable/discard), which assigns bucket 8 (known
  missing everywhere).
- **SC-007**: No source file is modified, moved, or deleted during any
  run (catalog and source files byte-identical before/after).
- **SC-008**: Re-running the full classification on unchanged inputs
  and rules produces equivalent bucket assignments and reports.
- **SC-009**: Every bucket assignment is independently explainable
  from recorded evidence (catalog reference, rule id, or candidate
  path) — zero "because the tool said so" rows.
- **SC-010**: The 40-entry missing-primaries baseline is fully
  adjudicated before feature completion: each entry is either resolved
  (staged confirmed copy at the exact catalog path) or assigned bucket 8
  via an explicit owner-recorded decision (unresolvable/discard).

## Assumptions

- The consolidated catalog
  (`/Volumes/photos-new/2026_setup/consolidated/consolidated.lrcat`) is
  the sole Lightroom authority (constitution Principle I); old catalogs
  in `Old Lightroom Catalogs/` stay out of scope.
- XMP sidecars and Lightroom-catalog duplicate removal are out of scope
  (explicit owner exclusions). XMP sidecars are moreover excluded from
  the known-file universe entirely — ignored, never bucketed, never
  hashed, never analyzed as duplicates/companions in this feature.
- The known-file universe is IMAGES AND MOVIES ONLY — content
  Lightroom can manage. In scope: images (jpg, tif, tiff, png, heic,
  bmp, gif, jpeg, hdr), raw (cr2, arw, dng), `psd` (Lightroom-manageable
  image), and movies (mov, m4v, avi). Out of scope and excluded from the
  universe before bucketing: `ai` and `pano` (the notebook's "metadata
  companions"), `zip` archives, documents, and all other non-image
  files. "Non-image files are immediately discarded" means excluded from
  consideration — nothing is deleted from disk (Constitution IV), and
  this scope exclusion is NOT bucket 5. This taxonomy default is
  documented for the owner to override (one-line config/rule change).
- Movie identity for bucket 4/6/8 uses the existing SHA-256 byte hash;
  the metadata-stripped content hash (FR-001) applies to image formats
  only. Metadata-tolerant video identity, if ever wanted, is a rule
  change, not silent scope growth.
- The notebook directory is
  `lightroom-darktable-donnager-development/` (the earlier
  `../arktable-donnager-development` reference resolved to this in-repo
  copy).
- Existing indexes (`relevant_files.csv`, fresh nas/donnager indexes, and
  the local SHA-256 index) are reused; re-hashing covers only the
  SHA-unmatched remainder.
- The bucket 2/3 rule will be proposed from the on-disk trees (export
  directories, post-processing, year folders, etc.) and is not active
  until owner-approved.
- Re-derivable exports of a local original are reported but excluded
  from the minimum viable set; if the owner later wants all exports
  preserved as distinct files, that is a rule change, not a code change.
- Remote hashing runs node-local on donnager (when available) and the
  nas; the NAS is not retired or mutated by this feature.
- Reports are committed to the repository under `reports/`; large
  parquet intermediates remain in the XDG data dir.
- Execution is delegated to the fullsend harness via GitHub issues with
  Inkling-2-Small review (already wired in `.fullsend/config.yaml`);
  interactive visual-confirmation steps remain with the owner.
- No file is ever deleted, moved, or modified as part of this feature.
