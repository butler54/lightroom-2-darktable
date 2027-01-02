# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: DOC201
"""Metadata-stripped content-hash tests (specs/002 tasks.md T004/T005).

Identity semantics (research R1-R6): metadata-only mutations keep the
hash; image-data changes (quality re-encode, pixel/scan mutation,
raw strip/tile mutation, ICC and DNG opcode changes) break it;
cross-format equality is never claimed; damaged/unsupported containers
raise ``ContentHashError`` (``hash-error``, research R5). JPEG
mutations are constructed in-test with stdlib byte manipulation on the
committed fixtures (T001); PNG variants are rebuilt from parsed chunks;
TIFF-family cases use the synthetic builders (T003). No image library,
no real photo data (issue #62).
"""

from __future__ import annotations

import pathlib
import struct
import zlib
from typing import TYPE_CHECKING

import pytest

from lightroom_2_darktable import content_hash as ch
from tests.lightroom_2_darktable.fixtures import tiff_builder

if TYPE_CHECKING:
    from collections.abc import Callable

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "content"

# TIFF tags/field types reused from the builder for the mutation tests.
TAG_IMAGE_DESCRIPTION = tiff_builder.TAG_IMAGE_DESCRIPTION
TAG_ORIENTATION = tiff_builder.TAG_ORIENTATION
TAG_STRIP_BYTE_COUNTS = tiff_builder.TAG_STRIP_BYTE_COUNTS
TAG_XMP = tiff_builder.TAG_XMP
TAG_OPCODE_LIST1 = tiff_builder.TAG_OPCODE_LIST1
TAG_OPCODE_LIST2 = tiff_builder.TAG_OPCODE_LIST2
TAG_OPCODE_LIST3 = tiff_builder.TAG_OPCODE_LIST3

BUILDERS: dict[str, Callable[[], bytes]] = {
    "tiff": tiff_builder.build_tiff,
    "dng": tiff_builder.build_dng,
    "cr2": tiff_builder.build_cr2,
    "arw": tiff_builder.build_arw,
}


# --- JPEG byte-surgery helpers (research R2) ---


def _fixture(name: str) -> bytes:
    """Read a committed content fixture.

    Args:
        name: Fixture file name (e.g. ``base.jpg``).

    Returns:
        The fixture bytes.
    """
    return (FIXTURES / name).read_bytes()


def _segment(marker: int, payload: bytes) -> bytes:
    """Build one length-delimited JPEG segment.

    Args:
        marker: The marker byte after ``FF``.
        payload: The bytes after the segment's own length field.

    Returns:
        ``FF <marker> <u16 length> <payload>``.
    """
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def _inject(data: bytes, *segments: bytes) -> bytes:
    """Insert segments right after the SOI marker.

    Args:
        data: Complete JPEG bytes.
        segments: Segments to insert.

    Returns:
        The JPEG with the segments spliced in after SOI.
    """
    return data[:2] + b"".join(segments) + data[2:]


def _exif_entry(tag: int, field_type: int, count: int, value: bytes) -> bytes:
    """Encode one inline little-endian TIFF IFD entry.

    Args:
        tag: TIFF tag.
        field_type: TIFF field type.
        count: Value count.
        value: Rendered value bytes (4 bytes or fewer, inline).

    Returns:
        The 12-byte entry.
    """
    return struct.pack("<HHI", tag, field_type, count) + value.ljust(4, b"\x00")


def _exif_app1(*entries: bytes) -> bytes:
    """Build an EXIF APP1 segment around a minimal in-segment TIFF.

    Args:
        entries: Encoded IFD entries (all inline, 12 bytes each).

    Returns:
        The APP1 segment bytes.
    """
    tiff = b"II\x2a\x00" + struct.pack("<I", 8)
    tiff += struct.pack("<H", len(entries)) + b"".join(entries)
    tiff += struct.pack("<I", 0)
    return _segment(0xE1, b"Exif\x00\x00" + tiff)


def _orientation_entry(orientation: int) -> bytes:
    """Encode an Orientation (274) SHORT entry.

    Args:
        orientation: The orientation value.

    Returns:
        The 12-byte entry.
    """
    return _exif_entry(274, tiff_builder.TYPE_SHORT, 1, struct.pack("<H", orientation))


def _xmp_app1() -> bytes:
    """Build a standard XMP APP1 segment."""
    return _segment(
        0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + b"<x:xmpmeta>l2d</x:xmpmeta>"
    )


def _iptc_app13() -> bytes:
    """Build an IPTC APP13 segment (Photoshop 3.0 container)."""
    return _segment(
        0xED, b"Photoshop 3.0\x00" + b"\x38\x42\x49\x4d\x04\x04\x00l2d-iptc"
    )


def _icc_app2(profile: bytes) -> bytes:
    """Build an ICC-profile APP2 segment.

    Args:
        profile: The raw profile bytes.

    Returns:
        The APP2 segment bytes.
    """
    return _segment(0xE2, b"ICC_PROFILE\x00\x01\x01" + profile)


def _first_scan_offset(data: bytes) -> int:
    """Locate the first entropy byte of the first scan.

    Args:
        data: Complete JPEG bytes.

    Returns:
        The offset just past the first SOS header.
    """
    marker = data.find(b"\xff\xda", 2)
    assert marker >= 0
    (length,) = struct.unpack(">H", data[marker + 2 : marker + 4])
    return marker + 2 + int(length)


def _progressive_jpeg(*, between_scans: bytes = b"", fill: bytes = b"") -> bytes:
    """Build a minimal two-scan progressive JPEG (research R2).

    Args:
        between_scans: Bytes spliced between the two scans (metadata
            segments for the between-scans invariance test).
        fill: ``FF`` fill bytes spliced before markers (canonicalized
            away by the marker walk).

    Returns:
        The JPEG bytes.
    """
    parts = [
        b"\xff\xd8",
        fill,
        _segment(0xDB, b"\x00" + bytes(range(64))),
        _segment(0xC2, bytes((8, 0, 24, 32, 1, 1, 0x11, 0))),
        _segment(0xC4, b"\x00" + bytes(16) + b"\x00"),
        _segment(0xDA, bytes((1, 1, 0x00, 0, 63, 0))),
        b"\x44\x55\x66",
        between_scans,
        fill,
        _segment(0xC4, b"\x10" + bytes(16) + b"\x00"),
        _segment(0xDA, bytes((1, 1, 0x01, 1, 0, 0))),
        b"\x77\x88\x99\xaa",
        fill,
        b"\xff\xd9",
    ]
    return b"".join(parts)


JPEG_METADATA_SEGMENTS: dict[str, bytes] = {
    "exif-app1": _exif_app1(
        _orientation_entry(1),
        _exif_entry(36864, tiff_builder.TYPE_UNDEFINED, 4, b"0232"),
    ),
    "orientation-only-exif": _exif_app1(_orientation_entry(6)),
    "xmp-app1": _xmp_app1(),
    "iptc-app13": _iptc_app13(),
    "com": _segment(0xFE, b"l2d test comment"),
}


# --- PNG chunk helpers (research R4) ---


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """Parse a PNG into (type, data) chunk pairs, verifying CRCs.

    Args:
        data: Complete PNG bytes.

    Returns:
        The chunks in file order (IEND included).
    """
    chunks: list[tuple[bytes, bytes]] = []
    position = 8
    while position < len(data):
        (length, chunk_type) = struct.unpack(">I4s", data[position : position + 8])
        payload = data[position + 8 : position + 8 + length]
        (crc,) = struct.unpack(
            ">I", data[position + 8 + length : position + 12 + length]
        )
        assert zlib.crc32(chunk_type + payload) == crc
        chunks.append((chunk_type, payload))
        position += 12 + length
        if chunk_type == b"IEND":
            break
    return chunks


def _png_join(chunks: list[tuple[bytes, bytes]]) -> bytes:
    """Rebuild PNG bytes from (type, data) chunk pairs.

    Args:
        chunks: The chunks in file order (IEND included).

    Returns:
        The PNG bytes with recomputed CRCs.
    """
    out = bytearray(ch.PNG_SIGNATURE)
    for chunk_type, payload in chunks:
        out += struct.pack(">I4s", len(payload), chunk_type) + payload
        out += struct.pack(">I", zlib.crc32(chunk_type + payload))
    return bytes(out)


def _flip_first_byte(payload: bytes) -> bytes:
    """Flip the first payload byte (an image-data mutation).

    Args:
        payload: The bytes to mutate.

    Returns:
        The payload with its first byte XOR-ed with 0xFF.
    """
    return bytes((payload[0] ^ 0xFF,)) + payload[1:]


# --- T004: JPEG identity semantics ---


def test_hash_is_deterministic_versioned_hex() -> None:
    base = _fixture("base.jpg")
    digest = ch.content_hash(base)
    assert len(digest) == 64
    assert all(character in "0123456789abcdef" for character in digest)
    assert ch.content_hash(base) == digest


def test_content_hash_file_matches_bytes(tmp_path: pathlib.Path) -> None:
    base = _fixture("base.jpg")
    path = tmp_path / "base.jpg"
    path.write_bytes(base)
    assert ch.content_hash_file(path) == ch.content_hash(base)


def test_content_hash_file_missing_raises(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ch.ContentHashError):
        ch.content_hash_file(tmp_path / "absent.jpg")


@pytest.mark.parametrize("name", sorted(JPEG_METADATA_SEGMENTS))
def test_jpeg_metadata_only_mutations_keep_hash(name: str) -> None:
    """EXIF/XMP/IPTC/COM/orientation APPn writes are not identity (R2)."""
    base = _fixture("base.jpg")
    mutated = _inject(base, JPEG_METADATA_SEGMENTS[name])
    assert ch.content_hash(mutated) == ch.content_hash(base)


def test_jpeg_metadata_between_scans_keeps_hash() -> None:
    """Progressive JPEGs tolerate metadata inserted between scans (R2)."""
    plain = _progressive_jpeg()
    with_meta = _progressive_jpeg(
        between_scans=_xmp_app1() + _segment(0xFE, b"mid-scan")
    )
    assert ch.content_hash(with_meta) == ch.content_hash(plain)


def test_jpeg_fill_bytes_are_canonicalized() -> None:
    """FF fill runs before markers never change the hash (R2)."""
    plain = _progressive_jpeg()
    padded = _progressive_jpeg(fill=b"\xff\xff\xff")
    assert ch.content_hash(padded) == ch.content_hash(plain)
    base = _fixture("base.jpg")
    stuffed = b"\xff\xd8" + b"\xff\xff" + base[2:]
    assert ch.content_hash(stuffed) == ch.content_hash(base)


def test_jpeg_multiscan_scan_change_changes_hash() -> None:
    plain = _progressive_jpeg()
    mutated = plain.replace(b"\x44\x55\x66", b"\x44\x55\x67")
    assert mutated != plain
    assert ch.content_hash(mutated) != ch.content_hash(plain)


def test_jpeg_icc_profile_changes_hash() -> None:
    """ICC APP2 affects rendering, so profile changes are identity changes (R2)."""
    base = _fixture("base.jpg")
    with_icc_1 = _inject(base, _icc_app2(b"l2d-icc-profile-one"))
    with_icc_2 = _inject(base, _icc_app2(b"l2d-icc-profile-two"))
    assert ch.content_hash(with_icc_1) != ch.content_hash(base)
    assert ch.content_hash(with_icc_1) != ch.content_hash(with_icc_2)


def test_jpeg_non_icc_app2_is_dropped() -> None:
    base = _fixture("base.jpg")
    mutated = _inject(base, _segment(0xE2, b"not-an-icc-profile\x00"))
    assert ch.content_hash(mutated) == ch.content_hash(base)


def test_jpeg_jfif_app0_is_kept() -> None:
    """The JFIF APP0 segment is rendering-relevant and stays in the hash (R2)."""
    base = _fixture("base.jpg")
    assert base[2:4] == b"\xff\xe0"
    (length,) = struct.unpack(">H", base[4:6])
    stripped = base[:2] + base[4 + length :]
    assert ch.content_hash(stripped) != ch.content_hash(base)


def test_jpeg_quality_reencode_changes_hash() -> None:
    assert ch.content_hash(_fixture("base.jpg")) != ch.content_hash(
        _fixture("reencoded.jpg")
    )


def test_jpeg_pixel_change_changes_hash() -> None:
    base = _fixture("base.jpg")
    offset = _first_scan_offset(base)
    assert base[offset] not in {0x00, 0xFF}
    mutated = base[:offset] + bytes((base[offset] ^ 0x55,)) + base[offset + 1 :]
    assert ch.content_hash(mutated) != ch.content_hash(base)


@pytest.mark.parametrize("truncate", [2, 10, 100, 500])
def test_jpeg_truncated_raises_hash_error(truncate: int) -> None:
    """Missing EOI/scan bytes are hash-errors, never a SHA fallback (R5)."""
    base = _fixture("base.jpg")
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(base[:-truncate])


def test_jpeg_bad_segment_length_raises_hash_error() -> None:
    base = _fixture("base.jpg")
    with_app1 = _inject(base, _segment(0xE1, b"Exif\x00\x00" + b"\x00" * 8))
    corrupted = with_app1[:4] + struct.pack(">H", 0xFFFF) + with_app1[6:]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(corrupted)


def test_jpeg_zero_segment_length_raises_hash_error() -> None:
    base = _fixture("base.jpg")
    with_app1 = _inject(base, _segment(0xE1, b"Exif\x00\x00" + b"\x00" * 8))
    corrupted = with_app1[:4] + struct.pack(">H", 0) + with_app1[6:]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(corrupted)


# --- T005: PNG identity semantics (research R4) ---


def test_png_metadata_chunks_are_dropped() -> None:
    base = _fixture("base.png")
    meta = [
        (b"tEXt", b"Comment\x00l2d"),
        (b"iTXt", b"key\x00\x00\x00\x00l2d"),
        (b"eXIf", b"Exif\x00\x00"),
        (b"tIME", bytes(7)),
        (b"pHYs", bytes(9)),
        (b"prVt", b"unknown ancillary"),
    ]
    chunks = _png_chunks(base)
    variant = [chunks[0], *meta, *chunks[1:]]
    assert ch.content_hash(_png_join(variant)) == ch.content_hash(base)


def test_png_idat_split_invariance() -> None:
    """IDAT chunk splitting is invisible: the zlib stream is concatenated (R4)."""
    base = _fixture("base.png")
    chunks = _png_chunks(base)
    ihdr, idat, iend = chunks
    split = [ihdr, (b"IDAT", idat[1][:100]), (b"IDAT", idat[1][100:]), iend]
    assert ch.content_hash(_png_join(split)) == ch.content_hash(base)


def test_png_noncontiguous_idat_raises_hash_error() -> None:
    base = _fixture("base.png")
    chunks = _png_chunks(base)
    ihdr, idat, iend = chunks
    gapped = [
        ihdr,
        (b"IDAT", idat[1][:100]),
        (b"tEXt", b"Comment\x00l2d"),
        (b"IDAT", idat[1][100:]),
        iend,
    ]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(_png_join(gapped))


def test_png_rendering_chunks_change_hash() -> None:
    base = _fixture("base.png")
    chunks = _png_chunks(base)
    ihdr, idat, iend = chunks
    base_hash = ch.content_hash(base)
    with_iccp_1 = _png_join([ihdr, (b"iCCP", b"ICC\x00\x00profile-one"), idat, iend])
    with_iccp_2 = _png_join([ihdr, (b"iCCP", b"ICC\x00\x00profile-two"), idat, iend])
    with_trns = _png_join([ihdr, (b"tRNS", bytes(6)), idat, iend])
    assert ch.content_hash(with_iccp_1) != base_hash
    assert ch.content_hash(with_iccp_1) != ch.content_hash(with_iccp_2)
    assert ch.content_hash(with_trns) != base_hash


def test_png_crc_damage_raises_hash_error() -> None:
    base = bytearray(_fixture("base.png"))
    base[29] ^= 0xFF  # first byte of the IHDR CRC
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(bytes(base))


@pytest.mark.parametrize("truncate", [4, 30, 8])
def test_png_truncated_raises_hash_error(truncate: int) -> None:
    base = _fixture("base.png")
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(base[:-truncate])


def test_png_missing_iend_raises_hash_error() -> None:
    chunks = _png_chunks(_fixture("base.png"))
    without_end = _png_join(chunks[:2])
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(without_end)


def test_png_unknown_critical_chunk_raises_hash_error() -> None:
    chunks = _png_chunks(_fixture("base.png"))
    with_unknown = [chunks[0], (b"ZZZZ", b"critical"), *chunks[1:]]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(_png_join(with_unknown))


def test_png_apng_animation_raises_hash_error() -> None:
    chunks = _png_chunks(_fixture("base.png"))
    with_animation = [chunks[0], (b"acTL", bytes(8)), *chunks[1:]]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(_png_join(with_animation))


def test_png_bad_signature_raises_hash_error() -> None:
    base = _fixture("base.png")
    corrupted = b"\x89PNGxx" + base[8:]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(corrupted)


# --- T005: TIFF-family identity semantics (research R3) ---


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_tiff_family_deterministic(name: str) -> None:
    builder = BUILDERS[name]
    assert ch.content_hash(builder()) == ch.content_hash(builder())


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_tiff_family_metadata_relocation_keeps_hash(name: str) -> None:
    """Descriptive/orientation/XMP rewrites relocate values without identity change (R3)."""
    stream = BUILDERS[name]()
    base_hash = ch.content_hash(stream)
    description = tiff_builder.encode_ascii("l2d rewritten description")
    relocations = (
        (
            TAG_IMAGE_DESCRIPTION,
            tiff_builder.TYPE_ASCII,
            len(description),
            description,
        ),
        (TAG_ORIENTATION, tiff_builder.TYPE_SHORT, 1, tiff_builder.encode_shorts(6)),
        (TAG_XMP, tiff_builder.TYPE_BYTE, len(b"<x:xmpmeta/>"), b"<x:xmpmeta/>"),
    )
    for tag, field_type, count, value in relocations:
        mutated = tiff_builder.set_tag(stream, tag, field_type, count, value)
        assert ch.content_hash(mutated) == base_hash


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_tiff_family_raw_mutation_changes_hash(name: str) -> None:
    """Mutating the selected raw strip/tile bytes changes identity (R3)."""
    stream = BUILDERS[name]()
    mutated = tiff_builder.mutate_strip_byte(stream)
    assert ch.content_hash(mutated) != ch.content_hash(stream)


def test_dng_reduced_subifd_is_skipped() -> None:
    """The reduced-resolution preview SubIFD never enters the hash (R3)."""
    dng = tiff_builder.build_dng()
    preview = tiff_builder.synth_payload(4, 3, seed=29)
    assert dng.count(preview) == 1
    mutated = dng.replace(preview, _flip_first_byte(preview))
    assert ch.content_hash(mutated) == ch.content_hash(dng)


def test_cr2_thumbnail_and_preview_ifds_are_skipped() -> None:
    """CR2 identity comes from the raw IFD3 strip, not the preview IFDs (R3)."""
    cr2 = tiff_builder.build_cr2()
    base_hash = ch.content_hash(cr2)
    for width, height, seed in ((8, 4, 31), (6, 3, 37)):
        payload = tiff_builder.synth_payload(width, height, seed=seed)
        assert cr2.count(payload) == 1
        mutated = cr2.replace(payload, _flip_first_byte(payload))
        assert ch.content_hash(mutated) == base_hash


@pytest.mark.parametrize(
    ("tag", "ifd_index"),
    [(TAG_OPCODE_LIST1, 0), (TAG_OPCODE_LIST2, 1), (TAG_OPCODE_LIST3, 1)],
)
def test_dng_opcode_lists_change_hash(tag: int, ifd_index: int) -> None:
    """Opcode lists 51008/51009/51022 affect raw processing, so they are identity (R3)."""
    dng = tiff_builder.build_dng()
    value = tiff_builder.encode_ascii("l2d-replacement-opcodes")
    mutated = tiff_builder.set_tag(
        dng, tag, tiff_builder.TYPE_BYTE, len(value), value, ifd_index=ifd_index
    )
    assert ch.content_hash(mutated) != ch.content_hash(dng)


def test_arw_tile_data_selected_not_strip() -> None:
    """Tiles win when complete: strip bytes alone are never hashed (R3)."""
    arw = tiff_builder.build_arw()
    base_hash = ch.content_hash(arw)
    strip = tiff_builder.synth_payload(8, 4, seed=43)
    tile = tiff_builder.synth_payload(16, 3, seed=47)
    assert arw.count(strip) == 1
    assert arw.count(tile) == 1
    strip_mutated = arw.replace(strip, _flip_first_byte(strip))
    tile_mutated = arw.replace(tile, _flip_first_byte(tile))
    assert ch.content_hash(strip_mutated) == base_hash
    assert ch.content_hash(tile_mutated) != base_hash


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_tiff_family_truncated_ifd_raises_hash_error(name: str) -> None:
    stream = BUILDERS[name]()
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(stream[:12])


def test_tiff_strip_truncation_raises_hash_error() -> None:
    tiff = tiff_builder.build_tiff()
    (offset, length) = tiff_builder.raw_data_ranges(tiff)[0]
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(tiff[: offset + length - 4])


def test_tiff_bad_ifd_offset_raises_hash_error() -> None:
    tiff = bytearray(tiff_builder.build_tiff())
    tiff[4:8] = b"\xff\xff\xff\xff"
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(bytes(tiff))


def test_tiff_bad_strip_count_raises_hash_error() -> None:
    tiff = tiff_builder.build_tiff()
    mutated = tiff_builder.set_tag(
        tiff,
        TAG_STRIP_BYTE_COUNTS,
        tiff_builder.TYPE_LONG,
        1,
        tiff_builder.encode_longs(2**31),
    )
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(mutated)


def test_tiff_bad_magic_raises_hash_error() -> None:
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(b"II\x2b\x00" + bytes(12))  # BigTIFF magic: out of scope (R3)


# --- Cross-format and unsupported inputs (research R5/R6) ---


@pytest.mark.parametrize(
    "data",
    [b"", b"nonsense", b"GIF89a" + bytes(20), b"%PDF-1.4" + bytes(8), bytes(16)],
)
def test_unsupported_containers_raise_hash_error(data: bytes) -> None:
    """Unsupported formats are hash-errors, never a SHA fallback (R5)."""
    with pytest.raises(ch.ContentHashError):
        ch.content_hash(data)


def test_cross_format_equality_is_not_claimed() -> None:
    """Same pixels in JPEG vs PNG are distinct files (owner decision, R6)."""
    assert ch.content_hash(_fixture("base.jpg")) != ch.content_hash(
        _fixture("base.png")
    )
