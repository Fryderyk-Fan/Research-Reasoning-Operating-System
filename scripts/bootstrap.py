"""Bootstrap: create venv, install deps, prepare config (spec §16.3).

Equivalent to `make bootstrap`. Never touches anything outside the repo except
the package caches you configure via PIP_CACHE_DIR / npm_config_cache.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(cmd: list[str], **kw) -> None:
    print(f"$ {' '.join(cmd)}")
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def main() -> None:
    venv = ROOT / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        run([sys.executable, "-m", "venv", str(venv)])
    run([str(python), "-m", "pip", "install", "-e", ".[dev]"])
    if shutil.which("npm"):
        run(["npm", "install", "--no-audit", "--no-fund"], shell=os.name == "nt")
    else:
        print("!! npm 不可用：跳过前端依赖安装（apps/web）")
    if not (ROOT / ".env").exists():
        shutil.copy(ROOT / ".env.example", ROOT / ".env")
        print("已创建 .env（请编辑数据库与模型配置）")
    print("\n完成。下一步：")
    print("  1. 启动 PostgreSQL（docker compose up -d postgres 或便携版）")
    print("  2. python scripts/migrate.py upgrade")
    print("  3. python scripts/demo_workflow.py   # 端到端演示")
    print("  4. uvicorn app.main:app --app-dir services/api  # API 服务")


if __name__ == "__main__":
    main()
