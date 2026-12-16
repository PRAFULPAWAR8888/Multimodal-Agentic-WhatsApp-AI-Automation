import enum
import uuid
from typing import Optional, Dict, Any
from sqlalchemy import String, Boolean, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin


class AuditEventType(str, enum.Enum):
    USER_LOGIN = "USER_LOGIN"
    USER_LOGOUT = "USER_LOGOUT"
    USER_REGISTERED = "USER_REGISTERED"
    WORKSPACE_CREATED = "WORKSPACE_CREATED"
    WORKSPACE_UPDATED = "WORKSPACE_UPDATED"
    CRM_CONTACT_CREATED = "CRM_CONTACT_CREATED"
    CRM_DEAL_CREATED = "CRM_DEAL_CREATED"
    CRM_TICKET_CREATED = "CRM_TICKET_CREATED"
    CALENDAR_EVENT_CREATED = "CALENDAR_EVENT_CREATED"
    HUMAN_ESCALATION = "HUMAN_ESCALATION"
    TOOL_EXECUTED = "TOOL_EXECUTED"
    TOOL_PERMISSION_DENIED = "TOOL_PERMISSION_DENIED"
    KNOWLEDGE_UPDATED = "KNOWLEDGE_UPDATED"
    AGENT_CONFIG_CHANGED = "AGENT_CONFIG_CHANGED"
    WEBHOOK_RECEIVED = "WEBHOOK_RECEIVED"
    WEBHOOK_VERIFIED = "WEBHOOK_VERIFIED"
    MEDIA_UPLOADED = "MEDIA_UPLOADED"
    MEDIA_VALIDATED = "MEDIA_VALIDATED"
    SECURITY_VIOLATION = "SECURITY_VIOLATION"


class AuditLog(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """AuditLog model."""
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_workspace_event_type", "workspace_id", "event_type"),
        Index("ix_audit_logs_workspace_created_at", "workspace_id", "created_at"),
    )

    workspace_id: Mapped[Optional[uuid.UUID]] = mapped_column(nullable=True)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(nullable=True)
    event_type: Mapped[AuditEventType] = mapped_column(nullable=False)
    resource_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    resource_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    agent_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    tool_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    risk_level: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    permission_granted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    context_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    result: Mapped[Optional[str]] = mapped_column(String, nullable=True)
