"""智能体角色与任务模板：规划 / 检索 / 执行 / 写作 / 审核 / 审批门。

无 LLM Key 时走规则规划器+模板生成，流程完整；配置 Key 后规划与写作
环节调用真模型，工具调用与审批逻辑不变（安全边界不依赖模型自觉）。
"""
from __future__ import annotations

import re

from . import llm
from .graph import END, ApprovalRequired, Graph
from .tools import call_tool

TEMPLATES = {
    "customer_consult": {
        "name": "处理客户咨询",
        "desc": "检索知识库生成回复草稿，创建跟进工单，人工审批后发送",
        "example": "客户问：云盘企业版多少钱？年假制度里工龄满十年有几天？请回复并跟进",
        "requires_approval": True,
    },
    "weekly_report": {
        "name": "生成销售周报",
        "desc": "聚合销售数据、计算占比，生成周报，人工审批后发布",
        "example": "生成本周销售周报，重点看各产品收入和地区分布",
        "requires_approval": True,
    },
    "data_analysis": {
        "name": "数据分析报告",
        "desc": "多维度统计+计算，给出分析结论与待办（无需审批）",
        "example": "分析各地区销售表现，找出收入最高的地区并给出建议",
        "requires_approval": False,
    },
    "generic": {
        "name": "通用任务",
        "desc": "按关键词自动路由到检索/统计/工单等工具",
        "example": "帮我查一下账号密码规范，并创建一个待办提醒我更新密码",
        "requires_approval": False,
    },
}


def _tool(state: dict, name: str, arguments: dict) -> dict:
    result = call_tool(name, arguments, task_id=state.get("task_id", ""))
    state.setdefault("tool_calls", []).append(
        {"tool": name, "arguments": arguments,
         "ok": True, "result_keys": sorted(result.keys())})
    return result


# ---------------- 规划 Agent ----------------
def planner(state: dict) -> dict:
    tpl = state["template"]
    plans = {
        "customer_consult": ["检索知识库找依据", "创建跟进工单", "撰写回复草稿",
                             "审核引用完整性", "人工审批后发送"],
        "weekly_report": ["聚合产品/地区销售数据", "计算收入占比", "撰写周报",
                          "审核数字出处", "人工审批后发布"],
        "data_analysis": ["按地区与产品聚合", "计算关键指标", "撰写分析报告",
                          "审核结论依据", "生成跟进待办"],
        "generic": ["理解任务意图", "调用相关工具", "汇总结果", "审核完整性"],
    }
    plan = plans.get(tpl, plans["generic"])
    llm_note = llm.chat("你是任务规划助手，用一句话说明执行思路。",
                        f"任务：{state['input']}；既定步骤：{plan}")
    return {"plan": plan, "llm_used": bool(llm_note),
            "_summary": f"规划 {len(plan)} 步" + ("（LLM 参与）" if llm_note else "（规则规划）")}


# ---------------- 检索 Agent ----------------
def retriever(state: dict) -> dict:
    tpl = state["template"]
    ctx = dict(state.get("context", {}))
    if tpl in {"customer_consult", "generic"}:
        ctx["kb"] = _tool(state, "kb_search",
                          {"query": state["input"], "top_k": 3})
        summary = f"知识库命中 {ctx['kb']['hit_count']} 条"
    else:
        ctx["stats_product"] = _tool(state, "sales_stats", {"group_by": "product"})
        ctx["stats_region"] = _tool(state, "sales_stats", {"group_by": "region"})
        summary = f"销售数据聚合完成，总收入 {ctx['stats_product']['total_revenue']} 元"
    return {"context": ctx, "_summary": summary}


# ---------------- 执行 Agent ----------------
def executor(state: dict) -> dict:
    tpl = state["template"]
    ctx = dict(state.get("context", {}))
    if tpl == "customer_consult":
        ctx["ticket"] = _tool(state, "create_ticket", {
            "title": f"客户咨询跟进：{state['input'][:30]}",
            "content": state["input"], "priority": "normal"})
        summary = f"已创建工单 {ctx['ticket']['ticket_id']}"
    elif tpl in {"weekly_report", "data_analysis"}:
        stats = ctx["stats_product"]
        top = stats["groups"][0]
        ctx["calc"] = _tool(state, "calculator", {
            "expression": f"{top['revenue']}/{stats['total_revenue']}*100"})
        summary = f"头部产品 {top['key']} 收入占比 {ctx['calc']['value']}%"
        if tpl == "data_analysis":
            best_region = ctx["stats_region"]["groups"][0]
            ctx["todo"] = _tool(state, "create_todo", {
                "title": f"复盘 {best_region['key']} 地区打法并推广",
                "due": "本周五"})
            summary += f"；已创建待办 {ctx['todo']['todo_id']}"
    else:  # generic：关键词路由
        if any(k in state["input"] for k in ("待办", "提醒", "todo")):
            ctx["todo"] = _tool(state, "create_todo",
                                {"title": state["input"][:40], "due": ""})
            summary = f"已创建待办 {ctx['todo']['todo_id']}"
        elif any(k in state["input"] for k in ("工单", "报修", "故障")):
            ctx["ticket"] = _tool(state, "create_ticket", {
                "title": state["input"][:30], "content": state["input"],
                "priority": "high"})
            summary = f"已创建工单 {ctx['ticket']['ticket_id']}"
        else:
            summary = "无需额外业务动作"
    return {"context": ctx, "_summary": summary}


# ---------------- 写作 Agent ----------------
def writer(state: dict) -> dict:
    tpl, ctx = state["template"], state.get("context", {})
    revision = state.get("revisions", 0)
    if tpl == "customer_consult":
        hits = ctx.get("kb", {}).get("hits", [])
        lines = ["您好，感谢咨询。针对您的问题，答复如下："]
        for i, h in enumerate(hits, 1):
            lines.append(f"- {h['text'][:120]} [{i}·{h['doc']}]")
        if not hits:
            lines.append("- 已收到您的问题，我们正在核实后回复。")
        if ctx.get("ticket"):
            lines.append(f"已为您创建跟进工单 {ctx['ticket']['ticket_id']}，"
                         "处理进展会同步通知您。")
        draft = "\n".join(lines)
    elif tpl in {"weekly_report", "data_analysis"}:
        sp, sr = ctx["stats_product"], ctx["stats_region"]
        title = "销售周报" if tpl == "weekly_report" else "销售数据分析报告"
        lines = [f"# {title}",
                 f"总收入 {sp['total_revenue']} 元，总销量 {sp['total_units']} 件。",
                 "## 产品维度"]
        lines += [f"- {g['key']}：收入 {g['revenue']} 元"
                  f"（占比 {g['revenue_share'] * 100:.1f}%），销量 {g['units']} 件"
                  for g in sp["groups"]]
        lines.append("## 地区维度")
        lines += [f"- {g['key']}：收入 {g['revenue']} 元"
                  f"（占比 {g['revenue_share'] * 100:.1f}%）" for g in sr["groups"]]
        top_p, top_r = sp["groups"][0], sr["groups"][0]
        lines.append(f"## 结论\n头部产品为{top_p['key']}，"
                     f"收入占比 {ctx.get('calc', {}).get('value', '-')}%。")
        lines.append(f"收入最高地区为{top_r['key']}，建议复盘其渠道打法并向其他地区推广。")
        if ctx.get("todo"):
            lines.append(f"跟进待办已创建：{ctx['todo']['todo_id']}。")
        draft = "\n".join(lines)
    else:
        hits = ctx.get("kb", {}).get("hits", [])
        lines = ["任务处理结果："]
        lines += [f"- {h['text'][:120]} [{i}·{h['doc']}]"
                  for i, h in enumerate(hits, 1)]
        if ctx.get("todo"):
            lines.append(f"已创建待办 {ctx['todo']['todo_id']}：{ctx['todo']['title']}")
        if ctx.get("ticket"):
            lines.append(f"已创建工单 {ctx['ticket']['ticket_id']}。")
        draft = "\n".join(lines)
    if revision:  # 审核打回后的修订：补齐依据说明
        draft += "\n（修订说明：以上内容均来自知识库检索/数据统计工具的真实结果。）"
    polished = llm.chat("你是企业文案助手，润色下面文本，保留所有数字与引用标记。",
                        draft)
    return {"draft": polished or draft, "revisions": revision,
            "_summary": f"草稿 {len(polished or draft)} 字"}


# ---------------- 审核 Agent ----------------
def reviewer(state: dict) -> dict:
    draft = state.get("draft", "")
    tpl = state["template"]
    issues, score = [], 100
    if len(draft) < 50:
        issues.append("草稿过短"); score -= 30
    if tpl == "customer_consult" and not re.search(r"\[\d+·", draft):
        issues.append("回复缺少知识库引用"); score -= 40
    if tpl in {"weekly_report", "data_analysis"}:
        if "总收入" not in draft:
            issues.append("缺少总收入数字"); score -= 30
        if "%" not in draft:
            issues.append("缺少占比分析"); score -= 20
    return {"review": {"score": max(score, 0), "issues": issues},
            "_summary": f"审核得分 {max(score, 0)}，问题 {len(issues)} 个"}


def _after_review(state: dict) -> str:
    if state["review"]["score"] < 70 and state.get("revisions", 0) < 1:
        state["revisions"] = state.get("revisions", 0) + 1
        return "writer"
    return "approval_gate"


# ---------------- 审批门 + 收尾 ----------------
def approval_gate(state: dict) -> dict:
    tpl = state["template"]
    if not TEMPLATES[tpl]["requires_approval"]:
        return {"_summary": "该模板无需人工审批"}
    decision = state.get("approval_decision")
    if decision is None:
        action = {"tool": "send_notification",
                  "arguments": {"channel": "email" if tpl == "customer_consult" else "portal",
                                "target": "客户" if tpl == "customer_consult" else "全员",
                                "content": state.get("draft", "")[:200]},
                  "reason": "对外发送/发布属于高风险动作，需人工确认"}
        raise ApprovalRequired(action)
    if decision == "approved":
        result = _tool(state, "send_notification", {
            "channel": "email" if tpl == "customer_consult" else "portal",
            "target": "客户" if tpl == "customer_consult" else "全员",
            "content": state.get("draft", "")})
        return {"sent": result, "_summary": "审批通过，已执行发送"}
    return {"sent": None, "_summary": "审批驳回，未发送"}


def finalizer(state: dict) -> dict:
    draft = state.get("draft", "")
    if state.get("approval_decision") == "rejected":
        final = draft + "\n\n[状态] 人工审批驳回，未对外发送。"
    elif state.get("sent"):
        final = draft + "\n\n[状态] 已审批并发送。"
    else:
        final = draft
    return {"final_result": final, "_summary": "任务完成"}


def build_multi_graph() -> Graph:
    g = Graph("multi-agent")
    g.add_node("planner", "规划Agent", planner)
    g.add_node("retriever", "检索Agent", retriever)
    g.add_node("executor", "执行Agent", executor)
    g.add_node("writer", "写作Agent", writer)
    g.add_node("reviewer", "审核Agent", reviewer)
    g.add_node("approval_gate", "审批门", approval_gate)
    g.add_node("finalizer", "收尾", finalizer)
    g.add_edge("planner", "retriever").add_edge("retriever", "executor")
    g.add_edge("executor", "writer").add_edge("writer", "reviewer")
    g.add_edge("reviewer", _after_review)
    g.add_edge("approval_gate", "finalizer").add_edge("finalizer", END)
    return g


# ---------------- 单 Agent 基线（对比实验用） ----------------
def single_agent(state: dict) -> dict:
    """单 Agent：只检索+直接作答，无规划/工单/统计/审核/审批。"""
    kb = _tool(state, "kb_search", {"query": state["input"], "top_k": 3})
    hits = kb["hits"]
    draft = "\n".join(f"- {h['text'][:120]} [{h['doc']}]" for h in hits) or "未找到相关信息。"
    return {"context": {"kb": kb}, "draft": draft, "final_result": draft,
            "_summary": "单Agent直接作答"}


def build_single_graph() -> Graph:
    g = Graph("single-agent")
    g.add_node("single", "单Agent", single_agent)
    g.add_edge("single", END)
    return g
