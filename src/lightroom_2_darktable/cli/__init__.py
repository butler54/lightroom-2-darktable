# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""The ``l2d`` command-line interface (contracts/cli.md).

Global invariants: read-only against all inputs; the only writes go to the
XDG data dir; the nas is never contacted by default.
"""

from __future__ import annotations

import pathlib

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

    scanned = len(frame)
    hashed = int(frame["sha256"].notna().sum())
    errors = int((frame["readable"] == False).sum())  # noqa: E712
    non_relevant = int((~frame["extension"].isin(constants.RELEVANT_EXTENSIONS)).sum())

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

    local_index = pd.read_parquet(index_path)
    images = catalog.load_images(catalog_path)
    nas = nas_index.load_nas_index(nas_path)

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

    local_index = pd.read_parquet(index_path)
    nas = nas_index.load_nas_index(nas_path)
    # Catalog context is read-only; a missing catalog degrades to nulls.
    images = (
        catalog.load_images(constants.CATALOG_PATH)
        if constants.CATALOG_PATH.exists()
        else pd.DataFrame(columns=["full_path", "in_collection", "pick"])
    )

    result = replication.replication(nas, local_index, images)
    counts = replication.summarize(result)

    run = outputs.new_run_dir(output_dir)
    table_path = outputs.write_table(result, "replication", run)
    outputs.write_manifest(
        run,
        inputs={"index": index_path.as_posix(), "nas_index": nas_path.as_posix()},
        row_counts={"replication": len(result)},
        error_count=0,
    )
    relevant = counts["replicated"] + counts["missing-locally"]
    summary = (
        f"replicate: {len(result)} nas entries\n"
        f"  replicated: {counts['replicated']}\n"
        f"  missing-locally: {counts['missing-locally']}"
        f" (of which expected-discarded: {counts['expected-discarded-missing']})\n"
        f"  not-relevant: {counts['not-relevant']}\n"
        f"  reconciliation: replicated + missing-locally = {relevant} relevant entries\n"
        f"  table: {table_path}"
    )
    outputs.write_summary(summary, run)
    console.out.print(summary)


def main() -> None:
    """Console-script entry point (``l2d``)."""
    app()
