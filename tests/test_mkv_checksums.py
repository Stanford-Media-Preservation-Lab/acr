"""Matroska checksums, on tiny hand-made files."""

import zlib

from acr.tools import mkv_checksums as mk


def el(id_hex, body, unknown=False):
    size = b"\x01" + (b"\xff" * 7 if unknown else len(body).to_bytes(7, "big"))
    return bytes.fromhex(id_hex) + size + body


def part(id_hex, body, crc=True):
    return el(id_hex, (b"\xbf\x84" + zlib.crc32(body).to_bytes(4, "little") if crc else b"") + body)


INFO = part("1549A966", el("2AD7B1", (1_000_000).to_bytes(3, "big")))


def cluster(ms, payload=b"media" * 50, crc=True):
    return part("1F43B675", el("E7", ms.to_bytes(3, "big")) + el("A3", payload), crc)


def write(tmp_path, *parts, segment_unknown=False, tail=b""):
    p = tmp_path / "x.mkv"
    p.write_bytes(el("1A45DFA3", b"header") + el("18538067", b"".join(parts), segment_unknown) + tail)
    return p


def flip(p, needle=b"media", after=0):
    b = bytearray(p.read_bytes())
    i = b.index(needle, after)
    b[i] ^= 1
    p.write_bytes(b)


def results(p):
    return [(r.status, r.pattern_id) for r in mk.check_mkv_checksums(p, "matroska,webm", "accessioned_doc")]


def test_intact_file(tmp_path):
    s = mk.scan(write(tmp_path, INFO, cluster(0), el("EC", b"\0" * 9), cluster(5000)))
    assert (s.checked, s.without, s.bad, s.stopped_at) == (3, 0, [], None)


def test_one_changed_bit_is_found_with_its_time(tmp_path):
    first = cluster(0)
    p = write(tmp_path, INFO, first, cluster(65000))
    flip(p, after=p.read_bytes().index(first) + len(first))
    s = mk.scan(p)
    assert [(b["part"], b["time_s"]) for b in s.bad] == [("Cluster", 65.0)]
    (r,) = mk.interpret(s, "vendor_qc")
    assert (r.status, r.pattern_id) == ("FAIL", "MKV_CRC_MISMATCH") and "0:01:05" in r.detail and "1 of 3" in r.detail


def test_damage_outside_the_media_names_the_part(tmp_path):
    p = write(tmp_path, INFO, cluster(0), part("1254C367", b"tags here"))
    flip(p, b"tags")
    (r,) = mk.interpret(mk.scan(p), "accessioned_doc")
    assert r.status == "FAIL" and "the file's Tags" in r.detail


def test_no_checksums_is_info(tmp_path):
    assert results(write(tmp_path, cluster(0, crc=False))) == [("INFO", None)]


def test_some_parts_without_checksums_are_counted(tmp_path):
    (r,) = mk.interpret(mk.scan(write(tmp_path, INFO, cluster(0, crc=False))), "accessioned_doc")
    assert r.status == "PASS" and "1 part(s) store none" in r.detail


def test_live_written_file_with_unknown_sizes(tmp_path):
    live = el("1F43B675", el("E7", b"\0") + el("A3", b"media"), unknown=True)
    s = mk.scan(write(tmp_path, INFO, live, live, cluster(9000), segment_unknown=True))
    assert (s.checked, s.without, s.stopped_at) == (2, 2, None)


def test_broken_structure_is_a_warn_not_a_pass(tmp_path):
    p = write(tmp_path, INFO, b"\x99garbage garbage", cluster(0))
    assert ("WARN", None) in results(p)


def test_cut_off_cluster_is_left_to_media_complete(tmp_path):
    p = write(tmp_path, INFO, cluster(0), cluster(5000))
    p.write_bytes(p.read_bytes()[:-20])
    assert results(p) == [("PASS", None)]


def test_other_formats_get_no_result(tmp_path):
    assert mk.check_mkv_checksums(tmp_path / "x.mov", "mov,mp4", "accessioned_doc") == []
