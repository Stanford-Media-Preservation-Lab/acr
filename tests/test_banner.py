import re
from io import StringIO

from acr import banner
from acr._version import __release_date__, __version__
from acr.logs import setup_logging


def test_banner_names_the_lab_tool_version_and_month_year():
    lines = banner.banner_lines()
    assert lines[0] == "Stanford Media Preservation Lab"
    assert lines[1] == f"Accession Condition Report, v{__version__}, {__release_date__}"
    assert lines[2:] == ["----", "----"]


def test_release_date_is_month_and_year():
    assert re.fullmatch(r"(January|February|March|April|May|June|July|August|September|October|November|December) 20\d\d",
                        __release_date__)


def test_no_color_codes_when_not_a_terminal():
    out = StringIO()
    banner.print_banner(out)
    assert "\033" not in out.getvalue() and "Accession Condition Report" in out.getvalue()


def test_color_only_on_a_terminal_and_never_with_no_color(monkeypatch):
    class Tty(StringIO):
        def isatty(self):
            return True
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    out = Tty()
    banner.print_banner(out)
    assert "\033[1m" in out.getvalue()
    monkeypatch.setenv("NO_COLOR", "1")
    out = Tty()
    banner.print_banner(out)
    assert "\033" not in out.getvalue()


def test_log_file_starts_with_the_banner(tmp_path):
    log = tmp_path / "x.log"
    logger = setup_logging(log, "acr_banner_test")
    logger.info("hello")
    for h in logger.handlers:
        h.flush()
    text = log.read_text()
    assert text.startswith("Stanford Media Preservation Lab\nAccession Condition Report")
    assert "hello" in text
