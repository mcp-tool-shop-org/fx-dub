"""Tests for ``tools/vo_graphs.py``.

Two obligations here. First, every builder must emit a structurally sound API
graph -- ``graph_lint.api_structural_findings`` is the same check the platform's
pre-flight runs, so a builder that fails it would have failed a submit.

Second, and the reason this file matters: every builder must come out CLEAN
under ``graph_lint.API_DETECTORS``. Those detectors encode traps that each cost
a real failed job on 2026-08-22. Wiring them to the builders means the shapes
that burned us cannot be re-authored by hand and quietly submitted again.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import graph_lint  # noqa: E402
import vo_graphs  # noqa: E402


def build_one_of_each():
    """Every builder, with arguments that reflect real use."""
    return {
        "bytedance_text_only": vo_graphs.bytedance_text_only(
            "A man speaks.\n\nNot bad, can't complain.", "fx/a", pitch_rate=-2),
        "bytedance_audio_reference": vo_graphs.bytedance_audio_reference(
            "ref.flac", "The speaker is @Audio1.\n\nHey.", "fx/b"),
        "elevenlabs_clone_tts": vo_graphs.elevenlabs_clone_tts(
            "ref.flac", "Hey there.", "fx/c"),
        "elevenlabs_sfx": vo_graphs.elevenlabs_sfx(
            "quill scratch on parchment, ledger shut", "fx/sfx", duration=0.8),
        "splice": vo_graphs.splice("clip.flac", [(0.3, 0.7), (2.7, 0.9)], "fx/d"),
        "place": vo_graphs.place("clip.flac", 2.28, "fx/e"),
        "mix": vo_graphs.mix("a.flac", "b.flac", "fx/f", gain_b_db=-12),
        "transcribe": vo_graphs.transcribe("clip.flac", "fx/g"),
    }


class StructureTests(unittest.TestCase):
    def setUp(self):
        self.graphs = build_one_of_each()

    def test_every_builder_emits_a_sound_api_graph(self):
        for name, graph in self.graphs.items():
            findings = graph_lint.api_structural_findings(graph)
            self.assertEqual(findings, [], "{0}: {1}".format(name, graph_lint.describe(findings)))

    def test_every_builder_emits_a_non_empty_node_map(self):
        for name, graph in self.graphs.items():
            self.assertTrue(graph, name)
            for node_id, node in graph.items():
                self.assertIn("class_type", node, "{0}/{1}".format(name, node_id))

    def test_audio_producing_builders_terminate_in_a_saver(self):
        for name in ("bytedance_text_only", "bytedance_audio_reference",
                     "elevenlabs_clone_tts", "elevenlabs_sfx", "splice", "place", "mix"):
            types = {n["class_type"] for n in self.graphs[name].values()}
            self.assertIn("SaveAudioAdvanced", types, name)

    def test_transcribe_terminates_in_savetext(self):
        types = {n["class_type"] for n in self.graphs["transcribe"].values()}
        self.assertIn("SaveText", types)


class TrapComplianceTests(unittest.TestCase):
    """The builders must not reproduce any trap the detectors encode."""

    def test_no_builder_trips_a_blocking_detector(self):
        #: audio-reference mode always raises the verification marker by design;
        #: it is a "gate this output" flag, not a wiring defect.
        advisory = {"api_bytedance_reference_unverified"}
        for name, graph in build_one_of_each().items():
            fired = graph_lint.fired_api(graph) - advisory
            self.assertEqual(fired, set(), "{0} tripped {1}".format(name, fired))

    def test_clone_builder_uses_the_runtime_slot_name(self):
        graph = vo_graphs.elevenlabs_clone_tts("ref.flac", "hi", "fx/x")
        clone = [n for n in graph.values() if n["class_type"] == "ElevenLabsInstantVoiceClone"][0]
        self.assertIn("files.audio0", clone["inputs"])
        self.assertNotIn("files.item_1", clone["inputs"])

    def test_no_builder_emits_the_broken_audiopad_node(self):
        for name, graph in build_one_of_each().items():
            types = {n["class_type"] for n in graph.values()}
            self.assertNotIn("AudioPad", types, name)

    def test_audio_reference_builder_is_flagged_for_verification(self):
        graph = vo_graphs.bytedance_audio_reference("r.flac", "The speaker is @Audio1.", "fx/y")
        self.assertIn("api_bytedance_reference_unverified", graph_lint.fired_api(graph))

    def test_transcribe_respects_the_diarize_constraints(self):
        node = [n for n in vo_graphs.transcribe("c.flac", "p").values()
                if n["class_type"] == "ElevenLabsSpeechToText"][0]
        self.assertEqual(node["inputs"]["num_speakers"], 0)
        self.assertLessEqual(node["inputs"]["model.diarization_threshold"], 0.4)


class SpliceTests(unittest.TestCase):
    def test_single_span_needs_no_concat(self):
        graph = vo_graphs.splice("c.flac", [(0.0, 1.0)], "fx/s")
        self.assertNotIn("AudioConcat", {n["class_type"] for n in graph.values()})

    def test_three_spans_chain_two_concats(self):
        graph = vo_graphs.splice("c.flac", [(0, 1), (2, 1), (4, 1)], "fx/s")
        concats = [n for n in graph.values() if n["class_type"] == "AudioConcat"]
        self.assertEqual(len(concats), 2)

    def test_empty_spans_is_rejected(self):
        with self.assertRaises(ValueError):
            vo_graphs.splice("c.flac", [], "fx/s")

    def test_spans_are_trimmed_in_order(self):
        graph = vo_graphs.splice("c.flac", [(0.3, 0.7), (2.7, 0.9)], "fx/s")
        trims = [n["inputs"] for n in graph.values() if n["class_type"] == "TrimAudioDuration"]
        self.assertEqual(sorted(t["start_index"] for t in trims), [0.3, 2.7])


class GapClosingTests(unittest.TestCase):
    #: The real measurement from candidate A: 1.880s of dead air mid-line.
    WORDS = [
        {"text": "not", "start": 0.419, "end": 0.619},
        {"text": "bad", "start": 0.639, "end": 0.899},
        {"text": "can't", "start": 2.779, "end": 3.000},
        {"text": "complain", "start": 3.039, "end": 3.479},
    ]

    def test_closes_the_measured_gap_to_under_the_directors_budget(self):
        spans = vo_graphs.gap_closing_spans(self.WORDS, after_index=1)
        (s0, d0), (s1, _d1) = spans
        joined_gap = (s0 + d0 - self.WORDS[1]["end"]) + (self.WORDS[2]["start"] - s1)
        self.assertLess(joined_gap, 0.15, "gap after splice: {0:.3f}s".format(joined_gap))

    def test_keeps_every_word(self):
        (s0, d0), (s1, d1) = vo_graphs.gap_closing_spans(self.WORDS, after_index=1)
        self.assertLessEqual(s0, self.WORDS[0]["start"])
        self.assertGreaterEqual(s0 + d0, self.WORDS[1]["end"])
        self.assertLessEqual(s1, self.WORDS[2]["start"])
        self.assertGreaterEqual(s1 + d1, self.WORDS[-1]["end"])

    def test_spans_do_not_overlap_or_run_backwards(self):
        (s0, d0), (s1, d1) = vo_graphs.gap_closing_spans(self.WORDS, after_index=1)
        self.assertGreater(d0, 0)
        self.assertGreater(d1, 0)
        self.assertGreaterEqual(s1, s0 + d0 - 1e-9)

    def test_rejects_an_index_with_no_successor(self):
        with self.assertRaises(ValueError):
            vo_graphs.gap_closing_spans(self.WORDS, after_index=len(self.WORDS) - 1)


class PackageVersionTests(unittest.TestCase):
    """The version lives in two files; release.yml fails a publish on a tag
    mismatch, but nothing previously caught the two files disagreeing with each
    other. A drifted __version__ ships silently and misreports itself at runtime.
    """

    def _pyproject_version(self):
        """Read the version without a TOML parser.

        ``tomllib`` is 3.11+, and this package declares ``requires-python
        >=3.10`` — so importing it here would make the test suite itself
        unrunnable on the floor version the package claims to support. That is
        exactly what happened: 3.12 was green and 3.10 was red.

        A regex over one literal line is enough, and it keeps the test honest on
        every interpreter the package supports.
        """
        import re
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "pyproject.toml")
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r'^version\s*=\s*"([^"]+)"', line)
                if match:
                    return match.group(1)
        self.fail("no version line in pyproject.toml")

    def test_package_version_matches_pyproject(self):
        # tools/__init__.py is the package init; read the literal directly rather
        # than importing it under a name that only exists post-build.
        init = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tools", "__init__.py")
        ns = {}
        with open(init, "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("__version__"):
                    exec(line, ns)  # noqa: S102 - reading our own literal
                    break
        self.assertEqual(ns.get("__version__"), self._pyproject_version())

    def test_version_is_pep440_release(self):
        self.assertRegex(self._pyproject_version(), r"^\d+\.\d+\.\d+$")


class SfxBuilderTests(unittest.TestCase):
    """One-shot SFX via ElevenLabsTextToSoundEffects / eleven_sfx_v2."""

    def test_emits_dotted_dynamic_combo_keys_and_saves_flac(self):
        g = vo_graphs.elevenlabs_sfx(
            "distant cannon report, timber splinter", "portlight/enc_hit",
            duration=0.7, loop=False, prompt_influence=0.4)
        self.assertEqual([], graph_lint.api_structural_findings(g))
        self.assertEqual(set(), graph_lint.fired_api(g))
        node = [n for n in g.values()
                if n["class_type"] == "ElevenLabsTextToSoundEffects"][0]
        inputs = node["inputs"]
        self.assertEqual("eleven_sfx_v2", inputs["model"])
        self.assertIn("model.duration", inputs)
        self.assertIn("model.loop", inputs)
        self.assertIn("model.prompt_influence", inputs)
        self.assertNotIn("duration", inputs)
        self.assertEqual(0.7, inputs["model.duration"])
        self.assertIs(False, inputs["model.loop"])
        self.assertEqual(0.4, inputs["model.prompt_influence"])
        self.assertEqual("opus_48000_192", inputs["output_format"])
        save = [n for n in g.values() if n["class_type"] == "SaveAudioAdvanced"][0]
        self.assertEqual("flac", save["inputs"]["format"])

    def test_rejects_duration_below_schema_floor(self):
        with self.assertRaises(ValueError):
            vo_graphs.elevenlabs_sfx("soft thud", "fx/x", duration=0.49)

    def test_rejects_duration_above_schema_ceiling(self):
        with self.assertRaises(ValueError):
            vo_graphs.elevenlabs_sfx("soft thud", "fx/x", duration=30.1)

    def test_rejects_prompt_influence_out_of_range(self):
        with self.assertRaises(ValueError):
            vo_graphs.elevenlabs_sfx("soft thud", "fx/x", prompt_influence=1.1)

    def test_allows_mp3_output_format(self):
        g = vo_graphs.elevenlabs_sfx("coins on wood", "fx/x",
                                    duration=0.5, output_format="mp3_44100_192")
        node = [n for n in g.values()
                if n["class_type"] == "ElevenLabsTextToSoundEffects"][0]
        self.assertEqual("mp3_44100_192", node["inputs"]["output_format"])


class PictureStageTests(unittest.TestCase):
    """The lip-sync builders. Added after session 5 hand-typed every one of these
    into a chat window -- the exact mistake this module exists to prevent."""

    def _clean(self, graph):
        self.assertEqual([], graph_lint.api_structural_findings(graph))
        self.assertEqual(set(), graph_lint.fired_api(graph))

    def test_lipsync_pins_the_speaker_and_is_clean(self):
        g = vo_graphs.lipsync("clip.mp4", "mac.flac", "fxdub19/out",
                              speaker_x=348, speaker_y=122, speaker_frame=60)
        self._clean(g)
        node = [n for n in g.values() if n["class_type"] == "SyncLipSyncNode"][0]
        self.assertEqual("coordinates", node["inputs"]["model.speaker_selection"])
        self.assertEqual("silence", node["inputs"]["model.sync_mode"])
        self.assertEqual(348, node["inputs"]["model.speaker_x"])

    def test_lipsync_default_mode_leaves_the_picture_alone(self):
        g = vo_graphs.lipsync("clip.mp4", "mac.flac", "p", speaker_x=1, speaker_y=1)
        self.assertEqual([], graph_lint.api_lipsync_resizing_sync_mode(g))

    def test_lipsync_resizing_mode_is_caught_by_the_lint(self):
        """The builder does not forbid remap -- the detector reports it."""
        g = vo_graphs.lipsync("clip.mp4", "mac.flac", "p", speaker_x=1, speaker_y=1,
                              sync_mode="remap")
        self.assertTrue(graph_lint.api_lipsync_resizing_sync_mode(g))

    def test_save_video_never_carries_codec_encoding(self):
        """codec.encoding crashes pre-flight with no verdict at all."""
        g = vo_graphs.lipsync("c.mp4", "a.flac", "p", speaker_x=1, speaker_y=1)
        save = [n for n in g.values() if n["class_type"] == "SaveVideo"][0]
        self.assertFalse([k for k in save["inputs"] if k.startswith("codec.")])

    def test_mux_avoids_the_broken_node_and_is_clean(self):
        """AudioVideoCombine is broken on cloud; the detector must agree."""
        g = vo_graphs.mux("clip.mp4", "mix.flac", "fxdub21/dubbed")
        self._clean(g)
        self.assertFalse(any(n["class_type"] == "AudioVideoCombine" for n in g.values()))
        self.assertTrue(any(n["class_type"] == "VHS_VideoCombine" for n in g.values()))
        self.assertTrue(graph_lint.api_broken_node(
            {"1": {"class_type": "AudioVideoCombine", "inputs": {}}}))

    def test_mux_drives_frame_rate_from_a_link(self):
        """A bare frame_rate widget reads 8 and silently doubles the duration."""
        g = vo_graphs.mux("clip.mp4", "mix.flac", "p")
        combine = [n for n in g.values() if n["class_type"] == "VHS_VideoCombine"][0]
        self.assertIsInstance(combine["inputs"]["frame_rate"], list)

    def test_frames_emits_one_save_per_index(self):
        g = vo_graphs.frames("clip.mp4", "fxdub16", [20, 60, 120])
        self._clean(g)
        saves = [n for n in g.values() if n["class_type"] == "SaveImage"]
        self.assertEqual(3, len(saves))
        self.assertEqual(
            {"fxdub16/f020", "fxdub16/f060", "fxdub16/f120"},
            {n["inputs"]["filename_prefix"] for n in saves})

    def test_place_exact_lands_on_the_total(self):
        """2.279 lead + 1.415 clip + tail must total the picture exactly."""
        g = vo_graphs.place_exact("mac.flac", 2.279, 1.415, 10.0625, "fxdub18/mac")
        self._clean(g)
        durations = [n["inputs"]["duration"] for n in g.values()
                     if n["class_type"] == "EmptyAudio"]
        self.assertAlmostEqual(10.0625, sum(durations) + 1.415, places=6)

    def test_place_exact_refuses_a_clip_that_does_not_fit(self):
        with self.assertRaises(ValueError):
            vo_graphs.place_exact("mac.flac", 8.0, 4.0, 10.0625, "p")


class MixDialogueAnchoredTests(unittest.TestCase):
    """Cover the delivered dialogue-anchored mix builder and its AudioMix bounds."""

    def test_emits_valid_graph_with_bed_on_audio_1_and_vo_boost_ahead_of_bus(self):
        g = vo_graphs.mix_dialogue_anchored(
            "bed.flac", "vo.flac", "fxdub/mix", vo_gain_db=7, bed_gain_db=-12.0
        )
        self.assertEqual([], graph_lint.api_structural_findings(g))
        self.assertEqual(set(), graph_lint.fired_api(g))
        boost = [n for n in g.values() if n["class_type"] == "AudioAdjustVolume"][0]
        mix_node = [n for n in g.values() if n["class_type"] == "AudioMix"][0]
        save = [n for n in g.values() if n["class_type"] == "SaveAudioAdvanced"][0]
        self.assertEqual(boost["inputs"]["volume"], 7)
        self.assertEqual(mix_node["inputs"]["audio_1"], ["1", 0])
        self.assertEqual(mix_node["inputs"]["audio_2"], ["3", 0])
        self.assertEqual(mix_node["inputs"]["gain_1_db"], -12.0)
        self.assertEqual(mix_node["inputs"]["gain_2_db"], 0.0)
        self.assertEqual(save["inputs"]["filename_prefix"], "fxdub/mix")

    def test_accepts_audiomix_gain_boundaries(self):
        for bound in (vo_graphs.AUDIOMIX_GAIN_MIN_DB, vo_graphs.AUDIOMIX_GAIN_MAX_DB):
            with self.subTest(bed_gain_db=bound):
                g = vo_graphs.mix_dialogue_anchored("bed.flac", "vo.flac", "p", bed_gain_db=bound)
                self.assertEqual([], graph_lint.api_structural_findings(g))

    def test_rejects_invalid_or_out_of_range_bed_gain_db(self):
        for bad in (-24.1, 6.1, True, False, float("nan"), float("inf"), "-12"):
            with self.subTest(bed_gain_db=bad):
                with self.assertRaises(ValueError):
                    vo_graphs.mix_dialogue_anchored("bed.flac", "vo.flac", "p", bed_gain_db=bad)


if __name__ == "__main__":
    unittest.main()
