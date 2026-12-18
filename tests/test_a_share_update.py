from __future__ import annotations

import fcntl
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from stockdata import db
from stockdata.a_share_update import AShareCoordinator, _SYNCED_DATABASES
from stockdata.source_common import SourceResult


NOW = datetime(2026, 6, 11, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


class CoordinatorSource:
    name = "协调器测试源"

    def __init__(self) -> None:
        self.calls = {
            "stocks": 0,
            "latest": 0,
            "reports": 0,
            "annual_valuations": 0,
            "dividends": 0,
            "main_business": 0,
        }

    def fetch_stocks(self):
        self.calls["stocks"] += 1
        return [
            {
                "code": "600000",
                "name": "测试股票",
                "market": "沪市",
                "status": "正常上市",
                "industry": "测试",
                "main_business": "",
                "listed_date": "2024-01-01",
            }
        ]

    def fetch_valuations(self, stocks=None):
        self.calls["latest"] += 1
        return [
            {
                "code": "600000",
                "trade_date": "2026-06-11",
                "total_market_value": 2000,
                "float_market_value": 1800,
                "pe": 20,
                "pb": None,
                "ps": None,
                "dividend_yield": None,
                "latest_price": 20,
            }
        ]

    def fetch_annual_report_scan(self, year):
        self.calls["reports"] += 1
        return SourceResult(
            True,
            [
                {
                    "code": "600000",
                    "report_period": f"{year}-12-31",
                    "net_profit": 100,
                    "total_shares": 100,
                    "eps": 1,
                    "industry": "测试",
                }
            ],
        )

    def fetch_annual_valuations(self, code, metrics):
        self.calls["annual_valuations"] += 1
        return [
            {
                "code": code,
                "trade_date": metric["report_period"],
                "total_market_value": 1000,
                "float_market_value": None,
                "pe": 10,
                "pb": None,
                "ps": None,
                "dividend_yield": None,
                "latest_price": 10,
            }
            for metric in metrics
        ]

    def fetch_annual_dividend_yields(self, code, years=10):
        self.calls["dividends"] += 1
        return [
            {
                "code": code,
                "dividend_year": year,
                "dividend_yield": 0,
                "status": "无现金分红",
                "missing_reason": "",
            }
            for year in (2024, 2025)
        ]
    def fetch_main_businesses(self, stocks):
        self.calls["main_business"] += 1
        return [
            {
                "code": stock["code"],
                "business_status": "resolved",
                "main_business": "测试产品",
                "main_business_report_period": stock["target_report_period"],
                "main_business_checked_period": stock["target_report_period"],
                "main_business_revenue": 100,
                "main_business_currency": "CNY",
                "main_business_source": self.name,
            }
            for stock in stocks
        ]


class FailedReportSource(CoordinatorSource):
    def fetch_annual_report_scan(self, year):
        self.calls["reports"] += 1
        return SourceResult(False, [], "年报接口失败")


class EmptyReportSource(CoordinatorSource):
    def fetch_annual_report_scan(self, year):
        self.calls["reports"] += 1
        return SourceResult(True, [])


class WrongYearReportSource(CoordinatorSource):
    def fetch_annual_report_scan(self, year):
        self.calls["reports"] += 1
        return SourceResult(
            True,
            [
                {
                    "code": "600000",
                    "report_period": f"{year - 1}-12-31",
                    "net_profit": 100,
                    "total_shares": 100,
                    "eps": 1,
                }
            ],
        )


class EmptyDividendSource(CoordinatorSource):
    def fetch_annual_dividend_yields(self, code, years=10):
        self.calls["dividends"] += 1
        return []


class PendingDividendSource(CoordinatorSource):
    def fetch_annual_dividend_yields(self, code, years=10):
        self.calls["dividends"] += 1
        return [
            {
                "code": code,
                "dividend_year": 2025,
                "dividend_yield": 3,
                "status": "待实施",
                "missing_reason": "现金分红尚未实施",
            }
        ]


class UnknownListedDateSource(CoordinatorSource):
    def fetch_stocks(self):
        rows = super().fetch_stocks()
        rows[0]["listed_date"] = ""
        return rows


class PoolSource:
    name = "股票池测试源"

    def __init__(self, count: int) -> None:
        self.count = count

    def fetch_stocks(self):
        return [
            {
                "code": f"60000{index}",
                "name": f"股票{index}",
                "market": "沪市",
                "status": "正常上市",
                "industry": "测试",
                "main_business": "",
                "listed_date": "2020-01-01",
            }
            for index in range(self.count)
        ]


class TestAShareUpdate(unittest.TestCase):
    def setUp(self):
        _SYNCED_DATABASES.clear()

    def test_coordinator_completes_history_and_same_day_does_not_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = CoordinatorSource()
            self.assertTrue(AShareCoordinator(path, [source], NOW).run_once())
            first_calls = dict(source.calls)
            self.assertEqual(first_calls, {
                "stocks": 1,
                "latest": 1,
                "reports": 2,
                "annual_valuations": 1,
                "dividends": 1,
                "main_business": 2,
            })
            conn = db.connect(path)
            tasks = conn.execute("SELECT data_type, status FROM a_share_year_tasks").fetchall()
            self.assertEqual(len(tasks), 6)
            self.assertEqual({row["status"] for row in tasks}, {"completed"})
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0],
                0,
            )
            self.assertEqual(conn.execute("SELECT main_business FROM stocks").fetchone()[0], "测试产品")
            conn.close()
            self.assertTrue(AShareCoordinator(path, [source], NOW).run_once())
            self.assertEqual(source.calls, first_calls)

    def test_existing_complete_history_migrates_without_history_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_history(path, dividends=(2024, 2025))
            source = CoordinatorSource()
            AShareCoordinator(path, [source], NOW).run_once()
            self.assertEqual(source.calls["reports"], 0)
            self.assertEqual(source.calls["annual_valuations"], 0)
            self.assertEqual(source.calls["dividends"], 0)
            conn = db.connect(path)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM a_share_year_tasks WHERE status = 'completed'").fetchone()[0],
                6,
            )
            conn.close()

    def test_completed_task_is_never_downgraded_or_redownloaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_history(path, dividends=(2024, 2025))
            source = CoordinatorSource()
            AShareCoordinator(path, [source], NOW).run_once()
            conn = db.connect(path)
            conn.execute(
                "DELETE FROM valuation_snapshots WHERE code = '600000' AND trade_date = '2024-12-31'"
            )
            conn.commit()
            conn.close()
            _SYNCED_DATABASES.clear()
            AShareCoordinator(path, [source], NOW).run_once()
            self.assertEqual(source.calls["annual_valuations"], 0)
            conn = db.connect(path)
            status = conn.execute(
                """
                SELECT status FROM a_share_year_tasks
                WHERE code = '600000' AND year = 2024 AND data_type = 'annual_valuation'
                """
            ).fetchone()[0]
            self.assertEqual(status, "completed")
            conn.close()

    def test_dividend_download_does_not_rewrite_completed_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_history(path, dividends=(2024,))
            conn = db.connect(path)
            conn.execute("UPDATE annual_dividend_yields SET dividend_yield = 9.99 WHERE dividend_year = 2024")
            conn.commit()
            conn.close()
            source = CoordinatorSource()
            AShareCoordinator(path, [source], NOW).run_once()
            self.assertEqual(source.calls["dividends"], 1)
            conn = db.connect(path)
            value = conn.execute(
                "SELECT dividend_yield FROM annual_dividend_yields WHERE code = '600000' AND dividend_year = 2024"
            ).fetchone()[0]
            self.assertEqual(value, 9.99)
            conn.close()

    def test_failed_report_scan_keeps_waiting_and_retries_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = FailedReportSource()
            AShareCoordinator(path, [source], NOW).run_once()
            first_report_calls = source.calls["reports"]
            conn = db.connect(path)
            self.assertGreater(first_report_calls, 0)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM a_share_year_tasks WHERE data_type = 'annual_report' AND status = 'waiting_report'"
                ).fetchone()[0],
                2,
            )
            jobs = conn.execute(
                "SELECT status, next_run_at FROM a_share_update_jobs WHERE job_type = 'annual_report_scan'"
            ).fetchall()
            self.assertEqual({row["status"] for row in jobs}, {"failed"})
            self.assertTrue(all(row["next_run_at"].startswith("2026-06-12") for row in jobs))
            conn.close()
            AShareCoordinator(path, [source], NOW).run_once()
            self.assertEqual(source.calls["reports"], first_report_calls)
            tomorrow = NOW.replace(day=12)
            AShareCoordinator(path, [source], tomorrow).run_once()
            self.assertEqual(source.calls["reports"], first_report_calls * 2)

    def test_empty_report_scan_waits_seven_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = EmptyReportSource()
            AShareCoordinator(path, [source], NOW).run_once()
            first_report_calls = source.calls["reports"]
            self.assertEqual(first_report_calls, 2)
            AShareCoordinator(path, [source], NOW.replace(day=17)).run_once()
            self.assertEqual(source.calls["reports"], first_report_calls)
            AShareCoordinator(path, [source], NOW.replace(day=18)).run_once()
            self.assertEqual(source.calls["reports"], first_report_calls * 2)

    def test_report_scan_only_completes_matching_report_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = WrongYearReportSource()
            AShareCoordinator(path, [source], NOW).run_once()
            conn = db.connect(path)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM a_share_year_tasks WHERE data_type = 'annual_report' AND status = 'completed'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM a_share_year_tasks WHERE data_type = 'annual_report' AND status = 'waiting_report'"
                ).fetchone()[0],
                2,
            )
            conn.close()

    def test_report_scan_does_not_start_before_february(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = CoordinatorSource()
            january = NOW.replace(month=1, day=15)
            AShareCoordinator(path, [source], january).run_once()
            self.assertEqual(source.calls["reports"], 1)
            conn = db.connect(path)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM a_share_year_tasks WHERE year = 2025 AND data_type = 'annual_report'"
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_cross_process_file_lock_skips_duplicate_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            lock_path = path.parent / "a_share_update.lock"
            with lock_path.open("a+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertFalse(AShareCoordinator(path, [CoordinatorSource()], NOW).run_once())
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def test_schema_rejects_invalid_task_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            with self.assertRaises(Exception):
                conn.execute(
                    """
                    INSERT INTO a_share_year_tasks
                        (code, year, data_type, status, updated_at)
                    VALUES ('600000', 2025, 'annual_report', 'invalid', '2026-06-11')
                    """
                )
            with self.assertRaises(Exception):
                conn.execute(
                    """
                    INSERT INTO a_share_year_tasks
                        (code, year, data_type, status, updated_at)
                    VALUES ('600000', 2025, 'annual_report', 'pending', '2026-06-11')
                    """
                )
            conn.close()

    def test_complete_stock_pool_marks_absent_stock_outside_target_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_stock_pool(path, 10)
            coordinator = AShareCoordinator(path, [PoolSource(9)], NOW)
            conn = db.connect(path)
            coordinator._ensure_daily_jobs(conn)
            coordinator._run_daily_job(conn, "stock_pool")
            statuses = {
                row["code"]: row["status"]
                for row in conn.execute("SELECT code, status FROM stocks WHERE market_type = ?", (db.DEFAULT_MARKET,))
            }
            self.assertEqual(statuses["600009"], "已退出股票池")
            job = conn.execute(
                "SELECT status FROM a_share_update_jobs WHERE job_type = 'stock_pool' AND target_year = 0"
            ).fetchone()
            self.assertEqual(job["status"], "completed")
            conn.close()

    def test_successful_empty_dividend_result_completes_pending_years(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_history(path, dividends=())
            source = EmptyDividendSource()
            AShareCoordinator(path, [source], NOW).run_once()
            conn = db.connect(path)
            rows = conn.execute(
                "SELECT status, source FROM annual_dividend_yields WHERE code = '600000' ORDER BY dividend_year"
            ).fetchall()
            self.assertEqual([row["status"] for row in rows], ["无现金分红", "无现金分红"])
            self.assertEqual({row["source"] for row in rows}, {"协调器测试源"})
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM a_share_year_tasks WHERE data_type = 'annual_dividend_yield' AND status = 'completed'"
                ).fetchone()[0],
                2,
            )
            conn.close()

    def test_pending_dividend_is_stored_and_retried_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_history(path, dividends=(2024,))
            source = PendingDividendSource()
            AShareCoordinator(path, [source], NOW).run_once()
            conn = db.connect(path)
            dividend = conn.execute(
                "SELECT dividend_yield, status, missing_reason FROM annual_dividend_yields WHERE code = '600000' AND dividend_year = 2025"
            ).fetchone()
            self.assertEqual((dividend["dividend_yield"], dividend["status"]), (3, "待实施"))
            task = conn.execute(
                """
                SELECT status, next_retry_date, error FROM a_share_year_tasks
                WHERE code = '600000' AND year = 2025 AND data_type = 'annual_dividend_yield'
                """
            ).fetchone()
            self.assertEqual(task["status"], "failed")
            self.assertEqual(task["next_retry_date"], "2026-06-12")
            self.assertEqual(task["error"], "现金分红尚未实施")
            conn.close()

    def test_interrupted_daily_job_is_not_retried_same_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            coordinator = AShareCoordinator(path, [PoolSource(1)], NOW)
            conn = db.connect(path)
            db.init_schema(conn)
            coordinator._ensure_daily_jobs(conn)
            with patch.object(coordinator.runner, "_load_stock_pool", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    coordinator._run_daily_job(conn, "stock_pool")
            job = conn.execute(
                "SELECT status, next_run_at FROM a_share_update_jobs WHERE job_type = 'stock_pool' AND target_year = 0"
            ).fetchone()
            self.assertEqual(job["status"], "running")
            self.assertTrue(job["next_run_at"].startswith("2026-06-12"))
            self.assertFalse(coordinator._run_daily_job(conn, "stock_pool"))
            conn.close()

    def test_unknown_listed_date_is_reported_without_inventing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = UnknownListedDateSource()
            AShareCoordinator(path, [source], NOW).run_once()
            self.assertEqual(source.calls["reports"], 0)
            self.assertEqual(source.calls["annual_valuations"], 0)
            self.assertEqual(source.calls["dividends"], 0)
            conn = db.connect(path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM a_share_year_tasks").fetchone()[0], 0)
            report = conn.execute("SELECT notes FROM update_reports WHERE data_type = '股票池'").fetchone()
            self.assertIn("上市日期", report["notes"])
            conn.close()

    def test_corrected_listed_date_removes_pre_listing_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            self._seed_stock_pool(path, 1)
            conn = db.connect(path)
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "report_period": "2020-12-31",
                        "net_profit": 100,
                        "source": "测试源",
                        "updated_at": "2026-06-11",
                    }
                ],
            )
            coordinator = AShareCoordinator(path, [CoordinatorSource()], NOW)
            coordinator._sync_year_tasks(conn)
            self.assertGreater(
                conn.execute("SELECT COUNT(*) FROM a_share_year_tasks WHERE year < 2024").fetchone()[0],
                0,
            )
            conn.execute("UPDATE stocks SET listed_date = '2024-01-01' WHERE code = '600000'")
            conn.commit()
            coordinator._sync_year_tasks(conn)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM a_share_year_tasks WHERE year < 2024").fetchone()[0],
                0,
            )
            conn.close()

    def _seed_history(self, path: Path, dividends: tuple[int, ...]) -> None:
        conn = db.connect(path)
        db.init_schema(conn)
        db.upsert_many(
            conn,
            "stocks",
            [
                {
                    "code": "600000",
                    "market_type": db.DEFAULT_MARKET,
                    "name": "测试股票",
                    "market": "沪市",
                    "status": "正常上市",
                    "industry": "测试",
                    "main_business": "",
                    "listed_date": "2024-01-01",
                    "source": "测试源",
                    "updated_at": "2026-06-11",
                }
            ],
        )
        metrics = []
        valuations = []
        for year in (2024, 2025):
            metrics.append(
                {
                    "code": "600000",
                    "market_type": db.DEFAULT_MARKET,
                    "report_period": f"{year}-12-31",
                    "net_profit": 100,
                    "total_shares": 100,
                    "eps": 1,
                    "source": "测试源",
                    "updated_at": "2026-06-11",
                }
            )
            valuations.append(
                {
                    "code": "600000",
                    "market_type": db.DEFAULT_MARKET,
                    "trade_date": f"{year}-12-31",
                    "total_market_value": 1000,
                    "float_market_value": None,
                    "pe": 10,
                    "pb": None,
                    "ps": None,
                    "dividend_yield": None,
                    "latest_price": 10,
                    "source": "测试源",
                    "updated_at": "2026-06-11",
                }
            )
        db.upsert_many(conn, "financial_metrics", metrics)
        db.upsert_many(conn, "valuation_snapshots", valuations)
        db.upsert_many(
            conn,
            "annual_dividend_yields",
            [
                {
                    "market_type": db.DEFAULT_MARKET,
                    "code": "600000",
                    "dividend_year": year,
                    "dividend_yield": 1,
                    "status": "已计算",
                    "missing_reason": "",
                    "source": "测试源",
                    "updated_at": "2026-06-11",
                }
                for year in dividends
            ],
        )
        conn.close()

    def _seed_stock_pool(self, path: Path, count: int) -> None:
        conn = db.connect(path)
        db.init_schema(conn)
        db.upsert_many(
            conn,
            "stocks",
            [
                {
                    "code": f"60000{index}",
                    "market_type": db.DEFAULT_MARKET,
                    "name": f"股票{index}",
                    "market": "沪市",
                    "status": "正常上市",
                    "industry": "测试",
                    "main_business": "",
                    "listed_date": "2020-01-01",
                    "source": "测试源",
                    "updated_at": "2026-06-10",
                }
                for index in range(count)
            ],
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()
