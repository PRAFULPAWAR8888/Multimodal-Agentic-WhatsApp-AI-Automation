"""
Google Calendar Provider.
"""

from __future__ import annotations

import datetime
import os
from typing import Any
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from whatsapp_agent.config.settings import get_settings
from whatsapp_agent.integrations.calendar.base import CalendarProvider
from whatsapp_agent.observability.logging import get_logger

logger = get_logger(__name__)

# Scopes needed for Calendar API
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
TOKEN_FILE = "google_calendar_token.json"


class GoogleCalendarProvider(CalendarProvider):
    """Google Calendar API Integration."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.creds = self._get_credentials()

    def _get_credentials(self) -> Credentials | None:
        """Load credentials from local token file."""
        creds = None
        if os.path.exists(TOKEN_FILE):
            try:
                creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
            except Exception as e:
                logger.error("failed_to_load_google_token", error=str(e))
                return None

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                with open(TOKEN_FILE, "w") as token:
                    token.write(creds.to_json())
            except Exception as e:
                logger.error("failed_to_refresh_google_token", error=str(e))
                return None
        return creds

    def _ensure_credentials(self) -> Credentials | None:
        """Return valid credentials, reloading from disk if newly authorized."""
        if not self.creds or not self.creds.valid:
            self.creds = self._get_credentials()
        return self.creds

    def _parse_start_dt(self, date_str: str, time_str: str) -> datetime.datetime:
        cleaned_time = time_str.strip().upper()
        for fmt in ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %I %p", "%Y-%m-%d %H:%M"):
            try:
                return datetime.datetime.strptime(f"{date_str} {cleaned_time}", fmt)
            except ValueError:
                continue
        raise ValueError(f"Unsupported date/time format: {date_str} {time_str}")

    async def get_availability(self, date_str: str) -> list[str]:
        """Get available time slots for a specific date using Google Calendar events."""
        standard_slots = [
            "09:00 AM", "10:00 AM", "11:00 AM",
            "01:00 PM", "02:00 PM", "03:00 PM", "04:00 PM",
        ]
        creds = self._ensure_credentials()
        if not creds:
            logger.warning("google_calendar_not_authenticated")
            return []

        try:
            service: Any = build("calendar", "v3", credentials=creds)
            day = datetime.datetime.strptime(date_str, "%Y-%m-%d")
            time_min = day.strftime("%Y-%m-%dT00:00:00+05:30")
            time_max = day.strftime("%Y-%m-%dT23:59:59+05:30")

            events_result = service.events().list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            items = events_result.get("items", [])
            if not items:
                return standard_slots

            parsed_busy = []
            local_tz = ZoneInfo("Asia/Kolkata")
            for item in items:
                if item.get("transparency") == "transparent":
                    continue
                start_raw = item.get("start", {}).get("dateTime")
                end_raw = item.get("end", {}).get("dateTime")
                if not start_raw or not end_raw:
                    continue
                b_start_dt = datetime.datetime.fromisoformat(start_raw)
                b_end_dt = datetime.datetime.fromisoformat(end_raw)
                b_start = (b_start_dt.astimezone(local_tz) if b_start_dt.tzinfo else b_start_dt).replace(tzinfo=None)
                b_end = (b_end_dt.astimezone(local_tz) if b_end_dt.tzinfo else b_end_dt).replace(tzinfo=None)
                parsed_busy.append((b_start, b_end))

            available = []
            for slot in standard_slots:
                s_start = datetime.datetime.strptime(f"{date_str} {slot}", "%Y-%m-%d %I:%M %p")
                s_end = s_start + datetime.timedelta(hours=1)
                if not any(s_start < b_end and s_end > b_start for b_start, b_end in parsed_busy):
                    available.append(slot)
            return available
        except Exception as e:
            logger.error("get_availability_failed", error=str(e))
            return []

    async def book_appointment(
        self, date_str: str, time_str: str, name: str, phone: str, **kwargs: Any
    ) -> dict[str, Any]:
        """Book an appointment by creating an event with a Google Meet link."""
        creds = self._ensure_credentials()
        if not creds:
            logger.error("google_calendar_not_authenticated_cannot_book")
            return {"success": False, "error": "Google Calendar is not authenticated. Re-login via /api/v1/calendar/google/login."}

        try:
            service: Any = build("calendar", "v3", credentials=creds)

            start_dt = self._parse_start_dt(date_str, time_str)
            end_dt = start_dt + datetime.timedelta(hours=1)
            tz = "Asia/Kolkata"

            event = {
                "summary": f"Meeting with {name}",
                "description": f"Phone: {phone}\n{kwargs.get('notes', '')}",
                "start": {
                    "dateTime": start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "timeZone": tz,
                },
                "end": {
                    "dateTime": end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "timeZone": tz,
                },
                "conferenceData": {
                    "createRequest": {
                        "requestId": f"{phone}-{int(datetime.datetime.now().timestamp())}",
                        "conferenceSolutionKey": {"type": "hangoutsMeet"}
                    }
                }
            }

            event = service.events().insert(
                calendarId="primary",
                body=event,
                conferenceDataVersion=1
            ).execute()

            meet_link = event.get("hangoutLink")
            if not meet_link:
                entry_points = event.get("conferenceData", {}).get("entryPoints", [])
                for ep in entry_points:
                    if ep.get("entryPointType") == "video" or "meet.google.com" in ep.get("uri", ""):
                        meet_link = ep.get("uri")
                        break

            logger.info("appointment_booked", event_id=event.get("id"), link=event.get("htmlLink"), meet_link=meet_link)
            return {"success": True, "meet_link": meet_link or event.get("htmlLink")}
        except Exception as e:
            logger.error("book_appointment_failed", error=str(e))
            return {"success": False, "error": str(e)}
