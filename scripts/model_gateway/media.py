"""Image decoding and normalization for model-gateway vision and chat requests."""

from __future__ import annotations

import base64
import binascii
import io

from .client import GatewayError


# Declared media type -> the one Pillow decoder allowed to open it. Without
# ``formats=`` Pillow sniffs every registered plugin, and container formats
# (ICO) fully decode an embedded image inside ``Image.open`` before the pixel
# bound below ever runs.
_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP", "image/gif": "GIF"}


def decode_image(value, media="image/png"):
    if not isinstance(value, str) or len(value) > 7_000_000 or media not in _FORMATS:
        raise GatewayError("invalid_request", "Invalid model image", 400)
    from PIL import Image
    try:
        raw = base64.b64decode(value, validate=True)
        if not raw or len(raw) > 5_000_000:
            raise ValueError("image size")
        with Image.open(io.BytesIO(raw), formats=[_FORMATS[media]]) as image:
            if image.format != _FORMATS[media]:
                raise ValueError("image format")
            if image.width * image.height > 16_000_000 or image.width <= 0 or image.height <= 0:
                raise ValueError("image pixels")
            image.load()
            output = io.BytesIO()
            image.convert("RGB").save(output, "PNG")
        if output.tell() > 5_000_000:
            raise ValueError("normalized image size")
        return output.getvalue()
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise GatewayError("invalid_request", "Invalid model image", 400) from exc
