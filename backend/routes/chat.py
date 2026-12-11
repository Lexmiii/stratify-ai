import re
import traceback
import os
import json
from fastapi import APIRouter, Request
from pydantic import BaseModel
from typing import List, Optional
from workflows.strategy_flow import build_strategy_graph
from workflows.action_node import action_node, run_pending_action, edit_pending_draft
from tools.registry import setup_registry
from services.memory_service import (
    save_session, get_session, save_message_history,
    get_message_history, get_all_chat_meta, toggle_pin, delete_chat,
    save_pending_action, get_pending_action, clear_pending_action,
)

router = APIRouter()
setup_registry()

class ChatMessage(BaseModel):
    role: str
    content: str

class ChatRequest(BaseModel):
    message: str
    session_id: str = "default"
    history: Optional[List[ChatMessage]] = []
    mode: Optional[str] = "Default"

def normalize_response(result: dict) -> dict:
    direct_response = (
        result.get("direct_response") or
        result.get("roadmap", {}).get("recommendation") or
        result.get("analysis") or
        ""
    ).strip()

    if not direct_response:
        direct_response = "I had trouble generating a response. Please try again."

    return {
        "direct_response": direct_response,
        "subproblems": result.get("subproblems") or [],
        "roadmap": result.get("roadmap") or {},
        "analysis": result.get("analysis") or "",
        "sources": result.get("sources") or [],
        "used_search": result.get("used_search") or False,
    }

# ---------- confirmation detection ----------
CONFIRM_RE = re.compile(
    r"^(?:(?:yes|yeah|yep|yup|ok|okay|sure|please|alright)\s+)*"
    r"(?:send(?:\s+(?:it|that|this|the email|the mail|the draft|now|please))*"
    r"|go ahead(?:\s+and\s+send(?:\s+it)?)?|do it|confirm)"
    r"(?:\s+please)?$"
)
YES_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|alright|confirm|confirmed|go ahead|do it)(?:\s+please)?$"
)
CANCEL_RE = re.compile(
    r"^(?:no|nope|nah|no thanks|cancel|discard|stop|never ?mind|"
    r"(?:no\s+)?(?:dont|do not) send(?:\s+(?:it|that|this))?|"
    r"cancel(?:\s+(?:it|that|this|the email|the draft))?)$"
)

def detect_confirmation(message: str):
    """Returns 'confirm', 'cancel' or None. Only short, clear replies count."""
    text = re.sub(r"[^a-z0-9\s]", "", message.lower())
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text.split()) > 6:
        return None
    if CANCEL_RE.match(text):
        return "cancel"
    if CONFIRM_RE.match(text) or YES_RE.match(text):
        return "confirm"
    return None

# ---------- draft edit detection ----------
EDIT_WORDS_RE = re.compile(
    r"\b(shorter|longer|shorten|lengthen|formal|informal|casual|friendly|friendlier|polite|politer|"
    r"subject|rewrite|rephrase|change|edit|update|replace|remove|add|include|mention|"
    r"make it|make this|tone|simpler|detailed|concise|warmer|firmer|instead|recipient|"
    r"greeting|sign off|signoff|reword|fix|shorten)\b"
)
NEW_REQUEST_RE = re.compile(
    r"^(draft|write|compose|send|schedule|what|whats|did|how|find|search|show|check|am i|create|book)\b"
)

def looks_like_edit(message: str) -> bool:
    """True when a message sounds like a change request for the waiting draft."""
    text = message.lower().strip()
    if not text or len(text.split()) > 40:
        return False
    if NEW_REQUEST_RE.match(text):
        return False
    return bool(EDIT_WORDS_RE.search(text))

def classify_intent(message: str, history: list = []) -> str:
    msg = message.lower().strip()

    # follow-up detection for gmail context
    if history:
        recent = " ".join([
            m.content.lower() for m in history[-3:]
            if hasattr(m, 'content')
        ])
        if any(w in recent for w in ["email", "inbox", "mail", "spam"]):
            if any(ind in msg for ind in [
                "not them", "check again", "search again", "what about",
                "any from", "try again", "still nothing", "are you sure",
                "5 days ago", "last week", "yesterday",
            ]):
                return "gmail"

    # gmail
    gmail_patterns = [
        "email", "mail", "inbox", "spam", "draft", "sent", "unread",
        "did i get", "did i receive", "got an email", "received an email",
        "any email", "any mail", "check if", "see if i got",
        "from tryhackme", "from edx", "from myntra", "from google",
        "from amazon", "from linkedin", "from my professor",
        "from my team", "from my boss", "from my friend",
        "from my college", "from mgits", "from handshake",
        "send an email", "send email", "draft an email",
        "write an email", "compose an email", "shoot an email",
        "drop an email", "email to", "mail to",
        "hackable email", "hackathon email", "slot booking email",
        "assessment email", "course email", "internship email",
    ]

    # calendar
    calendar_patterns = [
        "calendar", "schedule", "meeting", "event", "appointment",
        "am i free", "am i available", "book a slot", "create event",
        "add to calendar", "reschedule", "cancel meeting",
        "what's on my", "what is on my", "today's events",
        "this week", "upcoming meetings", "upcoming events",
        "free tomorrow", "free today", "free on friday",
        "free on monday", "free on saturday", "free on sunday",
        "schedule a meeting", "set up a meeting", "create a meeting",
        "add an event", "block time",
    ]

    # drive
    drive_patterns = [
        "drive", "my file", "my document", "my resume", "my notes",
        "find file", "search file", "open file", "my pdf",
        "find my", "search for my", "look for my",
        "internship report", "project report", "ml notes",
        "machine learning notes", "recent files",
    ]

    for pattern in gmail_patterns:
        if pattern in msg:
            return "gmail"

    for pattern in calendar_patterns:
        if pattern in msg:
            return "calendar"

    for pattern in drive_patterns:
        if pattern in msg:
            return "drive"

    return "conversation"

def action_payload(request: ChatRequest, direct_response: str, **extra) -> dict:
    return {
        "session_id": request.session_id,
        "goal": request.message,
        "direct_response": direct_response,
        "subproblems": [],
        "roadmap": {"recommendation": direct_response},
        "analysis": "",
        "sources": [],
        "used_search": False,
        **extra,
    }

@router.post("/chat")
async def chat(request: ChatRequest, req: Request):
    try:
        db = req.app.state.db

        history_text = ""
        if request.history:
            history_text = "\n".join([
                f"{'User' if msg.role == 'user' else 'Lexi'}: {msg.content}"
                for msg in request.history[-4:]
            ])

        # --- confirmation layer: is Lexi waiting for a yes on something? ---
        pending = await get_pending_action(request.session_id)
        if pending:
            decision = detect_confirmation(request.message)

            if decision == "confirm":
                outcome = await run_pending_action(pending, db)
                if outcome["success"]:
                    await clear_pending_action(request.session_id)
                reply = outcome["response"]
                await save_session(request.session_id, request.message, {"recommendation": reply})
                await save_message_history(request.session_id, request.message, reply)
                return action_payload(
                    request, reply,
                    action_taken=outcome["success"], tool_used="gmail",
                )

            if decision == "cancel":
                await clear_pending_action(request.session_id)
                reply = "Okay, I won't send it. The draft is still in your Gmail Drafts if you want it later."
                await save_session(request.session_id, request.message, {"recommendation": reply})
                await save_message_history(request.session_id, request.message, reply)
                return action_payload(request, reply, action_taken=False, tool_used="")

            # edit request: update the same draft and keep waiting for a yes
            if looks_like_edit(request.message):
                outcome = await edit_pending_draft(pending, request.message, db)
                if outcome.get("pending"):
                    await save_pending_action(request.session_id, outcome["pending"])
                reply = outcome["response"]
                await save_session(request.session_id, request.message, {"recommendation": reply})
                await save_message_history(request.session_id, request.message, reply)
                return action_payload(
                    request, reply,
                    action_taken=outcome["success"], tool_used="gmail",
                    awaiting_confirmation=bool(outcome.get("pending")),
                )

            # anything else: forget the pending action so a later "yes" can't send an old email
            await clear_pending_action(request.session_id)

        # classify intent globally before any persona
        intent = classify_intent(request.message, request.history or [])

        print(f"\n=== CHAT REQUEST ===")
        print(f"Message: {request.message}")
        print(f"Intent: {intent}")
        print(f"Mode: {request.mode}")

        # tool intent — execute regardless of mode
        if intent in ("gmail", "calendar", "drive"):
            action_state = {
                "message": request.message,
                "history_context": history_text,
                "mode": request.mode or "Default",
                "intent_type": intent,
            }
            result = await action_node(action_state, db)
            direct_response = result.get("response", "I couldn't complete that action.")

            await save_session(request.session_id, request.message, {"recommendation": direct_response})
            await save_message_history(request.session_id, request.message, direct_response)

            # remember a draft that is waiting for "send it"
            new_pending = result.get("pending_action")
            if new_pending:
                await save_pending_action(request.session_id, new_pending)

            return action_payload(
                request, direct_response,
                action_taken=result.get("action_taken", False),
                tool_used=result.get("tool_used", ""),
                awaiting_confirmation=bool(new_pending),
            )

        # conversation — persona handles it
        graph = build_strategy_graph()
        initial_state = {
            "goal": request.message,
            "history_context": history_text,
            "mode": request.mode or "Default",
            "message_type": "",
            "subproblems": [],
            "timeframe": "",
            "analysis": "",
            "roadmap": {},
            "direct_response": "",
            "error": "",
            "research_notes": "",
            "sources": [],
            "used_search": False,
            "verification_required": False,
            "verified": True,
            "show_sources": False,
            "is_action": False,
            "db": None,
        }

        result = graph.invoke(initial_state)
        normalized = normalize_response(result)

        await save_session(
            request.session_id,
            request.message,
            normalized["roadmap"]
        )

        await save_message_history(
            request.session_id,
            request.message,
            normalized["direct_response"]
        )

        return {
            "session_id": request.session_id,
            "goal": request.message,
            **normalized
        }

    except Exception as e:
        traceback.print_exc()
        return {
            "session_id": request.session_id,
            "goal": request.message,
            "direct_response": "Something went wrong. Please try again!",
            "subproblems": [],
            "roadmap": {},
            "analysis": "",
            "sources": [],
            "used_search": False,
            "error": str(e),
        }

@router.get("/session/{session_id}")
async def get_history(session_id: str):
    return await get_session(session_id)

@router.get("/messages/{session_id}")
async def get_messages(session_id: str):
    return await get_message_history(session_id)

@router.get("/chats")
async def list_chats():
    return await get_all_chat_meta()

@router.post("/chats/{session_id}/pin")
async def pin_chat(session_id: str):
    return await toggle_pin(session_id)

@router.delete("/chats/{session_id}")
async def remove_chat(session_id: str):
    return await delete_chat(session_id)