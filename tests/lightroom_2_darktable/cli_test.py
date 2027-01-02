# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""CLI contract tests: exit codes per contracts/cli.md (tasks.md T033)."""

from __future__ import annotations

import hashlib
import json
import pathlib
from collections import Counter

import pandas as pd
import pytest
from typer.testing import CliRunner

from lightroom_2_darktable import bucket23, cli, content_hash
from lightroom_2_darktable import outputs as outputs_mod

runner = CliRunner()

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _fake_index(tmp_path: pathlib.Path) -> pathlib.Path:
    run = outputs_mod.new_run_dir(tmp_path)
    path = run / "file_index.parquet"
    pd.DataFrame(
        {
            "path": [],
            "sha256": [],
            "extension": [],
            "extension_class": [],
            "source": [],
            "display_hint_path": [],
        }
    ).to_parquet(path)
    return path


def _wrong_shape_parquet(tmp_path: pathlib.Path, columns: list[str]) -> pathlib.Path:
    """A schema-valid parquet missing required FileRecord columns (T045).

    Args:
        tmp_path: Directory to write into.
        columns: The columns the malformed parquet carries.

    Returns:
        Path of the written parquet file.
    """
    run = outputs_mod.new_run_dir(tmp_path)
    path = run / "wrong-shape.parquet"
    pd.DataFrame({column: [] for column in columns}).to_parquet(path)
    return path


def test_qualify_missing_index_exits_2(tmp_path: pathlib.Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    result = runner.invoke(
        cli.app,
        ["qualify", "--index", str(empty_dir / "nope.parquet"), "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2


def test_qualify_missing_catalog_exits_2(tmp_path: pathlib.Path) -> None:
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(tmp_path / "missing.lrcat"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_missing_nas_index_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(tmp_path / "no-nas.csv"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_replicate_missing_catalog_exits_2(tmp_path: pathlib.Path) -> None:
    # contracts/cli.md: a missing catalog is a bad input (exit 2), not a
    # silent degradation to an all-null scorecard (T033)
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--nas-index-path",
            str(nas),
            "--catalog-path",
            str(tmp_path / "missing.lrcat"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_corrupt_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    # T037: a corrupt-but-present parquet index exits 2 with a clear
    # message, not a raw pyarrow traceback (exit 1).
    corrupt = tmp_path / "corrupt.parquet"
    corrupt.write_text("this is not a parquet file")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(corrupt),
            "--catalog-path",
            str(lrcat),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T037 (issue #30): the boundary must print the clear message too.
    assert "cannot read index" in result.output


def test_qualify_corrupt_catalog_exits_2(
    tmp_path: pathlib.Path, schema_valid_index: pathlib.Path
) -> None:
    # T037: a corrupt-but-present catalog exits 2, not a sqlite traceback.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt.lrcat"
    corrupt.write_text("this is not a sqlite database")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(corrupt),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T037 (issue #30): the boundary must print the clear message too.
    assert "cannot read catalog" in result.output


def test_qualify_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path,
    lrcat: pathlib.Path,
    schema_valid_index: pathlib.Path,
) -> None:
    # T039: a corrupt-but-present nas CSV exits 2, not a pandas traceback.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt-nas.csv"
    corrupt.write_text("paths;extensions;;broken;;columns;;\x00\x01")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(corrupt),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T039 (issue #30): assert the message, not just the exit code.
    assert "cannot read nas index" in result.output


def test_replicate_corrupt_nas_index_exits_2(
    tmp_path: pathlib.Path,
    lrcat: pathlib.Path,
    schema_valid_index: pathlib.Path,
) -> None:
    # T039: same boundary for replicate, with a parquet-flavored input.
    index = schema_valid_index
    corrupt = tmp_path / "corrupt-nas.parquet"
    corrupt.write_text("this is not a parquet file")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--nas-index-path",
            str(corrupt),
            "--catalog-path",
            str(lrcat),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    # T039 (issue #30): assert the message, not just the exit code.
    assert "cannot read nas index" in result.output


def test_scan_happy_path_writes_run(tree, tmp_path: pathlib.Path) -> None:
    """T041: scan exit 0, outputs written, manifest + summary correct."""
    result = runner.invoke(
        cli.app, ["scan", "--root", str(tree), "--output-dir", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    run = runs[-1]
    assert (run / "file_index.parquet").exists()
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["tool_version"]
    assert manifest["row_counts"]["file_index"] == len(
        list(tree.rglob("*"))
    ) - len([p for p in tree.rglob("*") if p.is_dir()])
    summary = (run / "summary.txt").read_text()
    assert "== scanned" in summary


def test_scan_missing_root_exits_2(tmp_path: pathlib.Path) -> None:
    """T041: an unmounted root is a bad input (exit 2)."""
    result = runner.invoke(
        cli.app,
        ["scan", "--root", str(tmp_path / "not-mounted"), "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2


def test_scan_unreadable_file_exits_3_after_outputs(tree, tmp_path: pathlib.Path) -> None:
    """T041: unreadable files exit 3 but outputs are still written."""
    locked = tree / "2020" / "img_a.jpg"
    locked.chmod(0o000)
    try:
        result = runner.invoke(
            cli.app, ["scan", "--root", str(tree), "--output-dir", str(tmp_path)]
        )
    finally:
        locked.chmod(0o644)
    assert result.exit_code == 3, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    run = runs[-1]
    assert (run / "file_index.parquet").exists()
    assert (run / "summary.txt").exists()
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["error_count"] == 1


def test_qualify_wrong_shape_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    """T045: a parquet missing required columns exits 2, not a KeyError."""
    index = _wrong_shape_parquet(tmp_path, ["path"])
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_four_column_index_still_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T046: the four T045-validated columns are not enough — duplicates
    also dereferences source and display_hint_path."""
    index = _wrong_shape_parquet(
        tmp_path, ["path", "sha256", "extension", "extension_class"]
    )
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "source" in result.output


def test_replicate_wrong_shape_index_exits_2(tmp_path: pathlib.Path, lrcat: pathlib.Path) -> None:
    """T045: same boundary for replicate (needs sha256 among others)."""
    index = _wrong_shape_parquet(tmp_path, ["path", "extension"])
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_qualify_wrong_shape_nas_parquet_exits_2(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T045: the nas parquet branch enforces the relevant_files schema."""
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.parquet"
    pd.DataFrame({"paths": [], "sha": []}).to_parquet(nas)
    result = runner.invoke(
        cli.app,
        [
            "qualify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_replicate_summary_counts_unreadable_at_source(
    tmp_path: pathlib.Path, lrcat: pathlib.Path
) -> None:
    """T047: the replicate summary surfaces the unreadable-at-source count."""
    index = _fake_index(tmp_path)
    nas = tmp_path / "nas.csv"
    nas.write_text(",paths,extensions,file_name,directory,sha\n3,/mnt/photos/x.jpg,jpg,x.jpg,/mnt/photos,\n")
    result = runner.invoke(
        cli.app,
        [
            "replicate",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    runs = sorted((tmp_path / "runs").iterdir())
    summary = (runs[-1] / "summary.txt").read_text()
    assert "unreadable at source: 1" in summary
    # T049: the machine-readable provenance carries the same count
    manifest = json.loads((runs[-1] / "manifest.json").read_text())
    assert manifest["error_count"] == 1


# --- Feature 002 command wiring (issue #82; tasks.md T011/T013/T019/T024/T027) ---

# Owner-approved vs draft bucket-2/3 rule fixtures (data-model.md
# Bucket23Rule). The approved default sends unmatched on-disk
# non-catalog files to bucket 3, exercising the approval gate.
APPROVED_BUCKET23_YAML = """\
version: 1
approved_by: chris@thebutlers.me
provenance:
  fixture: tests/lightroom_2_darktable/cli_test.py
export_rules:
  - id: exports-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/exports
import_rules: []
default: bucket3
"""

DRAFT_BUCKET23_YAML = """\
version: 1
approved_by: null
provenance:
  fixture: tests/lightroom_2_darktable/cli_test.py
export_rules:
  - id: exports-dir
    matcher:
      path_prefixes:
        - /Volumes/photos-new/exports
import_rules: []
default: bucket3
"""

EXCLUSION_RULES_YAML = """\
version: 1
provenance:
  fixture: tests/lightroom_2_darktable/cli_test.py
rules:
  - id: excluded-dirs
    source: tests/lightroom_2_darktable/cli_test.py (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/bron-old
    enabled: true
  - id: legacy-chris-old
    source: tests/lightroom_2_darktable/cli_test.py (fixture)
    matcher:
      path_prefixes:
        - /mnt/photos/chris-old
    enabled: false
"""

# Minimal-but-valid non-rule config documents (issue #93): a normal
# ``config/`` directory holds these alongside the rules file, and the
# strict directory loader would reject them as rule documents.
TAXONOMY_YAML = """\
version: 1
provenance:
  fixture: tests/lightroom_2_darktable/cli_test.py
extension_classes:
  image: [jpg, jpeg]
  raw: [arw, cr2]
  movie: [mov]
  metadata: [xmp]
out_of_scope: []
lightroom_internal:
  store_suffixes: [.lrdata]
"""

PATH_MAPPINGS_YAML = """\
version: 1
provenance:
  fixture: tests/lightroom_2_darktable/cli_test.py
mappings:
  /mnt/photos: /Volumes/photos-new
"""


def _write_config_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """Write a normal feature-002 ``config/`` directory (issue #93).

    Holds the exclusion rules file plus the non-rule documents
    (taxonomy, path-mappings) and a draft bucket-2/3 rule, matching a
    repo config after ``l2d bucket23 propose``.

    Args:
        tmp_path: pytest tmp_path fixture root (the config dir is
            ``<tmp_path>/config``).

    Returns:
        The config directory path.
    """
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "exclusions.yaml").write_text(EXCLUSION_RULES_YAML)
    (config / "taxonomy.yaml").write_text(TAXONOMY_YAML)
    (config / "path-mappings.yaml").write_text(PATH_MAPPINGS_YAML)
    (config / "bucket23.yaml").write_text(DRAFT_BUCKET23_YAML)
    return config


def _record(
    path: str,
    extension_class: str,
    *,
    sha256: str = "",
    extension: str = "jpg",
    source: str = "local",
) -> dict[str, object]:
    """Build one FileRecord-shaped row.

    Args:
        path: Path as seen at the source node.
        extension_class: The taxonomy class of the row.
        sha256: Byte hash, when known.
        extension: Lowercased file extension.
        source: Which population the row came from.

    Returns:
        A row mapping with the FileRecord columns.
    """
    return {
        "path": path,
        "sha256": sha256,
        "extension": extension,
        "extension_class": extension_class,
        "source": source,
        "display_hint_path": None,
    }


def _index_parquet(path: pathlib.Path, rows: list[dict[str, object]]) -> pathlib.Path:
    """Write a FileRecord parquet index.

    Args:
        path: Destination parquet path.
        rows: FileRecord rows.

    Returns:
        The written path.
    """
    frame = pd.DataFrame(
        rows,
        columns=[
            "path",
            "sha256",
            "extension",
            "extension_class",
            "source",
            "display_hint_path",
        ],
    )
    frame.to_parquet(path)
    return path


def _compare_parquet(path: pathlib.Path, shas: list[str]) -> pathlib.Path:
    """Write a compare-index parquet holding matched sha256 digests.

    Args:
        path: Destination parquet path.
        shas: Matched SHA-256 digests (the union set across indexes).

    Returns:
        The written path.
    """
    pd.DataFrame({"sha256": shas}).to_parquet(path)
    return path


def _nas_csv(
    path: pathlib.Path, rows: list[tuple[str, str, str, str, str]]
) -> pathlib.Path:
    """Write a nas index CSV (relevant_files.csv shape).

    Args:
        path: Destination CSV path.
        rows: Tuples of (paths, extensions, file_name, directory, sha).

    Returns:
        The written path.
    """
    lines = [",paths,extensions,file_name,directory,sha"]
    lines.extend("," + ",".join(row) for row in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _rules_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """Write the fixture exclusion rules into a temp config directory.

    Args:
        tmp_path: pytest tmp_path fixture root.

    Returns:
        The rules directory path.
    """
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir(exist_ok=True)
    (rules_dir / "exclusions.yaml").write_text(EXCLUSION_RULES_YAML)
    return rules_dir


def _classify_inputs(
    tmp_path: pathlib.Path, tree: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Build classify inputs over the fixture tree.

    Args:
        tmp_path: pytest tmp_path fixture root.
        tree: The copied fixture tree.

    Returns:
        The (index, nas index, rules dir) paths.
    """
    index = _index_parquet(
        tmp_path / "index.parquet",
        [
            _record(f"{tree.as_posix()}/2020/img_a.jpg", "image"),
            _record(f"{tree.as_posix()}/2020/img_b.jpg", "image"),
            _record(f"{tree.as_posix()}/2020/raw.cr2", "raw", extension="cr2"),
            _record(f"{tree.as_posix()}/2020/extra.jpg", "image"),
        ],
    )
    nas = _nas_csv(
        tmp_path / "nas.csv",
        [
            (
                "/mnt/photos/2020/img_missing.jpg",
                "jpg",
                "img_missing.jpg",
                "/mnt/photos/2020",
                "ff" * 32,
            )
        ],
    )
    return index, nas, _rules_dir(tmp_path)


def _latest_run(tmp_path: pathlib.Path) -> pathlib.Path:
    """Return the newest run directory under the test output root.

    Args:
        tmp_path: pytest tmp_path fixture root.

    Returns:
        The latest run directory.
    """
    return max((tmp_path / "runs").iterdir())


def _oneline(text: str) -> str:
    """Collapse rich console line-wrapping for message assertions.

    Rich wraps long diagnostics at the console width, so multi-word
    fragments can span lines; collapsing whitespace makes the message
    asserts wrap-safe.

    Args:
        text: The CliRunner output.

    Returns:
        The text with all whitespace runs collapsed to single spaces.
    """
    return " ".join(text.split())


def test_help_lists_all_commands() -> None:
    """T011: `l2d --help` lists every feature 001 + 002 command."""
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    for name in (
        "scan",
        "qualify",
        "replicate",
        "fetch-remote-index",
        "content-hash",
        "classify",
        "bucket23",
        "primaries",
        "exclusions",
    ):
        assert name in result.output


def test_content_hash_happy_path_writes_run(
    tmp_path: pathlib.Path, tree: pathlib.Path
) -> None:
    """T012/T013: content-hash exits 0; hash-error rows are kept, not fatal."""
    index = _index_parquet(
        tmp_path / "index.parquet",
        [
            # a real JPEG: computed
            _record(f"{FIXTURES.as_posix()}/content/base.jpg", "image"),
            # fixture placeholder: a damaged/unsupported container -> error
            _record(f"{tree.as_posix()}/2020/img_a.jpg", "image"),
            # movies keep their sha256 identity: not-needed
            _record(
                f"{tree.as_posix()}/movies/vid.mov",
                "movie",
                extension="mov",
                sha256="66" * 32,
            ),
            # archives are outside the content universe: null status
            _record(f"{tree.as_posix()}/archives/z.zip", "archive", extension="zip"),
        ],
    )
    compare = _compare_parquet(tmp_path / "compare.parquet", ["ff" * 32])
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    run = _latest_run(tmp_path)
    hashed = pd.read_parquet(run / "content_hash.parquet")
    statuses = dict(
        zip(
            hashed["path"].tolist(),
            hashed["content_hash_status"].tolist(),
        )
    )
    assert statuses[f"{FIXTURES.as_posix()}/content/base.jpg"] == "computed"
    assert statuses[f"{tree.as_posix()}/2020/img_a.jpg"] == "error"
    assert statuses[f"{tree.as_posix()}/movies/vid.mov"] == "not-needed"
    assert statuses[f"{tree.as_posix()}/archives/z.zip"] is None
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["row_counts"]["content_hash"] == 4
    assert manifest["error_count"] == 1


def test_content_hash_missing_index_exits_2(tmp_path: pathlib.Path) -> None:
    """T012: a missing index parquet exits 2."""
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(tmp_path / "nope.parquet"),
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_content_hash_corrupt_index_exits_2(tmp_path: pathlib.Path) -> None:
    """T012: a corrupt-but-present parquet exits 2 with a clear message."""
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    corrupt = tmp_path / "corrupt.parquet"
    corrupt.write_text("this is not a parquet file")
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(corrupt),
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "cannot read index" in _oneline(result.output)


def test_content_hash_wrong_shape_index_exits_2(tmp_path: pathlib.Path) -> None:
    """T012: a parquet missing required FileRecord columns exits 2."""
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    index = _wrong_shape_parquet(tmp_path, ["path"])
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "missing required columns" in _oneline(result.output)


def test_content_hash_bad_source_exits_2(tmp_path: pathlib.Path) -> None:
    """contracts/cli.md: --source must name a known population."""
    index = _fake_index(tmp_path)
    compare = _compare_parquet(tmp_path / "compare.parquet", [])
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(compare),
            "--source",
            "mars",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2


def test_content_hash_compare_index_reuses_matched_rows(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #89: matched rows are reused; only the remainder is computed."""
    base = FIXTURES / "content" / "base.jpg"
    reencoded = FIXTURES / "content" / "reencoded.jpg"
    base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
    index = _index_parquet(
        tmp_path / "index.parquet",
        [
            _record(base.as_posix(), "image", sha256=base_sha),
            _record(reencoded.as_posix(), "image"),
        ],
    )
    # repeatable: the union across both compare indexes matches base.jpg
    compare_a = _compare_parquet(tmp_path / "compare-a.parquet", [base_sha])
    compare_b = _compare_parquet(tmp_path / "compare-b.parquet", ["ee" * 32])
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(compare_a),
            "--compare-index",
            str(compare_b),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    run = _latest_run(tmp_path)
    hashed = pd.read_parquet(run / "content_hash.parquet")
    statuses = dict(
        zip(hashed["path"].tolist(), hashed["content_hash_status"].tolist())
    )
    assert statuses[base.as_posix()] == "reused"
    assert statuses[reencoded.as_posix()] == "computed"
    rows = hashed.set_index("path")
    # reused rows keep a null content hash (the SHA match is identity)
    assert pd.isna(rows.loc[base.as_posix(), "content_hash"])
    assert (
        rows.loc[reencoded.as_posix(), "content_hash"]
        == content_hash.content_hash_file(reencoded)
    )


def test_content_hash_without_compare_index_exits_2(tmp_path: pathlib.Path) -> None:
    """Issue #89: no --compare-index refuses to hash the entire index."""
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        ["content-hash", "--index", str(index), "--output-dir", str(tmp_path)],
    )
    assert result.exit_code == 2
    assert "--compare-index is required" in _oneline(result.output)


def test_content_hash_missing_compare_index_exits_2(tmp_path: pathlib.Path) -> None:
    """Issue #89: a missing compare-index parquet exits 2."""
    index = _fake_index(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(tmp_path / "nope.parquet"),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "does not exist" in _oneline(result.output)


def test_content_hash_compare_index_missing_sha_column_exits_2(
    tmp_path: pathlib.Path,
) -> None:
    """Issue #89: a compare index without a sha256 column exits 2."""
    index = _fake_index(tmp_path)
    compare = tmp_path / "compare.parquet"
    pd.DataFrame({"path": []}).to_parquet(compare)
    result = runner.invoke(
        cli.app,
        [
            "content-hash",
            "--index",
            str(index),
            "--compare-index",
            str(compare),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "sha256" in _oneline(result.output)


def test_classify_happy_path_writes_buckets_and_matrix(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T019: with an approved rule, classify writes buckets + the matrix."""
    monkeypatch.chdir(tmp_path)  # reports/ lands in the test sandbox
    index, nas, rules_dir = _classify_inputs(tmp_path, tree)
    rule = tmp_path / "bucket23.yaml"
    rule.write_text(APPROVED_BUCKET23_YAML)
    result = runner.invoke(
        cli.app,
        [
            "classify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--rules-dir",
            str(rules_dir),
            "--bucket23",
            str(rule),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    run = _latest_run(tmp_path)
    buckets = pd.read_parquet(run / "buckets.parquet")
    counts = Counter(int(bucket) for bucket in buckets["bucket"])
    # 3 cataloged locals (bucket 1); the approved-rule default sends the
    # on-disk non-catalog file to bucket 3; the nas copy of the missing
    # primary is the bucket-4 candidate source; the catalog reference
    # with an unconfirmed remote candidate stays bucket 7 (FR-009).
    assert counts == Counter({1: 3, 3: 1, 4: 1, 7: 1})
    matrix = tmp_path / "reports" / "bucket-matrix.md"
    assert matrix.exists()
    assert "Bucket matrix" in matrix.read_text()


@pytest.mark.parametrize(
    ("rule_text", "message"),
    [
        (DRAFT_BUCKET23_YAML, "not owner-approved"),
        (None, "does not exist"),
    ],
)
def test_classify_fails_closed_without_approved_rule(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    rule_text: str | None,
    message: str,
) -> None:
    """T019/FR-004: a missing or draft rule blocks all classification."""
    index, nas, rules_dir = _classify_inputs(tmp_path, tree)
    rule = tmp_path / "bucket23.yaml"
    if rule_text is not None:
        rule.write_text(rule_text)
    result = runner.invoke(
        cli.app,
        [
            "classify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--rules-dir",
            str(rules_dir),
            "--bucket23",
            str(rule),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert message in _oneline(result.output)
    # fail closed BEFORE any assignment: no run outputs exist
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    ("flag", "replacement", "message"),
    [
        ("--index", "absent.parquet", "no local index found"),
        ("--catalog-path", "missing.lrcat", "does not exist"),
        ("--nas-index-path", "missing.csv", "does not exist"),
    ],
)
def test_classify_missing_inputs_exit_2(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    flag: str,
    replacement: str,
    message: str,
) -> None:
    """T019: missing classify inputs exit 2 with clear messages."""
    index, nas, rules_dir = _classify_inputs(tmp_path, tree)
    rule = tmp_path / "bucket23.yaml"
    rule.write_text(APPROVED_BUCKET23_YAML)
    values = {
        "--index": str(index),
        "--catalog-path": str(lrcat),
        "--nas-index-path": str(nas),
    }
    values[flag] = str(tmp_path / replacement)
    args = ["classify"]
    for name, value in values.items():
        args += [name, value]
    args += [
        "--rules-dir",
        str(rules_dir),
        "--bucket23",
        str(rule),
        "--output-dir",
        str(tmp_path),
    ]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    assert message in _oneline(result.output)


def test_classify_wrong_shape_index_exits_2(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
) -> None:
    """T019: a wrong-shape local index exits 2, not a KeyError."""
    _, nas, rules_dir = _classify_inputs(tmp_path, tree)
    index = _wrong_shape_parquet(tmp_path, ["sha256"])
    rule = tmp_path / "bucket23.yaml"
    rule.write_text(APPROVED_BUCKET23_YAML)
    result = runner.invoke(
        cli.app,
        [
            "classify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--rules-dir",
            str(rules_dir),
            "--bucket23",
            str(rule),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "missing required columns" in _oneline(result.output)


def test_classify_missing_rules_dir_exits_2(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
) -> None:
    """T019: missing declarative exclusion rules are a bad input."""
    index, nas, _ = _classify_inputs(tmp_path, tree)
    rule = tmp_path / "bucket23.yaml"
    rule.write_text(APPROVED_BUCKET23_YAML)
    result = runner.invoke(
        cli.app,
        [
            "classify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--rules-dir",
            str(tmp_path / "no-rules"),
            "--bucket23",
            str(rule),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    assert "cannot read exclusion rules" in _oneline(result.output)


def test_bucket23_propose_writes_draft_and_distribution(
    tmp_path: pathlib.Path, tree: pathlib.Path
) -> None:
    """T019: propose writes an empty draft with approved_by: null plus a report."""
    draft = tmp_path / "bucket23.yaml"
    result = runner.invoke(
        cli.app, ["bucket23", "propose", "--root", str(tree), "--write", str(draft)]
    )
    assert result.exit_code == 0, result.output
    assert "approved_by: null" in draft.read_text()
    rule = bucket23.load_bucket23_rule(draft)
    assert rule.approved_by is None
    assert rule.default == bucket23.DEFAULT_UNKNOWN
    # the draft never pre-empts the owner's export-vs-import call (FR-004,
    # issue #92): it ships empty rules for adjudication from the report
    assert rule.export_rules == ()
    assert rule.import_rules == ()
    report = tmp_path / "bucket23-distribution.md"
    assert report.exists()
    report_text = report.read_text()
    # the report is the evidence: per-directory counts, not proposed rules
    assert "| 2020 |" in report_text
    assert "| 5 | cr2 x1, jpg x4 |" in report_text
    assert "| movies |" in report_text
    assert "| 1 | mov x1 |" in report_text


def test_bucket23_propose_prunes_lightroom_stores(tmp_path: pathlib.Path) -> None:
    """Issue #92: *.lrdata/*.lrcat-data files never enter the inventory."""
    root = tmp_path / "volume"
    camera = root / "camera-originals"
    camera.mkdir(parents=True)
    (camera / "orig.cr2").write_bytes(b"cr2")
    (camera / "img.jpg").write_bytes(b"jpg")
    previews = root / "2026_setup" / "consolidated Smart Previews.lrdata"
    previews.mkdir(parents=True)
    (previews / "smart.dng").write_bytes(b"dng")
    (previews / "nested" / "deep.dng").mkdir(parents=True)
    (previews / "nested" / "deep.dng" / "inner.dng").write_bytes(b"dng")
    catalog_data = root / "2026_setup" / "consolidated.lrcat-data"
    catalog_data.mkdir(parents=True)
    (catalog_data / "internal.dng").write_bytes(b"dng")
    draft = tmp_path / "bucket23.yaml"
    result = runner.invoke(
        cli.app, ["bucket23", "propose", "--root", str(root), "--write", str(draft)]
    )
    assert result.exit_code == 0, result.output
    rule = bucket23.load_bucket23_rule(draft)
    # the camera-originals directory is never classified as an export
    assert rule.export_rules == ()
    assert rule.import_rules == ()
    report = (tmp_path / "bucket23-distribution.md").read_text()
    # only the camera originals are counted; the stores contribute nothing
    assert "| camera-originals |" in report
    assert "| 2 | cr2 x1, jpg x1 |" in report
    assert "consolidated Smart Previews.lrdata" not in report
    assert "consolidated.lrcat-data" not in report
    assert "| 2026_setup |" not in report
    assert "dng" not in report


def test_bucket23_propose_missing_root_exits_2(tmp_path: pathlib.Path) -> None:
    """T019: an unmounted root is a bad input (exit 2)."""
    result = runner.invoke(
        cli.app,
        [
            "bucket23",
            "propose",
            "--root",
            str(tmp_path / "not-mounted"),
            "--write",
            str(tmp_path / "bucket23.yaml"),
        ],
    )
    assert result.exit_code == 2


def test_bucket23_propose_refuses_approved_overwrite(
    tmp_path: pathlib.Path, tree: pathlib.Path
) -> None:
    """T019: propose never clobbers an owner-approved rule."""
    draft = tmp_path / "bucket23.yaml"
    draft.write_text(APPROVED_BUCKET23_YAML)
    before = draft.read_text()
    result = runner.invoke(
        cli.app, ["bucket23", "propose", "--root", str(tree), "--write", str(draft)]
    )
    assert result.exit_code == 2
    assert "refusing to overwrite" in _oneline(result.output)
    assert draft.read_text() == before


def test_bucket23_approve_stamps_approver_and_version(tmp_path: pathlib.Path) -> None:
    """T019: approve stamps approved_by and bumps version (validate_edit)."""
    draft = tmp_path / "bucket23.yaml"
    draft.write_text(DRAFT_BUCKET23_YAML)
    result = runner.invoke(
        cli.app,
        ["bucket23", "approve", "--file", str(draft), "--by", "chris@thebutlers.me"],
    )
    assert result.exit_code == 0, result.output
    rule = bucket23.load_bucket23_rule(draft)
    assert rule.approved_by == "chris@thebutlers.me"
    assert rule.version == 2


def test_bucket23_approve_refuses_already_approved(tmp_path: pathlib.Path) -> None:
    """T019: re-approving an approved rule is refused (exit 2)."""
    rule_file = tmp_path / "bucket23.yaml"
    rule_file.write_text(APPROVED_BUCKET23_YAML)
    result = runner.invoke(
        cli.app, ["bucket23", "approve", "--file", str(rule_file), "--by", "owner"]
    )
    assert result.exit_code == 2
    assert "already approved" in _oneline(result.output)


@pytest.mark.parametrize("content", ["", "not: [valid, yaml"])
def test_bucket23_approve_bad_file_exits_2(tmp_path: pathlib.Path, content: str) -> None:
    """T019: missing/malformed rule files exit 2 at the approve boundary."""
    missing = tmp_path / "missing.yaml"
    result = runner.invoke(
        cli.app, ["bucket23", "approve", "--file", str(missing), "--by", "owner"]
    )
    assert result.exit_code == 2
    malformed = tmp_path / "malformed.yaml"
    malformed.write_text(content)
    result = runner.invoke(
        cli.app, ["bucket23", "approve", "--file", str(malformed), "--by", "owner"]
    )
    assert result.exit_code == 2


def _primaries_setup(
    tmp_path: pathlib.Path, tree: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path, str]:
    """Create a real remote candidate for the catalog-missing primary.

    Args:
        tmp_path: pytest tmp_path fixture root.
        tree: The copied fixture tree.

    Returns:
        The nas CSV path, the candidate source path, and the group's
        catalog full path (the exact copy target).
    """
    source = tmp_path / "remote" / "img_missing.jpg"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"remote candidate bytes")
    nas = _nas_csv(
        tmp_path / "nas.csv",
        [
            (
                source.as_posix(),
                "jpg",
                "img_missing.jpg",
                "/mnt/photos/2020",
                "88" * 32,
            )
        ],
    )
    catalog_path = f"{tree.as_posix()}/2020/img_missing.jpg"
    return nas, source, catalog_path


def _generate_primaries(
    tmp_path: pathlib.Path, lrcat: pathlib.Path, nas: pathlib.Path, state: pathlib.Path
) -> None:
    """Run `l2d primaries` generation and assert it succeeds.

    Args:
        tmp_path: pytest tmp_path fixture root.
        lrcat: The synthetic catalog fixture.
        nas: The nas index CSV.
        state: Where the candidate-group parquet is pinned.
    """
    result = runner.invoke(
        cli.app,
        [
            "primaries",
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--state",
            str(state),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output


def test_primaries_generate_writes_proposed_groups(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
) -> None:
    """T024: primaries groups remote candidates for the missing entry."""
    nas, source, catalog_path = _primaries_setup(tmp_path, tree)
    state = tmp_path / "state.parquet"
    _generate_primaries(tmp_path, lrcat, nas, state)
    groups = pd.read_parquet(state)
    assert len(groups) == 1  # only img_missing.jpg is absent on disk
    row = groups.iloc[0]
    assert row["catalog_full_path"] == catalog_path
    assert row["state"] == "proposed"
    assert row["representative_path"] == source.as_posix()
    assert row["candidate_count"] == 1
    assert json.loads(row["candidates"])[0]["path"] == source.as_posix()
    # the run dir carries the same table (find_latest_table default)
    run = _latest_run(tmp_path)
    assert (run / "primary_candidates.parquet").exists()
    # nothing is copied before an explicit owner confirmation (FR-010)
    assert not pathlib.Path(catalog_path).exists()


def test_primaries_confirm_with_copy_stages_to_catalog_path(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
) -> None:
    """T024/FR-010: --confirm --copy copies (never moves) to the exact path."""
    nas, source, catalog_path = _primaries_setup(tmp_path, tree)
    state = tmp_path / "state.parquet"
    _generate_primaries(tmp_path, lrcat, nas, state)
    result = runner.invoke(
        cli.app,
        ["primaries", "--state", str(state), "--confirm", catalog_path, "--copy"],
    )
    assert result.exit_code == 0, result.output
    staged = pathlib.Path(catalog_path)
    assert staged.read_bytes() == b"remote candidate bytes"
    # a copy, never a move: the candidate source stays untouched
    assert source.read_bytes() == b"remote candidate bytes"
    groups = pd.read_parquet(state)
    assert groups.iloc[0]["state"] == "confirmed"
    assert groups.iloc[0]["staged_path"] == catalog_path
    # a second decision cannot restart from a non-proposed state
    again = runner.invoke(
        cli.app,
        ["primaries", "--state", str(state), "--confirm", catalog_path, "--copy"],
    )
    assert again.exit_code == 2
    assert staged.read_bytes() == b"remote candidate bytes"


def test_primaries_confirm_without_copy_leaves_no_file(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
) -> None:
    """T024: confirmation without --copy records the decision, no copy."""
    nas, _, catalog_path = _primaries_setup(tmp_path, tree)
    state = tmp_path / "state.parquet"
    _generate_primaries(tmp_path, lrcat, nas, state)
    result = runner.invoke(
        cli.app, ["primaries", "--state", str(state), "--confirm", catalog_path]
    )
    assert result.exit_code == 0, result.output
    groups = pd.read_parquet(state)
    assert groups.iloc[0]["state"] == "confirmed"
    assert groups.iloc[0]["staged_path"] is None
    assert not pathlib.Path(catalog_path).exists()


@pytest.mark.parametrize("decision", ["--reject", "--unresolved"])
def test_primaries_reject_and_unresolved_record_decisions(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    decision: str,
) -> None:
    """T024: reject removes from consideration; unresolved is bucket 8."""
    nas, _, catalog_path = _primaries_setup(tmp_path, tree)
    state = tmp_path / "state.parquet"
    _generate_primaries(tmp_path, lrcat, nas, state)
    result = runner.invoke(
        cli.app, ["primaries", "--state", str(state), decision, catalog_path]
    )
    assert result.exit_code == 0, result.output
    groups = pd.read_parquet(state)
    expected = "rejected" if decision == "--reject" else "unresolved"
    assert groups.iloc[0]["state"] == expected
    # rejected/unresolved groups leave no files (bucket 8 is terminal)
    assert not pathlib.Path(catalog_path).exists()


@pytest.mark.parametrize(
    "args",
    [
        # --copy only applies with --confirm (no copy before confirmation)
        ["--reject", "GROUP", "--copy"],
        ["--copy"],
        # an unknown group is a bad input
        ["--confirm", "/no/such/group.jpg"],
    ],
)
def test_primaries_bad_decisions_exit_2(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    args: list[str],
) -> None:
    """T024: invalid owner decisions exit 2 with a clear message."""
    nas, _, catalog_path = _primaries_setup(tmp_path, tree)
    state = tmp_path / "state.parquet"
    _generate_primaries(tmp_path, lrcat, nas, state)
    resolved = [arg.replace("GROUP", catalog_path) for arg in args]
    result = runner.invoke(cli.app, ["primaries", "--state", str(state), *resolved])
    assert result.exit_code == 2


def test_primaries_decision_missing_state_exits_2(tmp_path: pathlib.Path) -> None:
    """T024: a decision without any generated candidates exits 2."""
    result = runner.invoke(
        cli.app,
        [
            "primaries",
            "--state",
            str(tmp_path / "absent.parquet"),
            "--confirm",
            "/no/such/group.jpg",
        ],
    )
    assert result.exit_code == 2
    assert "no primary candidates" in _oneline(result.output)


@pytest.mark.parametrize(
    ("flag", "replacement"),
    [
        ("--catalog-path", "missing.lrcat"),
        ("--nas-index-path", "missing.csv"),
    ],
)
def test_primaries_missing_inputs_exit_2(
    tmp_path: pathlib.Path,
    lrcat: pathlib.Path,
    flag: str,
    replacement: str,
) -> None:
    """T024: missing catalog/nas index exit 2."""
    values = {"--catalog-path": str(lrcat), "--nas-index-path": str(tmp_path / "nas.csv")}
    values[flag] = str(tmp_path / replacement)
    args = ["primaries"]
    for name, value in values.items():
        args += [name, value]
    args += ["--output-dir", str(tmp_path)]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    assert "does not exist" in _oneline(result.output)


def test_exclusions_audit_writes_report(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T027: audit writes reports/exclusions-audit.md with counts/samples."""
    monkeypatch.chdir(tmp_path)  # reports/ lands in the test sandbox
    index = _index_parquet(
        tmp_path / "index.parquet",
        [
            _record("/mnt/photos/bron-old/img.jpg", "image"),
            _record("/mnt/photos/bron-old/legacy.arw", "raw", extension="arw"),
            _record("/mnt/photos/chris-old/legacy.jpg", "image"),
            _record("/mnt/photos/2020/keep.jpg", "image"),
        ],
    )
    rules_dir = _rules_dir(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "exclusions",
            "audit",
            "--rules-dir",
            str(rules_dir),
            "--index",
            str(index),
        ],
    )
    assert result.exit_code == 0, result.output
    report = tmp_path / "reports" / "exclusions-audit.md"
    text = report.read_text()
    assert "excluded-dirs" in text
    assert "legacy-chris-old" in text
    assert "disabled" in text
    # enabled rule: 2 affected files; disabled rule: reported, not applied
    assert "Affected files: 2" in text
    assert "Would affect: 1" in text


def test_exclusions_audit_defaults_read_rules_file_only(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #93: default --rules-dir is config/exclusions.yaml.

    A normal config/ (taxonomy, path-mappings, draft bucket23) parses:
    the audit reads the rules file specifically instead of requiring
    every config/*.yaml to be a rule document.
    """
    monkeypatch.chdir(tmp_path)  # relative config/ and reports/ land here
    _write_config_dir(tmp_path)
    index = _index_parquet(
        tmp_path / "index.parquet",
        [
            _record("/mnt/photos/bron-old/img.jpg", "image"),
            _record("/mnt/photos/bron-old/legacy.arw", "raw", extension="arw"),
            _record("/mnt/photos/bron-old/.DS_Store", "metadata", extension=""),
            _record("/mnt/photos/chris-old/legacy.jpg", "image"),
            _record("/mnt/photos/2020/keep.jpg", "image"),
        ],
    )
    result = runner.invoke(cli.app, ["exclusions", "audit", "--index", str(index)])
    assert result.exit_code == 0, result.output
    report = tmp_path / "reports" / "exclusions-audit.md"
    text = report.read_text()
    assert "excluded-dirs" in text
    # in-scope universe only: the .DS_Store row is not an exclusion
    # candidate (FR-005), so it lands in no total, count, or sample
    assert "Files audited: 4" in text
    assert "Affected files: 2" in text
    assert "/mnt/photos/bron-old/.DS_Store" not in text


def test_classify_defaults_reach_bucket23_approval_gate(
    tmp_path: pathlib.Path,
    tree: pathlib.Path,
    lrcat: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #93: classify with defaults parses a normal config dir.

    The rules default (config/exclusions.yaml) loads cleanly next to
    taxonomy/path-mappings files, so a draft bucket23.yaml fails on
    the approval gate (exit 2, FR-004) — not on a config parse error.
    """
    monkeypatch.chdir(tmp_path)  # relative config/ and reports/ land here
    index, nas, _ = _classify_inputs(tmp_path, tree)
    _write_config_dir(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "classify",
            "--index",
            str(index),
            "--catalog-path",
            str(lrcat),
            "--nas-index-path",
            str(nas),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "not owner-approved" in _oneline(result.output)
    assert "cannot read exclusion rules" not in _oneline(result.output)


@pytest.mark.parametrize(
    ("flag", "replacement", "message"),
    [
        ("--index", "absent.parquet", "no local index found"),
        ("--rules-dir", "no-rules", "cannot read exclusion rules"),
    ],
)
def test_exclusions_audit_missing_inputs_exit_2(
    tmp_path: pathlib.Path,
    flag: str,
    replacement: str,
    message: str,
) -> None:
    """T027: missing audit inputs exit 2 with clear messages."""
    index = _fake_index(tmp_path)
    rules_dir = _rules_dir(tmp_path)
    values = {"--index": str(index), "--rules-dir": str(rules_dir)}
    values[flag] = str(tmp_path / replacement)
    args = ["exclusions", "audit"]
    for name, value in values.items():
        args += [name, value]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    assert message in _oneline(result.output)


def test_exclusions_audit_wrong_shape_index_exits_2(tmp_path: pathlib.Path) -> None:
    """T027: an index without a path column exits 2, not a KeyError."""
    index = _wrong_shape_parquet(tmp_path, ["sha256"])
    rules_dir = _rules_dir(tmp_path)
    result = runner.invoke(
        cli.app,
        [
            "exclusions",
            "audit",
            "--rules-dir",
            str(rules_dir),
            "--index",
            str(index),
        ],
    )
    assert result.exit_code == 2
    assert "missing required columns" in _oneline(result.output)
