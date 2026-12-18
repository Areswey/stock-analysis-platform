from __future__ import annotations
from helpers import *
class TestWebTest(unittest.TestCase):
    def test_detail_page_triggers_current_stock_refresh_before_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(conn, "stocks", [{
                "code": "600000", "market_type": db.DEFAULT_MARKET, "name": "浦发银行",
                "market": "沪市", "status": "正常上市", "industry": "银行",
                "main_business": "", "listed_date": "1999-11-10",
                "source": "测试", "updated_at": "2026-07-02",
            }])
            def fill(conn_arg, stock):
                self.assertEqual(stock["code"], "600000")
                db.upsert_many(conn_arg, "shareholders", [{
                    "code": "600000", "market_type": db.DEFAULT_MARKET, "report_period": "2026-03-31",
                    "holder_type": "十大股东", "holder_name": "测试股东", "shares": 100,
                    "ratio": 1, "shares_change": None, "ratio_change": None,
                    "change_direction": "新进", "source": "测试", "updated_at": "2026-07-02",
                }])
                db.upsert_company_announcements(conn_arg, [{
                    "code": "600000", "market_type": db.DEFAULT_MARKET, "announcement_date": "2026-07-01",
                    "title": "签订经营合同", "category": "日常经营",
                    "url": "", "source": "CNInfo/日常经营", "updated_at": "2026-07-02",
                }])
            from stockdata.web import render_detail
            with patch("stockdata.web.refresh_stock_detail_data", side_effect=fill) as refresh:
                page = render_detail(conn, "600000").decode()
            refresh.assert_called_once()
            self.assertIn("测试股东", page)
            self.assertIn("签订经营合同", page)
            conn.close()

    def test_web_start_starts_a_background_coordinator(self):
        from stockdata.web import serve
        with patch("stockdata.web.ThreadingHTTPServer") as server, patch(
            "stockdata.web.start_a_share_background"
        ) as start, patch("stockdata.web._trigger_refresh_update") as refresh, patch("builtins.print"):
            serve("127.0.0.1", 8787)
        server.assert_called_once()
        self.assertEqual(server.call_args.args[0], ("127.0.0.1", 8787))
        start.assert_called_once_with()
        refresh.assert_called_once_with(US_MARKET)
        server.return_value.serve_forever.assert_called_once_with()
    def test_a_page_refresh_only_wakes_coordinator(self):
        from stockdata.web import _trigger_refresh_update
        with patch("stockdata.web.trigger_a_share_update") as trigger, patch("stockdata.web.UsUpdateCoordinator") as coordinator:
            _trigger_refresh_update(db.DEFAULT_MARKET)
        trigger.assert_called_once_with()
        coordinator.assert_not_called()
    def test_manual_update_routes_a_stock_through_coordinator(self):
        from stockdata.web import _run_manual_update
        with patch("stockdata.web.trigger_a_share_update") as trigger, patch(
            "stockdata.web._trigger_refresh_update"
        ) as refresh:
            self.assertEqual(_run_manual_update(), {})
        trigger.assert_called_once_with()
        refresh.assert_called_once_with(US_MARKET)
    def test_page_removes_unwanted_fields_and_shows_new_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            runner = UpdateRunner(db_path=db_path, sources=[FakeSource()])
            runner.bootstrap()
            conn = db.connect(db_path)
            conn.execute(
                "UPDATE annual_dividend_yields SET status = '待实施', missing_reason = '现金分红尚未实施' WHERE code = '600000' AND dividend_year = ?",
                (date.today().year - 1,),
            )
            conn.commit()
            from stockdata.web import render_detail, render_index
            page = render_index(conn, {}).decode()
            self.assertNotIn("PB", page)
            self.assertNotIn("市净率", page)
            self.assertNotIn("不适用", page)
            self.assertIn("ROE(%)", page)
            self.assertIn("自选股", page)
            self.assertIn("A股财务筛选", page)
            self.assertIn("美股财务筛选", page)
            self.assertIn('type="checkbox"', page)
            self.assertIn("经营现金流&gt;净利润", page)
            self.assertIn("毛利率&gt;(%)", page)
            self.assertIn("营收同比&gt;(%)", page)
            self.assertIn("资产负债率&lt;(%)", page)
            self.assertNotIn("市值&gt;(亿)", page)
            self.assertNotIn("total_market_value_min", page)
            self.assertIn("position:sticky", page)
            self.assertIn("净利润<br>同比(%)", page)
            self.assertIn("资产负债<br>率(%)", page)
            self.assertIn("应收账款<br>天数", page)
            self.assertIn("经营现金<br>流/净利润", page)
            self.assertIn("统计年限", page)
            self.assertIn("筛选（2）", page)
            self.assertIn("主营业务", page)
            self.assertIn("公司贷款", page)
            self.assertIn('class="name-col"', page)
            self.assertIn("width:8em", page)
            self.assertIn('class="business-col"', page)
            self.assertIn(".yoy-col{background:rgba(255,229,100,.24)}", page)
            self.assertIn('<th class="yoy-col"><span class="th-label">营收同比(%)</span>', page)
            self.assertIn('<th class="yoy-col"><span class="th-label">净利润<br>同比(%)</span>', page)
            self.assertIn('<td class="yoy-col">8.00</td><td class="yoy-col">60.00</td>', page)
            self.assertIn("应收账款天数", page)
            self.assertIn("股息率", page)
            self.assertIn('class="guide-table"', page)
            self.assertIn(">1.50<", page)
            self.assertIn('<td class="dividend-pending">4.00</td>', page)
            self.assertIn('<td class="dividend-done">2.00</td>', page)
            self.assertIn("sort=pe&amp;order=desc", page)
            self.assertIn("sort=total_market_value&amp;order=asc", page)
            from stockdata.web import render_detail
            detail = render_detail(conn, "600000").decode()
            self.assertIn('<span class="dividend-pending">4.00%</span>', detail)
            self.assertIn('主营业务：<span class="business-inline" title="公司贷款">公司贷款</span>', detail)
            self.assertIn('<th class="yoy-col">营收同比(%)</th><th class="yoy-col">净利润同比(%)</th>', detail)
            self.assertIn('<td class="yoy-col">8.00%</td><td class="yoy-col">80.00%</td>', detail)
            self.assertIn("行业：银行", detail)
            self.assertIn("<h3>股东</h3>", detail)
            self.assertIn("变动方向", detail)
            self.assertIn("持股数变动", detail)
            self.assertIn("持股比例变动", detail)
            self.assertIn("签订重大经营合同", detail)
            self.assertIn("<h3>最近公告新闻</h3>", detail)
            self.assertNotIn("<h3>分红</h3>", detail)
            self.assertNotIn("<h3>三大报表</h3>", detail)
            self.assertNotIn("<h3>近 120 日K收盘线</h3>", detail)
            conn.close()
    def test_us_calculated_dividend_is_green_and_abnormal_is_red(self):
        from stockdata.web import _dividend_class
        self.assertEqual(_dividend_class("已计算"), ' class="dividend-done"')
        self.assertEqual(_dividend_class("异常"), ' class="dividend-pending"')
        self.assertEqual(_dividend_class("无现金分红"), "")
    def test_us_market_and_favorites(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            UpdateRunner(db_path=db_path, sources=[FakeSource()]).bootstrap()
            UpdateRunner(db_path=db_path, sources=[FakeUsSource()], market_type=US_MARKET).bootstrap()
            conn = db.connect(db_path)
            a_rows = db.list_stocks(conn, {}, market_type=db.DEFAULT_MARKET)
            us_rows = db.list_stocks(conn, {}, market_type=US_MARKET)
            self.assertEqual({row["code"] for row in a_rows}, {"600000", "000001"})
            self.assertEqual({row["code"] for row in us_rows}, {"AAPL", "MSFT"})
            self.assertEqual(us_rows[0]["market_type"], US_MARKET)
            aapl = [row for row in us_rows if row["code"] == "AAPL"][0]
            self.assertEqual(aapl["total_market_value"], 200)
            self.assertEqual(aapl["pe"], 4)
            db.set_favorite(conn, "600000", db.DEFAULT_MARKET, True, "2026-06-04")
            db.set_favorite(conn, "AAPL", US_MARKET, True, "2026-06-04")
            favorites = db.list_stocks(conn, {}, market_type=US_MARKET, favorites_only=True)
            self.assertEqual([row["code"] for row in favorites], ["AAPL"])
            from stockdata.web import render_detail, render_index
            page = render_index(conn, {}, favorites_only=True).decode()
            self.assertIn("600000", page)
            self.assertIn("AAPL", page)
            self.assertIn('data-market="美股"', page)
            self.assertIn("/stock/us/AAPL", page)
            us_page = render_index(conn, {}, market_type=US_MARKET).decode()
            self.assertIn("市值(亿美元)", us_page)
            self.assertIn("苹果", us_page)
            self.assertIn('<span class="name-en">Apple Inc.</span>', us_page)
            self.assertIn("width:8em", us_page)
            self.assertNotIn(">暂无数据<", us_page)
            detail = db.stock_detail(conn, "AAPL", US_MARKET)
            self.assertIsNotNone(detail)
            self.assertEqual(detail["stock"]["name"], "Apple Inc.")
            us_detail = render_detail(conn, "AAPL", US_MARKET).decode()
            self.assertIn("<h3>最近公告新闻</h3>", us_detail)
            self.assertIn("Current report", us_detail)
            self.assertIn("变动方向", us_detail)
            self.assertNotIn("<h3>分红</h3>", us_detail)
            conn.close()
    def test_us_no_filter_includes_stocks_without_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "test.sqlite")
            db.init_schema(conn)
            db.upsert_many(
                conn,
                "stocks",
                [
                    {
                        "code": "EMPTY",
                        "market_type": US_MARKET,
                        "name": "Empty Data Corp.",
                        "name_cn": "",
                        "market": "NASDAQ",
                        "status": "正常上市",
                        "industry": "待补充",
                        "main_business": "",
                        "listed_date": "",
                        "cik": "1",
                        "source_rank": 1,
                        "source": "测试源",
                        "updated_at": "2026-06-07",
                    }
                ],
            )
            rows = db.list_stocks(conn, {}, market_type=US_MARKET)
            self.assertEqual([row["code"] for row in rows], ["EMPTY"])
            conn.close()
