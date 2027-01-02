# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Synthetic TIFF-family fixture builders (specs/002 tasks.md T003).

Builds minimal, structurally valid little-endian TIFF, DNG, CR2, and ARW
byte streams with tiny synthetic strip/tile payloads so raw-format
content-hash tests need no real camera files and no image libraries
(specs/002 research.md R3). Everything is stdlib-only (``struct``) and
deterministic: building twice yields byte-identical output.

Stream layout: an 8-byte TIFF header (16 bytes for CR2), then the IFD
blocks in the order the builders pass them (2-byte entry count, 12-byte
entries sorted by tag, 4-byte next-IFD offset), then out-of-line tag
values and strip/tile payloads, word-aligned.

Mutation helpers:

- ``set_tag`` rewrites an existing metadata tag value in place. Values of
  four bytes or fewer go inline; longer values are appended at the end of
  the stream and the entry repointed, so strip/tile bytes never move
  (research R3: metadata relocation must not affect identity).
- ``mutate_strip_byte`` flips one byte of the *selected* raw image data
  (research R3 selection rules) for negative identity tests.

``ifd_offsets`` defines the canonical IFD order used to address IFDs:
breadth-first from IFD0, following the next-IFD chain before SubIFD
(330) and EXIF (34665) / GPS (34853) references. All parsing helpers
bounds-check their input and raise ``ValueError`` on malformed streams —
never ``struct.error`` or ``IndexError``.
"""

from __future__ import annotations

import collections
import dataclasses
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

TIFF_MAGIC = b"II\x2a\x00"
CR2_MARKER = b"CR"
CR2_VERSION = 2

# TIFF field types and their little-endian sizes in bytes.
TYPE_BYTE = 1
TYPE_ASCII = 2
TYPE_SHORT = 3
TYPE_LONG = 4
TYPE_RATIONAL = 5
TYPE_UNDEFINED = 7

TYPE_SIZE = {
    TYPE_BYTE: 1,
    TYPE_ASCII: 1,
    TYPE_SHORT: 2,
    TYPE_LONG: 4,
    TYPE_RATIONAL: 8,
    TYPE_UNDEFINED: 1,
}

# TIFF tags used by the builders and helpers.
TAG_NEW_SUBFILE_TYPE = 254
TAG_IMAGE_WIDTH = 256
TAG_IMAGE_LENGTH = 257
TAG_BITS_PER_SAMPLE = 258
TAG_COMPRESSION = 259
TAG_PHOTOMETRIC = 262
TAG_IMAGE_DESCRIPTION = 270
TAG_STRIP_OFFSETS = 273
TAG_ORIENTATION = 274
TAG_SAMPLES_PER_PIXEL = 277
TAG_ROWS_PER_STRIP = 278
TAG_STRIP_BYTE_COUNTS = 279
TAG_TILE_WIDTH = 322
TAG_TILE_LENGTH = 323
TAG_TILE_OFFSETS = 324
TAG_TILE_BYTE_COUNTS = 325
TAG_SUB_IFDS = 330
TAG_XMP = 700
TAG_EXPOSURE_TIME = 33434
TAG_EXIF_IFD = 34665
TAG_GPS_IFD = 34853
TAG_GPS_LATITUDE_REF = 1
TAG_EXIF_VERSION = 36864
TAG_DNG_VERSION = 50706
TAG_OPCODE_LIST1 = 51008
TAG_OPCODE_LIST2 = 51009
TAG_OPCODE_LIST3 = 51022

# PhotometricInterpretation: black-is-zero for grayscale rasters, CFA for DNG.
PHOTOMETRIC_BLACK_IS_ZERO = 1
PHOTOMETRIC_CFA = 32803

_XMP_PACKET = (
    b'<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/">l2d-synthetic</x:xmpmeta>'
)


def synth_payload(width: int, height: int, seed: int) -> bytes:
    """Render the deterministic synthetic pixel payload for a fixture.

    Args:
        width: Raster width in (single-channel) pixels.
        height: Raster height in pixels.
        seed: Per-fixture constant that varies the byte pattern.

    Returns:
        ``width * height`` bytes; equal arguments always produce equal
        bytes, and distinct seeds used by the builders never collide.
    """
    return bytes(
        (seed + 3 * x + 5 * y) % 251 for y in range(height) for x in range(width)
    )


def encode_shorts(*values: int) -> bytes:
    """Encode SHORT values (little-endian) for ``set_tag``.

    Args:
        values: The SHORT values to encode.

    Returns:
        The packed value bytes.
    """
    return b"".join(struct.pack("<H", value) for value in values)


def encode_longs(*values: int) -> bytes:
    """Encode LONG values (little-endian) for ``set_tag``.

    Args:
        values: The LONG values to encode.

    Returns:
        The packed value bytes.
    """
    return b"".join(struct.pack("<I", value) for value in values)


def encode_ascii(text: str) -> bytes:
    """Encode an ASCII value including the terminating NUL byte.

    Args:
        text: ASCII text without an embedded NUL.

    Returns:
        The encoded bytes, NUL-terminated; the TIFF count is ``len`` of
        the result.
    """
    return text.encode("ascii") + b"\x00"


def encode_rational(numerator: int, denominator: int) -> bytes:
    """Encode a RATIONAL value (two LONGs) for ``set_tag``.

    Args:
        numerator: The rational's numerator.
        denominator: The rational's denominator.

    Returns:
        The packed 8-byte value.
    """
    return struct.pack("<II", numerator, denominator)


def encode_opcode_list(*opcodes: bytes) -> bytes:
    """Encode a DNG opcode list, including its big-endian opcode count.

    DNG opcode lists are big-endian regardless of the enclosing TIFF byte
    order. Each argument must be one complete serialized opcode record
    (opcode ID, version, flags, parameter byte count, and parameters).

    Args:
        opcodes: Complete serialized opcode records.

    Returns:
        The big-endian opcode count followed by the opcode records.
    """
    return struct.pack(">I", len(opcodes)) + b"".join(opcodes)


def _trim_bounds_opcode(top: int, left: int, bottom: int, right: int) -> bytes:
    """Serialize the DNG ``TrimBounds`` opcode (ID 6) with rational bounds.

    Args:
        top: Top crop coordinate in pixels.
        left: Left crop coordinate in pixels.
        bottom: Bottom crop coordinate in pixels.
        right: Right crop coordinate in pixels.

    Returns:
        The complete serialized opcode record.
    """
    parameters = b"".join(
        struct.pack(">II", value, 1) for value in (top, left, bottom, right)
    )
    return struct.pack(">IIII", 6, 0x01000000, 0, len(parameters)) + parameters


# --- Builder internals: entry specs and the two-phase layout engine ---


@dataclasses.dataclass
class _Blob:
    """A byte range appended after the IFD blocks.

    Either a fixed payload (``data``) or the out-of-line value of an
    entry (``source_entry``), rendered once offsets are known.
    """

    data: bytes
    offset: int = -1
    source_entry: _Entry | None = None


@dataclasses.dataclass
class _Entry:
    """One 12-byte IFD entry specification.

    ``atoms`` render little-endian: literal bytes are copied verbatim and
    ``_Blob`` / ``_Ifd`` references render as 4-byte offsets. Values of
    four bytes or fewer stay inline in the entry; longer values are
    moved to a `_Blob` by the layout engine.
    """

    tag: int
    field_type: int
    count: int
    atoms: tuple[bytes | _Blob | _Ifd, ...]
    value_blob: _Blob | None = None


@dataclasses.dataclass
class _Ifd:
    """One IFD block; ``entries`` must be sorted by tag before layout."""

    entries: list[_Entry]
    next_ifd: _Ifd | None = None
    offset: int = -1


def _check(condition: bool, message: str) -> None:  # noqa: FBT001
    """Raise ``ValueError`` unless the condition holds.

    Args:
        condition: The invariant to assert.
        message: The error text used when the invariant is violated.

    Raises:
        ValueError: If ``condition`` is false.
    """
    if not condition:
        raise ValueError(message)


def _atom_size(atoms: Sequence[bytes | _Blob | _Ifd]) -> int:
    """Calculate the rendered size of a value.

    Args:
        atoms: Literal bytes and offset references.

    Returns:
        Literal byte length plus four bytes per offset reference.
    """
    return sum(len(atom) if isinstance(atom, bytes) else 4 for atom in atoms)


def _render_atoms(atoms: Sequence[bytes | _Blob | _Ifd]) -> bytes:
    """Render value atoms as literal bytes and LONG offset references.

    Args:
        atoms: Literal bytes and offset references.

    Returns:
        The rendered value bytes.
    """
    parts: list[bytes] = []
    for atom in atoms:
        if isinstance(atom, bytes):
            parts.append(atom)
        else:
            parts.append(encode_longs(atom.offset))
    return b"".join(parts)


def _render_entry(entry: _Entry) -> bytes:
    """Serialize one 12-byte IFD entry with its value field.

    Args:
        entry: The entry to serialize.

    Returns:
        The packed entry and its inline or out-of-line value reference.
    """
    if entry.value_blob is not None:
        field = encode_longs(entry.value_blob.offset)
    else:
        field = _render_atoms(entry.atoms).ljust(4, b"\x00")
    return struct.pack("<HHI", entry.tag, entry.field_type, entry.count) + field


def _sorted_entries(entries: Sequence[_Entry]) -> list[_Entry]:
    """Sort entries by tag (TIFF requires ascending order).

    Args:
        entries: The entries to sort.

    Returns:
        A new list ordered by ascending tag number.
    """
    return sorted(entries, key=lambda entry: entry.tag)


def _layout(
    header: bytes,
    ifds: Sequence[_Ifd],
    header_fixups: Sequence[tuple[int, _Blob | _Ifd]],
) -> bytes:
    """Assign offsets, then serialize header, IFD blocks, and blobs.

    Args:
        header: The 8- or 16-byte header bytes; fixup positions refer to
            offsets inside it.
        ifds: Every IFD of the stream in physical order; entries must be
            sorted by tag.
        header_fixups: ``(position, reference)`` pairs; each reference's
            resolved offset is patched into the header at ``position``
            as a LONG.

    Returns:
        The serialized stream.
    """
    ordered_blobs: list[_Blob] = []
    seen_blobs: set[int] = set()

    def register(blob: _Blob) -> None:
        if id(blob) not in seen_blobs:
            seen_blobs.add(id(blob))
            ordered_blobs.append(blob)

    for ifd in ifds:
        for entry in ifd.entries:
            for atom in entry.atoms:
                if isinstance(atom, _Blob):
                    register(atom)
            if _atom_size(entry.atoms) > 4:
                entry.value_blob = _Blob(b"", source_entry=entry)
                seen_blobs.add(id(entry.value_blob))
                ordered_blobs.append(entry.value_blob)

    cursor = len(header)
    for ifd in ifds:
        if cursor % 2:
            cursor += 1
        ifd.offset = cursor
        cursor += 2 + 12 * len(ifd.entries) + 4
    for blob in ordered_blobs:
        if cursor % 2:
            cursor += 1
        blob.offset = cursor
        cursor += (
            _atom_size(blob.source_entry.atoms) if blob.source_entry else len(blob.data)
        )

    out = bytearray(header)
    for ifd in ifds:
        _pad_to(out, ifd.offset)
        out += struct.pack("<H", len(ifd.entries))
        for entry in ifd.entries:
            out += _render_entry(entry)
        out += encode_longs(ifd.next_ifd.offset if ifd.next_ifd is not None else 0)
    for blob in ordered_blobs:
        _pad_to(out, blob.offset)
        if blob.source_entry is not None:
            out += _render_atoms(blob.source_entry.atoms)
        else:
            out += blob.data
    for position, reference in header_fixups:
        out[position : position + 4] = encode_longs(reference.offset)
    return bytes(out)


def _pad_to(out: bytearray, offset: int) -> None:
    """Extend ``out`` with zero bytes until it reaches ``offset``."""
    if len(out) < offset:
        out.extend(b"\x00" * (offset - len(out)))


# --- Builder-side tag helpers (shared by the four format builders) ---


def _exif_ifd() -> _Ifd:
    """Build a minimal EXIF sub-IFD (ExposureTime + ExifVersion).

    Returns:
        An IFD with the EXIF mutation targets.
    """
    return _Ifd(
        _sorted_entries([
            _Entry(
                TAG_EXPOSURE_TIME,
                TYPE_RATIONAL,
                1,
                (encode_longs(1), encode_longs(100)),
            ),
            _Entry(TAG_EXIF_VERSION, TYPE_UNDEFINED, 4, (b"0232",)),
        ])
    )


def _gps_ifd() -> _Ifd:
    """Build a minimal GPS sub-IFD (GPSLatitudeRef only).

    Returns:
        An IFD with the GPS mutation target.
    """
    return _Ifd([_Entry(TAG_GPS_LATITUDE_REF, TYPE_ASCII, 2, (b"N\x00",))])


def _basic_metadata_entries(description: str) -> list[_Entry]:
    """Build the metadata tags every builder's IFD0 carries.

    Args:
        description: The ImageDescription value.

    Returns:
        Entries for the common metadata mutation targets.
    """
    description_value = encode_ascii(description)
    return [
        _Entry(
            TAG_IMAGE_DESCRIPTION,
            TYPE_ASCII,
            len(description_value),
            (description_value,),
        ),
        _Entry(TAG_ORIENTATION, TYPE_SHORT, 1, (encode_shorts(1),)),
        _Entry(TAG_XMP, TYPE_BYTE, len(_XMP_PACKET), (_XMP_PACKET,)),
    ]


def _metadata_entries(description: str, exif: _Ifd, gps: _Ifd) -> list[_Entry]:
    """Build IFD0 metadata including EXIF and GPS pointers.

    Args:
        description: The ImageDescription value.
        exif: The EXIF sub-IFD to reference.
        gps: The GPS sub-IFD to reference.

    Returns:
        Entries for the common metadata and sub-IFD pointers.
    """
    return [
        *_basic_metadata_entries(description),
        _Entry(TAG_EXIF_IFD, TYPE_LONG, 1, (exif,)),
        _Entry(TAG_GPS_IFD, TYPE_LONG, 1, (gps,)),
    ]


def _geometry_entries(
    width: int,
    height: int,
    payload: _Blob,
    photometric: int = PHOTOMETRIC_BLACK_IS_ZERO,
) -> list[_Entry]:
    """Build uncompressed single-strip geometry tags.

    Args:
        width: Image width in pixels.
        height: Image height in pixels.
        payload: The strip payload reference.
        photometric: PhotometricInterpretation value.

    Returns:
        Geometry entries referencing ``payload``.
    """
    return [
        _Entry(TAG_IMAGE_WIDTH, TYPE_SHORT, 1, (encode_shorts(width),)),
        _Entry(TAG_IMAGE_LENGTH, TYPE_SHORT, 1, (encode_shorts(height),)),
        _Entry(TAG_BITS_PER_SAMPLE, TYPE_SHORT, 1, (encode_shorts(8),)),
        _Entry(TAG_COMPRESSION, TYPE_SHORT, 1, (encode_shorts(1),)),
        _Entry(TAG_PHOTOMETRIC, TYPE_SHORT, 1, (encode_shorts(photometric),)),
        _Entry(TAG_STRIP_OFFSETS, TYPE_LONG, 1, (payload,)),
        _Entry(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 1, (encode_shorts(1),)),
        _Entry(TAG_ROWS_PER_STRIP, TYPE_SHORT, 1, (encode_shorts(height),)),
        _Entry(TAG_STRIP_BYTE_COUNTS, TYPE_LONG, 1, (encode_longs(len(payload.data)),)),
    ]


# --- Format builders ---


def build_tiff() -> bytes:
    """Build a minimal single-IFD, uncompressed TIFF with one strip.

    The IFD carries the mutation targets (270, 274, 700) plus EXIF and
    GPS sub-IFD pointers (34665, 34853) and one 16x8 synthetic strip.

    Returns:
        The serialized stream; deterministic across calls.
    """
    strip = _Blob(synth_payload(16, 8, seed=11))
    exif = _exif_ifd()
    gps = _gps_ifd()
    ifd0 = _Ifd(
        _sorted_entries([
            *_geometry_entries(16, 8, strip),
            *_metadata_entries("l2d synthetic tiff", exif, gps),
        ])
    )
    header = TIFF_MAGIC + encode_longs(8)
    return _layout(header, [ifd0, exif, gps], [(4, ifd0)])


def build_dng() -> bytes:
    """Build a minimal DNG with full-resolution and reduced-resolution SubIFDs.

    IFD0 carries DNGVersion, OpcodeList1 (51008), and a SubIFDs (330)
    pointer to a full-resolution raw SubIFD (strips, OpcodeList2 51009
    and OpcodeList3 51022) and a reduced-resolution SubIFD that the
    content hash must skip (research R3).

    Returns:
        The serialized stream; deterministic across calls.
    """
    raw = synth_payload(8, 6, seed=23)
    preview = synth_payload(4, 3, seed=29)
    raw_strip = _Blob(raw)
    preview_strip = _Blob(preview)
    opcodes1 = _Blob(encode_opcode_list(_trim_bounds_opcode(0, 0, 6, 8)))
    opcodes2 = _Blob(encode_opcode_list(_trim_bounds_opcode(0, 0, 6, 7)))
    opcodes3 = _Blob(encode_opcode_list(_trim_bounds_opcode(0, 0, 3, 4)))
    raw_ifd = _Ifd(
        _sorted_entries([
            _Entry(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, (encode_longs(0),)),
            *_geometry_entries(8, 6, raw_strip, photometric=PHOTOMETRIC_CFA),
            _Entry(
                TAG_OPCODE_LIST2,
                TYPE_UNDEFINED,
                len(opcodes2.data),
                (opcodes2,),
            ),
            _Entry(
                TAG_OPCODE_LIST3,
                TYPE_UNDEFINED,
                len(opcodes3.data),
                (opcodes3,),
            ),
        ])
    )
    preview_ifd = _Ifd(
        _sorted_entries([
            _Entry(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, (encode_longs(1),)),
            *_geometry_entries(4, 3, preview_strip),
        ])
    )
    exif = _exif_ifd()
    gps = _gps_ifd()
    ifd0 = _Ifd(
        _sorted_entries([
            *_metadata_entries("l2d synthetic dng", exif, gps),
            _Entry(TAG_DNG_VERSION, TYPE_BYTE, 4, (b"\x01\x04\x00\x00",)),
            _Entry(TAG_SUB_IFDS, TYPE_LONG, 2, (raw_ifd, preview_ifd)),
            _Entry(
                TAG_OPCODE_LIST1,
                TYPE_UNDEFINED,
                len(opcodes1.data),
                (opcodes1,),
            ),
        ])
    )
    header = TIFF_MAGIC + encode_longs(8)
    return _layout(header, [ifd0, raw_ifd, preview_ifd, exif, gps], [(4, ifd0)])


def build_cr2() -> bytes:
    """Build a minimal CR2: 16-byte header and four chained IFDs.

    The header carries the ``CR`` marker at offset 8 and the raw-IFD
    offset at offset 12 (research R3). IFD0 holds a thumbnail strip,
    IFD1 a preview strip, IFD2 is empty, and IFD3 holds the raw strip
    the content hash must select.

    Returns:
        The serialized stream; deterministic across calls.
    """
    thumbnail = _Blob(synth_payload(8, 4, seed=31))
    preview = _Blob(synth_payload(6, 3, seed=37))
    raw = _Blob(synth_payload(16, 8, seed=41))
    ifd0 = _Ifd(
        _sorted_entries([
            *_geometry_entries(8, 4, thumbnail),
            *_basic_metadata_entries("l2d synthetic cr2"),
        ])
    )
    ifd1 = _Ifd(_sorted_entries(_geometry_entries(6, 3, preview)))
    ifd2 = _Ifd([])
    ifd3 = _Ifd(_sorted_entries(_geometry_entries(16, 8, raw)))
    ifd0.next_ifd = ifd1
    ifd1.next_ifd = ifd2
    ifd2.next_ifd = ifd3
    header = (
        TIFF_MAGIC
        + encode_longs(16)
        + CR2_MARKER
        + encode_shorts(CR2_VERSION)
        + encode_longs(0)
    )
    return _layout(header, [ifd0, ifd1, ifd2, ifd3], [(4, ifd0), (12, ifd3)])


def build_arw() -> bytes:
    """Build a minimal ARW: IFD0 with a raw SubIFD carrying strip AND tile tags.

    The raw SubIFD (research R3) contains both strip (273/279) and tile
    (322/323/324/325) tags over different payloads, so tests can verify
    that tile data is selected when the tile tags are complete and that
    strip bytes alone are not hashed. The raw raster is 8x4 pixels and is
    covered by one valid 16x16 tile.

    Returns:
        The serialized stream; deterministic across calls.
    """
    strip = _Blob(synth_payload(8, 4, seed=43))
    tile = _Blob(synth_payload(16, 16, seed=47))
    raw_ifd = _Ifd(
        _sorted_entries([
            _Entry(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, (encode_longs(0),)),
            *_geometry_entries(8, 4, strip),
            _Entry(TAG_TILE_WIDTH, TYPE_SHORT, 1, (encode_shorts(16),)),
            _Entry(TAG_TILE_LENGTH, TYPE_SHORT, 1, (encode_shorts(16),)),
            _Entry(TAG_TILE_OFFSETS, TYPE_LONG, 1, (tile,)),
            _Entry(TAG_TILE_BYTE_COUNTS, TYPE_LONG, 1, (encode_longs(len(tile.data)),)),
        ])
    )
    exif = _exif_ifd()
    gps = _gps_ifd()
    ifd0 = _Ifd(
        _sorted_entries([
            *_metadata_entries("l2d synthetic arw", exif, gps),
            _Entry(TAG_SUB_IFDS, TYPE_LONG, 1, (raw_ifd,)),
        ])
    )
    header = TIFF_MAGIC + encode_longs(8)
    return _layout(header, [ifd0, raw_ifd, exif, gps], [(4, ifd0)])


# --- Reading helpers: bounds-checked parsing for mutation tests ---


@dataclasses.dataclass(frozen=True)
class _RawEntry:
    """One parsed IFD entry with its value bytes."""

    tag: int
    field_type: int
    count: int
    value: bytes


def _u16(stream: bytes, offset: int) -> int:
    """Read a bounds-checked little-endian uint16.

    Args:
        stream: The TIFF-family bytes.
        offset: Byte offset of the value.

    Returns:
        The decoded unsigned 16-bit integer.
    """
    _check(offset >= 0 and offset + 2 <= len(stream), f"offset {offset} out of range")
    value: int = struct.unpack_from("<H", stream, offset)[0]
    return value


def _u32(stream: bytes, offset: int) -> int:
    """Read a bounds-checked little-endian uint32.

    Args:
        stream: The TIFF-family bytes.
        offset: Byte offset of the value.

    Returns:
        The decoded unsigned 32-bit integer.
    """
    _check(offset >= 0 and offset + 4 <= len(stream), f"offset {offset} out of range")
    value: int = struct.unpack_from("<I", stream, offset)[0]
    return value


def _check_header(stream: bytes) -> None:
    """Validate the little-endian TIFF header magic."""
    _check(len(stream) >= 8, "stream too short for a TIFF header")
    _check(stream[:4] == TIFF_MAGIC, "missing little-endian TIFF magic")


def _read_ifd(stream: bytes, offset: int) -> tuple[tuple[_RawEntry, ...], int]:
    """Read one IFD: its entries and the next-IFD offset.

    Args:
        stream: The TIFF-family bytes.
        offset: The IFD's offset within the stream.

    Returns:
        The entries (in file order) and the next-IFD offset.

    Raises:
        ValueError: The IFD or any entry value is out of bounds or uses
            an unknown field type.
    """
    if offset < 8:
        message = f"IFD offset {offset} inside the header"
        raise ValueError(message)
    count = _u16(stream, offset)
    end = offset + 2 + 12 * count + 4
    _check(end <= len(stream), f"IFD at {offset} runs past the end of the stream")
    entries: list[_RawEntry] = []
    for index in range(count):
        position = offset + 2 + 12 * index
        tag = _u16(stream, position)
        field_type = _u16(stream, position + 2)
        entry_count = _u32(stream, position + 4)
        _check(field_type in TYPE_SIZE, f"unknown field type {field_type} in tag {tag}")
        size = TYPE_SIZE[field_type] * entry_count
        if size <= 4:
            value = stream[position + 8 : position + 8 + size]
        else:
            value_offset = _u32(stream, position + 8)
            _check(
                value_offset + size <= len(stream),
                f"value of tag {tag} at {value_offset} runs past the end of the stream",
            )
            value = stream[value_offset : value_offset + size]
        entries.append(_RawEntry(tag, field_type, entry_count, value))
    return tuple(entries), _u32(stream, offset + 2 + 12 * count)


def _unpack_longs(entry: _RawEntry) -> list[int]:
    """Unpack a LONG-array entry value.

    Args:
        entry: The parsed entry to unpack.

    Returns:
        The entry's little-endian LONG values.
    """
    _check(entry.field_type == TYPE_LONG, f"tag {entry.tag} is not a LONG array")
    _check(len(entry.value) == 4 * entry.count, f"tag {entry.tag} value size mismatch")
    return list(struct.unpack(f"<{entry.count}I", entry.value))


def ifd_offsets(stream: bytes) -> list[int]:
    """List every IFD offset in the canonical traversal order.

    Order: breadth-first from IFD0, following the next-IFD chain before
    SubIFD (330) and EXIF (34665) / GPS (34853) references. Example: a
    plain TIFF yields ``[IFD0, EXIF, GPS]``, CR2 yields its four-IFD
    chain, and DNG yields ``[IFD0, raw, reduced, EXIF, GPS]``.

    Args:
        stream: Builder-produced or mutated TIFF-family bytes.

    Returns:
        The IFD offsets in canonical order.

    Raises:
        ValueError: The stream is malformed or contains an IFD cycle.
    """
    _check_header(stream)
    offsets: list[int] = []
    seen: set[int] = set()
    pending = collections.deque([_u32(stream, 4)])
    while pending:
        offset = pending.popleft()
        if offset in seen:
            message = f"cyclic IFD reference at {offset}"
            raise ValueError(message)
        seen.add(offset)
        offsets.append(offset)
        entries, next_offset = _read_ifd(stream, offset)
        if next_offset:
            pending.append(next_offset)
        for entry in entries:
            if entry.tag in {TAG_SUB_IFDS, TAG_EXIF_IFD, TAG_GPS_IFD}:
                pending.extend(_unpack_longs(entry))
    return offsets


def _subfile_type(entries: Sequence[_RawEntry]) -> int:
    """Read NewSubfileType from IFD entries.

    Args:
        entries: The IFD entries to inspect.

    Returns:
        The NewSubfileType value, or zero when the tag is absent.
    """
    entry = next((item for item in entries if item.tag == TAG_NEW_SUBFILE_TYPE), None)
    if entry is None:
        return 0
    _check(
        entry.field_type == TYPE_LONG and entry.count == 1,
        "malformed NewSubfileType tag",
    )
    value: int = struct.unpack("<I", entry.value)[0]
    return value


def _ranges_from_entries(
    stream: bytes, entries: Sequence[_RawEntry]
) -> list[tuple[int, int]]:
    """Extract strip/tile byte ranges from one IFD per research R3.

    Tiles win when all four tile tags are present (never strips and
    tiles together); otherwise strips are used.

    Args:
        stream: The TIFF-family bytes.
        entries: The IFD entries to inspect.

    Returns:
        ``(offset, length)`` pairs in strip/tile order.

    Raises:
        ValueError: The IFD has no complete strip or tile data.
    """
    by_tag = {entry.tag: entry for entry in entries}
    if all(
        tag in by_tag
        for tag in (
            TAG_TILE_WIDTH,
            TAG_TILE_LENGTH,
            TAG_TILE_OFFSETS,
            TAG_TILE_BYTE_COUNTS,
        )
    ):
        offsets = _unpack_longs(by_tag[TAG_TILE_OFFSETS])
        counts = _unpack_longs(by_tag[TAG_TILE_BYTE_COUNTS])
    elif TAG_STRIP_OFFSETS in by_tag and TAG_STRIP_BYTE_COUNTS in by_tag:
        offsets = _unpack_longs(by_tag[TAG_STRIP_OFFSETS])
        counts = _unpack_longs(by_tag[TAG_STRIP_BYTE_COUNTS])
    else:
        message = "IFD has neither strip nor tile data"
        raise ValueError(message)
    _check(len(offsets) == len(counts), "offset/count length mismatch")
    ranges = list(zip(offsets, counts))
    for offset, length in ranges:
        _check(
            offset + length <= len(stream),
            f"payload at {offset} + {length} runs past the end of the stream",
        )
    return ranges


def raw_data_ranges(stream: bytes) -> list[tuple[int, int]]:
    """Locate the raw image-data byte ranges per the research R3 selection.

    CR2 uses the raw IFD pointed to by the header offset at byte 12;
    otherwise a SubIFD whose NewSubfileType bit 0 is clear is preferred
    over IFD0, so reduced-resolution previews are skipped.

    Args:
        stream: Builder-produced or mutated TIFF-family bytes.

    Returns:
        ``(offset, length)`` pairs in logical strip/tile order.

    Raises:
        ValueError: The stream is malformed, has no raw data, or the raw
            data lies outside the stream.
    """
    _check_header(stream)
    if len(stream) >= 16 and stream[8:10] == CR2_MARKER:
        entries, _ = _read_ifd(stream, _u32(stream, 12))
        return _ranges_from_entries(stream, entries)
    ifd_offset = _u32(stream, 4)
    entries, _ = _read_ifd(stream, ifd_offset)
    sub_ifds = next((entry for entry in entries if entry.tag == TAG_SUB_IFDS), None)
    if sub_ifds is not None:
        for sub_offset in _unpack_longs(sub_ifds):
            sub_entries, _ = _read_ifd(stream, sub_offset)
            if (_subfile_type(sub_entries) & 1) == 0:
                return _ranges_from_entries(stream, sub_entries)
        message = "no full-resolution SubIFD found"
        raise ValueError(message)
    return _ranges_from_entries(stream, entries)


def mutate_strip_byte(stream: bytes, *, index: int = 0, xor: int = 0xFF) -> bytes:
    """Flip one byte of the selected raw strip/tile data.

    Negative identity test helper: the mutation changes image bytes
    only, so a metadata-stripped content hash must change (research R3).

    Args:
        stream: Builder-produced or mutated TIFF-family bytes.
        index: Byte position within the concatenated raw data.
        xor: Bit mask XOR-ed into the targeted byte.

    Returns:
        The mutated stream; the same length as the input.

    Raises:
        ValueError: The stream is malformed or ``index`` is outside the
            raw data.
    """
    if index < 0:
        message = f"index {index} outside the raw data"
        raise ValueError(message)
    ranges = raw_data_ranges(stream)
    position = index
    absolute = -1
    for offset, length in ranges:
        if position < length:
            absolute = offset + position
            break
        position -= length
    _check(absolute >= 0, f"index {index} outside the raw data")
    mutated = bytearray(stream)
    mutated[absolute] ^= xor
    return bytes(mutated)


def set_tag(
    stream: bytes,
    tag: int,
    field_type: int,
    count: int,
    value: bytes,
    *,
    ifd_index: int = 0,
) -> bytes:
    """Rewrite one metadata tag value without moving strip/tile bytes.

    The tag must already exist in the target IFD (the builders pre-create
    the mutation targets: 270, 274, 700, 34665, 34853 and, in DNG's raw
    SubIFD, the opcode lists). Values of four bytes or fewer are written
    inline; longer values are appended at the end of the stream and the
    entry repointed — image data never moves (research R3 metadata
    relocation).

    Args:
        stream: Builder-produced or mutated TIFF-family bytes.
        tag: The TIFF tag to rewrite.
        field_type: The new TIFF field type.
        count: The new value count.
        value: The rendered value bytes (use the ``encode_*`` helpers).
        ifd_index: Index into ``ifd_offsets`` ordering (0 is IFD0).

    Returns:
        The rewritten stream.

    Raises:
        ValueError: The stream is malformed or the tag is missing.
    """
    offsets = ifd_offsets(stream)
    if not 0 <= ifd_index < len(offsets):
        message = f"no IFD {ifd_index} in a stream of {len(offsets)} IFDs"
        raise ValueError(message)
    ifd_offset = offsets[ifd_index]
    entries, _ = _read_ifd(stream, ifd_offset)
    entry_position = -1
    for index, entry in enumerate(entries):
        if entry.tag == tag:
            entry_position = ifd_offset + 2 + 12 * index
            break
    _check(entry_position >= 0, f"tag {tag} missing from IFD {ifd_index}")
    out = bytearray(stream)
    if len(value) <= 4:
        field = value.ljust(4, b"\x00")
    else:
        value_offset = len(out) + (len(out) % 2)
        out.extend(b"\x00" * (value_offset - len(out)))
        out.extend(value)
        field = encode_longs(value_offset)
    out[entry_position : entry_position + 12] = (
        struct.pack("<HHI", tag, field_type, count) + field
    )
    return bytes(out)
