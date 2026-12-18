from __future__ import annotations
import sqlite3
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from .fields import FILTER_FIELDS, FINANCIAL_FILTERS, SORT_FIELDS
from .market_config import DEFAULT_MARKET
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "data" / "stockdata.sqlite"
def _filter_float(value: object) -> float | None:
    try:
        text = str(value).replace("%", "").replace(",", "").strip()
        if text == "":
            return None
        return float(text)
    except Exception:
        return None
def _filter_threshold(field: str, value: object) -> float | None:
    return _filter_float(value)
def is_annual_report_period(market_type: str, report_period: str | None) -> bool:
    if market_type != DEFAULT_MARKET:
        return True
    return str(report_period or "").endswith("-12-31")
def annual_report_clause(market_type: str, alias: str = "") -> str:
    if market_type != DEFAULT_MARKET:
        return ""
    prefix = f"{alias}." if alias else ""
    return f" AND substr({prefix}report_period, 6, 5) = '12-31'"
def connect(path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn
def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS stocks (
            code TEXT PRIMARY KEY,
            market_type TEXT NOT NULL DEFAULT 'A股',
            name TEXT NOT NULL,
            name_cn TEXT,
            market TEXT NOT NULL,
            status TEXT NOT NULL,
            industry TEXT NOT NULL,
            main_business TEXT,
            main_business_report_period TEXT,
            main_business_revenue REAL,
            main_business_currency TEXT,
            main_business_source TEXT,
            main_business_checked_period TEXT,
            listed_date TEXT,
            cik TEXT,
            source_rank INTEGER,
            profile_updated_at TEXT,
            profile_report_period TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS daily_bars (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            trade_date TEXT NOT NULL,
            open REAL NOT NULL,
            close REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            volume REAL NOT NULL,
            amount REAL NOT NULL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE IF NOT EXISTS financial_metrics (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            report_period TEXT NOT NULL,
            roe REAL,
            roa REAL,
            gross_margin REAL,
            net_margin REAL,
            revenue_yoy REAL,
            net_profit_yoy REAL,
            debt_asset_ratio REAL,
            receivable_days REAL,
            dividend_yield REAL,
            total_revenue REAL,
            net_profit REAL,
            operating_cash_flow REAL,
            cashflow_net_profit_ratio REAL,
            total_shares REAL,
            period_end_shares REAL,
            eps REAL,
            bvps REAL,
            report_accession TEXT,
            report_form TEXT,
            report_currency TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, report_period)
        );
        CREATE TABLE IF NOT EXISTS financial_statements (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            report_period TEXT NOT NULL,
            statement_type TEXT NOT NULL,
            field_name TEXT NOT NULL,
            field_value REAL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, report_period, statement_type, field_name)
        );
        CREATE TABLE IF NOT EXISTS valuation_snapshots (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            trade_date TEXT NOT NULL,
            total_market_value REAL,
            float_market_value REAL,
            pe REAL,
            pb REAL,
            ps REAL,
            dividend_yield REAL,
            latest_price REAL,
            valuation_basis_shares INTEGER,
            valuation_basis_date TEXT,
            valuation_basis_source TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE IF NOT EXISTS shareholders (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            report_period TEXT NOT NULL,
            holder_type TEXT NOT NULL,
            holder_name TEXT NOT NULL,
            shares REAL,
            ratio REAL,
            shares_change REAL,
            ratio_change REAL,
            change_direction TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, report_period, holder_type, holder_name)
        );
        CREATE TABLE IF NOT EXISTS company_announcements (
            market_type TEXT NOT NULL DEFAULT 'A股',
            code TEXT NOT NULL,
            announcement_date TEXT NOT NULL,
            title TEXT NOT NULL,
            category TEXT,
            url TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (market_type, code, announcement_date, title)
        );
        CREATE TABLE IF NOT EXISTS dividends (
            code TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            announcement_date TEXT NOT NULL,
            plan TEXT,
            record_date TEXT,
            ex_date TEXT,
            dividend_yield REAL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, announcement_date)
        );
        CREATE TABLE IF NOT EXISTS annual_dividend_yields (
            market_type TEXT NOT NULL DEFAULT 'A股',
            code TEXT NOT NULL,
            dividend_year INTEGER NOT NULL,
            dividend_yield REAL,
            status TEXT NOT NULL,
            missing_reason TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (market_type, code, dividend_year)
        );
        CREATE TABLE IF NOT EXISTS a_share_year_tasks (
            code TEXT NOT NULL,
            year INTEGER NOT NULL,
            data_type TEXT NOT NULL CHECK (data_type IN ('annual_report', 'annual_valuation', 'annual_dividend_yield')),
            status TEXT NOT NULL CHECK (status IN ('waiting_report', 'pending', 'failed', 'completed')),
            next_retry_date TEXT,
            error TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, year, data_type)
        );
        CREATE TRIGGER IF NOT EXISTS validate_a_share_year_task_insert
        BEFORE INSERT ON a_share_year_tasks
        WHEN NOT (
            (NEW.data_type = 'annual_report' AND NEW.status IN ('waiting_report', 'completed'))
            OR
            (NEW.data_type IN ('annual_valuation', 'annual_dividend_yield') AND NEW.status IN ('pending', 'failed', 'completed'))
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid A-share year task state');
        END;
        CREATE TRIGGER IF NOT EXISTS validate_a_share_year_task_update
        BEFORE UPDATE OF data_type, status ON a_share_year_tasks
        WHEN NOT (
            (NEW.data_type = 'annual_report' AND NEW.status IN ('waiting_report', 'completed'))
            OR
            (NEW.data_type IN ('annual_valuation', 'annual_dividend_yield') AND NEW.status IN ('pending', 'failed', 'completed'))
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid A-share year task state');
        END;
        CREATE TABLE IF NOT EXISTS a_share_update_jobs (
            job_type TEXT NOT NULL CHECK (job_type IN ('stock_pool', 'latest_valuation', 'annual_report_scan')),
            target_year INTEGER NOT NULL,
            status TEXT NOT NULL,
            last_attempt_at TEXT,
            last_success_at TEXT,
            next_run_at TEXT,
            error TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (job_type, target_year)
        );
        CREATE TABLE IF NOT EXISTS us_update_tasks (
            code TEXT NOT NULL,
            target_year INTEGER NOT NULL DEFAULT 0,
            data_type TEXT NOT NULL CHECK (
                data_type IN (
                    'stock_pool',
                    'current_valuation',
                    'annual_report',
                    'annual_valuation',
                    'annual_dividend_yield',
                    'daily_bars'
                )
            ),
            status TEXT NOT NULL CHECK (status IN ('pending', 'waiting_report', 'failed', 'completed', 'stopped')),
            report_period TEXT,
            next_run_at TEXT,
            error TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (code, target_year, data_type)
        );
        CREATE TABLE IF NOT EXISTS update_reports (
            update_date TEXT NOT NULL,
            market_type TEXT NOT NULL DEFAULT 'A股',
            data_type TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            success_count INTEGER NOT NULL,
            failed_count INTEGER NOT NULL,
            missing_count INTEGER NOT NULL,
            duration_seconds REAL NOT NULL,
            status TEXT NOT NULL,
            notes TEXT,
            PRIMARY KEY (update_date, data_type)
        );
        CREATE TABLE IF NOT EXISTS selected_stocks (
            market_type TEXT NOT NULL,
            code TEXT NOT NULL,
            selected_at TEXT NOT NULL,
            PRIMARY KEY (market_type, code)
        );
        CREATE TABLE IF NOT EXISTS stock_data_issues (
            market_type TEXT NOT NULL,
            code TEXT NOT NULL,
            data_type TEXT NOT NULL,
            reason TEXT NOT NULL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (market_type, code, data_type)
        );
        CREATE TABLE IF NOT EXISTS stock_data_refresh_status (
            market_type TEXT NOT NULL,
            code TEXT NOT NULL,
            data_type TEXT NOT NULL CHECK (data_type IN ('股东', '最近公告新闻')),
            status TEXT NOT NULL CHECK (status IN ('completed', 'failed')),
            last_success_at TEXT,
            last_attempt_at TEXT,
            next_retry_at TEXT,
            reason TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (market_type, code, data_type)
        );
        """
    )
    _ensure_columns(
        conn,
        "stocks",
        {
            "market_type": "TEXT",
            "name_cn": "TEXT",
            "main_business": "TEXT",
            "main_business_report_period": "TEXT",
            "main_business_revenue": "REAL",
            "main_business_currency": "TEXT",
            "main_business_source": "TEXT",
            "main_business_checked_period": "TEXT",
            "cik": "TEXT",
            "source_rank": "INTEGER",
            "profile_updated_at": "TEXT",
            "profile_report_period": "TEXT",
        },
    )
    _ensure_columns(conn, "daily_bars", {"market_type": "TEXT"})
    _ensure_columns(
        conn,
        "financial_metrics",
        {
            "market_type": "TEXT",
            "receivable_days": "REAL",
            "dividend_yield": "REAL",
            "total_revenue": "REAL",
            "net_profit": "REAL",
            "operating_cash_flow": "REAL",
            "cashflow_net_profit_ratio": "REAL",
            "total_shares": "REAL",
            "period_end_shares": "REAL",
            "report_accession": "TEXT",
            "report_form": "TEXT",
            "report_currency": "TEXT",
        },
    )
    _ensure_columns(conn, "financial_statements", {"market_type": "TEXT"})
    _ensure_columns(
        conn,
        "valuation_snapshots",
        {
            "market_type": "TEXT",
            "latest_price": "REAL",
            "valuation_basis_shares": "INTEGER",
            "valuation_basis_date": "TEXT",
            "valuation_basis_source": "TEXT",
        },
    )
    _ensure_columns(
        conn,
        "shareholders",
        {
            "market_type": "TEXT",
            "shares_change": "REAL",
            "ratio_change": "REAL",
            "change_direction": "TEXT",
        },
    )
    _ensure_columns(
        conn,
        "company_announcements",
        {
            "market_type": "TEXT",
            "category": "TEXT",
            "url": "TEXT",
        },
    )
    _ensure_columns(conn, "dividends", {"market_type": "TEXT"})
    _ensure_columns(conn, "annual_dividend_yields", {"market_type": "TEXT", "missing_reason": "TEXT"})
    _ensure_columns(conn, "update_reports", {"market_type": "TEXT"})
    _fill_market_type(conn)
    _backfill_profile_report_period(conn)
    _backfill_latest_dividend_from_valuation(conn)
    _remove_legacy_a_stock_dividend_placeholders(conn)
    _remove_invalid_main_businesses(conn)
    _backfill_us_standard_statements(conn)
    clear_invalid_us_listed_dates(conn)
    _refresh_stock_data_issues(conn)
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS unique_us_financial_fiscal_year
        ON financial_metrics(market_type, code, substr(report_period, 1, 4))
        WHERE market_type = '美股'
        """
    )
    conn.commit()
def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, col_type in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")
def _fill_market_type(conn: sqlite3.Connection) -> None:
    for table in [
        "stocks",
        "daily_bars",
        "financial_metrics",
        "financial_statements",
        "valuation_snapshots",
        "shareholders",
        "company_announcements",
        "dividends",
        "annual_dividend_yields",
        "update_reports",
    ]:
        conn.execute(f"UPDATE {table} SET market_type = ? WHERE market_type IS NULL OR market_type = ''", (DEFAULT_MARKET,))
def _backfill_us_standard_statements(conn: sqlite3.Connection) -> int:
    before = conn.total_changes
    conn.execute(
        """
        INSERT OR IGNORE INTO financial_statements
            (code, market_type, report_period, statement_type, field_name, field_value, source, updated_at)
        SELECT code, market_type, report_period, statement_type, field_name, field_value, source, updated_at
        FROM (
            SELECT code, market_type, report_period, '利润表' statement_type, '营业收入' field_name,
                   total_revenue field_value, source, updated_at
            FROM financial_metrics WHERE market_type = '美股'
            UNION ALL
            SELECT code, market_type, report_period, '利润表', '净利润', net_profit, source, updated_at
            FROM financial_metrics WHERE market_type = '美股'
            UNION ALL
            SELECT code, market_type, report_period, '现金流量表', '经营活动现金流量净额',
                   operating_cash_flow, source, updated_at
            FROM financial_metrics WHERE market_type = '美股'
        )
        WHERE field_value IS NOT NULL
        """
    )
    return conn.total_changes - before
def _refresh_stock_data_issues(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        DELETE FROM stock_data_issues
        WHERE NOT EXISTS (
            SELECT 1 FROM stocks s
            WHERE s.market_type = stock_data_issues.market_type
              AND s.code = stock_data_issues.code
              AND s.status = '正常上市'
        )
           OR (market_type <> '美股' AND data_type NOT IN ('主营业务', '当前估值'))
        """
    )
    conn.execute(
        """
        DELETE FROM stock_data_issues
        WHERE (data_type = '主营业务' AND EXISTS (
                 SELECT 1 FROM stocks s
                 WHERE s.market_type = stock_data_issues.market_type AND s.code = stock_data_issues.code
                   AND COALESCE(s.main_business, '') <> ''
              ))
           OR (data_type = '上市日期' AND EXISTS (
                 SELECT 1 FROM stocks s
                 WHERE s.market_type = stock_data_issues.market_type AND s.code = stock_data_issues.code
                   AND COALESCE(s.listed_date, '') <> ''
              ))
           OR (data_type = '当前估值' AND EXISTS (
                 SELECT 1 FROM valuation_snapshots v
                 WHERE v.market_type = stock_data_issues.market_type AND v.code = stock_data_issues.code
                   AND v.trade_date = (
                     SELECT MAX(v2.trade_date) FROM valuation_snapshots v2
                     WHERE v2.market_type = v.market_type AND v2.code = v.code
                   )
                   AND v.total_market_value IS NOT NULL AND v.pe IS NOT NULL
              ))
           OR (data_type = '三大报表' AND (
                 SELECT COUNT(DISTINCT fs.statement_type) FROM financial_statements fs
                 WHERE fs.market_type = stock_data_issues.market_type AND fs.code = stock_data_issues.code
              ) = 3)
           OR (data_type = '股东' AND EXISTS (
                 SELECT 1 FROM shareholders h
                 WHERE h.market_type = stock_data_issues.market_type AND h.code = stock_data_issues.code
              ))
        """
    )
    now = date.today().isoformat()
    _refresh_us_financial_gap_issues(conn)
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        SELECT s.market_type, s.code, '主营业务',
               CASE WHEN s.market_type = '美股'
                    THEN CASE
                        WHEN EXISTS (
                            SELECT 1 FROM financial_metrics m
                            WHERE m.market_type = s.market_type AND m.code = s.code AND m.report_period <= DATE('now')
                        )
                        THEN 'Item 1 未命中固定业务词典'
                        ELSE '缺少最新有效年报'
                    END
                    ELSE '尚未取得最新已结束年报主营构成'
               END,
               s.source, ?
        FROM stocks s
        WHERE s.status = '正常上市' AND COALESCE(s.main_business, '') = ''
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        SELECT s.market_type, s.code, '上市日期', 'Yahoo firstTradeDate 尚未确认当前代码连续性', 'Yahoo Finance', ?
        FROM stocks s
        WHERE s.market_type = '美股' AND s.status = '正常上市' AND COALESCE(s.listed_date, '') = ''
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        SELECT s.market_type, s.code, '当前估值',
               CASE
                 WHEN v.total_market_value IS NULL THEN 'Yahoo当前marketCap缺失且无可用官方发行后股本'
                 WHEN m.code IS NULL THEN '缺少最新有效年报，PE留空'
                 WHEN COALESCE(m.report_currency, '') <> 'USD' THEN '最新年报币种不是USD，PE留空'
                 ELSE '净利润非正，PE留空'
               END,
               'SEC/Yahoo', ?
        FROM stocks s
        LEFT JOIN financial_metrics m
          ON m.market_type = s.market_type
         AND m.code = s.code
         AND m.report_period = (
            SELECT MAX(m2.report_period)
            FROM financial_metrics m2
            WHERE m2.market_type = s.market_type
              AND m2.code = s.code
              AND m2.report_period <= DATE('now')
         )
        LEFT JOIN valuation_snapshots v
          ON v.market_type = s.market_type
         AND v.code = s.code
         AND v.trade_date = (
            SELECT MAX(v2.trade_date)
            FROM valuation_snapshots v2
            WHERE v2.market_type = s.market_type
              AND v2.code = s.code
         )
        WHERE s.market_type = '美股' AND s.status = '正常上市'
          AND (v.total_market_value IS NULL OR v.pe IS NULL)
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        SELECT s.market_type, s.code, '三大报表', 'SEC 正式年报无可可靠映射的完整三大报表标准字段', 'SEC', ?
        FROM stocks s
        WHERE s.market_type = '美股' AND s.status = '正常上市'
          AND (
            SELECT COUNT(DISTINCT fs.statement_type) FROM financial_statements fs
            WHERE fs.market_type = s.market_type AND fs.code = s.code
          ) < 3
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        SELECT s.market_type, s.code, '股东', 'SEC 无统一结构化同口径股东数据', 'SEC', ?
        FROM stocks s
        WHERE s.market_type = '美股' AND s.status = '正常上市'
          AND NOT EXISTS (
            SELECT 1 FROM shareholders h WHERE h.market_type = s.market_type AND h.code = s.code
          )
        """,
        (now,),
    )
def _parse_year(value: object) -> int | None:
    try:
        year = int(str(value or "")[:4])
        return year if year > 0 else None
    except Exception:
        return None

def us_listed_date_reject_reason(conn: sqlite3.Connection, code: str, listed_date: object) -> str:
    value = str(listed_date or "").strip()
    if not value:
        return "Yahoo firstTradeDate 缺失"
    try:
        date.fromisoformat(value)
    except Exception:
        return "Yahoo firstTradeDate 格式无效"
    if conn.execute(
        """
        SELECT 1
        FROM financial_metrics
        WHERE market_type = '美股' AND code = ? AND report_period = ?
        LIMIT 1
        """,
        (code, value),
    ).fetchone():
        return "上市日期命中SEC年报报告期"
    first_bar = conn.execute(
        """
        SELECT MIN(trade_date)
        FROM daily_bars
        WHERE market_type = '美股' AND code = ?
        """,
        (code,),
    ).fetchone()[0]
    if first_bar and value > first_bar:
        return "上市日期晚于本地最早日K"
    return ""

def is_valid_us_listed_date(conn: sqlite3.Connection, code: str, listed_date: object) -> bool:
    return us_listed_date_reject_reason(conn, code, listed_date) == ""

def us_trusted_listed_year(conn: sqlite3.Connection, code: str, listed_date: object) -> int | None:
    if not is_valid_us_listed_date(conn, code, listed_date):
        return None
    return _parse_year(listed_date)

def clear_invalid_us_listed_dates(
    conn: sqlite3.Connection,
    codes: list[str] | set[str] | tuple[str, ...] | None = None,
    updated_at: str | None = None,
) -> list[str]:
    now = updated_at or date.today().isoformat()
    params: list[object] = []
    code_filter = ""
    if codes is not None:
        code_list = sorted({str(code) for code in codes if code})
        if not code_list:
            return []
        code_filter = " AND code IN (" + ",".join("?" for _ in code_list) + ")"
        params.extend(code_list)
    rows = conn.execute(
        f"""
        SELECT code, listed_date
        FROM stocks
        WHERE market_type = '美股'
          AND status = '正常上市'
          AND COALESCE(listed_date, '') <> ''
          {code_filter}
        """,
        params,
    ).fetchall()
    invalid = []
    issues = []
    for row in rows:
        reason = us_listed_date_reject_reason(conn, row["code"], row["listed_date"])
        if not reason:
            continue
        invalid.append(row["code"])
        issues.append(("美股", row["code"], "上市日期", reason, "Yahoo Finance", now))
    if not invalid:
        return []
    conn.executemany(
        """
        UPDATE stocks
        SET listed_date = ''
        WHERE market_type = '美股' AND code = ?
        """,
        [(code,) for code in invalid],
    )
    conn.executemany(
        """
        INSERT INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(market_type, code, data_type) DO UPDATE SET
            reason = excluded.reason,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        issues,
    )
    conn.commit()
    return invalid

def us_listed_date_repair_codes(conn: sqlite3.Connection, limit: int | None = None) -> list[str]:
    rows = conn.execute(
        """
        WITH metric_stats AS (
          SELECT code, COUNT(*) AS metric_count, MIN(report_period) AS first_period, MAX(report_period) AS latest_period
          FROM financial_metrics
          WHERE market_type = '美股' AND report_period <= DATE('now')
          GROUP BY code
        ),
        bar_stats AS (
          SELECT code, MIN(trade_date) AS first_bar, MAX(trade_date) AS last_bar
          FROM daily_bars
          WHERE market_type = '美股'
          GROUP BY code
        )
        SELECT s.code, s.listed_date, m.metric_count, m.latest_period, b.first_bar, b.last_bar
        FROM stocks s
        LEFT JOIN metric_stats m ON m.code = s.code
        LEFT JOIN bar_stats b ON b.code = s.code
        WHERE s.market_type = '美股' AND s.status = '正常上市'
          AND (
            (COALESCE(s.listed_date, '') <> '' AND EXISTS (
                SELECT 1
                FROM financial_metrics fm
                WHERE fm.market_type = s.market_type AND fm.code = s.code AND fm.report_period = s.listed_date
            ))
            OR (COALESCE(s.listed_date, '') <> '' AND b.first_bar IS NOT NULL AND s.listed_date > b.first_bar)
            OR (
                COALESCE(m.metric_count, 0) = 1
                AND b.first_bar IS NOT NULL
                AND b.last_bar IS NOT NULL
                AND JULIANDAY(b.last_bar) - JULIANDAY(b.first_bar) > 730
                AND (
                    COALESCE(s.listed_date, '') = ''
                    OR s.listed_date >= COALESCE(m.latest_period, '')
                    OR EXISTS (
                        SELECT 1
                        FROM financial_metrics fm
                        WHERE fm.market_type = s.market_type AND fm.code = s.code AND fm.report_period = s.listed_date
                    )
                    OR s.listed_date > b.first_bar
                )
            )
          )
        ORDER BY s.code
        """
    ).fetchall()
    codes = []
    seen = set()
    for row in rows:
        code = row["code"]
        if code in seen:
            continue
        seen.add(code)
        codes.append(code)
        if limit and len(codes) >= limit:
            break
    return codes
def _date_year(value: object) -> int | None:
    try:
        return date.fromisoformat(str(value or "")[:10]).year
    except Exception:
        return None

def _has_official_annual_after_listing(
    conn: sqlite3.Connection,
    market_type: str,
    code: str,
    listed_date: object,
) -> bool:
    listed = str(listed_date or "")
    if not listed:
        return False
    official_clause = (
        "AND COALESCE(report_form, '') IN ('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A')"
        if market_type == "美股"
        else "AND substr(report_period, 6, 5) = '12-31' AND COALESCE(source, '') NOT LIKE '%/Prospectus/%'"
    )
    return bool(
        conn.execute(
            f"""
            SELECT 1
            FROM financial_metrics
            WHERE market_type = ? AND code = ? AND report_period >= ?
              {official_clause}
            LIMIT 1
            """,
            (market_type, code, listed),
        ).fetchone()
    )

def prospectus_candidate_stocks(
    conn: sqlite3.Connection,
    market_type: str,
    today: date | None = None,
    limit: int | None = None,
) -> list[dict]:
    today = today or date.today()
    rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT *
            FROM stocks
            WHERE market_type = ? AND status = '正常上市'
              AND COALESCE(listed_date, '') <> ''
            ORDER BY listed_date DESC, code
            """,
            (market_type,),
        ).fetchall()
    ]
    out = []
    for stock in rows:
        listed_date = stock.get("listed_date")
        if _date_year(listed_date) != today.year:
            continue
        if market_type == "美股" and not is_valid_us_listed_date(conn, stock["code"], listed_date):
            continue
        if _has_official_annual_after_listing(conn, market_type, stock["code"], listed_date):
            continue
        out.append(stock)
        if limit and len(out) >= limit:
            break
    return out
def _due_financial_years(start_year: int, end_year: int, today: date) -> list[int]:
    years = []
    for year in range(start_year, end_year + 1):
        due_day = date(year, 12, 31) + timedelta(days=120)
        if due_day <= today:
            years.append(year)
    return years
def _refresh_us_financial_gap_issues(conn: sqlite3.Connection, today: date | None = None) -> None:
    today = today or date.today()
    now = today.isoformat()
    metrics: dict[str, set[int]] = {}
    for row in conn.execute(
        """
        SELECT code, report_period
        FROM financial_metrics
        WHERE market_type = '美股' AND report_period <= DATE('now')
        """
    ).fetchall():
        year = _parse_year(row["report_period"])
        if year:
            metrics.setdefault(row["code"], set()).add(year)
    conn.execute("DELETE FROM stock_data_issues WHERE market_type = '美股' AND data_type = '年报财务'")
    rows = []
    for stock in conn.execute(
        """
        SELECT code, listed_date, source
        FROM stocks
        WHERE market_type = '美股' AND status = '正常上市'
        ORDER BY code
        """
    ).fetchall():
        code = stock["code"]
        metric_years = metrics.get(code, set())
        listed_year = us_trusted_listed_year(conn, code, stock["listed_date"])
        if listed_year is None:
            if not metric_years:
                target_year = today.year - 1
                rows.append(("美股", code, "年报财务", f"年度缺口：{target_year}=C:上市日期缺失，无法判断目标年度", "SEC", now))
            continue
        target_year = max(metric_years) if metric_years else today.year - 1
        start_year = max(listed_year, target_year - 9)
        if start_year > target_year:
            continue
        expected = _due_financial_years(start_year, target_year, today)
        missing = [year for year in expected if year not in metric_years]
        if not missing:
            continue
        gap_type = "B" if metric_years else "C"
        reason = "结构化事实不可验证" if metric_years else "未取得可靠SEC年报财务记录"
        detail = "；".join(f"{year}={gap_type}:{reason}" for year in missing)
        rows.append(("美股", code, "年报财务", f"年度缺口：{detail}", "SEC", now))
    conn.executemany(
        """
        INSERT INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
def _backfill_profile_report_period(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE stocks
        SET profile_report_period = COALESCE(
            (
                SELECT MAX(m.report_period)
                FROM financial_metrics m
                WHERE m.market_type = stocks.market_type AND m.code = stocks.code
            ),
            ''
        )
        WHERE market_type = '美股'
          AND COALESCE(profile_updated_at, '') <> ''
          AND COALESCE(profile_report_period, '') = ''
        """
    )
def upsert_many(conn: sqlite3.Connection, table: str, rows: list[dict]) -> int:
    if not rows:
        return 0
    columns = list(rows[0].keys())
    marks = ",".join("?" for _ in columns)
    names = ",".join(columns)
    sql = f"INSERT OR REPLACE INTO {table} ({names}) VALUES ({marks})"
    conn.executemany(sql, [[row.get(col) for col in columns] for row in rows])
    conn.commit()
    return len(rows)
def upsert_company_announcements(conn: sqlite3.Connection, rows: list[dict]) -> int:
    cleaned = []
    seen = set()
    for row in sorted(
        rows,
        key=lambda item: (
            item.get("market_type") or DEFAULT_MARKET,
            item.get("code") or "",
            str(item.get("announcement_date") or ""),
            str(item.get("title") or ""),
        ),
    ):
        market = row.get("market_type") or DEFAULT_MARKET
        code = str(row.get("code") or "").strip()
        day = str(row.get("announcement_date") or "").strip()
        title = str(row.get("title") or "").strip()
        if not code or not day or not title:
            continue
        key = (market, code, day, title)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(
            {
                "market_type": market,
                "code": code,
                "announcement_date": day,
                "title": title,
                "category": row.get("category") or "",
                "url": row.get("url") or "",
                "source": row.get("source") or "",
                "updated_at": row.get("updated_at") or "",
            }
        )
    if not cleaned:
        return 0
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in cleaned:
        grouped.setdefault((row["market_type"], row["code"]), []).append(row)
    limited = []
    for group_rows in grouped.values():
        ordered = sorted(group_rows, key=lambda item: item["title"])
        ordered = sorted(ordered, key=lambda item: item["announcement_date"], reverse=True)
        limited.extend(ordered[:10])
    upsert_many(conn, "company_announcements", limited)
    for market, code in grouped:
        conn.execute(
            """
            DELETE FROM company_announcements
            WHERE market_type = ? AND code = ?
              AND rowid NOT IN (
                SELECT rowid
                FROM company_announcements
                WHERE market_type = ? AND code = ?
                ORDER BY announcement_date DESC, title ASC
                LIMIT 10
              )
            """,
            (market, code, market, code),
        )
    conn.commit()
    return len(limited)


DETAIL_REFRESH_TYPES = {
    "股东": ("shareholders", 7),
    "最近公告新闻": ("company_announcements", 1),
}


def _parse_dt(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except Exception:
        try:
            return datetime.fromisoformat(text[:10])
        except Exception:
            return None


def _detail_row_count(conn: sqlite3.Connection, market_type: str, code: str, data_type: str) -> int:
    table, _ = DETAIL_REFRESH_TYPES[data_type]
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE market_type = ? AND code = ?",
            (market_type, code),
        ).fetchone()[0]
    )


def detail_refresh_due(
    conn: sqlite3.Connection,
    market_type: str,
    code: str,
    data_type: str,
    now: datetime | None = None,
) -> bool:
    if data_type not in DETAIL_REFRESH_TYPES:
        raise ValueError("invalid detail refresh data type")
    now = now or datetime.now()
    has_data = _detail_row_count(conn, market_type, code, data_type) > 0
    row = conn.execute(
        """
        SELECT status, last_success_at, next_retry_at
        FROM stock_data_refresh_status
        WHERE market_type = ? AND code = ? AND data_type = ?
        """,
        (market_type, code, data_type),
    ).fetchone()
    if row and row["status"] == "failed":
        retry_at = _parse_dt(row["next_retry_at"])
        return retry_at is not None and retry_at <= now
    if not has_data:
        return True
    if not row:
        return False
    success_at = _parse_dt(row["last_success_at"])
    if success_at is None:
        return True
    _, ttl_days = DETAIL_REFRESH_TYPES[data_type]
    return now - success_at > timedelta(days=ttl_days)


def delete_detail_refresh_rows(conn: sqlite3.Connection, market_type: str, code: str, data_type: str) -> None:
    if data_type not in DETAIL_REFRESH_TYPES:
        raise ValueError("invalid detail refresh data type")
    table, _ = DETAIL_REFRESH_TYPES[data_type]
    conn.execute(f"DELETE FROM {table} WHERE market_type = ? AND code = ?", (market_type, code))
    conn.commit()


def record_detail_refresh_success(
    conn: sqlite3.Connection,
    market_type: str,
    code: str,
    data_type: str,
    source: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO stock_data_refresh_status
            (market_type, code, data_type, status, last_success_at, last_attempt_at, next_retry_at, reason, source, updated_at)
        VALUES (?, ?, ?, 'completed', ?, ?, '', '', ?, ?)
        ON CONFLICT(market_type, code, data_type) DO UPDATE SET
            status = excluded.status,
            last_success_at = excluded.last_success_at,
            last_attempt_at = excluded.last_attempt_at,
            next_retry_at = excluded.next_retry_at,
            reason = excluded.reason,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        (market_type, code, data_type, updated_at, updated_at, source, updated_at),
    )
    conn.commit()


def record_detail_refresh_failure(
    conn: sqlite3.Connection,
    market_type: str,
    code: str,
    data_type: str,
    reason: str,
    source: str,
    updated_at: str,
) -> None:
    next_retry_at = (datetime.fromisoformat(updated_at) + timedelta(days=1)).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO stock_data_refresh_status
            (market_type, code, data_type, status, last_success_at, last_attempt_at, next_retry_at, reason, source, updated_at)
        VALUES (?, ?, ?, 'failed', NULL, ?, ?, ?, ?, ?)
        ON CONFLICT(market_type, code, data_type) DO UPDATE SET
            status = excluded.status,
            last_attempt_at = excluded.last_attempt_at,
            next_retry_at = excluded.next_retry_at,
            reason = excluded.reason,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        (market_type, code, data_type, updated_at, next_retry_at, reason, source, updated_at),
    )
    conn.commit()
def insert_update_report(conn: sqlite3.Connection, report: dict) -> None:
    upsert_many(conn, "update_reports", [report])
def clean_us_data(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        DELETE FROM financial_metrics
        WHERE market_type = '美股'
          AND (
            COALESCE(report_accession, '') = ''
            OR COALESCE(report_form, '') NOT IN ('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A')
            OR (
              COALESCE(total_revenue, net_profit, operating_cash_flow) IS NOT NULL
              AND COALESCE(report_currency, '') = ''
            )
          )
        """
    )
    conn.execute(
        """
        DELETE FROM financial_statements
        WHERE market_type = '美股'
          AND NOT EXISTS (
            SELECT 1 FROM financial_metrics m
            WHERE m.market_type = financial_statements.market_type
              AND m.code = financial_statements.code
              AND m.report_period = financial_statements.report_period
          )
        """
    )
    for table in ("valuation_snapshots", "daily_bars", "dividends", "annual_dividend_yields", "company_announcements"):
        conn.execute(f"DELETE FROM {table} WHERE market_type = '美股'")
    conn.execute("DELETE FROM us_update_tasks")
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    conn.execute(
        """
        INSERT INTO us_update_tasks
            (code, target_year, data_type, status, report_period, next_run_at, error, completed_at, updated_at)
        VALUES ('*', 0, 'stock_pool', 'completed', '', ?, '', ?, ?)
        """,
        (tomorrow, date.today().isoformat(), date.today().isoformat()),
    )
    conn.execute("DELETE FROM stock_data_issues WHERE market_type = '美股'")
    conn.execute(
        """
        UPDATE stocks
        SET main_business = '', main_business_report_period = '', main_business_revenue = NULL,
            main_business_currency = '', main_business_source = '', main_business_checked_period = ''
        WHERE market_type IN ('A股', '美股')
        """
    )
    _refresh_stock_data_issues(conn)
    conn.commit()
def us_task_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = {
        row["status"]: int(row["n"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM us_update_tasks GROUP BY status"
        ).fetchall()
    }
    return {status: counts.get(status, 0) for status in ("pending", "waiting_report", "failed", "completed", "stopped")}
def stock_counts(conn: sqlite3.Connection, market_type: str = DEFAULT_MARKET) -> dict:
    tables = ["stocks", "financial_metrics", "valuation_snapshots", "daily_bars"]
    out = {}
    for table in tables:
        if table == "stocks":
            out[table] = conn.execute(
                "SELECT COUNT(*) FROM stocks WHERE market_type = ? AND status = '正常上市'",
                (market_type,),
            ).fetchone()[0]
        else:
            out[table] = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE market_type = ?", (market_type,)).fetchone()[0]
    return out
def update_stock_industries(conn: sqlite3.Connection, rows: list[dict], market_type: str = DEFAULT_MARKET) -> int:
    items = [
        (row.get("industry"), row.get("code"))
            for row in rows
            if row.get("code") and row.get("industry") and row.get("industry") != "待补充"
    ]
    if not items:
        return 0
    conn.executemany("UPDATE stocks SET industry = ? WHERE code = ? AND market_type = ? AND (industry = '' OR industry = '待补充')", [(industry, code, market_type) for industry, code in items])
    conn.commit()
    return len(items)
def update_stock_main_businesses(conn: sqlite3.Connection, rows: list[dict], market_type: str = DEFAULT_MARKET) -> int:
    items = [
        (
            row.get("main_business"),
            row.get("main_business_report_period"),
            row.get("main_business_revenue"),
            row.get("main_business_currency"),
            row.get("main_business_source"),
            row.get("main_business_checked_period") or row.get("main_business_report_period"),
            row.get("code"),
            market_type,
        )
        for row in rows
        if row.get("code")
        and row.get("main_business")
        and row.get("main_business") not in ("待补充", "其他行业")
        and (market_type != "美股" or _valid_us_main_business(row.get("main_business")))
        and row.get("main_business_report_period")
        and row.get("main_business_source")
        and _valid_main_business_evidence(row, market_type)
    ]
    if not items:
        return 0
    conn.executemany(
        """
        UPDATE stocks
        SET main_business = ?, main_business_report_period = ?, main_business_revenue = ?,
            main_business_currency = ?, main_business_source = ?
            , main_business_checked_period = ?
        WHERE code = ? AND market_type = ?
        """,
        items,
    )
    conn.commit()
    return len(items)
def update_stock_profiles(
    conn: sqlite3.Connection,
    rows: list[dict],
    market_type: str = DEFAULT_MARKET,
    updated_at: str = "",
) -> int:
    cleaned_rows = []
    for row in rows:
        item = dict(row)
        if market_type == "美股" and item.get("listed_date"):
            if not is_valid_us_listed_date(conn, str(item.get("code") or ""), item.get("listed_date")):
                item["listed_date"] = ""
        cleaned_rows.append(item)
    items = [
        (
            row.get("name_cn") or "",
            row.get("industry") or "",
            row.get("listed_date") or "",
            updated_at,
            row.get("profile_report_period") or "",
            row.get("code"),
            market_type,
        )
        for row in cleaned_rows
        if row.get("code")
    ]
    if not items:
        return 0
    conn.executemany(
        """
        UPDATE stocks
        SET name_cn = CASE WHEN ? = '' THEN name_cn ELSE ? END,
            industry = CASE WHEN ? = '' THEN industry ELSE ? END,
            listed_date = CASE WHEN ? = '' THEN listed_date ELSE ? END,
            profile_updated_at = ?, profile_report_period = ?
        WHERE code = ? AND market_type = ?
        """,
        [
            (name, name, industry, industry, listed, listed, updated, period, code, market)
            for name, industry, listed, updated, period, code, market in items
        ],
    )
    if market_type == "美股":
        clear_invalid_us_listed_dates(conn, {code for _, _, _, _, _, code, _ in items}, updated_at or date.today().isoformat())
    conn.commit()
    return len(items)
def update_stock_listed_dates_from_metrics(conn: sqlite3.Connection, market_type: str = DEFAULT_MARKET) -> int:
    return 0
def set_favorite(conn: sqlite3.Connection, code: str, market_type: str, selected: bool, selected_at: str) -> None:
    if selected:
        upsert_many(conn, "selected_stocks", [{"code": code, "market_type": market_type, "selected_at": selected_at}])
    else:
        conn.execute("DELETE FROM selected_stocks WHERE code = ? AND market_type = ?", (code, market_type))
        conn.commit()
def latest_completed_year() -> int:
    return date.today().year - 1
def list_stocks(
    conn: sqlite3.Connection,
    filters: dict | None = None,
    limit: int = 100,
    offset: int = 0,
    market_type: str = DEFAULT_MARKET,
    favorites_only: bool = False,
) -> list[dict]:
    filters = filters or {}
    where = ["s.status = '正常上市'", "s.market_type = ?"]
    args: list[object] = [market_type]
    if favorites_only:
        where.append("fav.code IS NOT NULL")
    stats_years = _stats_years(filters)
    annual_filter_codes = _annual_filter_codes(conn, filters, stats_years, market_type)
    if annual_filter_codes is not None:
        if not annual_filter_codes:
            return []
        marks = ",".join("?" for _ in annual_filter_codes)
        where.append(f"s.code IN ({marks})")
        args.extend(sorted(annual_filter_codes))
    for field, column in FILTER_FIELDS.items():
        min_key = f"{field}_min"
        max_key = f"{field}_max"
        min_value = _filter_threshold(field, filters.get(min_key))
        max_value = _filter_threshold(field, filters.get(max_key))
        if field in FINANCIAL_FILTERS and stats_years > 1:
            continue
        if min_value is not None:
            where.append(f"{column} IS NOT NULL AND {column} >= ?")
            args.append(min_value)
        if max_value is not None:
            where.append(f"{column} IS NOT NULL AND {column} <= ?")
            args.append(max_value)
    if filters.get("industry"):
        where.append("s.industry = ?")
        args.append(filters["industry"])
    sort = str(filters.get("sort") or "total_market_value")
    order = "ASC" if str(filters.get("order", "desc")).lower() == "asc" else "DESC"
    if sort == "none":
        order_sql = "s.code ASC"
    else:
        sort_col = SORT_FIELDS.get(sort, "v.total_market_value")
        order_sql = f"{sort_col} IS NULL ASC, {sort_col} {order}, s.code ASC"
    args.extend([int(limit), int(offset)])
    annual_clause = annual_report_clause(market_type)
    dividend_year = latest_completed_year()
    sql = f"""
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
        SELECT s.*, m.report_period, m.gross_margin, m.net_margin,
               m.roe, m.cashflow_net_profit_ratio,
               m.revenue_yoy, m.net_profit_yoy, m.debt_asset_ratio,
               m.receivable_days, dy.dividend_yield, dy.status AS dividend_status,
               v.trade_date AS valuation_date, v.total_market_value,
               v.float_market_value, v.pe, v.ps,
               CASE WHEN fav.code IS NULL THEN 0 ELSE 1 END AS is_favorite
        FROM stocks s
        LEFT JOIN lm ON lm.code = s.code
        LEFT JOIN financial_metrics m ON m.code = lm.code AND m.market_type = s.market_type AND m.report_period = lm.report_period
        LEFT JOIN annual_dividend_yields dy ON dy.code = s.code AND dy.market_type = s.market_type AND dy.dividend_year = ?
        LEFT JOIN lv ON lv.code = s.code
        LEFT JOIN valuation_snapshots v ON v.code = lv.code AND v.market_type = s.market_type AND v.trade_date = lv.trade_date
        LEFT JOIN selected_stocks fav ON fav.code = s.code AND fav.market_type = s.market_type
        WHERE {" AND ".join(where)}
        ORDER BY {order_sql}
        LIMIT ? OFFSET ?
    """
    return [dict(row) for row in conn.execute(sql, [market_type, market_type, dividend_year, *args]).fetchall()]
def _stats_years(filters: dict) -> int:
    try:
        value = int(float(str(filters.get("stats_years") or "1").strip()))
        return min(max(value, 1), 10)
    except Exception:
        return 1
def _annual_filter_codes(conn: sqlite3.Connection, filters: dict, stats_years: int, market_type: str) -> set[str] | None:
    checks = []
    cashflow_check = _cashflow_gt_net_profit(filters)
    for field, column in FILTER_FIELDS.items():
        if field not in FINANCIAL_FILTERS:
            continue
        column_name = column.split(".")[-1]
        min_value = _filter_threshold(field, filters.get(f"{field}_min"))
        max_value = _filter_threshold(field, filters.get(f"{field}_max"))
        if min_value is not None:
            checks.append((column_name, ">=", min_value))
        if max_value is not None:
            checks.append((column_name, "<=", max_value))
    if stats_years <= 1 and not checks and not cashflow_check:
        return None
    annual_clause = annual_report_clause(market_type)
    rows = conn.execute(
        f"""
        SELECT *
        FROM financial_metrics
        WHERE market_type = ? AND report_period <= DATE('now'){annual_clause}
        ORDER BY code, report_period DESC
        """,
        (market_type,),
    ).fetchall()
    listed_dates = {
        row["code"]: row["listed_date"]
        for row in conn.execute("SELECT code, listed_date FROM stocks WHERE market_type = ?", (market_type,)).fetchall()
    }
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(row["code"], []).append(row)
    dividend_checks = [item for item in checks if item[0] == "dividend_yield"]
    metric_checks = [item for item in checks if item[0] != "dividend_yield"]
    dividend_map = _annual_dividend_map(conn, market_type) if dividend_checks else {}
    passed = set()
    for code, items in grouped.items():
        listed_date = listed_dates.get(code)
        if market_type != DEFAULT_MARKET and not listed_date:
            listed_date = items[-1]["report_period"]
        required_years = _required_annual_years(stats_years, listed_date, items[0]["report_period"])
        recent = items[:required_years]
        if len(recent) < required_years:
            continue
        ok = True
        for row in recent:
            for field, op, threshold in metric_checks:
                value = row[field]
                if value is None:
                    ok = False
                    break
                if op == ">=" and float(value) < threshold:
                    ok = False
                    break
                if op == "<=" and float(value) > threshold:
                    ok = False
                    break
            if ok and cashflow_check:
                cashflow = row["operating_cash_flow"]
                profit = row["net_profit"]
                if cashflow is None or profit is None or float(cashflow) <= float(profit):
                    ok = False
            if not ok:
                break
        if ok and dividend_checks:
            for year in _dividend_check_years(stats_years, listed_date):
                for _, op, threshold in dividend_checks:
                    value = dividend_map.get((code, year))
                    if value is None:
                        ok = False
                        break
                    if op == ">=" and float(value) < threshold:
                        ok = False
                        break
                    if op == "<=" and float(value) > threshold:
                        ok = False
                        break
                if not ok:
                    break
        if ok:
            passed.add(code)
    return passed
def _annual_dividend_map(conn: sqlite3.Connection, market_type: str) -> dict[tuple[str, int], float]:
    rows = conn.execute(
        """
        SELECT code, dividend_year, dividend_yield
        FROM annual_dividend_yields
        WHERE market_type = ? AND status IN ('已计算', '已实施', '待实施', '无现金分红')
        """,
        (market_type,),
    ).fetchall()
    out = {}
    current_year = date.today().year
    for row in rows:
        year = int(row["dividend_year"])
        if year >= current_year:
            continue
        out[(row["code"], year)] = row["dividend_yield"]
    return out
def _year_from_period(report_period: str | None) -> int | None:
    try:
        year = int(str(report_period or "")[:4])
        return year if year > 0 else None
    except Exception:
        return None
def _dividend_check_years(stats_years: int, listed_date: str | None) -> list[int]:
    end = latest_completed_year()
    start = end - stats_years + 1
    try:
        listed_year = int(str(listed_date or "")[:4])
        start = max(start, listed_year)
    except Exception:
        pass
    return list(range(end, start - 1, -1))
def _cashflow_gt_net_profit(filters: dict) -> bool:
    return str(filters.get("cashflow_gt_net_profit") or "").lower() in {"1", "on", "true", "yes"}
def _required_annual_years(stats_years: int, listed_date: str | None, latest_report_period: str) -> int:
    try:
        latest_year = int(str(latest_report_period)[:4])
        listed_year = int(str(listed_date or "")[:4])
    except Exception:
        return stats_years
    if listed_year <= 0 or latest_year <= 0:
        return stats_years
    listed_years = max(1, latest_year - listed_year + 1)
    return min(stats_years, listed_years)
def _backfill_latest_dividend_from_valuation(conn: sqlite3.Connection) -> int:
    year = latest_completed_year()
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT market_type, code, MAX(trade_date) AS trade_date
            FROM valuation_snapshots
            WHERE dividend_yield IS NOT NULL
            GROUP BY market_type, code
        )
        SELECT v.market_type, v.code, v.dividend_yield, v.source
        FROM valuation_snapshots v
        JOIN latest l
          ON l.market_type = v.market_type
         AND l.code = v.code
         AND l.trade_date = v.trade_date
        WHERE v.dividend_yield IS NOT NULL
          AND v.market_type <> ?
        """,
        (DEFAULT_MARKET,),
    ).fetchall()
    if not rows:
        return 0
    now = date.today().isoformat()
    conn.executemany(
        """
        INSERT OR IGNORE INTO annual_dividend_yields
            (market_type, code, dividend_year, dividend_yield, status, missing_reason, source, updated_at)
        VALUES (?, ?, ?, ?, '已计算', '', ?, ?)
        """,
        [
            (row["market_type"], row["code"], year, row["dividend_yield"], f"{row['source']}/历史快照迁移", now)
            for row in rows
            if row["dividend_yield"] is not None
        ],
    )
    return conn.total_changes
def _remove_legacy_a_stock_dividend_placeholders(conn: sqlite3.Connection) -> int:
    before = conn.total_changes
    conn.execute(
        """
        DELETE FROM annual_dividend_yields
        WHERE market_type = ?
          AND status = '缺失'
          AND source = '本地补齐'
          AND missing_reason = '未取得年度分红明细'
        """,
        (DEFAULT_MARKET,),
    )
    return conn.total_changes - before
def _remove_invalid_main_businesses(conn: sqlite3.Connection) -> int:
    before = conn.total_changes
    conn.execute(
        """
        UPDATE stocks
        SET main_business = NULL, main_business_report_period = NULL, main_business_revenue = NULL,
            main_business_currency = NULL, main_business_source = NULL, main_business_checked_period = NULL
        WHERE COALESCE(main_business, '') <> ''
          AND (
            main_business IN ('其他行业', '待补充')
            OR COALESCE(main_business_report_period, '') = ''
            OR COALESCE(main_business_source, '') = ''
            OR COALESCE(main_business_checked_period, '') <> COALESCE(main_business_report_period, '')
            OR (
              COALESCE(main_business_source, '') LIKE '%/Prospectus/%'
              AND (
                COALESCE(listed_date, '') = ''
                OR CAST(substr(listed_date, 1, 4) AS INTEGER) <> CAST(strftime('%Y', 'now') AS INTEGER)
                OR EXISTS (
                  SELECT 1
                  FROM financial_metrics m
                  WHERE m.market_type = stocks.market_type
                    AND m.code = stocks.code
                    AND m.report_period >= stocks.listed_date
                    AND (
                      (stocks.market_type = 'A股' AND substr(m.report_period, 6, 5) = '12-31' AND COALESCE(m.source, '') NOT LIKE '%/Prospectus/%')
                      OR
                      (stocks.market_type = '美股' AND COALESCE(m.report_form, '') IN ('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A'))
                    )
                )
              )
            )
            OR (
              COALESCE(main_business_source, '') NOT LIKE '%/Prospectus/%'
              AND (
                (
                    NOT (stocks.market_type = '美股' AND COALESCE(main_business_source, '') LIKE 'SEC/Item1/%')
                    AND (main_business_revenue IS NULL OR COALESCE(main_business_currency, '') = '')
                )
                OR COALESCE(main_business_report_period, '') <> COALESCE((
                    SELECT MAX(m.report_period)
                    FROM financial_metrics m
                    WHERE m.market_type = stocks.market_type
                      AND m.code = stocks.code
                      AND m.report_period <= DATE('now')
                      AND (stocks.market_type <> 'A股' OR substr(m.report_period, 6, 5) = '12-31')
                ), '')
              )
            )
            OR (
              stocks.market_type = '美股'
              AND (
                main_business IN ('其他', '合计', '公司', '未分配', '抵消')
                OR main_business GLOB '*[ -~]*'
              )
            )
          )
        """
    )
    return conn.total_changes - before
def _valid_main_business_evidence(row: dict, market_type: str) -> bool:
    source = str(row.get("main_business_source") or "")
    if source.startswith(("SEC/Item1/", "SEC/Prospectus/", "CN/Prospectus/")):
        return True
    revenue = row.get("main_business_revenue")
    try:
        return revenue is not None and float(revenue) > 0 and bool(row.get("main_business_currency"))
    except Exception:
        return False
def _valid_us_main_business(value: object) -> bool:
    text = str(value or "").strip()
    return bool(re.fullmatch(r"[\u4e00-\u9fff]+", text)) and text not in {"其他", "合计", "公司", "未分配", "抵消"}
def set_stock_data_issue(
    conn: sqlite3.Connection,
    market_type: str,
    code: str,
    data_type: str,
    reason: str,
    source: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO stock_data_issues (market_type, code, data_type, reason, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(market_type, code, data_type) DO UPDATE SET
            reason = excluded.reason,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        (market_type, code, data_type, reason, source, updated_at),
    )
    conn.commit()
def clear_stock_data_issue(conn: sqlite3.Connection, market_type: str, code: str, data_type: str) -> None:
    conn.execute(
        "DELETE FROM stock_data_issues WHERE market_type = ? AND code = ? AND data_type = ?",
        (market_type, code, data_type),
    )
    conn.commit()
def prune_history(conn: sqlite3.Connection, today: date | None = None) -> None:
    today = today or date.today()
    first_dividend_year = today.year - 10
    first_daily = today.replace(year=today.year - 3).isoformat()
    conn.execute("DELETE FROM annual_dividend_yields WHERE dividend_year < ? OR dividend_year >= ?", (first_dividend_year, today.year))
    conn.execute("DELETE FROM a_share_year_tasks WHERE year < ? OR year >= ?", (first_dividend_year, today.year))
    conn.execute(
        """
        DELETE FROM dividends
        WHERE CAST(substr(COALESCE(NULLIF(ex_date, ''), announcement_date), 1, 4) AS INTEGER) < ?
        """,
        (first_dividend_year,),
    )
    conn.execute("DELETE FROM daily_bars WHERE market_type <> '美股' AND trade_date < ?", (first_daily,))
    conn.execute("DELETE FROM daily_bars WHERE market_type = '美股' AND trade_date < DATE('now', '-3 years')")
    conn.execute("DELETE FROM financial_metrics WHERE market_type = ? AND substr(report_period, 6, 5) <> '12-31'", (DEFAULT_MARKET,))
    conn.execute(
        """
        DELETE FROM financial_metrics
        WHERE rowid IN (
            SELECT rowid
            FROM (
                SELECT rowid,
                       ROW_NUMBER() OVER (PARTITION BY market_type, code ORDER BY report_period DESC) AS rn
                FROM financial_metrics
            )
            WHERE rn > 10
        )
        """
    )
    conn.execute(
        """
        DELETE FROM financial_statements
        WHERE market_type = '美股'
          AND NOT EXISTS (
              SELECT 1
              FROM financial_metrics m
              WHERE m.market_type = financial_statements.market_type
                AND m.code = financial_statements.code
                AND m.report_period = financial_statements.report_period
          )
        """
    )
    conn.execute(
        """
        DELETE FROM valuation_snapshots
        WHERE rowid NOT IN (
            SELECT rowid
            FROM (
                SELECT rowid,
                       ROW_NUMBER() OVER (PARTITION BY market_type, code ORDER BY trade_date DESC) AS rn
                FROM valuation_snapshots
            )
            WHERE rn = 1
        )
        AND NOT EXISTS (
            SELECT 1
            FROM financial_metrics m
            WHERE m.market_type = valuation_snapshots.market_type
              AND m.code = valuation_snapshots.code
              AND valuation_snapshots.trade_date <= m.report_period
              AND valuation_snapshots.trade_date >= DATE(m.report_period, '-14 days')
        )
        """
    )
    conn.commit()
def stock_detail(conn: sqlite3.Connection, code: str, market_type: str | None = None) -> dict | None:
    if market_type:
        stock = conn.execute("SELECT * FROM stocks WHERE code = ? AND market_type = ?", (code, market_type)).fetchone()
    else:
        stock = conn.execute("SELECT * FROM stocks WHERE code = ?", (code,)).fetchone()
    if not stock:
        return None
    data = {"stock": dict(stock)}
    metrics_annual_clause = annual_report_clause(stock["market_type"])
    queries = {
        "metrics": f"SELECT * FROM financial_metrics WHERE code = ? AND market_type = ?{metrics_annual_clause} ORDER BY report_period DESC LIMIT 10",
        "valuation": "SELECT * FROM valuation_snapshots WHERE code = ? AND market_type = ? ORDER BY trade_date DESC LIMIT 30",
        "bars": "SELECT * FROM daily_bars WHERE code = ? AND market_type = ? ORDER BY trade_date DESC LIMIT 756",
        "statements": "SELECT * FROM financial_statements WHERE code = ? AND market_type = ? ORDER BY report_period DESC LIMIT 300",
        "shareholders": """
            SELECT *
            FROM shareholders
            WHERE code = ? AND market_type = ?
              AND report_period = (
                SELECT MAX(report_period)
                FROM shareholders
                WHERE code = ? AND market_type = ?
              )
            ORDER BY holder_type, ratio DESC, shares DESC, holder_name
            LIMIT 10
        """,
        "announcements": "SELECT * FROM company_announcements WHERE code = ? AND market_type = ? ORDER BY announcement_date DESC, title ASC LIMIT 10",
        "dividends": "SELECT * FROM dividends WHERE code = ? AND market_type = ? ORDER BY announcement_date DESC LIMIT 80",
    }
    for key, sql in queries.items():
        params = (code, stock["market_type"], code, stock["market_type"]) if key == "shareholders" else (code, stock["market_type"])
        rows = conn.execute(sql, params).fetchall()
        data[key] = [dict(row) for row in rows]
    data["annual_dividend_yields"] = [
        dict(row)
        for row in conn.execute(
            """
            SELECT *
            FROM annual_dividend_yields
            WHERE code = ? AND market_type = ? AND dividend_year < ?
            ORDER BY dividend_year DESC
            LIMIT 10
            """,
            (code, stock["market_type"], date.today().year),
        ).fetchall()
    ]
    annual_valuations = []
    latest_metric_period = data["metrics"][0].get("report_period") if data["metrics"] else ""
    latest_valuation = data["valuation"][0] if data["valuation"] else None
    for row in data["metrics"]:
        report_period = row.get("report_period")
        if not report_period:
            continue
        if stock["market_type"] == DEFAULT_MARKET and report_period == latest_metric_period and latest_valuation:
            item = dict(latest_valuation)
            item["report_period"] = report_period
            annual_valuations.append(item)
            continue
        valuation = conn.execute(
            """
            SELECT *
            FROM valuation_snapshots
            WHERE code = ? AND market_type = ? AND trade_date <= ? AND trade_date >= DATE(?, '-14 days')
            ORDER BY trade_date DESC
            LIMIT 1
            """,
            (code, stock["market_type"], report_period, report_period),
        ).fetchone()
        if valuation:
            item = dict(valuation)
            item["report_period"] = report_period
            annual_valuations.append(item)
    data["annual_valuations"] = annual_valuations
    data["missing"] = missing_for_code(conn, code, stock["market_type"])
    return data
def latest_reports(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM update_reports ORDER BY started_at DESC LIMIT 30").fetchall()
    return [dict(row) for row in rows]
def missing_for_code(conn: sqlite3.Connection, code: str, market_type: str | None = None) -> list[dict]:
    out = []
    if market_type:
        out.extend(
            dict(row)
            for row in conn.execute(
                """
                SELECT data_type, reason, source, updated_at
                FROM stock_data_issues
                WHERE market_type = ? AND code = ?
                ORDER BY data_type
                """,
                (market_type, code),
            ).fetchall()
        )
    rows = conn.execute("SELECT * FROM update_reports ORDER BY started_at DESC LIMIT 30").fetchall()
    for row in rows:
        try:
            note = json.loads(row["notes"] or "{}")
        except Exception:
            continue
        for item in note.get("missing", []):
            if item.get("code") == code and (market_type is None or item.get("market_type", DEFAULT_MARKET) == market_type):
                out.append(item)
    if market_type == "美股":
        for row in conn.execute(
            """
            SELECT data_type, target_year, error, updated_at
            FROM us_update_tasks
            WHERE code = ? AND COALESCE(error, '') <> ''
            ORDER BY updated_at DESC
            """,
            (code,),
        ).fetchall():
            out.append(
                {
                    "update_date": str(row["updated_at"] or "")[:10],
                    "market_type": market_type,
                    "code": code,
                    "name": "",
                    "data_type": row["data_type"],
                    "field_name": str(row["target_year"] or ""),
                    "source": "美股后台任务",
                    "reason": row["error"],
                    "created_at": row["updated_at"],
                }
            )
    return out[:50]
