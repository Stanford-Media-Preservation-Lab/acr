"""Inventory: a quick look at what is in a collection before any examination starts.

One ffprobe call per file (headers only, nothing is decoded) gives container, duration, video and
audio attributes. The result is written to inventory.csv in the report folder, printed as a table
for small collections, and always summarized as "kinds of files" so a technician can answer
"what do we have here?" a minute after starting a run, before the long checks begin.
"""

from __future__ import annotations

import csv
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from acr.report.schema import human_size
from acr.tools import ffprobe
from acr.util import parse_rational, to_float, to_int

# The per-file table is printed up to this many files; the kinds-of-files summary is always printed.
INVENTORY_TABLE_MAX_FILES = 50
# Upper limit on simultaneous ffprobe processes during the scan. This is an operating-system limit
# (each process holds open pipes; macOS allows 256 open files by default), not a speed setting.
# --workers, when given, is used instead if it is lower.
INVENTORY_MAX_THREADS = 32
UNREADABLE_NAMES_SHOWN = 10

CSV_COLUMNS = [
    "file", "readable", "size_bytes", "size_human", "container", "duration_s", "duration",
    "video_codec", "width", "height", "frame_rate", "audio_codec", "audio_channels",
    "audio_sample_rate", "video_streams", "audio_streams", "note",
]


@dataclass
class InventoryRow:
    path: Path
    size_bytes: int = 0
    readable: bool = True
    note: str = ""
    container: str = ""
    duration_s: Optional[float] = None
    video_codec: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    frame_rate: str = ""
    audio_codec: str = ""
    audio_channels: Optional[int] = None
    audio_sample_rate: Optional[int] = None
    video_streams: int = 0
    audio_streams: int = 0


def human_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def _container_label(fmt: dict) -> str:
    name = (fmt.get("format_name") or "").lower()
    if "matroska" in name:
        return "Matroska"
    if "mov" in name or "mp4" in name:
        return "QuickTime/MP4"
    if "mxf" in name:
        return "MXF"
    first = name.split(",")[0]
    return first.upper() if first else (fmt.get("format_long_name") or "")


def _fps(stream: dict) -> str:
    r = parse_rational(stream.get("avg_frame_rate", "")) or parse_rational(stream.get("r_frame_rate", ""))
    if not r:
        return ""
    return f"{r[0] / r[1]:.3f}".rstrip("0").rstrip(".")


def row_from_probe(path: Path, size_bytes: int, probe: dict) -> InventoryRow:
    fmt = probe.get("format", {}) or {}
    streams = probe.get("streams", []) or []
    video = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    row = InventoryRow(path=path, size_bytes=size_bytes, container=_container_label(fmt),
                       duration_s=to_float(fmt.get("duration")),
                       video_streams=len(video), audio_streams=len(audio))
    if video:
        v = video[0]
        row.video_codec = v.get("codec_name", "")
        row.width, row.height = to_int(v.get("width")), to_int(v.get("height"))
        row.frame_rate = _fps(v)
    if audio:
        a = audio[0]
        row.audio_codec = a.get("codec_name", "")
        row.audio_channels = to_int(a.get("channels"))
        row.audio_sample_rate = to_int(a.get("sample_rate"))
    return row


def scan_file(path: Path) -> InventoryRow:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    try:
        probe, _ = ffprobe.probe_file(path)
    except Exception as e:  # a file ffprobe cannot read is a finding, never a reason to stop
        return InventoryRow(path=path, size_bytes=size, readable=False, note=" ".join(str(e).split())[:200])
    row = row_from_probe(path, size, probe)
    if not probe.get("streams"):
        row.readable = False
        row.note = "ffprobe found no streams"
    return row


def scan_files(files: list[Path], workers: Optional[int] = None) -> list[InventoryRow]:
    """Rows in the same order as files. workers (the --workers value) is used when it is lower than
    the operating-system safety limit."""
    if not files:
        return []
    n = min(len(files), workers if workers else INVENTORY_MAX_THREADS, INVENTORY_MAX_THREADS)
    with ThreadPoolExecutor(max_workers=max(1, n)) as ex:
        return list(ex.map(scan_file, files))


def video_label(r: InventoryRow, with_fps_unit: bool = False) -> str:
    if not r.video_streams:
        return "no video"
    parts = [r.video_codec or "?"]
    if r.width and r.height:
        parts.append(f"{r.width}x{r.height}")
    if r.frame_rate:
        parts.append(r.frame_rate + (" fps" if with_fps_unit else ""))
    return " ".join(parts)


def audio_label(r: InventoryRow, long: bool = False) -> str:
    if not r.audio_streams:
        return "no audio"
    parts = [r.audio_codec or "?"]
    if r.audio_channels:
        parts.append(f"{r.audio_channels}ch")
    if r.audio_sample_rate:
        khz = f"{r.audio_sample_rate / 1000:g}"
        parts.append(f"{khz} kHz" if long else f"{khz}k")
    return " ".join(parts)


def group_kinds(rows: list[InventoryRow]) -> list[dict]:
    """Group readable files by container, video and audio attributes; biggest group first."""
    groups: "OrderedDict[tuple, dict]" = OrderedDict()
    for r in rows:
        if not r.readable:
            continue
        key = (r.container, video_label(r, True), audio_label(r, True))
        g = groups.setdefault(key, {"container": key[0], "video": key[1], "audio": key[2],
                                    "count": 0, "bytes": 0, "seconds": 0.0})
        g["count"] += 1
        g["bytes"] += r.size_bytes
        g["seconds"] += r.duration_s or 0.0
    return sorted(groups.values(), key=lambda g: (-g["count"], -g["bytes"]))


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def format_table(rows: list[InventoryRow]) -> str:
    name_w = min(46, max(len(r.path.name) for r in rows))
    lines = [f"{'#':>4}  {'Filename':<{name_w}} {'Size':>10} {'Duration':>9}  {'Video':<28} Audio"]
    for i, r in enumerate(rows, 1):
        if r.readable:
            video, audio, dur = _clip(video_label(r), 28), audio_label(r), human_duration(r.duration_s)
        else:
            video, audio, dur = "could not be read", "", ""
        lines.append(f"{i:>4}. {_clip(r.path.name, name_w):<{name_w}} {human_size(r.size_bytes):>10} "
                     f"{dur:>9}  {video:<28} {audio}".rstrip())
    return "\n".join(lines)


def format_inventory(rows: list[InventoryRow], csv_path: Optional[Path] = None) -> str:
    """The text printed in the terminal."""
    total_bytes = sum(r.size_bytes for r in rows)
    total_secs = sum(r.duration_s or 0.0 for r in rows)
    body = []
    if len(rows) <= INVENTORY_TABLE_MAX_FILES:
        body += [format_table(rows), ""]
    body.append("KINDS OF FILES:")
    for g in group_kinds(rows):
        n = g["count"]
        body.append(f"  {n:>5} file{'s' if n != 1 else ' '}  {g['container']} / {g['video']} / {g['audio']}"
                    f"   ({human_size(g['bytes'])}, {human_duration(g['seconds'])})")
    bad = [r for r in rows if not r.readable]
    if bad:
        body.append(f"  {len(bad):>5} file{'s' if len(bad) != 1 else ' '}  could not be read by ffprobe:")
        for r in bad[:UNREADABLE_NAMES_SHOWN]:
            body.append(f"           - {r.path.name}")
        if len(bad) > UNREADABLE_NAMES_SHOWN:
            body.append(f"           ... and {len(bad) - UNREADABLE_NAMES_SHOWN} more")
    head = f"FILES FOUND ({len(rows)} total, {human_size(total_bytes)}, {human_duration(total_secs) or '00:00'})"
    width = max(70, max(len(line) for chunk in body + [head] for line in chunk.splitlines()))
    out = ["=" * width, head, "-" * width, *body]
    if csv_path is not None:
        out += ["-" * width, f"Details for every file: {csv_path}"]
    out.append("=" * width)
    return "\n".join(out)


def write_inventory_csv(rows: list[InventoryRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({
                "file": str(r.path), "readable": "yes" if r.readable else "no",
                "size_bytes": r.size_bytes, "size_human": human_size(r.size_bytes),
                "container": r.container,
                "duration_s": f"{r.duration_s:.3f}" if r.duration_s is not None else "",
                "duration": human_duration(r.duration_s),
                "video_codec": r.video_codec, "width": r.width or "", "height": r.height or "",
                "frame_rate": r.frame_rate, "audio_codec": r.audio_codec,
                "audio_channels": r.audio_channels or "", "audio_sample_rate": r.audio_sample_rate or "",
                "video_streams": r.video_streams, "audio_streams": r.audio_streams, "note": r.note,
            })


def format_scan_time(seconds: float) -> str:
    """'0.4 s', '4 s', '1 min 05 s': how long the inventory scan took."""
    if seconds < 1:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes, secs = divmod(int(round(seconds)), 60)
    return f"{minutes} min {secs:02d} s"
