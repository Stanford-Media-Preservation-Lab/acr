"""Per-file report data structures shared by both vendor-qc and accessioned-doc modes."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from acr._version import __version__ as TOOL_VERSION
from acr.commit import acr_commit

# Status ranking — lower index = worse. TOOL_FAILURE is worse than FAIL: it means
# the batch worker itself crashed (subprocess timeout, missing binary, unexpected
# exception) rather than the file genuinely failing a check, so it must never be
# treated as a completed/resumable result (see report/writer.py's resume check).
# Called with the check's name each time a check is recorded; the batch runner uses it to show
# which step a long-running file has reached. None when nobody is listening.
progress_callback: Optional[Callable[[str], None]] = None

def human_size(n: int) -> str:
    """File size for people: decimal units (1 GB = 1,000,000,000 bytes), the way the macOS Finder
    shows sizes, e.g. '12.34 GB'. The exact byte count is always kept alongside it."""
    if n is None or n < 0:
        return ""
    if n < 1000:
        return f"{n} bytes"
    size = float(n)
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1000.0
        if size < 1000 or unit == "TB":
            return f"{size:.2f} {unit}"
    return f"{n} bytes"  # unreachable


STATUS_ORDER = {"TOOL_FAILURE": -1, "FAIL": 0, "WARN": 1, "PASS": 2, "SKIP": 3, "INFO": 4}


def worst(*statuses: str) -> str:
    return min(statuses, key=lambda s: STATUS_ORDER.get(s, 99))


# File-level status words, one set per mode. A check says PASS/WARN/FAIL; a file gets
# one of these words, so "FAIL" always means one check and never a whole file.
#   accessioned-doc: FAILED     = at least one check FAIL
#                    DOCUMENTED = no FAIL, at least one WARN
#                    CLEAN      = every check that applies ran and found nothing
#   vendor-qc:       BLOCKING / WARNING / PASS, the same way
# A check that should have run but could not (tool error or timeout) is a WARN, not a SKIP,
# so it keeps a file from being CLEAN. TOOL_FAILURE (the file was not examined) is outside
# both sets.
FILE_STATUS_WORDS = {
    "accessioned_doc": {"FAIL": "FAILED", "WARN": "DOCUMENTED", "CLEAN": "CLEAN"},
    "vendor_qc": {"FAIL": "BLOCKING", "WARN": "WARNING", "CLEAN": "PASS"},
}
FILE_STATUS_ORDER = ["TOOL_FAILURE", "FAILED", "BLOCKING", "DOCUMENTED", "WARNING", "CLEAN", "PASS"]
LEGACY_FILE_STATUS = {"FAIL": "FAIL", "WARN": "WARN", "PASS": "PASS"}


def file_status_for(worst_check: str, mode: str) -> str:
    """Map the worst check status to the file-level word for this mode."""
    if worst_check == "TOOL_FAILURE":
        return "TOOL_FAILURE"
    words = FILE_STATUS_WORDS.get(mode)
    if words is None:
        return worst_check
    key = worst_check if worst_check in ("FAIL", "WARN") else "CLEAN"
    return words[key]


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | WARN | FAIL | SKIP | INFO
    detail: str
    value: object = None
    pattern_id: Optional[str] = None  # set when this result matches a known pattern

    def __str__(self) -> str:
        # lists and dicts (e.g. the interval lists of the content checks) belong in the JSON, not the log line
        scalar = isinstance(self.value, (str, int, float))
        v = f" [{self.value}]" if self.value is not None and scalar else ""
        p = f" ({self.pattern_id})" if self.pattern_id else ""
        return f"  {self.status:<4}  {self.name}{v}{p}: {self.detail}"


@dataclass
class FrameStats:
    total_frames: int
    expected_duration: float  # seconds (modal packet duration)
    anomalous_count: int
    anomalous_positions: list  # list of (frame_index, duration_s) tuples
    min_duration: float
    max_duration: float
    duration_histogram: dict  # {duration_str: count}
    classification: str  # NONE | SPIN_DOWN | DROPPED_FRAMES | TIMEBASE_ROUNDING | FINAL_FRAME_STRETCH
    trim_duration_s: Optional[float] = None


@dataclass
class FileReport:
    path: Path
    mode: str  # "vendor_qc" | "accessioned_doc"
    profile_name: Optional[str] = None
    file_size: int = 0
    checks: list = field(default_factory=list)
    overall_status: str = "PASS"
    probe_data: dict = field(default_factory=dict)
    mediainfo_data: dict = field(default_factory=dict)
    mediatrace_data: dict = field(default_factory=dict)
    exiftool_data: dict = field(default_factory=dict)
    frame_stats: Optional[FrameStats] = None
    matched_patterns: list = field(default_factory=list)
    error: Optional[str] = None
    tool_versions: dict = field(default_factory=dict)  # which tool versions produced this report
    acr_commit: Optional[str] = field(default_factory=acr_commit)  # the code that made this report
    report_file: Optional[str] = None  # name of the JSON report, set when it is written or resumed
    origin: Optional[str] = None  # vendor | donor | project-partner | ... (see config.ORIGIN_CHOICES)

    @property
    def file_status(self) -> str:
        """FAILED / DOCUMENTED / CLEAN (accessioned-doc), BLOCKING / WARNING / PASS (vendor-qc)."""
        return file_status_for(self.overall_status, self.mode)

    @property
    def remediation(self) -> list:
        """One line per FAIL check: what to do about it (from the pattern when there is one)."""
        from acr.analysis.patterns import get_pattern
        lines = []
        for c in self.checks:
            if c.status != "FAIL":
                continue
            if c.pattern_id:
                lines.append(f"{c.name}: {get_pattern(c.pattern_id).remediation}")
            else:
                lines.append(f"{c.name}: no standard remediation is recorded for this finding; "
                             f"see the check detail and decide case by case")
        return lines

    def add(self, result: CheckResult) -> None:
        if progress_callback is not None:
            try:
                progress_callback(result.name)
            except Exception:
                pass  # progress display must never affect a result
        self.checks.append(result)
        self.overall_status = worst(self.overall_status, result.status)
        if result.pattern_id and result.pattern_id not in self.matched_patterns:
            self.matched_patterns.append(result.pattern_id)

    def add_all(self, results: list) -> None:
        for r in results:
            self.add(r)

    @classmethod
    def from_json_dict(cls, data: dict, path: Path) -> "FileReport":
        """Reconstruct enough of a FileReport from a persisted JSON report to
        write a CSV row for a resumed/skipped file. Raw probe/mediainfo/
        mediatrace/exiftool dumps aren't persisted to JSON (see to_json_dict)
        so those fields stay empty here — a resumed file's CSV row will have
        blank codec/resolution columns; its own JSON report has the full detail.
        """
        fs_data = data.get("frame_stats")
        frame_stats = FrameStats(**fs_data) if fs_data else None
        report = cls(
            path=path,
            mode=data.get("mode", ""),
            profile_name=data.get("profile"),
            file_size=data.get("file_size", 0),
            # "worst_check_status" since the file-status rename; older reports said "overall_status"
            overall_status=data.get("worst_check_status", data.get("overall_status", "PASS")),
            frame_stats=frame_stats,
            matched_patterns=data.get("matched_patterns", []),
            error=data.get("error"),
            tool_versions=data.get("tool_versions", {}),
            origin=data.get("origin"),
            acr_commit=data.get("acr_commit"),  # the run that made the report, not this one
        )
        for c in data.get("checks", []):
            report.checks.append(CheckResult(
                name=c["name"], status=c["status"], detail=c["detail"],
                value=c.get("value"), pattern_id=c.get("pattern_id"),
            ))
        return report

    def to_json_dict(self) -> dict:
        return {
            "tool": f"acr v{TOOL_VERSION}",
            "acr_commit": self.acr_commit,
            "mode": self.mode,
            "profile": self.profile_name,
            "timestamp": datetime.now().isoformat(),
            "file": os.path.abspath(self.path),  # absolute, so a report can be matched to its file from any folder
            "file_size": self.file_size,
            "file_size_human": human_size(self.file_size),
            "origin": self.origin,
            "file_status": self.file_status,
            "worst_check_status": self.overall_status,
            "remediation": self.remediation,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "detail": c.detail,
                    "value": c.value,
                    "pattern_id": c.pattern_id,
                }
                for c in self.checks
            ],
            "frame_stats": asdict(self.frame_stats) if self.frame_stats else None,
            "matched_patterns": self.matched_patterns,
            "error": self.error,
            "tool_versions": self.tool_versions,
        }
