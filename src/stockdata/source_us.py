from __future__ import annotations

import json
import re
import ssl
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from html import unescape
from http.cookiejar import CookieJar
from threading import Lock
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPSHandler, HTTPCookieProcessor, Request, build_opener
from zoneinfo import ZoneInfo

from .source_common import (
    _date_text,
    _json_url,
    _num,
    _text,
    _recent_completed_years,
    _url_bytes,
    translate_us_company_name,
    translate_us_industry,
)
class UsStockSource:
    name = "SEC/Yahoo"
    market_type = "美股"
    annual_forms = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
    prospectus_forms = {"424B4", "S-1", "S-1/A", "F-1", "F-1/A"}
    shareholder_forms = {"DEF 14A", "DEF 14C", "20-F", "10-K"}
    announcement_forms = {"8-K", "6-K"}
    prospectus_priorities = {"424B4": 0, "S-1/A": 1, "F-1/A": 1, "S-1": 2, "F-1": 2}
    minimum_annual_days = 300
    sec_workers = 40
    exchanges = {"NYSE", "NASDAQ", "NYSE AMERICAN"}
    sec_url = "https://www.sec.gov/files/company_tickers_exchange.json"
    yahoo_quote_url = "https://query1.finance.yahoo.com/v7/finance/quote?symbols={}"
    new_york = ZoneInfo("America/New_York")
    exchange_aliases = {
        "NASDAQ": {"NASDAQ", "NASDAQGS", "NASDAQGM", "NASDAQCM", "NMS", "NGM", "NCM"},
        "NYSE": {"NYSE", "NEW YORK STOCK EXCHANGE", "NYQ"},
        "NYSE AMERICAN": {"NYSE AMERICAN", "NYSE AMERICAN LLC", "AMEX", "ASE"},
    }
    business_keywords = [
        ("消费金融", ("CONSUMER BANKING",)),
        ("医疗器械", ("MEDICAL DEVICES", "MEDICAL DEVICE")),
        ("云服务", ("CLOUD SERVICES", "CLOUD")),
        ("半导体", ("SEMICONDUCTOR", "SEMICONDUCTORS", "CHIPS", "CHIP")),
        ("广告", ("ADVERTISING", "ADS")),
        ("手机", ("IPHONE", "SMARTPHONE", "SMARTPHONES", "MOBILE PHONE", "MOBILE PHONES")),
        ("汽车", ("AUTOMOTIVE", "VEHICLES", "VEHICLE")),
        ("软件", ("SOFTWARE",)),
        ("银行", ("BANKING", "DEPOSIT ACCOUNT", "DEPOSIT ACCOUNTS", "MORTGAGE BANKING")),
        ("保险", ("INSURANCE", "PREMIUM")),
        ("零售", ("RETAIL",)),
        ("能源", ("ENERGY", "OIL", "GAS")),
        ("制药", ("PHARMACEUTICAL", "PHARMACEUTICALS", "MEDICINES", "MEDICINE")),
        ("支付", ("PAYMENT", "PAYMENTS", "CREDIT CARD", "DEBIT CARD", "MERCHANT FEES", "INTERCHANGE")),
        ("流媒体", ("STREAMING",)),
        ("游戏", ("GAMING", "GAMES")),
        ("资产管理", ("ASSET MANAGEMENT", "INVESTMENT ADVICE", "INVESTMENT ADVISORY", "FUND MANAGEMENT", "TRUST")),
        ("餐饮", ("FOOD AND BEVERAGE", "RESTAURANT")),
        ("房屋建设", ("HOME BUILDING",)),
        ("运输", ("PASSENGER", "CARGO", "FREIGHT", "SHIPPING")),
        ("酒店", ("HOTEL",)),
        ("电力", ("ELECTRICITY", "POWER")),
        ("医疗诊断", ("CLINICAL DIAGNOSTICS", "LABORATORY")),
        ("铝业", ("ALUMINUM",)),
        ("硬件", ("HARDWARE",)),
    ]
    broad_business_words = {"PRODUCT", "PRODUCTS", "SERVICE", "SERVICES", "OPERATIONS", "BUSINESS", "REVENUE", "SEGMENT", "SEGMENTS"}
    item1_business_keywords = [
        ("云服务", ("CLOUD PLATFORM", "CLOUD SERVICES", "CLOUD")),
        ("软件", ("OPERATING SYSTEM", "ENTERPRISE APPLICATION", "DATABASE", "SOFTWARE")),
        ("半导体", ("SEMICONDUCTOR", "PROCESSOR", "CHIP", "GPU", "CPU")),
        ("广告", ("DIGITAL ADVERTISING", "ADVERTISING")),
        ("手机", ("MOBILE DEVICE", "SMARTPHONE", "IPHONE")),
        ("汽车", ("ELECTRIC VEHICLE", "AUTOMOTIVE", "VEHICLE")),
        ("消费金融", ("CONSUMER BANKING",)),
        ("银行", ("BANKING", "DEPOSIT", "LOAN", "CREDIT")),
        ("保险", ("UNDERWRITING", "INSURANCE", "PREMIUM")),
        ("零售", ("ECOMMERCE", "RETAIL", "STORE")),
        ("能源", ("ENERGY", "OIL", "LNG", "GAS")),
        ("制药", ("PHARMACEUTICAL", "MEDICINE", "DRUG")),
        ("医疗器械", ("SURGICAL DEVICE", "MEDICAL DEVICE")),
        ("支付", ("CARD NETWORK", "PAYMENTS", "PAYMENT")),
        ("流媒体", ("SUBSCRIPTION VIDEO", "STREAMING")),
        ("游戏", ("GAMING", "GAME")),
        ("餐饮", ("FOOD SERVICE", "RESTAURANT")),
        ("航空航天", ("AEROSPACE", "DEFENSE", "AIRCRAFT")),
        ("航空航天", ("SPACECRAFT", "ROCKET", "SATELLITE", "LAUNCH VEHICLE", "SPACE EXPLORATION")),
        ("通信服务", ("TELECOMMUNICATION", "WIRELESS", "BROADBAND")),
        ("房地产", ("REAL ESTATE", "PROPERTY", "REIT")),
        ("物流运输", ("LOGISTICS", "FREIGHT", "SHIPPING")),
    ]
    item1_broad_words = {
        "OTHER", "TOTAL", "CORPORATE", "UNALLOCATED", "ELIMINATION", "RECONCILIATION",
        "GENERAL", "BUSINESS", "PRODUCTS", "SERVICES", "OPERATIONS",
    }
    revenue_tags = [
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueGoodsNet",
        "SalesRevenueServicesNet",
        "PremiumsEarnedNet",
    ]
    chinese_names = {
        "NVDA": "英伟达", "GOOGL": "谷歌", "AAPL": "苹果", "MSFT": "微软", "AMZN": "亚马逊",
        "AVGO": "博通", "TSLA": "特斯拉", "META": "Meta平台", "LLY": "礼来", "WMT": "沃尔玛",
        "AMD": "超微半导体", "JPM": "摩根大通", "ORCL": "甲骨文", "XOM": "埃克森美孚",
        "V": "维萨", "INTC": "英特尔", "JNJ": "强生", "CSCO": "思科", "MA": "万事达",
        "COST": "好市多", "CAT": "卡特彼勒", "PLTR": "帕兰提尔", "ABBV": "艾伯维",
        "CVX": "雪佛龙", "BAC": "美国银行", "AMAT": "应用材料", "NFLX": "奈飞",
        "UNH": "联合健康", "GE": "通用电气", "KO": "可口可乐", "MS": "摩根士丹利",
        "PG": "宝洁", "HD": "家得宝", "GS": "高盛", "BABA": "阿里巴巴", "IBM": "IBM",
        "MRK": "默沙东", "TXN": "德州仪器", "TM": "丰田汽车", "WFC": "富国银行",
        "QCOM": "高通", "VZ": "威瑞森", "MCD": "麦当劳", "PEP": "百事公司", "AXP": "美国运通",
        "MU": "美光科技", "LRCX": "泛林集团", "SNDK": "闪迪", "GEV": "GE维诺瓦",
        "AIG": "美国国际集团", "AIFU": "泛华控股", "AIHS": "森淼科技",
    }
    def __init__(self) -> None:
        self._stocks_cache: list[dict] | None = None
        self._yahoo_opener = None
        self._yahoo_crumb = ""
        self._yahoo_auth_lock = Lock()
    def fetch_stocks(self) -> list[dict]:
        data = _json_url(self.sec_url)
        fields = data.get("fields", [])
        rows = data.get("data", [])
        out = []
        for item in rows:
            row = dict(zip(fields, item))
            exchange_raw = _text(row.get("exchange"))
            exchange = exchange_raw.upper()
            ticker = _text(row.get("ticker")).upper()
            name = _text(row.get("name"), ticker)
            if not ticker or exchange not in self.exchanges or not self._is_common_equity(ticker, name):
                continue
            out.append(
                {
                    "code": ticker,
                    "name": name,
                    "name_cn": self.chinese_names.get(ticker, ""),
                    "market": exchange_raw,
                    "status": "正常上市",
                    "industry": "待补充",
                    "main_business": "",
                    "listed_date": "",
                    "cik": str(row.get("cik", "")).zfill(10),
                }
            )
        self._stocks_cache = out
        return out
    def _is_common_equity(self, ticker: str, name: str) -> bool:
        upper_name = name.upper()
        blocked_patterns = [
            r"\bETF\b", r"\bETN\b", r"\bFUND\b", r"\bWARRANTS?\b", r"\bPREFERRED\b",
            r"\bPFD\b", r"\bPREFERENCE\b", r"\bDEPOSITARY SHARES?\b", r"\bRIGHTS?\b", r"\bUNITS?\b",
            r"\bTRUST\b", r"\bNOTES DUE\b", r"\bSPAC\b", r"\bMERGER\b",
            r"\bBONDS?\b", r"\bDEBT\b", r"ACQUISITIONS?", r"\bBLANK CHECK\b",
        ]
        if any(re.search(pattern, upper_name) for pattern in blocked_patterns):
            return False
        suffix = ticker.rsplit("-", 1)[-1] if "-" in ticker else ""
        if suffix:
            return suffix in {"A", "B", "C"}
        return not (
            ticker.endswith(("WS", "WT", "WW"))
            or (len(ticker) >= 5 and ticker[-1:] in {"U", "R", "W"})
            or (len(ticker) == 5 and ticker[-1:] in {"M", "N", "O", "P"})
        )
    def fetch_latest_financial_metrics(self, years: int = 10, stocks: list[dict] | None = None) -> list[dict]:
        stocks = stocks or self._stocks_cache or self.fetch_stocks()
        out = []
        with ThreadPoolExecutor(max_workers=self.sec_workers) as pool:
            futures = {}
            for stock in stocks:
                cik = str(stock.get("cik") or "").zfill(10)
                if not cik or cik == "0000000000":
                    continue
                futures[pool.submit(self._metrics_for_stock, stock["code"], cik, years)] = stock
            for future in as_completed(futures):
                try:
                    out.extend(future.result())
                except Exception:
                    continue
        return out
    def fetch_profiles(self, stocks: list[dict]) -> list[dict]:
        out = []
        with ThreadPoolExecutor(max_workers=self.sec_workers) as pool:
            futures = {pool.submit(self._profile_for_stock, stock): stock for stock in stocks}
            for future in as_completed(futures):
                stock = futures[future]
                try:
                    out.append(future.result())
                except Exception as exc:
                    out.append(
                        {
                            "code": stock["code"],
                            "listed_date": "",
                            "listed_date_reason": str(exc) or "公司资料请求失败",
                        }
                    )
        return out
    def fetch_main_businesses(self, stocks: list[dict]) -> list[dict]:
        out = []
        with ThreadPoolExecutor(max_workers=self.sec_workers) as pool:
            futures = {pool.submit(self._main_business_for_stock, stock): stock for stock in stocks}
            for future in as_completed(futures):
                stock = futures[future]
                try:
                    out.append(future.result())
                except Exception as exc:
                    reason = str(exc) or "SEC主文档下载失败"
                    if not reason.startswith("SEC主文档下载失败"):
                        reason = f"SEC主文档下载失败：{reason}"
                    out.append(
                        {
                            "code": stock["code"],
                            "business_status": "failed",
                            "reason": reason,
                        }
                    )
        return out
    def fetch_latest_annual_submission(self, stock: dict) -> list[dict]:
        cik = str(stock.get("cik") or "").zfill(10)
        if not cik or cik == "0000000000":
            return []
        recent = _json_url(f"https://data.sec.gov/submissions/CIK{cik}.json").get("filings", {}).get("recent", {})
        rows = []
        forms = recent.get("form") or []
        report_dates = recent.get("reportDate") or []
        filing_dates = recent.get("filingDate") or []
        for index, form in enumerate(forms):
            report_period = _date_text(report_dates[index] if index < len(report_dates) else "")
            if form not in self.annual_forms or not report_period:
                continue
            rows.append(
                {
                    "code": stock["code"],
                    "form": form,
                    "report_period": report_period,
                    "filing_date": _date_text(filing_dates[index] if index < len(filing_dates) else ""),
                }
            )
        rows.sort(key=lambda row: (row["report_period"], row["filing_date"]), reverse=True)
        return rows[:1]
    def fetch_stock_financial_metrics(self, stock: dict, years: int = 10) -> list[dict]:
        cik = str(stock.get("cik") or "").zfill(10)
        if not cik or cik == "0000000000":
            return []
        return self._metrics_for_stock(stock["code"], cik, years)
    def fetch_shareholders(self, stock: str | dict) -> list[dict]:
        stock = dict(stock) if isinstance(stock, dict) else self._stock_for_code(stock)
        code = _text(stock.get("code")).upper()
        cik = str(stock.get("cik") or "").zfill(10)
        if not cik or cik == "0000000000":
            return []
        periods = []
        failed_documents = 0
        readable_documents = 0
        for filing in self._recent_filings(cik, self.shareholder_forms):
            document, _ = self._filing_primary_document(cik, filing["accession"], filing.get("primary_document", ""))
            if not document:
                continue
            try:
                text = self._plain_filing_text(_url_bytes(document), keep_tables=True)
            except Exception:
                failed_documents += 1
                continue
            readable_documents += 1
            rows = self._shareholders_from_text(code, filing["filing_date"], text)
            if rows:
                periods.append((filing["filing_date"], rows))
            if len(periods) >= 2:
                break
        if not periods:
            if failed_documents and not readable_documents:
                raise RuntimeError("SEC股东文件下载失败")
            return []
        previous_by_name = {
            self._holder_key(row["holder_name"]): row
            for row in (periods[1][1] if len(periods) > 1 else [])
        }
        out = []
        for row in periods[0][1][:10]:
            previous = previous_by_name.get(self._holder_key(row["holder_name"]))
            shares_change, ratio_change, direction = self._holder_change(row, previous)
            out.append(
                {
                    **row,
                    "shares_change": shares_change,
                    "ratio_change": ratio_change,
                    "change_direction": direction,
                }
            )
        return out
    def fetch_company_announcements(self, stock: str | dict) -> list[dict]:
        stock = dict(stock) if isinstance(stock, dict) else self._stock_for_code(stock)
        code = _text(stock.get("code")).upper()
        cik = str(stock.get("cik") or "").zfill(10)
        if not cik or cik == "0000000000":
            return []
        rows = []
        for filing in self._recent_filings(cik, self.announcement_forms):
            rows.append(
                {
                    "code": code,
                    "announcement_date": filing["filing_date"],
                    "title": filing.get("description") or f"{filing['form']} {filing['filing_date']}",
                    "category": filing["form"],
                    "url": self._filing_document_url(cik, filing["accession"], filing.get("primary_document", "")),
                    "source": f"SEC/{filing['form']}/{filing['accession']}",
                }
            )
            if len(rows) >= 10:
                break
        return rows
    def _stock_for_code(self, code: str) -> dict:
        target = _text(code).upper()
        for stock in self._stocks_cache or []:
            if _text(stock.get("code")).upper() == target:
                return stock
        return {}
    def _recent_filings(self, cik: str, forms: set[str]) -> list[dict]:
        recent = _json_url(f"https://data.sec.gov/submissions/CIK{cik}.json").get("filings", {}).get("recent", {})
        out = []
        accession_numbers = recent.get("accessionNumber") or []
        form_values = recent.get("form") or []
        filing_dates = recent.get("filingDate") or []
        documents = recent.get("primaryDocument") or []
        descriptions = recent.get("primaryDocDescription") or []
        for index, form in enumerate(form_values):
            form = _text(form)
            if form not in forms or index >= len(accession_numbers):
                continue
            filing_date = _date_text(filing_dates[index] if index < len(filing_dates) else "")[:10]
            accession = _text(accession_numbers[index])
            if not filing_date or not accession:
                continue
            out.append(
                {
                    "form": form,
                    "accession": accession,
                    "filing_date": filing_date,
                    "primary_document": _text(documents[index] if index < len(documents) else ""),
                    "description": _text(descriptions[index] if index < len(descriptions) else "") or form,
                }
            )
        return sorted(out, key=lambda row: (row["filing_date"], row["accession"]), reverse=True)
    def _filing_document_url(self, cik: str, accession: str, primary_document: str = "") -> str:
        compact = accession.replace("-", "")
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{compact}"
        primary = _text(primary_document)
        return f"{base}/{quote(primary)}" if primary else f"{base}/"
    def _shareholders_from_text(self, code: str, report_period: str, text: str) -> list[dict]:
        out = []
        seen = set()
        for raw_line in text.splitlines():
            line = re.sub(r"\s+", " ", raw_line.replace("|", " ")).strip()
            if not line or "%" not in line and not re.search(r"\bshares?\b", line, flags=re.IGNORECASE):
                continue
            parsed = self._shareholder_line(line)
            if not parsed:
                continue
            holder, shares, ratio = parsed
            key = self._holder_key(holder)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "code": code,
                    "report_period": report_period,
                    "holder_type": "主要股东",
                    "holder_name": holder,
                    "shares": shares,
                    "ratio": ratio,
                }
            )
            if len(out) >= 10:
                break
        return out
    def _shareholder_line(self, line: str) -> tuple[str, float | None, float | None] | None:
        patterns = [
            r"^(.{2,120}?)\s+([0-9][0-9,]*)\s+(?:shares?\s+)?([0-9]+(?:\.[0-9]+)?)\s*%",
            r"^(.{2,120}?)\s+([0-9][0-9,]*)\s+shares?\b",
            r"^(.{2,120}?)\s+([0-9]+(?:\.[0-9]+)?)\s*%",
        ]
        for index, pattern in enumerate(patterns):
            match = re.search(pattern, line, flags=re.IGNORECASE)
            if not match:
                continue
            holder = self._clean_holder_name(match.group(1))
            if not self._valid_holder_name(holder):
                return None
            if index == 0:
                return holder, float(match.group(2).replace(",", "")), float(match.group(3))
            if index == 1:
                return holder, float(match.group(2).replace(",", "")), None
            return holder, None, float(match.group(2))
        return None
    def _clean_holder_name(self, value: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[*†‡()0-9]+$", "", _text(value))).strip(" .,:;")
    def _valid_holder_name(self, value: str) -> bool:
        upper = value.upper()
        blocked = ("NAME", "NUMBER", "PERCENT", "BENEFICIAL", "TOTAL", "DIRECTORS", "OFFICERS", "SHARES")
        return bool(value) and len(value) <= 120 and not any(word in upper for word in blocked)
    def _holder_key(self, value: object) -> str:
        return re.sub(r"\s+", " ", _text(value)).strip()
    def _holder_change(self, row: dict, previous: dict | None) -> tuple[float | None, float | None, str]:
        shares = row.get("shares")
        old_shares = previous.get("shares") if previous else None
        ratio = row.get("ratio")
        old_ratio = previous.get("ratio") if previous else None
        if shares is None:
            return None, None if old_ratio is None or ratio is None else float(ratio) - float(old_ratio), "暂无数据"
        if previous is None:
            return None, None, "新进"
        if old_shares is None:
            return None, None if old_ratio is None or ratio is None else float(ratio) - float(old_ratio), "暂无数据"
        shares_change = float(shares) - float(old_shares)
        ratio_change = None if old_ratio is None or ratio is None else float(ratio) - float(old_ratio)
        if shares_change > 0:
            direction = "增加"
        elif shares_change < 0:
            direction = "减少"
        else:
            direction = "不变"
        return shares_change, ratio_change, direction
    def fetch_prospectus_supplements(self, stocks: list[dict]) -> list[dict]:
        out = []
        with ThreadPoolExecutor(max_workers=min(self.sec_workers, 12)) as pool:
            futures = {pool.submit(self._prospectus_supplement_for_stock, stock): stock for stock in stocks}
            for future in as_completed(futures):
                stock = futures[future]
                try:
                    out.append(future.result())
                except Exception as exc:
                    out.append({"code": stock["code"], "prospectus_status": "failed", "reason": str(exc) or "SEC招股说明书请求失败"})
        return out
    def _profile_for_stock(self, stock: dict) -> dict:
        cik = str(stock.get("cik") or "").zfill(10)
        source_profile = self._company_profile(cik) if cik and cik != "0000000000" else None
        profile = translate_us_industry(source_profile) if source_profile is not None else ""
        name_cn = self.chinese_names.get(stock["code"]) or translate_us_company_name(stock.get("name"))
        try:
            listed_date, listed_date_reason = self._listed_date_result(stock)
        except Exception as exc:
            listed_date, listed_date_reason = "", str(exc) or "Yahoo 上市日期请求失败"
        return {
            "code": stock["code"],
            "name_cn": name_cn,
            "industry": profile or stock.get("industry") or "其他行业",
            "listed_date": listed_date,
            "listed_date_reason": listed_date_reason,
        }
    def _listed_date(self, stock: dict) -> str:
        return self._listed_date_result(stock)[0]
    def _listed_date_result(self, stock: dict) -> tuple[str, str]:
        data = self._yahoo_chart(stock["code"], "max")
        result, error = self._validated_chart_result(stock["code"], data, stock=stock)
        if error:
            return "", error
        meta = result.get("meta", {})
        first_trade = meta.get("firstTradeDate")
        if not first_trade:
            return "", "Yahoo firstTradeDate 缺失"
        return self._ny_date(first_trade), ""
    def _main_business_for_stock(self, stock: dict) -> dict:
        cik = str(stock.get("cik") or "").zfill(10)
        accession = _text(stock.get("report_accession"))
        report_period = _date_text(stock.get("report_period") or stock.get("target_report_period"))
        currency = _text(stock.get("report_currency"))
        if not cik or cik == "0000000000" or not accession or not report_period:
            return {
                "code": stock["code"],
                "business_status": "checked_empty",
                "main_business_checked_period": report_period,
                "reason": "缺少最新年报 accession、报告期或币种依据",
            }
        if currency:
            root, _ = self._filing_instance(cik, accession)
            if root is not None:
                selected, _ = self._instance_main_business(root, report_period, currency)
                if selected is not None:
                    name, revenue = selected
                    return {
                        "code": stock["code"],
                        "business_status": "resolved",
                        "main_business": name,
                        "main_business_report_period": report_period,
                        "main_business_checked_period": report_period,
                        "main_business_revenue": revenue,
                        "main_business_currency": currency,
                        "main_business_source": f"SEC/XBRL/{accession}",
                    }
        item1_name, item1_reason = self._item1_main_business(cik, accession, stock)
        if not item1_name:
            return {
                "code": stock["code"],
                "business_status": "checked_empty",
                "main_business_checked_period": report_period,
                "reason": item1_reason,
            }
        return {
            "code": stock["code"],
            "business_status": "resolved",
            "main_business": item1_name,
            "main_business_report_period": report_period,
            "main_business_checked_period": report_period,
            "main_business_revenue": None,
            "main_business_currency": "",
            "main_business_source": f"SEC/Item1/{accession}",
        }
    def _filing_instance(self, cik: str, accession: str) -> tuple[ET.Element | None, str]:
        compact = accession.replace("-", "")
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{compact}"
        items = _json_url(f"{base}/index.json").get("directory", {}).get("item", [])
        candidates = []
        for item in items:
            name = _text(item.get("name"))
            lower = name.lower()
            if not lower.endswith(".xml") or any(lower.endswith(suffix) for suffix in ("_cal.xml", "_def.xml", "_lab.xml", "_pre.xml")):
                continue
            try:
                root = ET.fromstring(_url_bytes(f"{base}/{quote(name)}"))
            except ET.ParseError:
                continue
            if root.tag == "{http://www.xbrl.org/2003/instance}xbrl":
                candidates.append(root)
        if len(candidates) != 1:
            return None, "SEC filing 目录中不存在唯一合格实例 XML"
        return candidates[0], ""
    def _item1_main_business(self, cik: str, accession: str, stock: dict) -> tuple[str, str]:
        document, reason = self._filing_primary_document(cik, accession, _text(stock.get("report_primary_document")))
        if not document:
            return "", reason
        try:
            raw = _url_bytes(document)
        except Exception as exc:
            raise RuntimeError(f"SEC主文档下载失败：{exc}") from exc
        text = self._plain_filing_text(raw)
        section = self._item1_section(text)
        return self._item1_business_from_text(section)
    def _filing_primary_document(self, cik: str, accession: str, primary_document: str = "") -> tuple[str, str]:
        compact = accession.replace("-", "")
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{compact}"
        primary = primary_document or self._submission_primary_document(cik, accession)
        if primary and self._is_primary_filing_document(primary):
            return f"{base}/{quote(primary)}", ""
        items = _json_url(f"{base}/index.json").get("directory", {}).get("item", [])
        candidates = [
            _text(item.get("name"))
            for item in items
            if self._is_primary_filing_document(_text(item.get("name")))
        ]
        if len(candidates) != 1:
            return "", "SEC主文档无法唯一确认"
        return f"{base}/{quote(candidates[0])}", ""
    def _submission_primary_document(self, cik: str, accession: str) -> str:
        try:
            recent = _json_url(f"https://data.sec.gov/submissions/CIK{cik}.json").get("filings", {}).get("recent", {})
        except Exception:
            return ""
        accessions = recent.get("accessionNumber") or []
        documents = recent.get("primaryDocument") or []
        for index, value in enumerate(accessions):
            if _text(value) == accession and index < len(documents):
                return _text(documents[index])
        return ""
    def _latest_prospectus_submission(self, stock: dict) -> dict:
        cik = str(stock.get("cik") or "").zfill(10)
        if not cik or cik == "0000000000":
            return {}
        recent = _json_url(f"https://data.sec.gov/submissions/CIK{cik}.json").get("filings", {}).get("recent", {})
        forms = recent.get("form") or []
        accessions = recent.get("accessionNumber") or []
        filing_dates = recent.get("filingDate") or []
        documents = recent.get("primaryDocument") or []
        candidates = []
        for index, form in enumerate(forms):
            form = _text(form)
            if form not in self.prospectus_forms or index >= len(accessions):
                continue
            filing_date = _date_text(filing_dates[index] if index < len(filing_dates) else "")
            if not filing_date or filing_date > date.today().isoformat():
                continue
            candidates.append(
                {
                    "code": stock["code"],
                    "cik": cik,
                    "form": form,
                    "accession": _text(accessions[index]),
                    "filing_date": filing_date,
                    "primary_document": _text(documents[index] if index < len(documents) else ""),
                    "priority": self.prospectus_priorities[form],
                }
            )
        if not candidates:
            return {}
        listed_date = _date_text(stock.get("listed_date"))
        if listed_date:
            try:
                listed = date.fromisoformat(listed_date)
                final_candidates = [
                    row for row in candidates
                    if row["form"] == "424B4"
                    and abs((date.fromisoformat(row["filing_date"]) - listed).days) <= 10
                ]
                if final_candidates:
                    return max(
                        final_candidates,
                        key=lambda row: (
                            -abs((date.fromisoformat(row["filing_date"]) - listed).days),
                            row["filing_date"],
                            row["accession"],
                        ),
                    )
            except ValueError:
                pass
        candidates.sort(key=lambda row: (row["priority"], row["filing_date"], row["accession"]), reverse=False)
        best_priority = candidates[0]["priority"]
        best = [row for row in candidates if row["priority"] == best_priority]
        return max(best, key=lambda row: (row["filing_date"], row["accession"]))
    def _prospectus_supplement_for_stock(self, stock: dict) -> dict:
        filing = self._latest_prospectus_submission(stock)
        if not filing:
            return {"code": stock["code"], "prospectus_status": "checked_empty", "reason": "SEC未找到有效招股说明书"}
        document, reason = self._filing_primary_document(filing["cik"], filing["accession"], filing.get("primary_document", ""))
        if not document:
            return {"code": stock["code"], "prospectus_status": "checked_empty", "reason": reason or "SEC招股说明书主文档无法确认"}
        raw = _url_bytes(document)
        text = self._plain_filing_text(raw)
        share_text = self._plain_filing_text(raw, keep_tables=True)
        business, business_reason = self._prospectus_business_from_text(text)
        business = self._prospectus_business_override(stock, text, business)
        offering_price = self._prospectus_offering_price(text)
        shares = self._prospectus_post_offering_shares(share_text) if self._valid_ipo_424b4(stock, filing, share_text) else None
        price_row = {}
        try:
            price_row = self.fetch_current_price_point(stock)
        except Exception:
            price_row = {}
        latest_price = _num(price_row.get("latest_price"))
        trade_date = _date_text(price_row.get("trade_date")) or date.today().isoformat()
        market_value = latest_price * shares if latest_price and shares else None
        basis_source = f"SEC/424B4/{filing['accession']}" if shares else ""
        return {
            "code": stock["code"],
            "prospectus_status": "resolved" if business or market_value else "checked_empty",
            "reason": "" if business or market_value else business_reason or "招股说明书未解析到可用补数字段",
            "prospectus_form": filing["form"],
            "prospectus_accession": filing["accession"],
            "prospectus_date": filing["filing_date"],
            "main_business": business,
            "main_business_report_period": filing["filing_date"],
            "main_business_checked_period": filing["filing_date"],
            "main_business_revenue": None,
            "main_business_currency": "",
            "main_business_source": f"SEC/Prospectus/{filing['accession']}" if business else "",
            "offering_price": offering_price,
            "post_ipo_shares": shares,
            "trade_date": trade_date,
            "latest_price": latest_price,
            "total_market_value": market_value,
            "float_market_value": None,
            "pe": None,
            "pb": None,
            "ps": None,
            "dividend_yield": None,
            "valuation_source": f"{basis_source}+Yahoo" if market_value else "",
            "valuation_basis_shares": shares,
            "valuation_basis_date": _date_text(stock.get("listed_date")),
            "valuation_basis_source": basis_source,
            "financial_metrics": [],
        }
    def _prospectus_business_from_text(self, text: str) -> tuple[str, str]:
        section = self._prospectus_section(text)
        name, reason = self._item1_business_from_text(section)
        return name, reason
    def _prospectus_business_override(self, stock: dict, text: str, business: str) -> str:
        identity = f"{stock.get('code') or ''} {stock.get('name') or ''}".upper()
        head = text[:12000].upper()
        if (
            "SPACE EXPLORATION" in identity
            and any(word in head for word in ("SPACE EXPLORATION", "SPACECRAFT", "ROCKET", "SATELLITE", "LAUNCH VEHICLE"))
        ):
            return "航空航天"
        return business
    def _prospectus_section(self, text: str) -> str:
        for pattern in (r"\bPROSPECTUS\s+SUMMARY\b", r"\bBUSINESS\b", r"\bOUR\s+COMPANY\b"):
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return text[match.end():match.end() + 8000]
        return text[:8000]
    def _prospectus_offering_price(self, text: str) -> float | None:
        patterns = [
            r"(?:initial public offering price|public offering price|offering price)[^$\n]{0,120}\$\s*([0-9]+(?:\.[0-9]+)?)",
            r"\$\s*([0-9]+(?:\.[0-9]+)?)[^.\n]{0,120}(?:per share|per ordinary share|per common share)",
        ]
        return self._first_number_match(text, patterns)
    def _valid_ipo_424b4(self, stock: dict, filing: dict, text: str) -> bool:
        if filing.get("form") != "424B4":
            return False
        try:
            listed = date.fromisoformat(_date_text(stock.get("listed_date")))
            filed = date.fromisoformat(_date_text(filing.get("filing_date")))
        except ValueError:
            return False
        if abs((filed - listed).days) > 10:
            return False
        head = re.sub(r"\s+", " ", text[:16000]).upper()
        code = re.escape(_text(stock.get("code")).upper())
        if "INITIAL PUBLIC OFFERING" not in head or not re.search(rf"\bSYMBOL\s+[\"“']?{code}\b", head):
            return False
        market = _text(stock.get("market")).upper()
        return ("NASDAQ" in head) if market == "NASDAQ" else ("NYSE" in head)
    def _prospectus_security_type(self, text: str) -> str:
        head = re.sub(r"\s+", " ", text[:8000]).upper()
        if re.search(r"\b(?:WE ARE OFFERING|OFFERING OF)\b[^.]{0,160}\bUNITS?\b", head):
            return ""
        if "AMERICAN DEPOSITARY SHARES" in head:
            return "ads"
        if "COMMON STOCK" in head or "ORDINARY SHARES" in head:
            return "common"
        return ""
    def _prospectus_post_offering_shares(self, text: str) -> int | None:
        security_type = self._prospectus_security_type(text)
        if not security_type:
            return None
        normalized = text.replace("\xa0", " ")
        normalized = re.sub(r"[^\S\n]+", " ", normalized)
        number = r"([0-9][0-9,]*)"
        total_pattern = re.compile(
            rf"(?:^|[|\n])\s*Total[^|.\n]{{0,100}}(?:common stock|ordinary shares?)[^|.\n]{{0,80}}"
            rf"(?:outstanding|to be outstanding)\s+immediately\s+after\s+(?:this|the)\s+offering[^0-9]{{0,80}}{number}\s+shares?",
            re.IGNORECASE | re.MULTILINE,
        )
        total_values = {int(value.replace(",", "")) for value in total_pattern.findall(normalized)}
        class_pattern = re.compile(
            rf"(?:^|[|\n])\s*Class\s+([A-Z])\s+(?:common stock|ordinary shares?)[^|.\n]{{0,80}}"
            rf"(?:outstanding|to be outstanding)\s+immediately\s+after\s+(?:this|the)\s+offering[^0-9]{{0,80}}{number}\s+shares?",
            re.IGNORECASE | re.MULTILINE,
        )
        class_values: dict[str, set[int]] = {}
        for share_class, value in class_pattern.findall(normalized):
            class_values.setdefault(share_class.upper(), set()).add(int(value.replace(",", "")))
        if any(len(values) != 1 for values in class_values.values()):
            return None
        class_total = sum(next(iter(values)) for values in class_values.values()) if class_values else None
        if len(total_values) > 1:
            return None
        explicit_total = next(iter(total_values)) if total_values else None
        if explicit_total is not None and class_total is not None and explicit_total != class_total:
            return None
        shares = explicit_total if explicit_total is not None else class_total
        if shares is None:
            single_pattern = re.compile(
                rf"(?:^|[|\n])\s*(?:common stock|ordinary shares?)[^|.\n]{{0,80}}(?:outstanding|to be outstanding)\s+"
                rf"immediately\s+after\s+(?:this|the)\s+offering[^0-9]{{0,80}}{number}\s+shares?",
                re.IGNORECASE | re.MULTILINE,
            )
            singles = {int(value.replace(",", "")) for value in single_pattern.findall(normalized)}
            shares = next(iter(singles)) if len(singles) == 1 else None
        if not shares or shares <= 0:
            return None
        if security_type == "ads":
            ratio_pattern = re.compile(
                r"(?:each|one)\s+(?:American Depositary Share|ADS)\s+represents\s+([0-9][0-9,]*)\s+"
                r"(?:Class\s+[A-Z]\s+)?ordinary shares?",
                re.IGNORECASE,
            )
            ratios = {int(value.replace(",", "")) for value in ratio_pattern.findall(normalized)}
            if len(ratios) != 1:
                return None
            ratio = next(iter(ratios))
            if ratio <= 0 or shares % ratio:
                return None
            shares //= ratio
        return shares
    def _first_number_match(self, text: str, patterns: list[str]) -> float | None:
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if not match:
                continue
            value = _num(match.group(1))
            if value and value > 0:
                return value
        return None
    def _is_primary_filing_document(self, name: str) -> bool:
        lower = _text(name).lower()
        if not lower.endswith((".htm", ".html")):
            return False
        blocked = ("exhibit", "ex-", "xbrl", "_cal", "_def", "_lab", "_pre")
        return not any(word in lower for word in blocked)
    def _plain_filing_text(self, raw: bytes, keep_tables: bool = False) -> str:
        html = raw.decode("utf-8", errors="ignore")
        blocked = "script|style" if keep_tables else "script|style|table"
        html = re.sub(rf"(?is)<({blocked}).*?</\1>", " ", html)
        html = re.sub(r"(?i)<br\s*/?>", "\n", html)
        html = re.sub(r"(?i)</(?:p|div|li|tr|h[1-6]|td|th)>", "\n", html)
        text = re.sub(r"(?is)<[^>]+>", " ", html)
        lines = [re.sub(r"\s+", " ", unescape(line)).strip() for line in text.splitlines()]
        counts = Counter(line for line in lines if 0 < len(line) <= 80)
        kept = [line for line in lines if line and not (len(line) <= 80 and counts[line] >= 3)]
        return "\n".join(kept)
    def _item1_section(self, text: str) -> str:
        match = re.search(r"\bITEM\s+1\s*[.\-:]\s*BUSINESS\b", text, flags=re.IGNORECASE)
        if not match:
            return ""
        tail = text[match.end():]
        end = re.search(r"\bITEM\s+(?:1A|2)\s*[.\-:]", tail, flags=re.IGNORECASE)
        return tail[: end.start() if end else len(tail)][:6000]
    def _item1_business_from_text(self, text: str) -> tuple[str, str]:
        normalized = re.sub(r"\s+", " ", text).upper()
        if not normalized:
            return "", "Item 1 未命中固定业务词典"
        hits: dict[str, int] = {}
        for chinese, keywords in self.item1_business_keywords:
            positions = [
                match.start()
                for keyword in keywords
                for match in re.finditer(rf"(?<![A-Z0-9]){re.escape(keyword)}(?![A-Z0-9])", normalized)
            ]
            if positions:
                hits[chinese] = min(positions)
        if not hits:
            broad_hit = any(
                re.search(rf"(?<![A-Z0-9]){re.escape(word)}(?![A-Z0-9])", normalized)
                for word in self.item1_broad_words
            )
            return "", "Item 1 仅命中宽泛词" if broad_hit else "Item 1 未命中固定业务词典"
        first = min(hits.values())
        winners = [name for name, position in hits.items() if position == first]
        if len(winners) != 1:
            return "", "Item 1 业务描述并列，无法唯一确认"
        return winners[0], ""
    def _instance_main_business(
        self,
        root: ET.Element,
        report_period: str,
        currency: str,
    ) -> tuple[tuple[str, float] | None, str]:
        xbrli = "{http://www.xbrl.org/2003/instance}"
        xbrldi = "{http://xbrl.org/2006/xbrldi}"
        contexts: dict[str, tuple[str, str] | None] = {}
        for context in root.findall(f"{xbrli}context"):
            context_id = context.get("id") or ""
            start = context.findtext(f".//{xbrli}startDate") or ""
            end = context.findtext(f".//{xbrli}endDate") or ""
            members = context.findall(f".//{xbrldi}explicitMember")
            typed_members = context.findall(f".//{xbrldi}typedMember")
            if end != report_period or len(members) != 1 or typed_members or not self._annual_span(start, end):
                contexts[context_id] = None
                continue
            contexts[context_id] = (members[0].get("dimension") or "", members[0].text or "")
        units = {
            unit.get("id") or "": (unit.findtext(f"{xbrli}measure") or "").split(":")[-1]
            for unit in root.findall(f"{xbrli}unit")
        }
        candidates: set[tuple[int, str, float]] = set()
        for fact in root:
            local_name = fact.tag.rsplit("}", 1)[-1]
            if local_name not in set(self.revenue_tags + ["Revenue"]):
                continue
            member = contexts.get(fact.get("contextRef") or "")
            value = _num(fact.text)
            if member is None or units.get(fact.get("unitRef") or "") != currency or value is None or value <= 0:
                continue
            classified = self._business_segment(*member)
            if classified is None:
                continue
            priority, name = classified
            if self._invalid_business_name(name):
                continue
            candidates.add((priority, name, float(value)))
        if not candidates:
            return None, "目标年报实例中无合格业务收入事实"
        priority = min(item[0] for item in candidates)
        preferred = {(name, revenue) for item_priority, name, revenue in candidates if item_priority == priority}
        by_name: dict[str, set[float]] = {}
        for name, revenue in preferred:
            by_name.setdefault(name, set()).add(revenue)
        if any(len(values) > 1 for values in by_name.values()):
            return None, "业务分部存在同名不同收入冲突"
        highest = max(revenue for _, revenue in preferred)
        winners = sorted(name for name, revenue in preferred if revenue == highest)
        if len(winners) != 1:
            return None, "业务分部最高收入并列，无法唯一确认"
        return (winners[0], highest), ""
    def _business_segment(self, axis: str, member: str) -> tuple[int, str] | None:
        axes = axis.upper()
        if any(word in axes for word in ("GEOGRAPH", "COUNTRY", "REGION", "DOMESTIC", "FOREIGN", "CUSTOMER", "CHANNEL", "LEGALENTITY", "CONSOLIDATION", "ELIMINATION")):
            return None
        if any(word in axes for word in ("PRODUCT", "SERVICE", "REVENUE")):
            priority = 0
        elif "SEGMENT" in axes and any(word in axes for word in ("BUSINESS", "OPERATING", "REPORTABLE")):
            priority = 1
        else:
            return None
        name = re.sub(r"^(?:[^:]+:)", "", _text(member))
        name = re.sub(r"(?:Member|Segment)$", "", name, flags=re.IGNORECASE)
        translated = self._translate_business_name(name)
        if not translated:
            return None
        return priority, translated
    def _translate_business_name(self, value: str) -> str:
        name = _text(value)
        if re.fullmatch(r"[\u4e00-\u9fff]+", name) and not self._invalid_business_name(name):
            return name
        normalized = re.sub(r"^(?:[^:]+:)", "", name)
        normalized = re.sub(r"(?:Member|Segment)$", "", normalized, flags=re.IGNORECASE)
        normalized = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", normalized)
        normalized = re.sub(r"[^A-Za-z0-9]+", " ", normalized).upper().strip()
        if not normalized:
            return ""
        tokens = set(normalized.split())
        if tokens and tokens.issubset(self.broad_business_words):
            return ""
        matches = []
        for chinese, keywords in self.business_keywords:
            if chinese == "银行" and "CONSUMER BANKING" in normalized:
                continue
            if any(keyword in normalized for keyword in keywords):
                matches.append(chinese)
        unique_matches = set(matches)
        return matches[0] if len(unique_matches) == 1 else ""
    def _invalid_business_name(self, value: str) -> bool:
        upper = value.upper()
        return not value or any(
            word in upper
            for word in ("TOTAL", "OTHER", "ELIMINATION", "UNALLOCATED", "CORPORATE", "RECONCILIATION")
        )
    def _annual_span(self, start: str, end: str) -> bool:
        try:
            return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 >= self.minimum_annual_days
        except ValueError:
            return False
    def _metrics_for_stock(self, code: str, cik: str, years: int) -> list[dict]:
        facts = _json_url(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json").get("facts", {})
        rows = []
        for report_period in self._candidate_report_periods(facts)[:years]:
            report = self._select_report(facts, report_period)
            if report is None:
                continue
            accession, report_form = report
            currency = self._report_currency(facts, report_period, accession)
            revenue = self._report_fact(facts, report_period, accession, currency, "revenue", annual=True)
            profit = self._report_fact(facts, report_period, accession, currency, "profit", annual=True)
            cashflow = self._report_fact(facts, report_period, accession, currency, "cashflow", annual=True)
            diluted = self._report_fact(facts, report_period, accession, "shares", "diluted_shares", annual=True)
            basic = self._report_fact(facts, report_period, accession, "shares", "basic_shares", annual=True)
            total_shares = diluted if diluted is not None else basic
            period_end_shares = self._report_fact(facts, report_period, accession, "shares", "period_end_shares")
            assets = self._report_fact(facts, report_period, accession, currency, "assets")
            liabilities = self._report_fact(facts, report_period, accession, currency, "liabilities")
            equity = self._report_fact(facts, report_period, accession, currency, "equity")
            gross = self._report_fact(facts, report_period, accession, currency, "gross", annual=True)
            cost = self._report_fact(facts, report_period, accession, currency, "cost", annual=True)
            receivable = self._report_fact(facts, report_period, accession, currency, "receivable")
            if liabilities is None and assets is not None and equity is not None:
                liabilities = float(assets) - float(equity)
            if gross is None and revenue is not None and cost is not None:
                gross = float(revenue) - float(cost)
            row = {
                "code": code,
                "report_period": report_period,
                "roe": None,
                "roa": None,
                "gross_margin": None,
                "net_margin": None,
                "revenue_yoy": None,
                "net_profit_yoy": None,
                "debt_asset_ratio": None,
                "receivable_days": None,
                "dividend_yield": None,
                "total_revenue": revenue,
                "net_profit": profit,
                "operating_cash_flow": cashflow,
                "cashflow_net_profit_ratio": self._ratio(cashflow, profit, 1),
                "total_shares": total_shares,
                "period_end_shares": period_end_shares,
                "eps": self._ratio(profit, total_shares, 1),
                "bvps": self._ratio(equity, period_end_shares, 1),
                "report_accession": accession,
                "report_form": report_form,
                "report_currency": currency,
                "_assets": assets,
                "_equity": equity,
            }
            row["gross_margin"] = self._ratio(gross, revenue, 100)
            row["net_margin"] = self._ratio(profit, revenue, 100)
            row["debt_asset_ratio"] = self._ratio(liabilities, assets, 100)
            row["receivable_days"] = self._ratio(receivable, revenue, 365)
            row["_statements"] = self._statement_rows(
                code,
                report_period,
                {
                    "利润表": {"营业收入": revenue, "净利润": profit, "营业成本": cost, "毛利润": gross},
                    "资产负债表": {"资产总额": assets, "负债总额": liabilities, "股东权益": equity, "应收账款": receivable},
                    "现金流量表": {"经营活动现金流量净额": cashflow},
                },
            )
            rows.append(row)
        rows.sort(key=lambda row: row["report_period"], reverse=True)
        for index, row in enumerate(rows):
            previous = rows[index + 1] if index + 1 < len(rows) else None
            if previous and row["report_currency"] and row["report_currency"] == previous["report_currency"]:
                row["roe"] = self._ratio(row["net_profit"], self._average(row["_equity"], previous["_equity"]), 100)
                row["roa"] = self._ratio(row["net_profit"], self._average(row["_assets"], previous["_assets"]), 100)
                row["revenue_yoy"] = self._yoy(row["total_revenue"], previous["total_revenue"])
                row["net_profit_yoy"] = self._yoy(row["net_profit"], previous["net_profit"])
            row.pop("_assets", None)
            row.pop("_equity", None)
        return rows
    def _statement_rows(self, code: str, report_period: str, statements: dict[str, dict[str, float | None]]) -> list[dict]:
        return [
            {
                "code": code,
                "report_period": report_period,
                "statement_type": statement_type,
                "field_name": field_name,
                "field_value": value,
            }
            for statement_type, fields in statements.items()
            for field_name, value in fields.items()
            if value is not None
        ]
    def _company_profile(self, cik: str) -> str | None:
        try:
            data = _json_url(f"https://data.sec.gov/submissions/CIK{cik}.json")
        except Exception:
            return None
        return _text(data.get("sicDescription"))
    def _core_specs(self) -> dict[str, list[tuple[str, list[str]]]]:
        return {
            "revenue": [("us-gaap", self.revenue_tags), ("ifrs-full", ["Revenue"])],
            "profit": [("us-gaap", ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLossFromContinuingOperations"]), ("ifrs-full", ["ProfitLoss"])],
            "cashflow": [("us-gaap", ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]), ("ifrs-full", ["CashFlowsFromUsedInOperatingActivities"])],
            "diluted_shares": [("us-gaap", ["WeightedAverageNumberOfDilutedSharesOutstanding"]), ("ifrs-full", ["DilutedWeightedAverageShares"])],
            "basic_shares": [("us-gaap", ["WeightedAverageNumberOfSharesOutstandingBasic"]), ("ifrs-full", ["WeightedAverageNumberOfSharesOutstanding"])],
            "period_end_shares": [("us-gaap", ["CommonStockSharesOutstanding"]), ("ifrs-full", ["NumberOfSharesOutstanding"])],
            "assets": [("us-gaap", ["Assets"]), ("ifrs-full", ["Assets"])],
            "liabilities": [("us-gaap", ["Liabilities"]), ("ifrs-full", ["Liabilities"])],
            "equity": [("us-gaap", ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]), ("ifrs-full", ["Equity"])],
            "gross": [("us-gaap", ["GrossProfit"]), ("ifrs-full", ["GrossProfit"])],
            "cost": [("us-gaap", ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"]), ("ifrs-full", ["CostOfSales"])],
            "receivable": [("us-gaap", ["AccountsReceivableNetCurrent", "AccountsReceivableNet", "ReceivablesNetCurrent"]), ("ifrs-full", ["TradeAndOtherCurrentReceivables"])],
        }
    def _candidate_report_periods(self, facts: dict) -> list[str]:
        periods: dict[int, str] = {}
        for key in ("revenue", "profit", "cashflow", "diluted_shares", "basic_shares", "gross", "cost"):
            for _, _, _, item in self._iter_spec_items(facts, key):
                if item.get("segment") or _num(item.get("val")) is None or self._annual_fact_year(item, True) is None or not self._filing_key(item):
                    continue
                end = _date_text(item.get("end"))
                if end:
                    periods[int(end[:4])] = max(periods.get(int(end[:4]), ""), end)
        return sorted(periods.values(), reverse=True)
    def _select_report(self, facts: dict, report_period: str) -> tuple[str, str] | None:
        scores: dict[str, set[str]] = {}
        latest_filed: dict[str, str] = {}
        forms: dict[str, str] = {}
        annual_keys = {"revenue", "profit", "cashflow", "diluted_shares", "basic_shares", "gross", "cost"}
        for key in self._core_specs():
            for taxonomy, tag, _, item in self._iter_spec_items(facts, key):
                accession = self._filing_key(item)
                if not accession or item.get("segment") or _num(item.get("val")) is None or _date_text(item.get("end")) != report_period:
                    continue
                if self._annual_fact_year(item, key in annual_keys) is None:
                    continue
                scores.setdefault(accession, set()).add(f"{taxonomy}:{tag}")
                latest_filed[accession] = max(latest_filed.get(accession, ""), _text(item.get("filed")))
                forms[accession] = _text(item.get("form"))
        if not scores:
            return None
        accession = max(scores, key=lambda value: (len(scores[value]), latest_filed[value], value))
        return accession, forms[accession]
    def _report_currency(self, facts: dict, report_period: str, accession: str) -> str | None:
        counts: Counter[str] = Counter()
        amount_keys = ("revenue", "profit", "cashflow", "assets", "liabilities", "equity", "gross", "cost", "receivable")
        annual_keys = {"revenue", "profit", "cashflow", "gross", "cost"}
        for key in amount_keys:
            for _, _, unit, item in self._iter_spec_items(facts, key):
                if unit in {"shares", "pure"} or item.get("segment") or _num(item.get("val")) is None or _date_text(item.get("end")) != report_period:
                    continue
                if self._filing_key(item) == accession and self._annual_fact_year(item, key in annual_keys) is not None:
                    counts[unit] += 1
        if not counts:
            return None
        highest = max(counts.values())
        winners = [unit for unit, count in counts.items() if count == highest]
        return winners[0] if len(winners) == 1 else None
    def _report_fact(
        self,
        facts: dict,
        report_period: str,
        accession: str,
        unit: str | None,
        key: str,
        annual: bool = False,
    ) -> float | None:
        if not unit:
            return None
        values = []
        for _, _, item_unit, item in self._iter_spec_items(facts, key):
            if (
                item_unit == unit
                and not item.get("segment")
                and _date_text(item.get("end")) == report_period
                and self._filing_key(item) == accession
                and self._annual_fact_year(item, annual) is not None
            ):
                value = _num(item.get("val"))
                if value is not None and (key != "period_end_shares" or value > 0):
                    values.append(item)
        if not values:
            return None
        values.sort(key=lambda item: (_text(item.get("filed")), self._filing_key(item)), reverse=True)
        return _num(values[0].get("val"))
    def _iter_spec_items(self, facts: dict, key: str):
        for taxonomy, tags in self._core_specs()[key]:
            for tag in tags:
                for unit, items in facts.get(taxonomy, {}).get(tag, {}).get("units", {}).items():
                    for item in items:
                        yield taxonomy, tag, unit, item
    def _filing_key(self, item: dict) -> str:
        return _text(item.get("accn"))
    def _annual_fact_year(self, item: dict, require_annual_duration: bool = False) -> int | None:
        form = str(item.get("form", ""))
        if form not in self.annual_forms:
            return None
        if item.get("fp") not in (None, "", "FY"):
            return None
        end = _date_text(item.get("end"))
        if len(end) < 4:
            return None
        if require_annual_duration:
            start = _date_text(item.get("start"))
            if not start:
                return None
            try:
                if (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 < self.minimum_annual_days:
                    return None
            except ValueError:
                return None
        try:
            return int(end[:4])
        except Exception:
            return None
    def _ratio(self, numerator: Any, denominator: Any, multiplier: float) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        return float(numerator) / float(denominator) * multiplier
    def _average(self, current: Any, previous: Any) -> float | None:
        if current is None or previous is None:
            return None
        return (float(current) + float(previous)) / 2
    def _yoy(self, current: Any, previous: Any) -> float | None:
        if current is None or previous in (None, 0):
            return None
        return (float(current) - float(previous)) / abs(float(previous)) * 100
    def fetch_valuations(self, stocks: list[dict] | None = None) -> list[dict]:
        stocks = stocks or self._stocks_cache or self.fetch_stocks()
        out = []
        chunks = [stocks[index:index + 80] for index in range(0, len(stocks), 80)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(self._valuations_for_stocks, chunk): chunk for chunk in chunks}
            for future in as_completed(futures):
                chunk = futures[future]
                try:
                    out.extend(future.result())
                except Exception as exc:
                    out.extend(
                        {
                            "code": stock["code"],
                            "valuation_status": "failed",
                            "reason": str(exc) or "Yahoo 当前报价请求失败",
                        }
                        for stock in chunk
                    )
        return out
    def _valuation_for_stock(self, stock: dict) -> dict:
        return self._valuations_for_stocks([stock])[0]
    def _valuations_for_stocks(self, stocks: list[dict]) -> list[dict]:
        symbols = ",".join(quote(stock["code"]) for stock in stocks)
        url = self.yahoo_quote_url.format(symbols)
        data = self._yahoo_quote_json(url)
        results = data.get("quoteResponse", {}).get("result", [])
        by_code: dict[str, list[dict]] = {}
        for row in results:
            by_code.setdefault(_text(row.get("symbol")).upper(), []).append(row)
        return [self._valuation_from_quote(stock, by_code.get(_text(stock["code"]).upper(), [])) for stock in stocks]
    def _yahoo_quote_json(self, url: str) -> dict:
        for attempt in range(3):
            try:
                if self._yahoo_opener is not None and self._yahoo_crumb:
                    return self._authenticated_yahoo_json(url)
                try:
                    return _json_url(url)
                except HTTPError as exc:
                    if exc.code != 401:
                        raise
                    return self._authenticated_yahoo_json(url)
            except HTTPError as exc:
                if exc.code == 401:
                    with self._yahoo_auth_lock:
                        self._yahoo_opener = None
                        self._yahoo_crumb = ""
                if attempt == 2:
                    raise
            except Exception:
                if attempt == 2:
                    raise
            time.sleep(2 * (attempt + 1))
        return {}
    def _authenticated_yahoo_json(self, url: str) -> dict:
        with self._yahoo_auth_lock:
            if self._yahoo_opener is None or not self._yahoo_crumb:
                context = ssl.create_default_context()
                try:
                    import certifi
                    context = ssl.create_default_context(cafile=certifi.where())
                except ImportError:
                    pass
                opener = build_opener(HTTPCookieProcessor(CookieJar()), HTTPSHandler(context=context))
                headers = {"User-Agent": "Mozilla/5.0"}
                try:
                    opener.open(Request("https://fc.yahoo.com", headers=headers), timeout=20)
                except HTTPError:
                    pass
                crumb = opener.open(
                    Request("https://query1.finance.yahoo.com/v1/test/getcrumb", headers=headers),
                    timeout=20,
                ).read().decode("utf-8").strip()
                if not crumb:
                    raise RuntimeError("Yahoo crumb 缺失")
                self._yahoo_opener = opener
                self._yahoo_crumb = crumb
            separator = "&" if "?" in url else "?"
            request = Request(
                f"{url}{separator}crumb={quote(self._yahoo_crumb)}",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with self._yahoo_opener.open(request, timeout=20) as response:
                return json.loads(response.read().decode("utf-8"))
    def _valuation_from_quote(self, stock: dict, matches: list[dict]) -> dict:
        if len(matches) != 1:
            return {"code": stock["code"], "valuation_status": "failed", "reason": "Yahoo 当前报价代码不唯一或不匹配"}
        row = matches[0]
        exchange = _text(row.get("fullExchangeName") or row.get("exchange")).upper()
        if exchange not in self.exchange_aliases.get(_text(stock.get("market")).upper(), set()):
            return {"code": stock["code"], "valuation_status": "failed", "reason": "Yahoo 当前报价交易所不匹配"}
        if _text(row.get("currency")).upper() != "USD":
            return {"code": stock["code"], "valuation_status": "failed", "reason": "Yahoo 当前报价币种不是 USD"}
        latest_price = _num(row.get("regularMarketPrice"))
        if latest_price is None or latest_price <= 0:
            return {"code": stock["code"], "valuation_status": "failed", "reason": "Yahoo 当前价格缺失或无效"}
        market_value = _num(row.get("marketCap"))
        trade_time = row.get("regularMarketTime")
        trade_date = self._ny_date(trade_time) if trade_time else ""
        if not trade_date:
            return {"code": stock["code"], "valuation_status": "failed", "reason": "Yahoo 当前交易时间缺失"}
        return {
            "code": stock["code"],
            "trade_date": trade_date,
            "total_market_value": market_value if market_value and market_value > 0 else None,
            "float_market_value": None,
            "pe": None,
            "pb": None,
            "ps": None,
            "dividend_yield": None,
            "latest_price": latest_price,
            "valuation_status": "resolved" if market_value and market_value > 0 else "price_only",
            "reason": "" if market_value and market_value > 0 else "Yahoo 当前 marketCap 缺失或无效",
        }
    def fetch_daily_bars(self, code: str, start_date: str, end_date: str) -> list[dict]:
        data = self._yahoo_chart(code, "3y")
        result, error = self._validated_chart_result(code, data, require_usd=True)
        if error:
            raise RuntimeError(error)
        timestamps = result.get("timestamp") or []
        quote_data = (result.get("indicators", {}).get("quote") or [{}])[0]
        out = []
        for idx, ts in enumerate(timestamps):
            day = self._ny_date(ts)
            digits = day.replace("-", "")
            if digits < start_date or digits > end_date:
                continue
            close = self._at(quote_data, "close", idx)
            if close is None:
                continue
            out.append(
                {
                    "code": code,
                    "trade_date": day,
                    "open": self._at(quote_data, "open", idx) or close,
                    "close": close,
                    "high": self._at(quote_data, "high", idx) or close,
                    "low": self._at(quote_data, "low", idx) or close,
                    "volume": self._at(quote_data, "volume", idx) or 0,
                    "amount": 0,
                }
            )
        return out
    def fetch_current_price_point(self, stock: dict, report_period: str = "") -> dict:
        code = _text(stock.get("code")).upper()
        start = date.today() - timedelta(days=35)
        if report_period:
            start = date.fromisoformat(report_period) - timedelta(days=14)
        data = self._yahoo_chart_between(code, start, date.today() + timedelta(days=1))
        result, error = self._validated_chart_result(code, data, require_usd=True, stock=stock)
        if error:
            raise RuntimeError(error)
        closes = self._closes(data)
        if not closes:
            return {"code": code, "valuation_status": "failed", "reason": "Yahoo最新收盘价缺失"}
        trade_date, price = max(closes)
        factor = self._split_factor_after(self._splits(data), report_period) if report_period else 1.0
        return {
            "code": code,
            "trade_date": trade_date,
            "latest_price": price,
            "split_factor": factor,
            "valuation_status": "price_only",
            "reason": "",
        }
    def fetch_current_split_factor(self, stock: dict, report_period: str, trade_date: str) -> dict:
        code = _text(stock.get("code")).upper()
        start = date.fromisoformat(report_period) - timedelta(days=14)
        end = date.fromisoformat(trade_date) + timedelta(days=1)
        data = self._yahoo_chart_between(code, start, end)
        _, error = self._validated_chart_result(code, data, require_usd=True, stock=stock)
        if error:
            raise RuntimeError(error)
        return {
            "code": code,
            "trade_date": trade_date,
            "split_factor": self._split_factor_after(self._splits(data), report_period),
        }
    def fetch_dividends(self, code: str) -> list[dict]:
        data = self._yahoo_chart(code, "10y")
        result, error = self._validated_chart_result(code, data, require_usd=True)
        if error:
            raise RuntimeError(error)
        events = result.get("events", {}).get("dividends", {})
        out = []
        accepted: list[tuple[str, float]] = []
        for item in sorted(events.values(), key=lambda value: int(value.get("date") or 0)):
            day = self._ny_date(item.get("date", 0))
            amount = _num(item.get("amount"))
            duplicate = bool(day) and amount is not None and any(
                abs(float(amount) - old_amount) < 1e-12
                and abs((date.fromisoformat(day) - date.fromisoformat(old_day)).days) <= 7
                for old_day, old_amount in accepted
            )
            if day and amount is not None and amount > 0 and not self._excluded_dividend_type(item) and not duplicate:
                out.append(
                    {
                        "code": code,
                        "announcement_date": day,
                        "plan": str(amount),
                        "record_date": "",
                        "ex_date": day,
                        "dividend_yield": None,
                    }
                )
                accepted.append((day, float(amount)))
        return out
    def fetch_annual_dividend_yields(self, code: str, years: int = 10) -> list[dict]:
        target_years = _recent_completed_years(years)
        start = date(target_years[-1], 1, 1)
        end = date(date.today().year, 1, 1)
        data = self._yahoo_chart_between(code, start, end)
        _, error = self._validated_chart_result(code, data, require_usd=True)
        if error:
            raise RuntimeError(error)
        return self._annual_dividend_yields(code, data, target_years)
    def fetch_annual_valuations(self, code: str, metrics: list[dict]) -> list[dict]:
        out = []
        periods = [_date_text(metric.get("report_period")) for metric in metrics]
        periods = [period for period in periods if period]
        if not periods:
            return out
        first = min(date.fromisoformat(period) for period in periods) - timedelta(days=14)
        last = date.today() + timedelta(days=1)
        data = self._yahoo_chart_between(code, first, last)
        _, error = self._validated_chart_result(code, data, require_usd=True)
        if error:
            raise RuntimeError(error)
        closes = self._closes(data)
        splits = self._splits(data)
        for metric in metrics[:10]:
            report_period = _date_text(metric.get("report_period"))
            if (
                not report_period
                or not metric.get("report_accession")
                or metric.get("report_form") not in self.annual_forms
            ):
                continue
            close_date, price = self._price_point_on_or_before(closes, report_period)
            if price in (None, 0):
                continue
            shares = metric.get("period_end_shares")
            profit = metric.get("net_profit")
            if shares is None:
                continue
            shares = float(shares) * self._split_factor_after(splits, report_period)
            market_value = float(price) * shares if float(price) > 0 and shares > 0 else None
            pe = None
            if market_value is not None and metric.get("report_currency") == "USD" and profit is not None and float(profit) > 0:
                pe = market_value / float(profit)
            out.append(
                {
                    "code": code,
                    "trade_date": close_date,
                    "total_market_value": market_value,
                    "float_market_value": None,
                    "pe": pe,
                    "pb": None,
                    "ps": None,
                    "dividend_yield": None,
                    "latest_price": price,
                }
            )
        return out
    def _yahoo_chart(self, code: str, period: str) -> dict:
        symbol = quote(code)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={period}&interval=1d&events=div%2Csplits"
        return _json_url(url)
    def _yahoo_chart_between(self, code: str, start: date, end: date) -> dict:
        symbol = quote(code)
        period1 = int(datetime.combine(start, datetime.min.time(), tzinfo=self.new_york).timestamp())
        period2 = int(datetime.combine(end, datetime.min.time(), tzinfo=self.new_york).timestamp())
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1={period1}&period2={period2}&interval=1d&events=div%2Csplits"
        return _json_url(url)
    def _annual_dividend_yields(self, code: str, data: dict, target_years: list[int]) -> list[dict]:
        result = data.get("chart", {}).get("result", [{}])[0]
        events = result.get("events", {}).get("dividends", {})
        timestamps = result.get("timestamp") or []
        quote_data = (result.get("indicators", {}).get("quote") or [{}])[0]
        closes = [
            (self._ny_date(ts), self._at(quote_data, "close", idx))
            for idx, ts in enumerate(timestamps)
            if self._at(quote_data, "close", idx) not in (None, 0)
        ]
        closes.sort()
        totals: dict[int, float] = {year: 0.0 for year in target_years}
        missing: dict[int, str] = {}
        accepted: list[tuple[str, float]] = []
        abnormal: dict[int, str] = {}
        for item in sorted(events.values(), key=lambda value: int(value.get("date") or 0)):
            ex_day = self._ny_date(item.get("date", 0))
            amount = _num(item.get("amount"))
            if not ex_day:
                continue
            year = int(ex_day[:4])
            if year not in totals or amount is None or amount <= 0:
                continue
            excluded_type = self._excluded_dividend_type(item)
            if excluded_type:
                abnormal[year] = f"分红事件类型为{excluded_type}，不得计入普通现金股息率"
                continue
            if any(abs(float(amount) - old_amount) < 1e-12 and abs((date.fromisoformat(ex_day) - date.fromisoformat(old_day)).days) <= 7 for old_day, old_amount in accepted):
                abnormal[year] = "相同金额分红事件在7日内重复，无法确认普通现金股息"
                continue
            price = self._price_before_day(closes, ex_day)
            if price in (None, 0):
                missing[year] = "缺少除息日前一可用交易日收盘价"
                continue
            totals[year] += float(amount) / float(price) * 100
            accepted.append((ex_day, float(amount)))
        out = []
        for year in target_years:
            if year in abnormal or totals[year] > 30:
                reason = abnormal.get(year) or f"年度股息率{totals[year]:.4f}%超过30%，无法确认均为普通现金股息"
                out.append(
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": None,
                        "status": "异常",
                        "missing_reason": reason,
                    }
                )
            elif year in missing:
                out.append(
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": None,
                        "status": "缺失",
                        "missing_reason": missing[year],
                    }
                )
            elif totals[year] > 0:
                out.append(
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": totals[year],
                        "status": "已计算",
                        "missing_reason": "",
                    }
                )
            else:
                out.append(
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": 0,
                        "status": "无现金分红",
                        "missing_reason": "",
                    }
                )
        return out
    def _excluded_dividend_type(self, item: dict) -> str:
        kind = _text(item.get("type") or item.get("eventType") or item.get("description")).upper()
        blocked = ("SPECIAL", "RETURN OF CAPITAL", "CAPITAL RETURN", "LIQUIDATION", "COMPENSATION")
        return kind if any(word in kind for word in blocked) else ""
    def _price_before_day(self, closes: list[tuple[str, float | None]], target_day: str) -> float | None:
        candidates = [float(close) for day, close in closes if day < target_day and close not in (None, 0)]
        return candidates[-1] if candidates else None
    def _splits(self, data: dict) -> list[tuple[str, float]]:
        events = data.get("chart", {}).get("result", [{}])[0].get("events", {}).get("splits", {})
        out = []
        for item in events.values():
            numerator = _num(item.get("numerator"))
            denominator = _num(item.get("denominator"))
            if numerator and denominator:
                out.append((self._ny_date(item.get("date", 0)), float(numerator) / float(denominator)))
        return sorted(out)
    def _split_factor_after(self, splits: list[tuple[str, float]], report_period: str) -> float:
        factor = 1.0
        for split_day, ratio in splits:
            if split_day > report_period:
                factor *= ratio
        return factor
    def _closes(self, data: dict) -> list[tuple[str, float | None]]:
        result = data.get("chart", {}).get("result", [{}])[0]
        timestamps = result.get("timestamp") or []
        quote_data = (result.get("indicators", {}).get("quote") or [{}])[0]
        return [
            (self._ny_date(timestamp), self._at(quote_data, "close", index))
            for index, timestamp in enumerate(timestamps)
            if self._at(quote_data, "close", index) not in (None, 0)
        ]
    def _price_point_on_or_before(self, closes: list[tuple[str, float | None]], report_period: str) -> tuple[str, float | None]:
        earliest = (date.fromisoformat(report_period) - timedelta(days=14)).isoformat()
        candidates = [(day, close) for day, close in closes if earliest <= day <= report_period and close not in (None, 0)]
        if not candidates:
            return "", None
        day, close = max(candidates)
        return day, float(close)
    def _at(self, data: dict, key: str, idx: int) -> float | None:
        values = data.get(key) or []
        if idx >= len(values):
            return None
        return _num(values[idx])
    def _ny_date(self, timestamp: Any) -> str:
        try:
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).astimezone(self.new_york).date().isoformat()
        except Exception:
            return ""
    def _validated_chart_result(
        self,
        code: str,
        data: dict,
        require_usd: bool = False,
        stock: dict | None = None,
    ) -> tuple[dict, str]:
        results = data.get("chart", {}).get("result") or []
        if len(results) != 1:
            return {}, "Yahoo 图表响应结果不唯一"
        result = results[0]
        meta = result.get("meta", {})
        if _text(meta.get("symbol")).upper() != _text(code).upper():
            return {}, "Yahoo 图表响应代码不匹配"
        if require_usd and _text(meta.get("currency")).upper() != "USD":
            return {}, "Yahoo 图表响应币种不是 USD"
        if stock is not None:
            exchange = _text(meta.get("exchangeName") or meta.get("fullExchangeName")).upper()
            if exchange not in self.exchange_aliases.get(_text(stock.get("market")).upper(), set()):
                return {}, "Yahoo 图表响应交易所不匹配"
        return result, ""
