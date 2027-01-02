"""Missing-media checks. Files are a few hand-made bytes; ffprobe is not run."""

import struct

from acr.analysis import media_complete as mc
from acr.tools.container_layout import read_mkv_layout, read_mov_layout
from acr.tools.media_complete import container_family


def box(kind, body=b"", size=None):
    return struct.pack(">I4s", size or 8 + len(body), kind) + body


def full(*fields, fmt):
    return struct.pack(">I" + fmt, 0, *fields)


def trak(kind=b"vide", track_dur=6000, media_dur=6000, elst=None, dref=None, sizes=(100, 10)):
    edits = box(b"edts", box(b"elst", full(1, *elst, 65536, fmt="IIiI"))) if elst else b""
    dref = dref if dref is not None else box(b"url ", b"\0\0\0\1")
    stbl = box(b"stbl", box(b"stsz", full(*sizes, fmt="II")))
    minf = box(b"minf", box(b"dinf", box(b"dref", full(1, fmt="I") + dref)) + stbl)
    mdia = box(b"mdia", box(b"mdhd", full(0, 0, 1000, media_dur, 0, fmt="IIIII"))
               + box(b"hdlr", b"\0" * 8 + kind + b"\0" * 12) + minf)
    return box(b"trak", box(b"tkhd", full(0, 0, 1, 0, track_dur, fmt="IIIII")) + edits + mdia)


def mov(tmp_path, *traks, mdat=1000, movie_dur=6000, cut=0, tail=b""):
    data = (box(b"ftyp", b"qt  ") + box(b"moov", box(b"mvhd", full(0, 0, 1000, movie_dur, fmt="IIII")) + b"".join(traks))
            + box(b"mdat", b"\1" * mdat) + tail)
    p = tmp_path / "x.mov"
    p.write_bytes(data[:len(data) - cut] if cut else data)
    return p


class TestMovLayout:
    def test_complete_file(self, tmp_path):
        p = mov(tmp_path, trak())
        lay = read_mov_layout(p)
        assert lay["declared_end"] == p.stat().st_size and lay["trailing_bytes"] == 0
        assert lay["movie_duration_s"] == 6.0 and not lay["fragmented"]
        t = lay["tracks"][0]
        assert (t["type"], t["track_duration_s"], t["media_duration_s"], t["external"], t["sample_bytes"]) == (
            "video", 6.0, 6.0, False, 1000)

    def test_cut_off_file_declares_more_than_it_has(self, tmp_path):
        p = mov(tmp_path, trak(), cut=400)
        assert read_mov_layout(p)["declared_end"] == p.stat().st_size + 400

    def test_junk_at_the_end_is_not_a_huge_box(self, tmp_path):
        p = mov(tmp_path, trak(), tail=b"\x7f" * 50)
        lay = read_mov_layout(p)
        assert lay["trailing_bytes"] == 50 and lay["declared_end"] == p.stat().st_size - 50

    def test_external_reference_needs_an_address(self, tmp_path):
        alias = box(b"alis", b"\0\0\0\0" + b"disk:capture.mov")
        assert read_mov_layout(mov(tmp_path, trak(dref=alias)))["tracks"][0]["external"] is True
        assert read_mov_layout(mov(tmp_path, trak(dref=box(b"url ", b"\0\0\0\0"))))["tracks"][0]["external"] is False

    def test_edit_list(self, tmp_path):
        assert read_mov_layout(mov(tmp_path, trak(elst=(2000, 500))))["tracks"][0]["edits"] == [(2.0, 0.5)]
        assert read_mov_layout(mov(tmp_path, trak(elst=(2000, -1))))["tracks"][0]["edits"] == [(2.0, None)]

    def test_not_a_mov(self, tmp_path):
        p = tmp_path / "x.mov"
        p.write_bytes(b"this is not a movie at all")
        assert read_mov_layout(p) is None


class TestMkvLayout:
    def _mkv(self, tmp_path, size_field, body):
        p = tmp_path / "x.mkv"
        p.write_bytes(b"\x1a\x45\xdf\xa3\x84abcd" + b"\x18\x53\x80\x67" + size_field + body)
        return p

    def test_declared_end(self, tmp_path):
        p = self._mkv(tmp_path, b"\x01" + (100).to_bytes(7, "big"), b"x" * 100)
        assert read_mkv_layout(p) == {"declared_end": p.stat().st_size, "trailing_bytes": 0}

    def test_truncated_and_trailing(self, tmp_path):
        size = b"\x01" + (100).to_bytes(7, "big")
        p = self._mkv(tmp_path, size, b"x" * 60)
        assert read_mkv_layout(p)["declared_end"] == p.stat().st_size + 40
        assert read_mkv_layout(self._mkv(tmp_path, size, b"x" * 130))["trailing_bytes"] == 30

    def test_unknown_size_is_not_a_truncation(self, tmp_path):
        assert read_mkv_layout(self._mkv(tmp_path, b"\x01" + b"\xff" * 7, b"x" * 60))["declared_end"] is None


V = {"index": 0, "codec_type": "video", "codec_name": "h264", "nb_frames": "180", "duration": "6.0"}
A = {"index": 1, "codec_type": "audio", "codec_name": "aac", "nb_frames": "283", "duration": "6.0"}


def _pm(frames=180, v_end=6.0, a_end=6.0, packets=()):
    return {"streams": {0: {"count": frames, "end_s": v_end}, 1: {"count": 283, "end_s": a_end}}, "packets": list(packets)}


def _run(pm, layout=None, size=1000, family="mov", streams=(V, A)):
    lay = {"declared_end": 1000, "trailing_bytes": 0, "fragmented": False, "movie_duration_s": None, "tracks": [],
           **(layout or {})}
    return mc.check_media_complete({"streams": list(streams)}, lay, pm, size, "accessioned_doc", family)


def _track(**kw):
    return {"type": "video", "track_duration_s": 6.0, "media_duration_s": 6.0, "edits": [], "external": False,
            "sample_bytes": 900, **kw}


class TestChecks:
    def test_complete_is_one_pass(self):
        assert [(r.name, r.status) for r in _run(_pm())] == [("media_complete", "PASS")]

    def test_truncated(self):
        r = _run(_pm(), size=600)[0]
        assert (r.status, r.pattern_id) == ("FAIL", "MEDIA_TRUNCATED") and "40.0%" in r.detail

    def test_missing_frames(self):
        (r,) = _run(_pm(frames=108))
        assert (r.status, r.pattern_id) == ("FAIL", "MEDIA_MISSING") and "72 (40.0%)" in r.detail

    def test_one_missing_frame_is_info(self):
        assert [r.status for r in _run(_pm(frames=179))] == ["INFO"]

    def test_more_packets_than_declared_is_not_missing_media(self):  # the header may list fewer
        assert _run(_pm(frames=212))[0].status == "PASS"

    def test_fragmented_files_are_measured_by_time(self):
        assert _run(_pm(frames=30), {"fragmented": True})[0].status == "PASS"

    def test_short_audio_warn_then_fail(self):
        long_a = {**A, "duration": "60.0"}
        assert _run(_pm(a_end=57.0), streams=(V, long_a))[0].status == "WARN"
        assert _run(_pm(a_end=50.0), streams=(V, long_a))[0].status == "FAIL"

    def test_stream_with_no_packets_at_all(self):
        pm = _pm()
        del pm["streams"][1]
        assert _run(pm)[0].status == "FAIL"

    def test_cover_art_and_data_streams_are_ignored(self):
        cover = {**V, "index": 2, "nb_frames": "9", "disposition": {"attached_pic": 1}}
        assert _run(_pm(), streams=(V, A, cover, {"index": 3, "codec_type": "data", "nb_frames": "5"}))[0].status == "PASS"

    def test_overlaps(self):
        assert mc.count_overlaps([(0, 10), (10, 10), (20, 10)]) == 0
        assert mc.count_overlaps([(0, 10), (5, 2), (10, 10), (10, 10)]) == 2
        assert _run(_pm(packets=[(0, 10), (5, 10)]))[-1].pattern_id == "PACKET_OVERLAP"
        assert len(_run(_pm(packets=[(0, 10), (5, 10)]), family="mkv")) == 1

    def test_reference_movie(self):
        ext = _track(external=True, sample_bytes=10 ** 9)
        (r,) = _run({"streams": {}, "packets": []}, {"tracks": [ext]})
        assert (r.status, r.pattern_id) == ("FAIL", "EXTERNAL_MEDIA")
        assert _run(_pm(), {"tracks": [_track(external=True)]})[0].status == "WARN"

    def test_edit_lists(self):
        def one(edits, **kw):
            return [(r.status, r.pattern_id) for r in _run(_pm(), {"tracks": [_track(edits=edits, **kw)]})[1:]]
        assert one([(6.0, 0.0)]) == []                                       # nothing hidden
        assert one([(1.5, None), (6.0, 0.0)]) == []                           # a delay, then everything
        assert one([(4.0, 1.0)]) == [("INFO", None)]                         # an ordinary trim
        assert one([(2.0, 1.0)]) == [("WARN", "EDIT_LIST_HIDES_MEDIA")]      # two thirds hidden
        assert one([(6.0, 5.8)]) == [("WARN", "EDIT_LIST_HIDES_MEDIA")]      # asks for media past the end
        assert one([(0.0, 0.0)]) == []                                       # length 0 means to the end

    def test_pieces_joined_by_an_edit_list_are_listed(self):  # R06
        t = _track(media_duration_s=4720.35, edits=[(431.5, 0.0), (998.87, 431.93), (3289.39, 1430.96)])
        r = _run(_pm(), {"tracks": [t]})[-1]
        assert r.status == "INFO" and "joins 3 pieces" in r.detail and len(r.value) == 3

    def test_movie_duration(self):
        lay = {"movie_duration_s": 12.0, "tracks": [_track()]}
        assert _run(_pm(), lay)[-1].pattern_id == "MOVIE_DURATION_MISMATCH"
        assert len(_run(_pm(), {**lay, "movie_duration_s": 6.5})) == 1

    def test_trailing_bytes_are_info(self):
        assert _run(_pm(), {"trailing_bytes": 50})[-1].status == "INFO"


def test_container_family():
    assert container_family("mov,mp4,m4a,3gp,3g2,mj2") == "mov"
    assert container_family("matroska,webm") == "mkv"
    assert container_family("mpeg") == container_family("") == "other"
