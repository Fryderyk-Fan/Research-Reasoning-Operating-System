"""Content-addressed object store (filesystem backend; S3-compatible optional).

Originals are immutable: writes are keyed by sha256; overwrites never occur.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import BinaryIO, Protocol


class ObjectStore(Protocol):
    async def put_bytes(self, data: bytes, *, suffix: str = "") -> str: ...
    async def put_file(self, path: Path) -> str: ...
    async def get_bytes(self, uri: str) -> bytes: ...
    def resolve(self, uri: str) -> Path: ...


class FilesystemObjectStore:
    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or os.environ.get("OBJECT_STORE_PATH", "./data/object-store"))
        self.root.mkdir(parents=True, exist_ok=True)

    def _uri_for(self, digest: str, suffix: str) -> str:
        return f"fs://{digest[:2]}/{digest}{suffix}"

    def resolve(self, uri: str) -> Path:
        if not uri.startswith("fs://"):
            raise ValueError(f"非本对象存储 URI: {uri}")
        return self.root / uri[len("fs://"):]

    async def put_bytes(self, data: bytes, *, suffix: str = "") -> str:
        digest = hashlib.sha256(data).hexdigest()
        uri = self._uri_for(digest, suffix)
        path = self.resolve(uri)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():  # immutability: identical content, same object
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        return uri

    async def put_file(self, source: Path) -> str:
        return await self.put_bytes(source.read_bytes(), suffix=source.suffix)

    async def get_bytes(self, uri: str) -> bytes:
        path = self.resolve(uri)
        if not path.exists():
            raise FileNotFoundError(f"对象不存在: {uri}")
        return path.read_bytes()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def get_object_store() -> ObjectStore:
    backend = os.environ.get("OBJECT_STORE_BACKEND", "filesystem")
    if backend == "filesystem":
        return FilesystemObjectStore()
    raise ValueError(f"未实现的对象存储后端: {backend}（可选 filesystem）")
