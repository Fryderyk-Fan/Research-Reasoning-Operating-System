"""Backup: pg_dump + object store archive + manifest with hashes (§16.7)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    backup_dir = ROOT / "data" / "backups" / time.strftime("%Y%m%d-%H%M%S")
    backup_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": {}}

    # 1. database dump (custom format)
    db_url = os.environ.get("DATABASE_URL_SYNC",
                            "postgresql+psycopg://researchos:change_me@localhost:5432/researchos")
    # convert SQLAlchemy URL to libpq URL
    libpq = db_url.replace("postgresql+psycopg://", "postgresql://")
    dump_path = backup_dir / "database.dump"
    pg_dump = shutil.which("pg_dump") or os.environ.get("PG_DUMP", "pg_dump")
    try:
        subprocess.run([pg_dump, "-Fc", "-f", str(dump_path), libpq], check=True,
                       capture_output=True, timeout=600)
        manifest["files"]["database.dump"] = hashlib.sha256(
            dump_path.read_bytes()).hexdigest()
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        manifest["database_error"] = f"pg_dump 不可用或失败: {exc}；请配置 PG_DUMP 路径"
        print(manifest["database_error"])

    # 2. object store archive
    store = Path(os.environ.get("OBJECT_STORE_PATH", "./data/object-store"))
    if store.exists():
        archive = shutil.make_archive(str(backup_dir / "object-store"), "zip", store)
        manifest["files"]["object-store.zip"] = hashlib.sha256(
            Path(archive).read_bytes()).hexdigest()

    # 3. note on rebuildable indexes
    manifest["indexes"] = "向量/全文索引可从数据库重建（scripts/reindex.py），不纳入备份"
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"备份完成: {backup_dir}")
    print("恢复: pg_restore -d <db> database.dump；解压 object-store.zip 到 OBJECT_STORE_PATH")


if __name__ == "__main__":
    main()
