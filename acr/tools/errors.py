"""Telling "the tool is broken" apart from "the file is bad".

A tool that cannot start (missing shared library, wrong architecture, killed by
a signal) says nothing about the file it was given. If such a result were
recorded as a FAIL on the file, a broken install would read as a pile of bad
files — this happened on 2026-12-23, when a Homebrew library upgrade made
ffprobe abort at startup and every file in the batch was reported as failed.

`ToolFailure` marks that situation. It is deliberately not caught by the
per-check `except Exception` handlers in the mode modules: it propagates to
batch._run_worker_safe(), which records the file as TOOL_FAILURE (not examined,
retried on the next run) instead of giving it a status.

Caveat: a tool killed by a signal can also be killed *by* a damaged file (for
example a decoder crash). We cannot tell the two apart from the exit code, so
both are TOOL_FAILURE: acr says "could not finish examining this file" and
does not claim the file is good or bad.
"""

from __future__ import annotations

import signal
import subprocess
from typing import Optional

# Phrases printed by the dynamic loader / shell when a program cannot start.
LOADER_ERROR_PHRASES = (
    "library not loaded",            # macOS dyld
    "dyld[",                         # macOS dyld, newer format
    "dyld:",                         # macOS dyld, older format
    "symbol not found",              # macOS dyld
    "bad cpu type in executable",    # macOS, wrong architecture
    "error while loading shared libraries",  # Linux ld.so
    "cannot open shared object file",        # Linux ld.so
    "undefined symbol",              # Linux ld.so
)

# Exit codes used by shells when a program could not be run at all.
EXIT_CANNOT_EXECUTE = 126
EXIT_NOT_FOUND = 127


class ToolFailure(RuntimeError):
    """An external tool could not do its job (broken install or crash)."""


def tool_failure_reason(returncode: int, stderr: str) -> Optional[str]:
    """Return a short explanation if this result means the tool itself failed,
    or None if it is an ordinary result (including an ordinary error exit
    about a bad file). Pure function."""
    text = (stderr or "").lower()
    for phrase in LOADER_ERROR_PHRASES:
        if phrase in text:
            first = next((ln.strip() for ln in (stderr or "").splitlines() if phrase in ln.lower()), "")
            return f"tool could not start (library/loader error): {first[:200]}"
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f"signal {-returncode}"
        return f"tool was killed by {name} (may be a damaged file or the environment)"
    if returncode in (EXIT_CANNOT_EXECUTE, EXIT_NOT_FOUND):
        return f"tool could not be run (exit {returncode})"
    return None


def raise_for_tool_failure(tool: str, returncode: int, stderr: str) -> None:
    """Raise ToolFailure if the result shows the tool itself failed."""
    reason = tool_failure_reason(returncode, stderr)
    if reason:
        raise ToolFailure(f"{tool}: {reason}")


def check_not_performed(check: str, label: str, exc: BaseException):
    """CheckResult for a check that could not run because its tool errored.

    A tool *timeout* is a WARN, so the file cannot read as a clean PASS while
    one of its checks never completed (2026-12-27: mediatrace timed out on one
    file per batch and that file showed PASS). Any other tool error is a WARN too:
    the check should have run and did not, so the file cannot be CLEAN. A tool
    erroring does not prove the file is damaged, so it is not a FAIL; real damage
    usually fails the probe or decode checks anyway. Either way the check is listed.
    """
    from acr.report.schema import CheckResult  # local import: schema imports nothing from tools
    if isinstance(exc, subprocess.TimeoutExpired):
        return CheckResult(check, "WARN",
                           f"{label} timed out after {exc.timeout:g} s — this check was NOT performed")
    return CheckResult(check, "WARN", f"{label} failed: {exc} — this check was NOT performed")
