# 架构（对应规格 §3）

## 逻辑视图

```
宿主 Agent ←MCP stdio→ mcpserver → appsvc 服务门面 ←→ WorkflowEngine
   │                     │                     │
   │                     ├─ 鉴权/RBAC/审计      ├─ Agents（八职责, 模型网关）
   │                     ├─ 领域校验            ├─ Retrieval（EvidenceBundle）
   │                     └─ 幂等/错误契约       └─ Execution（协议门禁→适配器）
   │                            │
   └────────── PostgreSQL（事实源）+ 对象存储（内容寻址）+ 向量索引（可重建）
```

## 关键决策

| 主题 | 决策 | 理由 |
|---|---|---|
| 事实源 | PostgreSQL 唯一事实源；向量/全文索引可重建（`scripts/reindex.py`） | §3.3 |
| 工作流 | 自研事件溯源引擎（`packages/workflows/engine.py`）：节点图 + 守卫 + checkpoint + 人工挂起 | 见 [ADR-03](decisions/ADR-03-workflow-engine.md) |
| 状态机 | `domain/policies/guards.py` 声明式守卫 + 合法转移表；引擎在每次转移前校验 | §8.2 门禁必须应用层可执行 |
| 盲审 | `agents/context_builder.py` 结构性过滤 + `context_visibility` 审计；调用方必须传完整上下文 | §7.3 不能靠 Prompt 自觉 |
| 证据引用 | Agent 输出中所有 evidence 引用对照上下文白名单校验，无效引用剥离并记录违规 | §0.6 防编造 |
| 执行 | 协议批准→版本冻结→幂等提交→沙箱隔离→指标/产物哈希入库→完整性门禁 | §10 |
| 多租户 | 所有查询 workspace 过滤在 SQL 层；水合时二次校验 | §16.5 纵深防御 |

## 依赖方向

`domain`（无基础设施依赖）← `retrieval/agents/experiments/ingestion` ← `workflows` ← `appsvc`（服务门面）← `mcpserver` / `cli`（宿主可替换）。
模型供应商、向量库、执行后端、文献源全部经接口注入（`ModelProvider`/`VectorIndex`/`ResearchExecutionAdapter`/resolver 协议类）。

## 进程拓扑（ADR-09 插件形态）

- `researchos serve`（MCP stdio）：宿主 Agent 的接入点；工具直接调用 `packages/appsvc` 服务门面。
- `researchos worker`：轮询 queued/waiting_external 实例；崩溃后按 checkpoint 恢复；幂等键防重复提交。
- `researchos` CLI：init/approve/status/import/demo 等带外操作。
- 业务逻辑唯一入口是 `appsvc.ResearchOS`（角色校验/租户隔离/门禁/审计）；MCP、CLI、测试共用。
