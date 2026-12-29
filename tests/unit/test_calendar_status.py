from unittest.mock import MagicMock, patch

from httpx import AsyncClient

from whatsapp_agent.integrations.calendar.google import GoogleCalendarProvider
from whatsapp_agent.tools.definitions.calendar_tools import get_availability


async def test_get_availability_reports_expired_google_auth() -> None:
    """When Google Calendar credentials are expired/missing, get_availability returns clear auth error."""
    mock_google = MagicMock(spec=GoogleCalendarProvider)
    mock_google._ensure_credentials.return_value = None

    with patch("whatsapp_agent.tools.definitions.calendar_tools.get_calendar_provider", return_value=mock_google):
        res = await get_availability("2026-12-30")

    assert isinstance(res, dict)
    assert res["authenticated"] is False
    assert "re-authenticate" in res["error"].lower()


async def test_calendar_status_endpoint_reports_auth_state(client: AsyncClient) -> None:
    """GET /api/v1/calendar/google/status returns current provider and auth boolean."""
    resp = await client.get("/api/v1/calendar/google/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "calendar_provider" in data
    assert "authenticated" in data
    assert data["login_url"] == "/api/v1/calendar/google/login"
