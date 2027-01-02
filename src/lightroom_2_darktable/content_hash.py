# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: PLR2004, DOC502
"""Metadata-stripped content identity hash (specs/002 tasks.md T008).

A versioned, length-framed canonical hash over the image-data bytes
(research R1):

``SHA256("l2d-content-hash\\0" || version || format || canonical fields)``

Every field is prefixed by its 64-bit little-endian length, removing
concatenation ambiguity. Metadata-only rewrites never change identity
while any change to the compressed image data does:

- **JPEG** (research R2): a marker-walk keeps DQT/DHT/DAC/DRI/DNL, every
  SOFn, SOS headers, JFIF APP0, ICC APP2, and Adobe APP14 plus every
  entropy-coded scan byte (``FF00`` stuffing and restart markers
  preserved, ``FF`` fill bytes canonicalized away). EXIF/XMP/IPTC APPn
  segments and COM are dropped, which also drops EXIF's embedded
  thumbnail. Progressive/multi-scan files and metadata inserted between
  scans are handled by walking each scan until its terminating marker.
- **PNG** (research R4): signature, lengths, and CRCs are validated;
  ``IHDR``/``PLTE``, the rendering ancillary chunks, and the
  concatenated ``IDAT`` zlib stream are hashed; text/EXIF/time/unknown
  ancillary chunks are dropped; unknown critical chunks and APNG
  animation data are errors.
- **TIFF family** (research R3): the IFD graph is parsed with
  bounds-checked offsets; image data is extracted from the raw
  IFD/SubIFD selection (CR2 raw IFD3 via the header, full-resolution
  SubIFDs for DNG/ARW, IFD0 rasters for plain TIFF) and hashed in
  logical strip/tile order, alongside a canonical technical-tag
  profile that includes the DNG opcode lists. Descriptive, EXIF, GPS,
  XMP, orientation, resolution, and pointer tags are never hashed.

Unsupported or damaged containers raise :class:`ContentHashError`
(research R5) — never a silent whole-file SHA-256 fallback, which would
let metadata differences through or mask corruption. Callers record the
failure as the ``hash-error`` status (bucket 7, FR-005). Stdlib only,
no new runtime dependency, so the same parser ships to the remote
node-local indexers (constitution Principle V); large byte ranges
stream in MiB chunks.
"""

from __future__ import annotations

import collections
import dataclasses
import hashlib
import os
import struct
import typing
import zlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Sequence

MAGIC = b"l2d-content-hash\x00"
VERSION = 1
_CHUNK = 1024 * 1024

JPEG_SOI = b"\xff\xd8"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
TIFF_MAGIC = 42
CR2_MARKER = b"CR"

# Standalone JPEG bytes that carry no length field (R2). FF00 stuffing,
# restart markers, and TEM are meaningful only inside entropy-coded
# data; outside a scan they mean damage.
_JPEG_TEM = 0x01
_JPEG_RST0 = 0xD0
_JPEG_RST7 = 0xD7
_JPEG_EOI = 0xD9
_JPEG_SOS = 0xDA
_JPEG_COM = 0xFE

# Length-delimited JPEG segments kept verbatim (R2): quantization,
# Huffman, arithmetic-conditioning, restart-interval, and
# number-of-lines tables, plus every SOFn variant.
_JPEG_TABLE_MARKERS = frozenset({0xDB, 0xC4, 0xCC, 0xDD, 0xDC})
_JPEG_SOF_MARKERS = frozenset({
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
})

# Rendering-relevant JPEG APP identifiers (R2): every other APPn
# segment and COM is metadata and dropped.
_JFIF_IDENTIFIER = b"JFIF\x00"
_ICC_IDENTIFIER = b"ICC_PROFILE\x00"
_ADOBE_IDENTIFIER = b"Adobe"

# PNG ancillary chunks that affect rendering and stay in the hash (R4).
_PNG_KEPT_ANCILLARY = frozenset({
    b"tRNS",
    b"iCCP",
    b"sRGB",
    b"gAMA",
    b"cHRM",
    b"sBIT",
    b"bKGD",
    b"hIST",
    b"sPLT",
})
# PNG ancillary chunks known to be pure metadata and dropped (R4);
# unknown ancillary chunks are dropped too, unknown critical ones error.
_PNG_DROPPED_ANCILLARY = frozenset({
    b"tEXt",
    b"zTXt",
    b"iTXt",
    b"eXIf",
    b"tIME",
    b"pHYs",
})
_PNG_ANIMATION_CHUNK = b"acTL"

# TIFF field types and their value sizes in bytes (either byte order).
_TIFF_TYPE_SIZE = {
    1: 1,
    2: 1,
    3: 2,
    4: 4,
    5: 8,
    6: 1,
    7: 1,
    8: 2,
    9: 4,
    10: 8,
    11: 4,
    12: 8,
    13: 4,
}
_TIFF_OFFSET_TYPES = frozenset({3, 4, 13})

# TIFF tags used for selection and detection (research R3).
_TAG_NEW_SUBFILE_TYPE = 254
_TAG_STRIP_OFFSETS = 273
_TAG_TILE_WIDTH = 322
_TAG_TILE_LENGTH = 323
_TAG_TILE_OFFSETS = 324
_TAG_TILE_BYTE_COUNTS = 325
_TAG_SUB_IFDS = 330
_TAG_DNG_VERSION = 50706
_NEW_SUBFILE_TYPE_REDUCED = 1

# Canonical technical/raster tag profile (research R3): geometry,
# compression, colorimetry, and raw-layout tags plus the DNG opcode
# lists (they affect raw processing). Descriptive/EXIF/GPS/XMP/IPTC/
# orientation/resolution tags and strip/tile offset pointers are never
# hashed — metadata relocation must not change identity.
_PROFILE_TAGS = frozenset({
    256,
    257,
    258,
    259,
    262,
    277,
    278,
    284,
    317,
    320,
    322,
    323,
    339,
    50710,
    50711,
    50717,
    50721,
    51008,
    51009,
    51022,
})


class ContentHashError(ValueError):
    """An unsupported or damaged image container (research R5).

    The message names the offset and the problem so ``hash-error``
    triage (bucket 7, FR-005) can tell corruption from an unsupported
    format. Never caught to fall back to a whole-file SHA-256: a silent
    fallback would assert identity on data that was never parsed.
    """


# --- Byte sources: bounds-checked random access over memory or files ---


class _Source:
    """Bounds-checked random access over one image's bytes.

    ``read`` slices are validated against ``size`` so the parsers below
    report a :class:`ContentHashError` instead of an ``IndexError`` or
    ``struct.error`` on damaged input.
    """

    def __init__(self, size: int) -> None:
        """Record the source's size.

        Args:
            size: Total byte count available to :meth:`read`.
        """
        self.size = size

    def read(self, offset: int, length: int) -> bytes:
        """Read ``length`` bytes at ``offset``.

        Args:
            offset: Byte offset to read from.
            length: Number of bytes to read.

        Returns:
            The requested bytes.

        Raises:
            ContentHashError: The range is negative or runs past the
                end of the source.
        """
        if offset < 0 or length < 0 or offset + length > self.size:
            msg = f"range {offset}+{length} runs past the end of the stream ({self.size} bytes)"
            raise ContentHashError(msg)
        return self._read(offset, length)

    def _read(self, offset: int, length: int) -> bytes:
        raise NotImplementedError


class _BytesSource(_Source):
    """A :class:`_Source` over in-memory bytes."""

    def __init__(self, data: bytes) -> None:
        """Wrap ``data``.

        Args:
            data: The complete image bytes.
        """
        super().__init__(len(data))
        self._data = data

    def _read(self, offset: int, length: int) -> bytes:
        value: bytes = self._data[offset : offset + length]
        return value


class _FileSource(_Source):
    """A :class:`_Source` over an open binary file handle."""

    def __init__(self, handle: typing.BinaryIO) -> None:
        """Wrap ``handle`` and stat its size.

        Args:
            handle: An open binary file object (``open(path, "rb")``).

        Raises:
            ContentHashError: The file's size cannot be determined.
        """
        try:
            size: int = os.fstat(handle.fileno()).st_size
        except OSError as error:
            msg = f"cannot stat input file: {error}"
            raise ContentHashError(msg) from error
        super().__init__(size)
        self._handle = handle

    def _read(self, offset: int, length: int) -> bytes:
        self._handle.seek(offset)
        data = self._handle.read(length)
        if len(data) != length:
            msg = f"file shrank while hashing (wanted {length} bytes at {offset})"
            raise ContentHashError(msg)
        return data


# --- Canonical hash builder (research R1: length-framed fields) ---


class _ScanCanonicalizer:
    """Stream entropy-coded scan bytes, dropping ``FF`` fill bytes (R2).

    Inside a scan every ``FF`` is followed by ``FF00`` stuffing, a
    restart/TEM marker (all kept), or a marker (fill run). ``FF`` bytes
    directly followed by another ``FF`` are fill and dropped; a lone
    trailing ``FF`` at the end of the scan range is part of the fill
    run before the terminating marker and is dropped by :meth:`finish`.
    """

    def __init__(self) -> None:
        self._carry = b""
        self.emitted = 0

    def feed(self, data: bytes) -> bytes:
        """Process one chunk of scan bytes.

        Args:
            data: The next raw chunk of the scan range.

        Returns:
            The canonical bytes for this chunk (fill removed).
        """
        buffer = self._carry + data
        out = bytearray()
        index = 0
        end = len(buffer)
        while index < end:
            byte = buffer[index]
            if byte != 0xFF:
                out.append(byte)
                index += 1
                continue
            if index + 1 == end:
                # Lone trailing FF: decided once the next chunk (or the
                # terminating marker, via finish) is visible.
                break
            following = buffer[index + 1]
            if following == 0xFF:
                index += 1  # fill byte: dropped from the canonical scan
            else:
                out += buffer[index : index + 2]  # stuffing / restart / TEM
                index += 2
        self._carry = buffer[index:]
        canonical = bytes(out)
        self.emitted += len(canonical)
        return canonical

    def finish(self) -> bytes:
        """Drop any lone trailing ``FF`` carry (it was fill, R2).

        Returns:
            The remaining canonical bytes (always empty — the scan
            range never ends on a meaningful ``FF``).
        """
        if self._carry:
            # A trailing lone FF in the range is the fill run's last
            # byte; the marker's own FF sits outside the range.
            self._carry = b""
        return b""


class _CanonicalHash:
    """SHA-256 over the versioned length-framed canonical form (R1).

    Fields are fed as ``u64(length) || bytes``; ranges may be streamed
    from a :class:`_Source` in MiB chunks so large strips, tiles, and
    scans never need to fit in memory.
    """

    def __init__(self, image_format: str) -> None:
        """Start the digest with magic, version, and format label.

        Args:
            image_format: Format label (``jpeg``, ``png``, ``tiff``,
                ``dng``, or ``cr2``).
        """
        self._digest = hashlib.sha256()
        self._digest.update(MAGIC)
        self.field(struct.pack("<I", VERSION))
        self.field(image_format.encode("ascii"))

    def field(self, data: bytes) -> None:
        """Feed one length-framed field.

        Args:
            data: The field's bytes.
        """
        self._digest.update(struct.pack("<Q", len(data)))
        self._digest.update(data)

    def ranges_field(
        self, source: _Source, ranges: Sequence[tuple[int, int]], prefix: bytes = b""
    ) -> None:
        """Feed one length-framed field drawn from source ranges.

        The frame covers ``prefix`` plus every range's bytes, so the
        PNG IDAT concatenation (R4) and TIFF strip/tile runs (R3) hash
        in logical order with length prefixes. Data is streamed in MiB
        chunks (research R1).

        Args:
            source: The bytes to read from.
            ranges: ``(offset, length)`` pairs in logical order.
            prefix: Fixed bytes hashed first (e.g. a chunk type).

        Raises:
            ContentHashError: A range runs past the end of the source.
        """
        total = len(prefix) + sum(length for _, length in ranges)
        self._digest.update(struct.pack("<Q", total))
        self._digest.update(prefix)
        for offset, length in ranges:
            position = offset
            while position < offset + length:
                chunk = source.read(position, min(_CHUNK, offset + length - position))
                self._digest.update(chunk)
                position += len(chunk)

    def scan_field(
        self, source: _Source, start: int, end: int, canonical_length: int
    ) -> None:
        """Feed one canonicalized scan field (R2 fill removal).

        Args:
            source: The bytes to read from.
            start: First byte of the scan range.
            end: One past the last byte (the offset of the terminating
                marker's ``FF``).
            canonical_length: Fill-free byte count from the scan walk.

        Raises:
            ContentHashError: The canonicalized bytes do not match the
                length computed during the scan walk.
        """
        self._digest.update(struct.pack("<Q", canonical_length))
        canonicalizer = _ScanCanonicalizer()
        position = start
        while position < end:
            chunk = source.read(position, min(_CHUNK, end - position))
            self._digest.update(canonicalizer.feed(chunk))
            position += len(chunk)
        self._digest.update(canonicalizer.finish())
        if canonicalizer.emitted != canonical_length:
            msg = (
                f"scan canonicalization mismatch at {start}: "
                f"{canonicalizer.emitted} bytes emitted, {canonical_length} expected"
            )
            raise ContentHashError(msg)

    def hexdigest(self) -> str:
        """Return the finished digest.

        Returns:
            The 64-character hex SHA-256 of the canonical form.
        """
        value: str = self._digest.hexdigest()
        return value


# --- JPEG (research R2) ---


def _jpeg_scan_end(source: _Source, start: int) -> tuple[int, int]:
    """Find where the entropy-coded scan starting at ``start`` ends.

    Walks the scan honoring ``FF00`` stuffing, restart markers, and TEM
    (all kept), skipping ``FF`` fill bytes (all dropped), until the
    ``FF`` of a real marker is reached. Progressive JPEGs simply have
    more than one scan; each call handles one.

    Args:
        source: The JPEG bytes.
        start: First byte of the scan (just past the SOS header).

    Returns:
        The offset of the terminating marker's ``FF`` and the scan's
        canonical (fill-free) byte length.

    Raises:
        ContentHashError: The scan is unterminated (no marker before
            the end of the file).
    """
    position = start
    size = source.size
    canonical = 0
    while position < size:
        chunk = source.read(position, min(_CHUNK, size - position))
        index = 0
        length = len(chunk)
        while index < length:
            byte = chunk[index]
            if byte != 0xFF:
                index += 1
                canonical += 1
                continue
            if index + 1 == length:
                break  # lone trailing FF: re-read from position + index
            following = chunk[index + 1]
            if following in {0x00, _JPEG_TEM} or _JPEG_RST0 <= following <= _JPEG_RST7:
                index += 2
                canonical += 2
            elif following == 0xFF:
                index += 1  # fill byte (R2): excluded from the canonical scan
            else:
                return position + index, canonical
        if index < length and position + index == size - 1:
            # The lone FF is the last byte of the file: no marker follows.
            msg = "unterminated scan (no marker before the end of the file)"
            raise ContentHashError(msg)
        position += index
    msg = "unterminated scan (no marker before the end of the file)"
    raise ContentHashError(msg)


def _jpeg_hash(source: _Source) -> str:
    """Hash a JPEG via the marker walk (research R2).

    Keeps every table/SOFn/SOS-header segment, JFIF APP0, ICC APP2, and
    Adobe APP14, plus each scan's canonicalized entropy bytes in file
    order. Drops all other APPn segments and COM (EXIF, XMP, IPTC,
    vendor blobs, comments — including EXIF's embedded thumbnail) and
    canonicalizes ``FF`` fill bytes before markers.

    Args:
        source: The JPEG bytes.

    Returns:
        The canonical content hash hex digest.

    Raises:
        ContentHashError: Missing SOI/EOI, a bad segment length, an
            unterminated scan, or an unsupported marker.
    """
    size = source.size
    if size < 4 or source.read(0, 3) != JPEG_SOI + b"\xff":
        msg = "missing JPEG SOI marker"
        raise ContentHashError(msg)
    hasher = _CanonicalHash("jpeg")
    position = 2
    scans = 0
    eoi = False
    while position < size:
        if source.read(position, 1) != b"\xff":
            msg = f"expected a marker at byte {position}"
            raise ContentHashError(msg)
        position += 1
        while position < size and source.read(position, 1) == b"\xff":
            position += 1  # fill bytes before the marker (R2)
        if position >= size:
            msg = "fill bytes at the end of the file"
            raise ContentHashError(msg)
        marker = source.read(position, 1)[0]
        position += 1
        if marker == _JPEG_EOI:
            eoi = True
            break
        if marker in {0x00, _JPEG_TEM} or _JPEG_RST0 <= marker <= _JPEG_RST7:
            msg = f"stray byte 0x{marker:02X} outside a scan at byte {position - 1}"
            raise ContentHashError(msg)
        if marker == 0xD8:
            msg = f"unexpected second SOI at byte {position - 2}"
            raise ContentHashError(msg)
        if position + 2 > size:
            msg = f"truncated segment header for marker 0xFF{marker:02X}"
            raise ContentHashError(msg)
        (segment_length,) = struct.unpack(">H", source.read(position, 2))
        if segment_length < 2:
            msg = f"segment length {segment_length} below the 2-byte minimum for marker 0xFF{marker:02X}"
            raise ContentHashError(msg)
        segment_end = position + segment_length
        if segment_end > size:
            msg = f"segment for marker 0xFF{marker:02X} at byte {position - 2} runs past the end of the file"
            raise ContentHashError(msg)
        if marker == _JPEG_SOS:
            hasher.field(source.read(position - 2, 2 + segment_length))
            scan_start = segment_end
            scan_end, canonical_length = _jpeg_scan_end(source, scan_start)
            hasher.scan_field(source, scan_start, scan_end, canonical_length)
            scans += 1
            position = scan_end
            continue
        segment = bytes((0xFF, marker)) + source.read(position, segment_length)
        payload_offset = position + 2
        if (
            marker in _JPEG_TABLE_MARKERS
            or marker in _JPEG_SOF_MARKERS
            or (
                marker == 0xE0
                and source.read(payload_offset, len(_JFIF_IDENTIFIER))
                == _JFIF_IDENTIFIER
            )
            or (
                marker == 0xE2
                and source.read(payload_offset, len(_ICC_IDENTIFIER)) == _ICC_IDENTIFIER
            )
            or (
                marker == 0xEE
                and source.read(payload_offset, len(_ADOBE_IDENTIFIER))
                == _ADOBE_IDENTIFIER
            )
        ):
            hasher.field(segment)
        elif 0xE0 <= marker <= 0xEF or marker == _JPEG_COM:
            pass  # metadata APPn / COM: dropped (research R2)
        else:
            msg = f"unsupported JPEG marker 0xFF{marker:02X} at byte {position - 2}"
            raise ContentHashError(msg)
        position = segment_end
    if not eoi:
        msg = "missing EOI marker"
        raise ContentHashError(msg)
    if scans == 0:
        msg = "no scan data found"
        raise ContentHashError(msg)
    return hasher.hexdigest()


# --- PNG (research R4) ---


def _png_valid_type(chunk_type: bytes) -> bool:
    """Check that a PNG chunk type is four ASCII letters.

    Args:
        chunk_type: The four type bytes.

    Returns:
        True when every byte is an ASCII letter.
    """
    return len(chunk_type) == 4 and all(
        65 <= byte <= 90 or 97 <= byte <= 122 for byte in chunk_type
    )


def _png_check_crc(source: _Source, offset: int, length: int, crc_offset: int) -> None:
    """Validate a chunk's CRC over type + data, streaming in chunks.

    Args:
        source: The PNG bytes.
        offset: Start of the type + data span.
        length: Length of the type + data span.
        crc_offset: Offset of the stored 4-byte CRC.

    Raises:
        ContentHashError: The stored CRC does not match.
    """
    crc = 0
    position = offset
    while position < offset + length:
        chunk = source.read(position, min(_CHUNK, offset + length - position))
        crc = zlib.crc32(chunk, crc)
        position += len(chunk)
    (stored,) = struct.unpack(">I", source.read(crc_offset, 4))
    if crc != stored:
        msg = f"CRC mismatch in the chunk ending at byte {crc_offset + 4}"
        raise ContentHashError(msg)


def _png_hash(source: _Source) -> str:
    """Hash a PNG via chunk canonicalization (research R4).

    Keeps ``IHDR``, ``PLTE``, the rendering ancillary chunks, and the
    concatenated ``IDAT`` zlib stream (one field for the whole run, so
    chunk splitting is invisible). Drops ``tEXt``/``zTXt``/``iTXt``/
    ``eXIf``/``tIME``/``pHYs`` and unknown ancillary chunks; errors on
    unknown critical chunks, APNG animation data, bad CRCs, bad
    lengths, and a missing ``IHDR``/``IDAT``/``IEND``.

    Args:
        source: The PNG bytes.

    Returns:
        The canonical content hash hex digest.

    Raises:
        ContentHashError: The signature, a chunk length, a CRC, the
            chunk grammar, or an unsupported/unknown-critical chunk is
            invalid.
    """
    size = source.size
    if size < 8 or source.read(0, 8) != PNG_SIGNATURE:
        msg = "missing PNG signature"
        raise ContentHashError(msg)
    hasher = _CanonicalHash("png")
    position = 8
    first_chunk = True
    seen_ihdr = False
    seen_iend = False
    seen_idat = False
    idat_run_ended = False
    idat_ranges: list[tuple[int, int]] = []
    while position < size:
        if position + 12 > size:
            msg = f"truncated chunk header at byte {position}"
            raise ContentHashError(msg)
        (length, chunk_type) = struct.unpack(">I4s", source.read(position, 8))
        if not _png_valid_type(chunk_type):
            msg = f"invalid chunk type {chunk_type!r} at byte {position + 4}"
            raise ContentHashError(msg)
        data_offset = position + 8
        data_end = data_offset + length
        if data_end + 4 > size:
            msg = f"chunk {chunk_type.decode('ascii')} at byte {position} runs past the end of the file"
            raise ContentHashError(msg)
        _png_check_crc(source, position + 4, length + 4, data_end)
        if chunk_type != b"IDAT" and idat_ranges:
            # The IDAT run ends here: emit its concatenated field at its
            # position in file order (R4: IDAT splitting is invisible).
            hasher.ranges_field(source, idat_ranges, prefix=b"IDAT")
            idat_ranges = []
            idat_run_ended = True
        if chunk_type == b"IHDR":
            if not first_chunk or length != 13:
                msg = "IHDR must be the first chunk with exactly 13 data bytes"
                raise ContentHashError(msg)
            seen_ihdr = True
            hasher.field(chunk_type + source.read(data_offset, length))
        elif chunk_type == b"IEND":
            if length != 0:
                msg = "IEND chunk with data"
                raise ContentHashError(msg)
            seen_iend = True
            position = data_end + 4
            break
        elif chunk_type == b"IDAT":
            if idat_run_ended:
                msg = "IDAT chunks must be contiguous"
                raise ContentHashError(msg)
            idat_ranges.append((data_offset, length))
            seen_idat = True
        elif chunk_type == b"PLTE" or chunk_type in _PNG_KEPT_ANCILLARY:
            hasher.field(chunk_type + source.read(data_offset, length))
        elif chunk_type == _PNG_ANIMATION_CHUNK:
            msg = "APNG animation chunks are not supported (research R4)"
            raise ContentHashError(msg)
        elif chunk_type in _PNG_DROPPED_ANCILLARY:
            pass  # metadata chunk: dropped (research R4)
        elif 65 <= chunk_type[0] <= 90:
            msg = f"unknown critical chunk {chunk_type.decode('ascii')}"
            raise ContentHashError(msg)
        else:
            pass  # unknown ancillary chunk: dropped (research R4)
        position = data_end + 4
        first_chunk = False
    if not seen_ihdr:
        msg = "missing IHDR chunk"
        raise ContentHashError(msg)
    if not seen_idat:
        msg = "no IDAT chunks found"
        raise ContentHashError(msg)
    if not seen_iend:
        msg = "missing IEND chunk"
        raise ContentHashError(msg)
    return hasher.hexdigest()


# --- TIFF family: TIFF, DNG, CR2, ARW (research R3) ---


@dataclasses.dataclass(frozen=True)
class _Entry:
    """One parsed TIFF IFD entry with its materialized value bytes."""

    tag: int
    field_type: int
    count: int
    value: bytes


def _read_ifd(source: _Source, byte_order: str, offset: int) -> list[_Entry]:
    """Read one IFD's entries with full bounds checking.

    Args:
        source: The TIFF-family bytes.
        byte_order: ``"<"`` little- or ``">"`` big-endian.
        offset: The IFD's offset within the stream.

    Returns:
        The entries in file order.

    Raises:
        ContentHashError: The IFD or any entry value is out of bounds
            or uses an unknown field type.
    """
    if offset < 8:
        msg = f"IFD offset {offset} inside the TIFF header"
        raise ContentHashError(msg)
    if offset + 2 > source.size:
        msg = f"IFD at {offset} runs past the end of the stream"
        raise ContentHashError(msg)
    (count,) = struct.unpack(byte_order + "H", source.read(offset, 2))
    if offset + 2 + 12 * count + 4 > source.size:
        msg = f"IFD at {offset} with {count} entries runs past the end of the stream"
        raise ContentHashError(msg)
    entries: list[_Entry] = []
    for index in range(count):
        entry_offset = offset + 2 + 12 * index
        (tag, field_type, value_count) = struct.unpack(
            byte_order + "HHI", source.read(entry_offset, 8)
        )
        if field_type not in _TIFF_TYPE_SIZE:
            msg = f"unknown field type {field_type} in tag {tag}"
            raise ContentHashError(msg)
        value_size = _TIFF_TYPE_SIZE[field_type] * value_count
        if value_size <= 4:
            value = source.read(entry_offset + 8, value_size)
        else:
            (value_offset,) = struct.unpack(
                byte_order + "I", source.read(entry_offset + 8, 4)
            )
            if value_offset < 8:
                msg = f"value of tag {tag} at {value_offset} inside the header"
                raise ContentHashError(msg)
            value = source.read(value_offset, value_size)
        entries.append(
            _Entry(tag=tag, field_type=field_type, count=value_count, value=value)
        )
    return entries


def _find_tag(entries: Sequence[_Entry], tag: int) -> _Entry | None:
    """Return the first entry with ``tag``, or None.

    Args:
        entries: The IFD entries to search.
        tag: The TIFF tag to find.

    Returns:
        The matching entry, or None when absent.
    """
    for entry in entries:
        if entry.tag == tag:
            return entry
    return None


def _int_values(entry: _Entry, byte_order: str) -> list[int]:
    """Unpack an offset/count array entry (SHORT, LONG, or IFD type).

    Args:
        entry: The tag entry (StripOffsets, TileOffsets, counts, or the
            SubIFDs pointer array).
        byte_order: ``"<"`` little- or ``">"`` big-endian.

    Returns:
        The unpacked integers, in array order.

    Raises:
        ContentHashError: The entry's field type is not an integer
            array type, or its value size does not match its count.
    """
    if entry.field_type not in _TIFF_OFFSET_TYPES:
        msg = f"tag {entry.tag} is not an integer array (field type {entry.field_type})"
        raise ContentHashError(msg)
    width = _TIFF_TYPE_SIZE[entry.field_type]
    if len(entry.value) != width * entry.count:
        msg = f"tag {entry.tag} value size {len(entry.value)} does not match count {entry.count}"
        raise ContentHashError(msg)
    if entry.field_type == 3:
        values = list(struct.unpack(f"{byte_order}{entry.count}H", entry.value))
    else:
        values = list(struct.unpack(f"{byte_order}{entry.count}I", entry.value))
    return values


def _subfile_type(entries: Sequence[_Entry], byte_order: str) -> int:
    """Read NewSubfileType (missing means full resolution).

    Args:
        entries: The IFD entries to inspect.
        byte_order: ``"<"`` little- or ``">"`` big-endian.

    Returns:
        The NewSubfileType flags value.

    Raises:
        ContentHashError: The tag is present but not a single integer.
    """
    entry = _find_tag(entries, _TAG_NEW_SUBFILE_TYPE)
    if entry is None:
        return 0
    if entry.count != 1:
        msg = "NewSubfileType must have exactly one value"
        raise ContentHashError(msg)
    (value,) = _int_values(entry, byte_order)
    return value


def _select_raw_subifds(
    source: _Source, byte_order: str, entries: Sequence[_Entry]
) -> list[list[_Entry]]:
    """Select the full-resolution SubIFDs reachable from ``entries``.

    Follows SubIFD (330) pointers breadth-first, skipping
    reduced-resolution IFDs (NewSubfileType bit 0) and tolerating
    repeated references (research R3: DNG raw/enhanced full-resolution
    SubIFDs; ARW raw SubIFD).

    Args:
        source: The TIFF-family bytes.
        byte_order: ``"<"`` little- or ``">"`` big-endian.
        entries: The referencing IFD's entries.

    Returns:
        The selected IFDs' entries in traversal order.

    Raises:
        ContentHashError: Any referenced IFD is malformed.
    """
    selected: list[list[_Entry]] = []
    seen: set[int] = set()
    pending: collections.deque[int] = collections.deque()
    subifd = _find_tag(entries, _TAG_SUB_IFDS)
    if subifd is not None:
        pending.extend(_int_values(subifd, byte_order))
    while pending:
        offset = pending.popleft()
        if offset in seen:
            continue
        seen.add(offset)
        sub_entries = _read_ifd(source, byte_order, offset)
        if _subfile_type(sub_entries, byte_order) & _NEW_SUBFILE_TYPE_REDUCED:
            continue  # reduced-resolution preview: skipped (research R3)
        selected.append(sub_entries)
        nested = _find_tag(sub_entries, _TAG_SUB_IFDS)
        if nested is not None:
            pending.extend(_int_values(nested, byte_order))
    return selected


def _image_data_ranges(
    source: _Source, byte_order: str, entries: Sequence[_Entry]
) -> list[tuple[int, int]]:
    """Extract one IFD's strip/tile byte ranges per research R3.

    Tiles win when all four tile tags are present (never strips and
    tiles together); otherwise strips are used.

    Args:
        source: The TIFF-family bytes.
        byte_order: ``"<"`` little- or ``">"`` big-endian.
        entries: The IFD's entries.

    Returns:
        ``(offset, length)`` pairs in logical strip/tile order.

    Raises:
        ContentHashError: The IFD has neither strip nor tile data, the
            offset/count arrays mismatch, or a payload runs past the
            end of the stream.
    """
    by_tag = {entry.tag: entry for entry in entries}
    if all(
        tag in by_tag
        for tag in (
            _TAG_TILE_WIDTH,
            _TAG_TILE_LENGTH,
            _TAG_TILE_OFFSETS,
            _TAG_TILE_BYTE_COUNTS,
        )
    ):
        offsets = _int_values(by_tag[_TAG_TILE_OFFSETS], byte_order)
        counts = _int_values(by_tag[_TAG_TILE_BYTE_COUNTS], byte_order)
    elif _TAG_STRIP_OFFSETS in by_tag and 279 in by_tag:
        offsets = _int_values(by_tag[_TAG_STRIP_OFFSETS], byte_order)
        counts = _int_values(by_tag[279], byte_order)
    else:
        msg = "IFD has neither strip nor tile image data"
        raise ContentHashError(msg)
    if len(offsets) != len(counts):
        msg = "strip/tile offset and count arrays have different lengths"
        raise ContentHashError(msg)
    ranges: list[tuple[int, int]] = []
    for offset, length in zip(offsets, counts):
        if offset + length > source.size:
            msg = f"payload at {offset} + {length} runs past the end of the stream"
            raise ContentHashError(msg)
        ranges.append((offset, length))
    return ranges


def _tiff_hash(source: _Source) -> str:
    """Hash a TIFF-family image via IFD extraction (research R3).

    CR2 selects the raw IFD named by the header offset at byte 12; DNG
    and ARW select their full-resolution SubIFDs; plain TIFF uses the
    IFD0 raster (next-IFD thumbnail chains are never hashed). The
    canonical form is the technical-tag profile of the involved IFDs
    followed by the selected strips/tiles in logical order, each field
    length-framed.

    Args:
        source: The TIFF-family bytes.

    Returns:
        The canonical content hash hex digest.

    Raises:
        ContentHashError: The header, IFD graph, tag values, or image
            data ranges are malformed, or no raw data can be selected.
    """
    size = source.size
    if size < 8:
        msg = "stream too short for a TIFF header"
        raise ContentHashError(msg)
    byte_order_bytes = source.read(0, 2)
    if byte_order_bytes == b"II":
        byte_order = "<"
    elif byte_order_bytes == b"MM":
        byte_order = ">"
    else:
        msg = "missing TIFF byte-order mark"
        raise ContentHashError(msg)
    (magic,) = struct.unpack(byte_order + "H", source.read(2, 2))
    if magic != TIFF_MAGIC:
        msg = f"bad TIFF magic {magic} (expected {TIFF_MAGIC})"
        raise ContentHashError(msg)

    is_cr2 = size >= 16 and source.read(8, 2) == CR2_MARKER
    if is_cr2:
        image_format = "cr2"
        (raw_offset,) = struct.unpack(byte_order + "I", source.read(12, 4))
        raw_entries = _read_ifd(source, byte_order, raw_offset)
        profile_ifds: list[list[_Entry]] = [raw_entries]
        data_ifds = [raw_entries]
    else:
        (first_offset,) = struct.unpack(byte_order + "I", source.read(4, 4))
        ifd0 = _read_ifd(source, byte_order, first_offset)
        if _find_tag(ifd0, _TAG_SUB_IFDS) is not None:
            selected = _select_raw_subifds(source, byte_order, ifd0)
            if not selected:
                msg = "no full-resolution SubIFD found"
                raise ContentHashError(msg)
            image_format = (
                "dng" if _find_tag(ifd0, _TAG_DNG_VERSION) is not None else "tiff"
            )
            profile_ifds = [ifd0, *selected]
            data_ifds = selected
        else:
            image_format = "tiff"
            profile_ifds = [ifd0]
            data_ifds = [ifd0]

    hasher = _CanonicalHash(image_format)
    for entries in profile_ifds:
        profiled = sorted(
            (entry for entry in entries if entry.tag in _PROFILE_TAGS),
            key=lambda entry: entry.tag,
        )
        for entry in profiled:
            hasher.field(
                struct.pack("<HHI", entry.tag, entry.field_type, entry.count)
                + entry.value
            )
    for entries in data_ifds:
        for offset, length in _image_data_ranges(source, byte_order, entries):
            hasher.ranges_field(source, [(offset, length)])
    return hasher.hexdigest()


# --- Public API ---


def _hash_source(source: _Source) -> str:
    """Dispatch on the container magic bytes.

    Args:
        source: The image bytes.

    Returns:
        The canonical content hash hex digest.

    Raises:
        ContentHashError: The container is not a supported image format
            (research R5: unsupported inputs are hash-errors, never a
            whole-file SHA fallback).
    """
    if source.size < 4:
        msg = "stream too short to be an image"
        raise ContentHashError(msg)
    prefix = source.read(0, 4)
    if prefix[:3] == JPEG_SOI + b"\xff":
        return _jpeg_hash(source)
    if prefix == PNG_SIGNATURE[:4]:
        return _png_hash(source)
    if prefix[:2] in {b"II", b"MM"}:
        return _tiff_hash(source)
    msg = "unsupported image format (research R5)"
    raise ContentHashError(msg)


def content_hash(data: bytes) -> str:
    """Compute the metadata-stripped content hash of in-memory bytes.

    Args:
        data: The complete image bytes.

    Returns:
        The 64-character hex digest of the canonical form
        (research R1).

    Raises:
        ContentHashError: The container is unsupported or damaged
            (research R5) — never a silent whole-file SHA fallback.
    """
    return _hash_source(_BytesSource(data))


def content_hash_file(path: pathlib.Path | str) -> str:
    """Compute the metadata-stripped content hash of a file.

    Only marker/chunk headers and the canonical byte ranges are
    buffered; large ranges stream in MiB chunks (research R1/R3).

    Args:
        path: The image file to hash.

    Returns:
        The 64-character hex digest of the canonical form.

    Raises:
        ContentHashError: The file cannot be read, or the container is
            unsupported or damaged (research R5).
    """
    try:
        with open(path, "rb") as handle:
            return _hash_source(_FileSource(handle))
    except OSError as error:
        msg = f"cannot hash {path}: {error}"
        raise ContentHashError(msg) from error
