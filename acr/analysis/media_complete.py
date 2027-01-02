"""Is all the media that the file's header promises really in the file?

A header can describe an hour of video in a file that holds one minute of it. A decoder does
not say so: ffmpeg decodes what is there, reaches the end and exits cleanly. These pure
functions compare the header's statements (tools/container_layout.py, ffprobe's streams)
with the packets that can be read (ffprobe.get_packet_map).
"""

from __future__ import annotations

from typing import Optional

from acr.analysis.crosscheck import stream_duration
from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult, human_size
from acr.util import to_int

# Differences in time up to this are rounding
TIME_TOLERANCE_S = 1.0
# Measured by time (not by bytes or frames), a shortfall over this share is a FAIL, a smaller one a WARN:
# the same line Michael drew for audio and video of different lengths
SHORTFALL_FAIL_SHARE = 0.10
# An edit list that leaves out at least this share of a track is a WARN; less is an ordinary trim (INFO)
HIDDEN_WARN_SHARE = 0.50


def _result(name: str, pattern_id: str, mode: str, detail: str, value=None, status: Optional[str] = None) -> CheckResult:
    pattern = get_pattern(pattern_id)
    return CheckResult(name, status or pattern.severity_for_mode(mode), detail, value=value, pattern_id=pattern_id)


def _clock(s: float) -> str:
    h, rem = divmod(int(round(s)), 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}"


def count_overlaps(packets: list[tuple[int, int]]) -> int:
    """Packets (position, size) that start before an earlier one has ended."""
    n, end = 0, 0
    for pos, size in sorted(packets):
        if pos < end:
            n += 1
        end = max(end, pos + size)
    return n


def check_file_end(layout: dict, file_size: int, mode: str) -> list[CheckResult]:
    end = layout.get("declared_end")
    if end and end > file_size:
        return [_result(
            "media_complete", "MEDIA_TRUNCATED", mode,
            f"The file ends too early: its header describes {end:,} bytes ({human_size(end)}) and the file has "
            f"{file_size:,} ({human_size(file_size)}); {human_size(end - file_size)} "
            f"({(end - file_size) / end:.1%}) is missing",
            value={"declared_bytes": end, "file_bytes": file_size})]
    return []


def check_frames_present(probe: dict, packet_map: dict, mode: str, count_frames: bool) -> list[CheckResult]:
    """Per stream: are as many frames (QuickTime/MP4 video) or seconds (everything else) readable as declared?"""
    results = []
    for s in probe.get("streams", []):
        kind, found = s.get("codec_type"), packet_map["streams"].get(s.get("index"), {"count": 0, "end_s": None})
        if kind not in ("video", "audio") or (s.get("disposition") or {}).get("attached_pic"):
            continue
        label = f"stream {s.get('index')} ({s.get('codec_name', '?')} {kind})"
        declared = to_int(s.get("nb_frames"))
        if count_frames and kind == "video" and declared:
            missing = declared - found["count"]
            if missing == 1:
                results.append(CheckResult("media_complete", "INFO", f"{label}: the header lists {declared:,} frames and "
                                           f"{found['count']:,} can be read; one frame is not there"))
            elif missing > 1:
                results.append(_result(
                    "media_complete", "MEDIA_MISSING", mode,
                    f"{label}: the header lists {declared:,} frames and {found['count']:,} can be read; "
                    f"{missing:,} ({missing / declared:.1%}) are missing",
                    value={"stream": s.get("index"), "declared_frames": declared, "found_frames": found["count"]}))
            continue
        length = stream_duration(s)
        if not length:
            continue
        end = found["end_s"] or 0.0
        short = length - end
        if short > TIME_TOLERANCE_S:
            results.append(_result(
                "media_complete", "MEDIA_MISSING", mode,
                f"{label}: the header says {_clock(length)} and the last packet ends at {_clock(end)}; "
                f"{short:.1f} s ({short / length:.1%}) are missing",
                value={"stream": s.get("index"), "declared_s": round(length, 3), "found_s": round(end, 3)},
                status=None if short / length > SHORTFALL_FAIL_SHARE else "WARN"))
    return results


def check_overlaps(packet_map: dict, mode: str) -> list[CheckResult]:
    n = count_overlaps(packet_map["packets"])
    if not n:
        return []
    return [_result("packet_overlap", "PACKET_OVERLAP", mode,
                    f"{n:,} packet(s) use bytes that belong to another packet; the same part of the file is played "
                    f"twice or read as the wrong thing", value=n)]


def check_external_media(layout: dict, file_size: int, mode: str) -> list[CheckResult]:
    tracks = [t for t in layout.get("tracks", []) if t["external"] and t["type"] in ("video", "audio")]
    if not tracks:
        return []
    kinds = ", ".join(t["type"] for t in tracks)
    impossible = sum(t["sample_bytes"] for t in tracks) > file_size  # it cannot be in here
    return [_result(
        "external_media", "EXTERNAL_MEDIA", mode,
        f"The header says the media of {len(tracks)} track(s) ({kinds}) is stored in another file (a QuickTime "
        f"reference movie)" + ("; this file is too small to contain it" if impossible else
                               "; this file is large enough to contain it, so the reference may be wrong"),
        status=None if impossible else "WARN")]


def check_edit_lists(layout: dict, mode: str) -> list[CheckResult]:
    results = []
    for n, t in enumerate(layout.get("tracks", [])):
        media, edits = t["media_duration_s"], [e for e in t["edits"] if e[1] is not None]
        if t["type"] not in ("video", "audio") or not media or not edits or media <= TIME_TOLERANCE_S:
            continue
        # a segment of length 0 means "to the end" (fragmented files)
        shown = sum(min(seg or media, max(0.0, media - start)) for seg, start in edits)
        hidden = media - shown
        beyond = max(start + seg - media for seg, start in edits)
        label = f"track {n + 1} ({t['type']})"
        if hidden / media >= HIDDEN_WARN_SHARE or beyond > TIME_TOLERANCE_S:
            detail = f"{label}: the edit list plays {_clock(max(shown, 0))} of {_clock(media)} of media in the file"
            if beyond > TIME_TOLERANCE_S:
                detail += f", and asks for {beyond:.1f} s past the end of the media"
            results.append(_result("edit_list_coverage", "EDIT_LIST_HIDES_MEDIA", mode, detail))
        elif len(edits) > 1:
            results.append(CheckResult(
                "edit_list_coverage", "INFO",
                f"{label}: the edit list joins {len(edits)} pieces and leaves out {max(hidden, 0):.1f} s of "
                f"{_clock(media)}. This can explain a frame count difference, timestamps that step backward at the "
                f"joins, and trouble seeking in some players",
                value=[{"length_s": round(seg, 3), "media_start_s": round(start, 3)} for seg, start in edits]))
        elif hidden > TIME_TOLERANCE_S:
            results.append(CheckResult(
                "edit_list_coverage", "INFO",
                f"{label}: {hidden:.1f} s of {_clock(media)} is in the file but left out by the edit list (an ordinary "
                f"trim; players do not show it)"))
    return results


def check_movie_duration(layout: dict, mode: str) -> list[CheckResult]:
    movie = layout.get("movie_duration_s")
    longest = max((t["track_duration_s"] or 0.0 for t in layout.get("tracks", [])), default=0.0)
    if not movie or not longest or abs(movie - longest) <= max(TIME_TOLERANCE_S, 0.01 * longest):
        return []
    return [_result("movie_duration", "MOVIE_DURATION_MISMATCH", mode,
                    f"The header gives {_clock(movie)} for the whole file and {_clock(longest)} for its longest track")]


def check_media_complete(probe: dict, layout: Optional[dict], packet_map: dict, file_size: int, mode: str,
                         family: str) -> list[CheckResult]:
    """All of the above for one file. family: 'mov', 'mkv' or 'other'."""
    layout = layout or {}
    results = check_file_end(layout, file_size, mode)
    external = check_external_media(layout, file_size, mode)
    if not external:  # a reference movie has no packets of its own to count
        # a fragmented file lists its frames fragment by fragment, so the header count is not a total
        results += check_frames_present(probe, packet_map, mode, family == "mov" and not layout.get("fragmented"))
    if not results and not external:
        results.append(CheckResult("media_complete", "PASS",
                                   "All the media that the header describes is in the file"))
    results += external
    if family == "mov":
        results += check_overlaps(packet_map, mode)
        results += check_edit_lists(layout, mode)
        results += check_movie_duration(layout, mode)
    if layout.get("trailing_bytes"):
        results.append(CheckResult(
            "trailing_bytes", "INFO",
            f"{layout['trailing_bytes']:,} byte(s) at the end of the file belong to no part of it; harmless to players"))
    return results
