"""子账户页：从巨量工作台账户表读取商品投放数据。按英文括号里的人名分开。"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.workbench import fetch_product_accounts
from app.core.database import SessionLocal
from app.core.exceptions import AppError
from app.models.advertiser import QianchuanAdvertiser
from app.services import account_scope, workbench_session

logger = logging.getLogger("uvicorn.error")


_PERSON_RE = re.compile(r"\(([^()]*)\)")
_load_lock = asyncio.Lock()
_load_tasks: dict[str, asyncio.Task] = {}
_load_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_roi2_totals: dict[str, dict[str, Any]] = {}
_LOAD_CACHE_SECONDS = 15


def _has_parentheses(name: str) -> bool:
    """只认英文括号，例如 hs-奥诚-6号(张晨乐)。中文括号（）不算。"""
    text = name or ""
    return "(" in text and ")" in text


def person_name(advertiser_name: str) -> str | None:
    """英文括号里的人名。hs-奥诚-6号(张晨乐) -> 张晨乐。"""
    match = _PERSON_RE.search(advertiser_name or "")
    if not match:
        return None
    name = match.group(1).strip()
    return name or None


def list_people(db: Session) -> list[str]:
    stmt = select(QianchuanAdvertiser.advertiser_name)
    agent = account_scope.agent_id()
    if agent:
        stmt = stmt.where(QianchuanAdvertiser.agent_id == int(agent))
    rows = db.scalars(stmt).all()
    names: list[str] = []
    seen: set[str] = set()
    for raw in rows:
        name = account_scope.owner_label(raw or "")
        if not name or name in seen or name == "admin":
            continue
        if not account_scope.keeps_person(name):
            continue
        seen.add(name)
        names.append(name)
    return names


def count_person_accounts(db: Session, person: str) -> int:
    total = 0
    stmt = select(QianchuanAdvertiser.advertiser_name)
    agent = account_scope.agent_id()
    if agent:
        stmt = stmt.where(QianchuanAdvertiser.agent_id == int(agent))
    rows = db.scalars(stmt).all()
    for raw in rows:
        if account_scope.owner_label(raw or "") == person:
            total += 1
    return total


def people_from_accounts(accounts: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for item in accounts:
        name = person_name(str(item.get("advertiser_name") or ""))
        if not name or name in seen or name == "admin":
            continue
        if not account_scope.keeps_person(name):
            continue
        seen.add(name)
        names.append(name)
    return names


ProgressCb = Callable[[int, int, str], Awaitable[None]] | None


async def _fetch_accounts(
    start: str,
    end: str,
    on_page: Callable[[int, int], Awaitable[None]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    async with workbench_session.fetch_lock:
        return await _fetch_accounts_locked(start, end, on_page)


async def _fetch_accounts_locked(
    start: str,
    end: str,
    on_page: Callable[[int, int], Awaitable[None]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    db = SessionLocal()
    row = None
    try:
        row = workbench_session.require_session(db)
        accounts, total, cookie, csrf = await fetch_product_accounts(
            ebpid=int(row.ebpid),
            cookie=row.cookie,
            csrf=row.csrf_token or "",
            start_date=start,
            end_date=end,
            on_page=on_page,
        )
        workbench_session.mark_ok(db, row, cookie, csrf)
        return accounts, total or {}
    except Exception as exc:
        if row is not None and not isinstance(exc, AppError):
            workbench_session.mark_fail(db, row, str(exc))
        elif row is not None and isinstance(exc, AppError) and exc.code != 40421:
            workbench_session.mark_fail(db, row, exc.msg)
        raise
    finally:
        db.close()


def _range_key(start: str, end: str) -> str:
    return f"{account_scope.agent_id() or 0}|{start}|{end}"


def take_roi2_total(start: str, end: str) -> dict[str, Any] | None:
    """最近一次拉这个区间时，工作台返回的原站合计。"""
    found = _roi2_totals.get(_range_key(start, end))
    return dict(found) if found else None


async def fetch_roi2_total(
    start: str, end: str, advertiser_ids: list[int] | None = None
) -> dict[str, Any]:
    """只取原站这一段的合计。一页就够，合计不随分页变。"""
    async with workbench_session.fetch_lock:
        db = SessionLocal()
        row = None
        try:
            row = workbench_session.require_session(db)
            _accounts, total, cookie, csrf = await fetch_product_accounts(
                ebpid=int(row.ebpid),
                cookie=row.cookie,
                csrf=row.csrf_token or "",
                start_date=start,
                end_date=end,
                page_size=1,
                max_pages=1,
                advertiser_ids=advertiser_ids,
            )
            workbench_session.mark_ok(db, row, cookie, csrf)
            return total or {}
        except Exception as exc:
            if row is not None and not isinstance(exc, AppError):
                workbench_session.mark_fail(db, row, str(exc))
            elif row is not None and isinstance(exc, AppError) and exc.code != 40421:
                workbench_session.mark_fail(db, row, exc.msg)
            raise
        finally:
            db.close()


async def load_roi2_accounts(
    start: str,
    end: str,
    *,
    force: bool = False,
    on_page: Callable[[int, int], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    """同一轮刷新里，多个人共用这一次工作台请求。不同授权账号不共用。"""
    key = _range_key(start, end)

    async with _load_lock:
        if not force:
            cached = _load_cache.get(key)
            if cached and time.monotonic() - cached[0] < _LOAD_CACHE_SECONDS:
                return list(cached[1])
            task = _load_tasks.get(key)
        else:
            task = None
        if task is None or task.done():
            task = asyncio.create_task(_fetch_accounts(start, end, on_page))
            _load_tasks[key] = task

    try:
        rows, total = await task
    finally:
        async with _load_lock:
            if _load_tasks.get(key) is task and task.done():
                if not task.cancelled() and task.exception() is None:
                    done_rows, done_total = task.result()
                    _load_cache[key] = (time.monotonic(), list(done_rows))
                    _roi2_totals[key] = dict(done_total or {})
                _load_tasks.pop(key, None)
    _roi2_totals[key] = dict(total or {})
    return list(rows)


def weighted_pay_roi(items: list[dict[str, Any]]) -> float | None:
    """和原站 totalMetrics 一致：各账户 pay_roi 按消耗加权，不是支付金额÷消耗。"""
    total_cost = 0.0
    weighted = 0.0
    for item in items:
        cost = float(item.get("stat_cost") or 0)
        roi = item.get("pay_roi")
        if cost <= 0 or roi is None:
            continue
        total_cost += cost
        weighted += cost * float(roi)
    return round(weighted / total_cost, 4) if total_cost > 0 else None


def weighted_refund_rate(items: list[dict[str, Any]]) -> float | None:
    """1 小时退货率按支付金额加权。各账户退款金额相加，再除以支付金额。"""
    total_pay = 0.0
    weighted = 0.0
    for item in items:
        pay = float(item.get("pay_amount") or 0)
        rate = item.get("refund_rate_1h")
        if pay <= 0 or rate is None:
            continue
        total_pay += pay
        weighted += pay * float(rate)
    return round(weighted / total_pay, 6) if total_pay > 0 else None


def weighted_settle_roi(items: list[dict[str, Any]]) -> float | None:
    total_cost = 0.0
    weighted = 0.0
    for item in items:
        cost = float(item.get("stat_cost") or 0)
        roi = item.get("settle_roi")
        if cost <= 0 or roi is None:
            continue
        total_cost += cost
        weighted += cost * float(roi)
    return round(weighted / total_cost, 4) if total_cost > 0 else None


def _overview(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    sum_cost = sum(float(item.get("stat_cost") or 0) for item in accounts)
    sum_pay = sum(float(item.get("pay_amount") or 0) for item in accounts)
    sum_settle = sum(float(item.get("settle_amount") or 0) for item in accounts)
    return {
        "stat_cost": round(sum_cost, 2),
        "pay_amount": round(sum_pay, 2),
        "pay_roi": weighted_pay_roi(accounts),
        "settle_amount": round(sum_settle, 2),
        "settle_roi": weighted_settle_roi(accounts),
        "refund_rate_1h": weighted_refund_rate(accounts),
    }


def dashboard_from_accounts(
    accounts: list[dict[str, Any]],
    start: str,
    end: str,
    person: str | None,
    kept_ids: set[int] | None = None,
) -> dict[str, Any]:
    chengmai = account_scope.is_chengmai()
    stored = kept_ids or set()
    chosen = []
    for item in accounts:
        name = str(item.get("advertiser_name") or "")
        cost = float(item.get("stat_cost") or 0)
        adv_id = int(item.get("advertiser_id") or 0)
        if chengmai:
            if cost <= 0 and adv_id not in stored:
                continue
        elif not _has_parentheses(name):
            continue
        if person is not None and person_name(name) != person:
            continue
        chosen.append(dict(item))
    chosen.sort(key=lambda item: float(item.get("stat_cost") or 0), reverse=True)
    return {
        "start_date": start,
        "end_date": end,
        "overview": _overview(chosen),
        "accounts": chosen,
        "total": len(chosen),
        "stale_count": 0,
    }


async def build_dashboard(
    db: Session,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    progress_cb: ProgressCb = None,
    previous_accounts: list[dict[str, Any]] | None = None,
    person: str | None = None,
    client: Any = None,
    gate: asyncio.Semaphore | None = None,
) -> dict[str, Any]:
    del previous_accounts, client, gate
    today = date.today().isoformat()
    start = start_date or today
    end = end_date or today
    total = 1
    if progress_cb:
        await progress_cb(0, total, "正在读取工作台账户表")
    accounts = await load_roi2_accounts(start, end)
    kept_ids = set(account_scope.scoped_advertiser_ids(db)) if account_scope.is_chengmai() else None
    data = dashboard_from_accounts(accounts, start, end, person, kept_ids)
    if progress_cb:
        await progress_cb(total, total, f"已完成 {data['total']} 个账户")
    return data
