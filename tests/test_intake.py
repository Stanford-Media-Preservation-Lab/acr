"""File discovery: nothing is passed over silently."""

from pathlib import Path

from acr.intake import (REASON_EXTENSION, REASON_JUNK, discover, discover_files,
                        is_junk, write_not_examined)


def _make(tmp_path, names):
    for n in names:
        p = tmp_path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00\x01media")


class TestDiscoverAllFiles:
    def test_no_extension_filter_picks_up_everything_not_junk(self, tmp_path):
        _make(tmp_path, ["a.mov", "noext", "clip.mpeg", "sub/b.xyz", ".DS_Store", "._a.mov"])
        d = discover(tmp_path, None)
        assert sorted(p.name for p in d.files) == ["a.mov", "b.xyz", "clip.mpeg", "noext"]
        assert {p.name for p, r in d.not_examined} == {".DS_Store", "._a.mov"}
        assert all(r == REASON_JUNK for _, r in d.not_examined)

    def test_empty_extension_list_means_all_files(self, tmp_path):
        _make(tmp_path, ["a.mov", "noext"])
        assert len(discover(tmp_path, []).files) == 2


class TestDiscoverByExtension:
    def test_skipped_files_are_listed_with_reason(self, tmp_path):
        _make(tmp_path, ["a.mov", "b.MOV", "c.txt", "noext"])
        d = discover(tmp_path, [".mov"])
        assert sorted(p.name for p in d.files) == ["a.mov", "b.MOV"]
        assert sorted(p.name for p, r in d.not_examined) == ["c.txt", "noext"]
        assert all(r == REASON_EXTENSION for _, r in d.not_examined)

    def test_extension_without_dot_is_accepted(self, tmp_path):
        _make(tmp_path, ["a.mov"])
        assert len(discover(tmp_path, ["mov"]).files) == 1


class TestDiscoverOther:
    def test_single_file_is_returned_as_is(self, tmp_path):
        _make(tmp_path, ["noext"])
        d = discover(tmp_path / "noext", [".mov"])
        assert d.files == [tmp_path / "noext"] and d.not_examined == []

    def test_missing_path_raises(self, tmp_path):
        import pytest
        with pytest.raises(ValueError):
            discover(tmp_path / "nope", None)

    def test_report_dir_inside_input_is_never_examined_or_listed(self, tmp_path):
        _make(tmp_path, ["a.mov", "acr_reports/a_qc.json"])
        d = discover(tmp_path, None, exclude_dir=tmp_path / "acr_reports")
        assert [p.name for p in d.files] == ["a.mov"] and d.not_examined == []

    def test_junk_directories(self, tmp_path):
        _make(tmp_path, ["a.mov", ".Spotlight-V100/Store/x.db", ".fseventsd/log"])
        d = discover(tmp_path, None)
        assert [p.name for p in d.files] == ["a.mov"]
        assert len(d.not_examined) == 2

    def test_discover_files_wrapper(self, tmp_path):
        _make(tmp_path, ["a.mov", "c.txt"])
        assert discover_files(tmp_path, [".mov"]) == [tmp_path / "a.mov"]

    def test_is_junk(self, tmp_path):
        assert is_junk(tmp_path / "Thumbs.db", tmp_path)
        assert not is_junk(tmp_path / "movie.mov", tmp_path)


def test_write_not_examined(tmp_path):
    f = tmp_path / "c.txt"
    f.write_bytes(b"abc")
    out = tmp_path / "rep" / "not_examined.csv"
    write_not_examined([(f, REASON_EXTENSION)], out)
    lines = out.read_text().splitlines()
    assert lines[0] == "file,reason,file_size_bytes"
    assert lines[1].endswith(f"{REASON_EXTENSION},3")


class TestPlainTextSetAside:
    def test_text_files_without_media_extension_are_set_aside(self, tmp_path):
        from acr.intake import discover, REASON_TEXT
        (tmp_path / "expected_results.tsv").write_text("05\tFAILED\tnote\n")
        (tmp_path / "make_test_media.sh").write_text("#!/bin/bash\necho hi\n")
        (tmp_path / "notes").write_text("héllo wörld\n")
        (tmp_path / "clip.mkv").write_bytes(b"\x1aE\xdf\xa3" + b"\x00" * 64)
        d = discover(tmp_path, None)
        assert [p.name for p in d.files] == ["clip.mkv"]
        reasons = {p.name: r for p, r in d.not_examined}
        assert reasons["expected_results.tsv"] == REASON_TEXT
        assert reasons["make_test_media.sh"] == REASON_TEXT
        assert reasons["notes"] == REASON_TEXT

    def test_text_in_a_file_named_as_media_is_still_examined(self, tmp_path):
        from acr.intake import discover
        (tmp_path / "broken.mov").write_text("this is not a movie\n")
        assert [p.name for p in discover(tmp_path, None).files] == ["broken.mov"]

    def test_binary_and_empty_and_unknown_binary_are_examined(self, tmp_path):
        from acr.intake import discover
        (tmp_path / "empty.dat").write_bytes(b"")
        (tmp_path / "blob.bin").write_bytes(bytes(range(256)) * 4)
        (tmp_path / "latin1.xyz").write_bytes(b"caf\xe9 " * 100)
        d = discover(tmp_path, None)
        assert sorted(p.name for p in d.files) == ["blob.bin", "empty.dat", "latin1.xyz"]

    def test_multibyte_character_cut_at_sample_end_is_still_text(self, tmp_path):
        from acr.intake import is_plain_text
        data = b"a" * 8191 + "é".encode("utf-8")  # the 2-byte character straddles byte 8192
        f = tmp_path / "long.txt"
        f.write_bytes(data)
        assert is_plain_text(f)

    def test_extension_filtered_scan_is_unchanged(self, tmp_path):
        from acr.intake import discover, REASON_EXTENSION
        (tmp_path / "a.tsv").write_text("x\n")
        d = discover(tmp_path, [".mkv"])
        assert d.not_examined == [(tmp_path / "a.tsv", REASON_EXTENSION)]
