"""Unit tests for the image & multimodal vision processing pipeline."""

from __future__ import annotations

import io
import uuid
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openai import APIConnectionError
from PIL import Image

from apps.worker.main import process_image_message
from whatsapp_agent.agents.state import AgentState
from whatsapp_agent.agents.supervisor.agent import supervisor_node
from whatsapp_agent.database.models.whatsapp import Modality, WhatsAppMessage
from whatsapp_agent.vision.openai_vision import (
    OpenAIVisionProvider,
    _normalize_image_for_vision,
)


def _make_png_bytes(color: tuple[int, int, int] = (20, 100, 200)) -> bytes:
    img = Image.new("RGB", (64, 64), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_normalize_image_converts_bmp_to_png() -> None:
    """Unsupported formats like BMP should be converted cleanly to PNG for Vision API."""
    img = Image.new("RGB", (40, 40), color=(255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="BMP")

    normalized, mime = _normalize_image_for_vision(buf.getvalue())
    assert mime == "image/png"
    assert normalized.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_openai_vision_retries_transient_connection_error() -> None:
    """OpenAIVisionProvider should retry transient APIConnectionError before succeeding."""
    mock_client = MagicMock()
    conn_err = APIConnectionError(message="Connection error.", request=MagicMock())
    ok_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Quote #8842: Smart Glass Panel"))]
    )
    mock_client.chat.completions.create = AsyncMock(side_effect=[conn_err, conn_err, ok_resp])

    fake_settings = SimpleNamespace(openai_api_key="test-key", openai_model="gpt-4o-mini")
    retry_obj = cast(Any, OpenAIVisionProvider._request_vision_completion).retry
    with (
        patch("whatsapp_agent.vision.openai_vision.get_settings", return_value=fake_settings),
        patch("whatsapp_agent.vision.openai_vision.get_openai_client", return_value=mock_client),
        patch.object(retry_obj, "sleep", AsyncMock()),
    ):
        provider = OpenAIVisionProvider()
        result = await provider.describe_image(_make_png_bytes(), "Read this quote")

    assert result == "Quote #8842: Smart Glass Panel"
    assert mock_client.chat.completions.create.await_count == 3


@pytest.mark.asyncio
async def test_supervisor_does_not_escalate_on_image_ocr_keywords() -> None:
    """Escalation keywords found only inside image OCR/VLM text must not trigger human handoff."""
    state: AgentState = {
        "workspace_id": str(uuid.uuid4()),
        "message_id": str(uuid.uuid4()),
        "raw_text": "",
        "image_analysis": "<IMAGE_DESCRIPTION>\nScreenshot of AGC Customer Support & Help Desk\n</IMAGE_DESCRIPTION>",
        "document_text": "",
        "input_modality": "image",
        "conversation_history": [],
        "business_profile": {
            "business_name": "AGC Technology",
            "escalation_keywords_json": ["human", "agent", "support", "help"],
        },
    }

    mock_llm = AsyncMock()
    mock_llm.complete_json.return_value = (
        {
            "intent": "media_analysis",
            "confidence": 0.95,
            "escalate_to_human": False,
            "escalation_reason": None,
            "language": "English",
        },
        SimpleNamespace(prompt_tokens=100, completion_tokens=20),
    )

    with patch("whatsapp_agent.agents.supervisor.agent.get_llm_provider", return_value=mock_llm):
        result = await supervisor_node(state)

    assert result["intent"] == "media_analysis"
    assert result["routed_to_agent"] == "media"
    assert result["escalation_required"] is False


@pytest.mark.asyncio
async def test_supervisor_empty_image_routes_to_media_fallback() -> None:
    """If OCR & VLM both yield empty text on a captionless image, route to media_agent fallback."""
    state: AgentState = {
        "workspace_id": str(uuid.uuid4()),
        "message_id": str(uuid.uuid4()),
        "raw_text": "",
        "image_analysis": "",
        "document_text": "",
        "input_modality": "image",
        "conversation_history": [],
    }

    result = await supervisor_node(state)
    assert result["intent"] == "media_analysis"
    assert result["routed_to_agent"] == "media"


@pytest.mark.asyncio
async def test_process_image_message_saves_analysis_and_enqueues_run() -> None:
    """Worker process_image_message should combine VLM+OCR into image_analysis and enqueue run_agent."""
    msg_id = uuid.uuid4()
    msg = WhatsAppMessage(
        id=msg_id,
        workspace_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        contact_id=uuid.uuid4(),
        media_id="media_123",
        body="What product is this?",
        modality=Modality.IMAGE,
    )

    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.add = MagicMock()
    query_res = MagicMock()
    query_res.scalar_one_or_none.return_value = msg
    session.execute.return_value = query_res
    factory_mock = MagicMock(return_value=session)

    mock_wa = MagicMock()
    mock_wa.download_media = AsyncMock(return_value=_make_png_bytes())
    mock_ocr = MagicMock()
    mock_ocr.extract_text = AsyncMock(return_value="AGC Smart Glass")
    mock_vlm = MagicMock()
    mock_vlm.describe_image = AsyncMock(return_value="A sample brochure showing AGC Smart Glass.")
    mock_redis = MagicMock()
    mock_redis.enqueue_job = AsyncMock()

    with (
        patch("apps.worker.main._get_session_factory", return_value=factory_mock),
        patch("apps.worker.main.get_whatsapp_provider", return_value=mock_wa),
        patch("apps.worker.main.get_ocr_provider", return_value=mock_ocr),
        patch("apps.worker.main.get_vision_provider", return_value=mock_vlm),
    ):
        await process_image_message({"redis": mock_redis}, str(msg_id))

    assert "<IMAGE_DESCRIPTION>" in (msg.image_analysis or "")
    assert "AGC Smart Glass" in (msg.image_analysis or "")
    assert "<OCR_TEXT>" in (msg.image_analysis or "")
    mock_redis.enqueue_job.assert_awaited_once()
    assert mock_redis.enqueue_job.await_args is not None
    assert mock_redis.enqueue_job.await_args.args[0] == "run_agent"
