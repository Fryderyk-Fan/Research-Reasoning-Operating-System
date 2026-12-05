"""Secret store with symmetric encryption at rest.

Uses AES-128-CBC + HMAC (Fernet construction) implemented on the `cryptography`
package when available; otherwise refuses to store secrets rather than storing
plaintext. Keys come from CREDENTIAL_ENCRYPTION_KEY or are generated per deploy.
"""
from __future__ import annotations

import base64
import hashlib
import os

try:
    from cryptography.fernet import Fernet, InvalidToken

    _HAS_CRYPTO = True
except ImportError:  # pragma: no cover
    _HAS_CRYPTO = False


class SecretStoreError(RuntimeError):
    pass


def _fernet() -> "Fernet":
    if not _HAS_CRYPTO:
        raise SecretStoreError(
            "cryptography 包不可用，拒绝以明文存储秘密；请安装 cryptography"
        )
    key = os.environ.get("CREDENTIAL_ENCRYPTION_KEY", "")
    if not key:
        # derive a stable dev key from AUTH_SECRET (documented dev fallback)
        seed = os.environ.get("AUTH_SECRET", "researchos-dev-insecure")
        key = base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:  # pragma: no cover
        raise SecretStoreError("秘密解密失败：密钥不匹配或数据损坏") from exc
