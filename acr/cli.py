"""acr CLI: argparse subcommands (vendor-qc, accessioned-doc), dispatch.

Mirrors srw's pattern: add_subparsers(dest="command", required=True), each
subcommand has its own add_<mode>_arguments(parser) function and
.set_defaults(func=...), and a Config dataclass is built once from parsed
args and threaded through instead of passing args around.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional
from datetime import datetime
from pathlib import Path

from acr import deps, preflight
from acr.batch import run_batch
from acr.config import (
    ORIGIN_CHOICES,
    BatchConfig,
    AccessionedDocConfig,
    VendorQCConfig,
)
from acr._version import __version__
from acr.intake import discover, write_not_examined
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
    parser.add_argument("--profiles-dir", type=Path, default=Path("./profiles"), metavar="DIR")
    parser.add_argument("--mediaconch-dir", type=Path, default=Path("./MediaConch"), metavar="DIR")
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
    )


def _summarize(reports, log, csv_path: Path) -> int:
    counts: dict[str, int] = {}
    for r in reports:
        counts[r.file_status] = counts.get(r.file_status, 0) + 1

    log.info("=" * 60)
    log.info("SUMMARY")
    log.info(f"  Files processed: {len(reports)}")
    for status in FILE_STATUS_ORDER:
        if counts.get(status):
            log.info(f"    {status:<12}: {counts[status]}")
    if counts.get("TOOL_FAILURE"):
        log.info("  TOOL_FAILURE files were NOT examined (a tool failed or crashed); "
                 "fix the problem and rerun, and they will be retried.")
    log.info(f"  CSV summary: {csv_path}")
    log.info("=" * 60)
    return 1 if any(r.overall_status in ("FAIL", "TOOL_FAILURE") for r in reports) else 0


def _discover_and_report(input_path: Path, batch: BatchConfig, log) -> list[Path]:
    """Find the files to examine; list every file passed over in not_examined.csv."""
    try:
        found = discover(input_path, batch.extensions, exclude_dir=batch.report_dir)
    except ValueError as e:
        sys.exit(f"ERROR: {e}")
    if found.not_examined:
        path = batch.report_dir / "not_examined.csv"
        write_not_examined(found.not_examined, path)
        log.warning(f"{len(found.not_examined)} file(s) were NOT examined (wrong extension, or system "
                    f"files) — listed in {path}")
    return found.files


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
    batch.tool_versions = preflight.require_working_tools(layers, log)

    files = _discover_and_report(args.input, batch, log)

    log.info(f"acr accessioned-doc — {len(files)} file(s) discovered")

    config = AccessionedDocConfig(batch=batch, strict_decode_check=args.strict_decode_check)
    reports = run_batch(files, batch, "accessioned_doc", accessioned_doc.process_file, config, log)
    write_csv(reports, batch.csv_path, mode="accessioned_doc")
    return _summarize(reports, log, batch.csv_path)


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
named policy profile. Profiles live in --profiles-dir (default ./profiles)
as TOML files; see profiles/v210_quad_ntsc.toml for the bundled reference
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
    parser.add_argument("--version", action="version", version=f"acr {__version__}")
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
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
