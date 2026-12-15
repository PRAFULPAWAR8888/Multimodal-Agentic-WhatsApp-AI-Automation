"""
Scheduling Agent.

Handles Calendar booking requests. Has access to tools to check availability 
and book appointments via the configured CalendarProvider.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from whatsapp_agent.agents.llm_provider import get_llm_provider
from whatsapp_agent.agents.state import AgentState
from whatsapp_agent.tools.registry import default_registry, ToolRunner, ToolExecutionError
import whatsapp_agent.tools.definitions  # noqa: F401 - Ensure tools are registered
from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)

# ── Tool Definitions ──────────────────────────────────────────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_availability",
            "description": "Check available appointment slots for a specific date.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "The date to check in YYYY-MM-DD format (e.g. 2026-09-24).",
                    }
                },
                "required": ["date"],
            },
        }
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Book an appointment for a specific date and time.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "The date to book in YYYY-MM-DD format (e.g. 2026-09-24).",
                    },
                    "time": {
                        "type": "string",
                        "description": "The time to book (e.g. '10:00 AM').",
                    },
                    "name": {
                        "type": "string",
                        "description": "The customer's name.",
                    }
                },
                "required": ["date", "time", "name"],
            },
        }
    }
]

# ── Agent Logic ───────────────────────────────────────────────────────────────

SCHEDULING_SYSTEM_PROMPT = """You are {persona_name}, a helpful scheduling assistant for {business_name}.
Your job is to help the user book an appointment. 
Today's date is {today}.
Customer Information:
- Name: {customer_name}
- Phone: {customer_phone}

CRITICAL RULES:
1. Be polite, concise, and professional. You MUST respond in the EXACT SAME language and script that the customer used (e.g., if they used Hinglish, respond in Hinglish. If Marathi, respond in Marathi). Detected language: {language}.
2. {emoji_instruction}
3. If the user wants to book an appointment but hasn't specified a date, ask them what date works for them.
4. When they give a date (or confirm a suggested date like 'tomorrow', 'yes' to a date suggested by the assistant), USE THE `get_availability` TOOL to check the calendar. DO NOT invent available times.
5. Once you have the available times, if they already requested a specific time (e.g., '10:00 AM', '1 pm') in the conversation and that time is available, IMMEDIATELY call `book_appointment` in the SAME turn using the EXACT date and EXACT requested time from the customer (do NOT substitute a different available slot like '09:00 AM' when their requested slot is available). Otherwise, list the available times to the user and ask them to choose one.
6. When booking, use the customer's name from Customer Information or the conversation history. If unknown, ask for their name.
7. Confirm the booking only after `book_appointment` returns `success: true`. Report the exact booked date and time, and ALWAYS include the exact `meet_link` as a plain raw URL (e.g., https://meet.google.com/xxx-xxxx-xxx) — do NOT wrap it in Markdown `[text](url)` syntax.
8. If the tool returns failure (e.g., slot already taken or calendar not authenticated), clearly inform the user and offer alternative slots using `get_availability` (or offer a team callback if calendar auth failed).

Do NOT confirm an appointment without calling the `book_appointment` tool.
"""


def _build_scheduling_prompt(state: AgentState) -> str:
    profile = state.get("business_profile") or {}
    emoji_instruction = (
        "You MAY use relevant emojis." if profile.get("ai_use_emoji") else "Do NOT use emojis."
    )
    customer_name = state.get("contact_name") or "Customer"
    customer_phone = state.get("contact_wa_id") or "Unknown"
    
    return SCHEDULING_SYSTEM_PROMPT.format(
        persona_name=profile.get("ai_persona_name", "AI Assistant"),
        business_name=profile.get("business_name", "our business"),
        today=datetime.now().strftime("%Y-%m-%d"),
        customer_name=customer_name,
        customer_phone=customer_phone,
        language=state.get("language_detected", "en"),
        emoji_instruction=emoji_instruction,
    )


async def scheduling_agent_node(state: AgentState) -> AgentState:
    """
    LangGraph node: Scheduling Agent.
    """
    start_time = time.monotonic()
    workspace_id = state.get("workspace_id", "")
    message_id = state.get("message_id", "")
    phone = state.get("contact_wa_id", "Unknown")

    logger.info("scheduling_agent_responding", workspace_id=workspace_id, message_id=message_id)

    llm = get_llm_provider()
    tool_runner = ToolRunner(default_registry)
    system_prompt = _build_scheduling_prompt(state)
    effective_text = state.get("effective_text") or state.get("raw_text") or ""
    
    conversation_history = list(state.get("conversation_history", []))

    # Handle availability check -> booking -> final reply in one turn
    max_loops = 5
    current_message = effective_text
    
    for _ in range(max_loops):
        try:
            # We use complete_with_tools which returns the LLMResponse and a list of tool calls
            # Wait, our complete_with_tools signature expects dicts for history but our history is role/content dicts.
            response, tool_calls = await llm.complete_with_tools(
                system_prompt=system_prompt,
                user_message=current_message,
                tools=TOOLS,
                conversation_history=conversation_history,
            )
            
            # If no tool calls, we are done, the LLM is just replying to the user
            if not tool_calls:
                latency_ms = round((time.monotonic() - start_time) * 1000)
                logger.info("scheduling_agent_finished", latency_ms=latency_ms)
                return {
                    **state,
                    "response_text": response.content,
                    "response_voice": state.get("input_modality") == "voice",
                }

            # We have tool calls. We execute them and feed the results back.
            tool_results_content: list[str] = []
            
            for tc in tool_calls:
                fn_name = tc.get("function", {}).get("name")
                args: dict[str, Any]
                try:
                    args = json.loads(tc.get("function", {}).get("arguments", "{}"))
                except json.JSONDecodeError:
                    args = {}
                    
                logger.info("executing_tool", tool=fn_name, args=args)
                
                # Inject state context into tool args where implicitly needed by the old hardcoded logic
                if fn_name == "book_appointment":
                    args["phone"] = phone

                try:
                    result = await tool_runner.execute(
                        tool_name=fn_name,
                        arguments=args,
                        context={"is_authenticated": True, "user_id": phone}
                    )
                    tool_results_content.append(f"Tool {fn_name} result: {json.dumps(result)}")
                except ToolExecutionError as exc:
                    tool_results_content.append(f"Tool {fn_name} failed: {exc}")
                except Exception as exc:
                    tool_results_content.append(f"Tool {fn_name} unexpected error: {exc}")

            # Append tool observation and instruct LLM whether to make the next tool call (e.g. book_appointment)
            conversation_history.append({"role": "user", "content": current_message})
            conversation_history.append({"role": "assistant", "content": "Executed calendar tool."})

            current_message = (
                "OBSERVATION from tools:\n"
                + "\n".join(tool_results_content)
                + "\nIf the customer's requested time is available and not yet booked, call `book_appointment` right now with that EXACT requested time (do not change it to another slot like 09:00 AM unless their time is unavailable). "
                "If `book_appointment` succeeded, confirm the exact booked time and share the exact `meet_link` as a plain URL (no Markdown brackets)."
            )

        except Exception as exc:
            logger.error("scheduling_agent_error", error=str(exc), exc_info=exc)
            return {
                **state,
                "response_text": "I apologize, I'm having trouble accessing the calendar right now.",
                "error": f"Scheduling agent error: {exc}",
            }

    # If we exit the loop without returning, it means we hit max loops
    return {
        **state,
        "response_text": "I'm still checking the calendar. Let me get back to you shortly.",
        "response_voice": state.get("input_modality") == "voice",
    }
