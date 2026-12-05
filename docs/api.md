# API 概要（对应规格 §13）

前缀 `/api/v1`；OpenAPI 自动生成于 `/api/openapi.json`（Swagger UI `/api/docs`）。
认证：`Authorization: Bearer <token>`（`/auth/register|login`）或 `X-API-Key`（MCP/脚本）；
SSE 可用 `?access_token=`。写操作要求 editor+ 角色；审批要求 owner/admin/reviewer。

## 端点总表

| 域 | 端点 |
|---|---|
| 认证 | `POST /auth/register` `POST /auth/login` `GET /auth/me` `POST/GET/DELETE /auth/api-keys` |
| 项目 | `POST/GET /projects` `GET /projects/{id}` `POST /projects/{id}/archive` `POST /projects/{id}/questions` `POST /projects/{id}/observations` |
| Contract | `POST/GET /projects/{id}/contracts` `GET /contracts/{id}` `POST /contracts/{id}/submit-review` `POST /contracts/{id}/approve` `GET /contracts/{a}/diff/{b}` |
| 分支 | `GET/POST /projects/{id}/branches` `POST /branches/{id}/status` `POST /branches/{id}/merge-proposal` |
| 文献 | `POST /documents/import`(multipart,202) `POST /sources/resolve` `POST /sources/zotero/sync` `GET /external/search` `GET /documents/{id}/spans` `GET /papers` `GET /papers/{id}` |
| 证据 | `POST /evidence/search`（EvidenceBundle） `GET /evidence/{id}` `GET /projects/{id}/graph` |
| Claims | `POST /claims` `POST /claims/{id}/review` `GET /claims` `GET /claims/{id}/evidence` |
| 科研工作流 | `POST /research/idea-audits` `POST /research/theory-investigations` `POST /research/hypothesis-proposals` `POST /research/experiment-designs` `POST /research/executions` `POST /research/interpretations` `POST /research/decision-reviews`（全部 202 + WorkflowRef，支持 `Idempotency-Key`） |
| 工作流 | `GET /workflows/{id}` `POST /workflows/{id}/cancel` `POST /workflows/{id}/resume` `GET /workflows/{id}/events` `GET /workflows/{id}/stream`(SSE) `GET /workflows/{id}/audit` |
| 实验 | `POST/GET /protocols` `GET /protocols/{id}` `POST /protocols/{id}/submit-approval|approve|change-request` `GET /runs` `GET /runs/{id}` `GET /runs/{id}/metrics|artifacts|logs` `POST /runs/{id}/cancel|refresh|integrity-check` `GET /integrity-reports` `GET /interpretations` `POST /interpretations/{id}/review` `GET /projects/{id}/failures` `GET/POST /projects/{id}/decisions` |
| 审批 | `GET /approvals` `POST /approvals/{id}/decide`（过期 409；R4 默认拒绝；工作流绑定审批自动恢复/阻断） |
| 任务 | `GET /jobs` `GET /jobs/{id}` `POST /jobs/{id}/retry` |
| 设置 | `GET /settings/model-profiles` `GET /settings/execution-profiles` `GET /settings/audit-logs` |
| 健康 | `GET /health/live` `GET /health/ready` |

## 错误契约（§13.4）

```json
{"error": {"code": "PROTOCOL_APPROVAL_REQUIRED", "message": "...",
           "details": {...}, "recoverable": true,
           "suggested_action": "submit_approval_request"},
 "request_id": "req_..."}
```

错误码枚举见 `packages/domain/errors.py`（含规格要求的全部代码 + RATE_LIMITED /
IDEMPOTENCY_CONFLICT / NOT_FOUND）。

## 事件流（§13.3）

`GET /workflows/{id}/stream?after_sequence=N`：SSE，事件含单调 `sequence`（前端据此去重）；
终态后发送 `stream_end`。非幂等动作一律走 REST 命令端点，不经事件流。
