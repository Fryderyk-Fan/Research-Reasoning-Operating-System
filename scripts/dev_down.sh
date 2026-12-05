#!/usr/bin/env bash
# ResearchOS 一键停止。默认停止 API/Worker/前端；--with-db 同时停止数据库。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIDS="$ROOT/data/pids"
WITH_DB=0
[ "${1:-}" = "--with-db" ] && WITH_DB=1

say() { printf '\033[1;32m[ResearchOS]\033[0m %s\n' "$*"; }

stop_one() {
  local name="$1" pidfile="$PIDS/$1.pid"
  [ -f "$pidfile" ] || { say "$name 未在运行（无 PID 文件）"; return 0; }
  local pid; pid="$(cat "$pidfile")"
  if kill -0 "$pid" 2>/dev/null; then
    # Windows: taskkill /T 杀整棵进程树（npm/node 子进程）；POSIX: kill
    if command -v taskkill >/dev/null 2>&1; then
      taskkill //F //T //PID "$pid" >/dev/null 2>&1 || kill "$pid" 2>/dev/null
    else
      kill "$pid" 2>/dev/null
    fi
    say "$name 已停止（PID $pid）"
  else
    say "$name 已不在运行"
  fi
  rm -f "$pidfile"
}

stop_one web
stop_one worker
stop_one api

# 兜底：npm/node 可能留下孤儿进程，按端口清理（仅 Windows 的 taskkill 可用时）
kill_by_port() {
  local port="$1"
  command -v netstat >/dev/null 2>&1 || return 0
  command -v taskkill >/dev/null 2>&1 || return 0
  for pid in $(netstat -ano 2>/dev/null | grep -E "LISTENING" \
               | grep -E "[:.]($port) " | awk '{print $NF}' | sort -u); do
    taskkill //F //T //PID "$pid" >/dev/null 2>&1 \
      && say "已按端口 $port 清理残留进程（PID $pid）"
  done
}
kill_by_port 5173
kill_by_port 8000

if [ "$WITH_DB" = "1" ]; then
  PG_HOME="${PG_HOME:-/d/tmp/pg/pgsql}"
  PG_DATA="${PG_DATA:-/d/tmp/pgdata}"
  PG_CTL="$PG_HOME/bin/pg_ctl.exe"; [ -f "$PG_CTL" ] || PG_CTL="$PG_HOME/bin/pg_ctl"
  if [ -x "$PG_CTL" ]; then
    "$PG_CTL" -D "$PG_DATA" stop -m fast >/dev/null 2>&1 && say "PostgreSQL 已停止"
  else
    docker compose -f "$ROOT/docker-compose.yml" stop postgres 2>/dev/null \
      && say "docker PostgreSQL 已停止"
  fi
fi

say "完成。"
