"""Content checks: is there picture, is there sound?

A file can be structurally perfect and still hold no program: audio that is digital
silence from first sample to last, picture that is black throughout, or a default audio
track that is silent while another track carries the program. Detection runs in ffmpeg
(`blackdetect`, `silencedetect`) and this module turns its log lines into findings.

A black or silent *leader* or *tail* (bars and tone aside, very common on digitized tape)
is reported as intervals at INFO and never changes the file's status; only a stream with
no content for essentially its whole duration is a WARN. The thresholds are module
constants so they can move into profiles later without changing the logic.

Two kinds of silence are kept apart. "Silent" means nothing above SILENCE_NOISE_DB, which
includes a quiet noise floor. "Digital silence" means every sample is exactly zero, which no
analog source produces: it is written by software, or by a capture with nothing arriving.
Digital silence in all channels at once is normal in edited programs (between clips, under
titles) and is only listed. One channel of a stereo pair at zero while the other carries sound
is a WARN (check_audio_channels).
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
# Digital silence. The samples are converted to double first (see tools/ffmpeg_content.py): on 16-bit
# integer samples silencedetect rounds a threshold this low to zero and then finds nothing at all.
# -150 dB is below the smallest nonzero 24-bit sample (-138 dB), so only zeros pass.
DIGITAL_SILENCE_DB = -150
# A channel whose highest sample over the whole stream is at or under this is dead. Not simply
# -inf: some decoders (AC-3) return a dead channel as noise near -100 dBFS, and a capture device with
# nothing connected records faint converter noise (peaks of -84.3 to -84.9 dBFS on three real captures).
DEAD_CHANNEL_PEAK_DB = -80.0
# Above this many channels an empty channel is normal (surround center or LFE, multi-input
# recorders), so it is noted at INFO instead of WARN.
MAX_CHANNELS_FOR_WARN = 2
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
_CHANNEL = re.compile(r"channel:\s*(\d+)\s*\|")  # only silencedetect's mono mode (the digital one) prints this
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
    """Silent intervals (nothing above SILENCE_NOISE_DB in any channel) from silencedetect log lines.

    A start with no end runs to the end of the stream. Per-channel lines belong to the digital
    silence detector and are left to parse_digital_silence.
    """
    return _parse_silence_lines([ln for ln in stderr.splitlines() if not _CHANNEL.search(ln)], total)


def parse_digital_silence(stderr: str, total: Optional[float] = None) -> dict[int, list[Interval]]:
    """{channel number from 1: intervals where every sample of that channel is zero}.

    silencedetect counts channels from 0; astats and the reports count from 1.
    """
    lines: dict[int, list[str]] = {}
    for line in stderr.splitlines():
        m = _CHANNEL.search(line)
        if m:
            lines.setdefault(int(m.group(1)) + 1, []).append(line)
    parsed = {ch: _parse_silence_lines(ls, total) for ch, ls in sorted(lines.items())}
    return {ch: iv for ch, iv in parsed.items() if iv}


def _parse_silence_lines(lines: list[str], total: Optional[float]) -> list[Interval]:
    out: list[Interval] = []
    start: Optional[float] = None
    for line in lines:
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


def intersect(a: list[Interval], b: list[Interval]) -> list[Interval]:
    """The parts of the timeline that are in both lists."""
    out = [(max(x0, y0), min(x1, y1)) for x0, x1 in a for y0, y1 in b]
    return sorted((s, e) for s, e in out if e > s)


def subtract(a: list[Interval], b: list[Interval]) -> list[Interval]:
    """The parts of a that are in none of b."""
    out = sorted(a)
    for y0, y1 in sorted(b):
        nxt: list[Interval] = []
        for x0, x1 in out:
            if y1 <= x0 or y0 >= x1:
                nxt.append((x0, x1))
                continue
            if x0 < y0:
                nxt.append((x0, y0))
            if y1 < x1:
                nxt.append((y1, x1))
        out = nxt
    return out


def _at_least(intervals: list[Interval], seconds: float) -> list[Interval]:
    return [(a, b) for a, b in intervals if b - a >= seconds]


def digital_silence_all_channels(digital: dict[int, list[Interval]], n_channels: int) -> list[Interval]:
    """Intervals of 1 s or longer where every channel is at exact zero at the same time."""
    if not n_channels or len(digital) < n_channels:
        return []  # a channel with no zero intervals: never all of them at once
    common: Optional[list[Interval]] = None
    for iv in digital.values():
        common = iv if common is None else intersect(common, iv)
    return _at_least(common or [], SILENCE_MIN_S)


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
        digital = s.get("digital") or {}
        return {
            "silent_intervals": [list(i) for i in s["intervals"]],
            "digital_silence_intervals": [list(i) for i in digital_all(s)],
            "channel_digital_silence": [
                {"channel": ch, "intervals": [list(i) for i in iv]} for ch, iv in digital.items()],
            **(s.get("levels") or {}),
        }

    def digital_all(s: dict) -> list[Interval]:
        return digital_silence_all_channels(s.get("digital") or {}, s.get("channels") or 0)

    def digital_text(s: dict) -> str:
        iv = digital_all(s)
        return (f"; digital silence, every sample exactly zero: {describe_intervals(iv, s['duration'])}"
                if iv else "")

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
                + digital_text(s)
                + (f"; {_level_text(s.get('levels'))}" if s.get("levels") else ""),
                value=value(s),
            ))
        else:
            results.append(CheckResult(
                "audio_content", "PASS",
                f"{s['label']}: no silent intervals of 1 s or longer"
                + (f"; {_level_text(s.get('levels'))}" if s.get("levels") else ""),
                value=value(s) if s.get("levels") else None))
    for s in audible:
        if s["duration"] > 0:
            results += check_audio_channels(s, mode)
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


def dead_channels(levels: dict) -> tuple[list[int], list[int]]:
    """(dead, all) channel numbers from the astats levels.

    A stream whose layout changes partway gets one astats summary per layout, so a channel
    number can appear more than once; it is dead only if it is dead in every one of them.
    """
    dead: dict[int, bool] = {}
    for c in (levels or {}).get("channels") or []:
        if "peak_db" not in c:
            continue
        peak = c["peak_db"]  # None is -inf: every sample zero
        dead[c["channel"]] = dead.get(c["channel"], True) and (peak is None or peak <= DEAD_CHANNEL_PEAK_DB)
    return sorted(ch for ch, d in dead.items() if d), sorted(dead)


def check_audio_channels(s: dict, mode: str) -> list[CheckResult]:
    """audio_channels: in a stream that carries sound, is one channel dead, or does one drop to zero?

    s: one stream as passed to check_audio_content, plus
      levels (parse_astats), digital (parse_digital_silence), channels (count).
    A dropout counts only where the stream is not silent anyway, so a gap or leader shared by
    all channels is never one.
    """
    dead, known = dead_channels(s.get("levels") or {})
    if len(known) < 2:
        return []  # mono, or no per-channel levels: nothing to compare
    warn = len(known) <= MAX_CHANNELS_FOR_WARN
    results: list[CheckResult] = []

    def add(pattern_id: str, detail: str, value) -> None:
        pattern = get_pattern(pattern_id)
        if warn:
            results.append(CheckResult("audio_channels", pattern.severity_for_mode(mode), detail,
                                       value=value, pattern_id=pattern_id))
        else:
            results.append(CheckResult(
                "audio_channels", "INFO",
                f"{detail}. Noted only: in a stream of {len(known)} channels, empty channels are common",
                value=value))

    if dead:
        names = ", ".join(str(ch) for ch in dead)
        noun, verb = ("channel", "carries") if len(dead) == 1 else ("channels", "carry")
        add("DEAD_AUDIO_CHANNEL",
            f"{s['label']}: {noun} {names} of {len(known)} {verb} no signal for the whole duration while "
            f"another channel carries sound"
            + (" (normal for a mono program recorded on one channel)" if warn else ""),
            {"dead_channels": dead})

    dropouts = {}
    for ch, iv in (s.get("digital") or {}).items():
        if ch in dead:
            continue
        gone = _at_least(subtract(iv, s["intervals"]), SILENCE_MIN_S)
        if gone:
            dropouts[ch] = gone
    if dropouts:
        parts = [f"channel {ch} for {sum(b - a for a, b in iv):.1f} s: {describe_intervals(iv, s['duration'])}"
                 for ch, iv in dropouts.items()]
        add("AUDIO_CHANNEL_DROPOUT",
            f"{s['label']}: a channel drops to digital silence (every sample zero) while another carries "
            f"sound; " + "; ".join(parts),
            [{"channel": ch, "intervals": [list(i) for i in iv]} for ch, iv in dropouts.items()])

    if not results:
        results.append(CheckResult("audio_channels", "PASS",
                                   f"{s['label']}: all {len(known)} channels carry signal, and none drops to "
                                   f"digital silence for 1 s or longer while another carries sound"))
    return results
