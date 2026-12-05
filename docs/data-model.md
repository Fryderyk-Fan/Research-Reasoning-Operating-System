# 数据模型（对应规格 §5）

PostgreSQL 是唯一事实源。43 张表由 Alembic 管理（`migrations/versions/`）。
完整字段见 `packages/domain/models.py`（与本文同步维护）。

## 分层

**身份/权限**：`users` `api_keys` `workspaces` `workspace_members`（角色枚举 owner/admin/editor/reviewer/viewer）

**研究组织**：`research_projects` → `research_contracts`（版本唯一约束，批准冻结）→
`research_branches`（parent/fork/base_contract_version/status+reopen_conditions）→
`research_questions` / `observations`

**科学知识**：`hypotheses`（版本+scope+证伪标准）`assumptions`（explicitness）`methods`
`mechanisms` `scientific_claims`（origin_type/epistemic_status/review_status/scope GIN）
`scientific_evidence`（locator GIN、content_hash）`claim_evidence_relations`
（supports/challenges/qualifies/mentions/requires/unknown，三元唯一）
`failure_modes` `failure_cases`（条件化失败记忆）`decisions`（supersedes/override）
`knowledge_entities` `knowledge_edges`

**文献**：`papers`（workspace 内 DOI/arXiv 唯一）`documents`（sha256 内容寻址、不可覆盖）
`document_spans`（页码/偏移/类型/parse_quality + `text_tsv` 触发器维护的 FTS 向量）
`ingestion_jobs`（分阶段状态/重试/历史）

**实验**：`experiment_protocols`（protocol_key+version 唯一；批准冻结）
`experiment_runs`（幂等键唯一；绑定 protocol_version/code_ref/data_ref/environment 哈希）
`run_metrics`（split/primary 标记）`run_artifacts`（内容哈希）
`integrity_reports`（verdict + 逐项检查）`experiment_interpretations`（观测/支持/不可支持分离）

**工作流**：`workflow_instances`（checkpoint/context JSONB、幂等键）
`workflow_events`（实例内序号唯一，追加写）`agent_invocations`（provider/prompt 版本/
context_visibility/用量）`agent_outputs`（schema 校验结果）

**平台**：`approval_requests`（风险等级/过期/决定）`audit_logs`（追加写）
`idempotency_keys` `model_profiles` `execution_profiles` `embedding_records`
（向量索引行）`secret_records`（Fernet 加密）

## 共同字段与约束

- 科研实体统一携带：`origin_type / review_status / scope / limitations / source_refs`（§5.2）。
- 高频关系用外键+关联表；JSONB 仅用于可扩展属性与证据条件（§5.3）。
- 事件追加写：更正以新事件表达，不删除历史（§5.4）；`UNIQUE(workflow_id, sequence_no)`。
- 乐观锁：Contract/Protocol 用 (key, version) 唯一约束表达；请求侧 `expected_version` 校验。

## 迁移

```bash
python scripts/migrate.py upgrade            # 应用
python scripts/migrate.py revision --autogenerate -m="..."  # 新迁移
```

迁移 0001 含 FTS 触发器（`document_spans_tsv_trigger`）；0002 将论文唯一性改为
(workspace_id, doi/arxiv_id)。
