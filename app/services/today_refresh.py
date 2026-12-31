"""今天的 15 分钟刷新。

同时从千川页面拉多个账户的推商品计划，不打巨量开放平台。
全部成功后才替换总览缓存，并逐个写入账户计划 Redis。
没跑完时，用户继续看上一份已发布的数据。
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.log_setup import get_task_logger
from app.clients import qianchuan_page
from app.services import account_report_service, account_scope, advertiser_service, dashboard_cache, overview_service, product_refund, today_plan_cache, uni_plan_service, workbench_session
from app.services.advertiser_dashboard import dashboard_from_accounts, list_people, load_roi2_accounts
from app.services.sync_retry import async_retry

logger = get_task_logger()
_refresh_lock = asyncio.Lock()


async def refresh_today(db: Session) -> dict[str, Any]:
    """拉齐今天全部账户。失败则不替换已发布的总览和计划。"""
    if _refresh_lock.locked():
        logger.info("今天的刷新还在跑，跳过这次")
        return {"skipped": True}
    async with _refresh_lock:
        return await _refresh_today(db)


async def _refresh_today(db: Session) -> dict[str, Any]:
    today = date.today().isoformat()
    settings = get_settings()
    concurrency = max(1, int(settings.TODAY_PLAN_CONCURRENCY or 1))
    adv_ids = account_scope.scoped_advertiser_ids(db)
    try:
        workbench = account_scope.only_this_shop(
            await async_retry(
                lambda: load_roi2_accounts(today, today),
                attempts=4,
                base_delay_seconds=3,
                label=f"今天刷新-工作台 {today}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("今天刷新：工作台没拉到，继续用上一份缓存：%s", exc)
        return {"published": False, "reason": "workbench"}
    try:
        cookie = workbench_session.require_session(db).cookie or ""
    except Exception as exc:  # noqa: BLE001
        logger.exception("今天刷新：工作台登录没拿到，不替换已发布数据：%s", exc)
        return {"published": False, "reason": "workbench_cookie"}
    # 工作台账户的消耗/支付索引（元），用于过滤零消耗账户
    workbench_cost_index: dict[int, float] = {}
    workbench_pay_index: dict[int, float] = {}
    for item in workbench:
        adv_id = int(item.get("advertiser_id") or 0)
        if adv_id:
            workbench_cost_index[adv_id] = float(item.get("stat_cost") or 0)
            workbench_pay_index[adv_id] = float(item.get("pay_amount") or 0)

    # 只给今天有消耗（或支付）的账户拉计划：无消耗账户没有计划活动，其
    # 计划/佣金数据对快照无意义（assemble_today_snapshot 对缺计划账户本来就
    # 按无数据处理）。这样也避开个别受限账户（如直客账户报"当前存在多个
    # 直客账户"997）——它们零消耗时被跳过，不再拖累整份快照发布。
    plan_ids = [
        adv_id for adv_id in adv_ids
        if workbench_cost_index.get(adv_id, 0.0) > 0 or workbench_pay_index.get(adv_id, 0.0) > 0
    ]
    if len(plan_ids) < len(adv_ids):
        logger.info(
            "今天刷新：%s 个账户中 %s 个今天有消耗，只拉这些账户的计划",
            len(adv_ids),
            len(plan_ids),
        )
    plans_by, failed = await _load_plans_concurrent(cookie, plan_ids, today, concurrency)
    if failed is not None:
        return failed
    for adv_id, plans in plans_by.items():
        uni_plan_service.apply_local_commission(db, adv_id, plans)
        product_refund.attach_refund_rates(db, adv_id, plans)
    snapshot = overview_service.assemble_today_snapshot(db, today, workbench, plans_by)
    await overview_service.publish_today_snapshot(snapshot)
    await _refresh_dashboard_today_cache(db, workbench, today)
    for adv_id, plans in plans_by.items():
        await today_plan_cache.put_account(
            today,
            adv_id,
            plans,
            start_date=today,
            end_date=today,
        )
    logger.info("今天刷新已整份替换：账户 %s", len(adv_ids))
    await _resync_yesterday_accounts(db)
    return {"published": True, "advertisers": len(adv_ids)}


async def _resync_yesterday_accounts(db: Session) -> None:
    """昨天（T-1）的账户日表跟着 15 分钟任务重新入库。

    每日同步在 03:00 抓完 T-1 就冻结，但支付/净成交白天还会因退款、归因
    继续变化，导致「昨天」视图与原站对不上。这里复用同一工作台接口按当前
    授权账号重拉一遍并 upsert（凌晨首次入库照旧保留，两个站的账户都进来）。
    失败只记日志，不影响今天的数据。
    """
    day = (date.today() - timedelta(days=1)).isoformat()
    try:
        accounts = account_scope.only_this_shop(
            await async_retry(
                lambda: load_roi2_accounts(day, day),
                attempts=3,
                base_delay_seconds=3,
                label=f"T-1刷新-工作台 {day}",
            )
        )
        if account_scope.is_chengmai():
            accounts = [item for item in accounts if float(item.get("stat_cost") or 0) > 0]
        if accounts:
            rows = account_report_service.upsert_account_day_rows(db, day, accounts)
            logger.info(
                "T-1 %s 账户日表已重新入库 %s 行（agent %s）",
                day,
                rows,
                account_scope.agent_id(),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("T-1 %s 账户日表重刷失败（不影响今天数据）：%s", day, exc)


async def _refresh_dashboard_today_cache(
    db: Session,
    accounts: list[dict[str, Any]],
    today: str,
) -> None:
    """用本轮已拉到的今天账户数据同步刷新仪表盘预设缓存。

    总览页 KPI 最终经 align_with_advertiser_page 读这份缓存（force=False 时
    直接返回缓存，TTL 36 小时）。以前 15 分钟任务只发布「今天快照」，不刷
    这份缓存，导致 F5 重新请求也拿到旧值。这里复用同一份 workbench 数据按
    负责人写回，不额外打千川接口；失败只记日志，不影响快照发布。
    """
    try:
        names = list_people(db)
        if not names:
            return
        kept = set(account_scope.scoped_advertiser_ids(db)) if account_scope.is_chengmai() else None
        written = 0
        for person in names:
            data = dashboard_from_accounts(accounts, today, today, person, kept)
            data["from_cache"] = False
            await dashboard_cache.save_cached("today", person, data)
            written += 1
        logger.info("今天仪表盘预设缓存已同步刷新：%s 位负责人", written)
    except Exception as exc:  # noqa: BLE001
        logger.warning("今天仪表盘预设缓存刷新失败（不影响总览快照）：%s", exc)


async def _load_plans_concurrent(
    cookie: str,
    adv_ids: list[int],
    today: str,
    concurrency: int,
) -> tuple[dict[int, list[dict[str, Any]]], dict[str, Any] | None]:
    """同时拉多个账户。任一账户失败就整份不发布，已在飞的请求自然结束。"""
    gate = asyncio.Semaphore(concurrency)
    plans_by: dict[int, list[dict[str, Any]]] = {}
    state: dict[str, Any] = {"done": 0, "failed": None}
    total = len(adv_ids)

    async def one(adv_id: int) -> None:
        if state["failed"] is not None:
            return
        async with gate:
            if state["failed"] is not None:
                return
            try:
                plans = await async_retry(
                    lambda adv_id=adv_id: qianchuan_page.fetch_account_plans_merged(cookie, adv_id, today, today),
                    attempts=4,
                    base_delay_seconds=3,
                    label=f"今天刷新-计划 {adv_id}",
                )
            except Exception as exc:  # noqa: BLE001
                state["failed"] = {
                    "published": False,
                    "failed_advertiser": adv_id,
                    "done": state["done"],
                    "total": total,
                }
                logger.exception(
                    "今天刷新：账户 %s 没拉全（已完成 %s/%s），不替换已发布数据：%s",
                    adv_id,
                    state["done"],
                    total,
                    exc,
                )
                return
            plans_by[adv_id] = plans
            state["done"] += 1
            logger.info(
                "今天刷新：账户 %s 已拉齐 %s/%s，计划 %s 条，同时 %s 个",
                adv_id,
                state["done"],
                total,
                len(plans),
                concurrency,
            )

    await asyncio.gather(*(one(adv_id) for adv_id in adv_ids))
    return plans_by, state["failed"]
