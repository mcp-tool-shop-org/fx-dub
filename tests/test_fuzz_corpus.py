"""Deterministic CPU property and fuzz tests for fx-dub entrypoints."""

from __future__ import annotations

import json
import math
import os
import random
import struct
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUZZ_DIR = os.path.join(REPO_ROOT, "fuzz")
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))

for _path in (FUZZ_DIR, TOOLS_DIR, TESTS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import audition_receipt  # noqa: E402
import dialogue_receipt  # noqa: E402
import flac_info  # noqa: E402
import fuzz_fx_dub  # noqa: E402
import media_probe  # noqa: E402
import verify  # noqa: E402
import vo_graphs  # noqa: E402


class AtherisHarnessContractTests(unittest.TestCase):
    """The Atheris harness file exists, stays importable, and survives corpus inputs."""

    def test_harness_declares_atheris_entrypoint(self):
        path = os.path.join(FUZZ_DIR, "fuzz_fx_dub.py")
        with open(path, "r", encoding="utf-8") as handle:
            src = handle.read()
        self.assertIn("import atheris", src)
        self.assertIn("atheris.Fuzz()", src)

    def test_deterministic_fuzz_corpus_across_all_selectors(self):
        rng = random.Random(20261208)
        curated = [
            b"",
            b"\x00fLaC\x00\x00\x00\x22" + b"\x00" * 34,
            b"\x00fLaC\x00\x00\x00\x04" + b"\x00" * 40,
            b"\x01\x00\x00\x00\x08ftyp",
            b"\x01\x00\x00\x00\x0cftypisom\x00\x00\x00\x10mvhd\x00\x00",
            b"\x01\x00\x00\x00\x0cftypisom\x00\x00\x00\x10mvhd\x01\x00\x00",
            b"\x01\x00\x00\x00\x0cftypisomhdlr\x00\x00",
            b"\x01\x00\x00\x00\x0cftypisommdhd\x00\x00\x00",
            b"\x01\x00\x00\x00\x0cftypisomstsz\x00\x00",
            b"\x02Integrated Loudness: " + b"9" * 500 + b" LUFS",
            b"\x03" + json.dumps({"lines": [{"text": "hi", "speaker": None}], "words": [{"text": 123, "start": None}]}).encode(),
            b"\x04" + json.dumps({"lines": [{"speaker": "A", "text": "hello"}], "clip_duration_s": None}).encode(),
            b"\x05\x00\x00\x00\x0cftypisommdhd\x00",
            b"\x06\x00\x00hello",
        ]
        for sample in curated:
            fuzz_fx_dub.TestOneInput(sample)

        for i in range(700):
            selector = i % 7
            length = rng.randint(0, 256)
            body = bytes(rng.getrandbits(8) for _ in range(length))
            fuzz_fx_dub.TestOneInput(bytes([selector]) + body)


class ParserFuzzRegressionTests(unittest.TestCase):
    """Specific parser/verifier bugs uncovered during fuzz hardening."""

    def test_probe_mp4_survives_exact_eight_byte_ftyp_and_truncated_boxes(self):
        exact = struct.pack(">I", 8) + b"ftyp"
        info = media_probe.probe_mp4(exact)
        self.assertEqual(info["atoms"], [{"type": "ftyp", "size": 8}])

        for suffix in (
            b"mvhd",
            b"mvhd\x00\x00\x00",
            b"mvhd\x01\x00\x00\x00",
            b"hdlr\x00\x00",
            b"mdhd",
            b"mdhd\x00\x00\x00\x00",
            b"mdhd\x01\x00\x00\x00",
            b"stsz\x00\x00",
        ):
            with self.subTest(suffix=suffix):
                probed = media_probe.probe_mp4(exact + b"\x00\x00\x00\x08" + suffix)
                self.assertIn("atoms", probed)

    def test_parse_streaminfo_rejects_short_declared_block_length(self):
        header = b"fLaC" + bytes([0x00]) + (10).to_bytes(3, "big") + (b"\x00" * 34)
        with self.assertRaises(ValueError):
            media_probe.parse_streaminfo(header)

    def test_parse_lufs_rejects_non_string_and_overflow_inf(self):
        with self.assertRaises(TypeError):
            media_probe.parse_lufs(None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            media_probe.parse_lufs("Integrated Loudness: " + ("9" * 500) + " LUFS")

    def test_verify_handles_non_string_and_non_finite_word_entries(self):
        words = verify.normalize_words([
            {"text": 123, "start": 0.0, "end": 0.1},
            {"text": "untimed", "start": None, "end": None, "speaker": 7},
            {"text": "ok", "start": 0.0, "end": 0.3, "speaker": 7},
            {"text": "bad_nan", "start": float("nan"), "end": 1.0},
            {"text": "bad_str", "start": "nope", "end": 1.0},
            {"text": "bool_start", "start": True, "end": 1.0},
            {"text": "inverted", "start": 1.0, "end": 0.5},
        ])
        self.assertEqual(len(words), 1)
        self.assertEqual(words[0]["text"], "ok")
        self.assertEqual(words[0]["speaker"], "7")
        self.assertEqual(len(words.malformed_entries), 6)

        result = verify.align_lines(
            [{"text": "ok"}, {"speaker": "A", "text": "ok"}],
            words,
        )
        self.assertEqual(len(result.malformed_entries), 6)
        check = verify.check_one_voice_per_line(result)
        self.assertFalse(check.ok)

    def test_receipts_survive_malformed_scenes_and_glob_chars_in_path(self):
        self.assertIsNone(audition_receipt.caption_person_count(123))  # type: ignore[arg-type]
        self.assertIsNone(audition_receipt.scene_on_frame_count(["not", "a", "dict"]))  # type: ignore[arg-type]

        res = dialogue_receipt.check_dialogue(
            {"lines": ["bad", {"speaker": "A", "text": "hi", "max_gap_s": None}], "clip_duration_s": None},
            [{"text": "hi", "start": 0.0, "end": 0.3, "speaker_id": "s0"}],
        )
        self.assertIn("checks", res)

        with tempfile.TemporaryDirectory(prefix="fx[bracket]_") as tmp:
            run_result = audition_receipt.check_run(tmp)
            self.assertIn("checks", run_result)

    def test_vo_graphs_reject_nan_and_inf_parameters(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    vo_graphs.elevenlabs_sfx("rain", "fx/rain", duration=bad)
                with self.assertRaises(ValueError):
                    vo_graphs.elevenlabs_sfx("rain", "fx/rain", prompt_influence=bad)
                with self.assertRaises(ValueError):
                    vo_graphs.place_exact("k.flac", bad, 1.0, 10.0, "fx/place")
                with self.assertRaises(ValueError):
                    vo_graphs.mix_dialogue_anchored("b.flac", "v.flac", "fx/mix", bed_gain_db=bad)


class PropertyRoundTripTests(unittest.TestCase):
    """Deterministic property checks over valid generated inputs."""

    def test_flac_streaminfo_round_trip_property(self):
        rng = random.Random(1337)
        for _ in range(100):
            rate = rng.choice([16000, 22050, 24000, 44100, 48000, 96000])
            channels = rng.randint(1, 8)
            bps = rng.randint(4, 32)
            samples = rng.randint(0, 10_000_000)
            blob = flac_info.build_streaminfo(rate, channels, bps, samples)
            parsed = media_probe.parse_streaminfo(blob)
            self.assertEqual(parsed["sample_rate"], rate)
            self.assertEqual(parsed["channels"], channels)
            self.assertEqual(parsed["bits_per_sample"], bps)
            self.assertEqual(parsed["total_samples"], samples)
            self.assertTrue(math.isfinite(parsed["duration_s"]))

    def test_align_lines_conservation_property(self):
        rng = random.Random(4242)
        vocab = ["rain", "street", "night", "voice", "mac", "hello", "goodbye"]
        for _ in range(100):
            n_words = rng.randint(1, 15)
            spoken = [
                {
                    "text": rng.choice(vocab),
                    "start": i * 0.4,
                    "end": i * 0.4 + 0.3,
                    "speaker_id": f"s{rng.randint(0, 2)}",
                }
                for i in range(n_words)
            ]
            n_lines = rng.randint(0, 5)
            script = [
                {
                    "speaker": f"C{i % 2}",
                    "text": " ".join(rng.choice(vocab) for _ in range(rng.randint(1, 3))),
                }
                for i in range(n_lines)
            ]
            res = verify.align_lines(script, spoken)
            self.assertEqual(len(res.matched), n_lines)
            claimed_tokens = sum(
                len(verify.normalize_text(m["text"]))
                for m in res.matched
                if m.get("found")
            )
            self.assertEqual(claimed_tokens + len(res.unconsumed), n_words)


if __name__ == "__main__":
    unittest.main()
