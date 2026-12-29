"""ffprobe subprocess wrapper.

Adapted from smpl_qc_v210.py's probe_file()/get_packet_durations() — those
functions are proven to work (get_packet_durations reads the QuickTime
stts/stsc index tables, no pixel decoding, fast even on large uncompressed
files) so the logic is carried over essentially unchanged rather than
reinvented.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional

from acr.tools.errors import raise_for_tool_failure

TIMEOUT_PROBE = 120  # seconds
TIMEOUT_PACKETS = None  # no limit; large files still need time for a full packet read


def probe_file(path: Path) -> tuple[dict, str]:
    """Run ffprobe -show_format -show_streams. Returns (json_data, stderr_text).

    Raises RuntimeError if ffprobe returns non-zero or produces unparseable JSON.
    """
    cmd = [
        "ffprobe", "-v", "warning",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_PROBE)
    raise_for_tool_failure("ffprobe", r.returncode, r.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe exited {r.returncode}: {r.stderr.strip()[:400]}")
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"ffprobe JSON parse error: {e}")
    return data, r.stderr.strip()


def get_packet_durations(path: Path) -> list[float]:
    """Extract per-frame video packet duration_time via ffprobe -show_packets.

    For QuickTime MOV this reads the stts/stsc tables from the moov atom —
    no decoding, fast even on large uncompressed files.
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_packets",
        "-print_format", "json",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_PACKETS)
    raise_for_tool_failure("ffprobe", r.returncode, r.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe -show_packets returned {r.returncode}: {r.stderr.strip()[:400]}")
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"ffprobe packet JSON parse error: {e}")

    durations = []
    for pkt in data.get("packets", []):
        dt = pkt.get("duration_time")
        if dt and dt not in ("N/A", ""):
            try:
                durations.append(float(dt))
            except ValueError:
                pass
    return durations


def get_video_packet_timing(path: Path) -> tuple[list[float], list[float]]:
    """(pts_times, durations) for the video packets that have both, in file order, so the
    two lists line up index for index. Matroska stores each duration rounded to a whole
    millisecond, so the durations cannot be added up to find a position in the file; the
    timestamps can."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,duration_time",
        "-print_format", "json",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_PACKETS)
    raise_for_tool_failure("ffprobe", r.returncode, r.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe packet timing returned {r.returncode}: {r.stderr.strip()[:400]}")
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"ffprobe packet JSON parse error: {e}")
    pts: list[float] = []
    durations: list[float] = []
    for pkt in data.get("packets", []):
        try:
            p = float(pkt.get("pts_time"))
            d = float(pkt.get("duration_time"))
        except (TypeError, ValueError):
            continue
        pts.append(p)
        durations.append(d)
    return pts, durations


def get_audio_packet_timing(path: Path, audio_index: int) -> list[tuple[float, Optional[float]]]:
    """(pts_time, duration_time) per packet of audio stream a:<audio_index>, in file order.

    Packets only, no decoding. duration_time is None when ffprobe reports N/A;
    packets with no pts are skipped. CSV output keeps memory small compared with JSON.
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", f"a:{audio_index}",
        "-show_entries", "packet=pts_time,duration_time",
        "-of", "csv=p=0",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_PACKETS)
    raise_for_tool_failure("ffprobe", r.returncode, r.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe audio packets returned {r.returncode}: {r.stderr.strip()[:400]}")
    packets: list[tuple[float, Optional[float]]] = []
    for line in r.stdout.splitlines():
        parts = line.strip().split(",")
        if not parts or parts[0] in ("", "N/A"):
            continue
        try:
            pts = float(parts[0])
        except ValueError:
            continue
        dur: Optional[float] = None
        if len(parts) > 1 and parts[1] not in ("", "N/A"):
            try:
                dur = float(parts[1])
            except ValueError:
                dur = None
        packets.append((pts, dur))
    return packets
