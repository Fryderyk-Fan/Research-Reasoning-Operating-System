"""Database migration runner (wraps alembic; spec §16.7)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))


def main() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    args = sys.argv[1:] or ["upgrade", "head"]
    action = args[0]
    if action == "upgrade":
        command.upgrade(cfg, args[1] if len(args) > 1 else "head")
    elif action == "downgrade":
        command.downgrade(cfg, args[1] if len(args) > 1 else "-1")
    elif action == "revision":
        autogenerate = "--autogenerate" in args
        message = next((a.split("=", 1)[1] for a in args if a.startswith("-m=")), "auto")
        command.revision(cfg, autogenerate=autogenerate, message=message)
    elif action == "current":
        command.current(cfg)
    elif action == "history":
        command.history(cfg)
    else:
        raise SystemExit(f"未知迁移命令: {action}")


if __name__ == "__main__":
    main()
