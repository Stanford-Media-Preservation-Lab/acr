"""Gathers what analysis/media_complete.py compares: the file's header and its packets."""

from __future__ import annotations

from pathlib import Path

from acr.analysis.media_complete import check_media_complete
from acr.report.schema import CheckResult
from acr.tools.container_layout import read_mkv_layout, read_mov_layout
from acr.tools.ffprobe import get_packet_map


def container_family(format_name: str) -> str:
    names = set((format_name or "").lower().split(","))
    return "mov" if names & {"mov", "mp4"} else "mkv" if names & {"matroska", "webm"} else "other"


def run_media_complete(path: Path, probe: dict, mode: str) -> list[CheckResult]:
    family = container_family((probe.get("format") or {}).get("format_name", ""))
    if family == "other":
        return [CheckResult("media_complete", "SKIP", "Only QuickTime/MP4 and Matroska headers say enough to check")]
    layout = read_mov_layout(path) if family == "mov" else read_mkv_layout(path)
    packet_map = get_packet_map(path, ignore_editlist=family == "mov", keep_positions=family == "mov")
    return check_media_complete(probe, layout, packet_map, path.stat().st_size, mode, family)
