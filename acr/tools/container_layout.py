"""What the file's own header says about its size and contents, read straight from the bytes.

Only what the missing-media check needs, not a validator: for QuickTime/MP4 the top-level
boxes and a few fields of `moov`; for Matroska the declared end of the Segment. ffprobe does
not report any of it, and the truncation case is invisible to a decoder: ffmpeg stops
quietly at the end of a file that was cut between two packets.

Returns None for anything that cannot be read as expected; the caller then says so.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

KNOWN_TOP_LEVEL = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"PICT", b"uuid", b"udta",
                   b"meta", b"moof", b"mfra", b"sidx", b"styp", b"emsg", b"ssix", b"prft", b"pdin", b"junk"}
MAX_MOOV_BYTES = 1_000_000_000
EBML_ID, SEGMENT_ID = 0x1A45DFA3, 0x18538067


def read_mov_layout(path: Path) -> Optional[dict]:
    """{'declared_end', 'trailing_bytes', 'fragmented', 'movie_duration_s', 'tracks': [...]}"""
    size = os.path.getsize(path)
    out = {"declared_end": 0, "trailing_bytes": 0, "fragmented": False, "movie_duration_s": None, "tracks": []}
    with open(path, "rb") as f:
        pos, seen = 0, 0
        while pos + 8 <= size:
            f.seek(pos)
            head = f.read(16)
            n, kind = struct.unpack(">I4s", head[:8])
            header = 8
            if n == 1 and len(head) == 16:
                n, header = struct.unpack(">Q", head[8:])[0], 16
            elif n == 0:
                n = size - pos  # runs to the end of the file
            if kind not in KNOWN_TOP_LEVEL or n < header:
                out["trailing_bytes"] = size - pos  # not a box: bytes that belong to nothing
                break
            seen += 1
            out["declared_end"] = pos + n
            if kind == b"moof":
                out["fragmented"] = True
            if kind == b"moov" and n <= MAX_MOOV_BYTES and pos + n <= size:
                f.seek(pos + header)
                _read_moov(f.read(n - header), out)
            pos += n
    return out if seen else None


def _boxes(b: bytes) -> Iterator[tuple[bytes, bytes]]:
    o = 0
    while o + 8 <= len(b):
        n, kind = struct.unpack(">I4s", b[o:o + 8])
        header = 8
        if n == 1 and o + 16 <= len(b):
            n, header = struct.unpack(">Q", b[o + 8:o + 16])[0], 16
        elif n == 0:
            n = len(b) - o
        if n < header:
            return
        yield kind, b[o + header:o + n]
        o += n


def _child(b: Optional[bytes], *path: bytes) -> Optional[bytes]:
    for name in path:
        if b is None:
            return None
        b = next((body for kind, body in _boxes(b) if kind == name), None)
    return b


def _times(body: Optional[bytes]) -> tuple[int, int]:
    """(timescale, duration) of an mvhd or mdhd; (0, 0) when absent, unknown (all ones) or unreadable."""
    try:
        if body[0] == 1:
            scale, dur = struct.unpack(">IQ", body[20:32])
            unknown = 2 ** 64 - 1
        else:
            scale, dur = struct.unpack(">II", body[12:20])
            unknown = 2 ** 32 - 1
    except (TypeError, IndexError, struct.error):
        return 0, 0
    return (scale, 0) if dur == unknown else (scale, dur)


def _tkhd_duration(body: Optional[bytes]) -> int:
    try:
        if body[0] == 1:
            dur, unknown = struct.unpack(">Q", body[28:36])[0], 2 ** 64 - 1
        else:
            dur, unknown = struct.unpack(">I", body[20:24])[0], 2 ** 32 - 1
    except (TypeError, IndexError, struct.error):
        return 0
    return 0 if dur == unknown else dur


def _edits(body: Optional[bytes]) -> list[tuple[int, int]]:
    """[(segment duration in movie units, media start in media units; -1 = empty edit)]"""
    if not body or len(body) < 8:
        return []
    fmt, width = (">Qqi", 20) if body[0] == 1 else (">Iii", 12)
    count = struct.unpack(">I", body[4:8])[0]
    return [struct.unpack(fmt, body[8 + i * width:8 + (i + 1) * width])[:2]
            for i in range(min(count, (len(body) - 8) // width))]


def _sample_bytes(body: Optional[bytes]) -> int:
    """Total size of the track's samples according to stsz."""
    if not body or len(body) < 12:
        return 0
    uniform, count = struct.unpack(">II", body[4:12])
    if uniform:
        return uniform * count
    count = min(count, (len(body) - 12) // 4)
    return sum(struct.unpack(f">{count}I", body[12:12 + 4 * count]))


def _external(dref: Optional[bytes]) -> bool:
    """Every data reference points to another file (bit 0 of the flags means 'in this file')."""
    if not dref or len(dref) < 8:
        return False
    refs = list(_boxes(dref[8:]))
    # a 'url ' with no address and no flag is a sloppy way of saying "this file"
    return bool(refs) and all(len(b) > 4 and not b[3] & 1 and b[4:].strip(b"\0") for _, b in refs)


def _read_moov(moov: bytes, out: dict) -> None:
    scale, dur = _times(_child(moov, b"mvhd"))
    out["movie_duration_s"] = dur / scale if scale and dur else None
    if _child(moov, b"mvex") is not None:
        out["fragmented"] = True
    for kind, trak in _boxes(moov):
        if kind != b"trak":
            continue
        mdia = _child(trak, b"mdia")
        hdlr = _child(mdia, b"hdlr") or b""
        m_scale, m_dur = _times(_child(mdia, b"mdhd"))
        t_dur = _tkhd_duration(_child(trak, b"tkhd"))
        out["tracks"].append({
            "type": {b"vide": "video", b"soun": "audio"}.get(hdlr[8:12], "other"),
            "track_duration_s": t_dur / scale if scale and t_dur else None,
            "media_duration_s": m_dur / m_scale if m_scale and m_dur else None,
            "edits": [(seg / scale, start / m_scale if start >= 0 else None)
                      for seg, start in _edits(_child(trak, b"edts", b"elst"))] if scale and m_scale else [],
            "external": _external(_child(mdia, b"minf", b"dinf", b"dref")),
            "sample_bytes": _sample_bytes(_child(mdia, b"minf", b"stbl", b"stsz")),
        })


def _vint(f: BinaryIO, keep_marker: bool) -> Optional[tuple[int, bool]]:
    """(value, all bits set = 'unknown size') of an EBML variable-length integer."""
    first = f.read(1)
    if not first or not first[0]:
        return None
    length = 9 - first[0].bit_length()
    rest = f.read(length - 1)
    if len(rest) != length - 1:
        return None
    value = int.from_bytes(first + rest, "big")
    if keep_marker:
        return value, False
    mask = (1 << (7 * length)) - 1
    return value & mask, value & mask == mask


def read_mkv_layout(path: Path) -> Optional[dict]:
    """{'declared_end': byte where the Segment says it ends, or None if it says 'unknown', 'trailing_bytes'}"""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        while f.tell() < size:
            el_id, el_size = _vint(f, True), _vint(f, False)
            if el_id is None or el_size is None:
                return None
            if el_id[0] == SEGMENT_ID:
                if el_size[1]:
                    return {"declared_end": None, "trailing_bytes": 0}
                end = f.tell() + el_size[0]
                return {"declared_end": end, "trailing_bytes": max(0, size - end)}
            f.seek(el_size[0], os.SEEK_CUR)
    return None
