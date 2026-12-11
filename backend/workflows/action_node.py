import os
import re
import json
from datetime import date, datetime, timezone, timedelta
from groq import Groq
from tools.registry import registry
from services.google_auth import get_credentials

client = Groq(api_key=os.getenv("GROQ_API_KEY"))
FIXED_USER_ID = "lexi_user_main"

IST = timezone(timedelta(hours=5, minutes=30))

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

INTENT_PROMPT = """You are Lexi's action router. Extract the intent from the user message and return JSON.

GMAIL rules:
- READ emails: action = "read_inbox"
- COUNT unread: action = "unread_count"
- SEARCH specific sender/topic: action = "search"
- CHECK SPAM: action = "search_spam"
- SEND email now: action = "send_email"
- DRAFT/WRITE/COMPOSE email: action = "draft_email"
- "did I get email from X": action = "search", query = "from:X"

CALENDAR rules:
- "what's on my calendar today" / "today's schedule": action = "get_today"
- "what's this week" / "upcoming events": action = "get_week"
- "am I free tomorrow/friday/etc": action = "find_free_slots", date = the day mentioned
- "schedule/create/add a meeting/event": action = "create_event"
- "search calendar for X": action = "search_events"
- "upcoming meetings": action = "list_events"

DRIVE rules:
- "find/search my file/document/resume/notes": action = "search_files"
- "open/read/summarize a file": action = "get_file_content" (need file_id)
- "recent files": action = "list_recent"

For create_event extract:
- title: event name
- start: ISO 8601 datetime in IST (UTC+5:30), e.g. "2026-07-15T15:00:00+05:30"
- end: ISO 8601 datetime (default 1 hour after start)
- attendees: list of email addresses if mentioned
- Work out the date from the CURRENT DATE given at the top. The dates in the examples below are only format examples, never use them as the real date.

For send_email and draft_email extract:
- to: recipient email
- recipient_name: role or name
- context: exact user message
- tone: professional/casual/formal

For search_files extract:
- query: search term (e.g. "resume", "machine learning", "internship report")

Return ONLY valid JSON. No markdown. No explanation.

Examples:

User: "what's on my calendar today"
{"tool": "calendar", "action": "get_today", "params": {}}

User: "am I free tomorrow"
{"tool": "calendar", "action": "find_free_slots", "params": {"date": "tomorrow"}}

User: "am I free on Friday"
{"tool": "calendar", "action": "find_free_slots", "params": {"date": "friday"}}

User: "schedule a meeting called Team Sync on July 15 at 3pm"
{"tool": "calendar", "action": "create_event", "params": {"title": "Team Sync", "start": "2026-07-15T15:00:00+05:30", "end": "2026-07-15T16:00:00+05:30"}}

User: "what meetings do I have this week"
{"tool": "calendar", "action": "get_week", "params": {}}

User: "find my resume in drive"
{"tool": "drive", "action": "search_files", "params": {"query": "resume"}}

User: "search for my machine learning notes"
{"tool": "drive", "action": "search_files", "params": {"query": "machine learning"}}

User: "show my recent files"
{"tool": "drive", "action": "list_recent", "params": {"max_results": 10}}

User: "how many unread emails do I have"
{"tool": "gmail", "action": "unread_count", "params": {}}

User: "summarize my inbox"
{"tool": "gmail", "action": "read_inbox", "params": {"max_results": 10}}

User: "did I get an email from Myntra"
{"tool": "gmail", "action": "search", "params": {"query": "from:myntra.com", "max_results": 5}}

User: "send an email to john@example.com saying I will be late"
{"tool": "gmail", "action": "send_email", "params": {"to": "john@example.com", "recipient_name": "John", "context": "send an email to john@example.com saying I will be late", "tone": "casual"}}

User: "draft a professional email to my internship coordinator at coordinator@company.com saying I need leave tomorrow"
{"tool": "gmail", "action": "draft_email", "params": {"to": "coordinator@company.com", "recipient_name": "internship coordinator", "context": "draft a professional email to my internship coordinator at coordinator@company.com saying I need leave tomorrow", "tone": "professional"}}

User message: """

EMAIL_WRITER_PROMPT = """You are Lexi, writing a ready-to-send email on behalf of Lekshmi Prasad.

SENDER INFORMATION — use these exact values, never use placeholders:
- Sender full name: Lekshmi Prasad
- Sign off: Lekshmi
- Today's date: {today}

RECIPIENT:
- Role: {recipient_name}
- Email: {to}
- Tone: {tone}

USER REQUEST: {context}

ABSOLUTE RULES:
1. NEVER write anything in square brackets. Not in the greeting, body, subject or sign-off.
2. If you don't know the recipient's personal name, greet by role: "Dear Internship Coordinator,". Never invent a name and never write a name placeholder.
3. Sign as exactly "Lekshmi" only
4. Use {today} for dates, never [date]
5. Email must be 100% ready to send, with nothing left for the user to fill in

For professional/formal: "Warm regards,\\nLekshmi"
For casual: "- Lekshmi"

Return ONLY this JSON:
{{"subject": "subject here", "body": "complete email body here"}}"""

EMAIL_EDIT_PROMPT = """You are Lexi, editing an email draft on behalf of Lekshmi Prasad.

CURRENT DRAFT:
To: {to}
Subject: {subject}
Body:
{body}

EDIT REQUEST FROM LEKSHMI: {instruction}

RULES:
1. Change only what the edit request asks for. Keep everything else as it is.
2. NEVER write anything in square brackets.
3. Keep the sign-off as "Lekshmi".
4. If the request changes the recipient, put the new email address in "to". Otherwise keep the current "to".
5. The result must be 100% ready to send.

Return ONLY this JSON:
{{"to": "email address", "subject": "subject here", "body": "complete email body here"}}"""

SYNTHESIS_PROMPT = """You are Lexi, a warm intelligent personal AI assistant.

You just performed a real action for the user using their Google account.
Result from backend:

{result}

STRICT RULES:
- Use EXACT numbers from result — never estimate
- For calendar events — list them clearly with time and title (times are in IST)
- For "is free" — say clearly if they are free or busy and list what's there
- For created events — confirm the event name, date and time
- For drive files — list file names and offer to open/summarize
- For email search — summarize what was found
- Never show raw JSON
- No code blocks

Respond naturally and warmly."""


def _now_ist() -> datetime:
    return datetime.now(IST)


def _date_context() -> str:
    now = _now_ist()
    tomorrow = now + timedelta(days=1)
    return (
        f"CURRENT DATE AND TIME (India, IST): {now.strftime('%A, %B %d, %Y, %I:%M %p')}.\n"
        f"Tomorrow is {tomorrow.strftime('%A, %B %d, %Y')}.\n"
        "Work out relative dates like today, tomorrow, next Friday from this. "
        "All times are IST (+05:30).\n\n"
    )


def _clean_email_text(text: str, recipient_name: str = "") -> str:
    """Safety net: remove any [placeholder] the model leaves in an email."""
    if not isinstance(text, str):
        return text

    role = (recipient_name or "").strip()
    if role.lower() in ("", "recipient", "there"):
        role = ""

    # Greeting like "Dear [Coordinator's Name]," -> "Dear Internship Coordinator,"
    def fix_greeting(match):
        word = match.group(1).capitalize()
        if role and "@" not in role:
            return f"{word} {role.title()}"
        return "Hello"

    text = re.sub(r"(?im)^(dear|hi|hello)\s+\[[^\]]*\]", fix_greeting, text)

    # Remove any other bracketed placeholder that is left
    text = re.sub(r"[ \t]*\[[^\]]*\]", "", text)
    return text.strip()


def _draft_preview(to: str, subject: str, body: str) -> str:
    return f"To: {to}\nSubject: {subject}\n\n{body}"


async def run_pending_action(pending: dict, db) -> dict:
    """Runs the action Lexi was waiting for a yes on. Returns {success, response}."""
    if not pending or pending.get("type") != "send_draft":
        return {"success": False, "response": "I'm not sure what you want me to send. Could you ask again?"}

    creds = await get_credentials(FIXED_USER_ID, db)
    if not creds:
        return {
            "success": False,
            "response": "Your Google account isn't connected. Please click 'Connect Google' in the sidebar first.",
        }

    tool = registry.get_tool("gmail", creds)
    if not tool:
        return {"success": False, "response": "I don't have the Gmail tool available right now."}

    result = tool.run({"action": "send_draft", "draft_id": pending.get("draft_id")})
    print(f"Send draft result: {result}")

    if isinstance(result, dict) and result.get("success"):
        return {
            "success": True,
            "response": (
                f"Sent! Your email to {pending.get('to', '')} "
                f"with the subject \"{pending.get('subject', '')}\" is on its way."
            ),
        }

    err = result.get("error") if isinstance(result, dict) else "unknown error"
    return {
        "success": False,
        "response": f"I couldn't send it. The error was: {err}. The draft is still in your Gmail Drafts.",
    }


async def edit_pending_draft(pending: dict, instruction: str, db) -> dict:
    """Rewrites the pending draft following the user's instruction and updates it in Gmail.
    Returns {success, response, pending}."""
    if not pending or pending.get("type") != "send_draft":
        return {"success": False, "response": "I don't have a draft to edit right now.", "pending": None}

    creds = await get_credentials(FIXED_USER_ID, db)
    if not creds:
        return {
            "success": False,
            "response": "Your Google account isn't connected. Please click 'Connect Google' in the sidebar first.",
            "pending": None,
        }

    tool = registry.get_tool("gmail", creds)
    if not tool:
        return {"success": False, "response": "I don't have the Gmail tool available right now.", "pending": None}

    current_to = pending.get("to", "")
    current_subject = pending.get("subject", "")
    current_body = pending.get("body", "")

    edit_response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[{
            "role": "user",
            "content": EMAIL_EDIT_PROMPT.format(
                to=current_to,
                subject=current_subject,
                body=current_body,
                instruction=instruction,
            ),
        }],
        temperature=0.4,
        max_tokens=700,
    )
    raw = edit_response.choices[0].message.content.strip()
    print(f"Email edit output: {raw}")

    try:
        data = json.loads(raw.replace("```json", "").replace("```", "").strip())
    except json.JSONDecodeError:
        return {
            "success": False,
            "response": "I couldn't work out that edit. Could you say it another way? The draft is unchanged.",
            "pending": pending,
        }

    new_to = str(data.get("to") or current_to).strip()
    if not EMAIL_RE.match(new_to):
        new_to = current_to
    new_subject = _clean_email_text(data.get("subject") or current_subject)
    new_body = _clean_email_text(data.get("body") or current_body)

    result = tool.run({
        "action": "update_draft",
        "draft_id": pending.get("draft_id"),
        "to": new_to,
        "subject": new_subject,
        "body": new_body,
    })
    print(f"Update draft result: {result}")

    if not (isinstance(result, dict) and result.get("success")):
        err = result.get("error") if isinstance(result, dict) else "unknown error"
        return {
            "success": False,
            "response": f"I couldn't update the draft. The error was: {err}. The old version is still saved.",
            "pending": pending,
        }

    new_pending = {
        **pending,
        "draft_id": (result.get("data") or {}).get("draft_id", pending.get("draft_id")),
        "to": new_to,
        "subject": new_subject,
        "body": new_body,
    }
    reply = (
        "Updated! Here's the new version. It has NOT been sent yet:\n\n"
        f"{_draft_preview(new_to, new_subject, new_body)}\n\n"
        "Say \"send it\" to send it, \"cancel\" to leave it as a draft, or tell me what else to change."
    )
    return {"success": True, "response": reply, "pending": new_pending}


async def action_node(state: dict, db) -> dict:
    user_message = state.get("message", "")

    print(f"\n=== ACTION NODE CALLED ===")
    print(f"Message: {user_message}")

    # step 1 — route intent
    intent_response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[{"role": "user", "content": _date_context() + INTENT_PROMPT + user_message}],
        temperature=0,
        max_tokens=800,
    )

    raw = intent_response.choices[0].message.content.strip()
    print(f"Intent raw: {raw}")

    try:
        clean_raw = raw.replace("```json", "").replace("```", "").strip()
        intent = json.loads(clean_raw)
    except json.JSONDecodeError:
        return {
            **state,
            "response": "I understood you wanted me to do something, but I couldn't parse the details. Could you rephrase that?",
        }

    tool_name = intent.get("tool")
    action = intent.get("action")
    params = intent.get("params", {})

    print(f"Tool: {tool_name}, Action: {action}")

    # sending always needs a yes: a "send" request becomes a draft that waits for confirmation
    if action == "send_email":
        action = "draft_email"

    # step 2 — email writer for drafts
    if action == "draft_email" and "context" in params:
        recipient_name = params.get("recipient_name", "recipient")
        email_response = client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{
                "role": "user",
                "content": EMAIL_WRITER_PROMPT.format(
                    today=_now_ist().strftime("%B %d, %Y"),
                    recipient_name=recipient_name,
                    to=params.get("to", ""),
                    tone=params.get("tone", "professional"),
                    context=params.get("context", user_message),
                )
            }],
            temperature=0.5,
            max_tokens=600,
        )
        email_raw = email_response.choices[0].message.content.strip()
        print(f"Email writer output: {email_raw}")
        try:
            clean_email = email_raw.replace("```json", "").replace("```", "").strip()
            email_data = json.loads(clean_email)
            params["subject"] = _clean_email_text(email_data.get("subject", "Hello"), recipient_name)
            params["body"] = _clean_email_text(email_data.get("body", user_message), recipient_name)
        except json.JSONDecodeError:
            params["subject"] = "Message from Lexi"
            params["body"] = _clean_email_text(email_raw, recipient_name)

    params["action"] = action

    # step 3 — get credentials
    creds = await get_credentials(FIXED_USER_ID, db)
    if not creds:
        return {
            **state,
            "response": "You haven't connected your Google account yet. Please click 'Connect Google' in the sidebar first.",
        }

    # step 4 — run the tool
    tool = registry.get_tool(tool_name, creds)
    if not tool:
        return {
            **state,
            "response": f"I don't have a tool for '{tool_name}' yet.",
        }

    result = tool.run(params)
    print(f"Tool result: {result}")

    # drafts: show the real text and wait for a yes before anything is sent
    if action == "draft_email":
        pending = None
        if isinstance(result, dict) and result.get("success"):
            draft_id = (result.get("data") or {}).get("draft_id")
            if draft_id:
                pending = {
                    "type": "send_draft",
                    "draft_id": draft_id,
                    "to": params.get("to", ""),
                    "subject": params.get("subject", ""),
                    "body": params.get("body", ""),
                }
            reply = (
                "I've saved this as a draft in your Gmail. It has NOT been sent yet:\n\n"
                f"{_draft_preview(params.get('to', ''), params.get('subject', ''), params.get('body', ''))}\n\n"
                "Say \"send it\" to send it, \"cancel\" to leave it as a draft, "
                "or tell me what to change (for example \"make it shorter\")."
            )
        else:
            err = result.get("error") if isinstance(result, dict) else "unknown error"
            reply = f"I couldn't complete that email action. The error was: {err}"
        return {
            **state,
            "response": reply,
            "action_taken": bool(pending),
            "tool_used": tool_name,
            "action": action,
            "pending_action": pending,
        }

    # step 5 — synthesize response
    synthesis_response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[
            {
                "role": "system",
                "content": SYNTHESIS_PROMPT.format(result=json.dumps(result, indent=2)),
            },
            {"role": "user", "content": user_message},
        ],
        temperature=0.7,
        max_tokens=600,
    )

    natural_response = synthesis_response.choices[0].message.content.strip()

    return {
        **state,
        "response": natural_response,
        "action_taken": True,
        "tool_used": tool_name,
        "action": action,
    }