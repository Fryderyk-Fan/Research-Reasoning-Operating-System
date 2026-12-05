---
name: researchos
description: 科研证据、独立批判与实验门禁。当用户提出科研想法/模型改法、要求查文献证据、设计或运行实验、回顾研究决策时使用。提供双阶段盲审、证据检索（带原文定位）、失败记忆与协议化实验执行。
---

# ResearchOS 科研工作流（宿主 Agent 指南）

ResearchOS 通过 MCP 工具提供**证据、记忆与门禁**；你（宿主 Agent）负责推理。
核心原则：科学结论必须引用工具返回的 evidence_id；证据不足就说不足。

## 前置检查

先调用 `list_projects`。若报错数据库不可用，提示用户运行
`researchos doctor`（或 `bash scripts/dev_db.sh start && researchos init`）。

## 场景 1：用户提出模型改法 / 科研 Idea（最重要）

**必须走双阶段盲审，不要直接给实现建议**：

1. `begin_idea_audit(project_id, observed_problem, proposed_method)` —
   返回 blind_context（问题+观测+证据包+历史失败）、12 项检查清单和输出 schema。
   拟议方法已被服务端扣留。
2. **盲审必须在与用户方案隔离的上下文中完成**：用 Task/subagent 派生一个
   子代理，只把 blind_context 交给它（不要附带用户的拟议方法或你的倾向），
   让它按 schema 输出 PremiseAudit JSON。每个中高危发现必须引用
   blind_context 中真实存在的 evidence_id，否则服务端会剥离并记违规。
3. `submit_pre_audit(session_id, audit_json)` — 服务端校验并**此后才揭示**
   拟议方法，返回 pre_audit 与 revealed_proposal。
4. 在当前上下文做后审（机制匹配/额外假设/更简单竞争解释/无效条件），
   连同候选假设数组调用 `submit_post_audit(session_id, audit_json, hypotheses_json)`。
5. 把两阶段结论、证据引用、历史失败（若有）如实转述给用户，由用户决定下一步。

## 场景 2：查文献证据

`search_research_evidence(query, project_id)` → 引用时保留 page/span 定位；
coverage/retrieval_notes 声明了检索缺口，转述时不得隐瞒
（"未检索到反例"≠"没有反例"）。库中没有的论文先用
`import_paper_pdf(path, ...)` 导入；外部检索结果标记 external_unverified，
未经导入核验不得作为论据。

## 场景 3：实验

1. `propose_experiment_protocol(project_id, body_json)` — 协议必须含主指标
   （含实现文件与哈希）、预注册种子、对照、判定准则与 command_template（{seed} 占位）。
2. 把协议要点转述给用户；用户明确同意后 `approve_protocol(protocol_id,
   user_confirmation="用户原话")`。
3. `request_experiment_execution(...)`（同样需 user_confirmation）。
   未批准协议会被服务端拒绝（PROTOCOL_APPROVAL_REQUIRED）——不要尝试绕过。
4. `get_run_results(run_id)` 轮询；完成后 `run_integrity_check(run_id)`；
   verdict=blocked 时如实报告违规项，**不得**把结果当作支持结论。
5. 负结果会被写入失败记忆；未来相似 Idea 的预审会自动召回。

## 场景 4：决策与回顾

- 重大取舍用 `record_research_decision`（依据、被否选项、复议条件）。
- `get_research_timeline(project_id)` 回顾历史；`find_prior_failures` 在
  推荐任何方法前主动查一次。

## 审批转述规则

凡需要 user_confirmation 的工具：先把风险等级、影响范围、成本如实转述给用户，
得到明确答复后**引用用户原话**提交。不要替用户编造确认。
