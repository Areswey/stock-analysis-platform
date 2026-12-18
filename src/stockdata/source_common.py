from __future__ import annotations
import importlib.util
import json
import math
import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from threading import Lock
from typing import Any
from urllib.parse import quote, urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
@dataclass
class SourceResult:
    ok: bool
    rows: list[dict]
    error: str = ""
def _available(module: str) -> bool:
    return importlib.util.find_spec(module) is not None
def _records(df: Any) -> list[dict]:
    if df is None:
        return []
    if hasattr(df, "to_dict"):
        return [dict(item) for item in df.to_dict("records")]
    return list(df) if isinstance(df, list) else []
def _pick(row: dict, names: list[str], default: Any = None) -> Any:
    for name in names:
        if name in row and row.get(name) not in (None, "", "-", "--"):
            return row.get(name)
    return default
def _num(value: Any) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        text = str(value).replace(",", "").replace("%", "").strip()
        if text in ("", "nan", "None"):
            return None
        result = float(text)
        return None if math.isnan(result) else result
    except Exception:
        return None
def _percent(value: Any) -> float | None:
    num = _num(value)
    if num is None:
        return None
    return num * 100 if 0 < abs(num) <= 1 else num
def _text(value: Any, default: str = "") -> str:
    if value in (None, "", "-", "--"):
        return default
    return str(value).strip()
def _market(code: str) -> str:
    if code.startswith("6"):
        return "沪市"
    if code.startswith(("0", "3")):
        return "深市"
    if code.startswith(("4", "8", "9")):
        return "北交所"
    return "A股"
def _market_code(code: str) -> str:
    suffix = "SH" if code.startswith("6") else "SZ"
    return f"{code}.{suffix}"
def _eastmoney_symbol(code: str) -> str:
    if code.startswith("6"):
        prefix = "SH"
    elif code.startswith(("4", "8", "9")):
        prefix = "BJ"
    else:
        prefix = "SZ"
    return f"{prefix}{code}"
def _recent_report_dates(count: int = 8, annual_only: bool = False) -> list[str]:
    today = date.today()
    quarters = [(12, 31)] if annual_only else [(3, 31), (6, 30), (9, 30), (12, 31)]
    out = []
    year_span = count + 2 if annual_only else 4
    for year in range(today.year, today.year - year_span, -1):
        for month, day in reversed(quarters):
            q = date(year, month, day)
            # 财报披露有延迟，当前季度末后先给 45 天缓冲。
            if q + timedelta(days=45) <= today:
                out.append(f"{year}{month:02d}{day:02d}")
            if len(out) >= count:
                return out
    return out
def _date_text(value: Any) -> str:
    text = _text(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text
def _date_digits(value: Any) -> str:
    text = _date_text(value)
    if not text or text.lower() == "nat":
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""
def _date_from_digits(value: str) -> date | None:
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except Exception:
        return None
def _recent_completed_years(count: int = 10) -> list[int]:
    current = date.today().year
    return list(range(current - 1, current - int(count) - 1, -1))
def _plain_code(value: Any) -> str:
    text = _text(value)
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[-6:] if len(digits) >= 6 else text
def _market_value_from_metric(price: Any, shares: Any, profit: Any) -> tuple[float | None, float | None]:
    market_value = None
    pe = None
    if price is not None and shares is not None and float(price) > 0 and float(shares) > 0:
        market_value = float(price) * float(shares)
    if market_value is not None and profit is not None and float(profit) > 0:
        pe = market_value / float(profit)
    return market_value, pe
_sec_request_lock = Lock()
_sec_next_request_at = 0.0
def _throttle_sec(url: str) -> None:
    global _sec_next_request_at
    if urlparse(url).hostname not in {"data.sec.gov", "www.sec.gov", "sec.gov"}:
        return
    with _sec_request_lock:
        wait = _sec_next_request_at - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _sec_next_request_at = time.monotonic() + 0.14
def _json_url(url: str) -> Any:
    return json.loads(_url_bytes(url).decode("utf-8"))
def _url_bytes(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "StockDataPlatform/1.0 maintainer@users.noreply.local"})
    context = None
    for attempt in range(3):
        try:
            _throttle_sec(url)
            with urlopen(request, timeout=20, context=context) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code not in {403, 429} or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
        except URLError as exc:
            if not isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
                raise
            try:
                import certifi
            except ImportError:
                raise
            context = ssl.create_default_context(cafile=certifi.where())
    return b""
US_INDUSTRY_TRANSLATIONS = {
    "Semiconductors & Related Devices": "半导体及相关器件",
    "Electronic Computers": "电子计算机",
    "Services-Prepackaged Software": "软件产品",
    "Services-Computer Programming, Data Processing, Etc.": "计算机与数据处理服务",
    "Retail-Catalog & Mail-Order Houses": "电商与邮购零售",
    "Motor Vehicles & Passenger Car Bodies": "汽车制造",
    "Computer Communications Equipment": "通信设备",
    "Special Industry Machinery, NEC": "专用工业设备",
    "Construction Machinery & Equip": "工程机械",
    "Security Brokers, Dealers & Flotation Companies": "证券经纪与投行业务",
    "Computer Storage Devices": "计算机存储设备",
    "National Commercial Banks": "商业银行",
    "Finance Services": "金融服务",
    "Radiotelephone Communications": "无线通信",
    "Telephone Communications (No Radiotelephone)": "电信服务",
    "Retail-Eating  Places": "餐饮零售",
    "Soap, Detergents, Cleang Preparations, Perfumes, Cosmetics": "日化与化妆品",
    "Aircraft Engines & Engine Parts": "航空发动机及零部件",
    "Industrial Inorganic Chemicals": "工业无机化学品",
    "Radio & Tv Broadcasting & Communications Equipment": "广播电视与通信设备",
    "Optical Instruments & Lenses": "光学仪器及镜片",
    "Electronic & Other Electrical Equipment (No Computer Equip)": "电子与电气设备",
}
def translate_us_industry(value: Any) -> str:
    text = _text(value)
    if not text or text == "待补充":
        return ""
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return text
    direct = US_INDUSTRY_TRANSLATIONS.get(text)
    if direct:
        return direct
    upper = text.upper()
    keyword_map = [
        ("SEMICONDUCTOR", "半导体及相关器件"),
        ("SOFTWARE", "软件与信息服务"),
        ("COMPUTER", "计算机及相关设备"),
        ("BANK", "银行"),
        ("FINANCE", "金融服务"),
        ("INSURANCE", "保险"),
        ("PHARMACEUTICAL", "制药"),
        ("BIOLOGICAL", "生物科技"),
        ("MEDICAL", "医疗设备与服务"),
        ("MOTOR VEHICLE", "汽车制造"),
        ("AIRCRAFT", "航空航天"),
        ("COMMUNICATION", "通信设备与服务"),
        ("RETAIL", "零售"),
        ("RESTAURANT", "餐饮"),
        ("OIL", "石油与能源"),
        ("GAS", "天然气与能源"),
        ("CHEMICAL", "化工"),
        ("MACHINERY", "机械设备"),
        ("ELECTRICAL", "电气设备"),
        ("ELECTRONIC", "电子设备"),
        ("SECURITY BROKER", "证券与投资服务"),
        ("REAL ESTATE", "房地产"),
        ("TRANSPORTATION", "交通运输"),
        ("HOTEL", "酒店与住宿"),
        ("FOOD", "食品"),
        ("BEVERAGE", "饮料"),
    ]
    for keyword, translated in keyword_map:
        if keyword in upper:
            return translated
    return "其他行业"
def translate_us_company_name(value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip(" ,./")
    text = re.sub(
        r"(?:,?\s+(?:INCORPORATED|INC|CORPORATION|CORP|COMPANY|CO|LIMITED|LTD|PLC|GROUP|HOLDINGS?))+(?:\s*/DE/)?\.?$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" ,./")
    phrases = [
        (r"\bAMERICAN INTERNATIONAL\b", "美国国际"),
        (r"\bDIGITAL INFRASTRUCTURE\b", "数字基础设施"),
        (r"\bFINANCIAL SERVICES?\b", "金融服务"),
        (r"\bFINANCIAL\b", "金融"),
        (r"\bFUTURETECH\b", "未来科技"),
        (r"\bTECHNOLOG(?:Y|IES)\b", "科技"),
        (r"\bBIOLABS?\b", "生物实验室"),
        (r"\bBIOTECH(?:NOLOGY)?\b", "生物科技"),
        (r"\bNEUROSCIENCE\b", "神经科学"),
        (r"\bPHARMACEUTICALS?\b", "制药"),
        (r"\bTHERAPEUTICS?\b", "生物医药"),
        (r"\bINSURANCE\b", "保险"),
        (r"\bINTERNATIONAL\b", "国际"),
        (r"\bGLOBAL\b", "全球"),
        (r"\bALLIANCE\b", "联盟"),
        (r"\bINDUSTRIES\b", "工业"),
        (r"\bSYSTEMS?\b", "系统"),
        (r"\bENERGY\b", "能源"),
        (r"\bCAPITAL\b", "资本"),
        (r"\bHEALTH\b", "健康"),
        (r"\bMEDICAL\b", "医疗"),
        (r"\bCOMMUNICATIONS?\b", "通信"),
        (r"\bSOFTWARE\b", "软件"),
        (r"\bSEMICONDUCTORS?\b", "半导体"),
        (r"\bELECTRONICS?\b", "电子"),
        (r"\bMOTORS?\b", "汽车"),
        (r"\bBANK\b", "银行"),
        (r"\bAIR\b", "航空"),
    ]
    translated = text
    for pattern, replacement in phrases:
        translated = re.sub(pattern, replacement, translated, flags=re.IGNORECASE)
    translated = re.sub(r"\s+", " ", translated).strip(" ,./")
    if any("\u4e00" <= ch <= "\u9fff" for ch in translated):
        return translated
    return f"{translated}公司" if translated else ""
