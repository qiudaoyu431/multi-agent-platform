"""工具注册表：Function Calling 风格的工具定义与真实执行。

每个工具声明 name / description / parameters(JSON Schema) / risk 等级。
执行 Agent 只能通过 call_tool 调用，参数先按 schema 做基础校验；
risk=high 的工具必须先过人工审批节点（见 graph/agents 的审批门）。
"""
from __future__ import annotations

import ast
import csv
import operator
import re
from collections import defaultdict
from pathlib import Path

from . import store

BASE = Path(__file__).resolve().parent.parent
DOCS_DIR = BASE / "data" / "sample_docs"
SALES_CSV = BASE / "data" / "sales.csv"


class ToolError(Exception):
    pass


# ---------- 知识库检索（内置语料，关键词+二元组打分） ----------
def _bigrams(text: str) -> set[str]:
    text = re.sub(r"\s+", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _load_corpus() -> list[dict]:
    docs = []
    for p in sorted(DOCS_DIR.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        for para in re.split(r"\n\s*\n", text):
            para = para.strip()
            if len(para) >= 20:
                docs.append({"doc": p.stem, "text": para})
    return docs


_CORPUS = _load_corpus()


def kb_search(query: str, top_k: int = 3) -> dict:
    q = _bigrams(query)
    scored = []
    for chunk in _CORPUS:
        overlap = len(q & _bigrams(chunk["text"]))
        if overlap:
            scored.append((overlap, chunk))
    scored.sort(key=lambda x: -x[0])
    hits = [{"doc": c["doc"], "text": c["text"], "score": s}
            for s, c in scored[:top_k]]
    return {"query": query, "hits": hits, "hit_count": len(hits)}


# ---------- 计算器（AST 白名单，拒绝任意代码） ----------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ToolError(f"不允许的表达式节点: {type(node).__name__}")


def calculator(expression: str) -> dict:
    try:
        value = _eval(ast.parse(expression, mode="eval"))
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"表达式解析失败: {exc}") from exc
    return {"expression": expression, "value": round(value, 4)}


# ---------- 数据统计（真实读 sales.csv 聚合） ----------
def sales_stats(group_by: str = "product", week: str | None = None) -> dict:
    if group_by not in {"product", "region", "week"}:
        raise ToolError("group_by 只支持 product/region/week")
    agg: dict[str, dict] = defaultdict(lambda: {"units": 0, "revenue": 0})
    total_rev = total_units = 0
    with open(SALES_CSV, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if week and row["week"] != week:
                continue
            key = row[group_by]
            agg[key]["units"] += int(row["units"])
            agg[key]["revenue"] += int(row["revenue"])
            total_units += int(row["units"])
            total_rev += int(row["revenue"])
    groups = [{"key": k, **v,
               "revenue_share": round(v["revenue"] / total_rev, 4) if total_rev else 0}
              for k, v in sorted(agg.items(), key=lambda x: -x[1]["revenue"])]
    return {"group_by": group_by, "week": week, "total_revenue": total_rev,
            "total_units": total_units, "groups": groups}


# ---------- 业务动作 ----------
def create_ticket(title: str, content: str, priority: str = "normal",
                  _task_id: str = "") -> dict:
    if priority not in {"low", "normal", "high"}:
        raise ToolError("priority 只支持 low/normal/high")
    return store.create_ticket(title, content, priority, _task_id)


def create_todo(title: str, due: str = "", _task_id: str = "") -> dict:
    return store.create_todo(title, due, _task_id)


def send_notification(channel: str, target: str, content: str) -> dict:
    """高风险工具：真实系统里会对外发送；演示环境只记录发送意图。"""
    return {"channel": channel, "target": target,
            "content_preview": content[:80], "delivered": True,
            "note": "演示环境未真实外发，已记录发送动作"}


TOOLS: dict[str, dict] = {
    "kb_search": {
        "description": "在企业知识库中检索相关文档片段",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "top_k": {"type": "integer", "default": 3}},
            "required": ["query"]},
        "risk": "low", "fn": kb_search},
    "calculator": {
        "description": "安全计算算术表达式",
        "parameters": {"type": "object", "properties": {
            "expression": {"type": "string"}}, "required": ["expression"]},
        "risk": "low", "fn": calculator},
    "sales_stats": {
        "description": "按产品/地区/周聚合销售数据",
        "parameters": {"type": "object", "properties": {
            "group_by": {"type": "string", "enum": ["product", "region", "week"]},
            "week": {"type": "string"}}, "required": []},
        "risk": "low", "fn": sales_stats},
    "create_ticket": {
        "description": "创建客服/运维工单",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "content": {"type": "string"},
            "priority": {"type": "string", "enum": ["low", "normal", "high"]}},
            "required": ["title", "content"]},
        "risk": "medium", "fn": create_ticket},
    "create_todo": {
        "description": "创建待办事项",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "due": {"type": "string"}},
            "required": ["title"]},
        "risk": "medium", "fn": create_todo},
    "send_notification": {
        "description": "对外发送通知/回复（高风险，需人工审批）",
        "parameters": {"type": "object", "properties": {
            "channel": {"type": "string"}, "target": {"type": "string"},
            "content": {"type": "string"}},
            "required": ["channel", "target", "content"]},
        "risk": "high", "fn": send_notification},
}


def list_tools() -> list[dict]:
    return [{"name": n, "description": t["description"],
             "parameters": t["parameters"], "risk": t["risk"]}
            for n, t in TOOLS.items()]


def call_tool(name: str, arguments: dict, task_id: str = "") -> dict:
    """统一工具入口：校验工具存在、必填参数、参数白名单，再执行。"""
    if name not in TOOLS:
        raise ToolError(f"未知工具: {name}")
    spec = TOOLS[name]
    props = spec["parameters"]["properties"]
    for req in spec["parameters"].get("required", []):
        if req not in arguments or arguments[req] in ("", None):
            raise ToolError(f"工具 {name} 缺少必填参数: {req}")
    unknown = set(arguments) - set(props)
    if unknown:
        raise ToolError(f"工具 {name} 收到未知参数: {sorted(unknown)}")
    kwargs = dict(arguments)
    if "_task_id" in spec["fn"].__code__.co_varnames:
        kwargs["_task_id"] = task_id
    return spec["fn"](**kwargs)
