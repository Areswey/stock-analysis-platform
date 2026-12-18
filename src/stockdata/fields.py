from __future__ import annotations
FILTER_FIELDS = {
    "gross_margin": "m.gross_margin",
    "net_margin": "m.net_margin",
    "revenue_yoy": "m.revenue_yoy",
    "net_profit_yoy": "m.net_profit_yoy",
    "debt_asset_ratio": "m.debt_asset_ratio",
    "receivable_days": "m.receivable_days",
    "dividend_yield": "dy.dividend_yield",
    "pe": "v.pe",
}
FINANCIAL_FILTERS = {
    "gross_margin",
    "net_margin",
    "revenue_yoy",
    "net_profit_yoy",
    "debt_asset_ratio",
    "receivable_days",
    "dividend_yield",
}
SORT_COLUMNS = [
    ("市值(亿)", "total_market_value"),
    ("PE", "pe"),
    ("ROE(%)", "roe"),
    ("经营现金流/净利润", "cashflow_net_profit_ratio"),
    ("毛利率(%)", "gross_margin"),
    ("净利率(%)", "net_margin"),
    ("营收同比(%)", "revenue_yoy"),
    ("净利润同比(%)", "net_profit_yoy"),
    ("资产负债率(%)", "debt_asset_ratio"),
    ("应收账款天数", "receivable_days"),
    ("股息率(%)", "dividend_yield"),
]
SORT_FIELDS = {
    **FILTER_FIELDS,
    "total_market_value": "v.total_market_value",
    "roe": "m.roe",
    "cashflow_net_profit_ratio": "m.cashflow_net_profit_ratio",
}
