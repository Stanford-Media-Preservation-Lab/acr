"""Turn a raw ffmpeg/ffprobe stderr log into a short, readable summary.

A failing decode can print tens of thousands of near-identical lines, each
prefixed with a different memory address, so a plain `stderr[:300]` shows the
first harmless line (e.g. "Guessed Channel Layout: stereo") and cuts off the
real error. This groups messages by component and text (addresses removed),
counts them, ignores known-benign notes, and reports the most frequent ones.
Pure functions; no I/O.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field

# "[h264 @ 0x7b3cc99500] reference count 1 overflow"  /  "[aist#0:1/pcm_s16le @ 0x...] Guessed ..."
_LINE = re.compile(r"^\[(?P<component>[^\]@]+?)\s*@\s*0x[0-9a-fA-F]+\]\s*(?P<message>.*)$")
# A second bracketed prefix inside the message: "[vist#0:0/prores @ 0x1] [dec:prores @ 0x2] Error ..."
_NESTED = re.compile(r"^\[(?P<component>[^\]@]+?)\s*@\s*0x[0-9a-fA-F]+\]\s*(?P<message>.*)$")
_ANY_ADDRESS = re.compile(r"\s*@\s*0x[0-9a-fA-F]+")
_REPEATED = re.compile(r"^\s*Last message repeated (?P<n>\d+) times?\s*$")
_STREAM_SUFFIX = re.compile(r"[#:/].*$")  # "aist#0:1/pcm_s16le" -> "aist"

# Informational lines ffmpeg prints about healthy files.
BENIGN_MESSAGE_PHRASES = (
    "guessed channel layout",
)


@dataclass
class LogSummary:
    total: int = 0                      # all non-benign messages, repeats included
    distinct: int = 0
    benign: int = 0                     # benign messages ignored
    top: list = field(default_factory=list)  # [(label, count)], most frequent first

    @property
    def has_problems(self) -> bool:
        return self.total > 0


_NONMONO_MUXER = re.compile(r"non monotonically increasing dts to muxer in stream (?P<i>\d+)")
_NONMONO_OUTPUT = re.compile(r"Non-monotonous DTS in output stream (?P<o>\d+):(?P<i>\d+)")


def count_nonmonotonic_dts(stderr: str) -> dict:
    """{stream_index: number of backward-timestamp warnings} from a stream-copy log.

    Understands both wordings ffmpeg uses ("Application provided invalid, non
    monotonically increasing dts to muxer in stream N" and the older
    "Non-monotonous DTS in output stream O:N").
    """
    counts: dict = {}
    for line in (stderr or "").splitlines():
        m = _NONMONO_MUXER.search(line) or _NONMONO_OUTPUT.search(line)
        if m:
            i = int(m.group("i"))
            counts[i] = counts.get(i, 0) + 1
    return counts


_FFV1_CRC = re.compile(r"slice CRC mismatch \S*?!?\s*at (?P<t>[0-9.]+) seconds", re.IGNORECASE)


def ffv1_crc_errors(stderr: str) -> tuple[int, list[float]]:
    """(number of FFV1 slices whose stored checksum does not match, times in seconds).

    The encoder stored a checksum with every slice, so a mismatch proves the picture data
    changed after it was written. ffmpeg conceals the slice, carries on and exits 0, even
    with -xerror, so the exit code says nothing about it.
    """
    count, times, last = 0, set(), False
    for line in (stderr or "").splitlines():
        rep = _REPEATED.match(line)
        if rep:
            count += int(rep.group("n")) if last else 0
            continue
        last = "slice crc mismatch" in line.lower()
        if last:
            count += 1
            m = _FFV1_CRC.search(line)
            if m:
                times.add(float(m.group("t")))
    return count, sorted(times)


def _component_name(raw: str) -> str:
    return _STREAM_SUFFIX.sub("", raw.strip())


def summarize_log(stderr: str, top_n: int = 4) -> LogSummary:
    counts: "OrderedDict[str, int]" = OrderedDict()
    benign = 0
    last_key = None
    last_benign = False
    for line in (stderr or "").splitlines():
        if not line.strip():
            continue
        rep = _REPEATED.match(line)
        if rep:
            n = int(rep.group("n"))
            if last_benign:
                benign += n
            elif last_key is not None:
                counts[last_key] += n
            continue
        m = _LINE.match(line)
        if m:
            component, message = _component_name(m.group("component")), m.group("message").strip()
            nested = _NESTED.match(message)
            while nested:  # prefer the innermost (decoder) name; drop its address
                component = _component_name(nested.group("component").split(":")[-1])
                message = nested.group("message").strip()
                nested = _NESTED.match(message)
            message = _ANY_ADDRESS.sub("", message)
        else:
            component, message = "", line.strip()
        if any(p in message.lower() for p in BENIGN_MESSAGE_PHRASES):
            benign += 1
            last_benign, last_key = True, None
            continue
        key = f"{component}: {message}" if component else message
        counts[key] = counts.get(key, 0) + 1
        last_key, last_benign = key, False
    ordered = sorted(counts.items(), key=lambda kv: -kv[1])  # stable: ties keep first-seen order
    return LogSummary(total=sum(counts.values()), distinct=len(counts), benign=benign,
                      top=ordered[:top_n])


def format_summary(s: LogSummary, max_len: int = 500) -> str:
    """One readable line: '12,345 messages (3 distinct): prores: invalid frame header (x12,000); ...'"""
    if not s.has_problems:
        return "no decoder messages"
    parts = []
    for label, n in s.top:
        parts.append(label if n == 1 else f"{label} (x{n:,})")
    more = s.distinct - len(s.top)
    text = f"{s.total:,} message(s), {s.distinct} distinct: " + "; ".join(parts)
    if more > 0:
        text += f"; and {more} more kind(s)"
    return text if len(text) <= max_len else text[: max_len - 3] + "..."
