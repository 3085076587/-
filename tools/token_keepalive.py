"""巨量开放平台 token 续签与健康巡检脚本。

定位：作为 app 内置定时任务（token_refresh_loop）之外的**独立兜底**。
app 内的定时任务依赖 uvicorn 进程活着；本脚本可由 cron / 任务计划独立拉起，
即使 Web 服务没在跑，也能把快过期的 access_token 续签掉，并在
refresh_token 临近失效时提前告警，避免"断档"。

注意：refresh_token 续签直接调巨量 /oauth2/refresh_token/，
不走 OAuth 回调（回调只在首次/重新授权、需要真人点同意时才用）。
回调地址见 .env 的 OAUTH_CALLBACK_URL，与本脚本无关。

用法：
    # 巡检 + 续签（默认：access_token 剩余 < 6 小时就续签；refresh_token 剩余 < 7 天告警）
    python tools/token_keepalive.py

    # 只体检，不真正刷新（只读，适合先跑一遍看状态）
    python tools/token_keepalive.py --check-only

    # 调整阈值
    python tools/token_keepalive.py --ahead-hours 4 --warn-days 10

    # 告警推送到企业微信/钉钉机器人（不配就只打印到 stdout + 日志）
    TOKEN_ALERT_WEBHOOK=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx \
        python tools/token_keepalive.py

退出码：0=全部正常，1=有告警（需尽快重新授权），2=有严重故障（token 已过期/刷新失败）
方便 cron 外层根据退出码决定是否升级告警。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.core.exceptions import AppError, OceanEngineApiError  # noqa: E402
from app.services import token_store  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("token_keepalive")

OK, WARN, CRIT = 0, 1, 2


@dataclass
class TokenStatus:
    agent_id: int
    agent_name: str
    access_left: timedelta
    refresh_left: timedelta
    action: str = "跳过"
    level: int = OK
    detail: str = ""


def _fmt(td: timedelta) -> str:
    if td.total_seconds() <= 0:
        return "已过期"
    days = td.days
    hours = td.seconds // 3600
    if days > 0:
        return f"{days}天{hours}小时"
    return f"{hours}小时{td.seconds % 3600 // 60}分"


async def _send_webhook(url: str, lines: list[str]) -> None:
    text = "【千川方舟 token 巡检】\n" + "\n".join(lines)
    payloads: list[dict[str, Any]] = [
        {"msgtype": "text", "text": {"content": text}},
        {"msg": text},
    ]
    for payload in payloads:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code == 200:
                    logger.info("告警已推送到 webhook")
                    return
        except Exception as exc:  # noqa: BLE001
            logger.warning("webhook 推送失败（尝试下一种格式）：%s", exc)
    logger.error("webhook 推送失败：两种消息格式都被拒绝")


async def run(*, ahead_hours: float, warn_days: float, check_only: bool, webhook: str) -> int:
    db = SessionLocal()
    results: list[TokenStatus] = []
    alerts: list[str] = []
    try:
        rows = token_store.list_token_rows(db)
        if not rows:
            msg = "没有找到任何 token，请先完成一次授权"
            logger.error(msg)
            return CRIT

        now = datetime.now()
        ahead = timedelta(hours=ahead_hours)
        warn = timedelta(days=warn_days)
        seen: set[str] = set()

        for row in rows:
            rt = row.refresh_token or ""
            access_left = (row.expires_at or now) - now
            refresh_left = (row.refresh_expires_at or now) - now
            status = TokenStatus(
                agent_id=int(row.agent_id or 0),
                agent_name=str(row.agent_name or row.agent_id),
                access_left=access_left,
                refresh_left=refresh_left,
            )

            if rt in seen:
                status.action = "共用凭证，随主账号一并续签"
                results.append(status)
                continue
            seen.add(rt)

            # refresh_token 已失效：续签无解，只能人工重新授权
            if refresh_left.total_seconds() <= 0:
                status.action = "需人工重新授权"
                status.level = CRIT
                status.detail = "refresh_token 已过期，脚本无法自动恢复"
            # refresh_token 临近过期：还能续，但要尽快安排重新授权
            elif refresh_left < warn:
                status.level = WARN
                status.detail = "refresh_token 即将过期，请尽快重新授权"
                if access_left <= ahead and not check_only:
                    status = await _do_refresh(db, row, status)
                else:
                    status.action = "暂不续签（access 尚有效）"
            # access_token 临近过期：正常续签
            elif access_left <= ahead:
                if check_only:
                    status.action = "待续签（--check-only 跳过）"
                else:
                    status = await _do_refresh(db, row, status)
            else:
                status.action = "有效，跳过"

            results.append(status)
    finally:
        db.close()

    # 输出体检表
    print("\n" + "=" * 96)
    print(f"{'授权账号':<28} {'access 剩余':>14} {'refresh 剩余':>14} {'状态':<26} 说明")
    print("-" * 96)
    for s in results:
        print(
            f"{s.agent_name[:26]:<28} {_fmt(s.access_left):>14} {_fmt(s.refresh_left):>14} "
            f"{s.action:<26} {s.detail}"
        )
    print("=" * 96 + "\n")

    for s in results:
        label = "正常" if s.level == OK else ("告警" if s.level == WARN else "严重")
        logger.info("agent=%s access剩余=%s refresh剩余=%s 状态=%s %s",
                    s.agent_id, _fmt(s.access_left), _fmt(s.refresh_left), label, s.action)
        if s.level >= WARN:
            alerts.append(
                f"[{label}] {s.agent_name}（{s.agent_id}）：access {_fmt(s.access_left)}，"
                f"refresh {_fmt(s.refresh_left)}，{s.action} {s.detail}"
            )

    if alerts:
        for line in alerts:
            (logger.error if any("[严重]" in x for x in alerts) else logger.warning)(line)
        if webhook:
            await _send_webhook(webhook, alerts)

    worst = max((s.level for s in results), default=OK)
    return worst


async def _do_refresh(db: Any, row: Any, status: TokenStatus) -> TokenStatus:
    try:
        refreshed = await token_store.refresh_access_token(db, row)
        status.access_left = (refreshed.expires_at or datetime.now()) - datetime.now()
        status.refresh_left = (refreshed.refresh_expires_at or datetime.now()) - datetime.now()
        status.action = "已续签"
        status.level = OK
        status.detail = f"新 access 到期 {refreshed.expires_at}"
        logger.info("续签成功 agent=%s，新过期时间 %s", status.agent_id, refreshed.expires_at)
    except (OceanEngineApiError, AppError) as exc:
        status.action = "续签失败"
        status.level = CRIT
        status.detail = str(exc.msg if hasattr(exc, "msg") else exc)
        logger.error("续签失败 agent=%s：%s", status.agent_id, status.detail)
    except Exception as exc:  # noqa: BLE001
        status.action = "续签失败"
        status.level = CRIT
        status.detail = str(exc)
        logger.exception("续签异常 agent=%s", status.agent_id)
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description="巨量 token 续签与健康巡检")
    parser.add_argument("--ahead-hours", type=float, default=6.0,
                        help="access_token 剩余不足多少小时就续签（默认 6）")
    parser.add_argument("--warn-days", type=float, default=7.0,
                        help="refresh_token 剩余不足多少天就告警（默认 7）")
    parser.add_argument("--check-only", action="store_true",
                        help="只体检不刷新（只读）")
    parser.add_argument("--webhook", default=os.getenv("TOKEN_ALERT_WEBHOOK", ""),
                        help="告警 webhook 地址，默认读环境变量 TOKEN_ALERT_WEBHOOK")
    args = parser.parse_args()
    return asyncio.run(run(
        ahead_hours=args.ahead_hours,
        warn_days=args.warn_days,
        check_only=args.check_only,
        webhook=args.webhook,
    ))


if __name__ == "__main__":
    sys.exit(main())
