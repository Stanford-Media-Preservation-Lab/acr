"""Records the git commit in the built package (see acr/commit.py). Everything else is in pyproject.toml."""

import runpy
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent


class BuildPyWithCommit(build_py):
    def run(self):
        super().run()
        if getattr(self, "editable_mode", False):
            return  # an editable install runs from the checkout and asks git each time
        commit = runpy.run_path(str(ROOT / "acr" / "commit.py"))["commit_from_git"](ROOT)
        target = Path(self.build_lib) / "acr" / "_commit.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'"""Written by setup.py when this copy was built."""\n\nCOMMIT = {commit!r}\n')


setup(cmdclass={"build_py": BuildPyWithCommit})
