"""系统登录日志：记录每次登录尝试的账号、IP、时间和来源。"""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SysLoginLog(Base):
    __tablename__ = "sys_login_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, index=True, comment="登录账号（失败时也记录尝试的账号）")
    login_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), index=True, comment="登录时间"
    )
    ip: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", comment="登录 IP")
    user_agent: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="浏览器标识"
    )
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="web", server_default="web", comment="web=网页登录，plugin=插件登录"
    )
    success: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", comment="1=成功，0=失败"
    )
