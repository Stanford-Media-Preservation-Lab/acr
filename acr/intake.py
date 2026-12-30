"""File discovery.

Extension is used only to decide which files to *pick up* for scanning — it is
never trusted as the actual container format. Format identification itself
happens downstream in analysis/crosscheck.py from MediaInfo's/ffprobe's own
detected format_name, so a mislabeled file still gets analyzed correctly and
an extension/format mismatch becomes a normal EXTENSION_FORMAT_MISMATCH finding
rather than a file that's silently skipped or misrouted.

Nothing is passed over silently: every file in a scanned directory that is not
examined is returned with the reason, and the CLI writes them to
`not_examined.csv` in the report folder. With `extensions=None` (the
accessioned-doc default) every file is picked up, so a file with no extension,
or an unexpected one, is probed like any other; only operating-system junk is
set aside (and still listed).
"""

from __future__ import annotations

import csv
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

REASON_EXTENSION = "extension not in the scan list"
REASON_JUNK = "operating-system or hidden metadata file"
REASON_EXCLUDED = "excluded by operator (--exclude)"
REASON_SIDECAR = "checksum sidecar for "  # followed by the file it belongs to
REASON_TEXT = "plain text file, not media (judged by content)"

JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini", ".localized", ".apdisk", ".volumeicon.icns"}
JUNK_DIR_NAMES = {".spotlight-v100", ".trashes", ".fseventsd", ".temporaryitems", "$recycle.bin",
                  "system volume information", ".documentrevisions-v100"}


@dataclass
class Discovery:
    files: list[Path] = field(default_factory=list)
    not_examined: list[tuple[Path, str]] = field(default_factory=list)
    unmatched_excludes: list[str] = field(default_factory=list)  # --exclude patterns that matched no file


def is_junk(path: Path, root: Path) -> bool:
    """macOS/Windows housekeeping files: .DS_Store, AppleDouble ._ files, Thumbs.db, etc."""
    name = path.name.lower()
    if name in JUNK_NAMES or name.startswith("._"):
        return True
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        parts = path.parts[:-1]
    return any(p.lower() in JUNK_DIR_NAMES for p in parts)


# Extensions of media (and media-adjacent) formats. A file with one of these is always
# examined, even if its content looks like text: a ".mov" that holds text is a damaged
# file, and that is exactly what a condition report has to say.
_EXTRA_MEDIA_EXTENSIONS = {
    ".y4m", ".yuv", ".raw", ".mp2", ".mp3", ".aac", ".ac3", ".dts", ".opus", ".wv", ".ape",
    ".mj2", ".r3d", ".braw", ".ari", ".dpx", ".exr", ".tif", ".tiff", ".jp2", ".mpg", ".mpeg",
    ".mxf", ".mkv", ".mov", ".mp4", ".avi", ".wav", ".dv", ".m4v", ".ts", ".m2ts", ".mts",
    ".flv", ".wmv", ".webm", ".ogv", ".3gp", ".vob", ".gxf", ".aif", ".aiff", ".flac", ".ogg",
}
_TEXT_SAMPLE_BYTES = 8192


def _known_media_extension(path: Path) -> bool:
    from acr.analysis.crosscheck import EXTENSION_FORMATS
    ext = path.suffix.lower()
    return ext in _EXTRA_MEDIA_EXTENSIONS or ext.lstrip(".") in EXTENSION_FORMATS


def is_plain_text(path: Path) -> bool:
    """True when the start of the file is readable text (not a media file, whatever its name).

    Judged by content: the first 8 KiB must be non-empty, hold no NUL byte, decode as UTF-8
    (a character cut off at the end of the sample is allowed) and contain almost no control
    characters. Files with a known media extension are never judged this way, and an empty
    file is not text (it is a 0-byte file, which has its own check). Unreadable files return
    False so they are examined and reported, not hidden.
    """
    if _known_media_extension(path):
        return False
    try:
        with open(path, "rb") as fh:
            sample = fh.read(_TEXT_SAMPLE_BYTES)
    except OSError:
        return False
    if not sample or b"\x00" in sample:
        return False
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError as e:
        # a multi-byte character cut by the end of the sample is fine; anything else is not text
        if e.start < len(sample) - 3:
            return False
        text = sample[:e.start].decode("utf-8", errors="ignore")
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\n\r\f\b\x1b")
    return controls <= len(text) * 0.01


def _matches_exclude(path: Path, root: Path, pattern: str) -> bool:
    """A pattern matches a file's name or its path relative to the input folder (shell-style wildcards)."""
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()
    return fnmatch.fnmatchcase(path.name, pattern) or fnmatch.fnmatchcase(rel, pattern)


def discover(
    input_path: Path,
    extensions: Optional[list[str]],
    exclude_dir: Optional[Path] = None,
    sidecar_extension: Optional[str] = ".md5",
    exclude: Optional[list[str]] = None,
) -> Discovery:
    """Find files to examine under input_path and list everything passed over.

    extensions=None picks up every non-junk file. exclude_dir (the report
    folder) is skipped entirely so acr never examines its own output. exclude is a
    list of names or wildcard patterns the operator chose to set aside; those files
    are listed with the reason and any pattern that matched nothing is returned in
    unmatched_excludes (a typo must not look like success).
    """
    exts = None if not extensions else {(e if e.startswith(".") else f".{e}").lower() for e in extensions}
    result = Discovery()
    patterns = list(exclude or [])
    matched: set[str] = set()

    def excluded_by_operator(p: Path, root: Path) -> bool:
        hit = False
        for pat in patterns:
            if _matches_exclude(p, root, pat):
                matched.add(pat)
                hit = True
        return hit

    if input_path.is_file():
        if excluded_by_operator(input_path, input_path.parent):
            result.not_examined = [(input_path, REASON_EXCLUDED)]
        else:
            result.files = [input_path]
        result.unmatched_excludes = [p for p in patterns if p not in matched]
        return result
    if not input_path.is_dir():
        raise ValueError(f"{input_path!r} is not a file or directory")

    excluded = exclude_dir.resolve() if exclude_dir else None
    for p in sorted(input_path.rglob("*")):
        if not p.is_file():
            continue
        if excluded is not None:
            rp = p.resolve()
            if rp == excluded or excluded in rp.parents:
                continue
        if is_junk(p, input_path):
            result.not_examined.append((p, REASON_JUNK))
        elif excluded_by_operator(p, input_path):
            result.not_examined.append((p, REASON_EXCLUDED))
        elif sidecar_extension and p.suffix.lower() == sidecar_extension.lower() and p.with_suffix("").is_file():
            # `x.mkv.md5` next to `x.mkv`: a companion of that file, not media of its own
            result.not_examined.append((p, REASON_SIDECAR + p.with_suffix("").name))
        elif exts is not None and p.suffix.lower() not in exts:
            result.not_examined.append((p, REASON_EXTENSION))
        elif exts is None and is_plain_text(p):
            result.not_examined.append((p, REASON_TEXT))
        else:
            result.files.append(p)
    result.unmatched_excludes = [pat for pat in patterns if pat not in matched]
    return result


def discover_files(input_path: Path, extensions: Optional[list[str]]) -> list[Path]:
    """Files to examine (see discover() for the files that are passed over)."""
    return discover(input_path, extensions).files


def write_not_examined(not_examined: list[tuple[Path, str]], csv_path: Path) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "reason", "file_size_bytes"])
        for p, reason in not_examined:
            try:
                size = p.stat().st_size
            except OSError:
                size = ""
            w.writerow([str(p), reason, size])
