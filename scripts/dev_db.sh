#!/usr/bin/env bash
# 便携版 PostgreSQL 管理（start|stop|status）。可用 PG_HOME/PG_DATA/PG_PORT 覆盖。
set -u
PG_HOME="${PG_HOME:-/d/tmp/pg/pgsql}"
PG_DATA="${PG_DATA:-/d/tmp/pgdata}"
PG_PORT="${PG_PORT:-54329}"
LOG="${PG_LOG:-$PG_DATA/../pg.log}"

ctl() {
  local bin="$PG_HOME/bin/pg_ctl.exe"; [ -f "$bin" ] || bin="$PG_HOME/bin/pg_ctl"
  [ -x "$bin" ] || { echo "未找到 pg_ctl（$PG_HOME）；请安装 PostgreSQL 或用 docker compose up -d postgres"; exit 1; }
  "$bin" -D "$PG_DATA" "$@"
}

case "${1:-status}" in
  start)
    ctl -l "$LOG" -o "-p $PG_PORT -c listen_addresses=127.0.0.1" start &
    for i in $(seq 1 30); do
      "$PG_HOME/bin/pg_isready.exe" -h 127.0.0.1 -p "$PG_PORT" >/dev/null 2>&1 && { echo "PostgreSQL 就绪（:$PG_PORT）"; exit 0; }
      "$PG_HOME/bin/pg_isready" -h 127.0.0.1 -p "$PG_PORT" >/dev/null 2>&1 && { echo "PostgreSQL 就绪（:$PG_PORT）"; exit 0; }
      sleep 1
    done
    echo "启动超时，见 $LOG"; exit 1 ;;
  stop)   ctl stop -m fast ;;
  status) ctl status ;;
  *) echo "用法: $0 start|stop|status"; exit 1 ;;
esac
