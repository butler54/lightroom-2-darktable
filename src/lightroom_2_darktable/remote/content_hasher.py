#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Node-local content hasher, shipped over SSH and run ON the source node.

Constitution Principle V: content hashing runs where the data lives;
only the small CSV result is repatriated. Self-contained by design —
stdlib only, plus the sibling ``content_hash.py`` parser shipped
alongside this script (or one directory up), so nothing must be
installed on the target node (both donnager and the nas run Python
3.13+). Uses the SAME parser as the local ``l2d content-hash`` path,
so identity holds between a local file and its remote copy with
rewritten metadata (specs/002 FR-011).

Reads the node's own CSV index (the ``relevant_files.csv`` shape the
shipped indexer writes), skips rows already matched by SHA-256 (their
identity is the SHA match — never re-hashed), and writes a CSV
(``path``, ``content_hash``, ``status``) for the unmatched image/raw
remainder. Movies keep their SHA-256 byte hash and are skipped, like
the local ``content_index`` engine's ``not-needed`` status.

Usage: python3 content_hasher.py <index.csv> <matched-shas.txt> <output.csv>
"""

import csv
import importlib
import os
import sys
from typing import Any

# usage: python3 content_hasher.py <index.csv> <matched-shas.txt> <output.csv>
EXPECTED_ARGV = 4
# The relevant_files.csv columns this driver dereferences.
REQUIRED_COLUMNS = ("paths", "extensions", "sha")
# Extension taxonomy (owner scope directive 2027-01-02): only images and
# raws get a metadata-stripped content hash; movies keep their byte sha.
IMAGE_EXTENSIONS = {
    "jpg",
    "jpeg",
    "tif",
    "tiff",
    "png",
    "heic",
    "bmp",
    "gif",
    "hdr",
    "psd",
}
RAW_EXTENSIONS = {"cr2", "arw", "dng"}
STATUS_COMPUTED = "computed"
STATUS_ERROR = "error"


def _load_parser() -> Any:
    """Import the shipped ``content_hash`` parser sitting next to this script.

    The parser is scp'd to the same remote directory as this script; in
    the repository it lives one directory up. Dynamic import keeps the
    pair usable wherever both files are dropped (the node has no
    installed package).

    Returns:
        The ``content_hash`` module.

    Exits:
        2 when ``content_hash.py`` cannot be found next to (or one
        directory above) this script.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (here, os.path.join(here, os.pardir)):
        if os.path.isfile(os.path.join(candidate, "content_hash.py")):
            sys.path.insert(0, os.path.abspath(candidate))
            break
    else:
        sys.stderr.write("content_hash.py not found next to content_hasher.py\n")
        sys.exit(2)
    return importlib.import_module("content_hash")


content_hash: Any = _load_parser()


def load_matched_shas(path):
    """Read the matched SHA-256 set, one hex digest per line.

    Args:
        path: Path to the matched-shas text file.

    Returns:
        Set of non-empty stripped digests.

    Exits:
        2 when the file cannot be read.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            return {line.strip() for line in handle if line.strip()}
    except OSError as error:
        sys.stderr.write(f"cannot read matched shas {path}: {error}\n")
        sys.exit(2)


def main(argv):
    """Hash the node's unmatched image/raw remainder into a CSV.

    Args:
        argv: Command line arguments; argv[1] is the node's CSV index,
            argv[2] the matched-shas file, argv[3] the output CSV.

    Returns:
        Process exit code (0 success, 2 usage error, 3 hash errors).
    """
    if len(argv) != EXPECTED_ARGV:
        sys.stderr.write(
            "usage: python3 content_hasher.py <index.csv> <matched-shas.txt> <output.csv>\n"
        )
        return 2
    index_path, matched_path, out_path = argv[1], argv[2], argv[3]
    if not os.path.isfile(index_path):
        sys.stderr.write(f"index {index_path} is not a file\n")
        return 2
    matched = load_matched_shas(matched_path)

    errors = 0
    written = 0
    with open(out_path, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["path", "content_hash", "status"])
        with open(index_path, newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            missing = [
                column
                for column in REQUIRED_COLUMNS
                if column not in (reader.fieldnames or [])
            ]
            if missing:
                sys.stderr.write(
                    f"index {index_path} is missing required columns: {missing} "
                    f"(expected at least {list(REQUIRED_COLUMNS)})\n"
                )
                return 2
            for row in reader:
                path = (row.get("paths") or "").strip()
                extension = (row.get("extensions") or "").lstrip(".").lower()
                if (
                    extension not in IMAGE_EXTENSIONS
                    and extension not in RAW_EXTENSIONS
                ):
                    continue  # movies keep their byte sha; other classes are out of scope
                sha = (row.get("sha") or "").strip()
                if sha and sha in matched:
                    continue  # already matched by SHA-256: reused, never re-hashed
                try:
                    digest = content_hash.content_hash_file(path)
                    status = STATUS_COMPUTED
                except content_hash.ContentHashError as error:
                    # unreadable or damaged container: hash-error (bucket 7)
                    digest = ""
                    status = STATUS_ERROR
                    errors += 1
                    sys.stderr.write(
                        f"l2d-content-hasher: hash error for {path}: {error}\n"
                    )
                writer.writerow([path, digest, status])
                written += 1
                # Progress on stderr: a large node-local run must be auditable.
                if written % 5000 == 0:
                    sys.stderr.write(f"l2d-content-hasher: hashed {written} files\n")
    sys.stderr.write(
        f"l2d-content-hasher: done, {written} rows hashed, {errors} errors\n"
    )
    if errors:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
