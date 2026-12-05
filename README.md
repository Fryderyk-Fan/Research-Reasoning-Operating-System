# ResearchOS

**辅助科研 Agent 的插件**：为 Claude Code / Cursor 等宿主 Agent 提供证据、记忆与科研门禁。
宿主 Agent 负责推理与交互；ResearchOS 负责它自己做不好的四件事——

1. **证据绑定**：论文解析到 span 级，混合检索返回带页码出处的 EvidenceBundle；编造引用在服务端被剥离并记录
2. **独立批判**：双阶段盲审协议——预审在服务端的盲上下文（不含你的拟议方法）中完成，之后才揭示方案做后审
3. **实验门禁**：协议审批→版本冻结→沙箱真实执行→8 项完整性检查（指标漂移/测试集泄漏/种子覆盖…）；未批准=无法执行
4. **科研记忆**：条件化失败案例、决策历史、研究时间线——三个月后相似的 Idea 会自动召回当年的失败与未排除解释

> 不是聊天机器人，不是论文生成器。成功标准是：知道什么时候该查证、推导、质疑、实验、承认不知道。

## 安装与接入（5 分钟）

```bash
# 1. 安装（Python ≥3.11）
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"   # POSIX: .venv/bin/pip

# 2. 数据库：docker compose up -d postgres（或任何 PostgreSQL；改 .env 的 DATABASE_URL）
bash scripts/dev_db.sh start        # 便携版 PostgreSQL 也可

# 3. 初始化：迁移 + 本地工作区 + 生成 .mcp.json
.venv/Scripts/python -m cli.main init

# 4. 验证
.venv/Scripts/python -m cli.main demo     # 完整科研闭环演示（真实执行）
```

`init` 会在项目根写入 `.mcp.json`。**Claude Code** 打开本目录即自动接入；
其他宿主把同一段配置加入其 MCP 设置即可。把
`integrations/claude-code/researchos/` 复制到 `~/.claude/skills/`（或项目
`.claude/skills/`）可让宿主掌握推荐工作流。

## 宿主 Agent 的典型流程

```
list_projects
save_research_contract            # 确立问题/约束/停止条件（批准=冻结版本）
begin_idea_audit                  # 阶段1：拿回盲上下文+12项清单（方案被服务端扣留）
  └─ 派生无方案的子代理完成预审       # 真正的独立批判
submit_pre_audit                  # 服务端校验证据引用 → 此刻才揭示方案
submit_post_audit(+hypotheses)    # 后审+候选假设入库（pending_review）
find_prior_failures               # 推荐任何方法前先查历史失败
propose_experiment_protocol       # 协议草案（主指标+哈希+种子+判定准则）
approve_protocol(user_confirmation="用户原话")   # 批准即冻结
request_experiment_execution      # 沙箱真实执行（未批准 → 拒绝）
get_run_results / run_integrity_check            # 指标/产物/8项完整性
record_research_decision / get_research_timeline # 记忆与时间线
```

完整工具说明：[docs/mcp-tools.md](docs/mcp-tools.md)。

## CLI

| 命令 | 用途 |
|---|---|
| `researchos init` | 初始化 + 生成 MCP 配置 |
| `researchos serve` | MCP stdio server（宿主接入点） |
| `researchos worker` | 工作流守护进程（恢复挂起的执行） |
| `researchos status` / `doctor` | 状态摘要 / 环境自检 |
| `researchos approve [id] [--reject]` | 审批（列表/决定） |
| `researchos import paper.pdf --doi ...` | 导入论文 |
| `researchos demo` | 端到端演示 |
| `researchos migrate` | 数据库迁移 |

## 模型配置

默认 `local_stub`（离线确定性规则，输出全程标注 provider）——用于开发/测试与
"宿主即推理者"模式。自主工作流（`researchos demo`、引擎驱动的 idea_audit）
可接真实模型：`.env` 设置 `DEFAULT_MODEL_PROVIDER=openai_compatible` +
`MODEL_API_BASE_URL/KEY/NAME`，业务流程零改动。

## 测试与评测

```bash
make test          # 单元 + 集成（真实 PG/PDF/子进程执行）+ 合同
make test-e2e      # 验收场景 AC-03/06/07/08/10 + 宿主盲审全链路
make eval-full     # 科研质量评测（前提审查/检索召回/完整性注入）
```

逐项需求映射与诚实边界声明：[docs/requirements-traceability.md](docs/requirements-traceability.md)

## 文档

[架构](docs/architecture.md) · [MCP 工具](docs/mcp-tools.md) · [数据模型](docs/data-model.md) ·
[科研政策](docs/research-policy.md) · [Agent 协议](docs/agent-protocols.md) ·
[部署](docs/deployment.md) · [ADR](docs/decisions/)

## 许可

MIT
