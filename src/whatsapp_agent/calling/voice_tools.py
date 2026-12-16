"""
Shared Voice Call Tools & Execution Runner.

Provides CRM lead capture/updating and Google Calendar/Meet scheduling tools
for both WebRTC WhatsApp voice calls and Twilio/Web Simulator voice calls.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from whatsapp_agent.observability.logging import get_logger
from whatsapp_agent.tools.definitions.calendar_tools import book_appointment, get_availability
from whatsapp_agent.tools.definitions.crm_tools import update_crm_lead
from whatsapp_agent.tools.definitions.lead_tools import upsert_lead_record

logger = get_logger(__name__)

_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "save_client_lead",
        "description": (
            "Save or update a caller's lead and project details in the CRM and database "
            "whenever they want to build, develop, manufacture, or purchase anything, or share "
            "their name, phone, email, company, address, budget, or project requirements."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string", "description": "Caller's full name."},
                "phone": {"type": "string", "description": "Caller's phone number."},
                "email": {"type": "string", "description": "Caller's email address."},
                "company": {"type": "string", "description": "Caller's company or organization."},
                "address": {"type": "string", "description": "Caller's city, address, or location."},
                "requirement": {
                    "type": "string",
                    "description": "What they want to build, develop, manufacture, or need help with.",
                },
                "budget": {"type": "string", "description": "Stated project budget if mentioned."},
            },
            "required": [],
        },
    },
    {
        "name": "get_calendar_availability",
        "description": "Check available meeting slots on the business calendar for a specific date.",
        "parameters": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "Date to check in YYYY-MM-DD format (e.g. 2026-12-17).",
                }
            },
            "required": ["date"],
        },
    },
    {
        "name": "schedule_meeting",
        "description": "Book an appointment or discovery call and generate a Google Meet link if configured.",
        "parameters": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Date to book in YYYY-MM-DD format."},
                "time": {"type": "string", "description": "Time slot (e.g. '10:00 AM', '2:30 PM', '14:00')."},
                "name": {"type": "string", "description": "Caller's full name."},
                "phone": {"type": "string", "description": "Caller's phone number."},
                "email": {"type": "string", "description": "Caller's email address if available."},
            },
            "required": ["date", "time", "name"],
        },
    },
    {
        "name": "end_call",
        "description": (
            "Politely end and immediately hang up the phone call ONLY when the caller clearly "
            "indicates the conversation is complete (e.g., Bye, Goodbye, Thank you with no new request, "
            "See you tomorrow, Talk to you later, That's all, अलविदा, धन्यवाद, फिर मिलते हैं, "
            "कल बात करेंगे, बस इतना ही, पुन्हा भेटूया, उद्या बोलूया, बस एवढंच, नंतर बोलूया). "
            "Do NOT call this if the caller says thanks while continuing to ask a question or request more help."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "closing_message": {
                    "type": "string",
                    "description": "Short, polite closing statement in the caller's language with NO questions.",
                },
                "reason": {
                    "type": "string",
                    "description": "Reason for ending (e.g. 'caller_goodbye', 'conversation_complete').",
                },
            },
            "required": ["closing_message"],
        },
    },
]

# OpenAI Chat Completions format
VOICE_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {"type": "function", "function": spec} for spec in _TOOL_SPECS
]

# OpenAI Realtime API format
VOICE_REALTIME_TOOLS: list[dict[str, Any]] = [
    {"type": "function", **spec} for spec in _TOOL_SPECS
]

_PLACEHOLDER_PHONES = {"unknown", "none", "not specified", "not provided", "pending", ""}


_PURE_CLOSING_PHRASES: tuple[str, ...] = (
    # English
    "bye",
    "bye bye",
    "goodbye",
    "good bye",
    "thank you",
    "thank you so much",
    "thank you very much",
    "thanks",
    "thanks a lot",
    "see you tomorrow",
    "talk to you later",
    "speak to you later",
    "that's all",
    "thats all",
    "that is all",
    "that's it",
    "thats it",
    "have a nice day",
    "have a good day",
    "have a great day",
    "i don't have any further questions",
    "i dont have any further questions",
    "no further questions",
    "no more questions",
    "nothing else",
    "ok bye",
    "okay bye",
    "ok thank you",
    "okay thank you",
    "ok thanks",
    "thank you bye",
    "thanks bye",
    # Hindi (Devanagari + transliterated)
    "अलविदा",
    "धन्यवाद",
    "फिर मिलते हैं",
    "कल बात करेंगे",
    "बस इतना ही",
    "शुक्रिया",
    "alvida",
    "dhanyawad",
    "dhanyavaad",
    "shukriya",
    "phir milte hain",
    "fir milte hain",
    "kal baat karenge",
    "bas itna hi",
    # Marathi (Devanagari + transliterated)
    "पुन्हा भेटूया",
    "उद्या बोलूया",
    "बस एवढंच",
    "नंतर बोलूया",
    "punha bhetuya",
    "udya boluya",
    "bas evdhach",
    "bas evdach",
    "nantar boluya",
)

_CONTINUATION_OR_QUESTION_CUES: tuple[str, ...] = (
    "?", "what", "how", "when", "where", "why", "who", "which", "can ", "could ",
    "would ", "please ", "tell ", "also ", "one more", "another ", "schedule",
    "book", "meeting", "appointment", "build", "develop", "manufacture", "price",
    "cost", "quote", "email", "address", "company", "and ", "but ",
    "क्या", "कैसे", "कब", "कहाँ", "क्यों", "कौन", "और", "लेकिन", "कृपया", "बताओ", "बताइए",
    "काय", "कसे", "कधी", "कुठे", "का ", "कोण", "आणि", "पण", "सांगा", "माहिती",
)


def is_pure_closing_intent(user_text: str) -> bool:
    """
    Return True only when the utterance is a pure conversation-ending expression
    without a follow-up question or continuation request.
    """
    raw = (user_text or "").strip().lower()
    if not raw or "?" in raw:
        return False

    for cue in _CONTINUATION_OR_QUESTION_CUES:
        if cue in raw:
            return False

    normalized = raw.replace("'", "").replace("’", "")
    normalized = re.sub(r"[.,!।;:\"()\-]+", " ", normalized)
    normalized = " ".join(normalized.split())
    if not normalized:
        return False

    if normalized in _PURE_CLOSING_PHRASES:
        return True

    # Allow two pure closing phrases combined (e.g. "thank you have a nice day", "धन्यवाद अलविदा")
    words = normalized.split()
    if len(words) <= 8:
        remainder = normalized
        matched_any = False
        for phrase in sorted(_PURE_CLOSING_PHRASES, key=len, reverse=True):
            if phrase in remainder:
                remainder = " ".join(remainder.replace(phrase, " ").split())
                matched_any = True
        if matched_any and remainder in {"", "ok", "okay", "alright", "ji", "sir", "maam", "bro", "ok then"}:
            return True

    return False


def _strip_trailing_questions(text: str) -> str:
    """Ensure a closing response does not end with a follow-up question."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "Thank you for calling! Have a great day, goodbye."
    if "?" not in cleaned:
        return cleaned

    sentences = re.split(r"(?<=[.!?।])\s+", cleaned)
    non_questions = [s for s in sentences if "?" not in s]
    if non_questions:
        return " ".join(non_questions).strip()
    return "Thank you for calling! Have a great day, goodbye."


def should_end_call(executed_tools: list[dict[str, Any]]) -> bool:
    """Return True when any executed tool signaled that the call should terminate."""
    return any(
        isinstance(entry.get("result"), dict) and entry["result"].get("end_call") is True
        for entry in executed_tools
    )


def _resolve_date_string(raw_date: str | None) -> str:
    """Resolve 'today', 'tomorrow', or YYYY-MM-DD strings into YYYY-MM-DD."""
    cleaned = (raw_date or "").strip().lower()
    today = datetime.now().date()
    if not cleaned or cleaned == "today":
        return today.strftime("%Y-%m-%d")
    if cleaned == "tomorrow":
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        return cleaned
    return (raw_date or "").strip() or today.strftime("%Y-%m-%d")


def _clean_phone(phone: str | None, fallback_phone: str | None) -> str:
    candidate = (phone or "").strip()
    if candidate.lower() not in _PLACEHOLDER_PHONES:
        return candidate
    fb = (fallback_phone or "").strip()
    if fb.lower() not in _PLACEHOLDER_PHONES:
        return fb
    return "voice-caller"


def _is_real_whatsapp_number(phone: str) -> bool:
    digits = re.sub(r"\D", "", phone)
    return len(digits) >= 8 and not phone.startswith("phone-caller-") and not phone.startswith("voice-caller")


async def execute_voice_tool(
    tool_name: str,
    arguments: dict[str, Any] | str,
    *,
    workspace_id: str | None = None,
    caller_phone: str | None = None,
) -> dict[str, Any]:
    """Execute a voice call tool safely and return a JSON-serializable result dict."""
    if isinstance(arguments, str):
        try:
            args: dict[str, Any] = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            args = {}
    else:
        args = dict(arguments or {})

    logger.info(
        "executing_voice_tool",
        tool=tool_name,
        workspace_id=workspace_id,
        caller_phone=caller_phone,
        args=args,
    )

    if tool_name == "save_client_lead":
        resolved_phone = _clean_phone(args.get("phone"), caller_phone)
        name = (args.get("customer_name") or args.get("name") or "").strip() or None
        email = (args.get("email") or "").strip() or None
        company = (args.get("company") or "").strip() or None
        address = (args.get("address") or "").strip() or None
        requirement = (args.get("requirement") or args.get("reasons_to_reach_us") or "").strip() or None
        budget = (args.get("budget") or "").strip() or None

        crm_res = await update_crm_lead(
            workspace_id=workspace_id,
            phone=resolved_phone,
            client_name=name,
            email=email,
            company=company,
            address=address,
            reasons_to_reach_us=requirement,
            lead_score=85,
        )

        # Also save budget/qualified lead details via upsert_lead_record when workspace_id is known
        if workspace_id and budget:
            try:
                await upsert_lead_record(
                    workspace_id=workspace_id,
                    qualification_score=85,
                    phone=resolved_phone,
                    customer_name=name,
                    company=company,
                    email=email,
                    budget=budget,
                    requirement=requirement,
                )
            except Exception as upsert_exc:
                logger.warning("voice_lead_budget_upsert_failed", error=str(upsert_exc))

        return {
            "success": crm_res.get("status") == "success" or bool(crm_res.get("local_db_saved")),
            "lead_id": crm_res.get("lead_id"),
            "local_db_saved": crm_res.get("local_db_saved", False),
            "external_crm_synced": crm_res.get("external_crm_synced", False),
            "phone": resolved_phone,
            "captured": {
                k: v
                for k, v in {
                    "customer_name": name,
                    "email": email,
                    "phone": resolved_phone,
                    "company": company,
                    "address": address,
                    "requirement": requirement,
                    "budget": budget,
                }.items()
                if v
            },
        }

    if tool_name == "get_calendar_availability":
        date_str = _resolve_date_string(args.get("date"))
        slots = await get_availability(date=date_str)
        return {"date": date_str, "availability": slots}

    if tool_name == "schedule_meeting":
        date_str = _resolve_date_string(args.get("date"))
        time_str = str(args.get("time") or "10:00 AM").strip()
        name = str(args.get("name") or args.get("customer_name") or "Valued Caller").strip()
        resolved_phone = _clean_phone(args.get("phone"), caller_phone)
        email = (args.get("email") or "").strip() or None

        booking_res = await book_appointment(
            date=date_str,
            time=time_str,
            name=name,
            phone=resolved_phone,
        )

        # Record the booked appointment in CRM/Leads too
        meet_link = booking_res.get("meet_link") if isinstance(booking_res, dict) else None
        meeting_note = f"Scheduled meeting on {date_str} at {time_str}"
        if meet_link:
            meeting_note += f" (Meet: {meet_link})"

        if workspace_id:
            try:
                await update_crm_lead(
                    workspace_id=workspace_id,
                    phone=resolved_phone,
                    client_name=name,
                    email=email,
                    reasons_to_reach_us=meeting_note,
                    lead_score=90,
                )
            except Exception as crm_exc:
                logger.warning("voice_meeting_crm_sync_failed", error=str(crm_exc))

        # Best-effort: share clickable Meet link on WhatsApp if caller is on a real phone number
        if meet_link and _is_real_whatsapp_number(resolved_phone):
            try:
                from whatsapp_agent.whatsapp.providers.base import SendTextRequest
                from whatsapp_agent.whatsapp.providers.factory import get_whatsapp_provider

                wa_provider = get_whatsapp_provider()
                await wa_provider.send_text_message(
                    SendTextRequest(
                        to=resolved_phone,
                        body=(
                            f"Hi {name}, your meeting is confirmed for {date_str} at {time_str}.\n"
                            f"Google Meet link: {meet_link}"
                        ),
                    )
                )
            except Exception as wa_exc:
                logger.warning("voice_meeting_whatsapp_send_failed", error=str(wa_exc))

        return dict(booking_res) if isinstance(booking_res, dict) else {"result": booking_res}

    if tool_name == "end_call":
        closing_msg = _strip_trailing_questions(
            str(args.get("closing_message") or "Thank you for calling! Have a great day, goodbye.")
        )
        reason = str(args.get("reason") or "caller_goodbye")
        return {
            "success": True,
            "end_call": True,
            "closing_message": closing_msg,
            "reason": reason,
        }

    return {"error": f"Unknown voice tool: {tool_name}"}


async def run_voice_agent_turn(
    *,
    system_prompt: str,
    user_text: str,
    conversation_history: list[dict[str, str]] | None = None,
    workspace_id: str | None = None,
    caller_phone: str | None = None,
    max_loops: int = 3,
) -> tuple[str, list[dict[str, Any]]]:
    """
    Execute a voice agent conversational turn with CRM & Calendar tool-calling support.

    Returns (spoken_reply_text, executed_tool_records).
    """
    from whatsapp_agent.agents.llm_provider import get_llm_provider

    llm = get_llm_provider()
    working_history = list(conversation_history or [])
    current_message = user_text
    executed_tools: list[dict[str, Any]] = []

    for _ in range(max_loops):
        resp, tool_calls = await llm.complete_with_tools(
            system_prompt=system_prompt,
            user_message=current_message,
            tools=VOICE_TOOL_SCHEMAS,
            conversation_history=working_history,
        )

        if not tool_calls:
            reply_text = resp.content.strip()
            if is_pure_closing_intent(user_text) and not executed_tools:
                clean_closing = _strip_trailing_questions(reply_text)
                executed_tools.append({
                    "tool": "end_call",
                    "result": {
                        "success": True,
                        "end_call": True,
                        "closing_message": clean_closing,
                        "reason": "caller_goodbye",
                    },
                })
                return clean_closing, executed_tools
            return reply_text, executed_tools

        observations: list[str] = []
        closing_override: str | None = None
        for tc in tool_calls:
            fn = tc.get("function", {})
            fn_name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                result = await execute_voice_tool(
                    fn_name,
                    raw_args,
                    workspace_id=workspace_id,
                    caller_phone=caller_phone,
                )
            except Exception as tool_exc:
                logger.error("voice_tool_execution_failed", tool=fn_name, error=str(tool_exc))
                result = {"error": str(tool_exc)}

            executed_tools.append({"tool": fn_name, "result": result})
            observations.append(f"Tool {fn_name} result: {json.dumps(result)}")
            if isinstance(result, dict) and result.get("end_call") and result.get("closing_message"):
                closing_override = str(result["closing_message"])

        if closing_override:
            return closing_override, executed_tools

        working_history.append({"role": "user", "content": current_message})
        working_history.append({"role": "assistant", "content": "Updating CRM and calendar now."})
        current_message = (
            "OBSERVATION from CRM & Calendar tools:\n"
            + "\n".join(observations)
            + "\nNow give a concise, natural spoken reply confirming the action or asking for any remaining details."
        )

    return "Got it! Let me know if you need anything else.", executed_tools
