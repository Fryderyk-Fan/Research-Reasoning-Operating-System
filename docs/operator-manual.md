# 运维手册

## 日常运行

| 任务 | 命令 |
|---|---|
| 启动 API | `uvicorn app.main:app --app-dir services/api --host 0.0.0.0 --port 8000` |
| 启动 Worker | `python services/workers/main.py`（`WORKER_POLL_SECONDS` 默认 2s） |
| 启动前端 | `npm run dev`（开发）/ `npm run build` 后由任意静态服务器托管 `apps/web/dist` |
| 启动 MCP | `RESEARCHOS_MCP_API_KEY=ros_... python services/mcp/server.py`（stdio） |
| 健康检查 | `GET /api/v1/health/live`（进程）· `GET /api/v1/health/ready`（DB/索引/模型配置） |

## 监控要点（§16.6）

结构化日志（JSON）含 `request_id / workflow_id / task_id / run_id`；重点指标可直接 SQL：
- 检索延迟/命中率：`agent_invocations.duration_ms`（role=literature_evidence）
- 解析成功率：`ingestion_jobs.stage_status` 分布
- Agent schema 通过率：`agent_outputs.validation`
- 待审批数：`approval_requests where decision='pending'`
- 运行失败率：`experiment_runs.state`
- 卡死任务：`workflow_instances.status='running'` 且 `updated_at` 过旧 → 重启 worker 后以 checkpoint 恢复

## 故障处理

| 症状 | 处理 |
|---|---|
| `MODEL_PROVIDER_ERROR` 频发 | 检查 `MODEL_API_BASE_URL/KEY`；工作流停在失败节点，修复后 `POST /workflows/{id}/resume` |
| 工作流 waiting_for_external_job 不动 | 确认 worker 运行；或手动 `POST /workflows/{id}/resume`（幂等，不会重复提交作业） |
| 导入任务 failed | `GET /jobs/{id}` 查看 stage_history.error；修复后 `POST /jobs/{id}/retry`（分阶段重入） |
| 数据库迁移漂移 | `python scripts/migrate.py current` 对比 `history`；禁止手改已应用迁移 |
| 索引损坏/换嵌入模型 | `python scripts/reindex.py`（索引为派生数据） |
| 备份恢复 | 见 docs/deployment.md「备份 / 恢复」；恢复后 `reindex.py` + 校验运行中远程作业状态 |

## 安全运维

- `.env` 不入库；`AUTH_SECRET`/`CREDENTIAL_ENCRYPTION_KEY` 生产必须显式设置强随机值。
- 首次启动检查清单：默认密码已改、`ALLOW_LOCAL_DEV_AUTH` 按需要关闭、执行后端开关
  （`ENABLE_DOCKER/SSH/SLURM_EXECUTION`）最小化、`DEFAULT_MAX_GPU_HOURS=0` 起步。
- 审计导出：`GET /settings/audit-logs`（approver 角色）；审计表追加写，勿手工 UPDATE。
- 用户删除数据请求：归档项目（`/projects/{id}/archive`）；物理删除为 R4（默认拒绝），
  需管理流程并处理派生索引与共享引用。

## 升级流程

1. 备份（`scripts/backup.py`）→ 2. `migrate.py upgrade` → 3. `make test` + `make eval-smoke`
→ 4. 滚动重启 api/worker。Prompt 或检索器变更必须重跑 evals 并对比报告（§18.5）。
