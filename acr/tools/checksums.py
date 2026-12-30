"""Checksum sidecar verification, through the lab's checksum-tools.

The SMPL does all of its checksum work with checksum-tools, so acr calls it instead of
carrying a second implementation: the same program that wrote or reads a sidecar anywhere
else in the lab decides here whether a file matches it. It reads every common sidecar
layout (GNU, BSD tagged, plain hash, FastSum).

Why this exists: a condition report describes the file acr examined. A checksum recorded
by the sender is what ties that file to the one that was delivered, and later to the one
in SDR, so a report on a file that does not match its sidecar says nothing about the file
that was sent.

checksum-tools exits 0 when a file has no sidecar at all ("No digest files found to
verify"), so the exit code is not trusted: the text it prints decides the result.
"""

from __future__ import annotations

import glob
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from acr.tools.errors import raise_for_tool_failure

SIDECAR_EXTENSION = ".md5"

# VERIFIED: sidecar found and the checksum matches   MISMATCH: it does not match
# MISSING: no sidecar next to the file               ERROR: could not tell
VERIFIED, MISMATCH, MISSING, ERROR = "VERIFIED", "MISMATCH", "MISSING", "ERROR"


@dataclass
class SidecarVerdict:
    state: str
    sidecar: Path
    expected: str = ""
    actual: str = ""
    detail: str = ""


def sidecar_for(path: Path, extension: str = SIDECAR_EXTENSION) -> Path:
    """`x.mkv` -> `x.mkv.md5`, next to the real file (a symlink is followed, because the
    sidecar is delivered beside the file itself, not beside a link to it)."""
    real = path.resolve()
    return real.with_name(real.name + extension)


def parse_verify_output(text: str, sidecar: Path) -> SidecarVerdict:
    """Turn checksum-tools' verify output for ONE file into a verdict."""
    lines = [ln.strip() for ln in text.replace("\r", "\n").splitlines()]
    expected = actual = ""
    failed = False
    for i, ln in enumerate(lines):
        if re.match(r"^FAIL\s+\S", ln):
            failed = True
            for nxt in lines[i + 1:i + 4]:
                m = re.match(r"^expected:\s*(\S+)", nxt)
                if m:
                    expected = m.group(1)
                m = re.match(r"^actual:\s*(\S+)", nxt)
                if m:
                    actual = m.group(1)
    if failed:
        return SidecarVerdict(MISMATCH, sidecar, expected, actual)
    if any(re.match(r"^PASS\s+\S", ln) for ln in lines):
        return SidecarVerdict(VERIFIED, sidecar)
    first = next((ln for ln in lines if ln), "")
    if "No digest files found" in text or "without checksum coverage" in text:
        return SidecarVerdict(ERROR, sidecar,
                              detail="the sidecar is present but checksum-tools could not read a checksum from it")
    return SidecarVerdict(ERROR, sidecar, detail=f"unexpected checksum-tools output: {first[:200]}")


def verify_sidecar(path: Path, extension: str = SIDECAR_EXTENSION) -> SidecarVerdict:
    """Verify `path` against its sidecar. Reads the whole file once."""
    sidecar = sidecar_for(path, extension)
    if not sidecar.is_file():
        return SidecarVerdict(MISSING, sidecar)
    real = path.resolve()
    # -c with a path that does not exist: ignore ~/.checksum-tools, so one person's saved
    # options (recursive, filemask, ...) cannot change what this check does.
    cmd = ["checksum-tools", "-c", "/nonexistent-acr-no-config", "-a", "verify", "-e", extension,
           "-f", glob.escape(real.name), str(real.parent)]
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    raise_for_tool_failure("checksum-tools", r.returncode, r.stderr)
    verdict = parse_verify_output(r.stdout + "\n" + r.stderr, sidecar)
    if verdict.state == ERROR and not verdict.detail.startswith("the sidecar") and r.returncode not in (0, 1):
        verdict.detail += f" (exit {r.returncode})"
    return verdict
