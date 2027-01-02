"""ffmpeg null-muxer pass — essence-level error detection.

Stress-tests actual decodability of the essence (catches bitrot/essence
glitches that metadata-only checks miss entirely). Run in two passes:
  1. Permissive (no -xerror): captures the full warning/error log.
  2. Strict (-xerror): exits non-zero on the first hard error — a clean
     pass/fail signal, but a full decode, so it's not free on large files
     (see modes/vendor_qc.py and modes/accessioned_doc.py for the per-mode
     default: on for accessioned-doc, opt-in for vendor-qc).
Always run at -loglevel warning — the default level misses many interesting
non-fatal codec complaints.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from acr.analysis.ffmpeg_log import count_nonmonotonic_dts, ffv1_crc_errors, format_summary, summarize_log
from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult
from acr.tools.errors import raise_for_tool_failure

TIMEOUT_NULL_PASS = None  # a full decode of a large uncompressed master can take a while


def run_null_pass(path: Path, strict: bool, extra_input_args: Optional[list[str]] = None) -> tuple[bool, str]:
    """Decode path through the null muxer. Returns (success, stderr_text).

    extra_input_args are inserted before -i (e.g. ["-apply_cropping", "0"] for
    the AJA clap-atom capture quirk — see policy.py's PolicyProfile.capture_quirks).
    """
    cmd = ["ffmpeg", "-y", "-v", "warning"]
    if extra_input_args:
        cmd += extra_input_args
    if strict:
        cmd += ["-xerror"]
    cmd += ["-i", str(path), "-f", "null", "-"]

    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_NULL_PASS)
    raise_for_tool_failure("ffmpeg", r.returncode, r.stderr)
    return r.returncode == 0, r.stderr.strip()


def run_copy_pass(path: Path, extra_input_args: Optional[list[str]] = None) -> tuple[bool, str]:
    """Stream-copy video and audio to the null muxer (no decode) and return
    (exit_ok, stderr). This is what a remux does, so it reports timestamp
    problems that a decode pass never sees."""
    cmd = ["ffmpeg", "-y", "-v", "warning"]
    if extra_input_args:
        cmd += extra_input_args
    cmd += ["-i", str(path), "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_NULL_PASS)
    raise_for_tool_failure("ffmpeg", r.returncode, r.stderr)
    return r.returncode == 0, r.stderr.strip()


def _stream_label(probe: Optional[dict], index: int) -> str:
    for s in (probe or {}).get("streams", []):
        if s.get("index") == index:
            return f"stream {index} ({s.get('codec_name', '?')} {s.get('codec_type', '?')})"
    return f"stream {index}"


def check_timestamp_order(
    path: Path, probe: Optional[dict] = None, extra_input_args: Optional[list[str]] = None,
    mode: str = "accessioned_doc",
) -> list[CheckResult]:
    """packet_timestamp_order: do any stream's packet timestamps step backward?"""
    ok, stderr = run_copy_pass(path, extra_input_args)
    counts = count_nonmonotonic_dts(stderr)
    if counts:
        pattern = get_pattern("NON_MONOTONIC_TIMESTAMPS")
        parts = [f"{_stream_label(probe, i)}: {n:,}" for i, n in sorted(counts.items())]
        return [CheckResult(
            "packet_timestamp_order", pattern.severity_for_mode(mode),
            f"Backward timestamp steps when streams are copied — {'; '.join(parts)} "
            f"(decoding and playback may still work)",
            pattern_id=pattern.pattern_id,
        )]
    if not ok:
        summary = format_summary(summarize_log(stderr))
        return [CheckResult("packet_timestamp_order", "WARN",
                            f"stream copy did not complete — this check was NOT performed: {summary}")]
    return [CheckResult("packet_timestamp_order", "PASS", "Timestamps never step backward in any stream")]


def run_essence_checks(path: Path, extra_input_args: Optional[list[str]] = None) -> list[CheckResult]:
    """Run both passes and translate them into CheckResults.

    The permissive pass always runs (its full warning log has diagnostic
    value even when it doesn't fail); the strict pass gives the actual
    pass/fail verdict. Note: dropout-concealment/head-clog artifacts leave
    the file structurally decodable — a null pass will not catch these; it
    only catches genuine bitrot/essence corruption that produces a real
    decode error.
    """
    results = []
    permissive_ok, permissive_stderr = run_null_pass(path, strict=False, extra_input_args=extra_input_args)
    permissive = summarize_log(permissive_stderr)
    if permissive.has_problems:
        results.append(CheckResult(
            "essence_null_pass_permissive", "INFO" if permissive_ok else "WARN",
            f"ffmpeg null pass warnings: {format_summary(permissive)}",
        ))
    else:
        results.append(CheckResult("essence_null_pass_permissive", "PASS", "No decode warnings"))

    crc_count, crc_times = ffv1_crc_errors(permissive_stderr)
    if crc_count:
        pattern = get_pattern("FFV1_CRC_MISMATCH")
        where = ", ".join(f"{t:.2f}s" for t in crc_times[:8]) + (
            f", and {len(crc_times) - 8} more" if len(crc_times) > 8 else "")
        results.append(CheckResult(
            "ffv1_slice_crc", pattern.default_severity,
            f"{crc_count:,} FFV1 slice(s) do not match the checksum stored with them: the picture data "
            f"changed after it was encoded" + (f" (at {where})" if where else ""),
            value={"slices": crc_count, "times_s": crc_times[:1000]}, pattern_id=pattern.pattern_id,
        ))

    strict_ok, strict_stderr = run_null_pass(path, strict=True, extra_input_args=extra_input_args)
    if strict_ok:
        results.append(CheckResult("essence_null_pass_strict", "PASS", "Clean decode, no hard errors"))
    else:
        strict = summarize_log(strict_stderr)
        results.append(CheckResult(
            "essence_null_pass_strict", "FAIL",
            f"Decode failed under -xerror: {format_summary(strict)}"
            if strict.has_problems else
            f"Decode failed under -xerror (ffmpeg gave no message): {strict_stderr[:200]}",
        ))
    return results
