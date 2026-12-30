"""Synthetic FLAC header builder for the production decoder tests."""

import struct

FLAC_MAGIC = b"fLaC"
STREAMINFO_TYPE = 0
STREAMINFO_SIZE = 34
_HEADER_SIZE = len(FLAC_MAGIC) + 4  # magic + block header


def build_streaminfo(sample_rate, channels, bits_per_sample, total_samples,
                     min_block_size=4096, max_block_size=4096, md5=b"\x00" * 16,
                     last_block=False):
    """Build minimal synthetic FLAC header bytes — the inverse of :func:`parse_streaminfo`.

    Used by the tests so the decoder is exercised round-trip without shipping
    binary fixtures into the repo.
    """
    if not 1 <= channels <= 8:
        raise ValueError("channels must be 1..8")
    if not 4 <= bits_per_sample <= 32:
        raise ValueError("bits_per_sample must be 4..32")

    packed = (
        (sample_rate & 0xFFFFF) << 44
        | ((channels - 1) & 0x7) << 41
        | ((bits_per_sample - 1) & 0x1F) << 36
        | (total_samples & 0xFFFFFFFFF)
    )
    body = (
        struct.pack(">HH", min_block_size, max_block_size)
        + (0).to_bytes(3, "big")          # min frame size (unknown)
        + (0).to_bytes(3, "big")          # max frame size (unknown)
        + packed.to_bytes(8, "big")
        + bytes(md5)
    )
    assert len(body) == STREAMINFO_SIZE, len(body)
    header = bytes([STREAMINFO_TYPE | (0x80 if last_block else 0)]) + \
        STREAMINFO_SIZE.to_bytes(3, "big")
    return FLAC_MAGIC + header + body
