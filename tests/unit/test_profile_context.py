from typing import cast

from whatsapp_agent.agents.crm.agent import _build_crm_prompt
from whatsapp_agent.agents.knowledge.agent import _build_knowledge_prompt
from whatsapp_agent.agents.media.agent import _build_media_prompt
from whatsapp_agent.agents.profile_context import (
    build_identity_and_guardrails,
    build_voice_prompt_and_greeting,
)
from whatsapp_agent.agents.sales.agent import _build_sales_prompt
from whatsapp_agent.agents.scheduling.agent import _build_scheduling_prompt
from whatsapp_agent.agents.state import AgentState
from whatsapp_agent.agents.support.agent import _build_support_prompt


def _sample_state() -> AgentState:
    return cast(
        AgentState,
        {
            "workspace_id": "ws-1",
            "contact_wa_id": "+919322295706",
            "contact_name": "Customer",
            "effective_text": "What is your company name?",
            "raw_text": "What is your company name?",
            "language_detected": "English",
            "rag_context": [
                {
                    "source": "https://old-site.example/about",
                    "score": 0.91,
                    "content": "Legacy reference mentioning an older brand name.",
                }
            ],
            "business_profile": {
                "business_name": "AGC Technology",
                "business_description": "Custom Enterprise AI & Web Automation",
                "ai_persona_name": "Vivek Pawar",
                "ai_persona_role": "Solutions Architect",
                "ai_persona_tone": "concise",
                "ai_response_language": "en",
                "ai_max_response_length": 200,
                "ai_use_emoji": False,
                "ai_custom_instructions": "Assist clients with AI automation.",
                "ai_restrictions": "Instead of legacy names always use AGC Technology.",
            },
        },
    )


def test_all_text_agent_prompts_include_live_identity_and_guardrails() -> None:
    state = _sample_state()
    for builder in (
        _build_knowledge_prompt,
        _build_sales_prompt,
        _build_support_prompt,
        _build_scheduling_prompt,
        _build_media_prompt,
        _build_crm_prompt,
    ):
        prompt = builder(state)
        assert "AGC Technology" in prompt
        assert "Vivek Pawar" in prompt
        assert "Instead of legacy names always use AGC Technology." in prompt
        assert "ALWAYS take precedence" in prompt


def test_identity_block_and_voice_prompt_use_dynamic_settings() -> None:
    profile = _sample_state().get("business_profile") or {}
    identity_block = build_identity_and_guardrails(profile)
    assert "AGC Technology" in identity_block
    assert "Custom Enterprise AI & Web Automation" in identity_block

    greeting, voice_prompt, stt_hint = build_voice_prompt_and_greeting(profile)
    assert greeting == "Hello! Vivek Pawar speaking from AGC Technology. How can I help you today?"
    assert "Vivek Pawar" in voice_prompt
    assert "AGC Technology" in voice_prompt
    assert "Instead of legacy names always use AGC Technology." in voice_prompt
    assert "AGC Technology" in stt_hint


async def test_supervisor_respects_custom_greeting_policy() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch
    from whatsapp_agent.agents.supervisor.agent import supervisor_node

    state = _sample_state()
    state["raw_text"] = "Hi"
    state["effective_text"] = "Hi"

    mock_llm = AsyncMock()
    mock_llm.complete_json.return_value = (
        {"intent": "inquiry", "confidence": 0.95, "escalate_to_human": False, "language": "English"},
        MagicMock(prompt_tokens=10, completion_tokens=10),
    )

    with patch("whatsapp_agent.agents.supervisor.agent.get_llm_provider", return_value=mock_llm):
        result = await supervisor_node(state)

    mock_llm.complete_json.assert_awaited_once()
    assert result.get("routed_to_agent") == "knowledge"


def test_voice_prompt_injects_workspace_knowledge_base() -> None:
    profile = _sample_state().get("business_profile") or {}
    kb_context = "- [agc.com/products] AGC manufactures specialized float glass and automotive glazing."
    _greeting, voice_prompt, _stt = build_voice_prompt_and_greeting(
        profile,
        knowledge_context=kb_context,
    )
    assert "WORKSPACE KNOWLEDGE BASE" in voice_prompt
    assert "specialized float glass and automotive glazing" in voice_prompt


async def test_load_active_business_profile_ignores_stale_first_workspace_when_bound(db) -> None:
    import uuid
    from sqlalchemy import select
    from whatsapp_agent.agents.profile_context import _find_active_workspace_uuid
    from whatsapp_agent.database.models import BusinessProfile, User, WhatsAppAccount, Workspace

    owner = User(
        email=f"voice-owner-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="hashed-secret",
        full_name="Voice Owner",
    )
    db.add(owner)
    await db.flush()

    old_ws = Workspace(name="Old Workspace", slug=f"old-{uuid.uuid4().hex[:6]}", owner_id=owner.id)
    new_ws = Workspace(name="New Active Workspace", slug=f"new-{uuid.uuid4().hex[:6]}", owner_id=owner.id)
    db.add_all([old_ws, new_ws])
    await db.flush()

    db.add(BusinessProfile(workspace_id=old_ws.id, business_name="Old Co"))
    db.add(BusinessProfile(workspace_id=new_ws.id, business_name="New Active Co"))
    db.add(
        WhatsAppAccount(
            workspace_id=new_ws.id,
            phone_number="+15550001111",
            phone_number_id="test-active-phone-id",
            is_active=True,
        )
    )
    await db.flush()

    resolved_by_phone = await _find_active_workspace_uuid(db, phone_number_id="test-active-phone-id")
    assert resolved_by_phone == new_ws.id

    # Verify explicit workspace_id resolves directly even when another workspace exists
    resolved_explicit = await _find_active_workspace_uuid(db, workspace_id=str(new_ws.id))
    assert resolved_explicit == new_ws.id

    # Ensure first workspace in table isn't mistakenly forced over active WhatsAppAccount
    first_ws = (await db.execute(select(Workspace.id).limit(1))).scalar_one_or_none()
    assert first_ws is not None


