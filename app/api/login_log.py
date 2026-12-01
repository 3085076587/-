"""登录记录：只有 admin 可以查看。"""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.exceptions import AppError
from app.core.response import ok
from app.services.account_access import current_username, is_admin
from app.services.login_log_service import list_logs

router = APIRouter(tags=["LoginLog"])


@router.get("/login-logs", summary="登录记录：账号、IP、时间、来源")
def login_logs(
    request: Request,
    username: str = Query("", description="按账号筛选"),
    source: str = Query("", description="web / plugin"),
    days: int = Query(7, ge=0, le=365, description="最近几天，0=不限"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(50, ge=1, le=200, description="每页条数"),
    db: Session = Depends(get_db),
):
    if not is_admin(current_username(request)):
        raise AppError("只有管理员可以查看登录记录", code=40301)
    return ok(list_logs(db, username=username, source=source, days=days, page=page, page_size=page_size))
