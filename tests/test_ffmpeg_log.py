"""ffmpeg log summarizing: real errors first, counted, addresses and benign notes removed."""

from acr.analysis.ffmpeg_log import format_summary, summarize_log

R08_LIKE = (
    "[aist#0:1/pcm_s16le @ 0x7ceec20300] Guessed Channel Layout: stereo\n"
    + "".join(f"[prores @ 0x7cef0a{n:04x}] invalid frame header\n" for n in range(500))
)

R06_LIKE = (
    "[aist#0:1/pcm_s16le @ 0x7b3d034480] Guessed Channel Layout: stereo\n"
    "[h264 @ 0x7b3cc99500] reference count 1 overflow\n"
    "    Last message repeated 7 times\n"
    "[h264 @ 0x7b3cc99500] illegal reordering_of_pic_nums_idc 32\n"
    "[h264 @ 0x7b3cc99500] reference count 1 overflow\n"
    "[h264 @ 0x7b3cda8700] reference count overflow\n"
)


class TestSummarize:
    def test_benign_line_alone_is_no_problem(self):
        s = summarize_log("[aist#0:1/pcm_s16le @ 0x7ceec20300] Guessed Channel Layout: stereo\n")
        assert not s.has_problems and s.benign == 1
        assert format_summary(s) == "no decoder messages"

    def test_empty(self):
        assert not summarize_log("").has_problems

    def test_addresses_are_ignored_when_grouping(self):
        s = summarize_log(R08_LIKE)
        assert s.total == 500 and s.distinct == 1
        assert s.top == [("prores: invalid frame header", 500)]

    def test_benign_line_is_not_shown_first(self):
        text = format_summary(summarize_log(R08_LIKE))
        assert text.startswith("500 message(s), 1 distinct: prores: invalid frame header (x500)")
        assert "Guessed" not in text

    def test_last_message_repeated_adds_to_previous_message(self):
        s = summarize_log(R06_LIKE)
        counts = dict(s.top)
        assert counts["h264: reference count 1 overflow"] == 1 + 7 + 1
        assert s.distinct == 3 and s.total == 9 + 1 + 1

    def test_most_frequent_first(self):
        s = summarize_log(R06_LIKE)
        assert s.top[0][0] == "h264: reference count 1 overflow"

    def test_message_without_component_prefix(self):
        s = summarize_log("Invalid data found when processing input\n")
        assert s.top == [("Invalid data found when processing input", 1)]

    def test_more_kinds_are_counted(self):
        text = "".join(f"[x @ 0x1] problem {i}\n" for i in range(10))
        out = format_summary(summarize_log(text, top_n=3))
        assert "10 distinct" in out and "and 7 more kind(s)" in out

    def test_long_output_is_truncated(self):
        text = "".join(f"[x @ 0x1] {'long ' * 30} {i}\n" for i in range(10))
        assert len(format_summary(summarize_log(text, top_n=10), max_len=200)) <= 200


class TestNestedPrefixes:
    LOG = (
        "[vist#0:0/prores @ 0x7591064500] [dec:prores @ 0x7591064501] Error submitting packet to decoder: Invalid data found\n"
        "[vist#0:0/prores @ 0x7591064500] [dec:prores @ 0x7591064999] Error submitting packet to decoder: Invalid data found\n"
        "[prores @ 0x1] invalid frame header\n"
        "[vist#0:0/prores @ 0x7591064500] [dec:prores @ 0x7591064500] Task finished with error code: -1094995529 (Invalid data found when processing input)\n"
    )

    def test_inner_addresses_do_not_split_identical_messages(self):
        s = summarize_log(self.LOG)
        assert s.distinct == 3
        assert dict(s.top)["prores: Error submitting packet to decoder: Invalid data found"] == 2

    def test_no_hex_addresses_remain_in_summary(self):
        assert "0x" not in format_summary(summarize_log(self.LOG))


class TestFfv1Crc:
    LOG = ("[aist#0:1/pcm_s24le @ 0x55dd706ae440] Guessed Channel Layout: stereo\n"
           "[ffv1 @ 0x55dd706ae080] slice CRC mismatch E56D006A!at 6.000000 seconds\n"
           "    Last message repeated 2 times\n"
           "[ffv1 @ 0x55dd706ae080] slice CRC mismatch 11AA006A!at 7.500000 seconds\n")

    def test_counts_repeats_and_collects_times(self):
        from acr.analysis.ffmpeg_log import ffv1_crc_errors
        assert ffv1_crc_errors(self.LOG) == (4, [6.0, 7.5])

    def test_other_messages_are_not_crc_errors(self):
        from acr.analysis.ffmpeg_log import ffv1_crc_errors
        assert ffv1_crc_errors("[h264 @ 0x1] no frame!\n    Last message repeated 9 times") == (0, [])

    def test_it_fails_the_file_although_ffmpeg_exits_0(self, monkeypatch):
        from pathlib import Path
        from acr.tools import ffmpeg_null
        monkeypatch.setattr(ffmpeg_null, "run_null_pass", lambda *a, **k: (True, self.LOG))
        rs = {r.name: r for r in ffmpeg_null.run_essence_checks(Path("x.mkv"))}
        assert rs["ffv1_slice_crc"].status == "FAIL" and "4 FFV1 slice(s)" in rs["ffv1_slice_crc"].detail
        assert rs["essence_null_pass_strict"].status == "PASS"
