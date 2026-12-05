# 科研政策（可执行规则，对应规格 §8.3、§9.3）

本文件描述**由代码强制执行**的规则（不是 Prompt 约定）。实现位置：
`packages/domain/policies/research_policy.py`、`packages/domain/policies/guards.py`、
`packages/experiments/integrity/checks.py`、`packages/appsvc/service.py`（唯一服务入口）。

## 风险等级与审批

| 等级 | 操作（action_type） | 执行规则 |
|---|---|---|
| R0 | `literature_search`, `db_read`, `draft_generate` | 自动执行，受 API 限流 |
| R1 | `knowledge_draft_create`, `protocol_draft`, `code_read_analysis`, `external_api_call` | 默认自动（项目可收紧）；产物标记 pending_review |
| R2 | `code_branch_write`, `local_sandbox_run`, `billed_external_api`, `contract_approval`, `protocol_approval` | 必须人工批准（或显式限额授权） |
| R3 | `remote_gpu_job`, `protocol_modify`, `conclusion_override`, `data_export_external`, `branch_merge` | 必须显式审批并记录理由；远程后端在服务层先查批准记录 |
| R4 | `data_delete`, `db_destructive`, `secret_access_extra` | 默认拒绝（`decide_approval` 直接拒绝），需独立管理权限+二次确认 |

- 审批记录含 `requested_by / reason / risk_level / cost_estimate / expires_at / decided_by`；
  **过期审批不能继续授权**（decide 时校验）。
- 批准特定实验不构成对以后同类实验的授权（每次执行独立走门禁）。

## 科研目标不可漂移

- Contract/Protocol 均为版本化对象：批准即冻结；修改必须产生新版本（`supersedes_id` 链）。
- 运行行固定 `protocol_version`；完整性检查 `protocol_version_match` 不一致 → **blocked**。
- 主指标实现文件在批准时登记 `implementation_hash`；运行沙箱内重新计算哈希比对，
  漂移 → **blocked**（AC-05）。
- Coding 路径发现需要改主指标/数据划分/预算时必须走 `POST /protocols/{id}/change-request`（R3）。

## 结论与证据

- 认识状态词表（非序数轴）：`proposed / reported / unverified / empirically_supported /
  theoretically_derived / challenged / inconclusive / invalidated_in_scope`。
- Claim 核验门禁：非用户陈述的 Claim 无可定位证据链接 → 不能 `human_verified`（422）。
- 状态更新必须带范围或理由：`invalidated_in_scope` 无 scope/rationale → 422（负结果 ≠ 普适证伪）。
- AI 生成假设/抽取默认 `pending_review`；只有人审或完整解释审批链才能提升状态。
- 完整性判定 blocked 时：运行事实保留，但 `node_belief_update` 抑制假设状态提升。

## 独立批判

- pre-design critic 的上下文由 `build_context(policy="blind_to_user_proposed_method")` 过滤：
  删除 `proposed_method*`/`proposal`/`user_preference` 等键并改写偏好表述；过滤记录写入
  `agent_invocations.context_visibility`（可用 SQL 审计）。
- Critic 不得无据反对：每个 medium+ 发现需要 evidence_refs 或标记 `hypothetical_risk`；
  合法输出包含 `supports_proceeding`（评测集含"合理提案不得被拒"对照，见 evals）。

## 资源与预算

- 协议 `resource_limits.gpu_hours` 即预算上限；远程/GPU 执行超出 → `EXECUTION_BUDGET_EXCEEDED`。
- 模型调用预算在 `AgentTaskEnvelope.resource_budget` 声明；模型不可用 → `MODEL_PROVIDER_ERROR`
  显式阻断，**不允许无声跳过批判审查**。

## 用户否决（override）

专家用户可强制推进：以 Decision(`override_reason`, `unresolved_risks`) 记录差异与风险；
未授权的执行限制仍然生效（override 不改变 R2+ 门禁）。
