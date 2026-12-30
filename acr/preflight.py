"""Pre-flight self-test of the external tools.

Run before any file is examined, so a broken tool stops the batch with a clear
message instead of being read as a pile of bad files (see tools/errors.py).

Per tool: is it on PATH, does it start (`-version`; a missing shared library
fails right here), and what version is it. For ffmpeg + ffprobe there is also
a small functional check: encode a 0.2 s test clip, probe it, decode it.

The versions are returned so every report can record which tools produced it.
"""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from acr import deps
from acr._version import __version__
from acr.commit import acr_commit, short_commit
from acr.tools.errors import tool_failure_reason

EXIT_TOOL_PROBLEM = 3  # distinct from 1 (file failures) and 2 (usage error)

VERSION_COMMANDS = {
    "ffprobe": ["ffprobe", "-version"],
    "ffmpeg": ["ffmpeg", "-version"],
    "mediainfo": ["mediainfo", "--Version"],
    "mediaconch": ["mediaconch", "--Version"],
    "exiftool": ["exiftool", "-ver"],
    "checksum-tools": ["checksum-tools", "--version"],
}

_TIMEOUT = 30


@dataclass
class ToolStatus:
    name: str
    state: str  # OK | MISSING | BROKEN
    version: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state == "OK"


def parse_version(tool: str, output: str) -> str:
    """Pull a short version string out of a tool's version output."""
    text = (output or "").strip()
    if not text:
        return ""
    if tool in ("ffmpeg", "ffprobe"):
        m = re.search(r"version\s+(\S+)", text)
        if m:
            return m.group(1)
    m = re.search(r"\bv?(\d+\.\d+(?:\.\d+)*)", text)
    if m:
        return m.group(1)
    return text.splitlines()[0][:60]


def check_tool(name: str) -> ToolStatus:
    """Is `name` installed, does it start, and which version is it?"""
    if shutil.which(name) is None:
        return ToolStatus(name, "MISSING", detail=deps._install_hint(name))
    try:
        r = subprocess.run(VERSION_COMMANDS[name], capture_output=True, text=True, timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        return ToolStatus(name, "BROKEN", detail=f"`{' '.join(VERSION_COMMANDS[name])}` did not finish in {_TIMEOUT}s")
    except OSError as e:
        return ToolStatus(name, "BROKEN", detail=str(e))
    reason = tool_failure_reason(r.returncode, r.stderr)
    if reason:
        return ToolStatus(name, "BROKEN", detail=reason)
    if r.returncode != 0:
        first = (r.stderr or r.stdout).strip().splitlines()[:1]
        return ToolStatus(name, "BROKEN", detail=f"exited {r.returncode}: {first[0][:200] if first else ''}")
    return ToolStatus(name, "OK", version=parse_version(name, r.stdout + "\n" + r.stderr))


def functional_check() -> tuple[bool, str]:
    """Encode, probe and decode a tiny test clip with ffmpeg/ffprobe."""
    with tempfile.TemporaryDirectory(prefix="acr-preflight-") as d:
        clip = Path(d) / "preflight.mkv"
        try:
            enc = subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=25:d=0.2",
                 "-c:v", "ffv1", str(clip)],
                capture_output=True, text=True, timeout=_TIMEOUT)
            if enc.returncode != 0 or not clip.exists():
                return False, f"could not encode a test clip: {_why(enc)}"
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(clip)],
                capture_output=True, text=True, timeout=_TIMEOUT)
            if probe.returncode != 0:
                return False, f"ffprobe could not read the test clip: {_why(probe)}"
            streams = json.loads(probe.stdout).get("streams", [])
            if not any(s.get("codec_type") == "video" for s in streams):
                return False, "ffprobe found no video stream in the test clip"
            dec = subprocess.run(
                ["ffmpeg", "-v", "error", "-xerror", "-i", str(clip), "-f", "null", "-"],
                capture_output=True, text=True, timeout=_TIMEOUT)
            if dec.returncode != 0:
                return False, f"ffmpeg could not decode the test clip: {_why(dec)}"
        except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError) as e:
            return False, f"test failed: {e}"
    return True, "encoded, probed and decoded a 64x64 test clip"


def _why(r: subprocess.CompletedProcess) -> str:
    return tool_failure_reason(r.returncode, r.stderr) or (r.stderr or "").strip()[:200] or f"exit {r.returncode}"


def run_preflight(tools: set[str]) -> tuple[list[ToolStatus], Optional[tuple[bool, str]]]:
    statuses = [check_tool(t) for t in sorted(tools)]
    functional = None
    by_name = {s.name: s for s in statuses}
    if "ffmpeg" in by_name and "ffprobe" in by_name and by_name["ffmpeg"].ok and by_name["ffprobe"].ok:
        functional = functional_check()
    return statuses, functional


def format_report(statuses: list[ToolStatus], functional: Optional[tuple[bool, str]]) -> str:
    lines = [f"acr {__version__} (commit {short_commit(acr_commit())})   Python {platform.python_version()}   {platform.system()} {platform.machine()}"]
    for s in statuses:
        detail = s.version if s.ok else s.detail
        lines.append(f"  {s.name:<11} {s.state:<8} {detail}")
    if functional is not None:
        lines.append(f"  {'self-test':<11} {'OK' if functional[0] else 'BROKEN':<8} {functional[1]}")
    return "\n".join(lines)


def preflight_ok(statuses: list[ToolStatus], functional: Optional[tuple[bool, str]]) -> bool:
    return all(s.ok for s in statuses) and (functional is None or functional[0])


def require_working_tools(layers: list[str], log) -> dict[str, str]:
    """Exit with a clear message if any tool needed by these layers is missing
    or broken. Returns {tool: version} for stamping into reports."""
    tools = deps.tools_needed_for_layers(layers)
    statuses, functional = run_preflight(tools)
    report = format_report(statuses, functional)
    if not preflight_ok(statuses, functional):
        print(
            "FATAL ERROR: a required tool is missing or not working. No files were examined.\n"
            f"{report}\n"
            "Fix the tool problem (for Homebrew installs, try `brew upgrade` and `brew reinstall <tool>`), "
            "then rerun. `acr check-tools` repeats this check on its own.",
            file=sys.stderr,
        )
        sys.exit(EXIT_TOOL_PROBLEM)
    log.info("tool check passed:\n" + report)
    return {s.name: s.version for s in statuses}


def run_check_tools() -> int:
    """Implements `acr check-tools`: check every tool acr can use, print, exit 0 or 3."""
    statuses, functional = run_preflight(set(VERSION_COMMANDS))
    print(format_report(statuses, functional))
    return 0 if preflight_ok(statuses, functional) else EXIT_TOOL_PROBLEM
