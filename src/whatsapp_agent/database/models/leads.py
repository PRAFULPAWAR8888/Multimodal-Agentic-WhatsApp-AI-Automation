import enum
import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import String, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column
from pydantic import BaseModel, Field

from whatsapp_agent.database.base import Base, UUIDPrimaryKeyMixin, TimestampMixin

class LeadExtractionSchema(BaseModel):
    customer_name: Optional[str] = Field(None, description="The full name of the customer, if provided.")
    company: Optional[str] = Field(None, description="The company the customer works for, if applicable.")
    email: Optional[str] = Field(None, description="The customer's email address.")
    budget: Optional[str] = Field(None, description="Any mentioned budget or price range.")
    requirement: Optional[str] = Field(None, description="A brief summary of what the customer is looking for.")
    qualification_score: int = Field(0, description="A score from 0 to 100 based on how qualified this lead is.")
    is_lead: bool = Field(False, description="True if this person exhibits buying intent and is a valid lead.")
    response_message: str = Field(description="A polite response to the user in their EXACT language and script (e.g. Hinglish, Marathi, Hindi).")


class LeadStatus(str, enum.Enum):
    NEW = "NEW"
    CONTACTED = "CONTACTED"
    QUALIFIED = "QUALIFIED"
    PROPOSAL_SENT = "PROPOSAL_SENT"
    NEGOTIATION = "NEGOTIATION"
    WON = "WON"
    LOST = "LOST"
    DISQUALIFIED = "DISQUALIFIED"


class LeadIntent(str, enum.Enum):
    PURCHASE = "PURCHASE"
    INQUIRY = "INQUIRY"
    SUPPORT = "SUPPORT"
    DEMO_REQUEST = "DEMO_REQUEST"
    PRICING = "PRICING"
    PARTNERSHIP = "PARTNERSHIP"
    OTHER = "OTHER"


class Lead(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Lead model."""
    __tablename__ = "leads"
    __table_args__ = (
        Index("ix_leads_workspace_status", "workspace_id", "status"),
        Index("ix_leads_workspace_score", "workspace_id", "lead_score"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), index=True, nullable=False)
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("whatsapp_conversations.id"), nullable=True)
    contact_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("whatsapp_contacts.id"), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    company: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    requirement: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    product_interest: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    budget: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    timeline: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    intent: Mapped[Optional[LeadIntent]] = mapped_column(nullable=True)
    lead_score: Mapped[Optional[int]] = mapped_column(nullable=True)
    status: Mapped[LeadStatus] = mapped_column(default=LeadStatus.NEW)
    crm_contact_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    crm_deal_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    crm_synced_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    qualified_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(String, nullable=True)
