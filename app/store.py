"""SQLite 存储：任务、执行轨迹、工单、待办。

任务状态（checkpoint）以 JSON 落库，人工审批暂停后进程重启也能恢复。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("AGENT_DB_PATH", BASE / "data" / "agent.db"))
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _lock, _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks(
                id TEXT PRIMARY KEY, template TEXT, mode TEXT, input TEXT,
                status TEXT, state TEXT, result TEXT,
                created_at REAL, updated_at REAL);
            CREATE TABLE IF NOT EXISTS traces(
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, seq INTEGER,
                node TEXT, agent TEXT, status TEXT, detail TEXT,
                duration_ms REAL, created_at REAL);
            CREATE TABLE IF NOT EXISTS tickets(
                id TEXT PRIMARY KEY, title TEXT, content TEXT, priority TEXT,
                status TEXT, task_id TEXT, created_at REAL);
            CREATE TABLE IF NOT EXISTS todos(
                id TEXT PRIMARY KEY, title TEXT, due TEXT, status TEXT,
                task_id TEXT, created_at REAL);
            """
        )


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def create_task(template: str, mode: str, user_input: str, state: dict) -> str:
    tid = new_id("task")
    now = time.time()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, template, mode, user_input, "running",
             json.dumps(state, ensure_ascii=False), None, now, now),
        )
    return tid


def save_task(tid: str, status: str, state: dict, result: str | None = None) -> None:
    with _lock, _conn() as c:
        c.execute(
            "UPDATE tasks SET status=?, state=?, result=?, updated_at=? WHERE id=?",
            (status, json.dumps(state, ensure_ascii=False), result, time.time(), tid),
        )


def get_task(tid: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["state"] = json.loads(d["state"])
    return d


def list_tasks(limit: int = 50) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT id,template,mode,input,status,result,created_at,updated_at "
            "FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def add_trace(task_id: str, node: str, agent: str, status: str,
              detail: dict, duration_ms: float) -> None:
    with _lock, _conn() as c:
        seq = c.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM traces WHERE task_id=?", (task_id,)
        ).fetchone()[0]
        c.execute(
            "INSERT INTO traces(task_id,seq,node,agent,status,detail,duration_ms,created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (task_id, seq, node, agent, status,
             json.dumps(detail, ensure_ascii=False), duration_ms, time.time()),
        )


def list_traces(task_id: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM traces WHERE task_id=? ORDER BY seq", (task_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["detail"] = json.loads(d["detail"])
        out.append(d)
    return out


def create_ticket(title: str, content: str, priority: str, task_id: str) -> dict:
    tid = new_id("ticket")
    with _lock, _conn() as c:
        c.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?)",
                  (tid, title, content, priority, "open", task_id, time.time()))
    return {"ticket_id": tid, "title": title, "priority": priority, "status": "open"}


def create_todo(title: str, due: str, task_id: str) -> dict:
    tid = new_id("todo")
    with _lock, _conn() as c:
        c.execute("INSERT INTO todos VALUES (?,?,?,?,?,?)",
                  (tid, title, due, "pending", task_id, time.time()))
    return {"todo_id": tid, "title": title, "due": due, "status": "pending"}


def list_rows(table: str) -> list[dict]:
    assert table in {"tickets", "todos"}
    with _conn() as c:
        rows = c.execute(f"SELECT * FROM {table} ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]
