"""Broken tool vs bad file: classification, propagation to TOOL_FAILURE, pre-flight."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from acr import preflight
from acr.batch import _run_worker_safe
from acr.cli import build_arg_parser
from acr.config import AccessionedDocConfig, BatchConfig
from acr.modes import accessioned_doc
from acr.report.schema import FileReport
from acr.tools import ffprobe, mediaconch
from acr.tools.errors import ToolFailure, raise_for_tool_failure, tool_failure_reason

DYLD = (
    "dyld[1234]: Library not loaded: /opt/homebrew/opt/x265/lib/libx265.217.dylib\n"
    "  Referenced from: /opt/homebrew/Cellar/ffmpeg@7/7.1.5_4/bin/ffprobe"
)


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestToolFailureReason:
    def test_macos_loader_error_is_tool_failure(self):
        assert "library/loader error" in tool_failure_reason(-6, DYLD)

    def test_linux_loader_error_is_tool_failure(self):
        msg = "ffprobe: error while loading shared libraries: libx265.so.199: cannot open shared object file"
        assert tool_failure_reason(127, msg) is not None

    def test_killed_by_signal_is_tool_failure(self):
        assert "SIGSEGV" in tool_failure_reason(-11, "")

    def test_cannot_execute_codes(self):
        assert tool_failure_reason(126, "") is not None
        assert tool_failure_reason(127, "") is not None

    def test_ordinary_bad_file_error_is_not_tool_failure(self):
        assert tool_failure_reason(1, "x.mov: Invalid data found when processing input") is None

    def test_success_is_not_tool_failure(self):
        assert tool_failure_reason(0, "") is None

    def test_unknown_signal_number(self):
        assert "signal 200" in tool_failure_reason(-200, "")

    def test_raise_helper(self):
        with pytest.raises(ToolFailure, match="ffprobe"):
            raise_for_tool_failure("ffprobe", -6, DYLD)
        raise_for_tool_failure("ffprobe", 1, "Invalid data found")  # does not raise


class TestWrappersSeparateToolFromFile:
    def test_probe_file_raises_tool_failure_on_loader_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffprobe.subprocess, "run", lambda *a, **k: _completed(-6, "", DYLD))
        with pytest.raises(ToolFailure):
            ffprobe.probe_file(tmp_path / "f.mov")

    def test_probe_file_bad_file_is_ordinary_runtime_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffprobe.subprocess, "run",
                            lambda *a, **k: _completed(1, "", "Invalid data found when processing input"))
        with pytest.raises(RuntimeError) as exc:
            ffprobe.probe_file(tmp_path / "f.mov")
        assert not isinstance(exc.value, ToolFailure)

    def test_run_mediaconch_raises_tool_failure_on_crash(self, monkeypatch, tmp_path):
        monkeypatch.setattr(mediaconch.subprocess, "run", lambda *a, **k: _completed(-11, "", ""))
        with pytest.raises(ToolFailure):
            mediaconch.run_mediaconch(tmp_path / "p.xml", [tmp_path / "f.mkv"])


class TestToolFailureBecomesToolFailureStatus:
    def _config(self, tmp_path):
        batch = BatchConfig(
            input_path=tmp_path, extensions=[".mov"], report_dir=tmp_path / "r",
            csv_path=tmp_path / "s.csv", log_file=tmp_path / "l.log",
            tool_versions={"ffprobe": "7.1.6"},
        )
        return AccessionedDocConfig(batch=batch)

    def test_process_file_lets_tool_failure_propagate(self, monkeypatch, tmp_path):
        f = tmp_path / "f.mov"
        f.write_bytes(b"x")

        def boom(path):
            raise ToolFailure("ffprobe: tool could not start")
        monkeypatch.setattr(accessioned_doc.ffprobe, "probe_file", boom)
        with pytest.raises(ToolFailure):
            accessioned_doc.process_file(f, self._config(tmp_path))

    def test_worker_wrapper_records_tool_failure_not_fail(self, monkeypatch, tmp_path):
        f = tmp_path / "f.mov"
        f.write_bytes(b"x")

        def boom(path):
            raise ToolFailure("ffprobe: tool could not start")
        monkeypatch.setattr(accessioned_doc.ffprobe, "probe_file", boom)
        report = _run_worker_safe(accessioned_doc.process_file, f, "accessioned_doc", self._config(tmp_path))
        assert report.overall_status == "TOOL_FAILURE"
        assert "could not start" in report.error
        assert report.checks == []  # no FAIL check recorded against the file

    def test_ordinary_probe_error_still_fails_the_file(self, monkeypatch, tmp_path):
        f = tmp_path / "f.mov"
        f.write_bytes(b"x")

        def bad_file(path):
            raise RuntimeError("ffprobe exited 1: Invalid data found")
        monkeypatch.setattr(accessioned_doc.ffprobe, "probe_file", bad_file)
        report = accessioned_doc.process_file(f, self._config(tmp_path))
        assert report.overall_status == "FAIL"
        assert "ffprobe_probe" in [c.name for c in report.checks]

    def test_tool_versions_are_stamped_in_report_json(self):
        report = FileReport(path=Path("f.mov"), mode="accessioned_doc", tool_versions={"ffprobe": "7.1.6"})
        assert report.to_json_dict()["tool_versions"] == {"ffprobe": "7.1.6"}
        restored = FileReport.from_json_dict(report.to_json_dict(), Path("f.mov"))
        assert restored.tool_versions == {"ffprobe": "7.1.6"}


class TestParseVersion:
    def test_ffprobe(self):
        assert preflight.parse_version("ffprobe", "ffprobe version 7.1.6 Copyright (c) 2007-2026") == "7.1.6"

    def test_ffmpeg_distro_version(self):
        assert preflight.parse_version("ffmpeg", "ffmpeg version 6.1.1-3ubuntu5 Copyright") == "6.1.1-3ubuntu5"

    def test_mediainfo(self):
        assert preflight.parse_version("mediainfo", "MediaInfo Command line, \nMediaInfoLib - v24.12") == "24.12"

    def test_exiftool(self):
        assert preflight.parse_version("exiftool", "13.10\n") == "13.10"

    def test_empty(self):
        assert preflight.parse_version("mediaconch", "") == ""


class TestCheckTool:
    def test_missing(self, monkeypatch):
        monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
        s = preflight.check_tool("exiftool")
        assert s.state == "MISSING" and "install" in s.detail

    def test_ok_with_version(self, monkeypatch):
        monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/bin/" + name)
        monkeypatch.setattr(preflight.subprocess, "run",
                            lambda *a, **k: _completed(0, "ffprobe version 7.1.6 Copyright", ""))
        s = preflight.check_tool("ffprobe")
        assert s.ok and s.version == "7.1.6"

    def test_loader_error_is_broken(self, monkeypatch):
        """The 2026-12-23 failure: ffprobe aborted at startup (exit -6) with a dyld error."""
        monkeypatch.setattr(preflight.shutil, "which", lambda name: "/opt/homebrew/bin/" + name)
        monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: _completed(-6, "", DYLD))
        s = preflight.check_tool("ffprobe")
        assert s.state == "BROKEN" and "loader error" in s.detail

    def test_nonzero_exit_is_broken(self, monkeypatch):
        monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/bin/" + name)
        monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: _completed(2, "", "usage: ..."))
        assert preflight.check_tool("mediainfo").state == "BROKEN"

    def test_timeout_is_broken(self, monkeypatch):
        monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/bin/" + name)

        def hang(*a, **k):
            raise subprocess.TimeoutExpired(cmd="x", timeout=30)
        monkeypatch.setattr(preflight.subprocess, "run", hang)
        assert preflight.check_tool("mediaconch").state == "BROKEN"


class TestPreflightReport:
    def test_ok_only_if_every_tool_and_the_self_test_pass(self):
        good = [preflight.ToolStatus("ffprobe", "OK", "7.1.6")]
        assert preflight.preflight_ok(good, (True, "fine"))
        assert not preflight.preflight_ok(good, (False, "could not decode"))
        assert not preflight.preflight_ok(good + [preflight.ToolStatus("exiftool", "MISSING")], None)

    def test_require_working_tools_exits_without_examining_files(self, monkeypatch, capsys):
        monkeypatch.setattr(preflight, "run_preflight", lambda tools: (
            [preflight.ToolStatus("ffprobe", "BROKEN", detail="tool could not start")], None))
        with pytest.raises(SystemExit) as exc:
            preflight.require_working_tools(["frame_timing"], SimpleNamespace(info=lambda m: None))
        assert exc.value.code == preflight.EXIT_TOOL_PROBLEM == 3
        err = capsys.readouterr().err
        assert "No files were examined" in err
        assert "BROKEN" in err

    def test_require_working_tools_returns_versions(self, monkeypatch):
        monkeypatch.setattr(preflight, "run_preflight", lambda tools: (
            [preflight.ToolStatus("ffprobe", "OK", "7.1.6")], (True, "ok")))
        versions = preflight.require_working_tools(["frame_timing"], SimpleNamespace(info=lambda m: None))
        assert versions == {"ffprobe": "7.1.6"}


class TestCheckToolsCommand:
    def test_subcommand_parses(self):
        args = build_arg_parser().parse_args(["check-tools"])
        assert args.command == "check-tools"


class TestMediaconchIsolatedHome:
    """Every mediaconch call, including -mt traces, gets its own throwaway HOME,
    so concurrent workers never contend for the real one (2026-12-27 300 s stall)."""

    def test_mediatrace_runs_with_isolated_home(self, monkeypatch, tmp_path):
        import os
        from acr.tools import mediatrace
        seen = {}

        def fake_run(cmd, **kw):
            seen["home"] = kw["env"]["HOME"]
            seen["timeout"] = kw["timeout"]
            return _completed(0, "<MediaTrace/>", "")
        monkeypatch.setattr(mediaconch.subprocess, "run", fake_run)
        mediatrace.run_mediatrace(tmp_path / "f.mov")
        assert seen["home"] != os.environ.get("HOME")
        assert "acr-mediaconch-home-" in seen["home"]
        assert seen["timeout"] == mediatrace.TIMEOUT_MEDIATRACE

    def test_each_call_gets_a_different_home(self, monkeypatch, tmp_path):
        homes = []
        monkeypatch.setattr(mediaconch.subprocess, "run",
                            lambda cmd, **kw: homes.append(kw["env"]["HOME"]) or _completed(0, "", ""))
        mediaconch.run_mediaconch_isolated(["mediaconch", "-v"])
        mediaconch.run_mediaconch_isolated(["mediaconch", "-v"])
        assert homes[0] != homes[1]

    def test_mediatrace_loader_error_is_tool_failure(self, monkeypatch, tmp_path):
        from acr.tools import mediatrace
        monkeypatch.setattr(mediaconch.subprocess, "run", lambda *a, **k: _completed(-6, "", DYLD))
        with pytest.raises(ToolFailure):
            mediatrace.run_mediatrace(tmp_path / "f.mov")


class TestCheckNotPerformed:
    def test_timeout_is_a_warn_naming_the_tool(self):
        from acr.tools.errors import check_not_performed
        c = check_not_performed("mediatrace", "mediatrace", subprocess.TimeoutExpired(cmd="x", timeout=300))
        assert c.status == "WARN" and c.name == "mediatrace"
        assert "timed out after 300 s" in c.detail and "NOT performed" in c.detail

    def test_other_tool_error_is_warn_with_reason(self):
        from acr.tools.errors import check_not_performed
        c = check_not_performed("mediatrace", "mediatrace", RuntimeError("mediaconch -mt exited 1: database is locked"))
        assert c.status == "WARN" and "database is locked" in c.detail and "NOT performed" in c.detail

    def test_timeout_makes_file_warn_not_pass(self, monkeypatch, tmp_path):
        f = tmp_path / "f.mov"
        f.write_bytes(b"x")
        monkeypatch.setattr(accessioned_doc.ffprobe, "probe_file",
                            lambda p: ({"streams": [], "format": {"format_name": "mov,mp4", "duration": "1"}}, ""))

        def hang(p):
            raise subprocess.TimeoutExpired(cmd="mediaconch", timeout=300)
        monkeypatch.setattr(accessioned_doc.mediatrace, "run_mediatrace", hang)
        monkeypatch.setattr(accessioned_doc.mediainfo, "run_mediainfo", lambda p: {})
        monkeypatch.setattr(accessioned_doc.exiftool, "run_exiftool", lambda p: {})
        monkeypatch.setattr(accessioned_doc.ffmpeg_null, "run_essence_checks", lambda p, **k: [])
        monkeypatch.setattr(accessioned_doc.ffmpeg_null, "check_timestamp_order", lambda *a, **k: [])
        batch = BatchConfig(input_path=tmp_path, extensions=None, report_dir=tmp_path / "r",
                            csv_path=tmp_path / "s.csv", log_file=tmp_path / "l.log")
        report = accessioned_doc.process_file(f, AccessionedDocConfig(batch=batch))
        mt = [c for c in report.checks if c.name == "mediatrace"]
        assert mt and mt[0].status == "WARN"
        assert report.overall_status in ("WARN", "FAIL")


class TestEmptyFile:
    def test_zero_byte_file_fails_with_clear_message(self, tmp_path):
        f = tmp_path / "empty.mov"
        f.write_bytes(b"")
        batch = BatchConfig(input_path=tmp_path, extensions=None, report_dir=tmp_path / "r",
                            csv_path=tmp_path / "s.csv", log_file=tmp_path / "l.log")
        report = accessioned_doc.process_file(f, AccessionedDocConfig(batch=batch))
        assert report.overall_status == "FAIL"
        assert report.checks[0].name == "file_not_empty" and "0 bytes" in report.checks[0].detail
