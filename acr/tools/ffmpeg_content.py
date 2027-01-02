"""ffmpeg content scan: black picture and silent audio.

One decode of each audio stream (silencedetect, astats levels, and a second silencedetect that
finds exact zeros per channel), run separately so a
finding belongs to a named stream; always on, because a missed audio capture is a common
delivery mistake and audio decodes are cheap (the demuxer still reads the whole file). The
black-picture scan (blackdetect, a full video decode) runs only with --detect-black-video.
Like the null pass it has no timeout: a long file takes the time it takes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from acr.analysis import content
from acr.analysis.crosscheck import stream_duration
from acr.report.schema import CheckResult
from acr.tools.errors import raise_for_tool_failure
from acr.util import to_float, to_int

TIMEOUT_CONTENT_SCAN = None


def _run(cmd: list[str]) -> tuple[int, str]:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_CONTENT_SCAN)
    raise_for_tool_failure("ffmpeg", r.returncode, r.stderr)
    return r.returncode, r.stderr


def _total(stream: dict, probe: dict) -> float:
    d = stream_duration(stream)
    if d is None:
        d = to_float((probe.get("format") or {}).get("duration"))
    return d or 0.0


def scan_video(path: Path, video_index: int) -> tuple[int, str]:
    return _run([
        "ffmpeg", "-nostdin", "-stats_period", "30", "-v", "info", "-i", str(path), "-map", f"0:v:{video_index}",
        "-an", "-sn", "-dn",
        "-vf", f"blackdetect=d={content.BLACK_MIN_S}:pic_th={content.BLACK_PIC_TH}:pix_th={content.BLACK_PIX_TH}",
        "-f", "null", "-",
    ])


def scan_audio(path: Path, audio_index: int) -> tuple[int, str]:
    return _run([
        "ffmpeg", "-nostdin", "-stats_period", "30", "-v", "info", "-i", str(path), "-map", f"0:a:{audio_index}",
        "-vn", "-sn", "-dn",
        # The second silencedetect finds exact zeros, channel by channel (mono=1 puts "channel: N |" on its
        # lines, which is how content.py tells the two apart). It needs floating-point samples to do so.
        "-af", f"silencedetect=n={content.SILENCE_NOISE_DB}dB:d={content.SILENCE_MIN_S},astats,"
               f"aformat=sample_fmts=dbl|dblp,"
               f"silencedetect=n={content.DIGITAL_SILENCE_DB}dB:d={content.SILENCE_MIN_S}:mono=1",
        "-f", "null", "-",
    ])


def check_content(path: Path, probe: dict, mode: str, detect_black_video: bool = False) -> list[CheckResult]:
    """audio_content and default_audio_track results for one file; video_content too when detect_black_video."""
    results: list[CheckResult] = []
    streams = probe.get("streams", [])

    video = [s for s in streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    if video and detect_black_video:
        total = _total(video[0], probe)
        rc, err = scan_video(path, 0)
        total = total or content.parse_decoded_duration(err) or 0.0
        if rc != 0 and not content.parse_black(err):
            results.append(CheckResult("video_content", "WARN",
                                       "black detection did not complete (ffmpeg could not decode the video) "
                                       "— this check was NOT performed"))
        else:
            results += content.check_video_content(content.parse_black(err), total, mode)

    audio = [s for s in streams if s.get("codec_type") == "audio"]
    scanned: list[dict] = []
    for n, s in enumerate(audio):
        total = _total(s, probe)
        rc, err = scan_audio(path, n)
        total = total or content.parse_decoded_duration(err) or 0.0
        label = f"audio stream {n} ({s.get('codec_name', '?')}, {s.get('channels', '?')} ch)"
        # an unfinished silence has no end line, so ask with a length: any -50 dB line counts as output
        if rc != 0 and not content.parse_silence(err, float("inf")):
            results.append(CheckResult("audio_content", "WARN",
                                       f"{label}: silence detection did not complete (ffmpeg could not "
                                       f"decode the audio) — this check was NOT performed"))
            continue
        scanned.append({
            "label": label,
            "default": bool((s.get("disposition") or {}).get("default")),
            "duration": total,
            "intervals": content.parse_silence(err, total),
            "levels": content.parse_astats(err),
            "digital": content.parse_digital_silence(err, total),
            "channels": to_int(s.get("channels")) or 0,
        })
    if scanned:
        results += content.check_audio_content(scanned, mode)
    return results
