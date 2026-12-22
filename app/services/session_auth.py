"""简易登录会话：HMAC 签名 Cookie。账号在 sys_user，密码只存哈希。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.sys_user import SysUser
from app.services.password_hash import verify_password

COOKIE_NAME = "ad_helper_session"
PLUGIN_SCOPE = "profit"
PLUGIN_HEADER = "x-ad-helper-plugin"

# 管理员账号不受负责人白名单限制（PLAN_OWNERS 只约束业务负责人账号）
LOGIN_BYPASS_USERS = {"admin"}


def login_allowed(username: str) -> bool:
    """账号必须在 PLAN_OWNERS 白名单内才允许使用（admin 除外）。

    登录接口和 login_gate 中间件共用这一判断，保证口径一致。
    """
    if username in LOGIN_BYPASS_USERS:
        return True
    return username in get_settings().plan_owners


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(payload_b64: str) -> str:
    secret = get_settings().SESSION_SECRET.encode("utf-8")
    digest = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64e(digest)


def create_session_token(username: str, scope: str | None = None) -> str:
    """网页登录不带 scope。插件登录带 scope，同一套签名和过期时间。"""
    settings = get_settings()
    payload: dict[str, Any] = {
        "u": username,
        "exp": int(time.time()) + int(settings.SESSION_MAX_AGE_SECONDS),
    }
    if scope:
        payload["s"] = scope
    payload_b64 = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{payload_b64}.{_sign(payload_b64)}"


def parse_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    payload_b64, sig = token.split(".", 1)
    if not hmac.compare_digest(_sign(payload_b64), sig):
        return None
    try:
        payload = json.loads(_b64d(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp") or 0) < int(time.time()):
        return None
    username = str(payload.get("u") or "")
    if not username:
        return None
    return {"username": username, "scope": str(payload.get("s") or "")}


def verify_credentials(db: Session, username: str, password: str) -> bool:
    name = username.strip()
    if not name or not password:
        return False
    user = db.scalar(select(SysUser).where(SysUser.username == name))
    if user is None:
        return False
    return verify_password(password, user.password_hash)


def read_session(request: Request) -> dict[str, Any] | None:
    """网页凭证。带插件用途标记的凭证不能当网页登录用。"""
    token = request.cookies.get(COOKIE_NAME) or request.headers.get("x-ad-helper-session")
    user = parse_session_token(token)
    if not user or user.get("scope"):
        return None
    return {"username": user["username"]}


def read_plugin_user(request: Request) -> dict[str, Any] | None:
    """插件凭证。必须带利润写入标记，不能拿网页凭证来冒充。"""
    token = request.headers.get(PLUGIN_HEADER)
    user = parse_session_token(token)
    if not user or user.get("scope") != PLUGIN_SCOPE:
        return None
    return {"username": user["username"], "scope": PLUGIN_SCOPE}


def set_session_cookie(response: Response, username: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=COOKIE_NAME,
        value=create_session_token(username),
        max_age=int(settings.SESSION_MAX_AGE_SECONDS),
        httponly=True,
        samesite="lax",
        path="/",
        secure=False,
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=COOKIE_NAME, path="/")
