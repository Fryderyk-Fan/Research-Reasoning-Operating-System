# 部署与配置

## 本地（插件模式）

```bash
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
bash scripts/dev_db.sh start        # 便携 PG；或 docker compose up -d postgres
.venv/Scripts/python -m cli.main init      # 迁移 + 本地工作区 + .mcp.json
.venv/Scripts/python -m cli.main serve     # MCP stdio（宿主接入点）
.venv/Scripts/python -m cli.main worker    # 可选：长任务守护进程
```

`init` 生成的 `.mcp.json` 即宿主配置。Claude Code 直接读取项目根 `.mcp.json`；
其他宿主把 `mcpServers.researchos` 段并入其 MCP 设置。

## 环境变量（.env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URL` / `DATABASE_URL_SYNC` | 本机 54329 便携库 | 任何 PostgreSQL 均可 |
| `DEFAULT_MODEL_PROVIDER` | `local_stub` | `openai_compatible` 接真实模型 |
| `MODEL_API_BASE_URL/KEY/NAME` | 空 | OpenAI 兼容端点 |
| `EMBEDDING_PROVIDER` | hashing | `openai_compatible` 换神经向量 |
| `VECTOR_INDEX_BACKEND` | `pg_numpy` | `qdrant`（配 `QDRANT_URL`） |
| `OBJECT_STORE_PATH` | `./data/object-store` | 内容寻址对象存储 |
| `RUN_SANDBOX_ROOT` | `./data/runs` | 执行沙箱根目录 |
| `RESEARCHOS_LOCAL_MODE` | `1` | stdio 本地信任；`0` 时工具需 api_key |
| `ZOTERO_API_KEY/LIBRARY_ID`、`OPENALEX_CONTACT_EMAIL` | 空 | 未配置时相应功能报 `SOURCE_UNAVAILABLE` |
| `ENABLE_DOCKER/SSH/SLURM_EXECUTION` | `false` | 远程后端为 R3 审批门禁 |

## 执行后端

- **local**：沙箱副本 + 环境清洗 + 超时进程树终止；网络不在 OS 层隔离（需隔离用 docker）。
- **docker**：`--network none --read-only` 非 root 限额容器；守护进程不可达 → 明确报错。
- **ssh / slurm**：R3 审批后使用；命令构造与状态解析有合同测试，实机验证为待办。

## 备份 / 恢复 / 重建

```bash
python scripts/backup.py     # pg_dump + 对象存储归档 + sha256 清单
python scripts/reindex.py    # 索引为派生数据，可随时重建
```

## 故障速查

| 症状 | 处理 |
|---|---|
| MCP 工具报数据库错误 | `researchos doctor`；`bash scripts/dev_db.sh start` |
| 执行工作流停在 waiting_for_external_job | `researchos worker` 常驻，或 `resume_workflow` 工具（幂等） |
| 模型错误 `MODEL_PROVIDER_ERROR` | 检查 MODEL_API_*；工作流可 resume |
| 导入失败 | `researchos status` 看任务阶段错误；`retry_job` |
