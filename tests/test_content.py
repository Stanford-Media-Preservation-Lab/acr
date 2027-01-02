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
        r = content.check_audio_content([s], "accessioned_doc")[0]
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
        for r in content.check_audio_content([s], "accessioned_doc"):
            json.dumps(r.value)


# Real log lines (ffmpeg 6.1): the -50 dB detector and the per-channel exact-zero detector in one pass.
TWO_DETECTORS_LOG = """\
size=       0kB time=00:00:00.00 bitrate=N/A speed=   0x    [silencedetect @ 0x55ec8ec8e440] silence_start: 3.00012
[silencedetect @ 0x55ec8ec92900] channel: 0 | silence_start: 3.004
[silencedetect @ 0x55ec8ec92900] channel: 1 | silence_start: 3.004
[silencedetect @ 0x55ec8ec8e440] silence_end: 4.9999 | silence_duration: 1.99977
[silencedetect @ 0x55ec8ec92900] channel: 0 | silence_end: 4.996 | silence_duration: 1.992
[silencedetect @ 0x55ec8ec92900] channel: 1 | silence_end: 4.996 | silence_duration: 1.992
[silencedetect @ 0x55ec8ec8e440] silence_start: 7.0001
[silencedetect @ 0x55ec8ec8e440] silence_end: 9.00002 | silence_duration: 1.99992
"""


class TestDigitalSilenceParsing:
    def test_the_two_detectors_are_kept_apart(self):
        assert content.parse_silence(TWO_DETECTORS_LOG, 10) == [(3.00012, 4.9999), (7.0001, 9.00002)]
        assert content.parse_digital_silence(TWO_DETECTORS_LOG, 10) == {1: [(3.004, 4.996)], 2: [(3.004, 4.996)]}

    def test_open_ended_channel_runs_to_the_end(self):
        log = "[silencedetect @ 0x1] channel: 1 | silence_start: 6"
        assert content.parse_digital_silence(log, 10) == {2: [(6.0, 10)]}
        assert content.parse_silence(log, 10) == []


class TestIntervalMath:
    def test_subtract_splits_and_trims(self):
        assert content.subtract([(0, 10)], [(2, 3), (9, 12)]) == [(0, 2), (3, 9)]
        assert content.subtract([(0, 10)], [(0, 10)]) == []
        assert content.subtract([(0, 1)], []) == [(0, 1)]

    def test_all_channels_needs_every_channel_at_the_same_time(self):
        both = {1: [(0, 5)], 2: [(3, 8)]}
        assert content.digital_silence_all_channels(both, 2) == [(3, 5)]
        assert content.digital_silence_all_channels({1: [(0, 5)]}, 2) == []
        assert content.digital_silence_all_channels({1: [(0, 5)], 2: [(4.5, 9)]}, 2) == []  # under 1 s


def _ch(peaks, digital=None, silent=(), duration=60.0):
    s = _s("a0", list(silent), True, duration)
    s["levels"] = {"overall": {"peak_db": -6.0, "rms_db": -20.0},
                   "channels": [{"channel": n, "peak_db": p} for n, p in enumerate(peaks, 1)]}
    s["digital"], s["channels"] = digital or {}, len(peaks)
    return s


def _channel_results(s, mode="accessioned_doc"):
    return [r for r in content.check_audio_content([s], mode) if r.name == "audio_channels"]


class TestAudioChannels:
    def test_dead_channel_in_stereo_is_a_warn_in_both_modes(self):
        for mode in ("accessioned_doc", "vendor_qc"):
            (r,) = _channel_results(_ch([-6.0, None], {2: [(0, 60)]}), mode)
            assert (r.status, r.pattern_id) == ("WARN", "DEAD_AUDIO_CHANNEL")
            assert "channel 2 of 2" in r.detail and r.value == {"dead_channels": [2]}

    def test_ac3_dead_channel_is_not_quite_minus_infinity(self):
        assert _channel_results(_ch([-13.5, -100.87]))[0].pattern_id == "DEAD_AUDIO_CHANNEL"

    def test_converter_noise_on_an_unused_input_is_dead(self):
        assert _channel_results(_ch([-10.4, -84.3]))[0].pattern_id == "DEAD_AUDIO_CHANNEL"  # real capture level

    def test_a_quiet_noise_floor_is_not_dead(self):
        assert [r.status for r in _channel_results(_ch([-6.0, -72.0]))] == ["PASS"]

    def test_one_channel_dropping_to_zero_is_a_warn(self):
        (r,) = _channel_results(_ch([-6.0, -6.0], {1: [(10, 14)]}))
        assert (r.status, r.pattern_id) == ("WARN", "AUDIO_CHANNEL_DROPOUT")
        assert "channel 1 for 4.0 s: 0:10-0:14" in r.detail
        assert r.value == [{"channel": 1, "intervals": [[10, 14]]}]

    def test_gap_in_all_channels_is_listed_as_digital_silence_and_stays_info(self):
        s = _ch([-6.0, -6.0], {1: [(10, 14)], 2: [(10, 14)]}, silent=[(10, 14)])
        rs = content.check_audio_content([s], "accessioned_doc")
        assert [(r.name, r.status) for r in rs] == [("audio_content", "INFO"), ("audio_channels", "PASS")]
        assert "every sample exactly zero: 0:10-0:14" in rs[0].detail
        assert rs[0].value["digital_silence_intervals"] == [[10, 14]]

    def test_quiet_gap_that_is_not_zero_is_not_called_digital(self):
        r = content.check_audio_content([_ch([-6.0, -6.0], silent=[(10, 14)])], "accessioned_doc")[0]
        assert r.status == "INFO" and "digital" not in r.detail
        assert r.value["digital_silence_intervals"] == []

    def test_channel_at_zero_while_the_other_is_only_noise_floor_is_not_a_dropout(self):
        assert _channel_results(_ch([-6.0, -6.0], {1: [(10, 14)]}, silent=[(9, 15)]))[0].status == "PASS"

    def test_only_the_part_under_sound_counts(self):
        (r,) = _channel_results(_ch([-6.0, -6.0], {1: [(10, 20)]}, silent=[(8, 15)]))
        assert r.value == [{"channel": 1, "intervals": [[15, 20]]}]

    def test_surround_is_info_without_a_pattern(self):
        rs = _channel_results(_ch([-6.0, -6.0, None, None, -20.0, -20.0], {1: [(10, 14)]}))
        assert [(r.status, r.pattern_id) for r in rs] == [("INFO", None), ("INFO", None)]
        assert "channels 3, 4 of 6" in rs[0].detail

    def test_mono_and_silent_streams_get_no_channel_result(self):
        assert _channel_results(_ch([-6.0])) == []
        assert _channel_results(_ch([None, None], silent=[(0, 60)])) == []

    def test_layout_change_midway_dead_only_if_dead_in_every_summary(self):
        s = _ch([-6.0, None])
        s["levels"]["channels"] += [{"channel": 1, "peak_db": -6.0}, {"channel": 2, "peak_db": -9.0}]
        assert _channel_results(s)[0].status == "PASS"
