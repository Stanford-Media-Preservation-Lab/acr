"""Unit tests for analysis/frame_timing.py's classify_frame_timing().

Pure function, no subprocess involved — real ffprobe integration (packet
extraction) is validated manually against real/synthetic media files, not
unit-tested, matching srw/vdg's convention.
"""

from acr.analysis.frame_timing import classify_frame_timing

NORMAL = 1001 / 30000  # ~0.033367s, standard 29.97fps frame duration
DOUBLE = 2002 / 30000  # ~0.066733s, spin-down/dropped-frame double duration


class TestClassifyFrameTiming:
    def test_empty_durations_returns_none(self):
        assert classify_frame_timing([]) is None

    def test_all_nominal_classifies_none(self):
        stats = classify_frame_timing([NORMAL] * 100)
        assert stats.classification == "NONE"
        assert stats.anomalous_count == 0

    def test_tail_anomalies_classify_spin_down(self):
        durations = [NORMAL] * 98 + [DOUBLE, DOUBLE]
        stats = classify_frame_timing(durations)
        assert stats.classification == "SPIN_DOWN"
        assert stats.anomalous_count == 2
        assert stats.trim_duration_s == NORMAL * 98

    def test_distributed_anomalies_classify_dropped_frames(self):
        durations = [NORMAL] * 100
        durations[10] = DOUBLE
        durations[50] = DOUBLE
        stats = classify_frame_timing(durations)
        assert stats.classification == "DROPPED_FRAMES"
        assert stats.anomalous_count == 2
        assert stats.trim_duration_s is None

    def test_timebase_rounding_detected_when_no_large_anomalies(self):
        # Alternating 1001/1002-tick-equivalent durations, tiny difference,
        # no duration exceeds the anomaly ratio thresholds.
        tick_a = 1001 / 30000
        tick_b = 1002 / 30000
        durations = [tick_a, tick_b] * 50
        stats = classify_frame_timing(durations)
        assert stats.classification == "TIMEBASE_ROUNDING"
        assert stats.anomalous_count == 0

    def test_spin_down_zone_threshold_is_respected(self):
        # Anomalies must be at or after spin_down_zone fraction through the
        # file to count as SPIN_DOWN; here they sit just before the zone.
        durations = [NORMAL] * 100
        durations[80] = DOUBLE  # 80% through, below the 0.97 default zone
        stats = classify_frame_timing(durations)
        assert stats.classification == "DROPPED_FRAMES"

    def test_custom_thresholds_are_applied(self):
        durations = [NORMAL] * 100
        durations[85] = DOUBLE  # 85% through
        stats = classify_frame_timing(durations, {"spin_down_zone": 0.8})
        assert stats.classification == "SPIN_DOWN"

    def test_anomalous_positions_capped_at_50(self):
        durations = [NORMAL] * 200
        for i in range(0, 200, 2):
            durations[i] = DOUBLE
        stats = classify_frame_timing(durations)
        assert len(stats.anomalous_positions) <= 50


class TestTrimPointUsesTimestamps:
    """Matroska durations are whole milliseconds, so summing them drifts (R-BAVC file: reported 1406.658 s
    for a frame that sits at 1422.314 s). The timestamp is the position."""

    def _mkv_like(self, n=3000):
        frames = [i * 1001 / 30000 for i in range(n)]          # true timestamps
        durations = [0.033] * (n - 1) + [0.067]                 # ms-rounded, last one doubled
        return frames, durations

    def test_trim_point_comes_from_the_timestamp_not_the_duration_sum(self):
        pts, durations = self._mkv_like()
        durations = durations[:-2] + [0.067, 0.067]          # two odd frames: a tail artifact
        stats = classify_frame_timing(durations, pts=pts)
        assert stats.classification == "SPIN_DOWN"
        assert abs(stats.trim_duration_s - (pts[-2] - pts[0])) < 1e-9
        assert stats.trim_duration_s > sum(durations[:-2]) + 0.5   # the sum under-reports

    def test_without_timestamps_the_old_sum_is_used(self):
        _, durations = self._mkv_like()
        durations = durations[:-2] + [0.067, 0.067]
        stats = classify_frame_timing(durations)
        assert abs(stats.trim_duration_s - sum(durations[:-2])) < 1e-9

    def test_mismatched_lengths_fall_back_to_the_sum(self):
        pts, durations = self._mkv_like()
        durations = durations[:-2] + [0.067, 0.067]
        stats = classify_frame_timing(durations, pts=pts[:-5])
        assert abs(stats.trim_duration_s - sum(durations[:-2])) < 1e-9


class TestFinalFrameStretch:
    def _frames(self, n=3000, last=0.067):
        return [0.033] * (n - 1) + [last]

    def test_one_longer_last_frame_is_classified_on_its_own(self):
        s = classify_frame_timing(self._frames())
        assert s.classification == "FINAL_FRAME_STRETCH" and s.trim_duration_s is not None

    def test_it_is_not_the_tail_warning(self):
        assert classify_frame_timing(self._frames()).classification != "SPIN_DOWN"

    def test_a_very_long_last_frame_is_still_a_tail_artifact(self):
        assert classify_frame_timing(self._frames(last=0.5)).classification == "SPIN_DOWN"

    def test_two_odd_frames_at_the_end_are_still_a_tail_artifact(self):
        d = [0.033] * 2998 + [0.067, 0.067]
        assert classify_frame_timing(d).classification == "SPIN_DOWN"

    def test_a_stretched_frame_that_is_not_the_last_one_is_not_excused(self):
        d = [0.033] * 2999 + [0.033]
        d[-2] = 0.067
        assert classify_frame_timing(d).classification == "SPIN_DOWN"

    def test_a_shortened_last_frame_is_not_a_stretch(self):
        assert classify_frame_timing(self._frames(last=0.010)).classification != "FINAL_FRAME_STRETCH"


class TestFinalFrameStretchIsOnlyNoted:
    def _stats(self):
        return classify_frame_timing([0.033] * 2999 + [0.067], pts=[i * 0.033367 for i in range(3000)])

    def test_vendor_qc_reports_info_so_the_file_still_passes(self):
        from acr.modes.vendor_qc import _interpret_frame_stats
        (c,) = _interpret_frame_stats(self._stats(), {})
        assert c.status == "INFO" and c.pattern_id == "FINAL_FRAME_STRETCH"
        assert "last frame is stretched" in c.detail and "0.067s against 0.033s" in c.detail

    def test_accessioned_doc_reports_info_too(self):
        from acr.modes.accessioned_doc import _interpret_frame_stats
        (c,) = _interpret_frame_stats(self._stats())
        assert c.status == "INFO"

    def test_a_file_with_only_this_finding_is_pass_and_clean(self):
        from pathlib import Path
        from acr.report.schema import CheckResult, FileReport
        for mode, word in (("vendor_qc", "PASS"), ("accessioned_doc", "CLEAN")):
            r = FileReport(path=Path("a.mkv"), mode=mode)
            r.add(CheckResult("x", "PASS", "ok"))
            r.add(CheckResult("frame_timing", "INFO", "stretched", pattern_id="FINAL_FRAME_STRETCH"))
            assert r.file_status == word


class TestHarmlessTimingIsOnlyNotedInAccessionedDoc:
    SHORT_END = [NORMAL] * 1664 + [0.000334]  # R03
    ROUNDING = [0.033333, 0.033333, 0.033334] * 100  # test file 25

    def _doc(self, durations):
        from acr.modes.accessioned_doc import _interpret_frame_stats
        (c,) = _interpret_frame_stats(classify_frame_timing(durations))
        return c

    def _vendor(self, durations):
        from acr.modes.vendor_qc import _interpret_frame_stats
        return _interpret_frame_stats(classify_frame_timing(durations), {})[0]

    def test_short_last_frame(self):
        c = self._doc(self.SHORT_END)
        assert (c.status, c.pattern_id) == ("INFO", "FINAL_FRAME_SHORT") and "0.0003s against 0.0334s" in c.detail

    def test_short_last_frame_of_a_very_short_clip(self):
        assert self._doc([NORMAL] * 9 + [0.001]).pattern_id == "FINAL_FRAME_SHORT"

    def test_timebase_rounding(self):
        c = self._doc(self.ROUNDING)
        assert (c.status, c.pattern_id) == ("INFO", "VFR_TIMEBASE_ROUNDING")

    def test_vendor_qc_is_unchanged(self):
        assert self._vendor(self.SHORT_END).status == "WARN"
        assert self._vendor(self.ROUNDING).status == "WARN"

    def test_other_irregular_timing_is_still_a_warn(self):
        for d in ([NORMAL] * 99 + [0.001, 0.001],         # two short frames at the end
                  [NORMAL] * 98 + [0.001, NORMAL],        # a short frame that is not the last
                  [NORMAL] * 50 + [DOUBLE] + [NORMAL] * 49 + [0.001],  # a drop as well
                  [NORMAL] * 99 + [0.5]):                 # a very long last frame
            assert self._doc(d).status == "WARN"
