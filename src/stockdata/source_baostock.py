from __future__ import annotations

from datetime import date, timedelta

from .source_common import (
    _available,
    _date_digits,
    _date_from_digits,
    _date_text,
    _market,
    _market_value_from_metric,
    _num,
)
class BaoStockSource:
    name = "BaoStock"
    def __init__(self) -> None:
        if not _available("baostock"):
            raise RuntimeError("未安装 BaoStock")
        import baostock as bs
        self.bs = bs
        self.bs.login()
    def _bs_code(self, code: str) -> str:
        return f"sh.{code}" if code.startswith("6") else f"sz.{code}"
    def fetch_stocks(self) -> list[dict]:
        rs = self.bs.query_all_stock(day=date.today().isoformat())
        out = []
        while rs.error_code == "0" and rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            code = str(row.get("code", "")).split(".")[-1]
            if code:
                out.append(
                    {
                        "code": code,
                        "name": row.get("code_name") or code,
                        "market": _market(code),
                        "status": "正常上市" if row.get("tradeStatus", "1") == "1" else "停牌",
                        "industry": "待补充",
                        "main_business": "",
                        "listed_date": "",
                    }
                )
        return out
    def fetch_daily_bars(self, code: str, start_date: str, end_date: str) -> list[dict]:
        fields = "date,open,high,low,close,volume,amount"
        rs = self.bs.query_history_k_data_plus(self._bs_code(code), fields, start_date=start_date, end_date=end_date, frequency="d", adjustflag="3")
        out = []
        while rs.error_code == "0" and rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            out.append(
                {
                    "code": code,
                    "trade_date": row["date"],
                    "open": _num(row.get("open")) or 0,
                    "close": _num(row.get("close")) or 0,
                    "high": _num(row.get("high")) or 0,
                    "low": _num(row.get("low")) or 0,
                    "volume": _num(row.get("volume")) or 0,
                    "amount": _num(row.get("amount")) or 0,
                }
            )
        return out
    def fetch_annual_valuations(self, code: str, metrics: list[dict]) -> list[dict]:
        targets = []
        for metric in metrics[:10]:
            report_period = _date_text(metric.get("report_period"))
            digits = _date_digits(report_period)
            target = _date_from_digits(digits)
            if target:
                targets.append((metric, report_period, digits, target))
        if not targets:
            return []
        start = min(target for _, _, _, target in targets) - timedelta(days=14)
        end = max(target for _, _, _, target in targets)
        rows = self._close_rows(code, start.isoformat(), end.isoformat())
        out = []
        for metric, report_period, digits, target in targets:
            price_day = ""
            price = None
            for day, close in sorted(rows, reverse=True):
                source_day = _date_from_digits(day)
                if source_day and source_day <= target and source_day >= target - timedelta(days=14):
                    price_day = _date_text(day)
                    price = close
                    break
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
                    "trade_date": price_day or report_period,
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
    def _close_rows(self, code: str, start_date: str, end_date: str) -> list[tuple[str, float]]:
        rs = self.bs.query_history_k_data_plus(
            self._bs_code(code),
            "date,close",
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag="3",
        )
        rows = []
        while rs.error_code == "0" and rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            close = _num(row.get("close"))
            day = _date_digits(row.get("date"))
            if day and close not in (None, 0):
                rows.append((day, float(close)))
        return sorted(rows)
