"""轻量图执行器：节点 + 条件边 + 检查点暂停/恢复 + 节点重试。

与 LangGraph 的对应关系（面试可讲）：
- 本模块 Graph        ≈ LangGraph StateGraph
- state(dict)         ≈ GraphState（TypedDict），节点返回增量更新合并进 state
- add_node/add_edge   ≈ 同名 API；条件边函数返回下一节点名
- ApprovalRequired    ≈ LangGraph interrupt()：暂停并把 checkpoint 落库
- resume(approve)     ≈ Command(resume=...)：从 checkpoint 恢复执行
选自研的原因：零重依赖、流程完全可控可测；生产规模可平滑迁移 LangGraph，
节点函数签名保持一致（state -> dict 更新）。
"""
from __future__ import annotations

import time
import traceback
from typing import Callable

from . import store

END = "__end__"


class ApprovalRequired(Exception):
    """节点抛出此异常表示需要人工审批，执行器暂停并保存 checkpoint。"""

    def __init__(self, action: dict):
        self.action = action  # 待审批动作描述 {tool, arguments, reason}


class Graph:
    def __init__(self, name: str):
        self.name = name
        self.nodes: dict[str, tuple[str, Callable]] = {}  # name -> (agent, fn)
        self.edges: dict[str, str | Callable[[dict], str]] = {}

    def add_node(self, name: str, agent: str, fn: Callable) -> "Graph":
        self.nodes[name] = (agent, fn)
        return self

    def add_edge(self, src: str, dst: str | Callable[[dict], str]) -> "Graph":
        self.edges[src] = dst
        return self

    def _next(self, node: str, state: dict) -> str:
        edge = self.edges.get(node, END)
        return edge(state) if callable(edge) else edge

    def run(self, task_id: str, state: dict, start: str,
            max_steps: int = 30, node_retries: int = 2) -> dict:
        """从 start 节点执行到 END 或审批暂停。返回 {status, state}。"""
        node = start
        steps = 0
        while node != END:
            if steps >= max_steps:
                store.add_trace(task_id, node, "system", "failed",
                                {"error": f"超过最大步数 {max_steps}，疑似环路"}, 0)
                return {"status": "failed", "state": state}
            steps += 1
            agent, fn = self.nodes[node]
            t0 = time.time()
            attempt = 0
            while True:
                attempt += 1
                try:
                    update = fn(state) or {}
                    break
                except ApprovalRequired as exc:
                    state["pending_approval"] = {"node": node, **exc.action}
                    store.add_trace(task_id, node, agent, "waiting_approval",
                                    {"action": exc.action},
                                    (time.time() - t0) * 1000)
                    store.save_task(task_id, "waiting_approval", state)
                    return {"status": "waiting_approval", "state": state}
                except Exception as exc:  # 节点失败重试，轨迹留痕
                    store.add_trace(task_id, node, agent, "retry" if attempt <= node_retries else "failed",
                                    {"attempt": attempt, "error": str(exc),
                                     "traceback": traceback.format_exc(limit=3)},
                                    (time.time() - t0) * 1000)
                    if attempt > node_retries:
                        store.save_task(task_id, "failed", state)
                        return {"status": "failed", "state": state}
            state.update(update)
            store.add_trace(task_id, node, agent, "ok",
                            {"output_keys": sorted(update.keys()),
                             "summary": update.get("_summary", "")},
                            (time.time() - t0) * 1000)
            state.pop("_summary", None)
            node = self._next(node, state)
        store.save_task(task_id, "completed", state,
                        result=state.get("final_result", ""))
        return {"status": "completed", "state": state}
