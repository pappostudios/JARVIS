"""Tool registry: which Python functions Gemini may call, plus the safety layer that holds
outward-facing actions (sending email, inviting people, deleting events) for the user's approval."""
from __future__ import annotations

import json
import traceback
from datetime import date, datetime
from typing import Any, Callable, Optional

from . import claude_agents as ca, config, db, google_services as g, pc_control as pc, projects as p, routines as rt, web


# ── time tool ─────────────────────────────────────────────────
def get_current_time() -> dict:
    """Get the current local date, time, weekday and time zone."""
    n = config.now()
    return {"now": n.isoformat(timespec="minutes"), "weekday": n.strftime("%A"), "timezone": config.tz_name()}


# ── confirmation layer ────────────────────────────────────────
class _TurnCounter:
    value = 0


turns = _TurnCounter()


def _needs_confirmation(name: str, args: dict) -> bool:
    if db.get_setting("require_confirmation").lower() != "true":
        return False
    if name in ("send_email", "reply_to_email", "delete_event", "delete_project"):
        return True
    if name == "create_event" and args.get("attendees"):
        return True
    if name == "update_event" and (args.get("add_attendees") or args.get("remove_attendees")):
        return True
    if name == "close_windows" and pc._norm(str(args.get("target", ""))) in pc.ALL_WORDS:
        return True  # closing everything at once: ask first
    return False


def _describe(name: str, a: dict) -> str:
    if name == "send_email":
        frm = ""
        if g._multi():
            try:
                frm = f" from {g._resolve(a.get('account'))}"
            except Exception:  # noqa: BLE001
                pass
        return f"Send email{frm} to {', '.join(a.get('to', []))} — “{a.get('subject', '')}”\n\n{a.get('body', '')}"
    if name == "reply_to_email":
        who = "everyone" if a.get("reply_all") else "the sender"
        return f"Reply to {who} (email {a.get('message_id')}):\n\n{a.get('body', '')}"
    if name == "create_event":
        att = ", ".join(a.get("attendees") or [])
        meet = " + Google Meet" if a.get("add_google_meet") else ""
        return f"Create “{a.get('title')}” at {a.get('start')}{meet} and invite {att}"
    if name == "update_event":
        return f"Update event {a.get('event_id')}: " + json.dumps({k: v for k, v in a.items() if k != "event_id"})
    if name == "delete_event":
        return f"Delete calendar event {a.get('event_id')}"
    if name == "delete_project":
        return f"Delete project “{a.get('project')}”"
    if name == "close_windows":
        return "Close ALL open windows on your PC (apps will still ask about unsaved work)"
    return f"{name}({json.dumps(a)})"


def _enrich_summary(name: str, a: dict, summary: str) -> str:
    """Add human context (event title / email subject) where cheap to fetch."""
    try:
        if name == "delete_event":
            email, raw = g._split(a["event_id"])
            ev = g._svc("calendar", "v3", email).events().get(calendarId="primary", eventId=raw).execute()
            st = ev.get("start", {})
            return f"Delete “{ev.get('summary', '(no title)')}” on {st.get('dateTime') or st.get('date')}"
        if name == "reply_to_email":
            m = g.read_email(a["message_id"])
            via = f" (from {g._split(a['message_id'])[0]})" if g._multi() else ""
            return f"Reply to {m['from']}{via} — “{m['subject']}”\n\n{a.get('body', '')}"
    except Exception:  # noqa: BLE001
        pass
    return summary


def confirm_action(action_id: int) -> dict:
    """Execute a pending action AFTER the user has explicitly approved it in this conversation
    (e.g. they said "yes, send it"). Never call this in the same turn the action was proposed.

    Args:
        action_id: The pending action id.
    """
    act = db.get_pending(int(action_id))
    if not act or act["status"] != "pending":
        return {"error": f"No pending action #{action_id}."}
    if turns.value <= act["created_turn"]:
        return {"error": "The user has not approved this yet. Read the draft to them and ask for confirmation."}
    return execute_pending(int(action_id))


def cancel_action(action_id: int) -> dict:
    """Cancel / discard a pending action the user does not want.

    Args:
        action_id: The pending action id.
    """
    db.set_pending_status(int(action_id), "cancelled")
    return {"cancelled": action_id}


def execute_pending(action_id: int) -> dict:
    act = db.get_pending(action_id)
    if not act or act["status"] != "pending":
        return {"error": f"No pending action #{action_id}."}
    fn = TOOLS[act["tool"]]
    try:
        result = fn(**act["args"])
        db.set_pending_status(action_id, "done", result)
        return {"done": True, "action_id": action_id, "result": result}
    except Exception as e:  # noqa: BLE001
        db.set_pending_status(action_id, "failed", str(e))
        return {"error": str(e)}


# ── registry ──────────────────────────────────────────────────
TOOL_FUNCS: list[Callable[..., Any]] = [
    get_current_time,
    # calendar
    g.list_events, g.create_event, g.update_event, g.delete_event, g.find_free_slots,
    # email
    g.list_emails, g.read_email, g.send_email, g.reply_to_email, g.create_draft,
    g.mark_emails_read, g.archive_emails,
    # projects & tasks
    p.list_projects, p.get_project, p.create_project, p.update_project, p.delete_project, p.log_progress,
    p.add_task, p.list_tasks, p.prioritized_tasks, p.update_task, p.complete_task, p.delete_task,
    # the internet
    web.web_search, web.read_webpage,
    # this computer
    pc.open_app, pc.open_website, pc.find_files, pc.open_file, pc.open_folder, pc.media_control,
    pc.list_windows, pc.minimize_windows, pc.close_windows, pc.maximize_window, pc.focus_window,
    # routines
    rt.create_routine, rt.list_routines, rt.delete_routine, rt.run_routine,
    # Claude coding agents
    *ca.GEMINI_TOOLS,
    # memory
    p.remember, p.list_memories, p.forget,
    # approvals
    confirm_action, cancel_action,
]
TOOLS: dict[str, Callable[..., Any]] = {f.__name__: f for f in TOOL_FUNCS}
AGENT_TOOL_NAMES = {f.__name__ for f in ca.GEMINI_TOOLS}


def agents_by_voice() -> bool:
    """Settings → AI → Claude agents → "Control agents by voice & chat". Off = Gemini never sees the agent tools."""
    return db.get_setting("agents_voice").lower() != "false"


def offered(names_or_decls: list) -> list:
    """Filter tool declarations down to the ones currently switched on."""
    if agents_by_voice():
        return names_or_decls
    return [d for d in names_or_decls if getattr(d, "name", d) not in AGENT_TOOL_NAMES]

# Friendly labels for the dashboard's live status line.
STATUS_LABELS = {
    "list_events": "Reading calendar", "create_event": "Scheduling", "update_event": "Updating calendar",
    "delete_event": "Updating calendar", "find_free_slots": "Checking availability",
    "list_emails": "Scanning inbox", "read_email": "Reading email", "send_email": "Composing email",
    "reply_to_email": "Composing reply", "create_draft": "Drafting email", "mark_emails_read": "Tidying inbox",
    "archive_emails": "Archiving", "remember": "Committing to memory",
    "web_search": "Searching the web", "read_webpage": "Reading web page",
    "list_windows": "Checking windows", "minimize_windows": "Minimising", "close_windows": "Closing windows",
    "maximize_window": "Maximising", "focus_window": "Switching window", "create_routine": "Saving routine",
    "run_routine": "Running routine", "list_routines": "Checking routines", "delete_routine": "Deleting routine",
    "open_app": "Opening app", "open_website": "Opening website", "find_files": "Searching files",
    "open_file": "Opening file", "open_folder": "Opening folder", "media_control": "Adjusting media",
    "list_projects": "Reviewing projects", "get_project": "Reviewing project", "create_project": "Creating project",
    "update_project": "Updating project", "log_progress": "Logging progress", "add_task": "Updating to-do list",
    "list_tasks": "Checking to-do list", "prioritized_tasks": "Prioritising", "update_task": "Updating to-do list", "complete_task": "Ticking it off",
    "confirm_action": "Executing", "get_current_time": "Checking the time",
    "agents_overview": "Checking on the agents", "assign_agent_work": "Dispatching agents",
    "manage_agent_run": "Checking the agent", "manage_agent_team": "Updating the agent team",
    "set_project_workspace": "Linking project folder", "answer_agent_approval": "Passing on your answer",
}


def _jsonable(x: Any) -> Any:
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def call_tool(name: str, args: Optional[dict], approved: bool = False) -> dict:
    """Run a tool requested by the model and always return a JSON-able dict.
    approved=True skips the approval gate (used for the user's own routines)."""
    args = dict(args or {})
    fn = TOOLS.get(name)
    if fn is None or (name in AGENT_TOOL_NAMES and not agents_by_voice()):
        return {"error": f"Unknown tool {name}"}
    try:
        if not approved and _needs_confirmation(name, args):
            summary = _enrich_summary(name, args, _describe(name, args))
            aid = db.add_pending(name, args, summary, turns.value)
            return {
                "status": "awaiting_user_approval",
                "action_id": aid,
                "instruction": "Nothing has been sent yet. Briefly tell the user what you prepared and ask them "
                               "to confirm (they can also press Approve on the dashboard). When they confirm in a "
                               "later message, call confirm_action with this action_id.",
            }
        result = fn(**args)
        return {"result": _jsonable(result)}
    except (g.GoogleNotConnected, pc.PCControlOff, ValueError) as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        return {"error": f"{type(e).__name__}: {e}"}
