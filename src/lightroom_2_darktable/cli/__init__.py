# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""The ``l2d`` command-line interface (contracts/cli.md).

Global invariants: read-only against all inputs; the only writes go to
the XDG data dir, the repo ``config/`` rule files (``bucket23`` drafts),
and the repo ``reports/`` directory; the nas is never contacted by
default.

Feature 002 commands (specs/002-consolidate-known-good-state) wire the
merged engines into typer as thin adapters: ``content-hash``
(:mod:`lightroom_2_darktable.content_index`), ``classify`` and
``bucket23 propose|approve`` (:mod:`lightroom_2_darktable.classify`,
:mod:`lightroom_2_darktable.bucket23`), ``primaries``
(:mod:`lightroom_2_darktable.primaries`), and ``exclusions audit``
(:mod:`lightroom_2_darktable.reporting`). The bucket-2/3 approval gate
fails closed at this boundary (FR-004): ``classify`` exits 2 while the
rule is missing or a draft.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import sqlite3
import subprocess

import pandas as pd
import typer
import yaml

from lightroom_2_darktable import (
    bucket23 as b23,
)
from lightroom_2_darktable import (
    catalog,
    console,
    constants,
    content_index,
    nas_index,
    outputs,
    replication,
    reporting,
    scanner,
)
from lightroom_2_darktable import (
    classify as classify_mod,
)
from lightroom_2_darktable import (
    exclusions as exclusions_mod,
)
from lightroom_2_darktable import (
    primaries as prim,
)
from lightroom_2_darktable import (
    qualify as qual,
)

app = typer.Typer(
    help="Qualify the local photo library against Lightroom (read-only).",
    no_args_is_help=True,
)

# Minimum FileRecord columns the qualification/replication paths
# dereference (data-model.md FileRecord); wrong-shape parquet inputs exit 2
# (T045). `source` and `display_hint_path` are required because
# qual.duplicates selects them (T046).
_REQUIRED_INDEX_COLUMNS = (
    "path",
    "sha256",
    "extension",
    "extension_class",
    "source",
    "display_hint_path",
)

# --- Feature 002 defaults (contracts/cli.md) ---

# Repo-relative declarative config and report locations.
CONFIG_DIR = pathlib.Path("config")
BUCKET23_RULE_PATH = CONFIG_DIR / "bucket23.yaml"
REPORTS_DIR = pathlib.Path("reports")
PRIMARY_CANDIDATES_TABLE = "primary_candidates"

# Candidate-group parquet columns (data-model.md CandidateGroup) written
# by `l2d primaries` and read back for its decision flags; ``candidates``
# is serialized as JSON so the parquet round-trips.
_GROUP_COLUMNS = (
    "catalog_full_path",
    "catalog_id_local",
    "candidates",
    "candidate_count",
    "representative_path",
    "state",
    "staged_path",
)

# Populations a FileRecord index can come from (data-model.md
# BucketAssignment.source; `l2d content-hash --source`).
_CONTENT_SOURCES = ("local", "nas", "donnager")

# Columns the repatriated remote content-hash CSV must carry
# (contracts/cli.md `l2d content-hash-remote`).
REMOTE_CONTENT_HASH_COLUMNS = ("path", "content_hash", "status")
REMOTE_CONTENT_HASH_TABLE = "remote_content_hash"


def _require_columns(
    frame: pd.DataFrame, columns: tuple[str, ...], label: str
) -> None:
    """Exit 2 when a parquet frame lacks required columns (T045 pattern).

    Args:
        frame: The freshly read frame.
        columns: Required column names.
        label: Human-readable frame description for the error text.

    Raises:
        typer.Exit: Exit code 2 with a clear message.
    """
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        console.err.print(
            f"[red]{label} is missing required columns: {missing}[/red]"
        )
        raise typer.Exit(code=2)


def _read_parquet(path: pathlib.Path, label: str) -> pd.DataFrame:
    """Read a parquet input, exiting 2 on a corrupt/unreadable file.

    Args:
        path: The parquet path.
        label: Human-readable input description for the error text.

    Returns:
        The parsed dataframe.

    Raises:
        typer.Exit: Exit code 2 with a clear message (T037 pattern).
    """
    try:
        return pd.read_parquet(path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read {label} {path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc


def _matched_shas(compare_indexes: list[pathlib.Path]) -> set[str]:
    """Union of the ``sha256`` columns across the compare indexes.

    Args:
        compare_indexes: Parquet indexes whose ``sha256`` values are the
            digests already matched in the compared population.

    Returns:
        The matched digest set; null/empty cells are ignored.

    Raises:
        typer.Exit: Exit code 2 on a missing, corrupt, or wrong-shape
            compare index (T045 pattern).
    """
    matched: set[str] = set()
    for path in compare_indexes:
        if not path.exists():
            console.err.print(f"[red]compare index {path} does not exist[/red]")
            raise typer.Exit(code=2)
        frame = _read_parquet(path, f"compare index {path}")
        if "sha256" not in frame.columns:
            console.err.print(
                f"[red]compare index {path} is missing the sha256 column[/red]"
            )
            raise typer.Exit(code=2)
        matched.update(
            str(value) for value in frame["sha256"].dropna().tolist() if str(value)
        )
    return matched


# Package root that ships the stdlib-only node-local scripts
# (``src/lightroom_2_darktable``). The node-local commands resolve their
# shipped scripts against THIS root (issue #102): ``__file__`` lives in
# the ``cli/`` subpackage, so ``Path(__file__).parent`` pointed at
# ``cli/remote/...`` and ``cli/content_hash.py``, which do not exist.
# Module-level so tests can point it at a scratch tree.
_PACKAGE_ROOT = pathlib.Path(__file__).parents[1]


def _require_local_script(path: pathlib.Path, label: str) -> None:
    """Exit 2 before any SSH/SCP when a local script is missing (#102).

    Args:
        path: Expected local path of the script to ship.
        label: Human-readable script description for the error text.

    Raises:
        typer.Exit: Exit code 2 naming the expected path, so a bad
            resolution fails fast instead of surfacing an scp error
            after the run has already started shipping.
    """
    if not path.is_file():
        console.err.print(
            f"[red]{label} script {path} does not exist; refusing to "
            "ship a nonexistent file over SSH/SCP[/red]"
        )
        raise typer.Exit(code=2)


def _run_ssh(
    args: list[str], desc: str, host: str, *, allow_codes: tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess[str]:
    """Run one ssh/scp step, exiting 2 on failure (T038 pattern).

    Args:
        args: The full command line (``scp``/``ssh`` first).
        desc: Human-readable step description for the error text.
        host: Remote host (surfaced in the stranded-artifacts warning).
        allow_codes: Remote exit codes that count as success.

    Returns:
        The completed process.

    Raises:
        typer.Exit: Exit code 2 when the step fails or its stderr carries
            a traceback (a zero exit can still hide a crash, T042).
    """
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.returncode not in allow_codes or "Traceback" in proc.stderr:
        console.err.print(
            f"[red]{desc} failed (completed remote artifacts may remain"
            f" on {host}):[/red] {proc.stderr.strip()}"
        )
        raise typer.Exit(code=2)
    return proc


def _require_index_columns(
    frame: pd.DataFrame, index_path: pathlib.Path
) -> None:
    """Exit 2 when a local index parquet lacks required columns (T045).

    Args:
        frame: The freshly read local index.
        index_path: Its path, for the error message.
    """
    _require_columns(frame, _REQUIRED_INDEX_COLUMNS, f"index {index_path}")


@app.command()
def scan(
    root: pathlib.Path = constants.REFERENCE_ROOT,
    output_dir: pathlib.Path | None = None,
) -> None:
    """Index the whole volume and hash relevant files (US1).

    Raises:
        typer.Exit: Exit code 2 on a bad/missing root; 3 when files were
            unreadable (details in the summary).
    """
    try:
        frame = scanner.scan_volume(root)
    except FileNotFoundError as exc:
        console.err.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc

    run = outputs.new_run_dir(output_dir)
    index_path = outputs.write_table(frame, "file_index", run)

    counts = scanner.reconcile(frame)
    scanned = counts["scanned"]
    hashed = counts["hashed"]
    errors = counts["errors"]
    non_relevant = counts["not-relevant"]

    outputs.write_manifest(
        run,
        inputs={"root": root.as_posix()},
        row_counts={"file_index": scanned},
        error_count=errors,
    )
    summary = (
        f"scan: {scanned} files scanned, {hashed} hashed, "
        f"{non_relevant} not relevant (unhashed), {errors} errors\n"
        f"reconciliation: hashed + not-relevant + errors = "
        f"{hashed + non_relevant + errors} == scanned {scanned}\n"
        f"index: {index_path}"
    )
    outputs.write_summary(summary, run)
    console.out.print(summary)
    if errors:
        raise typer.Exit(code=3)


@app.command()
def qualify(
    catalog_path: pathlib.Path = constants.CATALOG_PATH,
    index: pathlib.Path | None = None,
    nas_index_path: pathlib.Path | None = None,
    output_dir: pathlib.Path | None = None,
) -> None:
    """Report missing, unknown, companion, and duplicate tables (US1).

    Raises:
        typer.Exit: Exit code 2 on missing inputs.
    """
    index_path = index or outputs.find_latest_table("file_index")
    if index_path is None or not index_path.exists():
        console.err.print("[red]no local index found; run `l2d scan` first[/red]")
        raise typer.Exit(code=2)
    nas_path = nas_index_path or pathlib.Path.cwd() / constants.NAS_INDEX_PATH

    # contracts/cli.md: bad/missing inputs exit 2 with a clear message.
    if not catalog_path.exists():
        console.err.print(f"[red]catalog {catalog_path} does not exist[/red]")
        raise typer.Exit(code=2)
    if not nas_path.exists():
        console.err.print(f"[red]nas index {nas_path} does not exist[/red]")
        raise typer.Exit(code=2)
    try:
        local_index = pd.read_parquet(index_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read index {index_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    _require_index_columns(local_index, index_path)
    try:
        images = catalog.load_images(catalog_path)
    except (sqlite3.DatabaseError, pd.errors.DatabaseError) as exc:
        console.err.print(f"[red]cannot read catalog {catalog_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    try:
        nas = nas_index.load_nas_index(nas_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read nas index {nas_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc

    run = outputs.new_run_dir(output_dir)
    tables = {
        "missing_on_disk": qual.missing_on_disk(images, local_index),
        "unknown_to_lightroom": qual.unknown_to_lightroom(images, local_index),
        "companions": qual.companions(images, local_index),
        "duplicates": qual.duplicates(local_index, nas, images),
    }
    paths = {name: outputs.write_table(frame, name, run) for name, frame in tables.items()}
    outputs.write_manifest(
        run,
        inputs={
            "catalog": catalog_path.as_posix(),
            "index": index_path.as_posix(),
            "nas_index": nas_path.as_posix(),
        },
        row_counts={name: len(frame) for name, frame in tables.items()},
        error_count=0,
    )
    lines = [f"qualify: {len(images)} catalog images, index {index_path}"]
    lines += [
        f"  {name}: {len(tables[name])} rows -> {path}" for name, path in paths.items()
    ]
    summary = "\n".join(lines) + "\n"
    outputs.write_summary(summary, run)
    console.out.print(summary)


@app.command()
def replicate(
    index: pathlib.Path | None = None,
    nas_index_path: pathlib.Path | None = None,
    catalog_path: pathlib.Path = constants.CATALOG_PATH,
    output_dir: pathlib.Path | None = None,
) -> None:
    """Score replication of the nas index against the local set (US2).

    Raises:
        typer.Exit: Exit code 2 on missing inputs.
    """
    index_path = index or outputs.find_latest_table("file_index")
    if index_path is None or not index_path.exists():
        console.err.print("[red]no local index found; run `l2d scan` first[/red]")
        raise typer.Exit(code=2)
    nas_path = nas_index_path or pathlib.Path.cwd() / constants.NAS_INDEX_PATH
    if not nas_path.exists():
        console.err.print(f"[red]nas index {nas_path} does not exist[/red]")
        raise typer.Exit(code=2)
    # contracts/cli.md: a missing catalog is a bad input (exit 2), never a
    # silent degradation to an all-null scorecard (T033).
    if not catalog_path.exists():
        console.err.print(f"[red]catalog {catalog_path} does not exist[/red]")
        raise typer.Exit(code=2)
    try:
        local_index = pd.read_parquet(index_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read index {index_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    _require_index_columns(local_index, index_path)

    try:
        images = catalog.load_images(catalog_path)
    except (sqlite3.DatabaseError, pd.errors.DatabaseError) as exc:
        console.err.print(f"[red]cannot read catalog {catalog_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    try:
        nas = nas_index.load_nas_index(nas_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read nas index {nas_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc

    result = replication.replication(nas, local_index, images)
    counts = replication.summarize(result)

    run = outputs.new_run_dir(output_dir)
    table_path = outputs.write_table(result, "replication", run)
    manifest = {
        "index": index_path.as_posix(),
        "nas_index": nas_path.as_posix(),
        "catalog": catalog_path.as_posix(),
    }
    outputs.write_manifest(
        run,
        inputs=manifest,
        row_counts={"replication": len(result)},
        # T049: unreadable-at-source rows are failures the manifest must
        # record, mirroring the summary line (data-model.md manifest).
        error_count=counts["unhashed-source"],
    )
    relevant = counts["replicated"] + counts["missing-locally"]
    summary = (
        f"replicate: {len(result)} nas entries\n"
        f"  replicated: {counts['replicated']}\n"
        f"  missing-locally: {counts['missing-locally']}"
        f" (of which expected-discarded: {counts['expected-discarded-missing']})\n"
        f"  not-relevant: {counts['not-relevant']}\n"
        f"  unmappable nas paths: {counts['unmappable-paths']}\n"
        f"  unreadable at source: {counts['unhashed-source']}\n"
        f"  reconciliation: replicated + missing-locally = {relevant} relevant entries\n"
        f"  table: {table_path}"
    )
    outputs.write_summary(summary, run)
    console.out.print(summary)


@app.command()
def fetch_remote_index(
    host: str = "chris@donnager-linux.story-beta.ts.net",
    root: str = "/mnt/photos",
    output_dir: pathlib.Path | None = None,
) -> None:
    """Collect a fresh index by running the indexer ON the node (FR-013).

    Ships the stdlib-only indexer over SSH, executes it on the node with
    its own Python, and repatriates only the resulting CSV (constitution
    Principle V). Never invoked by other commands; a first run of any
    analysis does NOT need this.

    Raises:
        typer.Exit: Exit 2 on a failed SSH/SCP or corrupt repatriated
            index; 3 when the remote indexer completed with unreadable
            files (the index is still repatriated and converted).
    """
    indexer_local = _PACKAGE_ROOT / "remote" / "indexer.py"
    _require_local_script(indexer_local, "remote indexer")
    run = outputs.new_run_dir(output_dir)
    # These /tmp paths live on the REMOTE node, not locally (S108 false
    # positive); the run-scoped names avoid collisions.
    remote_script = f"/tmp/l2d-indexer-{run.name}.py"  # noqa: S108
    remote_csv = f"/tmp/l2d-index-{run.name}.csv"  # noqa: S108
    local_csv = run / "remote-index.csv"

    console.out.print(f"shipping indexer to {host}...")
    _run_ssh(
        ["scp", "-q", indexer_local.as_posix(), f"{host}:{remote_script}"],
        "scp indexer",
        host,
    )
    console.out.print(f"running indexer on {host} against {root}...")
    # Remote exit 3 = completed with unreadable files; the CSV is complete
    # (error rows included), so a multi-hour node-local index is NOT
    # discarded (T042, contracts/cli.md exit codes).
    remote_partial_exit = 3
    remote = _run_ssh(
        ["ssh", host, "python3", remote_script, root, remote_csv],
        "remote indexing",
        host,
        allow_codes=(0, remote_partial_exit),
    )
    remote_errors = remote.returncode == remote_partial_exit
    if remote_errors:
        console.err.print(f"[yellow]remote indexer:[/yellow] {remote.stderr.strip()}")
    console.out.print("repatriating index...")
    _run_ssh(
        ["scp", "-q", f"{host}:{remote_csv}", local_csv.as_posix()],
        "scp index back",
        host,
    )
    _run_ssh(["ssh", host, "rm", remote_script, remote_csv], "remote cleanup", host)

    try:
        frame = nas_index.load_nas_index(local_csv)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read repatriated index {local_csv}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    table_path = outputs.write_table(frame, "remote_index", run)
    # T049: sha-less rows = files unreadable at the source node.
    unhashed = int((frame["sha256"].isna() | ~frame["sha256"].astype(bool)).sum())
    outputs.write_manifest(
        run,
        inputs={"host": host, "root": root},
        row_counts={"remote_index": len(frame)},
        error_count=unhashed,
    )
    warning = (
        "\n".join(line for line in remote.stderr.splitlines() if "unreadable" in line)
        if remote_errors
        else ""
    )
    summary = (
        f"fetch-remote-index: {len(frame)} entries from {host}:{root}\n"
        f"{warning}\n"
        f"table: {table_path}"
    ).strip() + "\n"
    outputs.write_summary(summary, run)
    console.out.print(summary)
    if remote_errors:
        raise typer.Exit(code=3)


@app.command()
def content_hash(
    index: pathlib.Path | None = None,
    compare_index: list[pathlib.Path] = typer.Option(  # noqa: B008 (typer idiom)
        [],
        "--compare-index",
        help="Index whose sha256 column holds matched digests; repeatable. "
        "Matched rows are reused and only the unmatched remainder is hashed.",
    ),
    source: str = "local",
    output_dir: pathlib.Path | None = None,
) -> None:
    """Build metadata-stripped content hashes for the unmatched remainder (US1).

    The matched SHA-256 digests are the union of the ``sha256`` column
    across the ``--compare-index`` files (FR-002, research R7); matched
    rows are ``reused`` (never re-hashed) and only the unmatched
    remainder is hashed. Without ``--compare-index`` the command exits
    2 — a full-index hash is not a mode we use.

    Hash errors are recorded (``content_hash_status=error``), not fatal:
    they flow to bucket 7 (FR-005).

    Args:
        index: FileRecord parquet; defaults to the latest ``file_index``.
        compare_index: Indexes whose ``sha256`` values are the matched
            digests of the compared population.
        source: Population label recorded in the manifest.
        output_dir: Run-dir root override.

    Raises:
        typer.Exit: Exit code 2 on a missing/corrupt/wrong-shape index
            or compare index, or when no ``--compare-index`` is given.
    """
    if source not in _CONTENT_SOURCES:
        console.err.print(
            f"[red]unknown source {source!r}: "
            f"expected one of {list(_CONTENT_SOURCES)}[/red]"
        )
        raise typer.Exit(code=2)
    if not compare_index:
        console.err.print(
            "[red]--compare-index is required: without it every row would "
            "be re-hashed (a full-index hash is not a mode we use); pass at "
            "least one index whose sha256 column holds the SHA-256 digests "
            "already matched in the compared population[/red]"
        )
        raise typer.Exit(code=2)
    matched = _matched_shas(compare_index)
    index_path = index or outputs.find_latest_table("file_index")
    if index_path is None or not index_path.exists():
        console.err.print("[red]no local index found; run `l2d scan` first[/red]")
        raise typer.Exit(code=2)
    try:
        frame = content_index.load_index(index_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read index {index_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    hashed = content_index.build_content_hash_index(frame, matched_shas=matched)
    status_column = hashed[content_index.CONTENT_HASH_STATUS_COLUMN]
    counts = {
        status: int(status_column.eq(status).sum())
        for status in (
            content_index.STATUS_REUSE,
            content_index.STATUS_COMPUTED,
            content_index.STATUS_NOT_NEEDED,
            content_index.STATUS_ERROR,
        )
    }
    errors = counts[content_index.STATUS_ERROR]
    run = outputs.new_run_dir(output_dir)
    table_path = content_index.write_content_hash_index(hashed, run)
    outputs.write_manifest(
        run,
        inputs={
            "index": index_path.as_posix(),
            "source": source,
            "compare_index": ",".join(path.as_posix() for path in compare_index),
        },
        row_counts={content_index.CONTENT_HASH_TABLE: len(hashed)},
        error_count=errors,
    )
    parts = ", ".join(f"{name}={count}" for name, count in counts.items())
    summary = (
        f"content-hash: {len(hashed)} rows ({parts})\n"
        f"  hash-error rows (bucket 7, FR-005): {errors}\n"
        f"  table: {table_path}"
    )
    outputs.write_summary(summary, run)
    console.out.print(summary)


@app.command()
def content_hash_remote(
    host: str = "chris@donnager-linux.story-beta.ts.net",
    remote_index: str = typer.Option(
        ...,
        help="Path ON the node to its CSV index (relevant_files.csv shape).",
    ),
    compare_index: list[pathlib.Path] = typer.Option(  # noqa: B008 (typer idiom)
        [],
        "--compare-index",
        help="Index whose sha256 column holds matched digests; repeatable. "
        "Matched rows are skipped and only the unmatched remainder is "
        "hashed on the node.",
    ),
    output_dir: pathlib.Path | None = None,
) -> None:
    """Content-hash the node's unmatched remainder ON the node (FR-011).

    Ships the stdlib-only ``content_hash`` parser plus a file holding
    the matched SHA-256 set (union of the ``--compare-index``
    ``sha256`` columns) to the node; the node's own CSV index is read
    there and its unmatched image/raw remainder is hashed with the
    SAME parser the local ``l2d content-hash`` path uses
    (constitution Principle V: remote files are never read over
    SSH/mounts per file). Only the small CSV result
    (``path``, ``content_hash``, ``status``) is repatriated and
    converted to parquet under the XDG data dir.

    Args:
        host: Remote node (ssh destination).
        remote_index: Path ON the node to its ``relevant_files.csv``.
        compare_index: Local indexes whose ``sha256`` values are the
            matched digests of the compared population.
        output_dir: Run-dir root override.

    Raises:
        typer.Exit: Exit 2 on missing ``--compare-index``, a bad compare
            index, or a failed SSH/SCP; 3 when the remote hasher
            completed with hash-error rows (the CSV is still
            repatriated and converted).
    """
    if not compare_index:
        console.err.print(
            "[red]--compare-index is required: without it every row on the "
            "node would be re-hashed (a full-index hash is not a mode we "
            "use); pass at least one index whose sha256 column holds the "
            "SHA-256 digests already matched in the compared population[/red]"
        )
        raise typer.Exit(code=2)
    matched = _matched_shas(compare_index)
    hasher_local = _PACKAGE_ROOT / "remote" / "content_hasher.py"
    parser_local = _PACKAGE_ROOT / "content_hash.py"
    _require_local_script(hasher_local, "remote content hasher")
    _require_local_script(parser_local, "content hash parser")
    run = outputs.new_run_dir(output_dir)
    # The remote hasher locates its parser by the literal basename
    # ``content_hash.py`` next to itself (or one directory up), so the
    # shipped pair must keep those basenames. A per-run directory keeps
    # concurrent runs isolated while preserving both names. These /tmp
    # paths live on the REMOTE node, not locally.
    remote_dir = f"/tmp/l2d-content-hash-{run.name}"
    remote_hasher = f"{remote_dir}/content_hasher.py"
    remote_parser = f"{remote_dir}/content_hash.py"
    remote_matched = f"{remote_dir}/matched_shas.txt"
    remote_csv = f"{remote_dir}/content_hashes.csv"
    local_matched = run / "matched_shas.txt"
    local_csv = run / "remote_content_hash.csv"
    local_matched.write_text(
        "".join(f"{sha}\n" for sha in sorted(matched)), encoding="utf-8"
    )

    console.out.print(f"shipping content-hash parser to {host}...")
    _run_ssh(
        ["ssh", host, "mkdir", remote_dir],
        "create remote work directory",
        host,
    )
    _run_ssh(
        ["scp", "-q", hasher_local.as_posix(), f"{host}:{remote_hasher}"],
        "scp hasher",
        host,
    )
    _run_ssh(
        ["scp", "-q", parser_local.as_posix(), f"{host}:{remote_parser}"],
        "scp parser",
        host,
    )
    _run_ssh(
        ["scp", "-q", local_matched.as_posix(), f"{host}:{remote_matched}"],
        "scp matched shas",
        host,
    )
    console.out.print(f"content-hashing {remote_index} on {host}...")
    # Remote exit 3 = completed with hash-error rows; the CSV is complete
    # (error rows included), so a long node-local run is NOT discarded
    # (T042 pattern, contracts/cli.md exit codes).
    remote_partial_exit = 3
    remote = _run_ssh(
        [
            "ssh",
            host,
            "python3",
            remote_hasher,
            remote_index,
            remote_matched,
            remote_csv,
        ],
        "remote content hashing",
        host,
        allow_codes=(0, remote_partial_exit),
    )
    remote_errors = remote.returncode == remote_partial_exit
    if remote_errors:
        console.err.print(f"[yellow]remote hasher:[/yellow] {remote.stderr.strip()}")
    console.out.print("repatriating content hashes...")
    _run_ssh(
        ["scp", "-q", f"{host}:{remote_csv}", local_csv.as_posix()],
        "scp content hashes back",
        host,
    )
    _run_ssh(
        ["ssh", host, "rm", "-r", remote_dir],
        "remote cleanup",
        host,
    )

    try:
        frame = pd.read_csv(local_csv)
    except (OSError, ValueError) as exc:
        console.err.print(
            f"[red]cannot read repatriated content hashes {local_csv}: {exc}[/red]"
        )
        raise typer.Exit(code=2) from exc
    _require_columns(
        frame, REMOTE_CONTENT_HASH_COLUMNS, f"repatriated content hashes {local_csv}"
    )
    table_path = outputs.write_table(frame, REMOTE_CONTENT_HASH_TABLE, run)
    errors = int(frame["status"].eq(content_index.STATUS_ERROR).sum())
    computed = int(frame["status"].eq(content_index.STATUS_COMPUTED).sum())
    outputs.write_manifest(
        run,
        inputs={
            "host": host,
            "remote_index": remote_index,
            "compare_index": ",".join(path.as_posix() for path in compare_index),
        },
        row_counts={REMOTE_CONTENT_HASH_TABLE: len(frame)},
        error_count=errors,
    )
    warning = (
        "\n".join(line for line in remote.stderr.splitlines() if "error" in line)
        if remote_errors
        else ""
    )
    summary = (
        f"content-hash-remote: {len(frame)} unmatched rows hashed on "
        f"{host}:{remote_index}\n"
        f"{warning}\n"
        f"  computed: {computed}\n"
        f"  hash-error rows (bucket 7, FR-005): {errors}\n"
        f"  table: {table_path}"
    ).strip() + "\n"
    outputs.write_summary(summary, run)
    console.out.print(summary)
    if remote_errors:
        raise typer.Exit(code=3)


@app.command()
def classify(
    catalog_path: pathlib.Path = constants.CATALOG_PATH,
    index: pathlib.Path | None = None,
    nas_index_path: pathlib.Path | None = None,
    donnager_index: pathlib.Path | None = None,
    rules_dir: pathlib.Path = CONFIG_DIR,
    bucket23_path: pathlib.Path = typer.Option(  # noqa: B008 (typer idiom)
        BUCKET23_RULE_PATH,
        "--bucket23",
        help="Owner-approved bucket-2/3 rule file.",
    ),
    output_dir: pathlib.Path | None = None,
) -> None:
    """Assign every known file to exactly one bucket 1-8 (US2).

    Fails closed (exit 2) while the bucket-2/3 rule is missing or a
    draft: no file is assigned to bucket 2 or 3 before owner approval
    (FR-004).

    Args:
        catalog_path: Consolidated catalog (the sole authority).
        index: Local FileRecord parquet; defaults to the latest run.
        nas_index_path: nas index; defaults to the committed CSV.
        donnager_index: Optional donnager FileRecord parquet.
        rules_dir: Declarative exclusion rules (``config/*.yaml``).
        bucket23_path: Owner-approved bucket-2/3 rule file.
        output_dir: Run-dir root override.

    Raises:
        typer.Exit: Exit code 2 on missing/wrong-shape inputs or an
            unapproved bucket-2/3 rule.
    """
    index_path = index or outputs.find_latest_table("file_index")
    if index_path is None or not index_path.exists():
        console.err.print("[red]no local index found; run `l2d scan` first[/red]")
        raise typer.Exit(code=2)
    nas_path = nas_index_path or pathlib.Path.cwd() / constants.NAS_INDEX_PATH
    if not catalog_path.exists():
        console.err.print(f"[red]catalog {catalog_path} does not exist[/red]")
        raise typer.Exit(code=2)
    if not nas_path.exists():
        console.err.print(f"[red]nas index {nas_path} does not exist[/red]")
        raise typer.Exit(code=2)
    local_index = _read_parquet(index_path, "index")
    _require_columns(
        local_index, classify_mod.REQUIRED_FRAME_COLUMNS, f"index {index_path}"
    )
    try:
        images = catalog.load_images(catalog_path)
    except (OSError, sqlite3.DatabaseError, pd.errors.DatabaseError) as exc:
        console.err.print(f"[red]cannot read catalog {catalog_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    try:
        nas = nas_index.load_nas_index(nas_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read nas index {nas_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    remote: dict[str, pd.DataFrame] = {"nas": nas}
    if donnager_index is not None:
        if not donnager_index.exists():
            console.err.print(
                f"[red]donnager index {donnager_index} does not exist[/red]"
            )
            raise typer.Exit(code=2)
        donnager = _read_parquet(donnager_index, "donnager index")
        _require_columns(
            donnager,
            classify_mod.REQUIRED_FRAME_COLUMNS,
            f"donnager index {donnager_index}",
        )
        donnager = donnager.copy()
        donnager["source"] = "donnager"
        remote["donnager"] = donnager
    try:
        rules = exclusions_mod.load_rules(rules_dir)
    except exclusions_mod.ExclusionConfigError as exc:
        console.err.print(
            f"[red]cannot read exclusion rules {rules_dir}: {exc}[/red]"
        )
        raise typer.Exit(code=2) from exc
    if not bucket23_path.exists():
        console.err.print(
            f"[red]bucket23 rule {bucket23_path} does not exist; "
            "run `l2d bucket23 propose` and approve it first (FR-004)[/red]"
        )
        raise typer.Exit(code=2)
    try:
        rule = b23.load_bucket23_rule(bucket23_path)
    except b23.Bucket23ConfigError as exc:
        console.err.print(
            f"[red]cannot read bucket23 rule {bucket23_path}: {exc}[/red]"
        )
        raise typer.Exit(code=2) from exc
    if rule.approved_by is None:
        console.err.print(
            f"[red]bucket23 rule {bucket23_path} is not owner-approved "
            "(approved_by: null); no bucket 2/3 assignments are made (FR-004); "
            "approve it with `l2d bucket23 approve`[/red]"
        )
        raise typer.Exit(code=2)
    result = classify_mod.classify_known_files(
        images["full_path"].tolist(),
        local_index,
        remote,
        exclusion_rules=rules,
        bucket23_rule=rule,
    )
    assignments = result.assignments_frame()
    hash_errors = sum(
        1
        for assignment in result.unknowns
        if assignment.evidence.get("reason") == classify_mod.REASON_HASH_ERROR
    )
    run = outputs.new_run_dir(output_dir)
    table_path = outputs.write_table(assignments, "buckets", run)
    matrix_path = REPORTS_DIR / reporting.BUCKET_MATRIX_REPORT
    inputs = {
        "catalog": catalog_path.as_posix(),
        "index": index_path.as_posix(),
        "nas_index": nas_path.as_posix(),
        "rules_dir": rules_dir.as_posix(),
        "bucket23": bucket23_path.as_posix(),
    }
    reporting.write_bucket_matrix(
        assignments,
        matrix_path,
        provenance=reporting.run_provenance(
            inputs=inputs, rule_versions={"bucket23": f"v{rule.version}"}
        ),
    )
    outputs.write_manifest(
        run,
        inputs=inputs,
        row_counts={"buckets": len(assignments)},
        error_count=hash_errors,
    )
    counts = result.bucket_counts
    lines = [f"classify: {len(assignments)} known files classified"]
    lines += [f"  bucket {bucket}: {counts[bucket]}" for bucket in classify_mod.BUCKETS]
    if hash_errors:
        lines.append(f"  hash-error rows (bucket 7, FR-005): {hash_errors}")
    lines.append(f"  table: {table_path}")
    lines.append(f"  matrix: {matrix_path}")
    summary = "\n".join(lines) + "\n"
    outputs.write_summary(summary, run)
    console.out.print(summary)


bucket23_app = typer.Typer(
    help="Derive and approve the bucket-2/3 rule (US2).",
    no_args_is_help=True,
)
app.add_typer(bucket23_app, name="bucket23")


def _inventory(root: pathlib.Path) -> dict[str, dict[str, int]]:
    """Count content files per top-level directory under a root.

    Lightroom internal stores (directories named ``*.lrdata`` or
    ``*.lrcat-data``, per ``scanner.LRDATA_SUFFIXES``) are pruned
    wholesale (issue #92): their Smart Preview DNGs and other internal
    files are not owner content, so they never reach the counts. Only
    in-scope content extensions (``constants.CONTENT_EXTENSIONS``)
    are counted.

    Args:
        root: The tree to inventory (read-only).

    Returns:
        Mapping of top-level directory name (``.`` for files directly
        under the root) to a per-extension count, in walk order.
    """
    inventory: dict[str, dict[str, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [
            name for name in dirnames if not name.endswith(scanner.LRDATA_SUFFIXES)
        ]
        relative = pathlib.Path(dirpath).relative_to(root)
        top = relative.parts[0] if relative.parts else "."
        for filename in filenames:
            extension = pathlib.Path(filename).suffix.lstrip(".").lower()
            if extension not in constants.CONTENT_EXTENSIONS:
                continue
            counts = inventory.setdefault(top, {})
            counts[extension] = counts.get(extension, 0) + 1
    return inventory


def _top_prefix(root: pathlib.Path, top: str) -> str:
    """Return the path prefix a top-level directory covers.

    Args:
        root: The inventoried root.
        top: The top-level directory name (``.`` for the root).

    Returns:
        The posix path prefix for the directory's report row.
    """
    if top == ".":
        return root.as_posix()
    return (root / top).as_posix()


@bucket23_app.command()
def propose(
    root: pathlib.Path = constants.REFERENCE_ROOT,
    write: pathlib.Path = BUCKET23_RULE_PATH,
) -> None:
    """Write a DRAFT bucket-2/3 rule with ``approved_by: null`` (US2).

    Inventories the on-disk tree (pruning Lightroom ``*.lrdata`` /
    ``*.lrcat-data`` stores) and writes a distribution report of the
    content files under each top-level directory. The draft rule itself
    deliberately carries EMPTY ``export_rules``/``import_rules``
    (issue #92): export-vs-import adjudication is the owner's decision
    (FR-004), and the tool must not pre-empt it by classifying every
    top-level directory as an export. The distribution report is the
    evidence the owner uses to fill in the rules; nothing is
    classified with the draft, and an already-approved rule is never
    overwritten.

    Args:
        root: The tree to inventory (read-only).
        write: Draft rule destination; the distribution report lands
            next to it as ``<stem>-distribution.md``.

    Raises:
        typer.Exit: Exit code 2 on a missing root or an approved rule
            already living at the destination.
    """
    if not root.is_dir():
        console.err.print(f"[red]root {root} does not exist or is not a directory[/red]")
        raise typer.Exit(code=2)
    if write.exists():
        try:
            existing = b23.load_bucket23_rule(write)
        except b23.Bucket23ConfigError:
            existing = None
        if existing is not None and existing.approved_by is not None:
            console.err.print(
                f"[red]{write} is already approved by {existing.approved_by}; "
                "refusing to overwrite an approved rule[/red]"
            )
            raise typer.Exit(code=2)
    inventory = _inventory(root)
    document: dict[str, object] = {
        "version": 1,
        "approved_by": None,
        "provenance": {
            "proposed_by": "l2d bucket23 propose (draft; not yet owner-reviewed)",
            "root": root.as_posix(),
        },
        "export_rules": [],
        "import_rules": [],
        "default": b23.DEFAULT_UNKNOWN,
    }
    write.parent.mkdir(parents=True, exist_ok=True)
    write.write_text(
        "# Draft bucket-2/3 rule (approved_by is null).\n"
        "# Generated by `l2d bucket23 propose`; export/import rules are\n"
        "# intentionally empty — the owner adjudicates them (FR-004),\n"
        "# using the distribution report as evidence. Nothing is\n"
        "# classified until the owner fills in the rules and runs\n"
        "# `l2d bucket23 approve`.\n"
        + yaml.safe_dump(document, sort_keys=False),
        encoding="utf-8",
    )
    try:
        b23.load_bucket23_rule(write)  # round-trip: the draft must load
    except b23.Bucket23ConfigError as exc:
        console.err.print(f"[red]generated draft {write} is invalid: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    report_path = write.parent / f"{write.stem}-distribution.md"
    lines = [
        "# Bucket-2/3 proposal distribution",
        "",
        f"Inventory of `{root.as_posix()}` as proposed by "
        "`l2d bucket23 propose`. Lightroom `*.lrdata`/`*.lrcat-data` "
        "stores are excluded. The draft rule carries no export/import "
        "matchers; the owner adjudicates them from this report "
        "(FR-004) before running `l2d bucket23 approve`.",
        "",
        "| Top-level directory | Path prefix | Files | Extensions |",
        "| --- | --- | --- | --- |",
    ]
    for top in sorted(inventory):
        counts = inventory[top]
        total = sum(counts.values())
        extensions = ", ".join(
            f"{extension} x{count}" for extension, count in sorted(counts.items())
        )
        lines.append(
            f"| {top} | `{_top_prefix(root, top)}` | {total} | {extensions} |"
        )
    lines.append("")
    report_path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    total_files = sum(sum(counts.values()) for counts in inventory.values())
    console.out.print(
        f"bucket23 propose: {len(inventory)} top-level content directories, "
        f"{total_files} content files\n"
        f"  draft (approved_by: null): {write}\n"
        f"  distribution report: {report_path}"
    )


def _git_user_email() -> str | None:
    """Return the repo's configured git identity, if any.

    Returns:
        The ``git config user.email`` value, or None.
    """
    try:
        proc = subprocess.run(
            ["git", "config", "--get", "user.email"],  # noqa: S607 (PATH lookup is the point)
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return proc.stdout.strip() or None


@bucket23_app.command()
def approve(
    file: pathlib.Path = BUCKET23_RULE_PATH,
    by: str | None = typer.Option(
        None,
        help="Approver identity; defaults to the repo's git user.email.",
    ),
) -> None:
    """Stamp ``approved_by``/``version`` on the reviewed rule draft (US2).

    Only then does ``l2d classify`` use the rule (FR-004). The version
    is bumped (``validate_edit`` enforces version-bump-on-edit).

    Args:
        file: The draft rule file to approve in place.
        by: Approver identity; defaults to git ``user.email``.

    Raises:
        typer.Exit: Exit code 2 on a missing/malformed/already-approved
            rule, or when no approver identity is available.
    """
    if not file.exists():
        console.err.print(
            f"[red]bucket23 rule {file} does not exist; "
            "run `l2d bucket23 propose` first[/red]"
        )
        raise typer.Exit(code=2)
    try:
        previous = b23.load_bucket23_rule(file)
    except b23.Bucket23ConfigError as exc:
        console.err.print(f"[red]cannot read bucket23 rule {file}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    if previous.approved_by is not None:
        console.err.print(
            f"[red]{file} is already approved by {previous.approved_by} "
            f"(version {previous.version})[/red]"
        )
        raise typer.Exit(code=2)
    approver = by or _git_user_email()
    if not approver:
        console.err.print(
            "[red]no approver identity: pass --by or set git user.email[/red]"
        )
        raise typer.Exit(code=2)
    document = yaml.safe_load(file.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        console.err.print(f"[red]cannot read bucket23 rule {file}[/red]")
        raise typer.Exit(code=2)
    document["version"] = previous.version + 1
    document["approved_by"] = approver
    file.write_text(
        "# Owner-approved bucket-2/3 rule (stamped by `l2d bucket23 approve`).\n"
        + yaml.safe_dump(document, sort_keys=False),
        encoding="utf-8",
    )
    try:
        updated = b23.load_bucket23_rule(file)
        b23.validate_edit(previous, updated)
    except b23.Bucket23ConfigError as exc:
        console.err.print(f"[red]{file}: stamped rule is invalid: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    console.out.print(
        f"bucket23 approve: {file} approved by {updated.approved_by} "
        f"(version {updated.version})"
    )


def _text_or_none(value: object) -> str | None:
    """Normalize a parquet cell to a string or None.

    Args:
        value: The cell (string, None, or NaN).

    Returns:
        The string value, or None for null/NaN cells.
    """
    if value is None or pd.isna(value):
        return None
    return str(value)


def _groups_frame(groups: list[prim.CandidateGroup]) -> pd.DataFrame:
    """Serialize candidate groups to the parquet shape (data-model.md).

    Args:
        groups: The groups to persist.

    Returns:
        A dataframe with _GROUP_COLUMNS; ``candidates`` is JSON.
    """
    rows = [
        {
            "catalog_full_path": group.catalog_full_path,
            "catalog_id_local": group.catalog_id_local,
            "candidates": json.dumps(
                [dataclasses.asdict(candidate) for candidate in group.candidates]
            ),
            "candidate_count": group.candidate_count,
            "representative_path": group.representative_path,
            "state": group.state.value,
            "staged_path": group.staged_path,
        }
        for group in groups
    ]
    return pd.DataFrame(rows, columns=list(_GROUP_COLUMNS))


def _groups_from_frame(frame: pd.DataFrame) -> list[prim.CandidateGroup]:
    """Rebuild candidate groups from the ``primary_candidates`` parquet.

    Args:
        frame: The persisted candidate-group frame.

    Returns:
        The reconstructed groups, in row order.

    Raises:
        typer.Exit: Exit code 2 when the frame cannot be reconstructed.
    """
    groups: list[prim.CandidateGroup] = []
    try:
        for row in frame.to_dict("records"):
            candidates_text = _text_or_none(row["candidates"]) or "[]"
            candidates = [
                prim.Candidate(
                    path=str(record["path"]),
                    source=str(record["source"]),
                    score=int(record["score"]),
                    heuristics=tuple(str(item) for item in record["heuristics"]),
                )
                for record in json.loads(candidates_text)
            ]
            # Older state parquets predate the candidate_count column
            # (issue #95); a missing cell means no truncation recorded.
            count = row.get("candidate_count")
            groups.append(
                prim.CandidateGroup(
                    catalog_full_path=str(row["catalog_full_path"]),
                    catalog_id_local=int(row["catalog_id_local"]),
                    candidates=candidates,
                    representative_path=_text_or_none(row["representative_path"]),
                    state=prim.GroupState(str(row["state"])),
                    staged_path=_text_or_none(row["staged_path"]),
                    candidate_count=(
                        int(count) if count is not None and not pd.isna(count) else None
                    ),
                )
            )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        console.err.print(f"[red]cannot rebuild candidate groups: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    return groups


@app.command()
def primaries(
    catalog_path: pathlib.Path = constants.CATALOG_PATH,
    index: pathlib.Path | None = None,
    nas_index_path: pathlib.Path | None = None,
    donnager_index: pathlib.Path | None = None,
    state: pathlib.Path | None = None,
    output_dir: pathlib.Path | None = None,
    confirm: str | None = typer.Option(
        None, help="Confirm the group whose catalog full path is exactly GROUP."
    ),
    copy: bool = typer.Option(  # noqa: FBT001 (typer flag idiom)
        False,
        "--copy",
        help="With --confirm: copy the accepted candidate to the exact "
        "catalog path (a copy, never a move; FR-010).",
    ),
    reject: str | None = typer.Option(
        None, help="Reject the group whose catalog full path is exactly GROUP."
    ),
    unresolved: str | None = typer.Option(
        None,
        help="Mark the group whose catalog full path is exactly GROUP "
        "unresolved (bucket 8, terminal).",
    ),
) -> None:
    """Group remote candidates for catalog-missing primaries (US3).

    Without decision flags, writes ``primary_candidates.parquet``
    (groups keyed by filename + directory + EXIF capture date, every
    group ``proposed``). ``--confirm``/``--reject``/``--unresolved``
    record the owner's decision against the state parquet; only
    ``--confirm --copy`` copies (never moves) a candidate to the exact
    catalog path (FR-009/FR-010).

    Args:
        catalog_path: Consolidated catalog (the sole authority).
        index: Local index (recorded as run provenance only).
        nas_index_path: nas index; defaults to the committed CSV.
        donnager_index: Optional donnager FileRecord parquet.
        state: Candidate-group parquet to read/write decisions from;
            defaults to the latest run's ``primary_candidates``.
        output_dir: Run-dir root override.
        confirm: Catalog full path of the group to confirm.
        copy: Copy the confirmed candidate to the catalog path.
        reject: Catalog full path of the group to reject.
        unresolved: Catalog full path of the group to mark unresolved.

    Raises:
        typer.Exit: Exit code 2 on missing/wrong-shape inputs or an
            invalid owner decision.
    """
    if confirm is not None or reject is not None or unresolved is not None:
        _decide_primaries(
            state, confirm, copy=copy, reject=reject, unresolved=unresolved
        )
        return
    if not catalog_path.exists():
        console.err.print(f"[red]catalog {catalog_path} does not exist[/red]")
        raise typer.Exit(code=2)
    nas_path = nas_index_path or pathlib.Path.cwd() / constants.NAS_INDEX_PATH
    if not nas_path.exists():
        console.err.print(f"[red]nas index {nas_path} does not exist[/red]")
        raise typer.Exit(code=2)
    try:
        images = catalog.load_images(catalog_path)
    except (OSError, sqlite3.DatabaseError, pd.errors.DatabaseError) as exc:
        console.err.print(f"[red]cannot read catalog {catalog_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    try:
        nas = nas_index.load_nas_index(nas_path)
    except (OSError, ValueError) as exc:
        console.err.print(f"[red]cannot read nas index {nas_path}: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    remote: list[pd.DataFrame] = [nas]
    if donnager_index is not None:
        if not donnager_index.exists():
            console.err.print(
                f"[red]donnager index {donnager_index} does not exist[/red]"
            )
            raise typer.Exit(code=2)
        donnager = _read_parquet(donnager_index, "donnager index")
        _require_columns(
            donnager,
            prim.REMOTE_CANDIDATE_COLUMNS,
            f"donnager index {donnager_index}",
        )
        donnager = donnager.copy()
        donnager["source"] = "donnager"
        remote.append(donnager)
    try:
        missing = prim.find_missing_entries(images)
        groups = prim.group_candidates(missing, remote)
    except ValueError as exc:
        console.err.print(f"[red]cannot group candidates: {exc}[/red]")
        raise typer.Exit(code=2) from exc
    frame = _groups_frame(groups)
    run = outputs.new_run_dir(output_dir)
    table_path = outputs.write_table(frame, PRIMARY_CANDIDATES_TABLE, run)
    if state is not None:
        frame.to_parquet(state, index=False)
    with_candidates = sum(1 for group in groups if group.candidates)
    inputs = {
        "catalog": catalog_path.as_posix(),
        "nas_index": nas_path.as_posix(),
    }
    if index is not None:
        inputs["index"] = index.as_posix()
    if donnager_index is not None:
        inputs["donnager_index"] = donnager_index.as_posix()
    if state is not None:
        inputs["state"] = state.as_posix()
    outputs.write_manifest(
        run,
        inputs=inputs,
        row_counts={PRIMARY_CANDIDATES_TABLE: len(groups)},
        error_count=0,
    )
    summary = (
        f"primaries: {len(groups)} catalog-missing entries, "
        f"{with_candidates} with remote candidates\n"
        f"  table: {table_path}"
    )
    if state is not None:
        summary += f"\n  state: {state}"
    outputs.write_summary(summary, run)
    console.out.print(summary)


def _decide_primaries(
    state: pathlib.Path | None,
    confirm: str | None,
    *,
    copy: bool,
    reject: str | None,
    unresolved: str | None,
) -> None:
    """Record owner decisions against the candidate-group state parquet.

    Args:
        state: Candidate-group parquet; defaults to the latest run's.
        confirm: Catalog full path of the group to confirm.
        copy: Copy the confirmed candidate to the catalog path.
        reject: Catalog full path of the group to reject.
        unresolved: Catalog full path of the group to mark unresolved.

    Raises:
        typer.Exit: Exit code 2 on missing state or an invalid decision.
    """
    if copy and confirm is None:
        console.err.print("[red]--copy only applies with --confirm[/red]")
        raise typer.Exit(code=2)
    state_path = state or outputs.find_latest_table(PRIMARY_CANDIDATES_TABLE)
    if state_path is None or not state_path.exists():
        console.err.print(
            "[red]no primary candidates found; run `l2d primaries` first[/red]"
        )
        raise typer.Exit(code=2)
    frame = _read_parquet(state_path, "primary candidates")
    _require_columns(frame, _GROUP_COLUMNS, f"primary candidates {state_path}")
    groups = _groups_from_frame(frame)
    lines: list[str] = []
    for group_path, action in (
        (confirm, "confirm"),
        (reject, "reject"),
        (unresolved, "unresolved"),
    ):
        if group_path is None:
            continue
        matches = [
            group for group in groups if group.catalog_full_path == group_path
        ]
        if not matches:
            console.err.print(
                f"[red]no candidate group with catalog path {group_path}[/red]"
            )
            raise typer.Exit(code=2)
        group = matches[0]
        try:
            if action == "confirm":
                prim.confirm_group(group)
                staged: str | None = None
                if copy:
                    staged = prim.stage_group(group)
                lines.append(
                    f"primaries: confirmed {group_path}"
                    + (f" (staged: {staged})" if staged else "")
                )
            elif action == "reject":
                prim.reject_group(group)
                lines.append(f"primaries: rejected {group_path}")
            else:
                prim.mark_unresolved(group)
                lines.append(f"primaries: unresolved {group_path} (bucket 8)")
        except (prim.InvalidStateTransitionError, prim.StagingError) as exc:
            console.err.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=2) from exc
    _groups_frame(groups).to_parquet(state_path, index=False)
    console.out.print("\n".join(lines))


exclusions_app = typer.Typer(
    help="Audit the declarative exclusion rules (US4).",
    no_args_is_help=True,
)
app.add_typer(exclusions_app, name="exclusions")


@exclusions_app.command()
def audit(
    rules_dir: pathlib.Path = CONFIG_DIR,
    index: pathlib.Path | None = None,
) -> None:
    """Report per-rule affected counts and samples (FR-008).

    Args:
        rules_dir: Declarative exclusion rules (``config/*.yaml``).
        index: Local FileRecord parquet; defaults to the latest run.

    Raises:
        typer.Exit: Exit code 2 on missing/wrong-shape inputs.
    """
    index_path = index or outputs.find_latest_table("file_index")
    if index_path is None or not index_path.exists():
        console.err.print("[red]no local index found; run `l2d scan` first[/red]")
        raise typer.Exit(code=2)
    frame = _read_parquet(index_path, "index")
    _require_columns(frame, reporting.INDEX_PATH_COLUMNS, f"index {index_path}")
    try:
        rules = exclusions_mod.load_rules(rules_dir)
    except exclusions_mod.ExclusionConfigError as exc:
        console.err.print(
            f"[red]cannot read exclusion rules {rules_dir}: {exc}[/red]"
        )
        raise typer.Exit(code=2) from exc
    report_path = REPORTS_DIR / reporting.EXCLUSIONS_AUDIT_REPORT
    reporting.write_exclusions_audit(
        rules,
        frame,
        report_path,
        provenance=reporting.run_provenance(
            inputs={"index": index_path.as_posix(), "rules_dir": rules_dir.as_posix()}
        ),
    )
    console.out.print(
        f"exclusions audit: {len(rules)} rules over {len(frame)} files "
        f"-> {report_path}"
    )


def main() -> None:
    """Console-script entry point (``l2d``)."""
    app()
