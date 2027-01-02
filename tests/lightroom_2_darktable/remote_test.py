# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the node-local remote indexer (tasks.md T024, US3)."""

from __future__ import annotations

import ast
import csv
import hashlib
import pathlib
import struct
import subprocess
import sys

from lightroom_2_darktable import content_hash as ch

INDEXER = (
    pathlib.Path(__file__).parent.parent.parent
    / "src"
    / "lightroom_2_darktable"
    / "remote"
    / "indexer.py"
)

HASHER = (
    pathlib.Path(__file__).parent.parent.parent
    / "src"
    / "lightroom_2_darktable"
    / "remote"
    / "content_hasher.py"
)

PARSER = (
    pathlib.Path(__file__).parent.parent.parent
    / "src"
    / "lightroom_2_darktable"
    / "content_hash.py"
)

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "content"


def test_indexer_imports_stdlib_only() -> None:
    """Constitution Principle V: the shipped tool must be self-contained."""
    tree = ast.parse(INDEXER.read_text())
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert modules, "indexer should import something"
    non_stdlib = modules - set(sys.stdlib_module_names)
    assert not non_stdlib, f"non-stdlib imports: {non_stdlib}"


def test_shipped_scripts_are_compilable_utf8_sources() -> None:
    """Issue #102: indexer + hasher are valid UTF-8 Python sources.

    The scripts are shipped as opaque files over scp, so a syntax error
    would only surface ON the node after the run started; compiling them
    here catches it before anything is shipped.
    """
    for path in (INDEXER, HASHER):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_indexer_runs_on_fixture_tree(tree, tree_hashes) -> None:
    out_csv = tree.parent / "remote-index.csv"
    subprocess.run(
        [sys.executable, "-S", str(INDEXER), str(tree), str(out_csv)],
        check=True,
        timeout=60,
    )
    with out_csv.open(encoding="utf-8") as handle:
        rows = {row["paths"]: row for row in csv.DictReader(handle)}

    img_a = rows[str(tree / "2020" / "img_a.jpg")]
    assert img_a["sha"] == tree_hashes["2020/img_a.jpg"]
    assert img_a["extensions"] == "jpg"
    assert img_a["file_name"] == "img_a.jpg"
    assert img_a["directory"] == str(tree / "2020")
    # only relevant extensions are emitted
    assert str(tree / "2020" / "img_a.xmp") in rows
    # walk covers nested dirs
    assert str(tree / "2020" / "copy" / "img_a_copy.jpg") in rows


def test_indexer_skips_lightroom_internal_stores(tree) -> None:
    """T051 parity: .lrdata stores are pruned by the node-local indexer
    too (owner clarification: previews on all systems)."""
    store = tree / "catalog Smart Previews.lrdata" / "0"
    store.mkdir(parents=True)
    (store / "PREVIEW.dng").write_text("fake preview dng")
    out_csv = tree.parent / "remote-index-lrdata.csv"
    try:
        subprocess.run(
            [sys.executable, "-S", str(INDEXER), str(tree), str(out_csv)],
            check=True,
            timeout=60,
        )
    finally:
        (store / "PREVIEW.dng").unlink()
        store.rmdir()
        (tree / "catalog Smart Previews.lrdata").rmdir()
    with out_csv.open(encoding="utf-8") as handle:
        paths = [row["paths"] for row in csv.DictReader(handle)]
    assert not any("lrdata" in p for p in paths)
    # real files beside the store are still indexed
    assert str(tree / "2020" / "img_a.jpg") in paths


# --- node-local content hasher (issue #89, FR-011) ---


def test_content_hasher_shipped_pair_is_stdlib_only() -> None:
    """Constitution Principle V: hasher + parser are self-contained."""
    modules: set[str] = set()
    for path in (HASHER, PARSER):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.split(".")[0])
    assert modules, "shipped pair should import something"
    non_stdlib = modules - set(sys.stdlib_module_names)
    assert not non_stdlib, f"non-stdlib imports: {non_stdlib}"


def _with_exif(data: bytes) -> bytes:
    """Inject a minimal EXIF APP1 segment after SOI (metadata-only rewrite).

    Args:
        data: Complete JPEG bytes.

    Returns:
        The JPEG with an EXIF segment spliced in after SOI.
    """
    tiff = (
        b"II\x2a\x00"
        + struct.pack("<I", 8)
        + struct.pack("<H", 0)
        + struct.pack("<I", 0)
    )
    payload = b"Exif\x00\x00" + tiff
    segment = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    return data[:2] + segment + data[2:]


def _node_csv(path: pathlib.Path, rows: list[tuple[str, str, str]]) -> pathlib.Path:
    """Write a node-side relevant_files.csv index.

    Args:
        path: Destination CSV path.
        rows: Tuples of (paths, extensions, sha).

    Returns:
        The written path.
    """
    lines = [",paths,extensions,file_name,directory,sha"]
    for file_path, extension, sha in rows:
        entry = pathlib.Path(file_path)
        lines.append(
            f",{file_path},{extension},{entry.name},{entry.parent.as_posix()},{sha}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_content_hasher_hashes_only_unmatched_remainder(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #89: matched rows are skipped; the SAME parser is used.

    The shipped driver's hash for a metadata-rewritten remote copy is
    identical to the local parser's hash for the pristine file —
    identity holds across the wire (FR-011).
    """
    base_bytes = (FIXTURES / "base.jpg").read_bytes()
    kept = tmp_path / "kept.jpg"
    kept.write_bytes(base_bytes)
    rewritten = tmp_path / "rewritten.jpg"
    rewritten.write_bytes(_with_exif(base_bytes))
    broken = tmp_path / "broken.jpg"
    broken.write_text("this is not a jpeg")

    kept_sha = hashlib.sha256(base_bytes).hexdigest()
    index = _node_csv(
        tmp_path / "node-index.csv",
        [
            (kept.as_posix(), "jpg", kept_sha),
            (rewritten.as_posix(), "jpg", "bb" * 32),
            (broken.as_posix(), "jpg", "cc" * 32),
            # movies keep their byte sha: skipped, never content-hashed
            ((tmp_path / "video.mov").as_posix(), "mov", "dd" * 32),
        ],
    )
    matched = tmp_path / "matched.txt"
    matched.write_text(f"{kept_sha}\n\n", encoding="utf-8")
    out_csv = tmp_path / "content-hashes.csv"

    proc = subprocess.run(
        [sys.executable, "-S", str(HASHER), str(index), str(matched), str(out_csv)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    # the damaged container completed the run with a hash-error row
    assert proc.returncode == 3, proc.stderr
    with out_csv.open(encoding="utf-8") as handle:
        rows = {row["path"]: row for row in csv.DictReader(handle)}

    # the SHA-matched row was never re-hashed
    assert kept.as_posix() not in rows
    # movies keep their byte-sha identity
    assert (tmp_path / "video.mov").as_posix() not in rows
    # identity equal between the local file and its remote copy with
    # rewritten metadata: same parser, same digest
    assert rows[rewritten.as_posix()]["status"] == "computed"
    assert rows[rewritten.as_posix()]["content_hash"] == ch.content_hash_file(kept)
    # the damaged container is a recorded hash-error, not a crash
    assert rows[broken.as_posix()]["status"] == "error"
    assert rows[broken.as_posix()]["content_hash"] == ""


def test_content_hasher_runs_from_shipped_layout(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #102: the shipped basenames work without the source tree.

    ``remote/content_hasher.py`` finds its parser one directory up when
    run from the repository, which masks a bad shipped layout. Reproduce
    the production per-run directory with literal
    ``content_hasher.py``/``content_hash.py`` basenames and execute the
    hasher there in isolation.
    """
    shipped_dir = tmp_path / "l2d-content-hash-run"
    shipped_dir.mkdir()
    hasher = shipped_dir / "content_hasher.py"
    parser = shipped_dir / "content_hash.py"
    hasher.write_bytes(HASHER.read_bytes())
    parser.write_bytes(PARSER.read_bytes())

    image = tmp_path / "image.jpg"
    image.write_bytes((FIXTURES / "base.jpg").read_bytes())
    index = _node_csv(
        tmp_path / "node-index.csv",
        [(image.as_posix(), "jpg", "00" * 32)],
    )
    matched = tmp_path / "matched.txt"
    matched.write_text("", encoding="utf-8")
    out_csv = tmp_path / "content-hashes.csv"

    proc = subprocess.run(
        [sys.executable, "-S", str(hasher), str(index), str(matched), str(out_csv)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    with out_csv.open(encoding="utf-8") as handle:
        rows = {row["path"]: row for row in csv.DictReader(handle)}
    assert rows[image.as_posix()]["status"] == "computed"
    assert rows[image.as_posix()]["content_hash"] == ch.content_hash_file(image)


def test_content_hasher_bad_inputs_exit_2(tmp_path: pathlib.Path) -> None:
    """Issue #89: usage errors and missing inputs exit 2."""
    missing = tmp_path / "missing.csv"
    proc = subprocess.run(
        [sys.executable, "-S", str(HASHER), str(missing), "x", "y"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 2

    index = _node_csv(tmp_path / "node-index.csv", [])
    matched = tmp_path / "matched.txt"
    matched.write_text("", encoding="utf-8")
    out_csv = tmp_path / "out.csv"
    proc = subprocess.run(
        [sys.executable, str(HASHER), str(index)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 2
    assert "usage:" in proc.stderr

    wrong_shape = tmp_path / "wrong.csv"
    wrong_shape.write_text("a,b\n1,2\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-S",
            str(HASHER),
            str(wrong_shape),
            str(matched),
            str(out_csv),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 2
    assert "missing required columns" in proc.stderr
