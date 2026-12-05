# MCP 工具参考（18 个）

宿主 Agent 通过 MCP（stdio）调用。所有工具经同一服务层：角色校验、租户隔离、
科研门禁、审计——与 CLI/测试完全一致，无法绕过。

**审批转述约定**：凡带 `user_confirmation` 参数的工具，宿主必须先把风险/范围/成本
如实转述给用户，并提交用户原话；空确认被拒绝（`CONFIRMATION_REQUIRED`）。

## 证据与文献

| 工具 | 说明 |
|---|---|
| `search_research_evidence(query, project_id?, limit?)` | 混合检索 → EvidenceBundle（supporting/challenging/历史失败/未知/覆盖声明）。score 仅排序，非证据强度 |
| `get_paper_method_card(paper_id)` | 论文卡片：问题/贡献/前提/机制/局限，均带 span 出处与审核状态 |
| `import_paper_pdf(path, title?, doi?, arxiv_id?, authors?, year?)` | 导入本地 PDF（绝对路径），全流程解析/抽取/索引 |
| `find_prior_failures(project_id, idea, conditions_json?)` | 条件化失败记忆检索；重试需说明新证据/新条件/新机制 |

## 项目与契约

| 工具 | 说明 |
|---|---|
| `list_projects()` / `create_project(title, description?)` | 项目管理 |
| `get_research_contract(project_id)` | 当前批准版本 + 全部版本列表 |
| `save_research_contract(project_id, title, problem_statement?, objectives?, constraints_json?, stop_conditions?, approve?, user_confirmation?)` | 起草新版本；approve=true 冻结 |

## 双阶段盲审（核心）

| 工具 | 说明 |
|---|---|
| `begin_idea_audit(project_id, observed_problem, proposed_method?, measurement_json?, conditions_json?)` | 返回 blind_context + 12 项清单 + PremiseAudit schema。**拟议方法被服务端扣留**，本阶段响应不含它。应在无方案的子上下文中完成预审 |
| `submit_pre_audit(session_id, audit_json)` | 校验 schema + 证据引用（无效引用剥离并记录 `evidence_ref_violations`）；**此后才揭示**拟议方法并返回后审指令 |
| `submit_post_audit(session_id, audit_json, hypotheses_json?)` | 后审入库；候选假设以 pending_review 草稿落库；生成决策记录并完成会话 |

## 实验（门禁链）

| 工具 | 说明 |
|---|---|
| `propose_experiment_protocol(project_id, body_json, hypothesis_ids?)` | 协议草案（ProtocolBody schema；confirmatory 必须有主指标） |
| `approve_protocol(protocol_id, user_confirmation)` | 批准并冻结版本 |
| `request_experiment_execution(protocol_id, version, working_directory, command_json?, seeds?, backend?, run_config_json?, user_confirmation?)` | 未批准 → `PROTOCOL_APPROVAL_REQUIRED`；ssh/slurm → 只返回审批请求（R3）；`{seed}` 占位符逐种子替换 |
| `get_run_results(run_id)` | 刷新状态 + 指标（split/primary）+ 产物哈希 |
| `get_experiment_history(project_id)` | 运行历史 |
| `run_integrity_check(run_id)` | 8 项完整性检查；blocked 时结论不得升级 |

## 审批、决策与时间线

| 工具 | 说明 |
|---|---|
| `list_pending_approvals(project_id?)` | 待审批（风险等级/理由/成本），转述给用户 |
| `decide_approval(approval_id, decision, user_confirmation, note?)` | 决定；R4 默认拒绝；过期不可授权；自动恢复/阻断关联工作流 |
| `record_research_decision(project_id, subject, choice, rationale?, evidence_refs?, revisit_conditions?)` | 决策入库（可被未来检索） |
| `get_research_timeline(project_id, limit?)` | 工作流事件 + 领域动作统一时间线 |
| `get_hypothesis_context(hypothesis_id)` | 假设详情（前提/预测/证伪标准/状态/范围） |
| `resume_workflow(workflow_id)` | 推进/恢复工作流（幂等） |

## 错误契约

```json
{"error": {"code": "PROTOCOL_APPROVAL_REQUIRED", "message": "…",
           "recoverable": true, "details": {}, "suggested_action": "…"}}
```

错误码全集见 `packages/domain/errors.py`。
