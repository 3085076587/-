"""登录日志写入与查询。"""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.sys_login_log import SysLoginLog


def client_ip(request: Request) -> str:
    """优先取反向代理传来的真实 IP。"""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        ip = forwarded.split(",")[0].strip()
        if ip:
            return ip[:64]
    real = request.headers.get("x-real-ip", "").strip()
    if real:
        return real[:64]
    client = request.client.host if request.client else ""
    return str(client or "")[:64]


def record_login(
    db: Session,
    request: Request,
    username: str,
    *,
    source: str = "web",
    success: bool,
) -> None:
    try:
        db.add(
            SysLoginLog(
                username=str(username or "")[:64],
                ip=client_ip(request),
                user_agent=str(request.headers.get("user-agent", ""))[:255],
                source=source,
                success=1 if success else 0,
            )
        )
        db.commit()
    except Exception:  # noqa: BLE001 日志失败不能挡住登录
        db.rollback()


def list_logs(
    db: Session,
    *,
    username: str = "",
    source: str = "",
    days: int = 7,
    page: int = 1,
    page_size: int = 50,
) -> dict:
    stmt = select(SysLoginLog)
    count_stmt = select(func.count(SysLoginLog.id))
    conditions = []
    if username:
        conditions.append(SysLoginLog.username == username.strip())
    if source:
        conditions.append(SysLoginLog.source == source)
    if days > 0:
        conditions.append(SysLoginLog.login_at >= datetime.now() - timedelta(days=days))
    for cond in conditions:
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(SysLoginLog.login_at.desc(), SysLoginLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "logs": [
            {
                "id": row.id,
                "username": row.username,
                "login_at": row.login_at.strftime("%Y-%m-%d %H:%M:%S") if row.login_at else "",
                "ip": row.ip,
                "user_agent": row.user_agent,
                "source": row.source,
                "success": row.success,
            }
            for row in rows
        ],
    }
