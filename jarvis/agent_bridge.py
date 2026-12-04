"""JARVIS ⇄ Claude Code bridge (a tiny MCP server over stdio).

Claude Code starts this script for every agent run JARVIS launches (see claude_agents.py). It gives the agent:
  • approve            – the permission prompt: risky steps wait here until you allow/deny them on the dashboard
  • create_agent       – the agent can add a new specialist to the team ("create his own agents by needs")
  • list_agents, start_agent_run, check_agent_run – supervise other agents / run work in parallel
  • log_progress, add_todo, notify_user – report back into JARVIS's projects, to-do list and dashboard

It talks to JARVIS only through the local SQLite database (no network, no keys), and uses only the standard
library so it starts instantly. It is deliberately standalone: don't import the jarvis package here.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime

PROTOCOL = "2025-06-18"
MODELS = {"opus", "sonnet", "haiku", "fable", "inherit"}
MULTI_WORD = {"git", "npm", "npx", "pnpm", "yarn", "pip", "pip3", "python", "python3", "py", "node", "cargo", "go",
              "dotnet", "docker", "gh", "uv", "poetry", "flutter", "dart", "gradle", "mvn", "make", "bun", "deno"}

args = None
_out_lock = threading.Lock()


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(args.db, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA busy_timeout = 8000")
    return c


def send(msg: dict) -> None:
    data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    with _out_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


# ── approvals ─────────────────────────────────────────────────
def command_prefix(command: str) -> str:
    words = command.strip().split()
    if not words:
        return ""
    first = words[0].lower()
    if first in MULTI_WORD and len(words) > 1 and not words[1].startswith("-"):
        return f"{words[0]} {words[1]}"
    return words[0]


def describe(tool: str, inp: dict) -> str:
    inp = inp or {}
    if tool in ("Bash", "PowerShell"):
        d = f" — {inp['description']}" if inp.get("description") else ""
        return f"Run a command{d}:\n{inp.get('command', '')}"
    if tool == "Write":
        return f"Create / overwrite the file {inp.get('file_path', '?')}"
    if tool in ("Edit", "MultiEdit"):
        return f"Edit the file {inp.get('file_path', '?')}"
    if tool == "NotebookEdit":
        return f"Edit the notebook {inp.get('notebook_path', '?')}"
    if tool == "WebFetch":
        return f"Open the web page {inp.get('url', '?')}"
    if tool == "WebSearch":
        return f"Search the web for “{inp.get('query', '')}”"
    text = json.dumps(inp, ensure_ascii=False)
    return f"Use {tool}: {text[:400]}"


def rule_matches(rule: dict, tool: str, inp: dict) -> bool:
    if rule.get("tool") != tool:
        return False
    prefix = (rule.get("prefix") or "").strip()
    if not prefix:
        return True
    cmd = str((inp or {}).get("command", "")).strip()
    # never auto-approve chained commands with a remembered prefix
    if any(op in cmd for op in ("&&", "||", ";", "|", "`", "$(", ">")):
        return False
    return cmd == prefix or cmd.startswith(prefix + " ")


def approve(a: dict) -> dict:
    tool = str(a.get("tool_name") or a.get("tool") or "?")
    inp = a.get("input") if isinstance(a.get("input"), dict) else {}
    with conn() as c:
        ws = c.execute("SELECT allow_rules FROM agent_workspaces WHERE project_id=?", (args.project,)).fetchone()
        rules = json.loads(ws["allow_rules"] or "[]") if ws else []
        if any(rule_matches(r, tool, inp) for r in rules):
            return {"behavior": "allow", "updatedInput": inp}
        cur = c.execute(
            "INSERT INTO agent_approvals(run_id, tool, input, summary, status, created_at) VALUES(?,?,?,?,?,?)",
            (args.run, tool, json.dumps(inp, ensure_ascii=False), describe(tool, inp), "pending", now()))
        aid = cur.lastrowid
    deadline = time.time() + max(1, args.timeout) * 60
    while time.time() < deadline:
        time.sleep(1)
        with conn() as c:
            row = c.execute("SELECT status, note FROM agent_approvals WHERE id=?", (aid,)).fetchone()
        if row is None or row["status"] == "denied":
            note = (row["note"] if row else "") or ""
            return {"behavior": "deny", "message": "The user declined this step." + (f" They said: {note}." if note else "")
                    + " Don't try to work around it; continue without it or stop and explain in your summary."}
        if row["status"] == "allowed":
            return {"behavior": "allow", "updatedInput": inp}
    with conn() as c:
        c.execute("UPDATE agent_approvals SET status='expired', decided_at=? WHERE id=? AND status='pending'",
                  (now(), aid))
    return {"behavior": "deny", "message": f"Nobody answered this approval within {args.timeout} minutes. Skip this "
            "step (or find a way that needs no approval) and list it in your final summary as waiting for the user."}


# ── team & supervision ────────────────────────────────────────
def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(name).lower()).strip("-")[:40]


def norm_model(m: str) -> str:
    m = str(m or "").strip().lower()
    return m if m in MODELS or m.startswith("claude-") else "inherit"


def create_agent(a: dict) -> str:
    name = slug(a.get("name", ""))
    desc, prompt = str(a.get("description", "")).strip(), str(a.get("instructions", "")).strip()
    if not name or not desc or not prompt:
        return "Need name, description and instructions."
    if name in ("supervisor", "lead", "general-purpose", "explore", "plan"):
        return f"'{name}' is reserved; pick another name."
    tools = ", ".join(t.strip() for t in str(a.get("tools", "")).split(",") if t.strip())
    with conn() as c:
        c.execute(
            "INSERT INTO agent_profiles(name, description, prompt, tools, model, created_by, created_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET description=excluded.description, "
            "prompt=excluded.prompt, tools=excluded.tools, model=excluded.model",
            (name, desc, prompt, tools, norm_model(a.get("model")), f"agent run #{args.run}", now()))
        c.execute("INSERT INTO agent_notes(run_id, message, created_at) VALUES(?,?,?)",
                  (args.run, f"New specialist on the team: {name} — {desc}", now()))
    return (f"Saved '{name}' to the team. It is available to every future run (including ones you start with "
            f"start_agent_run). In this run, delegate to a general-purpose subagent with the same brief if needed now.")


def list_agents(_a: dict) -> str:
    with conn() as c:
        rows = c.execute("SELECT name, description, model, tools FROM agent_profiles ORDER BY name").fetchall()
    return "\n".join(f"- {r['name']} ({r['model']}): {r['description']}" + (f" [tools: {r['tools']}]" if r["tools"] else "")
                     for r in rows) or "No specialists yet."


def start_agent_run(a: dict) -> str:
    task = str(a.get("task", "")).strip()
    if not task:
        return "Need a task."
    with conn() as c:
        me = c.execute("SELECT created_by FROM agent_runs WHERE id=?", (args.run,)).fetchone()
        if me and me["created_by"] == "agent":
            return "Runs started by another agent can't start more runs. Do this work yourself or delegate to a subagent."
        kids = c.execute("SELECT COUNT(*) n FROM agent_runs WHERE parent_id=?", (args.run,)).fetchone()["n"]
        if kids >= 6:
            return "You already started 6 parallel runs; wait for them (check_agent_run) instead of starting more."
        agent = slug(a.get("agent", "")) or "supervisor"
        if agent != "supervisor" and not c.execute("SELECT 1 FROM agent_profiles WHERE name=?", (agent,)).fetchone():
            return f"No specialist called '{agent}'. Create it first with create_agent, or leave agent empty."
        cur = c.execute(
            "INSERT INTO agent_runs(project_id, parent_id, agent, where_run, task, model, status, created_by, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (args.project, args.run, agent, "local", task, norm_model(a.get("model")) if a.get("model") else "",
             "queued", "agent", now()))
        rid = cur.lastrowid
    return (f"Started run #{rid} ({agent}). It is queued and begins as soon as a slot is free (max {args.max_parallel} "
            f"at once). Check it with check_agent_run; it shares the same folder, so don't edit the same files meanwhile.")


def check_agent_run(a: dict) -> str:
    try:
        rid = int(a.get("run_id"))
    except (TypeError, ValueError):
        return "Need run_id."
    with conn() as c:
        r = c.execute("SELECT * FROM agent_runs WHERE id=?", (rid,)).fetchone()
    if not r:
        return f"No run #{rid}."
    out = f"Run #{rid} ({r['agent']}): {r['status']}."
    if r["activity"]:
        out += f" Latest: {r['activity']}"
    if r["summary"]:
        out += f"\nResult:\n{r['summary'][:4000]}"
    if r["error"]:
        out += f"\nError: {r['error'][:500]}"
    return out


def log_progress(a: dict) -> str:
    note = str(a.get("note", "")).strip()
    if not note or not args.project:
        return "Nothing logged."
    with conn() as c:
        c.execute("INSERT INTO progress_log(project_id, note, created_at) VALUES(?,?,?)",
                  (args.project, f"🤖 {note}", now()))
        c.execute("UPDATE projects SET updated_at=? WHERE id=?", (now(), args.project))
    return "Logged."


def add_todo(a: dict) -> str:
    title = str(a.get("title", "")).strip()
    if not title:
        return "Need a title."
    prio = str(a.get("priority", "medium")).lower()
    prio = prio if prio in ("low", "medium", "high") else "medium"
    due = str(a.get("due_date") or "").strip() or None
    with conn() as c:
        cur = c.execute(
            "INSERT INTO tasks(project_id, title, notes, priority, due_date, created_at) VALUES(?,?,?,?,?,?)",
            (args.project or None, title, str(a.get("notes", "")), prio, due, now()))
    return f"Added to the user's to-do list (task #{cur.lastrowid})."


def notify_user(a: dict) -> str:
    msg = str(a.get("message", "")).strip()
    if not msg:
        return "Empty message."
    with conn() as c:
        c.execute("INSERT INTO agent_notes(run_id, message, created_at) VALUES(?,?,?)", (args.run, msg[:1000], now()))
    return "Sent to the user's JARVIS dashboard."


S = {"type": "string"}
TOOLS = {
    "approve": (approve, "Permission prompt handled by JARVIS (the user approves on their dashboard).",
                {"tool_name": S, "input": {"type": "object"}, "tool_use_id": S}, ["tool_name"]),
    "create_agent": (create_agent, "Add a new specialist subagent to the user's permanent agent team (or update one). "
                     "Use when the work needs expertise none of the existing specialists has.",
                     {"name": {**S, "description": "short-kebab-case name"},
                      "description": {**S, "description": "when the lead should delegate to it"},
                      "instructions": {**S, "description": "its system prompt: role, standards, how to report back"},
                      "tools": {**S, "description": "optional comma list, e.g. 'Read, Grep, Glob, Bash'. Empty = all"},
                      "model": {**S, "description": "haiku (simple/cheap), sonnet (most work), opus (hard), or inherit"}},
                     ["name", "description", "instructions"]),
    "list_agents": (list_agents, "List the specialist agents on the user's team.", {}, []),
    "start_agent_run": (start_agent_run, "Start a separate agent run in parallel on this project (same folder). For big "
                        "independent workstreams only.",
                        {"task": {**S, "description": "complete, self-contained brief"},
                         "agent": {**S, "description": "specialist name, or empty for a lead agent"},
                         "model": {**S, "description": "optional: haiku | sonnet | opus"}}, ["task"]),
    "check_agent_run": (check_agent_run, "Check status/result of a run you started.", {"run_id": {"type": "integer"}},
                        ["run_id"]),
    "log_progress": (log_progress, "Write a milestone into the project's progress log in JARVIS.", {"note": S},
                     ["note"]),
    "add_todo": (add_todo, "Add a task for the HUMAN to the user's to-do list (decisions, credentials, purchases, "
                 "manual checks).",
                 {"title": S, "priority": {**S, "enum": ["low", "medium", "high"]},
                  "due_date": {**S, "description": "YYYY-MM-DD"}, "notes": S}, ["title"]),
    "notify_user": (notify_user, "Pop up a message on the user's JARVIS dashboard. Only for something they should "
                    "know now.", {"message": S}, ["message"]),
}


def handle_call(mid, params: dict) -> None:
    name = params.get("name")
    a = params.get("arguments") or {}
    try:
        fn = TOOLS[name][0]
        res = fn(a)
        text = res if isinstance(res, str) else json.dumps(res)
        send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as e:  # noqa: BLE001
        if name == "approve":  # an unreadable answer would block the step anyway; deny cleanly
            text = json.dumps({"behavior": "deny", "message": f"JARVIS approval bridge error: {e}"})
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid,
                  "result": {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}})


def main() -> None:
    global args
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--project", type=int, default=0)
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--max-parallel", type=int, default=3)
    args = ap.parse_args()
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            continue  # notifications (initialized, cancelled, …)
        if method == "initialize":
            pv = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": pv, "capabilities": {"tools": {}},
                "serverInfo": {"name": "jarvis", "version": "1.0"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                {"name": n, "description": d, "inputSchema": {"type": "object", "properties": props, "required": req}}
                for n, (_f, d, props, req) in TOOLS.items()]}})
        elif method == "tools/call":
            threading.Thread(target=handle_call, args=(mid, msg.get("params") or {}), daemon=True).start()
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}})


if __name__ == "__main__":
    main()
