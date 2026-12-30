"""Config dataclasses, built once from parsed argparse args and threaded
through instead of passing `args` around — matches srw.cli.Config."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# Policy profiles and MediaConch policies are installed with the package, so they are found
# no matter which folder acr is run from.
DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_PROFILES_DIR = DATA_DIR / "profiles"
DEFAULT_MEDIACONCH_DIR = DATA_DIR / "MediaConch"



# Where a file came from. The labels are meant to be easy to change (Emma/Geoff/the
# repository managers may want different ones): edit this one list and nothing else.
ORIGIN_CHOICES = ["vendor", "donor", "project-partner", "educational-distributor", "other"]


@dataclass
class BatchConfig:
    """Fields shared by both modes."""
    input_path: Path
    extensions: Optional[list[str]]  # None = examine every file (accessioned-doc default)
    report_dir: Path
    csv_path: Path
    log_file: Path
    workers: Optional[int] = None  # None -> len(files); never a hardcoded CPU-derived guess
    resume: bool = True
    full: bool = False  # frame-level packet timing analysis
    tool_versions: dict = field(default_factory=dict)  # filled in by the pre-flight check
    checksum_check: bool = True  # verify each file against its checksum sidecar
    require_sidecars: bool = False  # stop before examining anything if a sidecar is missing
    sidecar_extension: str = ".md5"
    inventory: bool = True
    exclude: list = field(default_factory=list)  # file names/patterns the operator set aside (--exclude)
    assume_yes: bool = False  # do not stop for Y/N after the inventory
    detect_black_video: bool = False  # opt-in full video decode looking for black picture
    origin: Optional[str] = None  # where the files came from; one of ORIGIN_CHOICES, recorded in every report


@dataclass
class VendorQCConfig:
    batch: BatchConfig
    profile_name: str
    profiles_dir: Path
    mediaconch_dir: Path
    strict_decode_check: bool = False  # opt-in; MediaConch+crosscheck carry most of the weight
    # Ad-hoc override layered on top of the loaded profile, without editing the file.
    # VFR-taxonomy thresholds (spin_down_zone, frame_anomaly_*) are intentionally
    # profile-only, not CLI flags — that taxonomy's specific tuning knobs were
    # overpromoted for what turned out to be one vendor's isolated tape/signal-chain
    # issue; see CLAUDE.md's "VFR taxonomy de-emphasis" entry.
    av_duration_threshold_s: Optional[float] = None


@dataclass
class AccessionedDocConfig:
    batch: BatchConfig
    strict_decode_check: bool = True  # default on — this mode's whole point is "tell me if it's broken"
