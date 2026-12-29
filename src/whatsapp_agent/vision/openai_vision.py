"""
OpenAI Vision Language Model Provider.

Uses OpenAI GPT-4o-mini (or configured vision-capable GPT model) to understand
images, extract visible text/logos, and answer user questions about attached photos.
"""

from __future__ import annotations

import base64
import io
import time
from typing import Any

import httpx
from openai import APIConnectionError, APITimeoutError, InternalServerError, RateLimitError
from PIL import Image
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from whatsapp_agent.agents.llm_provider import get_openai_client
from whatsapp_agent.config.settings import get_settings
from whatsapp_agent.core.exceptions import VisionError
from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)

_TRANSIENT_VISION_ERRORS = (
    APIConnectionError,
    APITimeoutError,
    RateLimitError,
    InternalServerError,
    httpx.TransportError,
    httpx.TimeoutException,
)
_MAX_VISION_DIMENSION = 2048
_SUPPORTED_VISION_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def _detect_mime_type(image_bytes: bytes) -> str:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"RIFF") and b"WEBP" in image_bytes[:16]:
        return "image/webp"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "application/octet-stream"


def _normalize_image_for_vision(image_bytes: bytes) -> tuple[bytes, str]:
    """Ensure image bytes use a Vision-API-compatible format and reasonable resolution."""
    mime_type = _detect_mime_type(image_bytes)
    if mime_type in _SUPPORTED_VISION_MIMES:
        # Downscale oversized phone photos (>2048px) to avoid slow uploads / connection timeouts.
        if len(image_bytes) > 1_500_000:
            try:
                with Image.open(io.BytesIO(image_bytes)) as img:
                    if max(img.size) > _MAX_VISION_DIMENSION:
                        resized = img.convert("RGB") if mime_type == "image/jpeg" else img.copy()
                        resized.thumbnail((_MAX_VISION_DIMENSION, _MAX_VISION_DIMENSION), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        out_fmt = "JPEG" if mime_type == "image/jpeg" else "PNG"
                        resized.save(buf, format=out_fmt, quality=88)
                        return buf.getvalue(), ("image/jpeg" if out_fmt == "JPEG" else "image/png")
            except Exception:
                pass
        return image_bytes, mime_type

    # Convert BMP, TIFF, ICO, etc. to PNG so OpenAI Vision accepts them cleanly.
    with Image.open(io.BytesIO(image_bytes)) as img:
        converted = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        if max(converted.size) > _MAX_VISION_DIMENSION:
            converted.thumbnail((_MAX_VISION_DIMENSION, _MAX_VISION_DIMENSION), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        converted.save(buf, format="PNG")
        return buf.getvalue(), "image/png"


class OpenAIVisionProvider:
    """Cloud VLM provider using OpenAI multimodal chat completions."""

    def __init__(self) -> None:
        settings = get_settings()
        if not settings.openai_api_key:
            raise VisionError("OPENAI_API_KEY is not set.")
        self._client = get_openai_client()
        self._model = settings.openai_model or "gpt-4o-mini"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=4),
        retry=retry_if_exception_type(_TRANSIENT_VISION_ERRORS),
        reraise=True,
    )
    async def _request_vision_completion(self, b64_image: str, mime_type: str, prompt: str) -> Any:
        """Call OpenAI Vision chat completions with tenacity retries for transient network errors."""
        return await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime_type};base64,{b64_image}"
                            },
                        },
                    ],
                }
            ],
            max_tokens=500,
            temperature=0.1,
        )

    async def describe_image(
        self,
        image_bytes: bytes,
        prompt: str = "Describe this image in detail and transcribe all visible text, logos, brands, and key details.",
    ) -> str:
        """Analyze an image using OpenAI Vision."""
        if not image_bytes:
            raise VisionError("Empty image bytes provided for vision processing.")

        start = time.monotonic()
        try:
            normalized_bytes, mime_type = _normalize_image_for_vision(image_bytes)
            b64_image = base64.b64encode(normalized_bytes).decode("utf-8")

            response = await self._request_vision_completion(b64_image, mime_type, prompt)

            description = (response.choices[0].message.content or "").strip()
            latency_ms = round((time.monotonic() - start) * 1000)
            logger.info("openai_vision_description_complete", model=self._model, latency_ms=latency_ms)
            return description
        except Exception as exc:
            logger.error("openai_vision_description_error", error=str(exc) or type(exc).__name__, exc_info=exc)
            raise VisionError(f"OpenAI vision description failed: {exc}") from exc
