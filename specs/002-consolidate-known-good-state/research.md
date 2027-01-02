# Research: Consolidate a Known-Good Photo State

Phase 0 output. No NEEDS CLARIFICATION remained after the owner grilling
(session 2027-01-02); research resolved the technical decisions the spec
deferred. The second research track (bucket 2/3 rule evidence) is appended
when it completes.

## R1. Metadata-stripped content hash — approach (owner decision)

- **Decision**: Implement a stdlib-only, versioned canonical hash in
  `content_hash.py`. Hash a length-framed canonical representation, not a
  reconstructed file:
  `SHA256("l2d-content-hash\0" || version || format || canonical image fields)`.
  No new runtime dependency; the same parser must be shippable in the
  remote stdlib-only indexer (R12 of feature 001).
- **Rationale**: Metadata writes must not change identity, while any
  change to compressed image data must. Length-framing removes
  concatenation ambiguity. Unsupported/damaged containers return
  `hash-error` (no silent whole-file SHA fallback — that would let
  metadata differences through or mask corruption).
- **Alternatives**: Pillow/tifffile/rawpy (all absent from project deps;
  scratch-install pulls numpy; decode-based hashing also breaks the
  "same pixels but different format is NOT a match" decision); ExifTool
  `-ImageDataHash` (MD5, external binary, not shippable to the NAS);
  jpegtran `-copy none` (rewrites entropy-coded data and drops ICC —
  not byte-preserving); zeroing metadata tags and hashing the file
  (rejected for TIFF: metadata size changes relocate strips and IFD
  offsets).

## R2. JPEG canonicalization

- **Decision**: Parse markers with bounds checks. Keep SOI, DQT, DHT,
  DAC, DRI, DNL, all SOFn, SOS headers, EOI, and every entropy-coded
  scan byte. Keep rendering-relevant APP segments: `APP0 JFIF`,
  `APP2 ICC_PROFILE`, `APP14 Adobe` (color transform). Drop COM and all
  other APPn — this covers EXIF (APP1 `Exif`), XMP/extended XMP (APP1),
  IPTC (APP13), and vendor blobs, including EXIF's embedded thumbnail.
  Preserve `FF00` stuffing and restart/TEM; canonicalize `FF+` fill
  before markers. This handles progressive/multi-scan JPEGs and
  metadata inserted between scans.
- **Rationale**: ICC/APP14 affect rendering and must remain content;
  all other APPn are metadata in practice. Missing EOI, bad lengths, or
  unterminated scans are hash errors.
- **Alternatives**: regex-searching for metadata signatures (rejected —
  marker-aware parsing is required for progressive/multi-scan and
  length integrity); hashing raw marker prefixes (rejected — fill-byte
  count would change hashes).

## R3. TIFF family (TIFF, DNG, CR2, ARW) canonicalization

- **Decision**: Parse the IFD graph (64-bit offsets, bounds checked,
  follow `SubIFDs`, never hash pointer values). Select image-data IFDs:
  ordinary TIFF full-resolution rasters (skip reduced/thumbnail IFDs);
  DNG raw/enhanced full-resolution SubIFDs; ARW raw SubIFD (tiles when
  complete, never both strip and tile); CR2 raw IFD3 strip via the
  header at offset 8/12, not the preview IFDs. Build a canonical
  technical/raster tag profile (geometry, compression, colorimetry,
  raw-layout tags; DNG opcode lists 51008/51009/51022 included because
  they affect raw processing; skip descriptive/EXIF/GPS/XMP/IPTC/
  orientation/resolution tags; skip `StripOffsets`/`TileOffsets` and
  SubIFD pointers). Hash strips/tiles in logical order with length
  prefixes; stream large ranges in MiB chunks.
- **Rationale**: Zeroing metadata tags and hashing the file is unsafe
  because metadata length changes relocate data and offsets. Extracting
  logical image data makes metadata relocation irrelevant.
- **Alternatives**: hashing previews (rejected — a metadata-only preview
  rewrite would change the hash); BigTIFF (out of scope, hash error
  until implemented and tested).

## R4. PNG canonicalization

- **Decision**: Validate signature, lengths, and CRCs. Keep
  `IHDR`, `PLTE`, `IDAT`, `IEND` plus rendering chunks (`tRNS`, `iCCP`,
  `sRGB`, `gAMA`, `cHRM`, `sBIT`, `bKGD`, `hIST`, `sPLT`). Hash the
  concatenated IDAT zlib stream. Drop `tEXt`/`zTXt`/`iTXt`/`eXIf`/
  `tIME`/`pHYs` and unknown ancillary chunks; error on unknown critical
  chunks. APNG is out of scope unless `acTL`/`fcTL`/`fdAT` are added.
- **Rationale**: IDAT concatenation ignores chunk-split changes while
  keeping compressed-pixel identity; metadata chunks are non-rendering.
- **Alternatives**: decoding to pixels (rejected — cross-format equality
  is explicitly out of scope per the owner's identity decision;
  recompression would change pixels' encoding but not the photo).

## R5. Unsupported/damaged containers

- **Decision**: Return a `hash-error` status; never fall back to
  whole-file SHA-256. `hash-error` rows flow to bucket 7 (unknown) per
  the spec edge case.
- **Rationale**: A silent fallback would silently assert identity on
  corrupt or unsupported data.
- **Alternatives**: skip-and-log (rejected — breaks the zero-unknown
  goal).

## R6. Identity semantics (owner decision)

- **Decision**: Duplicates are files whose image data bytes match after
  metadata stripping, regardless of container metadata. Cross-FORMAT
  equality (JPEG vs TIFF vs PNG of the same pixels) is NOT claimed.
  Re-encoded/differently-cropped exports are different content. RAW and
  its exports are distinct files.
- **Rationale**: The owner chose a metadata-stripped byte hash over a
  decode/pixel hash, accepting the cross-format/re-render non-identity
  as correct for consolidation.
- **Alternatives**: decode-based raster hash (rejected for this feature;
  can be added later for cross-format dedup if desired).

## R7. Reindexing scope (owner decision)

- **Decision**: Keep all existing SHA-256 matches as-is. Compute the
  content hash only for the currently unmatched remainder, on both the
  local and remote sides. Remote hashing runs node-local with the same
  stdlib parser (Principle V); the NAS's limited CPU is acceptable
  because metadata stripping is a byte-parsing operation, not a decode.
- **Rationale**: Full re-hash of ~270k already-matched files adds cost
  without changing any bucket. The unmatched set is where identity
  ambiguity lives.
- **Alternatives**: full re-hash (rejected for this phase; documented as
  a later completeness pass).

## R8. Bucket 2/3 rule — evidence from the real trees

- **Decision**: Propose a declarative rule with precedence:
  **catalog reference → content identity → bucket-2 export rules →
  owner review → bucket-3 default**, and keep it `approved_by: null`
  until the owner signs off (FR-004). A background inventory found the
  non-catalog in-scope population is only **2,323 files** (53,851 of
  56,174 in-scope on-disk files are catalog-referenced), so the rule's
  ambiguity is bounded and reviewable.
- **Evidence**: `/Volumes/photos-new/2026_setup/photos/` is a staging
  tree; most of it is nas copies (`nas/chris-old` 15,367 in scope,
  `nas/new-collections` 8,025, `nas/bron-old` 10,171) plus genuine
  per-year imports (2024: 3,846; 2026: 5,016; 2025: 2,858; 2020: 1,266)
  and legacy trees (`chris-workcomputer-pictures-archive` 2,027). Only
  ~82 in-scope files are clear bucket-3 candidates today (2026-10-23
  imports minus byte-identical `-2` copies, `sync/`, `scans/`); ~398 are
  clear bucket-2 exports/companions; ~897 require owner review;
  ~946 are non-photo work assets excluded by the notebook's rules.
- **Rule shape**: path-prefix and glob matchers plus extension filters,
  with exclusions for the catalog, `.lrdata`, `.lrcat-data`, app-support
  trees, firmware, and the notebook-excluded IBM tree. Full proposed
  YAML and per-directory evidence are in the research log (Appendix:
  feature 002 bucket-rule inventory).
- **Owner adjudication list** (recorded, not guessed):
  1. `Luminar_library`: 297 CR2s are byte-identical catalog copies; 57
     CR2s are unresolved; 31 scan JPGs appear to be metadata-variant
     copies.
  1. `CHRIS BUTLER 2021-04-30`: 96 film scans with generic filenames
     (`000001.JPG` collides across rolls) — lean bucket 3 after
     content dedupe.
  1. `Dec-scans`, `zips-sept`, `sept-upload` (263 files): probable
     metadata-variant copies — verify content identity; if unmatched,
     decide exports vs imports by evidence, not filename.
  1. Byte-identical copies (`2026-10-23/*-2.arw`, brooklyn-pano,
     lightroom-local-2020, `test/*.CR2`): duplicate reporting label,
     no import.
  1. `mohonk` HEICs / `storm-king` DNG: decide whether the originals
     belong in Lightroom; their JPGs are exports.
  1. `scans-downloads`: 22 ZIPs are source archives — extract and
     classify images separately; the ZIPs themselves are out of scope.
- **Alternatives**: defaulting every non-catalog file to bucket 3
  (rejected — would import ~1,000 duplicate copies); treating
  `Cataloged` directory names as catalog evidence (rejected — verified
  false).

## R9. Taxonomy discrepancies (implementation implications)

- **Decision**: Add `mp4` to the movie taxonomy (63 MP4s are already
  catalog-referenced and Lightroom-manageable); keep `psd` in scope
  (owner directive: images Lightroom can manage), while `ai`, `pano`,
  `zip`, and documents stay out of scope and `xmp` is ignored. Update
  `constants.py` in the implementation phase.
- **Rationale**: The union of the owner's "images & movies" directive
  and the catalog's existing contents is authoritative; the notebook
  taxonomy predates MP4 and treated psd as a companion.
- **Alternatives**: Trust the notebook taxonomy (rejected — contradicts
  catalog evidence and the owner directive).

## R10. Execution model (owner directive, 2027-01-02)

- **Decision**: tasks.md splits work into two classes, explicitly
  marked: `execution: code` (pure code/tests, dispatchable to fullsend
  via GitHub issues) and `execution: local` (real volumes, remote
  nodes, owner approvals, visual comparisons, staging copies). The
  fullsend harness routes issues to code/fix agents (Ergo) and review
  agents (Inkling-2-Small subagents, already configured in
  `.fullsend/config.yaml`).
- **Rationale**: Pure code is CI-verifiable and parallelizable; local
  tasks need the owner's environment and interactive decisions.
- **Alternatives**: Running everything inline (rejected — owner wants
  fullsend delegation); running local tasks in CI (impossible — no
  access to the volumes or nodes).

## R11. Extension taxonomy single source of truth (issue #67, 2027-01-02)

- **Decision**: `config/taxonomy.yaml` is the single source of truth
  for the extension taxonomy (spec US4: no code-embedded rule tables).
  `ai`, `pano`, and `zip` are out of scope (no FileRecord rows) and
  `xmp` is the only `metadata`-class extension (ignored sidecars), per
  the owner scope directive (R9, issue #54). `constants.py` keeps its
  feature-001 reporting sets, but their membership now mirrors the
  YAML: `METADATA_EXTENSIONS == {xmp}` (was `{pano, xmp, ai}`),
  `OUT_OF_SCOPE_EXTENSIONS == {ai, pano, zip}`, and
  `ARCHIVE_EXTENSIONS == {zip}` stays as the reporting class for the
  out-of-scope zip.
  `RELEVANT_EXTENSIONS` (feature-001's hashing/reporting set) keeps its
  membership unchanged: content plus the report-only companions.
  `classify_extension` returns `"other"` for `ai`/`pano`; `zip` keeps
  `"archive"`. A parametrized agreement test in
  `tests/lightroom_2_darktable/exclusions_test.py` fails when either
  file is edited alone.
- **Rationale**: PR #61 merged the declarative YAML alongside the
  already-aligned `constants.py`; the two disagreed on `ai`/`pano`
  (metadata-class report-only companions vs out of scope) with no
  cross-file gate, so the divergence merged silently. The owner scope
  directive and US4 both make the declarative layer authoritative.
- **Alternatives**: Treat `constants.py` as the source of truth and
  move `ai`/`pano` into the YAML's `metadata` class (rejected —
  contradicts the owner scope directive and US4); auto-generating one
  file from the other (deferred — an agreement test plus this recorded
  decision is the smaller, reversible step).
