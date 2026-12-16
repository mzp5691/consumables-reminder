"""安全工具：bcrypt 密码哈希、Session Cookie 签名、Fernet 配置加解密。"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
from typing import Any

import bcrypt
from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner

from app.config import settings

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "cr_session"


def hash_password(plain: str) -> str:
    """bcrypt 哈希（自动带盐）。"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验密码；哈希格式非法时返回 False 而非抛错。"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ---------------- Session 签名 ----------------

def _signer() -> TimestampSigner:
    return TimestampSigner(settings.APP_SECRET_KEY)


def create_session_token(user_id: int) -> str:
    """生成带时间戳签名的 session token（载荷为 user_id）。"""
    return _signer().sign(str(user_id)).decode("utf-8")


def read_session_token(token: str) -> int | None:
    """校验并解析 session token，过期/伪造返回 None。"""
    try:
        payload = _signer().unsign(
            token, max_age=settings.SESSION_TTL_HOURS * 3600
        )
        return int(payload.decode("utf-8"))
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return None


# ---------------- Fernet 配置加解密 ----------------

def _fernet() -> Fernet:
    """由 CONFIG_ENCRYPT_KEY（任意字符串）派生 Fernet 合法密钥。"""
    digest = hashlib.sha256(settings.CONFIG_ENCRYPT_KEY.encode("utf-8")).digest()
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_config(data: dict[str, Any]) -> str:
    """敏感配置（token 等）加密为字符串后落库。"""
    return _fernet().encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("utf-8")


def decrypt_config(token: str) -> dict[str, Any]:
    """解密 channel.config；解密失败返回空 dict 并告警（不阻塞业务）。"""
    if not token:
        return {}
    try:
        raw = _fernet().decrypt(token.encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        logger.warning("event=decrypt_config_failed error=%s", exc)
        return {}
