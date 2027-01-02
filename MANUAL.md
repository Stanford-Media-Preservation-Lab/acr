# acr Manual

## Directory structure

```
acr/
├── bin/acr                  # thin wrapper for running without install
├── acr/
│   ├── cli.py                # argparse subcommands, dispatch
│   ├── config.py              # BatchConfig / VendorQCConfig / AccessionedDocConfig
│   ├── intake.py               # file discovery
│   ├── batch.py                 # ProcessPoolExecutor orchestration, resume
│   ├── deps.py                   # external tool presence checks
│   ├── logs.py                    # stdlib logging setup
│   ├── policy.py                   # policy profile (TOML) loading
│   ├── util.py                      # small parsing helpers
│   ├── tools/                        # subprocess wrappers, one per external tool
│   ├── analysis/                      # crosscheck, frame timing, pattern registry
│   ├── modes/                          # vendor_qc.py, accessioned_doc.py orchestration
│   └── report/                          # schema, CSV, JSON writer
├── (acr/data/profiles/      # bundled policy profile TOML files, installed with acr)
├── (acr/data/MediaConch/    # MediaConch policy XML files (referenced by profiles))
└── tests/
```

## CLI reference

### Shared flags (both modes)

| Flag | Default | Meaning |
|---|---|---|
| `input` | — | File or directory (scanned recursively) |
| `--extensions` | mode-dependent | Extensions to scan for |
| `--report-dir` | `./acr_reports` | Per-file JSON report directory |
| `--csv` | `<report-dir>/summary.csv` | CSV summary path |
| `--log-file` | timestamped | Run log path |
| `--workers` | none (one per file) | Parallel worker processes — **never guess this from CPU count**; this workload is typically I/O-bound. Measure your machine's real ceiling with `iostat -x 1` / `iotop` while increasing concurrency, don't assume one from core count. |
| `--resume` / `--no-resume` | resume on | Skip files with an existing, non-`TOOL_FAILURE` JSON report |
| `--full` | off | Include frame-level packet timing analysis (needed for VFR classification; reads the container's packet index, no pixel decoding, but still adds time on very large files) |

> **`--extensions` ordering:** it takes one or more values, so it greedily
> consumes whatever follows it on the command line — `--extensions .mov
> input_dir` reads `input_dir` as a third extension instead of the input
> path. Put the positional `input` argument *before* `--extensions`:
> `acr <mode> input_dir --extensions .mov .mp4`.

### `acr vendor-qc`

```
acr vendor-qc --profile NAME_OR_PATH [options] INPUT
```

| Flag | Default | Meaning |
|---|---|---|
| `--profile` | required | Bundled profile name (looked up in `--profiles-dir`) or a path to a standalone `.toml` file |
| `--profiles-dir` | `./profiles` | |
| `--mediaconch-dir` | `./MediaConch` | Used to resolve a profile's `mediaconch_policy` if given as a bare filename |
| `--strict-decode-check` | off | Also run the ffmpeg null-pass essence decode check. Off by default here — MediaConch + the crosscheck layer already carry most of the diagnostic weight, and a full decode of a large uncompressed master isn't free. |
| `--av-duration-threshold` | from profile | Override the profile's A/V duration-sync threshold (seconds) |

If `--extensions` isn't given, it's taken from the loaded profile's `container_extensions`.

VFR-taxonomy thresholds (`spin_down_zone`, `frame_anomaly_low_ratio`,
`frame_anomaly_high_ratio`) are **profile-only** — edit or copy a profile's
`[thresholds]` section to tune them, there's no CLI override. They were
originally exposed as top-level flags, but that overstated how broadly
applicable the tuning even is: the specific "tail-only anomaly" tuning came
from one vendor's 2" Quad/VTR/TBC signal chain, not a general-purpose knob
every run needs. See CLAUDE.md's "VFR taxonomy de-emphasis" entry.

### `acr accessioned-doc`

```
acr accessioned-doc [options] INPUT
```

| Flag | Default | Meaning |
|---|---|---|
| `--strict-decode-check` / `--no-strict-decode-check` | **on** | ffmpeg null-pass essence decode check. On by default here — it's this mode's main defense against essence-level corruption when there's no policy to check metadata against. |

By default **every file** under the input folder is examined, whatever its extension (donor material is heterogeneous, and a file with no extension or an unexpected one must not be missed). Only operating-system housekeeping files (`.DS_Store`, `._*` AppleDouble files, `Thumbs.db`, `.Spotlight-V100`, and similar) are set aside. A file that is not media at all (a `.txt` or `.xml` sidecar) is probed like any other and reported as an ffprobe failure. Pass `--extensions` to restrict the scan; vendor-qc's default list comes from the profile.

**Inventory:** before any file is examined, acr reads the basic attributes of every file (one ffprobe call each, headers only, nothing is decoded) and shows what is in the collection: a table of the files (up to 50 files) and, always, a "KINDS OF FILES" summary grouped by container, video and audio attributes, with the files ffprobe could not read named. The details for every file are written to `<report-dir>/inventory.csv` (size in bytes and in KB/MB/GB, container, duration, video codec, dimensions, frame rate, audio codec, channels, sample rate). The line after the summary says how long the scan took (for example `Read basic attributes of 31 file(s) in 4 s`), which shows whether reading each file twice (once here, once when it is examined) is worth avoiding on slow storage. `--no-inventory` skips it. On a terminal, acr then stops and asks `Examine these N file(s)? [y/n]:` and waits: `y` starts the examination, `n` (or Ctrl-C) ends the run with nothing examined and `inventory.csv` left in the report folder. There is no default answer, so pressing Enter just asks again. `-y`/`--yes` skips the question. When there is no terminal (scheduled or piped runs) acr never asks and goes straight on, so an unattended run cannot hang waiting. `--no-inventory` also removes the question.

**Excluding files:** `--exclude NAME` sets a file aside on purpose (a file name, a path relative to the input folder, or a wildcard such as `'*_hd_*.mkv'`; repeat the option for more). Excluded files are not examined, not inventoried, and are listed in `not_examined.csv` with the reason `excluded by operator (--exclude)`, so the report folder shows the file was set aside deliberately. A name that matches no file is reported as a warning so a typo cannot pass as success. Use it for files you will examine later under a different profile, or a very large file you do not want to re-run now.

**Files not examined:** every file a directory scan passes over (wrong extension, system file, or in `accessioned-doc` a plain text file such as a notes file or script) is listed with the reason in `<report-dir>/not_examined.csv`, and the log gives the count. In `accessioned-doc` a file is set aside as "plain text file, not media (judged by content)" when its first 8 KiB is readable UTF-8 text with no NUL bytes and its extension is not a known media extension; a text file named `.mov` is still examined and FAILED, because that is a damaged file. An empty file is examined (it fails the 0-byte check). The report folder itself is never scanned.

### `acr check-tools`

```
acr check-tools
```

Checks that ffmpeg, ffprobe, MediaInfo, MediaConch, ExifTool and checksum-tools are installed and
actually start, prints each version, and runs a small ffmpeg/ffprobe self-test
(encode, probe and decode a 0.2 s test clip). Exit code 0 if everything works, 3 if
not. Run it on each workstation before a batch, and after any `brew upgrade` or `apt upgrade`.

Both modes run the same check automatically before examining any file. If a tool
they need is missing or broken, the run stops with exit code 3 and **no file is
examined**. The tool versions found are recorded in every report (`tool_versions`).

## Check catalog

Decode failures are summarized, not pasted: the `essence_null_pass_*` details group ffmpeg's messages by component and text (memory addresses removed), count them, and show the most frequent first, for example `500 message(s), 1 distinct: prores: invalid frame header (x500)`. Harmless notes such as "Guessed Channel Layout" are ignored. A 0-byte file fails `file_not_empty`.

**`checksum_sidecar`** (both modes, on by default; `--no-checksum-check` turns it off): verifies the file against the checksum its sender recorded, so the report describes the file that was delivered and, later, the one in SDR. Each file is checked against `<filename>.md5` next to it (a symlinked file is checked against the sidecar next to the real file; `--sidecar-extension` changes `.md5`), with the lab's `checksum-tools`, which reads the common sidecar layouts (`hash  name`, `hash *name`, BSD `MD5 (name) = hash`, a bare hash, FastSum). The file is read once in full, so this adds a pass over the drive. A **mismatch** is a FAIL in both modes (`CHECKSUM_MISMATCH`: this is not the file the checksum describes). A **missing sidecar** is a FAIL in both modes (`CHECKSUM_SIDECAR_MISSING`): the lab's procedure is to generate sidecars for collections received without them before running acr, so a missing one means that step was skipped. Note what a lab-generated sidecar proves: that the file is unchanged since the lab generated it, not since the donor made it. A sidecar acr cannot read is a WARN saying the check was not performed. Before any file is examined, the files without sidecars are listed in the log and in `missing_checksums.csv` in the report folder, so you find out in seconds, not after hours; `--require-sidecars` stops the run (exit code 4, nothing examined) when any is missing. A `.md5` next to its file is set aside, not probed as media, and listed in `not_examined.csv` as "checksum sidecar for <file>". acr checks the file against the sidecar at the time it runs; it cannot see what SDR holds, so SDR's own fixity at accessioning is what closes the loop.

**`audio_timestamp_gaps`** (`--full`, both modes): reads each audio stream's packet timestamps (no decoding) and finds places where a packet starts more than 5 ms after the previous one ends. A capture can drop chunks of audio while video keeps running; the file still decodes, and container, codec and MediaConch checks pass, but audio samples are missing from the master, so any derivative that lays samples end to end (a transcode to MP4) loses sync after the first gap. The result names the audio stream, the number of gaps, the total missing time, and up to four bursts with their time ranges; it notes when every gap is a whole number of video frames, which points to the capture side. WARN (`AUDIO_TIMESTAMP_GAPS`), so an accessioned-doc file with only this finding is DOCUMENTED; raising it to a FAIL (FAILED / BLOCKING) is a per-pattern setting if the lab decides it should be. Matroska timestamps are rounded to 1 ms, so the 5 ms tolerance keeps rounding from reading as gaps. Overlaps are counted but not flagged on their own; when overlaps are about as common as gaps (R09's audio: 36,583 gaps and 60,787 overlaps) the timestamps themselves are unreliable, so the check is a `SKIP` that says so and points to `packet_timestamp_order`, instead of claiming missing audio.

**`packet_timestamp_order`** (with the strict decode check, on by default in accessioned-doc): copies the video and audio streams to the null muxer without decoding, as a remux would, and counts the backward timestamp steps (dts) ffmpeg reports per stream. A file can decode and play while its timestamps step backward (a replayed stretch, or an audio stream re-stamped by the capture tool); decoding never shows it, but remuxing and transcoding do. Backward steps give a WARN (`NON_MONOTONIC_TIMESTAMPS`) that names each stream and its count. If the copy cannot complete for another reason the check is a `WARN` saying it was not performed, with the reason. It reads the whole file once more, so large files take extra time.


### Shared (both modes) — `analysis/crosscheck.py`

| Check | What it does |
|---|---|
| `probe_integrity` | Surfaces ffprobe structural warnings/errors, suppressing known-benign patterns to INFO: AJA's "Unsupported codec with id 0" metadata-track notice, an empty data stream ("All samples ... have zero duration, stream set to be discarded"), and codec-parameter notices for embedded attachments (with the "Consider increasing the value for the 'analyzeduration'" line that follows each one). Anything else ffprobe says is a WARN naming the first line |
| `edit_list` | An edit list that begins where there is no key frame (ffprobe: "Missing key frame while searching for timestamp") — WARN, pattern `EDIT_LIST_MISSING_KEYFRAME`; players may start late or show a gray or frozen first frame |
| `extension_format_match` | File extension vs. MediaInfo/ffprobe's *detected* format — extension is never trusted for routing, only compared. ffprobe names a whole demuxer family (`matroska,webm` for `.mkv`/`.webm`/`.mka`, `mov,mp4,m4a,3gp,3g2,mj2` for every QuickTime/MP4 extension), so a table of known extensions (`EXTENSION_FORMATS` in `analysis/crosscheck.py`) says which names count as a match; an extension not in the table matches only if it appears in the detected name. A missing extension is a WARN |
| `container_codec_validity` | Flags a video stream whose container-level codec tag didn't resolve to a known codec (Frankenstein-file proxy) |
| `stream_video_count` / `stream_audio_count` | Stream inventory; multiple video streams flagged as `MULTI_VIDEO_STREAM` |
| `av_duration_sync` | Audio/video stream duration delta vs. threshold. Matroska streams have no `duration` field, so the stream's `DURATION` tag (written by the muxer when the file was closed) is used; a Matroska file with neither is a SKIP. A difference over 10% of the longer stream is a `FAIL` (one stream is truncated or missing content; R10: video 56.6 s, audio 113.1 s), smaller ones a `WARN` |
| `duration_declared` | The container (or a stream, or a Matroska `DURATION` tag) declares a duration. None anywhere is a `WARN` (`DURATION_NOT_DECLARED`): typically an MKV written without its Duration and Cues elements, so players cannot show the length and may not seek reliably. acr measures the real length by decoding, so its other checks still run |
| `frame_rate_declared` | The video stream's `avg_frame_rate` is a possible frame rate. Above 240 fps is a `WARN` (`IMPLAUSIBLE_FRAME_RATE`): the file's timing metadata is wrong (R10 declared 30000/1). `r_frame_rate` is not judged, because variable-rate files legitimately read 1000/1 or 90000/1 there |
| `aspect_ratio` | The coded size, the sample aspect ratio (SAR) and the declared display aspect ratio (DAR) agree. A `WARN` when the declared DAR differs from width x height x SAR by more than 3% (`ASPECT_RATIO_CONFLICT`: two statements in the file that cannot both be true), or when the SAR is outside 0.25 to 4, or the resulting picture shape is outside 0.4 to 3.0 (`IMPLAUSIBLE_ASPECT_RATIO`: plays stretched or squeezed), or when the SAR is not within 1.5% of any pixel shape standard video formats use (1:1, 10:11, 8:9, 40:33, 32:27, 59:54, 118:81, 12:11, 16:15, 16:11, 64:45, 54:59, 4:3, 3:2, 2:1) (`NONSTANDARD_PIXEL_ASPECT`: usually a stretched picture; may be intentional). A picture whose shown shape (the declared DAR, else coded size x SAR) is within 1.5% of none of the common video and screen shapes (1:1, 5:4, 4:3, 11:9, 3:2, 16:10, 16:9, 5:3, 1.85, 2:1, 2.2, 2.35, 2.39, 2.4, 21:9, 720x486, and the portrait forms) is a `WARN` (`NONSTANDARD_DISPLAY_ASPECT`, so DOCUMENTED): typical of a screen recording of a lassoed window or a hand-cropped export, recorded so the frame shape is on record. Unspecified values (`0:1`, absent) are not findings. Not yet checked: clean-aperture cropping and rotation side data |
| `video_content` | **Only with `--detect-black-video`** (a full extra decode of the video; off by default, because a program that is all black is usually caught later during description, and the lab's own vendors are told to flag such programs). ffmpeg `blackdetect` (intervals of 1 s or longer) over the first video stream. Black for 99% or more of the duration is a `WARN` (`VIDEO_ALL_BLACK`: no program video). A black leader, tail or gap is listed as an `INFO` interval list and does not change the file's status. |
| `audio_content` | **Always on** in both modes (a missed audio capture is a common delivery mistake; audio is cheap to decode, though the whole file is still read). Per audio stream, ffmpeg `silencedetect` (nothing above -50 dB for 1 s or longer) and `astats` levels. Silent for 99% or more of the duration in every audio stream is a `WARN` (`AUDIO_ALL_SILENT`; legitimate for a silent film). Leader, tail and gap silences are an `INFO` interval list only. A stream that is silent while another carries sound is noted at `INFO`. -50 dB is above the noise floor of the poor analog tapes the lab digitizes (ffmpeg's default is -60 dB); a track whose noise floor is higher still is not called silent. **Limit:** a dead track on a noisy analog copy (hiss peaking near -30 dBFS on VHS dubs, for example) is not silent by this test, so "no silence found" does not mean the track carries program; the check is most reliable for missing audio and failed exports in born-digital files, and the recorded levels let a reviewer judge the rest. **Levels:** the detail line gives the stream's peak level and its average (overall RMS) level in dBFS, and the JSON `value` holds `silent_intervals` plus `overall` and per-`channels` figures `peak_db` (highest sample), `rms_db` (average level over the whole stream, silent stretches included), `rms_peak_db` and `rms_trough_db` (loudest and quietest RMS windows); `null` means no signal (digital silence). |
| `audio_channels` | **Always on**, from the same audio pass. For each audio stream that has sound and two or more channels: is one channel dead, or does one drop out? **Dead channel** (`DEAD_AUDIO_CHANNEL`): its highest sample over the whole stream is at or below -80 dBFS while another channel carries sound. **Dropout** (`AUDIO_CHANNEL_DROPOUT`): one channel is at digital silence (every sample exactly zero) for 1 s or longer while another carries sound; the times are listed. Both are a `WARN` in stereo and an `INFO` note in streams of three or more channels, where an empty center, LFE or spare input is common. See "Reading the audio channel findings" below |
| `default_audio_track` | When a file has several audio streams and the default one (the flagged default, else the first) is silent throughout while another carries sound, a `WARN` (`DEFAULT_AUDIO_SILENT`): a player opens the silent track. |
| `media_complete` | **Always on**, for QuickTime/MP4 and Matroska. Is everything the header describes in the file? Nothing is decoded: acr reads the header itself and lists every packet with ffprobe. `FAIL` when the file is shorter than its header says (`MEDIA_TRUNCATED`), or when two or more video frames the header lists cannot be read (`MEDIA_MISSING`; one missing frame is an `INFO`). For audio, and for Matroska, the length is compared instead: over 1 s short is a `WARN`, over 10% a `FAIL`. Needed because ffmpeg decodes a file that was cut off between two packets without any complaint. Frames that an edit list hides are counted as present |
| `mkv_checksums` | **Always on** for Matroska in both modes. acr reads the whole file once and verifies the CRC-32 that ffmpeg and vrecord store with each part. A mismatch is a `FAIL` (`MKV_CRC_MISMATCH`) with the time of each damaged section. This is the only check that notices damage to PCM audio in an FFV1/MKV file, and it covers the picture too, so vendor-qc detects damaged FFV1 without `--strict-decode-check`. A file with no stored checksums (mkvmerge does not write them by default) is an `INFO`; if the structure is too damaged to follow, a `WARN` says from where. It tells which section is damaged (usually up to a few seconds), not which stream |
| `external_media` | QuickTime: the video or audio is in another file (a reference movie). `FAIL` (`EXTERNAL_MEDIA`) when this file is too small to hold it, `WARN` when it could hold it |
| `packet_overlap` | QuickTime/MP4: packets that use the same bytes as another packet, a `WARN` (`PACKET_OVERLAP`): a damaged index, or a section listed twice. Packets repeated only because of an edit list do not count |
| `edit_list_coverage` | QuickTime/MP4: an edit list that leaves out half or more of a track, or asks for more than 1 s past its end, is a `WARN` (`EDIT_LIST_HIDES_MEDIA`). A smaller trim of more than 1 s is an `INFO`, and so is a track joined from several pieces (R06: 3, R07: 17), which explains a frame count difference and backward timestamps at the joins |
| `movie_duration` | QuickTime/MP4: the duration of the whole file and of its longest track differ by more than 1 s and 1%, a `WARN` (`MOVIE_DURATION_MISMATCH`) |
| `trailing_bytes` | `INFO`: bytes after the end of the last part of the file |
| `frame_count_vs_duration` | Video stream's own `nb_frames` (or the `NUMBER_OF_FRAMES` tag some Matroska muxers write; ffmpeg-written MKV has neither, so this is a SKIP there and `--full` frame timing covers it) vs. `round(duration × fps)` — a difference of one frame either way is INFO (normal rounding at the end of the file); two or more is WARN, and `--full`'s frame-timing classification is what determines if it's benign or a real problem |
| `moov_atom` | Cross-checks moov-atom presence against MediaTrace's binary anatomy, for QuickTime/MP4-family containers |
| `cross_tool_duration` | MediaInfo's reported duration vs. ffprobe's — a mismatch is a truncation/partial-write signal |

### Reading the audio channel findings

- **A dead channel is often correct.** Many older tapes hold a mono program on one channel. The `WARN`
  records it; it does not mean the transfer is faulty. Compare with the source or its documentation.
- **A gap in all channels at once is not a `WARN`.** Edited programs commonly have exact digital silence between
  clips and under titles, so flagging every gap would mark many good files `DOCUMENTED`. Such gaps are listed
  in `audio_content` at `INFO`, with the words "digital silence, every sample exactly zero" when that is what they
  are. **The consequence:** a real loss of all the audio partway through a file is listed there but does not
  change the file's status. Read the `INFO` intervals when sound is expected throughout.
- **A dropout can be an edit.** A clip recorded with one microphone, or sound placed fully left or right, gives
  the same result as a lost channel. Listen at the listed times.
- **Digital silence does not come from an analog source.** Tape always has some noise, so exact zeros were
  written by software or by a capture with nothing arriving at the input.
- **What is missed:** a dead channel that carries noise above -80 dBFS (tape hiss, a noisy input) is
  not called dead; compare the per-channel `peak_db` and `rms_db` in the JSON. Dropouts shorter than 1 s are not
  reported. AC-3 audio decodes zeros as very faint noise, so dropouts and digital-silence gaps are not
  recognized in AC-3 (a channel dead throughout is).
- **Separate mono tracks are treated differently.** When left and right are stored as two mono streams instead
  of one stereo stream, a silent one is an `INFO` note, or a `WARN` only if it is the default track
  (`default_audio_track`).

In the JSON, the `audio_content` `value` also holds `digital_silence_intervals` (all channels at once) and
`channel_digital_silence` (per channel, numbered from 1).

### `--full` frame timing — `analysis/frame_timing.py`

Extracts every video packet's duration via `ffprobe -show_packets` (reads the
container's packet-duration index, no pixel decode) and classifies into:

- `NONE` — all frames nominal
- `TIMEBASE_ROUNDING` — two duration values differing by a tiny amount, no
  large anomalies (benign QuickTime muxer artifact; broadly applicable to
  any 29.97fps QuickTime file, not tied to any particular source equipment)
- `FINAL_FRAME_STRETCH` — exactly one anomalous frame, and it is the very last frame, lasting
  longer than normal but no more than 3x (`final_frame_max_ratio`). This is reported as **INFO** in
  both modes, so it is written into the report but does not change the file's status (PASS / CLEAN).
  Michael's decision (2026-12-28): it is how a capture that was stopped and finalized ends (seen on
  an FFV1/MKV vendor delivery, last frame 0.067 s against 0.033 s) and does not harm a transcode.
  Two or more odd frames at the end, a last frame longer than 3x, or a stretched frame anywhere else
  are still reported as below. `trim_duration_s` is the timestamp of that frame
- `SPIN_DOWN` — anomalous frames confined to the tail (`spin_down_zone`
  fraction through the file or later). The name and default profile values
  come from one specific cause (a VTR transport decelerating at end of
  tape), but the *classification itself* — tail-only vs. distributed — is a
  general positional heuristic, not exclusive to tape capture
- `DROPPED_FRAMES` — anomalous frames distributed throughout — genuine
  capture or transfer failure

**accessioned-doc** reports two harmless cases at **INFO**, so they are recorded but do not make a good file
`DOCUMENTED`: `TIMEBASE_ROUNDING`, and a single last frame that is under half the normal length
(`FINAL_FRAME_SHORT`, for example 0.0003 s against 0.0334 s, where a trim ended just inside a frame). In the
second case `frame_stats.classification` in the JSON still holds the general name `SPIN_DOWN`; the
`frame_timing` check says what was found. vendor-qc keeps both as WARN.

**vendor-qc** treats this as an actionable verdict (SPIN_DOWN/TIMEBASE_ROUNDING
→ WARN, DROPPED_FRAMES → FAIL, with a recommended remediation). **accessioned-doc**
only ever reports "VFR detected" generically — it never asserts spin-down vs.
drops, since donor material (raw camera cards, edited masters) may have
legitimately intentional VFR that tape-capture assumptions don't apply to.

### vendor-qc only

| Check | What it does |
|---|---|
| `video_codec` / `video_resolution` / `video_fps` / `video_timescale` / `video_bit_depth` / `video_field_order` | Direct ffprobe-based checks against the profile's `[video]` section |
| `audio[i]_codec` / `audio[i]_bit_depth` / `audio[i]_sample_rate` | Direct checks against the profile's `[audio]` section, per audio stream |
| `mediaconch_policy` | Runs the profile's referenced MediaConch policy XML |

### accessioned-doc only

| Check | What it does |
|---|---|
| `essence_null_pass_permissive` / `essence_null_pass_strict` | ffmpeg null-muxer decode, permissive (full warning log) then strict (`-xerror`, clean pass/fail). Catches bitrot/essence corruption that metadata checks miss — but **not** dropout-concealment or head-clog artifacts, which leave the file structurally decodable. |
| `ffv1_slice_crc` | FFV1 stores a checksum with every slice of every frame. A mismatch is a `FAIL` (`FFV1_CRC_MISMATCH`) with the times: the picture data changed after it was encoded. ffmpeg only prints a message and carries on, so neither null pass fails because of it. Up to 0.5.2 acr showed it at `INFO` and the file could read CLEAN |

(vendor-qc can also opt into the null-pass checks, `ffv1_slice_crc` included, via `--strict-decode-check`. **Without that
option vendor-qc does not verify FFV1's own checksums**; `mkv_checksums` still covers them when the file is Matroska.)

## Policy profile format

TOML, loaded via stdlib `tomllib` (no extra dependency). A profile generalizes
what would otherwise be hardcoded per-format policy constants, so a new vendor
format is "add a `.toml` + `.xml`," not new Python code.

```toml
[profile]
name = "v210_quad_ntsc"
description = "..."
container_extensions = [".mov"]
mediaconch_policy = "v210_quad_ntsc.xml"   # resolved against --mediaconch-dir if not absolute

[video]
codec = "v210"
width = 720
height = 486
fps_num = 30000
fps_den = 1001
timescale_multiple = 30000
bit_depth = 10
scan_type = "interlaced"
field_order = ["bb", "bt"]

[audio]
codec_prefix = "pcm"
bit_depth = 24
sample_rate = 48000
min_streams = 1

[thresholds]
av_duration_threshold_s = 1.0
av_delay_threshold_s = 0.001
spin_down_zone = 0.97
frame_anomaly_low_ratio = 0.5
frame_anomaly_high_ratio = 1.5

[capture_quirks]
apply_cropping_zero = true   # pass -apply_cropping 0 on every ffmpeg read of this format
```

`[profile]`, `[video]`, `[audio]`, `[thresholds]` are required sections;
`name`/`description`/`container_extensions`/`mediaconch_policy` are required
keys in `[profile]`. Missing keys within `[video]`/`[audio]` simply skip that
one check rather than erroring — a profile doesn't have to specify every
possible attribute.

The bundled reference profile is `profiles/v210_quad_ntsc.toml`, seeded from
the 2" Quad vendor delivery investigation that motivated this tool. Its
MediaConch policy (`MediaConch/v210_quad_ntsc.xml`) is a **placeholder** —
see the warning comment in that file; it hasn't been confirmed against a
known-good delivery file.

## Known pattern library

`analysis/patterns.py` — a registry of recurring anomaly signatures, each
with a default (vendor-qc) severity, an optional accessioned-doc override, a
cause, and a remediation. Detectors set `CheckResult.pattern_id` when they
match one of these; severity is resolved per-mode at report-assembly time.

| Pattern ID | vendor-qc | accessioned-doc | Cause |
|---|---|---|---|
| `VFR_TAIL_ARTIFACT` | WARN | WARN | VTR head spin-down |
| `VFR_TIMEBASE_ROUNDING` | WARN | INFO | Non-multiple-of-30000 timescale |
| `FINAL_FRAME_SHORT` | (not used) | INFO | Trim or export ending just inside a frame |
| `VFR_GENUINE_DROPS` | FAIL | WARN | Dropped frames during capture |
| `FAKE_10BIT_LSHIFT` | FAIL | WARN | 8-bit source left-shifted to 10-bit (**detector deferred to v1.1**) |
| `EXTENSION_FORMAT_MISMATCH` | WARN | WARN | Renamed/mislabeled file |
| `CONTAINER_CODEC_MISMATCH` | FAIL | FAIL | Codec invalid for declared container |
| `MISSING_MOOV_ATOM` | FAIL | FAIL | Incomplete/aborted write |
| `STREAM_DURATION_MISMATCH` | WARN | WARN | Truncation, mux error |
| `MULTI_VIDEO_STREAM` | WARN | WARN | Accidental duplicate stream |
| `MEDIA_TRUNCATED` / `MEDIA_MISSING` | FAIL | FAIL | Copy, download or capture that stopped early; index pointing at nothing |
| `EXTERNAL_MEDIA` | FAIL | FAIL | QuickTime reference movie |
| `PACKET_OVERLAP` | WARN | WARN | Damaged index, section listed twice |
| `EDIT_LIST_HIDES_MEDIA` | WARN | WARN | Heavy trim, damaged edit list |
| `MOVIE_DURATION_MISMATCH` | WARN | WARN | Header not updated after an edit |
| `FFV1_CRC_MISMATCH` / `MKV_CRC_MISMATCH` | FAIL | FAIL | Storage or transfer damage |
| `DEAD_AUDIO_CHANNEL` | WARN | WARN | Mono program on one channel (normal), or a lost channel |
| `AUDIO_CHANNEL_DROPOUT` | WARN | WARN | One-channel clip in an edit, or a channel lost during capture or export |

## Output schema

**Per-file JSON** (`<report-dir>/<stem>_qc.json`). When another file already has that report name (the same
name in another folder, or with another extension, as on camera cards and discs), the report is
`<stem>_<8 characters>_qc.json`, where the characters come from the file's full path. The `file` field
and the CSV's `file_path` and `report_file` columns say which report belongs to which file. Resume reuses a
report only if it was made for the same full path and the file still has the same size. **Use one
`--report-dir` per collection:** the default, `./acr_reports`, is in whatever folder acr is started from, so
runs started from the same place share it, and `summary.csv`, `inventory.csv` and `not_examined.csv` are
overwritten by each run. Two discs or drives that mount under the same name cannot be told apart by path:
give each its own report folder. Example:
```json
{
  "tool": "acr v0.1.0",
  "acr_commit": "e468678...",
  "mode": "vendor_qc",
  "profile": "v210_quad_ntsc",
  "timestamp": "...",
  "file": "...",
  "file_size": 12345,
  "file_size_human": "12.35 KB",
  "origin": "vendor",
  "file_status": "WARNING",
  "worst_check_status": "WARN",
  "remediation": [],
  "checks": [{"name": "...", "status": "...", "detail": "...", "value": null, "pattern_id": "VFR_TAIL_ARTIFACT"}],
  "frame_stats": {"total_frames": 0, "classification": "SPIN_DOWN", "trim_duration_s": 12.34, "...": "..."},
  "matched_patterns": ["VFR_TAIL_ARTIFACT"],
  "error": null,
  "tool_versions": {"ffprobe": "7.1.6", "ffmpeg": "7.1.6", "mediainfo": "25.04", "mediaconch": "25.04", "exiftool": "13.10"}
}
```

Note: raw MediaInfo/ffprobe/MediaTrace/ExifTool dumps are **not** persisted
to the JSON report (kept in memory for the run that produced them only) —
this keeps report files small across a large batch; `checks` + `frame_stats`
capture what's needed for review.

**Commit.** `acr_commit` is the exact git commit of the acr code that made the report, in every
JSON report and CSV row. The version number alone is not enough: a branch build and a release can
share one. It ends in `-dirty` when acr ran from a source checkout whose `acr/` folder had uncommitted
changes, and is `null` when it could not be determined (or the report predates this field). A report
reused by resume keeps the commit of the run that made it, so a `summary.csv` can show more than one.
`acr --version` and `acr check-tools` print the short form.

**Origin.** `--origin vendor|donor|project-partner|educational-distributor|other`
records where a batch came from, in every JSON report and CSV row, so reports can be
filtered by origin later. `vendor-qc` defaults to `vendor`; `accessioned-doc` leaves it
unset (`null`) unless given. The labels are one list in `acr/config.py`
(`ORIGIN_CHOICES`) and are expected to change once the repository managers weigh in.

**File status.** Each *check* is `PASS`, `WARN`, `FAIL`, `SKIP` or `INFO`. Each *file*
gets one word for its whole examination, so a check `FAIL` is never confused with a
file-level result (`file_status`; `worst_check_status` keeps the worst single check):

| Mode | Word | Meaning |
|---|---|---|
| accessioned-doc | `CLEAN` | every check that applies to this file ran and found nothing |
| accessioned-doc | `DOCUMENTED` | no check failed; at least one WARN (including a check that could not run) |
| accessioned-doc | `FAILED` | at least one check failed |
| vendor-qc | `PASS` / `WARNING` / `BLOCKING` | the same three levels; BLOCKING means the delivery should not be accepted as is |

`FAILED` is a classification, not a decision: a file with decode errors may still be
partly playable, or the only copy that exists, and whether to accession it is for
the person doing the accessioning. Every `FAILED` or `BLOCKING` file carries a
`remediation` list in its JSON report, one line per failed check (from the pattern
library when the finding is a known pattern, otherwise a note to decide case by
case).

A check that *should* have run but could not (a tool errored or timed out) is a
`WARN` that says "this check was NOT performed", so the file cannot read `CLEAN`.
It is not a `FAIL`, because a tool erroring does not prove the file is damaged. A
`SKIP` is for a check that does not apply (no audio stream, not a QuickTime file)
or cannot be measured (R09's timestamps are too irregular to measure audio gaps);
it never changes the file status.

`file_status` can also be `TOOL_FAILURE` (a worker crash — subprocess timeout,
missing binary, unexpected exception — isolated to that one file; never treated as
a completed run for resume purposes). It is outside both sets of words.
Reports written before this change used `overall_status` (`PASS`/`WARN`/`FAIL`);
they are still read for resume.

A tool that cannot run (missing shared library, killed by a signal, exit 126/127)
is a `TOOL_FAILURE`, not a `FAIL` of the file: it says nothing about the file, so
the file is not examined and is retried on the next run. Because a decoder
crash on a damaged file looks the same as a crash caused by a broken install, acr
reports both as "could not finish examining this file", and does not call the file
good or bad.

The same applies when the file itself goes away: acr notes the file's size and modification time before examining it, and if the file is unreadable or different afterwards (a drive unplugged, a share disconnected, a file replaced mid-run) the result is a `TOOL_FAILURE` instead of a report of read errors, and the file is examined again on the next run. A drive that is reconnected and returns the file at the same size before the examination ends cannot be told apart from a normal run; if a drive was disturbed during a run, check the file being examined at that moment.

**CSV summary** — one row per file: `filename, mode, [profile,] origin, file_status,
file_size_bytes, video_codec, width, height, fps_rational, audio_codec,
audio_sample_rate, frame_analysis_done, anomalous_frame_count,
anomalous_frame_type, trim_duration_s, matched_patterns, error, acr_commit, file_path,
report_file`.

## Key design decisions

- **Structured JSON + CSV + stdlib `logging`, not a hand-rolled text log.**
  `srw`/`vdg` use a hand-rolled `write_log()` because their resume systems
  depend on re-scanning log text for step-completion markers. `acr` resumes
  by checking whether a file's JSON report already exists, so that
  constraint doesn't apply — stdlib logging levels map directly onto check
  severities (FAIL→ERROR, WARN→WARNING).
- **`ProcessPoolExecutor`, not `srw.batch`'s `ThreadPoolExecutor`.** `srw
  batch` parallelizes whole `srw run` subprocesses (already separate OS
  processes). `acr` dispatches per-file tool calls from within one Python
  process, so real parallelism needs a process pool.
- **No hardcoded parallelism default.** `--workers` defaults to one slot per
  file, never a CPU-count-derived guess — this workload is typically
  I/O-bound and the real per-machine ceiling has to be measured, matching
  this lab's existing convention in `srw batch --max-parallel`.
- **The VFR taxonomy (`analysis/frame_timing.py`) is a fresh reimplementation**
  of the logic developed in `smpl_qc_v210.py` for the original 2" Quad
  vendor delivery investigation, not an import of that standalone script.
  This keeps `acr` self-contained and leaves open whether `smpl_qc_v210.py`
  and its companion scripts (`smpl_transcode_ffv1.py`, `qt_timescale_fix.py`)
  get folded into `acr` later or stay standalone — that decision hadn't been
  made as of v1.
- **accessioned-doc never asserts SPIN_DOWN-vs-DROPPED_FRAMES as a verdict.**
  That distinction is tape-digitization domain knowledge (a VTR transport
  decelerating vs. a capture system silently concealing a dropped frame);
  arbitrary donor material (raw camera cards, edited masters) may have
  genuinely intentional VFR that those assumptions don't fit, so accessioned-doc
  reports the detection generically and lets a human decide.
- **`mediaconch_policy` checks run one file per worker, not batched across
  the whole delivery** the way `srw`'s `validate_files_against_policy()`
  batches many files into one CLI call. `acr`'s architecture parallelizes at
  the file level (one `ProcessPoolExecutor` worker handles one file
  end-to-end), which is a different shape than `srw run`'s single-threaded,
  batched-CLI-call optimization. For very large deliveries, a future
  pre-pass that batches MediaConch calls before per-file dispatch could be
  worth adding — not done for v1.

## Known issues

- `MediaConch/v210_quad_ntsc.xml` is an unverified placeholder — see the
  warning comment at the top of that file. No known-good v210 Quad delivery
  file has been run against it to confirm the MediaInfo field names/values
  it checks (`Format`, `Width`, `Height`, `BitDepth`, `ScanType`) actually
  match what MediaConch reports for this codec.
- Fake-bit-depth detection (`FAKE_10BIT_LSHIFT`) has no detector yet — the
  pattern is registered but nothing sets it. Deferred to v1.1 (needs numpy,
  the only dependency this would add).
- A resumed/skipped file's CSV row has blank codec/resolution columns, since
  those come from the in-memory probe data, which isn't persisted to the
  JSON report. That file's own JSON report has the full detail.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `FATAL ERROR: a required tool is missing or not working` | A tool is missing (`MISSING`) or installed but broken (`BROKEN`, e.g. a Homebrew library upgrade left ffmpeg unable to start — `brew upgrade` / `brew reinstall`). `acr check-tools` shows which. |
| `FATAL ERROR: required tool(s) not found on PATH` | Install the listed tool(s) — see [INSTALL_MACOS.md](INSTALL_MACOS.md)/[INSTALL_UBUNTU.md](INSTALL_UBUNTU.md) |
| `Policy profile 'X' not found` | Check `--profiles-dir`, or pass a direct path to a `.toml` file |
| `mediaconch_policy: WARN ... Policy file not found` | The profile's `mediaconch_policy` filename doesn't resolve against `--mediaconch-dir` — check the profile's `[profile] mediaconch_policy` value and that the XML exists in `MediaConch/` |
| A file's frame-timing check is `SKIP` | `--full` wasn't passed, or `ffprobe -show_packets` failed for that file (check the run log) |
