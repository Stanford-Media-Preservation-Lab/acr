"""Audio timeline gaps (R11/R12-style dropouts): pure analysis plus the check wrapper."""

from pathlib import Path

from acr.analysis import audio_gaps as ag
from acr.analysis.audio_gaps import (analyze_audio_packets, cluster_gaps, describe, format_time,
                                     gaps_are_whole_frames, video_frame_duration)

FRAME = 1001 / 30000          # 33.367 ms
PKT = 1024 / 48000            # 21.33 ms audio packet


def timeline(n, holes=None, start=0.0):
    """n packets; holes = {packet_index: seconds_skipped_before_it}."""
    holes = holes or {}
    t, out = start, []
    for i in range(n):
        t += holes.get(i, 0.0)
        out.append((t, PKT))
        t += PKT
    return out


class TestAnalyze:
    def test_clean_timeline_has_no_gaps(self):
        s = analyze_audio_packets(timeline(1000))
        assert s.packets == 1000 and s.gaps == [] and s.overlaps == 0

    def test_gap_of_three_video_frames_is_found_with_start_and_length(self):
        s = analyze_audio_packets(timeline(1000, {500: 3 * FRAME}))
        assert len(s.gaps) == 1
        start, length = s.gaps[0]
        assert abs(length - 3 * FRAME) < 1e-9
        assert abs(start - 500 * PKT) < 1e-9        # the hole starts where packet 499 ends
        assert abs(s.total_missing_s - 3 * FRAME) < 1e-9

    def test_millisecond_rounding_is_not_a_gap(self):
        pkts = [(round(i * PKT, 3), PKT) for i in range(2000)]   # Matroska-style 1 ms timestamps
        assert analyze_audio_packets(pkts).gaps == []

    def test_overlap_is_counted_separately(self):
        pkts = timeline(10)
        pkts[5] = (pkts[5][0] - 0.02, PKT)
        s = analyze_audio_packets(pkts)
        assert s.overlaps == 1

    def test_missing_duration_is_counted_and_skips_the_next_comparison(self):
        pkts = [(0.0, PKT), (PKT, None), (5.0, PKT)]
        s = analyze_audio_packets(pkts)
        assert s.no_duration == 1 and s.gaps == []

    def test_empty(self):
        s = analyze_audio_packets([])
        assert s.packets == 0 and s.gaps == []


class TestClusters:
    def test_nearby_gaps_form_one_burst(self):
        gaps = [(10.0, 0.033), (10.4, 0.067), (30.0, 0.033)]
        c = cluster_gaps(gaps)
        assert len(c) == 2 and c[0]["count"] == 2 and abs(c[0]["total"] - 0.1) < 1e-9
        assert c[1]["start"] == 30.0

    def test_no_gaps(self):
        assert cluster_gaps([]) == []


class TestHelpers:
    def test_format_time(self):
        assert format_time(2274.97) == "37:54"
        assert format_time(3661) == "1:01:01"
        assert format_time(5) == "0:05"

    def test_whole_frames(self):
        assert gaps_are_whole_frames([(1, FRAME), (2, 5 * FRAME)], FRAME)
        assert not gaps_are_whole_frames([(1, FRAME * 1.5)], FRAME)
        assert not gaps_are_whole_frames([], FRAME)
        assert not gaps_are_whole_frames([(1, FRAME)], None)

    def test_video_frame_duration(self):
        probe = {"streams": [{"codec_type": "audio"}, {"codec_type": "video", "avg_frame_rate": "30000/1001"}]}
        assert abs(video_frame_duration(probe) - FRAME) < 1e-9
        assert video_frame_duration({"streams": [{"codec_type": "audio"}]}) is None
        assert video_frame_duration({"streams": [{"codec_type": "video", "avg_frame_rate": "0/0"}]}) is None


class TestDescribe:
    def test_message_reads_like_the_r11_finding(self):
        s = analyze_audio_packets(timeline(200000, {110000: 2 * FRAME, 110010: 5 * FRAME}))
        text = describe(s, "audio stream 0 (stream 1, pcm_s24le)", FRAME)
        assert "2 gap(s) totalling 0.23 s of missing audio in 1 burst(s)" in text
        assert "every gap is a whole number of video frames" in text
        assert "audio stream 0 (stream 1, pcm_s24le)" in text

    def test_many_bursts_are_summarised(self):
        holes = {i * 10000: FRAME for i in range(1, 8)}
        s = analyze_audio_packets(timeline(100000, holes))
        assert "and 3 more" in describe(s, "audio stream 0", FRAME)


class TestCheck:
    PROBE = {"streams": [
        {"index": 0, "codec_type": "video", "codec_name": "ffv1", "avg_frame_rate": "30000/1001"},
        {"index": 1, "codec_type": "audio", "codec_name": "pcm_s24le"},
        {"index": 2, "codec_type": "audio", "codec_name": "pcm_s24le"},
    ]}

    def _patch(self, monkeypatch, by_stream):
        from acr.tools import ffprobe
        monkeypatch.setattr(ffprobe, "get_audio_packet_timing", lambda path, i: by_stream[i])

    def test_gap_in_one_of_two_audio_streams(self, monkeypatch):
        self._patch(monkeypatch, {0: timeline(5000, {2500: 4 * FRAME}), 1: timeline(5000)})
        results = ag.check_audio_timestamp_gaps(Path("f.mkv"), self.PROBE, "accessioned_doc")
        assert [r.status for r in results] == ["WARN", "PASS"]
        assert results[0].pattern_id == "AUDIO_TIMESTAMP_GAPS"
        assert "audio stream 0 (stream 1, pcm_s24le)" in results[0].detail
        assert "audio stream 1 (stream 2" in results[1].detail

    def test_no_audio_stream_is_skip(self, monkeypatch):
        (r,) = ag.check_audio_timestamp_gaps(Path("f.mov"), {"streams": [{"codec_type": "video"}]}, "vendor_qc")
        assert r.status == "SKIP" and "No audio" in r.detail

    def test_packets_without_duration_cannot_be_measured(self, monkeypatch):
        self._patch(monkeypatch, {0: [(i * 0.02, None) for i in range(100)], 1: timeline(10)})
        results = ag.check_audio_timestamp_gaps(Path("f.mkv"), self.PROBE, "accessioned_doc")
        assert results[0].status == "SKIP" and "no duration" in results[0].detail

    def test_no_packets_is_skip(self, monkeypatch):
        self._patch(monkeypatch, {0: [], 1: timeline(10)})
        results = ag.check_audio_timestamp_gaps(Path("f.mkv"), self.PROBE, "accessioned_doc")
        assert results[0].status == "SKIP"

    def test_both_modes_warn(self, monkeypatch):
        self._patch(monkeypatch, {0: timeline(100, {50: FRAME}), 1: timeline(100)})
        for mode in ("accessioned_doc", "vendor_qc"):
            assert ag.check_audio_timestamp_gaps(Path("f"), self.PROBE, mode)[0].status == "WARN"


class TestPacketParsing:
    def test_csv_lines_become_timing_pairs(self, monkeypatch, tmp_path):
        import subprocess
        from acr.tools import ffprobe
        out = "0.000000,0.021333\n0.021333,0.021333\nN/A,0.02\n0.050000,N/A\n\n"
        monkeypatch.setattr(ffprobe.subprocess, "run",
                            lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
        assert ffprobe.get_audio_packet_timing(tmp_path / "f.mkv", 0) == [
            (0.0, 0.021333), (0.021333, 0.021333), (0.05, None)]

    def test_ffprobe_error_raises_runtime_error(self, monkeypatch, tmp_path):
        import subprocess
        import pytest
        from acr.tools import ffprobe
        monkeypatch.setattr(ffprobe.subprocess, "run",
                            lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "Invalid data"))
        with pytest.raises(RuntimeError):
            ffprobe.get_audio_packet_timing(tmp_path / "f.mkv", 0)


class TestIrregularTimestamps:
    """R09: gaps and overlaps in comparable numbers mean the timestamps cannot be trusted."""

    PROBE = {"streams": [{"index": 1, "codec_type": "audio", "codec_name": "mp2"}]}

    def _jittery(self, n=2000):
        # every other packet is stamped 8 ms too early, then catches up: overlaps and gaps alternate
        out, t = [], 0.0
        for i in range(n):
            out.append((t - (0.03 if i % 2 else 0.0), PKT))
            t += PKT
        return out

    def test_jittery_stream_is_irregular(self):
        s = analyze_audio_packets(self._jittery())
        assert s.overlaps > 100 and len(s.gaps) > 100 and s.irregular

    def test_real_dropouts_are_not_irregular(self):
        s = analyze_audio_packets(timeline(1000, {200: 3 * FRAME, 600: 5 * FRAME}))
        assert not s.irregular

    def test_a_few_stray_overlaps_do_not_make_it_irregular(self):
        pkts = timeline(2000, {500: 3 * FRAME})
        for i in (100, 300, 900):
            pkts[i] = (pkts[i][0] - 0.02, PKT)
        assert not analyze_audio_packets(pkts).irregular

    def test_check_reports_skip_not_missing_audio(self, monkeypatch):
        from acr.tools import ffprobe
        monkeypatch.setattr(ffprobe, "get_audio_packet_timing", lambda path, i: self._jittery())
        (r,) = ag.check_audio_timestamp_gaps(Path("r09.mpeg"), self.PROBE, "accessioned_doc")
        assert r.status == "SKIP" and "too irregular" in r.detail and "packet_timestamp_order" in r.detail
        assert "missing" not in r.detail
