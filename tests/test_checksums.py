"""Checksum sidecar verification (chain of custody) through checksum-tools."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from acr.analysis import custody
from acr.tools import checksums
from acr.tools.errors import ToolFailure

# Real checksum-tools 2.0.0 output, trimmed to the lines that matter
PASS_OUT = (
    "checksum-tools 2.0.0 \u2014 verify\n  Target: /d\n\nFound 1 files with matching .md5 files.\n"
    "=====\na.mkv:   0%|          | 0.00/6.00 [?B/s]\ra.mkv: 100%|##########| 6.00/6.00\r"
    "      \rPASS        /d/a.mkv\n\nVerified 1 checksum(s): 1 passed, 0 failed.\n"
)
FAIL_OUT = (
    "checksum-tools 2.0.0 \u2014 verify\n\nFAIL        /d/c.mkv\n"
    "            expected: 0000000000000000000000000000dead\n"
    "            actual:   ba7790b1708b71cb2b61b1a30d824712\n\n"
    "Verified 1 checksum(s): 0 passed, 1 failed.\n\nFailed files:\n  FAIL  /d/c.mkv\n"
)
NO_DIGEST_OUT = "No digest files found to verify.\n\nFiles without checksum coverage (1):\n  /d/d.mkv\n"
SIDECAR = Path("/d/a.mkv.md5")


class TestParse:
    def test_pass(self):
        assert checksums.parse_verify_output(PASS_OUT, SIDECAR).state == checksums.VERIFIED

    def test_mismatch_carries_both_checksums(self):
        v = checksums.parse_verify_output(FAIL_OUT, SIDECAR)
        assert v.state == checksums.MISMATCH
        assert v.expected.endswith("dead") and v.actual == "ba7790b1708b71cb2b61b1a30d824712"

    def test_sidecar_present_but_unreadable_is_an_error_not_missing(self):
        assert checksums.parse_verify_output(NO_DIGEST_OUT, SIDECAR).state == checksums.ERROR

    def test_unexpected_output_is_an_error(self):
        v = checksums.parse_verify_output("something else entirely", SIDECAR)
        assert v.state == checksums.ERROR and "something else" in v.detail

    def test_a_fail_wins_over_a_pass(self):
        assert checksums.parse_verify_output(PASS_OUT + FAIL_OUT, SIDECAR).state == checksums.MISMATCH


class TestVerifySidecar:
    def _run(self, monkeypatch, out, rc=0, err=""):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        monkeypatch.setattr(checksums.subprocess, "run", fake)
        return calls

    def test_no_sidecar_is_missing_and_the_tool_is_not_run(self, monkeypatch, tmp_path):
        f = tmp_path / "a.mkv"
        f.write_bytes(b"x")
        calls = self._run(monkeypatch, PASS_OUT)
        assert checksums.verify_sidecar(f).state == checksums.MISSING and calls == []

    def test_sidecar_is_found_beside_the_real_file_not_the_symlink(self, monkeypatch, tmp_path):
        real = tmp_path / "drive" / "a.mkv"
        real.parent.mkdir()
        real.write_bytes(b"x")
        (real.parent / "a.mkv.md5").write_text("abc\n")
        link_dir = tmp_path / "links"
        link_dir.mkdir()
        (link_dir / "a.mkv").symlink_to(real)
        calls = self._run(monkeypatch, PASS_OUT)
        v = checksums.verify_sidecar(link_dir / "a.mkv")
        assert v.state == checksums.VERIFIED
        assert str(real.parent.resolve()) in calls[0] and real.name.replace("[", "") in " ".join(calls[0])

    def test_users_checksum_tools_config_is_ignored(self, monkeypatch, tmp_path):
        f = tmp_path / "a.mkv"
        f.write_bytes(b"x")
        (tmp_path / "a.mkv.md5").write_text("abc\n")
        calls = self._run(monkeypatch, PASS_OUT)
        checksums.verify_sidecar(f)
        assert "-c" in calls[0] and calls[0][calls[0].index("-c") + 1].startswith("/nonexistent")

    def test_glob_characters_in_the_name_are_escaped(self, monkeypatch, tmp_path):
        f = tmp_path / "a[1].mkv"
        f.write_bytes(b"x")
        (tmp_path / "a[1].mkv.md5").write_text("abc\n")
        calls = self._run(monkeypatch, PASS_OUT)
        checksums.verify_sidecar(f)
        assert "a[[]1].mkv" in calls[0]

    def test_mismatch_exit_1_is_a_verdict_not_a_tool_failure(self, monkeypatch, tmp_path):
        f = tmp_path / "c.mkv"
        f.write_bytes(b"x")
        (tmp_path / "c.mkv.md5").write_text("abc\n")
        self._run(monkeypatch, FAIL_OUT, rc=1)
        assert checksums.verify_sidecar(f).state == checksums.MISMATCH

    def test_a_crashed_checksum_tool_is_a_tool_failure(self, monkeypatch, tmp_path):
        f = tmp_path / "c.mkv"
        f.write_bytes(b"x")
        (tmp_path / "c.mkv.md5").write_text("abc\n")
        self._run(monkeypatch, "", rc=-11)
        with pytest.raises(ToolFailure):
            checksums.verify_sidecar(f)


class TestCheckResults:
    """What each outcome means for the file, in each mode."""

    def _verdict(self, monkeypatch, state, **kw):
        monkeypatch.setattr(custody.checksums, "verify_sidecar",
                            lambda p, e=".md5": checksums.SidecarVerdict(state, Path("a.mkv.md5"), **kw))

    def test_match_passes(self, monkeypatch):
        self._verdict(monkeypatch, checksums.VERIFIED)
        (r,) = custody.check_checksum_sidecar(Path("a.mkv"), "vendor_qc")
        assert r.status == "PASS" and "a.mkv.md5" in r.detail

    @pytest.mark.parametrize("mode", ["vendor_qc", "accessioned_doc"])
    def test_mismatch_fails_in_both_modes(self, monkeypatch, mode):
        self._verdict(monkeypatch, checksums.MISMATCH, expected="aaaa", actual="bbbb")
        (r,) = custody.check_checksum_sidecar(Path("a.mkv"), mode)
        assert r.status == "FAIL" and r.pattern_id == "CHECKSUM_MISMATCH"
        assert "aaaa" in r.detail and "bbbb" in r.detail

    def test_missing_sidecar_fails_in_both_modes(self, monkeypatch):
        self._verdict(monkeypatch, checksums.MISSING)
        (v,) = custody.check_checksum_sidecar(Path("a.mkv"), "vendor_qc")
        (a,) = custody.check_checksum_sidecar(Path("a.mkv"), "accessioned_doc")
        assert v.status == "FAIL" and a.status == "FAIL"
        assert v.pattern_id == a.pattern_id == "CHECKSUM_SIDECAR_MISSING"

    def test_unreadable_sidecar_is_a_warn_saying_not_performed(self, monkeypatch):
        self._verdict(monkeypatch, checksums.ERROR, detail="the sidecar is present but unreadable")
        (r,) = custody.check_checksum_sidecar(Path("a.mkv"), "accessioned_doc")
        assert r.status == "WARN" and "NOT performed" in r.detail

    def test_tool_failure_propagates(self, monkeypatch):
        def boom(p, e=".md5"):
            raise ToolFailure("checksum-tools: could not start")
        monkeypatch.setattr(custody.checksums, "verify_sidecar", boom)
        with pytest.raises(ToolFailure):
            custody.check_checksum_sidecar(Path("a.mkv"), "vendor_qc")

    def test_ordinary_error_is_a_warn_not_a_crash(self, monkeypatch):
        def boom(p, e=".md5"):
            raise OSError("disk went away")
        monkeypatch.setattr(custody.checksums, "verify_sidecar", boom)
        (r,) = custody.check_checksum_sidecar(Path("a.mkv"), "vendor_qc")
        assert r.status == "WARN" and "NOT performed" in r.detail


class TestSidecarFilesAreCompanions:
    def test_sidecar_next_to_its_file_is_set_aside_with_the_reason(self, tmp_path):
        from acr.intake import REASON_SIDECAR, discover
        (tmp_path / "a.mkv").write_bytes(b"x")
        (tmp_path / "a.mkv.md5").write_text("abc\n")
        d = discover(tmp_path, None)
        assert [p.name for p in d.files] == ["a.mkv"]
        assert d.not_examined == [(tmp_path / "a.mkv.md5", REASON_SIDECAR + "a.mkv")]

    def test_a_manifest_with_no_matching_file_is_not_a_sidecar_but_is_still_listed(self, tmp_path):
        """A manifest is not `x.mkv.md5`; it is set aside as text, with the reason, not hidden."""
        from acr.intake import discover, REASON_TEXT
        (tmp_path / "a.mkv").write_bytes(b"x")
        (tmp_path / "checksums.md5").write_text("abc  a.mkv\n")
        d = discover(tmp_path, None)
        assert [p.name for p in d.files] == ["a.mkv"]
        assert (tmp_path / "checksums.md5", REASON_TEXT) in d.not_examined

    def test_other_sidecar_extension(self, tmp_path):
        from acr.intake import discover
        (tmp_path / "a.mkv").write_bytes(b"x")
        (tmp_path / "a.mkv.sha256").write_text("abc\n")
        d = discover(tmp_path, None, sidecar_extension=".sha256")
        assert [p.name for p in d.files] == ["a.mkv"]


class TestMissingSidecarReport:
    def _batch(self, tmp_path, **kw):
        from acr.config import BatchConfig
        return BatchConfig(input_path=tmp_path, extensions=None, report_dir=tmp_path / "r",
                           csv_path=tmp_path / "s.csv", log_file=tmp_path / "l.log", **kw)

    def _files(self, tmp_path):
        a, b = tmp_path / "a.mkv", tmp_path / "b.mkv"
        a.write_bytes(b"x")
        b.write_bytes(b"y")
        (tmp_path / "a.mkv.md5").write_text("abc\n")
        return [a, b]

    def test_missing_files_are_listed_and_the_batch_continues(self, tmp_path):
        import logging
        from acr import cli
        cli._report_missing_sidecars(self._files(tmp_path), self._batch(tmp_path), logging.getLogger("t"))
        rows = (tmp_path / "r" / "missing_checksums.csv").read_text().splitlines()
        assert rows[0] == "file,expected_sidecar" and len(rows) == 2 and "b.mkv" in rows[1]

    def test_require_sidecars_stops_with_exit_4_before_anything_is_examined(self, tmp_path, capsys):
        import logging
        from acr import cli
        with pytest.raises(SystemExit) as e:
            cli._report_missing_sidecars(self._files(tmp_path), self._batch(tmp_path, require_sidecars=True),
                                         logging.getLogger("t"))
        assert e.value.code == cli.EXIT_MISSING_SIDECARS == 4
        assert "No files were examined" in capsys.readouterr().err

    def test_all_present_writes_nothing(self, tmp_path):
        import logging
        from acr import cli
        files = self._files(tmp_path)
        (tmp_path / "b.mkv.md5").write_text("abc\n")
        cli._report_missing_sidecars(files, self._batch(tmp_path), logging.getLogger("t"))
        assert not (tmp_path / "r" / "missing_checksums.csv").exists()


class TestFlagsAndPreflight:
    def test_flags_reach_the_batch_config(self):
        from acr import cli
        a = cli.build_arg_parser().parse_args(
            ["accessioned-doc", "in", "--no-checksum-check", "--require-sidecars", "--sidecar-extension", ".sha256"])
        b = cli._build_batch_config(a, None)
        assert b.checksum_check is False and b.require_sidecars is True and b.sidecar_extension == ".sha256"

    def test_checking_is_on_by_default(self):
        from acr import cli
        a = cli.build_arg_parser().parse_args(["accessioned-doc", "in"])
        b = cli._build_batch_config(a, None)
        assert b.checksum_check is True and b.require_sidecars is False and b.sidecar_extension == ".md5"

    def test_checksum_tools_is_a_required_tool_for_the_checksum_layer(self):
        from acr import deps
        assert deps.tools_needed_for_layers(["checksum_sidecars"]) == {"checksum-tools"}

    def test_install_hint_points_at_the_lab_repo(self):
        from acr import deps
        assert "Stanford-Media-Preservation-Lab/checksum-tools" in deps._install_hint("checksum-tools")

    def test_version_is_read_from_its_output(self):
        from acr import preflight
        assert preflight.parse_version("checksum-tools", "checksum-tools 2.0.0") == "2.0.0"

    def test_check_tools_lists_checksum_tools(self):
        from acr import preflight
        assert "checksum-tools" in preflight.VERSION_COMMANDS
