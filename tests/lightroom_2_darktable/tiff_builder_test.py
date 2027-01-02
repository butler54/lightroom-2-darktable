# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the TIFF-family fixture builders (specs/002 tasks.md T003).

Each builder round-trips through a minimal local parser defined in this
module (header/IFD sanity checks), independent of the builder's own
internals; the real parser lands with the content-hash task (T008).
"""

from __future__ import annotations

import collections
import struct
from typing import TYPE_CHECKING, Any

import pytest

from .fixtures import tiff_builder

if TYPE_CHECKING:
    from collections.abc import Callable

BUILDERS: dict[str, Callable[[], bytes]] = {
    "tiff": tiff_builder.build_tiff,
    "dng": tiff_builder.build_dng,
    "cr2": tiff_builder.build_cr2,
    "arw": tiff_builder.build_arw,
}

_MAGIC = b"II\x2a\x00"
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}
_ENTRY = tuple[int, int, bytes]
_TAGS = dict[int, _ENTRY]


def _u16(stream: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(stream):
        message = f"offset {offset} out of range"
        raise ValueError(message)
    value: int = struct.unpack_from("<H", stream, offset)[0]
    return value


def _u32(stream: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(stream):
        message = f"offset {offset} out of range"
        raise ValueError(message)
    value: int = struct.unpack_from("<I", stream, offset)[0]
    return value


def _type_size(field_type: int) -> int:
    try:
        return _TYPE_SIZES[field_type]
    except KeyError:
        message = f"unknown field type {field_type}"
        raise ValueError(message) from None


def _read_ifd(stream: bytes, offset: int) -> tuple[_TAGS, int]:
    """Read one IFD into a tag mapping plus the next-IFD offset.

    Args:
        stream: The TIFF-family bytes.
        offset: Byte offset of the IFD.

    Returns:
        The tag mapping and next-IFD offset.

    Raises:
        ValueError: The IFD or an entry value is malformed.
    """
    if offset < 8:
        message = "IFD offset inside header"
        raise ValueError(message)
    count = _u16(stream, offset)
    end = offset + 2 + 12 * count + 4
    if end > len(stream):
        message = "IFD runs past end of stream"
        raise ValueError(message)
    tags: _TAGS = {}
    order: list[int] = []
    for index in range(count):
        position = offset + 2 + 12 * index
        tag = _u16(stream, position)
        field_type = _u16(stream, position + 2)
        entry_count = _u32(stream, position + 4)
        size = _type_size(field_type) * entry_count
        if size <= 4:
            value = stream[position + 8 : position + 8 + size]
        else:
            value_offset = _u32(stream, position + 8)
            if value_offset + size > len(stream):
                message = "tag value runs past end of stream"
                raise ValueError(message)
            value = stream[value_offset : value_offset + size]
        if tag in tags:
            message = f"duplicate tag {tag}"
            raise ValueError(message)
        tags[tag] = (field_type, entry_count, value)
        order.append(tag)
    if order != sorted(order):
        message = "IFD entries are not sorted by tag"
        raise ValueError(message)
    return tags, _u32(stream, offset + 2 + 12 * count)


def _parse(stream: bytes) -> dict[int, _TAGS]:
    """Walk the header, next-IFD chain, and SubIFD/EXIF/GPS references.

    Args:
        stream: The TIFF-family bytes.

    Returns:
        A mapping of IFD offset to its parsed tags.

    Raises:
        ValueError: The stream has a malformed structure.
    """
    if len(stream) < 8 or stream[:4] != _MAGIC:
        message = "bad TIFF header"
        raise ValueError(message)
    parsed: dict[int, _TAGS] = {}
    seen: set[int] = set()
    pending = collections.deque([_u32(stream, 4)])
    while pending:
        offset = pending.popleft()
        if offset in seen:
            message = "cyclic IFD reference"
            raise ValueError(message)
        seen.add(offset)
        tags, next_offset = _read_ifd(stream, offset)
        parsed[offset] = tags
        if next_offset:
            pending.append(next_offset)
        for sub_tag in (330, 34665, 34853):
            if sub_tag in tags:
                pending.extend(_longs(tags[sub_tag]))
    return parsed


def _longs(entry: _ENTRY) -> list[int]:
    field_type, count, value = entry
    assert field_type == tiff_builder.TYPE_LONG
    return list(struct.unpack(f"<{count}I", value))


def _read_ranges(stream: bytes, offsets: list[int], counts: list[int]) -> bytes:
    assert len(offsets) == len(counts)
    return b"".join(
        stream[offset : offset + count] for offset, count in zip(offsets, counts)
    )


def _strip_data(stream: bytes, tags: _TAGS) -> bytes:
    return _read_ranges(stream, _longs(tags[273]), _longs(tags[279]))


def _tile_data(stream: bytes, tags: _TAGS) -> bytes:
    return _read_ranges(stream, _longs(tags[324]), _longs(tags[325]))


def _parse_opcode_list(entry: _ENTRY) -> list[tuple[int, int, int, bytes]]:
    """Validate and decode a DNG opcode-list entry.

    Args:
        entry: The parsed TIFF entry, whose value starts with a big-endian
            opcode count.

    Returns:
        ``(opcode ID, version, flags, parameters)`` tuples in list order.
    """
    field_type, count, value = entry
    assert field_type == tiff_builder.TYPE_UNDEFINED
    assert count == len(value)
    assert len(value) >= 4

    opcode_count = struct.unpack_from(">I", value, 0)[0]
    cursor = 4
    opcodes: list[tuple[int, int, int, bytes]] = []
    for _ in range(opcode_count):
        assert cursor + 16 <= len(value)
        opcode_id, version, flags, parameter_size = struct.unpack_from(
            ">IIII", value, cursor
        )
        cursor += 16
        assert cursor + parameter_size <= len(value)
        parameters = value[cursor : cursor + parameter_size]
        opcodes.append((opcode_id, version, flags, parameters))
        cursor += parameter_size
    assert cursor == len(value)
    return opcodes


def _entry_position(stream: bytes, tag: int, ifd_offset: int) -> int:
    """Find an entry's byte position within an IFD.

    Args:
        stream: The TIFF-family bytes.
        tag: The tag to find.
        ifd_offset: Byte offset of the IFD.

    Returns:
        The entry's byte position.

    Raises:
        AssertionError: The tag is absent from the IFD.
    """
    count = _u16(stream, ifd_offset)
    for index in range(count):
        position = ifd_offset + 2 + 12 * index
        if _u16(stream, position) == tag:
            return position
    message = f"tag {tag} not found"
    raise AssertionError(message)


def _raw_payload(stream: bytes) -> bytes:
    """Read the selected raw image data via the local parser.

    Args:
        stream: The TIFF-family bytes.

    Returns:
        The concatenated raw strip/tile bytes.
    """
    ranges = tiff_builder.raw_data_ranges(stream)
    return b"".join(stream[offset : offset + length] for offset, length in ranges)


# --- Builder round-trips ---


def test_build_tiff_roundtrip() -> None:
    stream = tiff_builder.build_tiff()
    assert stream[:4] == _MAGIC
    assert struct.unpack_from("<I", stream, 4)[0] == 8

    tags, next_offset = _read_ifd(stream, 8)
    assert next_offset == 0
    assert list(tags) == sorted(tags)
    assert tags[256][2] == tiff_builder.encode_shorts(16)
    assert tags[257][2] == tiff_builder.encode_shorts(8)
    assert tags[259][2] == tiff_builder.encode_shorts(1)

    assert _strip_data(stream, tags) == tiff_builder.synth_payload(16, 8, seed=11)

    assert tags[270][2] == b"l2d synthetic tiff\x00"
    assert tags[274][2] == tiff_builder.encode_shorts(1)
    assert tags[700][2].startswith(b"<?xpacket")
    exif_tags, _ = _read_ifd(stream, _longs(tags[34665])[0])
    assert exif_tags[36864][2] == b"0232"
    gps_tags, _ = _read_ifd(stream, _longs(tags[34853])[0])
    assert gps_tags[1][2] == b"N\x00"


def test_build_dng_roundtrip() -> None:
    stream = tiff_builder.build_dng()
    parsed = _parse(stream)
    ifd_tags = parsed[8]

    assert ifd_tags[50706][2] == b"\x01\x04\x00\x00"

    raw_offset, preview_offset = _longs(ifd_tags[330])
    raw_tags = parsed[raw_offset]
    preview_tags = parsed[preview_offset]
    assert _longs(raw_tags[254])[0] == 0
    assert _longs(preview_tags[254])[0] == 1

    opcode_entries = (
        ifd_tags[tiff_builder.TAG_OPCODE_LIST1],
        raw_tags[tiff_builder.TAG_OPCODE_LIST2],
        raw_tags[tiff_builder.TAG_OPCODE_LIST3],
    )
    for entry in opcode_entries:
        opcodes = _parse_opcode_list(entry)
        assert len(opcodes) == 1
        assert opcodes[0][0] == 6  # TrimBounds
        assert len(opcodes[0][3]) == 32  # four big-endian RATIONAL bounds
    assert len({entry[2] for entry in opcode_entries}) == 3

    raw_data = _strip_data(stream, raw_tags)
    preview_data = _strip_data(stream, preview_tags)
    assert raw_data == tiff_builder.synth_payload(8, 6, seed=23)
    assert preview_data == tiff_builder.synth_payload(4, 3, seed=29)
    assert raw_data != preview_data


def test_build_cr2_roundtrip() -> None:
    stream = tiff_builder.build_cr2()
    assert stream[:4] == _MAGIC
    assert struct.unpack_from("<I", stream, 4)[0] == 16
    assert stream[8:10] == b"CR"
    assert struct.unpack_from("<H", stream, 10)[0] == 2
    raw_offset = struct.unpack_from("<I", stream, 12)[0]

    parsed = _parse(stream)
    offsets = list(parsed)
    assert len(offsets) == 4
    assert offsets[3] == raw_offset

    raw_data = _strip_data(stream, parsed[raw_offset])
    assert raw_data == tiff_builder.synth_payload(16, 8, seed=41)
    thumbnail_data = _strip_data(stream, parsed[16])
    assert thumbnail_data == tiff_builder.synth_payload(8, 4, seed=31)
    assert thumbnail_data != raw_data


def test_build_arw_roundtrip() -> None:
    stream = tiff_builder.build_arw()
    parsed = _parse(stream)
    raw_tags = parsed[_longs(parsed[8][330])[0]]

    for tag in (273, 279, 322, 323, 324, 325):
        assert tag in raw_tags

    strip_data = _strip_data(stream, raw_tags)
    tile_data = _tile_data(stream, raw_tags)
    assert strip_data == tiff_builder.synth_payload(8, 4, seed=43)
    assert tile_data == tiff_builder.synth_payload(16, 16, seed=47)
    assert strip_data != tile_data

    tile_width = struct.unpack("<H", raw_tags[322][2])[0]
    tile_length = struct.unpack("<H", raw_tags[323][2])[0]
    image_width = struct.unpack("<H", raw_tags[256][2])[0]
    image_length = struct.unpack("<H", raw_tags[257][2])[0]
    expected_tiles = ((image_width + tile_width - 1) // tile_width) * (
        (image_length + tile_length - 1) // tile_length
    )
    tile_offsets = _longs(raw_tags[324])
    tile_counts = _longs(raw_tags[325])
    assert len(tile_offsets) == expected_tiles
    assert len(tile_counts) == expected_tiles
    assert sum(tile_counts) == tile_width * tile_length
    assert len(tile_data) == sum(tile_counts)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_builders_are_deterministic(name: str) -> None:
    assert BUILDERS[name]() == BUILDERS[name]()


# --- Canonical IFD traversal ---


def test_ifd_offsets_canonical_order() -> None:
    tiff = tiff_builder.build_tiff()
    assert len(tiff_builder.ifd_offsets(tiff)) == 3  # IFD0, EXIF, GPS
    assert tiff_builder.ifd_offsets(tiff) == [
        8,
        _longs(_read_ifd(tiff, 8)[0][34665])[0],
        _longs(_read_ifd(tiff, 8)[0][34853])[0],
    ]

    dng = tiff_builder.build_dng()
    assert len(tiff_builder.ifd_offsets(dng)) == 5  # IFD0, raw, reduced, EXIF, GPS

    cr2 = tiff_builder.build_cr2()
    assert tiff_builder.ifd_offsets(cr2) == [
        16,
        *_next_chain(cr2, 16, 3),
    ]
    assert tiff_builder.ifd_offsets(cr2)[3] == struct.unpack_from("<I", cr2, 12)[0]

    arw = tiff_builder.build_arw()
    assert len(tiff_builder.ifd_offsets(arw)) == 4  # IFD0, raw, EXIF, GPS


def _next_chain(stream: bytes, first: int, hops: int) -> list[int]:
    """Follow next-IFD pointers.

    Args:
        stream: The TIFF-family bytes.
        first: Starting IFD offset.
        hops: Number of next-IFD pointers to follow.

    Returns:
        The visited IFD offsets in chain order.
    """
    offsets: list[int] = []
    offset = first
    for _ in range(hops):
        count = _u16(stream, offset)
        offset = _u32(stream, offset + 2 + 12 * count)
        offsets.append(offset)
    return offsets


# --- Raw-data selection and mutation ---


def test_raw_data_ranges_selection() -> None:
    tiff = tiff_builder.build_tiff()
    tiff_tags = _parse(tiff)[8]
    assert tiff_builder.raw_data_ranges(tiff) == [
        (_longs(tiff_tags[273])[0], _longs(tiff_tags[279])[0])
    ]

    dng = tiff_builder.build_dng()
    dng_tags = _parse(dng)[8]
    raw_offset = _longs(dng_tags[330])[0]
    raw_tags = _parse(dng)[raw_offset]
    assert tiff_builder.raw_data_ranges(dng) == [
        (_longs(raw_tags[273])[0], _longs(raw_tags[279])[0])
    ]

    cr2 = tiff_builder.build_cr2()
    cr2_raw_tags = _parse(cr2)[struct.unpack_from("<I", cr2, 12)[0]]
    assert tiff_builder.raw_data_ranges(cr2) == [
        (_longs(cr2_raw_tags[273])[0], _longs(cr2_raw_tags[279])[0])
    ]

    arw = tiff_builder.build_arw()
    arw_raw_tags = _parse(arw)[_longs(_parse(arw)[8][330])[0]]
    strip_range = (_longs(arw_raw_tags[273])[0], _longs(arw_raw_tags[279])[0])
    tile_range = (_longs(arw_raw_tags[324])[0], _longs(arw_raw_tags[325])[0])
    assert tiff_builder.raw_data_ranges(arw) == [tile_range]
    assert strip_range != tile_range  # tiles win when both are present


def test_raw_data_ranges_uses_newsubfile_type_bit_zero() -> None:
    stream = tiff_builder.build_dng()
    raw_offset = _longs(_parse(stream)[8][330])[0]
    raw_tags = _parse(stream)[raw_offset]
    raw_range = (_longs(raw_tags[273])[0], _longs(raw_tags[279])[0])

    # Bit 1 (full-resolution page) is independent of bit 0 (reduced image).
    flagged_full_resolution = tiff_builder.set_tag(
        stream,
        tiff_builder.TAG_NEW_SUBFILE_TYPE,
        tiff_builder.TYPE_LONG,
        1,
        tiff_builder.encode_longs(2),
        ifd_index=1,
    )
    assert tiff_builder.raw_data_ranges(flagged_full_resolution) == [raw_range]

    # The reduced-resolution SubIFD is skipped even if no full-size one remains.
    reduced = tiff_builder.set_tag(
        stream,
        tiff_builder.TAG_NEW_SUBFILE_TYPE,
        tiff_builder.TYPE_LONG,
        1,
        tiff_builder.encode_longs(1),
        ifd_index=1,
    )
    with pytest.raises(ValueError, match="no full-resolution SubIFD"):
        tiff_builder.raw_data_ranges(reduced)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_mutate_strip_byte_changes_image_data_only(name: str) -> None:
    stream = BUILDERS[name]()
    mutated = tiff_builder.mutate_strip_byte(stream)
    assert len(mutated) == len(stream)

    changed = [
        i for i, (before, after) in enumerate(zip(stream, mutated)) if before != after
    ]
    ranges = tiff_builder.raw_data_ranges(stream)
    assert changed == [ranges[0][0]]
    assert mutated[changed[0]] == stream[changed[0]] ^ 0xFF

    # Metadata and structure are untouched: only raw payload bytes differ.
    assert _parse(mutated) == _parse(stream)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_mutate_strip_byte_index_parameter(name: str) -> None:
    stream = BUILDERS[name]()
    mutated = tiff_builder.mutate_strip_byte(stream, index=5)
    ranges = tiff_builder.raw_data_ranges(stream)
    changed = [
        i for i, (before, after) in enumerate(zip(stream, mutated)) if before != after
    ]
    assert changed == [ranges[0][0] + 5]


def test_mutate_strip_byte_rejects_bad_index() -> None:
    stream = tiff_builder.build_tiff()
    with pytest.raises(ValueError, match="outside the raw data"):
        tiff_builder.mutate_strip_byte(stream, index=10**6)
    with pytest.raises(ValueError, match="outside the raw data"):
        tiff_builder.mutate_strip_byte(stream, index=-1)


# --- Metadata tag mutation ---


def test_set_tag_inline_preserves_image_data() -> None:
    stream = tiff_builder.build_tiff()
    mutated = tiff_builder.set_tag(
        stream, 274, tiff_builder.TYPE_SHORT, 1, tiff_builder.encode_shorts(2)
    )
    assert len(mutated) == len(stream)
    assert _raw_payload(mutated) == _raw_payload(stream)
    tags, _ = _read_ifd(mutated, 8)
    assert tags[274][2] == tiff_builder.encode_shorts(2)


def test_set_tag_out_of_line_appends_and_preserves_image_data() -> None:
    stream = tiff_builder.build_tiff()
    description = tiff_builder.encode_ascii("rewritten description that is much longer")
    mutated = tiff_builder.set_tag(
        stream, 270, tiff_builder.TYPE_ASCII, len(description), description
    )

    assert len(mutated) > len(stream)  # value appended, image data never moved
    assert _raw_payload(mutated) == _raw_payload(stream)
    assert mutated.endswith(description)

    tags, _ = _read_ifd(mutated, 8)
    assert tags[270][2] == description

    # Within the original byte range only the entry itself changed.
    entry_position = _entry_position(stream, 270, 8)
    changed = [
        i for i, (before, after) in enumerate(zip(stream, mutated)) if before != after
    ]
    assert changed
    assert all(entry_position <= i < entry_position + 12 for i in changed)


def test_set_tag_xmp_relocation() -> None:
    stream = tiff_builder.build_tiff()
    xmp = b"<x:xmpmeta>different length packet</x:xmpmeta>"
    mutated = tiff_builder.set_tag(stream, 700, tiff_builder.TYPE_BYTE, len(xmp), xmp)
    assert _raw_payload(mutated) == _raw_payload(stream)
    tags, _ = _read_ifd(mutated, 8)
    assert tags[700][2] == xmp


def test_set_tag_reaches_exif_and_gps_subifds() -> None:
    stream = tiff_builder.build_tiff()
    exif_offset = tiff_builder.ifd_offsets(stream)[1]
    gps_offset = tiff_builder.ifd_offsets(stream)[2]

    exposure = tiff_builder.encode_rational(1, 200)
    mutated = tiff_builder.set_tag(
        stream, 33434, tiff_builder.TYPE_RATIONAL, 1, exposure, ifd_index=1
    )
    exif_tags, _ = _read_ifd(mutated, exif_offset)
    assert exif_tags[33434][2] == exposure

    mutated = tiff_builder.set_tag(
        mutated, 1, tiff_builder.TYPE_ASCII, 2, b"S\x00", ifd_index=2
    )
    gps_tags, _ = _read_ifd(mutated, gps_offset)
    assert gps_tags[1][2] == b"S\x00"


def test_set_tag_dng_opcode_list() -> None:
    stream = tiff_builder.build_dng()
    original_ifd0, _ = _read_ifd(stream, 8)
    raw_offset = _longs(_parse(stream)[8][330])[0]
    original_raw_tags, _ = _read_ifd(stream, raw_offset)
    opcodes = tiff_builder.encode_opcode_list()
    mutated = tiff_builder.set_tag(
        stream,
        tiff_builder.TAG_OPCODE_LIST2,
        tiff_builder.TYPE_UNDEFINED,
        len(opcodes),
        opcodes,
        ifd_index=1,
    )
    raw_tags, _ = _read_ifd(mutated, raw_offset)
    assert raw_tags[tiff_builder.TAG_OPCODE_LIST2] == (
        tiff_builder.TYPE_UNDEFINED,
        len(opcodes),
        opcodes,
    )
    assert _parse_opcode_list(raw_tags[tiff_builder.TAG_OPCODE_LIST2]) == []
    assert (
        raw_tags[tiff_builder.TAG_OPCODE_LIST3]
        == original_raw_tags[tiff_builder.TAG_OPCODE_LIST3]
    )
    mutated_ifd0, _ = _read_ifd(mutated, 8)
    assert (
        mutated_ifd0[tiff_builder.TAG_OPCODE_LIST1]
        == original_ifd0[tiff_builder.TAG_OPCODE_LIST1]
    )
    assert _raw_payload(mutated) == _raw_payload(stream)


def test_set_tag_missing_tag_raises() -> None:
    stream = tiff_builder.build_tiff()
    with pytest.raises(ValueError, match="missing"):
        tiff_builder.set_tag(
            stream, 4096, tiff_builder.TYPE_SHORT, 1, tiff_builder.encode_shorts(1)
        )
    with pytest.raises(ValueError, match="no IFD"):
        tiff_builder.set_tag(
            stream,
            274,
            tiff_builder.TYPE_SHORT,
            1,
            tiff_builder.encode_shorts(2),
            ifd_index=9,
        )


# --- Malformed streams fail cleanly ---


def _corrupt_variant(name: str) -> bytes:
    stream = tiff_builder.build_tiff()
    if name == "empty":
        return b""
    if name == "short":
        return stream[:4]
    if name == "bad-magic":
        return b"XXXX" + stream[4:]
    if name == "ifd-past-eof":
        return stream[:4] + struct.pack("<I", 10_000) + stream[8:]
    if name == "count-overrun":
        return stream[:8] + struct.pack("<H", 65535) + stream[10:]
    if name == "truncated-ifd":
        return stream[:10]
    if name == "truncated-value":
        # Cut into the trailing out-of-line tag values (XMP packet last in
        # IFD0's blob area), so eager value reads run past the end.
        return stream[: len(stream) - 40]
    if name == "cyclic-chain":
        count = _u16(stream, 8)
        next_field = 8 + 2 + 12 * count
        return stream[:next_field] + struct.pack("<I", 8) + stream[next_field + 4 :]
    if name == "payload-past-eof":
        counts_entry = _entry_position(stream, 279, 8)
        return (
            stream[: counts_entry + 8]
            + struct.pack("<I", 10_000)
            + stream[counts_entry + 12 :]
        )
    message = f"unknown variant {name}"
    raise AssertionError(message)


CHECKS: dict[str, Callable[[bytes], Any]] = {
    "ifd_offsets": tiff_builder.ifd_offsets,
    "raw_data_ranges": tiff_builder.raw_data_ranges,
    "mutate_strip_byte": tiff_builder.mutate_strip_byte,
    "set_tag": lambda stream: tiff_builder.set_tag(
        stream, 274, tiff_builder.TYPE_SHORT, 1, tiff_builder.encode_shorts(2)
    ),
    "local-parser": _parse,
}

_ALL = tuple(sorted(CHECKS))


@pytest.mark.parametrize(
    ("name", "failing"),
    [
        ("empty", _ALL),
        ("short", _ALL),
        ("bad-magic", _ALL),
        ("ifd-past-eof", _ALL),
        ("count-overrun", _ALL),
        ("truncated-ifd", _ALL),
        ("truncated-value", _ALL),
        ("cyclic-chain", ("ifd_offsets", "set_tag", "local-parser")),
        ("payload-past-eof", ("raw_data_ranges", "mutate_strip_byte")),
    ],
)
def test_corrupt_streams_fail_cleanly(name: str, failing: tuple[str, ...]) -> None:
    stream = _corrupt_variant(name)
    for check_name in failing:
        with pytest.raises(ValueError, match=r"TIFF|IFD|offset|tag|payload"):
            CHECKS[check_name](stream)
