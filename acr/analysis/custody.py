"""Chain-of-custody check: does the file match the checksum its sender recorded?"""

from __future__ import annotations

from pathlib import Path

from acr.analysis.patterns import get_pattern
from acr.report.schema import CheckResult
from acr.tools import checksums
from acr.tools.errors import ToolFailure, check_not_performed


def check_checksum_sidecar(path: Path, mode: str,
                           extension: str = checksums.SIDECAR_EXTENSION) -> list[CheckResult]:
    try:
        v = checksums.verify_sidecar(path, extension)
    except ToolFailure:
        raise
    except Exception as e:
        return [check_not_performed("checksum_sidecar", "checksum-tools", e)]

    name = v.sidecar.name
    if v.state == checksums.VERIFIED:
        return [CheckResult("checksum_sidecar", "PASS", f"File matches its checksum sidecar {name}")]
    if v.state == checksums.MISMATCH:
        p = get_pattern("CHECKSUM_MISMATCH")
        return [CheckResult(
            "checksum_sidecar", p.severity_for_mode(mode),
            f"File does not match {name}: the sidecar says {v.expected}, the file is {v.actual} — "
            f"this is not the file the checksum describes (changed or damaged after the checksum was made)",
            pattern_id=p.pattern_id,
        )]
    if v.state == checksums.MISSING:
        p = get_pattern("CHECKSUM_SIDECAR_MISSING")
        return [CheckResult(
            "checksum_sidecar", p.severity_for_mode(mode),
            f"No checksum sidecar ({name} not found next to the file), so this file cannot be tied to "
            f"a checksum recorded by the sender",
            pattern_id=p.pattern_id,
        )]
    return [CheckResult("checksum_sidecar", "WARN",
                        f"Could not verify against {name}: {v.detail} — this check was NOT performed")]
