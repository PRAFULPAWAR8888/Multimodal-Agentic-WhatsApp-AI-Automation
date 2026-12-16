import enum
import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import String, Boolean, ForeignKey, Float
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin


class AgentType(str, enum.Enum):
    SUPERVISOR = "SUPERVISOR"
    KNOWLEDGE = "KNOWLEDGE"
    SALES = "SALES"
    SUPPORT = "SUPPORT"
    LEAD = "LEAD"
    MEDIA = "MEDIA"
    VOICE = "VOICE"
    SCHEDULING = "SCHEDULING"
    CRM = "CRM"
    HUMAN_ESCALATION = "HUMAN_ESCALATION"


class AgentRunStatus(str, enum.Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ESCALATED = "ESCALATED"
    TIMED_OUT = "TIMED_OUT"


class AgentRun(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """AgentRun model."""
    __tablename__ = "agent_runs"

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_messages.id"), index=True, nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("whatsapp_conversations.id"), index=True, nullable=False)
    agent_type: Mapped[AgentType] = mapped_column(nullable=False)
    status: Mapped[AgentRunStatus] = mapped_column(default=AgentRunStatus.PENDING)
    input_modality: Mapped[str] = mapped_column(String, nullable=False)
    intent_detected: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    confidence_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    escalation_required: Mapped[bool] = mapped_column(Boolean, default=False)
    escalation_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    model_used: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(nullable=True)
    retrieval_latency_ms: Mapped[Optional[int]] = mapped_column(nullable=True)
    model_latency_ms: Mapped[Optional[int]] = mapped_column(nullable=True)
    total_latency_ms: Mapped[Optional[int]] = mapped_column(nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
