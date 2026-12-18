from __future__ import annotations
from helpers import *
class TestUpdaterTest(unittest.TestCase):
    def test_detail_refresh_only_downloads_due_current_stock(self):
        class DetailSource:
            name = "详情源"
            def __init__(self):
                self.shareholder_calls = 0
                self.announcement_calls = 0
                self.stock_pool_calls = 0
            def fetch_stocks(self):
                self.stock_pool_calls += 1
                return []
            def fetch_shareholders(self, stock):
                self.shareholder_calls += 1
                return [{
                    "code": stock["code"], "report_period": "2026-03-31",
                    "holder_type": "十大股东", "holder_name": "测试股东",
                    "shares": 100, "ratio": 1, "shares_change": None,
                    "ratio_change": None, "change_direction": "新进",
                }]
            def fetch_company_announcements(self, stock):
                self.announcement_calls += 1
                return [{
                    "code": stock["code"], "announcement_date": "2026-07-01",
                    "title": "签订经营合同", "category": "日常经营",
                    "url": "", "source": "CNInfo/日常经营",
                }]
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            stock = {
                "code": "600000", "market_type": db.DEFAULT_MARKET, "name": "浦发银行",
                "market": "沪市", "status": "正常上市", "industry": "银行",
                "main_business": "", "listed_date": "1999-11-10",
                "source": "测试", "updated_at": "2026-07-02",
            }
            db.upsert_many(conn, "stocks", [stock])
            source = DetailSource()
            runner = UpdateRunner(sources=[source])
            runner.refresh_detail_data(conn, stock)
            runner.refresh_detail_data(conn, stock)
            self.assertEqual(source.shareholder_calls, 1)
            self.assertEqual(source.announcement_calls, 1)
            self.assertEqual(source.stock_pool_calls, 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM shareholders WHERE code='600000'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_announcements WHERE code='600000'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stock_data_refresh_status").fetchone()[0], 2)
            conn.close()

    def test_detail_refresh_empty_result_writes_missing_reason_and_status(self):
        class EmptyDetailSource:
            name = "空详情源"
            def fetch_shareholders(self, stock):
                return []
            def fetch_company_announcements(self, stock):
                return []
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            stock = {
                "code": "600000", "market_type": db.DEFAULT_MARKET, "name": "浦发银行",
                "market": "沪市", "status": "正常上市", "industry": "银行",
                "main_business": "", "listed_date": "1999-11-10",
                "source": "测试", "updated_at": "2026-07-02",
            }
            db.upsert_many(conn, "stocks", [stock])
            UpdateRunner(sources=[EmptyDetailSource()]).refresh_detail_data(conn, stock)
            issues = conn.execute(
                "SELECT data_type, reason FROM stock_data_issues WHERE code='600000' ORDER BY data_type"
            ).fetchall()
            self.assertEqual({row["data_type"] for row in issues}, {"股东", "最近公告新闻"})
            self.assertEqual({row["reason"] for row in issues}, {"数据源返回空"})
            statuses = conn.execute("SELECT status FROM stock_data_refresh_status WHERE code='600000'").fetchall()
            self.assertEqual({row["status"] for row in statuses}, {"failed"})
            conn.close()

    def test_detail_refresh_request_failure_keeps_old_rows(self):
        class ErrorDetailSource:
            name = "失败详情源"
            def fetch_shareholders(self, stock):
                raise RuntimeError("网络失败")
            def fetch_company_announcements(self, stock):
                raise RuntimeError("网络失败")
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            stock = {
                "code": "600000", "market_type": db.DEFAULT_MARKET, "name": "浦发银行",
                "market": "沪市", "status": "正常上市", "industry": "银行",
                "main_business": "", "listed_date": "1999-11-10",
                "source": "测试", "updated_at": "2026-07-02",
            }
            db.upsert_many(conn, "stocks", [stock])
            db.upsert_many(conn, "shareholders", [{
                "code": "600000", "market_type": db.DEFAULT_MARKET, "report_period": "2026-03-31",
                "holder_type": "十大股东", "holder_name": "旧股东",
                "shares": 100, "ratio": 1, "shares_change": None,
                "ratio_change": None, "change_direction": "不变",
                "source": "旧源", "updated_at": "2026-07-01",
            }])
            db.upsert_company_announcements(conn, [{
                "code": "600000", "market_type": db.DEFAULT_MARKET, "announcement_date": "2026-07-01",
                "title": "旧公告", "category": "日常经营", "url": "",
                "source": "CNInfo/日常经营", "updated_at": "2026-07-01",
            }])
            db.record_detail_refresh_success(conn, db.DEFAULT_MARKET, "600000", "股东", "旧源", "2026-06-20T00:00:00")
            db.record_detail_refresh_success(conn, db.DEFAULT_MARKET, "600000", "最近公告新闻", "旧源", "2026-06-20T00:00:00")
            UpdateRunner(sources=[ErrorDetailSource()]).refresh_detail_data(conn, stock)
            holder = conn.execute("SELECT holder_name FROM shareholders WHERE code='600000'").fetchone()
            announcement = conn.execute("SELECT title FROM company_announcements WHERE code='600000'").fetchone()
            issues = conn.execute("SELECT data_type, reason FROM stock_data_issues WHERE code='600000'").fetchall()
            self.assertEqual(holder["holder_name"], "旧股东")
            self.assertEqual(announcement["title"], "旧公告")
            self.assertEqual({row["data_type"] for row in issues}, {"股东", "最近公告新闻"})
            self.assertEqual({row["reason"] for row in issues}, {"网络失败"})
            conn.close()

    def test_bootstrap_loads_stocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            runner = UpdateRunner(db_path=db_path, sources=[FakeSource()])
            runner.bootstrap()
            conn = db.connect(db_path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM valuation_snapshots").fetchone()[0], 8)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics").fetchone()[0], 6)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM shareholders").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_announcements").fetchone()[0], 2)
            row = conn.execute("SELECT change_direction FROM shareholders WHERE code='600000'").fetchone()
            self.assertEqual(row["change_direction"], "增加")
            conn.close()

    def test_shareholders_and_announcements_receive_stock_context(self):
        class StockAwareSource:
            name = "上下文源"
            def fetch_shareholders(self, stock):
                if not isinstance(stock, dict) or stock.get("cik") != "0001":
                    raise RuntimeError("缺少股票上下文")
                return [{"code": stock["code"], "report_period": "2026-04-30", "holder_type": "主要股东", "holder_name": "Holder", "shares": 1, "ratio": 1, "shares_change": None, "ratio_change": None, "change_direction": "新进"}]
            def fetch_company_announcements(self, stock):
                if not isinstance(stock, dict) or stock.get("cik") != "0001":
                    raise RuntimeError("缺少股票上下文")
                return [{"code": stock["code"], "announcement_date": "2026-06-01", "title": "Current report", "category": "8-K", "url": "", "source": "SEC/8-K/0001"}]
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            stock = {
                "code": "TEST", "market_type": US_MARKET, "name": "Test", "market": "NASDAQ",
                "status": "正常上市", "industry": "测试", "main_business": "",
                "listed_date": "2026-01-01", "cik": "0001", "source": "测试", "updated_at": "2026-06-20",
            }
            db.upsert_many(conn, "stocks", [stock])
            runner = UpdateRunner(db_path=Path(tmp) / "test.sqlite", sources=[StockAwareSource()], market_type=US_MARKET)
            stocks = runner._existing_stocks(conn, None)
            self.assertEqual(runner._update_by_stock(conn, stocks, "股东", "fetch_shareholders", "shareholders", ["holder_name"]).success_count, 1)
            self.assertEqual(runner._update_by_stock(conn, stocks, "最近公告新闻", "fetch_company_announcements", "company_announcements", ["title"]).success_count, 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM shareholders").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_announcements").fetchone()[0], 1)
            conn.close()
    def test_a_history_update_writes_real_history_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            conn = db.connect(db_path)
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "浦发银行",
                        "market": "沪市",
                        "status": "正常上市",
                        "industry": "银行",
                        "main_business": "",
                        "listed_date": "1999-11-10",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    },
                    {
                        "code": "AAPL",
                        "market_type": US_MARKET,
                        "name": "Apple Inc.",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "科技",
                        "main_business": "",
                        "listed_date": "1980-12-12",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    },
                ],
            )
            metrics = []
            for period in ["2025-12-31", "2024-12-31", "2023-12-31"]:
                metrics.append(
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "report_period": period,
                        "net_profit": 20,
                        "total_shares": 1000,
                        "eps": 1,
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                )
            db.upsert_many(conn, "financial_metrics", metrics)
            conn.close()
            runner = UpdateRunner(db_path=db_path, sources=[FakeSource()])
            conn = db.connect(db_path)
            stocks = runner._existing_stocks(conn, None)
            valuation_stat = runner._update_annual_valuations(conn, stocks)
            dividend_stat = runner._update_annual_dividend_yields(conn, stocks)
            self.assertEqual(valuation_stat.success_count, 1)
            self.assertEqual(dividend_stat.success_count, 1)
            self.assertEqual(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM valuation_snapshots
                    WHERE market_type = ? AND code = '600000' AND trade_date <= '2025-12-31'
                    """,
                    (db.DEFAULT_MARKET,),
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM annual_dividend_yields WHERE market_type = ? AND code = '600000'",
                    (db.DEFAULT_MARKET,),
                ).fetchone()[0],
                10,
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_statements").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM valuation_snapshots WHERE market_type = ?", (US_MARKET,)).fetchone()[0], 0)
            conn.close()

    def test_a_annual_dividend_rows_keep_source_statuses(self):
        class DividendSource:
            name = "股息率源"
            def fetch_annual_dividend_yields(self, code, years=10):
                return [
                    {"code": code, "dividend_year": 2025, "dividend_yield": 12.34, "status": "已实施", "missing_reason": ""},
                    {"code": code, "dividend_year": 2024, "dividend_yield": None, "status": "缺失", "missing_reason": "缺少现金分红-股息率"},
                ]
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            conn = db.connect(db_path)
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "浦发银行",
                        "market": "沪市",
                        "status": "正常上市",
                        "industry": "银行",
                        "main_business": "",
                        "listed_date": "1999-11-10",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            runner = UpdateRunner(db_path=db_path, sources=[DividendSource()])
            stat = runner._update_annual_dividend_yields(conn, runner._existing_stocks(conn, None))
            self.assertEqual(stat.success_count, 1)
            self.assertEqual(stat.missing_count, 1)
            rows = conn.execute(
                """
                SELECT dividend_year, dividend_yield, status, missing_reason
                FROM annual_dividend_yields
                WHERE market_type = ? AND code = '600000'
                ORDER BY dividend_year DESC
                """,
                (db.DEFAULT_MARKET,),
            ).fetchall()
            self.assertEqual((rows[0]["dividend_year"], rows[0]["dividend_yield"], rows[0]["status"]), (2025, 12.34, "已实施"))
            self.assertEqual((rows[1]["dividend_year"], rows[1]["dividend_yield"], rows[1]["status"]), (2024, None, "缺失"))
            self.assertEqual(rows[1]["missing_reason"], "缺少现金分红-股息率")
            conn.close()

    def test_a_annual_dividend_failure_writes_missing_year_rows(self):
        class EmptyFailureSource:
            name = "失败源"
            def fetch_annual_dividend_yields(self, code, years=10):
                return []
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            conn = db.connect(db_path)
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "浦发银行",
                        "market": "沪市",
                        "status": "正常上市",
                        "industry": "银行",
                        "main_business": "",
                        "listed_date": "1999-11-10",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            runner = UpdateRunner(db_path=db_path, sources=[EmptyFailureSource()])
            stat = runner._update_annual_dividend_yields(conn, runner._existing_stocks(conn, None))
            self.assertEqual(stat.success_count, 0)
            self.assertEqual(stat.failed_count, 1)
            self.assertEqual(stat.missing_count, 10)
            rows = conn.execute(
                """
                SELECT dividend_yield, status, missing_reason
                FROM annual_dividend_yields
                WHERE market_type = ? AND code = '600000'
                """,
                (db.DEFAULT_MARKET,),
            ).fetchall()
            self.assertEqual(len(rows), 10)
            self.assertEqual({row["dividend_yield"] for row in rows}, {None})
            self.assertEqual({row["status"] for row in rows}, {"缺失"})
            self.assertEqual({row["missing_reason"] for row in rows}, {"未取得年度分红明细"})
            conn.close()

    def test_a_annual_dividend_skips_pre_listing_years(self):
        listed_year = date.today().year - 2
        class DividendSource:
            name = "股息率源"
            def fetch_annual_dividend_yields(self, code, years=10):
                return [
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": 0,
                        "status": "无现金分红",
                        "missing_reason": "",
                    }
                    for year in range(date.today().year - 1, date.today().year - 11, -1)
                ]
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            conn = db.connect(db_path)
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "301001",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "新股测试",
                        "market": "深市",
                        "status": "正常上市",
                        "industry": "测试",
                        "main_business": "",
                        "listed_date": f"{listed_year}-01-01",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            runner = UpdateRunner(db_path=db_path, sources=[DividendSource()])
            runner._update_annual_dividend_yields(conn, runner._existing_stocks(conn, None))
            years = [
                row["dividend_year"]
                for row in conn.execute(
                    """
                    SELECT dividend_year
                    FROM annual_dividend_yields
                    WHERE market_type = ? AND code = '301001'
                    ORDER BY dividend_year
                    """,
                    (db.DEFAULT_MARKET,),
                ).fetchall()
            ]
            self.assertEqual(years, [listed_year, listed_year + 1])
            conn.close()
    def test_us_stock_filter_excludes_blank_check_classes(self):
        source = UsStockSource()
        self.assertTrue(source._is_common_equity("NVDA", "NVIDIA CORP"))
        self.assertTrue(source._is_common_equity("BRK-B", "Berkshire Hathaway Inc."))
        self.assertFalse(source._is_common_equity("AACB", "Artius II Acquisition Inc."))
        self.assertFalse(source._is_common_equity("AACBR", "Artius II Acquisition Inc. Rights"))
        self.assertFalse(source._is_common_equity("BAC-PL", "BANK OF AMERICA CORP /DE/"))
        self.assertFalse(source._is_common_equity("WENC-UN", "West Enclave Merger Corp."))
        self.assertFalse(source._is_common_equity("VOC", "VOC Energy Trust"))
        self.assertFalse(source._is_common_equity("ZEOWW", "Zeo Energy Corp."))
        self.assertFalse(source._is_common_equity("WTFCN", "WINTRUST FINANCIAL CORP"))
        self.assertFalse(source._is_common_equity("TESTW", "Test Corp Warrants"))
    def test_us_incremental_rotates_stocks_without_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            conn = db.connect(db_path)
            db.init_schema(conn)
            rows = []
            for code, updated_at in [("OLD", "2026-06-01"), ("NEW", "2026-06-02")]:
                rows.append(
                    {
                        "code": code,
                        "market_type": US_MARKET,
                        "name": code,
                        "name_cn": "",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "待补充",
                        "main_business": "",
                        "listed_date": "",
                        "cik": "1",
                        "source_rank": 1,
                        "source": "测试源",
                        "updated_at": updated_at,
                    }
                )
            db.upsert_many(conn, "stocks", rows)
            runner = UpdateRunner(db_path=db_path, sources=[], market_type=US_MARKET)
            first = runner._existing_stocks(conn, 1)
            self.assertEqual(first[0]["code"], "OLD")
            runner._update_latest_metrics_batch(conn, first, years=1)
            second = runner._existing_stocks(conn, 1)
            self.assertEqual(second[0]["code"], "NEW")
            conn.close()
    def test_us_replaced_fiscal_period_removes_old_related_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "financial_metrics", [{
                "code": "TEST", "market_type": US_MARKET, "report_period": "2025-12-31",
                "report_accession": "OLD", "report_form": "10-K", "report_currency": "USD",
                "source": "测试", "updated_at": "2026-06-14",
            }])
            db.upsert_many(conn, "financial_statements", [{
                "code": "TEST", "market_type": US_MARKET, "report_period": "2025-12-31",
                "statement_type": "利润表", "field_name": "营业收入", "field_value": 1,
                "source": "测试", "updated_at": "2026-06-14",
            }])
            db.upsert_many(conn, "valuation_snapshots", [{
                "code": "TEST", "market_type": US_MARKET, "trade_date": "2025-12-31",
                "total_market_value": 1, "source": "测试", "updated_at": "2026-06-14",
            }])
            UpdateRunner(path, [], US_MARKET)._remove_replaced_us_periods(conn, [{"code": "TEST", "report_period": "2025-09-27"}])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_statements").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM valuation_snapshots").fetchone()[0], 0)
            conn.close()
    def test_us_incremental_repairs_partial_stock_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            runner = UpdateRunner(db_path=db_path, sources=[FakeUsSource()], market_type=US_MARKET)
            runner.bootstrap(limit=1)
            conn = db.connect(db_path)
            self.assertEqual(db.stock_counts(conn, US_MARKET)["stocks"], 1)
            conn.close()
            runner.refresh_incremental(limit=1)
            conn = db.connect(db_path)
            self.assertEqual(db.stock_counts(conn, US_MARKET)["stocks"], 2)
            rows = db.list_stocks(conn, {}, market_type=US_MARKET)
            self.assertEqual({row["code"] for row in rows}, {"AAPL", "MSFT"})
            conn.close()
    def test_us_profile_translation_is_refreshed_only_annually(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            source = FakeUsSource()
            runner = UpdateRunner(db_path=db_path, sources=[source], market_type=US_MARKET)
            runner.bootstrap()
            self.assertEqual(source.profile_calls, 1)
            conn = db.connect(db_path)
            period = conn.execute("SELECT profile_report_period FROM stocks WHERE code = 'AAPL'").fetchone()
            self.assertEqual(period["profile_report_period"], "2025-12-31")
            conn.execute(
                """
                UPDATE stocks SET name_cn = '稳定名称', main_business = '稳定业务',
                    main_business_report_period = '2025-12-31', main_business_revenue = 100,
                    main_business_currency = 'USD', main_business_source = 'SEC/Yahoo',
                    main_business_checked_period = '2025-12-31',
                    profile_updated_at = '2026-06-07T00:00:00', profile_report_period = '2025-12-31'
                """
            )
            conn.commit()
            conn.close()
            runner.refresh_incremental(limit=1)
            self.assertEqual(source.profile_calls, 1)
            conn = db.connect(db_path)
            stock = conn.execute("SELECT name_cn, main_business FROM stocks WHERE code = 'AAPL'").fetchone()
            self.assertEqual((stock["name_cn"], stock["main_business"]), ("稳定名称", "稳定业务"))
            conn.close()
    def test_us_profile_refresh_requires_new_annual_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            source = FakeUsSource()
            runner = UpdateRunner(db_path=db_path, sources=[source], market_type=US_MARKET)
            runner.bootstrap()
            conn = db.connect(db_path)
            conn.execute(
                "UPDATE stocks SET profile_updated_at = '2024-01-01T00:00:00', profile_report_period = '2025-12-31'"
            )
            conn.commit()
            conn.close()
            runner.refresh_incremental(limit=2)
            self.assertEqual(source.profile_calls, 1)
            conn = db.connect(db_path)
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "AAPL",
                        "market_type": US_MARKET,
                        "report_period": "2026-05-31",
                        "net_profit": 70,
                        "operating_cash_flow": 100,
                        "source": "测试源",
                        "updated_at": "2026-06-08T00:00:00",
                    }
                ],
            )
            conn.close()
            runner.refresh_incremental(limit=2)
            self.assertEqual(source.profile_calls, 2)
            conn = db.connect(db_path)
            period = conn.execute("SELECT profile_report_period FROM stocks WHERE code = 'AAPL'").fetchone()
            self.assertEqual(period["profile_report_period"], "2026-05-31")
            conn.close()
    def test_us_failed_profile_fetch_remains_due_for_retry(self):
        class FailedProfileSource(FakeUsSource):
            def fetch_profiles(self, stocks):
                self.profile_calls += 1
                return []
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            source = FailedProfileSource()
            runner = UpdateRunner(db_path=db_path, sources=[source], market_type=US_MARKET)
            runner.bootstrap()
            runner.refresh_incremental(limit=1)
            self.assertEqual(source.profile_calls, 4)
            conn = db.connect(db_path)
            timestamps = conn.execute("SELECT DISTINCT profile_updated_at FROM stocks").fetchall()
            self.assertEqual([row["profile_updated_at"] for row in timestamps], [""])
            conn.close()

    def test_us_listed_date_check_runs_even_when_annual_report_fails(self):
        class MissingListedFailedReportSource(FakeUsSource):
            def fetch_stocks(self):
                rows = super().fetch_stocks()
                for row in rows:
                    row["listed_date"] = ""
                return rows
            def fetch_stock_financial_metrics(self, stock, years=10):
                raise RuntimeError("SEC timeout")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = MissingListedFailedReportSource()
            UsUpdateCoordinator(path, [source], datetime(2026, 6, 13, 9), batch_size=100, minimum_stock_pool=1).run_once()
            conn = db.connect(path)
            self.assertEqual(source.profile_calls, 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stocks WHERE listed_date<>''").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics WHERE market_type=?", (US_MARKET,)).fetchone()[0], 0)
            conn.close()

    def test_us_untrusted_listed_date_does_not_prune_financial_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "2025-06-30", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [
                {
                    "code": "MSFT", "market_type": US_MARKET, "report_period": period,
                    "report_accession": period, "report_form": "10-K", "report_currency": "USD",
                    "source": "测试", "updated_at": "2026-06-18",
                }
                for period in ("2024-06-30", "2025-06-30")
            ])
            db.upsert_many(conn, "daily_bars", [{
                "code": "MSFT", "market_type": US_MARKET, "trade_date": "2023-06-20",
                "open": 1, "close": 1, "high": 1, "low": 1, "volume": 1, "amount": 0,
                "source": "测试", "updated_at": "2026-06-18",
            }])
            UsUpdateCoordinator(path, [], datetime(2026, 6, 18, 9), batch_size=100, minimum_stock_pool=1)._ensure_tasks(conn)
            periods = [
                row["report_period"]
                for row in conn.execute("SELECT report_period FROM financial_metrics WHERE code='MSFT' ORDER BY report_period")
            ]
            self.assertEqual(periods, ["2024-06-30", "2025-06-30"])
            conn.close()

    def test_us_stock_pool_does_not_preserve_untrusted_listed_date(self):
        class BlankPoolSource(FakeUsSource):
            def fetch_stocks(self):
                rows = super().fetch_stocks()[:1]
                rows[0]["listed_date"] = ""
                return rows
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "AAPL", "market_type": US_MARKET, "name": "Apple", "market": "NASDAQ",
                "status": "正常上市", "industry": "科技", "main_business": "",
                "listed_date": "2025-12-31", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "AAPL", "market_type": US_MARKET, "report_period": "2025-12-31",
                "report_accession": "A", "report_form": "10-K", "report_currency": "USD",
                "source": "测试", "updated_at": "2026-06-18",
            }])
            runner = UpdateRunner(path, [BlankPoolSource()], US_MARKET)
            runner._load_stock_pool(conn, None)
            row = conn.execute("SELECT listed_date FROM stocks WHERE code='AAPL'").fetchone()
            self.assertEqual(row["listed_date"], "")
            conn.close()

    def test_us_msft_sample_restores_ten_annual_reports(self):
        class MsftRepairSource(FakeUsSource):
            def fetch_stocks(self):
                return [row for row in super().fetch_stocks() if row["code"] == "MSFT"]
            def fetch_profiles(self, stocks):
                self.profile_calls += 1
                return [
                    {
                        "code": "MSFT",
                        "name_cn": "微软",
                        "industry": "软件",
                        "listed_date": "1986-03-13",
                        "listed_date_reason": "",
                    }
                ]
            def fetch_latest_financial_metrics(self, years=10, stocks=None):
                return [
                    {
                        "code": "MSFT", "report_period": f"{year}-06-30",
                        "roe": 30, "roa": 20, "gross_margin": 45, "net_margin": 25,
                        "revenue_yoy": 8, "net_profit_yoy": 9, "debt_asset_ratio": 40,
                        "receivable_days": 35, "dividend_yield": None, "total_revenue": 200,
                        "net_profit": 60, "operating_cash_flow": 90, "cashflow_net_profit_ratio": 1.5,
                        "total_shares": 10, "period_end_shares": 10, "eps": 6, "bvps": 20,
                        "industry": "软件", "report_accession": f"MSFT-{year}",
                        "report_form": "10-K", "report_currency": "USD",
                    }
                    for year in range(2025, 2015, -1)
                ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "2025-06-30", "cik": "0000789019",
                "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "MSFT", "market_type": US_MARKET, "report_period": "2025-06-30",
                "report_accession": "MSFT-2025", "report_form": "10-K", "report_currency": "USD",
                "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "daily_bars", [
                {
                    "code": "MSFT", "market_type": US_MARKET, "trade_date": day,
                    "open": 1, "close": 1, "high": 1, "low": 1, "volume": 1, "amount": 0,
                    "source": "测试", "updated_at": "2026-06-18",
                }
                for day in ("2023-06-20", "2026-06-12")
            ])
            coordinator = UsUpdateCoordinator(path, [MsftRepairSource()], datetime(2026, 6, 18, 9), batch_size=100, minimum_stock_pool=1)
            coordinator._process_listed_date_repairs(conn)
            coordinator._ensure_tasks(conn)
            stock = conn.execute("SELECT listed_date FROM stocks WHERE code='MSFT'").fetchone()
            metric_count = conn.execute(
                "SELECT COUNT(*) FROM financial_metrics WHERE market_type=? AND code='MSFT' AND report_form IN ('10-K','10-K/A')",
                (US_MARKET,),
            ).fetchone()[0]
            task_count = conn.execute(
                "SELECT COUNT(*) FROM us_update_tasks WHERE code='MSFT' AND data_type='annual_valuation'",
            ).fetchone()[0]
            self.assertEqual(stock["listed_date"], "1986-03-13")
            self.assertGreaterEqual(metric_count, 10)
            self.assertGreaterEqual(task_count, 10)
            conn.close()

    def test_prospectus_supplement_writes_business_and_valuation(self):
        class ProspectusSource:
            name = "招股源"
            def fetch_prospectus_supplements(self, stocks):
                return [{
                    "code": stock["code"],
                    "prospectus_status": "resolved",
                    "main_business": "智能设备",
                    "main_business_report_period": stock["listed_date"],
                    "main_business_checked_period": stock["listed_date"],
                    "main_business_source": "CN/Prospectus/301001",
                    "post_ipo_shares": 100,
                    "latest_price": 20,
                    "trade_date": "2026-06-19",
                    "valuation_source": "CN/Listing/123+AKShare",
                    "valuation_basis_shares": 100,
                    "valuation_basis_date": stock["listed_date"],
                    "valuation_basis_source": "CN/Listing/123",
                } for stock in stocks]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "301001", "market_type": db.DEFAULT_MARKET, "name": "测试新股", "market": "深市",
                "status": "正常上市", "industry": "设备", "main_business": "",
                "listed_date": f"{date.today().year}-06-01", "source": "测试", "updated_at": "2026-06-19",
            }])
            runner = UpdateRunner(path, [ProspectusSource()], db.DEFAULT_MARKET)
            stocks = db.prospectus_candidate_stocks(conn, db.DEFAULT_MARKET, date.today())
            stat = runner._update_prospectus_supplements(conn, stocks)
            stock = conn.execute("SELECT main_business, main_business_source FROM stocks WHERE code='301001'").fetchone()
            valuation = conn.execute("SELECT total_market_value, source FROM valuation_snapshots WHERE code='301001'").fetchone()
            self.assertEqual(stat.success_count, 1)
            self.assertEqual((stock["main_business"], stock["main_business_source"]), ("智能设备", "CN/Prospectus/301001"))
            self.assertEqual((valuation["total_market_value"], valuation["source"]), (2000, "CN/Listing/123+AKShare"))
            conn.close()

    def test_us_prospectus_valuation_requires_official_evidence(self):
        class ProspectusSource:
            name = "美股招股源"
            def fetch_prospectus_supplements(self, stocks):
                return [{
                    "code": stock["code"],
                    "prospectus_status": "resolved",
                    "main_business": "航空航天",
                    "main_business_report_period": stock["listed_date"],
                    "main_business_checked_period": stock["listed_date"],
                    "main_business_source": "SEC/Prospectus/SPCX",
                    "post_ipo_shares": 5,
                    "latest_price": 185,
                    "trade_date": "2026-06-18",
                    "total_market_value": 925,
                    "valuation_source": "SEC/Prospectus/Yahoo",
                    "valuation_basis_shares": 5,
                    "valuation_basis_date": stock["listed_date"],
                    "valuation_basis_source": "SEC/Prospectus/Yahoo",
                } for stock in stocks]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "SPCX", "market_type": US_MARKET, "name": "Space Exploration", "market": "NASDAQ",
                "status": "正常上市", "industry": "航空航天", "main_business": "",
                "listed_date": f"{date.today().year}-06-12", "source": "测试", "updated_at": "2026-06-19",
            }])
            runner = UpdateRunner(path, [ProspectusSource()], US_MARKET)
            stocks = [dict(conn.execute("SELECT * FROM stocks WHERE code='SPCX'").fetchone())]
            stat = runner._update_prospectus_supplements(conn, stocks)
            valuation_count = conn.execute("SELECT COUNT(*) FROM valuation_snapshots WHERE code='SPCX'").fetchone()[0]
            self.assertEqual(stat.success_count, 1)
            self.assertEqual(valuation_count, 0)
            conn.close()

    def test_us_prospectus_official_shares_replace_yahoo_market_cap(self):
        class ProspectusSource:
            name = "SEC/Yahoo"
            def fetch_prospectus_supplements(self, stocks):
                return [{
                    "code": "SPCX", "prospectus_status": "resolved", "post_ipo_shares": 13_075_865_175,
                    "latest_price": 185, "trade_date": "2026-06-18", "total_market_value": 1,
                    "valuation_source": "SEC/424B4/0001628280-26-042639+Yahoo",
                    "valuation_basis_shares": 13_075_865_175,
                    "valuation_basis_date": stocks[0]["listed_date"],
                    "valuation_basis_source": "SEC/424B4/0001628280-26-042639",
                }]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "SPCX", "market_type": US_MARKET, "name": "Space Exploration", "market": "NASDAQ",
                "status": "正常上市", "industry": "航空航天", "main_business": "航空航天",
                "listed_date": f"{date.today().year}-06-12", "source": "测试", "updated_at": "2026-06-19",
            }])
            runner = UpdateRunner(path, [ProspectusSource()], US_MARKET)
            stocks = [dict(conn.execute("SELECT * FROM stocks WHERE code='SPCX'").fetchone())]
            runner._update_prospectus_supplements(conn, stocks)
            row = conn.execute(
                "SELECT total_market_value, valuation_basis_shares, valuation_basis_source, source "
                "FROM valuation_snapshots WHERE code='SPCX'"
            ).fetchone()
            self.assertEqual(row["total_market_value"], 2_419_035_057_375)
            self.assertEqual(row["valuation_basis_shares"], 13_075_865_175)
            self.assertEqual(row["valuation_basis_source"], "SEC/424B4/0001628280-26-042639")
            self.assertEqual(row["source"], "SEC/424B4/0001628280-26-042639+Yahoo")
            conn.close()

    def test_non_current_year_stock_is_not_prospectus_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "301001", "market_type": db.DEFAULT_MARKET, "name": "旧股", "market": "深市",
                "status": "正常上市", "industry": "设备", "main_business": "",
                "listed_date": f"{date.today().year - 1}-06-01", "source": "测试", "updated_at": "2026-06-19",
            }])
            self.assertEqual(db.prospectus_candidate_stocks(conn, db.DEFAULT_MARKET, date.today()), [])
            conn.close()

    def test_main_business_checked_empty_is_not_retried_until_new_report(self):
        class EmptyBusinessSource(FakeUsSource):
            def __init__(self):
                super().__init__()
                self.business_calls = 0
            def fetch_main_businesses(self, stocks):
                self.business_calls += 1
                return [
                    {
                        "code": stock["code"],
                        "business_status": "checked_empty",
                        "main_business_checked_period": stock["target_report_period"],
                        "reason": "最高收入并列",
                    }
                    for stock in stocks
                ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = EmptyBusinessSource()
            runner = UpdateRunner(path, [source], US_MARKET)
            runner.bootstrap()
            conn = db.connect(path)
            stocks = runner._existing_stocks(conn, None)
            runner._update_main_businesses(conn, stocks)
            self.assertEqual(source.business_calls, 1)
            row = conn.execute("SELECT main_business, main_business_checked_period FROM stocks WHERE code='AAPL'").fetchone()
            self.assertEqual((row["main_business"], row["main_business_checked_period"]), ("", "2025-12-31"))
            issue = conn.execute("SELECT reason FROM stock_data_issues WHERE code='AAPL' AND data_type='主营业务'").fetchone()
            self.assertEqual(issue["reason"], "最高收入并列")
            conn.close()

    def test_us_main_business_network_failure_retries_next_day(self):
        class NetworkThenResolvedSource(FakeUsSource):
            def __init__(self):
                super().__init__()
                self.business_calls = 0
            def fetch_stocks(self):
                rows = super().fetch_stocks()
                for row in rows:
                    row["main_business"] = ""
                return rows
            def fetch_main_businesses(self, stocks):
                self.business_calls += 1
                if self.business_calls == 1:
                    return [
                        {"code": stock["code"], "business_status": "failed", "reason": "SEC主文档下载失败：timeout"}
                        for stock in stocks
                    ]
                return super().fetch_main_businesses(stocks)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = NetworkThenResolvedSource()
            today = date.today()
            UsUpdateCoordinator(path, [source], datetime(today.year, today.month, today.day, 9), batch_size=100, minimum_stock_pool=1).run_once()
            UsUpdateCoordinator(path, [source], datetime(today.year, today.month, today.day, 12), batch_size=100, minimum_stock_pool=1).run_once()
            self.assertEqual(source.business_calls, 1)
            next_day = today + timedelta(days=1)
            UsUpdateCoordinator(path, [source], datetime(next_day.year, next_day.month, next_day.day, 9), batch_size=100, minimum_stock_pool=1).run_once()
            conn = db.connect(path)
            self.assertEqual(source.business_calls, 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stocks WHERE main_business<>''").fetchone()[0], 2)
            conn.close()

    def test_us_current_price_only_is_saved_but_not_counted_as_success(self):
        class PriceOnlySource(FakeUsSource):
            def fetch_valuations(self, stocks=None):
                return [
                    {
                        "code": stock["code"],
                        "trade_date": "2026-06-12",
                        "total_market_value": None,
                        "latest_price": 20,
                        "valuation_status": "price_only",
                        "reason": "Yahoo 当前 marketCap 缺失或无效",
                    }
                    for stock in stocks or []
                ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = PriceOnlySource()
            runner = UpdateRunner(path, [source], US_MARKET)
            conn = db.connect(path)
            db.init_schema(conn)
            stocks = runner._prepare_stocks(source.fetch_stocks(), source.name)
            db.upsert_many(conn, "stocks", stocks)
            stat = runner._update_valuation(conn, stocks)
            self.assertEqual((stat.success_count, stat.failed_count), (0, 2))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM valuation_snapshots WHERE latest_price=20 AND total_market_value IS NULL").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stock_data_issues WHERE data_type='当前估值'").fetchone()[0], 2)
            conn.close()

    def test_us_current_valuation_does_not_use_annual_report_shares(self):
        class FailedQuoteSource(FakeUsSource):
            def fetch_valuations(self, stocks=None):
                return [{"code": stock["code"], "valuation_status": "failed", "reason": "HTTP Error 401"} for stock in stocks or []]
            def fetch_current_split_factor(self, stock, report_period, trade_date):
                return {"code": stock["code"], "trade_date": trade_date, "split_factor": 1}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = FailedQuoteSource()
            runner = UpdateRunner(path, [source], US_MARKET)
            conn = db.connect(path)
            db.init_schema(conn)
            stocks = runner._prepare_stocks(source.fetch_stocks()[:1], source.name)
            db.upsert_many(conn, "stocks", stocks)
            db.upsert_many(conn, "financial_metrics", [{
                "code": "AAPL", "market_type": US_MARKET, "report_period": "2025-12-31",
                "net_profit": 50, "period_end_shares": 10, "report_currency": "USD",
                "report_accession": "A", "report_form": "10-K", "source": "测试", "updated_at": "2026-06-12",
            }])
            db.upsert_many(conn, "daily_bars", [{
                "code": "AAPL", "market_type": US_MARKET, "trade_date": "2026-06-12",
                "open": 20, "close": 20, "high": 20, "low": 20, "volume": 1, "amount": 0,
                "source": "测试", "updated_at": "2026-06-12",
            }])
            stat = runner._update_valuation(conn, stocks)
            row = conn.execute("SELECT total_market_value, pe FROM valuation_snapshots WHERE code='AAPL'").fetchone()
            self.assertEqual((stat.success_count, stat.failed_count), (0, 1))
            self.assertEqual((row["total_market_value"], row["pe"]), (None, None))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stock_data_issues WHERE reason LIKE '%401%'").fetchone()[0], 0)
            conn.close()

    def test_us_current_valuation_missing_market_cap_uses_price_only_fallback(self):
        class PriceOnlyWithSplitSource(FakeUsSource):
            def fetch_valuations(self, stocks=None):
                return [{
                    "code": stock["code"], "trade_date": "2026-06-12", "total_market_value": None,
                    "latest_price": 30, "valuation_status": "price_only", "reason": "Yahoo 当前 marketCap 缺失或无效",
                } for stock in stocks or []]
            def fetch_current_split_factor(self, stock, report_period, trade_date):
                return {"code": stock["code"], "trade_date": trade_date, "split_factor": 2}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = PriceOnlyWithSplitSource()
            runner = UpdateRunner(path, [source], US_MARKET)
            conn = db.connect(path)
            db.init_schema(conn)
            stocks = runner._prepare_stocks(source.fetch_stocks()[:1], source.name)
            db.upsert_many(conn, "stocks", stocks)
            db.upsert_many(conn, "financial_metrics", [{
                "code": "AAPL", "market_type": US_MARKET, "report_period": "2025-12-31",
                "net_profit": 60, "period_end_shares": 10, "report_currency": "USD",
                "report_accession": "A", "report_form": "10-K", "source": "测试", "updated_at": "2026-06-12",
            }])
            stat = runner._update_valuation(conn, stocks)
            row = conn.execute("SELECT total_market_value, pe FROM valuation_snapshots WHERE code='AAPL'").fetchone()
            self.assertEqual((stat.success_count, stat.failed_count), (0, 1))
            self.assertEqual((row["total_market_value"], row["pe"]), (None, None))
            conn.close()

    def test_us_current_valuation_stale_daily_close_writes_reason_without_market_value(self):
        class NoQuoteSource(FakeUsSource):
            def fetch_valuations(self, stocks=None):
                return [{"code": stock["code"], "valuation_status": "failed", "reason": "HTTP Error 401"} for stock in stocks or []]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = NoQuoteSource()
            runner = UpdateRunner(path, [source], US_MARKET)
            conn = db.connect(path)
            db.init_schema(conn)
            stocks = runner._prepare_stocks(source.fetch_stocks()[:1], source.name)
            db.upsert_many(conn, "stocks", stocks)
            db.upsert_many(conn, "financial_metrics", [{
                "code": "AAPL", "market_type": US_MARKET, "report_period": "2025-12-31",
                "net_profit": 50, "period_end_shares": 10, "report_currency": "USD",
                "report_accession": "A", "report_form": "10-K", "source": "测试", "updated_at": "2026-06-12",
            }])
            db.upsert_many(conn, "daily_bars", [{
                "code": "AAPL", "market_type": US_MARKET, "trade_date": "2026-05-01",
                "open": 20, "close": 20, "high": 20, "low": 20, "volume": 1, "amount": 0,
                "source": "测试", "updated_at": "2026-05-01",
            }])
            stat = runner._update_valuation(conn, stocks)
            reason = conn.execute("SELECT reason FROM stock_data_issues WHERE code='AAPL' AND data_type='当前估值'").fetchone()["reason"]
            self.assertEqual((stat.success_count, stat.failed_count), (0, 1))
            self.assertEqual(reason, "Yahoo最新收盘价超过10日")
            conn.close()

    def test_us_current_valuation_pe_reasons_for_non_usd_and_non_positive_profit(self):
        class QuoteSource(FakeUsSource):
            def fetch_stocks(self):
                return super().fetch_stocks() + [{
                    "code": "SPCX", "name": "Space Exploration", "name_cn": "", "market": "NASDAQ",
                    "status": "正常上市", "industry": "航空航天", "main_business": "",
                    "listed_date": "2026-06-12", "cik": "0000000001",
                }]
            def fetch_valuations(self, stocks=None):
                return [{
                    "code": stock["code"], "trade_date": "2026-06-12", "total_market_value": 200,
                    "latest_price": 20, "valuation_status": "resolved", "reason": "",
                } for stock in stocks or []]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            source = QuoteSource()
            runner = UpdateRunner(path, [source], US_MARKET)
            conn = db.connect(path)
            db.init_schema(conn)
            stocks = runner._prepare_stocks(source.fetch_stocks(), source.name)
            db.upsert_many(conn, "stocks", stocks)
            db.upsert_many(conn, "financial_metrics", [
                {
                    "code": "AAPL", "market_type": US_MARKET, "report_period": "2025-12-31",
                    "net_profit": 50, "period_end_shares": 10, "report_currency": "EUR",
                    "report_accession": "A", "report_form": "10-K", "source": "测试", "updated_at": "2026-06-12",
                },
                {
                    "code": "MSFT", "market_type": US_MARKET, "report_period": "2025-12-31",
                    "net_profit": 0, "period_end_shares": 10, "report_currency": "USD",
                    "report_accession": "M", "report_form": "10-K", "source": "测试", "updated_at": "2026-06-12",
                },
            ])
            runner._update_valuation(conn, stocks)
            reasons = {
                row["code"]: row["reason"]
                for row in conn.execute("SELECT code, reason FROM stock_data_issues WHERE data_type='当前估值'")
            }
            self.assertEqual(reasons["AAPL"], "最新年报币种不是USD，PE留空")
            self.assertEqual(reasons["MSFT"], "净利润非正，PE留空")
            self.assertEqual(reasons["SPCX"], "缺少最新有效年报，PE留空")
            conn.close()

    def test_us_coordinator_completes_history_without_redownload(self):
        class CountingUsSource(FakeUsSource):
            def __init__(self):
                super().__init__()
                self.calls = {"stocks": 0, "facts": 0, "submissions": 0, "valuations": 0, "annual_valuations": 0, "dividends": 0, "bars": 0}
            def fetch_stocks(self):
                self.calls["stocks"] += 1
                return super().fetch_stocks()
            def fetch_stock_financial_metrics(self, stock, years=10):
                self.calls["facts"] += 1
                return super().fetch_stock_financial_metrics(stock, years)
            def fetch_latest_annual_submission(self, stock):
                self.calls["submissions"] += 1
                return super().fetch_latest_annual_submission(stock)
            def fetch_valuations(self, stocks=None):
                self.calls["valuations"] += 1
                return super().fetch_valuations(stocks)
            def fetch_annual_valuations(self, code, metrics):
                self.calls["annual_valuations"] += 1
                return super().fetch_annual_valuations(code, metrics)
            def fetch_annual_dividend_yields(self, code, years=10):
                self.calls["dividends"] += 1
                return super().fetch_annual_dividend_yields(code, years)
            def fetch_daily_bars(self, code, start_date, end_date):
                self.calls["bars"] += 1
                return super().fetch_daily_bars(code, start_date, end_date)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            source = CountingUsSource()
            coordinator = UsUpdateCoordinator(
                db_path=db_path,
                sources=[source],
                now=datetime(2026, 6, 13, 9),
                batch_size=100,
                minimum_stock_pool=1,
            )
            self.assertTrue(coordinator.run_once())
            conn = db.connect(db_path)
            statuses = {row["status"] for row in conn.execute("SELECT status FROM us_update_tasks").fetchall()}
            self.assertTrue(statuses.issubset({"pending", "waiting_report", "failed", "completed", "stopped"}))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics WHERE market_type = ?", (US_MARKET,)).fetchone()[0], 3)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM annual_dividend_yields WHERE market_type = ? AND dividend_year >= 2026",
                    (US_MARKET,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT MIN(dividend_year) FROM annual_dividend_yields WHERE market_type = ? AND code = 'AAPL'",
                    (US_MARKET,),
                ).fetchone()[0],
                2024,
            )
            conn.close()
            calls = dict(source.calls)
            coordinator.run_once()
            self.assertEqual(source.calls, calls)

    def test_us_report_check_uses_submissions_before_facts_and_waits_seven_days(self):
        class CountingUsSource(FakeUsSource):
            def __init__(self):
                super().__init__()
                self.facts = 0
                self.submissions = 0
            def fetch_stock_financial_metrics(self, stock, years=10):
                self.facts += 1
                return super().fetch_stock_financial_metrics(stock, years)
            def fetch_latest_annual_submission(self, stock):
                self.submissions += 1
                return super().fetch_latest_annual_submission(stock)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            source = CountingUsSource()
            coordinator = UsUpdateCoordinator(
                db_path=db_path,
                sources=[source],
                now=datetime(2026, 6, 13, 9),
                batch_size=100,
                minimum_stock_pool=1,
            )
            coordinator.run_once()
            initial_facts = source.facts
            due_coordinator = UsUpdateCoordinator(
                db_path=db_path,
                sources=[source],
                now=datetime(2027, 5, 1, 9),
                batch_size=100,
                minimum_stock_pool=1,
            )
            due_coordinator.run_once()
            conn = db.connect(db_path)
            task = conn.execute(
                "SELECT status, next_run_at FROM us_update_tasks WHERE code = 'AAPL' AND data_type = 'annual_report'"
            ).fetchone()
            self.assertEqual(task["status"], "waiting_report")
            self.assertEqual(task["next_run_at"][:10], "2027-05-08")
            self.assertEqual(source.facts, initial_facts)
            self.assertEqual(source.submissions, 2)
            conn.close()

    def test_us_new_report_only_adds_new_fiscal_year_tasks(self):
        class NewReportSource(FakeUsSource):
            def fetch_latest_annual_submission(self, stock):
                period = "2026-09-26" if stock["code"] == "AAPL" else "2025-12-31"
                return [{"code": stock["code"], "form": "10-K", "report_period": period, "filing_date": "2026-11-01"}]
            def fetch_stock_financial_metrics(self, stock, years=10):
                rows = super().fetch_stock_financial_metrics(stock, years)
                if stock["code"] == "AAPL":
                    rows.append(
                        {
                            **rows[0],
                            "report_period": "2026-09-26",
                            "total_revenue": 250,
                            "net_profit": 60,
                            "operating_cash_flow": 90,
                            "total_shares": 10,
                        }
                    )
                return rows
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            initial = UsUpdateCoordinator(
                db_path=db_path,
                sources=[FakeUsSource()],
                now=datetime(2026, 6, 13, 9),
                batch_size=100,
                minimum_stock_pool=1,
            )
            initial.run_once()
            conn = db.connect(db_path)
            previous = conn.execute(
                "SELECT status FROM us_update_tasks WHERE code = 'AAPL' AND target_year = 2025 AND data_type = 'annual_valuation'"
            ).fetchone()[0]
            conn.close()
            due = UsUpdateCoordinator(
                db_path=db_path,
                sources=[NewReportSource()],
                now=datetime(2027, 5, 1, 9),
                batch_size=100,
                minimum_stock_pool=1,
            )
            due.run_once()
            conn = db.connect(db_path)
            periods = [
                row["report_period"]
                for row in conn.execute(
                    "SELECT report_period FROM financial_metrics WHERE market_type = ? AND code = 'AAPL' ORDER BY report_period",
                    (US_MARKET,),
                ).fetchall()
            ]
            self.assertEqual(periods, ["2024-12-31", "2025-12-31", "2026-09-26"])
            self.assertEqual(
                conn.execute(
                    "SELECT status FROM us_update_tasks WHERE code = 'AAPL' AND target_year = 2025 AND data_type = 'annual_valuation'"
                ).fetchone()[0],
                previous,
            )
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM us_update_tasks WHERE code = 'AAPL' AND target_year = 2026 AND data_type = 'annual_valuation'"
                ).fetchone()
            )
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM us_update_tasks WHERE code = 'AAPL' AND target_year = 2026 AND data_type = 'annual_dividend_yield'"
                ).fetchone()
            )
            conn.close()

    def test_us_deterministic_yahoo_error_stops_retry(self):
        coordinator = UsUpdateCoordinator(now=datetime(2026, 6, 13, 9))
        self.assertEqual(coordinator._failure_state("Yahoo: HTTP Error 404: Not Found"), ("stopped", None))
        status, next_run = coordinator._failure_state("temporary timeout")
        self.assertEqual(status, "failed")
        self.assertIsNotNone(next_run)

    def test_us_history_starts_at_later_of_listing_and_first_sec_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            conn = db.connect(path)
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "TEST", "market_type": US_MARKET, "name": "Test", "market": "NASDAQ",
                "status": "正常上市", "industry": "测试", "listed_date": "2010-01-01",
                "source": "测试", "updated_at": "2026-06-13",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "TEST", "market_type": US_MARKET, "report_period": "2020-12-31",
                "net_profit": 1, "total_shares": 1, "source": "测试", "updated_at": "2026-06-13",
            }])
            db.upsert_many(conn, "annual_dividend_yields", [{
                "code": "TEST", "market_type": US_MARKET, "dividend_year": 2019,
                "dividend_yield": 1, "status": "已计算", "missing_reason": "",
                "source": "测试", "updated_at": "2026-06-13",
            }])
            coordinator = UsUpdateCoordinator(path, [FakeUsSource()], datetime(2026, 6, 13, 9), minimum_stock_pool=1)
            coordinator._ensure_tasks(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM annual_dividend_yields WHERE code='TEST' AND dividend_year<2020").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT MIN(target_year) FROM us_update_tasks WHERE code='TEST' AND data_type='annual_dividend_yield'").fetchone()[0], 2020)
            conn.close()
