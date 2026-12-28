"""File discovery: nothing is passed over silently."""

from pathlib import Path

from acr.intake import (REASON_EXTENSION, REASON_JUNK, discover, discover_files,
                        is_junk, write_not_examined)


def _make(tmp_path, names):
    for n in names:
        p = tmp_path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")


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
