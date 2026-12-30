from pathlib import Path

from acr.report.csv_summary import to_csv_row, write_csv
from acr.report.schema import CheckResult, FileReport, FrameStats, worst
from acr.report.writer import (
    load_json_report,
    report_path_for,
    should_skip_for_resume,
    write_json_report,
)


class TestWorst:
    def test_fail_beats_warn(self):
        assert worst("PASS", "FAIL") == "FAIL"

    def test_tool_failure_beats_fail(self):
        assert worst("FAIL", "TOOL_FAILURE") == "TOOL_FAILURE"

    def test_pass_is_worse_than_skip_and_info_in_ranking_only(self):
        # PASS ranks "worse" than SKIP/INFO in STATUS_ORDER only in the sense
        # that a real check result should win over a non-committal one.
        assert worst("SKIP", "PASS") == "PASS"


class TestFileReportAdd:
    def test_add_updates_overall_status(self):
        report = FileReport(path=Path("f.mov"), mode="accessioned_doc")
        report.add(CheckResult("c1", "PASS", "ok"))
        assert report.overall_status == "PASS"
        report.add(CheckResult("c2", "FAIL", "bad"))
        assert report.overall_status == "FAIL"

    def test_add_tracks_matched_patterns(self):
        report = FileReport(path=Path("f.mov"), mode="accessioned_doc")
        report.add(CheckResult("c1", "WARN", "x", pattern_id="VFR_TAIL_ARTIFACT"))
        assert report.matched_patterns == ["VFR_TAIL_ARTIFACT"]
        report.add(CheckResult("c2", "WARN", "y", pattern_id="VFR_TAIL_ARTIFACT"))
        assert report.matched_patterns == ["VFR_TAIL_ARTIFACT"]  # no duplicates


class TestJsonRoundTrip:
    def test_to_json_dict_and_from_json_dict_round_trip(self, tmp_path):
        report = FileReport(path=Path("f.mov"), mode="vendor_qc", profile_name="v210_quad_ntsc")
        report.file_size = 12345
        report.add(CheckResult("check1", "WARN", "detail", pattern_id="VFR_TAIL_ARTIFACT"))
        report.frame_stats = FrameStats(
            total_frames=100, expected_duration=0.033, anomalous_count=1,
            anomalous_positions=[(99, 0.066)], min_duration=0.033, max_duration=0.066,
            duration_histogram={"0.033000s": 99}, classification="SPIN_DOWN", trim_duration_s=3.267,
        )

        written_path = write_json_report(report, tmp_path)
        assert written_path.exists()

        loaded = load_json_report(tmp_path, Path("f.mov"))
        reconstructed = FileReport.from_json_dict(loaded, Path("f.mov"))

        assert reconstructed.overall_status == "WARN"
        assert reconstructed.matched_patterns == ["VFR_TAIL_ARTIFACT"]
        assert reconstructed.frame_stats.classification == "SPIN_DOWN"
        assert reconstructed.frame_stats.trim_duration_s == 3.267

    def test_report_path_for_uses_stem(self, tmp_path):
        path = report_path_for(tmp_path, Path("/some/dir/example.mov"))
        assert path == tmp_path / "example_qc.json"


class TestShouldSkipForResume:
    def test_no_existing_report_means_do_not_skip(self, tmp_path):
        assert should_skip_for_resume(tmp_path, Path("missing.mov")) is False

    def test_completed_report_means_skip(self, tmp_path):
        report = FileReport(path=Path("done.mov"), mode="accessioned_doc")
        report.add(CheckResult("c", "PASS", "ok"))
        write_json_report(report, tmp_path)
        assert should_skip_for_resume(tmp_path, Path("done.mov")) is True

    def test_tool_failure_report_is_never_skipped(self, tmp_path):
        report = FileReport(path=Path("crashed.mov"), mode="accessioned_doc", overall_status="TOOL_FAILURE")
        write_json_report(report, tmp_path)
        assert should_skip_for_resume(tmp_path, Path("crashed.mov")) is False


class TestCsvSummary:
    def test_to_csv_row_includes_profile_for_vendor_qc(self):
        report = FileReport(path=Path("f.mov"), mode="vendor_qc", profile_name="v210_quad_ntsc")
        row = to_csv_row(report)
        assert row["profile"] == "v210_quad_ntsc"

    def test_to_csv_row_omits_profile_key_for_accessioned_doc(self):
        report = FileReport(path=Path("f.mov"), mode="accessioned_doc")
        row = to_csv_row(report)
        assert "profile" not in row

    def test_write_csv_produces_expected_header(self, tmp_path):
        report = FileReport(path=Path("f.mov"), mode="accessioned_doc")
        report.add(CheckResult("c", "PASS", "ok"))
        csv_path = tmp_path / "summary.csv"
        write_csv([report], csv_path, mode="accessioned_doc")
        content = csv_path.read_text()
        assert "filename" in content.splitlines()[0]
        assert "f.mov" in content


class TestFileStatus:
    """File-level words: FAILED / DOCUMENTED / CLEAN (accessioned-doc), BLOCKING / WARNING / PASS (vendor-qc)."""

    def _report(self, mode, *statuses):
        r = FileReport(path=Path("f.mov"), mode=mode)
        for i, s in enumerate(statuses):
            r.add(CheckResult(f"c{i}", s, "x"))
        return r

    def test_accessioned_doc_words(self):
        assert self._report("accessioned_doc", "PASS", "INFO", "SKIP").file_status == "CLEAN"
        assert self._report("accessioned_doc", "PASS", "WARN").file_status == "DOCUMENTED"
        assert self._report("accessioned_doc", "WARN", "FAIL").file_status == "FAILED"

    def test_vendor_qc_words(self):
        assert self._report("vendor_qc", "PASS").file_status == "PASS"
        assert self._report("vendor_qc", "WARN").file_status == "WARNING"
        assert self._report("vendor_qc", "FAIL", "WARN").file_status == "BLOCKING"

    def test_no_checks_is_clean(self):
        assert FileReport(path=Path("f.mov"), mode="accessioned_doc").file_status == "CLEAN"

    def test_tool_failure_is_outside_the_status_sets(self):
        r = FileReport(path=Path("f.mov"), mode="accessioned_doc", overall_status="TOOL_FAILURE")
        assert r.file_status == "TOOL_FAILURE"

    def test_json_has_file_status_worst_check_and_remediation(self):
        r = self._report("accessioned_doc", "WARN", "FAIL")
        d = r.to_json_dict()
        assert d["file_status"] == "FAILED" and d["worst_check_status"] == "FAIL"
        assert len(d["remediation"]) == 1 and d["remediation"][0].startswith("c1:")

    def test_remediation_uses_the_pattern_text(self):
        r = FileReport(path=Path("f.mov"), mode="accessioned_doc")
        r.add(CheckResult("moov_atom", "FAIL", "No moov atom", pattern_id="MISSING_MOOV_ATOM"))
        assert r.remediation[0].startswith("moov_atom: ") and len(r.remediation[0]) > 30

    def test_clean_and_documented_files_have_no_remediation(self):
        assert self._report("accessioned_doc", "WARN").remediation == []

    def test_round_trip_keeps_worst_check_and_reads_old_reports(self):
        r = self._report("accessioned_doc", "WARN")
        back = FileReport.from_json_dict(r.to_json_dict(), Path("f.mov"))
        assert back.file_status == "DOCUMENTED"
        old = r.to_json_dict(); old.pop("worst_check_status"); old["overall_status"] = "FAIL"
        assert FileReport.from_json_dict(old, Path("f.mov")).file_status == "FAILED"


class TestOriginInReports:
    def test_origin_round_trips_through_json_and_csv(self):
        from acr.report.csv_summary import to_csv_row
        r = FileReport(path=Path("f.mov"), mode="accessioned_doc", origin="project-partner")
        d = r.to_json_dict()
        assert d["origin"] == "project-partner"
        assert FileReport.from_json_dict(d, Path("f.mov")).origin == "project-partner"
        assert to_csv_row(r)["origin"] == "project-partner"

    def test_worker_stamps_origin_even_on_tool_failure(self, tmp_path):
        from acr.batch import _run_worker_safe
        from acr.config import AccessionedDocConfig, BatchConfig

        def boom(path, cfg):
            raise RuntimeError("x")
        batch = BatchConfig(input_path=tmp_path, extensions=None, report_dir=tmp_path / "r",
                            csv_path=tmp_path / "s.csv", log_file=tmp_path / "l.log", origin="donor")
        rep = _run_worker_safe(boom, tmp_path / "f.mov", "accessioned_doc", AccessionedDocConfig(batch=batch))
        assert rep.file_status == "TOOL_FAILURE" and rep.origin == "donor"


class TestHumanSize:
    def test_units_and_rounding(self):
        from acr.report.schema import human_size
        assert human_size(0) == "0 bytes" and human_size(999) == "0.00 KB".replace("0.00 KB", "999 bytes")
        assert human_size(1000) == "1.00 KB"
        assert human_size(12_345_678) == "12.35 MB"
        assert human_size(403_752_239) == "403.75 MB"
        assert human_size(94_000_000_000) == "94.00 GB"
        assert human_size(2_500_000_000_000) == "2.50 TB"

    def test_json_and_csv_carry_both_bytes_and_human(self, tmp_path):
        import csv
        from acr.report.csv_summary import write_csv
        from acr.report.schema import FileReport
        r = FileReport(path=tmp_path / "a.mkv", mode="vendor_qc", file_size=403_752_239)
        d = r.to_json_dict()
        assert d["file_size"] == 403_752_239 and d["file_size_human"] == "403.75 MB"
        out = tmp_path / "s.csv"
        write_csv([r], out, "vendor_qc")
        row = next(csv.DictReader(open(out)))
        assert row["file_size_bytes"] == "403752239" and row["file_size_human"] == "403.75 MB"

    def test_old_reports_without_the_field_still_load(self, tmp_path):
        from acr.report.schema import FileReport
        r = FileReport.from_json_dict({"file_size": 5, "checks": []}, tmp_path / "a.mkv")
        assert r.file_size == 5


class TestSameNameFiles:
    """Two files with one name (camera cards, discs) must never share a report."""

    def _write(self, report_dir, path, status="PASS"):
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"x" * 10)
        r = FileReport(path=path, mode="accessioned_doc", file_size=path.stat().st_size)
        r.add(CheckResult("c", status, "x"))
        return write_json_report(r, report_dir), r

    def test_each_file_keeps_its_own_report(self, tmp_path):
        out, a, b, c = (tmp_path / "reports", tmp_path / "card1/C0001.mov", tmp_path / "card2/C0001.mov",
                        tmp_path / "card1/C0001.mp4")
        names = {self._write(out, p, s)[0].name for p, s in ((a, "FAIL"), (b, "PASS"), (c, "WARN"))}
        assert len(names) == 3 and "C0001_qc.json" in names
        assert [load_json_report(out, p)["file_status"] for p in (a, b, c)] == ["FAILED", "CLEAN", "DOCUMENTED"]
        assert all(should_skip_for_resume(out, p) for p in (a, b, c))

    def test_unexamined_file_is_not_skipped_because_a_namesake_was_done(self, tmp_path):
        out = tmp_path / "reports"
        self._write(out, tmp_path / "card1/C0001.mov")
        assert should_skip_for_resume(out, tmp_path / "card2/C0001.mov") is False
        assert load_json_report(out, tmp_path / "card2/C0001.mov") is None

    def test_rewriting_a_report_does_not_make_a_second_one(self, tmp_path):
        out, a, b = tmp_path / "reports", tmp_path / "1/x.mov", tmp_path / "2/x.mov"
        for p in (a, b, b, a):
            self._write(out, p)
        assert len(list(out.iterdir())) == 2

    def test_own_report_is_still_found_after_the_namesakes_is_deleted(self, tmp_path):
        out, a, b = tmp_path / "reports", tmp_path / "1/x.mov", tmp_path / "2/x.mov"
        self._write(out, a)
        self._write(out, b)
        (out / "x_qc.json").unlink()
        assert should_skip_for_resume(out, b) is True

    def test_different_size_at_the_same_path_is_examined_again(self, tmp_path):
        out, a = tmp_path / "reports", tmp_path / "disc/VTS_01.VOB"
        self._write(out, a)
        a.write_bytes(b"y" * 11)
        assert should_skip_for_resume(out, a) is False

    def test_relative_and_absolute_paths_are_the_same_file(self, tmp_path, monkeypatch):
        out = tmp_path / "reports"
        monkeypatch.chdir(tmp_path)
        self._write(out, Path("card1/C0001.mov"))
        assert should_skip_for_resume(out, tmp_path / "card1/C0001.mov") is True

    def test_csv_says_which_file_and_which_report(self, tmp_path):
        written, r = self._write(tmp_path / "reports", tmp_path / "card1/C0001.mov")
        row = to_csv_row(r)
        assert row["file_path"].endswith("card1/C0001.mov") and row["report_file"] == written.name
