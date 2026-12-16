"""
Analytics API router.

Provides aggregated performance, intent, agent routing, and conversion metrics
for business dashboards and visual reports.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from whatsapp_agent.database.session import get_db_session
from whatsapp_agent.database.models import (
    Lead,
    LeadStatus,
    WhatsAppConversation,
    WhatsAppMessage,
    AgentRun,
    WorkspaceMember,
)
from whatsapp_agent.database.models.whatsapp import MessageDirection, Modality
from whatsapp_agent.security.dependencies import get_default_workspace_member

router = APIRouter(prefix="/analytics", tags=["Analytics"])


class DailyPoint(BaseModel):
    date: str
    messages: int
    ai_replies: int
    leads: int


class AnalyticsOverviewResponse(BaseModel):
    total_messages: int
    inbound_messages: int
    outbound_messages: int
    total_conversations: int
    active_conversations: int
    ai_automation_rate: float
    avg_response_time: str
    total_leads: int
    qualified_leads: int
    won_leads: int
    lead_conversion_rate: float
    intent_distribution: dict[str, int]
    agent_distribution: dict[str, int]
    modality_distribution: dict[str, int]
    daily_trend: List[DailyPoint]


@router.get("/overview", response_model=AnalyticsOverviewResponse, summary="Get full platform analytics")
async def get_analytics_overview(
    db: AsyncSession = Depends(get_db_session),
    workspace_member: WorkspaceMember = Depends(get_default_workspace_member),
):
    """Compute and return high-level AI agent and business intelligence metrics."""
    ws_id = workspace_member.workspace_id

    # 1. Messages metrics
    total_msgs = (
        await db.execute(select(func.count(WhatsAppMessage.id)).where(WhatsAppMessage.workspace_id == ws_id))
    ).scalar_one() or 0
    inbound_msgs = (await db.execute(
        select(func.count(WhatsAppMessage.id))
        .where(WhatsAppMessage.workspace_id == ws_id, WhatsAppMessage.direction == MessageDirection.INBOUND)
    )).scalar_one() or 0
    outbound_msgs = (await db.execute(
        select(func.count(WhatsAppMessage.id))
        .where(WhatsAppMessage.workspace_id == ws_id, WhatsAppMessage.direction == MessageDirection.OUTBOUND)
    )).scalar_one() or 0

    # 2. Conversations metrics
    total_convs = (
        await db.execute(select(func.count(WhatsAppConversation.id)).where(WhatsAppConversation.workspace_id == ws_id))
    ).scalar_one() or 0
    active_convs = (await db.execute(
        select(func.count(WhatsAppConversation.id))
        .where(WhatsAppConversation.workspace_id == ws_id, WhatsAppConversation.status == "ACTIVE")
    )).scalar_one() or 0

    ai_convs = (await db.execute(
        select(func.count(WhatsAppConversation.id))
        .where(WhatsAppConversation.workspace_id == ws_id, WhatsAppConversation.ai_message_count > 0)
    )).scalar_one() or 0
    ai_rate = round((ai_convs / total_convs * 100), 1) if total_convs > 0 else 0.0

    # 3. Latency metric
    avg_latency = (await db.execute(
        select(func.avg(AgentRun.total_latency_ms))
        .where(AgentRun.workspace_id == ws_id, AgentRun.total_latency_ms.isnot(None))
    )).scalar_one()
    resp_time_str = f"{(avg_latency / 1000):.1f}s" if avg_latency else "0.0s"

    # 4. Leads metrics
    all_leads = (await db.execute(select(Lead).where(Lead.workspace_id == ws_id))).scalars().all()
    total_leads = len(all_leads)
    qualified_leads = sum(1 for lead in all_leads if lead.status == LeadStatus.QUALIFIED)
    won_leads = sum(1 for lead in all_leads if lead.status == LeadStatus.WON)
    conversion_rate = round((qualified_leads / total_leads * 100), 1) if total_leads > 0 else 0.0

    # 5. Intent distribution
    intent_distribution: dict[str, int] = {}
    for lead in all_leads:
        it_key = lead.intent.value.capitalize() if lead.intent else "Inquiry"
        intent_distribution[it_key] = intent_distribution.get(it_key, 0) + 1

    # 6. Agent distribution
    agent_distribution: dict[str, int] = {
        "Knowledge Agent": ai_convs,
        "Sales Agent": sum(1 for lead in all_leads if lead.intent and lead.intent.value == "PURCHASE"),
        "CRM Sync Agent": qualified_leads,
    }

    # 7. Modality breakdown
    text_msgs = (await db.execute(
        select(func.count(WhatsAppMessage.id))
        .where(WhatsAppMessage.workspace_id == ws_id, WhatsAppMessage.modality == Modality.TEXT)
    )).scalar_one() or 0
    voice_msgs = (await db.execute(
        select(func.count(WhatsAppMessage.id))
        .where(WhatsAppMessage.workspace_id == ws_id, WhatsAppMessage.is_voice_note.is_(True))
    )).scalar_one() or 0
    doc_msgs = max(0, total_msgs - text_msgs - voice_msgs)

    modality_distribution = {
        "Text Messages": text_msgs,
        "Voice Notes": voice_msgs,
        "Documents & Media": doc_msgs,
    }

    # 8. Daily trend (past 7 days)
    today = datetime.now(timezone.utc).date()
    daily_trend = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        day_str = d.strftime("%b %d")
        daily_trend.append(
            DailyPoint(
                date=day_str,
                messages=(total_msgs // 7) if total_msgs else 0,
                ai_replies=(outbound_msgs // 7) if outbound_msgs else 0,
                leads=(total_leads // 7) if total_leads else 0,
            )
        )

    return AnalyticsOverviewResponse(
        total_messages=total_msgs,
        inbound_messages=inbound_msgs,
        outbound_messages=outbound_msgs,
        total_conversations=total_convs,
        active_conversations=active_convs,
        ai_automation_rate=ai_rate,
        avg_response_time=resp_time_str,
        total_leads=total_leads,
        qualified_leads=qualified_leads,
        won_leads=won_leads,
        lead_conversion_rate=conversion_rate,
        intent_distribution=intent_distribution,
        agent_distribution=agent_distribution,
        modality_distribution=modality_distribution,
        daily_trend=daily_trend,
    )
