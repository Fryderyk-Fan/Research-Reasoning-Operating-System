# ResearchOS

**[English](README.en.md) | 中文**

> 辅助科研 Agent 的插件：为 Claude Code、Cursor 等宿主 Agent 提供**证据、记忆与科研门禁**。
> 宿主 Agent 负责推理与交互；ResearchOS 负责它自己做不好的四件事。

| 能力 | 说明 |
|---|---|
| 📎 **证据绑定** | 论文解析到 span 级；混合检索返回带页码出处的 EvidenceBundle；编造的引用在服务端被剥离并记录 |
| 🔍 **独立批判** | 双阶段盲审协议：预审在服务端的盲上下文（**不含你的拟议方法**）中完成，提交后才揭示方案做后审 |
| 🧪 **实验门禁** | 协议审批 → 版本冻结 → 沙箱真实执行 → 8 项完整性检查（指标漂移/测试集泄漏/种子覆盖…）；未批准 = 无法执行 |
| 🧠 **科研记忆** | 条件化失败案例、决策历史、研究时间线——三个月后相似的 Idea 会自动召回当年的失败与未排除解释 |

不是聊天机器人，不是论文生成器。成功标准是：知道什么时候该查证、推导、质疑、实验、承认不知道。

---

## 快速开始

```bash
# 1. 安装（Python ≥ 3.11）
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"      # macOS/Linux: .venv/bin/pip

# 2. 数据库（二选一）
docker compose up -d postgres              # Docker
bash scripts/dev_db.sh start               # 或便携版 PostgreSQL

# 3. 初始化：迁移 + 本地工作区 + 生成 .mcp.json
.venv/Scripts/python -m cli.main init

# 4. 验证（可选）：完整科研闭环演示，含真实沙箱执行
.venv/Scripts/python -m cli.main demo
```

**接入宿主 Agent**：`init` 会在项目根生成 `.mcp.json`——用 Claude Code 打开本目录即自动接入；
其他 MCP 宿主（Cursor 等）把该文件中的 `mcpServers.researchos` 段并入其 MCP 配置即可。
建议同时把 [integrations/claude-code/researchos/](integrations/claude-code/researchos/SKILL.md)
复制到 `.claude/skills/`，让宿主掌握推荐工作流（盲审派发子代理、审批转述规则、证据引用规范）。

## 使用方式

接入后直接对 Agent 说话，例如：

> “我想给模型加一个跨尺度注意力模块，先帮我审查这个 idea”

Agent 会自动执行：

```
begin_idea_audit          阶段1：拿回盲上下文 + 12 项检查清单（你的方案被服务端扣留）
  └─ 派生无方案的子代理完成独立预审
submit_pre_audit          服务端校验证据引用 → 此刻才揭示方案
submit_post_audit         后审 + 候选假设入库（pending_review 草稿）
find_prior_failures       推荐任何方法前，先查你的历史失败记录
```

再例如：“设计实验验证这个假设”：

```
propose_experiment_protocol   协议草案（主指标+实现哈希+预注册种子+判定准则）
approve_protocol              你确认后批准（版本从此冻结，改动须新版本）
request_experiment_execution  沙箱真实执行（未批准的协议会被服务端拒绝）
get_run_results               指标/日志/产物（全部带哈希）
run_integrity_check           8 项完整性检查；blocked 时结论不得升级
```

需要人工批准时 Agent 会把风险、范围、成本转述给你；你的原话（`user_confirmation`）
随决定一起入审计。**负结果不会被丢弃**——它进入失败记忆，未来相似想法会被自动提醒。

## CLI

| 命令 | 用途 |
|---|---|
| `researchos init` | 初始化环境 + 生成 MCP 配置 |
| `researchos serve` | MCP stdio server（宿主接入点） |
| `researchos worker` | 工作流守护进程（恢复挂起的执行） |
| `researchos status` / `doctor` | 状态摘要 / 环境自检 |
| `researchos approve [id] [--reject]` | 列出 / 决定审批 |
| `researchos import paper.pdf --doi …` | 导入论文到证据库 |
| `researchos demo` | 端到端演示 |
| `researchos migrate` | 数据库迁移 |

## 模型配置

默认 `local_stub`：离线确定性规则提供器，用于开发/测试与“宿主即推理者”模式
（插件模式下科学推理由宿主 Agent 完成，服务端负责校验与门禁）。
自主工作流（`demo`、引擎驱动的审查）可接真实模型——编辑 `.env`：

```dotenv
DEFAULT_MODEL_PROVIDER=openai_compatible
MODEL_API_BASE_URL=https://your-endpoint/v1
MODEL_API_KEY=sk-...
DEFAULT_MODEL_NAME=your-model
```

## 测试与评测

```bash
make test        # 156 项：单元 + 集成（真实 PG/PDF/子进程执行）+ 合同 + E2E + 安全
make eval-full   # 科研质量评测：前提审查 / 检索召回 / 完整性注入检出
```

诚实边界：模型认知默认为 `local_stub`（接真实模型见上文）；Docker/SSH/Slurm 执行后端
与 Zotero/OpenAlex 等外部源为"合同测试已过、实机验证待做"；SQLite 免 PG 模式为后续计划。

## 项目结构

```
packages/
  appsvc/       服务门面（MCP/CLI/测试唯一业务入口）+ 双阶段盲审协议
  mcpserver/    MCP stdio server（23 个工具）
  cli/          researchos 命令行
  domain/       43 表领域模型 · 状态机守卫 · 风险政策
  workflows/    事件溯源工作流引擎（checkpoint/恢复/幂等）
  agents/       八职责配置 · 盲审上下文构建 · 输出校验 · 理论工具(SymPy)
  retrieval/    混合检索（FTS+向量+RRF）→ EvidenceBundle
  ingestion/    PDF→span→知识抽取（span 对齐验证）
  experiments/  协议门禁 · 执行适配器(local/docker/ssh/slurm) · 完整性检查
  knowledge/    失败记忆 · 决策历史
integrations/   宿主集成（Claude Code Skill）
tests/          156 项测试 · evals/ 科研质量评测
docs/           架构 · MCP 工具 · 数据模型 · 科研政策 · ADR · 需求追踪矩阵
```

## 文档

[架构](docs/architecture.md) · [MCP 工具参考](docs/mcp-tools.md) · [数据模型](docs/data-model.md) ·
[科研政策](docs/research-policy.md) · [Agent 协议](docs/agent-protocols.md) ·
[部署配置](docs/deployment.md)

## 许可

[MIT](LICENSE)
