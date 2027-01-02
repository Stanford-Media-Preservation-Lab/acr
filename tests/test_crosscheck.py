"""Unit tests for analysis/crosscheck.py.

All functions here are pure — they operate on already-obtained probe/
mediainfo/mediatrace dicts, no subprocess calls — so no mocking is needed.
Real tool integration (tools/*.py) is validated manually.
"""

from pathlib import Path

from acr.analysis.crosscheck import (
    check_av_duration_sync,
    check_container_codec_validity,
    check_cross_tool_duration,
    check_extension_format_match,
    check_frame_count_vs_duration,
    check_moov_atom,
    check_probe_integrity,
    check_stream_inventory,
    run_crosscheck,
)


class TestCheckProbeIntegrity:
    def test_empty_stderr_passes(self):
        results = check_probe_integrity("")
        assert results[0].status == "PASS"

    def test_benign_pattern_demoted_to_info(self):
        results = check_probe_integrity("Unsupported codec with id 0 for input stream 1")
        statuses = {r.name: r.status for r in results}
        assert statuses["probe_integrity_notice"] == "INFO"
        assert statuses["probe_integrity"] == "PASS"

    def test_moov_atom_missing_message_is_fail_with_pattern(self):
        results = check_probe_integrity("moov atom not found")
        assert results[-1].status == "FAIL"
        assert results[-1].pattern_id == "MISSING_MOOV_ATOM"

    def test_unclassified_warning_defaults_to_warn_not_fail(self):
        # A successful probe (returncode 0) that still emitted warning-level
        # stderr should never escalate to FAIL just because the text doesn't
        # literally contain "warning"/"deprecated" — see crosscheck.py's
        # docstring for why (this was a real false-positive found during
        # development against an HEVC .mov with decoder-specific chatter).
        results = check_probe_integrity("[hevc @ 0x0] Unexpected extra rep formats")
        assert results[-1].status == "WARN"


class TestCheckExtensionFormatMatch:
    def test_matching_extension_passes(self):
        result = check_extension_format_match(Path("file.mov"), "mov,mp4,m4a,3gp,3g2,mj2")
        assert result[0].status == "PASS"

    def test_mismatched_extension_warns_with_pattern(self):
        result = check_extension_format_match(Path("file.mp4"), "matroska,webm")
        assert result[0].status == "WARN"
        assert result[0].pattern_id == "EXTENSION_FORMAT_MISMATCH"

    def test_missing_extension_warns_with_pattern(self):
        result = check_extension_format_match(Path("file_no_ext"), "mov,mp4,m4a,3gp,3g2,mj2")
        assert result[0].status == "WARN"
        assert result[0].pattern_id == "EXTENSION_FORMAT_MISMATCH"
        assert "no extension" in result[0].detail.lower()

    def test_missing_format_name_is_skip_not_warn(self):
        result = check_extension_format_match(Path("file.mov"), "")
        assert result[0].status == "SKIP"


class TestCheckContainerCodecValidity:
    def test_recognized_codec_passes(self):
        probe = {"streams": [{"codec_type": "video", "codec_name": "v210", "codec_tag_string": "v210"}]}
        results = check_container_codec_validity(probe)
        assert results[0].status == "PASS"

    def test_unresolved_tag_fails_with_pattern(self):
        probe = {"streams": [{"codec_type": "video", "codec_name": "", "codec_tag_string": "xyz1"}]}
        results = check_container_codec_validity(probe)
        assert results[0].status == "FAIL"
        assert results[0].pattern_id == "CONTAINER_CODEC_MISMATCH"


class TestCheckStreamInventory:
    def test_single_video_single_audio(self):
        probe = {"streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}
        results = check_stream_inventory(probe)
        statuses = {r.name: r.status for r in results}
        assert statuses["stream_video_count"] == "PASS"
        assert statuses["stream_audio_count"] == "PASS"

    def test_no_video_stream_fails(self):
        probe = {"streams": [{"codec_type": "audio"}]}
        results = check_stream_inventory(probe)
        assert [r for r in results if r.name == "stream_video_count"][0].status == "FAIL"

    def test_multiple_video_streams_warns_with_pattern(self):
        probe = {"streams": [{"codec_type": "video"}, {"codec_type": "video"}]}
        results = check_stream_inventory(probe)
        video_result = [r for r in results if r.name == "stream_video_count"][0]
        assert video_result.status == "WARN"
        assert video_result.pattern_id == "MULTI_VIDEO_STREAM"

    def test_no_audio_warns_without_failing(self):
        probe = {"streams": [{"codec_type": "video"}]}
        results = check_stream_inventory(probe)
        assert [r for r in results if r.name == "stream_audio_count"][0].status == "WARN"


class TestCheckAvDurationSync:
    def test_within_threshold_passes(self):
        probe = {"streams": [
            {"codec_type": "video", "duration": "10.0"},
            {"codec_type": "audio", "duration": "10.2"},
        ]}
        results = check_av_duration_sync(probe, threshold_s=1.0)
        assert results[0].status == "PASS"

    def test_beyond_threshold_warns_with_pattern(self):
        probe = {"streams": [
            {"codec_type": "video", "duration": "100.0"},
            {"codec_type": "audio", "duration": "95.0"},
        ]}
        results = check_av_duration_sync(probe, threshold_s=1.0)
        assert results[0].status == "WARN"
        assert results[0].pattern_id == "STREAM_DURATION_MISMATCH"


class TestCheckFrameCountVsDuration:
    def test_matching_count_passes(self):
        probe = {"streams": [{
            "codec_type": "video", "nb_frames": "300",
            "duration": "10.0", "r_frame_rate": "30/1",
        }]}
        results = check_frame_count_vs_duration(probe)
        assert results[0].status == "PASS"

    def test_mismatched_count_warns(self):
        probe = {"streams": [{
            "codec_type": "video", "nb_frames": "298",
            "duration": "10.0", "r_frame_rate": "30/1",
        }]}
        results = check_frame_count_vs_duration(probe)
        assert results[0].status == "WARN"


class TestCheckMoovAtom:
    def test_non_quicktime_format_is_skip(self):
        results = check_moov_atom({}, "matroska,webm")
        assert results[0].status == "SKIP"

    def test_present_moov_passes(self):
        trace = {"MediaTrace": {"media": {"block": [{"data": ["8", "moov"]}]}}}
        results = check_moov_atom(trace, "mov,mp4")
        assert results[0].status == "PASS"

    def test_missing_moov_fails_with_pattern(self):
        trace = {"MediaTrace": {"media": {"block": [{"data": ["8", "ftyp"]}]}}}
        results = check_moov_atom(trace, "mov,mp4")
        assert results[0].status == "FAIL"
        assert results[0].pattern_id == "MISSING_MOOV_ATOM"


class TestCheckCrossToolDuration:
    def test_agreeing_durations_pass(self):
        probe = {"format": {"duration": "17.000"}}
        mediainfo = {"media": {"track": [{"@type": "General", "Duration": "17.000"}]}}
        results = check_cross_tool_duration(probe, mediainfo)
        assert results[0].status == "PASS"

    def test_disagreeing_durations_warn(self):
        probe = {"format": {"duration": "17.000"}}
        mediainfo = {"media": {"track": [{"@type": "General", "Duration": "8.000"}]}}
        results = check_cross_tool_duration(probe, mediainfo)
        assert results[0].status == "WARN"


class TestRunCrosscheck:
    def test_runs_all_sub_checks_without_error(self):
        probe = {
            "format": {"duration": "10.0", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
            "streams": [
                {"codec_type": "video", "codec_name": "v210", "duration": "10.0",
                 "nb_frames": "300", "r_frame_rate": "30/1"},
                {"codec_type": "audio", "codec_name": "pcm_s24le", "duration": "10.0"},
            ],
        }
        mediainfo = {"media": {"track": [{"@type": "General", "Duration": "10.0"}]}}
        mediatrace = {"MediaTrace": {"media": {"block": [{"data": ["8", "moov"]}]}}}
        results = run_crosscheck(Path("file.mov"), probe, "", mediainfo, mediatrace)
        assert len(results) > 0
        assert all(r.status in ("PASS", "WARN", "FAIL", "SKIP", "INFO") for r in results)


class TestBenignProbeNotices:
    """R01/R05 lines that should not read as unexplained warnings."""

    ZERO_DURATION = ("[mov,mp4,m4a,3gp,3g2,mj2 @ 0x7c40000000] All samples in data stream index:id [2:3] "
                     "have zero duration, stream set to be discarded by default. Override using "
                     "AVStream->discard or -discard for ffmpeg command.")
    ATTACHMENT = "[matroska,webm @ 0x1] Could not find codec parameters for stream 3 (Attachment: none): unknown codec"
    EDIT_LIST = "[mov,mp4,m4a,3gp,3g2,mj2 @ 0x75ec404000] st: 0 edit list: 1 Missing key frame while searching for timestamp: 0"

    def _by_name(self, text):
        return {r.name: r for r in check_probe_integrity(text)}

    def test_zero_duration_data_stream_is_info_not_warn(self):
        r = self._by_name(self.ZERO_DURATION)
        assert r["probe_integrity_notice"].status == "INFO"
        assert r["probe_integrity"].status == "PASS"

    ADVICE = "Consider increasing the value for the 'analyzeduration' (0) and 'probesize' (5000000) options"

    def test_advice_line_after_an_attachment_is_benign(self):
        r = self._by_name("\n".join([self.ATTACHMENT, self.ADVICE] * 2))
        assert r["probe_integrity"].status == "PASS" and "4 known-benign" in r["probe_integrity_notice"].detail

    def test_advice_line_after_a_real_stream_is_still_a_warn(self):
        video = "[mov @ 0x1] Could not find codec parameters for stream 0 (Video: h264, none): unspecified size"
        r = self._by_name("\n".join([self.ATTACHMENT, self.ADVICE, video, self.ADVICE]))
        assert r["probe_integrity"].status == "WARN" and "2 unclassified" in r["probe_integrity"].detail

    def test_advice_line_on_its_own_is_still_a_warn(self):
        assert self._by_name(self.ADVICE)["probe_integrity"].status == "WARN"

    def test_attachment_codec_line_is_benign(self):
        r = self._by_name(self.ATTACHMENT)
        assert r["probe_integrity"].status == "PASS"

    def test_codec_parameters_line_for_a_real_stream_is_still_a_warning(self):
        text = "[mov @ 0x1] Could not find codec parameters for stream 1 (Video: h264): unspecified size"
        assert self._by_name(text)["probe_integrity"].status == "WARN"

    def test_edit_list_missing_keyframe_gets_its_own_result_and_pattern(self):
        r = self._by_name(self.EDIT_LIST + "\n" + self.EDIT_LIST.replace("st: 0", "st: 1"))
        assert r["edit_list"].status == "WARN"
        assert r["edit_list"].pattern_id == "EDIT_LIST_MISSING_KEYFRAME"
        assert "2 edit-list notice(s)" in r["edit_list"].detail
        assert r["probe_integrity"].status == "PASS"

    def test_companion_index_entry_line_belongs_to_the_edit_list_result(self):
        """R05 prints two lines for one edit list."""
        companion = "[mov,mp4,m4a,3gp,3g2,mj2 @ 0x1] st: 0 edit list 1 Cannot find an index entry before timestamp: 0."
        r = self._by_name(self.EDIT_LIST + "\n" + companion)
        assert r["edit_list"].status == "WARN" and "2 edit-list notice(s)" in r["edit_list"].detail
        assert r["probe_integrity"].status == "PASS"

    def test_unknown_line_next_to_known_ones_still_warns(self):
        r = self._by_name(self.ZERO_DURATION + "\n[mov @ 0x1] something unexpected")
        assert r["probe_integrity"].status == "WARN"
        assert "1 unclassified" in r["probe_integrity"].detail


class TestFrameCountTolerance:
    def _probe(self, nb):
        return {"streams": [{"codec_type": "video", "nb_frames": str(nb),
                             "duration": "10.0", "r_frame_rate": "30/1"}]}

    def test_one_frame_either_way_is_info(self):
        for nb in (299, 301):
            (r,) = check_frame_count_vs_duration(self._probe(nb))
            assert r.status == "INFO" and "normal rounding" in r.detail

    def test_two_frames_is_still_a_warn(self):
        (r,) = check_frame_count_vs_duration(self._probe(302))
        assert r.status == "WARN" and "delta=+2" in r.detail

    def test_large_delta_points_to_frame_timing(self):
        (r,) = check_frame_count_vs_duration(self._probe(330))
        assert r.status == "WARN" and "frame_timing" in r.detail


class TestExtensionTable:
    """ffprobe names a demuxer family, so the extension is often not one of its tokens."""

    def _status(self, name, fmt):
        return check_extension_format_match(Path(name), fmt)[0].status

    def test_mkv_matches_matroska_webm(self):
        assert self._status("a.mkv", "matroska,webm") == "PASS"
        assert self._status("a.MKV", "matroska,webm") == "PASS"
        assert self._status("a.webm", "matroska,webm") == "PASS"
        assert self._status("a.mka", "matroska,webm") == "PASS"

    def test_quicktime_family_extensions_match_the_mov_demuxer(self):
        for ext in ("mov", "mp4", "m4v", "m4a", "3gp"):
            assert self._status(f"a.{ext}", "mov,mp4,m4a,3gp,3g2,mj2") == "PASS"

    def test_other_common_extensions(self):
        assert self._status("a.mts", "mpegts") == "PASS"
        assert self._status("a.mpeg", "mpeg") == "PASS"
        assert self._status("a.wmv", "asf") == "PASS"
        assert self._status("a.aif", "aiff") == "PASS"

    def test_real_mismatches_still_warn(self):
        assert self._status("a.mp4", "matroska,webm") == "WARN"
        assert self._status("a.mkv", "mov,mp4,m4a,3gp,3g2,mj2") == "WARN"
        assert self._status("a.avi", "mpegts") == "WARN"

    def test_unknown_extension_falls_back_to_token_match(self):
        assert self._status("a.xyz", "xyz") == "PASS"
        assert self._status("a.xyz", "mov,mp4") == "WARN"


class TestMatroskaStreamDurations:
    """MKV streams carry a DURATION tag instead of a duration field (R10)."""

    def _mkv(self, v_tag, a_tag, frames=None, fps="25/1"):
        v = {"codec_type": "video", "r_frame_rate": fps, "tags": {"DURATION": v_tag}}
        if frames is not None:
            v["tags"]["NUMBER_OF_FRAMES"] = str(frames)
        a = {"codec_type": "audio", "tags": {"DURATION": a_tag}}
        return {"streams": [v, a]}

    def test_tag_text_is_parsed_to_seconds(self):
        from acr.analysis.crosscheck import parse_tag_duration
        assert parse_tag_duration("00:01:02.500000000") == 62.5
        assert parse_tag_duration("01:00:00.000000000") == 3600.0
        assert parse_tag_duration("garbage") is None and parse_tag_duration(None) is None

    def test_tag_name_is_case_insensitive(self):
        from acr.analysis.crosscheck import stream_duration
        assert stream_duration({"tags": {"duration": "00:00:03.000000000"}}) == 3.0

    def test_real_duration_field_wins_over_the_tag(self):
        from acr.analysis.crosscheck import stream_duration
        assert stream_duration({"duration": "5.0", "tags": {"DURATION": "00:00:09.0"}}) == 5.0

    def test_matching_mkv_durations_pass_instead_of_skipping(self):
        (r,) = check_av_duration_sync(self._mkv("00:00:10.000000000", "00:00:10.020000000"))
        assert r.status == "PASS"

    def test_mkv_audio_shorter_than_video_names_the_shorter_stream(self):
        (r,) = check_av_duration_sync(self._mkv("00:01:40.000000000", "00:01:35.000000000"))
        assert r.status == "WARN" and r.pattern_id == "STREAM_DURATION_MISMATCH"
        assert "audio ends first" in r.detail and "video 100.000s, audio 95.000s" in r.detail

    def test_message_names_the_shorter_stream_when_video_ends_first(self):
        # R10: video 56.556 s, audio 113.113 s
        (r,) = check_av_duration_sync(self._mkv("00:00:56.556000000", "00:01:53.113000000"))
        assert "video ends first" in r.detail and "video 56.556s, audio 113.113s" in r.detail

    def test_still_skips_when_no_duration_anywhere(self):
        probe = {"streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}
        assert check_av_duration_sync(probe)[0].status == "SKIP"

    def test_frame_count_uses_the_number_of_frames_tag(self):
        (r,) = check_frame_count_vs_duration(self._mkv("00:00:10.000000000", "00:00:10.0", frames=250))
        assert r.status == "PASS"
        (r,) = check_frame_count_vs_duration(self._mkv("00:00:10.000000000", "00:00:10.0", frames=300))
        assert r.status == "WARN"


class TestLargeDurationMismatchFails:
    def _probe(self, v, a):
        return {"streams": [
            {"codec_type": "video", "tags": {"DURATION": v}},
            {"codec_type": "audio", "tags": {"DURATION": a}},
        ]}

    def test_small_mismatch_is_still_a_warn(self):
        (r,) = check_av_duration_sync(self._probe("00:10:00.0", "00:09:57.0"))
        assert r.status == "WARN"

    def test_mismatch_over_ten_percent_is_a_fail(self):
        # R10: video 56.556 s, audio 113.113 s
        (r,) = check_av_duration_sync(self._probe("00:00:56.556", "00:01:53.113"))
        assert r.status == "FAIL" and r.pattern_id == "STREAM_DURATION_MISMATCH"

    def test_exactly_ten_percent_is_not_yet_a_fail(self):
        (r,) = check_av_duration_sync(self._probe("00:01:30.0", "00:01:40.0"))
        assert r.status == "WARN"


class TestDeclaredFrameRate:
    def _probe(self, avg, r="30000/1001"):
        return {"streams": [{"codec_type": "video", "avg_frame_rate": avg, "r_frame_rate": r}]}

    def test_normal_rates_pass(self):
        from acr.analysis.crosscheck import check_declared_frame_rate
        for avg in ("30000/1001", "25/1", "24000/1001", "60/1", "50/1"):
            assert check_declared_frame_rate(self._probe(avg))[0].status == "PASS", avg

    def test_r10_rate_is_flagged(self):
        from acr.analysis.crosscheck import check_declared_frame_rate
        (r,) = check_declared_frame_rate(self._probe("30000/1"))
        assert r.status == "WARN" and r.pattern_id == "IMPLAUSIBLE_FRAME_RATE" and "30000/1" in r.detail

    def test_a_high_r_frame_rate_alone_is_not_flagged(self):
        """Variable-rate files read r_frame_rate 1000/1 or 90000/1 from the timebase."""
        from acr.analysis.crosscheck import check_declared_frame_rate
        assert check_declared_frame_rate(self._probe("30/1", r="90000/1"))[0].status == "PASS"

    def test_missing_or_zero_rate_is_a_skip(self):
        from acr.analysis.crosscheck import check_declared_frame_rate
        assert check_declared_frame_rate(self._probe("0/0"))[0].status == "SKIP"
        assert check_declared_frame_rate({"streams": [{"codec_type": "audio"}]})[0].status == "SKIP"


class TestAspectRatio:
    def _probe(self, w, h, sar=None, dar=None):
        v = {"codec_type": "video", "width": w, "height": h}
        if sar is not None:
            v["sample_aspect_ratio"] = sar
        if dar is not None:
            v["display_aspect_ratio"] = dar
        return {"streams": [v]}

    def test_square_pixels_pass(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        (r,) = check_aspect_ratio(self._probe(1920, 1080, "1:1", "16:9"))
        assert r.status == "PASS"

    def test_unspecified_values_pass(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        assert check_aspect_ratio(self._probe(720, 486))[0].status == "PASS"
        assert check_aspect_ratio(self._probe(720, 486, "0:1", "0:1"))[0].status == "PASS"

    def test_ntsc_anamorphic_variants_pass(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        for sar, dar in (("10:11", "4:3"), ("8:9", "4:3"), ("40:33", "16:9"), ("32:27", "16:9")):
            h = 486 if sar in ("10:11", "40:33") else 480
            assert check_aspect_ratio(self._probe(720, h, sar, dar))[0].status == "PASS", (sar, dar)

    def test_full_width_sd_rasters_at_standard_pixel_aspects_pass(self):
        # Real file: v210 PAL 720x576, SAR 787:720, DAR 787:576 (1.366:1) was flagged as an odd shape
        from acr.analysis.crosscheck import check_aspect_ratio
        for w, h, sar, dar in (
            (720, 576, "787:720", "787:576"), (720, 576, "59:54", None), (720, 576, "12:11", None),
            (720, 480, "10:11", None), (720, 486, "10:11", None),
            (720, 576, "16:11", None), (720, 480, "40:33", None), (720, 576, "118:81", None),
        ):
            assert check_aspect_ratio(self._probe(w, h, sar, dar))[0].status == "PASS", (w, h, sar)

    def test_odd_shape_near_the_sd_shapes_is_still_flagged(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        # 1.38:1 and 1.40:1 sit beside the SD shapes (1.364, 1.366) but match none of them
        for w, h in ((690, 500), (700, 500)):
            (r,) = check_aspect_ratio(self._probe(w, h, "1:1", None))
            assert r.status == "WARN" and r.pattern_id == "NONSTANDARD_DISPLAY_ASPECT", (w, h)

    def test_dar_that_disagrees_with_sar_is_a_conflict(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        (r,) = check_aspect_ratio(self._probe(720, 480, "1:1", "16:9"))
        assert r.status == "WARN" and r.pattern_id == "ASPECT_RATIO_CONFLICT"
        assert "16:9" in r.detail

    def test_extreme_sar_is_implausible(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        rs = check_aspect_ratio(self._probe(640, 360, "8:1", "16:9"))
        assert any(r.pattern_id == "IMPLAUSIBLE_ASPECT_RATIO" for r in rs)

    def test_extreme_coded_shape_is_implausible(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        (r,) = check_aspect_ratio(self._probe(4000, 500))
        assert r.pattern_id == "IMPLAUSIBLE_ASPECT_RATIO"

    def test_portrait_video_passes(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        assert check_aspect_ratio(self._probe(1080, 1920, "1:1", "9:16"))[0].status == "PASS"

    def test_no_video_or_no_size_skips(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        assert check_aspect_ratio({"streams": [{"codec_type": "audio"}]})[0].status == "SKIP"
        assert check_aspect_ratio({"streams": [{"codec_type": "video"}]})[0].status == "SKIP"

    def test_nonstandard_pixel_aspect_is_flagged(self):
        """Test file 21: 320x240 with SAR 7:4 and a consistent DAR of 7:3."""
        from acr.analysis.crosscheck import check_aspect_ratio
        (r,) = check_aspect_ratio(self._probe(320, 240, "7:4", "7:3"))
        assert r.status == "WARN" and r.pattern_id == "NONSTANDARD_PIXEL_ASPECT"
        assert "7:4" in r.detail

    def test_standard_pixel_aspects_are_not_flagged(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        for sar in ("1:1", "10:11", "12:11", "16:15", "16:11", "40:33", "64:45", "59:54", "118:81", "4:3", "3:2"):
            rs = check_aspect_ratio(self._probe(720, 480, sar))
            assert all(r.pattern_id != "NONSTANDARD_PIXEL_ASPECT" for r in rs), sar

    def test_screen_recording_shape_is_flagged(self):
        """A lassoed window: square pixels, a frame shape nobody standardized."""
        from acr.analysis.crosscheck import check_aspect_ratio
        (r,) = check_aspect_ratio(self._probe(1137, 840, "1:1", "379:280"))
        assert r.status == "WARN" and r.pattern_id == "NONSTANDARD_DISPLAY_ASPECT"

    def test_common_shapes_pass(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        for w, h in ((1920, 1080), (1280, 720), (640, 480), (720, 486), (720, 576), (1280, 1024),
                     (1920, 800), (2560, 1600), (1080, 1920), (352, 288), (4096, 2160), (720, 480)):
            assert check_aspect_ratio(self._probe(w, h))[0].status == "PASS", (w, h)

    def test_declared_dar_decides_the_shown_shape(self):
        from acr.analysis.crosscheck import check_aspect_ratio
        assert check_aspect_ratio(self._probe(720, 480, "8:9", "4:3"))[0].status == "PASS"


class TestDurationDeclared:
    def test_container_duration_passes(self):
        from acr.analysis.crosscheck import check_duration_declared
        probe = {"format": {"duration": "10.0"}, "streams": [{"codec_type": "video"}]}
        assert check_duration_declared(probe)[0].status == "PASS"

    def test_matroska_tag_duration_passes(self):
        from acr.analysis.crosscheck import check_duration_declared
        probe = {"format": {}, "streams": [{"codec_type": "video", "tags": {"DURATION": "00:00:10.0"}}]}
        assert check_duration_declared(probe)[0].status == "PASS"

    def test_no_duration_anywhere_is_a_warn(self):
        from acr.analysis.crosscheck import check_duration_declared
        probe = {"format": {}, "streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}
        (r,) = check_duration_declared(probe)
        assert r.status == "WARN" and r.pattern_id == "DURATION_NOT_DECLARED"

    def test_no_streams_skips(self):
        from acr.analysis.crosscheck import check_duration_declared
        assert check_duration_declared({"format": {}, "streams": []})[0].status == "SKIP"


def test_large_frame_count_difference_points_at_the_checks_that_explain_it():
    from acr.analysis.crosscheck import check_frame_count_vs_duration
    (r,) = check_frame_count_vs_duration({"streams": [{
        "codec_type": "video", "nb_frames": "141469", "duration": "4719.748", "r_frame_rate": "30000/1001"}]})
    assert r.status == "WARN" and "classifies the cause" not in r.detail and "packet_timestamp_order" in r.detail
