"""Atheris fuzzing harness for fx-dub parsers, manifest readers, and graph builders."""

from __future__ import annotations

import json
import os
import sys
import tempfile

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS_DIR = os.path.join(_REPO_ROOT, "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

try:
    import atheris  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    atheris = None

if atheris is not None:
    with atheris.instrument_imports():
        import audition_receipt
        import dialogue_receipt
        import media_probe
        import verify
        import vo_graphs
else:
    import audition_receipt
    import dialogue_receipt
    import media_probe
    import verify
    import vo_graphs


def _decode_text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def TestOneInput(data: bytes) -> None:
    """Fuzz fx-dub binary container probes, text/JSON verifiers, and graph builders."""
    if not data:
        return

    selector = data[0] % 7
    payload = data[1:]

    if selector == 0:
        try:
            media_probe.parse_streaminfo(payload)
        except (TypeError, ValueError):
            pass
        return

    if selector == 1:
        try:
            media_probe.probe_mp4(payload)
        except (TypeError, ValueError):
            pass
        return

    if selector == 2:
        text = _decode_text(payload)
        try:
            media_probe.parse_lufs(text)
        except (TypeError, ValueError):
            pass
        audition_receipt.caption_person_count(text)
        verify.normalize_text(text)
        return

    if selector == 3:
        text = _decode_text(payload)
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, (list, dict)):
            try:
                words = verify.normalize_words(decoded)
            except TypeError:
                words = []
            lines = decoded.get("lines", []) if isinstance(decoded, dict) else []
            if not isinstance(lines, list):
                lines = []
            result = verify.align_lines(lines, words)
            verify.casting_map(result)
            verify.check_all_lines_present(result)
            verify.check_no_invented_speech(result)
            verify.check_one_voice_per_line(result)
        return

    if selector == 4:
        text = _decode_text(payload)
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            decoded = None
        scene = decoded if isinstance(decoded, dict) else {}
        words_raw = decoded.get("words", []) if isinstance(decoded, dict) else (
            decoded if isinstance(decoded, list) else []
        )
        dialogue_receipt.check_dialogue(scene, words_raw)
        audition_receipt.scene_on_frame_count(decoded)
        return

    if selector == 5:
        with tempfile.TemporaryDirectory() as tmp:
            files = {
                "mix_00001_.flac": payload,
                "stem_bed_00001_.flac": payload,
                "stem_vo_00001_.flac": payload,
                "mix_lufs_00001_.txt": payload,
                "vo_lufs_00001_.txt": payload,
                "bed_lufs_00001_.txt": payload,
                "caption_00001_.txt": payload,
                "dubbed_00001_.mp4": payload,
            }
            for name, raw in files.items():
                with open(os.path.join(tmp, name), "wb") as handle:
                    handle.write(raw)
            audition_receipt.check_run(tmp, scene={"cast": {"A": {"on_frame": True}}})
        return

    text = _decode_text(payload)
    dur = float(int.from_bytes(payload[:2], "little")) / 100.0 if payload else 0.0
    try:
        vo_graphs.elevenlabs_sfx(text[:64], "fuzz/sfx", duration=dur)
    except (TypeError, ValueError):
        pass
    try:
        vo_graphs.place_exact("k.flac", dur, 1.0, 10.0, "fuzz/place")
    except (TypeError, ValueError):
        pass


def main() -> None:
    if atheris is None:
        raise RuntimeError("atheris is required to run the fuzzer")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
