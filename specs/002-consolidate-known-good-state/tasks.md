# Tasks: Consolidate a Known-Good Photo State on /Volumes/photos-new

**Input**: Design documents from `/specs/002-consolidate-known-good-state/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/cli.md, quickstart.md

**Tests**: Included — the project constitution (Principle III) mandates test-first and SC-003/SC-004 require identity regression fixtures. Tests MUST be written first and FAIL before implementation.

**Execution classes** (owner directive, 2027-01-02): Every task is marked `execution: code` or `execution: local`.

- **code** — pure code/tests with no dependency on real volumes, remote nodes, or owner interaction. These are the fullsend-dispatchable tasks: each can be filed as a GitHub issue and completed by the harness in CI.
- **local** — must run in the owner's session context: real volume/index data, SSH to nas/donnager, owner approvals (bucket-2/3 rule, missing-primary visual confirmations), or writes into the real XDG data dir / catalog paths.

**Format**: `- [ ] [ID] [P?] [Story?] Description (execution: code|local)`

## Path Conventions

- **Single project**: `src/`, `tests/`, `config/`, `reports/` at repository root.
- Plan and data-model paths are project-relative; task references to `data-model.md` are to `specs/002-consolidate-known-good-state/data-model.md`.

______________________________________________________________________

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Test fixtures and directory scaffolding. No production behavior.

- [x] T001 (execution: local) Generate and commit synthetic image fixtures under `tests/lightroom_2_darktable/fixtures/content/` using the dev-environment Pillow (never used at runtime): a 64x48 gradient `base.jpg` (quality 85), a quality-40 re-encode of the same pixels (`reencoded.jpg`), and a `README.md` documenting provenance. These are the JPEG pixel-identity fixtures; subsequent tasks add metadata mutations to them in-memory with stdlib. Commit the files so CI/fullsend needs no image library.
- [x] T002 [P] (execution: code) Extend the extension taxonomy in `src/lightroom_2_darktable/constants.py` per the owner scope directive (spec Clarifications, session 2027-01-02): add `mp4` to `MOVIE_EXTENSIONS` (63 cataloged MP4s), move `psd` into image scope, keep `ai`, `pano`, `zip` out of scope, and keep `xmp` ignored (data-model.md `FileRecord.extension_class`); update `tests/lightroom_2_darktable/constants_test.py`.
- [x] T003 [P] (execution: code) Create fixture builder helpers for TIFF-family containers in `tests/lightroom_2_darktable/fixtures/tiff_builder.py`: build minimal valid TIFF, DNG (with SubIFDs and opcode-list tags), CR2 (header + raw IFD3 strip), and ARW (raw SubIFD with tile tags) byte streams so raw-format tests need no real camera files.

**Checkpoint**: Fixtures + taxonomy in place; fullsend code tasks can proceed in CI.

______________________________________________________________________

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Metadata-tolerant identity (the blocking prerequisite for all bucket logic) and the declarative-rule loader.

### Tests (write first, verify they fail)

- [x] T004 [P] (execution: code) Write JPEG tests in `tests/lightroom_2_darktable/content_hash_test.py`: metadata-only mutations (injected EXIF APP1, XMP APP1, IPTC APP13, COM, orientation-only) keep the hash; ICC profile changes change it; quality re-encode and pixel changes change it; progressive/multi-scan and fill-byte handling is stable; truncated/bad-length inputs return hash-error (research R1–R2; data-model.md `FileRecord.content_hash`).
- [x] T005 [P] (execution: code) Write PNG/TIFF-family tests in `tests/lightroom_2_darktable/content_hash_test.py` using the T003 builders: PNG text/EXIF metadata chunks dropped, IDAT split invariance, CRC/truncation errors; TIFF metadata relocation invariance with strip/tile layout changes, reduced-IFD skipping, raw SubIFD selection for DNG/ARW, CR2 raw IFD3 strip selection, DNG opcode-list sensitivity, and raw strip/tile mutation detection (research R3–R4).
- [x] T006 [P] (execution: code) Write `tests/lightroom_2_darktable/exclusions_test.py`: load YAML rules from a fixture directory, assert `ExclusionRule.id`, `ExclusionRule.source`, `ExclusionRule.matcher`, `ExclusionRule.enabled` are honored, disabled rules are reported but not applied, and malformed config raises a clear error (data-model.md ExclusionRule).
- [x] T007 [P] (execution: code) Write the identity-index tests in `tests/lightroom_2_darktable/content_index_test.py`: rows already matched by SHA-256 are reused (`content_hash_status=reused`), unmatched rows get `computed` or `error` (data-model.md FileRecord.content_hash_status), error rows are flagged for bucket 7.

### Implementation

- [x] T008 (execution: code) Implement `src/lightroom_2_darktable/content_hash.py` per research R1–R5: stdlib-only, versioned length-framed canonical hash (`l2d-content-hash\0` + version + format + fields); JPEG marker-walk (keep DQT/DHT/DAC/DRI/DNL/SOF/SOS/EOI/scan bytes, JFIF APP0, ICC APP2, Adobe APP14; drop other APPn + COM), TIFF-family IFD extraction with raw SubIFD/strip/tile handling and opcode lists, PNG chunk canonicalization (IDAT concatenation), and `hash-error` on unsupported/damaged input; streaming for large ranges.
- [x] T009 (execution: code) Implement `src/lightroom_2_darktable/exclusions.py`: YAML loader/validator for `config/*.yaml` producing ExclusionRule records with `id`, `source`, `matcher`, `enabled`; disabled rules are reported but not applied.
- [x] T010 (execution: code) Implement `src/lightroom_2_darktable/content_index.py`: read a FileRecord parquet, reuse existing SHA-256 matches, hash the unmatched remainder with content_hash, write `content_hash.parquet` with `content_hash` + `content_hash_status` (data-model.md FileRecord.content_hash, FileRecord.content_hash_status).
- [ ] T011 (execution: code) Wire the new commands into `src/lightroom_2_darktable/cli/__init__.py` (`content-hash`, `classify`, `bucket23`, `primaries`, `exclusions audit` per contracts/cli.md) with stubs raising typer.Exit(2) for unimplemented paths, and cover the help/registration in `tests/lightroom_2_darktable/cli_test.py`.

**Checkpoint**: Identity and rule infrastructure green in CI; real-data runs can begin.

______________________________________________________________________

## Phase 3: User Story 1 — Metadata-tolerant content identity (Priority: P1) 🎯 MVP

**Goal**: The unmatched remainder gets a metadata-tolerant identity (spec US1, FR-001, FR-002, FR-003).

**Independent Test**: On the fixture set, a metadata-only rewrite hashes equal, a re-encode hashes differently, cross-format pairs do NOT match, and damaged input yields `hash-error` — all without real photos.

### Implementation for User Story 1

- [ ] T012 [P] [US1] (execution: code) Add `l2d content-hash` command tests to `tests/lightroom_2_darktable/cli_test.py`: reads a FileRecord parquet, writes `content_hash.parquet` + manifest into a run dir, exit 2 on missing/corrupt/wrong-shape index, exit 0 with hash-error rows present (hash errors are recorded, not fatal).
- [ ] T013 [US1] (execution: code) Implement `l2d content-hash` in `src/lightroom_2_darktable/cli/__init__.py` delegating to `content_index.build_content_hash_index` (depends on T010, T011).
- [ ] T014 [US1] (execution: local) Run content-hash indexing on the REAL local index and on both remote indexes node-local (ship the stdlib parser via `l2d fetch-remote-index` machinery, per constitution Principle V and FR-011); repatriate results into the XDG data dir and record where each node's unmatched population was hashed.

**Checkpoint**: Both sides have content hashes for the unmatched remainder; identity can now drive classification.

______________________________________________________________________

## Phase 4: User Story 2 — Eight-bucket classification (Priority: P1)

**Goal**: Every known file gets exactly one bucket; bucket 4 is the minimum viable set; bucket 7 is driven to zero (spec US2).

**Independent Test**: On a fixture catalog + local/remote indexes + approved rule file, all eight buckets are assigned correctly, bucket 8 is terminal, bucket 7 is surfaced for review, and classification refuses to assign buckets 2/3 before approval.

### Tests for User Story 2 (write first, verify they fail)

- [ ] T015 [P] [US2] (execution: code) Tests for bucket assignment in `tests/lightroom_2_darktable/classify_test.py`: one fixture case per bucket 1–8 (data-model.md `BucketAssignment.bucket`), bucket-4 exclusion of re-derivable exports of local originals, bucket-4 requires a candidate source path (SC-002), bucket 8 terminal for no-source-anywhere files, `BucketAssignment.rule_id`/`evidence` recorded (data-model.md BucketAssignment).
- [x] T016 [P] [US2] (execution: code) Tests for the bucket-2/3 rule in `tests/lightroom_2_darktable/bucket23_test.py`: draft rule (`approved_by: null`) assigns nothing and fails closed (FR-004), approved rule applies `export_rules` then `import_rules` then `default` (data-model.md Bucket23Rule.approved_by, Bucket23Rule.version, Bucket23Rule.default), and rule changes reclassify deterministically (SC-008).

### Implementation for User Story 2

- [ ] T017 [P] [US2] (execution: code) Implement `src/lightroom_2_darktable/classify.py`: known-file union (catalog refs ∪ local ∪ nas ∪ donnager, image/movie scope only), bucket assignment with the eight-bucket model, bucket 4 minimum-viable computation, bucket 5 rule citation, bucket 6 content-identity dedup, bucket 7/8 separation (spec FR-005/FR-006, SC-001/SC-002).
- [x] T018 [P] [US2] (execution: code) Implement `src/lightroom_2_darktable/bucket23.py`: load declarative rule files, approval gate, and deterministic application; a rule with `approved_by: null` blocks all bucket 2/3 assignment (FR-004).
- [ ] T019 [US2] (execution: code) Implement `l2d classify` and `l2d bucket23 propose|approve` in `src/lightroom_2_darktable/cli/__init__.py` per contracts/cli.md, with CliRunner tests in `tests/lightroom_2_darktable/cli_test.py` (exit 2 on unapproved rule, bucket matrix written, draft file has `approved_by: null`).
- [x] T020 [US2] (execution: code) Create the production rule files `config/taxonomy.yaml`, `config/path-mappings.yaml`, and `config/exclusions.yaml` from research R9 and the notebook values (extension classes incl. mp4 + psd, in/out scope, excluded directories, display-hint mappings, LRDATA_SUFFIXES) with provenance fields; extend `tests/lightroom_2_darktable/exclusions_test.py` to load the real `config/` files and assert their schema and provenance.
- [ ] T021 [US2] (execution: local) Derive the bucket-2/3 proposal from the live tree (`l2d bucket23 propose`), including the research R8 adjudication list (Luminar_library 57 CR2s, CHRIS BUTLER film scans, Dec-scans/zips-sept/sept-upload, byte-identical copies, mohonk HEIC/storm-king DNG, scans-downloads ZIPs, mp4 taxonomy), iterate with the owner, and commit the approved `config/bucket23.yaml` with `approved_by` and `version` set.
- [ ] T022 [US2] (execution: local) Run `l2d classify` on the real data (local + nas + donnager indexes, approved rules) and write the bucket matrix + directory reports under `reports/`; triage bucket 7 residuals with the owner until zero or explicitly deferred (SC-001, SC-002).

**Checkpoint**: The known-good state is classified; bucket 4 is the minimum viable set with candidate sources.

______________________________________________________________________

## Phase 5: User Story 3 — Recover the catalog-missing primaries (Priority: P2)

**Goal**: The ~40 missing catalog entries are adjudicated: confirmed candidates staged/copied to exact paths, unresolved ones recorded in bucket 8 (spec US3, SC-006, SC-010).

**Independent Test**: On a fixture catalog with a missing raw and a same-named remote candidate, the tool groups the candidate, presents a representative visual comparison, and only copies after confirmation (bucket 8 for unresolvable groups).

### Tests for User Story 3 (write first, verify they fail)

- [x] T023 [P] [US3] (execution: code) Tests for candidate grouping in `tests/lightroom_2_darktable/primaries_test.py`: same-name/directory/EXIF-date candidates, representative selection, `CandidateGroup.state` transitions `proposed → confirmed | rejected | unresolved`, and `staged_path` set only after confirmation (data-model.md CandidateGroup.state, CandidateGroup.staged_path).

### Implementation for User Story 3

- [ ] T024 [US3] (execution: code) Implement `src/lightroom_2_darktable/primaries.py` (group candidates from remote indexes + catalog missing entries; state machine; copy accepted candidate to the exact catalog path, never move) and the `l2d primaries --confirm/--reject/--unresolved` command in `src/lightroom_2_darktable/cli/__init__.py`, with CliRunner tests in `tests/lightroom_2_darktable/cli_test.py` (no copy before confirmation, bucket 8 on unresolved).
- [ ] T025 [US3] (execution: local) Run `l2d primaries` on the real 40-entry missing set (36 CR2 + 3 TIF + 1 JPG), perform the owner's group-by-group visual confirmation against remote candidates, stage accepted copies to the exact catalog path, record unresolved groups as bucket 8, and write `reports/missing-primaries.md` (SC-010).

**Checkpoint**: Every catalog-missing primary is resolved (copied) or explicitly adjudicated to bucket 8.

______________________________________________________________________

## Phase 6: User Story 4 — Declarative exclusions and audit reporting (Priority: P2)

**Goal**: Every exclusion applied to the library is declarative, provenance-carrying, and auditable (spec US4).

**Independent Test**: Change a rule file → the exclusion audit changes deterministically; disabled rules are reported but not applied.

### Tests for User Story 4 (write first, verify they fail)

- [x] T026 [P] [US4] (execution: code) Tests for the audit report in `tests/lightroom_2_darktable/reporting_test.py`: per-rule counts and samples, disabled-rule listing, provenance (data-model.md ExclusionRule.id/source/enabled), and output under `reports/`.

### Implementation for User Story 4

- [x] T027a [US4] (execution: code) Exclusion audit in `src/lightroom_2_darktable/reporting.py` + tests in `tests/lightroom_2_darktable/reporting_test.py` (PR #81): per-rule counts, samples, disabled-rule listing, and provenance; output `reports/exclusions-audit.md`.
- [ ] T027b [US4] (execution: code) `l2d exclusions audit` command in `src/lightroom_2_darktable/cli/__init__.py` — deferred to #82 (CLI wiring); surfaces the T027a audit as a command per contracts/cli.md.
- [ ] T028 [US4] (execution: local) Run the exclusion audit on the real local index, review each rule's effect with the owner (keep/retire), update `config/*.yaml` accordingly, and commit the resulting `reports/exclusions-audit.md` + config changes (FR-008, SC-005).

**Checkpoint**: Every bucket-5 assignment cites an enabled rule id; the audit is committed.

______________________________________________________________________

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: Compose the full report pack and validate end-to-end.

- [x] T029 [P] (execution: code) Extend `src/lightroom_2_darktable/reporting.py` with the combined bucket-matrix + per-directory report and the missing-primaries status page, writing `reports/bucket-matrix.md` and `reports/missing-primaries.md`; cover in `tests/lightroom_2_darktable/reporting_test.py`.
- [ ] T030 [P] (execution: code) Update `README.md` with the new commands (`content-hash`, `classify`, `bucket23`, `primaries`, `exclusions`) and the bucket model; verify `contracts/cli.md` matches the implemented flags. Blocked by #82: `l2d exclusions audit` (T027b) has not shipped — document only commands that are actually registered in the CLI.
- [ ] T031 (execution: local) Run the full `specs/002-consolidate-known-good-state/quickstart.md` validation on real data
- [ ] T032 (execution: local) Produce the system-setup analysis requested as part of the final outcome: inventory the actual environment (volumes, catalogs, mount roots, index locations, node Python versions, network reachability) into `reports/system-setup.md`, and reference it from `reports/index.md` so the bucket reports are readable in the context of the machines that produced them: tests, approval gate, classification, missing-primaries loop, and final report pack; verify SC-001..SC-010 and that no source file changed (SC-007), then commit the final `reports/` output.

______________________________________________________________________

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: T001 (local fixtures) first; T002/T003 parallel code.
- **Foundational (Phase 2)**: Depends on Phase 1 (fixtures + builders). BLOCKS all user stories.
- **User Stories (Phases 3–6)**: All depend on Phase 2. US1 (identity) should precede US2 (classification) because content hashes feed bucket 6; US3 and US4 are independent of US2's bucket-2/3 approval.
- **Polish (Phase 7)**: Depends on all desired user stories; T031 is the final real-data gate.

### Code vs local dependencies

- Code tasks are CI-verifiable and dispatchable to fullsend after Phase 1.
- Local tasks consume code outputs: T012/T014 need the indexer and CLI; T021/T022 need code + fixtures + the owner; T025 needs T024; T028 needs T023 + T020; T031 needs all prior local tasks.
- If a fullsend code PR changes a CLI flag or config schema, the dependent local task must use the merged version.

### Parallel Opportunities

- T002, T003 in parallel.
- T004–T007 (foundational tests) in parallel.
- T012 ∥ T015 ∥ T016 ∥ T019 ∥ T023 ∥ T026 (different test files).
- T017, T018, T020 in parallel (different source files).
- Local tasks run in the owner's session sequentially when they touch the same real run dirs.

______________________________________________________________________

## Implementation Strategy

### MVP First (User Story 1)

1. Phase 1: Setup (fixtures)
1. Phase 2: Foundational (content hash + rule loader + CLI skeleton)
1. Phase 3: US1 (content identity)
1. **STOP and VALIDATE**: identity fixtures pass; the wedding pairs (metadata-only rewrite) hash equal; re-encoded/different-pixel pairs differ; cross-format pairs do not match; then run the real local content-hash index.
1. This alone resolves the "metadata changed = false missing" problem.

### Incremental Delivery

1. Setup + Foundational → identity and rule infrastructure
1. US1 → metadata-tolerant identity index (MVP)
1. US2 → bucket classification + approved bucket-2/3 rule (the deliverable)
1. US3 → missing-primaries resolution (interactive visual confirmations)
1. US4 → exclusion audit (governance/transparency)
1. Polish → report pack + quickstart validation

### Fullsend Dispatch Notes

- File one GitHub issue per code task (or a small group per story phase), referencing the task id, exact file paths, and the gate commands (`hatch test --python 3.12`, `hatch check code`, `hatch run types:check`, `uvx pre-commit run mdformat --all-files`).
- Code tasks MUST remain independent of `/Volumes/photos-new`, real indexes, and remote SSH; all inputs come from `tests/.../fixtures/`.
- Local tasks run in the owner's session and are never delegated to CI.

______________________________________________________________________

## Notes

- [P] tasks = different files, no dependencies.
- [US#] maps a task to its user story for traceability.
- Every task names its execution class so fullsend dispatch and local runs stay separated.
- Verify tests fail before implementing; commit after each task or logical group (PR flow).
- Never cut: read-only source access, hash-error handling, test-first ordering, the human-only deletion guarantee, or the bucket-approval gates.
