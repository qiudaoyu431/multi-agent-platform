"""多智能体协作与自动化业务处理平台 —— FastAPI 入口。

启动：uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import llm, store
from .agents import TEMPLATES, build_multi_graph, build_single_graph
from .tools import list_tools

BASE = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init_db()
    yield


app = FastAPI(title="多智能体协作与自动化业务处理平台", version="1.0.0",
              lifespan=lifespan)


class TaskIn(BaseModel):
    template: str = Field(default="generic")
    input: str = Field(min_length=1, max_length=2000)
    mode: str = Field(default="multi", pattern="^(multi|single)$")


class ApproveIn(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    comment: str = ""


def _run(task_id: str, state: dict, mode: str, start: str = "planner") -> dict:
    graph = build_multi_graph() if mode == "multi" else build_single_graph()
    if mode == "single":
        start = "single"
    return graph.run(task_id, state, start)


@app.get("/api/health")
def health():
    return {"ok": True, "llm_configured": llm.llm_configured(),
            "mode": "llm" if llm.llm_configured() else "offline-rule"}


@app.get("/api/templates")
def templates():
    return [{"id": k, **v} for k, v in TEMPLATES.items()]


@app.get("/api/tools")
def tools():
    return list_tools()


@app.post("/api/tasks")
def create_task(body: TaskIn):
    if body.template not in TEMPLATES:
        raise HTTPException(400, f"未知模板: {body.template}")
    state = {"template": body.template, "input": body.input,
             "context": {}, "tool_calls": []}
    task_id = store.create_task(body.template, body.mode, body.input, state)
    state["task_id"] = task_id
    outcome = _run(task_id, state, body.mode)
    return _task_view(task_id, outcome["status"])


@app.get("/api/tasks")
def tasks():
    return store.list_tasks()


@app.get("/api/tasks/{task_id}")
def task_detail(task_id: str):
    task = store.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return _task_view(task_id, task["status"])


@app.post("/api/tasks/{task_id}/approve")
def approve(task_id: str, body: ApproveIn):
    task = store.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task["status"] != "waiting_approval":
        raise HTTPException(409, f"任务当前状态 {task['status']}，不在等待审批")
    state = task["state"]
    state["task_id"] = task_id
    state["approval_decision"] = body.decision
    state["approval_comment"] = body.comment
    pending_node = state.pop("pending_approval", {}).get("node", "approval_gate")
    store.add_trace(task_id, "human_approval", "人工审批", body.decision,
                    {"comment": body.comment}, 0)
    outcome = _run(task_id, state, task["mode"], start=pending_node)
    return _task_view(task_id, outcome["status"])


@app.get("/api/tickets")
def tickets():
    return store.list_rows("tickets")


@app.get("/api/todos")
def todos():
    return store.list_rows("todos")


def _task_view(task_id: str, status: str) -> dict:
    task = store.get_task(task_id)
    state = task["state"]
    return {
        "id": task_id, "template": task["template"], "mode": task["mode"],
        "input": task["input"], "status": status,
        "plan": state.get("plan", []),
        "draft": state.get("draft", ""),
        "review": state.get("review"),
        "tool_calls": state.get("tool_calls", []),
        "pending_approval": state.get("pending_approval"),
        "final_result": task.get("result") or state.get("final_result", ""),
        "traces": store.list_traces(task_id),
    }


@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
