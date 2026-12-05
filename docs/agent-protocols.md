# Agent 协议（对应规格 §7、§14）

## 角色与契约

八个逻辑角色（`packages/agents/roles.py`），每个角色固定：输出 Pydantic schema、
工具白名单、版本化 Prompt 文件（`packages/agents/prompts/*.v1.md`）、禁止事项。
角色是**可调度的职责**而非驻留进程；编排由工作流定义（`workflows/graphs/`）完成。

| 角色 | 输出 schema | 关键禁止项（代码/测试强制） |
|---|---|---|
| orchestrator | AgentResult | 不得声称未运行的实验已完成 |
| literature_evidence | AgentResult / PaperExtraction | 引用必须过 span 对齐验证（`_verify_span_citations`） |
| theory_mechanism | TheoryInvestigationResult | 数值检查 `is_formal_proof=False` 恒成立（schema 注释+测试） |
| scientific_critic | PremiseAudit | pre_design 上下文盲过滤（结构性，非 Prompt） |
| hypothesis_method | HypothesisProposal | `sota_driven=False`；候选必须带可证伪标准字段 |
| experiment_designer | ProtocolBody | confirmatory 必须有主指标（API 层 422） |
| research_engineer | AgentResult | 执行仅经已批准协议 + 沙箱；协议变更走 change-request |
| results_integrity | InterpretationRecord / IntegrityReportSchema | 结论必须带 run/evidence 引用（运行时校验） |

## 输入/输出信封

见 `domain/schemas/agent_io.py`：`AgentTaskEnvelope`（含 `visible_context_policy`、
`resource_budget`、`allowed_tools`）与统一输出基座（status/summary/findings/unknowns/
human_review_recommended/output_schema_version）。

## 执行管线（`agents/runtime.py::AgentRunner.run`）

1. `build_context(policy=…)`：盲过滤 + 不可信内容包装 + 注入扫描标记；
2. 收集上下文内合法证据 ID 白名单；
3. 调用模型网关（`invoke_structured`，JSON schema 约束输出）；
4. Pydantic 校验（失败 → 修复一次 → 仍失败记 `AGENT_SCHEMA_INVALID`）；
5. **证据引用校验**：输出中所有 evidence/supports/challenges 引用必须在白名单内，
   无效引用剥离并记录 `evidence_ref_violations`；无法修复 → 硬失败；
6. 持久化 `AgentInvocation`（provider/model/prompt 版本/用量/可见性审计）+ `AgentOutput`。

## 模型网关（`model_gateway/gateway.py`）

- `OpenAICompatibleProvider`：`response_format=json_schema`；非法 JSON 自动修复一次；
  HTTP/解析错误 → `MODEL_PROVIDER_ERROR`（工作流显式阻断，不静默降级批判环节）。
- `LocalStubProvider`：离线确定性规则（`agents/stub_logic.py`），只重组输入、
  只引用上下文内 ID；所有调用在审计中标注 `local_stub/researchos-local-stub`。

## 冲突处理（§7.4）

不做多数票。理论/证据冲突以 `unresolved_conflict` 事件与双依据记录保留
（`node_theory_record` 中 challenged 状态 + 完整性门禁）；模型口头"测试通过"
不算数 —— 只有真实 run 结果进入指标表。

## Prompt 管理

Prompt 为版本化文件（`*.v1.md`），修改需更新版本号并重跑 `make eval-smoke`
（前提审查接受率/拒绝率回归）；运行时追加的输出契约后缀由 `AgentRunner` 统一注入，
不允许各角色自行放松引用规则。
