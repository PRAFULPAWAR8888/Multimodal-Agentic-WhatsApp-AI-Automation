import pytest

from whatsapp_agent.workflows.main_workflow import get_workflow
from whatsapp_agent.config.settings import WhatsAppProvider, get_settings
from whatsapp_agent.agents.state import AgentState

@pytest.fixture(autouse=True)
def setup_mock_env():
    import whatsapp_agent.agents.llm_provider as lp
    from whatsapp_agent.agents.llm_provider import MockLLMProvider

    settings = get_settings()
    prev_llm = settings.llm_provider
    prev_wa = settings.whatsapp_provider
    prev_provider = lp._llm_provider

    settings.whatsapp_provider = WhatsAppProvider.MOCK
    lp._llm_provider = MockLLMProvider()
    yield
    settings.llm_provider = prev_llm
    settings.whatsapp_provider = prev_wa
    lp._llm_provider = prev_provider

@pytest.mark.asyncio
async def test_knowledge_qa_flow():
    """
    E2E Scenario 1: Knowledge Q&A
    Tests that a webhook input is routed by the Supervisor to the Knowledge Agent,
    which generates a grounded response.
    """
    workflow = get_workflow()
    
    initial_state: AgentState = {
        "workspace_id": "test-workspace-123",
        "message_id": "msg-123",
        "contact_wa_id": "1234567890",
        "raw_text": "What are your business hours?",
        "effective_text": "What are your business hours?",
        "input_modality": "text",
        "conversation_history": [],
    }
    
    # Run the compiled LangGraph workflow
    result = await workflow.ainvoke(initial_state)
    
    # 1. Verify routing correctly identified 'inquiry' intent
    assert result["intent"] == "inquiry"
    assert result["routed_to_agent"] == "knowledge"
    assert result["escalation_required"] is False
    
    # 2. Verify Knowledge Agent generated a response
    response_text = result.get("response_text") or ""
    assert "mock text response" in response_text.lower()
    
    # 3. Verify the language was detected
    assert result["language_detected"] == "en"
