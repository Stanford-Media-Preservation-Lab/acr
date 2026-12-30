"""acr CLI: argparse subcommands (vendor-qc, accessioned-doc), dispatch.

Mirrors srw's pattern: add_subparsers(dest="command", required=True), each
subcommand has its own add_<mode>_arguments(parser) function and
.set_defaults(func=...), and a Config dataclass is built once from parsed
args and threaded through instead of passing args around.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from typing import Optional
from datetime import datetime
from pathlib import Path

from acr import deps, preflight
from acr import inventory as inventory_mod
from acr.banner import print_banner
from acr.batch import run_batch
from acr.config import (
    DEFAULT_MEDIACONCH_DIR,
    DEFAULT_PROFILES_DIR,
    ORIGIN_CHOICES,
    BatchConfig,
    AccessionedDocConfig,
    VendorQCConfig,
)
from acr._version import __version__
from acr.commit import acr_commit, short_commit
from acr.intake import REASON_EXCLUDED, REASON_SIDECAR, discover, write_not_examined
from acr.tools import checksums
from acr.logs import setup_logging
from acr.modes import accessioned_doc, vendor_qc
from acr.policy import load_profile
from acr.report.csv_summary import write_csv
from acr.report.schema import FILE_STATUS_ORDER



def add_shared_arguments(parser: argparse.ArgumentParser, default_extensions) -> None:
    parser.add_argument(
        "input", type=Path,
        help="File or directory to scan (directory is scanned recursively)",
    )
    # nargs="+" greedily consumes following tokens, including the positional
    # `input` if --extensions is given before it (e.g. `--extensions .mov
    # input_dir` reads "input_dir" as a third extension). Put `input` first
    # when using --extensions: `acr <mode> input_dir --extensions .mov .mp4`.
    parser.add_argument("--extensions", nargs="+", default=default_extensions, metavar="EXT")
    parser.add_argument(
        "--detect-black-video", dest="detect_black_video", action="store_true", default=False,
        help="Also look for black picture (a full extra decode of the video; off by default). "
             "Audio silence and levels are always checked.",
    )
    parser.add_argument("--report-dir", type=Path, default=Path("./acr_reports"), metavar="DIR")
    parser.add_argument("--csv", type=Path, default=None, metavar="FILE")
    parser.add_argument("--log-file", type=Path, default=None, metavar="FILE")
    parser.add_argument(
        "--workers", type=int, default=None, metavar="N",
        help=(
            "Parallel worker processes (default: one per file). This workload is "
            "typically I/O-bound — measure your machine's real ceiling with "
            "iostat/iotop rather than assuming a number from CPU count."
        ),
    )
    resume_group = parser.add_mutually_exclusive_group()
    resume_group.add_argument("--resume", dest="resume", action="store_true", default=True,
        help="Skip files with an existing, non-TOOL_FAILURE JSON report (default: on)")
    resume_group.add_argument("--no-resume", dest="resume", action="store_false")
    parser.add_argument(
        "--no-inventory", dest="inventory", action="store_false",
        help="Skip the quick look at every file before examination starts (the table of what is in "
             "the collection and inventory.csv)",
    )
    parser.add_argument(
        "--exclude", action="append", default=[], metavar="NAME",
        help="Do not examine this file (a file name, or a wildcard pattern such as '*_hd_*.mkv'; "
             "repeat the option for more). Excluded files are listed in not_examined.csv with the "
             "reason; a name that matches nothing is reported as a warning",
    )
    parser.add_argument(
        "-y", "--yes", dest="assume_yes", action="store_true",
        help="Do not stop to ask Y/N after showing the inventory; go straight on to examining "
             "(for unattended or scripted runs; without a terminal acr never asks)",
    )
    parser.add_argument(
        "--no-checksum-check", dest="checksum_check", action="store_false",
        help="Do not verify files against checksum sidecars (by default each file is checked "
             "against <file><sidecar-extension> with checksum-tools)",
    )
    parser.add_argument(
        "--require-sidecars", action="store_true",
        help="Stop before examining anything if any file has no checksum sidecar "
             "(by default those files are examined and reported)",
    )
    parser.add_argument("--sidecar-extension", default=".md5", metavar="EXT",
                        help="Extension of checksum sidecars (default: .md5)")
    parser.add_argument(
        "--origin", choices=ORIGIN_CHOICES, default=None,
        help="Where these files came from; recorded in every report so reports can be filtered "
             "by origin (vendor-qc defaults to 'vendor'; otherwise unset)",
    )
    parser.add_argument(
        "--full", action="store_true",
        help="Include frame-level packet timing analysis (slower; needed for VFR classification)",
    )


def add_vendor_qc_arguments(parser: argparse.ArgumentParser) -> None:
    add_shared_arguments(parser, default_extensions=None)  # resolved from the profile if not given
    parser.add_argument("--profile", required=True, metavar="NAME_OR_PATH",
        help="Bundled profile name (looked up in --profiles-dir) or a path to a standalone .toml file")
    parser.add_argument("--profiles-dir", type=Path, default=DEFAULT_PROFILES_DIR, metavar="DIR",
                        help="Folder of policy profiles (default: the ones installed with acr)")
    parser.add_argument("--mediaconch-dir", type=Path, default=DEFAULT_MEDIACONCH_DIR, metavar="DIR",
                        help="Folder of MediaConch policy files (default: the ones installed with acr)")
    parser.add_argument(
        "--strict-decode-check", action="store_true", default=False,
        help=(
            "Also run the ffmpeg null-pass essence decode check (off by default for "
            "vendor-qc — MediaConch + crosscheck already carry most of the diagnostic "
            "weight, and a full decode of a large uncompressed master isn't free)"
        ),
    )
    parser.add_argument("--av-duration-threshold", type=float, default=None, metavar="SECONDS",
        dest="av_duration_threshold_s")


def add_accessioned_doc_arguments(parser: argparse.ArgumentParser) -> None:
    add_shared_arguments(parser, default_extensions=None)  # None = examine every file
    parser.add_argument(
        "--strict-decode-check", dest="strict_decode_check", action="store_true", default=True,
        help="ffmpeg null-pass essence decode check (default: on — this mode's main "
             "defense against corruption when there's no spec to check metadata against)",
    )
    parser.add_argument("--no-strict-decode-check", dest="strict_decode_check", action="store_false")


def _build_batch_config(args: argparse.Namespace, extensions: Optional[list[str]]) -> BatchConfig:
    report_dir = args.report_dir
    csv_path = args.csv or (report_dir / "summary.csv")
    log_file = args.log_file or Path(
        f"acr_{args.command.replace('-', '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    )
    return BatchConfig(
        input_path=args.input, extensions=extensions, report_dir=report_dir,
        csv_path=csv_path, log_file=log_file, workers=args.workers,
        resume=args.resume, full=args.full,
        origin=args.origin or ("vendor" if args.command == "vendor-qc" else None),
        checksum_check=args.checksum_check, require_sidecars=args.require_sidecars,
        sidecar_extension=args.sidecar_extension,
        inventory=args.inventory, assume_yes=args.assume_yes, exclude=args.exclude,
        detect_black_video=args.detect_black_video,
    )


def only_missing_sidecar(report) -> bool:
    """True when the file is FAILED/BLOCKING and every failing check is the missing checksum sidecar.

    Such a file may be fine in itself; it fails because nothing ties it to a checksum recorded by the
    sender. The summary counts these separately so they are not mistaken for damaged files.
    """
    if report.file_status not in ("FAILED", "BLOCKING"):
        return False
    failing = [c for c in report.checks if c.status == "FAIL"]
    return bool(failing) and all(c.pattern_id == "CHECKSUM_SIDECAR_MISSING" for c in failing)


def _summarize(reports, log, csv_path: Path) -> int:
    counts: dict[str, int] = {}
    sidecar_only: dict[str, int] = {}
    for r in reports:
        counts[r.file_status] = counts.get(r.file_status, 0) + 1
        if only_missing_sidecar(r):
            sidecar_only[r.file_status] = sidecar_only.get(r.file_status, 0) + 1

    log.info("=" * 60)
    log.info("SUMMARY")
    log.info(f"  Files processed: {len(reports)}")
    for status in FILE_STATUS_ORDER:
        if counts.get(status):
            extra = (f"  ({sidecar_only[status]} only because no checksum sidecar was present)"
                     if sidecar_only.get(status) else "")
            log.info(f"    {status:<12}: {counts[status]}{extra}")
    if counts.get("TOOL_FAILURE"):
        log.info("  TOOL_FAILURE files were NOT examined (a tool failed or crashed); "
                 "fix the problem and rerun, and they will be retried.")
    log.info(f"  CSV summary: {csv_path}")
    log.info("=" * 60)
    return 1 if any(r.overall_status in ("FAIL", "TOOL_FAILURE") for r in reports) else 0


def _discover_and_report(input_path: Path, batch: BatchConfig, log) -> list[Path]:
    """Find the files to examine; list every file passed over in not_examined.csv."""
    try:
        found = discover(input_path, batch.extensions, exclude_dir=batch.report_dir,
                         sidecar_extension=batch.sidecar_extension, exclude=batch.exclude)
    except ValueError as e:
        sys.exit(f"ERROR: {e}")
    if found.not_examined:
        path = batch.report_dir / "not_examined.csv"
        write_not_examined(found.not_examined, path)
        sidecars = [p for p, why in found.not_examined if why.startswith(REASON_SIDECAR)]
        operator = [p for p, why in found.not_examined if why == REASON_EXCLUDED]
        others = len(found.not_examined) - len(sidecars) - len(operator)
        if operator:
            log.warning(f"{len(operator)} file(s) set aside by --exclude and NOT examined: "
                        + ", ".join(p.name for p in operator[:10])
                        + (f" ... and {len(operator) - 10} more" if len(operator) > 10 else "")
                        + f" — listed in {path}")
        if others:
            log.warning(f"{others} file(s) were NOT examined (wrong extension, or system files) — "
                        f"listed in {path}")
        if sidecars:
            log.info(f"{len(sidecars)} checksum sidecar file(s) set aside (each is used to verify its file)")
    for pat in found.unmatched_excludes:
        log.warning(f"--exclude {pat!r} matched no file; check the spelling")
    if batch.checksum_check:
        _report_missing_sidecars(found.files, batch, log)
    if batch.inventory and found.files:
        _print_inventory(found.files, batch, log)
        if not confirm_examination(len(found.files), batch.assume_yes, log):
            print(f"\nNo files were examined. The inventory is in {batch.report_dir / 'inventory.csv'}",
                  flush=True)
            log.info("Stopped by the operator after the inventory; no files were examined")
            sys.exit(0)
    return found.files


def confirm_examination(n_files: int, assume_yes: bool, log, *, input_fn=input, is_tty=None) -> bool:
    """After the inventory: wait for an explicit Y or N before examining anything.

    Never blocks a run nobody is watching: with --yes, or when there is no terminal on stdin
    (scheduled or piped runs), it goes straight on. There is no default answer, so a stray
    Enter does not start a multi-hour run; anything but y/yes/n/no asks again. Ctrl-C or
    end-of-input counts as no.
    """
    if assume_yes:
        return True
    if is_tty is None:
        is_tty = sys.stdin.isatty()
    if not is_tty:
        log.info("No terminal to ask on; examining without waiting for confirmation")
        return True
    while True:
        try:
            answer = input_fn(f"Examine these {n_files} file(s)? [y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer y or n.")


def _print_inventory(files: list[Path], batch: BatchConfig, log) -> None:
    """Before any examination: what kinds of files are in this collection."""
    print(f"Reading basic attributes of {len(files)} file(s)...", flush=True)
    started = time.monotonic()
    rows = inventory_mod.scan_files(files, batch.workers)
    elapsed = time.monotonic() - started
    csv_path = batch.report_dir / "inventory.csv"
    inventory_mod.write_inventory_csv(rows, csv_path)
    text = inventory_mod.format_inventory(rows, csv_path)
    took = f"Read basic attributes of {len(rows)} file(s) in {inventory_mod.format_scan_time(elapsed)}"
    print("\n" + text + "\n" + took + "\n", flush=True)
    for line in text.splitlines():
        log.debug(line)  # into the log file, not the terminal
    log.info(took)
    unreadable = sum(1 for r in rows if not r.readable)
    if unreadable:
        log.warning(f"{unreadable} file(s) could not be read by ffprobe — see {csv_path}")


def _report_missing_sidecars(files: list[Path], batch: BatchConfig, log) -> None:
    """List, before any examination starts, the files that have no checksum sidecar."""
    missing = [f for f in files if not checksums.sidecar_for(f, batch.sidecar_extension).is_file()]
    if not missing:
        return
    path = batch.report_dir / "missing_checksums.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "expected_sidecar"])
        for f in missing:
            w.writerow([str(f), checksums.sidecar_for(f, batch.sidecar_extension).name])
    if batch.require_sidecars:
        print(f"ERROR: {len(missing)} of {len(files)} file(s) have no {batch.sidecar_extension} checksum "
              f"sidecar, and --require-sidecars is set. No files were examined. Listed in {path}",
              file=sys.stderr)
        sys.exit(EXIT_MISSING_SIDECARS)
    log.warning(f"{len(missing)} of {len(files)} file(s) have no {batch.sidecar_extension} checksum "
                f"sidecar — listed in {path}; each will be reported as FAILED (no checksum to verify against); generate sidecars with checksum-tools and run again")


def run_vendor_qc(args: argparse.Namespace) -> int:
    extensions = args.extensions
    if not extensions:
        try:
            profile = load_profile(args.profile, args.profiles_dir, args.mediaconch_dir)
        except (FileNotFoundError, ValueError) as e:
            sys.exit(f"ERROR: {e}")
        extensions = profile.container_extensions

    batch = _build_batch_config(args, extensions)
    log = setup_logging(batch.log_file)

    layers = ["crosscheck", "mediaconch_policy", "frame_timing"]
    if args.strict_decode_check:
        layers.append("ffmpeg_null")
    if batch.checksum_check:
        layers.append("checksum_sidecars")
    batch.tool_versions = preflight.require_working_tools(layers, log)

    files = _discover_and_report(args.input, batch, log)

    log.info(f"acr vendor-qc — profile={args.profile!r}, {len(files)} file(s) discovered")

    config = VendorQCConfig(
        batch=batch,
        profile_name=args.profile,
        profiles_dir=args.profiles_dir,
        mediaconch_dir=args.mediaconch_dir,
        strict_decode_check=args.strict_decode_check,
        av_duration_threshold_s=args.av_duration_threshold_s,
    )

    reports = run_batch(files, batch, "vendor_qc", vendor_qc.process_file, config, log)
    write_csv(reports, batch.csv_path, mode="vendor_qc")
    return _summarize(reports, log, batch.csv_path)


def run_accessioned_doc(args: argparse.Namespace) -> int:
    batch = _build_batch_config(args, args.extensions)
    log = setup_logging(batch.log_file)

    layers = ["crosscheck", "frame_timing"]
    if args.strict_decode_check:
        layers.append("ffmpeg_null")
    if batch.checksum_check:
        layers.append("checksum_sidecars")
    batch.tool_versions = preflight.require_working_tools(layers, log)

    files = _discover_and_report(args.input, batch, log)

    log.info(f"acr accessioned-doc — {len(files)} file(s) discovered")

    config = AccessionedDocConfig(batch=batch, strict_decode_check=args.strict_decode_check)
    reports = run_batch(files, batch, "accessioned_doc", accessioned_doc.process_file, config, log)
    write_csv(reports, batch.csv_path, mode="accessioned_doc")
    return _summarize(reports, log, batch.csv_path)


EXIT_MISSING_SIDECARS = 4  # --require-sidecars and a sidecar is missing (3 is a broken tool)

LEGACY_MODE_NAME = "donor-triage"

TOP_LEVEL_EPILOG = """\
acr -- Accession Condition Report, Stanford Media Preservation Lab

Two modes:
  vendor-qc        Spec conformance against a pluggable policy profile, for
                   outsourced vendor tape digitization deliveries (2" Quad,
                   1" Type C, etc.) that must match a written technical spec.
  accessioned-doc  Well-formedness only, no spec -- for donor collections and
                   institutional-partner collection addenda (including raw
                   camera cards). Documents the condition of each file.

Also: `acr check-tools` checks that ffmpeg, ffprobe, MediaInfo, MediaConch and
ExifTool are installed and working, and prints their versions.

See MANUAL.md for the full reference, or `acr <mode> --help` for that
mode's flags.
"""

VENDOR_QC_EPILOG = """\
Runs the shared cross-tool integrity engine (MediaInfo/ffprobe/MediaTrace/
ExifTool) plus a MediaConch policy check and the full VFR taxonomy
(timescale rounding / VTR spin-down / genuine dropped frames) against a
named policy profile. Profiles live in --profiles-dir (default: the profiles installed with acr)
as TOML files; see acr/data/profiles/v210_quad_ntsc.toml for the bundled reference
profile.

Example:
  acr vendor-qc --profile v210_quad_ntsc --full /Volumes/Vendor_Delivery
"""

ACCESSIONED_DOC_EPILOG = """\
Runs the shared cross-tool integrity engine plus an ffmpeg null-muxer
decode check (on by default here -- this mode's main defense against
essence-level corruption when there's no spec to check metadata against).
No MediaConch policy, no bit-depth-fraud detection (vendor-qc-only). VFR is
detected but never classified as spin-down-vs-drops the way vendor-qc does,
since donor material may have legitimately intentional VFR.

Example:
  acr accessioned-doc --full /Volumes/Donor_Collection
"""


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="acr",
        description="acr (Accession Condition Report): vendor-qc (spec conformance) and accessioned-doc (well-formedness) modes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=TOP_LEVEL_EPILOG,
    )
    parser.add_argument("--version", action="version", 
                        version=f"acr {__version__} (commit {short_commit(acr_commit())})")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<mode>")

    vendor_qc_parser = subparsers.add_parser(
        "vendor-qc", help="Spec conformance against a policy profile",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=VENDOR_QC_EPILOG,
    )
    add_vendor_qc_arguments(vendor_qc_parser)
    vendor_qc_parser.set_defaults(func=run_vendor_qc)

    accessioned_doc_parser = subparsers.add_parser(
        "accessioned-doc", help="Well-formedness check, no spec required",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=ACCESSIONED_DOC_EPILOG,
    )
    add_accessioned_doc_arguments(accessioned_doc_parser)
    accessioned_doc_parser.set_defaults(func=run_accessioned_doc)

    check_tools_parser = subparsers.add_parser(
        "check-tools", help="Check that the external tools are installed and working",
    )
    check_tools_parser.set_defaults(func=lambda args: preflight.run_check_tools())

    # Hidden legacy alias: "donor-triage" was this mode's name up to v0.3.0
    # (when the tool was called sqc). No help= text, so it is not listed.
    legacy_parser = subparsers.add_parser(
        LEGACY_MODE_NAME,
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=ACCESSIONED_DOC_EPILOG,
    )
    add_accessioned_doc_arguments(legacy_parser)
    legacy_parser.set_defaults(func=run_accessioned_doc)

    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()
    if args.command == LEGACY_MODE_NAME:
        print(f"note: '{LEGACY_MODE_NAME}' is the old name of 'accessioned-doc'; "
              "running accessioned-doc.", file=sys.stderr)
        args.command = "accessioned-doc"
    print_banner()
    acr_commit()  # look it up now, before a long run, so every report carries the code that started it
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
