from __future__ import annotations
from helpers import *
class TestDbTest(unittest.TestCase):
    def test_detail_refresh_status_due_rules(self):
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
            now = datetime(2026, 7, 2, 10, 0, 0)
            self.assertTrue(db.detail_refresh_due(conn, db.DEFAULT_MARKET, "600000", "股东", now))
            db.upsert_many(conn, "shareholders", [{
                "code": "600000", "market_type": db.DEFAULT_MARKET, "report_period": "2026-03-31",
                "holder_type": "十大股东", "holder_name": "测试股东", "shares": 1, "ratio": 1,
                "source": "测试", "updated_at": now.isoformat(timespec="seconds"),
            }])
            db.record_detail_refresh_success(conn, db.DEFAULT_MARKET, "600000", "股东", "测试", now.isoformat(timespec="seconds"))
            self.assertFalse(db.detail_refresh_due(conn, db.DEFAULT_MARKET, "600000", "股东", now))
            old = now - timedelta(days=8)
            db.record_detail_refresh_success(conn, db.DEFAULT_MARKET, "600000", "股东", "测试", old.isoformat(timespec="seconds"))
            self.assertTrue(db.detail_refresh_due(conn, db.DEFAULT_MARKET, "600000", "股东", now))
            db.record_detail_refresh_failure(conn, db.DEFAULT_MARKET, "600000", "最近公告新闻", "无公告", "测试", now.isoformat(timespec="seconds"))
            self.assertFalse(db.detail_refresh_due(conn, db.DEFAULT_MARKET, "600000", "最近公告新闻", now))
            conn.execute(
                "UPDATE stock_data_refresh_status SET next_retry_at = ? WHERE data_type = '最近公告新闻'",
                ((now - timedelta(seconds=1)).isoformat(timespec="seconds"),),
            )
            conn.commit()
            self.assertTrue(db.detail_refresh_due(conn, db.DEFAULT_MARKET, "600000", "最近公告新闻", now))
            conn.close()

    def test_a_stock_display_detail_and_filters_use_annual_reports_only(self):
        def stock(code, name, listed_date):
            return {
                "code": code,
                "market_type": db.DEFAULT_MARKET,
                "name": name,
                "market": "沪市",
                "status": "正常上市",
                "industry": "测试",
                "main_business": "",
                "listed_date": listed_date,
                "source": "测试源",
                "updated_at": "2026-06-08",
            }
        def metric(code, period, cashflow, profit, receivable=60):
            return {
                "code": code,
                "market_type": db.DEFAULT_MARKET,
                "report_period": period,
                "roe": 10,
                "roa": 1,
                "gross_margin": 40,
                "net_margin": 20,
                "revenue_yoy": 8,
                "net_profit_yoy": 9,
                "debt_asset_ratio": 50,
                "receivable_days": receivable,
                "dividend_yield": None,
                "total_revenue": 100,
                "net_profit": profit,
                "operating_cash_flow": cashflow,
                "cashflow_net_profit_ratio": None if cashflow is None or profit in (None, 0) else cashflow / profit,
                "total_shares": 1000,
                "eps": 1,
                "bvps": 10,
                "source": "测试源",
                "updated_at": "2026-06-08",
            }
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    stock("600000", "年报通过", "2010-01-01"),
                    stock("000001", "年报失败", "2010-01-01"),
                ],
            )
            metric_rows = [
                metric("600000", "2026-03-31", None, None, receivable=None),
                metric("000001", "2026-03-31", None, None, receivable=None),
            ]
            for period in ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31", "2021-12-31"]:
                metric_rows.append(metric("600000", period, 30, 20))
            for period, cashflow in [
                ("2025-12-31", 30),
                ("2024-12-31", 10),
                ("2023-12-31", 30),
                ("2022-12-31", 30),
                ("2021-12-31", 30),
            ]:
                metric_rows.append(metric("000001", period, cashflow, 20))
            db.upsert_many(conn, "financial_metrics", metric_rows)
            rows = db.list_stocks(conn, {}, limit=100000, market_type=db.DEFAULT_MARKET)
            self.assertEqual({row["code"]: row["report_period"] for row in rows}, {"000001": "2025-12-31", "600000": "2025-12-31"})
            rows = db.list_stocks(conn, {"cashflow_gt_net_profit": "1", "stats_years": "5"}, limit=100000, market_type=db.DEFAULT_MARKET)
            self.assertEqual([row["code"] for row in rows], ["600000"])
            rows = db.list_stocks(conn, {"receivable_days_max": "90", "stats_years": "5"}, limit=100000, market_type=db.DEFAULT_MARKET)
            self.assertEqual({row["code"] for row in rows}, {"000001", "600000"})
            detail = db.stock_detail(conn, "600000", db.DEFAULT_MARKET)
            self.assertEqual(detail["metrics"][0]["report_period"], "2025-12-31")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics WHERE report_period = '2026-03-31'").fetchone()[0], 2)
            conn.close()
    def test_us_non_calendar_reports_are_not_forced_to_a_stock_annual_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "NVDA",
                        "market_type": US_MARKET,
                        "name": "NVIDIA CORP",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "半导体",
                        "main_business": "半导体",
                        "listed_date": "2020-01-01",
                        "source": "测试源",
                        "updated_at": "2026-06-08",
                    }
                ],
            )
            rows = []
            for period in ["2026-01-25", "2025-01-26"]:
                rows.append(
                    {
                        "code": "NVDA",
                        "market_type": US_MARKET,
                        "report_period": period,
                        "roe": 30,
                        "roa": 20,
                        "gross_margin": 70,
                        "net_margin": 50,
                        "revenue_yoy": 10,
                        "net_profit_yoy": 20,
                        "debt_asset_ratio": 30,
                        "receivable_days": 20,
                        "dividend_yield": None,
                        "total_revenue": 100,
                        "net_profit": 20,
                        "operating_cash_flow": 30,
                        "cashflow_net_profit_ratio": 1.5,
                        "total_shares": 100,
                        "eps": 1,
                        "bvps": 10,
                        "source": "测试源",
                        "updated_at": "2026-06-08",
                    }
                )
            db.upsert_many(conn, "financial_metrics", rows)
            rows = db.list_stocks(conn, {}, limit=100000, market_type=US_MARKET)
            self.assertEqual(rows[0]["report_period"], "2026-01-25")
            rows = db.list_stocks(conn, {"cashflow_gt_net_profit": "1", "stats_years": "2"}, limit=100000, market_type=US_MARKET)
            self.assertEqual([row["code"] for row in rows], ["NVDA"])
            conn.close()

    def test_us_item1_main_business_allows_blank_revenue_and_currency(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "TEST", "market_type": US_MARKET, "name": "Test", "market": "NASDAQ",
                "status": "正常上市", "industry": "测试", "main_business": "",
                "listed_date": "2020-01-01", "source": "测试", "updated_at": "2026-06-12",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "TEST", "market_type": US_MARKET, "report_period": "2025-12-31",
                "net_profit": 10, "report_accession": "A", "report_form": "10-K",
                "report_currency": "USD", "source": "测试", "updated_at": "2026-06-12",
            }])
            db.update_stock_main_businesses(conn, [{
                "code": "TEST", "main_business": "云服务", "main_business_report_period": "2025-12-31",
                "main_business_checked_period": "2025-12-31", "main_business_revenue": None,
                "main_business_currency": "", "main_business_source": "SEC/Item1/A",
            }], US_MARKET)
            db.init_schema(conn)
            row = conn.execute("SELECT main_business, main_business_revenue, main_business_currency FROM stocks WHERE code='TEST'").fetchone()
            self.assertEqual(row["main_business"], "云服务")
            self.assertIsNone(row["main_business_revenue"])
            self.assertEqual(row["main_business_currency"], "")
            conn.close()

    def test_us_missing_listed_date_uses_earliest_sec_report_for_stats_years(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "NEW",
                        "market_type": US_MARKET,
                        "name": "New Corp",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "科技",
                        "main_business": "科技",
                        "listed_date": "",
                        "source": "测试源",
                        "updated_at": "2026-06-13",
                    }
                ],
            )
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "NEW",
                        "market_type": US_MARKET,
                        "report_period": period,
                        "net_margin": 20,
                        "source": "测试源",
                        "updated_at": "2026-06-13",
                    }
                    for period in ("2025-09-30", "2024-09-30")
                ],
            )
            db.upsert_many(
                conn,
                "annual_dividend_yields",
                [
                    {
                        "market_type": US_MARKET,
                        "code": "NEW",
                        "dividend_year": year,
                        "dividend_yield": 1,
                        "status": "已计算",
                        "missing_reason": "",
                        "source": "测试源",
                        "updated_at": "2026-06-13",
                    }
                    for year in (2025, 2024)
                ],
            )
            rows = db.list_stocks(
                conn,
                {"stats_years": "10", "net_margin_min": "10", "dividend_yield_min": "0.5"},
                market_type=US_MARKET,
            )
            self.assertEqual([row["code"] for row in rows], ["NEW"])
            conn.close()

    def test_us_listed_date_is_not_inferred_from_annual_report_period(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "MSFT", "market_type": US_MARKET, "report_period": "2025-06-30",
                "report_accession": "A", "report_form": "10-K", "report_currency": "USD",
                "source": "测试", "updated_at": "2026-06-18",
            }])
            self.assertEqual(db.update_stock_listed_dates_from_metrics(conn, US_MARKET), 0)
            row = conn.execute("SELECT listed_date FROM stocks WHERE code='MSFT'").fetchone()
            self.assertEqual(row["listed_date"], "")
            conn.close()

    def test_us_invalid_listed_date_equal_report_period_is_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "2025-06-30", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "MSFT", "market_type": US_MARKET, "report_period": "2025-06-30",
                "report_accession": "A", "report_form": "10-K", "report_currency": "USD",
                "source": "测试", "updated_at": "2026-06-18",
            }])
            cleared = db.clear_invalid_us_listed_dates(conn)
            row = conn.execute("SELECT listed_date FROM stocks WHERE code='MSFT'").fetchone()
            issue = conn.execute("SELECT reason FROM stock_data_issues WHERE code='MSFT' AND data_type='上市日期'").fetchone()
            self.assertEqual(cleared, ["MSFT"])
            self.assertEqual(row["listed_date"], "")
            self.assertEqual(issue["reason"], "上市日期命中SEC年报报告期")
            conn.close()

    def test_us_invalid_listed_date_after_first_daily_is_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "2025-06-30", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "daily_bars", [{
                "code": "MSFT", "market_type": US_MARKET, "trade_date": "2023-06-20",
                "open": 1, "close": 1, "high": 1, "low": 1, "volume": 1, "amount": 0,
                "source": "测试", "updated_at": "2026-06-18",
            }])
            self.assertEqual(db.clear_invalid_us_listed_dates(conn), ["MSFT"])
            row = conn.execute("SELECT listed_date FROM stocks WHERE code='MSFT'").fetchone()
            issue = conn.execute("SELECT reason FROM stock_data_issues WHERE code='MSFT' AND data_type='上市日期'").fetchone()
            self.assertEqual(row["listed_date"], "")
            self.assertEqual(issue["reason"], "上市日期晚于本地最早日K")
            conn.close()

    def test_us_one_year_two_year_daily_abnormal_enters_repair_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "MSFT", "market_type": US_MARKET, "name": "Microsoft", "market": "NASDAQ",
                "status": "正常上市", "industry": "软件", "main_business": "",
                "listed_date": "2025-06-30", "source": "测试", "updated_at": "2026-06-18",
            }])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "MSFT", "market_type": US_MARKET, "report_period": "2025-06-30",
                "report_accession": "A", "report_form": "10-K", "report_currency": "USD",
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
            self.assertEqual(db.us_listed_date_repair_codes(conn), ["MSFT"])
            conn.close()

    def test_prospectus_candidates_are_current_year_without_official_annual(self):
        current = date.today().year
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [
                {
                    "code": "NEW001", "market_type": db.DEFAULT_MARKET, "name": "今年新股", "market": "深市",
                    "status": "正常上市", "industry": "设备", "main_business": "",
                    "listed_date": f"{current}-06-01", "source": "测试", "updated_at": "2026-06-19",
                },
                {
                    "code": "OLD001", "market_type": db.DEFAULT_MARKET, "name": "旧股", "market": "深市",
                    "status": "正常上市", "industry": "设备", "main_business": "",
                    "listed_date": f"{current - 1}-06-01", "source": "测试", "updated_at": "2026-06-19",
                },
                {
                    "code": "DONE01", "market_type": db.DEFAULT_MARKET, "name": "已有年报", "market": "深市",
                    "status": "正常上市", "industry": "设备", "main_business": "",
                    "listed_date": f"{current}-01-01", "source": "测试", "updated_at": "2026-06-19",
                },
            ])
            db.upsert_many(conn, "financial_metrics", [{
                "code": "DONE01", "market_type": db.DEFAULT_MARKET, "report_period": f"{current}-12-31",
                "source": "测试", "updated_at": "2026-06-19",
            }])
            codes = [row["code"] for row in db.prospectus_candidate_stocks(conn, db.DEFAULT_MARKET, date(current, 6, 19))]
            self.assertEqual(codes, ["NEW001"])
            conn.close()

    def test_prospectus_main_business_is_valid_until_official_annual_exists(self):
        current = date.today().year
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "NEW001", "market_type": db.DEFAULT_MARKET, "name": "今年新股", "market": "深市",
                "status": "正常上市", "industry": "设备", "main_business": "",
                "listed_date": f"{current}-06-01", "source": "测试", "updated_at": "2026-06-19",
            }])
            db.update_stock_main_businesses(conn, [{
                "code": "NEW001", "main_business": "智能设备", "main_business_report_period": f"{current}-06-01",
                "main_business_checked_period": f"{current}-06-01", "main_business_source": "CN/Prospectus/NEW001",
            }], db.DEFAULT_MARKET)
            db.init_schema(conn)
            self.assertEqual(conn.execute("SELECT main_business FROM stocks WHERE code='NEW001'").fetchone()[0], "智能设备")
            db.upsert_many(conn, "financial_metrics", [{
                "code": "NEW001", "market_type": db.DEFAULT_MARKET, "report_period": f"{current}-12-31",
                "source": "正式年报", "updated_at": "2026-06-19",
            }])
            db.init_schema(conn)
            self.assertIsNone(conn.execute("SELECT main_business FROM stocks WHERE code='NEW001'").fetchone()[0])
            conn.close()
    def test_update_filter_and_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            runner = UpdateRunner(db_path=db_path, sources=[FakeSource()])
            runner.refresh()
            conn = db.connect(db_path)
            conn.execute("UPDATE valuation_snapshots SET total_market_value = 15000000000 WHERE code = '600000'")
            conn.execute("UPDATE valuation_snapshots SET total_market_value = 8000000000 WHERE code = '000001'")
            conn.commit()
            rows = db.list_stocks(conn, {"roe_min": "10"})
            self.assertEqual([row["code"] for row in rows], ["600000", "000001"])
            rows = db.list_stocks(conn, {"stats_years": "4"})
            self.assertEqual(rows, [])
            rows = db.list_stocks(conn, {"net_profit_yoy_min": "50", "stats_years": "3"})
            self.assertEqual([row["code"] for row in rows], ["600000"])
            rows = db.list_stocks(conn, {"net_margin_min": "20%"})
            self.assertEqual([row["code"] for row in rows], ["600000"])
            rows = db.list_stocks(conn, {"net_margin_min": "20", "stats_years": "2"})
            self.assertEqual([row["code"] for row in rows], ["600000"])
            conn.execute(
                "UPDATE annual_dividend_yields SET status = '待实施', missing_reason = '现金分红尚未实施' WHERE code = '600000' AND dividend_year = ?",
                (date.today().year - 2,),
            )
            conn.commit()
            rows = db.list_stocks(conn, {"dividend_yield_min": "3", "stats_years": "2"})
            self.assertEqual([row["code"] for row in rows], ["600000"])
            rows = db.list_stocks(conn, {"cashflow_gt_net_profit": "1", "stats_years": "3"})
            self.assertEqual([row["code"] for row in rows], ["600000"])
            rows = db.list_stocks(conn, {"sort": "pe", "order": "asc"})
            self.assertEqual([row["code"] for row in rows], ["600000", "000001"])
            rows = db.list_stocks(conn, {"sort": "pe", "order": "desc"})
            self.assertEqual([row["code"] for row in rows], ["000001", "600000"])
            rows = db.list_stocks(conn, {"sort": "none"})
            self.assertEqual([row["code"] for row in rows], ["000001", "600000"])
            detail = db.stock_detail(conn, "600000")
            self.assertIsNotNone(detail)
            self.assertEqual(detail["stock"]["industry"], "银行")
            self.assertEqual(len(detail["bars"]), 1)
            self.assertEqual(len(db.latest_reports(conn)), 11)
            db.upsert_many(
                conn,
                "valuation_snapshots",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "trade_date": "2026-06-03",
                        "total_market_value": 16000000000,
                        "float_market_value": 900,
                        "pe": 9,
                        "pb": None,
                        "ps": 1,
                        "dividend_yield": None,
                        "latest_price": 1,
                        "source": "测试源",
                        "updated_at": "2026-06-08",
                    }
                ],
            )
            listing = [row for row in db.list_stocks(conn, {}, market_type=db.DEFAULT_MARKET) if row["code"] == "600000"][0]
            detail = db.stock_detail(conn, "600000", db.DEFAULT_MARKET)
            latest_period = detail["metrics"][0]["report_period"]
            latest_detail_value = [
                row for row in detail["annual_valuations"] if row["report_period"] == latest_period
            ][0]
            self.assertEqual(latest_detail_value["total_market_value"], listing["total_market_value"])
            self.assertEqual(latest_detail_value["pe"], listing["pe"])
            from stockdata.web import render_detail
            detail_page = render_detail(conn, "600000").decode()
            self.assertIn("<th>报告期</th>", detail_page)
            self.assertIn("<th>市值(亿元)</th>", detail_page)
            self.assertIn("<th>PE</th>", detail_page)
            self.assertIn("<th>ROE(%)</th>", detail_page)
            self.assertIn("<th>经营现金流/净利润</th>", detail_page)
            self.assertIn("<th>股息率(%)</th>", detail_page)
            self.assertLess(detail_page.find("2023-12-31"), detail_page.find("2024-12-31"))
            self.assertLess(detail_page.find("2024-12-31"), detail_page.find("2025-12-31"))
            self.assertIn("4.00%", detail_page)
            conn.close()
    def test_short_listing_uses_available_annual_years(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {"code": "111111", "name": "老股票", "market": "深市", "status": "正常上市", "industry": "测试", "main_business": "", "listed_date": "2010-01-01", "source": "测试源", "updated_at": "2026-06-04"},
                    {"code": "222222", "name": "新股票", "market": "深市", "status": "正常上市", "industry": "测试", "main_business": "", "listed_date": "2024-01-01", "source": "测试源", "updated_at": "2026-06-04"},
                ],
            )
            metric_rows = []
            for code in ("111111", "222222"):
                for period in ("2025-12-31", "2024-12-31"):
                    metric_rows.append(
                        {
                            "code": code,
                            "report_period": period,
                            "roe": 10,
                            "roa": 1,
                            "gross_margin": 40,
                            "net_margin": 20,
                            "revenue_yoy": 8,
                            "net_profit_yoy": 9,
                            "debt_asset_ratio": 50,
                            "receivable_days": 60,
                            "dividend_yield": None,
                            "total_revenue": 100,
                            "net_profit": 20,
                            "operating_cash_flow": 30,
                            "cashflow_net_profit_ratio": 1.5,
                            "total_shares": 1000,
                            "eps": 1,
                            "bvps": 10,
                            "source": "测试源",
                            "updated_at": "2026-06-04",
                        }
                    )
            db.upsert_many(conn, "financial_metrics", metric_rows)
            rows = db.list_stocks(conn, {"stats_years": "3", "net_margin_min": "10"})
            self.assertEqual([row["code"] for row in rows], ["222222"])
            conn.close()
    def test_schema_requires_stock_for_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            detail = db.stock_detail(conn, "600000")
            self.assertIsNone(detail)
            conn.close()
    def test_schema_does_not_create_local_a_history_backfills(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "300001",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "测试股票",
                        "market": "深市",
                        "status": "正常上市",
                        "industry": "测试",
                        "main_business": "",
                        "listed_date": "2024-01-01",
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "300001",
                        "market_type": db.DEFAULT_MARKET,
                        "report_period": "2024-12-31",
                        "net_profit": 200,
                        "total_shares": 100,
                        "eps": 2,
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            db.upsert_many(
                conn,
                "daily_bars",
                [
                    {
                        "code": "300001",
                        "market_type": db.DEFAULT_MARKET,
                        "trade_date": "2024-12-30",
                        "open": 10,
                        "close": 10,
                        "high": 10,
                        "low": 10,
                        "volume": 1,
                        "amount": 1,
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    }
                ],
            )
            db.init_schema(conn)
            count = conn.execute(
                "SELECT total_market_value, pe FROM valuation_snapshots WHERE code = '300001' AND trade_date = '2024-12-30'"
            ).fetchone()
            self.assertIsNone(count)
            conn.close()
    def test_schema_removes_legacy_a_dividend_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "annual_dividend_yields",
                [
                    {
                        "code": "300002",
                        "market_type": db.DEFAULT_MARKET,
                        "dividend_year": 2024,
                        "dividend_yield": None,
                        "status": "缺失",
                        "missing_reason": "未取得年度分红明细",
                        "source": "本地补齐",
                        "updated_at": "2026-06-10",
                    },
                    {
                        "code": "300002",
                        "market_type": db.DEFAULT_MARKET,
                        "dividend_year": 2025,
                        "dividend_yield": None,
                        "status": "缺失",
                        "missing_reason": "缺少除权除息日",
                        "source": "AKShare",
                        "updated_at": "2026-06-10",
                    },
                ],
            )
            db.init_schema(conn)
            rows = conn.execute(
                """
                SELECT dividend_year, missing_reason, source
                FROM annual_dividend_yields
                WHERE code = '300002'
                ORDER BY dividend_year
                """
            ).fetchall()
            self.assertEqual([(row["dividend_year"], row["missing_reason"], row["source"]) for row in rows], [(2025, "缺少除权除息日", "AKShare")])
            conn.close()

    def test_schema_does_not_backfill_a_dividend_from_valuation_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "valuation_snapshots",
                [
                    {
                        "code": "600000",
                        "market_type": db.DEFAULT_MARKET,
                        "trade_date": "2026-06-10",
                        "total_market_value": None,
                        "float_market_value": None,
                        "pe": None,
                        "pb": None,
                        "ps": None,
                        "dividend_yield": 9.99,
                        "latest_price": 10,
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    },
                    {
                        "code": "AAPL",
                        "market_type": US_MARKET,
                        "trade_date": "2026-06-10",
                        "total_market_value": None,
                        "float_market_value": None,
                        "pe": None,
                        "pb": None,
                        "ps": None,
                        "dividend_yield": 1.23,
                        "latest_price": 10,
                        "source": "测试源",
                        "updated_at": "2026-06-10",
                    },
                ],
            )
            db.init_schema(conn)
            rows = conn.execute(
                """
                SELECT market_type, code, dividend_yield, source
                FROM annual_dividend_yields
                ORDER BY market_type, code
                """
            ).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["market_type"], rows[0]["code"], rows[0]["dividend_yield"]), (US_MARKET, "AAPL", 1.23))
            self.assertIn("历史快照迁移", rows[0]["source"])
            conn.close()

    def test_a_listed_date_is_not_inferred_from_earliest_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "300003",
                        "market_type": db.DEFAULT_MARKET,
                        "name": "测试股票",
                        "market": "深市",
                        "status": "正常上市",
                        "industry": "测试",
                        "main_business": "",
                        "listed_date": "",
                        "source": "测试源",
                        "updated_at": "2026-06-11",
                    }
                ],
            )
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "300003",
                        "market_type": db.DEFAULT_MARKET,
                        "report_period": "2024-12-31",
                        "net_profit": 100,
                        "source": "测试源",
                        "updated_at": "2026-06-11",
                    }
                ],
            )
            self.assertEqual(db.update_stock_listed_dates_from_metrics(conn, db.DEFAULT_MARKET), 0)
            listed_date = conn.execute("SELECT listed_date FROM stocks WHERE code = '300003'").fetchone()[0]
            self.assertEqual(listed_date, "")
            conn.close()
    def test_stock_data_issues_close_silent_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [{
                    "code": "EMPTY", "market_type": US_MARKET, "name": "Empty", "market": "NASDAQ",
                    "status": "正常上市", "industry": "测试", "main_business": "", "listed_date": "",
                    "source": "测试", "updated_at": "2026-06-13",
                }],
            )
            db.init_schema(conn)
            issues = {
                row["data_type"]: row["reason"]
                for row in conn.execute("SELECT data_type, reason FROM stock_data_issues WHERE code = 'EMPTY'")
            }
            self.assertTrue({"年报财务", "当前估值", "三大报表", "股东", "上市日期", "主营业务"}.issubset(issues))
            self.assertEqual(issues["股东"], "SEC 无统一结构化同口径股东数据")
            conn.close()

    def test_stock_data_issues_current_valuation_missing_annual_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [{
                    "code": "NOANNUAL", "market_type": US_MARKET, "name": "No Annual", "market": "NASDAQ",
                    "status": "正常上市", "industry": "测试", "main_business": "测试业务", "listed_date": "2026-06-12",
                    "source": "测试", "updated_at": "2026-06-13",
                }],
            )
            db.upsert_many(
                conn,
                "valuation_snapshots",
                [{
                    "code": "NOANNUAL", "market_type": US_MARKET, "trade_date": "2026-06-13",
                    "total_market_value": 100000000, "float_market_value": None, "pe": None,
                    "pb": None, "ps": None, "dividend_yield": None, "latest_price": 20,
                    "source": "测试", "updated_at": "2026-06-13",
                }],
            )
            db.init_schema(conn)
            reason = conn.execute(
                "SELECT reason FROM stock_data_issues WHERE code='NOANNUAL' AND data_type='当前估值'"
            ).fetchone()["reason"]
            self.assertEqual(reason, "缺少最新有效年报，PE留空")
            conn.close()

    def test_us_financial_gap_reasons_are_year_classified(self):
        completed_year = date.today().year - 1
        missing_year = date.today().year - 2
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "PART",
                        "market_type": US_MARKET,
                        "name": "Partial",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "测试",
                        "main_business": "",
                        "listed_date": f"{missing_year}-01-01",
                        "source": "测试",
                        "updated_at": "2026-06-15",
                    },
                    {
                        "code": "NONE",
                        "market_type": US_MARKET,
                        "name": "None",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "测试",
                        "main_business": "",
                        "listed_date": f"{missing_year}-01-01",
                        "source": "测试",
                        "updated_at": "2026-06-15",
                    },
                ],
            )
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {
                        "code": "PART",
                        "market_type": US_MARKET,
                        "report_period": f"{completed_year}-12-31",
                        "net_profit": 1,
                        "report_accession": "A",
                        "report_form": "10-K",
                        "report_currency": "USD",
                        "source": "测试",
                        "updated_at": "2026-06-15",
                    }
                ],
            )
            db.init_schema(conn)
            reasons = {
                row["code"]: row["reason"]
                for row in conn.execute(
                    "SELECT code, reason FROM stock_data_issues WHERE data_type='年报财务' ORDER BY code"
                ).fetchall()
            }
            self.assertIn(f"{missing_year}=B:结构化事实不可验证", reasons["PART"])
            self.assertIn(f"{missing_year}=C:未取得可靠SEC年报财务记录", reasons["NONE"])
            conn.close()

    def test_us_main_business_column_wraps_at_six_chinese_chars(self):
        text = (Path(__file__).resolve().parents[1] / "src" / "stockdata" / "web.py").read_text(encoding="utf-8")
        self.assertIn(".business-col{{width:6em;min-width:6em;max-width:6em;", text)
        self.assertIn(".business-inline{{display:inline-block;width:6em;min-width:6em;max-width:6em;", text)
        self.assertIn("white-space:normal", text)
        self.assertIn("word-break:break-all", text)
        self.assertNotIn("text-overflow", text)

    def test_clean_us_data_preserves_a_share_data_and_favorites(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {"code": "600000", "market_type": db.DEFAULT_MARKET, "name": "浦发银行", "market": "沪市", "status": "正常上市", "industry": "银行", "listed_date": "1999-11-10", "source": "测试", "updated_at": "2026-06-13"},
                    {"code": "AAPL", "market_type": US_MARKET, "name": "Apple", "market": "NASDAQ", "status": "正常上市", "industry": "科技", "listed_date": "2016-09-24", "source": "测试", "updated_at": "2026-06-13"},
                ],
            )
            db.upsert_many(
                conn,
                "financial_metrics",
                [
                    {"code": "600000", "market_type": db.DEFAULT_MARKET, "report_period": "2025-12-31", "net_profit": 1, "source": "测试", "updated_at": "2026-06-13"},
                    {"code": "AAPL", "market_type": US_MARKET, "report_period": "2025-09-27", "net_profit": 1, "source": "测试", "updated_at": "2026-06-13"},
                ],
            )
            db.set_favorite(conn, "AAPL", US_MARKET, True, "2026-06-13")
            db.clean_us_data(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics WHERE market_type = ?", (US_MARKET,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financial_metrics WHERE market_type = ?", (db.DEFAULT_MARKET,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM selected_stocks WHERE market_type = ?", (US_MARKET,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT listed_date FROM stocks WHERE code = 'AAPL'").fetchone()[0], "2016-09-24")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM us_update_tasks WHERE code='*' AND data_type='stock_pool' AND status='completed'").fetchone()[0], 1)
            conn.close()

    def test_schema_contains_precision_evidence_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            metric_columns = {row["name"] for row in conn.execute("PRAGMA table_info(financial_metrics)")}
            stock_columns = {row["name"] for row in conn.execute("PRAGMA table_info(stocks)")}
            valuation_columns = {
                row["name"]: row["type"]
                for row in conn.execute("PRAGMA table_info(valuation_snapshots)")
            }
            self.assertTrue({"report_accession", "report_form", "report_currency", "period_end_shares"}.issubset(metric_columns))
            self.assertIn("main_business_checked_period", stock_columns)
            self.assertEqual(
                {name: valuation_columns[name] for name in ("valuation_basis_shares", "valuation_basis_date", "valuation_basis_source")},
                {"valuation_basis_shares": "INTEGER", "valuation_basis_date": "TEXT", "valuation_basis_source": "TEXT"},
            )
            conn.close()

    def test_company_announcements_schema_and_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            shareholder_columns = {row["name"] for row in conn.execute("PRAGMA table_info(shareholders)")}
            announcement_columns = {row["name"] for row in conn.execute("PRAGMA table_info(company_announcements)")}
            self.assertTrue({"shares_change", "ratio_change", "change_direction"}.issubset(shareholder_columns))
            self.assertEqual(
                announcement_columns,
                {"market_type", "code", "announcement_date", "title", "category", "url", "source", "updated_at"},
            )
            rows = [
                {
                    "market_type": db.DEFAULT_MARKET,
                    "code": "600000",
                    "announcement_date": f"2026-06-{day:02d}",
                    "title": f"公告{day:02d}",
                    "category": "日常经营",
                    "url": "",
                    "source": "CNInfo/日常经营",
                    "updated_at": "2026-06-20",
                }
                for day in range(1, 12)
            ]
            self.assertEqual(db.upsert_company_announcements(conn, rows), 10)
            kept = conn.execute(
                "SELECT announcement_date FROM company_announcements WHERE code='600000' ORDER BY announcement_date DESC"
            ).fetchall()
            self.assertEqual(len(kept), 10)
            self.assertEqual(kept[0]["announcement_date"], "2026-06-11")
            self.assertEqual(kept[-1]["announcement_date"], "2026-06-02")
            conn.close()
