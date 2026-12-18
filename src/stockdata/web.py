from __future__ import annotations
from datetime import datetime
import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from . import db
from .a_share_update import start_a_share_background, trigger_a_share_update
from .fields import SORT_COLUMNS
from .market_config import PAGE_REFRESH_LIMIT, US_MARKET
from .updater import UsUpdateCoordinator, refresh_stock_detail_data
REFRESH_LOCK = threading.Lock()
REFRESH_RUNNING: set[str] = set()
def _fmt(value, suffix: str = "") -> str:
    if value in (None, ""):
        return "暂无数据"
    if isinstance(value, float):
        text = f"{value:.2f}"
    else:
        text = str(value)
    return html.escape(text + suffix)
def _fmt_yi(value) -> str:
    if value in (None, ""):
        return "暂无数据"
    try:
        return html.escape(f"{float(value) / 100000000:.2f}")
    except Exception:
        return _fmt(value)
def _metric_text(row: dict, key: str) -> str:
    if row.get(key) not in (None, ""):
        return _fmt(row.get(key))
    return "暂无数据"
def _list_text(row: dict, key: str, market_type: str, yi: bool = False) -> str:
    value = row.get(key)
    if value in (None, ""):
        return "—" if market_type == US_MARKET else "暂无数据"
    return _fmt_yi(value) if yi else _fmt(value)
def _filters(query: dict) -> dict:
    out = {}
    for key, values in query.items():
        if values and values[0] != "":
            out[key] = values[0]
    return out
def _market_key(market_type: str) -> str:
    return "us" if market_type == US_MARKET else "a"
def _market_from_value(value: str | None) -> str:
    if value in ("us", US_MARKET):
        return US_MARKET
    return db.DEFAULT_MARKET
def _trigger_refresh_update(market_type: str | None = None) -> None:
    markets = [market_type] if market_type else [db.DEFAULT_MARKET, US_MARKET]
    for market in markets:
        if market == db.DEFAULT_MARKET:
            trigger_a_share_update()
            continue
        with REFRESH_LOCK:
            if market in REFRESH_RUNNING:
                continue
            REFRESH_RUNNING.add(market)
        def worker(target_market: str = market) -> None:
            try:
                UsUpdateCoordinator(batch_size=PAGE_REFRESH_LIMIT).run_until_idle()
            finally:
                with REFRESH_LOCK:
                    REFRESH_RUNNING.discard(target_market)
        threading.Thread(target=worker, daemon=True).start()
def _run_manual_update() -> dict:
    trigger_a_share_update()
    _trigger_refresh_update(US_MARKET)
    return {}
def _page(title: str, body: str, active: str) -> bytes:
    nav = [
        ("favorites", "/favorites", "自选股"),
        ("a", "/", "A股财务筛选"),
        ("us", "/us", "美股财务筛选"),
    ]
    nav_html = "".join(
        f'<a class="nav-btn{" active" if key == active else ""}" href="{href}">{label}</a>'
        for key, href, label in nav
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body{{margin:0;background:#f6f7f8;color:#1f2933;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
header{{background:#16212f;color:white;padding:14px 24px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}}
main{{padding:18px 24px}}
a{{color:#0f6abf;text-decoration:none}}
.nav{{display:flex;gap:8px;flex-wrap:wrap}}
.nav-btn{{height:30px;display:inline-flex;align-items:center;border:1px solid #486581;border-radius:6px;color:white;padding:0 10px;background:#243447}}
.nav-btn.active{{background:white;color:#16212f;border-color:white}}
.bar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}}
.field{{display:flex;flex-direction:column;gap:4px}}
.field label{{font-size:12px;color:#52606d}}
input,select,button{{height:32px;border:1px solid #c8d0d9;border-radius:6px;background:white;padding:0 8px}}
input[type=checkbox]{{height:auto}}
button{{background:#0f6abf;color:white;border-color:#0f6abf;cursor:pointer}}
.check{{height:32px;display:flex;align-items:center;gap:6px;color:#52606d;font-size:12px}}
.fav{{margin-right:6px;vertical-align:middle}}
.sort{{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;margin-left:4px;border-radius:4px;color:#0f6abf;font-weight:700}}
.sort:hover{{background:#dcecff}}
.notice{{background:#fff8db;border:1px solid #f0d36a;border-radius:8px;padding:10px 12px;margin-bottom:14px}}
.summary{{color:#52606d;margin-bottom:12px}}
table{{width:100%;border-collapse:collapse;background:white}}
th,td{{border-bottom:1px solid #e5e9ef;padding:8px;text-align:left;white-space:nowrap}}
th{{background:#edf1f5}}
thead th{{position:sticky;top:0;z-index:2}}
.th-label{{display:inline-block;line-height:1.15;vertical-align:middle}}
.name-col{{width:8em;min-width:8em;max-width:8em;white-space:normal;word-break:break-word;overflow-wrap:anywhere;line-height:1.25}}
.name-en{{display:block;color:#6b7684;font-size:12px;line-height:1.2;margin-top:2px}}
.business-col{{width:6em;min-width:6em;max-width:6em;white-space:normal;word-break:break-all;overflow-wrap:anywhere;line-height:1.25}}
.business-inline{{display:inline-block;width:6em;min-width:6em;max-width:6em;white-space:normal;word-break:break-all;overflow-wrap:anywhere;vertical-align:top;line-height:1.25}}
tr.hl-row td,td.hl-col,th.hl-col{{background:rgba(72,187,120,.14)}}
td.hl-active{{background:rgba(72,187,120,.22)}}
.yoy-col{{background:rgba(255,229,100,.24)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}}
.panel{{background:white;border:1px solid #e5e9ef;border-radius:8px;padding:12px;overflow:auto}}
.muted{{color:#a7b0bd}}
.panel .muted,.summary,.field label,.check{{color:#52606d}}
.dividend-done{{color:#137333;font-weight:600}}
.dividend-pending{{color:#b3261e;font-weight:600}}
</style>
<script>
function clearTableGuide(table){{
  table.querySelectorAll('.hl-row,.hl-col,.hl-active').forEach(function(el){{
    el.classList.remove('hl-row','hl-col','hl-active');
  }});
}}
document.addEventListener('mouseover', function(event){{
  var cell = event.target.closest('td,th');
  if (!cell) return;
  var table = cell.closest('table.guide-table');
  if (!table) return;
  clearTableGuide(table);
  var index = cell.cellIndex;
  cell.classList.add('hl-active');
  if (cell.parentElement) cell.parentElement.classList.add('hl-row');
  table.querySelectorAll('tr').forEach(function(row){{
    if (row.children[index]) row.children[index].classList.add('hl-col');
  }});
}});
document.addEventListener('mouseleave', function(event){{
  var table = event.target.closest && event.target.closest('table.guide-table');
  if (table) clearTableGuide(table);
}}, true);
document.addEventListener('change', function(event){{
  var box = event.target.closest('input.fav');
  if (!box) return;
  fetch('/api/favorites', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{code: box.dataset.code, market_type: box.dataset.market, selected: box.checked}})
  }}).then(function(resp) {{
    if (!resp.ok) box.checked = !box.checked;
  }}).catch(function() {{
    box.checked = !box.checked;
  }});
}});
</script>
</head>
<body><header><strong>股票数据</strong><nav class="nav">{nav_html}</nav></header><main>{body}</main></body></html>""".encode()
def render_index(
    conn,
    filters: dict,
    market_type: str = db.DEFAULT_MARKET,
    favorites_only: bool = False,
) -> bytes:
    if favorites_only:
        rows = []
        for market in (db.DEFAULT_MARKET, US_MARKET):
            rows.extend(db.list_stocks(conn, filters, limit=100000, market_type=market, favorites_only=True))
        rows = _sort_rows(rows, filters)
        counts = _combined_counts(conn)
        base_path = "/favorites"
        title = "自选股"
        active = "favorites"
    else:
        rows = db.list_stocks(conn, filters, limit=100000, market_type=market_type)
        counts = db.stock_counts(conn, market_type)
        base_path = "/" if market_type == db.DEFAULT_MARKET else "/us"
        title = "A股财务筛选" if market_type == db.DEFAULT_MARKET else "美股财务筛选"
        active = _market_key(market_type)
    result_count = len(rows)
    def inp(name, label, unit=""):
        value = html.escape(str(filters.get(name, "")))
        unit_text = f"({html.escape(unit)})" if unit else ""
        return f'<div class="field"><label>{html.escape(label)}{unit_text}</label><input autocomplete="off" name="{name}" value="{value}" placeholder="纯数字"></div>'
    def checkbox(name, label):
        checked = " checked" if filters.get(name) else ""
        return f'<label class="check"><input type="checkbox" name="{name}" value="1"{checked}> {html.escape(label)}</label>'
    active_filters = bool(filters)
    def sort_link(field: str) -> str:
        current_sort = str(filters.get("sort") or "total_market_value")
        current_order = str(filters.get("order") or "desc").lower()
        current_order = "asc" if current_order == "asc" else "desc"
        query = {key: value for key, value in filters.items() if key not in {"sort", "order"}}
        if current_sort == field:
            if current_order == "desc":
                icon, next_sort, next_order, link_title = "↓", field, "asc", "当前从大到小，点击切换为从小到大"
            else:
                icon, next_sort, next_order, link_title = "↑", "none", "", "当前从小到大，点击取消排序"
        else:
            icon, next_sort, next_order, link_title = "↕", field, "desc", "点击按此字段从大到小排序"
        query["sort"] = next_sort
        if next_order:
            query["order"] = next_order
        href = base_path + "?" + urlencode(query)
        return f'<a class="sort" href="{html.escape(href)}" title="{html.escape(link_title)}">{icon}</a>'
    form = f"""
    <div class="notice">百分比字段统一填纯数字：20 代表 20%，不是 0.2；统计年限填 10 表示最近 10 年年报财务和最近 10 个已结束年度股息率都要满足已填写条件。</div>
    <div class="summary">筛选结果（{result_count}）。股票池：{counts["stocks"]}，财务记录：{counts["financial_metrics"]}，估值快照：{counts["valuation_snapshots"]}。</div>
    <form class="bar" autocomplete="off">
      {inp("stats_years", "统计年限", "年")}
      {inp("gross_margin_min", "毛利率>", "%")}
      {inp("net_margin_min", "净利率>", "%")}
      {inp("revenue_yoy_min", "营收同比>", "%")}
      {inp("net_profit_yoy_min", "净利润同比>", "%")}
      {inp("debt_asset_ratio_max", "资产负债率<", "%")}
      {inp("receivable_days_max", "应收账款天数<", "天")}
      {inp("dividend_yield_min", "股息率>", "%")}
      {inp("pe_max", "市盈率<")}
      {checkbox("cashflow_gt_net_profit", "经营现金流>净利润")}
      <button type="submit">筛选（{result_count}）</button>
      <a href="{base_path}">清空</a>
    </form>
    """
    if active_filters and not rows:
        form += '<div class="notice">当前筛选没有命中结果。请先点“清空”，或降低筛选条件；没有财务指标的股票不会参与财务筛选。</div>'
    return _page(title, form + _table(rows, sort_link, market_type if not favorites_only else None), active)
def _combined_counts(conn) -> dict:
    out = {"stocks": 0, "financial_metrics": 0, "valuation_snapshots": 0, "daily_bars": 0}
    for market in (db.DEFAULT_MARKET, US_MARKET):
        counts = db.stock_counts(conn, market)
        for key, value in counts.items():
            out[key] += value
    return out
def _sort_rows(rows: list[dict], filters: dict) -> list[dict]:
    sort = str(filters.get("sort") or "total_market_value")
    order = str(filters.get("order") or "desc").lower()
    if sort == "none":
        return sorted(rows, key=lambda row: (str(row.get("market_type", "")), str(row.get("code", ""))))
    fields = {field for _, field in SORT_COLUMNS}
    if sort not in fields:
        sort = "total_market_value"
    def key(row: dict):
        value = row.get(sort)
        number = float(value) if value not in (None, "") else 0.0
        if order == "asc":
            return (value in (None, ""), number, str(row.get("code", "")))
        return (value in (None, ""), -number, str(row.get("code", "")))
    return sorted(rows, key=key)
def _table(rows: list[dict], sort_link, market_type: str | None) -> str:
    def th(label: str, field: str | None = None) -> str:
        return f'<th{_column_class(field)}><span class="th-label">{_header_label(label)}</span>{sort_link(field) if field else ""}</th>'
    body = (
        '<table class="guide-table"><thead><tr>'
        + th("代码")
        + '<th class="name-col"><span class="th-label">名称</span></th>'
        + '<th class="business-col">主营业务</th>'
        + "".join(th(_market_value_label(label, market_type), field) for label, field in SORT_COLUMNS)
        + th("报告期")
        + "</tr></thead><tbody>"
    )
    for row in rows:
        body += "<tr>"
        market_type = row.get("market_type") or db.DEFAULT_MARKET
        code = str(row["code"])
        checked = " checked" if int(row.get("is_favorite") or 0) else ""
        detail_href = f'/stock/{_market_key(market_type)}/{quote(code)}'
        body += (
            f'<td><input class="fav" type="checkbox" data-code="{html.escape(code)}" '
            f'data-market="{html.escape(market_type)}"{checked}>'
            f'<a href="{detail_href}">{html.escape(code)}</a></td>'
        )
        main_business = row.get("main_business") or "暂无数据"
        main_business_text = html.escape(main_business)
        name_text = html.escape(row["name"])
        name_cn = html.escape(row.get("name_cn") or "")
        display_name = f'{name_cn}<span class="name-en">{name_text}</span>' if name_cn else name_text
        body += f'<td class="name-col" title="{name_text}">{display_name}</td><td class="business-col" title="{main_business_text}">{main_business_text}</td>'
        body += f"<td>{_list_text(row, 'total_market_value', market_type, yi=True)}</td>"
        body += f"<td>{_list_text(row, 'pe', market_type)}</td>"
        body += f"<td>{_list_text(row, 'roe', market_type)}</td>"
        body += f"<td>{_list_text(row, 'cashflow_net_profit_ratio', market_type)}</td>"
        for key in ["gross_margin", "net_margin", "revenue_yoy", "net_profit_yoy", "debt_asset_ratio", "receivable_days", "dividend_yield"]:
            text = _list_text(row, key, market_type)
            cls = _dividend_class(row.get("dividend_status")) if key == "dividend_yield" else _column_class(key)
            body += f'<td{cls}>{text}</td>'
        body += f"<td>{_list_text(row, 'report_period', market_type)}</td>"
        body += "</tr>"
    body += "</tbody></table>"
    return body
def _market_value_label(label: str, market_type: str | None) -> str:
    if label != "市值(亿)":
        return label
    if market_type == US_MARKET:
        return "市值(亿美元)"
    if market_type == db.DEFAULT_MARKET:
        return "市值(亿元)"
    return label
def _header_label(label: str) -> str:
    lines = {
        "经营现金流/净利润": ["经营现金", "流/净利润"],
        "净利润同比(%)": ["净利润", "同比(%)"],
        "资产负债率(%)": ["资产负债", "率(%)"],
        "应收账款天数": ["应收账款", "天数"],
    }.get(label)
    if lines is None:
        return html.escape(label)
    return "<br>".join(html.escape(line) for line in lines)
def _column_class(field: str | None) -> str:
    return ' class="yoy-col"' if field in {"revenue_yoy", "net_profit_yoy"} else ""
ANNUAL_DIVIDEND_VALUE_STATUSES = {"已计算", "已实施", "待实施", "无现金分红"}
def _dividend_class(status: object) -> str:
    if status in ("已计算", "已实施"):
        return ' class="dividend-done"'
    if status in ("待实施", "缺失", "异常"):
        return ' class="dividend-pending"'
    return ""
def _dividend_span(text: str, status: object) -> str:
    cls = _dividend_class(status)
    return f"<span{cls}>{text}</span>" if cls else text
def _annual_dividend_row(year: int | str | None, rows: list[dict]) -> dict | None:
    try:
        year = int(str(year or "")[:4])
    except Exception:
        return None
    for row in rows:
        if int(row.get("dividend_year") or 0) == year and row.get("status") in ANNUAL_DIVIDEND_VALUE_STATUSES:
            return row
    return None
def _annual_dividend_value(year: int | str | None, rows: list[dict]):
    row = _annual_dividend_row(year, rows)
    if row:
        return row.get("dividend_yield")
    return None
def _financial_metrics_table(
    rows: list[dict],
    market_type: str,
    annual_dividends: list[dict] | None = None,
    annual_valuations: list[dict] | None = None,
) -> str:
    if not rows:
        return '<p class="muted">暂无数据</p>'
    annual_dividends = annual_dividends or []
    valuation_map = {row.get("report_period"): row for row in (annual_valuations or [])}
    market_label = "市值(亿美元)" if market_type == US_MARKET else "市值(亿元)"
    columns = [
        ("报告期", "report_period", ""),
        (market_label, "total_market_value", ""),
        ("PE", "pe", ""),
        ("ROE(%)", "roe", "%"),
        ("经营现金流/净利润", "cashflow_net_profit_ratio", ""),
        ("毛利率(%)", "gross_margin", "%"),
        ("净利率(%)", "net_margin", "%"),
        ("营收同比(%)", "revenue_yoy", "%"),
        ("净利润同比(%)", "net_profit_yoy", "%"),
        ("资产负债率(%)", "debt_asset_ratio", "%"),
        ("应收账款天数", "receivable_days", "天"),
        ("股息率(%)", "dividend_yield", "%"),
    ]
    ordered = sorted(rows, key=lambda row: str(row.get("report_period") or ""))
    head = "".join(f"<th{_column_class(key)}>{html.escape(label)}</th>" for label, key, _ in columns)
    body = '<table class="guide-table"><thead><tr>' + head + "</tr></thead><tbody>"
    for row in ordered:
        body += "<tr>"
        for _, key, suffix in columns:
            dividend_row = None
            if key == "dividend_yield":
                dividend_row = _annual_dividend_row(row.get("report_period"), annual_dividends)
                value = dividend_row.get("dividend_yield") if dividend_row else None
            elif key in {"total_market_value", "pe"}:
                value = valuation_map.get(row.get("report_period"), {}).get(key)
            else:
                value = row.get(key)
            if key == "total_market_value":
                text = _fmt_yi(value) if value not in (None, "") else "暂无数据"
            else:
                text = _fmt(value, suffix) if value not in (None, "") else "暂无数据"
            cls = _dividend_class(dividend_row.get("status")) if dividend_row else _column_class(key)
            body += f"<td{cls}>{text}</td>"
        body += "</tr>"
    return body + "</tbody></table>"
def _fixed_table(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    if not rows:
        return '<p class="muted">暂无数据</p>'
    head = "".join(f"<th>{html.escape(label)}</th>" for label, _ in columns)
    body = '<table class="guide-table"><thead><tr>' + head + "</tr></thead><tbody>"
    for row in rows:
        body += "<tr>" + "".join(f"<td>{_fmt(row.get(key))}</td>" for _, key in columns) + "</tr>"
    return body + "</tbody></table>"
def _shareholders_table(rows: list[dict]) -> str:
    return _fixed_table(
        rows,
        [
            ("披露期", "report_period"),
            ("股东名称", "holder_name"),
            ("持股数", "shares"),
            ("持股比例", "ratio"),
            ("变动方向", "change_direction"),
            ("持股数变动", "shares_change"),
            ("持股比例变动", "ratio_change"),
        ],
    )
def _announcements_table(rows: list[dict]) -> str:
    if not rows:
        return '<p class="muted">暂无数据</p>'
    body = '<table class="guide-table"><thead><tr><th>日期</th><th>分类</th><th>标题</th></tr></thead><tbody>'
    for row in rows:
        title = _fmt(row.get("title"))
        url = str(row.get("url") or "")
        if url:
            title = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener">{title}</a>'
        body += f"<tr><td>{_fmt(row.get('announcement_date'))}</td><td>{_fmt(row.get('category'))}</td><td>{title}</td></tr>"
    return body + "</tbody></table>"
def render_detail(conn, code: str, market_type: str = db.DEFAULT_MARKET) -> bytes:
    back = "/us" if market_type == US_MARKET else "/"
    stock = conn.execute("SELECT * FROM stocks WHERE code = ? AND market_type = ?", (code, market_type)).fetchone()
    if stock:
        refresh_stock_detail_data(conn, dict(stock))
    data = db.stock_detail(conn, code, market_type)
    if not data:
        return _page("未找到股票", f'<p>未找到股票。</p><p><a href="{back}">返回列表</a></p>', _market_key(market_type))
    s = data["stock"]
    business = s.get("main_business")
    business_text = _fmt(business)
    business_html = f'<span class="business-inline" title="{business_text}">{business_text}</span>'
    latest_metric = data["metrics"][0] if data["metrics"] else {}
    latest_value = data["valuation"][0] if data["valuation"] else {}
    latest_dividend_row = _annual_dividend_row(db.latest_completed_year(), data.get("annual_dividend_yields", []))
    latest_dividend_yield = latest_dividend_row.get("dividend_yield") if latest_dividend_row else None
    body = f'<p><a href="{back}">返回列表</a></p><h2>{html.escape(s["code"])} {html.escape(s["name"])}</h2>'
    body += '<div class="grid">'
    body += f'<section class="panel"><h3>基础信息</h3><p>市场：{_fmt(s["market"])}<br>主营业务：{business_html}<br>行业：{_fmt(s.get("industry"))}<br>上市日期：{_fmt(s["listed_date"])}<br>数据源：{_fmt(s["source"])}</p></section>'
    body += '<section class="panel"><h3>核心指标</h3>'
    for key, label, suffix in [
        ("roe", "ROE", "%"),
        ("cashflow_net_profit_ratio", "经营现金流/净利润", ""),
        ("gross_margin", "毛利率", "%"),
        ("net_margin", "净利率", "%"),
        ("revenue_yoy", "营收同比", "%"),
        ("net_profit_yoy", "净利润同比", "%"),
        ("debt_asset_ratio", "资产负债率", "%"),
        ("receivable_days", "应收账款天数", "天"),
        ("dividend_yield", "股息率", "%"),
    ]:
        source = latest_value if key == "dividend_yield" else latest_metric
        value = latest_dividend_yield if key == "dividend_yield" else source.get(key)
        text = _fmt(value) if value not in (None, "") else "暂无数据"
        if text != "暂无数据" and suffix:
            text = _fmt(value, suffix)
        if key == "dividend_yield":
            text = _dividend_span(text, latest_dividend_row.get("status") if latest_dividend_row else None)
        body += f"<p>{label}：{text}</p>"
    body += "</section>"
    body += '<section class="panel"><h3>估值</h3>'
    market_value_unit = "亿美元" if market_type == US_MARKET else "亿元"
    body += f"<p>总市值：{_fmt_yi(latest_value.get('total_market_value'))}{market_value_unit}</p>"
    for key, label, suffix in [("pe", "市盈率", ""), ("ps", "市销率", ""), ("dividend_yield", "股息率", "%")]:
        value = latest_dividend_yield if key == "dividend_yield" else latest_value.get(key)
        text = _fmt(value, suffix)
        if key == "dividend_yield":
            text = _dividend_span(text, latest_dividend_row.get("status") if latest_dividend_row else None)
        body += f"<p>{label}：{text}</p>"
    body += "</section></div>"
    for key, section_title in [("metrics", "财务指标"), ("shareholders", "股东"), ("announcements", "最近公告新闻"), ("missing", "缺失记录")]:
        body += f'<section class="panel"><h3>{section_title}</h3>'
        rows = data[key][:20]
        if key == "metrics":
            body += _financial_metrics_table(
                rows,
                market_type,
                data.get("annual_dividend_yields", []),
                data.get("annual_valuations", []),
            )
        elif key == "shareholders":
            body += _shareholders_table(rows[:10])
        elif key == "announcements":
            body += _announcements_table(rows[:10])
        elif rows:
            body += '<table class="guide-table"><tbody>'
            for row in rows:
                body += "<tr>" + "".join(f"<td>{_fmt(v)}</td>" for v in row.values()) + "</tr>"
            body += "</tbody></table>"
        else:
            body += '<p class="muted">暂无数据</p>'
        body += "</section>"
    return _page(f"{s['code']} {s['name']}", body, _market_key(market_type))
class Handler(BaseHTTPRequestHandler):
    def _send(self, content: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(content)
    def _json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            return self._send(b'{"ok":true}', "application/json; charset=utf-8")
        query = parse_qs(parsed.query)
        conn = db.connect()
        try:
            db.init_schema(conn)
            if parsed.path == "/api/stocks":
                market = _market_from_value((query.get("market") or ["a"])[0])
                rows = db.list_stocks(conn, _filters(query), limit=500, market_type=market)
                return self._send(json.dumps(rows, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            if parsed.path == "/api/reports":
                rows = db.latest_reports(conn)
                return self._send(json.dumps(rows, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            if parsed.path.startswith("/api/stocks/"):
                parts = parsed.path.strip("/").split("/")
                if len(parts) >= 4:
                    market = _market_from_value(parts[-2])
                    code = unquote(parts[-1])
                else:
                    market = db.DEFAULT_MARKET
                    code = unquote(parts[-1])
                detail = db.stock_detail(conn, code, market)
                return self._send(json.dumps(detail or {}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            if parsed.path.startswith("/stock/"):
                parts = parsed.path.strip("/").split("/")
                if len(parts) >= 3:
                    market = _market_from_value(parts[-2])
                    code = unquote(parts[-1])
                else:
                    market = db.DEFAULT_MARKET
                    code = unquote(parts[-1])
                return self._send(render_detail(conn, code, market))
            if parsed.path == "/favorites":
                _trigger_refresh_update(None)
                return self._send(render_index(conn, _filters(query), favorites_only=True))
            if parsed.path == "/us":
                _trigger_refresh_update(US_MARKET)
                return self._send(render_index(conn, _filters(query), US_MARKET))
            _trigger_refresh_update(db.DEFAULT_MARKET)
            return self._send(render_index(conn, _filters(query), db.DEFAULT_MARKET))
        finally:
            conn.close()
    def do_POST(self) -> None:
        if self.path == "/api/update":
            result = _run_manual_update()
            data = {key: value.__dict__ for key, value in result.items()}
            return self._send(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if self.path == "/api/favorites":
            payload = self._json_body()
            code = str(payload.get("code") or "").strip()
            market_type = _market_from_value(str(payload.get("market_type") or "a"))
            selected = bool(payload.get("selected"))
            if not code:
                self.send_response(400)
                self.end_headers()
                return
            conn = db.connect()
            try:
                db.init_schema(conn)
                db.set_favorite(conn, code, market_type, selected, datetime.now().isoformat(timespec="seconds"))
            finally:
                conn.close()
            return self._send(json.dumps({"ok": True}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        self.send_response(404)
        self.end_headers()
def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"股票数据服务已启动：http://{host}:{port}")
    start_a_share_background()
    _trigger_refresh_update(US_MARKET)
    server.serve_forever()
