from __future__ import annotations
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from . import db
from .a_share_update import AShareCoordinator
from .market_config import PAGE_REFRESH_LIMIT, US_MARKET
from .updater import UsUpdateCoordinator
BEIJING_TZ = ZoneInfo("Asia/Shanghai")
def seconds_until(hour: int = 8, minute: int = 0, now: datetime | None = None) -> int:
    now = now or datetime.now(BEIJING_TZ)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1, int((target - now).total_seconds()))
def run_scheduled_update(
    db_path: str | Path = db.DEFAULT_DB,
    limit: int | None = None,
    market_type: str | None = None,
) -> None:
    if market_type in (None, db.DEFAULT_MARKET):
        AShareCoordinator(db_path=db_path).run_once()
    if market_type in (None, US_MARKET):
        UsUpdateCoordinator(db_path=db_path, batch_size=limit or PAGE_REFRESH_LIMIT).run_until_idle()
def run_daily(
    db_path: str | Path = db.DEFAULT_DB,
    hour: int = 8,
    minute: int = 0,
    limit: int | None = None,
    market_type: str | None = None,
) -> None:
    while True:
        wait_seconds = seconds_until(hour, minute)
        print(f"下次更新：{wait_seconds} 秒后")
        time.sleep(wait_seconds)
        run_scheduled_update(db_path=db_path, limit=limit, market_type=market_type)
        time.sleep(60)
