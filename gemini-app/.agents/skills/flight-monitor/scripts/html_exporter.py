"""Zero-dependency single-file offline interactive HTML flight-deals workbench (v1.1 · Unified Antigravity & Gemini App).

Renders a calm, airline-grade Master-Detail Split-Pane comparison interface (strict offline CSP,
zero external CDN) combining every strength of both editions:
- Top bar with Flight Monitor mark, optional Browser Cross-Check Direct Links modal (with Google Flights
  currency-free No-Curr fallback), optional Historical Price Trend modal, Offline Snapshot modal & 3-way compare counter
- Hero route summary with trip/cabin/currency/passport/exclusion pills and arrival cutoff (or departure window / lowest)
- Dynamic departure-date lowest-price strip with instant date filtering
- Left scrollable board panel supporting:
  * Main TOP10/TOP5, Zero Transit-Visa TOP5, Checked-Bag TOP5, Best by Airport TOP10
  * All Searched (full SQLite search_archive with EVAL|* & cross-year schedule parsing)
  * Held / Excluded tab (candidate_quotes eligible=0 with exact elimination reason & negative cutoff buffer)
- Instant search, rich filter dialog (incl. Hide Hidden-City toggle), multi-key sorting (incl. Est. +20kg Bag & Cutoff Buffer)
- Right sticky Itinerary Inspector with deep-teal dotted-map boarding pass, flight/layover stacked ratio meter,
  vertical multi-leg segment timeline, structured fare/baggage/visa/cutoff/hidden-city metadata,
  Same-Flight Multi-Seller Quotes comparison list (grouped by physical flight_set_key), and Mobile Bottom-Sheet Inspector
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import html as html_mod
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from fx_engine import FxRate
from ranking_engine import (
    convert_cny_to_display,
    describe_itinerary_structure,
    estimate_checked_bag_addon,
    has_checked_baggage_included,
    load_baggage_fees,
    localize_cny_text_to_currency,
    localize_structure_text,
    localize_visa_note,
    resolve_display_currency,
)
from time_gate import airport_tz, load_airports, normalize_search_mode, parse_dt_to_utc

# Concise Chinese city/airport display names (embedded ONLY when lang='zh', never leaked into EN HTML)
_ZH_AIRPORT_NAMES: dict[str, str] = {
    "ADB": "伊兹密尔", "AGP": "马拉加", "AKL": "奥克兰", "ALA": "阿拉木图", "ALC": "阿利坎特",
    "ALG": "阿尔及尔", "AMD": "艾哈迈达巴德", "AMS": "阿姆斯特丹", "ANR": "安特卫普", "ARN": "斯德哥尔摩",
    "ASB": "阿什哈巴德", "ATH": "雅典", "AUH": "阿布扎比", "AZN": "安集延", "BAH": "巴林",
    "BBU": "布加勒斯特", "BCN": "巴塞罗那", "BDS": "布林迪西", "BEG": "贝尔格莱德", "BER": "柏林",
    "BGY": "米兰贝加莫", "BHD": "贝尔法斯特", "BHK": "布哈拉", "BHX": "伯明翰", "BIO": "毕尔巴鄂",
    "BKK": "曼谷素万那普", "BLQ": "博洛尼亚", "BLR": "班加罗尔", "BOM": "孟买", "BRI": "巴里",
    "BRS": "布里斯托尔", "BRU": "布鲁塞尔", "BSL": "巴塞尔", "BSZ": "比什凯克", "BUD": "布达佩斯",
    "BVA": "巴黎博韦", "CAI": "开罗", "CAN": "广州", "CCU": "加尔各答", "CDG": "巴黎戴高乐",
    "CGK": "雅加达", "CGO": "郑州", "CIA": "罗马钱皮诺", "CIT": "奇姆肯特", "CKG": "重庆",
    "CPH": "哥本哈根", "CRL": "布鲁塞尔沙勒罗瓦", "CSX": "长沙", "CTA": "卡塔尼亚", "CTU": "成都双流",
    "DAC": "达卡", "DEL": "德里", "DLC": "大连", "DME": "莫斯科多莫杰多沃", "DMK": "曼谷廊曼",
    "DMM": "达曼", "DOH": "多哈", "DTM": "多特蒙德", "DUB": "都柏林", "DUS": "杜塞尔多夫",
    "DXB": "迪拜", "EDI": "爱丁堡", "ESB": "安卡拉", "EVN": "埃里温", "EWR": "纽约纽瓦克",
    "FCO": "罗马", "FMM": "梅明根", "FOC": "福州", "FRA": "法兰克福", "FRU": "比什凯克",
    "GDN": "格但斯克", "GLA": "格拉斯哥", "GMP": "首尔金浦", "GOA": "热那亚", "GUW": "阿特劳",
    "GVA": "日内瓦", "GYD": "巴库", "HAM": "汉堡", "HAN": "河内", "HEL": "赫尔辛基",
    "HGH": "杭州", "HHN": "法兰克福哈恩", "HKG": "香港", "HKT": "普吉", "HND": "东京羽田",
    "HRB": "哈尔滨", "HYD": "海得拉巴", "ICN": "首尔仁川", "IST": "伊斯坦布尔", "JED": "吉达",
    "JFK": "纽约肯尼迪", "KEF": "雷克雅未克", "KIX": "大阪关西", "KMG": "昆明", "KRK": "克拉科夫",
    "KTW": "卡托维兹", "KUL": "吉隆坡", "KWI": "科威特", "LAX": "洛杉矶", "LCA": "拉纳卡",
    "LCY": "伦敦城市", "LGW": "伦敦盖特威克", "LHR": "伦敦希思罗", "LIN": "米兰利纳特", "LIS": "里斯本",
    "LPL": "利物浦", "LTN": "伦敦卢顿", "LUX": "卢森堡", "LYS": "里昂", "MAD": "马德里",
    "MAN": "曼彻斯特", "MCT": "马斯喀特", "MEL": "墨尔本", "MFM": "澳门", "MLA": "马耳他",
    "MNL": "马尼拉", "MUC": "慕尼黑", "MXP": "米兰马尔彭萨", "NAP": "那不勒斯", "NCE": "尼斯",
    "NGB": "宁波", "NKG": "南京", "NNY": "南阳", "NQZ": "阿斯塔纳", "NRT": "东京成田",
    "OPO": "波尔图", "ORD": "芝加哥", "ORK": "科克", "ORY": "巴黎奥利", "OSL": "奥斯陆",
    "OTP": "布加勒斯特", "PEK": "北京首都", "PFO": "帕福斯", "PKX": "北京大兴", "PMI": "帕尔马",
    "PMO": "巴勒莫", "PRG": "布拉格", "PSA": "比萨", "PVG": "上海浦东", "RMO": "基希讷乌",
    "RUH": "利雅得", "SAW": "伊斯坦布尔萨比哈", "SCO": "阿克套", "SEA": "西雅图", "SEN": "伦敦绍森德",
    "SFO": "旧金山", "SGN": "胡志明市", "SHA": "上海虹桥", "SHE": "沈阳", "SHJ": "沙迦",
    "SIN": "新加坡", "SKG": "塞萨洛尼基", "SKP": "斯科普里", "SOF": "索非亚", "STN": "伦敦斯坦斯特德",
    "SUF": "拉梅齐亚", "SVO": "莫斯科谢列梅捷沃", "SYD": "悉尼", "SZX": "深圳", "TAO": "青岛",
    "TAS": "塔什干", "TBS": "第比利斯", "TFS": "特内里费", "TFU": "成都天府", "TIA": "地拉那",
    "TPE": "台北桃园", "TRF": "奥斯陆桑讷菲尤尔", "TRN": "都灵", "TSF": "威尼斯特雷维索", "TSN": "天津",
    "URC": "乌鲁木齐", "VCE": "威尼斯", "VIE": "维也纳", "VLC": "瓦伦西亚", "WAW": "华沙",
    "WMI": "华沙莫德林", "WNZ": "温州", "WRO": "弗罗茨瓦夫", "WUH": "武汉", "XIY": "西安",
    "XMN": "厦门", "YVR": "温哥华", "YYZ": "多伦多", "ZAG": "萨格勒布", "ZRH": "苏黎世",
}

_ZH_CITY_SHORT: dict[str, str] = {
    "PVG": "上海", "SHA": "上海", "PEK": "北京", "PKX": "北京",
    "LHR": "伦敦", "LGW": "伦敦", "STN": "伦敦", "LTN": "伦敦", "LCY": "伦敦", "SEN": "伦敦",
    "CDG": "巴黎", "ORY": "巴黎", "BVA": "巴黎", "MXP": "米兰", "LIN": "米兰", "BGY": "米兰",
    "FCO": "罗马", "CIA": "罗马", "WAW": "华沙", "WMI": "华沙", "IST": "伊斯坦布尔", "SAW": "伊斯坦布尔",
    "VCE": "威尼斯", "TSF": "威尼斯", "BRU": "布鲁塞尔", "CRL": "布鲁塞尔",
    "FRA": "法兰克福", "HHN": "法兰克福", "OSL": "奥斯陆", "TRF": "奥斯陆",
    "HND": "东京", "NRT": "东京", "ICN": "首尔", "GMP": "首尔", "BKK": "曼谷", "DMK": "曼谷",
    "TFU": "成都", "CTU": "成都", "JFK": "纽约", "EWR": "纽约",
}

_ZH_AIRLINES: dict[str, str] = {
    "MU": "中国东方航空", "FM": "上海航空", "CA": "中国国际航空", "CZ": "中国南方航空",
    "HU": "海南航空", "HO": "吉祥航空", "MF": "厦门航空", "3U": "四川航空",
    "9C": "春秋航空", "SC": "山东航空", "GS": "天津航空", "PN": "西部航空",
    "CX": "国泰航空", "UO": "香港快运", "BR": "长荣航空", "CI": "中华航空",
    "EY": "阿提哈德航空", "QR": "卡塔尔航空", "EK": "阿联酋航空", "GF": "海湾航空",
    "TK": "土耳其航空", "PC": "飞马航空", "VF": "AJet", "SV": "沙特航空",
    "LH": "汉莎航空", "LX": "瑞士国际航空", "OS": "奥地利航空", "AF": "法国航空",
    "KL": "荷兰皇家航空", "BA": "英国航空", "IB": "伊比利亚航空", "AY": "芬兰航空",
    "SK": "北欧航空", "LO": "波兰航空", "AZ": "意大利航空", "TP": "葡萄牙航空",
    "A3": "爱琴海航空", "DE": "神鹰航空", "FR": "瑞安航空", "RK": "瑞安英国",
    "W6": "Wizz Air", "W4": "Wizz Air Malta", "W9": "Wizz Air UK",
    "U2": "易捷航空", "VY": "伏林航空", "DY": "挪威航空", "EW": "欧洲之翼",
    "SQ": "新加坡航空", "TR": "酷航", "TG": "泰国航空", "VN": "越南航空",
    "VJ": "越捷航空", "KE": "大韩航空", "OZ": "韩亚航空", "JL": "日本航空",
    "NH": "全日空", "AI": "印度航空", "6E": "靛蓝航空", "KC": "阿斯塔纳航空",
    "DV": "斯卡特航空", "MS": "埃及航空", "ET": "埃塞俄比亚航空",
    "AA": "美国航空", "DL": "达美航空", "UA": "美联航", "AC": "加拿大航空",
}

_ARCHIVE_SEG_RE = re.compile(
    r"^(?:【[^】]*】\s*)*([A-Z0-9]{2,8}|\?)\s+([A-Z]{3})\s+(\d{2}-\d{2}\s+\d{2}:\d{2})\s*(?:->|→)\s*([A-Z]{3})\s+(\d{2}-\d{2}\s+\d{2}:\d{2})(?:\s*\(([^)]+)\))?$"
)
_HM_RE = re.compile(r"(?:(?<!\d)(\d+)\s*h(?:\s*(\d+)\s*m)?|(?<!\d)(\d+)\s*m)(?![a-z])", re.IGNORECASE)
_ZH_HM_RE = re.compile(r"(?:(\d+)\s*小时(?:\s*(\d+)\s*分)?|(\d+)\s*分)")
_CJK_ANY_RE = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
_HIDDEN_CITY_TEXT_RE = re.compile(r"甩尾|弃程|hidden[\s_-]*city|throwaway", re.IGNORECASE)


def _esc(val: Any) -> str:
    return html_mod.escape("" if val is None else str(val), quote=True)


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(Decimal(str(val).replace(",", "").strip()))
    except (InvalidOperation, ValueError):
        return None


def _safe_href(u: Any) -> str:
    s = str(u or "").strip()
    return s if s.startswith(("https://", "http://")) else ""


def _normalize_platform(seller: str) -> str:
    s = str(seller or "").strip()
    sl = s.lower()
    if "trip.com" in sl or "ctrip" in sl or "携程" in sl:
        return "Trip.com"
    if "google" in sl:
        return "Google Flights"
    if "kiwi" in sl:
        return "Kiwi.com"
    if "ryanair" in sl:
        return "Ryanair"
    if "wizz" in sl:
        return "Wizz Air"
    if "skyscanner" in sl:
        return "Skyscanner"
    base = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    return base or s or "OTA"


def _ticket_is_hidden_city(tk: dict[str, Any]) -> bool:
    if not isinstance(tk, dict):
        return False
    if any(tk.get(k) is True for k in ("hidden_city", "is_hidden_city", "isHiddenCity", "throwaway_ticketing", "throwawayTicketing")):
        return True
    for fld in ("baggage_summary", "note"):
        txt = str(tk.get(fld) or "")
        if txt and _HIDDEN_CITY_TEXT_RE.search(txt):
            return True
    bu = str(tk.get("booking_url") or "").lower()
    if any(m in bu for m in ("hiddencity=1", "hiddencity=true", "hidden_city=1", "hidden_city=true", "throwaway=1", "throwaway=true")):
        return True
    return False


def _is_hidden_city_data(
    tickets: list[dict[str, Any]],
    direct_note: str = "",
    raw_item: dict[str, Any] | None = None,
) -> bool:
    if isinstance(raw_item, dict):
        if any(raw_item.get(k) is True for k in ("hidden_city", "is_hidden_city", "isHiddenCity")):
            return True
        for fld in ("direct_airline_note", "notes"):
            val = raw_item.get(fld)
            txt = " ".join(str(x) for x in val) if isinstance(val, list) else str(val or "")
            if txt and _HIDDEN_CITY_TEXT_RE.search(txt):
                return True
    if direct_note and _HIDDEN_CITY_TEXT_RE.search(str(direct_note)):
        return True
    return any(_ticket_is_hidden_city(t) for t in (tickets or []))


def _localize_reason(reason: str, is_en: bool) -> str:
    s = str(reason or "").strip()
    if not s or not is_en:
        return s
    s = localize_visa_note(s, "en")
    s = localize_structure_text(s, "en")
    if _CJK_ANY_RE.search(s):
        s = re.sub(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", "Constraint", s)
    return s


def _fmt_hm_compact(minutes: int) -> str:
    h, m = divmod(max(0, int(minutes)), 60)
    if h and m:
        return f"{h}h{m:02d}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def _parse_hm_minutes(txt: str) -> int | None:
    s = str(txt or "").strip()
    if not s:
        return None
    m_zh = _ZH_HM_RE.search(s)
    if m_zh:
        return int(m_zh.group(1) or 0) * 60 + int(m_zh.group(2) or m_zh.group(3) or 0)
    m = _HM_RE.search(s)
    if m:
        return int(m.group(1) or 0) * 60 + int(m.group(2) or m.group(3) or 0)
    return None


def _day_offset(dep_local: str, arr_local: str) -> int:
    try:
        d1 = date.fromisoformat(str(dep_local)[:10])
        d2 = date.fromisoformat(str(arr_local)[:10])
        return max(0, (d2 - d1).days)
    except Exception:
        return 0


def _load_fx_map(conn: sqlite3.Connection, run_id: str) -> dict[str, FxRate]:
    rows = conn.execute("SELECT * FROM fx_snapshots WHERE run_id = ?", (run_id,)).fetchall()
    out: dict[str, FxRate] = {}
    for r in rows:
        ccy = str(r["currency"] or "").strip().upper()
        if not ccy:
            continue
        out[ccy] = FxRate(
            currency=ccy,
            rate_to_cny=str(r["rate_to_cny"]),
            source_name=str(r["source_name"] or ""),
            source_url=str(r["source_url"] or ""),
            quote_unit=str(r["quote_unit"] or "1"),
            quote_direction=str(r["quote_direction"] or ""),
            data_date=str(r["data_date"] or ""),
            published_at=str(r["published_at"] or ""),
            fetched_at_utc=str(r["fetched_at_utc"] or ""),
            conversion_path=str(r["conversion_path"] or ""),
            raw_value=str(r["raw_value"] or ""),
            fallback_reason=str(r["fallback_reason"] or ""),
        )
    return out


def _load_latest_task_config(conn: sqlite3.Connection, task_key: str) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT config_json FROM task_config_history WHERE task_key = ? ORDER BY id DESC LIMIT 1",
            (task_key,),
        ).fetchone()
        if row and row["config_json"]:
            parsed = json.loads(row["config_json"])
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return {}


def _parse_route_endpoints(route_label: str) -> tuple[str, str, bool]:
    """Split route_label into (left, right, is_roundtrip_arrow) for the hero H1 display."""
    raw = str(route_label or "").strip()
    for sep, is_rt in (("⇄", True), ("<->", True), ("↔", True), ("→", False), ("->", False)):
        if sep in raw:
            parts = [p.strip() for p in raw.split(sep, 1)]
            if parts[0] and parts[1]:
                return parts[0], parts[1], is_rt
    return raw, "", False


def _extract_cutoff_info(cfg: dict[str, Any], *, is_en: bool) -> dict[str, Any] | None:
    if not isinstance(cfg, dict):
        return None
    legs_cfg = cfg.get("legs") if isinstance(cfg.get("legs"), list) else []

    def _parse_aw(aw: dict[str, Any], leg_idx: int | None, dest_hint_str: str = "") -> dict[str, Any] | None:
        end_s = str(aw.get("end") or aw.get("latest_local") or "").strip()
        if not end_s:
            return None
        tz_raw = str(aw.get("tz") or "Asia/Shanghai").strip()
        tz_s = tz_raw
        if tz_raw.upper() == "LOCAL":
            dest_toks = [t.strip().upper() for t in str(dest_hint_str or "").split(",") if len(t.strip()) == 3]
            tz_s = (airport_tz(dest_toks[0]) if dest_toks else None) or "Asia/Shanghai"
        try:
            utc_dt = parse_dt_to_utc(end_s, tz_s)
            loc_dt = utc_dt.astimezone(ZoneInfo(tz_s))
            tz_lbl = (
                ("Local Time" if tz_raw.upper() == "LOCAL" else ("Beijing Time" if tz_s == "Asia/Shanghai" else tz_s))
                if is_en
                else ("当地时间" if tz_raw.upper() == "LOCAL" else ("北京时间" if tz_s == "Asia/Shanghai" else tz_s))
            )
            return {
                "kind": "cutoff",
                "leg_idx": leg_idx,
                "utc_dt": utc_dt,
                "label": (f"{loc_dt.year} Arrival Cutoff" if is_en else f"{loc_dt.year} 年最晚抵达"),
                "value": (
                    loc_dt.strftime("%b %d %H:%M")
                    if is_en
                    else f"{loc_dt.month:02d} 月 {loc_dt.day:02d} 日 {loc_dt.hour:02d}:{loc_dt.minute:02d}"
                ),
                "sub": tz_lbl,
            }
        except Exception:
            return None

    for leg_idx in range(len(legs_cfg) - 1, -1, -1):
        lg = legs_cfg[leg_idx]
        if not isinstance(lg, dict):
            continue
        aw_raw = lg.get("arrival_window")
        aw_cands = (
            [w for w in aw_raw if isinstance(w, dict)]
            if isinstance(aw_raw, list)
            else ([aw_raw] if isinstance(aw_raw, dict) else [])
        )
        for aw in aw_cands:
            parsed = _parse_aw(aw, leg_idx, str(lg.get("destination") or ""))
            if parsed:
                return parsed

    if isinstance(cfg.get("arrival_window"), dict):
        parsed_top = _parse_aw(cfg["arrival_window"], None, "")
        if parsed_top:
            return parsed_top

    # Fallback: show departure window from first leg or top-level departure_windows
    dws = None
    if legs_cfg and isinstance(legs_cfg[0], dict) and legs_cfg[0].get("departure_windows"):
        dws = legs_cfg[0].get("departure_windows")
    elif isinstance(cfg.get("departure_windows"), list):
        dws = cfg.get("departure_windows")
    if isinstance(dws, list) and dws and isinstance(dws[0], dict) and dws[0].get("start"):
        st_s = str(dws[0]["start"])[:10]
        en_s = str(dws[0].get("end") or st_s)[:10]
        try:
            d0 = date.fromisoformat(st_s)
            d1 = date.fromisoformat(en_s)
            if dws[0].get("include_end") is False and d1 > d0:
                d1 = date.fromordinal(d1.toordinal() - 1)
            if d1 > d0:
                val = (
                    f"{d0.strftime('%b %d')} – {d1.strftime('%b %d')}"
                    if is_en
                    else (
                        f"{d0.month:02d} 月 {d0.day:02d} 至 {d1.day:02d} 日"
                        if d0.month == d1.month
                        else f"{d0.month:02d}/{d0.day:02d} – {d1.month:02d}/{d1.day:02d}"
                    )
                )
            else:
                val = d0.strftime("%b %d") if is_en else f"{d0.month:02d} 月 {d0.day:02d} 日"
            return {
                "kind": "window",
                "leg_idx": None,
                "utc_dt": None,
                "label": (f"{d0.year} Departure Window" if is_en else f"{d0.year} 年出发窗口"),
                "value": val,
                "sub": ("Local Time" if is_en else "当地时间"),
            }
        except Exception:
            pass
    return None


def _parse_archive_schedule(
    schedule_detail: str,
    dep_local_full: str,
    arr_local_full: str,
    *,
    is_en: bool,
) -> list[dict[str, Any]]:
    """Parse search_archive.schedule_detail (both raw search and EVAL|* formats) into timeline segments."""
    raw = str(schedule_detail or "").strip()
    if not raw:
        return []
    if len(dep_local_full) >= 4 and dep_local_full[:4].isdigit():
        base_year = dep_local_full[:4]
    elif len(arr_local_full) >= 4 and arr_local_full[:4].isdigit():
        base_year = arr_local_full[:4]
    else:
        base_year = str(datetime.now(timezone.utc).year)
    leg_parts = [p.strip() for p in raw.split(" // ") if p.strip()]
    out_segs: list[dict[str, Any]] = []
    prev_month: int | None = None
    cur_year = int(base_year)

    def _expand_md_hm(md_hm: str) -> str:
        nonlocal prev_month, cur_year
        s = md_hm.strip()
        if len(s) >= 5 and s[2] == "-":
            mo = int(s[:2])
            if prev_month is not None:
                if prev_month - mo >= 2 or (prev_month == 12 and mo == 1):
                    cur_year += 1
                elif prev_month == 1 and mo == 12:
                    cur_year -= 1
            prev_month = mo
            return f"{cur_year:04d}-{s}"
        return s

    for l_idx, lp in enumerate(leg_parts):
        lp_clean = re.sub(r"^\[L\d+\+?\]\s*", "", lp)
        tokens = [tok.strip() for tok in lp_clean.split(" | ") if tok.strip()]
        pending_layover_min: int | None = None
        pending_layover_txt: str = ""
        if is_en:
            leg_dir = "Outbound" if l_idx == 0 else ("Return" if l_idx == 1 else f"Leg {l_idx + 1}")
        else:
            leg_dir = (
                ("去程" if l_idx == 0 else ("返程" if l_idx == 1 else f"第{l_idx + 1}程"))
                if len(leg_parts) > 1
                else "单程"
            )
        for tok in tokens:
            if tok.startswith("[Layover") or tok.startswith("↳"):
                w_m = _parse_hm_minutes(tok)
                raw_lay = tok.lstrip("↳").strip("[] ").strip()
                if is_en:
                    if w_m is not None:
                        swap_note = " (Airport swap)" if ("跨机场" in raw_lay or "airport swap" in raw_lay.lower()) else ""
                        clean_lay = f"Layover {_fmt_hm_compact(w_m)}{swap_note}"
                    else:
                        clean_lay = localize_structure_text(raw_lay, "en")
                        if _CJK_ANY_RE.search(clean_lay):
                            clean_lay = "Layover"
                else:
                    clean_lay = raw_lay
                if out_segs and out_segs[-1]["leg_idx"] == l_idx:
                    out_segs[-1]["layover_min"] = w_m
                    out_segs[-1]["layover"] = clean_lay
                else:
                    pending_layover_min = w_m
                    pending_layover_txt = clean_lay
                continue
            m = _ARCHIVE_SEG_RE.match(tok)
            if not m:
                continue
            fno, d_i, d_md, a_i, a_md, dur_s = m.groups()
            d_full = _expand_md_hm(d_md)
            a_full = _expand_md_hm(a_md)
            dur_m = _parse_hm_minutes(dur_s or "")
            if dur_m is not None:
                dur_disp = _fmt_hm_compact(dur_m)
            elif is_en:
                loc_d = localize_structure_text(dur_s or "", "en")
                dur_disp = "" if _CJK_ANY_RE.search(loc_d) else loc_d
            else:
                dur_disp = dur_s or ""
            if pending_layover_min is not None and out_segs and out_segs[-1]["leg_idx"] == l_idx:
                out_segs[-1]["layover_min"] = pending_layover_min
                out_segs[-1]["layover"] = pending_layover_txt
            pending_layover_min = None
            pending_layover_txt = ""
            out_segs.append(
                {
                    "leg_idx": l_idx,
                    "ticket_no": "1",
                    "direction": leg_dir,
                    "flight_no": "" if fno == "?" else fno,
                    "dep": d_i,
                    "arr": a_i,
                    "dep_local": d_full,
                    "arr_local": a_full,
                    "dur_min": dur_m,
                    "duration": dur_disp,
                    "layover_min": None,
                    "layover": "",
                }
            )
    return out_segs


def _format_passport_pill(cfg: dict[str, Any], *, is_en: bool) -> str:
    uv = cfg.get("user_visas")
    if not isinstance(uv, dict):
        return ""
    raw_pp = uv.get("passport")
    pp_list = raw_pp if isinstance(raw_pp, list) else ([raw_pp] if raw_pp else [])
    codes: list[str] = []
    for p in pp_list:
        c = str(p or "").strip().upper()
        if re.fullmatch(r"[A-Z]{2,3}", c) and c not in codes:
            codes.append(c)
    zh_pp = {"CN": "中国", "HK": "香港", "MO": "澳门", "TW": "台湾", "US": "美国", "GB": "英国", "UK": "英国", "DE": "德国", "FR": "法国", "JP": "日本", "KR": "韩国", "SG": "新加坡", "CA": "加拿大", "AU": "澳大利亚"}
    zh_v = {"SCHENGEN": "申根签", "UK": "英签", "GB": "英签", "US": "美签", "JP": "日签", "CA": "加签", "AU": "澳签", "NZ": "新签", "KR": "韩签"}
    en_v = {"SCHENGEN": "Schengen", "UK": "UK Visa", "GB": "UK Visa", "US": "US Visa", "JP": "Japan Visa", "CA": "Canada Visa", "AU": "Australia Visa", "NZ": "NZ Visa", "KR": "Korea Visa"}
    parts: list[str] = []
    if codes:
        if is_en:
            parts.append(f"{'/'.join(codes[:2])} Passport")
        else:
            lbls = [zh_pp.get(c, c) for c in codes[:2]]
            parts.append(f"{'/'.join(lbls)}护照")
    held_raw = uv.get("held") or []
    held_clean: list[str] = []
    if isinstance(held_raw, list):
        for h in held_raw:
            hk = str(h or "").strip().upper()
            if re.fullmatch(r"[A-Z0-9_-]{2,20}", hk) and hk not in held_clean:
                held_clean.append(hk)
    if held_clean:
        v_map = en_v if is_en else zh_v
        v_lbls = [v_map.get(h, h.title() if is_en else h) for h in held_clean[:3]]
        suffix = f" +{len(held_clean) - 3}" if len(held_clean) > 3 else ""
        parts.append(", ".join(v_lbls) + suffix)
    return " · ".join(parts)


def _build_ver_panel_html(
    browser_verification_plan: dict[str, Any] | None,
    *,
    is_en: bool,
    to_disp: Any,
    fmt_money: Any,
) -> str:
    if not isinstance(browser_verification_plan, dict):
        return ""
    plan_obj = browser_verification_plan
    cv_targets = list(plan_obj.get("cross_verify_targets")) if isinstance(plan_obj.get("cross_verify_targets"), list) else []
    gf_batches = list(plan_obj.get("google_flights_batches")) if isinstance(plan_obj.get("google_flights_batches"), list) else []
    trip_sched = list(plan_obj.get("trip_com_interleaved_schedule")) if isinstance(plan_obj.get("trip_com_interleaved_schedule"), list) else []
    # Also support Rule A browser_only_plan structure (stage2_deep_dive) if passed via --plan-json
    if not cv_targets and not gf_batches and isinstance(plan_obj.get("stage2_deep_dive"), dict):
        s2 = plan_obj["stage2_deep_dive"]
        s2_gf = s2.get("google_flights_browser_urls") if isinstance(s2.get("google_flights_browser_urls"), list) else []
        s2_tr = s2.get("trip_com_browser_urls") if isinstance(s2.get("trip_com_browser_urls"), list) else []
        for g_item in s2_gf[:20]:
            if isinstance(g_item, dict):
                cv_targets.append({
                    "route": g_item.get("route") or "",
                    "date": g_item.get("date") or "",
                    "google_flights_url": g_item.get("url") or "",
                    "google_flights_url_fallback": g_item.get("url_fallback") or "",
                })
        for t_idx, t_item in enumerate(s2_tr[:24]):
            if isinstance(t_item, dict):
                trip_sched.append({
                    "wave": (t_idx // 4) + 1,
                    "hub": t_item.get("route") or "",
                    "trip_com_url": t_item.get("url") or "",
                })
    ver_sections: list[str] = []

    if cv_targets:
        rows_cv: list[str] = []
        row_n = 0
        for tgt in cv_targets[:20]:
            if not isinstance(tgt, dict):
                continue
            kw_p = tgt.get("kiwi_best_cny") or tgt.get("best_cny") or tgt.get("approx_cny") or tgt.get("kiwi_cny")
            kw_disp = to_disp(kw_p) if kw_p is not None else None
            kw_txt = f" · Kiwi ≈ {fmt_money(kw_disp)}" if kw_disp is not None else ""
            sub_legs = tgt.get("exact_date_urls") if isinstance(tgt.get("exact_date_urls"), list) and tgt.get("exact_date_urls") else [tgt]
            for leg_item in sub_legs:
                if not isinstance(leg_item, dict):
                    continue
                rt_lbl = str(leg_item.get("route") or tgt.get("route") or f"{tgt.get('origin', '')}->{tgt.get('destination', '')}").strip()
                dt_lbl = str(leg_item.get("date") or leg_item.get("depart_date") or leg_item.get("dep_date") or tgt.get("date") or tgt.get("depart_date") or tgt.get("dep_date") or "").strip()
                links_cv: list[str] = []
                gf_u = _safe_href(leg_item.get("google_flights_url"))
                gf_fb = _safe_href(leg_item.get("google_flights_url_fallback"))
                tr_u = _safe_href(leg_item.get("trip_com_url"))
                if gf_u:
                    links_cv.append(f'<a class="ver-pill ver-gf" href="{_esc(gf_u)}" target="_blank" rel="noopener noreferrer">Google Flights</a>')
                if gf_fb and gf_fb != gf_u:
                    fb_lbl = "GF (No-Curr)" if is_en else "GF (无币种兜底)"
                    links_cv.append(f'<a class="ver-pill ver-fb" href="{_esc(gf_fb)}" target="_blank" rel="noopener noreferrer">{_esc(fb_lbl)}</a>')
                if tr_u:
                    links_cv.append(f'<a class="ver-pill ver-tr" href="{_esc(tr_u)}" target="_blank" rel="noopener noreferrer">Trip.com</a>')
                if links_cv:
                    row_n += 1
                    rows_cv.append(
                        f'<div class="ver-row"><div class="ver-meta"><b>#{row_n} {_esc(rt_lbl)}</b>'
                        f'<span class="ver-sub">{_esc(dt_lbl)}{_esc(kw_txt)}</span></div>'
                        f'<div class="ver-links">{"".join(links_cv)}</div></div>'
                    )
        if rows_cv:
            cv_h = "Priority Cross-Verify Targets (Top Routes)" if is_en else "核心低价航线双源直链（优先核验）"
            ver_sections.append(f'<div class="ver-group"><h3>{_esc(cv_h)}</h3>{"".join(rows_cv)}</div>')

    if gf_batches:
        rows_gb: list[str] = []
        for idx_b, b in enumerate(gf_batches[:20], 1):
            if not isinstance(b, dict):
                continue
            origs_b = b.get("origins") if isinstance(b.get("origins"), list) else []
            dests_b = b.get("destinations") if isinstance(b.get("destinations"), list) else []
            if origs_b and dests_b:
                hubs_txt = f"{', '.join(str(x) for x in origs_b)} -> {', '.join(str(x) for x in dests_b)}"
            else:
                hubs_b = b.get("hubs") or b.get("airports") or dests_b or origs_b or []
                hubs_txt = ", ".join(str(h) for h in hubs_b) if isinstance(hubs_b, list) else str(hubs_b)
            b_no = b.get("batch_no") or idx_b
            b_lbl = str(b.get("label") or b.get("route") or (f"Batch #{b_no}" if is_en else f"批次 #{b_no}")).strip()
            links_gb: list[str] = []
            u_main = _safe_href(b.get("google_flights_url") or b.get("url"))
            u_fb = _safe_href(b.get("google_flights_url_fallback") or b.get("url_fallback"))
            if u_main:
                links_gb.append(f'<a class="ver-pill ver-gf" href="{_esc(u_main)}" target="_blank" rel="noopener noreferrer">{"GF Batch" if is_en else "GF 批次直链"}</a>')
            if u_fb and u_fb != u_main:
                links_gb.append(f'<a class="ver-pill ver-fb" href="{_esc(u_fb)}" target="_blank" rel="noopener noreferrer">{"GF (No-Curr)" if is_en else "无币种兜底"}</a>')
            by_date = b.get("google_flights_urls_by_date")
            by_date_fb = b.get("google_flights_urls_by_date_fallback") if isinstance(b.get("google_flights_urls_by_date_fallback"), dict) else {}
            if isinstance(by_date, dict):
                for d_k, d_u in list(by_date.items())[:9]:
                    su = _safe_href(d_u)
                    if su:
                        links_gb.append(f'<a class="ver-pill ver-dt" href="{_esc(su)}" target="_blank" rel="noopener noreferrer">{_esc(str(d_k))}</a>')
                    su_fb = _safe_href(by_date_fb.get(d_k))
                    if su_fb and su_fb != su:
                        links_gb.append(f'<a class="ver-pill ver-fb" href="{_esc(su_fb)}" target="_blank" rel="noopener noreferrer">{_esc(str(d_k))} ({"No-Curr" if is_en else "无币种"})</a>')
            elif isinstance(by_date, list):
                for entry in by_date[:9]:
                    if isinstance(entry, dict):
                        su = _safe_href(entry.get("url"))
                        dk = str(entry.get("date") or entry.get("depart_date") or "").strip()
                        if su and dk:
                            links_gb.append(f'<a class="ver-pill ver-dt" href="{_esc(su)}" target="_blank" rel="noopener noreferrer">{_esc(dk)}</a>')
            if links_gb:
                rows_gb.append(
                    f'<div class="ver-row"><div class="ver-meta"><b>{_esc(b_lbl)}</b>'
                    f'<span class="ver-sub">{_esc(hubs_txt)}</span></div>'
                    f'<div class="ver-links">{"".join(links_gb)}</div></div>'
                )
        if rows_gb:
            gb_h = "Google Flights Multi-Airport Batches (<=4 hubs/batch)" if is_en else "Google Flights 分批直链（每批 ≤4 机场防 Oops）"
            ver_sections.append(f'<div class="ver-group"><h3>{_esc(gb_h)}</h3>{"".join(rows_gb)}</div>')

    if trip_sched:
        rows_tr: list[str] = []
        grouped_waves: dict[str, list[str]] = {}
        for w_idx, w in enumerate(trip_sched[:32], 1):
            if not isinstance(w, dict):
                continue
            w_key = str(w.get("wave") or w.get("wave_no") or ((w_idx - 1) // 4 + 1))
            items_w = w.get("targets") or w.get("cities") or w.get("items")
            if isinstance(items_w, list):
                for itw in items_w[:8]:
                    if not isinstance(itw, dict):
                        continue
                    tu = _safe_href(itw.get("trip_com_url") or itw.get("url"))
                    tl = str(itw.get("hub") or itw.get("airport") or itw.get("route") or "").strip()
                    if tu and tl:
                        grouped_waves.setdefault(w_key, []).append(
                            f'<a class="ver-pill ver-tr" href="{_esc(tu)}" target="_blank" rel="noopener noreferrer">{_esc(tl)}</a>'
                        )
            else:
                tu = _safe_href(w.get("trip_com_url") or w.get("url"))
                tl = str(w.get("hub") or w.get("airport") or w.get("route") or "").strip()
                if tu and tl:
                    grouped_waves.setdefault(w_key, []).append(
                        f'<a class="ver-pill ver-tr" href="{_esc(tu)}" target="_blank" rel="noopener noreferrer">{_esc(tl)}</a>'
                    )
        for w_key, links_w in list(grouped_waves.items())[:12]:
            wave_lbl = f"Wave {w_key}" if is_en else f"第 {w_key} 波次"
            rows_tr.append(
                f'<div class="ver-row"><div class="ver-meta"><b>{_esc(wave_lbl)}</b></div>'
                f'<div class="ver-links">{"".join(links_w)}</div></div>'
            )
        if rows_tr:
            tr_h = "Trip.com Interleaved Waves (Anti-Risk Pacing)" if is_en else "Trip.com 分波交替直链（防风控节流）"
            ver_sections.append(f'<div class="ver-group"><h3>{_esc(tr_h)}</h3>{"".join(rows_tr)}</div>')

    if not ver_sections:
        return ""

    vp_title = (
        "Browser Cross-Check Direct Links (Google Flights + Trip.com)"
        if is_en
        else "浏览器双源待核直链面板（Google Flights + Trip.com）"
    )
    vp_note = (
        "If a Google Flights link shows 'Oops, something went wrong' on a non-CN IP, click the 'GF (No-Curr)' fallback link (omits &curr=) and convert at official FX."
        if is_en
        else "提示：若海外/云端 IP 打开带 &curr=CNY 的 Google Flights 报 \"Oops\"，请直接点击旁边的「无币种兜底」链接加载本地币种再按官方汇率换算。"
    )
    return (
        f'<details class="ver-panel" open>'
        f'<summary>{_esc(vp_title)}</summary>'
        f'<div class="ver-body"><p class="ver-note">{_esc(vp_note)}</p>{"".join(ver_sections)}</div>'
        f"</details>"
    )


def export_interactive_html(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    route_label: str,
    exports_dir: Path,
    run_id: str | None = None,
    now_utc: datetime | None = None,
    keep_latest: int | None = None,
    lang: str = "zh",
    advice: dict[str, Any] | None = None,
    display_currency: str = "CNY",
    browser_verification_plan: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a self-contained single-file Unified Master-Detail Split-Pane interactive HTML workbench (zero external CDN)."""
    norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
    is_en = norm_lang == "en"
    _st = (lambda s: localize_structure_text(s, "en")) if is_en else (lambda s: s)
    _vn = (lambda s: localize_visa_note(s, "en")) if is_en else (lambda s: s)

    exports_dir.mkdir(parents=True, exist_ok=True)
    ts_bj = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    route_owner_id = hashlib.sha256(f"{task_key}\x00{route_label}".encode("utf-8")).hexdigest()[:16]
    safe_task_fb = (
        re.sub(
            r"-{2,}",
            "-",
            re.sub(r"[-_]*_+[-_]*", "_", "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(task_key))),
        ).strip("_-")
        or "flight"
    )
    raw_safe_route = (
        re.sub(
            r"-{2,}",
            "-",
            re.sub(
                r"[-_]*_+[-_]*",
                "_",
                "".join(ch if ch.isalnum() or ch in ("-", "_", "→", "⇄") else "_" for ch in route_label),
            ),
        ).strip("_-")
        or safe_task_fb
    )
    if len(raw_safe_route) > 40:
        trunc_prefix = raw_safe_route[:31].rstrip("_-") or safe_task_fb[:31].rstrip("_-") or "flight"
        safe_route = f"{trunc_prefix}_{route_owner_id[:8]}"
    else:
        safe_route = raw_safe_route
    file_tag = "Flight_Deals" if is_en else "机票比价看板"
    filename = f"{safe_route}_{file_tag}_{ts_bj.strftime('%Y%m%d_%H%M')}.html"
    out_path = exports_dir / filename
    if out_path.exists():
        base_sec = f"{safe_route}_{file_tag}_{ts_bj.strftime('%Y%m%d_%H%M%S')}"
        filename = f"{base_sec}.html"
        out_path = exports_dir / filename
        seq = 1
        while out_path.exists():
            filename = f"{base_sec}_{seq}.html"
            out_path = exports_dir / filename
            seq += 1

    if run_id:
        rs = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
    else:
        rs = conn.execute(
            "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (task_key,)
        ).fetchone()
    if rs is None:
        raise ValueError(f"No runs found in ledger for task_key={task_key!r}")

    rid = str(rs["run_id"])
    main_mode = str(rs["rank_mode"] or "ITINERARY_TOP10").upper()
    analytics = json.loads(rs["analytics_json"] or "{}")
    fx_map = _load_fx_map(conn, rid)
    eff_ccy, _, disp_sym = resolve_display_currency(display_currency, fx_map)
    cfg = config if isinstance(config, dict) and config else _load_latest_task_config(conn, task_key)
    airports_db = load_airports()
    bag_db = load_baggage_fees()
    carriers_en = {
        str(k).upper(): str((v or {}).get("name") or k)
        for k, v in (bag_db.get("carriers") or {}).items()
        if isinstance(v, dict)
    }

    def _to_disp(val: Any) -> float | None:
        conv = convert_cny_to_display(val, eff_ccy, fx_map)
        return float(conv) if conv is not None else None

    def _fmt_price(v: float | None) -> str:
        return f"{disp_sym}{v:,.0f}" if v is not None else "N/A"

    cutoff_info = _extract_cutoff_info(cfg, is_en=is_en)
    cutoff_utc: datetime | None = cutoff_info["utc_dt"] if (cutoff_info and cutoff_info.get("utc_dt")) else None
    cutoff_leg_idx: int | None = cutoff_info.get("leg_idx") if (cutoff_info and cutoff_utc is not None) else None

    used_iatas: set[str] = set()
    used_carriers: set[str] = set()

    def _register_iata(code: str) -> None:
        c = str(code or "").strip().upper()
        if len(c) == 3 and c.isalpha():
            used_iatas.add(c)

    def _register_carrier(fno: str) -> None:
        s = re.sub(r"[^A-Z0-9]", "", str(fno or "").upper())
        if len(s) >= 2:
            used_carriers.add(s[:2])

    if main_mode == "AIRPORT_TOP10":
        main_board_lbl = "Airport TOP10" if is_en else "出发机场 TOP10"
    elif main_mode == "ITINERARY_TOP5":
        main_board_lbl = "Main TOP5" if is_en else "主榜 TOP5"
    else:
        main_board_lbl = "Main TOP10" if is_en else "主榜 TOP10"

    board_specs = [
        ("main", main_mode, main_board_lbl),
        ("zero_transit", "ZERO_TRANSIT_TOP5", "Zero Transit-Visa TOP5" if is_en else "零待核过境签 TOP5"),
        ("checked_bag", "CHECKED_BAG_TOP5", "Checked-Bag TOP5" if is_en else "含托运行李 TOP5"),
        ("city_best", "CITY_BEST_TOP10", "Best by Airport TOP10" if is_en else "分机场最优 TOP10"),
    ]
    is_exec_basis = str(rs["price_basis"] or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL"

    # Index candidate_quotes by (eligible, flight_set_key) for same-flight multi-seller quotes[] & Held/Excluded tab
    cq_rows = conn.execute(
        "SELECT * FROM candidate_quotes WHERE run_id = ? ORDER BY eligible DESC, CAST(ticket_total_cny AS REAL) ASC",
        (rid,),
    ).fetchall()
    cq_groups: dict[tuple[bool, str], list[dict[str, Any]]] = {}
    cq_by_id: dict[str, dict[str, Any]] = {}
    for cq in cq_rows:
        it_id_c = str(cq["itinerary_id"] or "")
        fkey_c = str(cq["flight_set_key"] or it_id_c)
        elig_c = bool(cq["eligible"])
        raw_it_c: dict[str, Any] = {}
        raw_s_c = str(cq["raw_itinerary_json"] or "").strip()
        if raw_s_c:
            try:
                raw_it_c = json.loads(raw_s_c)
            except Exception:
                raw_it_c = {}
        eff_cny_c = (cq["executable_known_cny"] or cq["ticket_total_cny"]) if is_exec_basis else cq["ticket_total_cny"]
        rec_c = {
            "eligible": elig_c,
            "itinerary_id": it_id_c,
            "flight_set_key": fkey_c,
            "raw_it": raw_it_c,
            "legs": raw_it_c.get("legs") or [],
            "tickets": raw_it_c.get("tickets") or [],
            "purchase_structure": str(raw_it_c.get("purchase_structure") or "SINGLE"),
            "eff_cny_raw": eff_cny_c,
            "seller_summary": str(cq["seller_summary"] or ""),
            "seller_type_summary": str(cq["seller_type_summary"] or "OTA"),
            "tier": str(cq["effective_tier"] or "DISCOVERED"),
            "visa_raw": str(cq["visa_note"] or "").strip(),
            "elim_reason": str(cq["elimination_reason"] or "").strip(),
            "quoted_at": str(cq["quoted_at_utc"] or rs["beijing_time"] or "")[:16].replace("T", " "),
            "orig_ccy": str(cq["primary_currency"] or eff_ccy).strip().upper() or eff_ccy,
            "orig_amt": cq["primary_orig_price"],
        }
        cq_groups.setdefault((elig_c, fkey_c), []).append(rec_c)
        if it_id_c and it_id_c not in cq_by_id:
            cq_by_id[it_id_c] = rec_c

    def _build_quotes_list(recs: list[dict[str, Any]], direct_note_fb: str = "") -> list[dict[str, Any]]:
        sorted_recs = sorted(
            recs,
            key=lambda x: (_to_disp(x["eff_cny_raw"]) if _to_disp(x["eff_cny_raw"]) is not None else float("inf")),
        )
        out_q: list[dict[str, Any]] = []
        seen_sigs: set[tuple[Any, ...]] = set()
        for rec in sorted_recs:
            q_price = _to_disp(rec["eff_cny_raw"])
            q_tks = rec["tickets"]
            q_hc = _is_hidden_city_data(q_tks, direct_note_fb, rec.get("raw_it"))
            q_desc = describe_itinerary_structure(rec["legs"], q_tks, purchase_structure=rec["purchase_structure"])
            q_seller = _st(rec["seller_summary"] or "OTA")
            q_platform = _normalize_platform(q_seller)
            q_tier = str(rec["tier"] or "DISCOVERED")
            q_stype = str(rec["seller_type_summary"] or "OTA").upper()
            q_is_dir = q_stype in ("DIRECT_AIRLINE", "AIRLINE_DIRECT")
            q_bag = (
                ("⚠ Hidden-City Ticket (checked baggage strictly forbidden)" if is_en else "⚠甩尾弃程票(严禁托运行李/仅限随身个人小包)")
                if q_hc
                else (_st(q_desc.get("baggage_combined_text") or "") or ("Unverified" if is_en else "待核实"))
            )
            q_url = _safe_href(q_desc.get("primary_booking_url"))
            q_tags: list[dict[str, str]] = []
            if q_hc:
                q_tags.append({"t": "Hidden-City · No Checked Bag" if is_en else "甩尾弃程票·严禁托运", "c": "hc"})
            if q_tier == "BOOKING_CHECKED":
                q_tags.append({"t": "L3 Verified" if is_en else "L3 实核", "c": "l3"})
            if q_is_dir:
                q_tags.append({"t": "Direct Airline" if is_en else "航司直出", "c": ""})
            if rec.get("elim_reason"):
                q_tags.append({"t": _localize_reason(rec["elim_reason"], is_en), "c": "hc"})
            q_amt_num = _safe_float(rec.get("orig_amt"))
            sig = (round(q_price, 2) if q_price is not None else None, q_seller, q_tier, q_bag, q_url, q_hc)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            out_q.append(
                {
                    "price": round(q_price, 2) if q_price is not None else None,
                    "seller": q_seller,
                    "platform": q_platform,
                    "tier": q_tier,
                    "is_l3": q_tier == "BOOKING_CHECKED",
                    "is_direct": q_is_dir,
                    "bag": q_bag,
                    "orig": rec.get("orig_ccy") or eff_ccy,
                    "amt": round(q_amt_num, 2) if q_amt_num is not None else rec.get("orig_amt"),
                    "url": q_url,
                    "tags": q_tags,
                    "refs": rec["itinerary_id"],
                    "hidden_city": q_hc,
                }
            )
        return out_q

    def _build_item_entry(
        *,
        board_key: str,
        board_label: str,
        rank_num: int,
        it_id: str,
        fkey: str,
        legs: list[dict[str, Any]],
        tks: list[dict[str, Any]],
        ps_raw: str,
        eff_cny_raw: Any,
        visa_raw: str,
        tier: str,
        seller_summary: str,
        seller_type: str,
        direct_note_raw: str,
        transit_minutes_fb: int | None,
        quotes_list: list[dict[str, Any]],
        reasons_list: list[str],
        raw_item: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        nonlocal kpi_est_bag_low
        desc = describe_itinerary_structure(legs, tks, purchase_structure=ps_raw)
        try:
            tot_cny_dec = Decimal(str(eff_cny_raw).replace(",", "").strip()) if eff_cny_raw not in (None, "") else None
        except (InvalidOperation, ValueError):
            tot_cny_dec = None
        tot_disp_f = _to_disp(eff_cny_raw)
        is_hc = _is_hidden_city_data(tks, direct_note_raw, raw_item)
        has_bag = (not is_hc) and has_checked_baggage_included({"tickets": tks})
        if is_hc:
            bag_est = {
                "bag_fee_status": "FORBIDDEN_HIDDEN_CITY",
                "estimated_bag_addon_cny": None,
                "estimated_with_bag_cny": None,
                "bag_fee_note": "⚠甩尾弃程票严禁托运行李(仅限随身个人小包)",
                "bag_fee_note_en": "⚠ Hidden-City ticket: checked baggage strictly forbidden (personal item only)",
            }
            est_with_bag_disp_f: float | None = None
        else:
            bag_est = estimate_checked_bag_addon(
                legs, tks, fx_map, ticket_total_cny=tot_cny_dec, already_checked_bag=has_bag
            )
            est_with_bag_disp_f = _to_disp(bag_est.get("estimated_with_bag_cny"))
            if est_with_bag_disp_f is None:
                est_with_bag_disp_f = tot_disp_f
        if (not reasons_list) and (not is_hc) and est_with_bag_disp_f is not None:
            if kpi_est_bag_low is None or est_with_bag_disp_f < kpi_est_bag_low:
                kpi_est_bag_low = est_with_bag_disp_f

        visa_disp = _vn(visa_raw)
        has_visa_warn = "⚠" in visa_raw
        st_up = str(seller_type or "OTA").upper()
        # Verification Honesty: lead card's tier, direct flag & seller_type MUST reflect ONLY the lead offer!
        lead_is_direct = st_up in ("DIRECT_AIRLINE", "AIRLINE_DIRECT")
        lead_is_l3 = tier == "BOOKING_CHECKED"
        has_l3_quote = lead_is_l3 or any(q.get("is_l3") for q in quotes_list)
        has_direct_quote = lead_is_direct or any(q.get("is_direct") for q in quotes_list)

        ticket_links: list[dict[str, str]] = []
        for idx_t, tk in enumerate(tks, start=1):
            u = _safe_href(tk.get("booking_url"))
            if u:
                tk_seller = _st(str(tk.get("seller") or ""))
                orig_v = str(tk.get("orig_sum") or tk.get("price_orig") or "").strip()
                tk_ccy = str(tk.get("currency") or "CNY").strip()
                ticket_links.append(
                    {
                        "label": (f"Ticket {idx_t}: {tk_seller}" if is_en else f"票{idx_t}：{tk_seller}"),
                        "url": u,
                        "price": f"{tk_ccy} {orig_v}".strip() if orig_v else "",
                    }
                )

        segs_ui: list[dict[str, Any]] = []
        fly_total = 0
        wait_total = 0
        has_cross = False
        has_self = ps_raw.upper().startswith("DIY") or len(tks) > 1
        raw_enriched = desc.get("segments_enriched") or []
        for s_idx, sg in enumerate(raw_enriched):
            d_c = str(sg.get("dep_iata") or "").strip().upper()
            a_c = str(sg.get("arr_iata") or "").strip().upper()
            fno = str(sg.get("operating_flight_no") or "").strip().upper()
            _register_iata(d_c)
            _register_iata(a_c)
            _register_carrier(fno)
            dm = sg.get("flight_duration_minutes")
            wm = sg.get("layover_wait_minutes")
            if isinstance(dm, (int, float)) and not isinstance(dm, bool) and dm >= 0:
                fly_total += int(dm)
            if isinstance(wm, (int, float)) and not isinstance(wm, bool) and wm >= 0:
                wait_total += int(wm)
            lay_raw = str(sg.get("layover_wait_text") or "")
            if "跨机场" in lay_raw or "airport swap" in lay_raw.lower():
                has_cross = True
                has_self = True
            elif "自转" in lay_raw or "self-transfer" in lay_raw.lower():
                has_self = True
            if s_idx + 1 < len(raw_enriched) and raw_enriched[s_idx + 1].get("leg_idx") == sg.get("leg_idx"):
                nxt_d = str(raw_enriched[s_idx + 1].get("dep_iata") or "").strip().upper()
                if a_c and nxt_d and a_c != nxt_d:
                    has_cross = True
                    has_self = True
            segs_ui.append(
                {
                    "leg_idx": int(sg.get("leg_idx") or 0),
                    "ticket_no": str(sg.get("ticket_no") or "1"),
                    "direction": _st(str(sg.get("leg_direction") or "")),
                    "flight_no": fno,
                    "dep": d_c,
                    "arr": a_c,
                    "dep_local": str(sg.get("dep_local") or "")[:16].replace("T", " "),
                    "arr_local": str(sg.get("arr_local") or "")[:16].replace("T", " "),
                    "dur_min": int(dm) if isinstance(dm, (int, float)) and not isinstance(dm, bool) else None,
                    "duration": _st(str(sg.get("flight_duration_text") or "")),
                    "layover_min": int(wm) if isinstance(wm, (int, float)) and not isinstance(wm, bool) else None,
                    "layover": _st(lay_raw),
                }
            )

        leg0_segs = [s for s in segs_ui if s["leg_idx"] == 0] or segs_ui
        leg1_segs = [s for s in segs_ui if s["leg_idx"] == 1]
        dep0 = leg0_segs[0]["dep_local"] if leg0_segs else ""
        arr0 = leg0_segs[-1]["arr_local"] if leg0_segs else ""
        start_ap = leg0_segs[0]["dep"] if leg0_segs else ""
        end_ap = leg0_segs[-1]["arr"] if leg0_segs else ""
        ret_start = leg1_segs[0]["dep"] if leg1_segs else ""
        ret_end = leg1_segs[-1]["arr"] if leg1_segs else ""
        ret_dep0 = leg1_segs[0]["dep_local"] if leg1_segs else ""
        ret_arr0 = leg1_segs[-1]["arr_local"] if leg1_segs else ""

        buff_min: int | None = None
        if cutoff_utc is not None and raw_enriched:
            if cutoff_leg_idx is not None:
                target_segs = [sg for sg in raw_enriched if int(sg.get("leg_idx") or 0) == cutoff_leg_idx]
            else:
                target_segs = raw_enriched
            if target_segs:
                last_sg = target_segs[-1]
                try:
                    last_a = str(last_sg.get("arr_iata") or "").strip().upper()
                    last_tz = str(last_sg.get("arr_tz") or "").strip() or (airport_tz(last_a) if last_a else None)
                    last_utc = parse_dt_to_utc(str(last_sg.get("arr_local") or ""), last_tz)
                    buff_min = int((cutoff_utc - last_utc).total_seconds() // 60)
                except Exception:
                    buff_min = None

        via0: list[str] = []
        for j_s in range(max(0, len(leg0_segs) - 1)):
            a_j = leg0_segs[j_s]["arr"]
            d_n = leg0_segs[j_s + 1]["dep"]
            via0.append(f"{a_j}/{d_n}" if (a_j and d_n and a_j != d_n) else (a_j or d_n))
        leg_groups_m: dict[int, list[dict[str, Any]]] = {}
        for s_m in segs_ui:
            leg_groups_m.setdefault(s_m["leg_idx"], []).append(s_m)
        stops_leg0 = max(0, len(leg0_segs) - 1)
        stops_max_leg = max((max(0, len(g) - 1) for g in leg_groups_m.values()), default=stops_leg0)
        stops_total = sum(max(0, len(g) - 1) for g in leg_groups_m.values())
        total_min = (fly_total + wait_total) if (fly_total > 0 or wait_total > 0) else (int(transit_minutes_fb or 0) or None)
        if "非联程" in str(desc.get("ticket_structure_summary") or "") or "自转" in str(desc.get("ticket_structure_summary") or ""):
            has_self = True

        dir_note_disp = localize_cny_text_to_currency(_st(str(direct_note_raw or "")), eff_ccy, fx_map)
        is_phantom = ("幽灵" in dir_note_disp) or ("phantom" in dir_note_disp.lower()) or ("幽灵" in visa_raw)
        bag_note_disp = localize_cny_text_to_currency(
            bag_est["bag_fee_note_en"] if is_en else bag_est["bag_fee_note"], eff_ccy, fx_map
        )

        # Ensure quotes list always has at least the primary offer for unified multi-seller UI
        eff_quotes = list(quotes_list)
        if not eff_quotes:
            eff_quotes = [
                {
                    "price": round(tot_disp_f, 2) if tot_disp_f is not None else None,
                    "seller": _st(seller_summary or "OTA"),
                    "platform": _normalize_platform(_st(seller_summary or "OTA")),
                    "tier": tier,
                    "is_l3": lead_is_l3,
                    "is_direct": lead_is_direct,
                    "bag": (
                        ("⚠ Hidden-City Ticket (checked baggage strictly forbidden)" if is_en else "⚠甩尾弃程票(严禁托运行李/仅限随身个人小包)")
                        if is_hc
                        else (_st(desc["baggage_combined_text"]) or ("Unverified" if is_en else "待核实"))
                    ),
                    "orig": str((tks[0].get("currency") if tks else eff_ccy) or eff_ccy),
                    "amt": _safe_float((tks[0].get("orig_sum") or tks[0].get("price_orig")) if tks else None),
                    "url": ticket_links[0]["url"] if ticket_links else "",
                    "tags": (
                        ([{"t": "Hidden-City · No Checked Bag" if is_en else "甩尾弃程票·严禁托运", "c": "hc"}] if is_hc else [])
                        + ([{"t": "L3 Verified" if is_en else "L3 实核", "c": "l3"}] if lead_is_l3 else [])
                        + ([{"t": "Direct Airline" if is_en else "航司直出", "c": ""}] if lead_is_direct else [])
                    ),
                    "refs": it_id,
                    "hidden_city": is_hc,
                }
            ]

        return {
            "uid": f"{board_key}_{rank_num}_{it_id}",
            "board": board_key,
            "board_label": board_label,
            "rank": rank_num,
            "itinerary_id": it_id,
            "flight_set_key": fkey,
            "route": _st(desc["route_overview"]),
            "structure": _st(desc["ticket_structure_summary"]),
            "start": start_ap,
            "end": end_ap,
            "ret_start": ret_start,
            "ret_end": ret_end,
            "dep_local": dep0,
            "arr_local": arr0,
            "dep_date": dep0[:10],
            "dd": _day_offset(dep0, arr0),
            "ret_dep": ret_dep0,
            "ret_arr": ret_arr0,
            "ret_dd": _day_offset(ret_dep0, ret_arr0) if ret_dep0 and ret_arr0 else 0,
            "is_rt": bool(leg1_segs),
            "via": via0,
            "stops": stops_leg0,
            "stops_max_leg": stops_max_leg,
            "stops_total": stops_total,
            "fly_min": fly_total if fly_total > 0 else None,
            "wait_min": wait_total if (fly_total > 0 or wait_total > 0) else None,
            "total_min": total_min,
            "buff_min": buff_min,
            "price": round(tot_disp_f, 2) if tot_disp_f is not None else None,
            "est_bag": round(est_with_bag_disp_f, 2) if est_with_bag_disp_f is not None else None,
            "bag_fee_status": bag_est["bag_fee_status"],
            "bag_fee_note": bag_note_disp,
            "baggage": (
                ("⚠ Hidden-City Ticket (checked baggage strictly forbidden)" if is_en else "⚠甩尾弃程票(严禁托运行李/仅限随身个人小包)")
                if is_hc
                else (_st(desc["baggage_combined_text"]) or ("Unverified" if is_en else "待核实"))
            ),
            "has_bag": bool(has_bag),
            "hidden_city": bool(is_hc),
            "tier": tier,
            "is_l3": bool(lead_is_l3),
            "has_l3_quote": bool(has_l3_quote),
            "seller": _st(seller_summary),
            "seller_type": "DIRECT_AIRLINE" if lead_is_direct else st_up,
            "is_direct": bool(lead_is_direct),
            "has_direct_quote": bool(has_direct_quote),
            "direct_note": dir_note_disp,
            "visa_note": visa_disp,
            "has_visa_warn": has_visa_warn,
            "has_self": has_self,
            "has_cross": has_cross,
            "is_phantom": is_phantom,
            "reasons": reasons_list,
            "quotes": eff_quotes,
            "ticket_links": ticket_links,
            "segments": segs_ui,
            "is_archive": False,
        }

    items_data: list[dict[str, Any]] = []
    kpi_est_bag_low: float | None = None
    board_members_by_fkey: dict[str, set[str]] = {}
    top_direct_by_fkey: dict[str, str] = {}
    top_has_main = False

    for b_key, q_mode, b_label in board_specs:
        rows = conn.execute(
            "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC",
            (rid, q_mode),
        ).fetchall()
        if b_key == "main" and rows:
            top_has_main = True
        for r in rows:
            it_id = str(r["itinerary_id"])
            fkey = str(r["flight_set_key"] or it_id)
            legs = json.loads(r["legs_json"] or "[]")
            tks = json.loads(r["tickets_json"] or "[]")
            dn_raw = str(r["direct_airline_note"] or "").strip()
            if dn_raw and fkey not in top_direct_by_fkey:
                top_direct_by_fkey[fkey] = dn_raw
            cq_match = cq_groups.get((True, fkey)) or ([] if it_id not in cq_by_id else [cq_by_id[it_id]])
            q_list = _build_quotes_list(cq_match, direct_note_fb=dn_raw) if cq_match else []
            raw_it_match = (cq_by_id.get(it_id) or {}).get("raw_it")
            eff_cny_raw = (r["executable_known_cny"] or r["total_cny"]) if is_exec_basis else r["total_cny"]
            visa_raw = str((r["visa_note"] if "visa_note" in r.keys() else "") or "").strip()
            item_obj = _build_item_entry(
                board_key=b_key,
                board_label=b_label,
                rank_num=int(r["rank_num"]),
                it_id=it_id,
                fkey=fkey,
                legs=legs,
                tks=tks,
                ps_raw=str(r["purchase_structure"] or "SINGLE"),
                eff_cny_raw=eff_cny_raw,
                visa_raw=visa_raw,
                tier=str(r["effective_tier"] or "DISCOVERED"),
                seller_summary=str(r["seller_summary"] or ""),
                seller_type=str(r["seller_type_summary"] or "OTA"),
                direct_note_raw=dn_raw,
                transit_minutes_fb=int(r["transit_minutes"]) if r["transit_minutes"] is not None else None,
                quotes_list=q_list,
                reasons_list=[],
                raw_item=raw_it_match,
            )
            if b_key == "checked_bag" and item_obj["hidden_city"]:
                continue
            board_members_by_fkey.setdefault(fkey, set()).add(b_key)
            items_data.append(item_obj)

    # Synthesize Main board from eligible candidate_quotes when top_history has no Main entries
    if not top_has_main:
        elig_groups = [
            (fk, recs)
            for (el, fk), recs in cq_groups.items()
            if el and recs
        ]
        elig_groups.sort(
            key=lambda kv: min((_to_disp(x["eff_cny_raw"]) or float("inf")) for x in kv[1])
        )
        for rk_s, (fk, recs) in enumerate(elig_groups, start=1):
            recs_s = sorted(recs, key=lambda x: (_to_disp(x["eff_cny_raw"]) or float("inf")))
            lead = recs_s[0]
            if not lead["legs"]:
                continue
            dn_s = top_direct_by_fkey.get(fk, "")
            q_list_s = _build_quotes_list(recs_s, direct_note_fb=dn_s)
            item_s = _build_item_entry(
                board_key="main",
                board_label=main_board_lbl,
                rank_num=rk_s,
                it_id=lead["itinerary_id"],
                fkey=fk,
                legs=lead["legs"],
                tks=lead["tickets"],
                ps_raw=lead["purchase_structure"],
                eff_cny_raw=lead["eff_cny_raw"],
                visa_raw=lead["visa_raw"],
                tier=lead["tier"],
                seller_summary=lead["seller_summary"],
                seller_type=lead["seller_type_summary"],
                direct_note_raw=dn_s,
                transit_minutes_fb=None,
                quotes_list=q_list_s,
                reasons_list=[],
                raw_item=lead.get("raw_it"),
            )
            board_members_by_fkey.setdefault(fk, set()).add("main")
            items_data.append(item_s)

    # Build Held / Excluded board items from candidate_quotes WHERE eligible = 0
    held_groups = [
        (fk, recs)
        for (el, fk), recs in cq_groups.items()
        if (not el) and recs
    ]
    held_groups.sort(
        key=lambda kv: min((_to_disp(x["eff_cny_raw"]) or float("inf")) for x in kv[1])
    )
    held_items: list[dict[str, Any]] = []
    held_lbl = "Held / Excluded" if is_en else "已拦截/超截止"
    for rk_h, (fk, recs) in enumerate(held_groups, start=1):
        recs_s = sorted(recs, key=lambda x: (_to_disp(x["eff_cny_raw"]) or float("inf")))
        lead = recs_s[0]
        if not lead["legs"]:
            continue
        r_txt = _localize_reason(lead["elim_reason"], is_en) or ("Excluded by rules" if is_en else "不满足筛选条件")
        q_list_h = _build_quotes_list(recs_s, direct_note_fb="")
        item_h = _build_item_entry(
            board_key="held",
            board_label=held_lbl,
            rank_num=rk_h,
            it_id=lead["itinerary_id"],
            fkey=fk,
            legs=lead["legs"],
            tks=lead["tickets"],
            ps_raw=lead["purchase_structure"],
            eff_cny_raw=lead["eff_cny_raw"],
            visa_raw=lead["visa_raw"],
            tier=lead["tier"],
            seller_summary=lead["seller_summary"],
            seller_type=lead["seller_type_summary"],
            direct_note_raw="",
            transit_minutes_fb=None,
            quotes_list=q_list_h,
            reasons_list=[r_txt],
            raw_item=lead.get("raw_it"),
        )
        held_items.append(item_h)
        items_data.append(item_h)

    # Build grouped physical-itinerary audit rows[] (eligible + held) for multi-seller & zero-omission telemetry
    audit_rows: list[dict[str, Any]] = []
    seen_audit_fkeys: set[tuple[bool, str]] = set()
    for it_obj in items_data:
        is_elig_it = it_obj["board"] != "held"
        ak = (is_elig_it, it_obj.get("flight_set_key") or it_obj["itinerary_id"])
        if ak in seen_audit_fkeys:
            continue
        seen_audit_fkeys.add(ak)
        b_set = set(board_members_by_fkey.get(ak[1], set())) if is_elig_it else set()
        if it_obj.get("hidden_city"):
            b_set.discard("checked_bag")
        audit_rows.append(
            {
                "itinerary_id": it_obj["itinerary_id"],
                "flight_set_key": ak[1],
                "price": it_obj["price"],
                "buff": it_obj["buff_min"],
                "has_bag": it_obj["has_bag"],
                "hidden_city": it_obj["hidden_city"],
                "bag_fee_status": it_obj["bag_fee_status"],
                "boards": sorted(b_set),
                "reasons": list(it_obj.get("reasons") or []),
                "quotes": list(it_obj.get("quotes") or []),
            }
        )
    # Include any eligible candidate_quotes groups that weren't in top_history boards
    for (el_k, fk_k), recs_k in sorted(
        cq_groups.items(),
        key=lambda kv: (0 if kv[0][0] else 1, min((_to_disp(x["eff_cny_raw"]) or float("inf")) for x in kv[1])),
    ):
        if (el_k, fk_k) in seen_audit_fkeys or not recs_k:
            continue
        recs_s = sorted(recs_k, key=lambda x: (_to_disp(x["eff_cny_raw"]) or float("inf")))
        lead = recs_s[0]
        if not lead["legs"]:
            continue
        seen_audit_fkeys.add((el_k, fk_k))
        tmp_it = _build_item_entry(
            board_key="main" if el_k else "held",
            board_label=main_board_lbl if el_k else held_lbl,
            rank_num=len(audit_rows) + 1,
            it_id=lead["itinerary_id"],
            fkey=fk_k,
            legs=lead["legs"],
            tks=lead["tickets"],
            ps_raw=lead["purchase_structure"],
            eff_cny_raw=lead["eff_cny_raw"],
            visa_raw=lead["visa_raw"],
            tier=lead["tier"],
            seller_summary=lead["seller_summary"],
            seller_type=lead["seller_type_summary"],
            direct_note_raw=top_direct_by_fkey.get(fk_k, ""),
            transit_minutes_fb=None,
            quotes_list=_build_quotes_list(recs_s, direct_note_fb=top_direct_by_fkey.get(fk_k, "")),
            reasons_list=[] if el_k else [_localize_reason(lead["elim_reason"], is_en) or ("Excluded" if is_en else "已拦截")],
            raw_item=lead.get("raw_it"),
        )
        b_set_k = set(board_members_by_fkey.get(fk_k, set())) if el_k else set()
        if tmp_it.get("hidden_city"):
            b_set_k.discard("checked_bag")
        audit_rows.append(
            {
                "itinerary_id": tmp_it["itinerary_id"],
                "flight_set_key": fk_k,
                "price": tmp_it["price"],
                "buff": tmp_it["buff_min"],
                "has_bag": tmp_it["has_bag"],
                "hidden_city": tmp_it["hidden_city"],
                "bag_fee_status": tmp_it["bag_fee_status"],
                "boards": sorted(b_set_k),
                "reasons": list(tmp_it.get("reasons") or []),
                "quotes": list(tmp_it.get("quotes") or []),
            }
        )

    eligible_count = sum(1 for r in audit_rows if not r["reasons"])
    held_count = sum(1 for r in audit_rows if r["reasons"])
    quotes_count = sum(len(r["quotes"]) for r in audit_rows)

    # Load full search_archive records for the "All Searched / 全部检索" tab
    archive_items: list[dict[str, Any]] = []
    try:
        arch_rows = conn.execute(
            "SELECT * FROM search_archive WHERE run_id = ? AND total_cny IS NOT NULL AND total_cny != ''",
            (rid,),
        ).fetchall()
    except sqlite3.OperationalError:
        arch_rows = []

    arch_parsed: list[tuple[int, int, float, sqlite3.Row]] = []
    for ar in arch_rows:
        rtype = str(ar["record_type"] or "").upper()
        if rtype in ("GATEWAY_FEEDER", "GATEWAY_ORIGIN_FEEDER", "GATEWAY_DEST", "GATEWAY_ORIGIN"):
            continue
        p_disp = _to_disp(ar["total_cny"])
        if p_disp is None or p_disp <= 0:
            continue
        sn_up = str(ar["status_note"] or "").upper()
        vt_up = str(ar["verification_tier"] or "").upper()
        if sn_up.startswith("RANKED_TOP"):
            p_bkt = 0
        elif rtype == "L3_BOOKING_CHECKED" or vt_up == "BOOKING_CHECKED":
            p_bkt = 1
        elif rtype in ("ROUND_TRIP", "RADAR_ROUNDTRIP", "OPEN_JAW", "SPLIT_RT", "SMART_DIY3"):
            p_bkt = 2
        elif rtype in ("OUTBOUND_ONEWAY", "RADAR_OUTBOUND", "OUTBOUND", "ONE_WAY"):
            p_bkt = 3
        elif rtype in ("INBOUND_ONEWAY", "RADAR_INBOUND", "INBOUND"):
            p_bkt = 4
        elif rtype == "LCC_HOP":
            p_bkt = 5
        else:
            p_bkt = 6
        elim_flg = 1 if (sn_up.startswith("CUTOFF_PRUNED") or sn_up.startswith("DEP_CUTOFF_PRUNED") or sn_up.startswith("ELIMINATED")) else 0
        arch_parsed.append((p_bkt, elim_flg, p_disp, ar))
    arch_parsed.sort(key=lambda x: (x[0], x[1], x[2]))
    arch_selected = sorted(arch_parsed[:1000], key=lambda x: x[2])

    for a_idx, (_, _, p_disp, ar) in enumerate(arch_selected, start=1):
        rtype_a = str(ar["record_type"] or "").upper()
        dep_a = str(ar["dep_local"] or "")[:16].replace("T", " ")
        arr_a = str(ar["arr_local"] or "")[:16].replace("T", " ")
        segs_a = _parse_archive_schedule(str(ar["schedule_detail"] or ""), dep_a, arr_a, is_en=is_en)
        orig_a = str(ar["origin_iata"] or (segs_a[0]["dep"] if segs_a else "")).strip().upper()
        dest_a = str(ar["dest_iata"] or (segs_a[-1]["arr"] if segs_a else "")).strip().upper()
        _register_iata(orig_a)
        _register_iata(dest_a)
        for s in segs_a:
            _register_iata(s["dep"])
            _register_iata(s["arr"])
            _register_carrier(s["flight_no"])
        for al_c in str(ar["airlines"] or "").split(","):
            if al_c.strip():
                used_carriers.add(al_c.strip().upper()[:2])

        l0_a = [s for s in segs_a if s["leg_idx"] == 0] or segs_a
        l1_a = [s for s in segs_a if s["leg_idx"] == 1]
        leg_groups_a: dict[int, list[dict[str, Any]]] = {}
        for s_a in segs_a:
            leg_groups_a.setdefault(s_a["leg_idx"], []).append(s_a)
        fly_a = sum(int(s["dur_min"]) for s in segs_a if isinstance(s.get("dur_min"), int))
        wait_a = sum(int(s["layover_min"]) for s in segs_a if isinstance(s.get("layover_min"), int))
        tot_a = _parse_hm_minutes(str(ar["total_duration_text"] or ""))
        if tot_a is None and (fly_a > 0 or wait_a > 0):
            tot_a = fly_a + wait_a
        if fly_a == 0 and tot_a and wait_a >= 0 and tot_a >= wait_a:
            fly_a = tot_a - wait_a

        via_a: list[str] = []
        has_cross_a = False
        for j_s in range(max(0, len(l0_a) - 1)):
            aj, dn = l0_a[j_s]["arr"], l0_a[j_s + 1]["dep"]
            if aj and dn and aj != dn:
                has_cross_a = True
                via_a.append(f"{aj}/{dn}")
            else:
                via_a.append(aj or dn)

        stops_a_raw = int(ar["stops"] or 0) if ar["stops"] is not None else max(0, len(l0_a) - 1)
        stops_leg0_a = max(0, len(l0_a) - 1) if l0_a else stops_a_raw
        stops_max_leg_a = max((max(0, len(g) - 1) for g in leg_groups_a.values()), default=stops_leg0_a) if leg_groups_a else stops_a_raw
        stops_total_a = sum(max(0, len(g) - 1) for g in leg_groups_a.values()) if leg_groups_a else stops_a_raw
        bag_raw_a = str(ar["baggage_summary"] or "").strip()
        url_raw_a = str(ar["booking_url"] or "").strip().lower()
        is_hc_a = bool(
            _HIDDEN_CITY_TEXT_RE.search(bag_raw_a)
            or _HIDDEN_CITY_TEXT_RE.search(str(ar["status_note"] or ""))
            or any(m in url_raw_a for m in ("hiddencity=1", "hiddencity=true", "hidden_city=1", "hidden_city=true", "throwaway=1", "throwaway=true"))
        )
        bag_a = (
            ("⚠ Hidden-City Ticket (checked baggage strictly forbidden)" if is_en else "⚠甩尾弃程票(严禁托运行李/仅限随身个人小包)")
            if is_hc_a
            else (_st(bag_raw_a) or ("Unverified" if is_en else "待核实"))
        )
        tks_a = [{"baggage_summary": bag_raw_a, "seller": str(ar["seller"] or "")}]
        has_bag_a = (not is_hc_a) and has_checked_baggage_included({"tickets": tks_a})
        al_fallback_a = [c.strip().upper()[:2] for c in str(ar["airlines"] or "").split(",") if c.strip()]
        synth_segs_a = (
            [{"operating_flight_no": s["flight_no"] or (al_fallback_a[0] if al_fallback_a else "")} for s in segs_a]
            if segs_a
            else [{"operating_flight_no": c} for c in al_fallback_a]
        )
        try:
            tot_cny_a = Decimal(str(ar["total_cny"]).replace(",", "").strip())
        except (InvalidOperation, ValueError):
            tot_cny_a = None
        if is_hc_a:
            bag_est_a = {
                "bag_fee_status": "FORBIDDEN_HIDDEN_CITY",
                "bag_fee_note": "⚠甩尾弃程票严禁托运行李(仅限随身个人小包)",
                "bag_fee_note_en": "⚠ Hidden-City ticket: checked baggage strictly forbidden (personal item only)",
            }
            est_bag_disp_a = None
        else:
            bag_est_a = estimate_checked_bag_addon(
                [{"segments": synth_segs_a}] if synth_segs_a else [],
                tks_a,
                fx_map,
                ticket_total_cny=tot_cny_a,
                already_checked_bag=has_bag_a,
            )
            est_bag_disp_a = _to_disp(bag_est_a.get("estimated_with_bag_cny")) or p_disp
        bag_note_disp_a = localize_cny_text_to_currency(
            bag_est_a["bag_fee_note_en"] if is_en else bag_est_a["bag_fee_note"], eff_ccy, fx_map
        )
        visa_a_raw = str(ar["visa_note"] or "").strip()
        visa_a_disp = _vn(visa_a_raw)
        tier_a = str(ar["verification_tier"] or "DISCOVERED").strip().upper()
        seller_a = _st(str(ar["seller"] or ar["source"] or ""))
        source_a = str(ar["source"] or "")
        is_direct_a = ("官网" in seller_a) or ("direct" in seller_a.lower()) or ("direct" in source_a.lower())
        url_a = _safe_href(ar["booking_url"])
        st_note_a = _localize_reason(str(ar["status_note"] or ""), is_en)
        rt_a = _st(str(ar["route_overview"] or f"{orig_a}->{dest_a}"))
        if l0_a:
            dep0_a = l0_a[0]["dep_local"]
            arr0_a = l0_a[-1]["arr_local"]
            end0_a = l0_a[-1]["arr"]
        else:
            dep0_a, arr0_a, end0_a = dep_a, arr_a, dest_a

        buff_a: int | None = None
        if cutoff_utc is not None:
            cand_arr_local = ""
            cand_end_ap = ""
            if cutoff_leg_idx is not None:
                if cutoff_leg_idx in leg_groups_a and leg_groups_a[cutoff_leg_idx]:
                    cand_arr_local = leg_groups_a[cutoff_leg_idx][-1]["arr_local"]
                    cand_end_ap = leg_groups_a[cutoff_leg_idx][-1]["arr"]
                elif cutoff_leg_idx == 0 and rtype_a not in ("INBOUND_ONEWAY", "RADAR_INBOUND", "LCC_HOP"):
                    cand_arr_local = arr0_a
                    cand_end_ap = end0_a
                elif cutoff_leg_idx >= 1 and rtype_a in ("INBOUND_ONEWAY", "RADAR_INBOUND"):
                    cand_arr_local = arr_a
                    cand_end_ap = dest_a
            else:
                cand_arr_local = arr_a or arr0_a
                cand_end_ap = dest_a or end0_a
            if cand_arr_local:
                try:
                    end_tz_a = airport_tz(cand_end_ap) if cand_end_ap else None
                    last_u_a = parse_dt_to_utc(cand_arr_local.replace(" ", "T"), end_tz_a)
                    buff_a = int((cutoff_utc - last_u_a).total_seconds() // 60)
                except Exception:
                    buff_a = None

        orig_v_a = str(ar["price_orig"] or "").strip()
        ccy_v_a = str(ar["currency"] or "").strip()
        link_price_a = f"{ccy_v_a} {orig_v_a}".strip() if (orig_v_a and ccy_v_a) else orig_v_a
        fnos_raw_a = " / ".join(x.strip() for x in re.split(r"[,+]", str(ar["flight_nos"] or "")) if x.strip())

        archive_items.append(
            {
                "uid": f"arch_{a_idx}",
                "board": "archive",
                "board_label": "All Searched" if is_en else "全部检索",
                "rank": a_idx,
                "itinerary_id": f"arch-{a_idx}",
                "flight_set_key": f"arch-{a_idx}",
                "route": rt_a,
                "structure": st_note_a or ("Archive record" if is_en else "全量检索记录"),
                "start": l0_a[0]["dep"] if l0_a else orig_a,
                "end": end0_a,
                "ret_start": l1_a[0]["dep"] if l1_a else "",
                "ret_end": l1_a[-1]["arr"] if l1_a else "",
                "dep_local": dep0_a,
                "arr_local": arr0_a,
                "dep_date": dep0_a[:10],
                "dd": _day_offset(dep0_a, arr0_a),
                "ret_dep": l1_a[0]["dep_local"] if l1_a else "",
                "ret_arr": l1_a[-1]["arr_local"] if l1_a else "",
                "ret_dd": _day_offset(l1_a[0]["dep_local"], l1_a[-1]["arr_local"]) if l1_a else 0,
                "is_rt": bool(l1_a),
                "via": via_a,
                "stops": stops_leg0_a,
                "stops_max_leg": stops_max_leg_a,
                "stops_total": stops_total_a,
                "fly_min": fly_a if fly_a > 0 else None,
                "wait_min": wait_a if (fly_a > 0 or wait_a > 0) else None,
                "total_min": tot_a,
                "buff_min": buff_a,
                "price": round(p_disp, 2),
                "est_bag": round(est_bag_disp_a, 2) if est_bag_disp_a is not None else None,
                "bag_fee_status": bag_est_a["bag_fee_status"],
                "bag_fee_note": bag_note_disp_a,
                "baggage": bag_a,
                "has_bag": bool(has_bag_a),
                "hidden_city": bool(is_hc_a),
                "tier": tier_a,
                "is_l3": tier_a == "BOOKING_CHECKED",
                "seller": seller_a,
                "seller_type": "DIRECT_AIRLINE" if is_direct_a else "OTA",
                "is_direct": is_direct_a,
                "direct_note": "",
                "visa_note": visa_a_disp,
                "has_visa_warn": "⚠" in visa_a_raw,
                "has_self": has_cross_a or (rtype_a in ("OPEN_JAW", "SPLIT_RT", "SMART_DIY3")) or ("diy" in st_note_a.lower()) or ("自转" in st_note_a),
                "has_cross": has_cross_a,
                "is_phantom": False,
                "reasons": [],
                "quotes": [],
                "flight_nos_raw": fnos_raw_a,
                "ticket_links": (
                    [{"label": seller_a or ("Booking Page" if is_en else "原链接"), "url": url_a, "price": link_price_a}]
                    if url_a
                    else []
                ),
                "segments": segs_a,
                "is_archive": True,
            }
        )

    main_items = [x for x in items_data if x["board"] == "main"] or items_data or archive_items
    uniq_starts = {x["start"] for x in main_items if x.get("start")}
    uniq_ends = {x["end"] for x in main_items if x.get("end")}
    if len(uniq_starts) > len(uniq_ends) and len(uniq_ends) <= 2:
        focus_col = "start"
    elif len(uniq_ends) > len(uniq_starts) and len(uniq_starts) <= 2:
        focus_col = "end"
    else:
        all_pool = items_data + archive_items
        all_starts = {x["start"] for x in all_pool if x.get("start")}
        all_ends = {x["end"] for x in all_pool if x.get("end")}
        if len(all_starts) > len(all_ends) and len(all_ends) <= 2:
            focus_col = "start"
        elif len(all_ends) > len(all_starts) and len(all_starts) <= 2:
            focus_col = "end"
        else:
            focus_col = "end"
            legs_cfg = cfg.get("legs") if isinstance(cfg.get("legs"), list) else []
            if legs_cfg and isinstance(legs_cfg[0], dict):
                o_toks = [t.strip().upper() for t in str(legs_cfg[0].get("origin") or "").split(",") if t.strip()]
                d_toks = [t.strip().upper() for t in str(legs_cfg[0].get("destination") or "").split(",") if t.strip()]
                o_is_wide = len(o_toks) > 2 or any(len(t) > 3 for t in o_toks)
                d_is_wide = len(d_toks) > 2 or any(len(t) > 3 for t in d_toks)
                if o_is_wide and not d_is_wide:
                    focus_col = "start"

    ap_names: dict[str, str] = {}
    ap_short: dict[str, str] = {}
    for code in sorted(used_iatas):
        meta = airports_db.get(code) if isinstance(airports_db, dict) else None
        en_city = str((meta or {}).get("city") or code)
        en_name = str((meta or {}).get("name") or en_city)
        if is_en:
            ap_names[code] = en_city if en_city else en_name
            ap_short[code] = en_city
        else:
            ap_names[code] = _ZH_AIRPORT_NAMES.get(code) or en_city
            ap_short[code] = _ZH_CITY_SHORT.get(code) or _ZH_AIRPORT_NAMES.get(code) or en_city

    carrier_names: dict[str, str] = {}
    for c_code in sorted(used_carriers):
        if is_en:
            if c_code in carriers_en:
                carrier_names[c_code] = carriers_en[c_code]
        else:
            if c_code in _ZH_AIRLINES:
                carrier_names[c_code] = _ZH_AIRLINES[c_code]
            elif c_code in carriers_en:
                carrier_names[c_code] = carriers_en[c_code]

    hist_rows = conn.execute(
        "SELECT beijing_time, lowest_cny, booking_checked_lowest_cny FROM run_summary WHERE task_key = ? ORDER BY run_utc ASC",
        (task_key,),
    ).fetchall()
    hist_pts: list[dict[str, Any]] = []
    for hr in hist_rows:
        lv = _to_disp(hr["lowest_cny"])
        if lv is not None:
            l3v = _to_disp(hr["booking_checked_lowest_cny"])
            hist_pts.append(
                {
                    "ts": str(hr["beijing_time"] or "")[:16],
                    "lowest": round(lv, 2),
                    "l3": round(l3v, 2) if l3v is not None else None,
                }
            )

    low_f = _to_disp(rs["lowest_cny"])
    bc_f = _to_disp(rs["booking_checked_lowest_cny"])
    d_rem = rs["days_remaining"]
    s_mode = normalize_search_mode(analytics.get("search_mode"))
    mode_lbl = (
        {"hybrid": "Hybrid (Rule B)", "browser_only": "Browser-Only (Rule A)", "dual_compare": "Dual-Compare (A+B)"}
        if is_en
        else {"hybrid": "混合模式（规则 B）", "browser_only": "纯浏览器（规则 A）", "dual_compare": "双模式对照（A+B）"}
    )[s_mode]

    trip_type_raw = str(cfg.get("trip_type") or ("ROUND_TRIP" if any(x["is_rt"] for x in main_items) else "ONE_WAY")).upper()
    trip_lbl = (
        {"ONE_WAY": "One-Way", "ROUND_TRIP": "Round-Trip", "OPEN_JAW": "Open-Jaw"}.get(trip_type_raw, "Round-Trip" if any(x["is_rt"] for x in main_items) else "One-Way")
        if is_en
        else {"ONE_WAY": "单程", "ROUND_TRIP": "往返", "OPEN_JAW": "开口程"}.get(trip_type_raw, "往返/开口程" if any(x["is_rt"] for x in main_items) else "单程")
    )
    cabin_raw = str(cfg.get("cabin") or "ECONOMY").upper()
    cabin_lbl = (
        {"ECONOMY": "Economy", "PREMIUM_ECONOMY": "Premium Economy", "BUSINESS": "Business", "FIRST": "First"}.get(cabin_raw, cabin_raw.title())
        if is_en
        else {"ECONOMY": "经济舱", "PREMIUM_ECONOMY": "超经舱", "BUSINESS": "商务舱", "FIRST": "头等舱"}.get(cabin_raw, "经济舱")
    )
    adults_n = int((cfg.get("passengers") or {}).get("adults") or cfg.get("adults") or 1) if isinstance(cfg.get("passengers"), dict) else int(cfg.get("adults") or 1)
    pax_lbl = (f"{adults_n} Adult" if adults_n == 1 else f"{adults_n} Adults") if is_en else f"{adults_n} 位成人"
    ccy_lbl = eff_ccy if is_en else ("人民币" if eff_ccy == "CNY" else eff_ccy)
    hero_pills: list[str] = [trip_lbl, cabin_lbl, pax_lbl, ccy_lbl, mode_lbl]
    bag_pref = str(cfg.get("baggage") or "").upper()
    if bag_pref in ("NONE", "CARRY_ON_ONLY"):
        hero_pills.append("Bare-Fare Priority" if is_en else "裸票最低优先")
    elif bag_pref:
        hero_pills.append("Checked Bag" if is_en else "含托运行李")
    pp_pill = _format_passport_pill(cfg, is_en=is_en)
    if pp_pill:
        hero_pills.append(pp_pill)
    excl_all: list[str] = []
    for k_ex in ("exclude_airports", "exclude_countries"):
        raw_ex = cfg.get(k_ex) or []
        if isinstance(raw_ex, list):
            for x in raw_ex:
                xs = str(x or "").strip().upper()
                if xs and xs not in excl_all and (not is_en or not _CJK_ANY_RE.search(xs)):
                    excl_all.append(xs)
    if excl_all:
        excl_s = ", ".join(excl_all[:4]) + (f" +{len(excl_all) - 4}" if len(excl_all) > 4 else "")
        hero_pills.append(f"Excl. {excl_s}" if is_en else f"已排除 {excl_s}")

    strip_items_html: list[str] = []
    about_extra_sections: list[str] = []

    if advice and advice.get("action") and advice["action"] != "INSUFFICIENT_DATA":
        act = str(advice["action"])
        conf = str(advice.get("confidence") or "")
        reason = str((advice.get("reason_en") if is_en else advice.get("reason_zh")) or "")
        cls_a = "st-good" if act == "BUY_NOW" else ("st-warn" if act == "BOOK_SOON" else "st-info")
        lbl_a = "Booking-Timing Advice" if is_en else "购票时机建议"
        about_extra_sections.append(f"<h3>{_esc(lbl_a)}</h3><p><b>{_esc(act)} ({_esc(conf)})</b> — {_esc(reason)}</p>")
        if conf.upper() != "LOW" or act in ("BUY_NOW", "BOOK_SOON"):
            strip_items_html.append(
                f'<div class="ctx-pill {cls_a}"><b>{_esc(lbl_a)}: {_esc(act)} · {_esc(conf)}</b><span>{_esc(reason)}</span></div>'
            )

    flex_tip = analytics.get("flex_date_savings") if isinstance(analytics.get("flex_date_savings"), dict) else None
    if flex_tip:
        ftxt = localize_cny_text_to_currency(str((flex_tip.get("tip_en") if is_en else flex_tip.get("tip_zh")) or ""), eff_ccy, fx_map)
        if ftxt:
            flbl = "Flex-Date Savings" if is_en else "错峰省钱提示"
            strip_items_html.append(f'<div class="ctx-pill st-info"><b>{_esc(flbl)}</b><span>{_esc(ftxt)}</span></div>')
            about_extra_sections.append(f"<h3>{_esc(flbl)}</h3><p>{_esc(ftxt)}</p>")

    mc_data = analytics.get("mode_comparison") if isinstance(analytics.get("mode_comparison"), dict) else None
    if mc_data:
        mc_parts: list[str] = []
        for k_cny, lbl_e, lbl_z in (
            ("rule_a_lowest_cny", "Rule A (Browser-Only)", "规则 A（纯浏览器）"),
            ("rule_b_lowest_cny", "Rule B (Hybrid)", "规则 B（混合）"),
            ("rule_b_l3_lowest_cny", "L3 Checkout Verified", "双段 L3 实核"),
        ):
            v_disp = _to_disp(mc_data.get(k_cny))
            if v_disp is not None:
                mc_parts.append(f"{lbl_e if is_en else lbl_z}: {_fmt_price(v_disp)}")
        if mc_data.get("rule_a_hubs") is not None and mc_data.get("rule_b_hubs") is not None:
            mc_parts.append(
                f"Hubs: A {mc_data['rule_a_hubs']} vs B {mc_data['rule_b_hubs']}"
                if is_en
                else f"覆盖枢纽：A {mc_data['rule_a_hubs']} 城 vs B {mc_data['rule_b_hubs']} 城"
            )
        if mc_data.get("dual_verified_top5"):
            mc_parts.append(
                f"TOP5 Dual-Source: {mc_data['dual_verified_top5']}"
                if is_en
                else f"TOP5 双源认证：{mc_data['dual_verified_top5']}"
            )
        if mc_data.get("phantom_busted_count"):
            mc_parts.append(
                f"Phantom Fares Busted: {mc_data['phantom_busted_count']}"
                if is_en
                else f"L3 击穿幽灵价：{mc_data['phantom_busted_count']} 条"
            )
        verdict_raw = str((mc_data.get("verdict_en") if is_en else mc_data.get("verdict_zh")) or "").strip()
        if verdict_raw:
            mc_parts.append(localize_cny_text_to_currency(verdict_raw, eff_ccy, fx_map))
        if mc_parts:
            mc_badge = "Mode A vs Mode B Cross-Check" if is_en else "规则 A vs 规则 B 双模式交叉验真对照"
            mc_txt = " · ".join(mc_parts)
            strip_items_html.append(f'<div class="ctx-pill st-warn"><b>{_esc(mc_badge)}</b><span>{_esc(mc_txt)}</span></div>')
            about_extra_sections.append(f"<h3>{_esc(mc_badge)}</h3><p>{_esc(mc_txt)}</p>")

    gw_sum_h = analytics.get("nearby_gateway_summary") if isinstance(analytics.get("nearby_gateway_summary"), list) else []
    if gw_sum_h:
        gw_items_h: list[str] = []
        arr_h = "->" if is_en else "→"
        for g in gw_sum_h[:8]:
            if not isinstance(g, dict):
                continue
            gc = str(g.get("gateway") or "").strip().upper()
            if not gc:
                continue
            comb_h = _to_disp(g.get("combined_flight_est_cny"))
            lh = g.get("long_haul_best") if isinstance(g.get("long_haul_best"), dict) else None
            fd = g.get("feeder_best") if isinstance(g.get("feeder_best"), dict) else None
            if comb_h is not None:
                g_dir = str(g.get("direction") or "").strip().upper()
                is_origin_gw = (g_dir == "ORIGIN") or (
                    not g_dir
                    and bool(lh and str(lh.get("origin") or "").strip().upper() == gc and str(lh.get("dest") or "").strip().upper() not in ("", gc))
                )
                lh_b = ""
                if lh and _to_disp(lh.get("approx_cny")) is not None:
                    lh_o = str(lh.get("origin") or (gc if is_origin_gw else "")).strip().upper()
                    lh_d = str(lh.get("dest") or ("" if is_origin_gw else gc)).strip().upper()
                    lh_rt = f"{lh_o}{arr_h}{lh_d}" if (lh_o and lh_d) else gc
                    lh_b = f"{lh_rt} {_fmt_price(_to_disp(lh.get('approx_cny')))}"
                fd_b = ""
                if fd and _to_disp(fd.get("approx_cny")) is not None:
                    fd_o = str(fd.get("origin") or ("" if is_origin_gw else gc)).strip().upper()
                    fd_d = str(fd.get("dest") or (gc if is_origin_gw else "")).strip().upper()
                    fd_rt = f"{fd_o}{arr_h}{fd_d}" if (fd_o and fd_d) else gc
                    fd_m = (" [HSR]" if is_en else " [高铁]") if str(fd.get("mode") or "").strip().upper() == "HSR" else ""
                    fd_b = f"{fd_rt}{fd_m} {_fmt_price(_to_disp(fd.get('approx_cny')))}"
                db = [b for b in ((fd_b, lh_b) if is_origin_gw else (lh_b, fd_b)) if b]
                det = f" ({' + '.join(db)})" if db else ""
                unver = (
                    (" [unverified connection timing]" if is_en else " [⚠独立最低·需核对衔接时间]")
                    if g.get("connection_feasible") is False
                    else ""
                )
                gw_items_h.append(f"{gc} {_fmt_price(comb_h)}{det}{unver}")
            elif lh and _to_disp(lh.get("approx_cny")) is not None:
                gw_items_h.append(f"{gc} {_fmt_price(_to_disp(lh.get('approx_cny')))}")
        if gw_items_h:
            gw_badge = "Nearby Gateways Ref" if is_en else "周边洲际门户参考"
            gw_txt = (" | " if is_en else "｜").join(gw_items_h)
            strip_items_html.append(f'<div class="ctx-pill st-info"><b>{_esc(gw_badge)}</b><span>{_esc(gw_txt)}</span></div>')
            about_extra_sections.append(f"<h3>{_esc(gw_badge)}</h3><p>{_esc(gw_txt)}</p>")

    ctx_strip_html = '<div class="ctx-strip">' + "".join(strip_items_html) + "</div>" if strip_items_html else ""

    boards_present: list[tuple[str, str]] = [("main", main_board_lbl)]
    if any(x["board"] == "zero_transit" for x in items_data):
        boards_present.append(("zero_transit", "Zero Transit-Visa TOP5" if is_en else "零待核过境签 TOP5"))
    if any(x["board"] == "checked_bag" for x in items_data):
        boards_present.append(("checked_bag", "Checked-Bag TOP5" if is_en else "含托运行李 TOP5"))
    if any(x["board"] == "city_best" for x in items_data):
        boards_present.append(("city_best", "Best by Airport TOP10" if is_en else "分机场最优 TOP10"))
    if archive_items:
        boards_present.append(("archive", f"All Searched ({len(archive_items)})" if is_en else f"全部检索 ({len(archive_items)})"))
    elif len(boards_present) > 1:
        boards_present.append(("all", "All Boards" if is_en else "全部榜单"))
    if held_items:
        boards_present.append(("held", f"Held ({len(held_items)})" if is_en else f"已拦截 ({len(held_items)})"))

    tabs_static_html = "".join(
        f'<button data-go="board" data-board="{_esc(bk)}" aria-pressed="{"true" if idx_b == 0 else "false"}">{_esc(bl)}</button>'
        for idx_b, (bk, bl) in enumerate(boards_present)
    )

    rl_left, rl_right, rl_is_rt = _parse_route_endpoints(route_label)
    if rl_right:
        arrow_key = "swap" if rl_is_rt else "arrow"
        hero_h1_html = f'{_esc(rl_left)}<i data-i="{arrow_key}"></i>{_esc(rl_right)}'
    else:
        hero_h1_html = _esc(route_label)

    if cutoff_info:
        deadline_lbl = cutoff_info["label"]
        deadline_val = cutoff_info["value"]
        deadline_sub = cutoff_info["sub"]
    else:
        deadline_lbl = (
            f"Lowest ({eff_ccy})" + (f" · {d_rem}d left" if d_rem is not None else "")
            if is_en
            else f"本轮最低（{eff_ccy}）" + (f" · 距出发 {d_rem} 天" if d_rem is not None else "")
        )
        deadline_val = _fmt_price(low_f)
        deadline_sub = (
            (f"L3 Verified {_fmt_price(bc_f)}" if bc_f is not None else f"Est. +Bag {_fmt_price(kpi_est_bag_low)}")
            if is_en
            else (f"L3 实核 {_fmt_price(bc_f)}" if bc_f is not None else f"含托估 {_fmt_price(kpi_est_bag_low)}")
        )

    ver_panel_html = _build_ver_panel_html(
        browser_verification_plan, is_en=is_en, to_disp=_to_disp, fmt_money=_fmt_price
    )
    ver_btn_html = (
        f'<button class="stamp" data-go="verlinks" aria-label="{_esc("Open browser cross-check direct links" if is_en else "打开浏览器双源待核直链面板")}">'
        f'<i data-i="open"></i><span>{_esc("Verify Links" if is_en else "核价直链")}</span></button><span class="divider"></span>'
        if ver_panel_html
        else ""
    )
    trend_btn_html = (
        f'<button class="stamp" data-go="trend" aria-label="{_esc("View price history trend" if is_en else "查看历史最低价走势图")}">'
        f'<i data-i="trend"></i><span>{_esc("Trend" if is_en else "价格走势")}</span></button><span class="divider"></span>'
        if len(hist_pts) >= 2
        else ""
    )

    snap_date_short = str(rs["beijing_time"] or ts_bj.strftime("%Y-%m-%d %H:%M"))[:16]
    snap_date_day = snap_date_short[:10]
    page_title = f"Flight Monitor · {route_label}" if is_en else f"机票比价交互看板 · {route_label}"

    i18n = (
        {
            "lang": "en",
            "sym": disp_sym,
            "ccy": eff_ccy,
            "focusCol": focus_col,
            "colCity": "Origin" if focus_col == "start" else "Destination",
            "colTime": "Departure / Arrival (Local)",
            "colStops": "Stops & Status",
            "colPrice": "Total Price" if any(x["is_rt"] for x in main_items) else "One-Way Price",
            "estBagCol": "Est. +20kg Bag",
            "allDates": "All Dates",
            "noMatchDate": "No match",
            "dealsSuffix": " deals",
            "dealSingle": " deal",
            "nonstop": "Direct",
            "stop1": "1 stop",
            "stopsN": " stops",
            "totalLbl": "Total ",
            "flyLbl": "Flight ",
            "waitLbl": "Layover ",
            "estBagShort": "Est.+Bag ",
            "bareShort": "Ticket ",
            "sellersSuffix": " sellers",
            "multiSellerHdr": "Same-Flight Multi-Seller Quotes",
            "bestTag": "Lowest",
            "l3Ok": "L3 Verified",
            "visaOk": "No Visa Alert",
            "visaWarn": "Visa / Transit Check",
            "selfWarn": "Self-Transfer",
            "crossWarn": "Airport Swap",
            "phantomWarn": "Phantom Outlier",
            "hcBadge": "Hidden-City",
            "hcWarn": "Hidden-City · No Checked Bag",
            "heldPrefix": "Held: ",
            "pastCutoffPrefix": "Past Cutoff +",
            "discInfo": "Discovered · Check",
            "addCmp": "Compare",
            "inCmp": "Added",
            "addCmpBtn": "Add to Compare",
            "remCmpBtn": "Remove Compare",
            "seeCmpBtn": "View Compare",
            "removeLbl": "Remove",
            "jumpMeta": "Fare & Rules",
            "backTop": "Back to Flight",
            "rankFmt": "Rank #",
            "rankSuffix": "",
            "detailPrefix": "Details · ",
            "tightPrefix": "Tight Buffer ",
            "dateMonthUnit": "",
            "dateDayUnit": "",
            "detailEmpty": "Select an itinerary to inspect details",
            "emptyTitle": "No itineraries match the current filters",
            "emptyDesc": "Try switching dates, clearing filters, or viewing All Searched.",
            "emptyReset": "Reset Current Board",
            "loadMore": "Load more",
            "showingOf": "Showing",
            "snapFoot": f"Snapshot {snap_date_short} (UTC+8) · Verify live before booking",
            "filterLbl": "Filters",
            "sortOpts": [
                ["price", "Lowest Ticket Price"],
                ["est_bag", "Lowest Est. +20kg Bag"],
                ["total_min", "Shortest Total Time"],
                ["fly_min", "Shortest Flight Time"],
                ["stops", "Fewest Stops"],
                ["dep_local", "Earliest Departure"],
                ["arr_local", "Earliest Arrival"],
            ] + ([["buff_min", "Largest Cutoff Buffer"]] if cutoff_utc is not None else []),
            "noticeSearch": "Search & filters apply to the active board only.",
            "clearFilters": "Clear filters",
            "segHeading": "Flight Timeline",
            "segSub": "Airport Local Time",
            "legOut": "Outbound",
            "legRet": "Return",
            "legN": "Leg ",
            "arriveDest": "Arrive at destination",
            "sameAirport": "Same airport",
            "airportChange": "Airport swap",
            "layoverPre": "Layover ",
            "depWord": "Depart",
            "arrWord": "Arrive",
            "retShort": "Ret",
            "mTier": "Status",
            "mStruct": "Structure",
            "mBag": "Baggage",
            "mBagEst": "Est. +20kg",
            "mVisa": "Visa / Risk",
            "mDirect": "Airline Direct",
            "mBuffer": "Cutoff Buffer",
            "mHeld": "Held Reason",
            "moreSrc": "Ticket & Source Breakdown",
            "cmpTitle": "Side-by-Side Compare",
            "cmpEmptyTitle": "No itineraries selected",
            "cmpEmptyDesc": "Click the + button on any row to compare up to 3 itineraries side-by-side.",
            "cmpHint1": "Add 1–2 more itineraries to compare price, duration, baggage, and visa risks.",
            "cmpHintN": "Light green highlights the lowest price and shortest duration. All times are local.",
            "cmpFull": "Maximum 3 itineraries selected. Remove one to add another.",
            "cmpRows": {
                "route": "Itinerary", "price": "Ticket Price", "est_bag": "Est. w/ 20kg Bag",
                "dep": "Departure", "arr": "Arrival", "total": "Total Duration",
                "fly": "Flight Time", "stops": "Stops / Layover", "buff": "Cutoff Buffer",
                "flights": "Flights", "tier": "Verification", "seller": "Seller",
                "bag": "Baggage", "visa": "Visa / Risk",
            },
            "fMax": f"Max Price ({eff_ccy})",
            "fAny": "Any",
            "fStops": "Max Stops",
            "fStopsOpts": [["", "Any"], ["0", "Direct Only"], ["1", "Up to 1 Stop"], ["2", "Up to 2 Stops"]],
            "fSeller": "Seller / Source",
            "fAllSellers": "All Sellers",
            "fL3": "L3 Checkout Verified only",
            "fDirect": "Direct Airline only",
            "fZeroVisa": "Hide itineraries with visa/transit alerts",
            "fNoSelf": "Hide self-transfer / airport swap",
            "fBag": "Checked baggage included only",
            "fNoHc": "Hide Hidden-City / throwaway tickets",
            "fNote": "Filters apply only to the currently selected board tab.",
            "fShowPrefix": "Show ",
            "fShowSuffix": " results",
            "toastAdd": "Added to comparison",
            "toastRem": "Removed from comparison",
            "legLow": "Lowest",
            "legL3": "L3 Verified",
            "hrUnit": "h",
            "minUnit": "m",
            "tbd": "TBD",
            "noAlert": "No transit-visa alert",
        }
        if is_en
        else {
            "lang": "zh",
            "sym": disp_sym,
            "ccy": eff_ccy,
            "focusCol": focus_col,
            "colCity": "出发城市" if focus_col == "start" else "到达城市",
            "colTime": "起降时间 / 当地",
            "colStops": "中转与状态",
            "colPrice": "往返总价" if any(x["is_rt"] for x in main_items) else "单程价格",
            "estBagCol": "预估含托运",
            "allDates": "全部日期",
            "noMatchDate": "无匹配",
            "dealsSuffix": " 条",
            "dealSingle": " 条",
            "nonstop": "直飞",
            "stop1": "1 次",
            "stopsN": " 次中转",
            "totalLbl": "总计 ",
            "flyLbl": "飞行 ",
            "waitLbl": "中转 ",
            "estBagShort": "含托估 ",
            "bareShort": "裸票 ",
            "sellersSuffix": " 平台",
            "multiSellerHdr": "同航班多平台报价对比",
            "bestTag": "最低",
            "l3Ok": "L3 预订页实核",
            "visaOk": "无过境签提示",
            "visaWarn": "过境/签证待核",
            "selfWarn": "自转/分票",
            "crossWarn": "跨机场换乘",
            "phantomWarn": "疑似幽灵缓存价",
            "hcBadge": "甩尾禁托运",
            "hcWarn": "甩尾弃程票·严禁托运",
            "heldPrefix": "已拦截：",
            "pastCutoffPrefix": "超截止 ",
            "discInfo": "初筛报价·待核",
            "addCmp": "对比",
            "inCmp": "已选",
            "addCmpBtn": "加入对比",
            "remCmpBtn": "移出对比",
            "seeCmpBtn": "查看对比",
            "removeLbl": "移除",
            "jumpMeta": "票务信息",
            "backTop": "回到航程",
            "rankFmt": "第 ",
            "rankSuffix": " 名",
            "detailPrefix": "行程详情 · ",
            "tightPrefix": "仅余",
            "dateMonthUnit": "月",
            "dateDayUnit": "日",
            "detailEmpty": "请选择一条行程查看详情",
            "emptyTitle": "当前条件无匹配行程",
            "emptyDesc": "可切换出发日期、清空筛选条件，或切换到「全部检索」扩大范围。",
            "emptyReset": "重置当前榜单",
            "loadMore": "加载更多",
            "showingOf": "已显示",
            "snapFoot": f"{snap_date_short} 北京时间快照 · 下单前请核对实时结算页",
            "filterLbl": "筛选",
            "sortOpts": [
                ["price", "价格从低到高"],
                ["est_bag", "预估含托运最低"],
                ["total_min", "总耗时最短"],
                ["fly_min", "飞行时间最短"],
                ["stops", "中转最少"],
                ["dep_local", "最早起飞"],
                ["arr_local", "最早抵达"],
            ] + ([["buff_min", "抵达余量最多"]] if cutoff_utc is not None else []),
            "noticeSearch": "搜索及筛选仅作用于当前榜单。",
            "clearFilters": "清除筛选",
            "segHeading": "航程节点",
            "segSub": "机场当地时间",
            "legOut": "去程",
            "legRet": "返程",
            "legN": "航段 ",
            "arriveDest": "抵达目的地",
            "sameAirport": "同机场",
            "airportChange": "换机场",
            "layoverPre": "中转 ",
            "depWord": "出发",
            "arrWord": "抵达",
            "retShort": "返",
            "mTier": "核验等级",
            "mStruct": "票制结构",
            "mBag": "行李额度",
            "mBagEst": "托运估算",
            "mVisa": "签证/风控",
            "mDirect": "官网参考",
            "mBuffer": "抵达余量",
            "mHeld": "拦截原因",
            "moreSrc": "分票与核价来源详情",
            "cmpTitle": "行程对比",
            "cmpEmptyTitle": "还没选择行程",
            "cmpEmptyDesc": "点击航班右侧的「+」按钮，可并排对比最多 3 条行程。",
            "cmpHint1": "再添加 1–2 条行程，即可并排比较价格、耗时、行李与签证风险。",
            "cmpHintN": "浅绿色标出更低的价格与更短的耗时，时间均为当地时刻。",
            "cmpFull": "已选满 3 条行程，移出一条后可继续添加。",
            "cmpRows": {
                "route": "行程", "price": "票面总价", "est_bag": "预估含 20kg 托运",
                "dep": "出发", "arr": "抵达", "total": "总耗时",
                "fly": "飞行时长", "stops": "中转与等待", "buff": "抵达余量",
                "flights": "航班号", "tier": "核验等级", "seller": "出票渠道",
                "bag": "行李说明", "visa": "签证与风险",
            },
            "fMax": f"最高票价（{eff_ccy}）",
            "fAny": "不限",
            "fStops": "中转次数",
            "fStopsOpts": [["", "不限"], ["0", "只看直飞"], ["1", "至多 1 次"], ["2", "至多 2 次"]],
            "fSeller": "报价渠道",
            "fAllSellers": "全部渠道",
            "fL3": "仅看 L3 预订页实核方案",
            "fDirect": "仅看航司官网直出",
            "fZeroVisa": "隐藏含过境签/入境签提醒的行程",
            "fNoSelf": "隐藏自转、分票或跨机场换乘",
            "fBag": "仅看已含免费托运行李",
            "fNoHc": "隐藏甩尾/弃程票（严禁托运行李）",
            "fNote": "筛选仅作用于当前所选榜单；切换到「全部检索」可覆盖本轮完整底表。",
            "fShowPrefix": "查看 ",
            "fShowSuffix": " 条结果",
            "toastAdd": "已加入对比",
            "toastRem": "已移出对比",
            "legLow": "最低价",
            "legL3": "L3 实核",
            "hrUnit": "小时",
            "minUnit": "分",
            "tbd": "待核",
            "noAlert": "无过境签提示",
        }
    )

    about_modal_body = (
        (
            f"<h3>Offline Snapshot &amp; Read-Only Guarantee</h3>"
            f"<p>Snapshot captured at <b>{_esc(rs['beijing_time'])} (UTC+8)</b> via <b>{_esc(mode_lbl)}</b>. "
            f"Display currency: <b>{_esc(eff_ccy)}</b> (lowest found: <b>{_esc(_fmt_price(low_f))}</b>"
            + (f", L3 checkout verified: <b>{_esc(_fmt_price(bc_f))}</b>" if bc_f is not None else "")
            + "). Flight Monitor is strictly read-only — it never books tickets, collects passport numbers, or handles payment details. External links only open when you click them.</p>"
            f"<h3>How Boards &amp; Multi-Seller Grouping Work</h3>"
            f"<p><b>{_esc(main_board_lbl)}</b> ranks eligible itineraries strictly by ticket total. "
            f"<b>Zero Transit-Visa TOP5</b> filters out itineraries with transit-visa alerts; <b>Checked-Bag TOP5</b> highlights fares with included checked luggage; "
            f"<b>Best by Airport TOP10</b> surfaces the single cheapest itinerary per hub; <b>All Searched</b> preserves the complete raw search archive; "
            f"and <b>Held</b> retains constrained/past-cutoff candidates for zero-omission audit. Same-flight quotes across multiple platforms are grouped inside the right inspector.</p>"
            f"<p><b>BOOKING_CHECKED</b> means verified on a live pre-payment checkout page with screenshot evidence; "
            f"<b>DISCOVERED</b> indicates fast-sweep or list-page pricing that should be confirmed on the seller's live checkout page.</p>"
            + "".join(about_extra_sections)
        )
        if is_en
        else (
            f"<h3>离线快照与只读安全说明</h3>"
            f"<p>本页快照采集于北京时间 <b>{_esc(rs['beijing_time'])}</b>，查票模式：<b>{_esc(mode_lbl)}</b>，"
            f"展示币种：<b>{_esc(eff_ccy)}</b>（本轮最低 <b>{_esc(_fmt_price(low_f))}</b>"
            + (f"，L3 预订页实核最低 <b>{_esc(_fmt_price(bc_f))}</b>" if bc_f is not None else "")
            + "）。本页为纯离线只读报告，绝不自动联网、绝不下单付款、不采集证件号；仅在你主动点击预订链接时才跳转至对应航司或平台。</p>"
            f"<h3>榜单、多平台归并与核验等级说明</h3>"
            f"<p><b>{_esc(main_board_lbl)}</b> 严格按票面总价从低到高排序；<b>零待核过境签 TOP5</b> 聚焦免过境签提醒方案；"
            f"<b>含托运行李 TOP5</b> 汇总自带免费托运额度的低价票；<b>分机场最优 TOP10</b> 按不同枢纽各取最优一席；"
            f"<b>全部检索</b> 完整保留本轮全量检索底表；<b>已拦截</b> 保留因超截止等条件未入主榜的方案供零遗漏复核。同一物理航班若有多平台报价，右侧详情自动归并展示对比。</p>"
            f"<p><b>BOOKING_CHECKED（L3 实核）</b>表示已进入实时预订页（付款前）核实含税总价与行李并截图留证；"
            f"<b>DISCOVERED</b> 为海选/列表初筛价，下单前请务必以航司或平台实时结算页为准。</p>"
            + "".join(about_extra_sections)
        )
    )

    def _safe_js_json(obj: Any) -> str:
        return (
            json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    payload = {
        "routeLabel": route_label,
        "names": ap_names,
        "short": ap_short,
        "companies": carrier_names,
        "boards": [bk for bk, _ in boards_present],
        "items": items_data,
        "archive": archive_items,
        "hist": hist_pts,
        "i18n": i18n,
    }
    safe_payload_json = _safe_js_json(payload)

    search_ph = (
        "Search city, airport, flight no, airline, or seller"
        if is_en
        else "搜索城市、机场、航班号、航司或平台"
    )
    snap_lbl = "Offline Snapshot" if is_en else "离线快照"
    detail_title = "Itinerary Details" if is_en else "行程详情"
    filter_title = "Filter Itineraries" if is_en else "筛选行程"
    clear_cond_lbl = "Clear" if is_en else "清空条件"
    show_res_lbl = "Show Results" if is_en else "查看结果"
    cmp_title = "Side-by-Side Compare" if is_en else "行程对比"
    clear_cmp_lbl = "Clear Compare" if is_en else "清空对比"
    keep_pick_lbl = "Continue Browsing" if is_en else "继续选航班"
    about_title = "Pricing, Sources & Notes" if is_en else "报价与筛选说明"
    trend_title = f"Price History Trend ({eff_ccy})" if is_en else f"历史最低价走势图（{eff_ccy}）"
    verlinks_title = "Browser Cross-Check Direct Links" if is_en else "浏览器双源待核直链"
    foot_note_btn = "Pricing & Notes" if is_en else "报价与筛选说明"
    close_lbl = "Close" if is_en else "关闭"

    html_doc = f"""<!doctype html>
<html lang="{'en' if is_en else 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="generator" content="flight-monitor-workbench-v1.1">
<meta name="fm-route-id" content="{route_owner_id}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; object-src 'none'; form-action 'none'; connect-src 'none'">
<title>{_esc(page_title)}</title>
<style>
:root{{--ink:#10192d;--muted:#506174;--line:#d4dde5;--sub:#edf2f6;--accent:#008975;--teal:#006859;--mint:#e9f9f6;--amber:#a45709;--danger:#bb3f2f;--side:clamp(16px,1.65vw,34px);--gap:clamp(12px,1.15vw,22px);--cell:clamp(13px,1.2vw,22px);--soft:#f7fafc;--type:14px}}
*{{box-sizing:border-box}}
body{{font:var(--type)/1.45 "Segoe UI","PingFang SC","Microsoft YaHei UI","Microsoft YaHei","Noto Sans CJK SC",system-ui,sans-serif;font-variant-numeric:tabular-nums;color:var(--ink);background:#f9fbfc;margin:0;overflow-x:hidden;-webkit-font-smoothing:antialiased}}
button,input,select{{font:inherit;color:inherit;line-height:1.4}}button,input,select,a{{-webkit-tap-highlight-color:transparent}}
button,select{{cursor:pointer}}button{{background:none;border:none;white-space:nowrap;padding:0}}
button:disabled{{opacity:.5;cursor:default}}a{{color:var(--teal);font-weight:600;text-decoration:none}}button:hover:not(:disabled),a:hover{{color:var(--teal)}}a:hover{{text-decoration:underline}}
:focus-visible{{outline:3px solid #00a18a;outline-offset:2px}}button:focus-visible{{outline-offset:-3px}}input:focus{{outline:none}}
svg{{display:inline-block;flex-shrink:0;vertical-align:middle;width:1.24em;height:1.24em}}
svg.ic{{stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}}
strong,b,h1,h2,h3,h4{{font-weight:700}}p,h1,h2,h3,h4,ol,dl,dd{{margin:0}}h2{{font-size:20px}}h3{{font-size:16px}}
.flex,.btn,.brand,.route,.hd,.date,.sort,.search,.rowact,.meterkey,.cabin,.brandtools,.src{{display:flex;align-items:center}}
.btn{{gap:8px;justify-content:center;padding:0 14px;height:40px;border-radius:7px;border:1px solid #bbc8d4;font-weight:550;background:#fff;transition:background .16s,border-color .16s}}
.btn:hover:not(:disabled){{background:#eefaf7;border-color:var(--accent)}}
.btn.outline{{color:var(--teal);border-color:var(--teal);background:#fff}}.btn.outline:hover,.btn.active{{background:var(--mint);color:var(--teal);border-color:var(--accent)}}
.btn.dark,.btn.dark:hover:not(:disabled){{color:#fff;background:var(--teal);border-color:var(--teal)}}.btn.dark:hover:not(:disabled){{background:#005448}}
.wrap{{max-width:1760px;margin:0 auto;padding-inline:var(--side)}}
.top{{background:#fff;border-bottom:1px solid var(--line)}}.top>.wrap{{height:56px;display:flex;align-items:center;justify-content:space-between;gap:12px}}
.brand{{font-weight:750;letter-spacing:-.6px;font-size:22px;gap:10px}}.brand svg{{color:var(--accent);width:31px;height:31px}}
.brandtools{{gap:14px}}.stamp{{font-size:14px;display:flex;gap:7px;align-items:center;color:var(--muted)}}.stamp svg{{width:18px;height:18px}}.stamp time{{font-size:13px}}.divider{{height:20px;border-left:1px solid var(--line)}}
#vsBtn{{height:36px;font-size:14px;color:var(--ink);gap:7px;min-width:112px}}#vsBtn svg{{color:var(--teal)}}
.hero{{display:flex;justify-content:space-between;align-items:center;padding:16px 4px 14px;gap:14px}}
.route{{gap:18px}}h1{{font-size:clamp(28px,2.55vw,42px);display:flex;gap:14px;align-items:center;line-height:1.18;letter-spacing:-.8px}}h1 svg{{width:1.02em;height:1.02em;color:var(--accent);stroke-width:2.5!important}}
.cabin{{margin-top:7px;color:var(--muted);gap:0;line-height:1;font-size:13.5px;flex-wrap:wrap;row-gap:6px}}
.cabin span{{padding:0 12px;border-left:1px solid #bcc9d2}}.cabin span:first-child{{padding-left:0;border:0}}.cabin span:last-child{{padding-right:0}}
.deadline{{display:flex;align-items:center;gap:14px;border-left:1px solid #bfccd6;padding:0 4px 0 clamp(20px,2.2vw,42px);flex:none}}
.deadline .ic{{width:40px;height:40px;stroke-width:1.55;color:#314354}}.deadline .dim{{font-weight:500;font-size:14px}}.deadline b{{font-size:clamp(22px,1.9vw,32px);line-height:1.22;letter-spacing:.2px}}.deadline small{{font-size:13px;margin-left:10px;color:#405063}}.dim{{color:var(--muted)}}
.ctx-strip{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}}
.ctx-pill{{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:6px 12px;border-radius:8px;font-size:12.5px;line-height:1.4;border:1px solid transparent;flex:1 1 280px;min-width:0;max-width:100%;overflow-wrap:anywhere}}
.ctx-pill b{{font-weight:700}}
.st-good{{background:#e9f9f6;border-color:#b2e6dc;color:#005a4d}}
.st-warn{{background:#fff7e6;border-color:#f3d59c;color:#824709}}
.st-info{{background:#f0f6fa;border-color:#cfe0ec;color:#1e425e}}
#dates{{display:grid;grid-template-columns:repeat(var(--dc,4),minmax(0,1fr));border-radius:9px;border:1px solid #bdcbd5;background:#fff;margin-bottom:var(--gap);overflow-x:auto;scrollbar-width:none}}
#dates::-webkit-scrollbar{{display:none}}
#dates.dates-wide{{grid-auto-flow:column;grid-template-columns:none;grid-auto-columns:minmax(106px,1fr)}}
#dates:empty{{display:none}}
.date{{position:relative;justify-content:center;flex-direction:column;gap:3px;color:#233248;padding:10px 4px;min-height:70px;border-left:1px solid #c5d1db}}
.date:first-child{{border:none;border-radius:8px 0 0 8px}}.date:last-child{{border-radius:0 8px 8px 0}}
.date strong{{font-size:17px;line-height:1.35}}.date:hover{{background:#f1fbf9}}.date[aria-pressed=true]{{background:#dbf5f2;color:#005f54;box-shadow:0 0 0 2px var(--accent);border-color:transparent;z-index:1}}
.date small{{font-size:13px;line-height:1.35;color:var(--muted)}}.date small span{{margin-left:10px;padding-left:10px;border-left:1px solid #c1ced5}}
.date small b{{font-weight:650;color:#26394b}}.date[aria-pressed=true] small,.date[aria-pressed=true] small b{{color:var(--teal)}}
main.wrap{{display:flex;flex-direction:column}}
.deck{{display:grid;grid-template-columns:minmax(0,1.53fr) minmax(0,1fr);gap:var(--gap);min-height:0;flex:1}}
.panel{{min-width:0;border:1px solid #cbd6df;border-radius:11px;background:#fff;box-shadow:0 2px 5px #132c3e05;overflow:hidden}}
.listbox,.inspector,.ticket{{display:flex;flex-direction:column;min-height:0}}
.tabs{{display:flex;gap:clamp(14px,2.1vw,38px);margin:0 var(--cell);border-bottom:1px solid #c9d3dd;height:52px;flex:none;overflow-x:auto;scrollbar-width:none}}
.tabs::-webkit-scrollbar{{display:none}}
.tabs button{{font-size:clamp(14px,1.1vw,17.5px);font-weight:500;position:relative;color:#445065;padding:0 6px;flex:none}}
.tabs button[aria-pressed=true]{{color:var(--teal);font-weight:700}}.tabs button[aria-pressed=true]::after{{content:'';position:absolute;left:0;right:0;bottom:0;height:3.5px;border-radius:3px;background:var(--accent)}}
.toolbar{{display:flex;align-items:stretch;gap:10px;padding:14px var(--cell)}}
.search,.sort,.field input,.field select{{border:1px solid #c1ced9;border-radius:7px;background:#fff;height:41px}}
.search{{flex:1;min-width:80px;gap:9px;padding:0 11px;color:#617082}}
.search:focus-within,.sort:focus-within,.field input:focus{{border-color:var(--accent);box-shadow:0 0 0 2px #00957b21}}.search input{{border:none;color:var(--ink);width:100%;min-width:0;background:transparent;height:100%;padding:0}}
.search input::placeholder{{color:#667689}}.search svg{{width:18px;height:18px}}
.sort{{position:relative;flex:none}}.sort select{{appearance:none;border:none;border-radius:7px;height:100%;padding:0 32px 0 11px;font-weight:550;color:#233248;background:transparent}}
.sort .ic{{position:absolute;pointer-events:none;right:9px;width:16px}}
#filters{{height:auto;gap:7px;min-width:92px}}#filters svg:last-child{{width:14px}}
#notice{{margin:0 var(--cell) 8px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:13px;color:#4a6171}}
#notice:empty{{display:none}}.link{{color:var(--teal);font-weight:650}}.link:hover{{text-decoration:underline}}
.cols,.rowline{{display:grid;grid-template-columns:7% 14.5% 33.5% 21.5% 17% 6.5%;align-items:center}}
.cols{{background:#edf2f6;border-radius:6px;margin:0 6px 5px;color:#34435a;font-size:14px;min-height:40px;font-weight:550;flex:none}}
.cols span:first-child,.rank{{text-align:center}}.cols span:nth-child(3){{text-align:center}}.cols span:nth-child(4){{padding-left:8px}}.cols span:nth-child(5){{text-align:right;padding-right:9px}}
#rows,.detailbody,.modalcontent{{scrollbar-width:thin;scrollbar-color:#bfccd3 transparent}}
#rows{{overflow:auto;overscroll-behavior:contain;margin:0 5px;min-height:0;scroll-padding-top:2px;flex:1}}
.rowline{{position:relative;min-height:98px;isolation:isolate;border-bottom:1px solid #dce4ea;font-size:14px;line-height:1.4;padding:12px 0}}
.rowline.selected,.rowline:has(.hit:hover){{background:#f4fbfa}}.rowline.selected{{background:#e2f7f4;border-color:#c8e6e2;border-radius:4px}}
.rowline.selected::before{{content:"";background:var(--accent);width:4px;border-radius:3px;position:absolute;top:2px;bottom:2px;left:0}}
.rowline .hit{{position:absolute;inset:0;z-index:1;width:100%;border-radius:4px;white-space:normal}}
.rank{{font-size:18px;color:var(--teal);font-weight:700}}
.place{{min-width:0;display:flex;gap:4px;flex-direction:column;padding:0 4px 0 0}}.place b{{font-size:clamp(15px,1.22vw,20px);line-height:1.25;overflow-wrap:anywhere}}
.place small,.fare small,.clock small,.via small,.foot,.note{{color:var(--muted);font-size:13px}}
.tripline{{display:grid;grid-template-columns:max-content 1fr max-content;align-items:center;gap:6px;text-align:center;padding-right:10px}}
.clock{{display:flex;flex-direction:column;gap:4px}}.clock strong{{position:relative;font-size:clamp(18px,1.5vw,24px);line-height:1.18;letter-spacing:-.4px;white-space:nowrap}}
.clock small{{font-size:12.5px;white-space:nowrap}}.clock sup{{position:absolute;top:0;left:calc(100% + 1px);font-size:11px;letter-spacing:0;color:#455467}}
.clock+.shaft+.clock{{margin-right:10px}}.shaft{{height:2px;background:#819c9c;position:relative;display:flex;justify-content:space-evenly;align-items:center;gap:1px;margin-bottom:20px;min-width:44px}}
.shaft i{{height:8px;width:8px;border:2px solid var(--accent);border-radius:50%;background:#fff;flex:none}}
.shaft span{{position:absolute;bottom:6px;font-size:12px;color:#3b545a;line-height:1.25;font-weight:550;white-space:nowrap}}
.shaft svg{{width:18px;height:18px;color:var(--teal);background:#fff;flex:none}}
.retbadge{{grid-column:1/-1;font-size:12px;color:#42576b;background:#f1f6f9;border-radius:5px;padding:2px 7px;margin-top:4px;justify-self:center;white-space:nowrap}}
.via,.fare{{display:flex;flex-direction:column;gap:3px;min-width:0}}
.via{{padding-left:8px}}.via>strong{{font-weight:600;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.via small{{font-size:12.5px}}
.flag{{display:inline-flex;align-items:center;gap:4px;font-weight:600;line-height:1.35;font-size:12.5px;color:var(--muted)}}
.flag .ic{{height:15px;width:15px;stroke-width:2}}.good{{color:#007563!important}}.warn{{color:var(--amber)!important}}.red{{color:var(--danger)!important}}
.flagwrap{{display:flex;flex-wrap:wrap;align-items:center;gap:3px 6px}}
.hc-badge{{display:inline-flex;align-items:center;gap:3px;padding:1px 7px;border-radius:5px;background:#fdeceb;border:1px solid #f5b8b2;color:#b42318;font-size:11.5px;font-weight:700;width:fit-content}}
.multi-pill{{display:inline-flex;align-items:center;padding:1px 6px;border-radius:5px;background:#e8f4f8;border:1px solid #b9dce8;color:#0f5872;font-size:11px;font-weight:650;margin-left:4px;vertical-align:middle}}
.fare{{text-align:right;padding-right:8px;overflow-wrap:anywhere}}.fare strong{{white-space:nowrap;font-weight:700;font-size:clamp(19px,1.48vw,24px);line-height:1.18;letter-spacing:-.45px}}.fare small{{font-size:12.5px}}.fare .hc-badge{{align-self:flex-end}}
.rowact{{justify-content:center;position:relative;z-index:2}}.plus{{height:31px;width:31px;display:grid;place-items:center;border-radius:7px;color:var(--teal);border:1.5px solid #268775}}.plus .ic{{width:19px;height:19px}}
.plus:hover{{background:#e1f6f1}}.plus.added,.plus.added:hover{{background:var(--teal);color:#fff}}
.foot{{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 var(--cell);padding:9px 0;font-size:12.5px;border-top:1px solid #e2eaf0}}
.foot button{{display:flex;gap:4px;align-items:center}}.tipempty{{text-align:center;padding:56px 15px;color:var(--muted)}}
.tipempty h3{{color:var(--ink);margin-bottom:8px}}.tipempty .btn{{margin:14px auto}}
.hd{{justify-content:space-between;gap:8px}}.inspector>.hd{{padding:13px var(--cell) 8px;flex:none}}
.pos{{font-size:13px;color:var(--muted);font-weight:500;display:flex;align-items:center;gap:10px}}.pos b{{font-size:16px;color:var(--teal)}}
#insBody{{display:flex;min-height:0;flex:1;flex-direction:column}}
.ticket{{flex:1;overflow:hidden}}.detailbody{{overflow:auto;padding:0 var(--cell) 10px;overscroll-behavior:contain;flex:1;min-height:0;scrollbar-gutter:stable}}
.pass{{background:#00645c;position:relative;overflow:hidden;border-radius:8px;height:clamp(86px,7vw,118px);isolation:isolate;color:#fff;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:0 5.2%}}
.pass .map{{position:absolute;inset:-20% 0 auto;width:100%;height:156%;opacity:.44;z-index:-1}}
.pass .arc{{position:absolute;top:16%;left:26%;width:48%;height:64%;z-index:-1}}
.port{{display:flex;flex-direction:column;align-items:flex-start;max-width:40%}}.port:last-child{{align-items:flex-end;text-align:right}}
.port b{{font-size:clamp(24px,2.1vw,38px);line-height:1.12;letter-spacing:.2px}}.port small{{margin-top:3px;font-size:15px;font-weight:600;line-height:1.15;text-shadow:0 1px 4px #00433e}}
.triptitle{{font-size:17px;line-height:1.42;margin:11px 0 4px;display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-weight:700}}.triptitle .ic{{color:var(--accent);stroke-width:2.5}}
.summary{{display:flex;flex-wrap:wrap;gap:4px 13px;font-size:13px;color:#405163;align-items:center}}.summary b{{font-weight:600;color:#203545}}
.bar{{display:flex;align-items:center;width:100%;height:24px;overflow:hidden;border-radius:6px;background:#ffdfa6;margin:11px 0 6px;font-weight:600;font-size:12px}}
.bar span{{height:100%;display:flex;align-items:center;justify-content:center;text-align:center;overflow:hidden;white-space:nowrap}}.airbar{{background:#008c7c;color:#fff}}.laybar{{color:#72400d;background:#ffe5b6}}
.meterkey{{gap:4px 16px;color:#405067;flex-wrap:wrap;font-size:13px}}.meterkey span{{display:flex;align-items:center;gap:7px}}.meterkey span:before{{content:'';width:11px;height:11px;border-radius:3px;background:#008c7c}}.meterkey span+span:before{{background:#ffdfa6}}
.subtopic{{margin:13px 0 8px;font-size:15px;font-weight:700;display:flex;align-items:center;justify-content:space-between;gap:6px}}.subtopic small{{font-weight:500;color:var(--muted);font-size:12px}}
.legsep{{margin:10px 0 8px;padding:4px 10px;border-radius:6px;background:#edf5f3;color:var(--teal);font-size:12.5px;font-weight:700;display:inline-flex;align-items:center;gap:6px}}
.timeline{{list-style:none;padding:0 0 0 8px}}.node{{position:relative;border-left:2px solid #4cb3a4;padding:0 0 12px 20px;display:grid;grid-template-columns:82px minmax(0,1fr);gap:6px}}
.node:last-child{{border-color:transparent;padding-bottom:2px}}.node.start:before{{content:"";position:absolute;background:#fff;top:0;left:-3px;height:9px;width:4px}}.node:after{{content:'';position:absolute;top:6px;left:-7px;width:8px;height:8px;background:#fff;border:2px solid var(--accent);border-radius:100%}}
.node:last-child:after{{background:var(--accent)}}.node b{{font-size:15.5px;display:block;line-height:1.35}}
.node small{{display:block;font-size:13px;color:#526075;margin-top:1px;line-height:1.4}}.node .airport{{font-size:15px}}.node .airport em{{font-size:13px;font-style:normal;color:#485970;font-weight:550}}
.waitnode{{border-left:2px dotted #4cb3a4;padding:0 0 10px 16px;margin-top:-4px;position:relative}}
.waitnode div{{display:flex;gap:6px;align-items:center;justify-content:center;background:#fff2da;color:#8b4908;border-radius:6px;padding:5px 10px;font-size:12.5px;font-weight:550;line-height:1.35}}
.waitnode div.short{{color:var(--danger);background:#fff0ec}}
.meta{{display:grid;grid-template-columns:80px 1fr;gap:7px 11px;align-items:start;border-top:1px solid var(--line);margin:11px 0 9px;padding-top:10px;font-size:13px}}
.meta dt{{border-radius:5px;background:var(--sub);padding:3px 6px;font-weight:600;text-align:center;color:#33465a}}.meta dd{{min-width:0;overflow-wrap:anywhere;padding-top:2px}}
.meta dt.attn{{background:#fff0d8;color:#925419}}.meta dt.oktag{{background:#e2f7f4;color:#006859}}.meta dt.errtag{{background:#fdeceb;color:#b42318}}
.offerlist{{border-top:1px solid var(--line);margin:10px 0 8px;padding-top:10px}}
.offerlist h4{{font-size:14px;color:var(--ink);margin-bottom:8px;display:flex;align-items:center;justify-content:space-between}}
.offeritem{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border:1px solid #dbe4ec;border-radius:8px;background:#fafcfd;margin-bottom:6px;font-size:12.5px}}
.offeritem.best{{background:#eefaf7;border-color:#a5e0d4}}
.offer-left{{min-width:0;display:flex;flex-direction:column;gap:3px}}.offer-left b{{font-size:13.5px;color:var(--ink)}}
.offer-tags{{display:flex;flex-wrap:wrap;gap:4px}}.otag{{font-size:11px;padding:1px 6px;border-radius:4px;background:#edf2f6;color:#33465a;font-weight:600}}.otag.l3{{background:#dff7f2;color:#006859}}.otag.hc{{background:#fdeceb;color:#b42318}}
.offer-right{{display:flex;align-items:center;gap:8px;flex:none}}.offer-price{{text-align:right}}.offer-price strong{{font-size:15.5px;display:block;color:var(--ink)}}.offer-price small{{color:var(--muted);font-size:11.5px}}
.src{{gap:8px;flex-wrap:wrap;justify-content:space-between;color:var(--muted);font-size:13px;padding:4px 0}}
.src-fare{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}}
.src strong{{color:var(--ink);font-size:18px}}.src-links{{display:flex;flex-wrap:wrap;gap:8px}}
.chartleg{{display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin-bottom:8px;font-size:12.5px;color:var(--muted)}}
.chartleg span{{display:inline-flex;align-items:center;gap:6px}}
.chartleg i{{display:inline-block;width:20px;height:0;border-top:3px solid #006859}}
.chartleg i.l3{{border-top:2.5px dashed #008975}}
.booklink{{display:inline-flex;align-items:center;gap:4px;padding:5px 10px;border-radius:6px;background:var(--mint);color:var(--teal);border:1px solid #a9e2d8;font-size:12.5px;font-weight:650}}
.booklink:hover{{background:#d5f4ee;text-decoration:none}}
.overflow-guide{{background:linear-gradient(0deg,#fff,transparent);height:10px;pointer-events:none;margin-top:-10px;flex:none;position:relative;z-index:3}}
.actionbar{{flex:none;background:#fff;padding:10px var(--cell) 12px;border-top:1px solid #dbe3ea;display:flex;gap:9px}}
.actionbar .btn{{flex:1;font-size:14px;height:40px;padding-inline:10px}}
.actionbar .jumpmeta{{flex:0 1 auto;color:#365367;gap:4px}}.jumpmeta[data-up="true"] svg{{transform:rotate(180deg)}}
details{{font-size:13px;margin:6px 0}}details summary{{cursor:pointer;color:var(--teal);font-weight:600;padding:5px 0}}
details p{{margin-bottom:5px;color:#425267;overflow-wrap:anywhere}}
.ver-panel{{margin:0}}.ver-note{{font-size:12.5px;color:#4a5d70;background:#f4f8fb;border:1px solid #d5e2ec;border-radius:7px;padding:8px 11px;margin-bottom:12px}}
.ver-group{{margin-bottom:14px}}.ver-group h3{{font-size:14px;color:var(--teal);margin-bottom:8px}}
.ver-row{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:7px 10px;border:1px solid #e1e8ee;border-radius:7px;margin-bottom:6px;background:#fff}}
.ver-meta{{display:flex;flex-direction:column;gap:2px}}.ver-sub{{font-size:12px;color:var(--muted)}}
.ver-links{{display:flex;flex-wrap:wrap;gap:6px}}
.ver-pill{{display:inline-flex;align-items:center;padding:3px 9px;border-radius:6px;font-size:12px;font-weight:600;border:1px solid transparent}}
.ver-gf{{background:#e9f7f4;border-color:#a5e0d4;color:#006859}}.ver-fb{{background:#fff7e6;border-color:#f0cf8c;color:#8b4d08}}
.ver-tr{{background:#eef4ff;border-color:#bdd2fa;color:#1d4ed8}}.ver-dt{{background:#f2f5f8;border-color:#d2dce5;color:#33465a}}

dialog{{margin:auto;border:1px solid #d3dce2;background:#fff;border-radius:14px;padding:0;color:var(--ink);width:min(480px,calc(100% - 28px));max-width:none;max-height:90dvh;box-shadow:0 20px 70px #10253821;overflow:hidden}}
dialog[open]{{display:flex;flex-direction:column}}dialog::backdrop{{background:#10273963;backdrop-filter:blur(2px)}}
.dialoghead{{display:flex;align-items:center;justify-content:space-between;gap:14px;border-bottom:1px solid var(--line);padding:14px 20px;flex:none}}
.dialoghead h2{{font-size:19px}}.close{{display:grid;place-items:center;width:34px;height:34px;border-radius:8px;border:1px solid #d7e0e5}}.close:hover{{background:var(--soft)}}
.modalcontent{{padding:18px 20px;overflow:auto;overscroll-behavior:contain}}.modalbottom{{display:flex;gap:12px;padding:14px 20px;border-top:1px solid var(--line);flex:none}}.modalbottom .btn{{flex:1}}
.field{{display:flex;justify-content:space-between;align-items:center;gap:12px;font-weight:550;margin-bottom:13px}}.field input,.field select{{width:55%;padding:0 10px;font-weight:400}}.chk{{display:flex;gap:10px;align-items:center;font-size:14px;cursor:pointer;padding:10px 0;border-top:1px solid #e6edf1}}.chk input{{width:17px;height:17px;accent-color:var(--teal);margin:0;cursor:pointer}}
.note{{line-height:1.6;margin:4px 0 10px}}.info h3{{margin:12px 0 6px}}.info h3:first-child{{margin-top:0}}.info p{{font-size:14px;line-height:1.68;color:#394b60;margin:5px 0}}.info{{width:min(640px,calc(100% - 28px))}}
dialog#compare{{width:min(1140px,calc(100% - 40px))}}dialog#trend{{width:min(920px,calc(100% - 32px))}}dialog#verlinks{{width:min(820px,calc(100% - 28px))}}
.scrolltab{{overflow:auto;padding-bottom:4px}}.comparetable{{border-collapse:separate;border-spacing:0;table-layout:fixed;width:100%;font-size:13.5px;min-width:calc(96px + 220px * var(--n))}}
.comparetable td,.comparetable th{{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top;text-align:left;overflow-wrap:anywhere}}
.comparetable th{{width:110px;background:#f1f5f7;color:#45556a;position:sticky;left:0;z-index:1}}.comparetable td{{border-right:1px solid #e4e9ed}}.comparetable tr:first-child td{{background:#edfaf7}}.comparetable .fareval{{font-size:20px;color:#006f60}}.cmphead{{display:flex;align-items:center;gap:5px;justify-content:space-between}}.cmphead b{{font-size:16px}}.remove{{color:#50676a;padding-left:4px}}
.comparetable small{{font-size:12px;color:#52647a}}.comparetable .win{{color:#006f60;background:#f0fbf8;font-weight:650}}
#msg{{z-index:100;position:fixed;bottom:max(20px,env(safe-area-inset-bottom));left:50%;transform:translateX(-50%);color:#fff;background:#123d40;padding:10px 18px;border-radius:9px;font-size:14px;box-shadow:0 4px 20px #234b5524;max-width:92vw;width:max-content;pointer-events:none}}
#msg:empty{{display:none}}
#mobile{{width:min(calc(100vw - 20px),620px);height:90dvh}}#mobile .dialoghead{{padding:10px var(--cell);border:none}}#mobile .ticket{{overflow:hidden}}#mobile .pass{{height:92px}}
.miniOnly{{display:none}}

@media(min-width:1081px) and (min-height:660px){{
 body{{height:100vh;height:100dvh;overflow:hidden;display:flex;flex-direction:column}}
 main.wrap{{height:auto;width:100%;min-height:0;flex:1;padding-bottom:var(--gap)}}
 .hero,.ctx-strip,#dates{{flex:none}}
}}
@media(min-width:1081px) and (max-height:659px){{
 .inspector{{position:sticky;top:var(--gap);align-self:start;max-height:calc(100dvh - 24px)}}
}}
@media(min-width:1081px) and (max-height:860px){{
 .top>.wrap{{height:48px}}.hero{{padding:11px 3px 10px}}h1{{font-size:32px}}.date{{min-height:58px;padding:6px 2px;gap:1px}}.date strong{{font-size:15.5px}}
 .tabs{{height:46px}}.toolbar{{padding-block:10px}}.search,.sort{{height:37px}}.cols{{min-height:35px}}.rowline{{min-height:86px;padding:9px 0}}
 .pass{{height:78px}}.triptitle{{margin-top:7px}}.inspector>.hd{{padding-block:9px 6px}}.subtopic{{margin-block:10px 6px}}.node{{padding-bottom:8px}}
 .actionbar{{padding-block:8px}}.actionbar .btn{{height:36px}}.bar{{margin-top:7px}}.meta{{margin-top:7px}}
}}
@media(max-width:1280px){{
 :root{{--side:14px;--gap:12px;--cell:12px}}.deck{{grid-template-columns:minmax(0,1.58fr) minmax(370px,1fr)}}.tabs{{gap:18px}}
 .place b{{font-size:15.5px}}.clock strong,.fare strong{{font-size:18.5px}}.cols,.rowline{{grid-template-columns:6.5% 14.5% 33% 22% 17.5% 6.5%}}
 .meta{{grid-template-columns:72px 1fr;gap:6px 8px}}.node{{grid-template-columns:72px 1fr;padding-left:16px}}.actionbar{{gap:6px}}.actionbar .btn{{font-size:13px;padding-inline:6px}}
}}
@media(max-width:1080px){{
 .deck{{display:block}}.inspector{{display:none}}.listbox{{display:block}}.top{{position:sticky;top:0;z-index:8}}
 #rows{{overflow:visible}}main.wrap{{padding-bottom:18px}}.hero{{padding:14px 2px}}.stamp time{{display:none}}
}}
@media(max-width:740px){{
 :root{{--side:10px;--cell:10px}}.top>.wrap{{height:50px}}.brand{{font-size:18px;gap:6px;white-space:nowrap}}.brandtools .stamp span{{display:none}}.brand svg{{width:24px;height:24px}}.brandtools{{gap:8px}}#vsBtn{{min-width:0;font-size:12.5px;height:32px;padding:0 8px;gap:5px}}.stamp{{font-size:12px;gap:4px}}.divider{{display:none}}
 .hero{{display:block;padding:12px 2px 10px}}h1{{font-size:24px;gap:9px}}.cabin{{font-size:12px;margin-top:8px}}.cabin span{{padding:0 7px}}
 .deadline{{border:0;gap:7px;padding:8px 0 0}}.deadline .ic{{height:18px;width:18px}}.deadline>div{{display:flex;gap:7px;align-items:baseline;flex-wrap:wrap}}.deadline b{{font-size:15px}}.deadline small{{margin:0;font-size:12px}}
 .ctx-pill{{flex:1 1 100%;padding:6px 10px;font-size:12px}}
 #dates{{grid-auto-flow:column;grid-template-columns:none;grid-auto-columns:minmax(78px,1fr)}}
 .date{{min-height:54px;padding:6px 4px;min-width:0}}.date strong{{font-size:13px}}.date small{{font-size:11.5px}}.date small span{{display:none}}.date .wideOnly{{display:none}}.miniOnly{{display:inline}}
 .tabs{{gap:12px;height:44px}}.tabs button{{font-size:13.5px}}
 .toolbar{{gap:6px;padding:9px var(--cell)}}.search{{min-width:0;padding:0 8px;gap:6px}}.search input{{font-size:12.5px}}.search,.sort{{height:35px}}.sort{{max-width:112px}}.sort select{{font-size:12px;padding:0 22px 0 7px;width:100%;text-overflow:ellipsis}}.sort .ic{{width:13px;right:6px}}#filters{{min-width:0;padding:0 8px;font-size:12.5px;gap:4px}}#filters .ic:last-child{{display:none}}
 .cols{{display:none}}#rows{{border-top:1px solid var(--line);margin:0}}.rowline{{grid-template-columns:26px minmax(0,1fr) minmax(0,1fr) 32px;grid-template-rows:auto auto auto;gap:6px 5px;padding:11px 8px 10px 4px}}
 .rank{{grid-column:1;grid-row:1;font-size:14.5px}}.place{{flex-direction:row;gap:5px;grid-column:2/4;grid-row:1;align-items:baseline;padding-right:88px;flex-wrap:wrap}}.place b{{font-size:15.5px}}.place small{{font-size:12px}}
 .rowact{{grid-column:4;grid-row:1}}.plus{{height:28px;width:28px}}.plus .ic{{width:17px;height:17px}}.fare{{display:contents}}.fare strong{{grid-column:2/4;justify-self:end;grid-row:1;font-size:18px}}.fare .hc-badge{{grid-column:2/4;justify-self:end;grid-row:1;align-self:center}}.fare small{{grid-column:3/5;grid-row:3;text-align:right;font-size:11.5px}}
 .tripline{{grid-column:2/5;grid-row:2;grid-template-columns:auto minmax(0,1fr) auto;gap:8px;padding:0 4px 0 0}}.clock strong{{font-size:18.5px}}.clock small{{font-size:11.5px}}.clock+.shaft+.clock{{margin-right:4px}}.shaft{{margin-bottom:8px;min-width:28px}}.shaft span{{font-size:11px}}.retbadge{{margin-bottom:18px}}
 .via{{display:contents}}.via>strong{{display:none}}.via small{{grid-column:2/5;grid-row:2;justify-self:center;align-self:end;font-size:11px}}.via .flagwrap{{grid-column:2/4;grid-row:3;justify-self:start;font-size:11.5px}}
 .foot{{font-size:11px}}
 #mobile{{width:100%;margin:auto 0 0;border-radius:16px 16px 0 0;border:0;height:94dvh;max-height:94dvh}}
 dialog#compare{{width:calc(100% - 14px)}}.comparetable th{{width:72px}}.comparetable{{min-width:calc(72px + 145px * var(--n));font-size:12.5px}}
}}
@media print{{.top,.hero,.ctx-strip,.listbox,.actionbar,.dialoghead button,.modalbottom,#dates,#msg{{display:none!important}}body,main.wrap,.deck,.inspector,.ticket,.detailbody,.modalcontent,.scrolltab{{display:block;height:auto;max-height:none;overflow:visible}}body:has(dialog[open]) main{{display:none}}dialog[open]{{display:block;position:static;width:100%!important;max-height:none!important;height:auto!important;box-shadow:none}}body{{print-color-adjust:exact}}.panel{{border:none}}.detailbody{{padding:0}}.pass{{height:82px}}.comparetable{{font-size:11px;min-width:0}}}}
</style>
</head>
<body>
<header class="top"><div class="wrap">
<div class="brand"><svg viewBox="0 0 32 32" fill="currentColor" aria-hidden="true"><path d="M1.7 26.2h26v2.6h-26zM3 12.7l3-1 5.2 2.4 4.1-2.2L7 6.4l3.3-1.6 12.5 3 4.1-2.1c4.8-2.5 6.9.9 2.8 3.7L10.8 20c-1.6.7-3.4.6-4.5-.9Z"/></svg>Flight Monitor</div>
<div class="brandtools">{ver_btn_html}{trend_btn_html}<button class="stamp" data-go="about" aria-label="{_esc(about_title)}"><i data-i="clock"></i><span>{_esc(snap_lbl)}</span><time>{_esc(snap_date_day)}</time></button><span class="divider"></span><button class="btn outline" id="vsBtn" data-go="vs"></button></div>
</div></header>

<main class="wrap">
<section class="hero">
  <div>
    <div class="route"><h1>{hero_h1_html}</h1></div>
    <div class="cabin">{"".join(f"<span>{_esc(p)}</span>" for p in hero_pills)}</div>
  </div>
  <div class="deadline"><i data-i="calendar"></i><div><div class="dim">{_esc(deadline_lbl)}</div><b>{_esc(deadline_val)}</b><small>{_esc(deadline_sub)}</small></div></div>
</section>
{ctx_strip_html}
<nav id="dates" aria-label="{_esc('Filter by local departure date' if is_en else '按当地出发日查看')}"></nav>
<div class="deck">
  <section class="panel listbox" aria-label="{_esc('Flight list' if is_en else '航班列表')}">
    <nav class="tabs" id="tabs" aria-label="{_esc('Switch board' if is_en else '切换榜单')}">{tabs_static_html}</nav>
    <div class="toolbar">
      <label class="search"><i data-i="search"></i><input id="search" type="search" autocomplete="off" placeholder="{_esc(search_ph)}" aria-label="{_esc(search_ph)}"></label>
      <button id="filters" data-go="filters" class="btn" aria-label="{_esc(filter_title)}"><i data-i="funnel"></i><span id="ftext">{_esc(i18n['filterLbl'])}</span><i data-i="down"></i></button>
      <div class="sort"><select id="sort" aria-label="{_esc('Sort by' if is_en else '排序方式')}"></select><i data-i="down"></i></div>
    </div>
    <div id="notice"></div>
    <div class="cols" aria-hidden="true"><span>{_esc('#' if is_en else '名次')}</span><span id="which">{_esc(i18n['colCity'])}</span><span>{_esc(i18n['colTime'])}</span><span>{_esc(i18n['colStops'])}</span><span id="priceCol">{_esc(i18n['colPrice'])}</span></div>
    <div id="rows" role="list" aria-label="{_esc('Select flight to view details' if is_en else '选择航班查看详情')}"></div>
    <div class="foot"><span id="count" aria-live="polite"></span><button data-go="about" class="link"><i data-i="info"></i>{_esc(foot_note_btn)}</button></div>
  </section>
  <aside class="panel inspector">
    <div class="hd"><h2>{_esc(detail_title)}</h2><span id="pos" class="pos"></span></div>
    <section id="insBody" aria-label="{_esc('Selected itinerary' if is_en else '已选行程')}"></section>
  </aside>
</div>
</main>

<dialog id="mobile" aria-labelledby="mTitle"><div class="dialoghead"><h2 id="mTitle">{_esc(detail_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><section id="mobilebody" class="ticket"></section></dialog>
<dialog id="tools" aria-labelledby="ftitle"><div class="dialoghead"><h2 id="ftitle">{_esc(filter_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><div class="modalcontent" id="form"></div><div class="modalbottom"><button class="btn" data-go="reset-tools">{_esc(clear_cond_lbl)}</button><button class="btn dark" data-go="apply" id="showN">{_esc(show_res_lbl)}</button></div></dialog>
<dialog id="compare" aria-labelledby="cmpTitle"><div class="dialoghead"><h2 id="cmpTitle">{_esc(cmp_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><div class="modalcontent" id="vsTable"></div><div class="modalbottom"><button class="btn" data-go="clear-vs" id="clearVs">{_esc(clear_cmp_lbl)}</button><button class="btn dark" data-go="close">{_esc(keep_pick_lbl)}</button></div></dialog>
<dialog id="trend" aria-labelledby="trTitle"><div class="dialoghead"><h2 id="trTitle">{_esc(trend_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><div class="modalcontent"><div id="chartSvg"></div></div></dialog>
<dialog id="verlinks" aria-labelledby="vlTitle"><div class="dialoghead"><h2 id="vlTitle">{_esc(verlinks_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><div class="modalcontent">{ver_panel_html}</div></dialog>
<dialog id="about" class="info" aria-labelledby="atitle"><div class="dialoghead"><h2 id="atitle">{_esc(about_title)}</h2><button class="close" data-go="close" aria-label="{_esc(close_lbl)}"><i data-i="x"></i></button></div><div class="modalcontent">{about_modal_body}</div></dialog>
<div role="status" id="msg"></div>

<script type="application/json" id="airdata">{safe_payload_json}</script>
<script>
'use strict';
const $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
const icons={{
 arrow:'M2 12h19m-7-7 7 7-7 7',swap:'M4 7h16l-4-4m4 14H4l4 4',
 clock:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M12 6v6l4 2',
 calendar:'M19 9V5a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5M6 1v4M15 1v4M2 8h17m4 9a6 6 0 1 1-12 0 6 6 0 1 1 12 0m-6-3v3l2 1',
 vs:'M7 6H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3m-8-15h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H10a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2',
 funnel:'M3 4h18l-7 9v6l-4 2v-8Z',x:'M6 6l12 12M18 6 6 18',down:'m6 9 6 6 6-6',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',plus:'M4 12h16M12 4v16',check:'M4 12l5 5L20 6',
 warn:'M10.3 4a2 2 0 0 1 3.4 0l8.1 14a2 2 0 0 1-1.7 3H3.9a2 2 0 0 1-1.7-3ZM12 9v5m0 3h.01',
 info:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M12 11v6m0-10h.01',ok:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0m-14 0 3 3 5-6',
 open:'M8 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M10 14 21 3M13 3h8v8',
 trend:'M3 17l6-6 4 4 8-8M16 7h5v5'
}};
const ic=k=>'<svg class="ic" aria-hidden="true" viewBox="0 0 24 24"><path d="'+(icons[k]||icons.info)+'"/></svg>';
document.querySelectorAll('[data-i]').forEach(n=>n.outerHTML=ic(n.dataset.i));
const plane='<path fill="currentColor" d="M-14 -1.6 -16 -7h2.5l5 5 6.4-.2-5.2-10.2h3.1L5 -2.5l6 .1Q18 0 11 2.4l-6 .1-9.2 9.9h-3.1l5.2-10.2-6.4-.2-5 5h-2.5l2-5.4Z"/>';
const planeSmall='<svg viewBox="-18 -16 36 32" aria-hidden="true">'+plane+'</svg>';
const mapSvg='<svg class="map" aria-hidden="true" viewBox="0 0 500 148" preserveAspectRatio="xMidYMid meet"><defs><pattern id="points" width="4.6" height="4.6" patternUnits="userSpaceOnUse"><circle cx="2.3" cy="2.3" r=".95" fill="#c4eee4"/></pattern></defs><g fill="url(#points)"><path d="M40 28 67 18 85 18 90 22 113 14 128 15 149 9 170 17 146 26 132 25 131 36 143 38 155 31 167 43 157 48 134 54 129 63 133 72 118 63 103 65 115 79 128 82 138 78 158 84 166 92 185 99 176 114 160 120 152 130 148 146 143 143 143 112 131 103 129 90 111 83 103 73 93 66 83 47 78 39 63 32 49 36Z M165 13 199 3 222 7 216 16 194 22 181 34 172 29Z M209 32 218 28 224 33 218 37Z"/><path d="M217 58 220 50 234 47 245 38 238 36 252 26 261 26 268 32 277 29 286 31 307 17 322 20 336 12 351 20 362 15 379 22 393 18 403 21 427 22 449 30 426 34 419 45 410 35 391 38 382 47 391 51 383 63 376 62 369 75 360 76 365 89 356 91 345 78 337 75 324 90 316 84 312 73 301 69 296 76 284 82 273 66 265 64 255 58 245 56 239 63 222 60 212 71 222 62 243 63 254 68 267 67 275 83 285 85 277 95 268 100 265 116 256 126 249 125 243 105 239 94 230 91 215 92 205 82 209 72Z M225 41 222 32 229 37 230 44 221 45Z M350 94 356 92 363 99 370 95 383 100 389 106 374 106 363 102Z M383 65 397 48 398 56 391 65Z M380 115 394 110 401 100 411 105 418 101 431 119 425 134 412 135 405 127 385 130Z M439 135 445 128 449 131 442 139Z M279 110 284 104 283 117 279 120Z"/></g></svg>';
const arcSvg='<svg class="arc" viewBox="0 0 240 66" aria-hidden="true"><path d="M0 52 Q120 -10 240 52" stroke="white" fill="none" stroke-width="1.2" opacity=".85"/><g transform="translate(122 21) scale(.93)">'+plane+'</g></svg>';

const DATA=JSON.parse($('airdata').textContent);
const T=DATA.i18n, NAMES=DATA.names||{{}}, SHORT=DATA.short||{{}}, CO=DATA.companies||{{}}, HIST=DATA.hist||[];
const isEn=T.lang==='en';
const EN_MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const moneyTxt=v=>v==null?T.tbd:(T.sym||'$')+Number(v).toLocaleString(isEn?'en-US':'zh-CN',{{maximumFractionDigits:0}});
const money=v=>esc(moneyTxt(v));
const dur=v=>{{if(v==null||v<0)return T.tbd;const h=Math.floor(v/60),m=Math.round(v%60);return isEn?(h?h+T.hrUnit+(m?' '+m+T.minUnit:''):m+T.minUnit):(h?h+T.hrUnit:'')+(m||!h?m+T.minUnit:'')}};
const fmtBuff=v=>v==null?T.tbd:(v<0?'-'+dur(Math.abs(v)):dur(v));
const fmtDate=(s,mini=false)=>{{
 const m=/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})/.exec(String(s||''));
 if(!m)return String(s||'');
 const mo=Number(m[2]),da=Number(m[3]);
 if(mo<1||mo>12||da<1||da>31)return String(s||'');
 if(isEn)return (EN_MON[mo-1]||m[2])+' '+m[3];
 return mini?(mo+T.dateMonthUnit+da+T.dateDayUnit):(m[2]+T.dateMonthUnit+m[3]+T.dateDayUnit);
}};
const fmtDateTab=s=>{{
 const m=/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})/.exec(String(s||''));
 if(!m)return esc(s||'');
 const mo=Number(m[2]),da=Number(m[3]);
 if(mo<1||mo>12||da<1||da>31)return esc(s||'');
 if(isEn)return esc((EN_MON[mo-1]||m[2])+' '+m[3]);
 const mu=esc(T.dateMonthUnit),du=esc(T.dateDayUnit);
 return '<span class="wideOnly">'+m[2]+' '+mu+' '+m[3]+' '+du+'</span><span class="miniOnly">'+mo+mu+da+du+'</span>';
}};
const hm=s=>(s&&s.length>=16)?s.slice(11,16):'--:--';
const cityFull=c=>NAMES[c]||c||'';
const cityShort=c=>SHORT[c]||NAMES[c]||c||'';
const norm=v=>String(v||'').toUpperCase().replace(/\\s+/g,'');
const safeUrl=u=>/^https?:\\/\\//i.test(String(u||''))?String(u):'';
const cntTxt=n=>n+(n===1?(T.dealSingle||T.dealsSuffix):T.dealsSuffix);
const openDlg=d=>{{if(d&&!d.open)d.showModal()}};

const ALL=new Map();
const BOARDS={{}};
for(const bk of DATA.boards)BOARDS[bk]=[];
function prep(r){{
 const apList=[r.start,r.end,r.ret_start,r.ret_end,...(r.via||[]),...(r.segments||[]).flatMap(s=>[s.dep,s.arr])].filter(Boolean);
 const fList=(r.segments||[]).map(s=>s.flight_no).filter(Boolean);
 const alList=fList.map(f=>CO[f.slice(0,2)]||'').filter(Boolean);
 const qSellers=(r.quotes||[]).map(q=>q.seller||'').filter(Boolean);
 r.flights=fList.join(' / ')||r.flight_nos_raw||'';
 r.loc=T.focusCol==='start'?r.start:r.end;
 r.searchBlob=norm([r.route,r.structure,r.seller,...qSellers,r.tier,r.visa_note,r.baggage,r.flights,...apList,...apList.map(cityFull),...alList,r.price].join(' '));
 ALL.set(r.uid,r);
 return r;
}}
for(const it of DATA.items){{prep(it);if(BOARDS[it.board])BOARDS[it.board].push(it)}}
if(BOARDS.archive){{for(const it of DATA.archive){{prep(it);BOARDS.archive.push(it)}}}}
if(BOARDS.all){{
 const seenK=new Set();
 for(const it of DATA.items){{if(it.board==='held')continue;const k=it.itinerary_id+'|'+it.price+'|'+it.seller;if(!seenK.has(k)){{seenK.add(k);BOARDS.all.push(it)}}}}
}}

const compact=matchMedia('(max-width:1080px)');
const initialFilters=()=>({{max:'',stops:'',seller:'',l3:false,direct:false,zerovisa:false,noself:false,bag:false,nohc:false}});
let board=DATA.boards[0]||'main', day='', selected='', search='', sort='price', filter=initialFilters(), compared=[], toastTimer, showing=[], shownMax=60, rankMap=new Map();

const sameItin=(a,b)=>Boolean(a&&b&&(a.uid===b.uid||(!a.is_archive&&!b.is_archive&&a.itinerary_id&&a.itinerary_id===b.itinerary_id)));
const findComparedId=id=>{{const r=ALL.get(id);return compared.find(cid=>cid===id||sameItin(ALL.get(cid),r))||''}};
const seen=id=>Boolean(findComparedId(id));
const activeFields=f=>Object.keys(f).filter(k=>Boolean(f[k])).length;
function routeHeadline(r){{
 if(r.is_rt){{
  const oj=(r.ret_start&&r.ret_start!==r.end)||(r.ret_end&&r.ret_end!==r.start);
  if(oj)return cityFull(r.start)+' → '+cityFull(r.end)+' // '+cityFull(r.ret_start||r.end)+' → '+cityFull(r.ret_end||r.start);
  return cityFull(r.start)+' ⇄ '+cityFull(r.end);
 }}
 return cityFull(r.start)+' → '+cityFull(r.end);
}}
function flagOf(r){{
 if(r.reasons&&r.reasons.length)return {{s:'red',i:'warn',t:T.heldPrefix+r.reasons[0]}};
 if(r.hidden_city)return {{s:'red',i:'warn',t:T.hcWarn}};
 if(r.is_phantom)return {{s:'red',i:'warn',t:T.phantomWarn}};
 if(r.buff_min!=null&&r.buff_min<0)return {{s:'red',i:'warn',t:T.pastCutoffPrefix+dur(Math.abs(r.buff_min))}};
 if(r.buff_min!=null&&r.buff_min<120)return {{s:'red',i:'clock',t:T.tightPrefix+dur(r.buff_min)}};
 if(r.has_cross)return {{s:'warn',i:'warn',t:T.crossWarn}};
 if(r.has_visa_warn)return {{s:'warn',i:'warn',t:T.visaWarn}};
 if(r.has_self)return {{s:'warn',i:'warn',t:T.selfWarn}};
 if(r.is_l3)return {{s:'good',i:'ok',t:T.l3Ok}};
 if(!r.is_archive)return {{s:'good',i:'ok',t:T.visaOk}};
 return {{s:'',i:'info',t:T.discInfo}};
}}
const flagHtml=r=>{{
 const f=flagOf(r);
 const hcTag=r.hidden_city?'<span class="hc-badge">'+esc(T.hcBadge)+'</span>':'';
 return '<div class="flagwrap">'+hcTag+'<span class="flag '+f.s+'">'+ic(f.i)+esc(f.t)+'</span></div>';
}};
function flash(t){{clearTimeout(toastTimer);$('msg').textContent=t;toastTimer=setTimeout(()=>$('msg').textContent='',2200)}}

function initSort(){{
 $('sort').innerHTML=T.sortOpts.map(([v,l])=>'<option value="'+esc(v)+'">'+esc(l)+'</option>').join('');
 $('sort').value=sort;
}}
function getFiltered(f=filter){{
 const terms=search.trim().split(/\\s+/).map(norm).filter(Boolean);
 return (BOARDS[board]||[]).filter(r=>{{
  const stMax=r.stops_max_leg!=null?r.stops_max_leg:r.stops;
  const sellerOk=!f.seller||r.seller===f.seller||(r.quotes||[]).some(q=>q.seller===f.seller);
  return (!f.max||(r.price!=null&&r.price<=Number(f.max)))&&(f.stops===''||stMax<=Number(f.stops))&&sellerOk&&(!f.l3||r.is_l3)&&(!f.direct||r.is_direct)&&(!f.zerovisa||!r.has_visa_warn)&&(!f.noself||(!r.has_self&&!r.has_cross))&&(!f.bag||r.has_bag)&&(!f.nohc||!r.hidden_city)&&terms.every(t=>r.searchBlob.includes(t));
 }});
}}
function drawDates(g){{
 const dates=[...new Set((BOARDS[board]||[]).map(x=>x.dep_date).filter(Boolean))].sort().slice(0,14);
 const nav=$('dates');
 if(dates.length<=1){{nav.innerHTML='';nav.classList.remove('dates-wide');return}}
 nav.style.setProperty('--dc',String(dates.length+1));
 nav.classList.toggle('dates-wide',dates.length>6);
 const pk=sort==='est_bag'?'est_bag':'price';
 nav.innerHTML=['',...dates].map(d=>{{
  const sub=d?g.filter(x=>x.dep_date===d):g;
  const vals=sub.map(x=>x[pk]).filter(v=>typeof v==='number');
  const low=vals.length?Math.min(...vals):null;
  const lbl=d?fmtDateTab(d):esc(T.allDates);
  const meta=d?(low!=null?'<b>'+money(low)+'</b><span>'+cntTxt(sub.length)+'</span>':(sub.length?cntTxt(sub.length):esc(T.noMatchDate))):cntTxt(g.length);
  return '<button class="date" data-go="date" data-d="'+esc(d)+'" aria-pressed="'+(day===d)+'"><strong>'+lbl+'</strong><small>'+meta+'</small></button>';
 }}).join('');
}}
const plusIcon=id=>'<button class="plus'+(seen(id)?' added':'')+'" data-go="add" data-id="'+esc(id)+'" aria-pressed="'+seen(id)+'" title="'+esc(seen(id)?T.remCmpBtn:T.addCmpBtn)+'">'+ic(seen(id)?'check':'plus')+'</button>';

function rowHtml(r){{
 const rk=rankMap.get(r.uid)||r.rank;
 const pk=sort==='est_bag'?'est_bag':'price';
 const shownP=pk==='est_bag'?(r.hidden_city?null:r.est_bag):r.price;
 const farePrimaryHtml=(pk==='est_bag'&&r.hidden_city)?'<span class="hc-badge">'+esc(T.hcBadge)+'</span>':('<strong>'+money(shownP)+'</strong>');
 const viaList=r.via||[];
 const viaTxt=viaList.join(' · ');
 const viaShort=r.stops===0?T.nonstop:r.stops===1?(viaList[0]||T.stop1):(r.stops+T.stopsN);
 const info=r.stops>1?(viaList.length?viaList.map(v=>v.includes('/')?T.airportChange:v).join(' › '):(r.stops+T.stopsN)):r.stops===1?(viaList[0]?(T.stop1+' · '+(cityShort(viaList[0])||viaList[0])):T.stop1):T.nonstop;
 const qCount=(r.quotes||[]).length;
 const multiPill=qCount>=2?'<span class="multi-pill">'+qCount+esc(T.sellersSuffix)+'</span>':'';
 const subP=sort==='est_bag'?(T.bareShort+moneyTxt(r.price)):(r.bag_fee_status==='ESTIMATED'&&r.est_bag!=null&&r.price!=null&&r.est_bag>r.price?(T.estBagShort+moneyTxt(r.est_bag)):r.seller);
 const retLine=r.is_rt&&r.ret_dep?'<div class="retbadge">'+esc(T.retShort)+' '+esc(fmtDate(r.ret_dep,true))+' '+esc(hm(r.ret_dep))+' → '+esc(hm(r.ret_arr))+(r.ret_dd?' +'+r.ret_dd:'')+'</div>':'';
 const ojAlt=r.is_rt?(T.focusCol==='start'?(r.ret_end&&r.ret_end!==r.start?r.ret_end:''):(r.ret_start&&r.ret_start!==r.end?r.ret_start:'')):'';
 return '<article role="listitem" class="rowline'+(selected===r.uid?' selected':'')+'" data-row="'+esc(r.uid)+'">'+
 '<button class="hit" data-go="pick" data-id="'+esc(r.uid)+'" aria-pressed="'+(r.uid===selected)+'" aria-label="'+esc('#'+rk+' '+routeHeadline(r)+' '+moneyTxt(shownP!=null?shownP:r.price))+'"></button>'+
 '<div class="rank">'+rk+'</div>'+
 '<div class="place"><b title="'+esc(cityFull(r.loc))+'">'+esc(cityShort(r.loc))+'</b><small>'+esc(r.loc)+(ojAlt?' / '+esc(ojAlt):'')+'</small></div>'+
 '<div class="tripline"><div class="clock"><strong>'+esc(hm(r.dep_local))+'</strong><small>'+esc(fmtDate(r.dep_local,false))+'</small></div>'+
 '<div class="shaft"><span>'+esc(viaShort)+'</span>'+(r.stops?'<i></i>'.repeat(Math.min(3,r.stops)):planeSmall)+'</div>'+
 '<div class="clock"><strong>'+esc(hm(r.arr_local))+(r.dd?'<sup>+'+r.dd+'</sup>':'')+'</strong><small>'+esc(fmtDate(r.arr_local,false))+'</small></div>'+retLine+'</div>'+
 '<div class="via"><strong title="'+esc(viaTxt)+'">'+esc(info)+'</strong><small>'+esc(T.totalLbl+dur(r.total_min))+'</small>'+flagHtml(r)+'</div>'+
 '<div class="fare">'+farePrimaryHtml+'<small title="'+esc(r.seller)+'">'+esc(subP)+multiPill+'</small></div>'+
 '<div class="rowact">'+plusIcon(r.uid)+'</div></article>';
}}

function rawSortKey(r,k){{
 return k==='stops'?(r.stops_total!=null?r.stops_total:r.stops):r[k];
}}
function render(resetScroll=true){{
 document.querySelectorAll('#tabs button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.board===board)));
 const g=getFiltered();
 drawDates(g);
 const fn=activeFields(filter);
 $('filters').classList.toggle('active',fn>0);
 $('ftext').textContent=fn?(T.filterLbl+' '+fn):T.filterLbl;
 $('priceCol').textContent=sort==='est_bag'?(T.estBagCol||T.colPrice):T.colPrice;
 $('notice').innerHTML=(search||fn)?'<span>'+esc(T.noticeSearch)+'</span><button class="link" data-go="reset">'+esc(T.clearFilters)+'</button>':'';
 const base=BOARDS[board]||[];
 rankMap=new Map(base.map((r,i)=>[r.uid,i+1]));
 showing=g.filter(r=>!day||r.dep_date===day).sort((a,b)=>{{
  const va=rawSortKey(a,sort), vb=rawSortKey(b,sort);
  const am=va==null||va==='', bm=vb==null||vb==='';
  if(am!==bm)return am?1:-1;
  if(am&&bm)return rankMap.get(a.uid)-rankMap.get(b.uid);
  const cmp=typeof va==='number'&&typeof vb==='number'?(sort==='buff_min'?vb-va:va-vb):String(va).localeCompare(String(vb));
  return cmp||(rankMap.get(a.uid)-rankMap.get(b.uid));
 }});
 if(resetScroll||!showing.some(x=>x.uid===selected))selected=showing[0]?.uid||'';
 shownMax=60;
 const rowsEl=$('rows');
 rowsEl.innerHTML=showing.length?showing.slice(0,shownMax).map(rowHtml).join(''):'<div class="tipempty"><h3>'+esc(T.emptyTitle)+'</h3><p>'+esc(T.emptyDesc)+'</p><button class="btn outline" data-go="reset">'+esc(T.emptyReset)+'</button></div>';
 if(resetScroll)rowsEl.scrollTop=0;
 $('count').textContent=cntTxt(showing.length)+' · '+T.snapFoot;
 appendMore();showDetail(false);refreshButtons();
}}
function appendMore(){{
 $('more')?.remove();
 if(showing.length<=shownMax)return;
 const b=document.createElement('button');b.className='btn outline';b.id='more';b.dataset.go='more';b.style.cssText='margin:14px auto';
 b.textContent=T.loadMore+' ('+T.showingOf+' '+shownMax+' / '+showing.length+')';
 $('rows').append(b);
}}

function renderNodes(r){{
 const segs=r.segments||[];
 if(!segs.length)return '';
 const groups=[];
 for(const s of segs){{
  const li=s.leg_idx||0;
  if(!groups[li])groups[li]=[];
  groups[li].push(s);
 }}
 const cleanGroups=groups.filter(g=>g&&g.length);
 const ap=c=>'<b class="airport">'+esc(cityFull(c))+' <em>'+esc(c)+'</em></b>';
 const clk=d=>'<div><b>'+esc(hm(d))+'</b><small>'+esc(fmtDate(d,false))+'</small></div>';
 return cleanGroups.map((g,gi)=>{{
  const legLbl=gi===0?T.legOut:(gi===1?T.legRet:(g[0].direction||(T.legN+(gi+1))));
  const hdr=cleanGroups.length>1?'<div class="legsep">'+esc(legLbl)+' · '+esc(g[0].dep)+' → '+esc(g[g.length-1].arr)+'</div>':'';
  const lis=g.map((s,j)=>{{
   const nxt=g[j+1];
   const al=CO[(s.flight_no||'').slice(0,2)]||'';
   const durStr=s.dur_min!=null?dur(s.dur_min):(s.duration||'');
   const changed=nxt&&s.arr&&nxt.dep&&s.arr!==nxt.dep;
   const wm=s.layover_min;
   const waitLbl=wm!=null?(T.layoverPre+dur(wm)+(changed?(' · '+T.airportChange+' '+s.arr+' → '+nxt.dep):(' ('+T.sameAirport+')'))):(s.layover||'');
   return '<li class="node'+(j===0?' start':'')+'">'+clk(s.dep_local)+'<div>'+ap(s.dep)+'<small>'+esc((al?al+' ':'')+(s.flight_no||''))+(durStr?(' · '+esc(T.flyLbl+durStr)):'')+'</small></div></li>'+
    '<li class="node">'+clk(s.arr_local)+'<div>'+ap(s.arr)+(nxt?'':'<small>'+esc(T.arriveDest)+'</small>')+'</div></li>'+
    (nxt&&waitLbl?'<li class="waitnode"><div class="'+(changed||(wm!=null&&wm<90)?'short':'')+'">'+ic('clock')+esc(waitLbl)+'</div></li>':'');
  }}).join('');
  return hdr+'<ol class="timeline">'+lis+'</ol>';
 }}).join('');
}}

function renderOffersBlock(r){{
 const qs=r.quotes||[];
 if(qs.length<2)return '';
 const bestP=qs[0].price;
 const itemsHtml=qs.map((q,idx)=>{{
  const diffP=(bestP!=null&&q.price!=null)?Math.round(q.price)-Math.round(bestP):0;
  const tagsHtml=(q.tags||[]).map(tg=>{{
   const txt=typeof tg==='object'&&tg?tg.t:tg;
   const cls=typeof tg==='object'&&tg&&tg.c?(' '+tg.c):'';
   return '<span class="otag'+cls+'">'+esc(txt)+'</span>';
  }}).join('');
  const bestTag=idx===0?'<span class="otag l3">'+esc(T.bestTag)+'</span>':'';
  const linkBtn=safeUrl(q.url)?'<a class="booklink" href="'+esc(q.url)+'" target="_blank" rel="noopener noreferrer">'+ic('open')+'</a>':'';
  return '<div class="offeritem'+(idx===0?' best':'')+'"><div class="offer-left"><b>'+esc(q.seller)+'</b><div class="offer-tags">'+bestTag+tagsHtml+'</div><small>'+esc(q.bag||'')+'</small></div><div class="offer-right"><div class="offer-price"><strong>'+money(q.price)+'</strong>'+(diffP>0?'<small>+'+money(diffP)+'</small>':'')+'</div>'+linkBtn+'</div></div>';
 }}).join('');
 return '<div class="offerlist"><h4><span>'+esc(T.multiSellerHdr)+'</span><span class="multi-pill">'+qs.length+esc(T.sellersSuffix)+'</span></h4>'+itemsHtml+'</div>';
}}

function addLabel(id){{return ic(seen(id)?'check':'plus')+esc(seen(id)?T.remCmpBtn:T.addCmpBtn)+' ('+compared.length+'/3)'}}
function ticketHtml(r){{
 const fly=r.fly_min||0, tot=r.total_min||(fly+(r.wait_min||0))||0;
 const wait=r.wait_min!=null?r.wait_min:(tot>fly?tot-fly:0);
 const pct=tot>0&&fly>0?Math.max(0,Math.min(100,fly*100/tot)):null;
 const meta=(k,v,cls='')=>v?'<dt class="'+cls+'">'+esc(k)+'</dt><dd>'+v+'</dd>':'';
 const startPass=r.is_rt&&r.ret_end&&r.ret_end!==r.start?(r.start+'/'+r.ret_end):r.start;
 const startCity=r.is_rt&&r.ret_end&&r.ret_end!==r.start?(cityShort(r.start)+'/'+cityShort(r.ret_end)):cityFull(r.start);
 const endPass=r.is_rt&&r.ret_start&&r.ret_start!==r.end?(r.end+'/'+r.ret_start):r.end;
 const endCity=r.is_rt&&r.ret_start&&r.ret_start!==r.end?(cityShort(r.end)+'/'+cityShort(r.ret_start)):cityFull(r.end);
 const links=(r.ticket_links||[]).filter(lk=>safeUrl(lk.url)).map(lk=>'<a class="booklink" href="'+esc(lk.url)+'" target="_blank" rel="noopener noreferrer">'+esc(lk.label)+(lk.price?' · '+esc(lk.price):'')+' '+ic('open')+'</a>').join('');
 const barBlock=pct!=null?'<div class="bar" aria-hidden="true"><span class="airbar" style="width:'+pct.toFixed(2)+'%">'+(pct>=22?esc(T.flyLbl)+Math.round(pct)+'%':'')+'</span><span class="laybar" style="flex:1">'+(100-pct>=22?esc(T.waitLbl)+(100-Math.round(pct))+'%':'')+'</span></div><div class="meterkey"><span>'+esc(T.flyLbl+dur(fly))+'</span><span>'+esc(T.waitLbl+dur(wait))+'</span></div>':'';
 const visaTxt=r.visa_note||T.noAlert;
 const bagEstHtml=r.bag_fee_status==='ESTIMATED'?'<b>'+money(r.est_bag)+'</b> ('+esc(r.bag_fee_note)+')':esc(r.bag_fee_note);
 const buffHtml=r.buff_min!=null?'<b class="'+(r.buff_min<120?'red':'good')+'">'+esc(fmtBuff(r.buff_min))+'</b>':'';
 const tierHtml='<span class="flag '+(r.is_l3?'good':'')+'">'+ic(r.is_l3?'ok':'info')+esc(r.tier+' · '+r.seller_type)+'</span>';
 const retSummary=r.is_rt&&r.ret_dep?'<span>'+esc(T.retShort+' '+fmtDate(r.ret_dep,true)+' → '+fmtDate(r.ret_arr,true))+'</span>':'';
 const hcPill=r.hidden_city?'<span class="hc-badge">'+esc(T.hcBadge)+'</span>':'';
 const heldReason=r.reasons&&r.reasons.length?meta(T.mHeld,'<span class="red">'+esc(r.reasons.join(' · '))+'</span>','errtag'):'';
 return '<div class="ticket"><div class="detailbody">'+
 '<div class="pass">'+mapSvg+arcSvg+'<div class="port"><b>'+esc(startPass)+'</b><small>'+esc(startCity)+'</small></div><div class="port"><b>'+esc(endPass)+'</b><small>'+esc(endCity)+'</small></div></div>'+
 '<h3 class="triptitle">'+esc(startCity+' '+startPass)+' '+ic(r.is_rt?'swap':'arrow')+' '+esc(endCity+' '+endPass)+' '+hcPill+'</h3>'+
 '<div class="summary"><span>'+esc(fmtDate(r.dep_local,false)+' '+T.depWord)+'</span><span>'+esc(fmtDate(r.arr_local,false)+' '+T.arrWord)+'</span>'+retSummary+'<b>'+esc(T.totalLbl+dur(tot||null))+'</b></div>'+
 barBlock+
 '<div class="subtopic">'+esc(T.segHeading)+'<small>'+esc(T.segSub)+'</small></div>'+renderNodes(r)+
 '<dl class="meta">'+
 heldReason+
 meta(T.mTier,tierHtml,r.is_l3?'oktag':'')+
 meta(T.mStruct,esc(r.structure))+
 meta(T.mBag,'<span class="'+(r.hidden_city?'red':'')+'">'+esc(r.baggage)+'</span>',r.hidden_city?'errtag':'')+
 (r.bag_fee_status==='ESTIMATED'||r.bag_fee_status==='FORBIDDEN_HIDDEN_CITY'?meta(T.mBagEst,bagEstHtml,r.hidden_city?'errtag':''):'')+
 meta(T.mVisa,'<span class="'+(r.has_visa_warn?'warn':'good')+'">'+esc(visaTxt)+'</span>',r.has_visa_warn?'attn':'oktag')+
 (r.direct_note?meta(T.mDirect,esc(r.direct_note)):'')+
 (buffHtml?meta(T.mBuffer,buffHtml):'')+
 '</dl>'+
 renderOffersBlock(r)+
 '<div class="src"><div class="src-fare"><strong>'+money(r.price)+'</strong><span>'+esc(r.seller)+'</span></div><div class="src-links">'+links+'</div></div>'+
 '<details><summary>'+esc(T.moreSrc)+'</summary><p>'+esc(r.route)+' · '+esc(r.flights||'-')+'</p><p>'+esc(r.board_label)+' #'+r.rank+' · '+esc(r.tier)+' · '+esc(r.seller)+'</p></details>'+
 '</div><div class="overflow-guide"></div>'+
 '<div class="actionbar"><button class="btn jumpmeta" data-go="meta">'+esc(T.jumpMeta)+' '+ic('down')+'</button><button class="btn outline addMain" data-go="add" data-id="'+esc(r.uid)+'">'+addLabel(r.uid)+'</button><button class="btn dark seeMain" data-go="vs" '+(compared.length?'':'hidden style="display:none"')+'>'+esc(T.seeCmpBtn)+'</button></div></div>';
}}

function showDetail(openModal){{
 const r=ALL.get(selected);
 const rk=r?(rankMap.get(r.uid)||r.rank):'';
 $('pos').innerHTML=r?(esc(T.rankFmt)+rk+esc(T.rankSuffix)+' <b>'+money(r.price)+'</b>'):'';
 $('insBody').innerHTML=!compact.matches?(r?ticketHtml(r):'<div class="tipempty">'+esc(T.detailEmpty)+'</div>'):'';
 if(compact.matches&&openModal&&r){{
  $('mobilebody').innerHTML=ticketHtml(r);
  $('mTitle').textContent=T.detailPrefix+moneyTxt(r.price);
  openDlg($('mobile'));
 }}
}}

function refreshButtons(){{
 $('vsBtn').innerHTML=ic('vs')+esc(T.addCmp)+' '+compared.length+'/3';
 document.querySelectorAll('.plus').forEach(el=>{{
  const on=seen(el.dataset.id);
  el.classList.toggle('added',on);el.setAttribute('aria-pressed',String(on));
  el.title=on?T.remCmpBtn:T.addCmpBtn;el.innerHTML=ic(on?'check':'plus');
 }});
 document.querySelectorAll('.addMain').forEach(el=>{{el.innerHTML=addLabel(el.dataset.id);el.classList.toggle('active',seen(el.dataset.id))}});
 document.querySelectorAll('.seeMain').forEach(el=>{{el.hidden=!compared.length;el.style.display=compared.length?'flex':'none'}});
}}

function compareUI(){{
 const a=compared.map(id=>ALL.get(id)).filter(Boolean);
 $('cmpTitle').textContent=T.cmpTitle+' '+a.length+'/3';
 $('clearVs').disabled=!a.length;
 if(!a.length){{$('vsTable').innerHTML='<div class="tipempty"><h3>'+esc(T.cmpEmptyTitle)+'</h3><p>'+esc(T.cmpEmptyDesc)+'</p></div>';return}}
 const minOf=k=>{{const vs=a.map(r=>r[k]).filter(v=>typeof v==='number');return vs.length?Math.min(...vs):null}};
 const tr=(lbl,fn,winKey)=>{{
  const best=winKey?minOf(winKey):null;
  return '<tr><th scope="row">'+esc(lbl)+'</th>'+a.map(r=>'<td class="'+(a.length>1&&best!=null&&r[winKey]===best?'win':'')+'">'+fn(r)+'</td>').join('')+'</tr>';
 }};
 const cheap=minOf('price');
 const C=T.cmpRows;
 const fmtStopsCell=r=>{{
  const stN=r.stops_total!=null?r.stops_total:r.stops;
  if(!stN)return esc(T.nonstop);
  const stLbl=stN===1?T.stop1:(stN+T.stopsN);
  const viaStr=(r.via||[]).join(' / ');
  return esc(stLbl+' · '+dur(r.wait_min))+(viaStr?'<br><small>'+esc(viaStr)+'</small>':'');
 }};
 $('vsTable').innerHTML='<p class="note">'+esc(a.length===1?T.cmpHint1:T.cmpHintN)+'</p><div class="scrolltab"><table class="comparetable" style="--n:'+a.length+'"><tbody>'+
 tr(C.route,r=>'<div class="cmphead"><b>'+esc(routeHeadline(r))+'</b><button class="remove" data-go="remove" data-id="'+esc(r.uid)+'" aria-label="'+esc(T.removeLbl)+'">'+ic('x')+'</button></div><small>'+esc(r.route)+' · '+esc(r.board_label)+'</small>')+
 tr(C.price,r=>{{const diffP=(cheap!=null&&r.price!=null)?Math.round(r.price)-Math.round(cheap):0;return '<b class="fareval">'+money(r.price)+'</b>'+(a.length>1&&diffP>0?(' <small>+'+money(diffP)+'</small>'):'')}},'price')+
 tr(C.est_bag,r=>r.hidden_city?'<span class="hc-badge">'+esc(T.hcBadge)+'</span>':money(r.est_bag),'est_bag')+
 tr(C.dep,r=>esc(r.dep_local))+
 tr(C.arr,r=>esc(r.arr_local)+(r.is_rt&&r.ret_arr?'<br><small>'+esc(T.retShort+': '+r.ret_dep+' → '+r.ret_arr)+'</small>':''))+
 tr(C.total,r=>esc(dur(r.total_min)),'total_min')+
 tr(C.fly,r=>esc(dur(r.fly_min)),'fly_min')+
 tr(C.stops,fmtStopsCell,'wait_min')+
 (a.some(r=>r.buff_min!=null)?tr(C.buff,r=>r.buff_min!=null?'<b class="'+(r.buff_min<120?'red':'good')+'">'+esc(fmtBuff(r.buff_min))+'</b>':'-'):'')+
 tr(C.flights,r=>esc(r.flights||'-'))+
 tr(C.tier,r=>esc(r.tier+' · '+r.seller_type))+
 tr(C.seller,r=>esc(r.seller)+((r.quotes||[]).length>=2?' <span class="multi-pill">'+(r.quotes.length)+esc(T.sellersSuffix)+'</span>':''))+
 tr(C.bag,r=>esc(r.baggage))+
 tr(C.visa,r=>flagHtml(r)+'<br><small>'+esc(r.visa_note||T.noAlert)+'</small>')+
 '</tbody></table></div>';
}}
function openVS(){{$('msg').textContent='';if($('mobile').open)$('mobile').close();compareUI();openDlg($('compare'))}}
function changeCompare(id){{
 const exist=findComparedId(id);
 if(exist)compared=compared.filter(x=>x!==exist);
 else if(compared.length>=3){{openVS();const p=$('vsTable').querySelector('p');if(p)p.textContent=T.cmpFull;return}}
 else compared.push(id);
 refreshButtons();
 if($('compare').open)compareUI();
 else if(!$('mobile').open)flash((seen(id)?T.toastAdd:T.toastRem)+' ('+compared.length+'/3)');
}}

function formFill(f){{
 const sellers=[...new Set((BOARDS[board]||[]).flatMap(r=>[r.seller,...(r.quotes||[]).map(q=>q.seller)]).filter(Boolean))].sort();
 const hasHc=(BOARDS[board]||[]).some(r=>r.hidden_city);
 const sel=(lbl,id,opts,val)=>'<label class="field">'+esc(lbl)+'<select id="f-'+id+'">'+opts.map(([v,l])=>'<option value="'+esc(v)+'" '+(v===val?'selected':'')+'>'+esc(l)+'</option>').join('')+'</select></label>';
 const ck=(id,lbl)=>'<label class="chk"><input type="checkbox" id="f-'+id+'" '+(f[id]?'checked':'')+'>'+esc(lbl)+'</label>';
 $('form').innerHTML='<label class="field">'+esc(T.fMax)+'<input type="number" min="0" step="any" placeholder="'+esc(T.fAny)+'" id="f-max" inputmode="decimal" value="'+esc(f.max)+'"></label>'+
  sel(T.fStops,'stops',T.fStopsOpts,f.stops)+
  sel(T.fSeller,'seller',[['',T.fAllSellers],...sellers.map(s=>[s,s])],f.seller)+
  ck('l3',T.fL3)+ck('direct',T.fDirect)+ck('zerovisa',T.fZeroVisa)+ck('noself',T.fNoSelf)+ck('bag',T.fBag)+
  (hasHc?ck('nohc',T.fNoHc):'')+
  '<p class="note">'+esc(T.fNote)+'</p>';
 updateN();
}}
function formRead(){{
 const r=initialFilters();
 for(const k in r){{const el=$('f-'+k);if(el)r[k]=el.type==='checkbox'?el.checked:el.value}}
 return r;
}}
function updateN(){{
 const res=getFiltered(formRead()).filter(x=>!day||x.dep_date===day);
 $('showN').textContent=T.fShowPrefix+res.length+T.fShowSuffix;
 $('showN').disabled=!$('f-max').validity.valid;
}}

function renderChart(){{
 if(!HIST||HIST.length<2)return;
 const W=840,H=224,padL=64,padR=42,padT=28,padB=38;
 const allV=HIST.flatMap(p=>p.l3!=null?[p.lowest,p.l3]:[p.lowest]);
 const minV=Math.min(...allV)*0.96, maxV=Math.max(...allV)*1.04, span=Math.max(1,maxV-minV);
 const px=i=>padL+(i/Math.max(1,HIST.length-1))*(W-padL-padR);
 const py=v=>H-padB-((v-minV)/span)*(H-padT-padB);
 const poly=HIST.map((p,i)=>px(i).toFixed(1)+','+py(p.lowest).toFixed(1)).join(' ');
 const l3Pts=HIST.map((p,i)=>p.l3!=null?{{i,v:p.l3,ts:p.ts}}:null).filter(Boolean);
 const l3Line=l3Pts.length>=2?'<polyline fill="none" stroke="#008975" stroke-width="2.4" stroke-dasharray="5,4" points="'+l3Pts.map(q=>px(q.i).toFixed(1)+','+py(q.v).toFixed(1)).join(' ')+'"/>':'';
 const l3Dots=l3Pts.length>=1?l3Pts.map(q=>'<circle cx="'+px(q.i).toFixed(1)+'" cy="'+py(q.v).toFixed(1)+'" r="4.5" fill="#008975" stroke="#fff" stroke-width="1.5"><title>'+esc(T.legL3)+' '+esc(q.ts)+': '+money(q.v)+'</title></circle>').join(''):'';
 const step=Math.max(1,Math.ceil(HIST.length/8));
 const dots=HIST.map((p,i)=>{{
  const x=px(i).toFixed(1),yNum=py(p.lowest),y=yNum.toFixed(1);
  const nearLast=(i!==0&&i!==HIST.length-1&&(HIST.length-1-i)<Math.max(1,Math.ceil(step*0.6)));
  const show=(i===0||i===HIST.length-1||(!nearLast&&i%step===0));
  const nearL3=(p.l3!=null&&p.l3>p.lowest&&Math.abs(yNum-py(p.l3))<20);
  const rawLy=nearL3?(yNum+17):(yNum-10);
  const ly=Math.max(padT+10,Math.min(H-padB-10,rawLy)).toFixed(1);
  return '<circle cx="'+x+'" cy="'+y+'" r="5" fill="#006859" stroke="#fff" stroke-width="2"><title>'+esc(p.ts)+': '+money(p.lowest)+'</title></circle>'+(show?'<text x="'+x+'" y="'+ly+'" text-anchor="middle" font-size="11.5" font-weight="700" fill="#10192d">'+money(p.lowest)+'</text><text x="'+x+'" y="'+(H-10)+'" text-anchor="middle" font-size="10.5" fill="#506174">'+esc(p.ts.slice(0,10))+'</text>':'');
 }}).join('');
 const legend='<div class="chartleg"><span><i></i>'+esc(T.legLow)+'</span>'+(l3Pts.length>=1?'<span><i class="l3"></i>'+esc(T.legL3)+'</span>':'')+'</div>';
 $('chartSvg').innerHTML=legend+'<svg viewBox="0 0 '+W+' '+H+'" style="width:100%;height:auto"><line x1="'+padL+'" y1="'+padT+'" x2="'+padL+'" y2="'+(H-padB)+'" stroke="#cbd5e1"/><line x1="'+padL+'" y1="'+(H-padB)+'" x2="'+(W-padR)+'" y2="'+(H-padB)+'" stroke="#cbd5e1"/>'+l3Line+l3Dots+'<polyline fill="none" stroke="#006859" stroke-width="3" points="'+poly+'"/>'+dots+'</svg>';
}}

function resetBoard(){{day='';search='';filter=initialFilters();sort='price';$('search').value='';$('sort').value='price';render(true)}}
function pickRow(id){{
 if(!ALL.has(id))return;
 document.querySelectorAll('#rows .selected').forEach(x=>{{x.classList.remove('selected');x.querySelector('.hit')?.setAttribute('aria-pressed','false')}});
 selected=id;
 const el=document.querySelector('[data-row="'+CSS.escape(id)+'"]');
 if(el){{el.classList.add('selected');el.querySelector('.hit')?.setAttribute('aria-pressed','true')}}
 showDetail(true);
}}

document.addEventListener('click',ev=>{{
 const btn=ev.target.closest('button[data-go]');
 if(!btn)return;
 const {{go,id,d}}=btn.dataset;
 switch(go){{
  case 'close':btn.closest('dialog')?.close();break;
  case 'board':if(btn.dataset.board&&btn.dataset.board!==board){{board=btn.dataset.board;resetBoard()}}break;
  case 'date':{{day=d||'';render(true);const nb=$('dates').querySelector('[data-d="'+CSS.escape(day)+'"]');if(nb)nb.focus({{preventScroll:true}});break;}}
  case 'pick':pickRow(id);break;
  case 'meta':{{
   const box=btn.closest('.ticket')?.querySelector('.detailbody'),meta=box?.querySelector('.meta');
   if(!box||!meta)break;
   if(box.scrollTop>0&&box.scrollTop+box.clientHeight>=box.scrollHeight-4)box.scrollTop=0;
   else box.scrollTop=box.scrollTop+meta.getBoundingClientRect().top-box.getBoundingClientRect().top-8;
   break;
  }}
  case 'more':$('more')?.remove();$('rows').insertAdjacentHTML('beforeend',showing.slice(shownMax,shownMax+60).map(rowHtml).join(''));shownMax+=60;appendMore();break;
  case 'filters':formFill(filter);openDlg($('tools'));break;
  case 'apply':filter=formRead();$('tools').close();render(true);break;
  case 'reset-tools':formFill(initialFilters());break;
  case 'reset':resetBoard();break;
  case 'add':case 'remove':changeCompare(id);break;
  case 'clear-vs':compared=[];compareUI();refreshButtons();break;
  case 'vs':openVS();break;
  case 'trend':renderChart();openDlg($('trend'));break;
  case 'verlinks':openDlg($('verlinks'));break;
  case 'about':openDlg($('about'));$('about').querySelector('.modalcontent').scrollTop=0;break;
 }}
}});
document.addEventListener('scroll',e=>{{
 if(!e.target?.classList?.contains('detailbody'))return;
 const box=e.target,btn=box.closest('.ticket')?.querySelector('.jumpmeta');
 if(!btn)return;
 const bottom=box.scrollTop>0&&box.scrollTop+box.clientHeight>=box.scrollHeight-4;
 if(btn.dataset.up===String(bottom))return;
 btn.dataset.up=String(bottom);
 btn.innerHTML=esc(bottom?T.backTop:T.jumpMeta)+' '+ic('down');
}},true);
$('form').addEventListener('input',updateN);
$('form').addEventListener('change',updateN);
$('sort').addEventListener('change',e=>{{sort=e.target.value;render(true)}});
$('search').addEventListener('input',e=>{{search=e.target.value;render(true)}});
$('mobile').addEventListener('close',()=>{{$('mobilebody').replaceChildren()}});
document.querySelectorAll('dialog').forEach(d=>d.addEventListener('click',e=>{{
 if(e.target!==d)return;const r=d.getBoundingClientRect();
 if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)d.close();
}}));
compact.addEventListener('change',()=>{{if($('mobile').open)$('mobile').close();showDetail(false)}});
initSort();render(true);
</script>
</body>
</html>
"""
    out_path.write_text(html_doc, encoding="utf-8")

    pruned_files: list[str] = []
    if keep_latest is not None and int(keep_latest) > 0:
        route_prefix = f"{safe_route}_{file_tag}_"
        ts_suffix_re = re.compile(r"^\d{8}_\d{4}(?:\d{2})?(?:_\d+)?$")
        owner_meta_re = re.compile(r'<meta\s+name="fm-route-id"\s+content="([0-9a-f]+)"', re.I)
        title_re = re.compile(r"<title>(.*?)</title>", re.I | re.S)
        is_legacy_trunc_boundary = len(safe_route) >= 40
        expected_titles = {f"Flight Monitor · {route_label}", f"机票比价交互看板 · {route_label}"}

        def _matches_owned_html(p: Path) -> bool:
            if not p.is_file() or p.is_symlink() or not p.name.startswith(route_prefix):
                return False
            if not ts_suffix_re.fullmatch(p.stem[len(route_prefix):]):
                return False
            try:
                with p.open("r", encoding="utf-8", errors="ignore") as fh:
                    head = fh.read(2048)
                m_own = owner_meta_re.search(head)
                if m_own:
                    return m_own.group(1).lower() == route_owner_id
                if is_legacy_trunc_boundary:
                    # Legacy pre-N14 exports truncated long routes at 40 chars without fm-route-id; preserve ambiguous legacy files.
                    return False
                m_title = title_re.search(head)
                if m_title:
                    t_val = html_mod.unescape(m_title.group(1)).strip()
                    if t_val.startswith(("Flight Monitor · ", "机票比价交互看板 · ")) and t_val not in expected_titles:
                        return False
            except OSError:
                return False
            return True

        existing_html = sorted(
            [p for p in exports_dir.glob("*.html") if _matches_owned_html(p)],
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        for old_p in existing_html[int(keep_latest):]:
            if old_p.resolve() == out_path.resolve():
                continue
            try:
                old_p.unlink()
                pruned_files.append(old_p.name)
            except OSError:
                pass

    return {
        "html_path": str(out_path),
        "filename": filename,
        "lang": norm_lang,
        "display_currency": eff_ccy,
        "viewer_version": "unified-workbench-v1.1",
        "items_count": len(items_data),
        "archive_count": len(archive_items),
        "eligible_count": eligible_count,
        "held_count": held_count,
        "quotes_count": quotes_count,
        "has_trend_chart": len(hist_pts) >= 2,
        "verification_links_included": bool(ver_panel_html),
        "bytes": out_path.stat().st_size,
        "pruned_old_exports": pruned_files,
    }
