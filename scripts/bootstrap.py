"""Bootstrap: 创建 venv 并安装依赖（等价于 make bootstrap）。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(cmd: list[str]) -> None:
    print(f"$ {' '.join(cmd)}")
    subprocess.run(cmd, check=True, cwd=ROOT)


def main() -> None:
    venv = ROOT / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        run([sys.executable, "-m", "venv", str(venv)])
    run([str(python), "-m", "pip", "install", "-e", ".[dev]"])
    print("\n完成。下一步：")
    print("  bash scripts/dev_db.sh start      # 启动数据库（或 docker compose up -d postgres）")
    print(f"  {python} -m cli.main init          # 迁移 + 本地工作区 + MCP 配置")
    print(f"  {python} -m cli.main demo          # 端到端演示")


if __name__ == "__main__":
    main()
