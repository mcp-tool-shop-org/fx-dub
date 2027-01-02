"""Brand asset regressions.

The logo was shipped once with a fat transparent margin baked into the canvas,
which made every downstream layout (README, landing page, handbook) size it
wrong. The fix was a tight crop; this pins it so a regenerated asset cannot
quietly reintroduce the padding.
"""

from __future__ import annotations

import os
import struct
import unittest
import zlib

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(REPO_ROOT, "docs", "assets")

REQUIRED_ASSETS = ("logo.png", "logo.svg", "mark.png", "mark.svg")

#: How much fully transparent margin the canvas may carry on any side.
MAX_ALPHA_MARGIN_PX = 4

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COLOR_MODES = {
    0: ("L", 1),
    2: ("RGB", 3),
    3: ("P", 1),
    4: ("LA", 2),
    6: ("RGBA", 4),
}


def _asset(name):
    return os.path.join(ASSETS_DIR, name)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _read_png_info(path: str) -> tuple[int, int, str, tuple[int, int, int, int] | None]:
    """Parse an 8-bit non-interlaced PNG with stdlib only.

    Returns ``(width, height, mode, alpha_bbox)``, where ``alpha_bbox`` matches
    Pillow's ``(left, top, right, bottom)`` for non-zero alpha pixels (or
    ``None`` when every pixel is fully transparent).
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 33 or data[:8] != _PNG_SIGNATURE:
        raise ValueError(f"{path} is not a valid PNG")

    pos = 8
    width = height = bit_depth = color_type = interlace = -1
    idat_chunks: list[bytes] = []
    while pos + 12 <= len(data):
        length, chunk_type = struct.unpack(">I4s", data[pos : pos + 8])
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            raise ValueError(f"{path} has a truncated {chunk_type!r} chunk")
        chunk_data = data[chunk_start:chunk_end]
        pos = chunk_end + 4
        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, _comp, _flt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
        elif chunk_type == b"IDAT":
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            break

    if width <= 0 or height <= 0 or color_type not in _PNG_COLOR_MODES:
        raise ValueError(f"{path} has unsupported IHDR metadata")
    if bit_depth != 8 or interlace != 0:
        raise ValueError(
            f"{path} uses unsupported bit_depth={bit_depth} interlace={interlace}"
        )

    mode, bpp = _PNG_COLOR_MODES[color_type]
    if mode in ("L", "RGB"):
        return width, height, mode, (0, 0, width, height)
    if mode not in ("LA", "RGBA"):
        raise ValueError(f"{path} uses unsupported color mode {mode}")

    raw = zlib.decompress(b"".join(idat_chunks))
    stride = width * bpp
    expected = height * (stride + 1)
    if len(raw) != expected:
        raise ValueError(f"{path} decompressed to {len(raw)} bytes, expected {expected}")

    prev = bytearray(stride)
    left = width
    top = height
    right = 0
    bottom = 0
    alpha_offset = bpp - 1

    offset = 0
    for y in range(height):
        ftype = raw[offset]
        offset += 1
        row = raw[offset : offset + stride]
        offset += stride

        if ftype == 0:
            recon = bytearray(row)
        elif ftype == 1:
            recon = bytearray(stride)
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                recon[i] = (row[i] + a) & 0xFF
        elif ftype == 2:
            recon = bytearray((row[i] + prev[i]) & 0xFF for i in range(stride))
        elif ftype == 3:
            recon = bytearray(stride)
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                recon[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            recon = bytearray(stride)
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                recon[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        else:
            raise ValueError(f"{path} has invalid PNG filter type {ftype}")

        alphas = recon[alpha_offset::bpp]
        if any(alphas):
            if y < top:
                top = y
            bottom = y + 1
            for x, alpha in enumerate(alphas):
                if alpha:
                    if x < left:
                        left = x
                    break
            for x in range(width - 1, -1, -1):
                if alphas[x]:
                    if x + 1 > right:
                        right = x + 1
                    break

        prev = recon

    bbox = (left, top, right, bottom) if bottom > top and right > left else None
    return width, height, mode, bbox


class BrandAssetFileTests(unittest.TestCase):
    def test_assets_directory_exists(self):
        self.assertTrue(os.path.isdir(ASSETS_DIR), ASSETS_DIR)

    def test_required_assets_exist(self):
        for name in REQUIRED_ASSETS:
            with self.subTest(asset=name):
                self.assertTrue(os.path.isfile(_asset(name)), _asset(name))

    def test_required_assets_are_not_empty(self):
        for name in REQUIRED_ASSETS:
            with self.subTest(asset=name):
                self.assertGreater(os.path.getsize(_asset(name)), 0)

    def test_svgs_are_svg(self):
        for name in (n for n in REQUIRED_ASSETS if n.endswith(".svg")):
            with self.subTest(asset=name):
                with open(_asset(name), "r", encoding="utf-8", errors="replace") as fh:
                    head = fh.read(2048)
                self.assertIn("<svg", head)


class BrandAssetImageTests(unittest.TestCase):
    def test_logo_is_rgba(self):
        _width, _height, mode, _bbox = _read_png_info(_asset("logo.png"))
        self.assertEqual("RGBA", mode)

    def test_logo_alpha_bbox_is_tight(self):
        """The 'cropped properly' regression: no transparent gutter around the mark."""
        width, height, _mode, bbox = _read_png_info(_asset("logo.png"))

        self.assertIsNotNone(bbox, "logo.png is fully transparent")
        left, top, right, bottom = bbox
        margins = {
            "left": left,
            "top": top,
            "right": width - right,
            "bottom": height - bottom,
        }
        for side, margin in sorted(margins.items()):
            with self.subTest(side=side):
                self.assertLessEqual(
                    margin, MAX_ALPHA_MARGIN_PX,
                    "logo.png has {0}px of transparent {1} margin (canvas {2}x{3}, "
                    "alpha bbox {4}) — re-crop it".format(margin, side, width, height, bbox))

    def test_mark_is_square(self):
        width, height, _mode, _bbox = _read_png_info(_asset("mark.png"))
        self.assertEqual(width, height, "mark.png is {0}x{1}, must be square".format(width, height))

    def test_mark_has_pixels(self):
        _width, _height, _mode, bbox = _read_png_info(_asset("mark.png"))
        self.assertIsNotNone(bbox, "mark.png is fully transparent")


if __name__ == "__main__":
    unittest.main()
