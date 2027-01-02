#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Node-local indexer, shipped over SSH and run ON the source node.

Constitution Principle V: measurement runs where the data lives; only the
small CSV result is repatriated. Self-contained by design — stdlib only so
nothing must be installed on the target node (both donnager and the nas
run Python 3.13+). Emits the same schema as the donnager-era
``relevant_files.csv`` (paths, extensions, file_name, directory, sha).

Usage: python3 indexer.py <root> <output.csv>
"""

import csv
import hashlib
import os
import sys

HASH_CHUNK = 1024 * 1024
# usage: python3 indexer.py <root> <output.csv>
EXPECTED_ARGV = 3
# Lightroom internal stores: preview/index data, never real images
# (owner clarification 2027-01-01). Their contents are skipped.
LRDATA_SUFFIXES = (".lrdata", ".lrcat-data")
RELEVANT_EXTENSIONS = {
    "jpg", "tif", "tiff", "png", "heic", "bmp", "gif", "jpeg", "hdr",
    "cr2", "arw", "dng",
    "pano", "xmp", "psd", "ai",
    "mov", "m4v", "avi",
    "zip",
}


def hash_file(path):
    """Return the sha256 hex digest of a file, or None when unreadable.

    Args:
        path: Absolute file path.

    Returns:
        Hex digest string, or None on an OSError.
    """
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(HASH_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def main(argv):
    """Index every relevant file under root into a CSV.

    Args:
        argv: Command line arguments; argv[1] is the root, argv[2] the
            output CSV path.

    Returns:
        Process exit code (0 success, 2 usage error, 3 unreadable files).
    """
    if len(argv) != EXPECTED_ARGV:
        sys.stderr.write("usage: python3 indexer.py <root> <output.csv>\n")
        return 2
    root, out_path = argv[1], argv[2]
    if not os.path.isdir(root):
        sys.stderr.write(f"root {root} is not a directory\n")
        return 2

    errors = 0
    written = 0
    with open(out_path, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["", "paths", "extensions", "file_name", "directory", "sha"])
        for dirpath, dirnames, filenames in os.walk(root):
            # T051 parity: prune Lightroom internal stores (previews).
            internal = [name for name in dirnames if name.endswith(LRDATA_SUFFIXES)]
            dirnames[:] = [name for name in dirnames if name not in internal]
            for filename in sorted(filenames):
                path = os.path.join(dirpath, filename)
                extension = os.path.splitext(filename)[1].lstrip(".").lower()
                if extension not in RELEVANT_EXTENSIONS:
                    continue
                sha = hash_file(path)
                if sha is None:
                    errors += 1
                    sha = ""
                writer.writerow(
                    [
                        "",
                        path,
                        extension,
                        filename,
                        dirpath,
                        sha,
                    ]
                )
                written += 1
                # Progress on stderr: a multi-hour node scan must be auditable.
                if written % 5000 == 0:
                    sys.stderr.write(f"l2d-indexer: hashed {written} files\n")
    sys.stderr.write(f"l2d-indexer: done, {written} files, {errors} errors\n")
    if errors:
        sys.stderr.write(f"{errors} files were unreadable\n")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
