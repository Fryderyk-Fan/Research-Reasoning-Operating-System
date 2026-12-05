# ResearchOS

以科学推理为核心的完整科研 Agent 系统 —— 问题优先、证据驱动、独立批判、受控实验、演化中的研究记忆。

> ResearchOS = 科研状态机 + 证据知识引擎 + 独立科研 Agent + 受控实验 + 研究记忆 + 交互工作台。
> 它不以"自动产出论文/刷 SOTA"为目标；成功标准是：知道什么时候该查证、推导、质疑、实验、承认不知道、建议停止。

## 架构一览

```
apps/web (React/TS/Vite)  ←HTTP/SSE→  services/api (FastAPI)
                                        ├─ packages/workflows  持久化科研状态机（事件溯源+守卫+审批）
                                        ├─ packages/agents     八职责 Agent（盲审上下文/输出校验/证据引用检查）
                                        ├─ packages/retrieval  混合检索（PG FTS+子串+向量+RRF→EvidenceBundle）
                                        ├─ packages/ingestion  PDF→span→知识抽取（span 对齐验证）
                                        ├─ packages/experiments 协议门禁/执行适配器(local·docker·ssh·slurm)/完整性审查
                                        ├─ packages/knowledge  失败记忆/决策历史
                                        └─ PostgreSQL（事实源）+ 内容寻址对象存储
services/workers  持久工作流执行器        services/mcp  对外科研工具（同一套权限与门禁）
```

## 快速开始

**一键启动（推荐）**：

```bash
bash scripts/dev_up.sh        # 数据库→迁移→API→Worker→前端，全自动
# Windows 也可直接双击 start.bat
bash scripts/dev_down.sh      # 停止（--with-db 连数据库一起停）
```

首次运行会自动创建 `.env`、安装前后端依赖；日志在 `data/logs/`，
启动完成后访问 http://localhost:5173（前端）与 http://localhost:8000/api/docs（API）。

**手动分步**：

```bash
# 1. 环境（Python ≥3.11, Node ≥20, PostgreSQL 16+）
cp .env.example .env            # 编辑数据库与模型配置
python scripts/bootstrap.py     # venv + 依赖 + 前端

# 2. 数据库（二选一）
docker compose up -d postgres   # Docker
# 或指向任何 PostgreSQL：编辑 .env 的 DATABASE_URL / DATABASE_URL_SYNC

python scripts/migrate.py upgrade

# 3. 端到端演示（论文导入→独立审查→协议审批→真实沙箱执行→完整性→失败记忆）
python scripts/demo_workflow.py

# 4. 服务
uvicorn app.main:app --app-dir services/api --reload   # API :8000
python services/workers/main.py                        # 工作流 Worker
npm run dev                                            # 前端 :5173
python services/mcp/server.py                          # MCP（stdio，需 RESEARCHOS_MCP_API_KEY）
```

## 测试与评测

```bash
make test          # 单元 + 集成（真实 PG/PDF/子进程）+ 合同测试
make test-e2e      # 验收场景 AC-03/06/07/08/10
make test-security # 注入防护/租户隔离
make eval-smoke    # 科研质量评测（前提审查 + 完整性注入）
npm run test       # 前端组件测试
```

当前状态与逐项需求映射：**[docs/requirements-traceability.md](docs/requirements-traceability.md)**（含未验证边界的诚实声明）。

## 模型配置（重要）

默认 `DEFAULT_MODEL_PROVIDER=local_stub`：**确定性规则提供器**，仅用于离线开发与测试 —
它让状态机、盲审过滤、证据绑定、审批门禁、真实执行等全部机制可运行、可测试，
但其"认知"是规则而非真实模型判断（所有输出在 `agent_invocations` 中标注 provider）。
接入真实模型：

```dotenv
DEFAULT_MODEL_PROVIDER=openai_compatible
MODEL_API_BASE_URL=https://your-endpoint/v1
MODEL_API_KEY=sk-...
DEFAULT_MODEL_NAME=your-model
```

业务流程无需任何修改；接入后请重跑 `make eval-full` 更新科研质量报告。

## 文档

- [架构](docs/architecture.md) · [数据模型](docs/data-model.md) · [科研政策](docs/research-policy.md)
- [Agent 协议](docs/agent-protocols.md) · [API](docs/api.md) · [部署与远程执行](docs/deployment.md)
- [运维手册](docs/operator-manual.md) · [ADR](docs/decisions/)
- [需求追踪矩阵](docs/requirements-traceability.md)

## 许可

MIT（见 LICENSE）。
