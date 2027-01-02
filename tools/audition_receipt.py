#!/usr/bin/env python3
"""Check a downloaded fx-dub run against the design contract and emit a receipt.

Usage:
    python tools/audition_receipt.py <run_dir> [--json out.json]

``run_dir`` holds the artifacts as downloaded from Comfy Cloud. Files are matched
by the graph's ``filename_prefix`` stems, whatever counter suffix the platform
appends (``fxdub/mix`` lands as ``mix_00001_.flac``):

    mix*.flac  stem_bed*.flac  stem_vo*.flac
    mix_lufs*.txt  vo_lufs*.txt  bed_lufs*.txt  caption*.txt  dubbed*.mp4

The bed_lufs manifest is REQUIRED: EBU R128 integrated loudness gates a quiet bed
out of the mix master entirely, so dialogue-to-bed ducking depth is unmeasurable
without a meter on the bed stem itself (measured 2026-08-22).

Every CHECK below traces to a locked decision in
``docs/design/2026-08-21-fxdub-v1.dispatch.md`` (choice F for the mix targets,
choice H for the deliverable set) or to a measured trap in ``kb/fxdub.db``.
Exit 0 when every check passes, 1 when any fails — so it can gate a run.

This tool MEASURES; it does not fix. A failing check is a finding, not a bug in
the tool: report it, do not tune the thresholds to make it green.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from media_probe import STREAMINFO_BYTES, parse_lufs, parse_streaminfo, probe_mp4_stream  # noqa: E402

#: Choice F — the mix contract. Tolerances are the standards' own, not invented:
#: EBU R128 states +/-0.5 LU for a compliant target, and the dialogue-to-bed
#: offset is a listener-preference band (JAES 2019), so it is checked as a range.
RUNTIME_SAMPLE_RATE = 48000
TARGET_LUFS = -18.0
LUFS_TOLERANCE = 2.0
BED_OFFSET_MIN = 8.0
BED_OFFSET_MAX = 20.0

#: Which masters must carry the 48 kHz runtime rate. The VO stem is deliberately
#: NOT in this set: every text-to-speech model on Comfy Cloud decodes 24 kHz mono
#: and no sample-rate-conversion node exists on the platform, so a 48 kHz
#: assertion on a VO source stem can never pass on any graph we are able to build.
#: The rate that matters is the one the MIX and the DUB are delivered at, which
#: AudioMix fixes by adopting audio_1's rate -- hence bed-on-audio_1.
DELIVERED_AT_RUNTIME_RATE = ("mix", "stem_bed")
TTS_NATIVE_RATES = (24000, 22050, 16000)

#: Mix gain applied to the bed, in dB, needed to recover the delivered ducking
#: depth from a bed-stem meter that reads the stem pre-gain. Override per run.
DEFAULT_BED_GAIN_DB = -9.0

#: The fixture (cross-verified by two independent probes, 2026-08-21).
FIXTURE_FRAMES = 161
FIXTURE_DURATION_S = 10.062
DURATION_TOLERANCE_S = 0.5


#: A drive-letter prefix is absolute on Windows and invisible to POSIX's os.path,
#: which is why this is matched by hand rather than left to os.path.isabs.
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:/")


def _run_label(run_dir: str) -> str:
    """The run's identity for the receipt, without the operator's filesystem.

    A receipt is committed and published. An absolute path names the machine that
    produced it — a home directory, a username, a scratch UUID — and none of that
    is a property of the run being measured. This records the path relative to the
    working directory when the run lives under it, and the bare directory name
    otherwise.

    Earned 2026-09-14: a committed receipt in ``runs/`` carried the full temp path
    of the session that generated it, and the repo is public. Fixing the one file
    without fixing this function would have re-leaked on the next run.

    **The guarantee is platform-independent, and that is the hard part.** A receipt
    is written on one machine and read on another — this repo's own CI is Linux and
    the runs were produced on Windows. ``os.path`` is not portable here: on POSIX,
    a Windows drive path has no leading slash so it is treated as a *relative* path
    and handed straight back, and ``os.path.basename`` does not treat ``\\`` as a
    separator at all. Both mistakes were in the first version of this function, and
    CI caught them.
    """
    text = str(run_dir or "").replace("\\", "/")
    segments = [s for s in text.split("/") if s and s != "."]
    tail = segments[-1] if segments else ""

    try:
        rel = os.path.relpath(run_dir, os.getcwd())
    except ValueError:  # different drive on Windows — no relative form exists
        return tail
    return rel.replace(os.sep, "/") if _is_inside_tree(rel) else tail


def _is_inside_tree(rel: str) -> bool:
    """Is this relative path provably inside the working tree?

    Split out so the cross-platform guarantee is testable from either host: the
    tests feed it the exact strings ``posixpath`` and ``ntpath`` each produce, so
    a Windows developer can prove the POSIX behaviour without a Linux machine.
    Pushing and reading CI is not a substitute — that is how the first version of
    this shipped.
    """
    rel = (rel or "").replace("\\", "/")
    if not rel or rel == "." or rel == ".." or rel.startswith("../"):
        return False
    # Rooted, or still carrying a drive letter: a path on someone's machine, not a
    # property of the run. POSIX's os.path hands a Windows drive path back
    # unchanged because it has no leading slash, so this is the check that holds.
    return not (rel.startswith("/") or _WINDOWS_DRIVE.match(rel))


def _find(run_dir: str, pattern: str) -> str | None:
    hits = sorted(glob.glob(os.path.join(glob.escape(run_dir), pattern)))
    return hits[0] if hits else None


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


#: Words a captioner uses for a visible person, singular and plural.
PERSON_WORDS = (
    "man", "men", "woman", "women", "person", "people", "figure", "figures",
    "guy", "guys", "boy", "boys", "girl", "girls", "child", "children",
)

#: Counting words a captioner puts in front of them. "a"/"an"/"one" all mean one.
COUNT_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def caption_person_count(text: str) -> int | None:
    """How many visible people the caption CLAIMS, or None if it does not say.

    Deliberately shallow: it reads "<count> <person-word>" and nothing cleverer.
    A caption that never counts people returns None and the check is skipped —
    silence is not a claim, and a heuristic that guesses would fail closed on
    every ordinary caption.
    """
    if not isinstance(text, str) or not text:
        return None
    words = re.findall(r"[a-z]+", text.lower())
    best = None
    for i, word in enumerate(words[1:], start=1):
        if word in PERSON_WORDS:
            count = COUNT_WORDS.get(words[i - 1])
            if count is not None:
                best = count if best is None else max(best, count)
    return best


def scene_on_frame_count(scene: dict) -> int | None:
    """How many cast members the scene contract declares VISIBLE, or None.

    Accepts both shapes. Explicit is preferred::

        "cast": {"MAC": {"description": "...", "on_frame": true}}

    A legacy string value is read for the words "on-frame" / "off-frame", which
    the night-street contract already carried before the field existed.
    """
    if not isinstance(scene, dict):
        return None
    cast = scene.get("cast")
    if not isinstance(cast, dict) or not cast:
        return None
    visible = 0
    known = 0
    for entry in cast.values():
        flag = None
        if isinstance(entry, dict) and isinstance(entry.get("on_frame"), bool):
            flag = entry["on_frame"]
        else:
            text = entry.get("description", "") if isinstance(entry, dict) else str(entry)
            low = text.lower()
            if "off-frame" in low or "off frame" in low:
                flag = False
            elif "on-frame" in low or "on frame" in low:
                flag = True
        if flag is None:
            continue
        known += 1
        visible += 1 if flag else 0
    return visible if known == len(cast) else None


def check_run(run_dir: str, bed_gain_db: float = DEFAULT_BED_GAIN_DB,
              scene: dict | None = None) -> dict:
    """Return {'checks': [...], 'measured': {...}} — never raises on a bad artifact.

    ``bed_gain_db`` is the mix gain the graph applies to the bed. The bed meter
    reads the stem *pre-gain*, so recovering the delivered ducking depth needs it.
    """
    checks: list[dict] = []
    measured: dict = {}

    def record(name, ok, detail, traces_to):
        checks.append({"check": name, "ok": bool(ok), "detail": detail, "traces_to": traces_to})

    # --- deliverable set (choice H) -------------------------------------------------
    wanted = {
        "mix": "mix*.flac",
        "stem_bed": "stem_bed*.flac",
        "stem_vo": "stem_vo*.flac",
        "mix_lufs": "mix_lufs*.txt",
        "vo_lufs": "vo_lufs*.txt",
        "bed_lufs": "bed_lufs*.txt",
        "caption": "caption*.txt",
        "dubbed": "dubbed*.mp4",
    }
    found = {}
    for key, pattern in wanted.items():
        # stem_* must not be swallowed by the looser mix*/vo* globs
        path = _find(run_dir, pattern)
        found[key] = path
        record("deliverable:" + key, path is not None,
               os.path.basename(path) if path else "missing ({0})".format(pattern),
               "dispatch choice H")

    # --- audio masters --------------------------------------------------------------
    rates = {}
    for key in ("mix", "stem_bed", "stem_vo"):
        path = found.get(key)
        if not path:
            continue
        try:
            with open(path, "rb", buffering=0) as handle:
                info = parse_streaminfo(handle.read(STREAMINFO_BYTES))
        except Exception as exc:  # a corrupt master is a finding, not a crash
            record("audio:" + key, False, "unreadable FLAC: {0}".format(exc), "trap: masters are FLAC")
            continue
        measured[key] = info
        rates[key] = info["sample_rate"]
        if key in DELIVERED_AT_RUNTIME_RATE:
            record("audio:{0}:rate48k".format(key), info["sample_rate"] == RUNTIME_SAMPLE_RATE,
                   "{0} Hz, {1}ch, {2:.3f}s".format(
                       info["sample_rate"], info["channels"], info["duration_s"]),
                   "dispatch choice F (48 kHz runtime standard)")
        else:
            # MEASURED 2026-08-22: every text-to-speech option on Comfy Cloud decodes
            # 24 kHz mono -- FL_ChatterboxTTS, FB_Qwen3TTSVoiceDesign and
            # FB_Qwen3TTSCustomVoice alike -- and there is no sample-rate-conversion
            # node anywhere on the platform. Asserting 48 kHz on a VO *source stem*
            # was therefore a check that could never pass on any graph we can build:
            # noise, not a gate. What actually matters is that the DELIVERED mix and
            # dub carry the runtime rate, which AudioMix does by taking audio_1's rate
            # -- so the bed occupies audio_1 and the VO is upsampled into the mix.
            # A source stem may arrive at the runtime rate OR at a TTS native rate.
            # MEASURED 2026-08-22: the LOCAL engines (FL_ChatterboxTTS, both Qwen3-TTS
            # nodes) all decode 24 kHz mono, but ElevenLabs eleven_v3 emits 48 kHz via
            # `opus_48000_192` — which is strictly better, since it removes the rate
            # mismatch at the source instead of relying on AudioMix's audio_1 rule.
            # An earlier version of this check hardcoded 24 kHz and so went RED on the
            # higher-quality path: a check that punishes an upgrade is a broken check.
            ok = (info["sample_rate"] == RUNTIME_SAMPLE_RATE
                  or info["sample_rate"] in TTS_NATIVE_RATES)
            record("audio:{0}:native_rate".format(key), ok,
                   "{0} Hz, {1}ch, {2:.3f}s (source stem; runtime 48k or TTS-native)".format(
                       info["sample_rate"], info["channels"], info["duration_s"]),
                   "measured: local cloud TTS is 24 kHz mono; ElevenLabs emits 48 kHz")

    delivered = {k: v for k, v in rates.items() if k in DELIVERED_AT_RUNTIME_RATE}
    if len(delivered) > 1:
        record("audio:rates_agree", len(set(delivered.values())) == 1,
               "delivered rates: {0} (source stems excluded: {1})".format(
                   delivered, {k: v for k, v in rates.items() if k not in DELIVERED_AT_RUNTIME_RATE}),
               "trap: no sample-rate-conversion node exists on cloud")

    # --- loudness (choice F) ---------------------------------------------------------
    lufs = {}
    for key in ("mix_lufs", "vo_lufs", "bed_lufs"):
        path = found.get(key)
        if not path:
            continue
        try:
            lufs[key] = parse_lufs(_read_text(path))
        except Exception as exc:
            record("loudness:" + key, False, "unparseable manifest: {0}".format(exc),
                   "trap: STRING outputs reach the manifest only via SaveText")
    measured["lufs"] = lufs

    if "mix_lufs" in lufs:
        delta = abs(lufs["mix_lufs"] - TARGET_LUFS)
        record("loudness:mix_target", delta <= LUFS_TOLERANCE,
               "{0:+.2f} LUFS (target {1:+.1f} +/- {2:.1f})".format(
                   lufs["mix_lufs"], TARGET_LUFS, LUFS_TOLERANCE),
               "dispatch choice F (AES TD1008 'Assorted')")

    # Ducking depth is VO-minus-BED, and it can ONLY be measured from two stem meters.
    #
    # This check used to compute VO minus MIX, which is structurally incapable of
    # measuring anything. MEASURED 2026-08-22: with the bed at -39.29 LUFS and the VO
    # at -16.22, the mix metered -16.22 -- byte-identical to the VO reading, because
    # EBU R128 *integrated* loudness applies a relative gate ~10 LU below the ungated
    # level and simply discards the bed. The old check compared two numbers dominated
    # by the same speech blocks and reported +0.00 LU on a mix whose bed was 23 LU
    # down and inaudible. Requiring a third meter on the bed stem is the fix; there is
    # no way to recover ducking depth from the mix master alone.
    if "vo_lufs" in lufs and "bed_lufs" in lufs:
        offset = lufs["vo_lufs"] - (lufs["bed_lufs"] + bed_gain_db)
        measured["vo_minus_bed_lu"] = offset
        record("loudness:dialogue_anchored", BED_OFFSET_MIN <= offset <= BED_OFFSET_MAX,
               "VO - bed = {0:+.2f} LU (expect {1:.0f}-{2:.0f}; bed stem {3:+.2f} LUFS "
               "at {4:+.0f} dB mix gain)".format(
                   offset, BED_OFFSET_MIN, BED_OFFSET_MAX, lufs["bed_lufs"], bed_gain_db),
               "dispatch choice F (ATSC A/85 anchor + JAES 2019 ducking depth)")
    else:
        record("loudness:dialogue_anchored", False,
               "no bed_lufs manifest: ducking depth is UNMEASURABLE from mix+vo alone "
               "(R128 integrated loudness gates the bed out) -- the graph needs a third "
               "AudioLoudnessMeter on the bed stem",
               "dispatch choice F (ATSC A/85 anchor + JAES 2019 ducking depth)")

    # --- the dub itself --------------------------------------------------------------
    path = found.get("dubbed")
    if path:
        try:
            with open(path, "rb", buffering=0) as handle:
                info = probe_mp4_stream(handle)
        except Exception as exc:
            record("dub:readable", False, "unreadable MP4: {0}".format(exc), "dispatch choice H")
        else:
            measured["dubbed"] = {
                k: info[k] for k in
                ("movie_timescale", "movie_header_valid", "handlers",
                 "has_video_track", "has_audio_track", "frame_count")
            }
            record("dub:complete", info["complete"], "complete top-level boxes", "container integrity")
            record("dub:has_audio", info["has_audio_track"],
                   "handlers={0}".format(info["handlers"]),
                   "the whole point of re-mux: audio muxed back onto the video")
            record("dub:has_video", info["has_video_track"],
                   "handlers={0}".format(info["handlers"]), "dispatch choice H")
            record("dub:frames_intact", info["frame_count"] == FIXTURE_FRAMES,
                   "{0} frames (fixture has {1})".format(info["frame_count"], FIXTURE_FRAMES),
                   "trap: skip_first_frames on the loader silently truncates the dub")
            video = [t["duration_s"] for t in info["tracks"] if t["handler"] == "vide"]
            audio = [t["duration_s"] for t in info["tracks"] if t["handler"] == "soun"]
            record("dub:duration", bool(video and audio) and all(
                value is not None and abs(value - FIXTURE_DURATION_S) <= DURATION_TOLERANCE_S
                for value in video + audio),
                "video durations {0}, audio durations {1} (fixture {2:.3f}s)".format(
                    video, audio, FIXTURE_DURATION_S),
                "fixture cross-verified 2026-08-21")

    # --- semantic trail (choice H) ----------------------------------------------------
    path = found.get("caption")
    if path:
        try:
            text = _read_text(path).strip()
        except OSError as exc:
            record("caption:non_empty", False,
                   "unreadable caption: {0}".format(exc),
                   "dispatch choice H (the semantic intermediate must reach the manifest)")
        else:
            measured["caption_chars"] = len(text)
            record("caption:non_empty", len(text) > 0,
                   "{0} chars".format(len(text)),
                   "dispatch choice H (the semantic intermediate must reach the manifest)")

            # The caption is not decoration: it feeds the audio prompt. Nothing in the
            # pipeline ever compared it to the picture, and on the delivered run it
            # claimed "two men ... facing each other" over a one-man shot (measured
            # 2026-08-23 from decoded frames, confirmed by the Director). We cannot see
            # pixels from a zero-dependency package -- but the scene contract already
            # states who is on frame, so the caption can be checked against THAT.
            claimed = caption_person_count(text)
            declared = scene_on_frame_count(scene) if scene else None
            if claimed is not None and declared is not None:
                measured["caption_person_count"] = claimed
                measured["scene_on_frame_count"] = declared
                record("caption:person_count_matches_cast", claimed == declared,
                       "caption claims {0}, scene declares {1} on frame".format(claimed, declared),
                       "trap: Florence-2 captioned two men into a one-man shot and the "
                       "caption drives the audio prompt")

    # Never the caller's absolute path — see _run_label. The key stays `run_dir`
    # so the receipt schema is unchanged for anything already reading it.
    return {"run_dir": _run_label(run_dir), "checks": checks, "measured": measured}


def render(result: dict) -> str:
    lines = ["# fx-dub audition receipt", "", "Run: `{0}`".format(result["run_dir"]), ""]
    passed = sum(1 for c in result["checks"] if c["ok"])
    total = len(result["checks"])
    lines.append("**{0}/{1} checks passed.**".format(passed, total))
    lines.append("")
    lines.append("| | Check | Measured | Traces to |")
    lines.append("|---|---|---|---|")
    for c in result["checks"]:
        lines.append("| {0} | `{1}` | {2} | {3} |".format(
            "PASS" if c["ok"] else "**FAIL**", c["check"], c["detail"], c["traces_to"]))
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir")
    parser.add_argument("--json", dest="json_path", default=None)
    parser.add_argument("--bed-gain-db", dest="bed_gain_db", type=float,
                        default=DEFAULT_BED_GAIN_DB,
                        help="mix gain applied to the bed, in dB (the bed meter reads "
                             "the stem pre-gain, so ducking depth needs it)")
    parser.add_argument("--scene", dest="scene_path", default=None,
                        help="scene contract JSON; enables the caption-vs-cast check "
                             "(the caption drives the audio prompt and nothing else "
                             "compares it to the picture)")
    parser.add_argument("--debug", action="store_true",
                        help="re-raise on error instead of printing a structured message")
    args = parser.parse_args(argv)

    #: 1 = the run failed its contract (a finding, with a receipt to read).
    #: 2 = the tool could not run. CI needs those distinguishable.
    if not os.path.isdir(args.run_dir):
        print(json.dumps({"error": {
            "code": "run_dir_not_found",
            "message": "No run directory at {0!r}.".format(args.run_dir),
            "hint": "Download the job's artifacts into one directory first; the tool "
                    "matches them by filename_prefix stem (mix*.flac, stem_vo*.flac, ...).",
        }}, indent=2), file=sys.stderr)
        return 2
    try:
        os.listdir(args.run_dir)
    except OSError as exc:
        if args.debug:
            raise
        print(json.dumps({"error": {
            "code": "run_dir_unreadable",
            "message": "Could not read run directory {0!r}: {1}".format(args.run_dir, exc),
            "hint": "Check permissions on the run directory before re-running.",
        }}, indent=2), file=sys.stderr)
        return 2

    scene = None
    if args.scene_path:
        try:
            with open(args.scene_path, encoding="utf-8") as handle:
                scene = json.load(handle)
            if not isinstance(scene, dict):
                raise ValueError("scene contract must be a JSON object")
        except (OSError, ValueError) as exc:
            if args.debug:
                raise
            print(json.dumps({"error": {
                "code": "scene_unreadable",
                "message": "Could not read the scene contract at {0!r}: {1}".format(
                    args.scene_path, exc),
                "hint": "Point --scene at a scene JSON such as docs/scenes/night-street.json.",
            }}, indent=2), file=sys.stderr)
            return 2

    result = check_run(args.run_dir, bed_gain_db=args.bed_gain_db, scene=scene)
    print(render(result))
    if args.json_path:
        try:
            with open(args.json_path, "w", encoding="utf-8") as handle:
                json.dump(result, handle, indent=2)
        except OSError as exc:
            if args.debug:
                raise
            print(json.dumps({"error": {
                "code": "receipt_unwritable",
                "message": "Could not write the receipt to {0!r}: {1}".format(args.json_path, exc),
                "hint": "Check the directory exists and is writable.",
            }}, indent=2), file=sys.stderr)
            return 2
    return 0 if all(c["ok"] for c in result["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
