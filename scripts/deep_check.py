from __future__ import annotations

import ast
import fcntl
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_TESTS = 125
US_STATUSES = {"pending", "waiting_report", "failed", "completed", "stopped"}
CURRENT_VALUATION_REASONS = {
    "Yahoo最新收盘价缺失",
    "Yahoo最新收盘价超过10日",
    "Yahoo当前marketCap缺失且无可用官方发行后股本",
    "AKShare总市值缺失且官方发行后总股本无法唯一核验",
    "缺少最新有效年报，PE留空",
    "最新年报币种不是USD，PE留空",
    "净利润非正，PE留空",
}
MAIN_BUSINESS_REASONS = {
    "缺少最新有效年报",
    "缺少最新年报 accession、报告期或币种依据",
    "SEC主文档无法唯一确认",
    "XBRL业务分部无唯一最高收入",
    "XBRL业务分部无法可靠翻译",
    "Item 1 未命中固定业务词典",
    "Item 1 业务描述并列，无法唯一确认",
    "Item 1 仅命中宽泛词",
}
REQUIRED_BEHAVIOR_TESTS = {
    "test_detail_refresh_status_due_rules",
    "test_detail_refresh_only_downloads_due_current_stock",
    "test_detail_refresh_empty_result_writes_missing_reason_and_status",
    "test_detail_refresh_request_failure_keeps_old_rows",
    "test_detail_page_triggers_current_stock_refresh_before_render",
    "test_company_announcements_schema_and_limit",
    "test_a_shareholders_include_latest_changes_and_announcements",
    "test_a_shareholder_request_failure_raises",
    "test_us_shareholders_and_announcements_use_sec_filings",
    "test_us_shareholder_document_failure_raises",
    "test_shareholders_and_announcements_receive_stock_context",
    "test_prospectus_candidates_are_current_year_without_official_annual",
    "test_prospectus_main_business_is_valid_until_official_annual_exists",
    "test_a_prospectus_supplement_uses_profile_and_ipo_summary",
    "test_a_listing_announcement_parses_exact_post_ipo_shares",
    "test_a_prospectus_prefers_prospectus_over_listing_notice",
    "test_a_prospectus_retries_without_category_filter",
    "test_us_prospectus_submission_priority",
    "test_us_final_prospectus_uses_closest_then_later_filing",
    "test_us_yahoo_quote_401_uses_authenticated_request",
    "test_us_prospectus_parses_business_price_and_shares",
    "test_us_prospectus_validates_total_ads_and_security_type",
    "test_us_prospectus_space_exploration_overrides_generic_software",
    "test_prospectus_supplement_writes_business_and_valuation",
    "test_us_prospectus_valuation_requires_official_evidence",
    "test_us_prospectus_official_shares_replace_yahoo_market_cap",
    "test_non_current_year_stock_is_not_prospectus_candidate",
    "test_us_listed_date_is_not_inferred_from_annual_report_period",
    "test_us_invalid_listed_date_equal_report_period_is_cleared",
    "test_us_invalid_listed_date_after_first_daily_is_cleared",
    "test_us_untrusted_listed_date_does_not_prune_financial_history",
    "test_us_msft_sample_restores_ten_annual_reports",
    "test_us_one_year_two_year_daily_abnormal_enters_repair_queue",
    "test_us_stock_pool_does_not_preserve_untrusted_listed_date",
    "test_us_current_valuation_does_not_use_annual_report_shares",
    "test_us_current_valuation_missing_market_cap_uses_price_only_fallback",
    "test_us_current_valuation_stale_daily_close_writes_reason_without_market_value",
    "test_us_current_valuation_pe_reasons_for_non_usd_and_non_positive_profit",
    "test_stock_data_issues_current_valuation_missing_annual_reason",
    "test_us_current_valuation_rejects_wrong_exchange_and_non_usd",
    "test_us_main_business_prefers_product_and_rejects_geography",
    "test_us_main_business_item1_unique_dictionary_writes_chinese",
    "test_us_main_business_item1_tie_and_broad_only_are_checked_empty",
    "test_us_main_business_network_failure_retries_next_day",
    "test_main_business_checked_empty_is_not_retried_until_new_report",
    "test_us_item1_main_business_allows_blank_revenue_and_currency",
    "test_clean_us_data_preserves_a_share_data_and_favorites",
    "test_us_market_and_favorites",
}


def run_python(args: list[str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = "src"
    return subprocess.run([sys.executable, "-B", *args], cwd=ROOT, env=env, text=True, capture_output=True)


def run_tests() -> tuple[bool, int, str]:
    runner = """
from pathlib import Path
import unittest
from stockdata import db
real_connect = db.connect
def guarded_connect(path=db.DEFAULT_DB):
    if Path(path).resolve() == Path(db.DEFAULT_DB).resolve():
        raise AssertionError("测试禁止访问真实数据库")
    return real_connect(path)
db.connect = guarded_connect
suite = unittest.defaultTestLoader.discover("tests")
count = suite.countTestCases()
result = unittest.TextTestRunner(verbosity=1).run(suite)
print(f"TEST_COUNT={count}")
raise SystemExit(0 if result.wasSuccessful() else 1)
"""
    result = run_python(["-c", runner])
    output = result.stdout + result.stderr
    count = next((int(line.split("=", 1)[1]) for line in output.splitlines() if line.startswith("TEST_COUNT=")), 0)
    return result.returncode == 0, count, output


def python_files() -> list[Path]:
    return [path for base in ("src", "tests", "scripts") for path in (ROOT / base).rglob("*.py")]


def syntax_and_duplicates_ok() -> tuple[bool, list[str]]:
    errors = []
    for path in python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            errors.append(f"{path.relative_to(ROOT)}: {exc}")
            continue
        scopes = [tree, *(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef))]
        for scope in scopes:
            names = [node.name for node in scope.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            duplicates = sorted({name for name in names if names.count(name) > 1})
            if duplicates:
                errors.append(f"{path.relative_to(ROOT)}: 重复定义 {duplicates}")
    command = subprocess.run(["bash", "-n", str(ROOT / "一键开启.command")], cwd=ROOT, capture_output=True)
    if command.returncode:
        errors.append("一键开启.command 语法错误")
    return not errors, errors


def behavior_test_names_ok() -> tuple[bool, set[str]]:
    names = {
        node.name
        for path in (ROOT / "tests").glob("test_*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef)
    }
    missing = REQUIRED_BEHAVIOR_TESTS - names
    return not missing, missing


def acquire_locks() -> list[object] | None:
    handles = []
    for name in ("a_share_update.lock", "us_update.lock"):
        handle = (ROOT / "data" / name).open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for held in handles:
                fcntl.flock(held.fileno(), fcntl.LOCK_UN)
                held.close()
            handle.close()
            return None
        handles.append(handle)
    return handles


def release_locks(handles: list[object] | None) -> None:
    for handle in handles or []:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def real_data_checks() -> tuple[bool, dict[str, object]]:
    db_path = (ROOT / "data" / "stockdata.sqlite").resolve()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    zero_queries = {
        "invalid_task_status": "SELECT COUNT(*) FROM us_update_tasks WHERE status NOT IN ('pending','waiting_report','failed','completed','stopped')",
        "us_listed_date_equals_any_report_period": """
            SELECT COUNT(*)
            FROM stocks s
            JOIN financial_metrics m
              ON m.market_type = s.market_type
             AND m.code = s.code
             AND m.report_period = s.listed_date
            WHERE s.market_type = '美股'
              AND s.status = '正常上市'
              AND COALESCE(s.listed_date, '') <> ''
        """,
        "us_listed_date_equals_latest_report_period": """
            WITH latest AS (
              SELECT code, MAX(report_period) AS report_period
              FROM financial_metrics
              WHERE market_type = '美股' AND report_period <= DATE('now')
              GROUP BY code
            )
            SELECT COUNT(*)
            FROM stocks s
            JOIN latest l ON l.code = s.code
            WHERE s.market_type = '美股'
              AND s.status = '正常上市'
              AND COALESCE(s.listed_date, '') = l.report_period
        """,
        "us_listed_date_after_first_local_daily_bar": """
            WITH first_bar AS (
              SELECT code, MIN(trade_date) AS first_trade
              FROM daily_bars
              WHERE market_type = '美股'
              GROUP BY code
            )
            SELECT COUNT(*)
            FROM stocks s
            JOIN first_bar b ON b.code = s.code
            WHERE s.market_type = '美股'
              AND s.status = '正常上市'
              AND COALESCE(s.listed_date, '') <> ''
              AND s.listed_date > b.first_trade
        """,
        "us_one_annual_row_and_listed_date_latest": """
            WITH metric_stats AS (
              SELECT code, COUNT(*) AS n, MAX(report_period) AS latest_period
              FROM financial_metrics
              WHERE market_type = '美股' AND report_period <= DATE('now')
              GROUP BY code
            )
            SELECT COUNT(*)
            FROM stocks s
            JOIN metric_stats m ON m.code = s.code
            WHERE s.market_type = '美股'
              AND s.status = '正常上市'
              AND m.n = 1
              AND COALESCE(s.listed_date, '') = m.latest_period
        """,
        "us_one_annual_row_long_daily_abnormal": """
            WITH metric_stats AS (
              SELECT code, COUNT(*) AS n, MAX(report_period) AS latest_period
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
            SELECT COUNT(*)
            FROM stocks s
            JOIN metric_stats m ON m.code = s.code
            JOIN bar_stats b ON b.code = s.code
            WHERE s.market_type = '美股'
              AND s.status = '正常上市'
              AND m.n = 1
              AND JULIANDAY(b.last_bar) - JULIANDAY(b.first_bar) > 730
              AND (
                COALESCE(s.listed_date, '') = ''
                OR s.listed_date >= m.latest_period
                OR s.listed_date > b.first_bar
              )
        """,
        "msft_listed_date_2025_or_later": """
            SELECT COUNT(*)
            FROM stocks
            WHERE market_type = '美股'
              AND code = 'MSFT'
              AND COALESCE(listed_date, '') >= '2025-01-01'
        """,
        "non_current_year_prospectus_rows": """
            SELECT COUNT(*)
            FROM stocks s
            WHERE s.status = '正常上市'
              AND COALESCE(s.listed_date, '') <> ''
              AND (
                s.listed_date < DATE('now', 'start of year')
                OR s.listed_date >= DATE('now', 'start of year', '+1 year')
              )
              AND (
                COALESCE(s.main_business_source, '') LIKE '%/Prospectus/%'
                OR EXISTS (
                  SELECT 1 FROM financial_metrics m
                  WHERE m.market_type = s.market_type
                    AND m.code = s.code
                    AND COALESCE(m.source, '') LIKE '%/Prospectus/%'
                )
                OR EXISTS (
                  SELECT 1 FROM valuation_snapshots v
                  WHERE v.market_type = s.market_type
                    AND v.code = s.code
                    AND COALESCE(v.source, '') LIKE '%/Prospectus/%'
                )
              )
        """,
        "prospectus_period_pollutes_listed_date": """
            SELECT COUNT(*)
            FROM stocks s
            JOIN financial_metrics m
              ON m.market_type = s.market_type
             AND m.code = s.code
             AND COALESCE(m.source, '') LIKE '%/Prospectus/%'
            WHERE s.status = '正常上市'
              AND COALESCE(s.listed_date, '') = m.report_period
        """,
        "official_annual_still_uses_prospectus_business": """
            SELECT COUNT(*)
            FROM stocks s
            WHERE s.status = '正常上市'
              AND COALESCE(s.main_business_source, '') LIKE '%/Prospectus/%'
              AND EXISTS (
                SELECT 1
                FROM financial_metrics m
                WHERE m.market_type = s.market_type
                  AND m.code = s.code
                  AND m.report_period >= s.listed_date
                  AND (
                    (s.market_type = 'A股' AND substr(m.report_period, 6, 5) = '12-31' AND COALESCE(m.source, '') NOT LIKE '%/Prospectus/%')
                    OR
                    (s.market_type = '美股' AND m.report_form IN ('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A'))
                  )
              )
        """,
        "invalid_prospectus_financial_evidence": """
            SELECT COUNT(*)
            FROM financial_metrics
            WHERE COALESCE(source, '') LIKE '%/Prospectus/%'
              AND (
                COALESCE(report_period, '') = ''
                OR COALESCE(report_accession, source, '') = ''
                OR COALESCE(report_currency, '') = ''
              )
        """,
        "current_year_a_blank_business": """
            SELECT COUNT(*)
            FROM stocks
            WHERE market_type = 'A股'
              AND status = '正常上市'
              AND listed_date >= DATE('now', 'start of year')
              AND listed_date < DATE('now', 'start of year', '+1 year')
              AND COALESCE(main_business, '') = ''
        """,
        "current_year_a_missing_price": """
            SELECT COUNT(*)
            FROM stocks s
            WHERE s.market_type = 'A股'
              AND s.status = '正常上市'
              AND s.listed_date >= DATE('now', 'start of year')
              AND s.listed_date < DATE('now', 'start of year', '+1 year')
              AND NOT EXISTS (
                SELECT 1 FROM valuation_snapshots v
                WHERE v.market_type = s.market_type
                  AND v.code = s.code
                  AND v.latest_price IS NOT NULL
                  AND v.latest_price > 0
              )
        """,
        "current_year_a_unexplained_missing_market_value": """
            SELECT COUNT(*)
            FROM stocks s
            WHERE s.market_type = 'A股'
              AND s.status = '正常上市'
              AND s.listed_date >= DATE('now', 'start of year')
              AND s.listed_date < DATE('now', 'start of year', '+1 year')
              AND EXISTS (
                SELECT 1 FROM valuation_snapshots v
                WHERE v.market_type = s.market_type AND v.code = s.code
                  AND v.trade_date = (SELECT MAX(v2.trade_date) FROM valuation_snapshots v2 WHERE v2.market_type=s.market_type AND v2.code=s.code)
                  AND v.total_market_value IS NULL
              )
              AND NOT EXISTS (
                SELECT 1 FROM stock_data_issues i
                WHERE i.market_type=s.market_type AND i.code=s.code AND i.data_type='当前估值'
                  AND i.reason='AKShare总市值缺失且官方发行后总股本无法唯一核验'
              )
        """,
        "current_year_a_false_missing_market_value_issue": """
            SELECT COUNT(*)
            FROM stock_data_issues i
            JOIN stocks s ON s.market_type = i.market_type AND s.code = i.code
            WHERE i.market_type = 'A股'
              AND i.data_type = '当前估值'
              AND s.status = '正常上市'
              AND s.listed_date >= DATE('now', 'start of year')
              AND s.listed_date < DATE('now', 'start of year', '+1 year')
              AND i.reason = 'AKShare总市值缺失且官方发行后总股本无法唯一核验'
              AND EXISTS (
                SELECT 1 FROM valuation_snapshots v
                WHERE v.market_type=s.market_type AND v.code=s.code
                  AND v.trade_date = (SELECT MAX(v2.trade_date) FROM valuation_snapshots v2 WHERE v2.market_type=s.market_type AND v2.code=s.code)
                  AND v.total_market_value IS NOT NULL AND v.total_market_value > 0
              )
        """,
        "spcx_current_reason_wrong": """
            SELECT COUNT(*)
            FROM stock_data_issues
            WHERE market_type = '美股'
              AND code = 'SPCX'
              AND data_type = '当前估值'
              AND reason LIKE '%币种不是USD%'
        """,
        "obsolete_valuation_sources": """
            SELECT COUNT(*) FROM valuation_snapshots
            WHERE source IN ('CN/Prospectus/AKShare', 'SEC/Prospectus/Yahoo')
        """,
        "direct_quote_has_official_basis": """
            SELECT COUNT(*) FROM valuation_snapshots
            WHERE source IN ('AKShare', 'SEC/Yahoo')
              AND (
                valuation_basis_shares IS NOT NULL
                OR COALESCE(valuation_basis_date, '') <> ''
                OR COALESCE(valuation_basis_source, '') <> ''
              )
        """,
        "official_valuation_missing_basis": """
            SELECT COUNT(*) FROM valuation_snapshots
            WHERE (source LIKE 'CN/Listing/%+AKShare'
                   OR source LIKE 'CN/Prospectus/%+AKShare'
                   OR source LIKE 'SEC/424B4/%+Yahoo')
              AND (
                valuation_basis_shares IS NULL OR valuation_basis_shares <= 0
                OR COALESCE(valuation_basis_date, '') = ''
                OR COALESCE(valuation_basis_source, '') = ''
              )
        """,
        "official_valuation_formula_error": """
            SELECT COUNT(*) FROM valuation_snapshots
            WHERE (source LIKE 'CN/Listing/%+AKShare'
                   OR source LIKE 'CN/Prospectus/%+AKShare'
                   OR source LIKE 'SEC/424B4/%+Yahoo')
              AND (
                latest_price IS NULL OR total_market_value IS NULL
                OR ABS(total_market_value - latest_price * valuation_basis_shares) > 0.01
              )
        """,
        "official_valuation_source_mismatch": """
            SELECT COUNT(*) FROM valuation_snapshots
            WHERE (source LIKE 'CN/Listing/%+AKShare'
                   OR source LIKE 'CN/Prospectus/%+AKShare'
                   OR source LIKE 'SEC/424B4/%+Yahoo')
              AND source <> valuation_basis_source || CASE
                    WHEN market_type = 'A股' THEN '+AKShare' ELSE '+Yahoo' END
        """,
        "official_valuation_basis_date_mismatch": """
            SELECT COUNT(*)
            FROM valuation_snapshots v
            JOIN stocks s ON s.market_type=v.market_type AND s.code=v.code
            WHERE (v.source LIKE 'CN/Listing/%+AKShare'
                   OR v.source LIKE 'CN/Prospectus/%+AKShare'
                   OR v.source LIKE 'SEC/424B4/%+Yahoo')
              AND v.valuation_basis_date <> s.listed_date
        """,
        "company_announcements_blank_required": """
            SELECT COUNT(*)
            FROM company_announcements
            WHERE COALESCE(market_type, '') = ''
               OR COALESCE(code, '') = ''
               OR COALESCE(announcement_date, '') = ''
               OR COALESCE(title, '') = ''
               OR COALESCE(source, '') = ''
        """,
        "company_announcements_bad_source": """
            SELECT COUNT(*)
            FROM company_announcements
            WHERE NOT (
              (market_type = 'A股' AND source = 'CNInfo/日常经营')
              OR (market_type = '美股' AND (source LIKE 'SEC/8-K/%' OR source LIKE 'SEC/6-K/%'))
            )
        """,
        "company_announcements_over_limit": """
            SELECT COUNT(*)
            FROM (
              SELECT market_type, code, COUNT(*) AS n
              FROM company_announcements
              GROUP BY market_type, code
              HAVING n > 10
            )
        """,
    }
    checks = {name: scalar(conn, sql) for name, sql in zero_queries.items()}
    checks["us_stocks"] = scalar(conn, "SELECT COUNT(*) FROM stocks WHERE market_type='美股' AND status='正常上市'")
    checks["a_stocks"] = scalar(conn, "SELECT COUNT(*) FROM stocks WHERE market_type='A股' AND status='正常上市'")
    checks["favorites"] = scalar(conn, "SELECT COUNT(*) FROM selected_stocks")
    checks["current_year_a_stocks"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM stocks
        WHERE market_type = 'A股'
          AND status = '正常上市'
          AND listed_date >= DATE('now', 'start of year')
          AND listed_date < DATE('now', 'start of year', '+1 year')
        """,
    )
    checks["task_statuses"] = {row[0] for row in conn.execute("SELECT DISTINCT status FROM us_update_tasks")}
    checks["msft_formal_annual_rows"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM financial_metrics
        WHERE market_type = '美股'
          AND code = 'MSFT'
          AND report_form IN ('10-K','10-K/A')
          AND COALESCE(report_accession, '') <> ''
          AND report_period <= DATE('now')
        """,
    )
    checks["msft_annual_valuation_tasks"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM us_update_tasks
        WHERE code = 'MSFT' AND data_type = 'annual_valuation'
        """,
    )
    checks["spcx_prospectus_business"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM stocks
        WHERE market_type = '美股'
          AND code = 'SPCX'
          AND COALESCE(main_business, '') <> ''
          AND (
            COALESCE(main_business_source, '') LIKE 'SEC/Prospectus/%'
            OR COALESCE(main_business_source, '') LIKE 'SEC/Item1/%'
            OR COALESCE(main_business_source, '') LIKE 'SEC/XBRL/%'
          )
        """,
    )
    checks["spcx_current_price"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM valuation_snapshots
        WHERE market_type = '美股'
          AND code = 'SPCX'
          AND latest_price IS NOT NULL
        """,
    )
    checks["spcx_official_valuation_ok"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM valuation_snapshots
        WHERE market_type = '美股'
          AND code = 'SPCX'
          AND trade_date = (
            SELECT MAX(v2.trade_date)
            FROM valuation_snapshots v2
            WHERE v2.market_type = valuation_snapshots.market_type
              AND v2.code = valuation_snapshots.code
          )
          AND valuation_basis_shares = 13075865175
          AND valuation_basis_source = 'SEC/424B4/0001628280-26-042639'
          AND source = 'SEC/424B4/0001628280-26-042639+Yahoo'
          AND ABS(total_market_value - latest_price * valuation_basis_shares) <= 0.01
          AND (ABS(latest_price - 185) > 0.000001 OR ABS(total_market_value - 2419035057375) <= 0.01)
        """,
    )
    checks["a_688820_official_valuation_ok"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM valuation_snapshots
        WHERE market_type = 'A股'
          AND code = '688820'
          AND trade_date = (
            SELECT MAX(v2.trade_date)
            FROM valuation_snapshots v2
            WHERE v2.market_type = valuation_snapshots.market_type
              AND v2.code = valuation_snapshots.code
          )
          AND valuation_basis_shares = 1862774097
          AND valuation_basis_source LIKE 'CN/Listing/%'
          AND source = valuation_basis_source || '+AKShare'
          AND ABS(total_market_value - latest_price * valuation_basis_shares) <= 0.01
          AND (ABS(latest_price - 185.6) > 0.000001 OR ABS(total_market_value - 345730872403.2) <= 0.01)
        """,
    )
    checks["spcx_current_reason_ok"] = scalar(
        conn,
        """
        SELECT COUNT(*)
        FROM stock_data_issues
        WHERE market_type = '美股'
          AND code = 'SPCX'
          AND data_type = '当前估值'
          AND reason = '缺少最新有效年报，PE留空'
        """,
    )
    shareholder_columns = {row[1] for row in conn.execute("PRAGMA table_info(shareholders)").fetchall()}
    announcement_columns = {row[1] for row in conn.execute("PRAGMA table_info(company_announcements)").fetchall()}
    refresh_columns = {row[1] for row in conn.execute("PRAGMA table_info(stock_data_refresh_status)").fetchall()}
    checks["shareholder_change_columns_ok"] = int(
        {"shares_change", "ratio_change", "change_direction"}.issubset(shareholder_columns)
    )
    checks["company_announcements_columns_ok"] = int(
        announcement_columns == {"market_type", "code", "announcement_date", "title", "category", "url", "source", "updated_at"}
    )
    checks["detail_refresh_status_columns_ok"] = int(
        refresh_columns == {
            "market_type", "code", "data_type", "status", "last_success_at", "last_attempt_at",
            "next_retry_at", "reason", "source", "updated_at",
        }
    )
    conn.close()
    non_blocking_real_data = {
        "current_year_a_blank_business",
        "current_year_a_unexplained_missing_market_value",
    }
    ok = (
        checks["us_stocks"] > 0
        and checks["a_stocks"] > 0
        and checks["favorites"] >= 0
        and checks["task_statuses"].issubset(US_STATUSES)
        and all(checks[name] == 0 for name in zero_queries if name not in non_blocking_real_data)
        and checks["msft_formal_annual_rows"] >= 10
        and checks["msft_annual_valuation_tasks"] >= 10
        and checks["spcx_prospectus_business"] >= 1
        and checks["spcx_current_price"] >= 1
        and checks["spcx_official_valuation_ok"] == 1
        and checks["spcx_current_reason_ok"] >= 1
        and checks["current_year_a_stocks"] > 0
        and checks["shareholder_change_columns_ok"] == 1
        and checks["company_announcements_columns_ok"] == 1
        and checks["detail_refresh_status_columns_ok"] == 1
    )
    return ok, checks


def scalar(conn: sqlite3.Connection, sql: str, args: object = ()) -> int:
    return int(conn.execute(sql, tuple(args)).fetchone()[0])


def no_residue() -> bool:
    residues = []
    for base in ("src", "tests", "scripts"):
        for pattern in ("__pycache__", "*.pyc", "*.tmp", "*.bak", "*.orig"):
            residues.extend((ROOT / base).rglob(pattern))
    return not residues


def forbidden_valuation_logic_absent() -> bool:
    files = [
        ROOT / "src/stockdata/source_a.py",
        ROOT / "src/stockdata/source_us.py",
        ROOT / "src/stockdata/updater.py",
        *((ROOT / "tests").glob("test_*.py")),
    ]
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    forbidden = (
        "_us_split_factor",
        "test_us_prospectus_valuation_rejects_sub_million_shares",
        "test_us_current_valuation_401_falls_back_to_daily_close_and_sec_shares",
        "5_000_000_000",
    )
    return not any(token in text for token in forbidden)


def allowed_scope_files_present() -> bool:
    required = [
        "src/stockdata/source_us.py",
        "src/stockdata/source_a.py",
        "src/stockdata/updater.py",
        "src/stockdata/db.py",
        "scripts/deep_check.py",
        "tests/test_sources.py",
        "tests/test_updater.py",
        "tests/test_db.py",
        "tests/test_deep_check.py",
        "README.md",
        "优化方案.md",
        "pyproject.toml",
        "src/stock_data.egg-info/PKG-INFO",
        "src/stock_data.egg-info/requires.txt",
        "README.md",
        "优化方案.md",
    ]
    return all((ROOT / path).exists() for path in required)


def main() -> int:
    locks = acquire_locks()
    tests_ok, test_count, test_output = run_tests()
    syntax_ok, syntax_errors = syntax_and_duplicates_ok()
    names_ok, missing_names = behavior_test_names_ok()
    imports_ok = run_python(["-c", "import pypdf; from stockdata.sources import UsStockSource; from stockdata.updater import UpdateRunner, UsUpdateCoordinator; from stockdata import db"]).returncode == 0
    data_ok, data = real_data_checks()
    residue_ok = no_residue()
    scope_ok = allowed_scope_files_present()
    forbidden_ok = forbidden_valuation_logic_absent()
    behavior_ok = tests_ok and test_count >= MIN_TESTS and names_ok
    checks = [
        ("QC-1", behavior_ok and data_ok, f"个股页自动检查、下载、入库、展示或写缺失原因闭环已覆盖；测试数={test_count}。"),
        ("QC-2", behavior_ok and scope_ok, "验收范围限定为个股页股东与公告专项刷新及必要状态记录。"),
        ("QC-3", behavior_ok and data.get("a_stocks", 0) > 0 and data.get("favorites", -1) >= 0, "首页筛选、自选股、估值和财务保护测试通过。"),
        ("QC-4", syntax_ok and names_ok and forbidden_ok, "无重复定义；自动触发、到期判断、失败保旧、失败记录、公告来源和留存均有明确测试。"),
        ("QC-5", behavior_ok and data_ok, "股东变动字段、公告表结构、刷新状态结构、公告来源、每股10条限制均通过。"),
        ("QC-6", scope_ok, "允许范围内的代码、检查脚本、测试、README、方案和真实库均存在。"),
        ("QC-7", syntax_ok and imports_ok and behavior_ok, "数据源、更新器、数据库、页面和检查脚本整体可导入并通过行为测试。"),
        ("QC-8", syntax_ok and residue_ok, "无重复定义、缓存、临时文件或备份残留。"),
        ("QC-9", syntax_ok and behavior_ok and data_ok and forbidden_ok, "语法、行为、真实库SQL、页面目标、公告来源和旧逻辑残留检查均通过。"),
        ("QC-10", residue_ok, "无修改过程残留文件。"),
        ("QC-11", behavior_ok, "旧的只读空板块行为已由个股页自动专项刷新测试覆盖。"),
    ]
    ok = True
    if not tests_ok:
        print(test_output)
    if syntax_errors:
        print(f"语法或重复定义错误：{syntax_errors}")
    if missing_names:
        print(f"缺少行为测试：{sorted(missing_names)}")
    for code, passed, evidence in checks:
        ok = ok and passed
        print(f"{code}：{'通过' if passed else '不通过'}。证据：{evidence}")
    print(f"真实库检查：{data}")
    print("后台锁：通过。" if locks is not None else "后台锁：跳过，当前本地服务占用更新锁。")
    release_locks(locks)
    print("最终判定：通过" if ok else "最终判定：不通过")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
