"""Startup banner, in the same form as the lab's other tools (vdg, srd).

    Stanford Media Preservation Lab
    Accession Condition Report, v0.4.0, December 2026
    ----
    ----
"""

from __future__ import annotations

import os
import sys

from acr._version import __release_date__, __version__

SCRIPT_TITLE = "Stanford Media Preservation Lab"
SCRIPT_NAME = "Accession Condition Report"
SCRIPT_SEPARATOR = "----"


def banner_lines() -> list[str]:
    return [
        SCRIPT_TITLE,
        f"{SCRIPT_NAME}, v{__version__}, {__release_date__}",
        SCRIPT_SEPARATOR,
        SCRIPT_SEPARATOR,
    ]


def banner_text() -> str:
    """Plain text, for the top of a log file."""
    return "\n".join(banner_lines()) + "\n\n"


def _use_color(stream) -> bool:
    return bool(getattr(stream, "isatty", lambda: False)()) and not os.environ.get("NO_COLOR") \
        and os.environ.get("TERM", "") not in ("", "dumb")


def print_banner(stream=None) -> None:
    """Print the banner; the title line is bold cyan and the name line bold, only on a terminal."""
    stream = stream or sys.stdout
    title, name, sep1, sep2 = banner_lines()
    if _use_color(stream):
        title = f"\033[1m\033[96m{title}\033[0m"
        name = f"\033[1m{name}\033[0m"
    print(f"\n{title}\n{name}\n{sep1}\n{sep2}\n", file=stream)
