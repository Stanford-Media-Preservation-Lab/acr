"""Inventory: kinds of files, the table cutoff, unreadable files, the CSV."""

import csv
from pathlib import Path

from acr import inventory as inv

MOV = {"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "55.523"},
       "streams": [{"codec_type": "video", "codec_name": "v210", "width": 720, "height": 486,
                    "avg_frame_rate": "30000/1001"},
                   {"codec_type": "audio", "codec_name": "pcm_s24le", "channels": 2, "sample_rate": "48000"}]}
MKV = {"format": {"format_name": "matroska,webm", "duration": "1422.381"},
       "streams": [{"codec_type": "video", "codec_name": "ffv1", "width": 720, "height": 486,
                    "avg_frame_rate": "30000/1001"},
                   {"codec_type": "audio", "codec_name": "pcm_s24le", "channels": 2, "sample_rate": "48000"}]}
AUDIO_ONLY = {"format": {"format_name": "wav", "duration": "10"},
              "streams": [{"codec_type": "audio", "codec_name": "pcm_s16le", "channels": 1, "sample_rate": "44100"}]}


def row(name, probe=MOV, size=1_100_000_000):
    return inv.row_from_probe(Path(name), size, probe)


class TestRowFromProbe:
    def test_video_and_audio_attributes(self):
        r = row("a.mov")
        assert (r.container, r.video_codec, r.width, r.height, r.frame_rate) == ("QuickTime/MP4", "v210", 720, 486, "29.97")
        assert (r.audio_codec, r.audio_channels, r.audio_sample_rate) == ("pcm_s24le", 2, 48000)
        assert inv.video_label(r) == "v210 720x486 29.97" and inv.audio_label(r) == "pcm_s24le 2ch 48k"

    def test_matroska_and_audio_only(self):
        assert row("a.mkv", MKV).container == "Matroska"
        assert row("a.wav", AUDIO_ONLY).container == "WAV"
        r = row("a.wav", AUDIO_ONLY)
        assert r.video_streams == 0 and inv.video_label(r) == "no video"

    def test_attached_cover_art_is_not_a_video_stream(self):
        p = {"format": {"format_name": "mp3"}, "streams": [
            {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            {"codec_type": "audio", "codec_name": "mp3", "channels": 2, "sample_rate": "44100"}]}
        assert row("a.mp3", p).video_streams == 0

    def test_fps_is_trimmed(self):
        assert inv._fps({"avg_frame_rate": "25/1"}) == "25"
        assert inv._fps({"avg_frame_rate": "24000/1001"}) == "23.976"
        assert inv._fps({"avg_frame_rate": "0/0", "r_frame_rate": "30/1"}) == "30"


class TestDuration:
    def test_formats(self):
        assert inv.human_duration(55.5) == "00:56" and inv.human_duration(3725) == "1:02:05"
        assert inv.human_duration(None) == ""


class TestKinds:
    def test_groups_count_size_and_time_biggest_first(self):
        rows = [row("a.mov"), row("b.mov"), row("c.mkv", MKV), row("d.wav", AUDIO_ONLY, 1000)]
        g = inv.group_kinds(rows)
        assert [x["count"] for x in g] == [2, 1, 1]
        assert g[0]["container"] == "QuickTime/MP4" and g[0]["bytes"] == 2_200_000_000

    def test_unreadable_files_are_not_in_a_kind(self):
        bad = inv.InventoryRow(path=Path("x.doc"), readable=False)
        assert inv.group_kinds([bad]) == []


class TestTerminalText:
    def test_table_up_to_the_cutoff_and_not_beyond(self):
        small = [row(f"f{i}.mov") for i in range(inv.INVENTORY_TABLE_MAX_FILES)]
        big = [row(f"f{i}.mov") for i in range(inv.INVENTORY_TABLE_MAX_FILES + 1)]
        assert inv.INVENTORY_TABLE_MAX_FILES == 50
        assert "Filename" in inv.format_inventory(small)
        t = inv.format_inventory(big)
        assert "Filename" not in t and "KINDS OF FILES:" in t and "51 total" in t

    def test_kinds_summary_is_always_there(self):
        t = inv.format_inventory([row("a.mov")], Path("/r/inventory.csv"))
        assert "KINDS OF FILES:" in t and "1 file " in t and "QuickTime/MP4 / v210 720x486 29.97 fps / pcm_s24le 2ch 48 kHz" in t
        assert "1.10 GB" in t and "inventory.csv" in t

    def test_unreadable_files_are_named(self):
        rows = [row("a.mov"), inv.InventoryRow(path=Path("notes.doc"), readable=False)]
        t = inv.format_inventory(rows)
        assert "could not be read by ffprobe" in t and "notes.doc" in t

    def test_long_unreadable_list_is_shortened(self):
        rows = [inv.InventoryRow(path=Path(f"x{i}.bin"), readable=False) for i in range(25)]
        assert "and 15 more" in inv.format_inventory(rows)


class TestScan:
    def test_unreadable_file_becomes_a_row_not_an_error(self, monkeypatch, tmp_path):
        f = tmp_path / "x.doc"
        f.write_text("hello")

        def boom(p):
            raise RuntimeError("ffprobe exited 1: Invalid data found")
        monkeypatch.setattr(inv.ffprobe, "probe_file", boom)
        r = inv.scan_file(f)
        assert not r.readable and r.size_bytes == 5 and "Invalid data" in r.note

    def test_no_streams_is_unreadable(self, monkeypatch, tmp_path):
        f = tmp_path / "x.bin"
        f.write_bytes(b"1234")
        monkeypatch.setattr(inv.ffprobe, "probe_file", lambda p: ({"format": {}, "streams": []}, ""))
        assert not inv.scan_file(f).readable

    def test_order_is_kept_with_many_threads(self, monkeypatch, tmp_path):
        files = []
        for i in range(40):
            f = tmp_path / f"f{i:02d}.mov"
            f.write_bytes(b"x")
            files.append(f)
        monkeypatch.setattr(inv.ffprobe, "probe_file", lambda p: (MOV, ""))
        assert [r.path for r in inv.scan_files(files)] == files
        assert [r.path for r in inv.scan_files(files, workers=1)] == files

    def test_empty_list(self):
        assert inv.scan_files([]) == []


class TestCsv:
    def test_columns_and_values(self, tmp_path):
        out = tmp_path / "inventory.csv"
        inv.write_inventory_csv([row("a.mov"), inv.InventoryRow(path=Path("b.doc"), readable=False, note="bad")], out)
        rows = list(csv.DictReader(out.open()))
        assert rows[0]["readable"] == "yes" and rows[0]["size_bytes"] == "1100000000"
        assert rows[0]["size_human"] == "1.10 GB" and rows[0]["duration"] == "00:56" and rows[0]["video_codec"] == "v210"
        assert rows[1]["readable"] == "no" and rows[1]["note"] == "bad"


class TestFlag:
    def test_on_by_default_and_can_be_skipped(self):
        from acr import cli
        p = cli.build_arg_parser()
        assert cli._build_batch_config(p.parse_args(["accessioned-doc", "in"]), None).inventory is True
        assert cli._build_batch_config(p.parse_args(["accessioned-doc", "in", "--no-inventory"]), None).inventory is False


class TestLayout:
    def test_rule_lines_are_as_wide_as_the_widest_line_not_the_whole_table(self):
        t = inv.format_inventory([row(f"f{i}.mov") for i in range(5)], Path("/r/inventory.csv"))
        rules = [ln for ln in t.splitlines() if ln and (set(ln) <= {"="} or set(ln) <= {"-"})]
        widest = max(len(ln) for ln in t.splitlines() if ln not in rules)  # blank lines count as 0
        assert len(set(len(r) for r in rules)) == 1 and len(rules[0]) == max(70, widest) < 140

    def test_a_multi_line_ffprobe_message_becomes_one_line_note(self, monkeypatch, tmp_path):
        f = tmp_path / "x.mov"
        f.write_bytes(b"1234")

        def boom(p):
            raise RuntimeError("line one\nline two   spaced")
        monkeypatch.setattr(inv.ffprobe, "probe_file", boom)
        assert inv.scan_file(f).note == "line one line two spaced"


class TestScanTime:
    def test_formats(self):
        from acr.inventory import format_scan_time
        assert format_scan_time(0.42) == "0.4 s"
        assert format_scan_time(4.2) == "4 s"
        assert format_scan_time(65) == "1 min 05 s"
        assert format_scan_time(600) == "10 min 00 s"


class TestConfirmExamination:
    import logging as _l
    log = _l.getLogger("t")

    def _ask(self, answers, **kw):
        from acr.cli import confirm_examination
        it = iter(answers)
        return confirm_examination(5, False, self.log, input_fn=lambda _p: next(it), is_tty=True, **kw)

    def test_yes_and_no(self):
        assert self._ask(["y"]) is True
        assert self._ask(["YES "]) is True
        assert self._ask(["n"]) is False
        assert self._ask(["No"]) is False

    def test_blank_or_other_asks_again(self):
        assert self._ask(["", "maybe", "y"]) is True
        assert self._ask(["", "n"]) is False

    def test_eof_and_ctrl_c_mean_no(self):
        from acr.cli import confirm_examination
        def eof(_p): raise EOFError
        def intr(_p): raise KeyboardInterrupt
        assert confirm_examination(5, False, self.log, input_fn=eof, is_tty=True) is False
        assert confirm_examination(5, False, self.log, input_fn=intr, is_tty=True) is False

    def test_yes_flag_never_asks(self):
        from acr.cli import confirm_examination
        def boom(_p): raise AssertionError("asked")
        assert confirm_examination(5, True, self.log, input_fn=boom, is_tty=True) is True

    def test_no_terminal_never_asks(self):
        from acr.cli import confirm_examination
        def boom(_p): raise AssertionError("asked")
        assert confirm_examination(5, False, self.log, input_fn=boom, is_tty=False) is True


class TestExclude:
    def _tree(self, tmp_path):
        for n in ("a_pm.mkv", "big_hd_pm.mkv", "b_pm.mkv", "sub/c_hd_pm.mkv"):
            p = tmp_path / n
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(b"x")
        (tmp_path / "big_hd_pm.mkv.md5").write_text("0" * 32)
        return tmp_path

    def test_exact_name_is_set_aside_with_reason(self, tmp_path):
        from acr.intake import discover, REASON_EXCLUDED
        d = discover(self._tree(tmp_path), [".mkv"], exclude=["big_hd_pm.mkv"])
        assert sorted(p.name for p in d.files) == ["a_pm.mkv", "b_pm.mkv", "c_hd_pm.mkv"]
        assert (tmp_path / "big_hd_pm.mkv", REASON_EXCLUDED) in d.not_examined
        assert d.unmatched_excludes == []

    def test_wildcard_and_relative_path(self, tmp_path):
        from acr.intake import discover
        d = discover(self._tree(tmp_path), [".mkv"], exclude=["*_hd_pm.mkv"])
        assert sorted(p.name for p in d.files) == ["a_pm.mkv", "b_pm.mkv"]
        d = discover(tmp_path, [".mkv"], exclude=["sub/c_hd_pm.mkv"])
        assert "c_hd_pm.mkv" not in [p.name for p in d.files]

    def test_typo_is_reported(self, tmp_path):
        from acr.intake import discover
        d = discover(self._tree(tmp_path), [".mkv"], exclude=["nope.mkv", "a_pm.mkv"])
        assert d.unmatched_excludes == ["nope.mkv"]
        assert "a_pm.mkv" not in [p.name for p in d.files]

    def test_sidecar_of_excluded_file_is_still_just_a_sidecar(self, tmp_path):
        from acr.intake import discover, REASON_SIDECAR
        d = discover(self._tree(tmp_path), [".mkv"], exclude=["big_hd_pm.mkv"])
        assert any(why.startswith(REASON_SIDECAR) for p, why in d.not_examined if p.name.endswith(".md5"))

    def test_single_file_input_can_be_excluded(self, tmp_path):
        from acr.intake import discover
        f = tmp_path / "x.mkv"; f.write_bytes(b"x")
        d = discover(f, [".mkv"], exclude=["x.mkv"])
        assert d.files == [] and len(d.not_examined) == 1


class TestSummaryBreakdown:
    def _report(self, status_checks):
        from acr.report.schema import FileReport, CheckResult
        r = FileReport(path=Path("x.mp4"), mode="accessioned_doc", overall_status="PASS")
        for name, st, pat in status_checks:
            r.add(CheckResult(name, st, "d", pattern_id=pat))
        return r

    def test_only_missing_sidecar(self):
        from acr.cli import only_missing_sidecar
        r = self._report([("checksum_sidecar", "FAIL", "CHECKSUM_SIDECAR_MISSING"),
                          ("extension_format_match", "WARN", "EXTENSION_FORMAT_MISMATCH")])
        assert only_missing_sidecar(r) is True

    def test_other_failure_alongside_is_not_counted(self):
        from acr.cli import only_missing_sidecar
        r = self._report([("checksum_sidecar", "FAIL", "CHECKSUM_SIDECAR_MISSING"),
                          ("essence_null_pass_strict", "FAIL", None)])
        assert only_missing_sidecar(r) is False

    def test_mismatch_is_not_missing(self):
        from acr.cli import only_missing_sidecar
        r = self._report([("checksum_sidecar", "FAIL", "CHECKSUM_MISMATCH")])
        assert only_missing_sidecar(r) is False

    def test_clean_file_is_not_counted(self):
        from acr.cli import only_missing_sidecar
        assert only_missing_sidecar(self._report([("x", "PASS", None)])) is False

    def test_summary_line(self, caplog):
        import logging
        from acr.cli import _summarize
        a = self._report([("checksum_sidecar", "FAIL", "CHECKSUM_SIDECAR_MISSING")])
        b = self._report([("essence_null_pass_strict", "FAIL", None)])
        log = logging.getLogger("sumtest")
        with caplog.at_level(logging.INFO, logger="sumtest"):
            _summarize([a, b], log, Path("s.csv"))
        text = "\n".join(caplog.messages)
        assert "FAILED      : 2  (1 only because no checksum sidecar was present)" in text
