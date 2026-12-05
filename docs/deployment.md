# 部署与远程执行

## 本地开发（Windows/macOS/Linux）

```bash
cp .env.example .env
python scripts/bootstrap.py
# PostgreSQL：docker compose up -d postgres，或任何可达实例（便携版亦可）
python scripts/migrate.py upgrade
uvicorn app.main:app --app-dir services/api --reload
python services/workers/main.py     # 可选：独立 worker（API 内也可同步驱动）
npm run dev
```

依赖缺失时的行为：数据库不可达 → `/health/ready` 报 error；Docker 守护进程不可达 →
docker 后端提交返回 `SOURCE_UNAVAILABLE`（绝不伪造成功）；模型未配置 → local_stub（明确标注）。

## Docker Compose（推荐部署）

```bash
docker compose up -d postgres api worker web       # 基础栈
docker compose --profile qdrant up -d qdrant       # 可选向量库（VECTOR_INDEX_BACKEND=qdrant）
docker compose --profile mlflow up -d mlflow       # 可选实验跟踪
```

## 执行后端

### local（默认）
沙箱目录 `RUN_SANDBOX_ROOT/<run_id>/work`（仓库副本，不写回源目录）；环境变量白名单+秘密清洗；
超时进程树终止。**网络不在 OS 层隔离** —— 需要网络隔离请用 docker 后端（适配器自述
`describe_isolation()` 如实说明）。

### docker
```dotenv
ENABLE_DOCKER_EXECUTION=true
```
容器参数（`DockerAdapter.build_run_argv`，单元测试锁定）：`--network none --read-only
--user 65534:65534 --memory/--cpus 限额 -v repo:/repo:ro -v outputs:/outputs:rw`；
秘密形态的环境变量不转发。守护进程不可达 → 明确报错。

### ssh（R3，需审批）
`ExecutionProfile.config = {host, user, key_path, port, remote_root}`；
流程：打包代码（sha256 清单）→ sftp 上传 → nohup 启动 + pid 文件 → 轮询 → 取回日志/产物。
网络中断后按 pid/exit_code 文件恢复轮询，不重复启动。

### slurm（R3，需审批）
`ExecutionProfile.config = {partition, account, gpus, cpus, mem, walltime}`；
`render_sbatch_script` 生成提交脚本；`squeue %T` / `sacct State,ExitCode` 解析映射到
run 状态（录制输出单测）。可经 SSH 跳板提交（`SlurmAdapter(via_ssh=...)`）。

## 模型与嵌入

| 环境变量 | 说明 |
|---|---|
| `DEFAULT_MODEL_PROVIDER` | `local_stub`（默认，离线确定性）/ `openai_compatible` |
| `MODEL_API_BASE_URL` `MODEL_API_KEY` `DEFAULT_MODEL_NAME` | OpenAI 兼容端点 |
| `EMBEDDING_PROVIDER` | 空=hashing（离线）/ `openai_compatible` |
| `VECTOR_INDEX_BACKEND` | `pg_numpy`（默认）/ `qdrant`（需 `QDRANT_URL`） |

## 外部文献源

`ZOTERO_API_KEY/ZOTERO_LIBRARY_ID`、`OPENALEX_CONTACT_EMAIL`、`SEMANTIC_SCHOLAR_API_KEY`。
未配置时相应端点返回 `SOURCE_UNAVAILABLE` 与配置指引；外部检索结果标记
`external_unverified`，须导入核验后才能作为证据引用。

## 备份 / 恢复 / 重建索引

```bash
python scripts/backup.py     # pg_dump + 对象存储归档 + sha256 清单
pg_restore -d researchos data/backups/<ts>/database.dump
python scripts/reindex.py    # 向量索引为派生数据，随时可重建
```

## 无 make 环境

Makefile 每个目标对应 `scripts/*.py` 或 pytest/npm 命令（见 Makefile 注释与 README）。
