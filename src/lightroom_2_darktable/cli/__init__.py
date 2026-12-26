# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""The ``l2d`` command-line interface (contracts/cli.md).

Global invariants: read-only against all inputs; the only writes go to the
XDG data dir; the nas is never contacted by default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import typer

from lightroom_2_darktable import console, constants, outputs, scanner

if TYPE_CHECKING:
    import pathlib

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


def main() -> None:
    """Console-script entry point (``l2d``)."""
    app()
