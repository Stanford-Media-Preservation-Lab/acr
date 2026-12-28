"""Audio timeline gaps: places where audio packets leave holes (or overlap).

A capture can drop whole chunks of audio while video keeps running. The file
still decodes, its container and codec checks pass, and the A/V durations differ
by a fraction of a second — but any tool that lays audio samples end to end
(a transcode to MP4, say) loses sync after the first hole. Found on two vrecord
captures (R11, R12): gaps of whole video frames, clustered in bursts of a few seconds.

Reads packet timestamps only (no decoding). The analysis is a pure function over
(pts, duration) pairs so it can be tested without ffprobe.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult

# Smaller than any real dropout (one video frame is 33 ms) but above the rounding
# of coarse container timebases (Matroska rounds timestamps to 1 ms).
GAP_THRESHOLD_S = 0.005
CLUSTER_JOIN_S = 1.0     # gaps closer together than this belong to one burst
MAX_AUDIO_STREAMS = 8
# Real dropouts leave gaps and (almost) no overlaps. When overlaps are about as common as
# gaps the timestamps themselves are unreliable (R09: 36,583 gaps and 60,787 overlaps) and
# "missing audio" cannot be measured from them.
IRREGULAR_MIN_OVERLAPS = 10
IRREGULAR_OVERLAP_TO_GAP_RATIO = 0.5
MAX_CLUSTERS_SHOWN = 4


@dataclass
class AudioGapStats:
    packets: int = 0
    no_duration: int = 0                 # packets without a duration (results less reliable)
    gaps: list = field(default_factory=list)   # [(hole_start_s, length_s)]
    overlaps: int = 0

    @property
    def total_missing_s(self) -> float:
        return sum(length for _, length in self.gaps)

    @property
    def irregular(self) -> bool:
        """Timestamps jump both ways so often that gap sizes mean nothing."""
        return (self.overlaps >= IRREGULAR_MIN_OVERLAPS
                and self.overlaps >= IRREGULAR_OVERLAP_TO_GAP_RATIO * len(self.gaps))


def analyze_audio_packets(
    packets: Iterable[tuple[float, Optional[float]]], threshold_s: float = GAP_THRESHOLD_S,
) -> AudioGapStats:
    """Compare each packet's start to the end of the previous packet."""
    stats = AudioGapStats()
    prev_end: Optional[float] = None
    for pts, dur in packets:
        stats.packets += 1
        if dur is None:
            stats.no_duration += 1
        if prev_end is not None:
            delta = pts - prev_end
            if delta > threshold_s:
                stats.gaps.append((prev_end, delta))
            elif delta < -threshold_s:
                stats.overlaps += 1
        prev_end = None if dur is None else pts + dur
    return stats


def cluster_gaps(gaps: list, join_s: float = CLUSTER_JOIN_S) -> list[dict]:
    """Merge gaps that are close together into bursts: [{start, end, total, count}]."""
    clusters: list[dict] = []
    for start, length in gaps:
        if clusters and start - clusters[-1]["end"] <= join_s:
            c = clusters[-1]
            c["end"] = start + length
            c["total"] += length
            c["count"] += 1
        else:
            clusters.append({"start": start, "end": start + length, "total": length, "count": 1})
    return clusters


def format_time(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def gaps_are_whole_frames(gaps: list, frame_s: Optional[float], tolerance: float = 0.1) -> bool:
    """True if every gap is (close to) a whole number of video frames."""
    if not gaps or not frame_s or frame_s <= 0:
        return False
    for _, length in gaps:
        n = length / frame_s
        if round(n) < 1 or abs(n - round(n)) > tolerance:
            return False
    return True


def video_frame_duration(probe: dict) -> Optional[float]:
    """Frame duration in seconds from the first video stream's avg_frame_rate."""
    for s in probe.get("streams", []):
        if s.get("codec_type") == "video":
            rate = s.get("avg_frame_rate") or s.get("r_frame_rate") or ""
            try:
                num, den = (rate.split("/") + ["1"])[:2]
                num, den = float(num), float(den)
                if num > 0 and den > 0:
                    return den / num
            except ValueError:
                return None
    return None


def describe(stats: AudioGapStats, label: str, frame_s: Optional[float]) -> str:
    clusters = cluster_gaps(stats.gaps)
    shown = "; ".join(
        f"{format_time(c['start'])}–{format_time(c['end'])} ({c['total']:.2f} s)"
        for c in clusters[:MAX_CLUSTERS_SHOWN]
    )
    if len(clusters) > MAX_CLUSTERS_SHOWN:
        shown += f"; and {len(clusters) - MAX_CLUSTERS_SHOWN} more"
    text = (f"{label}: {len(stats.gaps)} gap(s) totalling {stats.total_missing_s:.2f} s of missing audio "
            f"in {len(clusters)} burst(s) — {shown}")
    if gaps_are_whole_frames(stats.gaps, frame_s):
        text += "; every gap is a whole number of video frames"
    if stats.overlaps:
        text += f"; also {stats.overlaps} overlap(s)"
    return text + ". Samples are missing, so audio drifts out of sync after the first gap in any copy that lays samples end to end"


def audio_stream_labels(probe: dict) -> list[str]:
    labels = []
    for s in probe.get("streams", []):
        if s.get("codec_type") == "audio":
            labels.append(f"audio stream {len(labels)} (stream {s.get('index', '?')}, {s.get('codec_name', '?')})")
    return labels


def check_audio_timestamp_gaps(path: Path, probe: dict, mode: str) -> list[CheckResult]:
    """audio_timestamp_gaps: one result per audio stream (first MAX_AUDIO_STREAMS)."""
    from acr.tools import ffprobe  # local import keeps this module's pure functions import-light

    labels = audio_stream_labels(probe)
    if not labels:
        return [CheckResult("audio_timestamp_gaps", "SKIP", "No audio stream")]
    frame_s = video_frame_duration(probe)
    results = []
    for i, label in enumerate(labels[:MAX_AUDIO_STREAMS]):
        stats = analyze_audio_packets(ffprobe.get_audio_packet_timing(path, i))
        if stats.packets == 0:
            results.append(CheckResult("audio_timestamp_gaps", "SKIP", f"{label}: no audio packets with timestamps"))
        elif stats.irregular:
            results.append(CheckResult(
                "audio_timestamp_gaps", "SKIP",
                f"{label}: timestamps are too irregular to measure gaps ({len(stats.gaps):,} gaps and "
                f"{stats.overlaps:,} overlaps among {stats.packets:,} packets); see packet_timestamp_order"))
        elif stats.gaps:
            pattern = get_pattern("AUDIO_TIMESTAMP_GAPS")
            results.append(CheckResult(
                "audio_timestamp_gaps", pattern.severity_for_mode(mode),
                describe(stats, label, frame_s), pattern_id=pattern.pattern_id,
            ))
        elif stats.no_duration > stats.packets // 2:
            results.append(CheckResult(
                "audio_timestamp_gaps", "SKIP",
                f"{label}: most packets have no duration, so gaps cannot be measured"))
        else:
            note = f" ({stats.overlaps} overlap(s))" if stats.overlaps else ""
            results.append(CheckResult(
                "audio_timestamp_gaps", "PASS",
                f"{label}: no gaps in {stats.packets:,} packets{note}"))
    return results
