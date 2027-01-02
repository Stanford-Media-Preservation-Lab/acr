"""Known pattern library — recurring anomaly signatures.

A plain registry list, not a plugin/metaclass system: adding a new recognized
pattern (a new vendor format surfaces a new recurring artifact) is one new
Pattern(...) entry, no engine changes. Detectors in analysis/crosscheck.py and
analysis/frame_timing.py set CheckResult.pattern_id when they match one of
these; mode orchestrators (modes/vendor_qc.py, modes/accessioned_doc.py) resolve
severity via get_pattern() at report-assembly time, so vendor-qc-vs-accessioned-doc
severity divergence is a table lookup, not duplicated branching logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Pattern:
    pattern_id: str
    default_severity: str  # WARN | FAIL — used by vendor-qc
    accessioned_doc_severity: Optional[str]  # override for accessioned-doc; None = same as default_severity
    description: str
    cause: str
    remediation: str
    mode_scope: str  # "both" | "vendor_qc"

    def severity_for_mode(self, mode: str) -> str:
        if mode == "accessioned_doc" and self.accessioned_doc_severity is not None:
            return self.accessioned_doc_severity
        return self.default_severity


PATTERN_REGISTRY: list[Pattern] = [
    Pattern(
        "VFR_TAIL_ARTIFACT", "WARN", None,
        "VFR confined to the last frames only",
        "Digitization capture tail artifact (VTR head spin-down); common with "
        "2\" Quad and other tape formats",
        "Trim trailing anomalous frames during transcode; verify audio duration integrity",
        mode_scope="both",
    ),
    Pattern(
        "FINAL_FRAME_STRETCH", "INFO", None,
        "The last video frame lasts longer than the others (a single frame, up to 3x normal)",
        "Most likely how the capture was stopped and the file finalized; the picture content is "
        "unaffected and nothing is missing",
        "No action required; noted so the report is complete",
        mode_scope="both",
    ),
    Pattern(
        "VFR_TIMEBASE_ROUNDING", "WARN", "INFO",
        "Alternating 1001/1002 tick pattern throughout, no large anomalies",
        "Benign QuickTime muxer artifact: video track timescale not a multiple "
        "of 30000 forces alternating tick values at 29.97fps",
        "No action required for playback; lossless remux with "
        "-video_track_timescale 30000 -c copy if a clean CFR file is needed",
        mode_scope="both",
    ),
    Pattern(
        "EDIT_LIST_MISSING_KEYFRAME", "WARN", None,
        "QuickTime/MP4 edit list begins at a point with no key frame",
        "Edit (trim) list written by an editor or transcoder that cut inside a GOP; "
        "the container asks players to start at a frame they cannot decode on its own",
        "Players differ in how they handle it (late start, gray or frozen first frame); "
        "check the first seconds of playback in the tools that will be used; re-export or "
        "remux with the edit applied if it matters",
        mode_scope="both",
    ),
    Pattern(
        "VFR_GENUINE_DROPS", "FAIL", "WARN",
        "Anomalous frame durations distributed throughout the file, not tail-only",
        "Dropped frames during tape capture",
        "Return to vendor / re-digitize (vendor-qc); for accessioned-doc this is "
        "informational only — may reflect intentional VFR capture rather than a defect",
        mode_scope="both",
    ),
    Pattern(
        "FAKE_10BIT_LSHIFT", "FAIL", "WARN",
        "LSB distribution consistent with an 8-bit source left-shifted to 10-bit",
        "8-bit source naively promoted to 10-bit by the capture/transcode chain",
        "Return to vendor; request genuine 10-bit capture",
        mode_scope="vendor_qc",  # detector deferred to v1.1 — see analysis/bitdepth.py
    ),
    Pattern(
        "EXTENSION_FORMAT_MISMATCH", "WARN", None,
        "File extension does not match the detected container format",
        "Renamed file, or incorrect extension assigned during a vendor/donor workflow",
        "Correct the extension; flag for manual review before accessioning",
        mode_scope="both",
    ),
    Pattern(
        "CONTAINER_CODEC_MISMATCH", "FAIL", None,
        "Codec is not valid for the declared container",
        "Incorrect mux — a \"Frankenstein\" file",
        "Remux to the correct container or re-encode",
        mode_scope="both",
    ),
    Pattern(
        "MISSING_MOOV_ATOM", "FAIL", None,
        "No moov atom found",
        "Incomplete or aborted write; the file was never finalized",
        "Attempt untrunc or similar recovery; flag as unrecoverable if unsuccessful",
        mode_scope="both",
    ),
    Pattern(
        "STREAM_DURATION_MISMATCH", "WARN", None,
        "Audio and video stream durations differ beyond threshold",
        "Truncation, mux error, or capture issue",
        "Investigate; a small difference can be trimmed or padded, but a large one (more than 10% of the longer stream) means one stream is truncated or missing content, so check the source and re-deliver or re-capture if possible",
        mode_scope="both",
    ),
    Pattern(
        "CHECKSUM_MISMATCH", "FAIL", None,
        "The file does not match the checksum in its sidecar",
        "The file changed or was damaged after the checksum was made (transfer error, storage "
        "fault, edit), or the sidecar belongs to a different file",
        "Do not accession this copy as the delivered file: ask the sender for a fresh copy, or "
        "re-transfer and verify again",
        mode_scope="both",
    ),
    Pattern(
        "CHECKSUM_SIDECAR_MISSING", "FAIL", None,
        "No checksum sidecar was delivered with the file",
        "A checksum sidecar was not generated or delivered before acr ran (the lab generates "
        "sidecars for received collections before running acr; a vendor delivery is expected to "
        "include them)",
        "Generate the sidecar with checksum-tools (-a generate -e .md5) or get it from the "
        "sender, then run acr again",
        mode_scope="both",
    ),
    Pattern(
        "IMPLAUSIBLE_FRAME_RATE", "WARN", None,
        "The video stream's average frame rate is not a possible frame rate (over 240 fps)",
        "A muxer or editing tool wrote wrong timing metadata (R10 declared 30000/1 fps)",
        "Check what the file really contains; a remux with the correct frame rate can fix "
        "the metadata, but re-timing should not be done without confirming the true rate",
        mode_scope="both",
    ),
    Pattern(
        "ASPECT_RATIO_CONFLICT", "WARN", None,
        "The declared display aspect ratio disagrees with the coded size times the sample aspect ratio",
        "Two statements of the picture shape in the same file that cannot both be true, usually from "
        "an editor or transcoder that changed one and not the other",
        "Find out the intended shape from the source or the content, then remux with the right "
        "sample aspect ratio; do not rescale the picture without confirming",
        mode_scope="both",
    ),
    Pattern(
        "IMPLAUSIBLE_ASPECT_RATIO", "WARN", None,
        "The sample aspect ratio or the resulting picture shape is not one anyone intends",
        "Wrong aspect metadata written by a muxer or editing tool; players will stretch or squeeze the picture",
        "Check how the picture looks in a player and what the source was; a remux with the correct "
        "sample aspect ratio fixes the metadata without touching the video",
        mode_scope="both",
    ),
    Pattern(
        "NONSTANDARD_PIXEL_ASPECT", "WARN", None,
        "The sample aspect ratio is not one used by standard video formats",
        "Usually a muxer or editing tool that wrote a wrong or leftover pixel aspect ratio, so the "
        "picture is shown stretched (test file: 320x240 flagged 7:4, shown as 21:9); occasionally intentional",
        "Check how the picture plays and what shape the source had; if the source was square-pixel, a "
        "remux with a sample aspect ratio of 1:1 fixes the metadata without touching the video",
        mode_scope="both",
    ),
    Pattern(
        "NONSTANDARD_DISPLAY_ASPECT", "WARN", None,
        "The picture is shown at a shape that is not a common video or screen aspect ratio",
        "Typically a screen recording of a window or region, or a hand-cropped export; sometimes a "
        "frame size changed by an editor without regard to the original shape",
        "No repair needed if the shape is the real shape of the recording; check against what is known "
        "about how the file was made, and note it so the frame size is not mistaken for an error later",
        mode_scope="both",
    ),
    Pattern(
        "FINAL_FRAME_SHORT", "INFO", None,
        "The last video frame is shorter than the others (a single frame, under half the normal length)",
        "Most likely a trim or export whose end point fell just inside a frame; the picture content is unaffected",
        "No action required; noted so the report is complete",
        mode_scope="accessioned_doc",
    ),
    Pattern(
        "DURATION_NOT_DECLARED", "WARN", None,
        "The container and its streams declare no duration",
        "A Matroska file written without its Duration and Cues elements (for example streamed to a pipe or "
        "cut short before the file was finalized); the picture and sound are usually all there",
        "Remux (stream copy) to write the duration and an index; if the file was cut short, compare its "
        "measured length with what is expected",
        mode_scope="both",
    ),
    Pattern(
        "VIDEO_ALL_BLACK", "WARN", None,
        "The picture is black for the whole duration",
        "A capture made with no video signal, a wrong input, or an export that lost the picture",
        "Confirm in a player; if the source should have picture, the file is not the program and "
        "the original source needs another capture or a different file",
        mode_scope="both",
    ),
    Pattern(
        "AUDIO_ALL_SILENT", "WARN", None,
        "No audio stream has sound above the silence floor for its whole duration",
        "A capture made with no audio signal, a muted or wrong input, or an export that lost the sound; "
        "silent film is a legitimate reason",
        "Confirm in a player; if the source should have sound, the file is not the program and "
        "needs another capture or a different file",
        mode_scope="both",
    ),
    Pattern(
        "DEFAULT_AUDIO_SILENT", "WARN", None,
        "The default audio stream is silent while another audio stream carries sound",
        "Tracks written in the wrong order or with the wrong default flag; a player opens the silent track",
        "Remux with the stream that carries the program flagged as default (no re-encoding needed)",
        mode_scope="both",
    ),
    Pattern(
        "MEDIA_TRUNCATED", "FAIL", None,
        "The file is shorter than its own header says",
        "A copy, download or capture that stopped early",
        "Copy the file again from its source and compare sizes. If this is the only copy, what is there may still play",
        mode_scope="both",
    ),
    Pattern(
        "MEDIA_MISSING", "FAIL", None,
        "The header describes more video or audio than can be read from the file",
        "A truncated file, or an index that points to data that is not there",
        "Look for a complete copy; if there is none, document how much of the program is present",
        mode_scope="both",
    ),
    Pattern(
        "EXTERNAL_MEDIA", "FAIL", None,
        "The video or audio is stored in another file",
        "A QuickTime reference movie: a small file that points to media on the computer where it was made",
        "Ask for the files it points to, or for a self-contained export",
        mode_scope="both",
    ),
    Pattern(
        "PACKET_OVERLAP", "WARN", None,
        "Two or more frames use the same bytes of the file",
        "A damaged index, or the same section listed twice",
        "Play the file at the affected points; expect repeated pictures or trouble seeking",
        mode_scope="both",
    ),
    Pattern(
        "EDIT_LIST_HIDES_MEDIA", "WARN", None,
        "The edit list leaves out at least half of a track, or asks for media past its end",
        "A heavy trim saved without removing the unused media, or a damaged edit list",
        "Compare with ffmpeg -ignore_editlist 1, which shows everything in the file, and document which is the program",
        mode_scope="both",
    ),
    Pattern(
        "MOVIE_DURATION_MISMATCH", "WARN", None,
        "The duration given for the whole file differs from that of its longest track",
        "A header that was not updated after an edit",
        "Remux (stream copy) to write a correct header",
        mode_scope="both",
    ),
    Pattern(
        "MKV_CRC_MISMATCH", "FAIL", None,
        "Part of a Matroska file does not match the checksum stored with it",
        "Bits changed after the file was written (storage or transfer damage), or a program edited the file without "
        "updating its checksums",
        "Replace the file with an undamaged copy. If there is none, listen and look at the listed times; the "
        "sections that match are intact",
        mode_scope="both",
    ),
    Pattern(
        "FFV1_CRC_MISMATCH", "FAIL", None,
        "FFV1 picture data does not match the checksums stored inside the file",
        "Bits changed after the file was written: storage or transfer damage",
        "Replace the file with an undamaged copy. If there is none, the listed times show which frames are "
        "affected; the rest of the picture is intact",
        mode_scope="both",
    ),
    Pattern(
        "DEAD_AUDIO_CHANNEL", "WARN", None,
        "One channel of a stereo stream carries no signal while the other carries sound",
        "A mono program recorded on one channel (normal for older tapes), or a channel lost to a bad "
        "cable, a wrong input or an export setting",
        "If the source is mono, no action is needed; otherwise check the source and consider another "
        "capture. For access copies, play the live channel on both sides",
        mode_scope="both",
    ),
    Pattern(
        "AUDIO_CHANNEL_DROPOUT", "WARN", None,
        "One channel of a stereo stream falls to digital silence (every sample zero) while the other "
        "carries sound",
        "A clip with sound on one channel only in an edited program, or a channel lost during capture or export",
        "Listen at the listed times; if the source has sound there on both channels, capture or export it again",
        mode_scope="both",
    ),
    Pattern(
        "MULTI_VIDEO_STREAM", "WARN", None,
        "Multiple video streams present; one or more may be empty",
        "Consumer tool artifact, or an accidental duplicate stream",
        "Examine each stream; remux keeping only the valid one",
        mode_scope="both",
    ),
    Pattern(
        "NON_MONOTONIC_TIMESTAMPS", "WARN", None,
        "Packet timestamps (dts) in a stream step backward, though the file may decode and play",
        "Capture or editing tool wrote overlapping or repeated timestamps (replayed or "
        "re-stamped stretches); players often hide it, but remuxing or transcoding "
        "reports it and can drop or reorder packets",
        "Know before remuxing: expect ffmpeg \"non monotonically increasing dts\" warnings; "
        "check the affected stream's audio/video sync in the result; consider re-timestamping "
        "(-fflags +genpts) in a copy, never in place",
        mode_scope="both",
    ),
    Pattern(
        "AUDIO_TIMESTAMP_GAPS", "WARN", None,
        "Holes in the audio timeline: audio packets start later than the previous one ends",
        "Capture dropped chunks of audio while video kept running (seen on vrecord captures: "
        "bursts of a few seconds, each gap a whole number of video frames); the file still "
        "decodes and passes container and codec checks",
        "Audio is missing from the master itself. Expect lost sync in any derivative that lays "
        "samples end to end; for derivatives, fill the gaps with silence from the timestamps "
        "(ffmpeg -af aresample=async=1). Consider re-capturing if the tape is available",
        mode_scope="both",
    ),
]

_BY_ID = {p.pattern_id: p for p in PATTERN_REGISTRY}


def get_pattern(pattern_id: str) -> Pattern:
    return _BY_ID[pattern_id]


def patterns_for_mode(mode: str) -> list[Pattern]:
    return [p for p in PATTERN_REGISTRY if p.mode_scope == "both" or p.mode_scope == mode]
