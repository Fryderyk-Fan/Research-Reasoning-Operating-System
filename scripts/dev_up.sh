#!/usr/bin/env bash
# =============================================================================
# ResearchOS 一键启动（Git Bash / Linux / macOS）
#
#   bash scripts/dev_up.sh            # 启动全部：数据库→迁移→API→Worker→前端
#   bash scripts/dev_up.sh --no-web   # 只启动后端（数据库+API+Worker）
#   bash scripts/dev_down.sh          # 停止全部（--with-db 连数据库一起停）
#
# 首次运行会自动：创建 .env、安装后端依赖(.venv)、安装前端依赖。
# 日志: data/logs/*.log    PID: data/pids/*.pid
# =============================================================================
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

WITH_WEB=1
[ "${1:-}" = "--no-web" ] && WITH_WEB=0

PY="$ROOT/.venv/Scripts/python.exe"          # Windows venv
[ -f "$PY" ] || PY="$ROOT/.venv/bin/python"  # POSIX venv

LOGS="$ROOT/data/logs"; PIDS="$ROOT/data/pids"
mkdir -p "$LOGS" "$PIDS" "$ROOT/data/object-store" "$ROOT/data/runs"

# 便携版 PostgreSQL（本机开发）；也可用 Docker 或任意远程库（改 .env 即可）
PG_HOME="${PG_HOME:-/d/tmp/pg/pgsql}"
PG_DATA="${PG_DATA:-/d/tmp/pgdata}"
PG_PORT="${PG_PORT:-54329}"

say()  { printf '\033[1;32m[ResearchOS]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[ResearchOS]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[ResearchOS] %s\033[0m\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------- 0. 首次运行
if [ ! -f .env ]; then
  cp .env.example .env
  warn "已创建 .env（默认指向本机便携数据库；按需编辑模型/外部服务配置）"
fi
set -a; source .env; set +a

if [ ! -x "$PY" ]; then
  say "首次运行：创建虚拟环境并安装后端依赖（约 2-5 分钟）…"
  python -m venv .venv || die "创建 venv 失败（需要 Python ≥3.11）"
  "$PY" -m pip install -e ".[dev]" || die "后端依赖安装失败"
fi

# ------------------------------------------------------- 1. PostgreSQL
pg_ready() { "$PG_HOME/bin/pg_isready.exe" -h 127.0.0.1 -p "$PG_PORT" >/dev/null 2>&1 \
             || "$PG_HOME/bin/pg_isready" -h 127.0.0.1 -p "$PG_PORT" >/dev/null 2>&1; }

if pg_ready; then
  say "PostgreSQL 已在运行（端口 $PG_PORT）"
elif [ -x "$PG_HOME/bin/pg_ctl.exe" ] || [ -x "$PG_HOME/bin/pg_ctl" ]; then
  say "启动便携版 PostgreSQL（$PG_DATA，端口 $PG_PORT）…"
  PG_CTL="$PG_HOME/bin/pg_ctl.exe"; [ -f "$PG_CTL" ] || PG_CTL="$PG_HOME/bin/pg_ctl"
  "$PG_CTL" -D "$PG_DATA" -l "$LOGS/pg.log" \
      -o "-p $PG_PORT -c listen_addresses=127.0.0.1" start >>"$LOGS/pg.log" 2>&1 &
  for i in $(seq 1 30); do pg_ready && break; sleep 1; done
  pg_ready || die "PostgreSQL 启动失败，见 data/logs/pg.log"
  say "PostgreSQL 已就绪"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  say "使用 docker compose 启动 PostgreSQL…"
  docker compose up -d postgres || die "docker compose 启动失败"
  sleep 5
else
  die "未找到可用的 PostgreSQL：请启动数据库，或在 .env 中把 DATABASE_URL 指向已有实例"
fi

# ------------------------------------------------------------- 2. 迁移
say "应用数据库迁移…"
"$PY" scripts/migrate.py upgrade || die "迁移失败"

# ------------------------------------------------------------ 3. 服务进程
start_bg() {  # start_bg <name> <cmd...>
  local name="$1"; shift
  local pidfile="$PIDS/$name.pid"
  if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
    say "$name 已在运行（PID $(cat "$pidfile")）"; return 0
  fi
  "$@" >>"$LOGS/$name.log" 2>&1 &
  echo $! >"$pidfile"
  say "$name 已启动（PID $!，日志 data/logs/$name.log）"
}

say "启动 API（:8000）…"
start_bg api "$PY" -m uvicorn app.main:app --app-dir services/api \
         --host 0.0.0.0 --port 8000

say "启动工作流 Worker…"
start_bg worker "$PY" services/workers/main.py

if [ "$WITH_WEB" = "1" ]; then
  if [ ! -d node_modules ]; then
    say "首次运行：安装前端依赖（约 2-4 分钟）…"
    npm install --no-audit --no-fund || die "前端依赖安装失败"
  fi
  say "启动前端（:5173）…"
  start_bg web npm run dev
fi

# ------------------------------------------------------------ 4. 健康检查
say "等待服务就绪…"
API_OK=0
for i in $(seq 1 45); do
  if curl -sf http://127.0.0.1:8000/api/v1/health/ready >/dev/null 2>&1; then API_OK=1; break; fi
  sleep 1
done
[ "$API_OK" = "1" ] && say "API 就绪 ✓  http://localhost:8000/api/docs" \
                    || warn "API 未在 45s 内就绪，查看 data/logs/api.log"

if [ "$WITH_WEB" = "1" ]; then
  WEB_OK=0
  for i in $(seq 1 45); do
    # Vite 可能只绑 localhost 的 IPv6(::1)，两个地址都试
    if curl -sf http://localhost:5173 >/dev/null 2>&1 \
       || curl -sf http://127.0.0.1:5173 >/dev/null 2>&1; then WEB_OK=1; break; fi
    sleep 1
  done
  [ "$WEB_OK" = "1" ] && say "前端就绪 ✓  http://localhost:5173" \
                      || warn "前端未在 45s 内就绪，查看 data/logs/web.log"
fi

cat <<EOF

$(say "全部启动完成")
  前端工作台   http://localhost:5173
  API 文档     http://localhost:8000/api/docs
  健康检查     http://localhost:8000/api/v1/health/ready

  跑一遍完整演示：  $PY scripts/demo_workflow.py
  查看日志：        tail -f data/logs/api.log
  停止全部：        bash scripts/dev_down.sh          （--with-db 连数据库一起停）
EOF
