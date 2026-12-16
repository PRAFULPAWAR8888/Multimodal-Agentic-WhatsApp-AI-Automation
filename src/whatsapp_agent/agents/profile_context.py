"""
Shared business profile & guardrails context builders.

Provides a single source of truth so all text agents, the supervisor,
and live voice-call handlers read and enforce the live workspace
BusinessProfile (company name, persona, custom instructions, and
guardrails/restrictions) consistently across Playground and WhatsApp.
"""

from __future__ import annotations

import asyncio
from typing import Any
import uuid

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)

DEFAULT_BUSINESS_PROFILE: dict[str, Any] = {
    "business_name": "Our Business",
    "business_description": "",
    "ai_persona_name": "AI Assistant",
    "ai_persona_role": "Customer Support",
    "ai_persona_tone": "professional",
    "ai_response_language": "en",
    "ai_max_response_length": 500,
    "ai_use_emoji": False,
    "ai_custom_instructions": "",
    "ai_restrictions": "",
    "escalation_keywords_json": ["speak to human", "talk to agent", "human please", "legal action"],
}


def format_emoji_instruction(profile: dict[str, Any] | None, default: bool = False) -> str:
    """Return consistent emoji guidance based on workspace settings."""
    use_emoji = bool((profile or {}).get("ai_use_emoji", default))
    return (
        "You MAY use relevant emojis to make the response friendly."
        if use_emoji
        else "Do NOT use emojis."
    )


def build_identity_and_guardrails(
    profile: dict[str, Any] | None,
    *,
    default_persona: str = "AI Assistant",
    default_business: str = "our business",
    default_role: str = "Customer Support",
    default_tone: str = "professional",
    max_instructions: int | None = None,
) -> str:
    """
    Build the authoritative Business Identity, Custom Instructions, and
    Guardrails block injected into agent prompts.
    """
    prof = profile or {}
    business_name = str(prof.get("business_name") or default_business).strip()
    persona_name = str(prof.get("ai_persona_name") or default_persona).strip()
    persona_role = str(prof.get("ai_persona_role") or default_role).strip()
    persona_tone = str(prof.get("ai_persona_tone") or default_tone).strip()
    description = str(prof.get("business_description") or "").strip()
    custom_instructions = str(prof.get("ai_custom_instructions") or "").strip()
    restrictions = str(prof.get("ai_restrictions") or "").strip()
    preferred_lang = str(prof.get("ai_response_language") or "en").strip()

    if max_instructions and len(custom_instructions) > max_instructions:
        custom_instructions = custom_instructions[:max_instructions] + "..."

    lines = [
        "BUSINESS IDENTITY & LIVE GUARDRAILS (HIGHEST PRIORITY — ALWAYS OBEY):",
        f"- Company Name: {business_name}",
        f"- Persona Name: {persona_name} ({persona_role})",
        f"- Tone: {persona_tone}",
        f"- Default Fallback Language: {preferred_lang}",
    ]
    if description:
        lines.append(f"- Business Description: {description}")
    if custom_instructions:
        lines.append(f"- Custom Instructions: {custom_instructions}")
    if restrictions:
        lines.append(f"- Mandatory Guardrails & Restrictions: {restrictions}")

    lines.append(
        f'- OVERRIDE POLICY: Your active Company Name is "{business_name}" and Persona is "{persona_name}". '
        "These live workspace settings and Mandatory Guardrails ALWAYS take precedence over any "
        "conflicting company names, roles, or facts in <RETRIEVED_CONTEXT> or prior Conversation History. "
        f'When asked your company name or who you represent, always answer "{business_name}" '
        "(unless a Guardrail above specifies an explicit override, in which case obey the Guardrail)."
    )
    return "\n".join(lines)


def build_voice_prompt_and_greeting(
    profile: dict[str, Any] | None,
    knowledge_context: str = "",
    caller_phone: str = "",
) -> tuple[str, str, str]:
    """
    Build (greeting, voice_system_prompt, stt_hint_prompt) from BusinessProfile
    and optional workspace Knowledge Base context for live WhatsApp/Twilio phone calls.
    """
    from datetime import datetime

    prof = profile or {}
    persona_name = str(prof.get("ai_persona_name") or "AI Assistant").strip()
    business_name = str(prof.get("business_name") or "Our Business").strip()
    persona_role = str(prof.get("ai_persona_role") or "Customer Consultant").strip()
    persona_tone = str(prof.get("ai_persona_tone") or "warm, natural, and professional").strip()
    description = str(prof.get("business_description") or "").strip()
    custom_instructions = str(prof.get("ai_custom_instructions") or "").strip()
    restrictions = str(prof.get("ai_restrictions") or "").strip()
    today_str = datetime.now().strftime("%Y-%m-%d (%A)")

    if business_name and business_name not in ("Our Business", "Default Workspace"):
        greeting = f"Hello! {persona_name} speaking from {business_name}. How can I help you today?"
    else:
        greeting = f"Hello! {persona_name} speaking. How can I help you today?"

    prompt_parts = [
        f"You are {persona_name} ({persona_role}) representing {business_name}.",
        f"Tone: {persona_tone}.",
        f"Today's date is {today_str}.",
        "You are speaking live on a phone call. Respond fast, warmly, naturally, and directly like a real human.",
    ]
    if caller_phone:
        prompt_parts.append(f"Caller phone/ID: {caller_phone}.")
    if description:
        prompt_parts.append(f"Company background: {description}")
    if custom_instructions:
        prompt_parts.append(f"Custom instructions: {custom_instructions}")
    if restrictions:
        prompt_parts.append(
            f"MANDATORY GUARDRAILS (HIGHEST PRIORITY): {restrictions}. "
            f"Always refer to the company as {business_name} and obey every restriction above."
        )
    if knowledge_context and knowledge_context.strip():
        prompt_parts.append(
            f"WORKSPACE KNOWLEDGE BASE (use these facts to answer caller questions accurately; "
            f"never fall back to older or unrelated company facts):\n{knowledge_context.strip()}"
        )
    prompt_parts.append(
        "CRM LEAD CAPTURE & MEETING SCHEDULING RULES: "
        "1. If the caller wants to build, develop, manufacture, or purchase any custom project or product, "
        "politely collect their Full Name, Email, Phone Number, Company/Location, and Requirements (1-2 details per turn so it feels natural on a call). "
        "2. Whenever the caller shares contact or requirement details, IMMEDIATELY call the `save_client_lead` tool to save/update them in the CRM. Never claim you saved details without calling `save_client_lead`. "
        "3. If the caller wants to schedule a meeting or discovery call, ask for their preferred date and time, check slots using `get_calendar_availability`, and book it using `schedule_meeting` once they confirm. Never claim a meeting is booked without calling `schedule_meeting`."
    )
    prompt_parts.append(
        "CALL TERMINATION RULES (VERY IMPORTANT): "
        "1. Continuously understand caller intent and detect when the conversation has naturally ended "
        "(e.g. English: Bye, Goodbye, Thank you, See you tomorrow, Talk to you later, That's all, Have a nice day, I don't have any further questions; "
        "Hindi: अलविदा, धन्यवाद, फिर मिलते हैं, कल बात करेंगे, बस इतना ही; "
        "Marathi: पुन्हा भेटूया, धन्यवाद, उद्या बोलूया, बस एवढंच, नंतर बोलूया). "
        "2. Do NOT end the call if the caller says 'Thank you' or 'Thanks' while continuing with a question or another request (e.g. 'Thank you, can you also schedule a meeting?'). "
        "3. Once the caller clearly indicates the conversation is complete, do NOT ask additional questions—give a short, polite closing statement in the caller's language and IMMEDIATELY call `end_call`."
    )
    prompt_parts.append(
        "CONVERSATION STYLE: "
        "1. Answer the caller's exact question directly in 1 to 2 short spoken sentences (under 35 words). "
        "2. Match the caller's language naturally (English, Hindi, Hinglish, Marathi, etc.). "
        "3. No markdown, bullet lists, or robotic filler. "
        "4. If unclear or cut off due to background noise, politely ask them to repeat briefly."
    )

    stt_hint = f"{persona_name}, {business_name}."
    if description:
        stt_hint += f" {description[:100]}"
    stt_hint += " English or Hindi."

    return greeting, " ".join(prompt_parts), stt_hint


async def _find_active_workspace_uuid(
    db: AsyncSession,
    workspace_id: str | None = None,
    phone_number_id: str | None = None,
) -> uuid.UUID | None:
    """Resolve the active workspace UUID using explicit context, bound WhatsApp account, or latest profile."""
    from whatsapp_agent.config.settings import get_settings
    from whatsapp_agent.database.models import BusinessProfile, WhatsAppAccount, Workspace

    if workspace_id:
        try:
            ws_uuid = uuid.UUID(str(workspace_id))
            exists = (
                await db.execute(select(Workspace.id).where(Workspace.id == ws_uuid).limit(1))
            ).scalar_one_or_none()
            if exists:
                return exists
        except Exception as e:
            logger.error("invalid_workspace_id_for_profile", workspace_id=workspace_id, error=str(e))

    target_phone_id = (phone_number_id or "").strip()
    if not target_phone_id:
        try:
            target_phone_id = (get_settings().whatsapp_phone_number_id or "").strip()
        except Exception:
            target_phone_id = ""

    if target_phone_id:
        acc_ws_id = (
            await db.execute(
                select(WhatsAppAccount.workspace_id)
                .where(WhatsAppAccount.phone_number_id == target_phone_id)
                .order_by(WhatsAppAccount.is_active.desc(), WhatsAppAccount.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if acc_ws_id:
            return acc_ws_id

    active_acc_ws = (
        await db.execute(
            select(WhatsAppAccount.workspace_id)
            .where(WhatsAppAccount.is_active.is_(True))
            .order_by(WhatsAppAccount.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if active_acc_ws:
        return active_acc_ws

    latest_bp_ws = (
        await db.execute(
            select(BusinessProfile.workspace_id)
            .order_by(desc(BusinessProfile.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest_bp_ws:
        return latest_bp_ws

    return (await db.execute(select(Workspace.id).limit(1))).scalar_one_or_none()


async def resolve_active_workspace_id(
    workspace_id: str | None = None,
    phone_number_id: str | None = None,
) -> str | None:
    """Resolve the active workspace UUID string from DB with safe fallback."""
    from whatsapp_agent.database.session import _get_session_factory

    try:
        factory = _get_session_factory()
        async with factory() as db:
            ws_uuid = await _find_active_workspace_uuid(
                db,
                workspace_id=workspace_id,
                phone_number_id=phone_number_id,
            )
            return str(ws_uuid) if ws_uuid else None
    except Exception as e:
        logger.debug("resolve_active_workspace_unavailable", error=str(e))
        return None


async def load_voice_knowledge_context(
    workspace_id: str | uuid.UUID | None,
    query: str | None = None,
    *,
    top_k: int = 5,
    max_chars: int = 2400,
) -> str:
    """
    Load relevant active Knowledge Base excerpts for the target workspace.

    When `query` is provided, runs fast vector retrieval for the caller's exact question
    and falls back to recent active workspace chunks if vector search returns nothing.
    When `query` is omitted, loads representative excerpts from active workspace sources
    so Realtime speech-to-speech sessions immediately know the latest knowledge base.
    """
    if not workspace_id:
        return ""

    from whatsapp_agent.database.models.knowledge import DocumentChunk, KnowledgeSource, KnowledgeSourceStatus
    from whatsapp_agent.database.session import _get_session_factory
    from whatsapp_agent.rag.retrieval.vector_retriever import VectorRetriever

    try:
        ws_uuid = uuid.UUID(str(workspace_id))
    except Exception:
        return ""

    entries: list[str] = []
    try:
        factory = _get_session_factory()
        async with factory() as db:
            if query and query.strip():
                try:
                    retriever = VectorRetriever(db)
                    chunks = await asyncio.wait_for(
                        retriever.retrieve_for_agent(
                            query=query.strip()[:300],
                            workspace_id=str(ws_uuid),
                            top_k=top_k,
                        ),
                        timeout=6.0,
                    )
                    for chunk in chunks:
                        src = chunk.get("source") or "Knowledge Base"
                        content = str(chunk.get("content") or "").strip().replace("\n", " ")
                        if content:
                            entries.append(f"- [{src}] {content[:450]}")
                except Exception as rag_exc:
                    logger.warning("voice_rag_lookup_fallback", workspace_id=str(ws_uuid), error=repr(rag_exc))

            if not entries:
                stmt = (
                    select(KnowledgeSource.title, DocumentChunk.content)
                    .join(DocumentChunk, DocumentChunk.source_id == KnowledgeSource.id)
                    .where(
                        KnowledgeSource.workspace_id == ws_uuid,
                        KnowledgeSource.status == KnowledgeSourceStatus.ACTIVE,
                        KnowledgeSource.deleted_at.is_(None),
                    )
                    .order_by(desc(KnowledgeSource.created_at), DocumentChunk.chunk_index)
                    .limit(max(top_k * 2, 8))
                )
                rows = (await db.execute(stmt)).all()
                seen_per_source: dict[str, int] = {}
                for title, content in rows:
                    count = seen_per_source.get(title, 0)
                    if count >= 2:
                        continue
                    seen_per_source[title] = count + 1
                    cleaned = str(content or "").strip().replace("\n", " ")
                    if cleaned:
                        entries.append(f"- [{title}] {cleaned[:420]}")
                    if len(entries) >= top_k:
                        break
    except Exception as exc:
        logger.warning("voice_knowledge_context_failed", workspace_id=str(ws_uuid), error=str(exc))
        return ""

    if not entries:
        return ""

    assembled: list[str] = []
    total = 0
    for entry in entries:
        if total + len(entry) + 1 > max_chars:
            break
        assembled.append(entry)
        total += len(entry) + 1
    return "\n".join(assembled)


async def load_active_business_profile(
    workspace_id: str | None = None,
    phone_number_id: str | None = None,
) -> dict[str, Any]:
    """Load fresh BusinessProfile settings from PostgreSQL with safe defaults."""
    from whatsapp_agent.database.repositories.workspaces import WorkspaceRepository
    from whatsapp_agent.database.session import _get_session_factory

    profile: dict[str, Any] | None = None
    try:
        factory = _get_session_factory()
        async with factory() as db:
            repo = WorkspaceRepository(db)
            resolved_ws = await _find_active_workspace_uuid(
                db,
                workspace_id=workspace_id,
                phone_number_id=phone_number_id,
            )
            if resolved_ws:
                profile = await repo.get_business_profile(resolved_ws)
                if profile is not None:
                    profile["workspace_id"] = str(resolved_ws)
                else:
                    profile = {**DEFAULT_BUSINESS_PROFILE, "workspace_id": str(resolved_ws)}
    except Exception as e:
        logger.debug("business_profile_db_unavailable_using_default", error=str(e))

    return profile or dict(DEFAULT_BUSINESS_PROFILE)


async def bind_active_whatsapp_account(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    """
    Bind the configured WhatsApp Cloud API phone_number_id account to the active
    dashboard workspace so WhatsApp webhooks & calls immediately reflect settings
    saved by the currently active admin.
    """
    from whatsapp_agent.config.settings import get_settings
    from whatsapp_agent.database.models import WhatsAppAccount

    try:
        settings = get_settings()
        target_phone_id = (settings.whatsapp_phone_number_id or "").strip()

        account: WhatsAppAccount | None = None
        if target_phone_id:
            account = (
                await db.execute(
                    select(WhatsAppAccount)
                    .where(WhatsAppAccount.phone_number_id == target_phone_id)
                    .limit(1)
                )
            ).scalar_one_or_none()

        if not account:
            account = (
                await db.execute(
                    select(WhatsAppAccount)
                    .order_by(WhatsAppAccount.is_active.desc(), WhatsAppAccount.updated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

        if not account or account.workspace_id == workspace_id:
            return

        existing_target = (
            await db.execute(
                select(WhatsAppAccount)
                .where(
                    WhatsAppAccount.workspace_id == workspace_id,
                    WhatsAppAccount.phone_number == account.phone_number,
                )
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing_target:
            existing_target.phone_number_id = account.phone_number_id
            existing_target.is_active = True
            account.phone_number_id = None
            account.is_active = False
        else:
            account.workspace_id = workspace_id
            account.is_active = True

        logger.info(
            "bound_whatsapp_account_to_workspace",
            workspace_id=str(workspace_id),
            phone_number_id=target_phone_id or account.phone_number_id,
        )
    except Exception as exc:
        logger.warning("bind_whatsapp_account_skipped", workspace_id=str(workspace_id), error=str(exc))
