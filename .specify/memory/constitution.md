# lightroom-2-darktable Constitution

## Core Principles

### I. Lightroom Is the Source of Truth for Human Input

- Lightroom is the current editing environment; its catalog and XMP sidecars
  are the authoritative record of human curation (edits, ratings, keywords,
  collection membership).
- Where an asset is indexed in Lightroom, tooling MUST bias toward
  Lightroom's copy when reconciling against filesystem state or other
  catalogs.
- Tooling MUST treat Lightroom catalogs and their source files as read-only
  inputs; it MUST NOT write to or reorganize them in place during analysis.

Rationale: migration correctness depends on preserving the most recent human
decisions, and Lightroom is where those decisions live today.

### II. De-duplicate and Rationalize

- The collection is acknowledged to be messy: duplicate images, multiple
  catalogs, and orphaned files are expected, not exceptional.
- Tooling MUST detect duplicates by content (image hash), not by filename or
  path alone.
- Tooling MUST support rationalizing across multiple Lightroom catalogs,
  including cross-catalog duplicate detection and collection-name conflicts.
- Duplicate detection results MUST be reported before any consolidation is
  proposed; consolidation MUST never happen as a silent side effect.

Rationale: the migration is only worth doing once, into a single clean,
deduplicated darktable library.

### III. Test First; Document Second; Execute Third (NON-NEGOTIABLE)

- Every capability MUST be built in this order: tests written and approved,
  behavior documented, then implementation executed.
- Migration or cleanup operations MUST have a dry-run/report mode that is
  tested before any executable mode that changes data.
- No executable path may exist without a covering test.

Rationale: the data being managed is irreplaceable personal photography;
unverified code must never be the first thing to touch it.

### IV. Final Deletion Requires Explicit Human Action (NON-NEGOTIABLE)

- Tooling MUST NEVER delete files on its own initiative.
- Tooling MAY move, stage, or quarantine files into a review location, and
  MUST produce a report of candidates for deletion.
- Actual deletion is performed only by an explicit human action — a command
  a person runs deliberately, reviewing the candidate list — never as an
  automatic step, scheduled job, or post-condition of another operation.

Rationale: photos are irreplaceable; the cost of a false deletion vastly
exceeds the cost of a manual review step.

### V. Remote Collection Runs on the Source Node

- When measuring or indexing data on a remote node (e.g., donnager, the
  nas), tooling MUST execute on that node itself and repatriate only the
  results (index files, tables), rather than interrogating the remote
  filesystem over per-file SSH round-trips or network mounts.
- Tooling MUST NOT scan or hash remote trees through a mount or repeated
  remote calls; only the small result files cross the network.
- Remote execution is opt-in and explicit: a default run of any analysis
  MUST NOT contact remote nodes; remote collection happens only when a
  gap is discovered and deliberately actioned.
- Tools shipped to a remote node MUST be self-contained (stdlib-only
  unless the node is already provisioned) and compatible with the node's
  own Python (both current nodes run 3.13+).

Rationale: measurement is IO-bound and must happen where the disk is;
moving megabytes of results beats moving gigabytes of data or paying
per-file network round-trips. It also keeps read-only guarantees on the
remote side auditable: the shipped tool reports, it never acts.

## Data Safety Constraints

- All destructive risk is concentrated behind the human deletion gate
  (Principle IV); everything upstream is analysis, reporting, copying, or
  staging.
- Moves are opportunistic and must skip-and-report rather than overwrite when
  a target already exists; a move that would create a duplicate MUST be
  skipped and logged.
- Image identity is content hash based; hashing behavior itself must be
  covered by tests.
- Reports MUST be machine-readable (JSON) and human-readable, so results can
  be reviewed before acting on them.

## Development Workflow

- Tests first, documentation second, execution third — per capability, in
  that order, without exception.
- New analysis capabilities start as read-only queries over the catalogs and
  filesystem; write capabilities are added only after their read-only
  counterpart is proven.
- Every operation that changes filesystem state MUST have a corresponding
  dry-run mode that produces the same plan without acting.
- Work follows the Spec Kit workflow (`/speckit.specify` → plan → tasks);
  constitution compliance is checked during review.

## Governance

- This constitution supersedes ad-hoc practice for all work in this
  repository.
- Amendments require: written proposal, human review and approval, a version
  bump, and a dated amendment entry.
- Versioning follows semantic versioning: MAJOR for principle removals or
  incompatible redefinitions, MINOR for new principles or materially expanded
  guidance, PATCH for clarifications and wording fixes.
- Principles I (Lightroom as source of truth) and IV (human-only deletion)
  may not be weakened by any downstream spec, plan, or task; any conflict
  resolves in their favor.
- Runtime development guidance lives in `.specify/memory/` alongside this
  document.

## Amendment Log

- **1.0.0** (2026-12-26): Initial ratification — Core Principles I–IV,
  Data Safety Constraints, Development Workflow, Governance.
- **1.1.0** (2026-12-26): Added Core Principle V (Remote Collection Runs
  on the Source Node); removed the temporary Sync Impact Report from the
  committed document. Proposed during feature `001-qualify-image-libraries`
  and approved by the repository owner.

**Version**: 1.1.0 | **Ratified**: 2026-12-26 | **Last Amended**: 2026-12-26
