import base64
import io
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from apps.api.routers.workspaces import _process_playground_multimodal
from whatsapp_agent.agents.llm_provider import LLMUsage
from whatsapp_agent.agents.state import AgentState
from whatsapp_agent.agents.supervisor.agent import supervisor_node
from whatsapp_agent.vision.openai_vision import _normalize_image_for_vision


def _make_sample_image_b64(fmt: str = "PNG") -> tuple[str, bytes]:
    img = Image.new("RGB", (80, 40), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    raw = buf.getvalue()
    return base64.b64encode(raw).decode("utf-8"), raw


async def test_playground_image_uses_configured_vision_provider_even_without_mime() -> None:
    """Playground recognizes image files by extension even when browser file_type is blank."""
    b64, _ = _make_sample_image_b64("WEBP")
    mock_vlm = MagicMock()
    mock_vlm.describe_image = AsyncMock(return_value="A sample company logo on white background.")
    mock_ocr = MagicMock()
    mock_ocr.extract_text = AsyncMock(return_value="")

    with (
        patch("whatsapp_agent.vision.get_vision_provider", return_value=mock_vlm),
        patch("whatsapp_agent.documents.ocr.get_ocr_provider", return_value=mock_ocr),
    ):
        res = await _process_playground_multimodal(
            modality="text",
            raw_message="What is in this photo?",
            file_data=b64,
            file_name="company_logo.webp",
            file_type="",
        )

    assert res["modality"] == "image"
    assert "A sample company logo" in res["image_analysis"]
    mock_vlm.describe_image.assert_awaited_once()


async def test_playground_image_falls_back_to_ocr_when_vlm_fails() -> None:
    """If the configured VLM errors, OCR text extraction still populates image_analysis."""
    b64, _ = _make_sample_image_b64("PNG")
    mock_vlm = MagicMock()
    mock_vlm.describe_image = AsyncMock(side_effect=RuntimeError("VLM unavailable"))
    mock_ocr = MagicMock()
    mock_ocr.extract_text = AsyncMock(return_value="INVOICE #9001 Total $250")

    with (
        patch("whatsapp_agent.vision.get_vision_provider", return_value=mock_vlm),
        patch("whatsapp_agent.documents.ocr.get_ocr_provider", return_value=mock_ocr),
    ):
        res = await _process_playground_multimodal(
            modality="image",
            raw_message="",
            file_data=f"data:image/png;base64,{b64}",
            file_name="receipt.png",
            file_type="image/png",
        )

    assert res["modality"] == "image"
    assert "INVOICE #9001" in res["image_analysis"]


def test_normalize_image_for_vision_converts_bmp_to_png() -> None:
    """Unsupported browser image formats like BMP are converted to PNG bytes."""
    _, bmp_bytes = _make_sample_image_b64("BMP")
    normalized_bytes, mime = _normalize_image_for_vision(bmp_bytes)
    assert mime == "image/png"
    assert normalized_bytes.startswith(b"\x89PNG\r\n\x1a\n")


async def test_supervisor_does_not_bypass_image_when_caption_is_greeting() -> None:
    """Uploading an image with caption 'hi' must route to media_agent instead of deterministic greeting."""
    mock_llm = MagicMock()
    mock_llm.complete_json = AsyncMock(
        return_value=(
            {
                "intent": "media_analysis",
                "confidence": 0.96,
                "reasoning": "User sent an image for analysis.",
                "escalate_to_human": False,
                "language": "English",
            },
            LLMUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70),
        )
    )

    state = cast(
        AgentState,
        {
            "workspace_id": "ws-test",
            "message_id": "msg-img-hi",
            "raw_text": "hi",
            "image_analysis": "<IMAGE_DESCRIPTION>\nScreenshot of an error dialog.\n</IMAGE_DESCRIPTION>",
            "input_modality": "image",
            "conversation_history": [],
            "business_profile": {},
        },
    )

    with patch("whatsapp_agent.agents.supervisor.agent.get_llm_provider", return_value=mock_llm):
        result = await supervisor_node(state)

    assert result["intent"] == "media_analysis"
    assert result["routed_to_agent"] == "media"
    mock_llm.complete_json.assert_awaited_once()
