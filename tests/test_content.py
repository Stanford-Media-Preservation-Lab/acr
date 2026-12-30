"""Black/silence parsing and interpretation (pure functions; ffmpeg itself is not run here)."""

from acr.analysis import content


SILENCE_LOG = """\
[silencedetect @ 0x1] silence_start: 0
[silencedetect @ 0x1] silence_end: 2.99921 | silence_duration: 2.99921
[silencedetect @ 0x1] silence_start: 6.5
"""
BLACK_LOG = """\
[blackdetect @ 0x2] black_start:0 black_end:3 black_duration:3
[blackdetect @ 0x2] black_start:57.2 black_end:60 black_duration:2.8
"""


class TestParsing:
    def test_silence_with_open_ended_tail_runs_to_the_end(self):
        iv = content.parse_silence(SILENCE_LOG, total=10.0)
        assert iv == [(0.0, 2.99921), (6.5, 10.0)]

    def test_open_ended_silence_without_a_total_is_dropped_not_guessed(self):
        assert content.parse_silence(SILENCE_LOG) == [(0.0, 2.99921)]

    def test_negative_start_is_clamped_to_zero(self):
        iv = content.parse_silence("silence_start: -0.0213\nsilence_end: 4 | silence_duration: 4.02", 10)
        assert iv == [(0.0, 4.0)]

    def test_black_intervals(self):
        assert content.parse_black(BLACK_LOG) == [(0.0, 3.0), (57.2, 60.0)]

    def test_negative_black_start_is_kept_and_clamped(self):
        # Real log from an MPEG-2 file: black from just before 0 to the end
        log = "[blackdetect @ 0x7afb04fdb0] black_start:-0.0667333 black_end:351.718033 black_duration:351.784767"
        assert content.parse_black(log) == [(0.0, 351.718033)]

    def test_other_log_lines_are_ignored(self):
        assert content.parse_black("Stream #0:0: Video: h264\nframe= 1") == []
        assert content.parse_silence("Stream #0:1: Audio: aac", 10) == []


class TestCoverage:
    def test_overlaps_are_counted_once(self):
        assert content.coverage([(0, 6), (4, 10)], 10) == 1.0

    def test_partial(self):
        assert abs(content.coverage([(0, 3)], 10) - 0.3) < 1e-9

    def test_zero_total(self):
        assert content.coverage([(0, 3)], 0) == 0.0


class TestClock:
    def test_rounds_to_tenths_without_a_spurious_fraction(self):
        assert content._clock(2.99921) == "0:03"
        assert content._clock(3.0) == "0:03"
        assert content._clock(62.3) == "1:02.3"
        assert content._clock(3725) == "1:02:05"


class TestVideoContent:
    def test_all_black_is_a_warn_with_pattern(self):
        (r,) = content.check_video_content([(0, 10)], 10, "accessioned_doc")
        assert r.status == "WARN" and r.pattern_id == "VIDEO_ALL_BLACK"

    def test_black_leader_is_info_and_leaves_the_file_alone(self):
        (r,) = content.check_video_content([(0, 3)], 10, "vendor_qc")
        assert r.status == "INFO" and "(leader)" in r.detail and r.pattern_id is None

    def test_no_black_passes(self):
        assert content.check_video_content([], 10, "accessioned_doc")[0].status == "PASS"

    def test_unknown_duration_is_a_warn_not_a_pass(self):
        assert content.check_video_content([], 0, "accessioned_doc")[0].status == "WARN"

    def test_almost_all_black_counts_as_all_black(self):
        (r,) = content.check_video_content([(0.0, 9.95)], 10, "accessioned_doc")
        assert r.pattern_id == "VIDEO_ALL_BLACK"


def _s(label, iv, default=False, duration=10.0):
    return {"label": label, "default": default, "duration": duration, "intervals": iv}


class TestAudioContent:
    def test_single_silent_stream_is_a_warn(self):
        rs = content.check_audio_content([_s("a0", [(0, 10)], True)], "accessioned_doc")
        assert [(r.status, r.pattern_id) for r in rs] == [("WARN", "AUDIO_ALL_SILENT")]

    def test_silent_leader_and_tail_are_info_only(self):
        rs = content.check_audio_content([_s("a0", [(0, 3), (9, 10)], True)], "vendor_qc")
        assert [r.status for r in rs] == ["INFO"]
        assert "(leader)" in rs[0].detail and "(tail)" in rs[0].detail

    def test_silent_default_with_a_program_track_is_flagged_once(self):
        rs = content.check_audio_content(
            [_s("a0", [(0, 10)], default=True), _s("a1", [], default=False)], "accessioned_doc")
        warns = [r for r in rs if r.status == "WARN"]
        assert len(warns) == 1 and warns[0].pattern_id == "DEFAULT_AUDIO_SILENT"
        assert any(r.status == "INFO" for r in rs)  # the silent stream itself is noted, not a second warn

    def test_silent_non_default_track_is_not_a_warn(self):
        rs = content.check_audio_content(
            [_s("a0", [], default=True), _s("a1", [(0, 10)], default=False)], "accessioned_doc")
        assert not [r for r in rs if r.status == "WARN"]

    def test_first_stream_is_the_default_when_none_is_flagged(self):
        rs = content.check_audio_content([_s("a0", [(0, 10)]), _s("a1", [])], "accessioned_doc")
        assert any(r.pattern_id == "DEFAULT_AUDIO_SILENT" for r in rs)

    def test_two_silent_streams_are_all_silent_not_a_default_problem(self):
        rs = content.check_audio_content([_s("a0", [(0, 10)], True), _s("a1", [(0, 10)])], "accessioned_doc")
        assert {r.pattern_id for r in rs} == {"AUDIO_ALL_SILENT"}

    def test_unknown_duration_is_a_warn(self):
        rs = content.check_audio_content([_s("a0", [], True, duration=0)], "accessioned_doc")
        assert rs[0].status == "WARN"


class TestDecodedDuration:
    def test_last_progress_time_wins(self):
        log = "frame=  100 fps=0.0 time=00:00:03.33 bitrate=N/A\rframe=  300 time=00:00:10.00 speed=30x\n"
        assert content.parse_decoded_duration(log) == 10.0

    def test_hours_and_none(self):
        assert content.parse_decoded_duration("time=01:02:03.50") == 3723.5
        assert content.parse_decoded_duration("no progress here") is None
        assert content.parse_decoded_duration("time=00:00:00.00") is None


ASTATS_LOG = """\
[Parsed_astats_1 @ 0x1] Channel: 1
[Parsed_astats_1 @ 0x1] Peak level dB: -17.725184
[Parsed_astats_1 @ 0x1] RMS level dB: -23.169017
[Parsed_astats_1 @ 0x1] RMS peak dB: -21.068889
[Parsed_astats_1 @ 0x1] RMS trough dB: -inf
[Parsed_astats_1 @ 0x1] Channel: 2
[Parsed_astats_1 @ 0x1] Peak level dB: -inf
[Parsed_astats_1 @ 0x1] RMS level dB: -inf
[Parsed_astats_1 @ 0x1] Overall
[Parsed_astats_1 @ 0x1] Peak level dB: -17.725184
[Parsed_astats_1 @ 0x1] RMS level dB: -26.1
[Parsed_astats_1 @ 0x1] RMS peak dB: -21.068889
[Parsed_astats_1 @ 0x1] RMS trough dB: -inf
[Parsed_astats_1 @ 0x1] Number of samples: 384000
"""


class TestAstats:
    def test_overall_and_per_channel_levels(self):
        lv = content.parse_astats(ASTATS_LOG)
        assert lv["overall"] == {"peak_db": -17.73, "rms_db": -26.1, "rms_peak_db": -21.07, "rms_trough_db": None}
        assert [c["channel"] for c in lv["channels"]] == [1, 2]
        assert lv["channels"][0]["rms_db"] == -23.17
        assert lv["channels"][1]["peak_db"] is None  # -inf: digital silence on that channel

    def test_no_astats_output_is_empty(self):
        assert content.parse_astats("Stream #0:1: Audio: aac") == {}

    def test_levels_appear_in_the_detail_and_the_json_value(self):
        lv = content.parse_astats(ASTATS_LOG)
        s = _s("a0", [], True)
        s["levels"] = lv
        (r,) = content.check_audio_content([s], "accessioned_doc")
        assert r.status == "PASS" and "peak -17.7 dBFS" in r.detail and "average (RMS) -26.1 dBFS" in r.detail
        assert r.value["overall"]["rms_db"] == -26.1 and r.value["silent_intervals"] == []

    def test_all_silent_stream_reports_no_signal(self):
        s = _s("a0", [(0, 10)], True)
        s["levels"] = {"overall": {"peak_db": None, "rms_db": None}, "channels": []}
        (r,) = content.check_audio_content([s], "accessioned_doc")
        assert r.pattern_id == "AUDIO_ALL_SILENT" and "no signal" in r.detail

    def test_value_is_json_serializable(self):
        import json
        s = _s("a0", [(0, 3)], True)
        s["levels"] = content.parse_astats(ASTATS_LOG)
        (r,) = content.check_audio_content([s], "accessioned_doc")
        json.dumps(r.value)
