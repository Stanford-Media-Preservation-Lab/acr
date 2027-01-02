"""accessioned-doc mode: well-formedness only, no spec.

Covers donor collections and institutional-partner collection addenda
(including raw camera cards) alike — per user decision, the distinction
between "donor" and "partner addendum" was judged too subtle to warrant a
separate third mode. Orchestrates the shared crosscheck layer, frame-timing
detection (interpreted with reduced/generic severity — never asserts
spin-down-vs-drops the way vendor-qc does), and the ffmpeg null-pass essence
check, which defaults on here since it's this mode's main defense against
essence-level corruption in unknown-provenance files with no policy to check
metadata against.
"""

from __future__ import annotations

from pathlib import Path

from acr.analysis import custody
from acr.analysis.crosscheck import run_crosscheck
from acr.analysis.audio_gaps import check_audio_timestamp_gaps
from acr.analysis.frame_timing import classify_frame_timing
from acr.analysis.patterns import get_pattern
from acr.config import AccessionedDocConfig
from acr.report.schema import CheckResult, FileReport
from acr.tools.errors import ToolFailure, check_not_performed
from acr.tools import exiftool, ffmpeg_content, ffmpeg_null, ffprobe, mediainfo, mediatrace, media_complete, mkv_checksums


def _interpret_frame_stats(stats) -> list[CheckResult]:
    if stats is None:
        return [CheckResult("frame_timing", "SKIP", "No video packet durations returned")]

    if stats.classification == "NONE":
        return [CheckResult("frame_timing", "PASS", f"All {stats.total_frames} frames have nominal duration")]

    if stats.classification == "TIMEBASE_ROUNDING":
        pattern = get_pattern("VFR_TIMEBASE_ROUNDING")
        return [CheckResult(
            "frame_timing", pattern.severity_for_mode("accessioned_doc"),
            "Timebase rounding artifact (alternating tick durations, no large anomalies) — benign",
            pattern_id=pattern.pattern_id,
        )]

    if stats.classification == "FINAL_FRAME_STRETCH":
        pattern = get_pattern("FINAL_FRAME_STRETCH")
        _, last = stats.anomalous_positions[0]
        return [CheckResult(
            "frame_timing", "INFO",
            f"The last frame is stretched: {last:.3f}s against {stats.expected_duration:.3f}s for the "
            f"others ({stats.anomalous_count} frame of {stats.total_frames}); nothing else in the "
            f"timing is irregular. Noted, not treated as a fault"
            + (f"; the frame starts at {stats.trim_duration_s:.3f}s" if stats.trim_duration_s is not None else ""),
            value=stats.trim_duration_s, pattern_id=pattern.pattern_id,
        )]

    if (stats.anomalous_count == 1 and stats.anomalous_positions[0][0] == stats.total_frames - 1
            and stats.anomalous_positions[0][1] < stats.expected_duration):
        # The opposite of a stretched last frame, and as harmless (Michael, 2026-12-30). Decided here and
        # not in classify_frame_timing, so vendor-qc is unchanged.
        pattern = get_pattern("FINAL_FRAME_SHORT")
        _, last = stats.anomalous_positions[0]
        return [CheckResult(
            "frame_timing", pattern.severity_for_mode("accessioned_doc"),
            f"The last frame is short: {last:.4f}s against {stats.expected_duration:.4f}s for the "
            f"others (1 frame of {stats.total_frames}); nothing else in the timing is irregular. "
            f"Noted, not treated as a fault",
            pattern_id=pattern.pattern_id,
        )]

    # SPIN_DOWN or DROPPED_FRAMES: accessioned-doc doesn't assume tape-capture
    # semantics for arbitrary donor material (raw camera cards, edited masters
    # may have legitimately intentional VFR) — surface as generic detail only.
    return [CheckResult(
        "frame_timing", "WARN",
        f"Variable frame rate detected: {stats.anomalous_count} anomalous frame duration(s) "
        f"out of {stats.total_frames} (see frame_stats.anomalous_positions for detail) — "
        f"informational; accessioned-doc does not assume tape-capture VFR causes for arbitrary material",
    )]


def process_file(path: Path, config: AccessionedDocConfig) -> FileReport:
    report = FileReport(path=path, mode="accessioned_doc")
    report.file_size = path.stat().st_size
    report.tool_versions = dict(config.batch.tool_versions)
    if report.file_size == 0:
        report.add(CheckResult("file_not_empty", "FAIL", "File is empty (0 bytes)"))
        return report

    if config.batch.checksum_check:
        report.add_all(custody.check_checksum_sidecar(path, "accessioned_doc", config.batch.sidecar_extension))

    try:
        probe, probe_stderr = ffprobe.probe_file(path)
    except ToolFailure:
        raise
    except Exception as e:
        report.error = str(e)
        report.add(CheckResult("ffprobe_probe", "FAIL", f"ffprobe failed: {e}"))
        return report
    report.probe_data = probe

    try:
        report.mediainfo_data = mediainfo.run_mediainfo(path)
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("mediainfo", "mediainfo", e))

    try:
        report.mediatrace_data = mediatrace.run_mediatrace(path)
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("mediatrace", "mediatrace", e))

    try:
        report.exiftool_data = exiftool.run_exiftool(path)
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("exiftool", "exiftool", e))

    report.add_all(run_crosscheck(
        path, report.probe_data, probe_stderr, report.mediainfo_data, report.mediatrace_data,
    ))

    try:
        report.add_all(media_complete.run_media_complete(path, probe, "accessioned_doc"))
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("media_complete", "missing-media check", e))

    try:
        report.add_all(mkv_checksums.check_mkv_checksums(
            path, (probe.get("format") or {}).get("format_name", ""), "accessioned_doc"))
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("mkv_checksums", "Matroska checksum check", e))

    if config.batch.full:
        try:
            pts, durations = ffprobe.get_video_packet_timing(path)
            stats = classify_frame_timing(durations, pts=pts)
            report.frame_stats = stats
            report.add_all(_interpret_frame_stats(stats))
        except ToolFailure:
            raise
        except Exception as e:
            report.add(check_not_performed("frame_timing", "frame timing analysis", e))
        try:
            report.add_all(check_audio_timestamp_gaps(path, probe, "accessioned_doc"))
        except ToolFailure:
            raise
        except Exception as e:
            report.add(check_not_performed("audio_timestamp_gaps", "audio gap check", e))

    if config.strict_decode_check:
        try:
            report.add_all(ffmpeg_null.run_essence_checks(path))
            report.add_all(ffmpeg_null.check_timestamp_order(path, probe, mode="accessioned_doc"))
        except ToolFailure:
            raise
        except Exception as e:
            report.add(check_not_performed("essence_null_pass", "null-pass check", e))

    try:
        report.add_all(ffmpeg_content.check_content(
            path, probe, "accessioned_doc", detect_black_video=config.batch.detect_black_video))
    except ToolFailure:
        raise
    except Exception as e:
        report.add(check_not_performed("content_scan", "audio/black scan", e))

    return report
