from __future__ import annotations
import argparse
from datetime import datetime
import shutil
from . import db
from .market_config import PAGE_REFRESH_LIMIT
from .scheduler import run_daily
from .updater import UsUpdateCoordinator, run_bootstrap, run_update
from .web import serve
def _add_market_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--market", choices=["A股", "美股"], default=None)
def main() -> None:
    parser = argparse.ArgumentParser(prog="stockdata")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("initdb")
    bootstrap = sub.add_parser("bootstrap")
    bootstrap.add_argument("--limit", type=int, default=None)
    _add_market_arg(bootstrap)
    update = sub.add_parser("update")
    update.add_argument("--limit", type=int, default=None)
    update.add_argument("--incremental", action="store_true")
    _add_market_arg(update)
    web = sub.add_parser("serve")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8787)
    schedule = sub.add_parser("schedule")
    schedule.add_argument("--hour", type=int, default=8)
    schedule.add_argument("--minute", type=int, default=0)
    schedule.add_argument("--limit", type=int, default=None)
    _add_market_arg(schedule)
    rebuild_us = sub.add_parser("rebuild-us")
    rebuild_us.add_argument("--limit", type=int, default=PAGE_REFRESH_LIMIT)
    sub.add_parser("us-tasks")
    args = parser.parse_args()
    if args.cmd == "initdb":
        conn = db.connect()
        db.init_schema(conn)
        print(f"数据库已初始化：{db.DEFAULT_DB}")
    elif args.cmd == "bootstrap":
        result = run_bootstrap(limit=args.limit, market_type=args.market)
        for key, stat in result.items():
            print(f"{key}: 成功{stat.success_count} 失败{stat.failed_count} 缺失{stat.missing_count}")
    elif args.cmd == "update":
        result = run_update(limit=args.limit, market_type=args.market, incremental=args.incremental)
        for key, stat in result.items():
            print(f"{key}: 成功{stat.success_count} 失败{stat.failed_count} 缺失{stat.missing_count}")
    elif args.cmd == "serve":
        serve(args.host, args.port)
    elif args.cmd == "schedule":
        run_daily(hour=args.hour, minute=args.minute, limit=args.limit, market_type=args.market)
    elif args.cmd == "rebuild-us":
        conn = db.connect()
        db.init_schema(conn)
        backup = db.DEFAULT_DB.with_name(
            f"{db.DEFAULT_DB.stem}.before_us_rebuild.{datetime.now().strftime('%Y%m%d_%H%M%S')}{db.DEFAULT_DB.suffix}"
        )
        shutil.copy2(db.DEFAULT_DB, backup)
        db.clean_us_data(conn)
        conn.close()
        UsUpdateCoordinator(batch_size=args.limit).run_until_idle()
        print(f"美股重建已启动，备份：{backup}")
    elif args.cmd == "us-tasks":
        conn = db.connect()
        db.init_schema(conn)
        print(db.us_task_counts(conn))
        conn.close()
if __name__ == "__main__":
    main()
