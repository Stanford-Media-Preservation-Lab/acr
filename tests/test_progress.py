"""Progress display: which file is running, for how long, after which check."""

import time
from pathlib import Path

from acr import batch
from acr.report import schema
from acr.report.schema import CheckResult, FileReport


class TestFormatRunning:
    def test_empty_when_nothing_is_running(self):
        assert batch.format_running([]) == ""

    def test_name_clock_and_last_check(self):
        assert batch.format_running([("a.mkv", 754, "mediaconch_policy")]) == "a.mkv 12:34 (after mediaconch_policy)"

    def test_hours_are_shown_when_needed(self):
        assert batch.format_running([("a.mkv", 3725, "-")]) == "a.mkv 1:02:05"

    def test_extra_files_are_counted_not_listed(self):
        r = [("a", 5, "-"), ("b", 4, "-"), ("c", 3, "-"), ("d", 2, "-")]
        assert batch.format_running(r) == "a 0:05; b 0:04; +2 more"


class TestStatusFiles:
    def test_reads_what_the_worker_wrote(self, tmp_path):
        batch._write_status(tmp_path / "1.status", "a.mkv", time.time() - 90, "ffprobe_probe")
        ((name, secs, last),) = batch.read_running(tmp_path)
        assert name == "a.mkv" and 89 < secs < 95 and last == "ffprobe_probe"

    def test_a_half_written_or_missing_file_is_ignored(self, tmp_path):
        (tmp_path / "2.status").write_text("garbage")
        assert batch.read_running(tmp_path) == []
        assert batch.read_running(tmp_path / "nope") == []

    def test_longest_running_first(self, tmp_path):
        batch._write_status(tmp_path / "1.status", "new", time.time() - 5, "-")
        batch._write_status(tmp_path / "2.status", "old", time.time() - 500, "-")
        assert [r[0] for r in batch.read_running(tmp_path)] == ["old", "new"]


class TestWorkerReportsProgress:
    def test_status_follows_the_checks_and_is_removed_at_the_end(self, tmp_path):
        seen = []

        def worker(path, cfg):
            r = FileReport(path=path, mode="accessioned_doc")
            r.add(CheckResult("checksum_sidecar", "PASS", "ok"))
            seen.append(batch.read_running(tmp_path)[0][2])
            r.add(CheckResult("ffprobe_probe", "PASS", "ok"))
            seen.append(batch.read_running(tmp_path)[0][2])
            return r

        rep = batch._run_worker_safe(worker, Path("a.mkv"), "accessioned_doc", object(), str(tmp_path))
        assert seen == ["checksum_sidecar", "ffprobe_probe"]
        assert list(tmp_path.glob("*.status")) == [] and schema.progress_callback is None
        assert rep.file_status in ("CLEAN", "PASS")

    def test_status_is_removed_even_when_the_worker_crashes(self, tmp_path):
        def boom(path, cfg):
            raise RuntimeError("x")
        rep = batch._run_worker_safe(boom, Path("a.mkv"), "accessioned_doc", object(), str(tmp_path))
        assert rep.overall_status == "TOOL_FAILURE" and list(tmp_path.glob("*.status")) == []

    def test_a_failing_callback_never_changes_a_result(self):
        schema.progress_callback = lambda name: 1 / 0
        try:
            r = FileReport(path=Path("a.mkv"), mode="accessioned_doc")
            r.add(CheckResult("x", "PASS", "ok"))
            assert len(r.checks) == 1
        finally:
            schema.progress_callback = None

    def test_without_a_status_dir_nothing_is_written(self):
        def worker(path, cfg):
            return FileReport(path=path, mode="accessioned_doc")
        batch._run_worker_safe(worker, Path("a.mkv"), "accessioned_doc", object())
        assert schema.progress_callback is None


class TestFileChangedWhileExamined:
    def test_vanished_file_becomes_tool_failure(self, tmp_path):
        from acr.batch import _run_worker_safe
        from acr.report.schema import FileReport
        f = tmp_path / "x.mkv"
        f.write_bytes(b"x" * 10)

        def worker(path, cfg):
            path.unlink()  # the drive goes away mid-examination
            return FileReport(path=path, mode="vendor_qc", overall_status="FAIL")

        r = _run_worker_safe(worker, f, "vendor_qc", None)
        assert r.overall_status == "TOOL_FAILURE"
        assert "no longer readable" in r.error

    def test_changed_file_becomes_tool_failure(self, tmp_path):
        from acr.batch import _run_worker_safe
        from acr.report.schema import FileReport
        f = tmp_path / "x.mkv"
        f.write_bytes(b"x" * 10)

        def worker(path, cfg):
            path.write_bytes(b"y" * 20)
            return FileReport(path=path, mode="vendor_qc", overall_status="PASS")

        r = _run_worker_safe(worker, f, "vendor_qc", None)
        assert r.overall_status == "TOOL_FAILURE" and "changed" in r.error

    def test_untouched_file_keeps_its_report(self, tmp_path):
        from acr.batch import _run_worker_safe
        from acr.report.schema import FileReport
        f = tmp_path / "x.mkv"
        f.write_bytes(b"x" * 10)
        r = _run_worker_safe(lambda p, c: FileReport(path=p, mode="vendor_qc", overall_status="PASS"),
                             f, "vendor_qc", None)
        assert r.overall_status == "PASS"

    def test_file_missing_from_the_start_keeps_the_checks_own_result(self, tmp_path):
        from acr.batch import _run_worker_safe
        from acr.report.schema import FileReport
        f = tmp_path / "gone.mkv"
        r = _run_worker_safe(lambda p, c: FileReport(path=p, mode="vendor_qc", overall_status="FAIL"),
                             f, "vendor_qc", None)
        assert r.overall_status == "FAIL"
