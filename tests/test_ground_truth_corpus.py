"""Ground-truth calibration corpus tests over committed ElevenLabs/Whisper transcripts.

Closes the CI gap where synthetic unit fixtures passed without gating on the real
production transcripts archived under ``runs/`` and the authored scene script at
``docs/scenes/night-street.json``.

Stdlib-only (``unittest``) so both ``pytest -W error`` and the Python 3.10
``python -m unittest discover -s tests`` floor job execute the full corpus.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import dialogue_receipt  # noqa: E402
import verify  # noqa: E402

SCENE_PATH = os.path.join(REPO_ROOT, "docs", "scenes", "night-street.json")
VO_FINAL_WORDS = os.path.join(REPO_ROOT, "runs", "2026-08-22-vo-final", "VO_final_words.json")
FXVOX11_VERIFY_WORDS = os.path.join(
    REPO_ROOT, "runs", "2026-08-22-fxvox11-scene", "verify_words.json"
)
FXVOX11_VOICETRACK_WORDS = os.path.join(
    REPO_ROOT, "runs", "2026-08-22-fxvox11-scene", "voicetrack_words.json"
)
FXVOX13_FINAL_WORDS = os.path.join(
    REPO_ROOT, "runs", "2026-08-22-fxvox13-scene-v2", "final_verify_words.json"
)
MAC_BAKEOFF_A = os.path.join(REPO_ROOT, "runs", "2026-08-22-fxmac-bakeoff", "A_words.json")
MAC_BAKEOFF_NOPAUSE = os.path.join(
    REPO_ROOT, "runs", "2026-08-22-fxmac-bakeoff", "A_nopause_words.json"
)
MAC_BAKEOFF_NOPAUSE2 = os.path.join(
    REPO_ROOT, "runs", "2026-08-22-fxmac-bakeoff", "A_nopause2_words.json"
)


def _by_check(result: dict) -> dict[str, dict]:
    return {row["check"]: row for row in result["checks"]}


class GroundTruthCorpusTests(unittest.TestCase):
    """Gate both ``verify`` and ``dialogue_receipt`` on committed real transcripts."""

    @classmethod
    def setUpClass(cls) -> None:
        with open(SCENE_PATH, "r", encoding="utf-8") as handle:
            cls.scene = json.load(handle)

    def test_committed_corpus_files_exist(self) -> None:
        for path in (
            SCENE_PATH,
            VO_FINAL_WORDS,
            FXVOX11_VERIFY_WORDS,
            FXVOX11_VOICETRACK_WORDS,
            FXVOX13_FINAL_WORDS,
            MAC_BAKEOFF_A,
            MAC_BAKEOFF_NOPAUSE,
            MAC_BAKEOFF_NOPAUSE2,
        ):
            self.assertTrue(os.path.isfile(path), f"missing committed corpus file: {path}")

    def test_vo_final_approved_render_passes_every_check(self) -> None:
        """The approved 2-speaker final render passes all content, timing, and casting gates."""
        words = dialogue_receipt.load_words(VO_FINAL_WORDS)
        align_res = verify.align_lines(self.scene["lines"], words)

        self.assertEqual(align_res.malformed_entries, [])
        self.assertEqual(align_res.missing, [])
        self.assertEqual(align_res.invented_words, [])
        self.assertTrue(verify.check_all_lines_present(align_res).ok)
        self.assertTrue(verify.check_no_invented_speech(align_res).ok)
        self.assertTrue(verify.check_one_voice_per_line(align_res).ok)

        # Casting separates the two real speakers cleanly and ASR logprobs survive normalization.
        self.assertEqual(verify.casting_map(align_res), {"VOICE": ["speaker_0"], "MAC": ["speaker_1"]})
        for matched in align_res.matched:
            self.assertTrue(matched["found"])
            self.assertIn("min_logprob", matched)
            self.assertIn("mean_logprob", matched)

        receipt = dialogue_receipt.check_dialogue(self.scene, words)
        failed = [row["check"] for row in receipt["checks"] if not row["ok"]]
        self.assertEqual(failed, [], f"approved VO_final_words.json failed checks: {failed}")
        mac_line = receipt["measured"]["lines"][1]
        self.assertLessEqual(mac_line["max_internal_gap_s"], 0.15)

    def test_fxvox11_dropped_mac_line_fails_presence_checks(self) -> None:
        """Real defect: ``fxvox11/verify_words.json`` dropped MAC's entire reply."""
        words = dialogue_receipt.load_words(FXVOX11_VERIFY_WORDS)
        align_res = verify.align_lines(self.scene["lines"], words)

        self.assertEqual(len(align_res.missing), 1)
        self.assertEqual(align_res.missing[0]["speaker"], "MAC")
        self.assertFalse(verify.check_all_lines_present(align_res).ok)
        self.assertTrue(verify.check_no_invented_speech(align_res).ok)

        receipt = dialogue_receipt.check_dialogue(self.scene, words)
        checks = _by_check(receipt)
        self.assertTrue(checks["transcript_evidence"]["ok"])
        self.assertTrue(checks["line_present:0:VOICE"]["ok"])
        self.assertFalse(checks["line_present:1:MAC"]["ok"])
        self.assertTrue(checks["line_present:2:VOICE"]["ok"])
        self.assertTrue(checks["line_present:3:VOICE"]["ok"])
        self.assertTrue(checks["no_invented_speech"]["ok"])
        self.assertTrue(checks["no_overlap"]["ok"])
        self.assertTrue(checks["fits_clip"]["ok"])

    def test_fxvox13_scene_v2_recovers_casting_but_catches_mac_straggle(self) -> None:
        """Real defect: ``fxvox13`` restored MAC's voice but left a 0.38s pause (>0.15s budget)."""
        words = dialogue_receipt.load_words(FXVOX13_FINAL_WORDS)
        receipt = dialogue_receipt.check_dialogue(self.scene, words)
        checks = _by_check(receipt)

        self.assertTrue(checks["transcript_evidence"]["ok"])
        for idx, line in enumerate(self.scene["lines"]):
            self.assertTrue(checks[f"line_present:{idx}:{line['speaker']}"]["ok"])
        self.assertTrue(checks["one_voice_per_character"]["ok"])
        self.assertTrue(checks["characters_are_distinct"]["ok"])
        self.assertTrue(checks["no_invented_speech"]["ok"])
        self.assertFalse(checks["no_internal_straggle"]["ok"])

        mac_line = receipt["measured"]["lines"][1]
        self.assertGreater(mac_line["max_internal_gap_s"], 0.30)

    def test_fxmac_bakeoff_pause_staircase_against_strict_budget(self) -> None:
        """Three real MAC takes trace the exact pause regression -> partial fix -> passing fix."""
        gaps: list[float] = []
        straggle_ok: list[bool] = []
        for path in (MAC_BAKEOFF_A, MAC_BAKEOFF_NOPAUSE, MAC_BAKEOFF_NOPAUSE2):
            words = dialogue_receipt.load_words(path)
            receipt = dialogue_receipt.check_dialogue(self.scene, words, only_speaker="MAC")
            checks = _by_check(receipt)
            self.assertTrue(checks["transcript_evidence"]["ok"], path)
            self.assertTrue(checks["line_present:0:MAC"]["ok"], path)
            self.assertTrue(checks["no_invented_speech"]["ok"], path)
            gaps.append(receipt["measured"]["lines"][0]["max_internal_gap_s"])
            straggle_ok.append(checks["no_internal_straggle"]["ok"])

        # Strict monotonic reduction: 1.88s -> 0.18s -> 0.12s (against 0.15s line budget).
        self.assertGreater(gaps[0], 1.5)
        self.assertGreater(gaps[0], gaps[1])
        self.assertGreater(gaps[1], gaps[2])
        self.assertEqual(straggle_ok, [False, False, True])

    def test_stem_only_speaker_catches_other_character_bleed_on_real_voicetrack(self) -> None:
        """Checking a two-speaker voicetrack as VOICE-only flags MAC's words as invented speech."""
        words = dialogue_receipt.load_words(FXVOX11_VOICETRACK_WORDS)
        receipt = dialogue_receipt.check_dialogue(self.scene, words, only_speaker="VOICE")
        checks = _by_check(receipt)

        self.assertTrue(checks["line_present:0:VOICE"]["ok"])
        self.assertTrue(checks["line_present:1:VOICE"]["ok"])
        self.assertTrue(checks["line_present:2:VOICE"]["ok"])
        self.assertFalse(checks["no_invented_speech"]["ok"])
        self.assertEqual(
            receipt["measured"]["unconsumed_words"],
            ["not", "bad", "can't", "complain"],
        )

    def test_cli_entrypoint_gates_real_transcripts_end_to_end(self) -> None:
        """The shipped ``tools/dialogue_receipt.py`` CLI exits 0 on VO_final and 1 on broken runs."""
        cli = os.path.join(REPO_ROOT, "tools", "dialogue_receipt.py")
        with tempfile.TemporaryDirectory() as tmpdir:
            pass_json = os.path.join(tmpdir, "vo_final_receipt.json")
            fail_json = os.path.join(tmpdir, "fxvox11_receipt.json")

            proc_ok = subprocess.run(
                [sys.executable, cli, SCENE_PATH, VO_FINAL_WORDS, "--json", pass_json],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            with open(pass_json, "r", encoding="utf-8") as handle:
                ok_data = json.load(handle)
            self.assertTrue(all(row["ok"] for row in ok_data["checks"]))

            proc_fail = subprocess.run(
                [sys.executable, cli, SCENE_PATH, FXVOX11_VERIFY_WORDS, "--json", fail_json],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc_fail.returncode, 1, proc_fail.stdout + proc_fail.stderr)
            with open(fail_json, "r", encoding="utf-8") as handle:
                fail_data = json.load(handle)
            failed_names = [row["check"] for row in fail_data["checks"] if not row["ok"]]
            self.assertIn("line_present:1:MAC", failed_names)


if __name__ == "__main__":
    unittest.main()
