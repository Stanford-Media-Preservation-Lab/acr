"""Content checks: is there picture, is there sound?

A file can be structurally perfect and still hold no program: audio that is digital
silence from first sample to last, picture that is black throughout, or a default audio
track that is silent while another track carries the program. Detection runs in ffmpeg
(`blackdetect`, `silencedetect`) and this module turns its log lines into findings.

A black or silent *leader* or *tail* (bars and tone aside, very common on digitized tape)
is reported as intervals at INFO and never changes the file's status; only a stream with
no content for essentially its whole duration is a WARN. The thresholds are module
constants so they can move into profiles later without changing the logic.
"""

from __future__ import annotations

import re
from typing import Optional

from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult

# ffmpeg filter settings. -50 dB (Michael, 2026-12-30): the noise floor of the poor analog
# tapes the lab digitizes sits above ffmpeg's default of -60 dB, so a "silent" analog track
# would not be called silent at -60. Every sample must stay under this level for SILENCE_MIN_S.
SILENCE_NOISE_DB = -50
SILENCE_MIN_S = 1.0
BLACK_MIN_S = 1.0
BLACK_PIC_TH = 0.98
BLACK_PIX_TH = 0.10

# A stream is "empty" when its silent/black intervals cover at least this share of it.
EMPTY_COVERAGE = 0.99
# Interval lists in the detail text stop here; the JSON value always holds every interval.
MAX_LISTED_INTERVALS = 8
# An interval counts as a leader/tail when it starts/ends within this many seconds of the edge.
EDGE_TOLERANCE_S = 0.5

_SILENCE_START = re.compile(r"silence_start:\s*(-?[0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[0-9.]+)")
_BLACK = re.compile(r"black_start:\s*(-?[0-9.]+)\s+black_end:\s*(-?[0-9.]+)")

_TIME = re.compile(r"time=(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")

Interval = tuple[float, float]


def parse_decoded_duration(stderr: str) -> Optional[float]:
    """Seconds of media ffmpeg decoded, from the last `time=` of its progress line.

    Used only when the container declares no duration (an MKV written without its
    duration element), so black/silence coverage still has a length to measure against.
    """
    last = None
    for h, m, sec in _TIME.findall(stderr):
        last = int(h) * 3600 + int(m) * 60 + float(sec)
    return last if last and last > 0 else None


def parse_silence(stderr: str, total: Optional[float] = None) -> list[Interval]:
    """Silent intervals from silencedetect log lines. A start with no end runs to the end of the stream."""
    out: list[Interval] = []
    start: Optional[float] = None
    for line in stderr.splitlines():
        m = _SILENCE_START.search(line)
        if m:
            if start is not None:  # a start with no end before the next start: close it where the next begins
                out.append((max(start, 0.0), max(start, 0.0)))
            start = float(m.group(1))
            continue
        m = _SILENCE_END.search(line)
        if m and start is not None:
            out.append((max(start, 0.0), float(m.group(1))))
            start = None
    if start is not None and total is not None:
        out.append((max(start, 0.0), total))
    return [(a, b) for a, b in out if b > a]


_ASTATS_KEYS = {
    "Peak level dB": "peak_db",
    "RMS level dB": "rms_db",
    "RMS peak dB": "rms_peak_db",
    "RMS trough dB": "rms_trough_db",
}
_ASTATS_LINE = re.compile(r"\]\s*(Channel:\s*(\d+)|Overall|(Peak level dB|RMS level dB|RMS peak dB|RMS trough dB):\s*(\S+))\s*$")


def _db(text: str) -> Optional[float]:
    """A dB figure from astats; -inf (digital silence) and anything unreadable become None."""
    try:
        v = float(text)
    except ValueError:
        return None
    return None if v in (float("inf"), float("-inf")) or v != v else round(v, 2)


def parse_astats(stderr: str) -> dict:
    """Levels from ffmpeg's astats summary: {'overall': {...}, 'channels': [{'channel': n, ...}]}.

    peak_db is the highest sample (dBFS); rms_db the overall RMS (the average level);
    rms_peak_db / rms_trough_db the loudest and quietest RMS windows. None means no signal
    (-inf: digital silence). Empty dict when astats printed nothing.
    """
    overall: dict = {}
    channels: list[dict] = []
    current: Optional[dict] = None
    for line in stderr.splitlines():
        m = _ASTATS_LINE.search(line)
        if not m:
            continue
        if m.group(2):
            current = {"channel": int(m.group(2))}
            channels.append(current)
        elif m.group(1) == "Overall":
            current = overall
        elif current is not None and m.group(3):
            key = _ASTATS_KEYS[m.group(3)]
            current.setdefault(key, _db(m.group(4)))
    return {"overall": overall, "channels": channels} if overall or channels else {}


def _level_text(levels: dict) -> str:
    o = (levels or {}).get("overall") or {}
    if not o:
        return ""
    peak, rms = o.get("peak_db"), o.get("rms_db")
    fmt = lambda v: "no signal" if v is None else f"{v:.1f} dBFS"
    return f"peak {fmt(peak)}, average (RMS) {fmt(rms)}"


def parse_black(stderr: str) -> list[Interval]:
    """Black intervals from blackdetect log lines."""
    # A start just below zero is normal (MPEG and others begin a little before 0): clamp it
    return [(max(0.0, float(a)), float(b)) for a, b in _BLACK.findall(stderr) if float(b) > float(a)]


def coverage(intervals: list[Interval], total: float) -> float:
    """Share of [0, total] covered by the intervals (overlaps counted once)."""
    if total <= 0:
        return 0.0
    covered, edge = 0.0, 0.0
    for a, b in sorted(intervals):
        a, b = max(a, 0.0), min(b, total)
        if b <= a:
            continue
        covered += b - max(a, edge)
        edge = max(edge, b)
    return min(covered / total, 1.0)


def _clock(seconds: float) -> str:
    tenths = round(max(seconds, 0.0) * 10)
    whole, tenth = divmod(tenths, 10)
    h, rem = divmod(whole, 3600)
    m, sec = divmod(rem, 60)
    frac = f".{tenth}" if tenth else ""
    return f"{h}:{m:02d}:{sec:02d}{frac}" if h else f"{m}:{sec:02d}{frac}"


def describe_intervals(intervals: list[Interval], total: float) -> str:
    """'0:00-0:03 (leader), 9:58-10:00 (tail), ...' — at most MAX_LISTED_INTERVALS, then a count."""
    parts = []
    for a, b in sorted(intervals)[:MAX_LISTED_INTERVALS]:
        where = ""
        if a <= EDGE_TOLERANCE_S:
            where = " (leader)"
        elif total and b >= total - EDGE_TOLERANCE_S:
            where = " (tail)"
        parts.append(f"{_clock(a)}-{_clock(b)}{where}")
    more = len(intervals) - MAX_LISTED_INTERVALS
    return ", ".join(parts) + (f", and {more} more" if more > 0 else "")


def check_video_content(intervals: list[Interval], total: float, mode: str) -> list[CheckResult]:
    """video_content: is the picture black for the whole duration?"""
    if total <= 0:
        return [CheckResult("video_content", "WARN", "Video duration not available — black detection was NOT performed")]
    share = coverage(intervals, total)
    if share >= EMPTY_COVERAGE:
        pattern = get_pattern("VIDEO_ALL_BLACK")
        return [CheckResult(
            "video_content", pattern.severity_for_mode(mode),
            f"The picture is black for {share:.0%} of its {_clock(total)}; no program video was found",
            value=[list(i) for i in intervals], pattern_id=pattern.pattern_id,
        )]
    if intervals:
        return [CheckResult(
            "video_content", "INFO",
            f"Black picture for {sum(b - a for a, b in intervals):.1f} s of {_clock(total)}: "
            f"{describe_intervals(intervals, total)} (picture is present outside these intervals)",
            value=[list(i) for i in intervals],
        )]
    return [CheckResult("video_content", "PASS", "No black intervals of 1 s or longer")]


def check_audio_content(streams: list[dict], mode: str) -> list[CheckResult]:
    """audio_content: per audio stream, is it silent throughout? And is the default track the silent one?

    streams: one dict per audio stream, in file order, with keys
      label (text for the report), default (bool), duration (seconds), intervals (silent intervals).
    A stream silent throughout is a WARN only when no other audio stream carries sound;
    when another does, the finding is that the *default* stream is the silent one.
    """
    results: list[CheckResult] = []

    def value(s: dict) -> dict:
        return {"silent_intervals": [list(i) for i in s["intervals"]], **(s.get("levels") or {})}

    for s in streams:
        s["empty"] = s["duration"] > 0 and coverage(s["intervals"], s["duration"]) >= EMPTY_COVERAGE
    audible = [s for s in streams if not s["empty"]]
    for s in streams:
        total, iv = s["duration"], s["intervals"]
        if total <= 0:
            results.append(CheckResult("audio_content", "WARN",
                                       f"{s['label']}: duration not available — silence detection was NOT performed"))
        elif s["empty"] and not audible:
            pattern = get_pattern("AUDIO_ALL_SILENT")
            results.append(CheckResult(
                "audio_content", pattern.severity_for_mode(mode),
                f"{s['label']}: silent for {coverage(iv, total):.0%} of its {_clock(total)} "
                f"(nothing above {SILENCE_NOISE_DB} dB); no program audio was found"
                + (f" ({_level_text(s.get('levels'))})" if s.get("levels") else ""),
                value=value(s), pattern_id=pattern.pattern_id,
            ))
        elif s["empty"]:
            results.append(CheckResult(
                "audio_content", "INFO",
                f"{s['label']}: silent throughout; another audio stream carries sound"
                + (f" ({_level_text(s.get('levels'))})" if s.get("levels") else ""),
                value=value(s),
            ))
        elif iv:
            results.append(CheckResult(
                "audio_content", "INFO",
                f"{s['label']}: silent for {sum(b - a for a, b in iv):.1f} s of {_clock(total)}: "
                f"{describe_intervals(iv, total)} (sound is present outside these intervals)"
                + (f"; {_level_text(s.get('levels'))}" if s.get("levels") else ""),
                value=value(s),
            ))
        else:
            results.append(CheckResult(
                "audio_content", "PASS",
                f"{s['label']}: no silent intervals of 1 s or longer"
                + (f"; {_level_text(s.get('levels'))}" if s.get("levels") else ""),
                value=value(s) if s.get("levels") else None))
    default = next((s for s in streams if s["default"]), streams[0] if streams else None)
    if default is not None and default["empty"] and audible and len(streams) > 1:
        pattern = get_pattern("DEFAULT_AUDIO_SILENT")
        others = ", ".join(s["label"] for s in audible)
        results.append(CheckResult(
            "default_audio_track", pattern.severity_for_mode(mode),
            f"The default audio stream ({default['label']}) is silent throughout while another stream "
            f"carries sound ({others}); players that open the default track will play silence",
            pattern_id=pattern.pattern_id,
        ))
    return results
