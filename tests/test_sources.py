from __future__ import annotations
from helpers import *
class TestSourcesTest(unittest.TestCase):
    def test_a_stock_pool_uses_exchange_listed_dates(self):
        source = AkshareSource.__new__(AkshareSource)
        class ExchangeAk:
            def stock_info_sh_name_code(self, symbol):
                if symbol == "主板A股":
                    return [{"证券代码": "600000", "证券简称": "浦发银行", "上市日期": "1999-11-10"}]
                return [{"证券代码": "688001", "证券简称": "科创测试", "上市日期": "2020-01-01"}]
            def stock_info_sz_name_code(self, symbol):
                return [{"A股代码": "000001", "A股简称": "平安银行", "A股上市日期": "1991-04-03", "所属行业": "银行"}]
            def stock_info_bj_name_code(self):
                return [{"证券代码": "830001", "证券简称": "北交测试", "上市日期": "2021-01-01"}]
            def stock_zh_a_spot_em(self):
                return []
        source.ak = ExchangeAk()
        source._spot_cache = None
        rows = {row["code"]: row for row in source.fetch_stocks()}
        self.assertEqual(rows["600000"]["listed_date"], "1999-11-10")
        self.assertEqual(rows["000001"]["listed_date"], "1991-04-03")
        self.assertEqual(rows["000001"]["industry"], "银行")

    def test_a_stock_pool_rejects_missing_exchange_segment(self):
        source = AkshareSource.__new__(AkshareSource)
        class PartialExchangeAk:
            def stock_info_sh_name_code(self, symbol):
                return [{"证券代码": "600000", "证券简称": "浦发银行", "上市日期": "1999-11-10"}] if symbol == "主板A股" else []
            def stock_info_sz_name_code(self, symbol):
                return [{"A股代码": "000001", "A股简称": "平安银行", "A股上市日期": "1991-04-03"}]
            def stock_info_bj_name_code(self):
                return [{"证券代码": "830001", "证券简称": "北交测试", "上市日期": "2021-01-01"}]
        source.ak = PartialExchangeAk()
        source._spot_cache = None
        with self.assertRaisesRegex(RuntimeError, "A股股票池不完整"):
            source.fetch_stocks()

    def test_a_annual_report_scan_distinguishes_empty_and_failure(self):
        source = AkshareSource.__new__(AkshareSource)
        class EmptyAk:
            def stock_yjbb_em(self, date):
                return []
        source.ak = EmptyAk()
        result = source.fetch_annual_report_scan(2025)
        self.assertTrue(result.ok)
        self.assertEqual(result.rows, [])
        class FailedAk:
            def stock_yjbb_em(self, date):
                raise RuntimeError("接口失败")
        source.ak = FailedAk()
        result = source.fetch_annual_report_scan(2025)
        self.assertFalse(result.ok)
        self.assertIn("接口失败", result.error)
    def test_a_successful_empty_dividend_result_confirms_no_cash_dividend(self):
        source = AkshareSource.__new__(AkshareSource)
        class EmptyAk:
            def stock_fhps_detail_em(self, symbol):
                return []
        source.ak = EmptyAk()
        rows = source.fetch_annual_dividend_yields("600000", 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["status"] for row in rows}, {"无现金分红"})

    def test_a_missing_dividend_interface_is_failure_not_no_dividend(self):
        source = AkshareSource.__new__(AkshareSource)
        source.ak = object()
        with self.assertRaises(RuntimeError):
            source.fetch_annual_dividend_yields("600000", 2)

    def test_a_prospectus_supplement_uses_profile_and_ipo_summary(self):
        source = AkshareSource.__new__(AkshareSource)
        class ProspectusAk:
            def stock_zh_a_disclosure_report_cninfo(self, **kwargs):
                return [{
                    "公告标题": "测试公司招股说明书",
                    "公告时间": "2026-06-01",
                    "公告链接": "http://www.cninfo.com.cn/new/disclosure/detail?announcementId=123",
                }]
            def stock_profile_cninfo(self, symbol):
                return [{"主营业务": "智能装备研发销售", "注册资金": 10000}]
            def stock_ipo_summary_cninfo(self, symbol):
                return [{"发行价格": 10}]
            def stock_zh_a_spot_em(self):
                return [{"代码": "301001", "最新价": 12}]
        source.ak = ProspectusAk()
        source._spot_cache = None
        with patch.object(source, "_a_post_ipo_share_evidence", return_value={
            "shares": 100000000, "date": "2026-06-01", "source": "CN/Listing/123",
        }):
            row = source.fetch_prospectus_supplements([{
                "code": "301001", "name": "测试公司", "industry": "专用设备制造业", "listed_date": "2026-06-01",
            }])[0]
        self.assertEqual(row["main_business"], "智能装备研发销售")
        self.assertEqual(row["main_business_source"], "CN/Prospectus/301001")
        self.assertEqual(row["total_market_value"], 1200000000)
        self.assertEqual(row["valuation_basis_source"], "CN/Listing/123")

    def test_a_listing_announcement_parses_exact_post_ipo_shares(self):
        source = AkshareSource.__new__(AkshareSource)
        self.assertEqual(
            source._a_post_ipo_shares_from_text("本次发行后总股本为186,277.4097万股。"),
            1_862_774_097,
        )
        self.assertEqual(source._a_post_ipo_shares_from_text("发行后总股本：10亿股"), 1_000_000_000)
        self.assertIsNone(source._a_post_ipo_shares_from_text("注册资金为10亿元，发行数量为1亿股"))
        self.assertIsNone(source._a_post_ipo_shares_from_text("发行后总股本为1亿股。发行后总股本为2亿股。"))

    def test_a_prospectus_prefers_prospectus_over_listing_notice(self):
        source = AkshareSource.__new__(AkshareSource)
        calls = []
        class ProspectusAk:
            def stock_zh_a_disclosure_report_cninfo(self, **kwargs):
                calls.append(kwargs["keyword"])
                if kwargs["keyword"] == "招股说明书":
                    return [{"公告标题": "测试招股说明书", "公告时间": "2026-06-01", "公告链接": "http://x?announcementId=1"}]
                return [{"公告标题": "测试上市公告书", "公告时间": "2026-06-02", "公告链接": "http://x?announcementId=2"}]
            def stock_profile_cninfo(self, symbol):
                return [{"主营业务": "测试业务", "注册资金": 1}]
            def stock_ipo_summary_cninfo(self, symbol):
                return [{"发行价格": 1}]
            def stock_zh_a_spot_em(self):
                return []
        source.ak = ProspectusAk()
        source._spot_cache = None
        with patch.object(source, "_a_post_ipo_share_evidence", return_value={}):
            row = source.fetch_prospectus_supplements([{"code": "301001", "listed_date": "2026-06-01"}])[0]
        self.assertEqual(row["prospectus_form"], "招股说明书")
        self.assertEqual(calls, ["招股说明书"])

    def test_a_prospectus_retries_without_category_filter(self):
        source = AkshareSource.__new__(AkshareSource)
        categories = []
        class ProspectusAk:
            def stock_zh_a_disclosure_report_cninfo(self, **kwargs):
                categories.append(kwargs["category"])
                if kwargs["category"] == "":
                    return [{"公告标题": "测试招股说明书", "公告时间": "2026-03-09", "公告链接": "http://x?announcementId=3"}]
                raise KeyError("empty columns")
            def stock_profile_cninfo(self, symbol):
                return [{"主营业务": "功能材料研发生产销售", "注册资金": 1}]
            def stock_ipo_summary_cninfo(self, symbol):
                return [{"发行价格": 1}]
            def stock_zh_a_spot_em(self):
                return []
        source.ak = ProspectusAk()
        source._spot_cache = None
        with patch.object(source, "_a_post_ipo_share_evidence", return_value={}):
            row = source.fetch_prospectus_supplements([{"code": "920028", "listed_date": "2026-03-20"}])[0]
        self.assertEqual(categories, ["首发", ""])
        self.assertEqual(row["main_business_source"], "CN/Prospectus/920028")

    def test_a_shareholders_include_latest_changes_and_announcements(self):
        source = AkshareSource.__new__(AkshareSource)
        class HolderAk:
            def __init__(self):
                self.calls = 0
            def stock_gdfx_top_ten_em(self, symbol, date):
                self.calls += 1
                if self.calls == 1:
                    return [
                        {"股东名称": "测试股东A", "持股数": "1,200", "持股比例": "12"},
                        {"股东名称": "测试股东B", "持股数": "500", "持股比例": "5"},
                    ]
                if self.calls == 2:
                    return [
                        {"股东名称": "测试股东A", "持股数": "1,000", "持股比例": "10"},
                        {"股东名称": "测试股东C", "持股数": "300", "持股比例": "3"},
                    ]
                return []
            def stock_zh_a_disclosure_report_cninfo(self, **kwargs):
                return [
                    {"公告标题": "经营合同", "公告时间": "2026-06-02", "公告链接": "https://example.test/2"},
                    {"公告标题": "经营合同", "公告时间": "2026-06-02", "公告链接": "https://example.test/2"},
                    {"公告标题": "项目进展", "公告时间": "2026-06-01", "公告链接": "https://example.test/1"},
                ]
        source.ak = HolderAk()
        holders = source.fetch_shareholders("600000")
        self.assertEqual([row["holder_name"] for row in holders], ["测试股东A", "测试股东B"])
        self.assertEqual(holders[0]["change_direction"], "增加")
        self.assertEqual(holders[0]["shares_change"], 200)
        self.assertEqual(holders[1]["change_direction"], "新进")
        announcements = source.fetch_company_announcements("600000")
        self.assertEqual([row["title"] for row in announcements], ["经营合同", "项目进展"])
        self.assertEqual({row["source"] for row in announcements}, {"CNInfo/日常经营"})

    def test_a_shareholder_request_failure_raises(self):
        source = AkshareSource.__new__(AkshareSource)
        class FailingAk:
            def stock_gdfx_top_ten_em(self, symbol, date):
                raise RuntimeError("网络失败")
        source.ak = FailingAk()
        with self.assertRaisesRegex(RuntimeError, "A股十大股东请求失败"):
            source.fetch_shareholders("600000")

    def test_us_industry_is_translated_to_chinese(self):
        self.assertEqual(translate_us_industry("Semiconductors & Related Devices"), "半导体及相关器件")
        self.assertEqual(translate_us_industry("半导体及相关器件"), "半导体及相关器件")
        self.assertEqual(translate_us_industry("Unknown Specialist Activity"), "其他行业")
        self.assertEqual(translate_us_company_name("AI Financial Corp"), "AI 金融")
        self.assertEqual(translate_us_company_name("Arteris, Inc."), "Arteris公司")

    def test_us_prospectus_submission_priority(self):
        from stockdata import source_us
        source = UsStockSource()
        data = {
            "filings": {
                "recent": {
                    "form": ["S-1", "S-1/A", "424B4"],
                    "accessionNumber": ["0001", "0002", "0003"],
                    "filingDate": ["2026-05-01", "2026-05-10", "2026-05-08"],
                    "primaryDocument": ["s1.htm", "s1a.htm", "424.htm"],
                }
            }
        }
        with patch.object(source_us, "_json_url", return_value=data):
            row = source._latest_prospectus_submission({"code": "SPCX", "cik": "0001181412"})
        self.assertEqual((row["form"], row["accession"]), ("424B4", "0003"))

    def test_us_final_prospectus_uses_closest_then_later_filing(self):
        from stockdata import source_us
        source = UsStockSource()
        data = {"filings": {"recent": {
            "form": ["424B4", "424B4", "S-1"],
            "accessionNumber": ["EARLY", "LATE", "DRAFT"],
            "filingDate": ["2026-06-10", "2026-06-14", "2026-06-12"],
            "primaryDocument": ["early.htm", "late.htm", "draft.htm"],
        }}}
        with patch.object(source_us, "_json_url", return_value=data):
            row = source._latest_prospectus_submission({
                "code": "TEST", "cik": "1", "listed_date": "2026-06-12",
            })
        self.assertEqual(row["accession"], "LATE")
        valid_text = "Initial public offering on Nasdaq under the symbol TEST of common stock."
        self.assertTrue(source._valid_ipo_424b4(
            {"code": "TEST", "market": "NASDAQ", "listed_date": "2026-06-12"},
            {"form": "424B4", "filing_date": "2026-06-14"},
            valid_text,
        ))
        self.assertFalse(source._valid_ipo_424b4(
            {"code": "TEST", "market": "NASDAQ", "listed_date": "2026-06-12"},
            {"form": "S-1", "filing_date": "2026-06-12"},
            valid_text,
        ))

    def test_us_yahoo_quote_401_uses_authenticated_request(self):
        from urllib.error import HTTPError
        from stockdata import source_us
        source = UsStockSource()
        stock = {"code": "TEST", "market": "NASDAQ"}
        data = {"quoteResponse": {"result": [{
            "symbol": "TEST", "fullExchangeName": "NasdaqGS", "currency": "USD",
            "regularMarketPrice": 10, "marketCap": 1000, "regularMarketTime": 1781812801,
        }]}}
        error = HTTPError("https://example.test", 401, "Unauthorized", {}, None)
        with patch.object(source_us, "_json_url", side_effect=error), patch.object(
            source, "_authenticated_yahoo_json", return_value=data,
        ) as authenticated:
            row = source._valuations_for_stocks([stock])[0]
        self.assertEqual((row["valuation_status"], row["total_market_value"]), ("resolved", 1000))
        authenticated.assert_called_once()

    def test_us_prospectus_parses_business_price_and_shares(self):
        source = UsStockSource()
        text = """
        This is the initial public offering of Class A common stock.
        We have been approved to list on Nasdaq under the symbol TEST.
        Prospectus Summary
        We design and manufacture spacecraft, rockets and launch vehicles.
        The initial public offering price is $20.00 per share.
        Class A common stock outstanding immediately after this offering 7,380,196,910 shares
        Class B common stock outstanding immediately after this offering 5,695,668,265 shares
        """
        business, _ = source._prospectus_business_from_text(text)
        self.assertEqual(business, "航空航天")
        self.assertEqual(source._prospectus_offering_price(text), 20)
        self.assertEqual(source._prospectus_post_offering_shares(text), 13_075_865_175)
        self.assertIsNone(source._prospectus_post_offering_shares("5 billion shares outstanding after this offering."))

    def test_us_prospectus_validates_total_ads_and_security_type(self):
        source = UsStockSource()
        total = """
        Initial public offering of Class A common stock under the symbol TEST on Nasdaq.
        Total Class A and Class B common stock to be outstanding immediately after this offering 56,288,534 shares.
        Class A common stock to be outstanding immediately after this offering 50,593,172 shares.
        Class B common stock to be outstanding immediately after this offering 5,695,362 shares.
        """
        self.assertEqual(source._prospectus_post_offering_shares(total), 56_288_534)
        ads = """
        Initial public offering of American Depositary Shares under the symbol TEST on Nasdaq.
        Each ADS represents 10 ordinary shares.
        Ordinary shares outstanding immediately after this offering 100,000,000 shares.
        """
        self.assertEqual(source._prospectus_post_offering_shares(ads), 10_000_000)
        units = "We are offering 10,000,000 units under the symbol TEST. Each unit includes one share of common stock."
        self.assertIsNone(source._prospectus_post_offering_shares(units))

    def test_us_prospectus_space_exploration_overrides_generic_software(self):
        source = UsStockSource()
        text = "Prospectus Summary software platform Space Exploration Technologies designs rockets."
        business, _ = source._prospectus_business_from_text(text)
        self.assertEqual(business, "软件")
        self.assertEqual(
            source._prospectus_business_override({"code": "SPCX", "name": "SPACE EXPLORATION TECHNOLOGIES CORP"}, text, business),
            "航空航天",
        )

    def test_us_shareholders_and_announcements_use_sec_filings(self):
        source = UsStockSource()
        source._stocks_cache = [{"code": "TEST", "cik": "0000000001"}]
        recent = {"filings": {"recent": {
            "form": ["8-K", "DEF 14A", "6-K", "DEF 14A"],
            "accessionNumber": ["0001-26-000003", "0001-26-000002", "0001-26-000001", "0001-25-000009"],
            "filingDate": ["2026-06-01", "2026-04-01", "2026-05-01", "2025-04-01"],
            "primaryDocument": ["8k.htm", "proxy2026.htm", "6k.htm", "proxy2025.htm"],
            "primaryDocDescription": ["Current report", "Proxy", "Foreign report", "Proxy"],
        }}}
        def fake_bytes(url):
            if "proxy2026" in url:
                return b"Alpha Capital 1,200 12%\nBeta Fund 500 5%"
            return b"Alpha Capital 1,000 10%\nGamma Fund 300 3%"
        with patch("stockdata.source_us._json_url", return_value=recent), patch("stockdata.source_us._url_bytes", side_effect=fake_bytes):
            holders = source.fetch_shareholders("TEST")
            announcements = source.fetch_company_announcements("TEST")
        self.assertEqual(holders[0]["holder_name"], "Alpha Capital")
        self.assertEqual(holders[0]["change_direction"], "增加")
        self.assertEqual(holders[0]["shares_change"], 200)
        self.assertEqual(holders[1]["change_direction"], "新进")
        self.assertEqual([row["category"] for row in announcements], ["8-K", "6-K"])
        self.assertTrue(announcements[0]["source"].startswith("SEC/8-K/"))

    def test_us_shareholder_document_failure_raises(self):
        source = UsStockSource()
        recent = {"filings": {"recent": {
            "form": ["DEF 14A"],
            "accessionNumber": ["0001-26-000002"],
            "filingDate": ["2026-04-01"],
            "primaryDocument": ["proxy2026.htm"],
            "primaryDocDescription": ["Proxy"],
        }}}
        with patch("stockdata.source_us._json_url", return_value=recent), patch(
            "stockdata.source_us._url_bytes", side_effect=RuntimeError("网络失败")
        ):
            with self.assertRaisesRegex(RuntimeError, "SEC股东文件下载失败"):
                source.fetch_shareholders({"code": "TEST", "cik": "0000000001"})

    def test_us_annual_dividend_yield_uses_completed_years_only(self):
        source = UsStockSource()
        current_year = date.today().year
        completed_year = current_year - 2
        days = [date(completed_year, 2, 14), date(completed_year, 2, 15), date(completed_year, 8, 14), date(completed_year, 8, 15)]
        timestamps = [int(datetime.combine(day, datetime.min.time()).timestamp()) for day in days]
        data = {
            "chart": {
                "result": [
                    {
                        "timestamp": timestamps,
                        "indicators": {"quote": [{"close": [50, 55, 100, 105]}]},
                        "events": {
                            "dividends": {
                                str(index): {"date": timestamp, "amount": amount}
                                for index, (timestamp, amount) in enumerate(zip([timestamps[1], timestamps[3]], [1, 2]))
                            }
                        },
                    }
                ]
            }
        }
        rows = source._annual_dividend_yields("TEST", data, [current_year - 1, completed_year])
        by_year = {row["dividend_year"]: row for row in rows}
        self.assertEqual(by_year[current_year - 1]["dividend_yield"], 0)
        self.assertAlmostEqual(by_year[completed_year]["dividend_yield"], 4)
    def test_us_annual_dividend_marks_duplicate_and_extreme_yields_abnormal(self):
        source = UsStockSource()
        year = date.today().year - 1
        days = [date(year, 1, 2), date(year, 1, 3), date(year, 1, 8)]
        timestamps = [int(datetime.combine(day, datetime.min.time()).timestamp()) for day in days]
        data = {"chart": {"result": [{"timestamp": timestamps, "indicators": {"quote": [{"close": [10, 10, 10]}]}, "events": {"dividends": {
            "a": {"date": timestamps[1], "amount": 1},
            "b": {"date": timestamps[2], "amount": 1},
        }}}]}}
        row = source._annual_dividend_yields("TEST", data, [year])[0]
        self.assertEqual(row["status"], "异常")
        self.assertIsNone(row["dividend_yield"])
    def test_us_annual_dividend_excludes_explicit_special_distribution(self):
        source = UsStockSource()
        year = date.today().year - 1
        days = [date(year, 1, 2), date(year, 1, 3)]
        timestamps = [int(datetime.combine(day, datetime.min.time()).timestamp()) for day in days]
        data = {"chart": {"result": [{"timestamp": timestamps, "indicators": {"quote": [{"close": [10, 10]}]}, "events": {"dividends": {
            "a": {"date": timestamps[1], "amount": 1, "type": "SPECIAL_DIVIDEND"},
        }}}]}}
        row = source._annual_dividend_yields("TEST", data, [year])[0]
        self.assertEqual(row["status"], "异常")
        self.assertIsNone(row["dividend_yield"])
    def test_us_dividend_details_exclude_special_and_duplicate_events(self):
        source = UsStockSource()
        days = [date(2025, 1, 2), date(2025, 1, 5), date(2025, 2, 2)]
        timestamps = [int(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).timestamp()) for day in days]
        data = {"chart": {"result": [{"meta": {"symbol": "TEST", "currency": "USD"}, "events": {"dividends": {
            "a": {"date": timestamps[0], "amount": 1},
            "b": {"date": timestamps[1], "amount": 1},
            "c": {"date": timestamps[2], "amount": 2, "type": "SPECIAL_DIVIDEND"},
        }}}]}}
        with patch.object(source, "_yahoo_chart", return_value=data):
            rows = source.fetch_dividends("TEST")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plan"], "1.0")
    def test_us_financial_metrics_use_same_ratio_definitions(self):
        def annual(end, value):
            end_date = date.fromisoformat(end)
            start = end_date.replace(year=end_date.year - 1) + timedelta(days=1)
            return [{"form": "10-K", "fp": "FY", "start": start.isoformat(), "end": end, "filed": "2026-03-01", "accn": f"A-{end}", "val": value}]
        facts = {"us-gaap": {}}
        values = {
            "Revenues": (100, 120),
            "NetIncomeLoss": (10, 18),
            "NetCashProvidedByUsedInOperatingActivities": (15, 27),
            "WeightedAverageNumberOfDilutedSharesOutstanding": (5, 6),
            "Assets": (100, 140),
            "StockholdersEquity": (60, 90),
            "GrossProfit": (50, 72),
            "AccountsReceivableNetCurrent": (10, 12),
        }
        for tag, (old, new) in values.items():
            unit = "shares" if "Shares" in tag else "USD"
            facts["us-gaap"][tag] = {
                "units": {unit: annual("2024-12-31", old) + annual("2025-12-31", new)}
            }
        def fake_json(url):
            if "companyfacts" in url:
                return {"facts": facts}
            return {"sicDescription": "Semiconductors & Related Devices"}
        with patch("stockdata.source_us._json_url", side_effect=fake_json):
            row = UsStockSource()._metrics_for_stock("TEST", "0000000001", 2)[0]
        self.assertAlmostEqual(row["roe"], 24)
        self.assertAlmostEqual(row["roa"], 15)
        self.assertAlmostEqual(row["gross_margin"], 60)
        self.assertAlmostEqual(row["net_margin"], 15)
        self.assertAlmostEqual(row["revenue_yoy"], 20)
        self.assertAlmostEqual(row["net_profit_yoy"], 80)
        self.assertAlmostEqual(row["debt_asset_ratio"], 50 / 140 * 100)
        self.assertAlmostEqual(row["receivable_days"], 36.5)
        self.assertAlmostEqual(row["cashflow_net_profit_ratio"], 1.5)
        self.assertEqual({item["statement_type"] for item in row["_statements"]}, {"利润表", "资产负债表", "现金流量表"})
    def test_us_non_calendar_fiscal_year_keeps_actual_report_date(self):
        def annual(end, value):
            return [{"form": "10-K", "fp": "FY", "start": "2024-06-01", "end": end, "filed": "2025-08-01", "accn": "A", "val": value}]
        facts = {
            "us-gaap": {
                "RevenueFromContractWithCustomerIncludingAssessedTax": {
                    "units": {"USD": annual("2025-05-31", 100)}
                },
                "NetIncomeLoss": {"units": {"USD": annual("2025-05-31", 10)}},
                "Assets": {"units": {"USD": annual("2025-05-31", 80)}},
                "StockholdersEquity": {"units": {"USD": annual("2025-05-31", 40)}},
            }
        }
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("TEST", "0000000001", 1)[0]
        self.assertEqual(row["report_period"], "2025-05-31")
        self.assertEqual(row["total_revenue"], 100)
    def test_us_annual_metrics_use_one_filing_per_report_period(self):
        annual = {"form": "10-K", "fp": "FY", "start": "2024-01-01", "end": "2024-12-31"}
        facts = {"us-gaap": {
            "Revenues": {"units": {"USD": [
                {**annual, "filed": "2025-02-01", "accn": "A", "val": 100},
                {**annual, "filed": "2025-02-01", "accn": "B", "form": "10-K/A", "val": 999},
                {**annual, "filed": "2025-02-01", "accn": "A", "segment": {"ProductOrServiceAxis": "分部值"}, "val": 500},
            ]}},
            "NetIncomeLoss": {"units": {"USD": [{**annual, "filed": "2025-02-01", "accn": "A", "val": 10}]}},
            "Assets": {"units": {"USD": [{**annual, "filed": "2025-02-01", "accn": "A", "val": 50}]}},
        }}
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("TEST", "0000000001", 1)[0]
        self.assertEqual(row["total_revenue"], 100)
        self.assertEqual(row["net_profit"], 10)
    def test_us_annual_metrics_store_evidence_and_exclude_dei_shares(self):
        annual = {"form": "10-K", "fp": "FY", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-01", "accn": "A"}
        instant = {"form": "10-K", "fp": "FY", "end": "2024-12-31", "filed": "2025-02-01", "accn": "A"}
        facts = {
            "us-gaap": {
                "Revenues": {"units": {"USD": [{**annual, "val": 100}]}},
                "NetIncomeLoss": {"units": {"USD": [{**annual, "val": 10}]}},
                "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [{**annual, "val": 8}]}},
                "CommonStockSharesOutstanding": {"units": {"shares": [{**instant, "val": 9}]}},
            },
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [{**instant, "val": 999}]}}},
        }
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("TEST", "1", 1)[0]
        self.assertEqual((row["report_accession"], row["report_form"], row["report_currency"]), ("A", "10-K", "USD"))
        self.assertEqual((row["total_shares"], row["period_end_shares"]), (8, 9))

    def test_us_annual_metrics_currency_tie_leaves_amounts_empty(self):
        annual = {"form": "20-F", "fp": "FY", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-03-01", "accn": "F"}
        facts = {"ifrs-full": {
            "Revenue": {"units": {"USD": [{**annual, "val": 100}], "EUR": [{**annual, "val": 90}]}},
            "ProfitLoss": {"units": {"USD": [{**annual, "val": 10}], "EUR": [{**annual, "val": 9}]}},
            "WeightedAverageNumberOfSharesOutstanding": {"units": {"shares": [{**annual, "val": 5}]}},
        }}
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("FOREIGN", "1", 1)[0]
        self.assertEqual(row["report_form"], "20-F")
        self.assertIsNone(row["report_currency"])
        self.assertIsNone(row["total_revenue"])
        self.assertIsNone(row["net_profit"])
        self.assertEqual(row["total_shares"], 5)

    def test_us_annual_metrics_accept_weighted_share_flow_as_report_candidate(self):
        annual = {"form": "20-F", "fp": "FY", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-03-01", "accn": "F", "val": 5}
        facts = {"ifrs-full": {"WeightedAverageNumberOfSharesOutstanding": {"units": {"shares": [annual]}}}}
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("FOREIGN", "1", 1)[0]
        self.assertEqual(row["report_accession"], "F")
        self.assertEqual(row["report_form"], "20-F")
        self.assertEqual(row["total_shares"], 5)

    def test_us_cross_currency_reports_do_not_compute_cross_period_ratios(self):
        def annual(start, end, accession, value):
            return {"form": "20-F", "fp": "FY", "start": start, "end": end, "filed": end[:4] + "-03-01", "accn": accession, "val": value}
        facts = {"ifrs-full": {
            "Revenue": {"units": {
                "USD": [annual("2024-01-01", "2024-12-31", "A", 100)],
                "EUR": [annual("2025-01-01", "2025-12-31", "B", 120)],
            }},
            "ProfitLoss": {"units": {
                "USD": [annual("2024-01-01", "2024-12-31", "A", 10)],
                "EUR": [annual("2025-01-01", "2025-12-31", "B", 15)],
            }},
            "Assets": {"units": {
                "USD": [{**annual("2024-01-01", "2024-12-31", "A", 100), "start": None}],
                "EUR": [{**annual("2025-01-01", "2025-12-31", "B", 120), "start": None}],
            }},
            "Equity": {"units": {
                "USD": [{**annual("2024-01-01", "2024-12-31", "A", 50), "start": None}],
                "EUR": [{**annual("2025-01-01", "2025-12-31", "B", 60), "start": None}],
            }},
        }}
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("FOREIGN", "1", 2)[0]
        self.assertEqual(row["report_currency"], "EUR")
        self.assertIsNone(row["revenue_yoy"])
        self.assertIsNone(row["net_profit_yoy"])
        self.assertIsNone(row["roe"])
        self.assertIsNone(row["roa"])

    def test_us_roe_roa_require_both_period_balances(self):
        source = UsStockSource()
        self.assertIsNone(source._average(100, None))
        self.assertIsNone(source._average(None, 100))
    def test_us_main_business_prefers_product_and_rejects_geography(self):
        xml = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance"
          xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:us-gaap="urn:us-gaap" xmlns:test="urn:test" xmlns:iso4217="urn:iso4217">
          <context id="product"><entity><identifier scheme="x">1</identifier><segment><xbrldi:explicitMember dimension="test:ProductOrServiceAxis">test:SoftwareMember</xbrldi:explicitMember></segment></entity><period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
          <context id="geo"><entity><identifier scheme="x">1</identifier><segment><xbrldi:explicitMember dimension="test:GeographicAxis">test:UnitedStatesMember</xbrldi:explicitMember></segment></entity><period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
          <unit id="USD"><measure>iso4217:USD</measure></unit>
          <us-gaap:Revenues contextRef="product" unitRef="USD">600</us-gaap:Revenues>
          <us-gaap:Revenues contextRef="geo" unitRef="USD">900</us-gaap:Revenues>
        </xbrl>"""
        stock = {"code": "TEST", "cik": "1", "report_accession": "0001-01-000001", "report_period": "2024-12-31", "report_currency": "USD"}
        with patch("stockdata.source_us._json_url", return_value={"directory": {"item": [{"name": "test.xml"}]}}), patch("stockdata.source_us._url_bytes", return_value=xml):
            row = UsStockSource()._main_business_for_stock(stock)
        self.assertEqual(row["main_business"], "软件")
        self.assertEqual(row["main_business_revenue"], 600)
    def test_us_main_business_translates_to_chinese_and_rejects_broad_terms(self):
        source = UsStockSource()
        self.assertEqual(source._translate_business_name("SoftwareMember"), "软件")
        self.assertEqual(source._translate_business_name("ConsumerBankingMember"), "消费金融")
        self.assertEqual(source._translate_business_name("ProductMember"), "")
        self.assertEqual(source._translate_business_name("CloudAdvertisingMember"), "")
        self.assertEqual(source._business_segment("test:ProductAxis", "test:SoftwareMember"), (0, "软件"))
    def test_us_main_business_rejects_tied_or_typed_member_contexts(self):
        source = UsStockSource()
        tied = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:us-gaap="urn:us-gaap" xmlns:test="urn:test" xmlns:iso4217="urn:iso4217">
          <context id="a"><entity><identifier scheme="x">1</identifier><segment><xbrldi:explicitMember dimension="test:ProductAxis">test:SoftwareMember</xbrldi:explicitMember></segment></entity><period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
          <context id="b"><entity><identifier scheme="x">1</identifier><segment><xbrldi:explicitMember dimension="test:ProductAxis">test:HardwareMember</xbrldi:explicitMember></segment></entity><period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
          <context id="typed"><entity><identifier scheme="x">1</identifier><segment><xbrldi:explicitMember dimension="test:ProductAxis">test:GammaMember</xbrldi:explicitMember><xbrldi:typedMember dimension="test:ExtraAxis"><test:value>1</test:value></xbrldi:typedMember></segment></entity><period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
          <unit id="USD"><measure>iso4217:USD</measure></unit>
          <us-gaap:Revenues contextRef="a" unitRef="USD">100</us-gaap:Revenues>
          <us-gaap:Revenues contextRef="b" unitRef="USD">100</us-gaap:Revenues>
          <us-gaap:Revenues contextRef="typed" unitRef="USD">999</us-gaap:Revenues>
        </xbrl>"""
        import xml.etree.ElementTree as ET
        selected, reason = source._instance_main_business(ET.fromstring(tied), "2024-12-31", "USD")
        self.assertIsNone(selected)
        self.assertIn("并列", reason)
    def test_us_main_business_item1_unique_dictionary_writes_chinese(self):
        source = UsStockSource()
        stock = {"code": "TEST", "cik": "1", "report_accession": "0001-01-000001", "report_period": "2024-12-31", "report_currency": ""}
        html = b"<html><body>ITEM 1. BUSINESS We provide cloud services for enterprise customers. ITEM 1A. RISK FACTORS</body></html>"
        def fake_json(url):
            if "submissions" in url:
                return {"filings": {"recent": {"accessionNumber": [], "primaryDocument": []}}}
            return {"directory": {"item": [{"name": "test-20241231.htm"}]}}
        with patch("stockdata.source_us._json_url", side_effect=fake_json), patch("stockdata.source_us._url_bytes", return_value=html):
            row = source._main_business_for_stock(stock)
        self.assertEqual(row["business_status"], "resolved")
        self.assertEqual(row["main_business"], "云服务")
        self.assertIsNone(row["main_business_revenue"])
        self.assertEqual(row["main_business_currency"], "")
        self.assertTrue(row["main_business_source"].startswith("SEC/Item1/"))

    def test_us_main_business_item1_tie_and_broad_only_are_checked_empty(self):
        source = UsStockSource()
        source.item1_business_keywords = [("云服务", ("CLOUD",)), ("软件", ("CLOUD",))]
        tied, tied_reason = source._item1_business_from_text("Item 1. Business cloud platform")
        self.assertEqual(tied, "")
        self.assertIn("并列", tied_reason)
        broad, broad_reason = UsStockSource()._item1_business_from_text("Products and services operations")
        self.assertEqual(broad, "")
        self.assertIn("宽泛", broad_reason)
    def test_us_valuation_fetches_latest_price_without_dividend_yield(self):
        source = UsStockSource()
        timestamp = int(datetime(2026, 6, 12, 20, tzinfo=timezone.utc).timestamp())
        data = {"quoteResponse": {"result": [{"symbol": "TEST", "exchange": "NMS", "currency": "USD", "regularMarketPrice": 123, "regularMarketTime": timestamp}]}}
        with patch("stockdata.source_us._json_url", return_value=data):
            row = source._valuation_for_stock({"code": "TEST", "market": "NASDAQ"})
        self.assertIsNone(row["dividend_yield"])
        self.assertEqual(row["trade_date"], "2026-06-12")
        self.assertEqual(row["valuation_status"], "price_only")
    def test_us_current_valuation_batches_quote_request(self):
        source = UsStockSource()
        timestamp = int(datetime(2026, 6, 12, 20, tzinfo=timezone.utc).timestamp())
        data = {"quoteResponse": {"result": [
            {"symbol": "AAA", "exchange": "NMS", "currency": "USD", "regularMarketPrice": 10, "regularMarketTime": timestamp, "marketCap": 100},
            {"symbol": "BBB", "exchange": "NMS", "currency": "USD", "regularMarketPrice": 20, "regularMarketTime": timestamp, "marketCap": 200},
        ]}}
        with patch("stockdata.source_us._json_url", return_value=data) as fetch:
            rows = source.fetch_valuations([
                {"code": "AAA", "market": "NASDAQ"},
                {"code": "BBB", "market": "NASDAQ"},
            ])
        fetch.assert_called_once()
        self.assertIn("symbols=AAA,BBB", fetch.call_args.args[0])
        self.assertEqual({row["valuation_status"] for row in rows}, {"resolved"})
    def test_us_current_valuation_rejects_wrong_exchange_and_non_usd(self):
        source = UsStockSource()
        base = {"symbol": "TEST", "exchange": "NYQ", "currency": "USD", "regularMarketPrice": 10, "regularMarketTime": 1781308800, "marketCap": 100}
        with patch("stockdata.source_us._json_url", return_value={"quoteResponse": {"result": [base]}}):
            wrong_exchange = source._valuation_for_stock({"code": "TEST", "market": "NASDAQ"})
        with patch("stockdata.source_us._json_url", return_value={"quoteResponse": {"result": [{**base, "exchange": "NMS", "currency": "EUR"}]}}):
            wrong_currency = source._valuation_for_stock({"code": "TEST", "market": "NASDAQ"})
        self.assertEqual(wrong_exchange["valuation_status"], "failed")
        self.assertIn("交易所", wrong_exchange["reason"])
        self.assertEqual(wrong_currency["valuation_status"], "failed")
        self.assertIn("USD", wrong_currency["reason"])
    def test_us_current_price_point_reads_latest_close_and_split_factor(self):
        source = UsStockSource()
        report_day = date(2025, 12, 31)
        latest_day = date.today() - timedelta(days=1)
        split_day = date(2026, 2, 1)
        timestamps = [int(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).replace(hour=20).timestamp()) for day in (report_day, split_day, latest_day)]
        data = {"chart": {"result": [{"meta": {"symbol": "TEST", "currency": "USD", "exchangeName": "NMS"}, "timestamp": timestamps, "indicators": {"quote": [{"close": [30, 20, 25]}]}, "events": {"splits": {
            "s": {"date": timestamps[1], "numerator": 2, "denominator": 1}
        }}}]}}
        with patch.object(source, "_yahoo_chart_between", return_value=data):
            row = source.fetch_current_price_point({"code": "TEST", "market": "NASDAQ"}, "2025-12-31")
        self.assertEqual(row["trade_date"], latest_day.isoformat())
        self.assertEqual(row["latest_price"], 25)
        self.assertEqual(row["split_factor"], 2)
    def test_us_daily_bars_require_matching_code_and_usd(self):
        source = UsStockSource()
        timestamp = int(datetime(2026, 6, 12, 20, tzinfo=timezone.utc).timestamp())
        result = {"timestamp": [timestamp], "indicators": {"quote": [{"close": [10]}]}}
        with patch.object(source, "_yahoo_chart", return_value={"chart": {"result": [{**result, "meta": {"symbol": "OTHER", "currency": "USD"}}]}}):
            with self.assertRaisesRegex(RuntimeError, "代码不匹配"):
                source.fetch_daily_bars("TEST", "20260601", "20260630")
        with patch.object(source, "_yahoo_chart", return_value={"chart": {"result": [{**result, "meta": {"symbol": "TEST", "currency": "EUR"}}]}}):
            with self.assertRaisesRegex(RuntimeError, "币种不是 USD"):
                source.fetch_daily_bars("TEST", "20260601", "20260630")
    def test_us_listed_date_requires_matching_symbol_and_exchange(self):
        source = UsStockSource()
        timestamp = int(datetime(1980, 12, 12, 12, tzinfo=timezone.utc).timestamp())
        with patch.object(source, "_yahoo_chart", return_value={"chart": {"result": [{"meta": {
            "symbol": "AAPL", "exchangeName": "NMS", "firstTradeDate": timestamp
        }}]}}):
            self.assertEqual(source._listed_date({"code": "AAPL", "market": "NASDAQ"}), "1980-12-12")
            self.assertEqual(source._listed_date({"code": "MSFT", "market": "NASDAQ"}), "")
            self.assertEqual(source._listed_date({"code": "AAPL", "market": "NYSE"}), "")

    def test_us_profile_keeps_name_and_industry_when_listed_date_fails(self):
        source = UsStockSource()
        with patch.object(source, "_company_profile", return_value="Electronic Computers"), patch.object(
            source, "_listed_date_result", side_effect=RuntimeError("Yahoo timeout")
        ):
            row = source._profile_for_stock({"code": "AAPL", "name": "Apple Inc.", "market": "NASDAQ", "cik": "1"})
        self.assertEqual(row["name_cn"], "苹果")
        self.assertEqual(row["industry"], "电子计算机")
        self.assertEqual(row["listed_date"], "")
        self.assertEqual(row["listed_date_reason"], "Yahoo timeout")

    def test_us_annual_metrics_reject_short_duration_even_in_10k(self):
        facts = {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "fp": "FY", "start": "2018-07-01", "end": "2018-09-29", "filed": "2018-11-01", "accn": "A", "val": 61137000000},
                            {"form": "10-K", "fp": "FY", "start": "2017-10-01", "end": "2018-09-29", "filed": "2018-11-05", "accn": "A", "val": 265595000000},
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "fp": "FY", "start": "2017-10-01", "end": "2018-09-29", "filed": "2018-11-05", "accn": "A", "val": 59531000000}
                        ]
                    }
                },
            }
        }
        with patch("stockdata.source_us._json_url", return_value={"facts": facts}):
            row = UsStockSource()._metrics_for_stock("AAPL", "0000320193", 1)[0]
        self.assertEqual(row["report_period"], "2018-09-29")
        self.assertEqual(row["total_revenue"], 265595000000)

    def test_us_annual_dividend_missing_previous_close_is_missing(self):
        source = UsStockSource()
        year = date.today().year - 1
        ex_day = date(year, 1, 3)
        timestamp = int(datetime.combine(ex_day, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        data = {"chart": {"result": [{"timestamp": [timestamp], "indicators": {"quote": [{"close": [10]}]}, "events": {"dividends": {"a": {"date": timestamp, "amount": 1}}}}]}}
        row = source._annual_dividend_yields("TEST", data, [year])[0]
        self.assertEqual(row["status"], "缺失")
        self.assertIsNone(row["dividend_yield"])
        self.assertIn("前一", row["missing_reason"])

    def test_us_annual_valuation_requires_reported_shares(self):
        source = UsStockSource()
        timestamp = int(datetime(2025, 12, 31).timestamp())
        data = {"chart": {"result": [{"meta": {"symbol": "TEST", "currency": "USD"}, "timestamp": [timestamp], "indicators": {"quote": [{"close": [20]}]}}]}}
        with patch.object(source, "_yahoo_chart_between", return_value=data):
            rows = source.fetch_annual_valuations(
                "TEST",
                [{"report_period": "2025-12-31", "report_accession": "A", "report_form": "10-K", "report_currency": "USD", "net_profit": 100, "period_end_shares": None}],
            )
        self.assertEqual(rows, [])
    def test_us_annual_valuation_requires_report_evidence(self):
        source = UsStockSource()
        timestamp = int(datetime(2025, 12, 31, 20, tzinfo=timezone.utc).timestamp())
        data = {"chart": {"result": [{"meta": {"symbol": "TEST", "currency": "USD"}, "timestamp": [timestamp], "indicators": {"quote": [{"close": [20]}]}}]}}
        with patch.object(source, "_yahoo_chart_between", return_value=data):
            rows = source.fetch_annual_valuations("TEST", [{"report_period": "2025-12-31", "period_end_shares": 10, "report_currency": "USD", "net_profit": 10}])
        self.assertEqual(rows, [])
    def test_us_annual_valuation_aligns_shares_with_later_splits(self):
        source = UsStockSource()
        report_day = date(2024, 12, 31)
        split_day = date(2025, 6, 1)
        timestamps = [int(datetime.combine(day, datetime.min.time()).timestamp()) for day in (report_day, split_day)]
        data = {"chart": {"result": [{"meta": {"symbol": "TEST", "currency": "USD"}, "timestamp": timestamps, "indicators": {"quote": [{"close": [20, 10]}]}, "events": {"splits": {
            "s": {"date": timestamps[1], "numerator": 2, "denominator": 1}
        }}}]}}
        with patch.object(source, "_yahoo_chart_between", return_value=data):
            row = source.fetch_annual_valuations("TEST", [{"report_period": report_day.isoformat(), "report_accession": "A", "report_form": "10-K", "net_profit": 100, "period_end_shares": 10, "report_currency": "USD"}])[0]
        self.assertEqual(row["total_market_value"], 400)
        self.assertEqual(row["pe"], 4)
    def test_a_annual_dividend_yield_uses_source_value_and_report_year(self):
        source = AkshareSource.__new__(AkshareSource)
        completed_year = date.today().year - 1
        ex_year = date.today().year
        class FakeAk:
            def stock_fhps_detail_em(self, symbol):
                return [
                    {
                        "报告期": f"{completed_year}-12-31",
                        "现金分红-现金分红比例": 9,
                        "现金分红-股息率": 0.1234,
                        "除权除息日": f"{ex_year}-01-15",
                        "方案进度": "实施分配",
                    },
                    {
                        "报告期": f"{completed_year}-06-30",
                        "现金分红-现金分红比例": 1,
                        "现金分红-股息率": 0.02,
                        "除权除息日": f"{ex_year}-01-15",
                        "方案进度": "实施分配",
                    },
                ]
            def stock_zh_a_hist(self, symbol, period, start_date, end_date, adjust):
                raise AssertionError("A股年度股息率不得按价格自行计算")
        source.ak = FakeAk()
        source._bs_lock = None
        rows = source.fetch_annual_dividend_yields("600000", 2)
        by_year = {row["dividend_year"]: row for row in rows}
        self.assertAlmostEqual(by_year[completed_year]["dividend_yield"], 14.34)
        self.assertEqual(by_year[completed_year]["status"], "已实施")
        self.assertNotIn(ex_year, by_year)

    def test_a_annual_dividend_yield_marks_incomplete_or_missing_source(self):
        source = AkshareSource.__new__(AkshareSource)
        year = date.today().year - 1
        class FakeAk:
            def stock_fhps_detail_em(self, symbol):
                return [
                    {
                        "报告期": f"{year}-12-31",
                        "现金分红-现金分红比例": 1,
                        "现金分红-股息率": "",
                        "除权除息日": f"{date.today().year}-01-15",
                        "方案进度": "实施分配",
                    },
                    {
                        "报告期": f"{year - 1}-12-31",
                        "现金分红-现金分红比例": 1,
                        "现金分红-股息率": 0.02,
                        "除权除息日": f"{date.today().year}-01-15",
                        "方案进度": "预案",
                    },
                ]
        source.ak = FakeAk()
        rows = source.fetch_annual_dividend_yields("600000", 2)
        by_year = {row["dividend_year"]: row for row in rows}
        self.assertEqual(by_year[year]["status"], "缺失")
        self.assertEqual(by_year[year]["missing_reason"], "缺少现金分红-股息率")
        self.assertEqual(by_year[year - 1]["status"], "待实施")
        self.assertAlmostEqual(by_year[year - 1]["dividend_yield"], 2.0)
        self.assertEqual(by_year[year - 1]["missing_reason"], "现金分红尚未实施")
    def test_a_annual_dividend_yield_excludes_cancelled_plans(self):
        source = AkshareSource.__new__(AkshareSource)
        year = date.today().year - 1
        class FakeAk:
            def stock_fhps_detail_em(self, symbol):
                return [
                    {
                        "报告期": f"{year}-12-31",
                        "现金分红-现金分红比例": 1,
                        "现金分红-股息率": 0.05,
                        "除权除息日": f"{date.today().year}-01-15",
                        "方案进度": "取消分配",
                    }
                ]
        source.ak = FakeAk()
        rows = source.fetch_annual_dividend_yields("600000", 1)
        self.assertEqual(rows[0]["dividend_yield"], 0)
        self.assertEqual(rows[0]["status"], "无现金分红")
    def test_gross_margin_falls_back_to_income_statement(self):
        source = AkshareSource.__new__(AkshareSource)
        class FakeAk:
            def stock_yjbb_em(self, date):
                return [
                    {"股票代码": "600000", "营业总收入-营业总收入": 100, "净利润-净利润": 20, "每股收益": 1, "每股经营现金流量": 3, "净资产收益率": 10},
                    {"股票代码": "000001", "营业总收入-营业总收入": 100, "净利润-净利润": 20, "每股收益": 1, "每股经营现金流量": 2, "净资产收益率": 10},
                ]
            def stock_zcfz_em(self, date):
                return []
            def stock_lrb_em(self, date):
                return [
                    {"股票代码": "600000", "营业总收入": 100, "营业总支出-营业支出": 60},
                    {"股票代码": "000001", "营业总收入": 100, "营业总支出-营业支出": None, "营业总支出-营业总支出": 45},
                ]
            def stock_fhps_em(self, date):
                return []
        source.ak = FakeAk()
        rows = {row["code"]: row for row in source._fetch_annual_metrics_for_date("20251231")}
        self.assertAlmostEqual(rows["600000"]["gross_margin"], 40)
        self.assertAlmostEqual(rows["000001"]["gross_margin"], 55)
        self.assertAlmostEqual(rows["600000"]["cashflow_net_profit_ratio"], 3)
    def test_main_business_picks_largest_latest_product(self):
        source = AkshareSource.__new__(AkshareSource)
        class FakeAk:
            def stock_zygc_em(self, symbol):
                return [
                    {"报告日期": "2025-12-31", "分类类型": "按产品分类", "主营构成": "业务A", "主营收入": 10, "收入比例": 0.2},
                    {"报告日期": "2025-12-31", "分类类型": "按产品分类", "主营构成": "业务B", "主营收入": 30, "收入比例": 0.6},
                    {"报告日期": "2024-12-31", "分类类型": "按产品分类", "主营构成": "旧业务", "主营收入": 100, "收入比例": 1},
                ]
        source.ak = FakeAk()
        rows = source.fetch_main_businesses([{"code": "600000", "target_report_period": "2025-12-31"}])
        self.assertEqual(rows[0]["main_business"], "业务B")
        self.assertEqual(rows[0]["main_business_revenue"], 30)
        self.assertEqual(rows[0]["main_business_report_period"], "2025-12-31")
    def test_a_main_business_falls_back_to_industry_and_rejects_conflict(self):
        source = AkshareSource.__new__(AkshareSource)
        class FakeAk:
            def stock_zygc_em(self, symbol):
                if symbol.endswith("600000"):
                    return [
                        {"报告日期": "2025-12-31", "分类类型": "按产品分类", "主营构成": "其他产品", "主营收入": 100},
                        {"报告日期": "2025-12-31", "分类类型": "按行业分类", "主营构成": "软件", "主营收入": 80},
                    ]
                return [
                    {"报告日期": "2025-12-31", "分类类型": "按产品分类", "主营构成": "软件", "主营收入": 80},
                    {"报告日期": "2025-12-31", "分类类型": "按产品分类", "主营构成": "软件", "主营收入": 90},
                ]
        source.ak = FakeAk()
        rows = {row["code"]: row for row in source.fetch_main_businesses([
            {"code": "600000", "target_report_period": "2025-12-31"},
            {"code": "000001", "target_report_period": "2025-12-31"},
        ])}
        self.assertEqual(rows["600000"]["main_business"], "软件")
        self.assertEqual(rows["000001"]["business_status"], "checked_empty")
        self.assertIn("冲突", rows["000001"]["reason"])
    def test_a_main_business_requires_target_report_period(self):
        source = AkshareSource.__new__(AkshareSource)
        source.ak = object()
        row = source.fetch_main_businesses([{"code": "600000"}])[0]
        self.assertEqual(row["business_status"], "failed")
        self.assertNotIn("main_business_checked_period", row)
