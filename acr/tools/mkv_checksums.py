"""Verify the CRC-32 checksums stored inside a Matroska file.

Matroska can store a CRC-32 as the first child of each part of the file (ffmpeg and vrecord
write one for every part, clusters included). A cluster holds a few seconds of all streams
together, so its checksum protects the audio as well as the picture; FFV1's own checksums
protect only the picture. ffmpeg does not report a mismatch, and MediaConch's checker does
not read a large file in full at its default speed, so acr reads the file itself: once, from
start to end, with nothing decoded.
"""

from __future__ import annotations

import os
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Optional

from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult
from acr.tools.container_layout import SEGMENT_ID, _vint

CLUSTER, INFO, VOID, CRC32, TIMESTAMP, TIMESTAMP_SCALE = 0x1F43B675, 0x1549A966, 0xEC, 0xBF, 0xE7, 0x2AD7B1
PARTS = {0x114D9B74: "SeekHead", INFO: "Info", 0x1654AE6B: "Tracks", 0x1043A770: "Chapters", CLUSTER: "Cluster",
         0x1C53BB6B: "Cues", 0x1941A469: "Attachments", 0x1254C367: "Tags"}
CHUNK = 8 * 1024 * 1024


@dataclass
class ChecksumScan:
    checked: int = 0                                 # parts whose checksum was compared
    without: int = 0                                 # parts that store none
    bad: list = field(default_factory=list)          # {'part', 'offset', 'time_s' (clusters only)}
    stopped_at: Optional[int] = None                 # byte where the structure could not be followed


def _element(f: BinaryIO) -> Optional[tuple[int, int, bool]]:
    """(id, data size, size is 'unknown') at the current position, leaving f at the data."""
    el_id, size = _vint(f, True), _vint(f, False)
    return None if el_id is None or size is None else (el_id[0], size[0], size[1])


def _read_uint(f: BinaryIO, wanted: int, end: int) -> Optional[int]:
    """Value of the first child `wanted` (an unsigned integer) between here and end."""
    while f.tell() < end:
        el = _element(f)
        if el is None or el[2]:
            return None
        if el[0] == wanted and el[1] <= 8:
            return int.from_bytes(f.read(el[1]), "big")
        if el[0] not in (CRC32, VOID) and wanted == TIMESTAMP:
            return None  # the timestamp comes first in a cluster; do not walk through the media for it
        f.seek(el[1], os.SEEK_CUR)
    return None


def _crc(f: BinaryIO, length: int) -> Optional[int]:
    value = 0
    while length:
        block = f.read(min(CHUNK, length))
        if not block:
            return None
        value = zlib.crc32(block, value)
        length -= len(block)
    return value


def scan(path: Path) -> Optional[ChecksumScan]:
    """None when the file has no Matroska Segment."""
    size = os.path.getsize(path)
    out = ChecksumScan()
    with open(path, "rb") as f:
        while True:  # the EBML header comes before the Segment
            el = _element(f)
            if el is None:
                return None
            if el[0] == SEGMENT_ID:
                break
            f.seek(el[1], os.SEEK_CUR)
        end = size if el[2] else min(size, f.tell() + el[1])
        scale = 1_000_000  # nanoseconds per timestamp unit, unless Info says otherwise
        while f.tell() < end:
            offset = f.tell()
            el = _element(f)
            if el is None or (el[0] not in PARTS and el[0] not in (VOID, CRC32)):
                out.stopped_at = offset
                break
            el_id, length, unknown = el
            if el_id not in PARTS:
                f.seek(length, os.SEEK_CUR)
                continue
            start = f.tell()
            if unknown:  # written live: no size, so no checksum either; step over its children
                out.without += 1
                while f.tell() < end:
                    here, child = f.tell(), _element(f)
                    if child is None or child[0] in PARTS:
                        f.seek(here)
                        break
                    f.seek(child[1], os.SEEK_CUR)
                if f.tell() == start:
                    out.stopped_at = start
                    break
                continue
            if start + length > end:
                break  # cut off here; the media_complete check reports that
            if el_id == INFO:
                scale = _read_uint(f, TIMESTAMP_SCALE, start + length) or scale
                f.seek(start)
            first = _element(f) if length else None
            if first and first[0] == CRC32 and first[1] == 4:
                stored = int.from_bytes(f.read(4), "little")
                body = f.tell()
                if _crc(f, start + length - body) != stored:
                    bad = {"part": PARTS[el_id], "offset": offset}
                    if el_id == CLUSTER:
                        f.seek(body)
                        ts = _read_uint(f, TIMESTAMP, start + length)
                        bad["time_s"] = None if ts is None else round(ts * scale / 1e9, 3)
                    out.bad.append(bad)
                out.checked += 1
            else:
                out.without += 1
            f.seek(start + length)
    return out


def check_mkv_checksums(path: Path, format_name: str, mode: str) -> list[CheckResult]:
    """mkv_checksums: does every stored checksum match? Nothing is reported for other formats."""
    if not {"matroska", "webm"} & set((format_name or "").lower().split(",")):
        return []
    found = scan(path)
    return interpret(found, mode) if found else [
        CheckResult("mkv_checksums", "WARN", "No Matroska Segment could be read — this check was NOT performed")]


def _clock(s: float) -> str:
    whole = int(s)
    return f"{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}"


def interpret(found: ChecksumScan, mode: str) -> list[CheckResult]:
    results = []
    if found.bad:
        pattern = get_pattern("MKV_CRC_MISMATCH")
        times = [b["time_s"] for b in found.bad if b.get("time_s") is not None]
        other = sorted({b["part"] for b in found.bad if b["part"] != "Cluster"})
        clusters = sum(b["part"] == "Cluster" for b in found.bad)
        where = []
        if clusters:
            where.append(f"{clusters:,} section(s) of audio and video"
                         + (", starting at " + ", ".join(_clock(t) for t in times[:8]) if times else "")
                         + (f" and {len(times) - 8} more" if len(times) > 8 else ""))
        if other:
            where.append("the file's " + ", ".join(other))
        results.append(CheckResult(
            "mkv_checksums", pattern.severity_for_mode(mode),
            f"{len(found.bad):,} of {found.checked:,} checksums stored in the file do not match its contents: "
            + "; ".join(where), value=found.bad[:1000], pattern_id=pattern.pattern_id))
    elif not found.checked:
        results.append(CheckResult("mkv_checksums", "INFO",
                                   "The file stores no Matroska checksums, so damage to it cannot be detected this way"))
    else:
        results.append(CheckResult(
            "mkv_checksums", "PASS", f"All {found.checked:,} checksums stored in the file match"
            + (f"; {found.without:,} part(s) store none" if found.without else "")))
    if found.stopped_at is not None:
        results.append(CheckResult(
            "mkv_checksums", "WARN",
            f"The Matroska structure could not be followed past byte {found.stopped_at:,}; the checksums after that "
            f"point were NOT verified", value=found.stopped_at))
    return results
