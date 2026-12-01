# PolicyOps

面向高合规零售售后场景的**事务型业务工单 Agent 系统**。系统围绕复杂业务规则执行、工具上下文过载与写库一致性等问题，实现 **MCP 工具生态**、**Skills 渐进加载**、**时效感知多版本政策 RAG** 与 **LangGraph 持久化审批工作流**，完成从意图理解、策略门禁、人工审批到写后独立 SQL 终态核验的端到端闭环。

## 核心特性

- **MCP 协议封装与外置鉴权**：基于官方 MCP SDK 封装 27 个零售业务读写工具，同时支持 `stdio` 与 `Streamable HTTP` 传输；在工具调用外层强制执行租户与角色鉴权（`auth_guard`），阻断跨租户访问与越权写操作。
- **缓存友好的 Skills 渐进加载**：以 3 个固定元工具按需披露操作规范与参数定义，动态加载业务技能文档，降低顶层工具定义上下文开销并稳定复用服务端 Prompt Cache。
- **时效感知多版本政策 RAG & 记忆隔离**：针对新旧政策冲突，构建结构化条款切分、`as_of_date` SQL 时效预过滤与 BM25/向量混合 RRF 检索链路；配套用户与会话双键长期记忆隔离及过期清理机制，消除同名串台。
- **精简 5 节点事务审批工作流**：基于 LangGraph 与独立 SQLite Checkpoint 实现高危写操作透明挂起审批（HITL Interrupt）与服务重启续跑，结合 FastAPI SSE（`Last-Event-ID`）支持断线事件续传。
- **前置复检、幂等防重与写后独立核验**：写库事务内重新校验业务前置条件并基于 `idempotency_key` 防重，提交后由独立只读 SQL 连接核验订单终态与金额一致性。

## 系统架构

![PolicyOps 五节点工作流：预召回、推理与工具调用、确定性门禁、人工审批、事务提交与独立 SQL 核验](src/policy_ops/architecture.png)

## 快速开始

### 1. 环境准备

要求 **Python 3.11+**，推荐使用 [`uv`](https://docs.astral.sh/uv/) 管理环境：

```bash
git clone https://github.com/LinYu022/PolicyOps.git
cd PolicyOps
uv sync --no-dev
```

配置兼容 OpenAI 协议的模型 API Key：

```bash
export DEEPSEEK_API_KEY="your-api-key"
```

### 2. 启动 MCP Server

在本地创建 `identities.json`，HTTP 模式使用 `{"tokens":{"<本地生成的令牌>":{"tenant_id":"retail","user_id":"u_001","role":"support_agent"}}}`，stdio 模式使用 `{"stdio":{"tenant_id":"retail","user_id":"u_001","role":"support_agent"}}`。

支持 `stdio`（默认）与 `streamable-http` 两种传输模式：

```bash
uv run python -m policy_ops.mcp_server.server \
  --transport streamable-http \
  --db ./business.sqlite \
  --identities ./identities.json \
  --host 127.0.0.1 \
  --port 8000
```

### 3. 启动事务审批 FastAPI 服务

业务库（`business_path`）与 LangGraph 检查点库（`checkpoint_path`）需隔离为两个独立 SQLite 文件：

```python
import os
from pathlib import Path
from policy_ops.api.app import create_app
from policy_ops.config import Settings
from policy_ops.llm.client import DeepSeekClient
from policy_ops.mcp_server.auth_guard import AuthContext

actor = AuthContext(tenant_id="retail", user_id="u_001", role="support_agent")
app = create_app(
    business_path=Path("./business.sqlite"),
    checkpoint_path=Path("./checkpoints.sqlite"),
    actor=actor,
    llm_factory=lambda _state: DeepSeekClient(Settings(), api_key=os.environ["DEEPSEEK_API_KEY"]),
)
```

核心接口：

- `POST /threads/{thread_id}/runs` — 启动工单执行，触发写操作时挂起等待审批
- `POST /threads/{thread_id}/approval` — 提交人工审批结果（`approve` / `reject` / 参数修订）并完成事务提交
- `GET /threads/{thread_id}` — 查询线程状态、步骤轨迹与终态核验结果
- `GET /threads/{thread_id}/events` — 支持 `Last-Event-ID` 断线续传的 SSE 事件流
