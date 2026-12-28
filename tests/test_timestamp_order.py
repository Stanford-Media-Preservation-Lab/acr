"""packet_timestamp_order: backward timestamp steps found by a stream-copy pass."""

from acr.analysis.ffmpeg_log import count_nonmonotonic_dts
from acr.tools import ffmpeg_null

R09_LIKE = "".join(
    f"[null @ 0x{n:x}] Application provided invalid, non monotonically increasing dts to muxer "
    f"in stream 1: {99959732 + n} >= {99959012 + n}\n" for n in range(5)
)
OLD_WORDING = (
    "[mp4 @ 0x1] Non-monotonous DTS in output stream 0:1; previous: 100, current: 90; changing to 101.\n"
    "[mp4 @ 0x1] Non-monotonous DTS in output stream 0:0; previous: 200, current: 190; changing to 201.\n"
    "[mp4 @ 0x1] Non-monotonous DTS in output stream 0:1; previous: 300, current: 290; changing to 301.\n"
)
PROBE = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "mpeg2video"},
                     {"index": 1, "codec_type": "audio", "codec_name": "mp2"}]}


class TestCount:
    def test_counts_per_stream_new_wording(self):
        assert count_nonmonotonic_dts(R09_LIKE) == {1: 5}

    def test_counts_per_stream_old_wording(self):
        assert count_nonmonotonic_dts(OLD_WORDING) == {1: 2, 0: 1}

    def test_clean_log(self):
        assert count_nonmonotonic_dts("") == {}
        assert count_nonmonotonic_dts("[h264 @ 0x1] some other warning\n") == {}


class TestCheck:
    def test_backward_steps_warn_with_stream_labels_and_pattern(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffmpeg_null, "run_copy_pass", lambda p, extra=None: (True, R09_LIKE))
        (c,) = ffmpeg_null.check_timestamp_order(tmp_path / "f.mpeg", PROBE)
        assert c.name == "packet_timestamp_order" and c.status == "WARN"
        assert "stream 1 (mp2 audio): 5" in c.detail
        assert c.pattern_id == "NON_MONOTONIC_TIMESTAMPS"

    def test_clean_file_passes(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffmpeg_null, "run_copy_pass", lambda p, extra=None: (True, ""))
        (c,) = ffmpeg_null.check_timestamp_order(tmp_path / "f.mov", PROBE)
        assert c.status == "PASS"

    def test_copy_failure_without_timestamp_messages_is_warn_with_reason(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffmpeg_null, "run_copy_pass",
                            lambda p, extra=None: (False, "[mov @ 0x1] moov atom not found\n"))
        (c,) = ffmpeg_null.check_timestamp_order(tmp_path / "f.mov", PROBE)
        assert c.status == "WARN" and "moov atom not found" in c.detail and "NOT performed" in c.detail

    def test_unknown_stream_index_still_reported(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ffmpeg_null, "run_copy_pass", lambda p, extra=None: (True, R09_LIKE))
        (c,) = ffmpeg_null.check_timestamp_order(tmp_path / "f.mpeg", None)
        assert "stream 1: 5" in c.detail

    def test_copy_pass_command_copies_video_and_audio_without_decoding(self, monkeypatch, tmp_path):
        import subprocess
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "", "")
        monkeypatch.setattr(ffmpeg_null.subprocess, "run", fake_run)
        ffmpeg_null.run_copy_pass(tmp_path / "f.mov", ["-apply_cropping", "0"])
        cmd = seen["cmd"]
        assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy"
        assert cmd.index("-apply_cropping") < cmd.index("-i")
        assert "0:v?" in cmd and "0:a?" in cmd
