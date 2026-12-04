"""FastAPI server: REST + streaming chat API and the dashboard (desktop & Android PWA)."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, google_services as g, logsetup, projects, voice
from .agent import jarvis
from .tools import execute_pending

logsetup.setup()
app = FastAPI(title="J.A.R.V.I.S.", docs_url=None, redoc_url=None)


@app.on_event("startup")
async def _startup() -> None:
    import asyncio

    from . import events, wakeword

    events.bind_loop(asyncio.get_running_loop())
    wakeword.apply()  # resume "Hey JARVIS" listening if it was switched on
    from . import claude_agents

    claude_agents.start_background()  # supervise Claude agent runs (queue, approvals, notes)

# ── auth ──────────────────────────────────────────────────────
_SECRET_FILE = config.DATA_DIR / "secret.key"
if not _SECRET_FILE.exists():
    _SECRET_FILE.write_text(secrets.token_hex(32))
_SECRET = _SECRET_FILE.read_text().strip().encode()
# Local admin token: lets update.bat on this computer restart JARVIS without the access code.
_ADMIN_FILE = config.DATA_DIR / "admin.token"
if not _ADMIN_FILE.exists():
    _ADMIN_FILE.write_text(secrets.token_hex(24))
_ADMIN = _ADMIN_FILE.read_text().strip()
COOKIE = "jarvis_auth"
OPEN_PATHS = {"/api/login", "/api/session", "/api/health"}


def _token() -> str:
    return hmac.new(_SECRET, config.ACCESS_CODE.encode(), hashlib.sha256).hexdigest()


def _authed(request: Request | WebSocket) -> bool:
    if not config.ACCESS_CODE:
        return True
    if request.url.path == "/api/shutdown" and hmac.compare_digest(request.headers.get("x-admin-token", ""), _ADMIN):
        return True
    tok = request.cookies.get(COOKIE) or request.headers.get("x-jarvis-token", "")
    return hmac.compare_digest(tok, _token())


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in OPEN_PATHS and not _authed(request):
        return JSONResponse({"detail": "Access code required"}, status_code=401)
    resp = await call_next(request)
    # API: never cache. Dashboard files: always re-check with the server, so updates show up immediately.
    resp.headers["Cache-Control"] = "no-store" if path.startswith("/api/") else "no-cache"
    return resp


class LoginBody(BaseModel):
    code: str


_failed: dict[str, list[float]] = {}


@app.post("/api/login")
def login(body: LoginBody, request: Request):
    ip = request.client.host if request.client else "?"
    recent = [t for t in _failed.get(ip, []) if time.time() - t < 300]
    if len(recent) >= 8:
        raise HTTPException(429, "Too many attempts. Wait five minutes.")
    if not config.ACCESS_CODE or hmac.compare_digest(body.code.strip(), config.ACCESS_CODE):
        resp = JSONResponse({"ok": True})
        resp.set_cookie(COOKIE, _token(), max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
        return resp
    _failed[ip] = recent + [time.time()]
    raise HTTPException(401, "Incorrect access code")


@app.get("/api/session")
def session(request: Request):
    return {"authenticated": _authed(request), "auth_required": bool(config.ACCESS_CODE)}


@app.get("/api/health")
def health():
    return {"ok": True, "app": "jarvis", "version": _version(), "gemini_key": bool(config.GEMINI_API_KEY),
            "model": jarvis.model}


def _version() -> str:
    from . import version

    return version.current()


@app.post("/api/shutdown")
def shutdown():
    import threading

    import run_jarvis

    threading.Timer(0.5, run_jarvis.request_shutdown).start()
    return {"ok": True}


class OpenURLBody(BaseModel):
    url: str


@app.post("/api/open-url")
def open_url(body: OpenURLBody, request: Request):
    """Open a setup link in the desktop's normal browser (where the user is signed in to Google)."""
    import webbrowser
    from urllib.parse import urlparse

    host = request.client.host if request.client else ""
    u = urlparse(body.url)
    if host not in ("127.0.0.1", "::1", "localhost") or u.scheme != "https" or not (
        u.hostname or "").endswith(("google.com", "tailscale.com", "claude.ai", "claude.com", "git-scm.com", "github.com")):
        raise HTTPException(400, "Not allowed")
    webbrowser.open(body.url)
    return {"ok": True}


@app.get("/api/update/check")
def update_check():
    from . import updater

    try:
        return updater.check()
    except updater.UpdateError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Update check failed: {e}") from e


@app.post("/api/update/apply")
def update_apply():
    import run_jarvis

    from . import updater

    def restart():
        updater.restart_detached()
        run_jarvis.request_shutdown()

    return updater.apply_in_background(restart)


@app.get("/api/update/status")
def update_status():
    from . import updater

    return updater.state


@app.post("/api/diagnose/gemini")
def diagnose_gemini():
    from . import diagnose

    return diagnose.run()


@app.get("/api/usage")
def usage_summary(days: int = 14):
    from . import usage

    return usage.summary(max(1, min(days, 60)))


class ClientError(BaseModel):
    message: str
    page: str = ""


@app.post("/api/client-error")
def client_error(body: ClientError):
    import logging

    logging.getLogger("jarvis.dashboard").error("dashboard error: %s (%s)", body.message[:2000], body.page[:200])
    return {"ok": True}


@app.get("/api/logs")
def logs():
    return {"log": logsetup.tail(200), "path": str(logsetup.LOG_FILE)}


# ── chat ──────────────────────────────────────────────────────
class ChatBody(BaseModel):
    text: str


@app.post("/api/chat")
def chat(body: ChatBody):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Empty message")

    def stream():
        for event in jarvis.chat(text):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@app.get("/api/history")
def history():
    return db.recent_messages(60)


@app.post("/api/reset")
def reset():
    jarvis.reset()
    return {"ok": True}


# ── voice ─────────────────────────────────────────────────────
@app.post("/api/transcribe")
async def transcribe(audio: UploadFile = File(...)):
    import anyio

    data = await audio.read()
    if len(data) < 2000:
        return {"text": ""}
    mime = (audio.content_type or "audio/wav").split(";")[0]
    try:
        text = await anyio.to_thread.run_sync(voice.transcribe, data, mime)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Transcription failed: {e}") from e
    return {"text": text}


class TTSBody(BaseModel):
    text: str


@app.post("/api/tts")
async def tts(body: TTSBody):
    try:
        out = await voice.synthesize(body.text[:3000])
    except Exception as e:  # noqa: BLE001
        print("[voice] TTS failed:", e)
        return Response(status_code=204, headers={"X-TTS-Error": str(e)[:200].replace("\n", " ")})
    if out is None:
        return Response(status_code=204)
    audio, mime = out
    return Response(audio, media_type=mime)


# ── dashboard data ────────────────────────────────────────────
_overview_cache: dict[str, Any] = {"t": 0.0, "google": None}


def _google_overview() -> dict:
    out: dict[str, Any] = {"connected": False}
    try:
        today = config.now().date()
        out["events"] = g.list_events(start_date=today.isoformat(), end_date=today.isoformat(), max_results=20)
        from datetime import timedelta
        tmr = today + timedelta(days=1)
        out["tomorrow"] = g.list_events(start_date=tmr.isoformat(), end_date=tmr.isoformat(), max_results=10)
        out["emails"] = g.list_emails("in:inbox is:unread", max_results=8)
        out["unread_by_account"] = g.unread_by_account()
        out["unread"] = sum(out["unread_by_account"].values())
        out["accounts"] = g.accounts()
        out["connected"] = True
    except g.GoogleNotConnected as e:
        out["error"] = str(e)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


@app.get("/api/overview")
def overview(refresh: bool = False):
    if refresh or time.time() - _overview_cache["t"] > 45 or _overview_cache["google"] is None:
        _overview_cache["google"] = _google_overview()
        _overview_cache["t"] = time.time()
    n = config.now()
    return {
        "now": n.isoformat(),
        "timezone": config.tz_name(),
        "google": _overview_cache["google"],
        "projects": projects.list_projects(),
        "tasks": projects.list_tasks(limit=40),
        "done_today": len([t for t in projects.list_tasks(status="done", limit=200)
                           if (t.get("completed_at") or "").startswith(n.date().isoformat())]),
        "pending": db.list_pending(),
        "settings": db.get_settings(),
        "model": jarvis.model,
    }


@app.get("/api/inbox")
def inbox(account: str):
    """Unread inbox of one account (dashboard switch). Uses Gmail only — no Gemini."""
    try:
        email = g._resolve(account)
        return {"account": email, "emails": g.list_emails("in:inbox is:unread", max_results=10, account=email),
                "unread": g.unread_by_account().get(email, 0)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


# ── quick edits from the dashboard (no AI round-trip) ─────────
class TaskBody(BaseModel):
    title: str
    project: str | None = None
    due_date: str | None = None
    priority: str = "medium"


@app.post("/api/tasks")
def add_task(body: TaskBody):
    return projects.add_task(body.title, body.project or None, body.due_date or None, body.priority)


@app.post("/api/tasks/{task_id}/toggle")
def toggle_task(task_id: int):
    t = projects._task(task_id)
    return projects.update_task(task_id, status="todo" if t["status"] == "done" else "done")


@app.delete("/api/tasks/{task_id}")
def remove_task(task_id: int):
    return projects.delete_task(task_id)


class ProjectBody(BaseModel):
    name: str
    description: str = ""
    priority: str = "medium"
    deadline: str | None = None


@app.post("/api/projects")
def add_project(body: ProjectBody):
    return projects.create_project(body.name, body.description, body.priority, body.deadline or None)


@app.get("/api/projects/{project_id}")
def project_detail(project_id: int):
    return projects.get_project(str(project_id))


@app.post("/api/actions/{action_id}/approve")
def approve(action_id: int):
    r = execute_pending(action_id)
    _overview_cache["t"] = 0
    if r.get("error"):
        raise HTTPException(400, r["error"])
    db.log_message("jarvis", f"Done — {db.get_pending(action_id)['summary'].splitlines()[0]}")
    return r


@app.post("/api/actions/{action_id}/reject")
def reject(action_id: int):
    db.set_pending_status(action_id, "cancelled")
    return {"ok": True}


# ── settings & google ─────────────────────────────────────────
@app.get("/api/settings")
def get_settings():
    return {
        "settings": db.get_settings(),
        "gemini_voices": voice.GEMINI_VOICES,
        "edge_voices": voice.EDGE_BRITISH_VOICES,
        "model": jarvis.model,
        "memories": projects.list_memories(),
    }


@app.post("/api/settings")
def save_settings(values: dict[str, Any]):
    from . import wakeword

    if values.get("model") and values.get("model") != db.get_setting("model"):
        jarvis._cooldown.clear()  # a newly chosen model gets a fresh chance
    out = db.set_settings(values)
    if "wake_word" in values:
        wakeword.apply()
    return out


# ── Claude agents ─────────────────────────────────────────────
def _agents_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/agents")
def agents_overview(refresh: int = 0):
    from . import claude_agents as ca

    if refresh:
        ca.claude_status(refresh=True)
    return ca.overview()


class AgentRunBody(BaseModel):
    project: str
    task: str
    agent: str = ""
    model: str = ""
    where: str = "local"


@app.post("/api/agents/runs")
def agents_start(body: AgentRunBody):
    from . import claude_agents as ca

    return _agents_call(ca.assign, body.project, body.task, body.agent, body.model, body.where)


@app.get("/api/agents/runs/{run_id}")
def agents_run(run_id: int):
    from . import claude_agents as ca

    return _agents_call(ca.run_details, run_id)


class AgentMsgBody(BaseModel):
    text: str


@app.post("/api/agents/runs/{run_id}/message")
def agents_message(run_id: int, body: AgentMsgBody):
    from . import claude_agents as ca

    return _agents_call(ca.follow_up, run_id, body.text)


@app.post("/api/agents/runs/{run_id}/stop")
def agents_stop(run_id: int):
    from . import claude_agents as ca

    return _agents_call(ca.stop, run_id)


class AgentDecisionBody(BaseModel):
    decision: str  # allow | always | deny
    note: str = ""


@app.post("/api/agents/approvals/{approval_id}")
def agents_decide(approval_id: int, body: AgentDecisionBody):
    from . import claude_agents as ca

    return _agents_call(ca.decide, approval_id, body.decision, body.note)


class AgentProfileBody(BaseModel):
    name: str
    description: str
    instructions: str
    tools: str = ""
    model: str = ""


@app.post("/api/agents/team")
def agents_save(body: AgentProfileBody):
    from . import claude_agents as ca

    return _agents_call(ca.save_agent, body.name, body.description, body.instructions, body.tools, body.model)


@app.delete("/api/agents/team/{name}")
def agents_delete(name: str):
    from . import claude_agents as ca

    return {"deleted": ca.delete_agent(name)}


class WorkspaceBody(BaseModel):
    project: str
    folder: str = ""
    repo: str = ""
    trust: str = ""
    notes: str = ""


@app.post("/api/agents/workspace")
def agents_workspace(body: WorkspaceBody):
    from . import claude_agents as ca

    return _agents_call(ca.set_project_workspace, body.project, body.folder, body.repo, body.trust, body.notes)


@app.delete("/api/agents/workspace/{project_id}/rules/{index}")
def agents_forget_rule(project_id: int, index: int):
    from . import claude_agents as ca

    ca.forget_allow_rule(project_id, index)
    return {"ok": True}


@app.post("/api/agents/pick-folder")
def agents_pick_folder(request: Request):
    """Open a folder picker on the PC (desktop window only)."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(400, "The folder picker only works on the PC itself — type the path instead.")
    import queue
    import threading

    q: queue.Queue = queue.Queue()

    def pick() -> None:
        try:
            import tkinter
            from tkinter import filedialog

            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            q.put(filedialog.askdirectory(title="Choose the project folder for JARVIS's agents") or "")
            root.destroy()
        except Exception as e:  # noqa: BLE001
            q.put(RuntimeError(str(e)))

    threading.Thread(target=pick, daemon=True).start()
    try:
        res = q.get(timeout=600)
    except queue.Empty:
        raise HTTPException(408, "No folder chosen.")
    if isinstance(res, Exception):
        raise HTTPException(500, f"Folder picker unavailable: {res}")
    return {"folder": res.replace("/", "\\") if res and __import__("os").name == "nt" else res}


class RoutineBody(BaseModel):
    name: str
    triggers: list[str]
    actions: list[str]
    old_name: str = ""


@app.get("/api/routines")
def get_routines():
    from . import routines

    return {"routines": routines.all_routines(), "help": routines.ACTION_HELP}


@app.post("/api/routines")
def save_routine(body: RoutineBody):
    from . import routines

    try:
        return routines.create_routine(body.name, body.triggers, body.actions, body.old_name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/routines/{name}")
def remove_routine(name: str):
    from . import routines

    return routines.delete_routine(name)


@app.post("/api/routines/{name}/run")
def run_routine_now(name: str):
    from . import routines

    r = routines.find(name)
    if not r:
        raise HTTPException(404, "No such routine")
    return routines.run(r)


@app.get("/api/events")
async def server_events():
    from . import events

    return StreamingResponse(events.stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


@app.get("/api/wakeword")
def wakeword_status():
    from . import wakeword

    return wakeword.status()


@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: int):
    return projects.forget(memory_id)


@app.get("/api/models")
def models():
    try:
        avail = jarvis.available_models()
        order = jarvis.model_order()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Couldn't list Gemini models: {e}") from e
    import time as _t

    unavailable = {m: jarvis._why.get(m, "") for m, until in jarvis._cooldown.items() if until > _t.time()}
    return {"last_used": jarvis.last_model, "order": order, "available": avail, "unavailable": unavailable,
            "live_models": __import__("jarvis.live", fromlist=["live_models"]).live_models(),
            "live_setting": db.get_setting("live_model") or "auto",
            "setting": db.get_setting("model") or "auto", "strict": db.get_setting("model_strict") == "true"}


@app.get("/api/google/status")
def google_status():
    return g.google_status()


@app.post("/api/google/connect")
def google_connect():
    _overview_cache["t"] = 0
    if not config.GOOGLE_CLIENT_SECRET.exists():
        raise HTTPException(400, "Upload your Google credentials.json first (Settings → Google account).")
    return g.start_auth_in_background()


@app.post("/api/google/credentials")
async def google_credentials(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, "That file isn't valid JSON. Download the OAuth client JSON from Google Cloud again.") from e
    if "web" in data and "installed" not in data:
        raise HTTPException(400, "This is a 'Web application' client. In Google Cloud create an OAuth client of type "
                                 "'Desktop app' instead, and download that JSON.")
    inst = data.get("installed") or {}
    if not inst.get("client_id") or not inst.get("client_secret"):
        raise HTTPException(400, "This doesn't look like an OAuth client file. In Google Cloud → Credentials → "
                                 "OAuth 2.0 Client IDs, click the download icon next to your 'Desktop' client.")
    config.GOOGLE_CLIENT_SECRET.write_text(json.dumps(data))
    return {"ok": True}


@app.post("/api/google/cancel")
def google_cancel():
    g.cancel_auth()
    return {"ok": True}


class AccountBody(BaseModel):
    email: str | None = None
    label: str | None = None
    make_default: bool = False


@app.post("/api/google/disconnect")
def google_disconnect(body: AccountBody | None = None):
    g.disconnect(body.email if body else None)
    _overview_cache["t"] = 0
    return {"ok": True}


@app.post("/api/google/account")
def google_account(body: AccountBody):
    if not body.email:
        raise HTTPException(400, "email required")
    g.update_account(body.email, body.label, body.make_default)
    _overview_cache["t"] = 0
    return {"ok": True, "accounts": g.accounts()}


# ── live voice (phone-call mode) ──────────────────────────────
@app.websocket("/api/live")
async def live_call(ws: WebSocket):
    if not _authed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    from . import live

    await live.handle(ws)


# ── static dashboard ──────────────────────────────────────────
@app.get("/sw.js")
def service_worker():
    return FileResponse(config.WEB_DIR / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


app.mount("/", StaticFiles(directory=config.WEB_DIR, html=True), name="web")
