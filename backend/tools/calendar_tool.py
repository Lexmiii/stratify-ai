from tools.base import BaseTool
from googleapiclient.discovery import build
from datetime import datetime, timezone, timedelta

# India Standard Time (fixed offset, no extra packages needed)
IST = timezone(timedelta(hours=5, minutes=30))

WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}


def _now_ist() -> datetime:
    return datetime.now(IST)


def _parse_dt(value):
    """Parse an ISO datetime; if it has no timezone, assume IST."""
    if not value:
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt


class CalendarTool(BaseTool):
    name = "calendar"
    description = "Read and manage Google Calendar events"

    def run(self, params: dict) -> dict:
        action = params.get("action")

        if action == "list_events":
            return self._list_events(params.get("max_results", 10))
        elif action == "get_today":
            return self._get_today()
        elif action == "get_week":
            return self._get_week()
        elif action == "find_free_slots":
            return self._find_free_slots(params.get("date", "tomorrow"))
        elif action == "create_event":
            return self._create_event(
                params.get("title", "New Event"),
                params.get("start"),
                params.get("end"),
                params.get("description", ""),
                params.get("attendees", []),
            )
        elif action == "search_events":
            return self._search_events(params.get("query", ""))
        else:
            return {"success": False, "data": None, "error": f"Unknown action: {action}"}

    def _get_service(self):
        return build("calendar", "v3", credentials=self.creds)

    def _format_events(self, items: list) -> list:
        formatted = []
        for e in items:
            start = e.get("start", {})
            end = e.get("end", {})
            formatted.append({
                "id": e.get("id"),
                "title": e.get("summary", "Untitled"),
                "start": start.get("dateTime", start.get("date", "")),
                "end": end.get("dateTime", end.get("date", "")),
                "location": e.get("location", ""),
                "description": e.get("description", ""),
                "attendees": [a.get("email") for a in e.get("attendees", [])],
            })
        return formatted

    def _list_events(self, max_results=10) -> dict:
        try:
            service = self._get_service()
            now = datetime.now(timezone.utc).isoformat()
            result = service.events().list(
                calendarId="primary",
                timeMin=now,
                maxResults=max_results,
                singleEvents=True,
                orderBy="startTime",
            ).execute()
            events = self._format_events(result.get("items", []))
            return {"success": True, "data": {"events": events, "count": len(events)}, "error": None}
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}

    def _get_today(self) -> dict:
        try:
            service = self._get_service()
            now = _now_ist()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=1)
            result = service.events().list(
                calendarId="primary",
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
            ).execute()
            events = self._format_events(result.get("items", []))
            return {
                "success": True,
                "data": {
                    "date": now.strftime("%A, %B %d %Y"),
                    "timezone": "IST",
                    "events": events,
                    "count": len(events),
                    "has_events": len(events) > 0,
                },
                "error": None,
            }
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}

    def _get_week(self) -> dict:
        try:
            service = self._get_service()
            now = _now_ist()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=7)
            result = service.events().list(
                calendarId="primary",
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
            ).execute()
            events = self._format_events(result.get("items", []))
            return {
                "success": True,
                "data": {
                    "period": "next 7 days",
                    "timezone": "IST",
                    "events": events,
                    "count": len(events),
                },
                "error": None,
            }
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}

    def _resolve_date(self, date_str: str) -> datetime:
        """Turn 'today', 'tomorrow', 'friday', or an ISO date into an IST datetime."""
        now = _now_ist()
        key = (date_str or "tomorrow").strip().lower()

        if key == "today":
            return now
        if key == "tomorrow":
            return now + timedelta(days=1)
        if key in ("day after tomorrow", "the day after tomorrow"):
            return now + timedelta(days=2)
        if key in WEEKDAYS:
            days_ahead = (WEEKDAYS[key] - now.weekday()) % 7 or 7
            return now + timedelta(days=days_ahead)
        try:
            parsed = datetime.fromisoformat(date_str)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=IST)
            return parsed.astimezone(IST)
        except Exception:
            return now + timedelta(days=1)

    def _find_free_slots(self, date_str="tomorrow") -> dict:
        try:
            service = self._get_service()
            target = self._resolve_date(date_str)

            # working hours 9:00 to 18:00 India time
            start = target.replace(hour=9, minute=0, second=0, microsecond=0)
            end = target.replace(hour=18, minute=0, second=0, microsecond=0)

            result = service.events().list(
                calendarId="primary",
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            events = self._format_events(result.get("items", []))

            return {
                "success": True,
                "data": {
                    "date": target.strftime("%A, %B %d %Y"),
                    "window": "9:00 AM to 6:00 PM IST",
                    "events": events,
                    "busy_count": len(events),
                    "is_completely_free": len(events) == 0,
                },
                "error": None,
            }
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}

    def _create_event(self, title, start, end, description="", attendees=None) -> dict:
        try:
            if not start:
                return {"success": False, "data": None, "error": "No start time was given for the event."}

            start_dt = _parse_dt(start)
            end_dt = _parse_dt(end) if end else start_dt + timedelta(hours=1)
            if end_dt <= start_dt:
                end_dt = start_dt + timedelta(hours=1)

            service = self._get_service()
            event = {
                "summary": title,
                "description": description,
                "start": {"dateTime": start_dt.isoformat(), "timeZone": "Asia/Kolkata"},
                "end": {"dateTime": end_dt.isoformat(), "timeZone": "Asia/Kolkata"},
            }
            if attendees:
                event["attendees"] = [{"email": a} for a in attendees]

            result = service.events().insert(
                calendarId="primary",
                body=event,
            ).execute()

            return {
                "success": True,
                "data": {
                    "event_id": result.get("id"),
                    "title": result.get("summary"),
                    "start": result.get("start", {}).get("dateTime"),
                    "end": result.get("end", {}).get("dateTime"),
                    "timezone": "IST",
                    "link": result.get("htmlLink"),
                },
                "error": None,
            }
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}

    def _search_events(self, query: str) -> dict:
        try:
            service = self._get_service()
            now = datetime.now(timezone.utc).isoformat()
            result = service.events().list(
                calendarId="primary",
                timeMin=now,
                maxResults=10,
                singleEvents=True,
                orderBy="startTime",
                q=query,
            ).execute()
            events = self._format_events(result.get("items", []))
            return {
                "success": True,
                "data": {"events": events, "count": len(events), "query": query},
                "error": None,
            }
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}