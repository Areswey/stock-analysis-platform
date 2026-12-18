from __future__ import annotations

import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from http.client import IncompleteRead
from io import BytesIO
from threading import Lock
from urllib.parse import urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .source_common import (
    SourceResult,
    _available,
    _date_digits,
    _date_from_digits,
    _date_text,
    _eastmoney_symbol,
    _market,
    _market_code,
    _market_value_from_metric,
    _num,
    _percent,
    _pick,
    _plain_code,
    _recent_completed_years,
    _recent_report_dates,
    _records,
    _text,
)
class AkshareSource:
    name = "AKShare"
    def __init__(self) -> None:
        if not _available("akshare"):
            raise RuntimeError("未安装 AKShare")
        import akshare as ak
        self.ak = ak
        self._spot_cache: list[dict] | None = None
        self._bs = None
        self._bs_lock = Lock()
    def _spot(self) -> list[dict]:
        if self._spot_cache is None:
            try:
                self._spot_cache = _records(self.ak.stock_zh_a_spot_em())
            except Exception:
                self._spot_cache = []
        return self._spot_cache
    def fetch_stocks(self) -> list[dict]:
        groups = [
            ("沪市主板", _records(self.ak.stock_info_sh_name_code(symbol="主板A股"))),
            ("科创板", _records(self.ak.stock_info_sh_name_code(symbol="科创板"))),
            ("深市A股", _records(self.ak.stock_info_sz_name_code(symbol="A股列表"))),
            ("北交所", _records(self.ak.stock_info_bj_name_code())),
        ]
        missing = [name for name, rows in groups if not rows]
        if missing:
            raise RuntimeError(f"A股股票池不完整：{','.join(missing)}为空")
        rows = [row for _, group in groups for row in group]
        spot = {str(_pick(row, ["代码", "code"], "")): row for row in self._spot()}
        out = []
        for row in rows:
            code = _text(_pick(row, ["证券代码", "A股代码", "code", "代码"]))
            if not code:
                continue
            extra = spot.get(code, {})
            out.append(
                {
                    "code": code,
                    "name": _text(_pick(row, ["证券简称", "A股简称", "name", "名称"], _pick(extra, ["名称"], ""))),
                    "market": _market(code),
                    "status": "正常上市",
                    "industry": _text(_pick(row, ["所属行业"], _pick(extra, ["行业", "所属行业", "板块"], "待补充"))),
                    "main_business": _text(_pick(extra, ["主营业务"], "")),
                    "listed_date": _text(_pick(row, ["上市日期", "A股上市日期"], "")),
                }
            )
        return out
    def fetch_latest_financial_metrics(self, years: int = 10, stocks: list[dict] | None = None) -> list[dict]:
        out = []
        for report_date in _recent_report_dates(count=years, annual_only=True):
            out.extend(self._fetch_annual_metrics_for_date(report_date))
        return out
    def fetch_annual_report_scan(self, year: int) -> SourceResult:
        return self._annual_metrics_result(f"{int(year)}1231")
    def fetch_prospectus_supplements(self, stocks: list[dict]) -> list[dict]:
        out = []
        for stock in stocks:
            try:
                out.append(self._prospectus_supplement_for_stock(stock))
            except Exception as exc:
                out.append({"code": stock["code"], "prospectus_status": "failed", "reason": str(exc) or "A股招股说明书请求失败"})
        return out
    def _fetch_annual_metrics_for_date(self, report_date: str) -> list[dict]:
        return self._annual_metrics_result(report_date).rows
    def _annual_metrics_result(self, report_date: str) -> SourceResult:
        try:
            yjbb_rows = _records(self.ak.stock_yjbb_em(date=report_date))
        except Exception as exc:
            return SourceResult(False, [], str(exc))
        if not yjbb_rows:
            return SourceResult(True, [])
        try:
            zcfz_rows = _records(self.ak.stock_zcfz_em(date=report_date))
        except Exception:
            zcfz_rows = []
        try:
            lrb_rows = _records(self.ak.stock_lrb_em(date=report_date))
        except Exception:
            lrb_rows = []
        try:
            fhps_rows = _records(self.ak.stock_fhps_em(date=report_date))
        except Exception:
            fhps_rows = []
        zcfz_map = {
            _text(_pick(row, ["股票代码"])): row
            for row in zcfz_rows
            if _text(_pick(row, ["股票代码"]))
        }
        lrb_map = {
            _text(_pick(row, ["股票代码"])): row
            for row in lrb_rows
            if _text(_pick(row, ["股票代码"]))
        }
        fhps_map = {
            _text(_pick(row, ["代码"])): row
            for row in fhps_rows
            if _text(_pick(row, ["代码"]))
        }
        out = []
        period = _date_text(report_date)
        for row in yjbb_rows:
            code = _text(_pick(row, ["股票代码"]))
            if not code:
                continue
            zcfz = zcfz_map.get(code, {})
            lrb = lrb_map.get(code, {})
            fhps = fhps_map.get(code, {})
            revenue = _num(_pick(row, ["营业总收入-营业总收入"]))
            if revenue is None:
                revenue = _num(_pick(lrb, ["营业总收入"]))
            profit = _num(_pick(row, ["净利润-净利润"]))
            eps = _num(_pick(row, ["每股收益"]))
            cashflow_per_share = _num(_pick(row, ["每股经营现金流量"]))
            receivable = _num(_pick(zcfz, ["资产-应收账款"]))
            total_shares = _num(_pick(fhps, ["总股本"]))
            if total_shares is None and profit not in (None, 0) and eps not in (None, 0):
                total_shares = profit / eps
            operating_cash_flow = self._operating_cash_flow(cashflow_per_share, total_shares)
            cashflow_net_profit_ratio = self._cashflow_net_profit_ratio(
                operating_cash_flow, profit, cashflow_per_share, eps
            )
            net_margin = (profit / revenue * 100) if revenue not in (None, 0) and profit is not None else None
            receivable_days = (receivable / revenue * 365) if revenue not in (None, 0) and receivable is not None else None
            out.append(
                {
                    "code": code,
                    "report_period": period,
                    "roe": _num(_pick(row, ["净资产收益率"])),
                    "roa": None,
                    "gross_margin": self._gross_margin(row, lrb, revenue),
                    "net_margin": net_margin,
                    "revenue_yoy": _num(_pick(row, ["营业总收入-同比增长"])),
                    "net_profit_yoy": _num(_pick(row, ["净利润-同比增长"])),
                    "debt_asset_ratio": _num(_pick(zcfz, ["资产负债率"])),
                    "receivable_days": receivable_days,
                    "dividend_yield": None,
                    "total_revenue": revenue,
                    "net_profit": profit,
                    "operating_cash_flow": operating_cash_flow,
                    "cashflow_net_profit_ratio": cashflow_net_profit_ratio,
                    "total_shares": total_shares,
                    "eps": eps,
                    "bvps": _num(_pick(row, ["每股净资产"])),
                    "industry": _text(_pick(row, ["所处行业"], "")),
                }
            )
        return SourceResult(True, out)
    def _operating_cash_flow(self, cashflow_per_share: float | None, total_shares: float | None) -> float | None:
        if cashflow_per_share is None or total_shares is None:
            return None
        return float(cashflow_per_share) * float(total_shares)
    def _cashflow_net_profit_ratio(
        self,
        operating_cash_flow: float | None,
        profit: float | None,
        cashflow_per_share: float | None,
        eps: float | None,
    ) -> float | None:
        if operating_cash_flow is not None and profit not in (None, 0):
            return float(operating_cash_flow) / float(profit)
        if cashflow_per_share is not None and eps not in (None, 0):
            return float(cashflow_per_share) / float(eps)
        return None
    def _gross_margin(self, row: dict, lrb: dict, revenue: float | None) -> float | None:
        direct = _num(_pick(row, ["销售毛利率"]))
        if direct is not None:
            return direct
        cost = _num(_pick(lrb, ["营业总支出-营业支出"]))
        if cost is None:
            cost = _num(_pick(lrb, ["营业总支出-营业总支出"]))
        if revenue in (None, 0) or cost is None:
            return None
        return (float(revenue) - float(cost)) / float(revenue) * 100
    def fetch_main_businesses(self, stocks: list[dict]) -> list[dict]:
        items = [stock for stock in stocks if stock.get("code")]
        out = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = {pool.submit(self._main_business_for_stock, stock): stock for stock in items}
            for future in as_completed(futures):
                stock = futures[future]
                try:
                    out.append(future.result())
                except Exception as exc:
                    out.append(
                        {
                            "code": stock["code"],
                            "business_status": "failed",
                            "reason": str(exc) or "主营构成请求失败",
                        }
                    )
        return out
    def _main_business_for_stock(self, stock: dict) -> dict:
        code = stock["code"]
        target_period = _date_text(stock.get("target_report_period"))
        if not target_period:
            return {
                "code": code,
                "business_status": "failed",
                "reason": "缺少主营业务目标年报期",
            }
        if target_period > date.today().isoformat() or not target_period.endswith("-12-31"):
            return {
                "code": code,
                "business_status": "checked_empty",
                "main_business_checked_period": target_period,
                "reason": "目标期不是已结束年度年报",
            }
        rows = _records(self.ak.stock_zygc_em(symbol=_eastmoney_symbol(code)))
        if not rows:
            return {
                "code": code,
                "business_status": "checked_empty",
                "main_business_checked_period": target_period,
                "reason": "目标年报期未返回主营构成",
            }
        latest_rows = [row for row in rows if _date_text(_pick(row, ["报告日期"])) == target_period]
        for category in ("按产品分类", "按行业分类"):
            picked = self._pick_main_business_row(latest_rows, category)
            if picked.get("status") == "resolved":
                return {
                    "code": code,
                    "business_status": "resolved",
                    "main_business": picked["name"],
                    "main_business_report_period": target_period,
                    "main_business_checked_period": target_period,
                    "main_business_revenue": picked["revenue"],
                    "main_business_currency": "CNY",
                    "main_business_source": self.name,
                }
            if picked.get("status") == "conflict":
                return {
                    "code": code,
                    "business_status": "checked_empty",
                    "main_business_checked_period": target_period,
                    "reason": picked["reason"],
                }
        return {
            "code": code,
            "business_status": "checked_empty",
            "main_business_checked_period": target_period,
            "reason": "目标年报期无唯一最高的合格产品或行业收入",
        }
    def _prospectus_supplement_for_stock(self, stock: dict) -> dict:
        code = stock["code"]
        filing = self._a_prospectus_filing(code, stock.get("listed_date"))
        if not filing:
            return {"code": code, "prospectus_status": "checked_empty", "reason": "未找到招股说明书或上市公告书"}
        prospectus_date = filing.get("filing_date") or _date_text(stock.get("listed_date")) or date.today().isoformat()
        profile = self._a_profile(code)
        business = _text(_pick(profile, ["主营业务"]))
        if not business:
            business = self._clean_a_business(_text(stock.get("industry")))
        summary = self._a_ipo_summary(code)
        offering_price = _num(_pick(summary, ["发行价格", "发行价"]))
        share_evidence = self._a_post_ipo_share_evidence(code, stock.get("listed_date"))
        post_ipo_shares = share_evidence.get("shares")
        latest_price = None
        trade_date = date.today().isoformat()
        for row in self._spot():
            if _plain_code(_pick(row, ["代码"])) == code:
                latest_price = _num(_pick(row, ["最新价"]))
                break
        market_value = latest_price * post_ipo_shares if latest_price and post_ipo_shares else None
        basis_source = share_evidence.get("source", "")
        return {
            "code": code,
            "prospectus_status": "resolved" if business or market_value else "checked_empty",
            "reason": "" if business or market_value else "招股说明书未解析到可用补数字段",
            "prospectus_form": filing.get("form", "招股说明书"),
            "prospectus_accession": filing.get("accession", code),
            "prospectus_date": prospectus_date,
            "main_business": business,
            "main_business_report_period": prospectus_date,
            "main_business_checked_period": prospectus_date,
            "main_business_revenue": None,
            "main_business_currency": "",
            "main_business_source": f"CN/Prospectus/{code}" if business else "",
            "offering_price": offering_price,
            "post_ipo_shares": post_ipo_shares,
            "trade_date": trade_date,
            "latest_price": latest_price,
            "total_market_value": market_value,
            "float_market_value": None,
            "pe": None,
            "pb": None,
            "ps": None,
            "dividend_yield": None,
            "valuation_source": f"{basis_source}+AKShare" if market_value else "",
            "valuation_basis_shares": post_ipo_shares,
            "valuation_basis_date": _date_text(stock.get("listed_date")),
            "valuation_basis_source": basis_source,
            "financial_metrics": [],
        }
    def _a_post_ipo_share_evidence(self, code: str, listed_date: object) -> dict:
        listed = _date_text(listed_date)[:10]
        start, end = self._a_ipo_search_range(listed_date)
        for keyword, source_type in (("上市公告书", "Listing"), ("招股说明书", "Prospectus")):
            filings = []
            for row in self._a_official_disclosure_rows(code, keyword, start, end):
                title = re.sub(r"<[^>]+>", "", _text(_pick(row, ["公告标题"])))
                link = _text(_pick(row, ["公告链接"]))
                host = urlparse(link).hostname or ""
                accession = self._cninfo_announcement_id(link) if host.endswith("cninfo.com.cn") else ""
                filing_date = _date_text(_pick(row, ["公告时间"]))[:10]
                if keyword not in title or not accession or not filing_date:
                    continue
                filings.append({"accession": accession, "filing_date": filing_date})
            for filing in sorted(filings, key=lambda item: (item["filing_date"], item["accession"]), reverse=True):
                url = f"https://static.cninfo.com.cn/finalpage/{filing['filing_date']}/{filing['accession']}.PDF"
                raw = self._complete_pdf_bytes(url)
                shares = self._a_post_ipo_shares_from_text(self._pdf_text(raw))
                if shares is not None:
                    return {
                        "shares": shares,
                        "date": listed,
                        "source": f"CN/{source_type}/{filing['accession']}",
                    }
        return {}
    def _complete_pdf_bytes(self, url: str) -> bytes:
        payload = b""
        total = None
        context = ssl.create_default_context()
        try:
            import certifi
            context = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
        for attempt in range(6):
            headers = {"User-Agent": "StockDataPlatform/1.0 maintainer@users.noreply.local"}
            if payload:
                headers["Range"] = f"bytes={len(payload)}-"
            try:
                with urlopen(Request(url, headers=headers), timeout=30, context=context) as response:
                    status = getattr(response, "status", 200)
                    content_range = response.headers.get("Content-Range", "")
                    content_length = response.headers.get("Content-Length", "")
                    try:
                        part = response.read()
                        complete_read = True
                    except IncompleteRead as exc:
                        part = exc.partial
                        complete_read = False
                    if payload and status != 206:
                        payload = b""
                    payload += part
                    range_match = re.search(r"/(\d+)$", content_range)
                    if range_match:
                        total = int(range_match.group(1))
                    elif status == 200 and content_length.isdigit():
                        total = int(content_length)
                    if total is not None and len(payload) >= total:
                        return payload[:total]
                    if total is None and complete_read:
                        return payload
            except HTTPError as exc:
                if exc.code not in {403, 429} or attempt == 5:
                    raise
            except URLError:
                if attempt == 5:
                    raise
            time.sleep(2 * (attempt + 1))
        raise RuntimeError("官方 PDF 下载不完整")
    def _a_official_disclosure_rows(self, code: str, keyword: str, start: str, end: str) -> list[dict]:
        failures = []
        reliable_empty = False
        for category in ("首发", ""):
            try:
                rows = _records(
                    self.ak.stock_zh_a_disclosure_report_cninfo(
                        symbol=code,
                        market="沪深京",
                        keyword=keyword,
                        category=category,
                        start_date=start,
                        end_date=end,
                    )
                )
            except KeyError:
                reliable_empty = True
                continue
            except Exception as exc:
                failures.append(exc)
                continue
            if rows:
                return rows
            reliable_empty = True
        if failures and not reliable_empty:
            raise RuntimeError(f"官方公告查询失败：{failures[-1]}") from failures[-1]
        return []
    def _pdf_text(self, raw: bytes) -> str:
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(raw)).pages)
    def _a_post_ipo_shares_from_text(self, text: str) -> int | None:
        normalized = text.replace("，", ",")
        pattern = re.compile(
            r"(?:本次)?发行后(?:公司)?总股本\s*(?:为|：|:)?\s*"
            r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(亿股|万股|股)"
        )
        values = set()
        factors = {"股": Decimal(1), "万股": Decimal(10_000), "亿股": Decimal(100_000_000)}
        for number, unit in pattern.findall(normalized):
            try:
                value = Decimal(number.replace(",", "")) * factors[unit]
            except InvalidOperation:
                continue
            if value <= 0 or value != value.to_integral_value():
                continue
            values.add(int(value))
        return values.pop() if len(values) == 1 else None
    def _a_ipo_search_range(self, listed_date: object) -> tuple[str, str]:
        try:
            listed = date.fromisoformat(_date_text(listed_date)[:10])
        except ValueError:
            listed = date.today()
        return (listed - timedelta(days=365)).strftime("%Y%m%d"), min(date.today(), listed + timedelta(days=10)).strftime("%Y%m%d")
    def _a_prospectus_filing(self, code: str, listed_date: object = "") -> dict:
        start, end = self._a_ipo_search_range(listed_date)
        for keyword in ("招股说明书", "上市公告书"):
            rows = self._a_disclosure_rows(code, keyword, start, end)
            candidates = []
            for row in rows:
                title = re.sub(r"<[^>]+>", "", _text(_pick(row, ["公告标题"])))
                if keyword not in title:
                    continue
                candidates.append(
                    {
                        "form": keyword,
                        "filing_date": _date_text(_pick(row, ["公告时间"])),
                        "accession": self._cninfo_announcement_id(_text(_pick(row, ["公告链接"]))),
                        "title": title,
                    }
                )
            if candidates:
                return max(candidates, key=lambda item: (item["filing_date"], item["accession"]))
        return {}
    def _a_disclosure_rows(self, code: str, keyword: str, start: str, end: str) -> list[dict]:
        for category in ("首发", ""):
            try:
                rows = _records(
                    self.ak.stock_zh_a_disclosure_report_cninfo(
                        symbol=code,
                        market="沪深京",
                        keyword=keyword,
                        category=category,
                        start_date=start,
                        end_date=end,
                    )
                )
            except Exception:
                rows = []
            if rows:
                return rows
        return []
    def _cninfo_announcement_id(self, url: str) -> str:
        match = re.search(r"announcementId=([0-9]+)", url)
        return match.group(1) if match else ""
    def _a_profile(self, code: str) -> dict:
        try:
            rows = _records(self.ak.stock_profile_cninfo(symbol=code))
        except Exception:
            rows = []
        return rows[0] if rows else {}
    def _a_ipo_summary(self, code: str) -> dict:
        try:
            rows = _records(self.ak.stock_ipo_summary_cninfo(symbol=code))
        except Exception:
            rows = []
        return rows[0] if rows else {}
    def _clean_a_business(self, value: str) -> str:
        text = _text(value)
        if not text or text == "待补充":
            return ""
        return re.sub(r"^[A-Z]\s+", "", text)
    def _pick_main_business_row(self, rows: list[dict], category: str) -> dict:
        candidates: set[tuple[str, float]] = set()
        for row in rows:
            if _text(_pick(row, ["分类类型"])) != category:
                continue
            name = _text(_pick(row, ["主营构成"]))
            if not name:
                continue
            if any(word in name for word in ["合计", "补充", "其他"]):
                continue
            revenue = _num(_pick(row, ["主营收入"]))
            if revenue is None or revenue <= 0:
                continue
            candidates.add((name, float(revenue)))
        if not candidates:
            return {"status": "empty"}
        by_name: dict[str, set[float]] = {}
        for name, revenue in candidates:
            by_name.setdefault(name, set()).add(revenue)
        if any(len(values) > 1 for values in by_name.values()):
            return {"status": "conflict", "reason": f"{category}存在同名不同收入冲突"}
        highest = max(revenue for _, revenue in candidates)
        winners = sorted(name for name, revenue in candidates if revenue == highest)
        if len(winners) != 1:
            return {"status": "conflict", "reason": f"{category}最高收入并列，无法唯一确认"}
        return {"status": "resolved", "name": winners[0], "revenue": highest}
    def fetch_daily_bars(self, code: str, start_date: str, end_date: str) -> list[dict]:
        rows = _records(self.ak.stock_zh_a_hist(symbol=code, period="daily", start_date=start_date, end_date=end_date, adjust=""))
        out = []
        for row in rows:
            day = _text(_pick(row, ["日期", "date"]))
            if not day:
                continue
            out.append(
                {
                    "code": code,
                    "trade_date": day,
                    "open": _num(_pick(row, ["开盘", "open"])) or 0,
                    "close": _num(_pick(row, ["收盘", "close"])) or 0,
                    "high": _num(_pick(row, ["最高", "high"])) or 0,
                    "low": _num(_pick(row, ["最低", "low"])) or 0,
                    "volume": _num(_pick(row, ["成交量", "volume"])) or 0,
                    "amount": _num(_pick(row, ["成交额", "amount"])) or 0,
                }
            )
        return out
    def fetch_financial_metrics(self, code: str) -> list[dict]:
        rows = []
        try:
            rows = _records(self.ak.stock_financial_analysis_indicator_em(symbol=_market_code(code)))
        except Exception:
            rows = []
        if not rows:
            rows = _records(self.ak.stock_financial_analysis_indicator(symbol=code))
        out = []
        for row in rows[:12]:
            period = _date_text(_pick(row, ["日期", "报告期", "report_period"]))
            if not period:
                continue
            eps = _num(_pick(row, ["每股收益", "基本每股收益"]))
            cashflow_per_share = _num(_pick(row, ["每股经营现金流量", "每股经营现金流"]))
            out.append(
                {
                    "code": code,
                    "report_period": period,
                    "roe": _num(_pick(row, ["净资产收益率", "净资产收益率(%)", "ROE"])),
                    "roa": _num(_pick(row, ["总资产报酬率", "总资产报酬率(%)", "总资产净利率(%)", "ROA"])),
                    "gross_margin": _num(_pick(row, ["销售毛利率", "销售毛利率(%)", "毛利率"])),
                    "net_margin": _num(_pick(row, ["销售净利率", "销售净利率(%)", "净利率"])),
                    "revenue_yoy": _num(_pick(row, ["营业收入同比增长率", "主营业务收入增长率(%)", "营收同比"])),
                    "net_profit_yoy": _num(_pick(row, ["净利润同比增长率", "净利润增长率(%)", "净利润同比"])),
                    "debt_asset_ratio": _num(_pick(row, ["资产负债率", "资产负债率(%)"])),
                    "receivable_days": None,
                    "dividend_yield": None,
                    "total_revenue": None,
                    "net_profit": None,
                    "operating_cash_flow": None,
                    "cashflow_net_profit_ratio": self._cashflow_net_profit_ratio(None, None, cashflow_per_share, eps),
                    "total_shares": None,
                    "eps": eps,
                    "bvps": _num(_pick(row, ["每股净资产"])),
                }
            )
        return out
    def fetch_valuations(self) -> list[dict]:
        today = date.today().isoformat()
        out = []
        spot_rows = self._spot()
        if not spot_rows:
            try:
                spot_rows = _records(self.ak.stock_zh_a_spot())
            except Exception:
                spot_rows = []
        for row in spot_rows:
            code = _text(_pick(row, ["代码"]))
            code = _plain_code(code)
            if not code:
                continue
            latest_price = _num(_pick(row, ["最新价", "最新价"]))
            out.append(
                {
                    "code": code,
                    "trade_date": today,
                    "total_market_value": _num(_pick(row, ["总市值"])),
                    "float_market_value": _num(_pick(row, ["流通市值"])),
                    "pe": _num(_pick(row, ["市盈率-动态", "市盈率"])),
                    "pb": _num(_pick(row, ["市净率"])),
                    "ps": _num(_pick(row, ["市销率"])),
                    "dividend_yield": None,
                    "latest_price": latest_price,
                }
            )
        return out
    def fetch_annual_dividend_yields(self, code: str, years: int = 10) -> list[dict]:
        func = getattr(self.ak, "stock_fhps_detail_em", None)
        if not func:
            raise RuntimeError("AKShare 缺少年度分红接口")
        raw_rows = _records(func(symbol=code))
        target_years = _recent_completed_years(years)
        if not raw_rows:
            return [
                {
                    "code": code,
                    "dividend_year": year,
                    "dividend_yield": 0,
                    "status": "无现金分红",
                    "missing_reason": "",
                }
                for year in target_years
            ]
        today = date.today()
        today_digits = today.strftime("%Y%m%d")
        totals: dict[int, float] = {year: 0.0 for year in target_years}
        pending: dict[int, str] = {}
        missing: dict[int, str] = {}
        for row in raw_rows:
            if self._is_cancelled_dividend_plan(row):
                continue
            cash_dividend = _num(_pick(row, ["现金分红-现金分红比例", "每10股派息", "每10股派息(元)", "派息比例"]))
            if cash_dividend is None or cash_dividend <= 0:
                continue
            report_digits = _date_digits(_pick(row, ["报告期", "报告日期"]))
            if not report_digits:
                fallback_year = self._dividend_fallback_year(row)
                if fallback_year in totals:
                    missing[fallback_year] = "缺少报告期"
                continue
            year = int(report_digits[:4])
            if year not in totals:
                continue
            source_yield = _percent(_pick(row, ["现金分红-股息率", "股息率"]))
            if source_yield is None or source_yield <= 0:
                missing[year] = "缺少现金分红-股息率"
                continue
            totals[year] += float(source_yield)
            progress = _text(_pick(row, ["方案进度"]))
            if not progress:
                pending.setdefault(year, "缺少方案进度")
                continue
            if "实施" not in progress or any(word in progress for word in ("未实施", "尚未实施")):
                pending.setdefault(year, "现金分红尚未实施")
                continue
            ex_date = _date_digits(_pick(row, ["除权除息日", "除权日"]))
            if not ex_date:
                pending.setdefault(year, "缺少除权除息日")
                continue
            if ex_date > today_digits:
                pending.setdefault(year, "除权除息日未完成")
                continue
        out = []
        for year in target_years:
            if year in missing:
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
                status = "待实施" if year in pending else "已实施"
                out.append(
                    {
                        "code": code,
                        "dividend_year": year,
                        "dividend_yield": totals[year],
                        "status": status,
                        "missing_reason": pending.get(year, ""),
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
    def _is_cancelled_dividend_plan(self, row: dict) -> bool:
        text = " ".join(_text(value) for value in row.values())
        return any(word in text for word in ("取消", "终止", "不分配", "不派发", "不实施"))
    def fetch_annual_valuations(self, code: str, metrics: list[dict]) -> list[dict]:
        out = []
        targets = []
        for metric in metrics[:10]:
            report_period = _date_text(metric.get("report_period"))
            digits = _date_digits(report_period)
            target = _date_from_digits(digits)
            if not target:
                continue
            targets.append((metric, report_period, digits, target))
        close_rows = []
        if targets:
            start = min(target for _, _, _, target in targets) - timedelta(days=14)
            end = max(target for _, _, _, target in targets)
            close_rows = self._fetch_close_series(code, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
        for metric, report_period, digits, _ in targets:
            close_date, price = self._last_close_on_or_before(close_rows, digits)
            if price is None:
                close_date, price = self._fetch_close_on_or_before(code, digits)
            if price in (None, 0):
                continue
            shares = metric.get("total_shares")
            profit = metric.get("net_profit")
            if shares is None and profit not in (None, 0) and metric.get("eps") not in (None, 0):
                shares = float(profit) / float(metric["eps"])
            market_value, pe = _market_value_from_metric(price, shares, profit)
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
    def _fetch_close_series(self, code: str, start_date: str, end_date: str) -> list[tuple[str, float]]:
        for _ in range(3):
            try:
                rows = _records(
                    self.ak.stock_zh_a_hist(
                        symbol=code,
                        period="daily",
                        start_date=start_date,
                        end_date=end_date,
                        adjust="",
                    )
                )
                candidates = []
                for row in rows:
                    day = _date_digits(_pick(row, ["日期", "date"]))
                    close = _num(_pick(row, ["收盘", "close"]))
                    if day and close not in (None, 0):
                        candidates.append((day, float(close)))
                if candidates:
                    candidates.sort()
                    return candidates
            except Exception:
                pass
            time.sleep(0.1)
        return self._fetch_baostock_close_series(code, start_date, end_date)
    def _last_close_on_or_before(self, rows: list[tuple[str, float]], trade_date: str) -> tuple[str, float | None]:
        target = _date_from_digits(trade_date)
        if target is None:
            return "", None
        for day, close in sorted(rows, reverse=True):
            source_day = _date_from_digits(day)
            if source_day and source_day <= target and source_day >= target - timedelta(days=14):
                return _date_text(day), close
        return "", None
    def _first_close_on_or_after(self, rows: list[tuple[str, float]], trade_date: str) -> tuple[float | None, str]:
        target = _date_from_digits(trade_date)
        if target is None:
            return None, ""
        for day, close in rows:
            source_day = _date_from_digits(day)
            if source_day and source_day >= target and source_day <= target + timedelta(days=14):
                return close, _date_text(day)
        return None, ""
    def _dividend_fallback_year(self, row: dict) -> int | None:
        digits = _date_digits(_pick(row, ["除权除息日", "除权日", "公告日期", "公告日", "日期", "股权登记日"]))
        try:
            return int(digits[:4]) if digits else None
        except Exception:
            return None
    def _fetch_close_on_or_after(self, code: str, trade_date: str) -> tuple[float | None, str]:
        start = _date_from_digits(trade_date)
        if start is None:
            return None, ""
        end = start + timedelta(days=14)
        for _ in range(3):
            try:
                rows = _records(
                    self.ak.stock_zh_a_hist(
                        symbol=code,
                        period="daily",
                        start_date=trade_date,
                        end_date=end.strftime("%Y%m%d"),
                        adjust="",
                    )
                )
                candidates = []
                for row in rows:
                    day = _date_digits(_pick(row, ["日期", "date"]))
                    close = _num(_pick(row, ["收盘", "close"]))
                    if day >= trade_date and close not in (None, 0):
                        candidates.append((day, close))
                if candidates:
                    candidates.sort()
                    day, close = candidates[0]
                    return float(close), _date_text(day)
            except Exception:
                pass
            time.sleep(0.1)
        return self._fetch_baostock_close(code, trade_date, end.strftime("%Y%m%d"), after=True)
    def _fetch_close_on_or_before(self, code: str, trade_date: str) -> tuple[str, float | None]:
        target = _date_from_digits(trade_date)
        if target is None:
            return "", None
        start = target - timedelta(days=14)
        try:
            rows = _records(
                self.ak.stock_zh_a_hist(
                    symbol=code,
                    period="daily",
                    start_date=start.strftime("%Y%m%d"),
                    end_date=trade_date,
                    adjust="",
                )
            )
            candidates = []
            for row in rows:
                day = _date_digits(_pick(row, ["日期", "date"]))
                close = _num(_pick(row, ["收盘", "close"]))
                if day and day <= trade_date and close not in (None, 0):
                    candidates.append((day, close))
            if candidates:
                candidates.sort(reverse=True)
                day, close = candidates[0]
                return _date_text(day), float(close)
        except Exception:
            pass
        price, day = self._fetch_baostock_close(code, start.strftime("%Y%m%d"), trade_date, after=False)
        return day, price
    def _fetch_baostock_close(self, code: str, start_date: str, end_date: str, after: bool) -> tuple[float | None, str]:
        rows = self._fetch_baostock_close_series(code, start_date, end_date)
        if not rows:
            return None, ""
        if after:
            close, day = self._first_close_on_or_after(rows, start_date)
        else:
            day, close = self._last_close_on_or_before(rows, end_date)
        return close, day
    def _fetch_baostock_close_series(self, code: str, start_date: str, end_date: str) -> list[tuple[str, float]]:
        if not _available("baostock"):
            return []
        start_day = f"{start_date[:4]}-{start_date[4:6]}-{start_date[6:]}"
        end_day = f"{end_date[:4]}-{end_date[4:6]}-{end_date[6:]}"
        if code.startswith("6"):
            bs_code = f"sh.{code}"
        elif code.startswith(("0", "3")):
            bs_code = f"sz.{code}"
        else:
            bs_code = f"bj.{code}"
        with self._bs_lock:
            try:
                if self._bs is None:
                    import baostock as bs
                    bs.login()
                    self._bs = bs
                rs = self._bs.query_history_k_data_plus(
                    bs_code,
                    "date,close",
                    start_date=start_day,
                    end_date=end_day,
                    frequency="d",
                    adjustflag="3",
                )
                candidates = []
                while rs.error_code == "0" and rs.next():
                    row = dict(zip(rs.fields, rs.get_row_data()))
                    close = _num(row.get("close"))
                    if close not in (None, 0):
                        candidates.append((_date_digits(row.get("date")), close))
                if candidates:
                    return sorted((day, float(close)) for day, close in candidates)
            except Exception:
                return []
        return []
    def fetch_financial_statements(self, code: str) -> list[dict]:
        funcs = {
            "资产负债表": "stock_balance_sheet_by_report_em",
            "利润表": "stock_profit_sheet_by_report_em",
            "现金流量表": "stock_cash_flow_sheet_by_report_em",
        }
        out = []
        for title, func_name in funcs.items():
            func = getattr(self.ak, func_name, None)
            if not func:
                continue
            rows = _records(func(symbol=code))
            for row in rows[:5]:
                period = _text(_pick(row, ["报告期", "日期", "REPORT_DATE"]))
                if not period:
                    continue
                for key, value in row.items():
                    if key in ("报告期", "日期", "REPORT_DATE", "股票代码", "股票简称"):
                        continue
                    val = _num(value)
                    if val is not None:
                        out.append(
                            {
                                "code": code,
                                "report_period": period,
                                "statement_type": title,
                                "field_name": str(key),
                                "field_value": val,
                            }
                        )
        return out
    def fetch_shareholders(self, stock: str | dict) -> list[dict]:
        code = _text(stock.get("code") if isinstance(stock, dict) else stock)
        func = getattr(self.ak, "stock_gdfx_top_ten_em", None)
        if not func:
            return []
        periods = []
        request_errors = []
        successful_requests = 0
        for report_date in _recent_report_dates(count=12):
            ok, rows, error = self._a_shareholder_rows_for_period(func, code, report_date)
            if not ok:
                request_errors.append(error)
                continue
            successful_requests += 1
            if rows:
                periods.append((report_date, rows))
            if len(periods) >= 2:
                break
        if not periods and request_errors and not successful_requests:
            raise RuntimeError(f"A股十大股东请求失败：{request_errors[0]}")
        if not periods:
            return []
        latest_rows = periods[0][1][:10]
        previous = periods[1][1] if len(periods) > 1 else []
        previous_by_name = {self._holder_key(row["holder_name"]): row for row in previous}
        out = []
        for row in latest_rows:
            previous_row = previous_by_name.get(self._holder_key(row["holder_name"]))
            shares_change, ratio_change, direction = self._holder_change(row, previous_row)
            out.append(
                {
                    **row,
                    "shares_change": shares_change,
                    "ratio_change": ratio_change,
                    "change_direction": direction,
                }
            )
        return out
    def _a_shareholder_rows_for_period(self, func, code: str, report_date: str) -> tuple[bool, list[dict], str]:
        try:
            rows = _records(func(symbol=_eastmoney_symbol(code).lower(), date=report_date))
        except Exception as exc:
            return False, [], str(exc) or "请求失败"
        out = []
        for row in rows:
            holder = _text(_pick(row, ["股东名称", "股东"]))
            if not holder:
                continue
            out.append(
                {
                    "code": code,
                    "report_period": _date_text(_pick(row, ["公告日", "报告期", "日期"], report_date)),
                    "holder_type": "十大股东",
                    "holder_name": holder,
                    "shares": _num(_pick(row, ["持股数量", "持股数", "持股数量(股)", "持股数(股)"])),
                    "ratio": _percent(_pick(row, ["持股比例", "占总股本比例", "占总股本持股比例"])),
                }
            )
        return True, out, ""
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
    def fetch_company_announcements(self, stock: str | dict) -> list[dict]:
        code = _text(stock.get("code") if isinstance(stock, dict) else stock)
        func = getattr(self.ak, "stock_zh_a_disclosure_report_cninfo", None)
        if not func:
            return []
        end = date.today().strftime("%Y%m%d")
        start = date.today().replace(year=date.today().year - 10).strftime("%Y%m%d")
        rows = _records(
            func(
                symbol=code,
                market="沪深京",
                keyword="",
                category="日常经营",
                start_date=start,
                end_date=end,
            )
        )
        out = []
        seen = set()
        for row in rows:
            title = re.sub(r"<[^>]+>", "", _text(_pick(row, ["公告标题", "标题"])))
            day = _date_text(_pick(row, ["公告时间", "公告日期", "日期"]))[:10]
            if not title or not day:
                continue
            key = (day, title)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "code": code,
                    "announcement_date": day,
                    "title": title,
                    "category": "日常经营",
                    "url": _text(_pick(row, ["公告链接", "链接"])),
                    "source": "CNInfo/日常经营",
                }
            )
        return sorted(out, key=lambda item: (-int(item["announcement_date"].replace("-", "") or 0), item["title"]))[:10]
    def fetch_dividends(self, code: str) -> list[dict]:
        func = getattr(self.ak, "stock_fhps_detail_em", None)
        if not func:
            return []
        rows = _records(func(symbol=code))
        out = []
        for row in rows[:40]:
            day = _text(_pick(row, ["公告日期", "公告日", "日期"]))
            if not day:
                continue
            out.append(
                {
                    "code": code,
                    "announcement_date": day,
                    "plan": _text(_pick(row, ["分红方案", "方案"])),
                    "record_date": _text(_pick(row, ["股权登记日"])),
                    "ex_date": _text(_pick(row, ["除权除息日", "除权日"])),
                    "dividend_yield": _percent(_pick(row, ["股息率"])),
                }
            )
        return out
