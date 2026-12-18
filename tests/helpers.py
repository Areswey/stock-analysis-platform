from __future__ import annotations
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from stockdata import db
from stockdata.scheduler import seconds_until
from stockdata.sources import AkshareSource, UsStockSource, translate_us_company_name, translate_us_industry
from stockdata.updater import US_MARKET, UpdateRunner, UsUpdateCoordinator
class FakeSource:
    name = "测试源"
    def fetch_stocks(self):
        return [
            {"code": "600000", "name": "浦发银行", "market": "沪市", "status": "正常上市", "industry": "银行", "main_business": "", "listed_date": "1999-11-10"},
            {"code": "000001", "name": "平安银行", "market": "深市", "status": "正常上市", "industry": "银行", "main_business": "", "listed_date": "1991-04-03"},
        ]
    def fetch_daily_bars(self, code, start_date, end_date):
        return [{"code": code, "trade_date": "2026-06-02", "open": 10, "close": 11, "high": 12, "low": 9, "volume": 100, "amount": 1000}]
    def fetch_financial_metrics(self, code):
        roe = 12 if code == "600000" else 6
        net_margin = 20 if code == "600000" else 10
        return [{"code": code, "report_period": "2025-12-31", "roe": roe, "roa": 1, "gross_margin": 40, "net_margin": net_margin, "revenue_yoy": 8, "net_profit_yoy": 9, "debt_asset_ratio": 50, "receivable_days": 60, "dividend_yield": 3, "total_revenue": 100, "net_profit": 20, "operating_cash_flow": 30, "cashflow_net_profit_ratio": 1.5, "total_shares": 1000, "eps": 1, "bvps": 10}]
    def fetch_latest_financial_metrics(self):
        def item(code, period, roe, gross, net_margin, profit_yoy, debt, receivable, profit, cashflow):
            return {
                "code": code,
                "report_period": period,
                "roe": roe,
                "roa": 1,
                "gross_margin": gross,
                "net_margin": net_margin,
                "revenue_yoy": 8 if code == "600000" else 3,
                "net_profit_yoy": profit_yoy,
                "debt_asset_ratio": debt,
                "receivable_days": receivable,
                "dividend_yield": 3 if code == "600000" else 1,
                "total_revenue": 100,
                "net_profit": profit,
                "operating_cash_flow": cashflow,
                "cashflow_net_profit_ratio": cashflow / profit,
                "total_shares": 1000,
                "eps": 1,
                "bvps": 10,
                "industry": "银行",
            }
        return [
            item("600000", "2025-12-31", 12, 40, 20, 60, 50, 60, 20, 30),
            item("600000", "2024-12-31", 11, 42, 22, 70, 48, 55, 20, 25),
            item("600000", "2023-12-31", 10, 41, 21, 80, 49, 58, 20, 22),
            item("000001", "2025-12-31", 6, 30, 10, 60, 60, 90, 10, 8),
            item("000001", "2024-12-31", 5, 30, 9, 40, 61, 95, 10, 7),
            item("000001", "2023-12-31", 5, 30, 9, 80, 61, 95, 10, 12),
        ]
    def fetch_main_businesses(self, stocks):
        return [
            {"code": "600000", "business_status": "resolved", "main_business": "公司贷款", "main_business_report_period": "2025-12-31", "main_business_checked_period": "2025-12-31", "main_business_revenue": 60, "main_business_currency": "CNY", "main_business_source": self.name},
            {"code": "000001", "business_status": "resolved", "main_business": "零售金融", "main_business_report_period": "2025-12-31", "main_business_checked_period": "2025-12-31", "main_business_revenue": 55, "main_business_currency": "CNY", "main_business_source": self.name},
        ]
    def fetch_valuations(self):
        return [
            {"code": "600000", "trade_date": "2026-06-02", "total_market_value": 1000, "float_market_value": 900, "pe": 8, "pb": None, "ps": 1, "dividend_yield": None, "latest_price": 1},
            {"code": "000001", "trade_date": "2026-06-02", "total_market_value": 800, "float_market_value": 700, "pe": 12, "pb": None, "ps": 1.2, "dividend_yield": None, "latest_price": 1},
        ]
    def fetch_annual_valuations(self, code, metrics):
        rows = []
        for metric in metrics:
            year = int(metric["report_period"][:4])
            value = 15000000000 + (year - 2023) * 1000000000 if code == "600000" else 8000000000
            rows.append(
                {
                    "code": code,
                    "trade_date": metric["report_period"],
                    "total_market_value": value,
                    "float_market_value": None,
                    "pe": value / metric["net_profit"] if metric.get("net_profit") else None,
                    "pb": None,
                    "ps": None,
                    "dividend_yield": None,
                    "latest_price": value / metric["total_shares"],
                }
            )
        return rows
    def fetch_financial_statements(self, code):
        return [{"code": code, "report_period": "2025-12-31", "statement_type": "利润表", "field_name": "营业收入", "field_value": 100}]
    def fetch_shareholders(self, code):
        code = code.get("code") if isinstance(code, dict) else code
        return [{
            "code": code, "report_period": "2025-12-31", "holder_type": "十大股东",
            "holder_name": "测试股东", "shares": 100, "ratio": 1,
            "shares_change": 10, "ratio_change": 0.1, "change_direction": "增加",
        }]
    def fetch_company_announcements(self, code):
        code = code.get("code") if isinstance(code, dict) else code
        return [{"code": code, "announcement_date": "2026-06-01", "title": "签订重大经营合同", "category": "日常经营", "url": "https://example.test/a", "source": "CNInfo/日常经营"}]
    def fetch_dividends(self, code):
        return [{"code": code, "announcement_date": "2026-05-01", "plan": "10派1", "record_date": "2026-05-10", "ex_date": "2026-05-11", "dividend_yield": 2}]
    def fetch_annual_dividend_yields(self, code, years=10):
        values = {
            "600000": {2025: 4, 2024: 3.5, 2023: 3.2},
            "000001": {2025: 2, 2024: 2, 2023: 2},
        }
        out = []
        for year in range(date.today().year - 1, date.today().year - int(years) - 1, -1):
            value = values.get(code, {}).get(year, 0)
            out.append(
                {
                    "code": code,
                    "dividend_year": year,
                    "dividend_yield": value,
                    "status": "已实施" if value else "无现金分红",
                    "missing_reason": "",
                }
            )
        return out
class FakeUsSource:
    name = "美股测试源"
    def __init__(self):
        self.profile_calls = 0
    def fetch_stocks(self):
        return [
            {"code": "AAPL", "name": "Apple Inc.", "name_cn": "苹果", "market": "NASDAQ", "status": "正常上市", "industry": "科技", "main_business": "消费电子", "listed_date": "2024-01-01", "cik": "0000320193"},
            {"code": "MSFT", "name": "Microsoft Corp.", "name_cn": "微软", "market": "NASDAQ", "status": "正常上市", "industry": "软件", "main_business": "云服务", "listed_date": "1986-03-13", "cik": "0000789019"},
        ]
    def fetch_latest_financial_metrics(self, years=10, stocks=None):
        def item(code, period, profit=50, cashflow=80):
            return {
                "code": code,
                "report_period": period,
                "roe": 30,
                "roa": 20,
                "gross_margin": 45,
                "net_margin": 25,
                "revenue_yoy": 8,
                "net_profit_yoy": 9,
                "debt_asset_ratio": 40,
                "receivable_days": 35,
                "dividend_yield": None,
                "total_revenue": 200,
                "net_profit": profit,
                "operating_cash_flow": cashflow,
                "cashflow_net_profit_ratio": cashflow / profit,
                "total_shares": 10,
                "period_end_shares": 10,
                "eps": profit / 10,
                "bvps": 20,
                "industry": "科技",
                "report_accession": f"{code}-{period}",
                "report_form": "10-K",
                "report_currency": "USD",
            }
        return [
            item("AAPL", "2025-12-31"),
            item("AAPL", "2024-12-31"),
            item("MSFT", "2025-12-31", 60, 90),
        ]
    def fetch_stock_financial_metrics(self, stock, years=10):
        return [
            row
            for row in self.fetch_latest_financial_metrics(years, [stock])
            if row["code"] == stock["code"]
        ]
    def fetch_latest_annual_submission(self, stock):
        rows = [row for row in self.fetch_latest_financial_metrics() if row["code"] == stock["code"]]
        return [{"code": stock["code"], "form": "10-K", "report_period": rows[0]["report_period"], "filing_date": "2026-03-01"}] if rows else []
    def fetch_profiles(self, stocks):
        self.profile_calls += 1
        return [
            {
                "code": stock["code"],
                "name_cn": "苹果" if stock["code"] == "AAPL" else "微软",
                "industry": "科技",
                "listed_date": stock.get("listed_date") or "1980-12-12",
                "listed_date_reason": "",
            }
            for stock in stocks
        ]
    def fetch_valuations(self, stocks=None):
        return [
            {"code": "AAPL", "trade_date": "2026-06-02", "total_market_value": 200, "float_market_value": None, "pe": None, "pb": None, "ps": None, "dividend_yield": None, "latest_price": 20, "valuation_status": "resolved", "reason": ""},
            {"code": "MSFT", "trade_date": "2026-06-02", "total_market_value": 300, "float_market_value": None, "pe": None, "pb": None, "ps": None, "dividend_yield": None, "latest_price": 30, "valuation_status": "resolved", "reason": ""},
        ]
    def fetch_main_businesses(self, stocks):
        return [
            {
                "code": stock["code"],
                "business_status": "resolved",
                "main_business": "消费电子" if stock["code"] == "AAPL" else "云服务",
                "main_business_report_period": stock["target_report_period"],
                "main_business_checked_period": stock["target_report_period"],
                "main_business_revenue": 100,
                "main_business_currency": "USD",
                "main_business_source": f"SEC/{stock['report_accession']}",
            }
            for stock in stocks
        ]
    def fetch_annual_valuations(self, code, metrics):
        return [
            {
                "code": code,
                "trade_date": metric["report_period"],
                "total_market_value": 200 if code == "AAPL" else 300,
                "float_market_value": None,
                "pe": 4 if code == "AAPL" else 5,
                "pb": None,
                "ps": None,
                "dividend_yield": None,
                "latest_price": 20 if code == "AAPL" else 30,
            }
            for metric in metrics
        ]
    def fetch_daily_bars(self, code, start_date, end_date):
        return [{"code": code, "trade_date": "2026-06-02", "open": 20, "close": 21, "high": 22, "low": 19, "volume": 100, "amount": 0}]
    def fetch_shareholders(self, code):
        code = code.get("code") if isinstance(code, dict) else code
        return [{
            "code": code, "report_period": "2026-04-30", "holder_type": "主要股东",
            "holder_name": "Test Holder", "shares": 200, "ratio": 2,
            "shares_change": None, "ratio_change": None, "change_direction": "新进",
        }]
    def fetch_company_announcements(self, code):
        code = code.get("code") if isinstance(code, dict) else code
        return [{"code": code, "announcement_date": "2026-06-01", "title": "Current report", "category": "8-K", "url": "https://example.test/us", "source": "SEC/8-K/0001"}]
    def fetch_dividends(self, code):
        return [{"code": code, "announcement_date": "2026-05-01", "plan": "0.25", "record_date": "", "ex_date": "2026-05-11", "dividend_yield": None}]
    def fetch_annual_dividend_yields(self, code, years=10):
        values = {
            "AAPL": {2025: 1.2, 2024: 1.1},
            "MSFT": {2025: 1.5},
        }
        out = []
        for year in range(date.today().year - 1, date.today().year - int(years) - 1, -1):
            value = values.get(code, {}).get(year, 0)
            out.append(
                {
                    "code": code,
                    "dividend_year": year,
                    "dividend_yield": value,
                    "status": "已计算" if value else "无现金分红",
                    "missing_reason": "",
                }
            )
        return out
