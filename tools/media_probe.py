"""Container probes for fx-dub receipts — FLAC STREAMINFO and MP4 atoms, stdlib only.

Both readers exist because an fx-dub receipt is a *measurement*, not a report: the
sample rate of a mixed master and the presence of an audio track in a dubbed video
are the two claims most likely to be wrong and least likely to be noticed.

The MP4 reader deliberately reads BOTH the movie header (``mvhd``) and each track
header (``mdhd``). They disagree on real files — the audition fixture has a sane
track and a timescale-0 movie header — and a probe that reads only one of them
will report a confident wrong answer. See ``kb/fxdub.db`` traps.
"""

from __future__ import annotations

import math
import re
import struct

FLAC_MAGIC = b"fLaC"


def parse_streaminfo(data: bytes) -> dict:
    """Decode a FLAC file's STREAMINFO block into its audio parameters."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("parse_streaminfo expects bytes")
    if data[:4] != FLAC_MAGIC:
        raise ValueError("not a FLAC stream: missing 'fLaC' magic")
    if len(data) < 4 + 4 + 34:
        raise ValueError("truncated FLAC: no room for a STREAMINFO block")

    block_type = data[4] & 0x7F
    if block_type != 0:
        raise ValueError(
            "first metadata block is type {0}, expected STREAMINFO (0)".format(block_type)
        )
    block_len = int.from_bytes(data[5:8], "big")
    if block_len < 34:
        raise ValueError(
            "STREAMINFO block declares {0} bytes, minimum is 34".format(block_len)
        )
    body = data[8:8 + 34]
    packed = int.from_bytes(body[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    channels = ((packed >> 41) & 0x7) + 1
    bits_per_sample = ((packed >> 36) & 0x1F) + 1
    total_samples = packed & 0xFFFFFFFFF
    if sample_rate == 0:
        raise ValueError("STREAMINFO declares sample_rate 0 (invalid stream)")
    return {
        "sample_rate": sample_rate,
        "channels": channels,
        "bits_per_sample": bits_per_sample,
        "total_samples": total_samples,
        "duration_s": total_samples / sample_rate,
        "min_block_size": int.from_bytes(body[:2], "big"),
        "max_block_size": int.from_bytes(body[2:4], "big"),
        "md5": body[18:34].hex(),
    }


def _boxes(view, *, top=False):
    """Yield a bounded payload view for each child, including extended and final boxes."""
    pos = 0
    while pos < len(view):
        if len(view) - pos < 8:
            if top:
                return
            raise ValueError("incomplete box header")
        size, kind = struct.unpack_from(">I4s", view, pos)
        header = 8
        if size == 1:
            if len(view) - pos < 16:
                raise ValueError("truncated extended size")
            size = struct.unpack_from(">Q", view, pos + 8)[0]
            header = 16
        elif size == 0:
            size = len(view) - pos
        if size < header or size > len(view) - pos:
            raise ValueError("box exceeds its container")
        yield kind, size, view[pos + header:pos + size]
        pos += size


def _timing(payload):
    # FullBox flags, then two 32-bit (v0) or 64-bit (v1) timestamps.
    if payload and payload[0] == 0 and len(payload) >= 20:
        return struct.unpack_from(">II", payload, 12)
    if payload and payload[0] == 1 and len(payload) >= 32:
        return struct.unpack_from(">IQ", payload, 20)
    return None, None


def _media(payload):
    handler = timescale = duration = count = None
    for kind, _, box in _boxes(payload):
        if kind == b"mdhd":
            timescale, duration = _timing(box)
        elif kind == b"hdlr" and len(box) >= 12:
            handler = bytes(box[8:12]).decode("latin1")
        elif kind == b"minf":
            for key, _, table in _boxes(box):
                if key == b"stbl":
                    for tag, _, sizes in _boxes(table):
                        if tag == b"stsz" and len(sizes) >= 12:
                            count = struct.unpack_from(">I", sizes, 8)[0]
    return handler, timescale, duration, count


def probe_mp4(data: bytes) -> dict:
    """Inspect only container metadata. A zero movie timescale is reported separately."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("probe_mp4 expects bytes")
    atoms, tracks, handlers = [], [], []
    movie_timescale = movie_duration = frame_count = None
    for kind, size, payload in _boxes(memoryview(data), top=True):
        atoms.append({"type": kind.decode("latin1"), "size": size})
        if kind != b"moov":
            continue
        for tag, _, child in _boxes(payload):
            if tag == b"mvhd":
                movie_timescale, movie_duration = _timing(child)
            if tag != b"trak":
                continue
            for key, _, media in _boxes(child):
                if key != b"mdia":
                    continue
                handler, scale, duration, count = _media(media)
                if handler:
                    handlers.append(handler)
                if handler == "vide" and frame_count is None:
                    frame_count = count
                tracks.append({
                    "handler": handler, "timescale": scale, "duration": duration,
                    "duration_s": duration / scale if scale and duration is not None else None,
                })
    if not any(a["type"] == "ftyp" for a in atoms):
        raise ValueError("not an MP4/ISO-BMFF file: no 'ftyp' atom")

    return {
        "atoms": atoms,
        "complete": sum(atom["size"] for atom in atoms) == len(data),
        "movie_timescale": movie_timescale,
        "movie_duration": movie_duration,
        "movie_header_valid": bool(movie_timescale),
        "handlers": handlers,
        "tracks": tracks,
        "has_video_track": "vide" in handlers,
        "has_audio_track": "soun" in handlers,
        "frame_count": frame_count,
    }


def parse_lufs(text: str) -> float:
    """Pull the integrated loudness out of an AudioLoudnessMeter manifest.

    The in-graph meter writes ``Integrated Loudness: -12.32 LUFS`` via SaveText.
    """
    if not isinstance(text, str):
        raise TypeError("parse_lufs expects str")
    match = re.search(r"Integrated Loudness:\s*(-?\d+(?:\.\d+)?)\s*LUFS", text)
    if not match:
        raise ValueError("no 'Integrated Loudness: <n> LUFS' line in manifest")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError("non-finite Integrated Loudness value in manifest")
    return value
