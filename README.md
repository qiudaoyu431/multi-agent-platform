# 多智能体协作与自动化业务处理平台

面向企业业务自动化的多智能体（Multi-Agent）平台：规划、检索、执行、写作、审核
多个角色 Agent 通过图编排协作完成任务，工具调用真实执行（知识库检索、数据统计、
工单/待办创建），高风险对外动作经人工审批后才执行，全过程轨迹可回放审计。

**无需任何 API Key 即可完整演示**：未配置 LLM 时走规则规划器+模板生成；
配置 OpenAI-compatible 接口后，规划与写作环节自动切换为真模型。

## 架构

```mermaid
flowchart LR
    U[用户提交任务] --> P[规划Agent]
    P --> R[检索Agent<br/>kb_search / sales_stats]
    R --> E[执行Agent<br/>工单/待办/计算器]
    E --> W[写作Agent]
    W --> V{审核Agent<br/>打分}
    V -->|不达标且可修订| W
    V -->|达标| A{审批门<br/>高风险动作?}
    A -->|暂停 checkpoint| H[人工批准/驳回]
    H --> A
    A -->|通过/无需审批| F[收尾<br/>发送/发布]
    P -.轨迹.-> T[(SQLite<br/>任务/轨迹/工单)]
    R -.-> T
    E -.-> T
    V -.-> T
    A -.-> T
```

## 核心设计

- **图编排执行器**（`app/graph.py`）：自研轻量实现，节点+条件边+检查点暂停/恢复+
  节点失败重试+最大步数防环。与 LangGraph 的对应关系写在模块 docstring，
  节点签名与 LangGraph 一致，可平滑迁移。
- **工具调用**（`app/tools.py`）：Function Calling 风格注册表，每个工具声明
  JSON Schema 参数与风险等级；统一入口做必填/白名单校验。计算器用 AST 白名单
  求值，拒绝任意代码；`send_notification` 为高风险工具，必须过审批门。
- **人工审批（Human-in-the-loop）**：审批节点抛出 `ApprovalRequired`，
  执行器把完整 state 作为 checkpoint 落 SQLite 后暂停；批准/驳回后从断点恢复，
  进程重启不丢任务。
- **执行轨迹**：每步记录节点、Agent、状态、摘要、耗时、重试与异常，
  前端时间线可视化回放。
- **审核闭环**：审核 Agent 按模板规则打分（引用完整性、数字出处等），
  不达标自动打回写作 Agent 修订一次。
- **LLM 可插拔**（`app/llm.py`）：`LLM_BASE_URL/LLM_API_KEY/LLM_MODEL`
  配置后规划/写作走真模型，调用失败自动降级；工具与审批边界不依赖模型自觉。

## 任务模板

| 模板 | 流程要点 | 审批 |
|---|---|---|
| 处理客户咨询 | 知识库检索→建工单→回复草稿（带引用）→审核→发送 | ✅ |
| 生成销售周报 | 销售数据聚合→占比计算→周报→审核→发布 | ✅ |
| 数据分析报告 | 多维度统计→结论→跟进待办 | — |
| 通用任务 | 关键词路由到检索/工单/待办 | — |

另含**单 Agent 基线模式**（`mode=single`）用于对比实验，
结果见 [docs/对比实验报告.md](docs/对比实验报告.md)：
3 个模板平均完成度 单 Agent 0.7/6 vs 多智能体 5.3/6。

## 快速启动

```bash
docker compose up --build        # 打开 http://localhost:8000
# 或本地运行：
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8000
```

可选启用真模型：复制 `.env.example` 为 `.env` 填入 Key，或设置环境变量
`LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`（OpenAI-compatible）。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查与当前模式 |
| GET | `/api/templates` | 任务模板列表 |
| GET | `/api/tools` | 工具注册表（Schema+风险等级） |
| POST | `/api/tasks` | 提交任务 `{template, input, mode}`，运行至完成或审批暂停 |
| GET | `/api/tasks/{id}` | 任务详情：计划/草稿/审核/工具调用/轨迹 |
| POST | `/api/tasks/{id}/approve` | 人工审批 `{decision: approved\|rejected}`，从断点恢复 |
| GET | `/api/tickets` `/api/todos` | 工单/待办列表 |

## 测试与实验

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q          # 8 passed
.venv/bin/python scripts/compare_single_vs_multi.py   # 生成对比实验报告
```

测试覆盖：计算器安全（拒绝代码注入）、工具参数校验、真实数据聚合、
审批暂停→批准发送、审批驳回不发送、无审批模板直通、错误状态审批 409、单 Agent 基线。

## 设计取舍与限制

- 自研图执行器而非直接引入 LangGraph：零重依赖、行为可测；代价是缺少
  LangGraph 的并行分支、流式事件等高级特性，规模上来后按 docstring 对应关系迁移。
- 知识库检索为关键词+二元组打分（内置 3 篇示例文档），生产应接向量库
  （可复用姊妹项目 rag-knowledge-base 的混合检索）。
- `send_notification` 在演示环境只记录发送动作，不真实外发。
- 任务同步执行；长任务生产化应改为队列异步 + WebSocket 推送轨迹。

面试讲解见 [docs/面试讲解.md](docs/面试讲解.md)。
