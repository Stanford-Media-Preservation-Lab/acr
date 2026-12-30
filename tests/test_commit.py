"""The commit stamp. git itself is not run here (subprocess is mocked)."""

import subprocess
from pathlib import Path

from acr import commit
from acr.report.csv_summary import to_csv_row
from acr.report.schema import FileReport

SHA = "e468678" + "0" * 33


def _fake_git(status=""):
    def run(cmd, **kw):
        out = SHA if "rev-parse" in cmd else status
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")
    return run


class TestCommitFromGit:
    def test_folder_without_git_is_unknown_and_git_is_not_asked(self, tmp_path, monkeypatch):
        def boom(*a, **k):
            raise AssertionError("git must not be run: it would find a repository further up")
        monkeypatch.setattr(commit.subprocess, "run", boom)
        assert commit.commit_from_git(tmp_path) is None

    def test_clean_checkout(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(commit.subprocess, "run", _fake_git())
        assert commit.commit_from_git(tmp_path) == SHA

    def test_uncommitted_changes_are_marked(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(commit.subprocess, "run", _fake_git(" M acr/cli.py"))
        assert commit.commit_from_git(tmp_path) == SHA + "-dirty"

    def test_git_missing_or_failing_is_unknown(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        for err in (FileNotFoundError("git"), subprocess.CalledProcessError(128, "git")):
            def run(*a, _e=err, **k):
                raise _e
            monkeypatch.setattr(commit.subprocess, "run", run)
            assert commit.commit_from_git(tmp_path) is None


def test_short_form():
    assert commit.short_commit(SHA) == "e468678"
    assert commit.short_commit(SHA + "-dirty") == "e468678-dirty"
    assert commit.short_commit(None) == "unknown"


class TestReports:
    def test_json_and_csv_carry_the_commit(self):
        r = FileReport(path=Path("a.mov"), mode="accessioned_doc", acr_commit=SHA)
        assert r.to_json_dict()["acr_commit"] == SHA
        assert to_csv_row(r)["acr_commit"] == SHA

    def test_resumed_report_keeps_the_commit_that_made_it(self):
        old = FileReport(path=Path("a.mov"), mode="accessioned_doc", acr_commit=SHA).to_json_dict()
        assert FileReport.from_json_dict(old, Path("a.mov")).acr_commit == SHA

    def test_report_from_before_the_field_is_unknown_not_the_current_commit(self):
        old = FileReport(path=Path("a.mov"), mode="accessioned_doc").to_json_dict()
        del old["acr_commit"]
        assert FileReport.from_json_dict(old, Path("a.mov")).acr_commit is None
