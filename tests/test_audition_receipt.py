"""The audition receipt checker — and proof each check can go RED.

The receipt gates the first real fx-dub run, so the tests build synthetic runs on
disk (good and deliberately broken) and assert the checker's verdict. A checker
that cannot fail is theater; ``test_every_check_can_fail`` enforces that every
check name emitted on a good run also appears failing somewhere in this file's
broken runs.
"""

from __future__ import annotations

import io
import json
import os
import re
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import audition_receipt  # noqa: E402
from flac_info import build_streaminfo  # noqa: E402
from media_probe import parse_lufs, probe_mp4, probe_mp4_stream  # noqa: E402


def _atom(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body) + 8) + kind + body


def make_mp4(frames=161, timescale=16384, duration=164864,
             handlers=(b"vide", b"soun"), movie_timescale=0, track_timings=None) -> bytes:
    """A minimal ISO-BMFF skeleton carrying only the fields the probe reads.

    movie_timescale defaults to 0 on purpose: that is what the real audition
    fixture contains, and the probe must survive it.
    """
    mvhd = _atom(b"mvhd", bytes([0, 0, 0, 0]) + struct.pack(">II", 0, 0)
                 + struct.pack(">II", movie_timescale, 1000))
    body = mvhd
    for index, handler in enumerate(handlers):
        timing = (timescale, duration) if track_timings is None else track_timings[index]
        mdhd = b"" if timing is None else _atom(b"mdhd", bytes(12) + struct.pack(">II", *timing))
        hdlr = _atom(b"hdlr", bytes(8) + handler + bytes(12))
        samples = _atom(b"stsz", struct.pack(">III", 0, 1, frames if handler == b"vide" else 99))
        info = _atom(b"minf", _atom(b"stbl", samples))
        body += _atom(b"trak", _atom(b"mdia", mdhd + hdlr + info))
    return _atom(b"ftyp", b"isom" + bytes(8)) + _atom(b"moov", body) + _atom(b"mdat", bytes(16))


def make_flac(sample_rate=48000, channels=2, seconds=10.0) -> bytes:
    return build_streaminfo(sample_rate, channels, 16, int(sample_rate * seconds))


#: One visible character, one off-frame -- the night-street shape. The caption
#: check compares a captioner's person-count claim against this.
ONE_ON_FRAME = {"cast": {
    "VOICE": {"description": "off-frame, deep and gritty", "on_frame": False},
    "MAC": {"description": "on-frame, gritty, weary", "on_frame": True},
}}


def write_run(root, *, mix_rate=48000, bed_rate=48000, vo_rate=24000,
              mix_lufs=-18.1, vo_lufs=-14.0, bed_lufs=-17.2, bed_gain_db=-9.0,
              frames=161, handlers=(b"vide", b"soun"), suffix=b"",
              track_duration=164864, caption="a man on a rain-soaked street at night", omit=()):
    """Materialise a synthetic run directory; `omit` drops deliverables by key."""
    files = {
        "mix": ("mix_00001_.flac", make_flac(mix_rate)),
        "stem_bed": ("stem_bed_00001_.flac", make_flac(bed_rate)),
        "stem_vo": ("stem_vo_00001_.flac", make_flac(vo_rate, channels=2, seconds=5.8)),
        "mix_lufs": ("mix_lufs_00001_.txt",
                     "Integrated Loudness: {0} LUFS\n".format(mix_lufs).encode()),
        "vo_lufs": ("vo_lufs_00001_.txt",
                    "Integrated Loudness: {0} LUFS\n".format(vo_lufs).encode()),
        "bed_lufs": ("bed_lufs_00001_.txt",
                     "Integrated Loudness: {0} LUFS\n".format(bed_lufs).encode()),
        "caption": ("caption_00001_.txt", caption.encode()),
        "dubbed": ("dubbed_00001_.mp4",
                   make_mp4(frames=frames, handlers=handlers, duration=track_duration) + suffix),
    }
    for key, (name, blob) in files.items():
        if key in omit:
            continue
        with open(os.path.join(root, name), "wb") as handle:
            handle.write(blob)
    return root


def verdict(result):
    return {c["check"]: c["ok"] for c in result["checks"]}


class SyntheticFixtureTests(unittest.TestCase):
    """The fixture builders must themselves be trustworthy."""

    def test_mp4_skeleton_round_trips(self):
        info = probe_mp4(make_mp4())
        self.assertTrue(info["has_video_track"])
        self.assertTrue(info["has_audio_track"])
        self.assertEqual(info["frame_count"], 161)
        self.assertFalse(info["movie_header_valid"], "fixture models the timescale-0 file")
        self.assertAlmostEqual(max(t["duration_s"] for t in info["tracks"]), 10.062, places=2)

    def test_timing_versions_and_track_association(self):
        info = probe_mp4(make_mp4(movie_timescale=600, handlers=(b"soun", b"vide")))
        self.assertEqual((info["movie_timescale"], info["movie_duration"]), (600, 1000))
        self.assertEqual(info["frame_count"], 161)
        clock = struct.pack(">IQQIQ", 1 << 24, 2, 3, 48000, 2**33)
        media = _atom(b"mdhd", clock) + _atom(b"hdlr", bytes(8) + b"soun")
        movie = _atom(b"mvhd", clock) + _atom(b"trak", _atom(b"mdia", media))
        extended = struct.pack(">I4sQ", 1, b"moov", len(movie) + 16) + movie
        raw = _atom(b"ftyp", b"isom") + extended + bytes(4) + b"mdat" + make_mp4()
        info = probe_mp4(raw)
        self.assertEqual(probe_mp4_stream(io.BytesIO(raw)), info)
        self.assertEqual(info["movie_duration"], 2**33)
        self.assertEqual(info["tracks"][0]["duration_s"], 2**33 / 48000)
        self.assertEqual(info["handlers"], ["soun"])
        self.assertIsNone(info["frame_count"])

    def test_incomplete_metadata_and_bad_sizes(self):
        prefix = _atom(b"ftyp", b"isom")
        self.assertFalse(probe_mp4(prefix + b"x")["complete"])
        self.assertFalse(probe_mp4_stream(io.BytesIO(prefix + b"x"))["complete"])
        for suffix in (_atom(b"moov", b"x"), bytes([0, 0, 0, 1]) + b"moov", struct.pack(">I4s", 99, b"moov")):
            with self.assertRaises(ValueError):
                probe_mp4(prefix + suffix)
            with self.assertRaises(ValueError):
                probe_mp4_stream(io.BytesIO(prefix + suffix))
        info = probe_mp4(prefix + _atom(b"moov", _atom(b"mvhd", bytes(8))))
        self.assertFalse(info["movie_header_valid"])
        with self.assertRaises(TypeError):
            probe_mp4(None)
        with self.assertRaises(ValueError):
            probe_mp4(_atom(b"free", b""))

    def test_probe_rejects_non_mp4(self):
        with self.assertRaises(ValueError):
            probe_mp4(b"this is not a container at all")

    def test_short_metadata_read_is_not_a_valid_box(self):
        class ShortRead(io.BytesIO):
            def read(self, size=-1):
                return super().read(size - 1)

        with self.assertRaisesRegex(ValueError, "truncated MP4 metadata"):
            probe_mp4_stream(ShortRead(make_mp4()))

    def test_lufs_parser(self):
        self.assertEqual(parse_lufs("Integrated Loudness: -12.32 LUFS"), -12.32)
        with self.assertRaises(ValueError):
            parse_lufs("loudness is fine, trust me")


class HeaderOnlyFile(io.BytesIO):
    """Store the headers on either side of a virtual, unreadable media gap."""

    def __init__(self, head, gap, tail=b""):
        super().__init__(head + tail)
        self.boundary = len(head)
        self.gap = gap
        self.read_sizes = []

    def seek(self, offset, whence=0):
        if whence == 2 and offset == 0:
            return super().seek(0, 2) + self.gap
        if whence != 0 or self.boundary <= offset < self.boundary + self.gap:
            raise AssertionError("unexpected seek into media")
        super().seek(offset if offset < self.boundary else offset - self.gap)
        return offset

    def read(self, size=-1):
        if size < 0 or self.tell() < self.boundary < self.tell() + size:
            raise AssertionError("unbounded read or media access")
        self.read_sizes.append(size)
        return super().read(size)


class GoodRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_run(self.tmp.name)
        self.result = audition_receipt.check_run(self.tmp.name)

    def test_a_conforming_run_passes_every_check(self):
        failed = [c for c in self.result["checks"] if not c["ok"]]
        self.assertEqual([], failed, "conforming run should be all-green")

    def test_receipt_skips_media_even_with_movie_at_end(self):
        mib = 1024 * 1024
        # Replace the trailing mdat with an extended-size one before moov.
        raw = make_mp4()
        movie_start = int.from_bytes(raw[:4], "big")
        movie = raw[movie_start:-len(_atom(b"mdat", bytes(16)))]
        for gap in (100 * mib, 2**33):
            with self.subTest(gap=gap):
                head = raw[:movie_start] + struct.pack(">I4sQ", 1, b"mdat", gap + 16)
                video = HeaderOnlyFile(head, gap, movie)
                stems = []

                def open_fixture(path, mode, **kwargs):
                    if mode != "rb":
                        return open(path, mode, **kwargs)
                    self.assertEqual(kwargs.get("buffering"), 0)
                    if path.endswith(".mp4"):
                        return video
                    with open(path, mode) as fixture:
                        stem = HeaderOnlyFile(fixture.read(42), 25 * mib)
                    stems.append(stem)
                    return stem

                with patch.object(audition_receipt, "open", open_fixture, create=True):
                    result = audition_receipt.check_run(self.tmp.name)
                self.assertEqual(result, self.result)
                self.assertEqual([s.read_sizes for s in stems], [[42], [42], [42]])
                self.assertLessEqual(max(video.read_sizes), 32)
                # 18 box headers, one extended size, three clocks and
                # four handler/sample fields, independent of media size.
                self.assertEqual((len(video.read_sizes), sum(video.read_sizes)), (26, 228))
                self.assertTrue(all(s.closed for s in [*stems, video]))

    def test_receipt_renders_with_traceability(self):
        text = audition_receipt.render(self.result)
        self.assertIn("audition receipt", text)
        self.assertIn("dispatch choice", text, "every check must cite what it traces to")

    def test_every_check_names_its_source(self):
        for check in self.result["checks"]:
            with self.subTest(check=check["check"]):
                self.assertTrue(check["traces_to"], "check has no traceability")


class RedGateTests(unittest.TestCase):
    """Each contract violation must be caught. These are the checks that matter."""

    def _run(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # bed_gain_db describes the GRAPH, not the artifacts, so it is threaded to
        # the checker rather than written into the run directory.
        bed_gain_db = kwargs.get("bed_gain_db", -9.0)
        # scene describes the CONTRACT, not the artifacts, so it is threaded to the
        # checker rather than written into the run directory.
        scene = kwargs.pop("scene", ONE_ON_FRAME)
        write_run(tmp.name, **kwargs)
        return verdict(audition_receipt.check_run(
            tmp.name, bed_gain_db=bed_gain_db, scene=scene))

    def test_catches_wrong_sample_rate(self):
        v = self._run(mix_rate=44100)
        self.assertFalse(v["audio:mix:rate48k"])

    def test_catches_disagreeing_rates_across_stems(self):
        v = self._run(bed_rate=44100)
        self.assertFalse(v["audio:rates_agree"])

    def test_catches_loudness_off_target(self):
        v = self._run(mix_lufs=-9.0)
        self.assertFalse(v["loudness:mix_target"])

    def test_catches_dialogue_buried_in_the_bed(self):
        # VO -18.2, bed -17.2 at 0 dB gain => the dialogue sits BELOW the bed.
        v = self._run(vo_lufs=-18.2, bed_lufs=-17.2, bed_gain_db=0.0)
        self.assertFalse(v["loudness:dialogue_anchored"])

    def test_ducking_depth_is_unmeasurable_without_a_bed_meter(self):
        """R128 gates a quiet bed out of the mix master, so mix+vo cannot answer it.

        This is the defect that shipped in the first audition: the check read
        +0.00 LU on a mix whose bed was 23 LU down and inaudible. Absent a bed
        meter the honest verdict is FAIL, never a pass by omission.
        """
        v = self._run(omit=("bed_lufs",))
        self.assertFalse(v["loudness:dialogue_anchored"])

    def test_vo_stem_at_48k_from_elevenlabs_passes(self):
        """ElevenLabs emits 48 kHz; a check that punishes the upgrade is broken."""
        v = self._run(vo_rate=48000)
        self.assertTrue(v["audio:stem_vo:native_rate"])

    def test_vo_stem_at_a_rate_no_tts_produces_still_fails(self):
        v = self._run(vo_rate=32000)
        self.assertFalse(v["audio:stem_vo:native_rate"])

    def test_vo_stem_at_24k_is_not_a_failure(self):
        """Every cloud TTS decodes 24 kHz and no SRC node exists on the platform.

        Asserting 48 kHz on a VO *source* stem was a check no buildable graph
        could pass. What must hold is that the DELIVERED mix carries 48 kHz.
        """
        v = self._run(vo_rate=24000)
        self.assertTrue(v["audio:stem_vo:native_rate"])
        self.assertTrue(v["audio:rates_agree"])
        self.assertTrue(v["audio:mix:rate48k"])

    def test_catches_a_silent_dub(self):
        """The re-mux failing is the single worst outcome: video with no audio."""
        v = self._run(handlers=(b"vide",))
        self.assertFalse(v["dub:has_audio"])

    def test_missing_picture_measurements_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(tmp)
            path = os.path.join(tmp, "dubbed_00001_.mp4")
            with open(path, "wb") as f:
                f.write(make_mp4().replace(b"mdhd", b"free").replace(b"stsz", b"free"))
            checks = verdict(audition_receipt.check_run(tmp, bed_gain_db=-9.0, scene=ONE_ON_FRAME))
            self.assertFalse(checks["dub:frames_intact"])
            self.assertFalse(checks["dub:duration"])

    def test_catches_truncated_frames(self):
        v = self._run(frames=153)
        self.assertFalse(v["dub:frames_intact"])

    def test_catches_missing_deliverables(self):
        v = self._run(omit=("stem_vo", "caption"))
        self.assertFalse(v["deliverable:stem_vo"])
        self.assertFalse(v["deliverable:caption"])

    def test_catches_empty_caption(self):
        v = self._run(caption="")
        self.assertFalse(v["caption:non_empty"])

    def test_catches_a_video_less_dub(self):
        v = self._run(handlers=(b"soun",))
        self.assertFalse(v["dub:has_video"])

    def test_audio_timing_is_checked_independently_of_picture(self):
        picture = (16384, 164864)
        good_audio = (48000, 480000)
        for audio in ([(48000, 0)], [(48000, 48000)], [(48000, 600000)], [(0, 480000)], [None],
                      [good_audio, (48000, 48000)], [None, good_audio]):
            with self.subTest(audio=audio), tempfile.TemporaryDirectory() as tmp:
                write_run(tmp)
                raw = make_mp4(handlers=[b"vide"] + [b"soun"] * len(audio),
                               track_timings=[picture] + audio)
                with open(os.path.join(tmp, "dubbed_00001_.mp4"), "wb") as fh:
                    fh.write(raw)
                checks = verdict(audition_receipt.check_run(tmp))
                self.assertTrue(checks["dub:has_audio"])
                self.assertTrue(checks["dub:frames_intact"])
                self.assertEqual([name for name, ok in checks.items() if not ok], ["dub:duration"])
                self.assertEqual(audition_receipt.main([tmp]), 1)

    def test_independent_timescales_and_non_media_tracks(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(tmp)
            raw = make_mp4(handlers=(b"soun", b"text", b"vide"),
                           track_timings=[(48000, 480000), None, (16384, 164864)])
            with open(os.path.join(tmp, "dubbed_00001_.mp4"), "wb") as fh:
                fh.write(raw)
            self.assertEqual(audition_receipt.main([tmp]), 0)

    def test_catches_wrong_dub_duration(self):
        """A dub whose length drifted from the source is a mux defect."""
        v = self._run(track_duration=16384 * 4)  # 4 s against a 10.06 s fixture
        self.assertFalse(v["dub:duration"])

    def test_every_check_can_fail(self):
        """No check may be structurally incapable of failing.

        Every axis the checker inspects gets a broken variant here. When a new
        check is added to audition_receipt.py, this test fails until a fixture
        that trips it is added — which is the point.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write_run(tmp.name)
        good = {c["check"] for c in audition_receipt.check_run(
            tmp.name, scene=ONE_ON_FRAME)["checks"]}

        broken = [
            self._run(suffix=b"short"),
            # every rate wrong and mutually disagreeing, loudness far off target
            self._run(mix_rate=44100, bed_rate=22050, vo_rate=32000,
                      mix_lufs=-3.0, frames=1, caption=""),
            # dialogue buried in the bed (offset below the band)
            self._run(vo_lufs=-18.2, bed_lufs=-17.2, bed_gain_db=0.0),
            # ducking depth unmeasurable: no meter on the bed stem
            self._run(omit=("bed_lufs",)),
            # a VO stem at a rate no cloud TTS produces (44.1k is a music rate)
            self._run(vo_rate=44100),
            # the two mux catastrophes: no audio, and no video
            self._run(handlers=(b"vide",)),
            self._run(handlers=(b"soun",)),
            # length drift
            self._run(track_duration=16384 * 4),
            # the caption hallucinates a second person into a one-man shot --
            # the delivered run's real defect, measured 2026-08-23
            self._run(caption="two men standing in a city at night, facing each other"),
            # nothing delivered at all
            self._run(omit=("mix", "stem_bed", "stem_vo", "mix_lufs",
                            "vo_lufs", "caption", "dubbed")),
        ]
        ever_failed = set()
        for v in broken:
            ever_failed |= {name for name, ok in v.items() if not ok}

        never_failing = good - ever_failed
        self.assertEqual(
            set(), never_failing,
            "these checks never go red and are therefore theater: {0}".format(sorted(never_failing)))


class CliTests(unittest.TestCase):
    def test_exit_code_zero_on_good_run(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write_run(tmp.name)
        self.assertEqual(0, audition_receipt.main([tmp.name]))

    def test_exit_code_one_on_bad_run(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write_run(tmp.name, handlers=(b"vide",))
        self.assertEqual(1, audition_receipt.main([tmp.name]))

    def test_exit_code_two_on_missing_directory(self):
        self.assertEqual(2, audition_receipt.main([os.path.join(REPO_ROOT, "no-such-run-dir")]))

    def test_json_export(self):
        import json
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write_run(tmp.name)
        out = os.path.join(tmp.name, "receipt.json")
        audition_receipt.main([tmp.name, "--json", out])
        with open(out, encoding="utf-8") as handle:
            payload = json.load(handle)
        self.assertIn("checks", payload)
        self.assertIn("measured", payload)


class SceneFlagContractTests(unittest.TestCase):
    """--scene is part of the CLI contract, and its failure modes are too.

    v1.1.0 added ``scene_unreadable`` and shipped it with no coverage at all,
    while SHIP_GATE.md claimed the structured error codes were covered. The
    behaviour was correct; nothing asserted it. These tests are that assertion.
    """

    def _run(self, argv):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = audition_receipt.main(argv)
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_run(self.tmp.name)

    def _scene(self, body):
        path = os.path.join(self.tmp.name, "scene.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def test_missing_scene_is_a_runtime_error_not_a_silent_skip(self):
        """A typo'd --scene path must not quietly disable the check."""
        code, _, err = self._run([self.tmp.name, "--scene",
                                  os.path.join(self.tmp.name, "no-such.json")])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"]["code"], "scene_unreadable")
        self.assertNotIn("Traceback", err)

    def test_malformed_scene_exits_two_without_a_traceback(self):
        code, _, err = self._run([self.tmp.name, "--scene", self._scene("{not json")])
        self.assertEqual(code, 2)
        payload = json.loads(err)["error"]
        self.assertEqual(payload["code"], "scene_unreadable")
        self.assertIn("hint", payload)
        self.assertNotIn("Traceback", err)

    def test_debug_re_raises_instead_of_swallowing(self):
        with self.assertRaises(ValueError):
            self._run([self.tmp.name, "--scene", self._scene("{not json"), "--debug"])

    def test_scene_enables_the_caption_check(self):
        scene = self._scene(json.dumps(ONE_ON_FRAME))
        code, out, _ = self._run([self.tmp.name, "--scene", scene])
        self.assertEqual(code, 0)
        self.assertIn("caption:person_count_matches_cast", out)

    def test_without_scene_the_check_is_absent_entirely(self):
        """No scene is not a failing scene -- the check must not appear at all."""
        code, out, _ = self._run([self.tmp.name])
        self.assertEqual(code, 0)
        self.assertNotIn("caption:person_count_matches_cast", out)

    def test_non_object_scene_exits_two_without_traceback(self):
        code, _, err = self._run([self.tmp.name, "--scene", self._scene("[]")])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"]["code"], "scene_unreadable")

    def test_unreadable_run_dir_exits_two_without_traceback(self):
        with patch.object(audition_receipt.os, "listdir", side_effect=PermissionError("denied")):
            code, _, err = self._run([self.tmp.name])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(err)["error"]["code"], "run_dir_unreadable")
            self.assertNotIn("Traceback", err)
            with self.assertRaises(PermissionError):
                self._run([self.tmp.name, "--debug"])

    def test_unwritable_json_output_exits_two_without_traceback(self):
        bad_out = os.path.join(self.tmp.name, "no_such_dir", "receipt.json")
        code, _, err = self._run([self.tmp.name, "--json", bad_out])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"]["code"], "receipt_unwritable")
        self.assertNotIn("Traceback", err)
        with self.assertRaises(OSError):
            self._run([self.tmp.name, "--json", bad_out, "--debug"])

    def test_unreadable_caption_artifact_records_failed_check_instead_of_crashing(self):
        os.remove(os.path.join(self.tmp.name, "caption_00001_.txt"))
        os.mkdir(os.path.join(self.tmp.name, "caption_00001_.txt"))
        result = audition_receipt.check_run(self.tmp.name)
        cap = [c for c in result["checks"] if c["check"] == "caption:non_empty"][0]
        self.assertFalse(cap["ok"])
        self.assertIn("unreadable caption", cap["detail"])


class ZeroDependencyTests(unittest.TestCase):
    """The empty runtime dependency list is a promise SECURITY.md and the landing
    page both make. It was enforced only in CI, so ./verify.sh -- the single local
    gate -- would pass a change that CI then rejects. Enforce it locally too.
    """

    @staticmethod
    def _declared(body):
        """Runtime deps from a pyproject body, or None if the field is absent.

        tomllib is 3.11+ and the CI floor is 3.10, so this parses the one field by
        hand. It anchors to the line start on purpose: the word "dependencies" also
        appears in the comment above the field, and a plain split grabs the prose.
        """
        match = re.search(r"^dependencies\s*=\s*\[([^\]]*)\]", body, re.MULTILINE)
        if match is None:
            return None
        return [x.strip().strip("'\"") for x in match.group(1).split(",") if x.strip()]

    def test_runtime_dependency_list_is_empty(self):
        path = os.path.join(REPO_ROOT, "pyproject.toml")
        with open(path, "r", encoding="utf-8") as fh:
            declared = self._declared(fh.read())
        self.assertIsNotNone(declared, "pyproject.toml declares no `dependencies` field")
        self.assertEqual(
            [], declared,
            "fx-dub declares runtime dependencies {0}. The package promises none, in "
            "SECURITY.md and on the landing page.".format(declared))

    def test_the_check_can_actually_fail(self):
        """A gate that cannot go red is theater. Prove this one fires."""
        self.assertEqual(["requests"], self._declared('dependencies = ["requests"]\n'))
        self.assertEqual([], self._declared("dependencies = []\n"))
        self.assertIsNone(self._declared("# no dependencies field here at all\n"))

    def test_the_comment_above_the_field_does_not_fool_it(self):
        """The real pyproject has 'Zero runtime dependencies' in prose above it."""
        body = "# Zero runtime dependencies, deliberately.\ndependencies = []\n"
        self.assertEqual([], self._declared(body))


if __name__ == "__main__":
    unittest.main()
