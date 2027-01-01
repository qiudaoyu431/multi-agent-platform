"""编排 / 工具调用 / 审批暂停恢复 测试。"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["AGENT_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "test.db")

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.tools import ToolError, call_tool


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_calculator_safe():
    assert call_tool("calculator", {"expression": "(1+2)*3"})["value"] == 9
    with pytest.raises(ToolError):
        call_tool("calculator", {"expression": "__import__('os').system('ls')"})


def test_tool_validation():
    with pytest.raises(ToolError):
        call_tool("kb_search", {})  # 缺必填参数
    with pytest.raises(ToolError):
        call_tool("no_such_tool", {})
    with pytest.raises(ToolError):
        call_tool("kb_search", {"query": "年假", "evil": 1})  # 未知参数


def test_sales_stats_real_data():
    r = call_tool("sales_stats", {"group_by": "product"})
    assert r["total_revenue"] > 0
    assert abs(sum(g["revenue_share"] for g in r["groups"]) - 1) < 0.01


def test_consult_pauses_for_approval_then_approve(client):
    r = client.post("/api/tasks", json={
        "template": "customer_consult",
        "input": "客户问：云盘企业版多少钱？请回复并跟进"})
    assert r.status_code == 200
    task = r.json()
    assert task["status"] == "waiting_approval"
    assert task["pending_approval"]["tool"] == "send_notification"
    nodes = [t["node"] for t in task["traces"]]
    assert nodes[:5] == ["planner", "retriever", "executor", "writer", "reviewer"]
    assert any(c["tool"] == "create_ticket" for c in task["tool_calls"])

    r2 = client.post(f"/api/tasks/{task['id']}/approve",
                     json={"decision": "approved"})
    done = r2.json()
    assert done["status"] == "completed"
    assert "已审批并发送" in done["final_result"]
    assert any(c["tool"] == "send_notification" for c in done["tool_calls"])


def test_weekly_report_reject(client):
    r = client.post("/api/tasks", json={
        "template": "weekly_report", "input": "生成本周销售周报"})
    task = r.json()
    assert task["status"] == "waiting_approval"
    assert "总收入" in task["draft"] and "%" in task["draft"]
    r2 = client.post(f"/api/tasks/{task['id']}/approve",
                     json={"decision": "rejected", "comment": "数字再核对"})
    done = r2.json()
    assert done["status"] == "completed"
    assert "驳回" in done["final_result"]
    assert not any(c["tool"] == "send_notification" for c in done["tool_calls"])


def test_data_analysis_no_approval(client):
    r = client.post("/api/tasks", json={
        "template": "data_analysis", "input": "分析各地区销售表现"})
    task = r.json()
    assert task["status"] == "completed"
    assert task["review"]["score"] >= 70
    assert client.get("/api/todos").json()  # 待办真实落库


def test_approve_wrong_state(client):
    r = client.post("/api/tasks", json={
        "template": "data_analysis", "input": "分析销售"})
    tid = r.json()["id"]
    r2 = client.post(f"/api/tasks/{tid}/approve", json={"decision": "approved"})
    assert r2.status_code == 409


def test_single_mode_baseline(client):
    r = client.post("/api/tasks", json={
        "template": "customer_consult", "input": "云盘企业版多少钱？",
        "mode": "single"})
    task = r.json()
    assert task["status"] == "completed"
    assert task["plan"] == []  # 单Agent无规划/审核/审批
