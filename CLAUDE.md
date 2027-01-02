# acr — Claude Code Context

> **Naming:** acr (Accession Condition Report) was called `sqc` up to v0.3.0, and
> its no-spec mode was `donor-triage` (now `accessioned-doc`; `donor-triage`
> remains a hidden alias). The history below was edited to use the new names;
> the GitHub repository is renamed to `acr` separately, after the rename
> branch is merged (see v0.4.0 entry).

Context for continuing development on this project. For usage/install docs
see [README.md](README.md), [MANUAL.md](MANUAL.md), [INSTALL_MACOS.md](INSTALL_MACOS.md),
[INSTALL_UBUNTU.md](INSTALL_UBUNTU.md).

## What this is

`acr` (package `acr`) is a batch quality-control CLI for the Stanford Media
Preservation Lab (SMPL), covering three real-world intake scenarios: (1)
outsourced vendor tape digitization (2" Quad, 1" Type C, sometimes 1/2" EIAJ)
that must conform to a written spec — **`acr vendor-qc`**; (2) donor
collections and institutional-partner collection addenda (including raw
camera cards), which have no spec but must be well-formed before
accessioning — **`acr accessioned-doc`**. Per an explicit user decision, donor
and partner-addendum material share one mode rather than three, since the
distinction was judged too subtle to warrant a separate mode.

Cross-platform (macOS + Ubuntu), like `vdg` — unlike `srw`, which is
Ubuntu-only because RAWcooked/mkvtoolnix have no macOS path.

## Origin

Two prior threads fed into this tool's design:

1. **`video_diagnostic_tool_design.md`** (referred to below as "Doc A") — an
   earlier design conversation for a similarly-scoped tool (there called
   "videodx"): a 5-layer analysis stack (MediaInfo/ffprobe/MediaTrace/ExifTool
   cross-check → MediaConch policy → ffmpeg null-pass → fake-bit-depth
   detection), a known-pattern library, and JSON-first per-file reporting.
2. **`SMPL_VendorQC_ClaudeCode_Context.md`** (referred to below as "Doc B")
   plus three working reference scripts (`smpl_qc_v210.py` v1.0.2,
   `smpl_transcode_ffv1.py` v2.0.9, `qt_timescale_fix.py` v1.0.0) built to
   handle one specific vendor delivery problem: ~110 v210 QuickTime files
   from 2" Quad digitization, half flagged VFR by MediaInfo. That
   investigation is the intellectual core this tool generalizes from — see
   "The VFR three-way taxonomy" below.

`acr` unifies these into one installable tool, sibling to this lab's other
3-letter pipx tools ([cta](https://github.com/michaelangeletti/cta),
[srw](https://github.com/michaelangeletti/srw), [vdg](https://github.com/michaelangeletti/vdg)).

## Current state

At **v0.5.2**. Both modes are implemented end-to-end and verified against
real local files (see "Verification done so far" below).

- **Matroska checksums (branch `mkv-checksums`, 2027-01-02, after `media-complete`).** `tools/mkv_checksums.py` walks the
  Segment and verifies every CRC-32 with zlib; mismatch FAIL (Michael's yes), always on in both modes. Before this, one
  changed byte of PCM audio in an FFV1/MKV read CLEAN: FFV1's checksums cover the picture only, and ffmpeg does not report
  Matroska's. Not done through `mediaconch -mc` because at its default parse speed it skips most of a large file (a
  flipped byte in a 1.6 GB file passed, version 23.07). Only top-level parts are checked; nested CRCs are not looked for.
- **Missing media and FFV1 checksums (branch `media-complete`, 2027-01-02, after `real-file-fixes`).** Found by
  damaging small MOV, MP4 and MKV files according to two old notes of Michael's on format validation.
  - A faststart MOV/MP4, or any MKV, cut off between two packets read CLEAN: ffmpeg stops at the end without an
    error. `tools/container_layout.py` reads the header (top-level boxes and a few `moov` fields; the EBML
    Segment size), `ffprobe.get_packet_map` lists all packets, `analysis/media_complete.py` compares them (pure).
    Checks: `media_complete`, `external_media`, `packet_overlap`, `edit_list_coverage`, `movie_duration`,
    `trailing_bytes`. It is not a format validator on purpose: brand, flag, nesting and cardinality rules are
    often broken by files that play, and would push good donor files to DOCUMENTED.
  - `-ignore_editlist 1` is passed for the mov family only; other demuxers refuse it. Overlaps are only looked for in
    the mov family, because packet positions in MPEG and laced Matroska legitimately coincide.
  - FFV1 slice checksum errors were shown at INFO and the file could be CLEAN, because ffmpeg exits 0 even with
    -xerror. Now `ffv1_slice_crc` FAIL. vendor-qc only sees them with `--strict-decode-check`, which is off by default.
  - Matroska's own CRC-32 elements were not verified at this point; see `mkv-checksums` above.
  - **R06 and R07 explained.** Their video is stored in 3 and 17 pieces joined by an edit list (the audio in one), with
    0.6 s and 4.3 s of video left out. That gives the 2 and 16 backward steps, the +18 and +129 frames and the
    32 repeated packets of R06; the earlier idea that a section was written twice is wrong. The H.264 decode
    errors are separate: at 2110 s in R06 they are the same with the edit list ignored.
  - Seen, not changed: an ordinary trimmed MP4 and a variable-rate MP4 get the `frame_count_vs_duration` WARN.
- **Three fixes from the first mixed real collection (branch `real-file-fixes`, 2027-01-02, after 0.5.2).** 10 files,
  286 GB: 8 CLEAN, 1 DOCUMENTED, 1 FAILED. (1) The DOCUMENTED one was false: ffprobe follows each "(Attachment: none)"
  line of an FFV1/MKV with a "Consider increasing ... 'analyzeduration'" line, which was not on the benign list. It is
  now judged with the line before it, so after a real audio or video stream it is still a WARN. (2)
  `DEAD_CHANNEL_PEAK_DB` -90 to -80: unused inputs on three 8-channel captures held converter noise peaking at
  -84.3 to -84.9 dBFS and were not called dead. (3) The `frame_count_vs_duration` WARN no longer says frame_timing
  "classifies the cause": on R06 and R07 frame_timing passed and the backward timestamps were the real clue.
  Open: the FAILED one is an H.264 file with one damaged frame in 9,587; whether that should be FAILED is undecided.
- **v0.5.2 (2027-01-02): `record-commit`, `dead-channel`, `report-names` and `benign-timing-info` merged to `main`**
  on Michael's yes. Test media run before the merge (2f53711, ffmpeg 7.1.6, `--full`, R06 and R07 excluded): 35 files,
  12 CLEAN, 13 DOCUMENTED, 10 FAILED, each as predicted. Not yet run: vendor-qc on this code, and a full run of R06/R07.
- **Two harmless timing findings are INFO in accessioned-doc (branch `benign-timing-info`, 2026-12-30).** Michael
  wants good donor files kept out of DOCUMENTED. `VFR_TIMEBASE_ROUNDING` (test file 25) and a single short last
  frame, `FINAL_FRAME_SHORT` (R03: 0.0003 s against 0.0334 s), found on the first `--full` run of the test media.
  vendor-qc keeps both as WARN: the short frame is recognized in `modes/accessioned_doc.py`, not in the classifier.
- **Files with the same name shared one report (fixed on branch `report-names`, 2026-12-30).** Reports were named
  from the stem alone, so `tape1/VTS_01.mov` and `tape2/VTS_01.mp4` overwrote each other, and resume skipped a
  never-examined file as complete with the other file's result. Now `report_path_for` gives the second file
  `<stem>_<hash of full path>_qc.json` (the first keeps the plain name, so old report folders still resume),
  `load_json_report` returns a report only for the same absolute path, and resume also requires the same file
  size. JSON `file` is now always absolute; the CSV has `file_path` and `report_file`.
- **Dead channel and channel dropout (branch `dead-channel`, 2026-12-30).** `audio_channels` check
  (`check_audio_channels` in `content.py`), patterns `DEAD_AUDIO_CHANNEL` and `AUDIO_CHANNEL_DROPOUT`. Michael's
  decisions: gaps of digital silence in *all* channels stay INFO, labeled as digital silence, because edited
  programs have them and good donor files should not become DOCUMENTED in large numbers; one channel dead or
  dropping to zero while another carries sound is WARN in both modes for stereo, INFO for three or more
  channels. The consequence (a real loss of all audio partway through does not change the status) is
  written in MANUAL. A second `silencedetect` (-150 dB, `mono=1`) in the same ffmpeg pass finds exact zeros;
  no extra decode (27.3 s against 26.2 s for one hour of 24-bit stereo). Samples must be converted to
  double first: on s16 samples `silencedetect` rounds a -120 dB threshold to 0 and finds nothing. Dead means a
  peak at or below -90 dBFS rather than -inf, because an AC-3 dead channel decodes at about -101 dBFS. Checked
  on generated files (PCM in MOV and MKV, AAC, AC-3, MP2, FLAC) with ffmpeg 6.1.1 and 7.0.2, same results; AC-3
  dropouts are not detected. Audio check run on
  R01-R11/T26 (ffmpeg 4.4.2, 2026-12-30): no dead-channel or dropout WARN on any. No real file with either fault
  has been tried yet.
- **Commit recorded in every report (branch `record-commit`, 2026-12-30).** `acr/commit.py`: a checkout or
  editable install asks git (`-dirty` when `acr/` has uncommitted changes); a built copy (pipx) has
  `acr/_commit.py`, written by `setup.py` during the build. JSON `acr_commit`, CSV column `acr_commit`,
  `acr --version`, `acr check-tools` and the log. A resumed report keeps its own commit.
- **PAL/NTSC full-width shapes were flagged as odd (fixed on branch `pal-aspect-shapes`, 2026-12-30).** A real v210 PAL file (720x576, SAR 787:720, DAR 787:576, MediaInfo says 4:3) came out `NONSTANDARD_DISPLAY_ASPECT` at 1.366:1: the pixel aspect passed (787:720 is within 0.04% of the standard 59:54) but a full 720-sample SD raster at a standard pixel aspect shows at 1.365 (PAL 59:54, 12:11; NTSC 10:11) or 1.82 (anamorphic 16:9), which were not in `STANDARD_SHAPES`. Added `SD_RASTER_SHAPES` (eight exact combinations of 720 x standard SAR / height, matched at 0.3% so a hand-cropped shape beside them is still flagged); raising the general tolerance or adding 1.365 to the list would have swallowed the 1.354 screen-recording test shape. Found when Michael compared the report with MediaInfo's 4:3.
- **v0.5.1 (2026-12-30): `silence-black-detection` merged to `main`.** Michael chose to bump from 0.5.0 because reports stamped 0.5.0 came from code without the aspect-ratio check, plain-text set-aside, `duration_declared`, audio silence/levels, opt-in black scan and the black-parser fix. New since 0.5.0: `aspect_ratio` (four WARN patterns), plain-text set-aside by content, `duration_declared`, audio silence plus `astats` levels always on (-50 dB), `--detect-black-video`, `default_audio_track`. Real-file results: cataloged R01-R11/T26 run (R10 audio is digital silence, peak/average no signal; R11 black VHS with hiss at -52.6 dBFS peak, -72.4 average; no false silence on R01-R09, T26).
- **Black parser dropped negative start times (fixed 2026-12-30).** A real VHS-sourced MPEG-2 file (R11, 5:52, all black) gave `black_start:-0.0667333`; `parse_black` accepted only unsigned numbers, so the file read PASS "No black intervals". Now signed and clamped to 0, as `parse_silence` already was. The defaults (pic_th 0.98, pix_th 0.10) were fine: every sampled frame of that file was 99-100% black pixels. Found by running blackdetect by hand and noticing acr and a hand-made grep both skipped the same line.
- **Audio silence/levels always on, black picture opt-in (`silence-black-detection`, 2026-12-30).** Michael: scanning for all-black programs is not worth the time by default (the lab's vendors are told to flag them; a black-and-silent program from a donor might be accessioned and purged years later during description), but audio silence is worth checking by default because a missed audio capture is a common delivery mistake. So the `silencedetect` pass runs for every file in both modes, independent of `strict_decode_check`, and `--detect-black-video` (`BatchConfig.detect_black_video`, default off) turns on the `blackdetect` video decode. Test file 24 therefore reads CLEAN unless that flag is given. The same audio pass runs ffmpeg `astats` and records peak, average (overall RMS), RMS peak/trough per stream and channel in the `audio_content` JSON `value` (a dict now: `silent_intervals`, `overall`, `channels`) and in the detail line; `null` = -inf. Possible later additions on the same data: a dead-channel finding from the per-channel figures, and EBU R128 loudness (`ebur128`).
- **Black and silence detection (branch `silence-black-detection`, 2026-12-29).** Michael chose it next. `acr/analysis/content.py` (pure parsing and interpretation, `tests/test_content.py`) and `acr/tools/ffmpeg_content.py` (ffmpeg runs): one `blackdetect` decode of the first non-cover-art video stream and one `silencedetect` decode per audio stream (separate so a finding names its stream), Intervals of 1 s or longer; a stream is "empty" at 99% coverage. All black = `VIDEO_ALL_BLACK` WARN; all audio silent = `AUDIO_ALL_SILENT` WARN; default audio silent while another stream has sound = `DEFAULT_AUDIO_SILENT` WARN (covers test file 13); leaders, tails and gaps are INFO interval lists with the full list in the JSON `value` and never change the status (test file 25 must stay CLEAN). Thresholds are constants at the top of `content.py` (-50 dB, 1 s; Michael, 2026-12-30: analog noise floors on poor tapes sit above ffmpeg's default -60) for later moving into profiles. Checked against ffmpeg-made files (leader, all black, two tracks, silent tail) on ffmpeg 6.1. Michael's test media run (2026-12-29): 13, 23, 24 DOCUMENTED, 25 CLEAN with intervals, as expected. That run showed two problems, fixed: a file with no declared duration (test file 20) made both checks WARN "duration not available", so the total now falls back to the decoded length from ffmpeg's `time=` (`parse_decoded_duration`, scans run with `-stats_period 30`); and the interval list printed inside the log line (`CheckResult.__str__` now prints scalar values only). Also new: `duration_declared` / `DURATION_NOT_DECLARED` (WARN) when neither container nor stream declares a duration, which is what makes test file 20 DOCUMENTED today; the seek probe is still not built. Not yet on real collections.
- **Aspect-ratio check and plain-text set-aside (2026-12-29, after 0.5.0, unreleased).** `check_aspect_ratio` (`aspect_ratio`, both modes): declared DAR vs width x height x SAR (3% tolerance, `ASPECT_RATIO_CONFLICT`), implausible SAR (outside 0.25-4) or picture shape (outside 0.4-3.0) (`IMPLAUSIBLE_ASPECT_RATIO`), and a SAR within 1.5% of none of the standard video pixel aspects (`NONSTANDARD_PIXEL_ASPECT`, added after test file 21, 320x240 SAR 7:4 DAR 7:3, passed the first version), all WARN; `NONSTANDARD_DISPLAY_ASPECT` (Michael, 2026-12-29: a shown shape within 1.5% of no common video/screen shape, e.g. a screen recording of a lassoed window, is worth DOCUMENTED even if harmless; list `STANDARD_SHAPES`, tunable); unspecified SAR/DAR (`0:1`, absent) not a finding. Michael chose it as the first unbuilt check (test file 21). Not yet: clean-aperture cropping and rotation side data. `intake.is_plain_text`: in accessioned-doc (no extension filter) a file whose first 8 KiB is NUL-free UTF-8 text and whose extension is not a known media extension is set aside in `not_examined.csv` as `REASON_TEXT` (Michael, 2026-12-29: "set aside by content"). A text file with a media extension is still examined; empty files are examined. A checksum manifest with no matching file (e.g. `checksums.md5`) is now set aside this way instead of examined. Not run on a real collection yet.
- **Inventory before examination (`md5-sidecars`, 2026-12-29).** Michael wants technicians with a large
  mixed folder to see "what kinds of files do we have?" right after starting a run. `acr/inventory.py`
  runs one ffprobe per file (headers only) after discovery and before any check, writes
  `<report-dir>/inventory.csv` (size in bytes and human, container, duration, video/audio attributes,
  unreadable files flagged with the ffprobe message on one line), prints a vdg-style FILES FOUND table
  for up to 50 files (`INVENTORY_TABLE_MAX_FILES`, Michael's choice), and always prints KINDS OF FILES
  (grouped by container, video, audio; biggest first; unreadable files named). `--no-inventory` skips
  it. Scan threads: `--workers` if given, else capped at 32 (`INVENTORY_MAX_THREADS`) because each ffprobe
  holds open pipes and macOS allows 256 open files by default; that is an OS safety limit, not a speed
  setting, so it does not conflict with the no-hardcoded-parallelism rule. After the inventory acr asks `Examine these N file(s)? [y/n]` (Michael, 2026-12-29): no default,
  blank asks again, `n`/Ctrl-C/EOF exit 0 with nothing examined; `-y/--yes` and a non-terminal stdin skip the
  question so scheduled runs never hang (`cli.confirm_examination`). Each file is probed again
  when examined; the scan time is printed after the summary so we can decide from real numbers whether to reuse the scan result (it would mean keeping ffprobe's stderr, passing the result to the workers, and re-probing unreadable files). Not yet run on a real collection.
- **`--exclude` (`md5-sidecars`, 2026-12-29).** Michael: the drive was unplugged during the largest HD file (283.57 GB) of the BAVC run; the HDCAM files (four, found later: `dh267sp5486`, `dy586gq0449` (24000/1001 progressive), `zt667fm2020` and `ry178kd1604` (117 GiB, 47:32, 1920x1080 tff, BT.709, two stereo PCM tracks, timecode from Matroska tags, written by Lavf); not three as first thought) will BLOCK against `ffv1_mkv_ntsc` and need an HD profile, so he does not want to re-run them now. `--exclude NAME` (repeatable; name, relative path or wildcard) sets files aside, listed in `not_examined.csv` as `excluded by operator (--exclude)` (`intake.REASON_EXCLUDED`); a pattern matching nothing is a warning (`Discovery.unmatched_excludes`). 
- **Drive pulled mid-file produced a false BLOCKING (`md5-sidecars`, 2026-12-29).** On the 40-file BAVC run the drive was unplugged while `ry178kd1604_pm.mkv` was being examined: its report held `ffprobe_probe FAIL ... No such file or directory`, status BLOCKING, and the resume run skipped it as complete (only the nine files after it became TOOL_FAILURE and were retried). Fix: `batch._run_worker_safe` records the file's size and mtime before the examination and, if the file is unreadable or differs afterwards, replaces the report with TOOL_FAILURE (`_changed_while_examined`), so resume redoes it. Limit: a drive that returns before the check ends with the same size leaves read errors in the checks; that case is not detected.
- **Human-readable file size (`md5-sidecars`, 2026-12-29).** JSON gets `file_size_human` (e.g.
  `"403.75 MB"`) beside the exact `file_size` in bytes; the CSV gets a `file_size_human` column beside
  `file_size_bytes`. Decimal units (1 GB = 1,000,000,000 bytes, as the macOS Finder shows them), not
  binary; bytes stay the value for machines. Old reports without the field still load.
- **Startup banner (`md5-sidecars`, 2026-12-29).** Same form as vdg (read from its source):
  `Stanford Media Preservation Lab` / `Accession Condition Report, v0.5.0, December 2026` / `----` /
  `----`, colored only on a terminal. Printed at the start of every command (not for `-h` or
  `--version`) and written at the top of each log file. `acr/banner.py`; the month and year are
  `__release_date__` in `_version.py` and must be updated with each release.
- **Progress bar shows the running file (`md5-sidecars`, 2026-12-28).** The tqdm bar only moved when
  a whole file finished, so with `--workers 1` on 25-minute files it sat at 0% and looked frozen.
  Workers now keep a small status file (file name, start time, last finished check) in a temp folder;
  the main loop polls every second and shows e.g. `name_pm.mkv 12:34 (after mediaconch_policy)` on the
  bar (`batch.read_running` / `format_running`; `schema.progress_callback` is the hook, called from
  `FileReport.add`). It shows the last check finished, not the one running, and no percentage inside
  a long check such as the strict decode. A failing display can never change a result.
- **Single stretched last frame is INFO, not WARN (`md5-sidecars`, 2026-12-28).** A BAVC FFV1/MKV
  file had one final frame of 0.067 s against 0.033 s and nothing else irregular. Michael suspects
  how vrecord ends the file (he saw a recent vrecord issue; I could not read the comment, and the
  issue I could read, #1026, is about 200-500 ms A/V length mismatches) and decided it should be
  noted in the report but leave the file CLEAN unless a transcoding problem is found.
  New classification `FINAL_FRAME_STRETCH` (one anomalous frame, the last, over 1.5x and up to 3x
  normal), pattern `FINAL_FRAME_STRETCH` severity INFO, both modes. Anything else at the tail is
  still `SPIN_DOWN` (WARN). To be checked against more of the 40 files: if many have it, that is
  itself information.
- **Wrong trim point on Matroska (fixed on `md5-sidecars`, 2026-12-28).** `trim_duration_s` was the
  sum of per-frame durations before the first anomalous frame. Matroska stores durations rounded to
  whole milliseconds (0.033 s for 0.033367 s), so over ~42,600 frames the sum fell ~16 s short:
  a BAVC file reported 1406.658 s for a frame whose timestamp is 1422.314 s, and following that
  trim point would have cut ~16 s of real video. It now uses the packet timestamp
  (`get_video_packet_timing`, `classify_frame_timing(..., pts=)`), falling back to the sum only
  without timestamps. QuickTime durations are exact, which is why the v210 work never showed it.
  The VFR_TAIL_ARTIFACT WARN itself on that file is one final frame of 0.067 s against 0.033 s.
- **Bundled profiles were not installed (fixed on `md5-sidecars`, 2026-12-28).** Defaults were
  `./profiles` and `./MediaConch` relative to the current folder and not in the package, so
  `acr vendor-qc --profile ffv1_mkv_ntsc` failed anywhere but the repo folder. Both folders moved to
  `acr/data/` and are declared as package data; `DEFAULT_PROFILES_DIR`/`DEFAULT_MEDIACONCH_DIR`
  in `config.py`. Found on the first real BAVC run; vendor-qc had never been run from outside the repo.
- **Checksum sidecars / chain of custody (branch `md5-sidecars`, 2026-12-28).** Michael:
  sidecars must be present and verified so the file acr examines is the file that is in SDR. The
  BAVC delivery has `<name>_pm.mkv` + `<name>_pm.mkv.md5`, written by the vendor (not vrecord).
  acr calls the lab's `checksum-tools` CLI (required tool, in pre-flight and `acr check-tools`;
  installed with system pip on workstations, so not importable from acr's pipx venv) instead of
  hashing itself. `checksum_sidecar` check in both modes: mismatch = FAIL; missing = FAIL in
  both modes (Michael, 2026-12-28: collections received without sidecars always get them
  generated before acr runs, so a missing one is a skipped step); unreadable sidecar = WARN. checksum-tools exits 0 when there is no sidecar, so the printed text
  decides, and it is run with `-c /nonexistent` to ignore `~/.checksum-tools`. Files without
  sidecars are listed up front (`missing_checksums.csv`); `--require-sidecars` exits 4;
  `--no-checksum-check` and `--sidecar-extension` exist. `.md5` files next to their file are set
  aside in `not_examined.csv` ("checksum sidecar for ..."), which settles part of the open
  sidecar design question.
- **Matroska stream durations (merged 2026-12-28).** ffprobe gives MKV
  streams no `duration`, only a `DURATION` text tag, so `av_duration_sync` and
  `frame_count_vs_duration` silently SKIPped on every MKV and R10 read CLEAN with its audio/video
  comparison never run. `stream_duration()` / `stream_frame_count()` in `analysis/crosscheck.py`
  fall back to the tags (`DURATION`, `NUMBER_OF_FRAMES`, case-insensitive). Checked against
  ffmpeg-written MKV and on R10: video ends at 56.5 s (1,695 frames), audio runs 113.1 s, so the
  video is missing its second half. Michael chose (2026-12-28) to make a mismatch over 10% of the
  longer stream a FAIL (smaller stays WARN) and to flag implausible `avg_frame_rate`
  (`frame_rate_declared`, `IMPLAUSIBLE_FRAME_RATE`; R10 declares 30000/1).
- **`--origin` (merged 2026-12-28).** Optional label for where a batch came
  from (vendor / donor / project-partner / educational-distributor / other), written to every
  JSON report and CSV row. Prompted by the repository managers' "file origin" idea (SMPL / SDR /
  vendor / depositor); Michael said to build it now and let Geoff and the managers change the
  labels later, which is one list (`ORIGIN_CHOICES` in `config.py`). vendor-qc defaults to
  `vendor`.
- **File-level status words (merged 2026-12-28).** A check is PASS/WARN/FAIL/SKIP/INFO;
  a file is now accessioned-doc `CLEAN` / `DOCUMENTED` / `FAILED` or vendor-qc `PASS` /
  `WARNING` / `BLOCKING` (`file_status` in the JSON and CSV; `worst_check_status` keeps the old
  value). Michael chose FAILED over UNUSABLE on 2026-12-28 because it classifies and does not
  sound like an instruction to reject (he is the one who decides what is accessioned). Every
  FAILED/BLOCKING file carries a `remediation` list. A check that should have run but could not
  is a WARN, not a SKIP, so such a file cannot be CLEAN; SKIP means "does not apply".

- **v0.5.0 (2026-12-29): everything built on `md5-sidecars`, merged to `main`.** Michael chose to bump
  from 0.4.0 because reports stamped 0.4.0 had come from several different code states, and a report must
  trace to the exact tool that made it. New since 0.4.0: checksum sidecar verification via checksum-tools
  (`--no-checksum-check`, `--require-sidecars`, `--sidecar-extension`, `missing_checksums.csv`), bundled
  profiles and MediaConch policies installed with the package, Matroska stream durations and trim point from
  packet timestamps, `FINAL_FRAME_STRETCH` as INFO, running-file progress bar, startup banner, human-readable
  file size, inventory with `inventory.csv` and the `[y/n]` question (`-y/--yes`, `--no-inventory`),
  `--exclude`, TOOL_FAILURE when a file vanishes or changes during its examination, and a summary line
  that separates files FAILED/BLOCKING only for a missing sidecar (`cli.only_missing_sidecar`).
  Test media check (`acr_test_media`, 2026-12-29): 16 of 25 rows of `expected_results.tsv` match; 4 differ
  because later decisions superseded the file (05, 07, 08, 17); 5 need checks not built yet (13, 20, 21, 23,
  24 — see "Planned future work").

- **v0.4.0: rename sqc → acr (no feature changes).**
  - Package, console script, `bin/` wrapper, default report folder
    (`acr_reports`), log file prefix, temp-dir prefix, report `tool` string and
    docs renamed. Mode `donor-triage` is now `accessioned-doc` (internal id
    `accessioned_doc`, JSON `mode` value `accessioned_doc`); `donor-triage`
    is kept as a hidden CLI alias that prints a note and runs `accessioned-doc`.
  - Pattern field `triage_severity` renamed `accessioned_doc_severity`.
  - Install URLs in INSTALL_*.md now point to
    `Stanford-Media-Preservation-Lab/acr` (the correct org; they previously
    said `michaelangeletti/...`). That URL works only after the GitHub
    repository is renamed from `sqc` to `acr`, which is done by Michael
    after this branch is merged.

- **v0.3.0: vrecord-derived MediaConch policies, per-rule failure output, test media.**
  - Replaced the placeholder `MediaConch/v210_quad_ntsc.xml` with a policy
    assembled from vrecord's policy fragments (CC BY 4.0), and added
    `MediaConch/ffv1_mkv_ntsc.xml` / `ffv1_mkv_pal.xml` with matching
    `profiles/*.toml` (no QuickTime/AJA-specific `timescale_multiple` or
    `capture_quirks`). The FFV1/Matroska policies include the `scope="mmt"`
    CRC checks on the top-level structural elements, which catch improperly
    finalized or truncated MKV files.
  - `tools/mediaconch.py::get_policy_failures()` runs MediaConch with `-fx`
    and parses each failing rule; `check_mediaconch_policy()` now returns one
    `CheckResult` per failing rule with the actual value found, instead of a
    single truncated text blob.
  - `scripts/make_test_media.sh` generates 10 synthetic v210/MOV clips from
    ffmpeg lavfi color bars covering PASS/FAIL/WARN cases for the vendor-qc
    checks. VFR tail/drops are best sourced from real delivery files.
  - **Version is single-sourced** in `acr/_version.py`; `__init__`, `cli`
    (`--version`), the report's `TOOL_VERSION`, and `pyproject.toml` (via
    `[tool.setuptools.dynamic]`) all read it. Before this, v0.3.0 shipped
    with the version still hard-coded as 0.2.0 in four places.

- **v0.2.0: VFR taxonomy de-emphasis + a real gap fix, both from user
  feedback after using v0.1.0 for a day.**
  - **VFR taxonomy de-emphasis.** Michael flagged that `--spin-down-zone`/
    `--frame-anomaly-low-ratio`/`--frame-anomaly-high-ratio` as top-level
    `vendor-qc` CLI flags overstated how general-purpose that tuning is —
    the specific "tail-only anomaly" behavior came from one vendor's
    isolated 2" Quad/VTR/TBC signal chain, not something every run needs a
    knob for. He was explicit that acr's job is *diagnosis* (is this file
    valid, what's wrong, does the file need flagging and the vendor or
    donor told), not remediation — the fix scripts
    (`smpl_transcode_ffv1.py`/`qt_timescale_fix.py`) are a separate concern,
    and the detection/reporting side of that work (which he does want to
    keep) shouldn't have dragged this much CLI surface along with it.
    - Removed the three flags from `add_vendor_qc_arguments()` (`cli.py`)
      and the matching fields from `VendorQCConfig` (`config.py`). Those
      thresholds are now profile-only — `modes/vendor_qc.py::process_file()`
      reads them straight from `profile.thresholds`, no CLI override layer
      for them anymore (only `--av-duration-threshold` still overrides,
      since A/V sync tolerance isn't VFR-taxonomy-specific).
    - Kept `classify_frame_timing()` and all three classification buckets
      exactly as they were — the *positional heuristic* (tail-only vs.
      distributed anomalies) is generically useful and not really tape/VTR-
      specific; only the CLI-level prominence and the "VTR head spin-down"
      framing needed adjusting, not the underlying detection. Reworded
      MANUAL.md's `SPIN_DOWN` description to make that distinction explicit
      (name/defaults come from one cause; the classification logic is
      broader than that one cause).
    - `--full` (frame-level packet timing analysis) is unchanged and still
      recommended generally — Michael specifically said he likes that part.
  - **Real gap found from Michael's own QC checklist:** a file with no
    extension at all (`ext == ""`) was silently `SKIP`ped by
    `check_extension_format_match()` instead of being flagged — it fell into
    the same "extension or format_name unavailable" branch as a genuine
    probe gap. A missing extension is itself worth a WARN
    (`EXTENSION_FORMAT_MISMATCH`), distinct from "we don't know the detected
    format" (still SKIP). Fixed and added test coverage
    (`test_missing_extension_warns_with_pattern`).
  - See "Planned future work" below for the rest of Michael's lunchtime
    checklist (general + QuickTime/MP4-specific checks) — sorted there by
    how much new design/implementation each actually needs, not yet built.

- **v0.1.0:** Initial implementation.
  - Shared engine (`analysis/crosscheck.py`): cross-tool comparison
    (MediaInfo/ffprobe/MediaTrace/ExifTool), container/essence integrity
    (moov atom presence via MediaTrace, extension/format mismatch,
    container/codec validity, stream inventory, A/V duration sync,
    frame-count-vs-duration sanity, cross-tool duration comparison).
    Adapted from `smpl_qc_v210.py`'s `check_integrity()`/`check_container()`/
    `check_timecode_track()`, generalized to not assume a specific
    codec/resolution/fps policy or a `tmcd` timecode track's presence.
  - VFR three-way taxonomy (`analysis/frame_timing.py`): a **fresh
    reimplementation** of `smpl_qc_v210.py`'s `analyze_frame_durations()`
    (same algorithm/thresholds), not an import of that script — see "Key
    design decisions" for why. `classify_frame_timing()` is a pure function
    shared by both modes; each mode's orchestrator interprets the resulting
    classification with different severity (see below).
  - Known pattern library (`analysis/patterns.py`): a plain registry of 9
    `Pattern` entries from Doc A's table, each with a default (vendor-qc)
    severity and an optional accessioned-doc override.
  - `vendor_qc` mode: direct ffprobe-based technical-attribute checks
    against a loaded `PolicyProfile`'s `[video]`/`[audio]` sections
    (generalized from `smpl_qc_v210.py`'s `check_video_stream()`/
    `check_audio_streams()`), a MediaConch policy check (`tools/mediaconch.py`
    ported from `srw`'s proven `run_mediaconch()`/
    `validate_files_against_policy()`), and full-severity VFR taxonomy
    interpretation.
  - `accessioned_doc` mode: shared engine + reduced-severity VFR interpretation
    (never asserts SPIN_DOWN-vs-DROPPED_FRAMES) + an ffmpeg null-pass essence
    check, on by default (this mode's main defense against corruption with
    no policy to check metadata against).
  - Policy profiles are TOML (`policy.py`, stdlib `tomllib`), generalizing
    `smpl_qc_v210.py`'s hardcoded `POLICY_DEFAULTS` dict so a new vendor
    format is "add a `.toml` + `.xml`," not new Python code. Bundled
    reference profile: `profiles/v210_quad_ntsc.toml`.
  - Batch orchestration (`batch.py`): `ProcessPoolExecutor`, resume-by-
    existing-JSON-report (not log-text parsing), per-file `TOOL_FAILURE`
    isolation so one bad file never halts a batch. `--workers` has no
    hardcoded default (see [[no-hardcoded-parallelism-limits]] / this lab's
    standing rule) — `None` means one worker slot per file.
  - Logging uses stdlib `logging`, not the hand-rolled `write_log()`
    convention `srw`/`vdg` use — see "Key design decisions."
  - (Superseded in v0.3.0, see above.) `MediaConch/v210_quad_ntsc.xml` was a **placeholder**, not a verified lab
    policy — no MediaConch XML for the 2" Quad delivery spec existed among
    the source documents (Doc B describes the policy as a Python dict, not
    a MediaConch policy file). Flag to the user whether a real one exists
    elsewhere before relying on it for an actual accept/reject decision.
  - Fake-bit-depth detection (`FAKE_10BIT_LSHIFT`) is registered in the
    pattern library but has no detector yet — deferred to v1.1 (needs
    numpy, the only dependency this would add; none of this lab's other
    pipx tools currently carry it).

## Verification done so far

Smoke-tested end-to-end via the actual installed CLI (not just unit tests)
against a real local `.mov` file (`/System/Library/Photos/Resources/
PXFooterAnimation.bundle/.../PXFooterAnimationLightWithAlpha.mov` — an HEVC
QuickTime file, useful precisely because it's *not* v210, so it exercises
the FAIL paths):
- `acr accessioned-doc --full` produced a correct JSON report, CSV row, and log;
  correctly caught a real HEVC parameter-set decode failure via the strict
  null-pass check (`essence_null_pass_strict` → FAIL) — the file has genuine
  VPS/SPS/PPS issues, not a synthetic test case.
- `acr vendor-qc --profile v210_quad_ntsc --full` correctly rejected the same
  file against every video/audio policy check (wrong codec, resolution, fps,
  bit depth, field order) and the MediaConch policy XML parsed and ran
  without error.
- Resume-by-JSON-existence confirmed: a second run against the same input
  skipped the already-processed file.
- An initial version of `check_probe_integrity()` (ported near-verbatim from
  `smpl_qc_v210.py`) produced a false-positive FAIL against this file — 612
  ffprobe warning-level lines (HEVC decoder chatter: "Unexpected extra rep
  formats") didn't contain the literal substrings "warning"/"deprecated"
  that the original script's severity heuristic checked for. Fixed by
  defaulting to WARN instead of text-sniffing, since `check_probe_integrity`
  is only ever called with stderr from a probe that already returned exit 0
  — see the docstring in `analysis/crosscheck.py`.
- Not yet tested: an actual v210 file from a real 2" Quad delivery (none
  were available in this session) — the bundled profile/policy and the VFR
  taxonomy logic should be re-verified against one when available, per the
  approved plan's verification section.

## Key design decisions

- **Thoroughness over speed (Michael, 2026-12-29).** Run time is not a priority: the cleaner technical
  metadata that reaches the repository is worth whatever a full `--full` run costs. Do not trade a check's
  completeness or independence for speed (for example, reusing the inventory's ffprobe result in the
  examination would save seconds per file at the price of staleness and coupling, so it stays unbuilt unless
  the printed scan time shows a real problem). Reliability problems caused by speed, such as the
  contention timeouts with many workers, are fixed by running less in parallel, not by weakening checks.

- **One place for the version: `acr/_version.py`.** It has no imports so
  setuptools can read it statically; everything else imports from it. This
  matters because each report is stamped with the tool version, and a report
  must be traceable to the exact tool state that produced it.
- **Structured JSON + CSV + stdlib `logging`, not `srw`/`vdg`'s hand-rolled
  `write_log()`.** Those tools' resume systems depend on re-scanning log
  text for step-completion markers; `acr` resumes by checking whether a
  file's JSON report already exists, so that constraint doesn't apply, and
  `smpl_qc_v210.py` already proved stdlib logging + JSON + CSV works well
  for this exact problem shape.
- **`ProcessPoolExecutor`, not `srw.batch`'s `ThreadPoolExecutor`.** `srw
  batch` parallelizes whole `srw run` subprocesses (already separate OS
  processes, so threads suffice). `acr` dispatches per-file tool calls from
  within one Python process, so real parallelism needs a process pool.
- **No hardcoded parallelism default** — `--workers` defaults to one slot
  per file, mirroring `srw.batch`'s own `max_workers = args.max_parallel or
  len(jobs)` pattern. This lab's standing rule: measure the real per-machine
  I/O ceiling with `iostat`/`iotop`, don't guess from CPU count.
- **VFR taxonomy is a fresh reimplementation, not an import of
  `smpl_qc_v210.py`.** The user hadn't decided whether those three scripts
  get folded into `acr` or stay standalone; a fresh, independently-testable
  `classify_frame_timing()` function keeps that decision open — either a
  later import of `smpl_qc_v210.analyze_frame_durations` or the reverse
  (that script importing from `acr`) is a drop-in swap, not a rewrite.
- **accessioned-doc never asserts SPIN_DOWN-vs-DROPPED_FRAMES.** That
  distinction is tape-digitization domain knowledge; arbitrary donor
  material may have genuinely intentional VFR the taxonomy's tape-capture
  assumptions don't fit, so accessioned-doc reports detection generically and
  defers the call to a human.
- **MediaConch checks run one file per worker**, not batched across a whole
  delivery the way `srw`'s `validate_files_against_policy()` batches many
  files into one CLI call — a consequence of parallelizing at the file
  level rather than `srw run`'s single-threaded-but-batched-CLI-call shape.
  Worth revisiting with a pre-pass batching step for very large deliveries;
  not done for v1.
- **`analysis/crosscheck.py`'s `check_probe_integrity()` defaults unclassified
  ffprobe stderr to WARN, not FAIL** (see "Verification done so far" above)
  — a deliberate improvement over the pattern it was adapted from, since
  `accessioned-doc`'s whole point is handling heterogeneous, unpredictable
  files where format-specific decoder chatter shouldn't be mistaken for
  structural failure.

## Known issues and investigations

- **Directory scans and files not examined (fixed on branch `files-not-examined`).** `intake.discover()` now returns the files to examine and a list of everything passed over, with the reason; the CLI writes that list to `<report-dir>/not_examined.csv` and logs the count. `accessioned-doc` defaults to examining every file (no extension filter), setting aside only OS housekeeping files (still listed); `vendor-qc` still filters by the profile's `container_extensions` but now lists what it skipped. The report folder is never scanned. Open: non-media files (sidecars) are probed and shown as ffprobe failures; what acr should do about them (pre-flight checks, directory layout rules) is still a pending design discussion.
- **`MediaConch/v210_quad_ntsc.xml` is unverified** (v0.3.0 replaced the original with a vrecord-derived policy; this entry describes the original, and nothing recorded here shows the new one run against a real 2" Quad delivery either) — translated from
  `smpl_qc_v210.py`'s `POLICY_DEFAULTS` dict into MediaConch rule syntax
  (mirroring `srw/MediaConch/WAV_policy.xml`'s structure), but never run
  against a known-good v210 Quad delivery file. Confirm the MediaInfo field
  names/values it checks are correct before relying on it for a real
  accept/reject decision.
- **No real v210 test file was available during initial development** — all
  smoke testing used a non-v210 (HEVC) `.mov` to exercise the FAIL paths.
  The VFR taxonomy's SPIN_DOWN/DROPPED_FRAMES/TIMEBASE_ROUNDING
  classification logic is a faithful port of `smpl_qc_v210.py`'s proven
  algorithm, but hasn't been re-verified end-to-end against real tape
  digitization output through `acr` itself.

## Development approach

- Iterative, incremental — this is a from-scratch build; features were
  built in dependency order (shared engine → accessioned-doc → policy/vendor-qc
  → pattern library → docs → tests) and smoke-tested against real local
  files at each stage rather than only unit-tested.
- Preserve all existing logic when adding features — changes should be
  surgical, matching `vdg`/`srw`'s stated convention.
- Only pure functions and parsing/classification logic get unit tests;
  anything that shells out to a real external tool is tested with
  `subprocess.run` mocked, not invoked for real — matching `srw`/`vdg`'s
  explicit, deliberate testing convention. Validate real-tool integration
  manually against real or synthetic files.
- Source and output directories should stay separate, matching the other
  lab tools' hard-learned convention (not directly applicable to `acr`
  since it doesn't write derivative media, but `--report-dir` should still
  not be pointed at the input directory).

## Planned future work

### Michael's 2026-07-15 checklist (general + QuickTime/MP4 checks)

Not yet built — captured here so it isn't lost, sorted by how much new
design/implementation each needs rather than in the order given. "Other
container/codec types" was left as an open "???" in the original list —
still needs a first pass at what's worth checking for MXF, MKV, WAV, etc.

**Quick wins (mostly new logic over data acr already probes, no new tooling):**
- File-size-vs-declared-stream sanity — compute an expected minimum size
  from `bit_rate` × duration (per stream or format-level) and flag when
  actual file size is far below that. This is also the practical detector
  for a QuickTime **reference movie** (an alias/pointer `.mov` with no real
  media data, just resource references to external files) — those files
  are typically tiny relative to their claimed duration, so this one check
  covers both the general "does file size make sense" question and the
  QuickTime-specific reference-movie case, without needing separate logic.
- DAR/SAR/PAR/coded-vs-display-dimension consistency — ffprobe already
  reports `width`/`height`, `sample_aspect_ratio`, `display_aspect_ratio`,
  and clean-aperture `Frame Cropping` side data (see `vdg`'s CLAUDE.md,
  which hit exactly this) in the probe data `acr` already has; just needs
  a new check comparing them for internal conflicts.
- Per-stream (not just whole-file) decodability — right now the null-pass
  (`tools/ffmpeg_null.py`) decodes everything together; running it once per
  stream (`-map 0:v:0` / `-map 0:a:N`) would identify *which* stream fails
  rather than just "something in this file didn't decode."
- Obsolete/at-risk codec flagging (e.g. Sorenson, Cinepak, Indeo — decode
  fine today, real long-term support risk) — this is a `analysis/patterns.py`
  registry addition (a maintained codec-name lookup list + a new pattern
  entry), not new tooling; fits the existing architecture directly.
- `EXTENSION_FORMAT_MISMATCH`'s missing-extension case was an existing gap,
  already fixed in v0.2.0 (see "Current state" above) — worth noting here
  since it came from this same checklist.

**Needs real design work before implementing:**
- **A/V interleaving order** (all video chunks dumped first, then all audio
  at the end, instead of properly interleaved for streaming/scrubbing) —
  requires parsing per-track chunk offsets (`stco`/`co64`) out of the moov
  atom and checking whether video/audio chunk byte-offsets actually
  alternate through the file or sit in two segregated blocks. MediaTrace's
  XML output exposes box/atom structure but not obviously in a
  ready-to-diff per-track-offset-sequence form — needs investigation into
  whether MediaTrace surfaces this at a usable level of detail, or whether
  a lightweight direct box parser is needed.
- **Broken chunk-offset tables** (`stco`/`co64` entries pointing past EOF or
  into garbage, from bad sectors or a truncated transfer) — same
  investigation as above: need to confirm whether MediaTrace exposes raw
  `stco`/`co64` values, or whether validating "every chunk offset is within
  the actual file's byte length" needs a small dedicated MP4 box-walker
  module. If MediaTrace doesn't expose this cleanly, this is the one item
  on the whole list that might justify a new dependency or a hand-rolled
  binary parser.

**Open question, not yet decided:** the general checklist puts "is the
container/codec decodable" as a baseline check, which is currently the
`ffmpeg_null` essence check — opt-in for `vendor-qc` (`--strict-decode-check`,
default off) because a full decode of a large uncompressed master isn't
free. Worth revisiting whether `vendor-qc` should default this on too, or
whether MediaConch + the crosscheck layer are judged sufficient there and
the full decode stays accessioned-doc's job. Not changed yet — flag to Michael
next time this comes up.

### Michael's longer-term wishes (2026-12-29)

- A **graphical progress and status display**, not a GUI: acr stays a terminal command, and a
  display shows files identified, what is happening during processing, job status, a summary at the
  end, and collected notes about the WARN and FAILED files. Michael (2026-12-29): a full GUI "might be
  overkill". Motivation: hourly staff may join this year and may not be comfortable in a terminal.
  After Jan 28. Options not yet chosen: (a) a text-mode display in the terminal (a dependency such as
  Rich); (b) a self-contained HTML status page written into the report folder, refreshed during the
  run and final at the end, which would also serve as the readable summary for the repository
  managers. Not started; avoid over-investing in the current terminal output.
- Progress inside a long check (for example a percentage during the strict decode, from ffmpeg's
  own progress output). The bar currently shows the file, its clock and the last finished check.

### Checks the test media expects that are not built (2026-12-29)

`acr_test_media/expected_results.tsv` (Michael's test folder, not in the repo) expects these, and acr reports
each file CLEAN today. Priority not yet chosen; feature freeze is Jan 22.
- `21_odd_display_aspect.mp4`: DAR/SAR/coded-size conflict: BUILT 2026-12-29 (`aspect_ratio`), to be confirmed on the file itself.
- `13_silent_default_audio_track.mp4`: BUILT 2026-12-29 (`default_audio_track`), to be confirmed on the file.
- `20_mkv_no_cues.mkv`: decodes sequentially but seeking is poor (needs a seek probe).
- (BUILT 2026-12-29, to be confirmed on the files, see `video_content`/`audio_content`) `23_audio_all_silent.mp4`, `24_video_all_black.mp4`, `25_black_silent_leader_then_program.mp4`: content
  checks (peak below a floor for the whole duration; all sampled frames black) that must report a black or
  silent leader as intervals without calling the file muted or black. ffmpeg `silencedetect`/`blackdetect`
  are candidates. The expected file says vendor-qc should WARN, accessioned-doc DOCUMENTED.
- `03_truncated_no_moov.mp4` is FAILED through the generic `ffprobe_probe` failure; the expected pattern name
  `MISSING_MOOV_ATOM` is not attached because ffprobe fails before the MediaTrace moov check runs.
- Rows 05, 07, 08 and 17 of that file predate later decisions (strict decode error and checksum mismatch are
  FAIL, a missing sidecar is FAIL, an unreadable sidecar is WARN, an A/V mismatch over 10% is FAIL) and should
  be updated to the current rules.

### Everything else

- Verify `MediaConch/v210_quad_ntsc.xml` against a real 2" Quad delivery
  file, or confirm whether a real, already-in-use lab policy exists
  elsewhere that should replace this placeholder.
- Fake-bit-depth detection (`FAKE_10BIT_LSHIFT`) — numpy-based LSB sampling
  for lossless/uncompressed 10-bit codecs (v210, FFV1 10-bit, uncompressed
  10-bit MXF). Deferred because it's vendor-qc-only, narrow in applicable
  codecs, and would be this tool's first non-`tqdm` dependency.
  ExifTool-driven encoder-provenance pattern matching beyond raw metadata
  capture (e.g. known-bad Handbrake version fingerprints) — also deferred
  until real report data shows what's worth automating.
- Additional policy profiles for 1" Type C and outsourced 1/2" EIAJ — the
  schema supports them today; they need this lab's own written vendor
  specs first, which didn't exist in hand during initial development.
- A possible pre-pass MediaConch batching step ahead of per-file dispatch,
  for very large vendor deliveries (see "MediaConch checks run one file per
  worker" above).
- A decision on whether `smpl_qc_v210.py`/`smpl_transcode_ffv1.py`/
  `qt_timescale_fix.py` get folded into `acr` or stay standalone — left
  open by design (see "Key design decisions").

## Tools & ecosystem

- **ffprobe/ffmpeg** — container/stream metadata, packet-duration index
  reads (no decode), and the null-muxer essence-corruption check.
- **MediaInfo** — "reported metadata" lens; JSON output mode.
- **MediaConch** — policy conformance checks (`vendor-qc` only) and
  MediaTrace ("binary anatomy" lens) via `--Mediatrace`/`-mt` — confirmed
  locally there's no separate MediaTrace binary.
- **ExifTool** — embedded metadata/encoder-provenance lens; currently
  surfaced raw, no pattern-matching built on it yet.
- **tomllib** (stdlib, 3.11+) — parses policy profiles; no third-party
  dependency added for this, matching `srw`'s same justification for its
  batch TOML config.
- **tqdm** — batch progress reporting; matches `vdg`'s existing dependency,
  no new one added.
- **[cta](https://github.com/michaelangeletti/cta)**,
  **[srw](https://github.com/michaelangeletti/srw)**,
  **[vdg](https://github.com/michaelangeletti/vdg)** — sibling SMPL pipx
  tools; `acr` was packaged to match their structure (pyproject.toml +
  console-script entry point, `bin/` thin wrapper, README/MANUAL/INSTALL
  doc split, CLAUDE.md context file).
