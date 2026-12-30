"""Which commit of acr is running.

The version number alone cannot tie a report to the code that made it: a branch build and
the release it started from carry the same version. Two ways to know the commit:

- An installed copy (`pipx install git+https://...`, `pipx install .`) has no git folder, so
  setup.py writes `acr/_commit.py` into the package while it is being built.
- A source checkout (including `pip install -e .`) asks git.

A checkout whose `acr/` folder has uncommitted changes gets `-dirty` after the hash: the code
that ran is not exactly that commit. None means the commit could not be determined.

setup.py runs this file on its own, before acr is installed, so it must import only the stdlib.
"""

from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

SHORT = 7


def commit_from_git(root: Path) -> Optional[str]:
    """Full hash of the checkout at root (plus '-dirty'), or None if root is not a git checkout."""
    if not (root / ".git").exists():  # do not let git find some unrelated repository further up
        return None

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              timeout=30, check=True).stdout.strip()
    try:
        commit = git("rev-parse", "HEAD")
        dirty = git("status", "--porcelain", "--", "acr")
    except (OSError, subprocess.SubprocessError):
        return None
    return f"{commit}-dirty" if dirty else commit


@lru_cache(maxsize=1)
def acr_commit() -> Optional[str]:
    """The commit of the running code. Looked up once, at startup, so switching branches in the
    checkout during a long run does not change what the reports say."""
    try:
        from acr._commit import COMMIT  # written by setup.py at build time; absent in a checkout
        return COMMIT
    except ImportError:
        return commit_from_git(Path(__file__).resolve().parent.parent)


def short_commit(commit: Optional[str]) -> str:
    """'e468678', 'e468678-dirty' or 'unknown', for people."""
    if not commit:
        return "unknown"
    sha, _, dirty = commit.partition("-")
    return sha[:SHORT] + (f"-{dirty}" if dirty else "")
