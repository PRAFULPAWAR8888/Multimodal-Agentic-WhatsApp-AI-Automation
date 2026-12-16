import enum
import uuid
from datetime import datetime
from typing import Optional, Dict, Any
from sqlalchemy import String, Boolean, ForeignKey, UniqueConstraint, JSON, Index, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin


class ConversationStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    HUMAN_ASSIGNED = "HUMAN_ASSIGNED"
    CLOSED = "CLOSED"
    ESCALATED = "ESCALATED"


class MessageType(str, enum.Enum):
    TEXT = "TEXT"
    IMAGE = "IMAGE"
    AUDIO = "AUDIO"
    VIDEO = "VIDEO"
    DOCUMENT = "DOCUMENT"
    STICKER = "STICKER"
    LOCATION = "LOCATION"
    REACTION = "REACTION"
    UNKNOWN = "UNKNOWN"


class MessageDirection(str, enum.Enum):
    INBOUND = "INBOUND"
    OUTBOUND = "OUTBOUND"


class MessageStatus(str, enum.Enum):
    RECEIVED = "RECEIVED"
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    READ = "READ"
    FAILED = "FAILED"


class Modality(str, enum.Enum):
    TEXT = "TEXT"
    VOICE = "VOICE"
    IMAGE = "IMAGE"
    DOCUMENT = "DOCUMENT"
    MIXED = "MIXED"


class WhatsAppAccount(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """WhatsAppAccount model."""
    __tablename__ = "whatsapp_accounts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "phone_number", name="uq_wa_account_workspace_phone"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    phone_number: Mapped[str] = mapped_column(String, nullable=False)
    phone_number_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    business_account_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    display_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    webhook_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    access_token_encrypted: Mapped[Optional[str]] = mapped_column(String, nullable=True)


class WhatsAppContact(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """WhatsAppContact model."""
    __tablename__ = "whatsapp_contacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "wa_id", name="uq_wa_contact_workspace_wa_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    wa_id: Mapped[str] = mapped_column(String, nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    phone_number: Mapped[str] = mapped_column(String, nullable=False)
    profile_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    language_detected: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    last_message_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    metadata_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)


class WhatsAppConversation(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """WhatsAppConversation model."""
    __tablename__ = "whatsapp_conversations"
    __table_args__ = (
        Index("ix_whatsapp_conversations_workspace_status", "workspace_id", "status"),
        Index("ix_whatsapp_conversations_workspace_contact", "workspace_id", "contact_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_accounts.id"), nullable=False)
    contact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_contacts.id"), nullable=False)
    status: Mapped[ConversationStatus] = mapped_column(default=ConversationStatus.ACTIVE)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    assigned_agent_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("users.id"), nullable=True)
    escalation_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_message_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    message_count: Mapped[int] = mapped_column(default=0)
    ai_message_count: Mapped[int] = mapped_column(default=0)
    human_message_count: Mapped[int] = mapped_column(default=0)


class WhatsAppMessage(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """WhatsAppMessage model."""
    __tablename__ = "whatsapp_messages"
    __table_args__ = (
        Index("ix_whatsapp_messages_workspace_conversation", "workspace_id", "conversation_id"),
        Index("ix_whatsapp_messages_workspace_timestamp", "workspace_id", "timestamp"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_conversations.id"), index=True, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_accounts.id"), nullable=False)
    contact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_contacts.id"), nullable=False)
    wamid: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    direction: Mapped[MessageDirection] = mapped_column(nullable=False)
    message_type: Mapped[MessageType] = mapped_column(nullable=False)
    modality: Mapped[Modality] = mapped_column(default=Modality.TEXT)
    body: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    media_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    media_url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    media_mime_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    media_filename: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    is_voice_note: Mapped[bool] = mapped_column(Boolean, default=False)
    transcription: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    image_analysis: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    document_text: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    language_detected: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[MessageStatus] = mapped_column(nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    processed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    agent_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(nullable=True) # Will point to agent_runs.id later
