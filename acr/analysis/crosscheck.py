"""Shared, mode-agnostic cross-tool comparison and container/essence integrity checks.

Runs identically for vendor-qc and accessioned-doc — "never trust the file
extension," disagreements between MediaInfo/ffprobe/MediaTrace are more
diagnostic than any single tool's output, and known-benign tool warnings
(e.g. the AJA metadata-track "unsupported codec id 0" notice) are demoted to
INFO so they don't mask real problems. Adapted from smpl_qc_v210.py's
check_integrity()/check_container()/check_timecode_track(), generalized to
not assume a specific codec/resolution/fps policy (that's vendor-qc's job,
via policy.py + tools/mediaconch.py) or a tmcd timecode track's presence.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult
from acr.util import parse_rational, to_float, to_int

BENIGN_STDERR_PATTERNS = [
    "unsupported codec with id 0",  # AJA/QuickTime proprietary metadata track
    "deprecated pixel format",
    "invalid dropping",             # minor edit-list rounding
    "have zero duration, stream set to be discarded",  # empty data/timecode track (R01); ffprobe drops it
    "(attachment",                  # "Could not find codec parameters for stream N (Attachment ...)": embedded files, not media
]

# Advice ffprobe prints on the line right after each "Could not find codec parameters for stream N" line.
# It says nothing by itself, so it is judged with the line before it: harmless after an attachment
# (FFV1/MKV captures with embedded files), a finding after a real audio or video stream.
PROBE_ADVICE_PHRASE = "consider increasing the value for the 'analyzeduration'"

# ffprobe line for an edit list whose first entry does not start on a key frame (R05).
EDIT_LIST_KEYFRAME_PHRASES = (
    "missing key frame while searching for timestamp",
    "cannot find an index entry before timestamp",   # the companion line ffprobe prints for the same edit list
)

# One-frame difference between nb_frames and duration x fps is normal rounding at the
# end of a file; more than this is a finding.
# A stream that ends well before the other is a different kind of problem from a small
# offset: when the difference is more than this share of the longer stream, the check FAILs
# (R10: video 56.6 s, audio 113.1 s, half the picture missing).
AV_DURATION_FAIL_RATIO = 0.10

# No real video is faster than this. ffprobe's avg_frame_rate comes from the file's own
# timing, so a value above it means the metadata is wrong (R10 reported 30000/1).
MAX_PLAUSIBLE_FPS = 240.0

FRAME_COUNT_TOLERANCE = 1

# Aspect ratio. A declared display aspect ratio that differs from width x height x sample
# aspect ratio by more than this share is a conflict between two statements in the same file.
# 3% is wide enough for the usual NTSC/PAL pixel-aspect variants (10:11 against 8:9 differ by
# 2.3%) and narrow enough to catch a stretched picture.
ASPECT_CONFLICT_TOLERANCE = 0.03
# Outside these bounds a sample or display aspect ratio is not a picture shape anyone intends.
SAR_PLAUSIBLE = (0.25, 4.0)
DAR_PLAUSIBLE = (0.4, 3.0)
# Pixel aspect ratios that standard video formats actually use: square; NTSC 525-line
# (10:11, 8:9 and the 16:9 forms 40:33, 32:27; ITU variants 59:54 and 118:81); PAL 625-line
# (12:11, 16:15 and 16:11, 64:45; ITU 54:59); HDV/DVCPRO HD (4:3, 3:2); 2:1 anamorphic film.
# A SAR near none of these (within 1.5%) is odd for a file whose picture is not film or
# graphics, and is the usual signature of a stretched picture.
STANDARD_SARS = (
    (1, 1), (10, 11), (8, 9), (40, 33), (32, 27), (59, 54), (118, 81),
    (12, 11), (16, 15), (16, 11), (64, 45), (54, 59), (4, 3), (3, 2), (2, 1),
)
SAR_STANDARD_TOLERANCE = 0.015
# Picture shapes (width / height as displayed) that real video formats and common screens use,
# landscape and portrait. A shape within 1.5% of none of these is odd: typically a screen
# recording of a lassoed window or a hand-cropped export. Michael (2026-12-29): that is worth
# a DOCUMENTED status even though it is often harmless.
STANDARD_SHAPES = tuple(sorted({
    1.0, 5 / 4, 4 / 3, 3 / 2, 16 / 10, 16 / 9, 11 / 9, 720 / 486, 1.43, 5 / 3, 1.85, 256 / 135,
    2.0, 2.2, 2.35, 2.39, 2.4, 7 / 3,
} | {1 / x for x in (5 / 4, 4 / 3, 3 / 2, 16 / 10, 16 / 9, 5 / 3, 2.0, 7 / 3)}))
SHAPE_STANDARD_TOLERANCE = 0.015
# Standard-definition rasters (720 samples wide, 480/486/576 lines) at the standard pixel
# aspects show at shapes such as 1.364:1 (PAL 59:54 and 12:11, NTSC 10:11) or 1.82:1 (anamorphic
# 16:9), which are not on the list above but are what real SD transfers have. They are matched
# tightly (0.3%) so a hand-cropped shape just beside them is still noticed.
SD_RASTER_SHAPES = tuple(sorted({
    720 * n / d / h for h, n, d in (
        (480, 10, 11), (480, 40, 33), (486, 10, 11), (486, 40, 33),      # NTSC 4:3 and 16:9
        (576, 59, 54), (576, 12, 11), (576, 118, 81), (576, 16, 11),     # PAL 4:3 and 16:9
    )
}))
SD_SHAPE_TOLERANCE = 0.003

# File extension -> the ffprobe format_name tokens that count as a match. ffprobe names a
# whole demuxer family, e.g. "matroska,webm" for .mkv and "mov,mp4,m4a,3gp,3g2,mj2" for
# every QuickTime/MP4 extension, so the extension itself is often not one of the tokens.
EXTENSION_FORMATS = {
    "mkv": {"matroska", "webm"}, "mka": {"matroska", "webm"}, "mks": {"matroska", "webm"},
    "webm": {"matroska", "webm"},
    "mov": {"mov"}, "qt": {"mov"}, "mp4": {"mov", "mp4"}, "m4v": {"mov", "mp4"},
    "m4a": {"mov", "m4a"}, "3gp": {"mov", "3gp"}, "3g2": {"mov", "3g2"}, "mj2": {"mov", "mj2"},
    "mxf": {"mxf"}, "avi": {"avi"}, "wav": {"wav"}, "w64": {"w64"}, "dv": {"dv"},
    "mpg": {"mpeg"}, "mpeg": {"mpeg"}, "vob": {"mpeg"}, "m2v": {"mpegvideo", "m4v"},
    "ts": {"mpegts"}, "mts": {"mpegts"}, "m2ts": {"mpegts"},
    "flv": {"flv"}, "wmv": {"asf"}, "wma": {"asf"}, "asf": {"asf"},
    "ogg": {"ogg"}, "ogv": {"ogg"}, "mp3": {"mp3"}, "flac": {"flac"},
    "aif": {"aiff"}, "aiff": {"aiff"}, "gxf": {"gxf"},
}

MOOV_REQUIRED_FORMATS = ("mov", "mp4", "m4a", "3gp", "3g2", "mj2")


def check_probe_integrity(probe_stderr: str) -> list[CheckResult]:
    """Surface any structural errors/warnings ffprobe emitted, suppressing
    known-benign patterns to INFO so they don't mask real problems."""
    if not probe_stderr:
        return [CheckResult("probe_integrity", "PASS", "ffprobe reported no errors or warnings")]

    lines = [ln for ln in probe_stderr.splitlines() if ln.strip()]
    benign_lines, edit_list_lines, problem_lines = [], [], []
    previous = ""
    for ln in lines:
        ln_lower = ln.lower()
        about_attachment = PROBE_ADVICE_PHRASE in ln_lower and "(attachment" in previous
        previous = ln_lower
        if about_attachment or any(pat in ln_lower for pat in BENIGN_STDERR_PATTERNS):
            benign_lines.append(ln)
        elif any(phrase in ln_lower for phrase in EDIT_LIST_KEYFRAME_PHRASES):
            edit_list_lines.append(ln)
        else:
            problem_lines.append(ln)

    results = []
    if edit_list_lines:
        pattern = get_pattern("EDIT_LIST_MISSING_KEYFRAME")
        results.append(CheckResult(
            "edit_list", pattern.default_severity,
            f"{len(edit_list_lines)} edit-list notice(s): the edit list starts where there is no key "
            f"frame, so some players start late or show a gray or frozen first frame — "
            f"{edit_list_lines[0][:150]}",
            pattern_id=pattern.pattern_id,
        ))
    if benign_lines:
        results.append(CheckResult(
            "probe_integrity_notice", "INFO",
            f"{len(benign_lines)} known-benign ffprobe notice(s) — example: {benign_lines[0][:120]}",
        ))

    if not problem_lines:
        suffix = f" ({len(benign_lines)} benign notice(s) suppressed)" if benign_lines else ""
        results.append(CheckResult("probe_integrity", "PASS", f"No structural errors or unexpected warnings{suffix}"))
    else:
        first = problem_lines[0].lower()
        if "moov atom not found" in first:
            results.append(CheckResult(
                "probe_integrity", "FAIL",
                f"ffprobe: {problem_lines[0][:200]}", pattern_id="MISSING_MOOV_ATOM",
            ))
        else:
            # check_probe_integrity is only ever called with stderr from a probe
            # that already succeeded (probe_file() raises on nonzero exit, caught
            # upstream as its own FAIL/TOOL_FAILURE) — so anything reaching here
            # is decoder-level chatter ffprobe judged warning-severity via
            # `-v warning`, not a structural failure. Default to WARN rather than
            # text-sniffing for "warning"/"deprecated" substrings, which misses
            # plenty of genuinely benign codec-specific notices (e.g. HEVC's
            # "Unexpected extra rep formats") and would otherwise false-positive
            # FAIL on accessioned-doc's heterogeneous file population.
            results.append(CheckResult(
                "probe_integrity", "WARN",
                f"ffprobe emitted {len(problem_lines)} unclassified warning-level line(s) — "
                f"first: {problem_lines[0][:200]}",
            ))
    return results


def check_moov_atom(mediatrace_data: dict, format_name: str) -> list[CheckResult]:
    """Cross-check moov-atom presence against MediaTrace's binary anatomy for
    QuickTime/MP4-family containers (no-op for other formats)."""
    if not any(fmt in (format_name or "").lower() for fmt in MOOV_REQUIRED_FORMATS):
        return [CheckResult("moov_atom", "SKIP", f"Not a QuickTime/MP4-family container ({format_name!r})")]

    if not mediatrace_data:
        return [CheckResult("moov_atom", "SKIP", "MediaTrace data unavailable")]

    if _tree_contains_value(mediatrace_data, "moov"):
        return [CheckResult("moov_atom", "PASS", "moov atom present")]
    return [CheckResult(
        "moov_atom", "FAIL", "No moov atom found in MediaTrace binary anatomy",
        pattern_id="MISSING_MOOV_ATOM",
    )]


def _tree_contains_value(node, target: str) -> bool:
    if isinstance(node, dict):
        return any(_tree_contains_value(v, target) for v in node.values())
    if isinstance(node, list):
        return any(_tree_contains_value(v, target) for v in node)
    return node == target


def check_extension_format_match(path: Path, format_name: str) -> list[CheckResult]:
    """Extension is never trusted as the actual format — this check only
    flags a WARN when they disagree, it never gates format routing."""
    ext = path.suffix.lower().lstrip(".")

    if not ext:
        # A missing extension is itself worth flagging, not silently skipped —
        # distinct from "format_name unavailable" below, which is a probe gap.
        return [CheckResult(
            "extension_format_match", "WARN",
            f"Filename has no extension (detected format: {format_name!r})",
            pattern_id="EXTENSION_FORMAT_MISMATCH",
        )]
    if not format_name:
        return [CheckResult("extension_format_match", "SKIP", "Detected format_name unavailable")]

    fmt_tokens = [t.strip().lower() for t in format_name.replace(",", " ").split()]
    accepted = EXTENSION_FORMATS.get(ext, set()) | {ext}
    if accepted & set(fmt_tokens) or any(ext in t for t in fmt_tokens):
        return [CheckResult("extension_format_match", "PASS", f".{ext} matches detected format {format_name!r}")]
    return [CheckResult(
        "extension_format_match", "WARN",
        f".{ext} does not match detected format {format_name!r}",
        pattern_id="EXTENSION_FORMAT_MISMATCH",
    )]


def check_container_codec_validity(probe: dict) -> list[CheckResult]:
    """Flag a video stream whose codec_tag_string (the raw fourcc found in
    the container) didn't resolve to any codec_name ffprobe recognizes —
    a reasonable proxy for a "Frankenstein" file (codec not valid for its
    declared container) without needing per-container-format codec tables.
    A stream ffprobe fully understands always has a non-empty codec_name;
    an unresolved but present tag is the mismatch signal."""
    video_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    results = []
    for s in video_streams:
        codec_name = (s.get("codec_name") or "").lower()
        tag = (s.get("codec_tag_string") or "").strip().strip("[]0")
        if codec_name in ("", "none", "unknown") and tag:
            results.append(CheckResult(
                "container_codec_validity", "FAIL",
                f"Video stream has codec tag {s.get('codec_tag_string')!r} that ffprobe could not "
                f"resolve to a known codec — possible container/codec mismatch",
                pattern_id="CONTAINER_CODEC_MISMATCH",
            ))
    if not results:
        results.append(CheckResult("container_codec_validity", "PASS", "All streams have recognized codecs"))
    return results


def check_stream_inventory(probe: dict) -> list[CheckResult]:
    streams = probe.get("streams", [])
    video_count = sum(1 for s in streams if s.get("codec_type") == "video")
    audio_count = sum(1 for s in streams if s.get("codec_type") == "audio")

    results = []
    if video_count == 1:
        results.append(CheckResult("stream_video_count", "PASS", "1 video stream"))
    elif video_count == 0:
        results.append(CheckResult("stream_video_count", "FAIL", "No video stream found"))
    else:
        results.append(CheckResult(
            "stream_video_count", "WARN", f"{video_count} video streams (expected 1)",
            pattern_id="MULTI_VIDEO_STREAM",
        ))

    if audio_count >= 1:
        results.append(CheckResult("stream_audio_count", "PASS", f"{audio_count} audio stream(s)"))
    else:
        results.append(CheckResult("stream_audio_count", "WARN", "No audio stream found"))

    return results


def _tag(stream: dict, name: str):
    """A stream tag by name, ignoring case (Matroska writers disagree: DURATION, duration)."""
    for key, value in (stream.get("tags") or {}).items():
        if key.upper() == name:
            return value
    return None


def parse_tag_duration(text) -> Optional[float]:
    """'00:12:34.567000000' -> seconds. Matroska stores per-stream durations as text tags."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        return float(text)
    except ValueError:
        return None


def stream_duration(stream: dict) -> Optional[float]:
    """The stream's duration in seconds.

    ffprobe's own `duration` when it has one. Matroska streams have none (the container
    keeps one duration for the whole segment), only a `DURATION` tag the muxer wrote at
    the end, so the audio/video comparison silently skipped on every MKV (R10, 2026-12-28).
    """
    value = to_float(stream.get("duration"))
    if value is not None:
        return value
    return parse_tag_duration(_tag(stream, "DURATION"))


def stream_frame_count(stream: dict) -> Optional[int]:
    """nb_frames, or the NUMBER_OF_FRAMES tag some Matroska muxers (mkvmerge) write."""
    value = to_int(stream.get("nb_frames"))
    if value is not None:
        return value
    return to_int(_tag(stream, "NUMBER_OF_FRAMES"))


def check_av_duration_sync(probe: dict, threshold_s: float = 1.0) -> list[CheckResult]:
    streams = probe.get("streams", [])
    video_s = [s for s in streams if s.get("codec_type") == "video"]
    audio_s = [s for s in streams if s.get("codec_type") == "audio"]
    if not video_s or not audio_s:
        return [CheckResult("av_duration_sync", "SKIP", "Need at least one video and one audio stream")]

    v_dur, a_dur = stream_duration(video_s[0]), stream_duration(audio_s[0])
    if v_dur is None or a_dur is None:
        return [CheckResult("av_duration_sync", "SKIP", "Duration not available for one or both streams")]

    delta = abs(v_dur - a_dur)
    if delta <= threshold_s:
        return [CheckResult("av_duration_sync", "PASS", f"{delta:.4f}s (threshold {threshold_s}s)")]
    shorter, longer = ("video", "audio") if v_dur < a_dur else ("audio", "video")
    large = delta > AV_DURATION_FAIL_RATIO * max(v_dur, a_dur)
    return [CheckResult(
        "av_duration_sync", "FAIL" if large else "WARN",
        f"{delta:.4f}s — audio and video durations differ by more than {threshold_s}s: "
        f"video {v_dur:.3f}s, audio {a_dur:.3f}s ({shorter} ends first; the {longer} continues for "
        f"{delta:.1f}s after it)",
        pattern_id="STREAM_DURATION_MISMATCH",
    )]


def check_duration_declared(probe: dict) -> list[CheckResult]:
    """Does the container say how long the file is?

    A file whose container and streams declare no duration at all (typically a Matroska
    file written without its Duration and Cues elements, e.g. streamed to a pipe) plays
    from the start but players cannot show its length or seek reliably. ffprobe and acr
    can still measure it by reading the whole file, so this is a documentation finding,
    not a failure.
    """
    streams = probe.get("streams", [])
    if not any(s.get("codec_type") in ("video", "audio") for s in streams):
        return [CheckResult("duration_declared", "SKIP", "No audio or video stream")]
    fmt_duration = to_float((probe.get("format") or {}).get("duration"))
    if fmt_duration and fmt_duration > 0:
        return [CheckResult("duration_declared", "PASS", f"Container declares a duration ({fmt_duration:.3f} s)")]
    if any((stream_duration(s) or 0) > 0 for s in streams):
        return [CheckResult("duration_declared", "PASS", "Stream duration declared (no container duration)")]
    pattern = get_pattern("DURATION_NOT_DECLARED")
    return [CheckResult(
        "duration_declared", pattern.default_severity,
        "Neither the container nor any stream declares a duration; players cannot show the length "
        "and may not seek reliably",
        pattern_id=pattern.pattern_id,
    )]


def check_declared_frame_rate(probe: dict) -> list[CheckResult]:
    """Flag a video stream whose average frame rate is not a possible frame rate.

    Only avg_frame_rate is judged: r_frame_rate legitimately reads 1000/1 or 90000/1 on
    variable-rate files because it falls back to the container's timebase.
    """
    video_s = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    if not video_s:
        return [CheckResult("frame_rate_declared", "SKIP", "No video stream")]
    text = video_s[0].get("avg_frame_rate", "")
    avg = parse_rational(text)
    if not avg or avg[1] <= 0 or avg[0] <= 0:
        return [CheckResult("frame_rate_declared", "SKIP", f"avg_frame_rate not available ({text!r})")]
    fps = avg[0] / avg[1]
    if fps > MAX_PLAUSIBLE_FPS:
        return [CheckResult(
            "frame_rate_declared", "WARN",
            f"avg_frame_rate is {text} ({fps:,.0f} frames per second), which is not a possible "
            f"frame rate; r_frame_rate is {video_s[0].get('r_frame_rate')!r} — the file's frame-rate "
            f"metadata is wrong, so players and tools that trust it may time the video incorrectly",
            pattern_id="IMPLAUSIBLE_FRAME_RATE",
        )]
    return [CheckResult("frame_rate_declared", "PASS", f"avg_frame_rate {text} ({fps:.3f} fps)")]


def _ratio(text) -> Optional[float]:
    """Parse ffprobe's 'N:M' (or 'N/M') ratio text; None when absent, '0:1' or malformed."""
    if not isinstance(text, str):
        return None
    for sep in (":", "/"):
        if sep in text:
            a, _, b = text.partition(sep)
            try:
                num, den = float(a), float(b)
            except ValueError:
                return None
            return num / den if num > 0 and den > 0 else None
    return None


def check_aspect_ratio(probe: dict) -> list[CheckResult]:
    """Compare the coded size with the declared sample (SAR) and display (DAR) aspect ratios.

    Three findings, each a WARN: the declared DAR disagrees with width x height x SAR (two
    statements in the file that cannot both be true, so players disagree on the shape);
    a SAR outside 0.25-4 or a resulting display shape outside 0.4-3.0 (not a picture anyone
    intends, e.g. a 4:1 pixel that plays stretched). Unspecified values ('0:1', absent) are
    not findings: that is how most files without anamorphic video are written.
    """
    video_s = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    if not video_s:
        return [CheckResult("aspect_ratio", "SKIP", "No video stream")]
    vs = video_s[0]
    width, height = to_int(vs.get("width")), to_int(vs.get("height"))
    if not width or not height:
        return [CheckResult("aspect_ratio", "SKIP", "Coded width/height not available")]

    sar_text, dar_text = vs.get("sample_aspect_ratio"), vs.get("display_aspect_ratio")
    sar, dar = _ratio(sar_text), _ratio(dar_text)
    coded = width / height
    shape = coded * (sar if sar else 1.0)
    shown = f"{width}x{height}, SAR {sar_text or 'unspecified'}, DAR {dar_text or 'unspecified'}"

    shown_shape = dar if dar is not None else shape  # what a player shows: the declared DAR when there is one
    problems: list[CheckResult] = []
    if sar is not None and not SAR_PLAUSIBLE[0] <= sar <= SAR_PLAUSIBLE[1]:
        problems.append(CheckResult(
            "aspect_ratio", "WARN",
            f"Sample aspect ratio {sar_text} is not a plausible pixel shape ({shown}); the picture "
            f"will play stretched or squeezed",
            pattern_id="IMPLAUSIBLE_ASPECT_RATIO",
        ))
    elif not DAR_PLAUSIBLE[0] <= shape <= DAR_PLAUSIBLE[1]:
        problems.append(CheckResult(
            "aspect_ratio", "WARN",
            f"The picture shape from the coded size and sample aspect ratio is {shape:.2f}:1 "
            f"({shown}), outside the range of real video shapes",
            pattern_id="IMPLAUSIBLE_ASPECT_RATIO",
        ))
    elif sar is not None and not any(
        abs(sar - n / d) / (n / d) <= SAR_STANDARD_TOLERANCE for n, d in STANDARD_SARS
    ):
        problems.append(CheckResult(
            "aspect_ratio", "WARN",
            f"Sample aspect ratio {sar_text} ({sar:.3f}) is not a pixel shape used by standard video "
            f"formats ({shown}); the picture is shown stretched to {shape:.2f}:1 — check how it plays "
            f"and what shape the source had",
            pattern_id="NONSTANDARD_PIXEL_ASPECT",
        ))
    elif not (
        any(abs(shown_shape - std) / std <= SHAPE_STANDARD_TOLERANCE for std in STANDARD_SHAPES)
        or any(abs(shown_shape - std) / std <= SD_SHAPE_TOLERANCE for std in SD_RASTER_SHAPES)
    ):
        problems.append(CheckResult(
            "aspect_ratio", "WARN",
            f"The picture is shown at {shown_shape:.3f}:1 ({shown}), which is not a common video or screen "
            f"shape; typical of a screen recording of a window or a hand-cropped export, and noted so the "
            f"file's true frame shape is on record",
            pattern_id="NONSTANDARD_DISPLAY_ASPECT",
        ))
    if dar is not None and abs(dar - shape) / shape > ASPECT_CONFLICT_TOLERANCE:
        problems.append(CheckResult(
            "aspect_ratio", "WARN",
            f"Declared display aspect ratio {dar_text} ({dar:.3f}) disagrees with coded size x sample "
            f"aspect ratio ({shape:.3f}) ({shown}); players that trust one or the other will show a "
            f"different shape",
            pattern_id="ASPECT_RATIO_CONFLICT",
        ))
    if problems:
        return problems
    return [CheckResult("aspect_ratio", "PASS", f"Aspect ratio consistent ({shown}; shape {shape:.3f}:1)")]


def check_frame_count_vs_duration(probe: dict) -> list[CheckResult]:
    """Generic version of smpl_qc_v210.py's check_timecode_track(), without
    requiring a tmcd track: compares the video stream's own nb_frames against
    round(duration x fps). A non-zero delta doesn't assert a verdict on its
    own — it's WARN regardless of magnitude; analysis/frame_timing.py's
    classification is what determines whether it's a benign SPIN_DOWN/
    TIMEBASE_ROUNDING artifact or genuine DROPPED_FRAMES (see modes/*.py's
    reconciliation step)."""
    video_s = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    if not video_s:
        return [CheckResult("frame_count_vs_duration", "SKIP", "No video stream")]

    vs = video_s[0]
    v_actual = stream_frame_count(vs)
    v_duration = stream_duration(vs)
    v_fps = parse_rational(vs.get("r_frame_rate", ""))

    if v_actual is None:
        return [CheckResult("frame_count_vs_duration", "SKIP", "nb_frames not available")]
    if v_duration is None or not v_fps or v_fps[0] <= 0:
        return [CheckResult("frame_count_vs_duration", "SKIP", f"Could not derive expected frame count (duration={v_duration}, fps={v_fps})")]

    v_expected = round(v_duration * v_fps[0] / v_fps[1])
    delta = v_actual - v_expected
    if delta == 0:
        return [CheckResult("frame_count_vs_duration", "PASS", f"Frame count matches duration-derived expected: {v_actual}")]

    if abs(delta) <= FRAME_COUNT_TOLERANCE:
        return [CheckResult(
            "frame_count_vs_duration", "INFO",
            f"Frame count differs from duration-derived expected by {delta:+d}: actual={v_actual}, "
            f"expected={v_expected} — normal rounding at the end of the file",
        )]
    note = "small tail artifact is possible" if abs(delta) <= 5 else (
        "more than rounding explains; for the cause see packet_timestamp_order (timestamps that step "
        "backward) and, with --full, frame_timing in this report"
    )
    return [CheckResult(
        "frame_count_vs_duration", "WARN",
        f"Discrepancy: actual={v_actual}, expected={v_expected}, delta={delta:+d} — {note}",
    )]


def check_cross_tool_duration(probe: dict, mediainfo_data: dict, threshold_s: float = 1.0) -> list[CheckResult]:
    """Compare MediaInfo's reported duration against ffprobe's — the
    "reported vs actual" cross-check Doc A calls out as a truncation signal:
    if MediaInfo reports N minutes but ffprobe's container index only
    accounts for M < N minutes, the file may be truncated."""
    ffprobe_dur = to_float(probe.get("format", {}).get("duration"))
    if ffprobe_dur is None:
        return [CheckResult("cross_tool_duration", "SKIP", "ffprobe duration unavailable")]

    mi_dur = _extract_mediainfo_duration_s(mediainfo_data)
    if mi_dur is None:
        return [CheckResult("cross_tool_duration", "SKIP", "MediaInfo duration unavailable")]

    delta = abs(mi_dur - ffprobe_dur)
    if delta <= threshold_s:
        return [CheckResult("cross_tool_duration", "PASS", f"MediaInfo/ffprobe duration agree within {threshold_s}s ({delta:.3f}s delta)")]
    return [CheckResult(
        "cross_tool_duration", "WARN",
        f"MediaInfo reports {mi_dur:.3f}s, ffprobe reports {ffprobe_dur:.3f}s "
        f"(delta {delta:.3f}s) — possible truncation or partial write",
    )]


def _extract_mediainfo_duration_s(mediainfo_data: dict) -> Optional[float]:
    """MediaInfo's JSON General track reports Duration in seconds as a
    decimal string (e.g. "17.000"), confirmed against a real local .mov file."""
    tracks = (mediainfo_data or {}).get("media", {}).get("track", [])
    for t in tracks:
        if t.get("@type") == "General":
            return to_float(t.get("Duration"))
    return None


def run_crosscheck(
    path: Path,
    probe: dict,
    probe_stderr: str,
    mediainfo_data: dict,
    mediatrace_data: dict,
    av_duration_threshold_s: float = 1.0,
) -> list[CheckResult]:
    """Run the full shared crosscheck layer. Returns a flat list of CheckResult."""
    fmt = probe.get("format", {})
    format_name = fmt.get("format_name", "")

    results: list[CheckResult] = []
    results += check_probe_integrity(probe_stderr)
    results += check_extension_format_match(path, format_name)
    results += check_container_codec_validity(probe)
    results += check_stream_inventory(probe)
    results += check_av_duration_sync(probe, av_duration_threshold_s)
    results += check_frame_count_vs_duration(probe)
    results += check_duration_declared(probe)
    results += check_declared_frame_rate(probe)
    results += check_aspect_ratio(probe)
    results += check_moov_atom(mediatrace_data, format_name)
    results += check_cross_tool_duration(probe, mediainfo_data, av_duration_threshold_s)
    return results
