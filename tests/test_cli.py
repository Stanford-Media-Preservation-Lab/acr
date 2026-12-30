"""Unit tests for cli.py's argparse wiring and defaults.

Only argument-parsing behavior is tested here — actual mode execution
(run_vendor_qc/run_accessioned_doc) shells out to real tools via batch.py and
is validated manually, matching srw/vdg's convention of not unit-testing
the subprocess-launching orchestration paths.
"""

from pathlib import Path

from acr.config import DEFAULT_PROFILES_DIR, DEFAULT_MEDIACONCH_DIR
from acr.cli import ACCESSIONED_DOC_EPILOG, VENDOR_QC_EPILOG, build_arg_parser


class TestTopLevelParser:
    def test_requires_a_subcommand(self, capsys):
        parser = build_arg_parser()
        try:
            parser.parse_args([])
            assert False, "should have exited"
        except SystemExit:
            pass

    def test_version_flag(self):
        parser = build_arg_parser()
        try:
            parser.parse_args(["--version"])
        except SystemExit as e:
            assert e.code == 0


class TestVendorQcArgParsing:
    def test_defaults(self):
        parser = build_arg_parser()
        args = parser.parse_args(["vendor-qc", "--profile", "v210_quad_ntsc", "input_dir"])
        assert args.command == "vendor-qc"
        assert args.profile == "v210_quad_ntsc"
        assert args.input == Path("input_dir")
        assert args.extensions is None  # resolved from profile at run time
        assert args.profiles_dir == DEFAULT_PROFILES_DIR
        assert args.mediaconch_dir == DEFAULT_MEDIACONCH_DIR
        assert args.strict_decode_check is False
        assert args.resume is True
        assert args.full is False
        assert args.workers is None

    def test_profile_is_required(self):
        parser = build_arg_parser()
        try:
            parser.parse_args(["vendor-qc", "input_dir"])
            assert False, "should have exited (missing --profile)"
        except SystemExit:
            pass

    def test_no_resume_flag(self):
        parser = build_arg_parser()
        args = parser.parse_args(["vendor-qc", "--profile", "p", "--no-resume", "input_dir"])
        assert args.resume is False

    def test_av_duration_threshold_override(self):
        parser = build_arg_parser()
        args = parser.parse_args([
            "vendor-qc", "--profile", "p", "--av-duration-threshold", "2.5", "input_dir",
        ])
        assert args.av_duration_threshold_s == 2.5

    def test_no_spin_down_zone_flag_exists(self):
        # VFR-taxonomy thresholds are profile-only, not CLI-overridable — see
        # config.py's VendorQCConfig docstring and CLAUDE.md's "VFR taxonomy
        # de-emphasis" entry. This should fail to parse, not silently accept it.
        parser = build_arg_parser()
        try:
            parser.parse_args(["vendor-qc", "--profile", "p", "--spin-down-zone", "0.9", "input_dir"])
            assert False, "should have exited (--spin-down-zone is not a real flag)"
        except SystemExit:
            pass


class TestAccessionedDocArgParsing:
    def test_defaults(self):
        parser = build_arg_parser()
        args = parser.parse_args(["accessioned-doc", "input_dir"])
        assert args.command == "accessioned-doc"
        assert args.extensions is None  # None = examine every file
        assert args.strict_decode_check is True  # on by default, unlike vendor-qc
        assert args.resume is True
        assert args.full is False

    def test_no_strict_decode_check_flag(self):
        parser = build_arg_parser()
        args = parser.parse_args(["accessioned-doc", "--no-strict-decode-check", "input_dir"])
        assert args.strict_decode_check is False

    def test_custom_extensions(self):
        # The positional `input` must come before a `nargs="+"` option like
        # --extensions, or argparse greedily consumes it as an extra
        # extension value — see cli.py's module docstring / MANUAL.md.
        parser = build_arg_parser()
        args = parser.parse_args(["accessioned-doc", "input_dir", "--extensions", ".mov", ".mp4"])
        assert args.extensions == [".mov", ".mp4"]


class TestHelpEpilogs:
    def test_vendor_qc_epilog_mentions_profile_system(self):
        assert "--profiles-dir" in VENDOR_QC_EPILOG
        assert "v210_quad_ntsc" in VENDOR_QC_EPILOG

    def test_accessioned_doc_epilog_mentions_no_policy(self):
        assert "No MediaConch policy" in ACCESSIONED_DOC_EPILOG


class TestLegacyModeName:
    def test_donor_triage_is_accepted_as_hidden_alias(self):
        parser = build_arg_parser()
        args = parser.parse_args(["donor-triage", "input_dir"])
        assert args.command == "donor-triage"  # main() normalizes this to accessioned-doc
        assert args.func.__name__ == "run_accessioned_doc"

    def test_alias_is_not_listed_in_help(self):
        help_text = build_arg_parser().format_help()
        assert "accessioned-doc" in help_text
        assert "donor-triage" not in help_text


class TestOrigin:
    """--origin is recorded in every report; vendor-qc defaults to 'vendor'."""

    def _args(self, *argv):
        from acr import cli
        return cli.build_arg_parser().parse_args(list(argv))

    def test_origin_choices_are_one_list(self):
        from acr.config import ORIGIN_CHOICES
        assert "vendor" in ORIGIN_CHOICES and "donor" in ORIGIN_CHOICES and "project-partner" in ORIGIN_CHOICES

    def test_unknown_origin_is_rejected(self):
        import pytest
        with pytest.raises(SystemExit):
            self._args("accessioned-doc", "in", "--origin", "bogus")

    def test_accessioned_doc_default_is_unset_and_option_is_kept(self):
        from acr import cli
        a = self._args("accessioned-doc", "in")
        assert cli._build_batch_config(a, None).origin is None
        a = self._args("accessioned-doc", "in", "--origin", "donor")
        assert cli._build_batch_config(a, None).origin == "donor"

    def test_vendor_qc_defaults_to_vendor(self):
        from acr import cli
        a = self._args("vendor-qc", "in", "--profile", "x")
        assert cli._build_batch_config(a, [".mov"]).origin == "vendor"


class TestBundledData:
    def test_profiles_and_policies_are_found_from_any_working_directory(self, tmp_path, monkeypatch):
        from acr.policy import load_profile
        monkeypatch.chdir(tmp_path)
        for name in ("v210_quad_ntsc", "ffv1_mkv_ntsc", "ffv1_mkv_pal"):
            p = load_profile(name, DEFAULT_PROFILES_DIR, DEFAULT_MEDIACONCH_DIR)
            assert p.mediaconch_policy.is_file()

    def test_data_files_are_declared_as_package_data(self):
        text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
        assert "data/profiles/*.toml" in text and "data/MediaConch/*.xml" in text


class TestBlackVideoFlag:
    def test_off_by_default_in_both_modes(self):
        parser = build_arg_parser()
        assert parser.parse_args(["accessioned-doc", "in"]).detect_black_video is False
        assert parser.parse_args(["vendor-qc", "in", "--profile", "p"]).detect_black_video is False

    def test_flag_turns_it_on(self):
        parser = build_arg_parser()
        assert parser.parse_args(["accessioned-doc", "in", "--detect-black-video"]).detect_black_video is True
