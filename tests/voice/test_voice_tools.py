import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from whatsapp_agent.agents.llm_provider import LLMResponse, LLMUsage
from whatsapp_agent.calling.voice_tools import (
    VOICE_REALTIME_TOOLS,
    VOICE_TOOL_SCHEMAS,
    execute_voice_tool,
    is_pure_closing_intent,
    run_voice_agent_turn,
    should_end_call,
)
from whatsapp_agent.calling.whatsapp_call_manager import WhatsAppCallManager
from whatsapp_agent.database.models import Lead, User, Workspace


async def test_voice_tool_save_client_lead_persists_scoped_to_workspace(db: AsyncSession) -> None:
    """Calling agent save_client_lead persists manufacturing/build lead in DB and CRM."""
    from contextlib import asynccontextmanager

    owner = User(
        email=f"voice-crm-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="hashed-secret",
        full_name="Voice CRM Owner",
    )
    db.add(owner)
    await db.flush()

    ws = Workspace(name="AGC Calling WS", slug=f"agc-call-{uuid.uuid4().hex[:6]}", owner_id=owner.id)
    db.add(ws)
    await db.flush()

    class _SessionProxy:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner

        def add(self, obj: object) -> None:
            self._inner.add(obj)

        async def execute(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return await self._inner.execute(*args, **kwargs)

        async def flush(self) -> None:
            await self._inner.flush()

        async def commit(self) -> None:
            await self._inner.flush()

        async def refresh(self, obj: object) -> None:
            await self._inner.refresh(obj)

    @asynccontextmanager
    async def _db_ctx():
        yield _SessionProxy(db)

    mock_crm = MagicMock()
    mock_crm.update_lead = AsyncMock(return_value=True)

    with (
        patch("whatsapp_agent.tools.definitions.crm_tools.get_crm_provider", return_value=mock_crm),
        patch("whatsapp_agent.database.session._get_session_factory", return_value=_db_ctx),
        patch("whatsapp_agent.tools.definitions.lead_tools._get_session_factory", return_value=_db_ctx),
        patch("arq.create_pool", side_effect=RuntimeError("no redis in unit test")),
    ):
        result = await execute_voice_tool(
            "save_client_lead",
            {
                "customer_name": "Rohan Sharma",
                "phone": "+919876543210",
                "email": "rohan@acme.io",
                "company": "Acme Mobility",
                "address": "Pune, India",
                "requirement": "Manufacture custom automotive HUD glass panels",
                "budget": "$25,000",
            },
            workspace_id=str(ws.id),
            caller_phone="phone-caller-1234",
        )

    assert result["success"] is True
    assert result["local_db_saved"] is True
    assert result["captured"]["customer_name"] == "Rohan Sharma"
    assert "automotive HUD glass" in result["captured"]["requirement"]
    mock_crm.update_lead.assert_awaited_once()

    saved_lead = (
        await db.execute(select(Lead).where(Lead.workspace_id == ws.id, Lead.phone == "+919876543210"))
    ).scalar_one_or_none()
    assert saved_lead is not None
    assert saved_lead.name == "Rohan Sharma"
    assert saved_lead.email == "rohan@acme.io"
    assert saved_lead.company == "Acme Mobility"
    assert saved_lead.budget == "$25,000"


async def test_voice_tool_schedule_meeting_books_and_shares_link() -> None:
    """schedule_meeting books slot via CalendarProvider and sends Meet link on real WhatsApp calls."""
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    mock_wa = MagicMock()
    mock_wa.send_text_message = AsyncMock()

    with (
        patch(
            "whatsapp_agent.calling.voice_tools.book_appointment",
            new=AsyncMock(
                return_value={
                    "success": True,
                    "event_id": "evt-voice-1",
                    "meet_link": "https://meet.google.com/abc-defg-hij",
                    "date": tomorrow,
                    "time": "11:00 AM",
                }
            ),
        ),
        patch("whatsapp_agent.whatsapp.providers.factory.get_whatsapp_provider", return_value=mock_wa),
    ):
        res = await execute_voice_tool(
            "schedule_meeting",
            {
                "date": "tomorrow",
                "time": "11:00 AM",
                "name": "Rohan Sharma",
                "phone": "+919876543210",
            },
            workspace_id=None,
            caller_phone="+919876543210",
        )

    assert res["success"] is True
    assert res["meet_link"] == "https://meet.google.com/abc-defg-hij"
    mock_wa.send_text_message.assert_awaited_once()
    sent_req = mock_wa.send_text_message.call_args.args[0]
    assert "https://meet.google.com/abc-defg-hij" in sent_req.body


async def test_run_voice_agent_turn_executes_lead_and_meeting_tools() -> None:
    """run_voice_agent_turn processes LLM tool calls and returns natural spoken confirmation."""
    usage = LLMUsage(prompt_tokens=40, completion_tokens=20, total_tokens=60)
    mock_llm = MagicMock()
    mock_llm.complete_with_tools = AsyncMock(
        side_effect=[
            (
                LLMResponse(content="", usage=usage, model="gpt-4o-mini", latency_ms=100, finish_reason="tool_calls"),
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "get_calendar_availability",
                            "arguments": json.dumps({"date": "tomorrow"}),
                        },
                    }
                ],
            ),
            (
                LLMResponse(
                    content="Tomorrow we have slots open at 10 AM and 2 PM. Which works best for you?",
                    usage=usage,
                    model="gpt-4o-mini",
                    latency_ms=90,
                    finish_reason="stop",
                ),
                [],
            ),
        ]
    )

    with (
        patch("whatsapp_agent.agents.llm_provider.get_llm_provider", return_value=mock_llm),
        patch(
            "whatsapp_agent.calling.voice_tools.get_availability",
            new=AsyncMock(return_value=["10:00 AM", "02:00 PM"]),
        ),
    ):
        reply, executed = await run_voice_agent_turn(
            system_prompt="Voice agent prompt",
            user_text="Can we schedule a meeting tomorrow?",
            workspace_id="00000000-0000-0000-0000-000000000001",
            caller_phone="+919876543210",
        )

    assert "10 AM and 2 PM" in reply
    assert len(executed) == 1
    assert executed[0]["tool"] == "get_calendar_availability"
    assert len(VOICE_TOOL_SCHEMAS) == 4
    assert len(VOICE_REALTIME_TOOLS) == 4


async def test_whatsapp_realtime_tool_call_sends_output_and_response_create() -> None:
    """OpenAI Realtime function calls return function_call_output and trigger response.create."""
    mgr = WhatsAppCallManager()
    call_id = "call-rt-1"
    mgr.active_calls[call_id] = MagicMock()
    mgr.call_workspaces[call_id] = "00000000-0000-0000-0000-000000000001"
    mgr.call_callers[call_id] = "+919876543210"

    mock_ws = MagicMock()
    mock_ws.send = AsyncMock()

    with patch(
        "whatsapp_agent.calling.voice_tools.execute_voice_tool",
        new=AsyncMock(return_value={"success": True, "captured": {"customer_name": "Anita"}}),
    ):
        await mgr._handle_realtime_tool_call(
            call_id,
            {
                "call_id": "fc_99",
                "name": "save_client_lead",
                "arguments": '{"customer_name": "Anita", "requirement": "Build AI bot"}',
            },
            mock_ws,
        )

    assert mock_ws.send.await_count == 2
    first_payload = json.loads(mock_ws.send.call_args_list[0].args[0])
    second_payload = json.loads(mock_ws.send.call_args_list[1].args[0])
    assert first_payload["type"] == "conversation.item.create"
    assert first_payload["item"]["type"] == "function_call_output"
    assert first_payload["item"]["call_id"] == "fc_99"
    assert second_payload["type"] == "response.create"


def test_multilingual_pure_closing_intent_detection() -> None:
    """Recognizes English, Hindi, and Marathi closings while ignoring gratitude with follow-ups."""
    pure_closings = [
        "Bye.",
        "Goodbye.",
        "Thank you.",
        "See you tomorrow.",
        "Talk to you later.",
        "That's all.",
        "Have a nice day.",
        "I don't have any further questions.",
        "अलविदा।",
        "धन्यवाद।",
        "फिर मिलते हैं।",
        "कल बात करेंगे।",
        "बस इतना ही।",
        "पुन्हा भेटूया.",
        "उद्या बोलूया.",
        "बस एवढंच.",
        "नंतर बोलूया.",
    ]
    for phrase in pure_closings:
        assert is_pure_closing_intent(phrase) is True, f"Expected pure closing for: {phrase}"

    continuations = [
        "Thank you, can you also send me your pricing?",
        "Thanks, I also want to schedule a meeting tomorrow at 2 PM.",
        "Thank you so much! What products do you manufacture?",
        "धन्यवाद, मुझे मीटिंग बुक करनी है",
        "धन्यवाद, मला किंमत सांगाल का?",
    ]
    for phrase in continuations:
        assert is_pure_closing_intent(phrase) is False, f"Must not terminate on continuation: {phrase}"


async def test_run_voice_agent_turn_terminates_without_questions_on_end_call() -> None:
    """When caller ends the call, agent runs end_call, speaks short polite closing, and signals hangup."""
    usage = LLMUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45)
    mock_llm = MagicMock()
    mock_llm.complete_with_tools = AsyncMock(
        return_value=(
            LLMResponse(content="", usage=usage, model="gpt-4o-mini", latency_ms=80, finish_reason="tool_calls"),
            [
                {
                    "id": "call_end_1",
                    "type": "function",
                    "function": {
                        "name": "end_call",
                        "arguments": json.dumps({
                            "closing_message": "Thank you for calling AGC Technology! Have a nice day, goodbye.",
                            "reason": "caller_goodbye",
                        }),
                    },
                }
            ],
        )
    )

    with patch("whatsapp_agent.agents.llm_provider.get_llm_provider", return_value=mock_llm):
        reply, executed = await run_voice_agent_turn(
            system_prompt="Voice agent prompt",
            user_text="That's all, goodbye.",
            workspace_id="00000000-0000-0000-0000-000000000001",
            caller_phone="+919876543210",
        )

    assert should_end_call(executed) is True
    assert "?" not in reply
    assert "goodbye" in reply.lower()


async def test_whatsapp_call_manager_terminates_meta_call_after_audio_drain() -> None:
    """WhatsAppCallManager posts Meta action=terminate and cleans up call after closing audio."""
    mgr = WhatsAppCallManager()
    call_id = "call-end-meta-1"
    mock_pc = MagicMock()
    mock_pc.close = AsyncMock()
    mgr.active_calls[call_id] = mock_pc
    mgr.call_phone_numbers[call_id] = "1393636220493321"
    mgr.call_pending_end.add(call_id)

    mock_track = MagicMock()
    mock_track.is_playing = False
    mock_track._queue.empty.return_value = True

    sent_payloads: list[dict] = []

    def _capture_req(req):
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        return '{"success": true}'

    with (
        patch.object(mgr, "_send_meta_request", side_effect=_capture_req),
        patch("whatsapp_agent.calling.whatsapp_call_manager.os.getenv", side_effect=lambda k, d=None: "test-token" if k == "WHATSAPP_ACCESS_TOKEN" else d),
    ):
        await mgr.terminate_call_after_audio(call_id, mock_track)

    assert len(sent_payloads) == 1
    assert sent_payloads[0] == {
        "messaging_product": "whatsapp",
        "call_id": call_id,
        "action": "terminate",
    }
    assert call_id not in mgr.active_calls
    mock_pc.close.assert_awaited_once()


def test_telephony_bandpass_rejects_low_rumble_and_preserves_speech() -> None:
    """110Hz-3600Hz telephony filter attenuates 50Hz fan hum while preserving 800Hz speech."""
    import numpy as np
    from scipy import signal
    from apps.api.routers.twilio import (
        _TELEPHONY_8K_BANDPASS_SOS,
        _denoise_telephony_frame,
        _normalize_clean_pcm_for_stt,
    )

    t = np.arange(0, 1600, dtype=np.float32) / 8000.0  # 200ms @ 8kHz
    hum_50hz = (4000.0 * np.sin(2 * np.pi * 50.0 * t)).astype(np.int16).tobytes()
    voice_800hz = (4000.0 * np.sin(2 * np.pi * 800.0 * t)).astype(np.int16).tobytes()

    zi = signal.sosfilt_zi(_TELEPHONY_8K_BANDPASS_SOS) * 0.0
    _, _, hum_rms = _denoise_telephony_frame(hum_50hz, zi)
    clean_voice_bytes, _, voice_rms = _denoise_telephony_frame(voice_800hz, zi)

    assert hum_rms < voice_rms * 0.25
    assert voice_rms > 2000.0

    norm_bytes = _normalize_clean_pcm_for_stt(clean_voice_bytes)
    norm_peak = float(np.max(np.abs(np.frombuffer(norm_bytes, dtype=np.int16))))
    assert norm_peak >= 12000.0
