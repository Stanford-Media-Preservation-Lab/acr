"""Per-file JSON report writing and resume-by-JSON-existence logic.

acr resumes by checking whether a file's JSON report already exists (and
represents a completed run), not by re-scanning log text — see logs.py's
docstring for why this is a deliberate departure from srw/vdg's convention.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Optional

from acr.report.schema import FileReport


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers bad JSON and bad UTF-8
        return None
    return data if isinstance(data, dict) else None


def _is_report_of(data: Optional[dict], source_path: Path) -> bool:
    """Was this report made for the file at source_path? (Compared as absolute paths.)"""
    file = (data or {}).get("file")
    return bool(file) and os.path.abspath(file) == os.path.abspath(source_path)


def report_path_for(report_dir: Path, source_path: Path) -> Path:
    """Where this file's report is, or will be written.

    `<stem>_qc.json`, unless that name is taken by the report of another file (same name in another
    folder, or with another extension; common on camera cards and discs). Then
    `<stem>_<8 characters from a hash of the full path>_qc.json`. The first file to be reported keeps
    the plain name, so report folders from earlier versions keep working.
    """
    plain = report_dir / f"{source_path.stem}_qc.json"
    digest = hashlib.sha256(os.fsencode(os.path.abspath(source_path))).hexdigest()[:8]
    own = report_dir / f"{source_path.stem}_{digest}_qc.json"
    if own.exists():
        return own
    taken_by = _read_json(plain) if plain.exists() else None
    if taken_by is None or _is_report_of(taken_by, source_path):
        return plain
    return own


def write_json_report(report: FileReport, report_dir: Path) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    out = report_path_for(report_dir, report.path)
    report.report_file = out.name
    out.write_text(json.dumps(report.to_json_dict(), indent=2, default=str), encoding="utf-8")
    return out


def load_json_report(report_dir: Path, source_path: Path) -> Optional[dict]:
    """The report of exactly this file, or None. Never the report of another file with the same name."""
    data = _read_json(report_path_for(report_dir, source_path))
    return data if _is_report_of(data, source_path) else None


def should_skip_for_resume(report_dir: Path, source_path: Path) -> bool:
    """True if a prior run already produced a usable report for this file.

    A TOOL_FAILURE result is never treated as "done" — a tool crash (timeout,
    transient missing binary) is exactly the kind of failure resume should
    retry, unlike a genuine FAIL verdict (also retried, but because the user
    fixed something and re-ran, not because the previous run didn't count).
    Nor is a report of a file that has a different size now: another file is at
    that path (a second disc or drive mounted under the same name).
    """
    existing = load_json_report(report_dir, source_path)
    if existing is None:
        return False
    try:
        if source_path.stat().st_size != existing.get("file_size"):
            return False
    except OSError:
        pass  # unreadable now; the examination itself deals with that when it is due
    status = existing.get("file_status") or existing.get("overall_status")
    return status != "TOOL_FAILURE"
