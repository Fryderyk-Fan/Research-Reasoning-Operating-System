"""researchos CLI — plugin lifecycle entry points.

init     初始化本地环境（.env、迁移、本地工作区），打印 MCP 配置
serve    启动 MCP server（stdio，供 Claude Code/Cursor 等宿主接入）
worker   运行工作流守护进程（恢复挂起的外部作业等）
status   系统状态摘要（待审批/运行中/论文数等）
approve  列出或决定审批（批准/拒绝）
import   导入 PDF 到证据库
demo     运行完整科研闭环演示
doctor   环境自检
migrate  数据库迁移
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _load_env() -> None:
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())


def _ensure_paths() -> None:
    for p in (str(ROOT / "packages"),):
        if p not in sys.path:
            sys.path.insert(0, p)


async def _svc():
    from appsvc import ResearchOS, bootstrap_local
    from domain.db import get_session_factory

    session = get_session_factory()()
    auth = await bootstrap_local(session)
    return session, ResearchOS(session, auth)


# ------------------------------------------------------------------ commands
def cmd_init(args) -> int:
    _load_env()
    _ensure_paths()
    env_file = ROOT / ".env"
    if not env_file.exists():
        (ROOT / ".env.example").replace  # noqa: B018 (existence sanity)
        env_file.write_text((ROOT / ".env.example").read_text(encoding="utf-8"),
                            encoding="utf-8")
        print(f"[init] 已创建 {env_file}（按需编辑 DATABASE_URL / 模型配置）")
        _load_env()
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
        os.environ["DATABASE_URL_SYNC"] = args.database_url.replace(
            "+asyncpg", "+psycopg")

    print("[init] 检查数据库…")
    if not args.skip_migrate:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        try:
            command.upgrade(cfg, "head")
        except Exception as exc:
            print(f"[init] 迁移失败：{exc}\n"
                  f"  请先启动 PostgreSQL（scripts/dev_db.sh start）"
                  f"或在 .env 配置 DATABASE_URL")
            return 1
        print("[init] 迁移完成")

    async def _bootstrap():
        session, svc = await _svc()
        await session.commit()
        return svc.auth

    auth = asyncio.run(_bootstrap())
    print(f"[init] 本地工作区就绪：{auth.workspace.name}（角色 {auth.role}）")
    mcp_config = {
        "mcpServers": {
            "researchos": {
                "command": str(ROOT / ".venv" / "Scripts" / "python.exe"),
                "args": ["-m", "cli.main", "serve"],
                "cwd": str(ROOT),
                "env": {"RESEARCHOS_LOCAL_MODE": "1"},
            }
        }
    }
    print("\n[init] 把以下配置加入宿主 Agent 的 MCP 设置"
          "（Claude Code: 项目根 .mcp.json）：")
    print(json.dumps(mcp_config, indent=2, ensure_ascii=False))
    (ROOT / ".mcp.json").write_text(
        json.dumps(mcp_config, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[init] 已写入 {ROOT / '.mcp.json'}")
    return 0


def cmd_serve(args) -> int:
    _load_env()
    _ensure_paths()
    from mcpserver.server import main as mcp_main

    mcp_main()
    return 0


def cmd_worker(args) -> int:
    _load_env()
    _ensure_paths()
    from cli.worker import run_worker

    asyncio.run(run_worker(poll_seconds=args.poll_seconds))
    return 0


def cmd_status(args) -> int:
    _load_env()
    _ensure_paths()

    async def _run():
        session, svc = await _svc()
        approvals = await svc.list_approvals()
        jobs = await svc.list_jobs(limit=10)
        projects = await svc.list_projects()
        papers = await svc.list_papers(limit=200)
        await session.commit()
        return approvals, jobs, projects, papers

    try:
        approvals, jobs, projects, papers = asyncio.run(_run())
    except Exception as exc:
        print(f"[status] 数据库不可用：{exc}")
        return 1
    print(f"项目: {len(projects)} · 论文: {len(papers)} · "
          f"待审批: {len(approvals)}")
    for a in approvals[:5]:
        print(f"  [待审批 {a['risk_level']}] {a['action_type']}: "
              f"{a['reason'][:60]} (id={a['id'][:8]})")
    running = [j for j in jobs if j["status"] not in ("completed", "failed")]
    if running:
        print(f"进行中导入任务: {len(running)}")
    return 0


def cmd_approve(args) -> int:
    _load_env()
    _ensure_paths()

    async def _run():
        session, svc = await _svc()
        if not args.approval_id:
            approvals = await svc.list_approvals()
            await session.commit()
            if not approvals:
                print("没有待审批请求")
                return 0
            for a in approvals:
                print(f"[{a['risk_level']}] {a['action_type']}  id={a['id']}")
                print(f"    理由: {a['reason']}")
                print(f"    上下文: {json.dumps(a['context'], ensure_ascii=False)[:150]}")
            print("\n决定：researchos approve <id> [--reject] --note '理由'")
            return 0
        decision = "reject" if args.reject else "approve"
        result = await svc.decide_approval(
            args.approval_id, decision, note=args.note or "",
            user_confirmation=args.note or f"CLI {decision}")
        await session.commit()
        print(json.dumps(result, ensure_ascii=False))
        return 0

    return asyncio.run(_run())


def cmd_import(args) -> int:
    _load_env()
    _ensure_paths()
    path = Path(args.pdf)
    if not path.is_file():
        print(f"文件不存在: {path}")
        return 1
    metadata = None
    if args.title or args.doi or args.arxiv:
        metadata = {"title": args.title or path.stem, "doi": args.doi,
                    "arxiv_id": args.arxiv,
                    "authors": [a.strip() for a in (args.authors or "").split(",")
                                if a.strip()],
                    "year": args.year}
    metadata = {k: v for k, v in (metadata or {}).items() if v} or None

    async def _run():
        session, svc = await _svc()
        result = await svc.import_pdf(path.read_bytes(), path.name, metadata)
        await session.commit()
        return result

    result = asyncio.run(_run())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "completed" else 1


def cmd_demo(args) -> int:
    _load_env()
    _ensure_paths()
    from cli.demo import run_demo

    return asyncio.run(run_demo())


def cmd_doctor(args) -> int:
    _load_env()
    _ensure_paths()
    ok = True
    print("== ResearchOS doctor ==")
    # database
    async def _db():
        from domain.db import dispose_engine, get_engine
        from sqlalchemy import text

        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
            await dispose_engine()
            return True
        except Exception as exc:
            print(f"  数据库: ✗ {str(exc)[:120]}")
            print("    修复: bash scripts/dev_db.sh start 或配置 .env DATABASE_URL")
            return False

    db_ok = asyncio.run(_db())
    print(f"  数据库: {'✓' if db_ok else '✗'}")
    ok &= db_ok
    # model provider
    provider = os.environ.get("DEFAULT_MODEL_PROVIDER", "local_stub")
    note = "（离线确定性提供器；接真实模型见 docs/deployment.md）" \
        if provider == "local_stub" else ""
    print(f"  模型提供器: {provider} {note}")
    if provider == "openai_compatible" and not os.environ.get("MODEL_API_BASE_URL"):
        print("    ⚠ 缺少 MODEL_API_BASE_URL")
        ok = False
    # execution backends
    import shutil

    print(f"  本地执行: ✓ (沙箱 {os.environ.get('RUN_SANDBOX_ROOT', './data/runs')})")
    print(f"  Docker: {'可用' if shutil.which('docker') else '不可用（docker 后端将报 SOURCE_UNAVAILABLE）'}")
    # pdf fixture
    print(f"  示例论文: {'✓' if (ROOT / 'evals/fixtures/attention_is_all_you_need.pdf').exists() else '缺失'}")
    print("== 完成 ==" + ("" if ok else "（存在问题，见上）"))
    return 0 if ok else 1


def cmd_migrate(args) -> int:
    _load_env()
    _ensure_paths()
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    action = args.action
    if action == "upgrade":
        command.upgrade(cfg, "head")
    elif action == "current":
        command.current(cfg)
    elif action == "history":
        command.history(cfg)
    elif action == "downgrade":
        command.downgrade(cfg, "-1")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="researchos",
                                     description="ResearchOS 科研插件 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="初始化本地环境并输出 MCP 配置")
    p.add_argument("--database-url", default="")
    p.add_argument("--skip-migrate", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("serve", help="启动 MCP server（stdio）")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("worker", help="运行工作流守护进程")
    p.add_argument("--poll-seconds", type=float, default=2.0)
    p.set_defaults(func=cmd_worker)

    p = sub.add_parser("status", help="系统状态摘要")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("approve", help="列出/决定审批")
    p.add_argument("approval_id", nargs="?", default="")
    p.add_argument("--reject", action="store_true")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("import", help="导入 PDF")
    p.add_argument("pdf")
    p.add_argument("--title", default="")
    p.add_argument("--doi", default="")
    p.add_argument("--arxiv", default="")
    p.add_argument("--authors", default="")
    p.add_argument("--year", type=int, default=None)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("demo", help="运行完整科研闭环演示")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("doctor", help="环境自检")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("migrate", help="数据库迁移")
    p.add_argument("action", nargs="?", default="upgrade",
                   choices=["upgrade", "current", "history", "downgrade"])
    p.set_defaults(func=cmd_migrate)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
