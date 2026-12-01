"""The gateway image decoder admits only the declared raster formats."""
from __future__ import annotations

import base64
import io
import struct
import zlib

import pytest
from PIL import Image

from model_gateway.client import GatewayError
from model_gateway.media import decode_image


def _png_bytes(size=(1, 1)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size).save(buffer, "PNG")
    return buffer.getvalue()


def _ico_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buffer, "ICO")
    return buffer.getvalue()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_a_valid_png_still_normalizes():
    out = decode_image(_b64(_png_bytes((2, 3))))
    with Image.open(io.BytesIO(out)) as image:
        assert image.format == "PNG" and image.size == (2, 3)


def test_a_container_format_declared_as_png_is_refused_before_load(monkeypatch):
    loaded = []
    original = Image.Image.load

    def spy(self):
        loaded.append(self.format)
        return original(self)

    monkeypatch.setattr(Image.Image, "load", spy)
    with pytest.raises(GatewayError) as refused:
        decode_image(_b64(_ico_bytes()), media="image/png")
    assert refused.value.status == 400
    assert "ICO" not in loaded


def test_a_jpeg_payload_declared_as_png_is_refused():
    buffer = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buffer, "JPEG")
    with pytest.raises(GatewayError):
        decode_image(_b64(buffer.getvalue()), media="image/png")


def test_each_declared_media_type_admits_its_own_format():
    for media, fmt in (("image/jpeg", "JPEG"), ("image/webp", "WEBP"), ("image/gif", "GIF")):
        buffer = io.BytesIO()
        Image.new("RGB", (1, 1)).save(buffer, fmt)
        assert decode_image(_b64(buffer.getvalue()), media=media)
