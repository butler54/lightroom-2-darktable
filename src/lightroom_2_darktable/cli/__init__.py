# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""The ``l2d`` command-line interface (contracts/cli.md).

Global invariants: read-only against all inputs; the only writes go to the
XDG data dir; the nas is never contacted by default.
"""

from __future__ import annotations

import pathlib
import sqlite3
import subprocess

import pandas as pd
import typer

from lightroom_2_darktable import (
    catalog,
    console,
    constants,
    nas_index,
    outputs,
    replication,
    scanner,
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


def _require_index_columns(
    frame: pd.DataFrame, index_path: pathlib.Path
) -> None:
    """Exit 2 when a local index parquet lacks required columns (T045).

    Args:
        frame: The freshly read local index.
        index_path: Its path, for the error message.

    Raises:
        typer.Exit: Exit code 2 with a clear message.
    """
    missing = [
        column for column in _REQUIRED_INDEX_COLUMNS if column not in frame.columns
    ]
    if missing:
        console.err.print(
            f"[red]index {index_path} is missing required columns: {missing}[/red]"
        )
        raise typer.Exit(code=2)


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
    indexer_local = pathlib.Path(__file__).parent / "remote" / "indexer.py"
    run = outputs.new_run_dir(output_dir)
    # These /tmp paths live on the REMOTE node, not locally (S108 false
    # positive); the run-scoped names avoid collisions.
    remote_script = f"/tmp/l2d-indexer-{run.name}.py"  # noqa: S108
    remote_csv = f"/tmp/l2d-index-{run.name}.csv"  # noqa: S108
    local_csv = run / "remote-index.csv"

    def run_ssh(args: list[str], desc: str, *, allow_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(args, capture_output=True, text=True, check=False)
        if proc.returncode not in allow_codes or "Traceback" in proc.stderr:
            console.err.print(
                f"[red]{desc} failed (completed remote artifacts may remain"
                f" on {host}):[/red] {proc.stderr.strip()}"
            )
            raise typer.Exit(code=2)
        return proc

    console.out.print(f"shipping indexer to {host}...")
    run_ssh(
        ["scp", "-q", indexer_local.as_posix(), f"{host}:{remote_script}"],
        "scp indexer",
    )
    console.out.print(f"running indexer on {host} against {root}...")
    # Remote exit 3 = completed with unreadable files; the CSV is complete
    # (error rows included), so a multi-hour node-local index is NOT
    # discarded (T042, contracts/cli.md exit codes).
    remote_partial_exit = 3
    remote = run_ssh(
        ["ssh", host, "python3", remote_script, root, remote_csv],
        "remote indexing",
        allow_codes=(0, remote_partial_exit),
    )
    remote_errors = remote.returncode == remote_partial_exit
    if remote_errors:
        console.err.print(f"[yellow]remote indexer:[/yellow] {remote.stderr.strip()}")
    console.out.print("repatriating index...")
    run_ssh(
        ["scp", "-q", f"{host}:{remote_csv}", local_csv.as_posix()],
        "scp index back",
    )
    run_ssh(["ssh", host, "rm", remote_script, remote_csv], "remote cleanup")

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


def main() -> None:
    """Console-script entry point (``l2d``)."""
    app()
