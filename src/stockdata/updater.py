from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from dataclasses import field
from datetime import date, datetime, timedelta
import fcntl
import json
from pathlib import Path
import threading
from . import db
from .market_config import PAGE_REFRESH_LIMIT, PROFILE_REFRESH_DAYS, US_MARKET
from .source_common import _num, _recent_completed_years
from .sources import AkshareSource, BaoStockSource, UsStockSource
US_STOCK_POOL_MIN = 1000
STOCK_COLUMNS = [
    "code", "market_type", "name", "name_cn", "market", "status", "industry", "main_business",
    "main_business_report_period", "main_business_revenue", "main_business_currency", "main_business_source",
    "main_business_checked_period", "listed_date", "cik", "source_rank", "profile_updated_at",
    "profile_report_period", "source", "updated_at",
]
CORE_FIELDS = [
    "gross_margin",
    "net_margin",
    "net_profit_yoy",
    "debt_asset_ratio",
    "receivable_days",
    "cashflow_net_profit_ratio",
]
METRIC_COLUMNS = [
    "code", "market_type", "report_period", "roe", "roa", "gross_margin", "net_margin",
    "revenue_yoy", "net_profit_yoy", "debt_asset_ratio", "receivable_days",
    "dividend_yield", "total_revenue", "net_profit", "operating_cash_flow",
    "cashflow_net_profit_ratio", "total_shares", "period_end_shares", "eps", "bvps",
    "report_accession", "report_form", "report_currency", "source", "updated_at",
]
VALUATION_COLUMNS = [
    "code", "market_type", "trade_date", "total_market_value", "float_market_value", "pe",
    "pb", "ps", "dividend_yield", "latest_price", "valuation_basis_shares",
    "valuation_basis_date", "valuation_basis_source", "source", "updated_at",
]
ANNUAL_DIVIDEND_COLUMNS = [
    "market_type", "code", "dividend_year", "dividend_yield", "status",
    "missing_reason", "source", "updated_at",
]
COMPANY_ANNOUNCEMENT_COLUMNS = [
    "market_type", "code", "announcement_date", "title", "category", "url", "source", "updated_at",
]
SHAREHOLDER_COLUMNS = [
    "code", "market_type", "report_period", "holder_type", "holder_name", "shares", "ratio",
    "shares_change", "ratio_change", "change_direction", "source", "updated_at",
]
@dataclass
class UpdateStat:
    data_type: str
    started_at: str
    success_count: int = 0
    failed_count: int = 0
    missing_count: int = 0
    notes: str = ""
    missing_records: list[dict] = field(default_factory=list)
class UpdateRunner:
    def __init__(
        self,
        db_path: str | Path = db.DEFAULT_DB,
        sources: list | None = None,
        market_type: str = db.DEFAULT_MARKET,
    ) -> None:
        self.db_path = db_path
        self.market_type = market_type
        self.sources = sources if sources is not None else self._load_sources()
    def _load_sources(self) -> list:
        factories = (UsStockSource,) if self.market_type == US_MARKET else (AkshareSource, BaoStockSource)
        sources = []
        for factory in factories:
            try:
                sources.append(factory())
            except Exception:
                continue
        return sources
    def _now(self) -> str:
        return datetime.now().isoformat(timespec="seconds")
    def _call_with_source(self, method: str, *args) -> tuple[list[dict], str, object | None]:
        sources = self.sources
        if self.market_type == db.DEFAULT_MARKET and method == "fetch_annual_valuations":
            sources = sorted(self.sources, key=lambda source: 0 if getattr(source, "name", "") == "BaoStock" else 1)
        for source in sources:
            func = getattr(source, method, None)
            if not func:
                continue
            for _ in range(2):
                try:
                    rows = func(*args)
                except TypeError:
                    if not args:
                        continue
                    try:
                        rows = func()
                    except Exception:
                        continue
                except Exception:
                    continue
                if rows:
                    return rows, source.name, source
        return [], self.sources[0].name if self.sources else "无可用数据源", None
    def _call(self, method: str, *args) -> tuple[list[dict], str]:
        rows, source, _ = self._call_with_source(method, *args)
        return rows, source
    def _call_detail_source(self, method: str, stock: dict) -> tuple[bool, list[dict], str, str]:
        errors = []
        for source in self.sources:
            func = getattr(source, method, None)
            if not func:
                continue
            try:
                rows = func(stock)
            except Exception as exc:
                errors.append(str(exc) or "请求失败")
                continue
            return True, rows or [], source.name, ""
        source_name = self.sources[0].name if self.sources else "无可用数据源"
        return False, [], source_name, "；".join(errors) or "无可用数据源"
    def _report(self, conn, stat: UpdateStat) -> None:
        ended = self._now()
        started = datetime.fromisoformat(stat.started_at)
        duration = (datetime.fromisoformat(ended) - started).total_seconds()
        notes = {"notes": stat.notes, "missing": stat.missing_records}
        data_type = stat.data_type if self.market_type == db.DEFAULT_MARKET else f"{self.market_type}-{stat.data_type}"
        db.insert_update_report(
            conn,
            {
                "update_date": date.today().isoformat(),
                "market_type": self.market_type,
                "data_type": data_type,
                "started_at": stat.started_at,
                "ended_at": ended,
                "success_count": stat.success_count,
                "failed_count": stat.failed_count,
                "missing_count": stat.missing_count,
                "duration_seconds": duration,
                "status": "通过" if stat.failed_count == 0 else "有缺失",
                "notes": json.dumps(notes, ensure_ascii=False),
            },
        )
    def _missing(self, stat: UpdateStat, code: str, name: str, field: str, source: str, reason: str) -> None:
        stat.missing_records.append(
            {
                "update_date": date.today().isoformat(),
                "market_type": self.market_type,
                "code": code,
                "name": name,
                "data_type": stat.data_type,
                "field_name": field,
                "source": source,
                "reason": reason,
                "created_at": self._now(),
            }
        )
    def _prepare_stocks(self, rows: list[dict], source_name: str) -> list[dict]:
        now = self._now()
        out = []
        for index, row in enumerate(rows, 1):
            out.append(
                {
                    **row,
                    "market_type": self.market_type,
                    "name": row.get("name") or row.get("code"),
                    "name_cn": row.get("name_cn") or "",
                    "market": row.get("market") or self.market_type,
                    "status": row.get("status") or "正常上市",
                    "industry": row.get("industry") or "待补充",
                    "main_business": row.get("main_business") or "",
                    "main_business_report_period": row.get("main_business_report_period") or "",
                    "main_business_revenue": row.get("main_business_revenue"),
                    "main_business_currency": row.get("main_business_currency") or "",
                    "main_business_source": row.get("main_business_source") or "",
                    "main_business_checked_period": row.get("main_business_checked_period") or "",
                    "listed_date": row.get("listed_date") or "",
                    "source_rank": index,
                    "profile_updated_at": row.get("profile_updated_at") or "",
                    "profile_report_period": row.get("profile_report_period") or "",
                    "source": source_name,
                    "updated_at": now,
                }
            )
        return out
    def _table_rows(self, rows: list[dict], columns: list[str]) -> list[dict]:
        return [{column: row.get(column) for column in columns} for row in rows]
    def _load_stock_pool(self, conn, limit: int | None) -> tuple[list[dict], UpdateStat]:
        rows, source_name = self._call("fetch_stocks")
        if limit:
            rows = rows[: int(limit)]
        stocks = self._prepare_stocks(rows, source_name)
        self._preserve_stock_enrichment(conn, stocks)
        stat = UpdateStat("股票池", self._now(), success_count=len(stocks), failed_count=0 if stocks else 1)
        if self.market_type == db.DEFAULT_MARKET:
            for stock in stocks:
                if stock.get("listed_date"):
                    continue
                stat.missing_count += 1
                self._missing(stat, stock["code"], stock["name"], "上市日期", source_name, "股票池未提供上市日期")
        db.upsert_many(conn, "stocks", self._table_rows(stocks, STOCK_COLUMNS))
        if self.market_type == US_MARKET and stocks and limit is None:
            self._mark_filtered_us_stocks(conn, {stock["code"] for stock in stocks})
        self._report(conn, stat)
        return stocks, stat
    def _preserve_stock_enrichment(self, conn, stocks: list[dict]) -> None:
        existing = {
            row["code"]: dict(row)
            for row in conn.execute("SELECT * FROM stocks WHERE market_type = ?", (self.market_type,)).fetchall()
        }
        for stock in stocks:
            previous = existing.get(stock["code"], {})
            for field in (
                "name_cn", "industry", "main_business", "main_business_report_period", "main_business_revenue",
                "main_business_currency", "main_business_source", "main_business_checked_period", "listed_date",
                "profile_updated_at", "profile_report_period",
            ):
                if self.market_type == US_MARKET and field == "listed_date":
                    if (
                        previous.get(field) not in (None, "", "待补充")
                        and stock.get(field) in (None, "", "待补充")
                        and db.is_valid_us_listed_date(conn, stock["code"], previous[field])
                    ):
                        stock[field] = previous[field]
                    continue
                preserve = self.market_type == US_MARKET and field in {
                    "name_cn", "industry", "main_business", "main_business_report_period", "main_business_revenue",
                    "main_business_currency", "main_business_source", "main_business_checked_period",
                    "profile_updated_at", "profile_report_period",
                }
                if previous.get(field) not in (None, "", "待补充") and (preserve or stock.get(field) in (None, "", "待补充")):
                    stock[field] = previous[field]
    def _mark_filtered_us_stocks(self, conn, active_codes: set[str]) -> None:
        marks = ",".join("?" for _ in active_codes)
        conn.execute(
            f"UPDATE stocks SET status = '已过滤' WHERE market_type = ? AND code NOT IN ({marks})",
            [US_MARKET, *sorted(active_codes)],
        )
        conn.commit()
    def _existing_stocks(self, conn, limit: int | None) -> list[dict]:
        sql = "SELECT * FROM stocks WHERE market_type = ? AND status = '正常上市' ORDER BY code"
        args: list[object] = [self.market_type]
        if self.market_type == US_MARKET:
            sql = """
                SELECT *
                FROM stocks s
                WHERE s.market_type = ? AND s.status = '正常上市'
                ORDER BY
                    CASE
                        WHEN NOT EXISTS (
                            SELECT 1
                            FROM financial_metrics m
                            WHERE m.market_type = s.market_type
                              AND m.code = s.code
                              AND m.report_period <= DATE('now')
                         ) THEN 0
                        WHEN EXISTS (
                            SELECT 1
                            FROM financial_metrics m
                            WHERE m.market_type = s.market_type
                              AND m.code = s.code
                              AND m.report_period <= DATE('now')
                              AND (m.total_revenue IS NULL OR m.net_margin IS NULL)
                         ) THEN 1
                        WHEN s.main_business IS NULL OR s.main_business = '' OR s.main_business = '待补充' THEN 2
                        ELSE 3
                    END,
                    COALESCE(s.updated_at, ''),
                    COALESCE(s.source_rank, 999999),
                    s.code
            """
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [dict(row) for row in conn.execute(sql, args).fetchall()]
    def _needs_us_stock_pool_refresh(self, conn) -> bool:
        if self.market_type != US_MARKET:
            return False
        counts = db.stock_counts(conn, self.market_type)
        ranked = conn.execute(
            "SELECT COUNT(*) FROM stocks WHERE market_type = ? AND status = '正常上市' AND source_rank IS NOT NULL",
            (self.market_type,),
        ).fetchone()[0]
        return counts["stocks"] < US_STOCK_POOL_MIN or int(ranked) < US_STOCK_POOL_MIN
    def refresh(self, limit: int | None = None) -> dict:
        conn = db.connect(self.db_path)
        db.init_schema(conn)
        summary = {}
        stocks, stock_stat = self._load_stock_pool(conn, limit)
        summary[stock_stat.data_type] = stock_stat
        if not stocks:
            conn.close()
            return summary
        if self.market_type == US_MARKET:
            for stat in [
                self._update_latest_metrics_batch(conn, stocks, years=10),
                self._update_us_profiles(conn, stocks),
            ]:
                summary[stat.data_type] = stat
            business_stocks = self._us_main_business_pending(conn, stocks)
            if business_stocks:
                stat = self._update_main_businesses(conn, business_stocks)
                summary[stat.data_type] = stat
            for stat in [
                self._update_valuation(conn, stocks),
                self._update_annual_valuations(conn, stocks),
                self._update_daily(conn, stocks),
                self._update_by_stock(conn, stocks, "股东", "fetch_shareholders", "shareholders", ["holder_name"]),
                self._update_by_stock(conn, stocks, "最近公告新闻", "fetch_company_announcements", "company_announcements", ["title"]),
                self._update_by_stock(conn, stocks, "分红", "fetch_dividends", "dividends", []),
                self._update_annual_dividend_yields(conn, stocks),
            ]:
                summary[stat.data_type] = stat
        else:
            for stat in [
                self._update_daily(conn, stocks),
                self._update_latest_metrics_batch(conn, stocks, years=10),
                self._update_main_businesses(conn, stocks),
                self._update_valuation(conn, stocks),
                self._update_annual_valuations(conn, stocks),
                self._update_by_stock(conn, stocks, "三大报表", "fetch_financial_statements", "financial_statements", ["field_value"]),
                self._update_by_stock(conn, stocks, "股东", "fetch_shareholders", "shareholders", ["holder_name"]),
                self._update_by_stock(conn, stocks, "最近公告新闻", "fetch_company_announcements", "company_announcements", ["title"]),
                self._update_by_stock(conn, stocks, "分红", "fetch_dividends", "dividends", []),
                self._update_annual_dividend_yields(conn, stocks),
            ]:
                summary[stat.data_type] = stat
        db.prune_history(conn)
        conn.close()
        return summary
    def refresh_incremental(self, limit: int | None = None) -> dict:
        conn = db.connect(self.db_path)
        db.init_schema(conn)
        summary = {}
        if self._needs_us_stock_pool_refresh(conn):
            _, stock_stat = self._load_stock_pool(conn, None)
            summary[stock_stat.data_type] = stock_stat
        if limit is None and self.market_type == US_MARKET:
            limit = PAGE_REFRESH_LIMIT
        stocks = self._existing_stocks(conn, limit)
        if not stocks:
            conn.close()
            return self.bootstrap(limit=limit)
        stats = [self._update_valuation(conn, stocks), self._update_daily(conn, stocks)]
        if self.market_type == US_MARKET:
            stats.append(self._update_us_profiles(conn, stocks))
            business_stocks = self._us_main_business_pending(conn, stocks)
            if business_stocks:
                stats.append(self._update_main_businesses(conn, business_stocks))
        for stat in stats:
            summary[stat.data_type] = stat
        db.prune_history(conn)
        conn.close()
        return summary
    def bootstrap(self, limit: int | None = None) -> dict:
        conn = db.connect(self.db_path)
        db.init_schema(conn)
        summary = {}
        stocks, stock_stat = self._load_stock_pool(conn, limit)
        summary[stock_stat.data_type] = stock_stat
        if stocks:
            stats = [self._update_latest_metrics_batch(conn, stocks, years=10)]
            if self.market_type == US_MARKET:
                stats.append(self._update_us_profiles(conn, stocks))
                stats.append(self._update_main_businesses(conn, stocks))
            stats.append(self._update_valuation(conn, stocks))
            stats.append(self._update_annual_valuations(conn, stocks))
            stats.append(self._update_by_stock(conn, stocks, "股东", "fetch_shareholders", "shareholders", ["holder_name"]))
            stats.append(self._update_by_stock(conn, stocks, "最近公告新闻", "fetch_company_announcements", "company_announcements", ["title"]))
            stats.append(self._update_annual_dividend_yields(conn, stocks))
            for stat in stats:
                summary[stat.data_type] = stat
            if self.market_type != US_MARKET:
                stat = self._update_main_businesses(conn, stocks)
                summary[stat.data_type] = stat
        db.prune_history(conn)
        conn.close()
        return summary
    def _clean_metrics(self, rows: list[dict], source: str) -> list[dict]:
        now = self._now()
        cleaned = []
        for row in rows:
            item = {key: row.get(key) for key in METRIC_COLUMNS if key not in ("source", "updated_at")}
            item["market_type"] = self.market_type
            item["source"] = source
            item["updated_at"] = now
            cleaned.append(item)
        return cleaned
    def _update_latest_metrics_batch(self, conn, stocks: list[dict], years: int = 10) -> UpdateStat:
        stat = UpdateStat("财务指标", self._now())
        rows, source = self._call("fetch_latest_financial_metrics", years, stocks)
        stock_codes = {item["code"] for item in stocks}
        rows = [row for row in rows if row.get("code") in stock_codes]
        if self.market_type != US_MARKET:
            db.update_stock_industries(conn, rows, self.market_type)
            db.update_stock_main_businesses(conn, rows, self.market_type)
        self._remove_replaced_us_periods(conn, rows)
        self._save_us_standard_statements(conn, rows, source)
        db.upsert_many(conn, "financial_metrics", self._clean_metrics(rows, source))
        got = {row["code"] for row in rows}
        for stock in stocks:
            if stock["code"] in got:
                stat.success_count += 1
                for field in CORE_FIELDS:
                    if any(row.get("code") == stock["code"] and row.get(field) not in (None, "") for row in rows):
                        continue
                    stat.missing_count += 1
                    self._missing(stat, stock["code"], stock["name"], field, source, "字段为空")
            else:
                stat.failed_count += 1
                stat.missing_count += 1
                self._missing(stat, stock["code"], stock["name"], "全部字段", source, "未取得批量财务指标")
        if self.market_type == US_MARKET:
            attempted_at = self._now()
            conn.executemany(
                "UPDATE stocks SET updated_at = ? WHERE market_type = ? AND code = ?",
                [(attempted_at, self.market_type, stock["code"]) for stock in stocks],
            )
            conn.commit()
        self._report(conn, stat)
        return stat
    def _save_us_standard_statements(self, conn, metric_rows: list[dict], source: str) -> int:
        if self.market_type != US_MARKET:
            return 0
        now = self._now()
        rows = [
            {
                **statement,
                "market_type": US_MARKET,
                "source": source,
                "updated_at": now,
            }
            for metric in metric_rows
            for statement in metric.get("_statements", [])
        ]
        return db.upsert_many(conn, "financial_statements", rows)
    def _remove_replaced_us_periods(self, conn, rows: list[dict]) -> None:
        if self.market_type != US_MARKET:
            return
        replacements = []
        for row in rows:
            period = str(row.get("report_period") or "")
            if len(period) >= 4 and row.get("code"):
                replacements.append((row["code"], period[:4], period))
        for code, year, period in replacements:
            conn.execute(
                """
                DELETE FROM valuation_snapshots
                WHERE market_type = ? AND code = ?
                  AND EXISTS (
                    SELECT 1 FROM financial_metrics m
                    WHERE m.market_type = ? AND m.code = ?
                      AND substr(m.report_period, 1, 4) = ? AND m.report_period <> ?
                      AND valuation_snapshots.trade_date BETWEEN DATE(m.report_period, '-14 days') AND m.report_period
                  )
                """,
                (US_MARKET, code, US_MARKET, code, year, period),
            )
            conn.execute(
                "DELETE FROM financial_statements WHERE market_type = ? AND code = ? AND substr(report_period, 1, 4) = ? AND report_period <> ?",
                (US_MARKET, code, year, period),
            )
            conn.execute(
                "DELETE FROM financial_metrics WHERE market_type = ? AND code = ? AND substr(report_period, 1, 4) = ? AND report_period <> ?",
                (US_MARKET, code, year, period),
            )
        if replacements:
            conn.commit()
    def _us_main_business_pending(
        self,
        conn,
        stocks: list[dict],
        limit: int | None = None,
        today: date | None = None,
    ) -> list[dict]:
        if self.market_type != US_MARKET or not stocks:
            return stocks
        today_text = (today or date.today()).isoformat()
        codes = {stock["code"] for stock in stocks}
        latest = {
            row["code"]: row["report_period"]
            for row in conn.execute(
                """
                SELECT code, MAX(report_period) AS report_period
                FROM financial_metrics
                WHERE market_type = ? AND report_period <= DATE('now')
                GROUP BY code
                """,
                (US_MARKET,),
            ).fetchall()
            if row["code"] in codes and row["report_period"]
        }
        pending = []
        for stock in stocks:
            target = latest.get(stock["code"])
            if not target:
                continue
            current = conn.execute(
                """
                SELECT s.main_business, s.main_business_checked_period, i.reason, i.updated_at
                FROM stocks s
                LEFT JOIN stock_data_issues i
                  ON i.market_type = s.market_type
                 AND i.code = s.code
                 AND i.data_type = '主营业务'
                WHERE s.market_type = ? AND s.code = ?
                """,
                (US_MARKET, stock["code"]),
            ).fetchone()
            if current and current["main_business"]:
                continue
            if current and current["main_business_checked_period"] == target:
                continue
            reason = str(current["reason"] if current else "")
            updated_at = str(current["updated_at"] if current else "")
            if reason.startswith("SEC主文档下载失败") and updated_at[:10] >= today_text:
                continue
            pending.append(stock)
            if limit and len(pending) >= limit:
                break
        return pending
    def _update_main_businesses(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("主营业务", self._now())
        pending = []
        now = self._now()
        for stock in stocks:
            metric_row = conn.execute(
                """
                SELECT * FROM financial_metrics
                WHERE market_type = ? AND code = ? AND report_period <= DATE('now')
                """ + db.annual_report_clause(self.market_type) + " ORDER BY report_period DESC LIMIT 1",
                (self.market_type, stock["code"]),
            ).fetchone()
            if not metric_row:
                conn.execute(
                    """
                    UPDATE stocks
                    SET main_business = '', main_business_report_period = '', main_business_revenue = NULL,
                        main_business_currency = '', main_business_source = '', main_business_checked_period = ''
                    WHERE market_type = ? AND code = ?
                    """,
                    (self.market_type, stock["code"]),
                )
                conn.commit()
                db.set_stock_data_issue(
                    conn,
                    self.market_type,
                    stock["code"],
                    "主营业务",
                    "缺少最新有效年报",
                    stock.get("source") or "无可用数据源",
                    now,
                )
                stat.missing_count += 1
                continue
            metric = dict(metric_row)
            target = metric["report_period"]
            current = conn.execute(
                """
                SELECT main_business, main_business_report_period, main_business_checked_period
                FROM stocks WHERE market_type = ? AND code = ?
                """,
                (self.market_type, stock["code"]),
            ).fetchone()
            if current and current["main_business_checked_period"] == target:
                stat.success_count += 1
                continue
            conn.execute(
                """
                UPDATE stocks
                SET main_business = '', main_business_report_period = '', main_business_revenue = NULL,
                    main_business_currency = '', main_business_source = '', main_business_checked_period = ''
                WHERE market_type = ? AND code = ?
                """,
                (self.market_type, stock["code"]),
            )
            pending.append(
                {
                    **stock,
                    "target_report_period": target,
                    "report_period": target,
                    "report_accession": metric.get("report_accession"),
                    "report_currency": metric.get("report_currency"),
                }
            )
        conn.commit()
        if not pending:
            self._report(conn, stat)
            return stat
        rows, source = self._call("fetch_main_businesses", pending)
        by_code = {row.get("code"): row for row in rows if row.get("code")}
        for stock in pending:
            row = by_code.get(stock["code"]) or {
                "business_status": "failed",
                "reason": "数据源未返回该股票主营业务检查结果",
            }
            status = row.get("business_status")
            reason = str(row.get("reason") or "")
            checked_period = str(row.get("main_business_checked_period") or "")
            source_text = str(row.get("main_business_source") or "")
            item1_source = self.market_type == US_MARKET and source_text.startswith("SEC/Item1/")
            evidence_valid = item1_source
            if not evidence_valid and row.get("main_business_revenue") is not None:
                try:
                    evidence_valid = float(row["main_business_revenue"]) > 0 and bool(row.get("main_business_currency"))
                except Exception:
                    evidence_valid = False
            resolved_valid = (
                status == "resolved"
                and row.get("main_business")
                and row.get("main_business_report_period") == stock["target_report_period"]
                and checked_period == stock["target_report_period"]
                and evidence_valid
                and source_text
            )
            checked_empty_valid = (
                status == "checked_empty"
                and checked_period == stock["target_report_period"]
                and bool(reason)
            )
            if status == "failed" and checked_period:
                reason = "主营业务失败结果不得填写检查期"
            elif status not in {"resolved", "checked_empty", "failed"}:
                reason = "主营业务结果状态无效"
            elif status == "resolved" and not resolved_valid:
                reason = "主营业务已解析结果缺少目标期或证据"
            elif status == "checked_empty" and not checked_empty_valid:
                reason = "主营业务可靠空结果缺少目标检查期或原因"
            if not resolved_valid and not checked_empty_valid:
                status = "failed"
            if status == "resolved":
                db.update_stock_main_businesses(conn, [row], self.market_type)
                db.clear_stock_data_issue(conn, self.market_type, stock["code"], "主营业务")
                stat.success_count += 1
            elif status == "checked_empty":
                conn.execute(
                    "UPDATE stocks SET main_business_checked_period = ? WHERE market_type = ? AND code = ?",
                    (row.get("main_business_checked_period") or stock["target_report_period"], self.market_type, stock["code"]),
                )
                conn.commit()
                db.set_stock_data_issue(conn, self.market_type, stock["code"], "主营业务", reason or "无唯一主营业务", source, now)
                stat.missing_count += 1
            else:
                db.set_stock_data_issue(conn, self.market_type, stock["code"], "主营业务", reason or "主营业务请求失败", source, now)
                stat.failed_count += 1
                stat.missing_count += 1
            if status != "resolved":
                self._missing(stat, stock["code"], stock["name"], "主营业务", source, reason or "未取得主营构成")
        self._report(conn, stat)
        return stat
    def _update_us_profiles(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("公司资料", self._now())
        due_rows = {
            row["code"]: row["latest_report_period"] or ""
            for row in conn.execute(
                """
                WITH latest AS (
                    SELECT code, MAX(report_period) AS latest_report_period
                    FROM financial_metrics
                    WHERE market_type = ? AND report_period <= DATE('now')
                    GROUP BY code
                )
                SELECT s.code, latest.latest_report_period
                FROM stocks s
                LEFT JOIN latest ON latest.code = s.code
                WHERE s.market_type = ?
                  AND (
                    COALESCE(s.listed_date, '') = ''
                    OR
                    s.profile_updated_at IS NULL
                    OR s.profile_updated_at = ''
                    OR (
                        s.profile_updated_at <= DATETIME('now', ?)
                        AND COALESCE(latest.latest_report_period, '') > COALESCE(s.profile_report_period, '')
                    )
                  )
                """,
                (self.market_type, self.market_type, f"-{PROFILE_REFRESH_DAYS} days"),
            ).fetchall()
        }
        pending = [stock for stock in stocks if stock["code"] in due_rows]
        if not pending:
            stat.success_count = len(stocks)
            self._report(conn, stat)
            return stat
        rows, source = self._call("fetch_profiles", pending)
        rows = [{**row, "profile_report_period": due_rows.get(row.get("code"), "")} for row in rows]
        refreshed_at = self._now()
        for row in rows:
            listed_date = row.get("listed_date")
            if listed_date:
                reason = db.us_listed_date_reject_reason(conn, str(row.get("code") or ""), listed_date)
                if reason:
                    row["listed_date"] = ""
                    row["listed_date_reason"] = reason
        db.update_stock_profiles(conn, rows, self.market_type, refreshed_at)
        by_code = {row["code"]: row for row in rows}
        for stock in stocks:
            if stock["code"] not in due_rows:
                stat.success_count += 1
                continue
            row = by_code.get(stock["code"])
            if not row:
                stat.failed_count += 1
                stat.missing_count += 1
                reason = "数据源未返回公司资料和上市日期检查结果"
                db.set_stock_data_issue(conn, self.market_type, stock["code"], "上市日期", reason, source, refreshed_at)
                self._missing(stat, stock["code"], stock["name"], "公司资料", source, reason)
                continue
            if row.get("listed_date"):
                db.clear_stock_data_issue(conn, self.market_type, stock["code"], "上市日期")
            else:
                reason = str(row.get("listed_date_reason") or "Yahoo firstTradeDate 缺失")
                db.set_stock_data_issue(conn, self.market_type, stock["code"], "上市日期", reason, "Yahoo Finance", refreshed_at)
                self._missing(stat, stock["code"], stock["name"], "上市日期", "Yahoo Finance", reason)
                stat.missing_count += 1
            if row.get("name_cn") or row.get("industry"):
                stat.success_count += 1
            else:
                stat.failed_count += 1
        self._report(conn, stat)
        return stat
    def _update_daily(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("日K", self._now())
        end = date.today()
        start = end - timedelta(days=365 * 3 + 10)
        if self.market_type == US_MARKET:
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = {
                    pool.submit(
                        self._call,
                        "fetch_daily_bars",
                        stock["code"],
                        start.strftime("%Y%m%d"),
                        end.strftime("%Y%m%d"),
                    ): stock
                    for stock in stocks
                }
                results = [(futures[future], *future.result()) for future in as_completed(futures)]
        else:
            results = [
                (stock, *self._call("fetch_daily_bars", stock["code"], start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
                for stock in stocks
            ]
        for stock, rows, source in results:
            if rows:
                now = self._now()
                db.upsert_many(
                    conn,
                    "daily_bars",
                    [{**row, "market_type": self.market_type, "source": source, "updated_at": now} for row in rows],
                )
                stat.success_count += 1
            else:
                stat.failed_count += 1
                stat.missing_count += 1
                self._missing(stat, stock["code"], stock["name"], "近3年日K", source, "未取得日K")
        self._report(conn, stat)
        return stat
    def _latest_us_metric(self, conn, code: str) -> dict | None:
        row = conn.execute(
            """
            SELECT report_period, report_currency, net_profit
            FROM financial_metrics
            WHERE market_type = ? AND code = ? AND report_period <= DATE('now')
            ORDER BY report_period DESC LIMIT 1
            """,
            (US_MARKET, code),
        ).fetchone()
        return dict(row) if row else None
    def _latest_us_daily_close(self, conn, code: str) -> tuple[str, float | None]:
        row = conn.execute(
            """
            SELECT trade_date, close
            FROM daily_bars
            WHERE market_type = ? AND code = ? AND close IS NOT NULL AND close > 0
            ORDER BY trade_date DESC LIMIT 1
            """,
            (US_MARKET, code),
        ).fetchone()
        return (row["trade_date"], float(row["close"])) if row else ("", None)
    def _recent_trade_date(self, trade_date: str) -> bool:
        try:
            return (date.today() - date.fromisoformat(trade_date)).days <= 10
        except Exception:
            return False
    def _us_pe(self, metric: dict | None, market_value: float) -> tuple[float | None, str]:
        if not metric:
            return None, "缺少最新有效年报，PE留空"
        if str(metric.get("report_currency") or "") != "USD":
            return None, "最新年报币种不是USD，PE留空"
        profit = _num(metric.get("net_profit"))
        if profit is None or profit <= 0:
            return None, "净利润非正，PE留空"
        return market_value / profit, ""
    def _us_source_price_point(self, source_obj: object | None, stock: dict, report_period: str) -> dict:
        func = getattr(source_obj, "fetch_current_price_point", None)
        if not func:
            return {"valuation_status": "failed", "reason": "Yahoo最新收盘价缺失"}
        try:
            return dict(func(stock, report_period) or {})
        except TypeError:
            try:
                return dict(func(stock) or {})
            except Exception as exc:
                return {"valuation_status": "failed", "reason": f"Yahoo最新收盘价缺失：{exc}"}
        except Exception as exc:
            return {"valuation_status": "failed", "reason": f"Yahoo最新收盘价缺失：{exc}"}
    def _us_current_valuation_row(self, conn, stock: dict, row: dict, source_obj: object | None) -> tuple[dict, str]:
        metric = self._latest_us_metric(conn, stock["code"])
        status = row.get("valuation_status")
        market_value = _num(row.get("total_market_value"))
        if status == "resolved" and market_value and market_value > 0:
            pe, reason = self._us_pe(metric, market_value)
            row["pe"] = pe
            return row, reason
        price = _num(row.get("latest_price"))
        trade_date = str(row.get("trade_date") or "")
        if not price or not trade_date or not self._recent_trade_date(trade_date):
            trade_date, price = self._latest_us_daily_close(conn, stock["code"])
        if not price or not trade_date or not self._recent_trade_date(trade_date):
            point = self._us_source_price_point(source_obj, stock, str(metric.get("report_period") if metric else ""))
            if point.get("valuation_status") != "failed":
                trade_date = str(point.get("trade_date") or "")
                price = _num(point.get("latest_price"))
        if not price or not trade_date:
            row["valuation_status"] = "failed"
            return row, "Yahoo最新收盘价缺失"
        if not self._recent_trade_date(trade_date):
            row.update({"trade_date": trade_date, "latest_price": price, "valuation_status": "price_only"})
            return row, "Yahoo最新收盘价超过10日"
        row.update(
            {
                "trade_date": trade_date,
                "total_market_value": None,
                "pe": None,
                "latest_price": price,
                "valuation_status": "price_only",
            }
        )
        return row, "Yahoo当前marketCap缺失且无可用官方发行后股本"
    def _update_valuation(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("估值", self._now())
        rows, source, source_obj = self._call_with_source("fetch_valuations", stocks)
        if source_obj is None and self.sources:
            source_obj = self.sources[0]
        stock_codes = {item["code"] for item in stocks}
        rows = [row for row in rows if row.get("code") in stock_codes]
        now = self._now()
        if self.market_type == US_MARKET:
            by_code = {row["code"]: row for row in rows}
            save_rows = []
            for stock in stocks:
                row = by_code.get(stock["code"]) or {
                    "code": stock["code"],
                    "valuation_status": "failed",
                    "reason": "数据源未返回当前报价校验结果",
                }
                row, reason = self._us_current_valuation_row(conn, stock, row, source_obj)
                status = row.get("valuation_status")
                if row.get("latest_price") not in (None, 0) and row.get("trade_date"):
                    save_rows.append(row)
                if status == "resolved" and row.get("total_market_value") is not None:
                    stat.success_count += 1
                    if row.get("pe") is not None:
                        db.clear_stock_data_issue(conn, US_MARKET, stock["code"], "当前估值")
                    else:
                        reason = reason or "净利润非正，PE留空"
                        db.set_stock_data_issue(conn, US_MARKET, stock["code"], "当前估值", reason, source, now)
                        self._missing(stat, stock["code"], stock["name"], "当前估值", source, reason)
                        stat.missing_count += 1
                else:
                    reason = reason or "Yahoo当前marketCap缺失且无可用官方发行后股本"
                    db.set_stock_data_issue(conn, US_MARKET, stock["code"], "当前估值", reason, source, now)
                    self._missing(stat, stock["code"], stock["name"], "当前估值", source, reason)
                    stat.failed_count += 1
                    stat.missing_count += 1
            db.upsert_many(
                conn,
                "valuation_snapshots",
                self._table_rows(
                    [{**row, "market_type": US_MARKET, "source": source, "updated_at": now} for row in save_rows],
                    VALUATION_COLUMNS,
                ),
            )
            self._report(conn, stat)
            return stat
        db.upsert_many(
            conn,
            "valuation_snapshots",
            self._table_rows(
                [{**row, "market_type": self.market_type, "source": source, "updated_at": now} for row in rows],
                VALUATION_COLUMNS,
            ),
        )
        self._repair_valuation_from_metrics(conn)
        got = {row["code"] for row in rows}
        for stock in stocks:
            if stock["code"] in got:
                stat.success_count += 1
            else:
                stat.failed_count += 1
                stat.missing_count += 1
                self._missing(stat, stock["code"], stock["name"], "估值快照", source, "未取得估值")
        self._report(conn, stat)
        return stat
    def _update_annual_valuations(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("年度估值", self._now())
        annual_clause = db.annual_report_clause(self.market_type)
        metrics_by_code: dict[str, list[dict]] = {}
        for stock in stocks:
            rows = conn.execute(
                f"""
                SELECT *
                FROM financial_metrics
                WHERE market_type = ? AND code = ? AND report_period <= DATE('now'){annual_clause}
                ORDER BY report_period DESC
                LIMIT 10
                """,
                (self.market_type, stock["code"]),
            ).fetchall()
            missing_metrics = []
            for row in rows:
                if self.market_type == US_MARKET and any(
                    row[field] in (None, "")
                    for field in ("report_accession", "report_form", "period_end_shares")
                ):
                    continue
                exists = conn.execute(
                    """
                    SELECT 1
                    FROM valuation_snapshots
                    WHERE market_type = ? AND code = ?
                      AND trade_date <= ? AND trade_date >= DATE(?, '-14 days')
                    LIMIT 1
                    """,
                    (self.market_type, stock["code"], row["report_period"], row["report_period"]),
                ).fetchone()
                if not exists:
                    missing_metrics.append(dict(row))
            metrics_by_code[stock["code"]] = missing_metrics
        now = self._now()
        pending = []
        for stock in stocks:
            metrics = metrics_by_code.get(stock["code"], [])
            if not metrics:
                stat.success_count += 1
                continue
            pending.append((stock, metrics))
        max_workers = 1 if self.market_type == db.DEFAULT_MARKET else 4
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self._call, "fetch_annual_valuations", stock["code"], metrics): (stock, metrics)
                for stock, metrics in pending
            }
            for future in as_completed(futures):
                stock, metrics = futures[future]
                try:
                    rows, source = future.result()
                except Exception:
                    rows, source = [], "无可用数据源"
                self._save_annual_valuation_rows(conn, stat, stock, metrics, rows, source, now)
        self._report(conn, stat)
        return stat
    def _save_annual_valuation_rows(
        self,
        conn,
        stat: UpdateStat,
        stock: dict,
        metrics: list[dict],
        rows: list[dict],
        source: str,
        now: str,
    ) -> None:
        if rows:
            db.upsert_many(
                conn,
                "valuation_snapshots",
                self._table_rows(
                    [{**row, "market_type": self.market_type, "source": source, "updated_at": now} for row in rows],
                    VALUATION_COLUMNS,
                ),
            )
            stat.success_count += 1
            if len(rows) < len(metrics):
                stat.missing_count += len(metrics) - len(rows)
                self._missing(stat, stock["code"], stock["name"], "部分年度估值", source, "缺少报告期收盘价、股本或净利润")
        else:
            stat.failed_count += 1
            stat.missing_count += 1
            self._missing(stat, stock["code"], stock["name"], "年报年度估值", source, "未取得报告期收盘价")
    def _update_annual_dividend_yields(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("年度股息率", self._now())
        now = self._now()
        max_workers = 8 if self.market_type == db.DEFAULT_MARKET else 4
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self._call, "fetch_annual_dividend_yields", stock["code"], 10): stock
                for stock in stocks
            }
            for future in as_completed(futures):
                stock = futures[future]
                try:
                    rows, source = future.result()
                except Exception:
                    rows, source = [], "无可用数据源"
                self._save_annual_dividend_rows(conn, stat, stock, rows, source, now)
        self._report(conn, stat)
        return stat
    def _listed_year(self, stock: dict) -> int | None:
        try:
            year = int(str(stock.get("listed_date") or "")[:4])
            return year if year > 0 else None
        except Exception:
            return None
    def _eligible_annual_dividend_rows(self, stock: dict, rows: list[dict]) -> list[dict]:
        listed_year = self._listed_year(stock)
        if not listed_year:
            return rows
        out = []
        for row in rows:
            try:
                year = int(row.get("dividend_year") or 0)
            except Exception:
                continue
            if year >= listed_year:
                out.append(row)
        return out
    def _save_annual_dividend_rows(self, conn, stat: UpdateStat, stock: dict, rows: list[dict], source: str, now: str) -> None:
        source_failed = False
        if not rows and self.market_type == db.DEFAULT_MARKET:
            source_failed = True
            rows = [
                {
                    "code": stock["code"],
                    "dividend_year": year,
                    "dividend_yield": None,
                    "status": "缺失",
                    "missing_reason": "未取得年度分红明细",
                }
                for year in _recent_completed_years(10)
            ]
        elif not rows and self.market_type == US_MARKET:
            source_failed = True
            rows = [
                {
                    "code": stock["code"],
                    "dividend_year": year,
                    "dividend_yield": None,
                    "status": "缺失",
                    "missing_reason": "Yahoo 股息率请求或校验失败",
                }
                for year in _recent_completed_years(10)
            ]
        rows = self._eligible_annual_dividend_rows(stock, rows)
        if not rows and self.market_type == db.DEFAULT_MARKET and self._listed_year(stock):
            return
        if rows:
            cleaned = []
            for row in rows:
                cleaned.append(
                    {
                        "market_type": self.market_type,
                        "code": row.get("code") or stock["code"],
                        "dividend_year": row.get("dividend_year"),
                        "dividend_yield": row.get("dividend_yield"),
                        "status": row.get("status") or "缺失",
                        "missing_reason": row.get("missing_reason") or "",
                        "source": source,
                        "updated_at": now,
                    }
                )
            db.upsert_many(conn, "annual_dividend_yields", self._table_rows(cleaned, ANNUAL_DIVIDEND_COLUMNS))
            if source_failed:
                stat.failed_count += 1
            else:
                stat.success_count += 1
            missing_rows = [row for row in cleaned if row["status"] == "缺失"]
            stat.missing_count += len(missing_rows)
            for row in missing_rows:
                self._missing(
                    stat,
                    stock["code"],
                    stock["name"],
                    f"{row['dividend_year']}年股息率",
                    source,
                    row["missing_reason"] or "历史股息率缺失",
                )
        else:
            stat.failed_count += 1
            stat.missing_count += 1
            self._missing(stat, stock["code"], stock["name"], "历史股息率", source, "未取得历史分红或价格")
    def _update_prospectus_supplements(self, conn, stocks: list[dict]) -> UpdateStat:
        stat = UpdateStat("招股说明书补数", self._now())
        if not stocks:
            self._report(conn, stat)
            return stat
        rows, source = self._call("fetch_prospectus_supplements", stocks)
        by_code = {row.get("code"): row for row in rows if row.get("code")}
        now = self._now()
        collected = {"business": [], "valuation": [], "metrics": []}
        for stock in stocks:
            row = by_code.get(stock["code"])
            if not row:
                self._record_prospectus_issue(conn, stat, stock, source, "数据源未返回招股说明书补数结果", now, failed=True)
                continue
            reason = str(row.get("reason") or "")
            if self._collect_prospectus_rows(conn, stock, row, now, collected):
                stat.success_count += 1
                db.clear_stock_data_issue(conn, self.market_type, stock["code"], "招股说明书")
            else:
                self._record_prospectus_issue(conn, stat, stock, source, reason or "招股说明书未解析到可用补数字段", now)
        self._save_prospectus_rows(conn, collected)
        self._report(conn, stat)
        return stat
    def _record_prospectus_issue(self, conn, stat: UpdateStat, stock: dict, source: str, reason: str, now: str, failed: bool = False) -> None:
        self._missing(stat, stock["code"], stock["name"], "招股说明书", source, reason)
        db.set_stock_data_issue(conn, self.market_type, stock["code"], "招股说明书", reason, source, now)
        stat.missing_count += 1
        if failed:
            stat.failed_count += 1
    def _collect_prospectus_rows(self, conn, stock: dict, row: dict, now: str, collected: dict[str, list[dict]]) -> bool:
        resolved = False
        if row.get("main_business") and row.get("main_business_source"):
            collected["business"].append(row)
            resolved = True
        valuation = self._prospectus_valuation_row(conn, stock, row, now)
        if valuation:
            collected["valuation"].append(valuation)
            resolved = True
        for metric in row.get("financial_metrics") or []:
            cleaned = self._valid_prospectus_metric(stock, metric, row)
            if cleaned:
                collected["metrics"].append(cleaned)
                resolved = True
        return resolved
    def _save_prospectus_rows(self, conn, collected: dict[str, list[dict]]) -> None:
        if collected["business"]:
            db.update_stock_main_businesses(conn, collected["business"], self.market_type)
            for row in collected["business"]:
                db.clear_stock_data_issue(conn, self.market_type, row["code"], "主营业务")
        if collected["valuation"]:
            db.upsert_many(conn, "valuation_snapshots", self._table_rows(collected["valuation"], VALUATION_COLUMNS))
            for row in collected["valuation"]:
                reason = row.get("_valuation_reason")
                if reason:
                    db.set_stock_data_issue(
                        conn,
                        self.market_type,
                        row["code"],
                        "当前估值",
                        reason,
                        row["source"],
                        row["updated_at"],
                    )
                else:
                    db.clear_stock_data_issue(conn, self.market_type, row["code"], "当前估值")
        if collected["metrics"]:
            db.upsert_many(conn, "financial_metrics", self._table_rows(collected["metrics"], METRIC_COLUMNS))
    def _update_prospectus_candidates(self, conn, today: date, limit: int | None = None) -> None:
        stocks = db.prospectus_candidate_stocks(conn, self.market_type, today, limit)
        if stocks:
            self._update_prospectus_supplements(conn, stocks)
    def _prospectus_valuation_row(self, conn, stock: dict, row: dict, now: str) -> dict | None:
        shares = _num(row.get("valuation_basis_shares") or row.get("post_ipo_shares"))
        basis_date = str(row.get("valuation_basis_date") or "")
        basis_source = str(row.get("valuation_basis_source") or "")
        source_prefixes = ("SEC/424B4/",) if self.market_type == US_MARKET else ("CN/Listing/", "CN/Prospectus/")
        if (
            not shares or shares <= 0 or not float(shares).is_integer()
            or basis_date != str(stock.get("listed_date") or "")
            or not basis_source.startswith(source_prefixes)
        ):
            return None
        existing = conn.execute(
            """
            SELECT *
            FROM valuation_snapshots
            WHERE market_type = ? AND code = ?
            ORDER BY trade_date DESC LIMIT 1
            """,
            (self.market_type, stock["code"]),
        ).fetchone()
        price = _num(row.get("latest_price"))
        trade_date = str(row.get("trade_date") or "")
        if not price or not trade_date:
            if existing and existing["latest_price"] is not None:
                trade_date = existing["trade_date"]
                price = _num(existing["latest_price"])
        if not price or not trade_date:
            daily = conn.execute(
                """
                SELECT trade_date, close
                FROM daily_bars
                WHERE market_type = ? AND code = ? AND close IS NOT NULL AND close > 0
                ORDER BY trade_date DESC LIMIT 1
                """,
                (self.market_type, stock["code"]),
            ).fetchone()
            if daily:
                trade_date = daily["trade_date"]
                price = _num(daily["close"])
        if not price:
            return None
        market_value = float(price) * float(shares)
        pe = row.get("pe")
        valuation_reason = ""
        if self.market_type == US_MARKET:
            pe, valuation_reason = self._us_pe(self._latest_us_metric(conn, stock["code"]), market_value)
        elif existing:
            pe = existing["pe"]
        return {
            "code": stock["code"],
            "market_type": self.market_type,
            "trade_date": trade_date,
            "total_market_value": market_value,
            "float_market_value": row.get("float_market_value") if row.get("float_market_value") is not None else (existing["float_market_value"] if existing else None),
            "pe": pe,
            "pb": row.get("pb") if row.get("pb") is not None else (existing["pb"] if existing else None),
            "ps": row.get("ps") if row.get("ps") is not None else (existing["ps"] if existing else None),
            "dividend_yield": row.get("dividend_yield") if row.get("dividend_yield") is not None else (existing["dividend_yield"] if existing else None),
            "latest_price": price,
            "valuation_basis_shares": int(shares),
            "valuation_basis_date": basis_date,
            "valuation_basis_source": basis_source,
            "source": basis_source + ("+Yahoo" if self.market_type == US_MARKET else "+AKShare"),
            "updated_at": now,
            "_valuation_reason": valuation_reason,
        }
    def _valid_prospectus_metric(self, stock: dict, metric: dict, row: dict) -> dict | None:
        report_period = str(metric.get("report_period") or "")
        currency = str(metric.get("report_currency") or "")
        accession = str(metric.get("report_accession") or row.get("prospectus_accession") or "")
        if not report_period or not currency or not accession:
            return None
        return {
            **{key: metric.get(key) for key in METRIC_COLUMNS if key not in ("market_type", "source", "updated_at")},
            "code": stock["code"],
            "market_type": self.market_type,
            "report_period": report_period,
            "report_accession": accession,
            "report_form": metric.get("report_form") or row.get("prospectus_form") or "",
            "report_currency": currency,
            "source": metric.get("source") or row.get("financial_source") or ("SEC/Prospectus" if self.market_type == US_MARKET else "CN/Prospectus"),
            "updated_at": self._now(),
        }
    def _repair_valuation_from_metrics(self, conn) -> None:
        annual_clause = db.annual_report_clause(self.market_type)
        rows = conn.execute(
            f"""
            WITH lm AS (
                SELECT code, MAX(report_period) AS report_period
                FROM financial_metrics
                WHERE market_type = ? AND report_period <= DATE('now'){annual_clause}
                GROUP BY code
            ),
            lv AS (
                SELECT code, MAX(trade_date) AS trade_date
                FROM valuation_snapshots
                WHERE market_type = ?
                GROUP BY code
            )
            SELECT v.code, v.trade_date, v.latest_price, v.total_market_value, v.pe,
                   m.total_shares, m.net_profit, m.eps
            FROM valuation_snapshots v
            JOIN lv ON lv.code = v.code AND lv.trade_date = v.trade_date
            LEFT JOIN lm ON lm.code = v.code
            LEFT JOIN financial_metrics m
              ON m.code = lm.code AND m.market_type = ? AND m.report_period = lm.report_period
            WHERE v.market_type = ?
            """,
            (self.market_type, self.market_type, self.market_type, self.market_type),
        ).fetchall()
        updates = []
        for row in rows:
            price = row["latest_price"]
            shares = row["total_shares"]
            profit = row["net_profit"]
            eps = row["eps"]
            market_value = row["total_market_value"]
            pe = row["pe"]
            if pe is not None and float(pe) <= 0:
                pe = None
            if market_value is None and self.market_type == db.DEFAULT_MARKET:
                if shares is None and profit not in (None, 0) and eps not in (None, 0):
                    shares = float(profit) / float(eps)
                market_value = self._market_value_from_price_and_shares(price, shares)
            if pe is None and self.market_type == db.DEFAULT_MARKET and price is not None and eps is not None and float(eps) > 0:
                pe = float(price) / float(eps)
            if pe is None and market_value is not None and profit is not None and float(profit) > 0:
                pe = float(market_value) / float(profit)
            if market_value is not None or pe is not None:
                updates.append((market_value, pe, row["code"], row["trade_date"], self.market_type))
        if updates:
            conn.executemany(
                "UPDATE valuation_snapshots SET total_market_value = ?, pe = ? WHERE code = ? AND trade_date = ? AND market_type = ?",
                updates,
            )
            conn.commit()
    def _market_value_from_price_and_shares(self, price, shares) -> float | None:
        if price is None or shares is None:
            return None
        price = float(price)
        shares = float(shares)
        if price <= 0 or shares <= 0:
            return None
        return price * shares
    def refresh_detail_data(self, conn, stock: dict) -> None:
        tasks = [
            ("股东", "fetch_shareholders", "shareholders", SHAREHOLDER_COLUMNS),
            ("最近公告新闻", "fetch_company_announcements", "company_announcements", COMPANY_ANNOUNCEMENT_COLUMNS),
        ]
        market_type = stock.get("market_type") or self.market_type
        code = stock["code"]
        for data_type, method, table, columns in tasks:
            if not db.detail_refresh_due(conn, market_type, code, data_type):
                continue
            ok, rows, source, error = self._call_detail_source(method, stock)
            now = self._now()
            if ok and rows:
                db.delete_detail_refresh_rows(conn, market_type, code, data_type)
                cleaned = [
                    {**row, "market_type": market_type, "source": row.get("source") or source, "updated_at": now}
                    for row in rows
                ]
                if table == "company_announcements":
                    db.upsert_company_announcements(conn, self._table_rows(cleaned, columns))
                else:
                    db.upsert_many(conn, table, self._table_rows(cleaned, columns))
                db.clear_stock_data_issue(conn, market_type, code, data_type)
                db.record_detail_refresh_success(conn, market_type, code, data_type, source, now)
                continue
            reason = error or "数据源返回空"
            if ok:
                db.delete_detail_refresh_rows(conn, market_type, code, data_type)
            db.set_stock_data_issue(conn, market_type, code, data_type, reason, source, now)
            db.record_detail_refresh_failure(conn, market_type, code, data_type, reason, source, now)
    def _update_by_stock(self, conn, stocks: list[dict], data_type: str, method: str, table: str, required: list[str]) -> UpdateStat:
        stat = UpdateStat(data_type, self._now())
        for stock in stocks:
            target = stock if method in {"fetch_shareholders", "fetch_company_announcements"} else stock["code"]
            rows, source = self._call(method, target)
            if rows:
                now = self._now()
                if table == "financial_metrics":
                    db.upsert_many(conn, table, self._clean_metrics(rows, source))
                else:
                    if self.market_type == US_MARKET and table == "dividends":
                        conn.execute(
                            "DELETE FROM dividends WHERE market_type = ? AND code = ?",
                            (US_MARKET, stock["code"]),
                        )
                        conn.commit()
                    cleaned = [
                        {**row, "market_type": self.market_type, "source": row.get("source") or source, "updated_at": now}
                        for row in rows
                    ]
                    if table == "company_announcements":
                        db.upsert_company_announcements(conn, self._table_rows(cleaned, COMPANY_ANNOUNCEMENT_COLUMNS))
                    elif table == "shareholders":
                        db.upsert_many(conn, table, self._table_rows(cleaned, SHAREHOLDER_COLUMNS))
                    else:
                        db.upsert_many(conn, table, cleaned)
                if table in {"shareholders", "company_announcements"}:
                    db.record_detail_refresh_success(conn, self.market_type, stock["code"], data_type, source, now)
                stat.success_count += 1
                for field in required:
                    if any(row.get(field) not in (None, "") for row in rows):
                        continue
                    stat.missing_count += 1
                    self._missing(stat, stock["code"], stock["name"], field, source, "字段为空")
            else:
                stat.failed_count += 1
                stat.missing_count += 1
                self._missing(stat, stock["code"], stock["name"], "全部字段", source, "未取得数据")
                if table in {"shareholders", "company_announcements"}:
                    now = self._now()
                    db.set_stock_data_issue(conn, self.market_type, stock["code"], data_type, "未取得数据", source, now)
                    db.record_detail_refresh_failure(conn, self.market_type, stock["code"], data_type, "未取得数据", source, now)
        self._report(conn, stat)
        return stat


_US_COORDINATOR_LOCK = threading.Lock()


class UsUpdateCoordinator:
    def __init__(
        self,
        db_path: str | Path = db.DEFAULT_DB,
        sources: list | None = None,
        now: datetime | None = None,
        batch_size: int = PAGE_REFRESH_LIMIT,
        minimum_stock_pool: int = US_STOCK_POOL_MIN,
    ) -> None:
        self.db_path = Path(db_path)
        self.now = now or datetime.now()
        self.today = self.now.date()
        self.batch_size = batch_size
        self.minimum_stock_pool = minimum_stock_pool
        self.runner = UpdateRunner(db_path=self.db_path, sources=sources, market_type=US_MARKET)

    def _iso(self, value: datetime | None = None) -> str:
        return (value or self.now).isoformat(timespec="seconds")

    def _next_day(self) -> str:
        return (self.now + timedelta(days=1)).isoformat(timespec="seconds")

    def _next_week(self) -> str:
        return (self.now + timedelta(days=7)).isoformat(timespec="seconds")

    def _next_report_check(self, report_period: str) -> str:
        report_date = date.fromisoformat(report_period)
        try:
            next_year = report_date.replace(year=report_date.year + 1)
        except ValueError:
            next_year = report_date.replace(year=report_date.year + 1, day=28)
        return datetime.combine(next_year + timedelta(days=120), datetime.min.time()).isoformat(timespec="seconds")

    def run_until_idle(self) -> bool:
        ran = False
        while self.run_once():
            ran = True
            if not self.has_due_tasks():
                break
        return ran

    def run_once(self) -> bool:
        if not _US_COORDINATOR_LOCK.acquire(blocking=False):
            return False
        lock_handle = None
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            lock_handle = (self.db_path.parent / "us_update.lock").open("a+")
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            conn = db.connect(self.db_path)
            try:
                db.init_schema(conn)
                self._ensure_tasks(conn)
                self._run_global_task(conn, "stock_pool")
                self._ensure_tasks(conn)
                self._process_daily_bars(conn)
                self._run_global_task(conn, "current_valuation")
                self._process_listed_date_repairs(conn)
                self._ensure_tasks(conn)
                self._process_annual_reports(conn)
                self._process_prospectus_supplements(conn)
                self._process_main_business_backlog(conn)
                self._ensure_tasks(conn)
                self._process_annual_valuations(conn)
                self._process_annual_dividends(conn)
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
            _US_COORDINATOR_LOCK.release()

    def has_due_tasks(self) -> bool:
        conn = db.connect(self.db_path)
        try:
            db.init_schema(conn)
            return bool(
                conn.execute(
                    """
                    SELECT 1
                    FROM us_update_tasks
                    WHERE (
                        status IN ('pending', 'failed', 'waiting_report')
                        OR (status = 'completed' AND data_type IN ('stock_pool', 'current_valuation', 'daily_bars'))
                    )
                      AND (next_run_at IS NULL OR next_run_at <= ?)
                    LIMIT 1
                    """,
                    (self._iso(),),
                ).fetchone()
            )
        finally:
            conn.close()

    def _set_task(
        self,
        conn,
        code: str,
        target_year: int,
        data_type: str,
        status: str,
        next_run_at: str | None,
        report_period: str = "",
        error: str = "",
    ) -> None:
        completed_at = self._iso() if status in ("completed", "stopped") else None
        conn.execute(
            """
            INSERT INTO us_update_tasks
                (code, target_year, data_type, status, report_period, next_run_at, error, completed_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code, target_year, data_type) DO UPDATE SET
                status = excluded.status,
                report_period = CASE
                    WHEN excluded.report_period = '' THEN us_update_tasks.report_period
                    ELSE excluded.report_period
                END,
                next_run_at = excluded.next_run_at,
                error = excluded.error,
                completed_at = excluded.completed_at,
                updated_at = excluded.updated_at
            """,
            (code, target_year, data_type, status, report_period, next_run_at, error, completed_at, self._iso()),
        )
        conn.commit()

    def _ensure_tasks(self, conn) -> None:
        now = self._iso()
        conn.executemany(
            """
            INSERT OR IGNORE INTO us_update_tasks
                (code, target_year, data_type, status, report_period, next_run_at, error, updated_at)
            VALUES ('*', 0, ?, 'pending', '', ?, '', ?)
            """,
            [("stock_pool", now, now), ("current_valuation", now, now)],
        )
        stocks = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM stocks WHERE market_type = ? AND status = '正常上市' ORDER BY code",
                (US_MARKET,),
            ).fetchall()
        ]
        metrics_by_code: dict[str, list[dict]] = {}
        for row in conn.execute(
            "SELECT * FROM financial_metrics WHERE market_type = ? ORDER BY code, report_period DESC",
            (US_MARKET,),
        ).fetchall():
            metrics_by_code.setdefault(row["code"], []).append(dict(row))
        valuations = {
            (row["code"], row["report_period"])
            for row in conn.execute(
                """
                SELECT m.code, m.report_period
                FROM financial_metrics m
                JOIN valuation_snapshots v
                  ON v.market_type = m.market_type
                 AND v.code = m.code
                 AND v.trade_date <= m.report_period
                 AND v.trade_date >= DATE(m.report_period, '-14 days')
                WHERE m.market_type = ? AND v.total_market_value IS NOT NULL
                  AND (m.net_profit <= 0 OR v.pe IS NOT NULL)
                """,
                (US_MARKET,),
            ).fetchall()
        }
        dividends = {
            (row["code"], int(row["dividend_year"]))
            for row in conn.execute(
                "SELECT code, dividend_year FROM annual_dividend_yields WHERE market_type = ?",
                (US_MARKET,),
            ).fetchall()
        }
        for stock in stocks:
            code = stock["code"]
            metrics = metrics_by_code.get(code, [])
            latest_period = metrics[0]["report_period"] if metrics else ""
            report_task = conn.execute(
                "SELECT * FROM us_update_tasks WHERE code = ? AND target_year = 0 AND data_type = 'annual_report'",
                (code,),
            ).fetchone()
            if not report_task:
                status = "stopped" if latest_period else "pending"
                next_run = self._next_report_check(latest_period) if latest_period else now
                self._set_task(conn, code, 0, "annual_report", status, next_run, latest_period)
            elif latest_period and latest_period > str(report_task["report_period"] or ""):
                self._set_task(conn, code, 0, "annual_report", "stopped", self._next_report_check(latest_period), latest_period)
            elif report_task["status"] == "stopped" and report_task["next_run_at"] and report_task["next_run_at"] <= now:
                self._set_task(conn, code, 0, "annual_report", "pending", now, latest_period)
            conn.execute(
                """
                INSERT OR IGNORE INTO us_update_tasks
                    (code, target_year, data_type, status, report_period, next_run_at, error, updated_at)
                VALUES (?, 0, 'daily_bars', 'pending', '', ?, '', ?)
                """,
                (code, now, now),
            )
            listed_year = db.us_trusted_listed_year(conn, code, stock.get("listed_date"))
            first_report_year = min((int(row["report_period"][:4]) for row in metrics), default=None)
            history_start = max(year for year in (listed_year, first_report_year) if year is not None) if listed_year or first_report_year else None
            if history_start:
                conn.execute(
                    "DELETE FROM financial_metrics WHERE market_type = ? AND code = ? AND CAST(substr(report_period, 1, 4) AS INTEGER) < ?",
                    (US_MARKET, code, history_start),
                )
                conn.execute(
                    "DELETE FROM annual_dividend_yields WHERE market_type = ? AND code = ? AND dividend_year < ?",
                    (US_MARKET, code, history_start),
                )
                conn.execute(
                    "DELETE FROM valuation_snapshots WHERE market_type = ? AND code = ? AND CAST(substr(trade_date, 1, 4) AS INTEGER) < ?",
                    (US_MARKET, code, history_start),
                )
            for metric in metrics:
                period = metric["report_period"]
                year = int(period[:4])
                status = "completed" if (code, period) in valuations else "pending"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO us_update_tasks
                        (code, target_year, data_type, status, report_period, next_run_at, error, completed_at, updated_at)
                    VALUES (?, ?, 'annual_valuation', ?, ?, ?, '', ?, ?)
                    """,
                    (code, year, status, period, now if status == "pending" else None, now if status == "completed" else None, now),
                )
            if history_start:
                first_year = max(history_start, self.today.year - 10)
                for year in range(first_year, self.today.year):
                    status = "completed" if (code, year) in dividends else "pending"
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO us_update_tasks
                            (code, target_year, data_type, status, report_period, next_run_at, error, completed_at, updated_at)
                        VALUES (?, ?, 'annual_dividend_yield', ?, '', ?, '', ?, ?)
                        """,
                        (code, year, status, now if status == "pending" else None, now if status == "completed" else None, now),
                    )
        conn.execute(
            """
            DELETE FROM us_update_tasks
            WHERE data_type IN ('annual_valuation', 'annual_dividend_yield')
              AND EXISTS (
                SELECT 1 FROM stocks s
                WHERE s.market_type = ? AND s.code = us_update_tasks.code
                  AND COALESCE(s.listed_date, '') <> ''
                  AND NOT EXISTS (
                    SELECT 1
                    FROM financial_metrics m
                    WHERE m.market_type = s.market_type AND m.code = s.code AND m.report_period = s.listed_date
                  )
                  AND NOT EXISTS (
                    SELECT 1
                    FROM (
                      SELECT MIN(d.trade_date) AS first_trade
                      FROM daily_bars d
                      WHERE d.market_type = s.market_type AND d.code = s.code
                    ) d
                    WHERE d.first_trade IS NOT NULL AND s.listed_date > d.first_trade
                  )
                  AND CAST(substr(s.listed_date, 1, 4) AS INTEGER) > us_update_tasks.target_year
              )
            """,
            (US_MARKET,),
        )
        conn.commit()

    def _process_listed_date_repairs(self, conn) -> None:
        codes = db.us_listed_date_repair_codes(conn, self.batch_size)
        if not codes:
            return
        db.clear_invalid_us_listed_dates(conn, codes, self._iso())
        marks = ",".join("?" for _ in codes)
        stocks = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT *
                FROM stocks
                WHERE market_type = ? AND status = '正常上市' AND code IN ({marks})
                ORDER BY code
                """,
                (US_MARKET, *codes),
            ).fetchall()
        ]
        if not stocks:
            return
        self.runner._update_us_profiles(conn, stocks)
        self.runner._update_latest_metrics_batch(conn, stocks, years=10)
        latest = {
            row["code"]: row["latest_period"] or ""
            for row in conn.execute(
                f"""
                SELECT code, MAX(report_period) AS latest_period
                FROM financial_metrics
                WHERE market_type = ? AND code IN ({marks})
                GROUP BY code
                """,
                (US_MARKET, *codes),
            ).fetchall()
        }
        for stock in stocks:
            period = latest.get(stock["code"], "")
            if period:
                self._set_task(conn, stock["code"], 0, "annual_report", "stopped", self._next_report_check(period), period)

    def _task_due(self, conn, data_type: str, statuses: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" for _ in statuses)
        limit = self.batch_size * 10 if data_type in ("annual_valuation", "annual_dividend_yield") else self.batch_size
        return [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT t.*, s.name, s.cik, s.listed_date, s.market, s.status AS stock_status
                FROM us_update_tasks t
                JOIN stocks s ON s.market_type = ? AND s.code = t.code AND s.status = '正常上市'
                WHERE t.data_type = ? AND t.status IN ({marks})
                  AND (t.next_run_at IS NULL OR t.next_run_at <= ?)
                ORDER BY t.code, t.target_year
                LIMIT ?
                """,
                (US_MARKET, data_type, *statuses, self._iso(), limit),
            ).fetchall()
        ]

    def _source_call(self, method: str, *args) -> tuple[bool, list[dict], str, str]:
        errors = []
        found = False
        for source in self.runner.sources:
            func = getattr(source, method, None)
            if not func:
                continue
            found = True
            try:
                return True, list(func(*args) or []), source.name, ""
            except Exception as exc:
                errors.append(f"{source.name}: {exc}")
        return False, [], self.runner.sources[0].name if self.runner.sources else "无可用数据源", "; ".join(errors) or ("无可用数据源" if not found else "数据源失败")
    def _failure_state(self, error: str) -> tuple[str, str | None]:
        if "HTTP Error 400" in error or "HTTP Error 404" in error:
            return "stopped", None
        return "failed", self._next_day()

    def _run_global_task(self, conn, data_type: str) -> None:
        task = conn.execute(
            """
            SELECT * FROM us_update_tasks
            WHERE code = '*' AND target_year = 0 AND data_type = ?
              AND status IN ('pending', 'failed', 'completed')
              AND (next_run_at IS NULL OR next_run_at <= ?)
            """,
            (data_type, self._iso()),
        ).fetchone()
        if not task:
            return
        if data_type == "stock_pool":
            stocks, stat = self.runner._load_stock_pool(conn, None)
            passed = len(stocks) >= self.minimum_stock_pool
            error = "" if passed else f"股票池不完整：取得 {len(stocks)}"
            self._set_task(conn, "*", 0, data_type, "completed" if passed else "failed", self._next_day(), error=error)
            return
        daily_due = conn.execute(
            """
            SELECT 1 FROM us_update_tasks
            WHERE data_type = 'daily_bars' AND status IN ('pending', 'failed', 'completed')
              AND (next_run_at IS NULL OR next_run_at <= ?)
            LIMIT 1
            """,
            (self._iso(),),
        ).fetchone()
        if daily_due:
            return
        stocks = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM stocks WHERE market_type = ? AND status = '正常上市' ORDER BY code",
                (US_MARKET,),
            ).fetchall()
        ]
        stopped_codes = {
            row["code"]
            for row in conn.execute(
                """
                SELECT code FROM us_update_tasks
                WHERE data_type = 'daily_bars' AND status = 'stopped'
                  AND (error LIKE '%HTTP Error 400%' OR error LIKE '%HTTP Error 404%')
                """
            ).fetchall()
        }
        stocks = [stock for stock in stocks if stock["code"] not in stopped_codes]
        stat = self.runner._update_valuation(conn, stocks)
        error = "" if stat.failed_count == 0 else f"已尝试全市场，失败 {stat.failed_count} 项"
        self._set_task(conn, "*", 0, data_type, "completed", self._next_day(), error=error)

    def _process_annual_reports(self, conn) -> None:
        tasks = self._task_due(conn, "annual_report", ("pending", "failed", "waiting_report"))
        if not tasks:
            return
        stat = UpdateStat("美股逐股年报检查", self.runner._now())
        profile_stocks = [dict(task) for task in tasks if not task.get("listed_date")]
        business_stocks = []
        latest_by_code = {
            task["code"]: (
                conn.execute(
                    "SELECT MAX(report_period) FROM financial_metrics WHERE market_type = ? AND code = ?",
                    (US_MARKET, task["code"]),
                ).fetchone()[0]
                or ""
            )
            for task in tasks
        }
        requests = []
        for task in tasks:
            code = task["code"]
            latest_period = latest_by_code[code]
            if latest_period and self._next_report_check(latest_period) > self._iso():
                self._set_task(conn, code, 0, "annual_report", "stopped", self._next_report_check(latest_period), latest_period)
                continue
            method = "fetch_latest_annual_submission" if latest_period else "fetch_stock_financial_metrics"
            args = (dict(task),) if latest_period else (dict(task), 10)
            requests.append((task, latest_period, method, args))
        with ThreadPoolExecutor(max_workers=20) as pool:
            futures = {
                pool.submit(self._source_call, method, *args): (task, latest_period, method)
                for task, latest_period, method, args in requests
            }
            facts_requests = []
            for future in as_completed(futures):
                task, latest_period, method = futures[future]
                ok, rows, source, error = future.result()
                if method == "fetch_latest_annual_submission":
                    if not ok:
                        status, next_run = self._failure_state(error)
                        self._set_task(conn, task["code"], 0, "annual_report", status, next_run, latest_period, error)
                        stat.failed_count += 1
                        continue
                    newest = rows[0].get("report_period") if rows else ""
                    if not newest or newest <= latest_period:
                        self._set_task(conn, task["code"], 0, "annual_report", "waiting_report", self._next_week(), latest_period)
                        stat.missing_count += 1
                        continue
                    facts_requests.append((task, latest_period))
                    continue
                if self._save_report_result(conn, stat, task, latest_period, ok, rows, source, error):
                    profile_stocks.append(dict(task))
                    business_stocks.append(dict(task))
            facts_futures = {
                pool.submit(self._source_call, "fetch_stock_financial_metrics", dict(task), 10): (task, latest_period)
                for task, latest_period in facts_requests
            }
            for future in as_completed(facts_futures):
                task, latest_period = facts_futures[future]
                if self._save_report_result(conn, stat, task, latest_period, *future.result()):
                    profile_stocks.append(dict(task))
                    business_stocks.append(dict(task))
        self.runner._report(conn, stat)
        if profile_stocks:
            unique_profiles = {stock["code"]: stock for stock in profile_stocks}
            self.runner._update_us_profiles(conn, list(unique_profiles.values()))
        if business_stocks:
            unique_businesses = {stock["code"]: stock for stock in business_stocks}
            self.runner._update_main_businesses(conn, list(unique_businesses.values()))
    def _process_prospectus_supplements(self, conn) -> None:
        self.runner._update_prospectus_candidates(conn, self.today, self.batch_size)
    def _process_main_business_backlog(self, conn) -> None:
        stocks = [
            dict(row)
            for row in conn.execute(
                """
                SELECT *
                FROM stocks
                WHERE market_type = ? AND status = '正常上市'
                ORDER BY code
                """,
                (US_MARKET,),
            ).fetchall()
        ]
        pending = self.runner._us_main_business_pending(conn, stocks, self.batch_size, self.today)
        if pending:
            self.runner._update_main_businesses(conn, pending)

    def _save_report_result(
        self,
        conn,
        stat: UpdateStat,
        task: dict,
        latest_period: str,
        ok: bool,
        rows: list[dict],
        source: str,
        error: str,
    ) -> bool:
        code = task["code"]
        if not ok:
            status, next_run = self._failure_state(error)
            self._set_task(conn, code, 0, "annual_report", status, next_run, latest_period, error)
            stat.failed_count += 1
            return False
        rows = [
            row
            for row in rows
            if row.get("code") == code
            and row.get("report_period")
            and row.get("report_accession")
            and row.get("report_form") in {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
            and row["report_period"] <= self.today.isoformat()
            and (not latest_period or row["report_period"] > latest_period)
        ]
        if not rows:
            reason = "未取得正式全年年报" if not latest_period else "新年报缺少有效全年事实"
            self._set_task(conn, code, 0, "annual_report", "waiting_report", self._next_week(), latest_period, reason)
            self.runner._missing(stat, code, task["name"], "正式年报", source, reason)
            stat.missing_count += 1
            return False
        self.runner._remove_replaced_us_periods(conn, rows)
        db.upsert_many(conn, "financial_metrics", self.runner._clean_metrics(rows, source))
        self.runner._save_us_standard_statements(conn, rows, source)
        db.clear_stock_data_issue(conn, US_MARKET, code, "年报财务")
        new_period = max(row["report_period"] for row in rows)
        self._set_task(conn, code, 0, "annual_report", "stopped", self._next_report_check(new_period), new_period)
        for field in CORE_FIELDS:
            if any(row.get(field) not in (None, "") for row in rows):
                continue
            self.runner._missing(stat, code, task["name"], field, source, "字段为空")
            stat.missing_count += 1
        if not any(row.get("_statements") for row in rows):
            self.runner._missing(stat, code, task["name"], "三大报表", source, "SEC正式年报无可可靠映射的标准报表字段")
            stat.missing_count += 1
        self.runner._missing(stat, code, task["name"], "股东", source, "SEC 无统一结构化同口径股东数据")
        stat.missing_count += 1
        stat.success_count += 1
        return True

    def _process_annual_valuations(self, conn) -> None:
        tasks = self._task_due(conn, "annual_valuation", ("pending", "failed"))
        if not tasks:
            return
        stat = UpdateStat("美股年度估值后台补齐", self.runner._now())
        grouped: dict[str, list[tuple[dict, dict]]] = {}
        for task in tasks:
            metric_row = conn.execute(
                "SELECT * FROM financial_metrics WHERE market_type = ? AND code = ? AND report_period = ?",
                (US_MARKET, task["code"], task["report_period"]),
            ).fetchone()
            metric = dict(metric_row) if metric_row else {}
            missing = [
                label
                for field, label in (
                    ("report_accession", "报告 accession"),
                    ("report_form", "报告表单"),
                    ("period_end_shares", "期末股数"),
                )
                if metric.get(field) in (None, "")
            ]
            if missing:
                reason = "缺少" + "、".join(missing)
                self._set_task(conn, task["code"], task["target_year"], "annual_valuation", "completed", None, task["report_period"], reason)
                self.runner._missing(stat, task["code"], task["name"], f"{task['target_year']}年年度估值", "SEC/Yahoo", reason)
                stat.missing_count += 1
                continue
            grouped.setdefault(task["code"], []).append((task, metric))
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(self._source_call, "fetch_annual_valuations", code, [metric for _, metric in items]): (code, items)
                for code, items in grouped.items()
            }
            for future in as_completed(futures):
                code, items = futures[future]
                ok, rows, source, error = future.result()
                if not ok:
                    status, next_run = self._failure_state(error)
                    for task, _ in items:
                        self._set_task(conn, code, task["target_year"], "annual_valuation", status, next_run, task["report_period"], error)
                        stat.failed_count += 1
                    continue
                valid_rows = [row for row in rows if row.get("total_market_value") is not None]
                if valid_rows:
                    now = self._iso()
                    db.upsert_many(
                        conn,
                        "valuation_snapshots",
                        self.runner._table_rows(
                            [{**row, "market_type": US_MARKET, "source": source, "updated_at": now} for row in valid_rows],
                            VALUATION_COLUMNS,
                        ),
                    )
                for task, metric in items:
                    value_row = conn.execute(
                        """
                        SELECT total_market_value, pe FROM valuation_snapshots
                        WHERE market_type = ? AND code = ?
                          AND trade_date <= ? AND trade_date >= DATE(?, '-14 days')
                          AND total_market_value IS NOT NULL
                        ORDER BY trade_date DESC LIMIT 1
                        """,
                        (US_MARKET, code, task["report_period"], task["report_period"]),
                    ).fetchone()
                    if value_row:
                        reason = ""
                        if value_row["pe"] is None:
                            reason = (
                                "净利润非正，PE 不适用"
                                if metric.get("net_profit") is not None and float(metric["net_profit"]) <= 0
                                else "财务报告币种不是 USD 或净利润缺失，PE 无法计算"
                            )
                        self._set_task(conn, code, task["target_year"], "annual_valuation", "completed", None, task["report_period"], reason)
                        stat.success_count += 1
                        continue
                    reason = "缺少有效报告证据、期末股数、Yahoo USD 收盘价或拆股依据"
                    self._set_task(conn, code, task["target_year"], "annual_valuation", "completed", None, task["report_period"], reason)
                    self.runner._missing(stat, code, task["name"], f"{task['target_year']}年年度估值", source, reason)
                    stat.missing_count += 1
        self.runner._report(conn, stat)

    def _process_annual_dividends(self, conn) -> None:
        tasks = self._task_due(conn, "annual_dividend_yield", ("pending", "failed"))
        if not tasks:
            return
        grouped: dict[str, list[dict]] = {}
        for task in tasks:
            grouped.setdefault(task["code"], []).append(task)
        stat = UpdateStat("美股年度股息率后台补齐", self.runner._now())
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(self._fetch_us_dividend_bundle, code): (code, code_tasks)
                for code, code_tasks in grouped.items()
            }
            for future in as_completed(futures):
                code, code_tasks = futures[future]
                (ok, rows, source, error), (details_ok, detail_rows, detail_source, _) = future.result()
                if not ok:
                    status, next_run = self._failure_state(error)
                    missing_rows = []
                    for task in code_tasks:
                        missing_rows.append(
                            {
                                "market_type": US_MARKET,
                                "code": code,
                                "dividend_year": task["target_year"],
                                "dividend_yield": None,
                                "status": "缺失",
                                "missing_reason": error or "Yahoo 股息率请求或校验失败",
                                "source": source,
                                "updated_at": self._iso(),
                            }
                        )
                        self._set_task(conn, code, task["target_year"], "annual_dividend_yield", status, next_run, error=error)
                        stat.failed_count += 1
                    db.upsert_many(conn, "annual_dividend_yields", self.runner._table_rows(missing_rows, ANNUAL_DIVIDEND_COLUMNS))
                    continue
                stock = code_tasks[0]
                rows = self.runner._eligible_annual_dividend_rows(stock, rows)
                rows_by_year = {int(row["dividend_year"]): row for row in rows}
                cleaned = []
                for task in code_tasks:
                    year = int(task["target_year"])
                    row = rows_by_year.get(year)
                    if row is None:
                        row = {
                            "code": code,
                            "dividend_year": year,
                            "dividend_yield": None,
                            "status": "缺失",
                            "missing_reason": "缺少分红明细",
                        }
                    cleaned.append(
                        {
                            "market_type": US_MARKET,
                            "code": code,
                            "dividend_year": year,
                            "dividend_yield": row.get("dividend_yield"),
                            "status": row.get("status") or "缺失",
                            "missing_reason": row.get("missing_reason") or "",
                            "source": source,
                            "updated_at": self._iso(),
                        }
                    )
                db.upsert_many(conn, "annual_dividend_yields", self.runner._table_rows(cleaned, ANNUAL_DIVIDEND_COLUMNS))
                for row in cleaned:
                    reason = row["missing_reason"] if row["status"] in ("缺失", "异常") else ""
                    self._set_task(conn, code, int(row["dividend_year"]), "annual_dividend_yield", "completed", None, error=reason)
                    if reason:
                        self.runner._missing(stat, code, stock["name"], f"{row['dividend_year']}年股息率", source, reason)
                        stat.missing_count += 1
                    else:
                        stat.success_count += 1
                if details_ok and detail_rows:
                    conn.execute("DELETE FROM dividends WHERE market_type = ? AND code = ?", (US_MARKET, code))
                    conn.commit()
                    db.upsert_many(
                        conn,
                        "dividends",
                        [{**row, "market_type": US_MARKET, "source": detail_source, "updated_at": self._iso()} for row in detail_rows],
                    )
        self.runner._report(conn, stat)

    def _fetch_us_dividend_bundle(self, code: str) -> tuple[tuple[bool, list[dict], str, str], tuple[bool, list[dict], str, str]]:
        return self._source_call("fetch_annual_dividend_yields", code, 10), self._source_call("fetch_dividends", code)

    def _process_daily_bars(self, conn) -> None:
        tasks = self._task_due(conn, "daily_bars", ("pending", "failed", "completed"))
        if not tasks:
            return
        stat = UpdateStat("日K", self.runner._now())
        start = (self.today - timedelta(days=365 * 3 + 10)).strftime("%Y%m%d")
        end = self.today.strftime("%Y%m%d")
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(self._source_call, "fetch_daily_bars", task["code"], start, end): task
                for task in tasks
            }
            for future in as_completed(futures):
                task = futures[future]
                ok, rows, source, error = future.result()
                if ok and rows:
                    conn.execute("DELETE FROM daily_bars WHERE market_type = ? AND code = ?", (US_MARKET, task["code"]))
                    conn.commit()
                    db.upsert_many(
                        conn,
                        "daily_bars",
                        [{**row, "market_type": US_MARKET, "source": source, "updated_at": self._iso()} for row in rows],
                    )
                    self._set_task(conn, task["code"], 0, "daily_bars", "completed", self._next_day())
                    stat.success_count += 1
                    continue
                reason = error or "未取得近3年日K"
                status, next_run = self._failure_state(reason)
                self._set_task(conn, task["code"], 0, "daily_bars", status, next_run, error=reason)
                self.runner._missing(stat, task["code"], task["name"], "近3年日K", source, reason)
                stat.failed_count += 1
                stat.missing_count += 1
        self.runner._report(conn, stat)


def _run_markets(db_path: str | Path, limit: int | None, market_type: str | None, incremental: bool) -> dict:
    markets = [market_type] if market_type else [db.DEFAULT_MARKET, US_MARKET]
    summary = {}
    for market in markets:
        if market == US_MARKET:
            coordinator = UsUpdateCoordinator(db_path=db_path, batch_size=limit or PAGE_REFRESH_LIMIT)
            coordinator.run_until_idle()
            conn = db.connect(db_path)
            try:
                counts = db.us_task_counts(conn)
            finally:
                conn.close()
            summary[f"{US_MARKET}-后台任务"] = UpdateStat(
                "后台任务",
                datetime.now().isoformat(timespec="seconds"),
                success_count=counts["completed"] + counts["stopped"],
                failed_count=counts["failed"],
                missing_count=counts["waiting_report"],
            )
            continue
        runner = UpdateRunner(db_path=db_path, market_type=market)
        result = runner.refresh_incremental(limit=limit) if incremental else runner.refresh(limit=limit)
        for key, stat in result.items():
            summary[key if market == db.DEFAULT_MARKET else f"{market}-{key}"] = stat
    return summary
def refresh_stock_detail_data(conn, stock: dict, sources: list | None = None) -> None:
    market_type = stock.get("market_type") or db.DEFAULT_MARKET
    UpdateRunner(sources=sources, market_type=market_type).refresh_detail_data(conn, stock)
def run_update(
    db_path: str | Path = db.DEFAULT_DB,
    limit: int | None = None,
    market_type: str | None = None,
    incremental: bool = False,
) -> dict:
    return _run_markets(db_path, limit, market_type, incremental)
def run_bootstrap(
    db_path: str | Path = db.DEFAULT_DB,
    limit: int | None = None,
    market_type: str | None = None,
) -> dict:
    markets = [market_type] if market_type else [db.DEFAULT_MARKET, US_MARKET]
    summary = {}
    for market in markets:
        if market == US_MARKET:
            coordinator = UsUpdateCoordinator(db_path=db_path, batch_size=limit or PAGE_REFRESH_LIMIT)
            coordinator.run_until_idle()
            conn = db.connect(db_path)
            try:
                counts = db.us_task_counts(conn)
            finally:
                conn.close()
            summary[f"{US_MARKET}-后台任务"] = UpdateStat(
                "后台任务",
                datetime.now().isoformat(timespec="seconds"),
                success_count=counts["completed"] + counts["stopped"],
                failed_count=counts["failed"],
                missing_count=counts["waiting_report"],
            )
            continue
        result = UpdateRunner(db_path=db_path, market_type=market).bootstrap(limit=limit)
        for key, stat in result.items():
            summary[key if market == db.DEFAULT_MARKET else f"{market}-{key}"] = stat
    return summary
