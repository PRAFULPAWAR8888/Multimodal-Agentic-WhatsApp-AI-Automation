"""
ARQ async worker entry point.

ARQ (Async Redis Queue) is used for background task processing:
- Webhook event processing (async after HTTP 200 return)
- Media download and processing (STT, OCR, vision)
- Agent runs (LLM calls, RAG retrieval)
- CRM sync operations
- Knowledge source ingestion

Workers are stateless and idempotent. Any job can be retried safely.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Ensure src/ is on the Python path when running directly
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from arq.connections import RedisSettings

from whatsapp_agent.config.settings import get_settings
from whatsapp_agent.observability.logging import configure_logging, get_logger
from whatsapp_agent.voice.stt.faster_whisper import get_stt_provider
from whatsapp_agent.documents.ocr import get_ocr_provider
from whatsapp_agent.vision import get_vision_provider
from whatsapp_agent.whatsapp.providers.factory import get_whatsapp_provider
from whatsapp_agent.database.models.whatsapp import (
    WhatsAppMessage, WhatsAppContact, WhatsAppConversation, WhatsAppAccount,
    MessageDirection, MessageType, MessageStatus, Modality, ConversationStatus
)
from whatsapp_agent.database.models.agents import AgentRun, AgentRunStatus
from sqlalchemy import select
from whatsapp_agent.database.session import _get_session_factory
from whatsapp_agent.workflows.main_workflow import get_workflow
import uuid
import time

settings = get_settings()
logger = get_logger(__name__)


# ── Task Definitions ───────────────────────────────────────────────────────────
# Each task is an async function. ARQ serializes arguments via pickle.
# Keep task arguments simple (IDs, not objects) for reliability.


async def process_whatsapp_webhook(ctx: dict[str, Any], message_dict: dict[str, Any], phone_number_id: str | None) -> None:
    """
    Process a received WhatsApp webhook event asynchronously.
    """
    logger.info("processing_whatsapp_webhook", wamid=message_dict.get("id"))
    from datetime import datetime
    factory = _get_session_factory()
    
    async with factory() as db:
        # 1. Ensure we have an account for this phone_number_id
        if phone_number_id:
            acc_stmt = select(WhatsAppAccount).where(WhatsAppAccount.phone_number_id == phone_number_id)
            account = (await db.execute(acc_stmt)).scalar_one_or_none()
            
            # Fallback for development: update existing mock account with real ID
            if not account:
                account = (await db.execute(select(WhatsAppAccount).limit(1))).scalar_one_or_none()
                if account:
                    account.phone_number_id = phone_number_id
                    await db.commit()
        else:
            account = (await db.execute(select(WhatsAppAccount).limit(1))).scalar_one_or_none()
            
        if not account:
            # Create a mock account and workspace for testing if missing
            from whatsapp_agent.database.models.workspaces import Workspace
            workspace = (await db.execute(select(Workspace).limit(1))).scalar_one_or_none()
            if not workspace:
                from whatsapp_agent.database.models.users import User
                user = User(email="mock@example.com", hashed_password="mock", full_name="Mock User")
                db.add(user)
                await db.commit()
                workspace = Workspace(name="Default Workspace", slug="default", owner_id=user.id)
                db.add(workspace)
                await db.commit()
            account = WhatsAppAccount(
                workspace_id=workspace.id, phone_number="1234567890", phone_number_id=phone_number_id or "mock"
            )
            db.add(account)
            await db.commit()
            
        # 2. Find or create Contact
        wa_id = message_dict.get("from_")
        contact_stmt = select(WhatsAppContact).where(WhatsAppContact.wa_id == wa_id, WhatsAppContact.workspace_id == account.workspace_id)
        contact = (await db.execute(contact_stmt)).scalar_one_or_none()
        if not contact:
            contact = WhatsAppContact(
                workspace_id=account.workspace_id, wa_id=wa_id, phone_number=wa_id, profile_name="Customer"
            )
            db.add(contact)
            await db.commit()
            
        # 3. Find or create Conversation
        conv_stmt = select(WhatsAppConversation).where(
            WhatsAppConversation.account_id == account.id,
            WhatsAppConversation.contact_id == contact.id
        )
        conversation = (await db.execute(conv_stmt)).scalar_one_or_none()
        if not conversation:
            conversation = WhatsAppConversation(
                workspace_id=account.workspace_id, 
                account_id=account.id, 
                contact_id=contact.id,
                message_count=0,
                ai_message_count=0,
                human_message_count=0
            )
            db.add(conversation)
            await db.flush()
            
        # 4. Insert Message
        wamid = message_dict.get("id")
        existing_msg = (await db.execute(select(WhatsAppMessage).where(WhatsAppMessage.wamid == wamid))).scalar_one_or_none()
        if existing_msg:
            return  # Idempotent
            
        msg_type_str = message_dict.get("type", "text").upper()
        msg_type = getattr(MessageType, msg_type_str, MessageType.UNKNOWN)
        modality = Modality.TEXT
        
        # Determine modality
        media_id = None
        is_voice = False
        body = ""
        
        if msg_type == MessageType.AUDIO:
            modality = Modality.VOICE
            audio_data = message_dict.get("audio") or {}
            media_id = audio_data.get("id")
            is_voice = bool(audio_data.get("voice", False))
        elif msg_type == MessageType.IMAGE:
            modality = Modality.IMAGE
            image_data = message_dict.get("image") or {}
            media_id = image_data.get("id")
            body = image_data.get("caption") or ""
        elif msg_type == MessageType.DOCUMENT:
            modality = Modality.DOCUMENT
            doc_data = message_dict.get("document") or {}
            media_id = doc_data.get("id")
            body = doc_data.get("caption") or ""
        elif msg_type_str == "INTERACTIVE":
            interactive_data = message_dict.get("interactive") or {}
            button_reply = interactive_data.get("button_reply") or {}
            list_reply = interactive_data.get("list_reply") or {}
            body = button_reply.get("title") or list_reply.get("title") or ""
        elif msg_type_str == "BUTTON":
            button_data = message_dict.get("button") or {}
            body = button_data.get("text") or button_data.get("payload") or ""
        else:
            text_data = message_dict.get("text") or {}
            body = text_data.get("body") or ""
            
        msg = WhatsAppMessage(
            workspace_id=account.workspace_id,
            conversation_id=conversation.id,
            account_id=account.id,
            contact_id=contact.id,
            wamid=wamid,
            direction=MessageDirection.INBOUND,
            message_type=msg_type,
            modality=modality,
            body=body,
            media_id=media_id,
            is_voice_note=is_voice,
            status=MessageStatus.RECEIVED,
            timestamp=datetime.fromtimestamp(int(message_dict.get("timestamp", time.time())))
        )
        db.add(msg)
        
        conversation.message_count += 1
        conversation.last_message_at = msg.timestamp
        await db.commit()
        
        logger.info("webhook_message_persisted", message_id=str(msg.id))
        
        if conversation.status == ConversationStatus.ESCALATED or not conversation.ai_enabled:
            logger.warning(
                "ai_paused_skipping_agent_run",
                conversation_id=str(conversation.id),
                status=str(conversation.status),
                ai_enabled=conversation.ai_enabled,
            )
            return
            
        # 5. Enqueue processing
        redis = ctx.get("redis")
        if not redis:
            return
            
        if modality == Modality.TEXT:
            from whatsapp_agent.database.models.agents import AgentType
            # Enqueue agent directly
            agent_run = AgentRun(
                id=uuid.uuid4(),
                workspace_id=account.workspace_id,
                conversation_id=conversation.id,
                message_id=msg.id,
                agent_type=AgentType.SUPERVISOR,
                input_modality="TEXT",
                status=AgentRunStatus.PENDING,
            )
            db.add(agent_run)
            await db.commit()
            await redis.enqueue_job("run_agent", str(agent_run.id), _defer_by=5)
        elif modality == Modality.VOICE:
            await redis.enqueue_job("process_voice_message", str(msg.id))
        elif modality == Modality.IMAGE:
            await redis.enqueue_job("process_image_message", str(msg.id))
        elif modality == Modality.DOCUMENT:
            await redis.enqueue_job("process_document_message", str(msg.id))


async def process_voice_message(ctx: dict[str, Any], message_id: str) -> None:
    """
    Download and transcribe a WhatsApp voice message.

    Pipeline:
    1. Retrieve media URL from WhatsApp API
    2. Download OGG/Opus audio file
    3. Validate audio (format, duration, size)
    4. Transcribe with faster-whisper (local, free)
    5. Detect language
    6. Update message record with transcription
    7. Enqueue agent_run task

    Args:
        ctx: ARQ worker context.
        message_id: UUID of the WhatsAppMessage to process.
    """
    logger.info("processing_voice_message_started", message_id=message_id)
    
    try:
        msg_uuid = uuid.UUID(message_id)
    except ValueError:
        logger.error("invalid_message_id", message_id=message_id)
        return

    factory = _get_session_factory()
    provider = get_whatsapp_provider()
    stt = get_stt_provider()

    async with factory() as db:
        # 1. Fetch message from DB
        stmt = select(WhatsAppMessage).where(WhatsAppMessage.id == msg_uuid)
        result = await db.execute(stmt)
        msg = result.scalar_one_or_none()

        if not msg:
            logger.error("voice_message_not_found_in_db", message_id=message_id)
            return
            
        if not msg.media_id:
            logger.error("voice_message_missing_media_id", message_id=message_id)
            return

        try:
            # 2. Download media
            audio_bytes = await provider.download_media(msg.media_id)
            
            # 3. Transcribe
            stt_result = await stt.transcribe_bytes(audio_bytes, audio_format="ogg")
            
            # Bounds checking for transcription to prevent token explosion
            transcript = stt_result.text
            if len(transcript) > 3000:
                transcript = transcript[:3000] + "... [TRUNCATED]"
            
            # 4. Update message
            msg.transcription = transcript
            msg.language_detected = stt_result.language
            await db.commit()
            
            logger.info(
                "voice_message_transcribed", 
                message_id=message_id, 
                text_len=len(stt_result.text),
                latency_ms=stt_result.latency_ms
            )

            # 5. Enqueue Agent Run Task
            # Create the AgentRun record
            from whatsapp_agent.database.models.agents import AgentType
            agent_run_id = uuid.uuid4()
            agent_run = AgentRun(
                id=agent_run_id,
                workspace_id=msg.workspace_id,
                conversation_id=msg.conversation_id,
                message_id=msg.id,
                agent_type=AgentType.SUPERVISOR,
                input_modality="VOICE",
                status=AgentRunStatus.PENDING,
            )
            db.add(agent_run)
            await db.commit()

            # Enqueue the background agent execution
            await ctx["redis"].enqueue_job("run_agent", str(agent_run_id), _defer_by=5)
            logger.info(
                "agent_run_enqueued_for_voice",
                agent_run_id=str(agent_run_id),
                message_id=message_id,
            )

        except Exception as e:
            logger.error("voice_processing_failed", message_id=message_id, error=str(e), exc_info=e)
            # We could optionally update message status to FAILED here


async def process_image_message(ctx: dict[str, Any], message_id: str) -> None:
    """
    Download and analyze a WhatsApp image message.

    Pipeline:
    1. Download image from WhatsApp API
    2. Validate image (MIME, size, dimensions)
    3. Run PaddleOCR for text extraction
    4. Run moondream2 for image understanding
    5. Update message record with analysis
    6. Enqueue agent_run task

    Args:
        ctx: ARQ worker context.
        message_id: UUID of the WhatsAppMessage to process.
    """
    logger.info("processing_image_message_started", message_id=message_id)

    try:
        msg_uuid = uuid.UUID(message_id)
    except ValueError:
        logger.error("invalid_message_id", message_id=message_id)
        return

    factory = _get_session_factory()
    provider = get_whatsapp_provider()
    ocr = get_ocr_provider()
    vlm = get_vision_provider()

    async with factory() as db:
        stmt = select(WhatsAppMessage).where(WhatsAppMessage.id == msg_uuid)
        result = await db.execute(stmt)
        msg = result.scalar_one_or_none()

        if not msg or not msg.media_id:
            logger.error("image_message_invalid_or_missing_media", message_id=message_id)
            return

        try:
            # 1. Download image
            image_bytes = await provider.download_media(msg.media_id)

            import asyncio

            caption_hint = f" User's caption/question: '{msg.body}'." if msg.body else ""
            vision_prompt = (
                "Describe this image in detail and transcribe all visible text, brand/company names, "
                "addresses, ratings, contact details, or document fields." + caption_hint
            )

            async def _safe_ocr() -> str:
                try:
                    text = await asyncio.wait_for(ocr.extract_text(image_bytes), timeout=30.0)
                    if len(text) > 2000:
                        text = text[:2000] + "... [TRUNCATED]"
                    return str(text)
                except Exception as e:
                    logger.warning("ocr_failed_or_timed_out", error=str(e) or type(e).__name__)
                    return ""

            async def _safe_vlm() -> str:
                try:
                    desc = await asyncio.wait_for(vlm.describe_image(image_bytes, vision_prompt), timeout=45.0)
                    if len(desc) > 1500:
                        desc = desc[:1500] + "... [TRUNCATED]"
                    return str(desc)
                except Exception as e:
                    logger.warning("vlm_failed", error=str(e) or type(e).__name__)
                    return ""

            # 2 & 3. Run OCR and VLM concurrently
            ocr_text, vlm_desc = await asyncio.gather(_safe_ocr(), _safe_vlm())

            # 4. Combine and Save
            analysis = []
            if vlm_desc:
                analysis.append(f"<IMAGE_DESCRIPTION>\n{vlm_desc}\n</IMAGE_DESCRIPTION>")
            if ocr_text:
                analysis.append(f"<OCR_TEXT>\n{ocr_text}\n</OCR_TEXT>")

            msg.image_analysis = "\n\n".join(analysis) if analysis else ""
            await db.commit()

            logger.info("image_message_processed", message_id=message_id, has_ocr=bool(ocr_text))

            # 5. Enqueue Agent Run Task
            agent_run_id = uuid.uuid4()
            from whatsapp_agent.database.models.agents import AgentType
            agent_run = AgentRun(
                id=agent_run_id,
                workspace_id=msg.workspace_id,
                conversation_id=msg.conversation_id,
                message_id=msg.id,
                agent_type=AgentType.SUPERVISOR,
                input_modality="IMAGE",
                status=AgentRunStatus.PENDING,
            )
            db.add(agent_run)
            await db.commit()

            await ctx["redis"].enqueue_job("run_agent", str(agent_run_id), _defer_by=5)

        except Exception as e:
            logger.error("image_processing_failed", message_id=message_id, error=str(e), exc_info=e)


async def process_document_message(ctx: dict[str, Any], message_id: str) -> None:
    """
    Download and extract content from a WhatsApp document.

    Args:
        ctx: ARQ worker context.
        message_id: UUID of the WhatsAppMessage to process.
    """
    logger.info("processing_document_message", message_id=message_id)
    
    from whatsapp_agent.database.session import _get_session_factory
    from whatsapp_agent.database.models.whatsapp import WhatsAppMessage
    from whatsapp_agent.database.models.agents import AgentRun, AgentRunStatus
    from sqlalchemy import select
    import uuid

    factory = _get_session_factory()
    provider = get_whatsapp_provider()
    msg_uuid = uuid.UUID(message_id)

    async with factory() as db:
        stmt = select(WhatsAppMessage).where(WhatsAppMessage.id == msg_uuid)
        result = await db.execute(stmt)
        msg = result.scalar_one_or_none()

        if not msg or not msg.media_id:
            logger.error("document_message_invalid_or_missing_media", message_id=message_id)
            return

        try:
            # 1. Download document
            document_bytes = await provider.download_media(msg.media_id)

            # 2. Extract Text
            from whatsapp_agent.documents.parser import extract_document_text
            extracted_text = await extract_document_text(document_bytes)
            
            # Bounds checking for text to prevent token explosion
            if len(extracted_text) > 3000:
                extracted_text = extracted_text[:3000] + "... [TRUNCATED]"
                
            msg.document_text = extracted_text if extracted_text else "[Empty Document]"
            await db.commit()

            logger.info("document_message_processed", message_id=message_id, text_length=len(extracted_text))

            # 3. Enqueue Agent Run Task
            agent_run_id = uuid.uuid4()
            from whatsapp_agent.database.models.agents import AgentType
            agent_run = AgentRun(
                id=agent_run_id,
                workspace_id=msg.workspace_id,
                conversation_id=msg.conversation_id,
                message_id=msg.id,
                agent_type=AgentType.SUPERVISOR,
                input_modality="DOCUMENT",
                status=AgentRunStatus.PENDING,
            )
            db.add(agent_run)
            await db.commit()

            await ctx["redis"].enqueue_job("run_agent", str(agent_run_id), _defer_by=5)

        except Exception as e:
            logger.error("document_processing_failed", message_id=message_id, error=str(e), exc_info=e)


async def run_agent(ctx: dict[str, Any], agent_run_id: str) -> None:
    """
    Execute a supervisor agent run for a processed message.

    Args:
        ctx: ARQ worker context.
        agent_run_id: UUID of the AgentRun to execute.
    """
    logger.info("running_agent", agent_run_id=agent_run_id)

    from whatsapp_agent.database.models.agents import AgentRun, AgentRunStatus
    from whatsapp_agent.database.models.whatsapp import WhatsAppMessage, WhatsAppContact, MessageDirection
    from whatsapp_agent.core.governance import InputSizeGuard, ContextManager
    import time
    from datetime import datetime

    factory = _get_session_factory()
    run_uuid = uuid.UUID(agent_run_id)
    
    async with factory() as db:
        # Fetch the AgentRun
        result = await db.execute(select(AgentRun).where(AgentRun.id == run_uuid))
        agent_run = result.scalar_one_or_none()
        if not agent_run:
            logger.error("agent_run_not_found", agent_run_id=agent_run_id)
            return

        # Fetch the message
        msg_result = await db.execute(
            select(WhatsAppMessage).where(WhatsAppMessage.id == agent_run.message_id)
        )
        message = msg_result.scalar_one_or_none()
        
        if not message:
            logger.error("agent_run_message_not_found", message_id=str(agent_run.message_id))
            return

        # Fetch the contact to get wa_id
        contact_result = await db.execute(
            select(WhatsAppContact).where(WhatsAppContact.id == message.contact_id)
        )
        contact = contact_result.scalar_one_or_none()
        contact_wa_id = contact.wa_id if contact else ""

        raw_text = message.body or ""
        transcription = message.transcription or ""
        image_analysis = message.image_analysis or ""
        document_text = message.document_text or ""
        
        if raw_text:
            text_to_process = raw_text
        elif transcription:
            text_to_process = transcription
        elif image_analysis:
            text_to_process = image_analysis
        elif document_text:
            text_to_process = document_text
        else:
            text_to_process = "Empty message"

        # Check for newer inbound messages from the same contact in this conversation to debounce
        # consecutive text bursts, while never dropping analyzed image/document attachments.
        newer_msg = None
        if message.modality not in (Modality.IMAGE, Modality.DOCUMENT) and message.timestamp is not None:
            newer_msg_stmt = select(WhatsAppMessage).where(
                WhatsAppMessage.conversation_id == message.conversation_id,
                WhatsAppMessage.contact_id == message.contact_id,
                WhatsAppMessage.direction == MessageDirection.INBOUND,
                WhatsAppMessage.timestamp > message.timestamp
            ).limit(1)
            newer_msg = (await db.execute(newer_msg_stmt)).scalar_one_or_none()
        
        if newer_msg:
            logger.info("debouncing_agent_run", reason="newer_message_arrived", agent_run_id=agent_run_id)
            agent_run.status = AgentRunStatus.COMPLETED
            agent_run.error_message = "debounced: superseded by newer message"
            await db.commit()
            return
        
        # 1. Input Guard
        guard_result = InputSizeGuard.evaluate(text_to_process)
        if not guard_result.is_valid:
            logger.warning("message_rejected_by_input_guard", message_id=str(message.id), reason=guard_result.rejection_reason)
            # Update status to FAILED and return
            agent_run.status = AgentRunStatus.FAILED
            agent_run.error_message = guard_result.rejection_reason
            agent_run.completed_at = datetime.now()
            await db.commit()
            # Note: We should ideally send a WhatsApp reply here, but for now we just fail the run.
            # A future phase would send `guard_result.rejection_reason` to the user via WhatsApp API.
            return
            
        processed_text = guard_result.text

        # 2. Context History Fetch
        # Get the last 20 messages for this conversation (before the current one)
        history_stmt = select(WhatsAppMessage).where(
            WhatsAppMessage.conversation_id == message.conversation_id
        )
        if message.timestamp is not None:
            history_stmt = history_stmt.where(WhatsAppMessage.timestamp < message.timestamp)
        history_result = await db.execute(
            history_stmt.order_by(WhatsAppMessage.timestamp.desc()).limit(20)
        )
        recent_messages = history_result.scalars().all()
        
        # Convert to dict format
        history_dicts = []
        # recent_messages is desc (newest first).
        for m in reversed(recent_messages):
            role = "user" if m.direction == MessageDirection.INBOUND else "assistant"
            
            content_parts = []
            if m.body:
                content_parts.append(m.body)
            if m.transcription:
                content_parts.append(f"[Voice Transcription]: {m.transcription}")
            if m.document_text:
                content_parts.append(f"[Document]: {m.document_text}")
            if m.image_analysis:
                content_parts.append(f"[Image Analysis]: {m.image_analysis}")
                
            content = "\n".join(content_parts).strip()
            
            if content:
                history_dicts.append({"role": role, "content": content})
                
        # Filter with ContextManager
        history_dicts = ContextManager.filter_history(history_dicts)

        # Update status to RUNNING
        agent_run.status = AgentRunStatus.RUNNING
        agent_run.started_at = datetime.now()
        await db.commit()
        
        # Build LangGraph state
        state = {
            "workspace_id": str(agent_run.workspace_id),
            "message_id": str(message.id),
            "contact_wa_id": contact_wa_id,
            "contact_name": (getattr(contact, "name", None) or getattr(contact, "profile_name", None)) if contact else None,
            "raw_text": processed_text if raw_text else ("" if message.modality in (Modality.IMAGE, Modality.DOCUMENT) else processed_text),
            "transcription": transcription if guard_result.is_valid and not guard_result.was_truncated else "",
            "image_analysis": message.image_analysis or "",
            "document_text": message.document_text or "",
            "input_modality": message.modality.value.lower() if message.modality else "text",
            "conversation_history": history_dicts
        }

    start_time = time.monotonic()
    
    try:
        workflow = get_workflow()
        result_state = await workflow.ainvoke(state)
        
        # Open a new session to update result
        async with factory() as db:
            result = await db.execute(select(AgentRun).where(AgentRun.id == run_uuid))
            agent_run = result.scalar_one_or_none()
            if agent_run:
                agent_run.status = AgentRunStatus.COMPLETED
                agent_run.completed_at = datetime.now()
                agent_run.intent_detected = result_state.get("intent")
                if result_state.get("confidence_score") is not None:
                    agent_run.confidence_score = float(result_state.get("confidence_score"))
                agent_run.escalation_required = result_state.get("escalation_required", False)
                agent_run.escalation_reason = result_state.get("escalation_reason")
                agent_run.prompt_tokens = result_state.get("prompt_tokens")
                agent_run.completion_tokens = result_state.get("completion_tokens")
                agent_run.model_latency_ms = result_state.get("model_latency_ms")
                agent_run.total_latency_ms = round((time.monotonic() - start_time) * 1000)
                await db.commit()
                logger.info("agent_run_completed", agent_run_id=agent_run_id, intent=agent_run.intent_detected)
                
    except Exception as e:
        logger.exception("agent_run_failed", agent_run_id=agent_run_id, error=str(e))
        async with factory() as db:
            result = await db.execute(select(AgentRun).where(AgentRun.id == run_uuid))
            agent_run = result.scalar_one_or_none()
            if agent_run:
                agent_run.status = AgentRunStatus.FAILED
                agent_run.completed_at = datetime.now()
                agent_run.error_message = str(e)
                agent_run.total_latency_ms = round((time.monotonic() - start_time) * 1000)
                await db.commit()


async def ingest_knowledge_source(ctx: dict[str, Any], source_id: str) -> None:
    """
    Ingest a knowledge source into the vector store.
    """
    logger.info("ingesting_knowledge_source", source_id=source_id)
    
    from whatsapp_agent.database.session import _get_session_factory
    from whatsapp_agent.database.models.knowledge import KnowledgeSource, KnowledgeSourceStatus, KnowledgeSourceType, DocumentChunk
    from whatsapp_agent.rag.chunking.text_splitter import RecursiveTextSplitter
    from whatsapp_agent.rag.embedding.sentence_transformers import SentenceTransformerEmbedding
    from sqlalchemy import select
    import uuid
    import hashlib
    from datetime import datetime

    factory = _get_session_factory()
    src_uuid = uuid.UUID(source_id)

    async with factory() as db:
        # 1. Load KnowledgeSource
        stmt = select(KnowledgeSource).where(KnowledgeSource.id == src_uuid)
        result = await db.execute(stmt)
        source = result.scalar_one_or_none()
        
        if not source:
            logger.error("knowledge_source_not_found", source_id=source_id)
            return

        source.status = KnowledgeSourceStatus.PROCESSING
        await db.commit()

        try:
            # 2. Extract text content
            text_content = ""
            uri = source.source_uri or ""
            if uri and os.path.isfile(uri):
                with open(uri, "rb") as f:
                    doc_bytes = f.read()
                from whatsapp_agent.documents.parser import extract_document_text
                text_content = await extract_document_text(doc_bytes, filename=uri)
            elif source.source_type == KnowledgeSourceType.TEXT:
                text_content = uri
            elif source.source_type == KnowledgeSourceType.WEBSITE:
                import httpx
                from bs4 import BeautifulSoup
                # Robust URL fetching with redirects and User-Agent
                async with httpx.AsyncClient(follow_redirects=True) as client:
                    resp = await client.get(
                        uri,
                        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
                    )
                    resp.raise_for_status()
                    # Strip HTML tags so the embeddings are clean
                    soup = BeautifulSoup(resp.text, "html.parser")
                    text_content = soup.get_text(separator="\n", strip=True)
            else:
                text_content = uri or source.title
            
            # 3. Chunk content
            splitter = RecursiveTextSplitter(chunk_size=512, chunk_overlap=64)
            chunks = splitter.split_text(text_content, metadata={"source": source.title})

            # 4. Generate embeddings and store
            embedder = SentenceTransformerEmbedding()
            
            for chunk_data in chunks:
                vector = await embedder.embed_text(chunk_data.content)
                content_hash = hashlib.sha256(chunk_data.content.encode('utf-8')).hexdigest()
                
                doc_chunk = DocumentChunk(
                    workspace_id=source.workspace_id,
                    source_id=source.id,
                    chunk_index=chunk_data.chunk_index,
                    content=chunk_data.content,
                    content_hash=content_hash,
                    metadata_json=chunk_data.metadata,
                    embedding=vector
                )
                db.add(doc_chunk)

            # 5. Update source status
            source.status = KnowledgeSourceStatus.ACTIVE
            source.document_count = 1
            source.chunk_count = len(chunks)
            source.processed_at = datetime.utcnow()
            source.content_hash = hashlib.sha256(text_content.encode('utf-8')).hexdigest()
            
            await db.commit()
            logger.info("knowledge_source_ingested", source_id=source_id, chunk_count=len(chunks))

        except Exception as e:
            logger.exception("knowledge_ingestion_failed", source_id=source_id, error=str(e))
            source.status = KnowledgeSourceStatus.FAILED
            source.processing_error = str(e)
            await db.commit()


async def sync_lead_to_crm(ctx: dict[str, Any], lead_id: str) -> None:
    """
    Sync a qualified lead to the configured CRM provider.
    """
    logger.info("syncing_lead_to_crm", lead_id=lead_id)
    
    from whatsapp_agent.database.session import _get_session_factory
    from whatsapp_agent.database.models.leads import Lead
    from whatsapp_agent.integrations.crm.factory import get_crm_provider
    from whatsapp_agent.integrations.crm.marketo import get_marketo_provider
    from sqlalchemy import select
    import uuid
    from datetime import datetime, timezone

    factory = _get_session_factory()
    lead_uuid = uuid.UUID(lead_id)
    crm = get_crm_provider()
    marketo = get_marketo_provider()

    async with factory() as db:
        stmt = select(Lead).where(Lead.id == lead_uuid)
        result = await db.execute(stmt)
        lead = result.scalar_one_or_none()
        
        if not lead:
            logger.error("lead_not_found_for_sync", lead_id=lead_id)
            return

        try:
            phone = lead.phone or "UnknownPhone"
            status_val = "Qualified" if str(getattr(lead, "status", "")).upper().endswith("QUALIFIED") else None
            
            # If lead already synced to CRM, automatically update it
            if lead.crm_contact_id:
                success = await crm.update_lead(
                    lead_id=lead.crm_contact_id,
                    name=lead.name,
                    client_name=lead.name,
                    email=lead.email,
                    phone=phone,
                    company=lead.company,
                    reasons_to_reach_us=lead.requirement,
                    requirement=lead.requirement,
                    lead_score=lead.lead_score,
                    status=status_val
                )
                if success:
                    lead.crm_synced_at = datetime.now(timezone.utc)
                    await db.commit()
                    logger.info("lead_updated_in_crm", lead_id=lead_id, crm_id=lead.crm_contact_id)
                else:
                    logger.warning("lead_update_in_crm_failed", lead_id=lead_id, crm_id=lead.crm_contact_id)
            else:
                # Sync new lead to primary CRM (Frappe/HubSpot/Mock)
                crm_id = await crm.create_lead(
                    phone=phone,
                    name=lead.name,
                    client_name=lead.name,
                    email=lead.email,
                    company=lead.company,
                    reasons_to_reach_us=lead.requirement,
                    requirement=lead.requirement,
                    lead_score=lead.lead_score,
                    status=status_val
                )
                
                if crm_id:
                    lead.crm_contact_id = crm_id
                    lead.crm_synced_at = datetime.now(timezone.utc)
                    await db.commit()
                    logger.info("lead_synced_to_crm", lead_id=lead_id, crm_id=crm_id)
                else:
                    logger.warning("lead_sync_failed_no_id", lead_id=lead_id)
                
            # SIMULTANEOUSLY Sync to Adobe Experience Cloud (Marketo Engage)
            # Pushes the behavioral lead score generated by the AI
            await marketo.push_lead(
                email=lead.email or "",
                first_name=lead.name or "",
                phone=phone,
                behavior_score=lead.lead_score or 0
            )
                
        except Exception as e:
            logger.exception("lead_sync_failed", lead_id=lead_id, error=str(e))

async def execute_outbound_campaign(ctx: dict[str, Any], phone_number: str, campaign_type: str, template_name: str, template_variables: dict, ai_context: str) -> None:
    """
    Execute a proactive outbound campaign via WhatsApp or Voice Call.
    """
    logger.info("executing_outbound_campaign", phone=phone_number, type=campaign_type)
    try:
        if campaign_type == "whatsapp_template":
            from whatsapp_agent.whatsapp.providers.base import SendTextRequest
            from whatsapp_agent.whatsapp.providers.factory import get_whatsapp_provider
            wa = get_whatsapp_provider()

            # Send standard WhatsApp text as proactive message
            # In a real setup, this would use a pre-approved WhatsApp Template
            message = f"Hello! {ai_context}"
            if template_name:
                message = f"[{template_name}] {message}"

            await wa.send_text_message(SendTextRequest(to=phone_number, body=message))
            logger.info("outbound_whatsapp_sent", phone=phone_number)
            
        elif campaign_type == "voice_call":
            from whatsapp_agent.config.settings import get_settings
            from twilio.rest import Client
            settings = get_settings()
            
            client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
            call = client.calls.create(
                url=f"{settings.public_server_url}/twilio/voice",
                to=phone_number,
                from_=settings.twilio_phone_number
            )
            logger.info("outbound_voice_call_initiated", phone=phone_number, call_sid=call.sid)
            
    except Exception as e:
        logger.exception("outbound_campaign_failed", phone=phone_number, error=str(e))


# ── Startup/Shutdown Hooks ─────────────────────────────────────────────────────

async def startup(ctx: dict[str, Any]) -> None:
    """
    Worker startup: initialize DB connection and shared resources.
    Called once when the worker process starts.
    """
    configure_logging(
        log_level=settings.log_level,
        log_format=settings.log_format,
    )
    logger.info(
        "arq_worker_starting",
        redis_url=str(settings.redis_url).replace(
            str(settings.redis_url).split("@")[0].split("//")[1], "***"
        ) if "@" in str(settings.redis_url) else str(settings.redis_url),
    )
    
    # ── LICENSE VALIDATION (ANTI-RESALE) ──
    from whatsapp_agent.core.license import validate_license_async
    await validate_license_async()

    from whatsapp_agent.database.engine import init_db
    await init_db()
    logger.info("arq_worker_db_initialized")
    
    from whatsapp_agent.tools.mcp_client import mcp_manager
    import sys
    import os
    # Connect MCP servers
    try:
        project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        # Make sure src is in python path
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{project_root}/src;{env.get('PYTHONPATH', '')}"

        await mcp_manager.connect_and_register(
            server_name="CRM_Server",
            command=sys.executable,
            args=["-m", "whatsapp_agent.mcp_servers.crm_server"],
            env=env
        )
        await mcp_manager.connect_and_register(
            server_name="Calendar_Server",
            command=sys.executable,
            args=["-m", "whatsapp_agent.mcp_servers.calendar_server"],
            env=env
        )
    except Exception as e:
        logger.error("failed_to_init_mcp_servers", error=str(e))

    # Pre-warm embedding model and PaddleOCR in background threads so first queries don't time out
    try:
        import asyncio
        from whatsapp_agent.rag.embedding.sentence_transformers import get_embedding_provider
        from whatsapp_agent.documents.ocr import _load_paddleocr
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, get_embedding_provider()._get_model)
        loop.run_in_executor(None, _load_paddleocr)
    except Exception as e:
        logger.warning("worker_model_warmup_skipped", error=str(e))


async def shutdown(ctx: dict[str, Any]) -> None:
    """
    Worker shutdown: close DB connections and clean up resources.
    Called once when the worker process stops.
    """
    logger.info("arq_worker_shutting_down")
    
    from whatsapp_agent.tools.mcp_client import mcp_manager
    for stack in mcp_manager._exit_stacks:
        try:
            await stack.aclose()
        except Exception:
            pass
            
    from whatsapp_agent.database.engine import close_db
    await close_db()
    logger.info("arq_worker_stopped")


# ── Worker Configuration ───────────────────────────────────────────────────────

class WorkerSettings:
    """
    ARQ worker configuration class.

    ARQ discovers this class by convention.
    Run with: python -m arq apps.worker.main.WorkerSettings
    """

    # All registered task functions
    functions = [
        process_whatsapp_webhook,
        process_voice_message,
        process_image_message,
        process_document_message,
        run_agent,
        ingest_knowledge_source,
        sync_lead_to_crm,
        execute_outbound_campaign,
    ]

    # Redis connection settings (ARQ uses its own connection pool)
    redis_settings = RedisSettings.from_dsn(str(settings.redis_url))

    # Worker capacity
    max_jobs = settings.worker_max_jobs
    job_timeout = settings.worker_job_timeout
    keep_result = 3600  # Keep job results in Redis for 1 hour
    poll_delay = 0.5  # Seconds between queue polls

    # Lifecycle hooks
    on_startup = startup
    on_shutdown = shutdown

    # Health check
    health_check_interval = settings.worker_health_check_interval
    health_check_key = "arq:health-check"


if __name__ == "__main__":
    """Allow running the worker directly: python -m apps.worker.main"""
    from arq import run_worker

    run_worker(WorkerSettings)  # type: ignore[arg-type]
