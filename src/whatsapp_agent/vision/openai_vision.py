"""
OpenAI Vision Language Model Provider.

Uses OpenAI GPT-4o-mini (or configured vision-capable GPT model) to understand
images, extract visible text/logos, and answer user questions about attached photos.
"""

from __future__ import annotations

import base64
import time

from whatsapp_agent.agents.llm_provider import get_openai_client
from whatsapp_agent.config.settings import get_settings
from whatsapp_agent.core.exceptions import VisionError
from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)


def _detect_mime_type(image_bytes: bytes) -> str:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"RIFF") and b"WEBP" in image_bytes[:16]:
        return "image/webp"
    return "image/jpeg"


class OpenAIVisionProvider:
    """Cloud VLM provider using OpenAI multimodal chat completions."""

    def __init__(self) -> None:
        settings = get_settings()
        if not settings.openai_api_key:
            raise VisionError("OPENAI_API_KEY is not set.")
        self._client = get_openai_client()
        self._model = settings.openai_model or "gpt-4o-mini"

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
            b64_image = base64.b64encode(image_bytes).decode("utf-8")
            mime_type = _detect_mime_type(image_bytes)

            response = await self._client.chat.completions.create(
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

            description = (response.choices[0].message.content or "").strip()
            latency_ms = round((time.monotonic() - start) * 1000)
            logger.info("openai_vision_description_complete", model=self._model, latency_ms=latency_ms)
            return description
        except Exception as exc:
            logger.error("openai_vision_description_error", error=str(exc), exc_info=exc)
            raise VisionError(f"OpenAI vision description failed: {exc}") from exc
