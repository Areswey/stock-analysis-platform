from __future__ import annotations

import fcntl
import threading
import time
from collections import defaultdict
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db
from .source_common import SourceResult
from .updater import (
    ANNUAL_DIVIDEND_COLUMNS,
    VALUATION_COLUMNS,
    UpdateRunner,
    UpdateStat,
)

BEIJING_TZ = ZoneInfo("Asia/Shanghai")
_THREAD_LOCK = threading.Lock()
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_SYNCED_DATABASES: set[Path] = set()


class AShareCoordinator:
    def __init__(
        self,
        db_path: str | Path = db.DEFAULT_DB,
        sources: list | None = None,
        now: datetime | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.sources = sources
        self.now = self._beijing(now)
        self.today = self.now.date()
        self.runner = UpdateRunner(db_path=self.db_path, sources=sources, market_type=db.DEFAULT_MARKET)

    def _beijing(self, value: datetime | None) -> datetime:
        value = value or datetime.now(BEIJING_TZ)
        return value.replace(tzinfo=BEIJING_TZ) if value.tzinfo is None else value.astimezone(BEIJING_TZ)

    def _iso(self, value: datetime | None = None) -> str:
        return (value or self.now).isoformat(timespec="seconds")

    def _next_day(self) -> str:
        return datetime.combine(self.today + timedelta(days=1), day_time.min, BEIJING_TZ).isoformat(timespec="seconds")

    def _next_week(self) -> str:
        return (self.now + timedelta(days=7)).isoformat(timespec="seconds")

    def run_once(self) -> bool:
        if not _THREAD_LOCK.acquire(blocking=False):
            return False
        lock_handle = None
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            lock_handle = (self.db_path.parent / "a_share_update.lock").open("a+")
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            conn = db.connect(self.db_path)
            try:
                db.init_schema(conn)
                self._ensure_daily_jobs(conn)
                stock_pool_ran = self._run_daily_job(conn, "stock_pool")
                self._run_daily_job(conn, "latest_valuation")
                initial_sync = self.db_path not in _SYNCED_DATABASES
                if stock_pool_ran or initial_sync:
                    self._sync_year_tasks(conn)
                    _SYNCED_DATABASES.add(self.db_path)
                if initial_sync:
                    self.runner._update_main_businesses(conn, self.runner._existing_stocks(conn, None))
                if self._scan_annual_reports(conn):
                    self._sync_year_tasks(conn)
                self._process_prospectus_supplements(conn)
                self._fill_annual_valuations(conn)
                self._fill_annual_dividends(conn)
                db.prune_history(conn, self.today)
            finally:
                conn.close()
            return True
        finally:
            if lock_handle is not None:
                try:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_handle.close()
            _THREAD_LOCK.release()

    def _ensure_daily_jobs(self, conn) -> None:
        now = self._iso()
        conn.executemany(
            """
            INSERT OR IGNORE INTO a_share_update_jobs
                (job_type, target_year, status, next_run_at, error, updated_at)
            VALUES (?, 0, 'pending', ?, '', ?)
            """,
            [("stock_pool", now, now), ("latest_valuation", now, now)],
        )
        conn.commit()

    def _job_due(self, conn, job_type: str, target_year: int = 0) -> bool:
        row = conn.execute(
            "SELECT next_run_at FROM a_share_update_jobs WHERE job_type = ? AND target_year = ?",
            (job_type, target_year),
        ).fetchone()
        return bool(row and (not row["next_run_at"] or row["next_run_at"] <= self._iso()))

    def _set_job(
        self,
        conn,
        job_type: str,
        target_year: int,
        status: str,
        next_run_at: str | None,
        error: str = "",
        success: bool = False,
        attempted: bool = True,
    ) -> None:
        now = self._iso()
        conn.execute(
            """
            INSERT INTO a_share_update_jobs
                (job_type, target_year, status, last_attempt_at, last_success_at, next_run_at, error, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_type, target_year) DO UPDATE SET
                status = excluded.status,
                last_attempt_at = CASE
                    WHEN excluded.last_attempt_at IS NULL THEN a_share_update_jobs.last_attempt_at
                    ELSE excluded.last_attempt_at
                END,
                last_success_at = CASE
                    WHEN excluded.last_success_at IS NULL THEN a_share_update_jobs.last_success_at
                    ELSE excluded.last_success_at
                END,
                next_run_at = excluded.next_run_at,
                error = excluded.error,
                updated_at = excluded.updated_at
            """,
            (job_type, target_year, status, now if attempted else None, now if success else None, next_run_at, error, now),
        )
        conn.commit()

    def _run_daily_job(self, conn, job_type: str) -> bool:
        if not self._job_due(conn, job_type):
            return False
        self._set_job(conn, job_type, 0, "running", self._next_day())
        try:
            if job_type == "stock_pool":
                previous_count = conn.execute(
                    "SELECT COUNT(*) FROM stocks WHERE market_type = ? AND status = '正常上市'",
                    (db.DEFAULT_MARKET,),
                ).fetchone()[0]
                stocks, stat = self.runner._load_stock_pool(conn, None)
                complete = bool(stocks)
                if complete:
                    self._mark_absent_stocks(conn, {stock["code"] for stock in stocks})
                else:
                    stat.failed_count = max(1, stat.failed_count)
                    stat.notes = f"股票池不完整：取得 {len(stocks)}，原正常上市 {previous_count}"
                    self.runner._report(conn, stat)
            else:
                stat = self.runner._update_valuation(conn, self.runner._existing_stocks(conn, None))
                complete = True
            passed = complete and stat.success_count > 0 and stat.failed_count == 0
            error = "" if passed else stat.notes or f"失败 {stat.failed_count} 项"
            self._set_job(conn, job_type, 0, "completed" if passed else "failed", self._next_day(), error, passed)
        except Exception as exc:
            self._set_job(conn, job_type, 0, "failed", self._next_day(), str(exc))
        return True

    def _mark_absent_stocks(self, conn, active_codes: set[str]) -> None:
        marks = ",".join("?" for _ in active_codes)
        conn.execute(
            f"""
            UPDATE stocks SET status = '已退出股票池'
            WHERE market_type = ? AND status = '正常上市' AND code NOT IN ({marks})
            """,
            [db.DEFAULT_MARKET, *sorted(active_codes)],
        )
        conn.commit()

    def _target_years(self) -> list[int]:
        return list(range(self.today.year - 1, self.today.year - 11, -1))

    def _sync_year_tasks(self, conn) -> None:
        years = self._target_years()
        first_year = min(years)
        stocks = [
            dict(row)
            for row in conn.execute(
                "SELECT code, listed_date FROM stocks WHERE market_type = ? AND status = '正常上市'",
                (db.DEFAULT_MARKET,),
            ).fetchall()
        ]
        metrics = {}
        metrics_by_code = defaultdict(set)
        for row in conn.execute(
                """
                SELECT * FROM financial_metrics
                WHERE market_type = ? AND substr(report_period, 6, 5) = '12-31'
                  AND CAST(substr(report_period, 1, 4) AS INTEGER) BETWEEN ? AND ?
                """,
                (db.DEFAULT_MARKET, first_year, max(years)),
            ).fetchall():
            year = int(row["report_period"][:4])
            metrics[(row["code"], year)] = dict(row)
            metrics_by_code[row["code"]].add(year)
        valuations = defaultdict(list)
        for row in conn.execute(
            "SELECT code, trade_date, total_market_value, pe FROM valuation_snapshots WHERE market_type = ?",
            (db.DEFAULT_MARKET,),
        ).fetchall():
            valuations[row["code"]].append(dict(row))
        dividends = {
            (row["code"], int(row["dividend_year"])): dict(row)
            for row in conn.execute(
                """
                SELECT * FROM annual_dividend_yields
                WHERE market_type = ? AND dividend_year BETWEEN ? AND ?
                """,
                (db.DEFAULT_MARKET, first_year, max(years)),
            ).fetchall()
        }
        existing = {
            (row["code"], int(row["year"]), row["data_type"]): dict(row)
            for row in conn.execute("SELECT * FROM a_share_year_tasks").fetchall()
        }
        tasks = []
        now = self._iso()
        for stock in stocks:
            code = stock["code"]
            listed = self._parse_date(stock.get("listed_date"))
            metric_years = metrics_by_code.get(code, set())
            eligible_years = [year for year in years if listed and listed <= date(year, 12, 31)]
            task_years = set(eligible_years) if listed else metric_years
            for year in sorted(task_years, reverse=True):
                metric = metrics.get((code, year))
                if self.today >= date(year + 1, 2, 1):
                    tasks.append(self._task(existing, code, year, "annual_report", "completed" if metric else "waiting_report", now))
                if metric:
                    complete = self._valuation_complete(metric, valuations.get(code, []))
                    tasks.append(self._task(existing, code, year, "annual_valuation", "completed" if complete else "pending", now))
                if year in eligible_years:
                    dividend = dividends.get((code, year))
                    complete = bool(dividend and dividend.get("status") in ("已计算", "已实施", "无现金分红"))
                    tasks.append(self._task(existing, code, year, "annual_dividend_yield", "completed" if complete else "pending", now))
        conn.execute("DELETE FROM a_share_year_tasks")
        db.upsert_many(conn, "a_share_year_tasks", tasks)
        waiting_years = {
            int(row["year"])
            for row in conn.execute(
                "SELECT DISTINCT year FROM a_share_year_tasks WHERE data_type = 'annual_report' AND status = 'waiting_report'"
            ).fetchall()
        }
        for year in waiting_years:
            row = conn.execute(
                "SELECT status FROM a_share_update_jobs WHERE job_type = 'annual_report_scan' AND target_year = ?",
                (year,),
            ).fetchone()
            if not row:
                self._set_job(conn, "annual_report_scan", year, "pending", now, attempted=False)
            elif row["status"] == "stopped":
                self._set_job(conn, "annual_report_scan", year, "pending", now, attempted=False)
        conn.execute(
            """
            DELETE FROM a_share_update_jobs
            WHERE job_type = 'annual_report_scan' AND (target_year < ? OR target_year > ?)
            """,
            (first_year, max(years)),
        )
        conn.execute(
            """
            UPDATE a_share_update_jobs
            SET status = 'stopped', next_run_at = NULL, error = '', updated_at = ?
            WHERE job_type = 'annual_report_scan'
              AND NOT EXISTS (
                SELECT 1 FROM a_share_year_tasks t
                WHERE t.year = a_share_update_jobs.target_year
                  AND t.data_type = 'annual_report'
                  AND t.status = 'waiting_report'
              )
            """,
            (now,),
        )
        conn.commit()

    def _task(self, existing: dict, code: str, year: int, data_type: str, desired: str, now: str) -> dict:
        previous = existing.get((code, year, data_type), {})
        status = desired
        if previous.get("status") == "completed":
            status = "completed"
        elif desired != "completed" and previous.get("status") == "failed":
            status = "failed"
        return {
            "code": code,
            "year": year,
            "data_type": data_type,
            "status": status,
            "next_retry_date": previous.get("next_retry_date") if status == "failed" else None,
            "error": previous.get("error") if status == "failed" else "",
            "completed_at": (previous.get("completed_at") or now) if status == "completed" else None,
            "updated_at": now,
        }

    def _parse_date(self, value: object) -> date | None:
        try:
            return date.fromisoformat(str(value)[:10])
        except Exception:
            return None

    def _valuation_complete(self, metric: dict, rows: list[dict]) -> bool:
        target = self._parse_date(metric.get("report_period"))
        if not target or metric.get("net_profit") is None:
            return False
        for row in rows:
            trade = self._parse_date(row.get("trade_date"))
            if not trade or not target - timedelta(days=14) <= trade <= target:
                continue
            if row.get("total_market_value") is None:
                continue
            return metric.get("net_profit") <= 0 or row.get("pe") is not None
        return False

    def _source_result(self, method: str, *args, empty_is_success: bool = True) -> SourceResult:
        errors = []
        sources = self.runner.sources
        if method == "fetch_annual_valuations":
            sources = sorted(sources, key=lambda source: 0 if source.name == "BaoStock" else 1)
        for source in sources:
            func = getattr(source, method, None)
            if not func:
                continue
            try:
                result = func(*args)
            except Exception as exc:
                errors.append(f"{source.name}: {exc}")
                continue
            if isinstance(result, SourceResult):
                if result.ok and (result.rows or empty_is_success):
                    return SourceResult(True, [{**row, "_source_name": source.name} for row in result.rows])
                if not result.ok:
                    errors.append(result.error or source.name)
                continue
            rows = list(result or [])
            if rows or empty_is_success:
                return SourceResult(True, [{**row, "_source_name": source.name} for row in rows])
        return SourceResult(False, [], "; ".join(errors) or "无可用数据源")

    def _scan_annual_reports(self, conn) -> bool:
        ran = False
        jobs = conn.execute(
            """
            SELECT * FROM a_share_update_jobs
            WHERE job_type = 'annual_report_scan'
              AND status <> 'stopped'
              AND (next_run_at IS NULL OR next_run_at <= ?)
            ORDER BY target_year
            """,
            (self._iso(),),
        ).fetchall()
        for job in jobs:
            ran = True
            year = int(job["target_year"])
            waiting = {
                row["code"]
                for row in conn.execute(
                    """
                    SELECT code FROM a_share_year_tasks
                    WHERE year = ? AND data_type = 'annual_report' AND status = 'waiting_report'
                    """,
                    (year,),
                ).fetchall()
            }
            if not waiting:
                self._set_job(conn, "annual_report_scan", year, "stopped", None, success=True)
                continue
            self._set_job(conn, "annual_report_scan", year, "running", self._next_day())
            result = self._source_result("fetch_annual_report_scan", year)
            stat = UpdateStat(f"年报批量检查-{year}", self.runner._now())
            if not result.ok:
                stat.failed_count = len(waiting)
                stat.notes = result.error
                self.runner._report(conn, stat)
                self._set_job(conn, "annual_report_scan", year, "failed", self._next_day(), result.error)
                continue
            expected_period = f"{year}-12-31"
            rows = [
                row
                for row in result.rows
                if row.get("code") in waiting and row.get("report_period") == expected_period
            ]
            if rows:
                db.update_stock_industries(conn, rows, db.DEFAULT_MARKET)
                db.upsert_many(conn, "financial_metrics", self.runner._clean_metrics(rows, rows[0]["_source_name"]))
                codes = {
                    row["code"]
                    for row in conn.execute(
                        """
                        SELECT m.code
                        FROM financial_metrics m
                        JOIN a_share_year_tasks t
                          ON t.code = m.code
                         AND t.year = ?
                         AND t.data_type = 'annual_report'
                         AND t.status = 'waiting_report'
                        WHERE m.market_type = ? AND m.report_period = ?
                        """,
                        (year, db.DEFAULT_MARKET, expected_period),
                    ).fetchall()
                }
                self._complete_tasks(conn, codes, year, "annual_report")
                stocks = [
                    dict(row)
                    for row in conn.execute(
                        f"SELECT * FROM stocks WHERE market_type = ? AND code IN ({','.join('?' for _ in codes)})",
                        [db.DEFAULT_MARKET, *sorted(codes)],
                    ).fetchall()
                ] if codes else []
                if stocks:
                    self.runner._update_main_businesses(conn, stocks)
                stat.success_count = len(codes)
            remaining = conn.execute(
                """
                SELECT COUNT(*) FROM a_share_year_tasks
                WHERE year = ? AND data_type = 'annual_report' AND status = 'waiting_report'
                """,
                (year,),
            ).fetchone()[0]
            stat.missing_count = int(remaining)
            self.runner._report(conn, stat)
            self._set_job(
                conn,
                "annual_report_scan",
                year,
                "waiting" if remaining else "stopped",
                self._next_week() if remaining else None,
                success=True,
            )
        return ran

    def _process_prospectus_supplements(self, conn) -> None:
        self.runner._update_prospectus_candidates(conn, self.today)

    def _complete_tasks(self, conn, codes: set[str], year: int, data_type: str) -> None:
        if not codes:
            return
        marks = ",".join("?" for _ in codes)
        now = self._iso()
        conn.execute(
            f"""
            UPDATE a_share_year_tasks
            SET status = 'completed', next_retry_date = NULL, error = '', completed_at = ?, updated_at = ?
            WHERE year = ? AND data_type = ? AND code IN ({marks})
            """,
            [now, now, year, data_type, *sorted(codes)],
        )
        conn.commit()

    def _due_tasks(self, conn, data_type: str) -> list[dict]:
        return [
            dict(row)
            for row in conn.execute(
                """
                SELECT t.* FROM a_share_year_tasks t
                JOIN stocks s ON s.code = t.code AND s.market_type = ? AND s.status = '正常上市'
                WHERE t.data_type = ?
                  AND (t.status = 'pending' OR (t.status = 'failed' AND t.next_retry_date <= ?))
                ORDER BY t.code, t.year
                """,
                (db.DEFAULT_MARKET, data_type, self.today.isoformat()),
            ).fetchall()
        ]

    def _fill_annual_valuations(self, conn) -> None:
        grouped = defaultdict(list)
        for task in self._due_tasks(conn, "annual_valuation"):
            grouped[task["code"]].append(task)
        stat = UpdateStat("年度估值后台补齐", self.runner._now())
        for code, tasks in grouped.items():
            years = {int(task["year"]) for task in tasks}
            metrics = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM financial_metrics
                    WHERE market_type = ? AND code = ? AND substr(report_period, 6, 5) = '12-31'
                    """,
                    (db.DEFAULT_MARKET, code),
                ).fetchall()
                if int(row["report_period"][:4]) in years
            ]
            result = self._source_result("fetch_annual_valuations", code, metrics, empty_is_success=False)
            if result.ok and result.rows:
                rows = [
                    {**row, "market_type": db.DEFAULT_MARKET, "source": row["_source_name"], "updated_at": self._iso()}
                    for row in result.rows
                    if self._parse_date(row.get("trade_date")) and int(str(row["trade_date"])[:4]) in years
                ]
                db.upsert_many(conn, "valuation_snapshots", self.runner._table_rows(rows, VALUATION_COLUMNS))
            for task in tasks:
                year = int(task["year"])
                metric = next((item for item in metrics if int(item["report_period"][:4]) == year), {})
                values = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM valuation_snapshots WHERE market_type = ? AND code = ?",
                        (db.DEFAULT_MARKET, code),
                    ).fetchall()
                ]
                if metric and self._valuation_complete(metric, values):
                    self._complete_tasks(conn, {code}, year, "annual_valuation")
                    stat.success_count += 1
                else:
                    self._fail_task(conn, code, year, "annual_valuation", result.error or "缺少报告期价格、市值、净利润或PE")
                    stat.failed_count += 1
        if grouped:
            self.runner._report(conn, stat)

    def _fill_annual_dividends(self, conn) -> None:
        grouped = defaultdict(list)
        for task in self._due_tasks(conn, "annual_dividend_yield"):
            grouped[task["code"]].append(task)
        stat = UpdateStat("年度股息率后台补齐", self.runner._now())
        for code, tasks in grouped.items():
            years = {int(task["year"]) for task in tasks}
            result = self._source_result("fetch_annual_dividend_yields", code, 10)
            source_name = next(
                (
                    source.name
                    for source in self.runner.sources
                    if getattr(source, "fetch_annual_dividend_yields", None)
                ),
                "无可用数据源",
            )
            rows = [row for row in result.rows if int(row.get("dividend_year") or 0) in years] if result.ok else []
            if result.ok and not result.rows:
                rows = [
                    {"code": code, "dividend_year": year, "dividend_yield": 0, "status": "无现金分红", "missing_reason": ""}
                    for year in years
                ]
            if rows:
                cleaned = [
                    {
                        "market_type": db.DEFAULT_MARKET,
                        "code": code,
                        "dividend_year": row["dividend_year"],
                        "dividend_yield": row.get("dividend_yield"),
                        "status": row.get("status") or "缺失",
                        "missing_reason": row.get("missing_reason") or "",
                        "source": row.get("_source_name") or source_name,
                        "updated_at": self._iso(),
                    }
                    for row in rows
                ]
                db.upsert_many(conn, "annual_dividend_yields", self.runner._table_rows(cleaned, ANNUAL_DIVIDEND_COLUMNS))
            rows_by_year = {int(row["dividend_year"]): row for row in rows}
            for year in years:
                row = rows_by_year.get(year, {})
                if row.get("status") in ("已计算", "已实施", "无现金分红"):
                    self._complete_tasks(conn, {code}, year, "annual_dividend_yield")
                    stat.success_count += 1
                elif row.get("status") == "待实施":
                    self._fail_task(conn, code, year, "annual_dividend_yield", row.get("missing_reason") or "现金分红尚未实施")
                    stat.success_count += 1
                else:
                    self._fail_task(conn, code, year, "annual_dividend_yield", result.error or "年度股息率必要数据缺失")
                    stat.failed_count += 1
        if grouped:
            self.runner._report(conn, stat)

    def _fail_task(self, conn, code: str, year: int, data_type: str, error: str) -> None:
        conn.execute(
            """
            UPDATE a_share_year_tasks
            SET status = 'failed', next_retry_date = ?, error = ?, completed_at = NULL, updated_at = ?
            WHERE code = ? AND year = ? AND data_type = ?
            """,
            (self._next_day()[:10], error, self._iso(), code, year, data_type),
        )
        conn.commit()


def trigger_a_share_update(db_path: str | Path = db.DEFAULT_DB) -> None:
    def worker() -> None:
        AShareCoordinator(db_path=db_path).run_once()

    threading.Thread(target=worker, daemon=True).start()


def start_a_share_background(db_path: str | Path = db.DEFAULT_DB) -> None:
    global _SCHEDULER_STARTED
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True
    trigger_a_share_update(db_path)

    def daily() -> None:
        while True:
            now = datetime.now(BEIJING_TZ)
            target = now.replace(hour=8, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            time.sleep(max(1, (target - now).total_seconds()))
            trigger_a_share_update(db_path)
            time.sleep(60)

    threading.Thread(target=daily, daemon=True).start()
