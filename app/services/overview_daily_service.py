"""数据总览的工作台汇总工具。

总览页面各日期的顶部金额一律由账户级数据相加得到：今天走 Redis 缓存、
昨天及更早直接用 qianchuan_account_daily（账户日表）加权汇总，
不再读写 qianchuan_overview_daily 日表（该表已停用）。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.advertiser import QianchuanAdvertiser
from app.models.qianchuan_account_daily import QianchuanAccountDaily
from app.core.redis_client import get_cache_redis
from app.services import account_scope
from app.services.advertiser_dashboard import (
    _has_parentheses,
    fetch_roi2_total,
    load_roi2_accounts,
    person_name,
    weighted_pay_roi,
    weighted_refund_rate,
    weighted_settle_roi,
)

logger = logging.getLogger("uvicorn.error")
_REFUND_CACHE_SECONDS = 15 * 60

ALL_PERSON = ""


def _blank() -> dict[str, float | int]:
    return {"stat_cost": 0.0, "pay_amount": 0.0, "settle_amount": 0.0}


def _add(bucket: dict[str, float | int], item: dict[str, Any]) -> None:
    bucket["stat_cost"] = float(bucket["stat_cost"]) + float(item.get("stat_cost") or 0)
    bucket["pay_amount"] = float(bucket["pay_amount"]) + float(item.get("pay_amount") or 0)
    bucket["settle_amount"] = float(bucket["settle_amount"]) + float(item.get("settle_amount") or 0)


def _finish(bucket: dict[str, float | int], items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cost = round(float(bucket["stat_cost"]), 2)
    pay = round(float(bucket["pay_amount"]), 2)
    settle = round(float(bucket["settle_amount"]), 2)
    roi_items = items or []
    return {
        "stat_cost": cost,
        "pay_amount": pay,
        "settle_amount": settle,
        "pay_roi": weighted_pay_roi(roi_items) if roi_items else None,
        "settle_roi": weighted_settle_roi(roi_items) if roi_items else None,
        "refund_rate_1h": weighted_refund_rate(roi_items) if roi_items else None,
    }


def _merge_refund_rate(parts: list[dict[str, Any]]) -> float | None:
    """多天或多个人合并时，1 小时退货率按支付金额加权，不能把百分数直接相加。"""
    total_pay = 0.0
    weighted = 0.0
    for part in parts:
        pay = float(part.get("pay_amount") or 0)
        rate = part.get("refund_rate_1h")
        if pay <= 0 or rate is None:
            continue
        total_pay += pay
        weighted += pay * float(rate)
    return round(weighted / total_pay, 6) if total_pay > 0 else None


def _weighted_from_parts(parts: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """多天或分段合并时，用各段 pay_roi / settle_roi 按消耗加权。"""
    total_cost = 0.0
    pay_weight = 0.0
    settle_weight = 0.0
    for part in parts:
        cost = float(part.get("stat_cost") or 0)
        if cost <= 0:
            continue
        total_cost += cost
        pay_roi = part.get("pay_roi")
        if pay_roi is not None:
            pay_weight += cost * float(pay_roi)
        settle_roi = part.get("settle_roi")
        if settle_roi is not None:
            settle_weight += cost * float(settle_roi)
    if total_cost <= 0:
        return None, None
    pay_roi = round(pay_weight / total_cost, 4) if pay_weight else None
    settle_roi = round(settle_weight / total_cost, 4) if settle_weight else None
    return pay_roi, settle_roi


def _chosen(accounts: list[dict[str, Any]], person: str | None) -> list[tuple[str, dict[str, Any]]]:
    """组织账号只保留英文括号里的人名。单店账号保留这一家。"""
    if account_scope.is_shop():
        chosen: list[tuple[str, dict[str, Any]]] = []
        for item in accounts:
            name = str(item.get("advertiser_name") or "").strip() or "当前店铺"
            if person and name != person:
                continue
            chosen.append((name, item))
        return chosen
    chosen = []
    for item in accounts:
        name = str(item.get("advertiser_name") or "")
        if account_scope.is_chengmai() and float(item.get("stat_cost") or 0) <= 0:
            continue
        if account_scope.is_chengmai():
            who = person_name(name) or ""
            if person and who != person:
                continue
            chosen.append((who, item))
            continue
        if not _has_parentheses(name):
            continue
        who = person_name(name)
        if not who:
            continue
        if person and who != person:
            continue
        chosen.append((who, item))
    return chosen


def rollup_accounts(accounts: list[dict[str, Any]], person: str | None = None) -> dict[str, Any]:
    chosen = _chosen(accounts, person)
    bucket = _blank()
    items: list[dict[str, Any]] = []
    for _who, item in chosen:
        _add(bucket, item)
        items.append(item)
    return _finish(bucket, items)


def rollup_people(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """全部用空字符串，另外每个运营一行。"""
    buckets: dict[str, dict[str, float | int]] = defaultdict(_blank)
    items_by_person: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for who, item in _chosen(accounts, None):
        _add(buckets[ALL_PERSON], item)
        items_by_person[ALL_PERSON].append(item)
        if who:
            _add(buckets[who], item)
            items_by_person[who].append(item)
    return {key: _finish(bucket, items_by_person[key]) for key, bucket in buckets.items()}


def _finish_sum(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    bucket = _blank()
    _add(bucket, left)
    _add(bucket, right)
    out = _finish(bucket, [])
    pay_roi, settle_roi = _weighted_from_parts([left, right])
    out["pay_roi"] = pay_roi
    out["settle_roi"] = settle_roi
    out["refund_rate_1h"] = _merge_refund_rate([left, right])
    return out


def empty_metrics() -> dict[str, Any]:
    return _finish(_blank(), [])


def _advertiser_ids(db: Session, person: str | None) -> list[int]:
    ids: list[int] = []
    stmt = select(QianchuanAdvertiser)
    agent = account_scope.agent_id()
    if agent:
        stmt = stmt.where(QianchuanAdvertiser.agent_id == int(agent))
    for row in db.scalars(stmt).all():
        name = row.advertiser_name or ""
        if not account_scope.keeps_name(name):
            continue
        who = account_scope.owner_label(name)
        if not who:
            continue
        if person and who != person:
            continue
        ids.append(int(row.advertiser_id))
    return ids


def _from_account_daily(db: Session, days: list[str], person: str | None) -> dict[str, Any]:
    """历史日期直接用账户日表加权汇总消耗、支付、净成交和退货率。"""
    ids = _advertiser_ids(db, person)
    bucket = _blank()
    if not ids or not days:
        return _finish(bucket, [])
    stat_days = [date.fromisoformat(day) for day in days]
    rows = db.execute(
        select(
            QianchuanAccountDaily.cost,
            QianchuanAccountDaily.pay_amount,
            QianchuanAccountDaily.settle_amount,
            QianchuanAccountDaily.pay_roi,
            QianchuanAccountDaily.settle_roi,
            QianchuanAccountDaily.refund_rate_1h,
        ).where(
            QianchuanAccountDaily.advertiser_id.in_(ids),
            QianchuanAccountDaily.stat_date.in_(stat_days),
        )
    ).all()
    items: list[dict[str, Any]] = []
    for cost, pay, settle, pay_roi, settle_roi, refund_rate in rows:
        _add(bucket, {"stat_cost": cost, "pay_amount": pay, "settle_amount": settle})
        items.append(
            {
                "stat_cost": float(cost or 0),
                "pay_amount": float(pay or 0),
                "pay_roi": float(pay_roi) if pay_roi is not None else None,
                "settle_roi": float(settle_roi) if settle_roi is not None else None,
                "refund_rate_1h": float(refund_rate) if refund_rate is not None else None,
            }
        )
    out = _finish(bucket, [])
    pay_roi, settle_roi = _weighted_from_parts(items)
    out["pay_roi"] = pay_roi
    out["settle_roi"] = settle_roi
    out["refund_rate_1h"] = weighted_refund_rate(items)
    return out


async def metrics_for_range(
    db: Session,
    start: str,
    end: str,
    person: str | None,
    today_part: dict[str, Any] | None = None,
    *,
    fetch_today: bool = True,
) -> dict[str, Any]:
    """区间汇总。昨天及以前用账户日表加权，今天用已发布的工作台汇总，不为页面再打工作台。"""
    today = date.today().isoformat()
    if end > today:
        end = today
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    include_today = start <= today <= end
    history_end = yesterday if end >= today else end
    total = _finish(_blank(), [])
    if start <= history_end:
        days = [d.isoformat() for d in pd_days(start, history_end)]
        total = _finish_sum(total, _from_account_daily(db, days, person))
    if include_today:
        if today_part is not None:
            total = _finish_sum(total, today_part)
        elif fetch_today:
            accounts = await load_roi2_accounts(today, today)
            total = _finish_sum(total, rollup_accounts(accounts, person))
    stored_rate = total.get("refund_rate_1h")
    # 账户日表里已经有退货率就直接用。没有时才问工作台合计。
    official = None if stored_rate is not None else await official_refund_rate(db, start, end, person)
    total["refund_rate_1h"] = official if official is not None else stored_rate
    return total


def pd_days(start: str, end: str) -> list[date]:
    """[start, end] 闭区间的日期列表。"""
    cursor = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    out: list[date] = []
    while cursor <= stop:
        out.append(cursor)
        cursor += timedelta(days=1)
    return out


async def official_refund_rate(db: Session, start: str, end: str, person: str | None) -> float | None:
    """这一段的 1 小时退货率直接用工作台合计。15 分钟内同一段不重复拉。失败时返回 None。"""
    person_key = person or ALL_PERSON
    cache_key = f"ad_helper:roi2_total:v1:{account_scope.agent_id() or 0}:{start}:{end}:{person_key}"
    try:
        raw = await get_cache_redis().get(cache_key)
        if raw:
            data = json.loads(raw)
            if data.get("refund_rate_1h") is not None:
                return float(data["refund_rate_1h"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("读原站退货率缓存失败：%s", exc)
    ids = _advertiser_ids(db, person) if person else None
    if person and not ids:
        return None
    try:
        total = await fetch_roi2_total(start, end, ids)
    except Exception as exc:  # noqa: BLE001
        logger.warning("按原站重拉 %s~%s 退货率失败：%s", start, end, exc)
        return None
    rate = total.get("refund_rate_1h")
    try:
        await get_cache_redis().set(
            cache_key,
            json.dumps({"refund_rate_1h": rate}),
            ex=_REFUND_CACHE_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("写原站退货率缓存失败：%s", exc)
    return None if rate is None else float(rate)


def with_profit_rate(metrics: dict[str, Any], profit: float) -> dict[str, Any]:
    pay = float(metrics.get("pay_amount") or 0)
    out = dict(metrics)
    out["profit_rate"] = round(float(profit) / pay, 6) if pay > 0 else None
    return out
