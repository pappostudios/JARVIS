"""Claude agents: JARVIS supervises your projects by running Claude Code on your PC — on your own Claude
subscription (no Anthropic API key, no API billing).

How it fits together
  • Each JARVIS project can be linked to a folder on this PC (and/or a GitHub repo for cloud runs).
  • A *run* is one Claude Code job (`claude -p …`) working in that folder. By default the run is a *lead* agent that
    plans the work, delegates to specialist subagents from your *team*, picks a model for each piece, and can create
    new specialists or start parallel runs through the JARVIS bridge (agent_bridge.py).
  • Risky steps (shell commands, and file edits in "careful" mode) wait for your OK on the dashboard or by voice.
  • Cloud runs hand the task to a Claude Code cloud session (claude.ai/code) for the project's GitHub repo.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import config, db, events

RUNS_DIR = config.DATA_DIR / "agent_runs"
REPOS_DIR = config.DATA_DIR / "repos"
BRIDGE = Path(__file__).with_name("agent_bridge.py")
RUNS_DIR.mkdir(exist_ok=True)

MODELS = ("opus", "sonnet", "haiku", "fable")
TRUST_MODES = {  # our name → Claude Code permission mode
    "careful": "default",       # every edit and command waits for your OK
    "builder": "acceptEdits",   # edits inside the project folder are automatic; commands wait for your OK
    "autopilot": "auto",        # Claude's safety classifier approves routine actions; risky ones still ask you
}
ACTIVE = ("queued", "starting", "running")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_workspaces (
    project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    folder TEXT NOT NULL DEFAULT '',
    repo TEXT NOT NULL DEFAULT '',
    trust TEXT NOT NULL DEFAULT 'builder',
    notes TEXT NOT NULL DEFAULT '',
    allow_rules TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_profiles (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    prompt TEXT NOT NULL,
    tools TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT 'inherit',
    created_by TEXT NOT NULL DEFAULT 'you',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    parent_id INTEGER,
    resume_from INTEGER,
    agent TEXT NOT NULL DEFAULT 'supervisor',
    where_run TEXT NOT NULL DEFAULT 'local',
    task TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    session_id TEXT NOT NULL DEFAULT '',
    cloud_url TEXT NOT NULL DEFAULT '',
    activity TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    cost_usd REAL NOT NULL DEFAULT 0,
    turns INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'you',
    created_at TEXT,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    input TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    note TEXT NOT NULL DEFAULT '',
    announced INTEGER NOT NULL DEFAULT 0,
    seen_turn INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    message TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);
"""
with db.tx() as _c:
    _c.executescript(SCHEMA)

# ── the starter team ──────────────────────────────────────────
_REPORT = ("When you finish, reply with a short report: what you did, files touched, anything left open. "
           "Stay inside the project folder; never push, deploy, publish or delete data unless the brief says so.")
STARTER_TEAM = [
    ("planner", "Turns a goal into a concrete step-by-step plan, finds the relevant code and flags risks. Use first "
     "for anything bigger than a small fix.",
     "You are a senior tech lead. Read the relevant code and docs, then produce a numbered plan: steps, files to "
     "change, how to verify each step, risks and open questions. Do not edit files. " + _REPORT,
     "Read, Grep, Glob, WebSearch, WebFetch", "opus"),
    ("coder", "Implements features and fixes in the codebase, following its existing style and conventions.",
     "You are a careful senior software engineer. Make the smallest clean change that fully solves the brief, match "
     "the project's style, and run the relevant build/tests before reporting. " + _REPORT, "", "sonnet"),
    ("tester", "Runs builds and tests, reproduces bugs, writes missing tests and verifies fixes actually work.",
     "You are a QA engineer. Find how this project builds and tests, run it, reproduce the problem, and verify fixes "
     "with evidence (commands and output). Add focused tests where they are missing. " + _REPORT, "", "sonnet"),
    ("reviewer", "Reviews changes for bugs, security problems and missed edge cases. Reports findings; doesn't "
     "rewrite code.",
     "You are a meticulous code reviewer. Inspect the current changes (git diff) and the code around them. Report "
     "concrete problems ranked by severity with file:line and a suggested fix. Don't edit files. " + _REPORT,
     "Read, Grep, Glob, Bash", "sonnet"),
    ("researcher", "Looks things up fast: documentation, libraries, APIs, error messages, competitors.",
     "You are a research assistant. Find accurate, current information from official sources, quote the key facts "
     "and give links. Be brief. " + _REPORT, "Read, Grep, Glob, WebSearch, WebFetch", "haiku"),
    ("writer", "Writes and edits docs, READMEs, release notes, user guides and product copy.",
     "You are a clear, concise technical writer. Write for the intended reader, keep the project's tone, and prefer "
     "short sentences and concrete examples. " + _REPORT, "Read, Grep, Glob, Edit, Write", "sonnet"),
]


def _seed_team() -> None:
    marker = config.DATA_DIR / "agent_team.seeded"
    if marker.exists():
        return
    for name, desc, prompt, tools, model in STARTER_TEAM:
        db.execute("INSERT OR IGNORE INTO agent_profiles(name, description, prompt, tools, model, created_by, "
                   "created_at) VALUES(?,?,?,?,?,?,?)", (name, desc, prompt, tools, model, "built-in", db.now_iso()))
    marker.write_text("1")


_seed_team()


# ── helpers ───────────────────────────────────────────────────
def _setting_int(key: str, default: int) -> int:
    try:
        return max(0, int(float(db.get_setting(key) or default)))
    except ValueError:
        return default


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(name).lower()).strip("-")[:40]


def _norm_model(m: Optional[str], allow_inherit: bool = True) -> str:
    m = str(m or "").strip().lower()
    if m in MODELS or m.startswith("claude-"):
        return m
    return "inherit" if allow_inherit else ""


def _project(project: Any) -> dict:
    from . import projects as p

    return p._need_project(str(project))


def _run(run_id: int) -> dict:
    r = db.query_one("SELECT * FROM agent_runs WHERE id=?", (int(run_id),))
    if not r:
        raise ValueError(f"No agent run #{run_id}.")
    return r


def _publish_run(run_id: int) -> None:
    try:
        r = db.query_one("SELECT id, project_id, agent, status, activity, where_run, cloud_url FROM agent_runs "
                         "WHERE id=?", (run_id,))
        if r:
            events.publish({"type": "agent_run", **r})
    except Exception:  # noqa: BLE001
        pass


def _update(run_id: int, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE agent_runs SET {cols} WHERE id=?", (*fields.values(), run_id))
    _publish_run(run_id)


# ── Claude Code on this PC ────────────────────────────────────
def claude_path() -> Optional[str]:
    custom = (db.get_setting("claude_path") or "").strip().strip('"')
    if custom and Path(custom).expanduser().exists():
        return str(Path(custom).expanduser())
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    for c in (home / ".local/bin/claude.exe", home / ".local/bin/claude", home / "AppData/Roaming/npm/claude.cmd",
              home / ".claude/local/claude", Path("/usr/local/bin/claude")):
        if c.exists():
            return str(c)
    return None


def _cmd(path: str) -> list[str]:
    if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", path]
    return [path]


def _env() -> dict[str, str]:
    env = dict(os.environ)
    # Make sure Claude Code bills your Claude subscription, never an API key that happens to be set.
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _popen_flags() -> dict:
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW: no console flashing up
    return {"start_new_session": True}


def _python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


_status_cache: dict[str, Any] = {"t": 0.0, "v": None}


def claude_status(refresh: bool = False) -> dict:
    """Is Claude Code installed and signed in on this PC?"""
    if not refresh and _status_cache["v"] and time.time() - _status_cache["t"] < 120:
        return _status_cache["v"]
    path = claude_path()
    if not path:
        v = {"installed": False, "logged_in": False,
             "message": "Claude Code isn't installed on this PC yet (see Agents → Set up)."}
    else:
        v = {"installed": True, "path": path, "logged_in": False, "version": "", "account": "", "method": ""}
        try:
            out = subprocess.run(_cmd(path) + ["--version"], capture_output=True, text=True, timeout=30,
                                 env=_env(), **_popen_flags())
            v["version"] = (out.stdout or out.stderr).strip().splitlines()[0][:60] if (out.stdout or out.stderr) else ""
            out = subprocess.run(_cmd(path) + ["auth", "status"], capture_output=True, text=True, timeout=30,
                                 env=_env(), **_popen_flags())
            v["logged_in"] = out.returncode == 0
            try:
                info = json.loads(out.stdout or "{}")
                acc = info.get("account") if isinstance(info.get("account"), dict) else {}
                v["method"] = str(info.get("authMethod", ""))
                v["account"] = str(info.get("email") or acc.get("email") or "")
                v["plan"] = str(info.get("subscriptionType") or acc.get("subscriptionType") or "")
            except (json.JSONDecodeError, AttributeError):
                pass
            if not v["logged_in"]:
                v["message"] = "Claude Code is installed but not signed in. Open a terminal and run: claude auth login"
            elif v["method"] and "api" in v["method"].lower() and "claude" not in v["method"].lower():
                v["message"] = ("Claude Code is signed in with an API key, which bills the API. To use your Claude "
                                "subscription instead run: claude auth login")
            else:
                v["message"] = "Ready — agents run on your Claude subscription."
        except Exception as e:  # noqa: BLE001
            v["message"] = f"Couldn't run Claude Code: {e}"
    _status_cache.update(t=time.time(), v=v)
    return v


# ── workspaces (project ⇄ folder / repo) ──────────────────────
def _workspace(project_id: Optional[int]) -> dict:
    row = db.query_one("SELECT * FROM agent_workspaces WHERE project_id=?", (project_id,)) if project_id else None
    ws = row or {"project_id": project_id, "folder": "", "repo": "", "trust": "builder", "notes": "",
                 "allow_rules": "[]"}
    ws["allow_rules"] = json.loads(ws.get("allow_rules") or "[]") if isinstance(ws.get("allow_rules"), str) else \
        ws.get("allow_rules") or []
    return ws


def set_project_workspace(project: str, folder: str = "", repo: str = "", trust: str = "", notes: str = "") -> dict:
    """Link a project to where its Claude agents work. Only pass what changes.

    Args:
        project: Project name or id.
        folder: Folder on the user's PC with the project's files (e.g. C:\\Users\\me\\code\\shop). "none" to unlink.
        repo: GitHub repository for cloud runs, as owner/name or URL. "none" to unlink.
        trust: careful (every edit and command needs OK), builder (edits automatic, commands need OK — default)
            or autopilot (Claude's safety checker approves routine steps; risky ones still ask).
        notes: Standing instructions for every agent on this project (stack, rules, style).
    """
    pr = _project(project)
    ws = _workspace(pr["id"])
    if folder:
        if folder.strip().lower() == "none":
            ws["folder"] = ""
        else:
            f = Path(os.path.expandvars(folder.strip().strip('"'))).expanduser()
            if not f.is_dir():
                raise ValueError(f"The folder {f} doesn't exist on this PC.")
            ws["folder"] = str(f.resolve())
    if repo:
        r = repo.strip()
        if r.lower() == "none":
            ws["repo"] = ""
        else:
            m = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", r) or re.fullmatch(
                r"([\w.-]+)/([\w.-]+)", r)
            if not m:
                raise ValueError("Give the GitHub repo as owner/name or its github.com URL.")
            ws["repo"] = f"{m.group(1)}/{m.group(2)}"
    if trust:
        t = trust.strip().lower()
        if t not in TRUST_MODES:
            raise ValueError("trust must be careful, builder or autopilot.")
        ws["trust"] = t
    if notes:
        ws["notes"] = "" if notes.strip().lower() == "none" else notes.strip()
    db.execute(
        "INSERT INTO agent_workspaces(project_id, folder, repo, trust, notes, allow_rules, updated_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET folder=excluded.folder, repo=excluded.repo, "
        "trust=excluded.trust, notes=excluded.notes, updated_at=excluded.updated_at",
        (pr["id"], ws["folder"], ws["repo"], ws["trust"], ws["notes"], json.dumps(ws["allow_rules"]), db.now_iso()))
    return {"project": pr["name"], "folder": ws["folder"] or None, "repo": ws["repo"] or None, "trust": ws["trust"],
            "notes": ws["notes"]}


def workspaces() -> list[dict]:
    rows = db.query("SELECT p.id project_id, p.name, w.folder, w.repo, w.trust, w.notes, w.allow_rules "
                    "FROM projects p LEFT JOIN agent_workspaces w ON w.project_id = p.id "
                    "WHERE p.status != 'done' ORDER BY p.name")
    for r in rows:
        r["folder"], r["repo"], r["trust"] = r["folder"] or "", r["repo"] or "", r["trust"] or "builder"
        r["allow_rules"] = json.loads(r["allow_rules"] or "[]")
    return rows


def forget_allow_rule(project_id: int, index: int) -> None:
    ws = _workspace(project_id)
    rules = ws["allow_rules"]
    if 0 <= index < len(rules):
        rules.pop(index)
        db.execute("UPDATE agent_workspaces SET allow_rules=? WHERE project_id=?", (json.dumps(rules), project_id))


# ── the team ──────────────────────────────────────────────────
def list_team() -> list[dict]:
    return db.query("SELECT * FROM agent_profiles ORDER BY created_by='built-in' DESC, name")


def save_agent(name: str, description: str, instructions: str, tools: str = "", model: str = "",
               created_by: str = "you") -> dict:
    slug = _slug(name)
    if not slug or not description.strip() or not instructions.strip():
        raise ValueError("A specialist needs a name, a description (when to use it) and instructions.")
    if slug in ("supervisor", "lead", "general-purpose", "explore", "plan"):
        raise ValueError(f"'{slug}' is a reserved name.")
    tools = ", ".join(t.strip() for t in (tools or "").split(",") if t.strip())
    db.execute(
        "INSERT INTO agent_profiles(name, description, prompt, tools, model, created_by, created_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET description=excluded.description, "
        "prompt=excluded.prompt, tools=excluded.tools, model=excluded.model",
        (slug, description.strip(), instructions.strip(), tools, _norm_model(model), created_by, db.now_iso()))
    return db.query_one("SELECT * FROM agent_profiles WHERE name=?", (slug,)) or {}


def delete_agent(name: str) -> bool:
    return bool(db.execute("DELETE FROM agent_profiles WHERE name=?", (_slug(name),)))


def _agents_json() -> dict:
    out = {}
    for a in list_team():
        d: dict[str, Any] = {"description": a["description"], "prompt": a["prompt"]}
        if a["tools"]:
            d["tools"] = [t.strip() for t in a["tools"].split(",") if t.strip()]
        if a["model"] and a["model"] != "inherit":
            d["model"] = a["model"]
        out[a["name"]] = d
    return out


# ── prompts ───────────────────────────────────────────────────
def _context(run: dict, ws: dict) -> str:
    from . import projects as p

    s = db.get_settings()
    who = s.get("user_name") or "the user"
    lines = [f"You were dispatched by J.A.R.V.I.S., the personal assistant that supervises {who}'s projects."]
    if run.get("project_id"):
        try:
            pr = p.get_project(str(run["project_id"]))
            lines.append(f"Project: {pr['name']} — {pr.get('description') or 'no description'} "
                         f"(priority {pr['priority']}{', deadline ' + pr['deadline'] if pr.get('deadline') else ''}, "
                         f"{pr['progress_percent']}% of tasks done).")
            todo = [t for t in pr.get("tasks", []) if t["status"] != "done"][:15]
            if todo:
                lines.append("Open to-dos on this project:\n" + "\n".join(
                    f"- {t['title']}" + (f" (due {t['due_date']})" if t.get("due_date") else "") for t in todo))
            if pr.get("progress_log"):
                lines.append("Recent progress notes:\n" + "\n".join(
                    f"- {l['created_at'][:10]}: {l['note']}" for l in pr["progress_log"][:5]))
        except Exception:  # noqa: BLE001
            pass
    if ws.get("notes"):
        lines.append(f"Standing instructions from {who}: {ws['notes']}")
    if s.get("about_me"):
        lines.append(f"About {who}: {s['about_me']}")
    return "\n".join(lines)


def _lead_prompt(run: dict, ws: dict) -> str:
    s = db.get_settings()
    who = s.get("user_name") or "the user"
    team = "\n".join(f"- {a['name']} (default model {a['model']}): {a['description']}" for a in list_team()) or \
        "- (no specialists yet)"
    return f"""{_context(run, ws)}

YOUR ROLE: lead agent for this job. Plan the work, delegate focused pieces to specialist subagents with the Agent
tool, review what they return, fix gaps, and make sure the result really works before you finish.

Your team (subagents):
{team}

Choosing models: every piece of work runs on {who}'s Claude subscription, so pick the cheapest model that will do it
well — haiku for quick lookups and simple edits, sonnet for most coding and testing, opus for hard design, tricky
debugging and important reviews. You can override a specialist's default model when you delegate.

Growing the team: if the job needs expertise nobody on the team has, create a specialist with the jarvis create_agent
tool (it is saved for future work). For something needed right now, also brief a general-purpose subagent.
Parallel work: for big independent workstreams you may start separate runs with jarvis start_agent_run (at most
{_setting_int('agents_max_parallel', 3)} run at once; they share this folder, so split by files). Check them with
jarvis check_agent_run before you finish.

Keep {who} informed: jarvis log_progress for milestones, jarvis add_todo for things only a human can do (decisions,
logins, purchases), jarvis notify_user only for something urgent.

Rules: work only inside this project folder. Don't push to remotes, deploy, publish, spend money or delete data
unless the task explicitly asks. If a step is denied, don't look for a workaround — carry on without it or stop.
Finish with a short plain-English summary for {who} (it may be read aloud): what you did, what is left, and anything
they need to do."""


def _specialist_prompt(run: dict, ws: dict) -> str:
    who = db.get_setting("user_name") or "the user"
    return f"""{_context(run, ws)}

You were assigned this job directly as the '{run['agent']}' specialist. You can still use the jarvis tools:
log_progress for milestones, add_todo for things only a human can do, notify_user for urgent news.
Work only inside this project folder; don't push, deploy, publish or delete data unless the task says so. If a step
is denied, don't work around it. Finish with a short plain-English summary for {who}."""


# ── running agents ────────────────────────────────────────────
_procs: dict[int, subprocess.Popen] = {}
_stopping: set[int] = set()
_lock = threading.RLock()


def _pick_model(run: dict) -> str:
    m = _norm_model(run.get("model"), allow_inherit=False)
    if m:
        return m
    if run["agent"] == "supervisor":
        return _norm_model(db.get_setting("agents_lead_model"), allow_inherit=False) or "opus"
    prof = db.query_one("SELECT model FROM agent_profiles WHERE name=?", (run["agent"],))
    m = _norm_model(prof["model"] if prof else "", allow_inherit=False)
    return m or "sonnet"


def _fallback(model: str) -> str:
    return {"opus": "sonnet", "fable": "opus", "sonnet": "haiku", "haiku": "sonnet"}.get(model, "sonnet")


def assign(project: str, task: str, agent: str = "", model: str = "", where: str = "local",
           created_by: str = "you") -> dict:
    """Create a run (it starts immediately when a slot is free)."""
    task = (task or "").strip()
    if not task:
        raise ValueError("What should the agent do?")
    pr = _project(project)
    ws = _workspace(pr["id"])
    where = "cloud" if str(where).lower() in ("cloud", "web", "github", "remote") else "local"
    if where == "local" and not ws["folder"]:
        raise ValueError(f"Project '{pr['name']}' isn't linked to a folder on this PC yet. Link one first "
                         f"(set_project_workspace) — or run it in the cloud if it has a GitHub repo.")
    if where == "cloud" and not (ws["repo"] or (ws["folder"] and (Path(ws["folder"]) / ".git").exists())):
        raise ValueError(f"Project '{pr['name']}' needs a GitHub repo (or a git folder on this PC) for cloud runs.")
    agent = _slug(agent) if agent and _slug(agent) not in ("supervisor", "lead", "auto") else "supervisor"
    if agent != "supervisor" and not db.query_one("SELECT 1 FROM agent_profiles WHERE name=?", (agent,)):
        raise ValueError(f"No specialist called '{agent}'. Team: {', '.join(a['name'] for a in list_team())}")
    if where == "local":
        st = claude_status()
        if not st["installed"] or not st["logged_in"]:
            raise ValueError(st["message"])
    rid = db.execute(
        "INSERT INTO agent_runs(project_id, agent, where_run, task, model, status, created_by, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (pr["id"], agent, where, task, _norm_model(model, allow_inherit=False), "queued", created_by, db.now_iso()))
    _publish_run(rid)
    kick()
    return run_details(rid, log=False)


def follow_up(run_id: int, message: str) -> dict:
    """Send a follow-up instruction: continues the same Claude conversation (or messages the cloud session)."""
    r = _run(run_id)
    message = (message or "").strip()
    if not message:
        raise ValueError("Empty message.")
    if r["where_run"] == "cloud":
        return _cloud_message(r, message)
    if not r["session_id"]:
        raise ValueError("That run never started a Claude session; assign a new task instead.")
    rid = db.execute(
        "INSERT INTO agent_runs(project_id, parent_id, resume_from, agent, where_run, task, model, status, created_by, "
        "created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (r["project_id"], r["parent_id"], r["id"], r["agent"], "local", message, r["model"], "queued", "you",
         db.now_iso()))
    _publish_run(rid)
    kick()
    out = run_details(rid, log=False)
    if r["status"] in ACTIVE:
        out["note"] = f"Run #{r['id']} is still working; this follow-up starts as soon as it finishes."
    return out


def stop(run_id: int) -> dict:
    r = _run(run_id)
    with _lock:
        proc = _procs.get(r["id"])
        if proc and proc.poll() is None:
            _stopping.add(r["id"])
            _kill(proc)
        elif r["status"] in ("queued", "starting"):
            _update(r["id"], status="stopped", finished_at=db.now_iso(), activity="Cancelled before it started.")
    db.execute("UPDATE agent_approvals SET status='denied', note='run stopped', decided_at=? "
               "WHERE run_id=? AND status='pending'", (db.now_iso(), r["id"]))
    return {"stopped": r["id"]}


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                           **_popen_flags())
        else:
            import signal

            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def kick() -> None:
    """Start queued runs while there are free slots."""
    with _lock:
        busy = db.query_one("SELECT COUNT(*) n FROM agent_runs WHERE status IN ('starting','running') "
                            "AND where_run='local'")["n"]
        free = (_setting_int("agents_max_parallel", 3) or 1) - busy
        if free <= 0:
            return
        queued = db.query("SELECT * FROM agent_runs WHERE status='queued' ORDER BY id")
        for r in queued:
            if free <= 0:
                break
            if r["resume_from"]:
                src = db.query_one("SELECT status, session_id FROM agent_runs WHERE id=?", (r["resume_from"],))
                if src and src["status"] in ACTIVE:
                    continue  # wait until the conversation it continues has finished
            _update(r["id"], status="starting", started_at=db.now_iso(), activity="Starting…")
            free -= 1
            threading.Thread(target=_launch, args=(r["id"],), daemon=True, name=f"agent-run-{r['id']}").start()


def _launch(run_id: int) -> None:
    r = _run(run_id)
    try:
        if r["where_run"] == "cloud":
            _launch_cloud(r)
        else:
            _launch_local(r)
    except Exception as e:  # noqa: BLE001
        _update(run_id, status="failed", error=str(e)[:2000], finished_at=db.now_iso(), activity="Couldn't start.")
        _announce_done(run_id)
        kick()


def _launch_local(r: dict) -> None:
    path = claude_path()
    if not path:
        raise RuntimeError("Claude Code isn't installed on this PC.")
    ws = _workspace(r["project_id"])
    folder = ws["folder"]
    if not folder or not Path(folder).is_dir():
        raise RuntimeError(f"Project folder not found: {folder or '(not linked)'}")
    model = _pick_model(r)
    base = RUNS_DIR / str(r["id"])
    (base.with_suffix(".agents.json")).write_text(json.dumps(_agents_json(), ensure_ascii=False, indent=1),
                                                  encoding="utf-8")
    prompt = _lead_prompt(r, ws) if r["agent"] == "supervisor" else _specialist_prompt(r, ws)
    base.with_suffix(".prompt.md").write_text(prompt, encoding="utf-8")
    mcp = {"mcpServers": {"jarvis": {
        "type": "stdio", "command": _python(),
        "args": [str(BRIDGE), "--db", str(config.DB_PATH), "--run", str(r["id"]), "--project",
                 str(r["project_id"] or 0), "--timeout", str(_setting_int("agents_approval_timeout", 30) or 30),
                 "--max-parallel", str(_setting_int("agents_max_parallel", 3) or 1)]}}}
    base.with_suffix(".mcp.json").write_text(json.dumps(mcp), encoding="utf-8")

    allowed = ["mcp__jarvis"]
    for rule in ws["allow_rules"]:
        allowed.append(f"{rule['tool']}({rule['prefix']} *)" if rule.get("tool") in ("Bash", "PowerShell")
                       and rule.get("prefix") else rule.get("tool", ""))
    cmd = _cmd(path) + [
        "-p", "--output-format", "stream-json", "--verbose",
        "--model", model, "--fallback-model", _fallback(model),
        "--permission-mode", TRUST_MODES.get(ws["trust"], "acceptEdits"),
        "--permission-prompt-tool", "mcp__jarvis__approve",
        "--mcp-config", str(base.with_suffix(".mcp.json")),
        "--agents", str(base.with_suffix(".agents.json")),
        "--append-system-prompt-file", str(base.with_suffix(".prompt.md")),
        "--allowedTools", ",".join(a for a in allowed if a),
        "-n", f"JARVIS #{r['id']} {r['agent']}",
    ]
    if r["agent"] != "supervisor":
        cmd += ["--agent", r["agent"]]
    if r["resume_from"]:
        src = db.query_one("SELECT session_id FROM agent_runs WHERE id=?", (r["resume_from"],))
        if src and src["session_id"]:
            cmd += ["--resume", src["session_id"]]
    log = open(base.with_suffix(".jsonl"), "a", encoding="utf-8")
    log.write(json.dumps({"type": "jarvis", "text": f"Started {r['agent']} on {model} in {folder}",
                          "ts": db.now_iso()}) + "\n")
    proc = subprocess.Popen(cmd, cwd=folder, env=_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
                            **_popen_flags())
    with _lock:
        _procs[r["id"]] = proc
    _update(r["id"], status="running", model=model, activity=f"Working on {model}…")
    try:
        proc.stdin.write(r["task"])
        proc.stdin.close()
    except OSError:
        pass
    err_tail: list[str] = []

    def _drain_stderr() -> None:
        for l in proc.stderr:
            err_tail.append(l)
            del err_tail[:-40]

    threading.Thread(target=_drain_stderr, daemon=True).start()
    st = {"result": None, "session": ""}
    try:
        for line in proc.stdout:
            log.write(line if line.endswith("\n") else line + "\n")
            log.flush()
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            _on_event(r["id"], ev, st)
        proc.wait()
    finally:
        log.close()
        with _lock:
            _procs.pop(r["id"], None)
    res = st["result"] or {}
    text = str(res.get("result") or "").strip()
    fields: dict[str, Any] = {"finished_at": db.now_iso()}
    if res:
        fields.update(cost_usd=float(res.get("total_cost_usd") or 0), turns=int(res.get("num_turns") or 0))
    if r["id"] in _stopping:
        _stopping.discard(r["id"])
        fields.update(status="stopped", activity="Stopped by you.")
    elif res and not res.get("is_error") and res.get("subtype", "success") == "success":
        fields.update(status="done", summary=text[:8000], activity="Finished.")
    else:
        err = text or "".join(err_tail[-15:]).strip() or f"Claude Code exited with code {proc.returncode}"
        limited = re.search(r"usage limit|rate limit|limit reached|out of (extra )?usage", err, re.I)
        fields.update(status="limited" if limited else "failed", error=err[:3000], summary=text[:8000],
                      activity="Your Claude usage limit was reached — it can continue after the reset."
                      if limited else "Stopped with an error.")
    _update(r["id"], **fields)
    db.execute("UPDATE agent_approvals SET status='expired', decided_at=? WHERE run_id=? AND status='pending'",
               (db.now_iso(), r["id"]))
    _announce_done(r["id"])
    kick()


def _tool_text(name: str, inp: dict) -> str:
    inp = inp or {}
    if name in ("Bash", "PowerShell"):
        return f"Running: {str(inp.get('description') or inp.get('command', ''))[:120]}"
    if name in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        f = inp.get("file_path") or inp.get("notebook_path") or ""
        return f"{'Writing' if name == 'Write' else 'Editing'} {Path(str(f)).name}"
    if name in ("Read",):
        return f"Reading {Path(str(inp.get('file_path', ''))).name}"
    if name in ("Grep", "Glob"):
        return f"Searching for {str(inp.get('pattern', ''))[:60]}"
    if name in ("WebSearch",):
        return f"Searching the web: {str(inp.get('query', ''))[:80]}"
    if name in ("WebFetch",):
        return f"Reading {str(inp.get('url', ''))[:80]}"
    if name in ("Agent", "Task"):
        who = inp.get("subagent_type") or "a helper"
        return f"Delegated to {who}: {str(inp.get('description') or inp.get('prompt', ''))[:90]}"
    if name.startswith("mcp__jarvis__"):
        return {"create_agent": f"Creating a new specialist: {inp.get('name', '')}",
                "start_agent_run": "Starting a parallel run", "log_progress": "Logging progress",
                "add_todo": f"Adding a to-do for you: {str(inp.get('title', ''))[:60]}",
                "notify_user": "Sending you a message"}.get(name[13:], name[13:])
    if name in ("TodoWrite", "TaskCreate", "TaskUpdate"):
        return "Updating its plan"
    return f"Using {name}"


def _on_event(run_id: int, ev: dict, st: dict) -> None:
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
        sid = ev.get("session_id") or ""
        if sid and sid != st["session"]:
            st["session"] = sid
            _update(run_id, session_id=sid)
    elif t == "system" and ev.get("subtype") == "api_retry":
        why = "usage limit" if ev.get("error") == "rate_limit" else "Claude is busy"
        _update(run_id, activity=f"{why} — retrying (attempt {ev.get('attempt')})")
    elif t == "assistant":
        sub = bool(ev.get("parent_tool_use_id"))
        for b in (ev.get("message") or {}).get("content") or []:
            if b.get("type") == "tool_use":
                act = _tool_text(b.get("name", ""), b.get("input") or {})
                _update(run_id, activity=("↳ " if sub else "") + act[:200])
            elif b.get("type") == "text" and b.get("text", "").strip() and not sub:
                _update(run_id, activity="💬 " + b["text"].strip().replace("\n", " ")[:200])
    elif t == "result":
        st["result"] = ev


def _announce_done(run_id: int) -> None:
    r = db.query_one("SELECT r.*, p.name project FROM agent_runs r LEFT JOIN projects p ON p.id=r.project_id "
                     "WHERE r.id=?", (run_id,))
    if not r:
        return
    if r["project_id"] and r["status"] in ("done", "failed", "limited"):
        word = {"done": "finished", "failed": "failed", "limited": "paused (usage limit)"}[r["status"]]
        gist = (r["summary"] or r["error"] or "").strip().replace("\n", " ")
        db.execute("INSERT INTO progress_log(project_id, note, created_at) VALUES(?,?,?)",
                   (r["project_id"], f"🤖 {r['agent']} run #{r['id']} {word}: {gist[:400]}", db.now_iso()))
    events.publish({"type": "agent_done", "id": r["id"], "status": r["status"], "agent": r["agent"],
                    "project": r.get("project") or "", "summary": (r["summary"] or r["error"] or "")[:600]})


# ── cloud runs (Claude Code on the web, for GitHub repos) ─────
def _git(*args: str, cwd: Optional[str] = None, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          **_popen_flags())


def _cloud_checkout(ws: dict) -> str:
    if ws["folder"] and (Path(ws["folder"]) / ".git").exists():
        return ws["folder"]
    if not shutil.which("git"):
        raise RuntimeError("Git isn't installed on this PC (needed to start cloud runs for a repo).")
    REPOS_DIR.mkdir(exist_ok=True)
    dest = REPOS_DIR / ws["repo"].replace("/", "__")
    if (dest / ".git").exists():
        _git("pull", "--ff-only", cwd=str(dest))
    else:
        out = _git("clone", "--depth", "50", f"https://github.com/{ws['repo']}.git", str(dest))
        if out.returncode:
            raise RuntimeError(f"Couldn't clone {ws['repo']}: {out.stderr.strip()[:400]}")
    return str(dest)


def _launch_cloud(r: dict) -> None:
    path = claude_path()
    if not path:
        raise RuntimeError("Claude Code isn't installed on this PC (it starts the cloud session).")
    ws = _workspace(r["project_id"])
    cwd = _cloud_checkout(ws)
    task = r["task"]
    if ws.get("notes"):
        task += f"\n\nStanding instructions: {ws['notes']}"
    _update(r["id"], status="running", activity="Sending to a Claude cloud session…")
    out = subprocess.run(_cmd(path) + ["--cloud", task], cwd=cwd, env=_env(), capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=300, stdin=subprocess.DEVNULL, **_popen_flags())
    text = (out.stdout or "") + "\n" + (out.stderr or "")
    url = re.search(r"https://claude\.ai/code/[^\s\"')]+", text)
    sid = re.search(r"\b((?:session|cse)_[A-Za-z0-9]+)", text)
    (RUNS_DIR / f"{r['id']}.jsonl").write_text(json.dumps({"type": "jarvis", "text": text.strip()[:4000]}) + "\n",
                                                encoding="utf-8")
    if out.returncode == 0 and (url or sid):
        link = url.group(0) if url else f"https://claude.ai/code/{sid.group(1)}"
        _update(r["id"], status="cloud", cloud_url=link, session_id=sid.group(1) if sid else "",
                activity="Working in the cloud — open it on claude.ai or the Claude app.", finished_at=db.now_iso())
    else:
        raise RuntimeError(text.strip()[:1500] or f"claude --cloud exited with code {out.returncode}")
    _announce_done(r["id"])


def _cloud_message(r: dict, message: str) -> dict:
    path = claude_path()
    if not path or not r["session_id"]:
        raise ValueError("Can't reach that cloud session from here — open it on claude.ai instead.")
    out = subprocess.run(_cmd(path) + ["-p", message, "--cloud", r["session_id"], "--output-format", "json"],
                         env=_env(), capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                         **_popen_flags())
    try:
        res = json.loads(out.stdout or "{}")
    except json.JSONDecodeError:
        res = {}
    if not res.get("ok"):
        raise ValueError(res.get("error") or out.stderr.strip()[:400] or "Couldn't send the message.")
    return {"sent": True, "run_id": r["id"], "cloud_url": r["cloud_url"]}


# ── approvals ─────────────────────────────────────────────────
def pending_approvals() -> list[dict]:
    rows = db.query("SELECT a.*, r.agent, r.project_id, p.name project FROM agent_approvals a "
                    "JOIN agent_runs r ON r.id=a.run_id LEFT JOIN projects p ON p.id=r.project_id "
                    "WHERE a.status='pending' ORDER BY a.id")
    for a in rows:
        a.pop("input", None)
    return rows


def _rule_for(tool: str, inp: dict) -> dict:
    if tool in ("Bash", "PowerShell"):
        from .agent_bridge import command_prefix

        return {"tool": tool, "prefix": command_prefix(str(inp.get("command", "")))}
    return {"tool": tool, "prefix": ""}


def decide(approval_id: int, decision: str, note: str = "") -> dict:
    """decision: allow | always | deny."""
    a = db.query_one("SELECT a.*, r.project_id FROM agent_approvals a JOIN agent_runs r ON r.id=a.run_id "
                     "WHERE a.id=?", (int(approval_id),))
    if not a:
        raise ValueError(f"No agent approval #{approval_id}.")
    if a["status"] != "pending":
        return {"id": a["id"], "status": a["status"], "note": "Already answered."}
    decision = decision.lower().strip()
    rule = None
    if decision == "always" and a["project_id"]:
        rule = _rule_for(a["tool"], json.loads(a["input"] or "{}"))
        ws = _workspace(a["project_id"])
        if rule not in ws["allow_rules"]:
            ws["allow_rules"].append(rule)
        db.execute(
            "INSERT INTO agent_workspaces(project_id, allow_rules, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(project_id) DO UPDATE SET allow_rules=excluded.allow_rules, updated_at=excluded.updated_at",
            (a["project_id"], json.dumps(ws["allow_rules"]), db.now_iso()))
    status = "allowed" if decision in ("allow", "always", "yes", "approve") else "denied"
    db.execute("UPDATE agent_approvals SET status=?, note=?, decided_at=? WHERE id=? AND status='pending'",
               (status, note[:500], db.now_iso(), a["id"]))
    events.publish({"type": "agent_approval_done", "id": a["id"], "status": status})
    out = {"id": a["id"], "status": status}
    if rule:
        out["remembered"] = (f"'{rule['prefix']}' commands" if rule.get("prefix") else rule["tool"]) + \
            " are now allowed automatically on this project"
    return out


# ── background supervisor loop ────────────────────────────────
_started = False


def start_background() -> None:
    global _started
    if _started:
        return
    _started = True
    # Runs that were mid-flight when JARVIS last stopped can't be reattached.
    db.execute("UPDATE agent_runs SET status='stopped', activity='JARVIS restarted while this was running — "
               "send a follow-up to continue it.', finished_at=? WHERE status IN ('starting','running') "
               "AND where_run='local'", (db.now_iso(),))
    db.execute("UPDATE agent_approvals SET status='expired' WHERE status='pending'")
    threading.Thread(target=_loop, daemon=True, name="agents-supervisor").start()


def _loop() -> None:
    from . import tools

    while True:
        try:
            kick()
            for a in db.query("SELECT a.id, a.run_id, a.summary, r.agent FROM agent_approvals a JOIN agent_runs r "
                              "ON r.id=a.run_id WHERE a.status='pending' AND a.announced=0"):
                db.execute("UPDATE agent_approvals SET announced=1, seen_turn=? WHERE id=?",
                           (tools.turns.value, a["id"]))
                db.execute("UPDATE agent_runs SET activity=? WHERE id=?",
                           (f"⏸ Waiting for your OK: {a['summary'].splitlines()[0][:150]}", a["run_id"]))
                _publish_run(a["run_id"])
                events.publish({"type": "agent_approval", **a})
            for n in db.query("SELECT * FROM agent_notes WHERE delivered=0 ORDER BY id"):
                db.execute("UPDATE agent_notes SET delivered=1 WHERE id=?", (n["id"],))
                events.publish({"type": "agent_note", "run_id": n["run_id"], "message": n["message"]})
        except Exception:  # noqa: BLE001
            import traceback

            traceback.print_exc()
        time.sleep(1.5)


# ── views ─────────────────────────────────────────────────────
def run_details(run_id: int, log: bool = True) -> dict:
    r = db.query_one("SELECT r.*, p.name project FROM agent_runs r LEFT JOIN projects p ON p.id=r.project_id "
                     "WHERE r.id=?", (int(run_id),))
    if not r:
        raise ValueError(f"No agent run #{run_id}.")
    if log:
        r["log"] = read_log(r["id"])
        r["children"] = db.query("SELECT id, agent, status, activity FROM agent_runs WHERE parent_id=? ORDER BY id",
                                 (r["id"],))
    return r


def read_log(run_id: int, limit: int = 400) -> list[dict]:
    f = RUNS_DIR / f"{int(run_id)}.jsonl"
    if not f.exists():
        return []
    items: list[dict] = []
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = ev.get("type")
        if t == "jarvis":
            items.append({"k": "sys", "t": ev.get("text", "")})
        elif t == "system" and ev.get("subtype") == "init":
            items.append({"k": "sys", "t": f"Claude Code ready — model {ev.get('model', '?')}"})
        elif t == "assistant":
            sub = bool(ev.get("parent_tool_use_id"))
            for b in (ev.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    items.append({"k": "say", "t": b["text"].strip()[:3000], "sub": sub})
                elif b.get("type") == "tool_use":
                    items.append({"k": "tool", "t": _tool_text(b.get("name", ""), b.get("input") or {}), "sub": sub})
        elif t == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                    c = b.get("content")
                    txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    items.append({"k": "err", "t": txt.strip()[:400]})
        elif t == "result":
            txt = str(ev.get("result") or ev.get("subtype") or "")[:6000]
            if items and items[-1]["k"] == "say" and items[-1]["t"].strip() == txt.strip()[:3000].strip():
                items.pop()  # the final message is shown once, as the report
            items.append({"k": "done" if not ev.get("is_error") else "err", "t": txt})
    return items[-limit:]


def overview() -> dict:
    runs = db.query("SELECT r.id, r.project_id, p.name project, r.parent_id, r.agent, r.where_run, r.task, r.model, "
                    "r.status, r.activity, r.cloud_url, r.cost_usd, r.turns, r.created_by, r.created_at, "
                    "r.finished_at FROM agent_runs r LEFT JOIN projects p ON p.id=r.project_id "
                    "ORDER BY (r.status IN ('queued','starting','running')) DESC, r.id DESC LIMIT 40")
    return {"claude": claude_status(), "runs": runs, "approvals": pending_approvals(), "team": list_team(),
            "workspaces": workspaces(), "trust_modes": list(TRUST_MODES), "models": list(MODELS)}


def brief() -> str:
    """One line for JARVIS's system prompt (empty when nothing is happening)."""
    try:
        act = db.query("SELECT r.id, r.agent, r.status, p.name project FROM agent_runs r LEFT JOIN projects p "
                       "ON p.id=r.project_id WHERE r.status IN ('queued','starting','running') ORDER BY r.id")
        appr = pending_approvals()
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    if act:
        parts.append("Claude agent runs in progress: " + "; ".join(
            f"#{a['id']} {a['agent']} on {a['project'] or '?'} ({a['status']})" for a in act[:8]))
    if appr:
        parts.append("Agent steps waiting for the user's OK: " + "; ".join(
            f"approval {a['id']} (run #{a['run_id']}): {a['summary'].splitlines()[0][:120]}" for a in appr[:6]))
    return "\n".join(parts)


# ── tools for JARVIS (Gemini) ─────────────────────────────────
def agents_overview() -> dict:
    """Status of the Claude coding agents: whether Claude Code is ready, active and recent runs, steps waiting for
    the user's approval, the specialist team, and which projects are linked to a folder/repo."""
    o = overview()
    return {
        "claude_code": o["claude"].get("message"),
        "runs": [{k: r[k] for k in ("id", "project", "agent", "where_run", "status", "activity", "task")}
                 for r in o["runs"][:12]],
        "waiting_for_approval": [{"approval_id": a["id"], "run": a["run_id"], "step": a["summary"][:300]}
                                 for a in o["approvals"]],
        "team": [f"{a['name']} ({a['model']}): {a['description']}" for a in o["team"]],
        "projects": [{"project": w["name"], "folder": w["folder"] or None, "repo": w["repo"] or None,
                      "trust": w["trust"]} for w in o["workspaces"]],
    }


def assign_agent_work(project: str, task: str, agent: str = "", model: str = "", where: str = "pc") -> dict:
    """Put Claude coding agents to work on a project. By default a lead agent plans the job, delegates to the
    specialist team, picks models and reports back — leave agent and model empty unless the user names them.

    Args:
        project: Project name or id (it must be linked to a folder or GitHub repo — see set_project_workspace).
        task: A complete brief: the goal, constraints and what "done" means, in the user's words plus context.
        agent: Optional specialist name to do it alone (e.g. tester, researcher). Empty = lead agent with the team.
        model: Optional: haiku | sonnet | opus | fable. Empty = the lead decides.
        where: "pc" (default, works in the folder on the user's PC) or "cloud" (a Claude cloud session on the
            project's GitHub repo; keeps going when the PC is off).
    """
    r = assign(project, task, agent, model, "cloud" if where.lower() in ("cloud", "web", "github") else "local",
               created_by="jarvis")
    return {"run_id": r["id"], "status": r["status"], "agent": r["agent"], "where": r["where_run"],
            "note": "Started. The user can watch it in the Agents panel; risky steps will ask for their OK."}


def manage_agent_run(run_id: int, action: str, message: str = "") -> dict:
    """Check on, steer or stop a Claude agent run.

    Args:
        run_id: The run number.
        action: details (status, latest activity and final report) | message (send a follow-up instruction; it
            continues the same conversation) | stop.
        message: The follow-up instruction, for action=message.
    """
    a = action.lower().strip()
    if a == "stop":
        return stop(int(run_id))
    if a in ("message", "continue", "follow_up", "followup"):
        r = follow_up(int(run_id), message or "Continue where you left off.")
        return {k: r.get(k) for k in ("id", "status", "note", "sent", "cloud_url") if r.get(k) is not None}
    r = run_details(int(run_id), log=False)
    return {k: r[k] for k in ("id", "project", "agent", "where_run", "status", "activity", "task", "summary", "error",
                              "cloud_url", "turns") if r.get(k) not in (None, "")}


def manage_agent_team(action: str, name: str = "", description: str = "", instructions: str = "", tools: str = "",
                      model: str = "") -> dict:
    """List, create/update or delete specialist agents on the user's Claude agent team.

    Args:
        action: list | save | delete.
        name: Specialist name (kebab-case), for save/delete.
        description: When the lead should use this specialist, for save.
        instructions: Its system prompt — role, standards, how to report back — for save.
        tools: Optional comma list of Claude Code tools (e.g. "Read, Grep, Glob, WebSearch"); empty = all tools.
        model: haiku (cheap/simple) | sonnet (most work) | opus (hard problems) | inherit.
    """
    a = action.lower().strip()
    if a in ("save", "create", "update", "add"):
        p = save_agent(name, description, instructions, tools, model, created_by="jarvis")
        return {"saved": p.get("name"), "model": p.get("model")}
    if a in ("delete", "remove"):
        return {"deleted": delete_agent(name)}
    return {"team": [f"{t['name']} ({t['model']}): {t['description']}" for t in list_team()]}


def answer_agent_approval(approval_id: int, allow: bool, always: bool = False) -> dict:
    """Answer a Claude agent's request to run a risky step — ONLY after the user explicitly said yes or no to that
    specific step in a message after it appeared. Never decide on your own.

    Args:
        approval_id: The approval id.
        allow: True to let the agent do it, False to refuse.
        always: True if the user said to always allow this kind of step on this project.
    """
    from . import tools as t

    a = db.query_one("SELECT seen_turn, status FROM agent_approvals WHERE id=?", (int(approval_id),))
    if not a:
        return {"error": f"No approval #{approval_id}."}
    if allow and t.turns.value <= a["seen_turn"]:
        return {"error": "The user hasn't answered this yet. Read the step to them and ask."}
    return decide(int(approval_id), ("always" if always else "allow") if allow else "deny")


GEMINI_TOOLS = [agents_overview, assign_agent_work, manage_agent_run, manage_agent_team, set_project_workspace,
                answer_agent_approval]
