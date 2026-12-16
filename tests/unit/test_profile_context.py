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

