import uuid
from datetime import datetime, timezone

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from whatsapp_agent.database.models import Lead, WhatsAppAccount, WhatsAppContact, WhatsAppConversation, WhatsAppMessage
from whatsapp_agent.database.models.whatsapp import MessageDirection, MessageStatus, MessageType, Modality

pytestmark = pytest.mark.asyncio


async def test_delete_conversation_removes_messages_and_preserves_lead(client: AsyncClient, db: AsyncSession) -> None:
    """Deleting a conversation removes its messages while keeping leads intact."""
    email = f"del-chat-{uuid.uuid4().hex[:8]}@example.com"
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "full_name": "Chat Owner",
            "workspace_name": f"ChatWS-{uuid.uuid4().hex[:6]}",
        },
    )
    assert reg.status_code == status.HTTP_201_CREATED
    reg_data = reg.json()
    token = reg_data["access_token"]
    ws_id = uuid.UUID(reg_data["workspace"]["id"])

    account = WhatsAppAccount(workspace_id=ws_id, phone_number=f"+1555{uuid.uuid4().hex[:7]}", is_active=True)
    db.add(account)
    await db.flush()

    contact = WhatsAppContact(workspace_id=ws_id, wa_id="919999888777", phone_number="919999888777", profile_name="Test")
    db.add(contact)
    await db.flush()

    conv = WhatsAppConversation(workspace_id=ws_id, account_id=account.id, contact_id=contact.id, message_count=1)
    db.add(conv)
    await db.flush()

    msg = WhatsAppMessage(
        workspace_id=ws_id,
        conversation_id=conv.id,
        account_id=account.id,
        contact_id=contact.id,
        wamid=f"wamid-{uuid.uuid4()}",
        direction=MessageDirection.INBOUND,
        message_type=MessageType.TEXT,
        modality=Modality.TEXT,
        body="Hello",
        status=MessageStatus.RECEIVED,
        timestamp=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(msg)

    lead = Lead(workspace_id=ws_id, conversation_id=conv.id, contact_id=contact.id, phone="919999888777", name="Lead User")
    db.add(lead)
    await db.flush()
    conv_id = conv.id
    lead_id = lead.id

    resp = await client.delete(
        f"/api/v1/conversations/{conv_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == status.HTTP_200_OK
    assert resp.json()["status"] == "deleted"

    db.expire_all()
    assert (await db.execute(select(WhatsAppConversation).where(WhatsAppConversation.id == conv_id))).scalar_one_or_none() is None
    assert (await db.execute(select(WhatsAppMessage).where(WhatsAppMessage.conversation_id == conv_id))).scalar_one_or_none() is None
    kept_lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    assert kept_lead is not None
    assert kept_lead.conversation_id is None
