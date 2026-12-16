import uuid
from datetime import datetime
from typing import Optional, List, Dict, Any, TYPE_CHECKING
from sqlalchemy import String, Boolean, ForeignKey, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin, SoftDeleteMixin
from whatsapp_agent.database.models.users import WorkspaceRole

if TYPE_CHECKING:
    from whatsapp_agent.database.models.users import User


class Workspace(Base, UUIDPrimaryKeyMixin, TimestampMixin, SoftDeleteMixin):
    """Workspace model."""
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String, nullable=False)
    slug: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    plan: Mapped[str] = mapped_column(String, default="free")

    members: Mapped[List["WorkspaceMember"]] = relationship(back_populates="workspace", lazy="selectin")
    business_profile: Mapped[Optional["BusinessProfile"]] = relationship(back_populates="workspace", uselist=False, lazy="selectin")


class WorkspaceMember(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """WorkspaceMember model mapping users to workspaces."""
    __tablename__ = "workspace_members"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_user"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    role: Mapped[WorkspaceRole] = mapped_column(nullable=False)
    invited_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("users.id"), nullable=True)
    joined_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    workspace: Mapped["Workspace"] = relationship(back_populates="members", lazy="selectin")
    user: Mapped["User"] = relationship(back_populates="workspace_members", lazy="selectin", foreign_keys=[user_id])


class BusinessProfile(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """BusinessProfile model for a workspace."""
    __tablename__ = "business_profiles"

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), unique=True, nullable=False)
    business_name: Mapped[str] = mapped_column(String, nullable=False)
    business_description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ai_persona_name: Mapped[str] = mapped_column(String, default="AI Assistant")
    ai_persona_role: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ai_persona_tone: Mapped[str] = mapped_column(String, default="professional")
    ai_response_language: Mapped[str] = mapped_column(String, default="en")
    ai_max_response_length: Mapped[int] = mapped_column(default=500)
    ai_use_emoji: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_custom_instructions: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ai_restrictions: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    business_hours_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    escalation_keywords_json: Mapped[Optional[List[Any]]] = mapped_column(JSON, nullable=True)

    workspace: Mapped["Workspace"] = relationship(back_populates="business_profile", lazy="selectin")
