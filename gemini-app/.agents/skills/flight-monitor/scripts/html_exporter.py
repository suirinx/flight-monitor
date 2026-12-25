"""Zero-dependency single-file offline interactive HTML fare viewer exporter (--lang en|zh).

Adopts the responsive two-pane offline fare-viewer format (strict offline CSP,
inline SVG icons/boarding-pass map, date ribbon, 4-tab view, multi-filter modal,
side-by-side 3-itinerary comparison modal, same-flight multi-seller quote drawer,
and optional browser cross-check direct links modal).
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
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
    is_hidden_city_itinerary,
    localize_cny_text_to_currency,
    localize_structure_text,
    localize_visa_note,
    resolve_display_currency,
)
from time_gate import load_airports, parse_dt_to_utc

_ZH_AIRPORT_NAMES: dict[str, str] = {
    "ADB": "伊兹密尔", "ALA": "阿拉木图", "ALC": "阿利坎特", "AMD": "艾哈迈达巴德",
    "AMS": "阿姆斯特丹", "ANR": "安特卫普", "ARN": "斯德哥尔摩", "ASB": "阿什哈巴德",
    "ATH": "雅典", "AUH": "阿布扎比", "AZN": "安集延", "BAH": "巴林",
    "BBU": "布加勒斯特", "BCN": "巴塞罗那", "BDS": "布林迪西", "BEG": "贝尔格莱德",
    "BER": "柏林", "BGY": "贝加莫", "BHD": "贝尔法斯特", "BHK": "布哈拉",
    "BHX": "伯明翰", "BIO": "毕尔巴鄂", "BKK": "曼谷", "BLQ": "博洛尼亚",
    "BLR": "班加罗尔", "BOM": "孟买", "BRI": "巴里", "BRS": "布里斯托尔",
    "BRU": "布鲁塞尔", "BSZ": "比什凯克", "BUD": "布达佩斯", "BVA": "博韦",
    "CAI": "开罗", "CAN": "广州", "CCU": "加尔各答", "CDG": "巴黎戴高乐",
    "CGK": "雅加达", "CGO": "郑州", "CIA": "罗马钱皮诺", "CIT": "奇姆肯特",
    "CKG": "重庆", "CPH": "哥本哈根", "CRL": "沙勒罗瓦", "CSX": "长沙",
    "CTA": "卡塔尼亚", "CTU": "成都双流", "DAC": "达卡", "DEL": "德里",
    "DMK": "曼谷廊曼", "DMM": "达曼", "DOH": "多哈", "DTM": "多特蒙德",
    "DUB": "都柏林", "DXB": "迪拜", "EDI": "爱丁堡", "ESB": "安卡拉",
    "EVN": "埃里温", "FCO": "罗马", "FMM": "梅明根", "FOC": "福州",
    "FRA": "法兰克福", "GDN": "格但斯克", "GLA": "格拉斯哥", "GMP": "首尔金浦",
    "GOA": "热那亚", "GUW": "阿特劳", "GVA": "日内瓦", "GYD": "巴库",
    "HAM": "汉堡", "HAN": "河内", "HEL": "赫尔辛基", "HGH": "杭州",
    "HHN": "哈恩", "HKG": "香港", "HKT": "普吉", "HND": "东京羽田",
    "HYD": "海得拉巴", "ICN": "首尔仁川", "IST": "伊斯坦布尔", "JED": "吉达",
    "JFK": "纽约肯尼迪", "KIX": "大阪关西", "KMG": "昆明", "KRK": "克拉科夫",
    "KTW": "卡托维兹", "KUL": "吉隆坡", "KWI": "科威特", "LAX": "洛杉矶",
    "LCA": "拉纳卡", "LGW": "伦敦盖特威克", "LHR": "伦敦希思罗", "LIN": "米兰利纳特",
    "LIS": "里斯本", "LPL": "利物浦", "LTN": "伦敦卢顿", "LUX": "卢森堡",
    "LYS": "里昂", "MAD": "马德里", "MAN": "曼彻斯特", "MCT": "马斯喀特",
    "MLA": "马耳他", "MNL": "马尼拉", "MUC": "慕尼黑", "MXP": "米兰马尔彭萨",
    "NAP": "那不勒斯", "NGB": "宁波", "NKG": "南京", "NNY": "南阳",
    "NQZ": "阿斯塔纳", "NRT": "东京成田", "OPO": "波尔图", "ORK": "科克",
    "ORY": "巴黎奥利", "OSL": "奥斯陆", "OTP": "布加勒斯特", "PEK": "北京首都",
    "PFO": "帕福斯", "PKX": "北京大兴", "PMI": "帕尔马", "PMO": "巴勒莫",
    "PRG": "布拉格", "PSA": "比萨", "PVG": "上海浦东", "RMO": "基希讷乌",
    "RUH": "利雅得", "SAW": "伊斯坦布尔萨比哈", "SCO": "阿克套", "SEN": "伦敦绍森德",
    "SGN": "胡志明市", "SHA": "上海虹桥", "SHJ": "沙迦", "SIN": "新加坡",
    "SKG": "塞萨洛尼基", "SKP": "斯科普里", "SOF": "索非亚", "STN": "伦敦斯坦斯特德",
    "SUF": "拉梅齐亚", "SVO": "莫斯科", "SZX": "深圳", "TAO": "青岛",
    "TAS": "塔什干", "TBS": "第比利斯", "TFS": "特内里费", "TFU": "成都天府",
    "TIA": "地拉那", "TPE": "台北桃园", "TRF": "桑讷菲尤尔", "TRN": "都灵",
    "TSF": "特雷维索", "URC": "乌鲁木齐", "VCE": "威尼斯", "VIE": "维也纳",
    "VLC": "瓦伦西亚", "WAW": "华沙", "WMI": "华沙莫德林", "WNZ": "温州",
    "WRO": "弗罗茨瓦夫", "WUH": "武汉", "XIY": "西安", "XMN": "厦门",
    "ZRH": "苏黎世",
}


def _esc(val: Any) -> str:
    return html_mod.escape("" if val is None else str(val), quote=True)


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(Decimal(str(val)))
    except (InvalidOperation, ValueError):
        return None


def _safe_href(u: Any) -> str:
    s = str(u or "").strip()
    return s if s.startswith(("https://", "http://")) else ""


def _safe_js_json(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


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
    # Strip trailing parenthetical carrier notes for cleaner platform grouping
    base = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    return base or s or "OTA"


def _split_route_title(route_label: str) -> list[str]:
    txt = str(route_label or "").strip()
    for sep in ("⇄", "→", "↔", "->", "—", "–"):
        if sep in txt:
            parts = [p.strip() for p in txt.split(sep, 1) if p.strip()]
            if len(parts) == 2:
                return parts
    if "-" in txt and len(txt.split("-")) == 2 and all(len(p.strip()) <= 16 for p in txt.split("-")):
        parts = [p.strip() for p in txt.split("-", 1) if p.strip()]
        if len(parts) == 2:
            return parts
    return [txt or "Flight Deals"]


def _format_local_dt(val: Any) -> str:
    s = str(val or "").strip().replace("T", " ")
    return s[:16] if len(s) >= 16 else s


def _extract_deadline_from_config(cfg: dict[str, Any] | None, is_en: bool) -> tuple[list[Any], datetime | None]:
    if not isinstance(cfg, dict):
        return ["", "", False], None
    candidates: list[dict[str, Any]] = []
    for leg in reversed(cfg.get("legs") or []):
        if isinstance(leg, dict) and isinstance(leg.get("arrival_window"), dict):
            candidates.append(leg["arrival_window"])
    if isinstance(cfg.get("arrival_window"), dict):
        candidates.append(cfg["arrival_window"])
    for aw in candidates:
        end_s = str(aw.get("end") or aw.get("latest_local") or "").strip()
        if end_s:
            tz_s = str(aw.get("tz") or "Asia/Shanghai").strip()
            incl = bool(aw.get("include_end", aw.get("inclusive", False)))
            tz_lbl = (
                ("Beijing Time" if is_en else "北京时间")
                if tz_s == "Asia/Shanghai"
                else tz_s
            )
            try:
                dl_utc = parse_dt_to_utc(end_s, tz_s)
            except Exception:
                dl_utc = None
            return [end_s, tz_lbl, incl], dl_utc
    return ["", "", False], None


def _extract_dates_from_config(cfg: dict[str, Any] | None) -> list[str]:
    out: set[str] = set()
    if not isinstance(cfg, dict):
        return []
    legs = cfg.get("legs") or []
    wins: list[Any] = []
    if legs and isinstance(legs[0], dict):
        wins.extend(legs[0].get("departure_windows") or [])
    if isinstance(cfg.get("departure_windows"), list):
        wins.extend(cfg["departure_windows"])
    for w in wins:
        if not isinstance(w, dict):
            continue
        s = str(w.get("start") or "")[:10]
        e = str(w.get("end") or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
            out.add(s)
            if re.match(r"^\d{4}-\d{2}-\d{2}$", e) and e > s:
                try:
                    d0 = datetime.strptime(s, "%Y-%m-%d").date()
                    d1 = datetime.strptime(e, "%Y-%m-%d").date()
                    delta = (d1 - d0).days
                    if 0 < delta <= 14:
                        for k in range(delta + 1):
                            out.add((d0.fromordinal(d0.toordinal() + k)).isoformat())
                except Exception:
                    pass
    return sorted(out)


def _build_legs_struct(
    raw_legs: list[dict[str, Any]],
    airports: dict[str, dict[str, Any]],
    dl_utc: datetime | None,
) -> dict[str, Any]:
    """Convert internal legs[] into viewer legs[][] with exact UTC durations, waits, cross-airport, and buffer."""
    out_legs: list[list[dict[str, Any]]] = []
    total_fly = 0
    total_wait = 0
    total_dur = 0
    total_stops = 0
    has_cross = False
    has_short_wait = False
    has_self_transfer = False
    all_iatas: set[str] = set()
    last_arr_utc: datetime | None = None
    first_dep_local = ""
    last_arr_local = ""

    for leg in (raw_legs or []):
        segs = leg.get("segments") if isinstance(leg, dict) else (leg if isinstance(leg, list) else [])
        if not segs:
            continue
        leg_out: list[dict[str, Any]] = []
        leg_dep_u: datetime | None = None
        leg_arr_u: datetime | None = None
        seg_utcs: list[tuple[datetime | None, datetime | None]] = []

        for s in segs:
            a = str(s.get("dep_iata") or s.get("a") or "").strip().upper()
            b = str(s.get("arr_iata") or s.get("b") or "").strip().upper()
            if a:
                all_iatas.add(a)
            if b:
                all_iatas.add(b)
            dep_l = _format_local_dt(s.get("dep_local") or s.get("dep") or "")
            arr_l = _format_local_dt(s.get("arr_local") or s.get("arr") or "")
            if not first_dep_local and dep_l:
                first_dep_local = dep_l
            if arr_l:
                last_arr_local = arr_l
            dep_tz = s.get("dep_tz") or ((airports.get(a) or {}).get("tz") if a else None)
            arr_tz = s.get("arr_tz") or ((airports.get(b) or {}).get("tz") if b else None)
            du = au = None
            mins: int | None = None
            try:
                if dep_l and dep_tz:
                    du = parse_dt_to_utc(dep_l, dep_tz)
                if arr_l and arr_tz:
                    au = parse_dt_to_utc(arr_l, arr_tz)
                if du and au:
                    mins = max(0, int((au - du).total_seconds() // 60))
            except Exception:
                pass
            if mins is None and s.get("duration_minutes") is not None:
                try:
                    mins = max(0, int(s["duration_minutes"]))
                except Exception:
                    mins = None
            if mins is not None:
                total_fly += mins
            if du and leg_dep_u is None:
                leg_dep_u = du
            if au:
                leg_arr_u = au
                last_arr_utc = au
            seg_utcs.append((du, au))
            fno = str(s.get("operating_flight_no") or s.get("flight_no") or s.get("no") or "").strip().upper()
            airline = str(s.get("airline") or s.get("carrier") or (fno[:2] if len(fno) >= 2 else "")).strip()
            if s.get("self_transfer") or s.get("self_transfer_after"):
                has_self_transfer = True
            leg_out.append({
                "a": a,
                "b": b,
                "dep": dep_l,
                "arr": arr_l,
                "minutes": mins,
                "no": fno,
                "airline": airline,
            })

        total_stops += max(0, len(leg_out) - 1)
        for j in range(len(leg_out) - 1):
            cur_s = leg_out[j]
            nxt_s = leg_out[j + 1]
            if cur_s["b"] and nxt_s["a"] and cur_s["b"] != nxt_s["a"]:
                has_cross = True
            au_j = seg_utcs[j][1]
            du_n = seg_utcs[j + 1][0]
            wait_m: int | None = None
            if au_j and du_n:
                wait_m = max(0, int((du_n - au_j).total_seconds() // 60))
                total_wait += wait_m
                if wait_m < 90:
                    has_short_wait = True
            cur_s["wait"] = wait_m

        if leg_dep_u and leg_arr_u:
            total_dur += max(0, int((leg_arr_u - leg_dep_u).total_seconds() // 60))
        else:
            total_dur += sum(int(x["minutes"] or 0) for x in leg_out) + sum(int(x.get("wait") or 0) for x in leg_out)

        out_legs.append(leg_out)

    buff: int | None = None
    if dl_utc and last_arr_utc:
        buff = int((dl_utc - last_arr_utc).total_seconds() // 60)

    return {
        "legs": out_legs,
        "stops": total_stops,
        "fly": total_fly if total_fly > 0 else None,
        "wait": total_wait,
        "total": total_dur if total_dur > 0 else (total_fly + total_wait if total_fly > 0 else None),
        "buff": buff,
        "cross": has_cross,
        "short_wait": has_short_wait,
        "self_transfer": has_self_transfer,
        "iatas": all_iatas,
    }


def _classify_kind(
    *,
    stops: int,
    n_legs: int,
    separate: bool,
    purchase_structure: str,
    is_en: bool,
) -> str:
    ps = str(purchase_structure or "").upper()
    if separate or ps.startswith("DIY"):
        return "Separate / Self-Transfer" if is_en else "分票或自转"
    if n_legs >= 2:
        if ps == "OPEN_JAW":
            return "Open-Jaw" if is_en else "开口程"
        return "Round-Trip" if is_en else "往返联程"
    if stops == 0:
        return "Nonstop" if is_en else "直飞"
    return "Single Ticket" if is_en else "单票联程"


def _localize_reason(reason: str, is_en: bool) -> str:
    s = str(reason or "").strip()
    if not s or not is_en:
        return s
    # Replace common Chinese prefixes if any exist in elimination_reason
    s = localize_visa_note(s, "en")
    s = localize_structure_text(s, "en")
    if re.search(r"[\u4e00-\u9fff]", s):
        s = re.sub(r"[\u4e00-\u9fff]+", "Constraint", s)
    return s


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
    cv_targets = plan_obj.get("cross_verify_targets") if isinstance(plan_obj.get("cross_verify_targets"), list) else []
    gf_batches = plan_obj.get("google_flights_batches") if isinstance(plan_obj.get("google_flights_batches"), list) else []
    trip_sched = plan_obj.get("trip_com_interleaved_schedule") if isinstance(plan_obj.get("trip_com_interleaved_schedule"), list) else []
    ver_sections: list[str] = []

    if cv_targets:
        rows_cv: list[str] = []
        row_n = 0
        for tgt in cv_targets[:20]:
            if not isinstance(tgt, dict):
                continue
            kw_p = tgt.get("kiwi_best_cny") or tgt.get("best_cny") or tgt.get("approx_cny")
            kw_disp = to_disp(kw_p) if kw_p is not None else None
            kw_txt = f" · Kiwi ≈ {fmt_money(kw_disp)}" if kw_disp is not None else ""
            sub_legs = tgt.get("exact_date_urls") if isinstance(tgt.get("exact_date_urls"), list) and tgt.get("exact_date_urls") else [tgt]
            for leg_item in sub_legs:
                if not isinstance(leg_item, dict):
                    continue
                rt_lbl = str(leg_item.get("route") or tgt.get("route") or f"{tgt.get('origin', '')}->{tgt.get('destination', '')}").strip()
                dt_lbl = str(leg_item.get("date") or leg_item.get("depart_date") or tgt.get("date") or tgt.get("depart_date") or "").strip()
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
            hubs_b = b.get("hubs") or b.get("airports") or b.get("origins") or b.get("destinations") or []
            hubs_txt = ", ".join(str(h) for h in hubs_b) if isinstance(hubs_b, list) else str(hubs_b)
            b_no = b.get("batch_no") or idx_b
            b_lbl = str(b.get("label") or b.get("route") or (f"Batch #{b_no}" if is_en else f"批次 #{b_no}")).strip()
            links_gb: list[str] = []
            u_main = _safe_href(b.get("google_flights_url") or b.get("url"))
            u_fb = _safe_href(b.get("google_flights_url_fallback") or b.get("url_fallback"))
            if u_main:
                links_gb.append(f'<a class="ver-pill ver-gf" href="{_esc(u_main)}" target="_blank" rel="noopener noreferrer">{"GF Batch" if is_en else "GF 批次直链"}</a>')
            if u_fb and u_fb != u_main:
                links_gb.append(f'<a class="ver-pill ver-fb" href="{_esc(u_fb)}" target="_blank" rel="noopener noreferrer">{"No-Curr Fallback" if is_en else "无币种兜底"}</a>')
            by_date = b.get("google_flights_urls_by_date")
            if isinstance(by_date, dict):
                for d_k, d_u in list(by_date.items())[:6]:
                    su = _safe_href(d_u)
                    if su:
                        links_gb.append(f'<a class="ver-pill ver-dt" href="{_esc(su)}" target="_blank" rel="noopener noreferrer">{_esc(str(d_k))}</a>')
            elif isinstance(by_date, list):
                for entry in by_date[:6]:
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
        "If a Google Flights link shows 'Oops, something went wrong' on a non-CN IP, click the 'No-Curr' fallback link (omits &curr=) and convert at official FX."
        if is_en
        else "提示：若海外/云端 IP 打开带 &curr=CNY 的 Google Flights 报 \"Oops\"，请直接点击旁边的「无币种兜底」链接加载本地币种再按官方汇率换算。"
    )
    return (
        f'<details class="ver-panel" open>'
        f'<summary>{_esc(vp_title)}</summary>'
        f'<div class="ver-body"><p class="ver-note">{_esc(vp_note)}</p>{"".join(ver_sections)}</div>'
        f"</details>"
    )


def _build_trend_svg(hist_pts: list[dict[str, Any]], *, sym: str, is_en: bool) -> str:
    if len(hist_pts) < 2:
        return ""
    w, h = 540, 150
    pad_l, pad_r, pad_t, pad_b = 54, 24, 22, 28
    all_vals = [p["lowest"] for p in hist_pts] + [p["l3"] for p in hist_pts if p.get("l3") is not None]
    min_v = min(all_vals) * 0.96
    max_v = max(all_vals) * 1.04
    span = max(1.0, max_v - min_v)

    def px(i: int) -> float:
        return pad_l + (i / max(1, len(hist_pts) - 1)) * (w - pad_l - pad_r)

    def py(v: float) -> float:
        return h - pad_b - ((v - min_v) / span) * (h - pad_t - pad_b)

    poly = " ".join(f"{px(i):.1f},{py(p['lowest']):.1f}" for i, p in enumerate(hist_pts))
    l3_pts = [(i, p) for i, p in enumerate(hist_pts) if p.get("l3") is not None]
    l3_svg = ""
    if len(l3_pts) >= 2:
        l3_poly = " ".join(f"{px(i):.1f},{py(p['l3']):.1f}" for i, p in l3_pts)
        l3_svg = (
            f'<polyline fill="none" stroke="#a45709" stroke-width="2" stroke-dasharray="4,3" points="{l3_poly}"/>'
            + "".join(
                f'<circle cx="{px(i):.1f}" cy="{py(p["l3"]):.1f}" r="3.2" fill="#a45709">'
                f'<title>L3 {_esc(p["ts"])}: {_esc(sym)}{p["l3"]:,.0f}</title></circle>'
                for i, p in l3_pts
            )
        )
    step = max(1, (len(hist_pts) + 5) // 6)
    dots = "".join(
        f'<circle cx="{px(i):.1f}" cy="{py(p["lowest"]):.1f}" r="4" fill="#008975" stroke="#fff" stroke-width="1.5">'
        f'<title>{_esc(p["ts"])}: {_esc(sym)}{p["lowest"]:,.0f}</title></circle>'
        + (
            f'<text x="{px(i):.1f}" y="{py(p["lowest"]) - 8:.1f}" text-anchor="middle" font-size="10" font-weight="700" fill="#006859">{_esc(sym)}{p["lowest"]:,.0f}</text>'
            f'<text x="{px(i):.1f}" y="{h - 8}" text-anchor="middle" font-size="9.5" fill="#506174">{_esc(p["ts"][5:10])}</text>'
            if (i == 0 or i == len(hist_pts) - 1 or i % step == 0)
            else ""
        )
        for i, p in enumerate(hist_pts)
    )
    leg_low = "Lowest" if is_en else "最低价"
    leg_l3 = "L3 Verified" if is_en else "L3 实核"
    legend = (
        f'<g font-size="10" font-weight="600">'
        f'<line x1="{w - 170}" y1="10" x2="{w - 154}" y2="10" stroke="#008975" stroke-width="2.5"/>'
        f'<text x="{w - 150}" y="13" fill="#006859">{_esc(leg_low)}</text>'
        + (
            f'<line x1="{w - 92}" y1="10" x2="{w - 76}" y2="10" stroke="#a45709" stroke-width="2" stroke-dasharray="4,3"/>'
            f'<text x="{w - 72}" y="13" fill="#a45709">{_esc(leg_l3)}</text>'
            if len(l3_pts) >= 2
            else ""
        )
        + "</g>"
    )
    return (
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;max-height:170px">'
        f'{legend}<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{h - pad_b}" stroke="#d4dde5"/>'
        f'<line x1="{pad_l}" y1="{h - pad_b}" x2="{w - pad_r}" y2="{h - pad_b}" stroke="#d4dde5"/>'
        f'{l3_svg}<polyline fill="none" stroke="#008975" stroke-width="2.5" points="{poly}"/>{dots}</svg>'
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
    """Generate a self-contained single-file offline interactive HTML fare viewer from SQLite ledger."""
    norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
    is_en = norm_lang == "en"
    _st = (lambda s: localize_structure_text(s, "en")) if is_en else (lambda s: s)
    _vn = (lambda s: localize_visa_note(s, "en")) if is_en else (lambda s: s)

    exports_dir.mkdir(parents=True, exist_ok=True)
    ts_bj = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    safe_task_fb = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(task_key)).strip("_") or "flight"
    safe_route = (
        "".join(ch if ch.isalnum() or ch in ("-", "_", "→", "⇄") else "_" for ch in route_label).strip("_")
        or safe_task_fb
    )[:40]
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
    is_exec_basis = str(rs["price_basis"] or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL"
    analytics = json.loads(rs["analytics_json"] or "{}")
    fx_map = _load_fx_map(conn, rid)
    eff_ccy, _, disp_sym = resolve_display_currency(display_currency, fx_map)
    airports = load_airports()

    def _to_disp(val: Any) -> float | None:
        conv = convert_cny_to_display(val, eff_ccy, fx_map)
        return float(conv) if conv is not None else None

    def _fmt_money(v: float | None) -> str:
        if v is None:
            return "N/A"
        return f"{disp_sym}{v:,.0f}" if abs(v - round(v)) < 0.005 else f"{disp_sym}{v:,.2f}"

    if main_mode == "AIRPORT_TOP10":
        main_board_lbl = "Airport TOP10" if is_en else "出发机场 TOP10"
    elif main_mode == "ITINERARY_TOP5":
        main_board_lbl = "Main TOP5" if is_en else "主榜 TOP5"
    else:
        main_board_lbl = "Main TOP10" if is_en else "主榜 TOP10"

    board_specs = [
        ("main", main_mode, main_board_lbl),
        ("zero_transit", "ZERO_TRANSIT_TOP5", "Zero Transit-Visa TOP5" if is_en else "零待核过境签最优 TOP5"),
        ("checked_bag", "CHECKED_BAG_TOP5", "Checked-Bag TOP5" if is_en else "含托运行李最优 TOP5"),
        ("city_best", "CITY_BEST_TOP10", "Best by Airport TOP10" if is_en else "分机场最优速览 TOP10"),
    ]

    # Index board memberships & top_history fallback rows
    board_by_fkey: dict[str, set[str]] = {}
    board_by_id: dict[str, set[str]] = {}
    top_rows_by_id: dict[str, sqlite3.Row] = {}
    top_direct_note_by_fkey: dict[str, str] = {}
    for b_key, q_mode, _ in board_specs:
        th_rows = conn.execute(
            "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC",
            (rid, q_mode),
        ).fetchall()
        for r in th_rows:
            it_id = str(r["itinerary_id"])
            fkey = str(r["flight_set_key"] or it_id)
            board_by_fkey.setdefault(fkey, set()).add(b_key)
            board_by_id.setdefault(it_id, set()).add(b_key)
            if it_id not in top_rows_by_id:
                top_rows_by_id[it_id] = r
            dn = str(r["direct_airline_note"] or "").strip()
            if dn and fkey not in top_direct_note_by_fkey:
                top_direct_note_by_fkey[fkey] = dn

    deadline_info, dl_utc = _extract_deadline_from_config(config, is_en)
    cfg_dates = _extract_dates_from_config(config)

    # Gather all rows from candidate_quotes (full dataset) + any top_history not present in candidate_quotes
    cq_rows = conn.execute(
        "SELECT * FROM candidate_quotes WHERE run_id = ? ORDER BY eligible DESC, CAST(ticket_total_cny AS REAL) ASC",
        (rid,),
    ).fetchall()

    # Build normalized raw records grouped by (eligible_flag, physical flight_set_key)
    grouped: dict[tuple[bool, str], list[dict[str, Any]]] = {}
    seen_ids: set[str] = set()

    def _add_record(
        *,
        eligible: bool,
        it_id: str,
        fkey: str,
        raw_legs: list[dict[str, Any]],
        raw_tks: list[dict[str, Any]],
        purchase_structure: str,
        eff_cny_raw: Any,
        seller_summary: str,
        seller_type_summary: str,
        tier: str,
        visa_raw: str,
        elim_reason: str,
        quoted_at: str,
        orig_ccy: str,
        orig_amt: Any,
        direct_note_raw: str,
    ) -> None:
        if not raw_legs:
            return
        gkey = (eligible, fkey or it_id)
        grouped.setdefault(gkey, []).append({
            "eligible": eligible,
            "itinerary_id": it_id,
            "flight_set_key": fkey,
            "legs": raw_legs,
            "tickets": raw_tks,
            "purchase_structure": purchase_structure,
            "eff_cny_raw": eff_cny_raw,
            "seller_summary": seller_summary,
            "seller_type_summary": seller_type_summary,
            "tier": tier,
            "visa_raw": visa_raw,
            "elim_reason": elim_reason,
            "quoted_at": quoted_at,
            "orig_ccy": orig_ccy,
            "orig_amt": orig_amt,
            "direct_note_raw": direct_note_raw,
        })

    for cq in cq_rows:
        it_id = str(cq["itinerary_id"] or "")
        fkey = str(cq["flight_set_key"] or it_id)
        seen_ids.add(it_id)
        raw_it: dict[str, Any] = {}
        raw_json_s = str(cq["raw_itinerary_json"] or "").strip()
        if raw_json_s:
            try:
                raw_it = json.loads(raw_json_s)
            except Exception:
                raw_it = {}
        th_fb = top_rows_by_id.get(it_id)
        raw_legs = raw_it.get("legs") or (json.loads(th_fb["legs_json"] or "[]") if th_fb is not None else [])
        raw_tks = raw_it.get("tickets") or (json.loads(th_fb["tickets_json"] or "[]") if th_fb is not None else [])
        ps = str(raw_it.get("purchase_structure") or (th_fb["purchase_structure"] if th_fb is not None else "SINGLE") or "SINGLE")
        eff_cny_raw = (cq["executable_known_cny"] or cq["ticket_total_cny"]) if is_exec_basis else cq["ticket_total_cny"]
        _add_record(
            eligible=bool(cq["eligible"]),
            it_id=it_id,
            fkey=fkey,
            raw_legs=raw_legs,
            raw_tks=raw_tks,
            purchase_structure=ps,
            eff_cny_raw=eff_cny_raw,
            seller_summary=str(cq["seller_summary"] or ""),
            seller_type_summary=str(cq["seller_type_summary"] or "OTA"),
            tier=str(cq["effective_tier"] or "DISCOVERED"),
            visa_raw=str(cq["visa_note"] or (th_fb["visa_note"] if th_fb is not None else "") or "").strip(),
            elim_reason=str(cq["elimination_reason"] or "").strip(),
            quoted_at=str(cq["quoted_at_utc"] or rs["beijing_time"] or "")[:16].replace("T", " "),
            orig_ccy=str(cq["primary_currency"] or eff_ccy).strip().upper() or eff_ccy,
            orig_amt=cq["primary_orig_price"],
            direct_note_raw=top_direct_note_by_fkey.get(fkey, ""),
        )

    # Ensure any top_history rows not in candidate_quotes are still included
    for it_id, r in top_rows_by_id.items():
        if it_id in seen_ids:
            continue
        fkey = str(r["flight_set_key"] or it_id)
        raw_legs = json.loads(r["legs_json"] or "[]")
        raw_tks = json.loads(r["tickets_json"] or "[]")
        eff_cny_raw = (r["executable_known_cny"] or r["total_cny"]) if is_exec_basis else r["total_cny"]
        t0 = raw_tks[0] if raw_tks else {}
        _add_record(
            eligible=True,
            it_id=it_id,
            fkey=fkey,
            raw_legs=raw_legs,
            raw_tks=raw_tks,
            purchase_structure=str(r["purchase_structure"] or "SINGLE"),
            eff_cny_raw=eff_cny_raw,
            seller_summary=str(r["seller_summary"] or ""),
            seller_type_summary=str(r["seller_type_summary"] or "OTA"),
            tier=str(r["effective_tier"] or "DISCOVERED"),
            visa_raw=str((r["visa_note"] if "visa_note" in r.keys() else "") or "").strip(),
            elim_reason="",
            quoted_at=str(rs["beijing_time"] or "")[:16],
            orig_ccy=str(t0.get("currency") or eff_ccy).strip().upper() or eff_ccy,
            orig_amt=t0.get("price_orig"),
            direct_note_raw=str(r["direct_airline_note"] or "").strip(),
        )

    viewer_rows: list[dict[str, Any]] = []
    used_iatas: set[str] = set()
    kpi_est_bag_low: float | None = None
    eligible_idx = 0
    held_idx = 0

    # Sort groups: eligible first, then by lowest price ascending
    def _group_sort_key(item: tuple[tuple[bool, str], list[dict[str, Any]]]) -> tuple[int, float]:
        (elig, _), recs = item
        prices = [p for p in (_to_disp(x["eff_cny_raw"]) for x in recs) if p is not None]
        return (0 if elig else 1, min(prices) if prices else float("inf"))

    for (elig, fkey), recs in sorted(grouped.items(), key=_group_sort_key):
        # Sort quotes inside each physical itinerary by display price ascending
        recs_sorted = sorted(
            recs,
            key=lambda x: (_to_disp(x["eff_cny_raw"]) if _to_disp(x["eff_cny_raw"]) is not None else float("inf")),
        )
        lead = recs_sorted[0]
        raw_legs = lead["legs"]
        raw_tks = lead["tickets"]
        leg_info = _build_legs_struct(raw_legs, airports, dl_utc)
        if not leg_info["legs"]:
            continue
        used_iatas.update(leg_info["iatas"])

        desc = describe_itinerary_structure(raw_legs, raw_tks, purchase_structure=lead["purchase_structure"])
        tot_disp_f = _to_disp(lead["eff_cny_raw"])
        tot_cny_dec = Decimal(str(lead["eff_cny_raw"])) if lead["eff_cny_raw"] not in (None, "") else None
        lead_hc = is_hidden_city_itinerary({"tickets": raw_tks, "direct_airline_note": lead["direct_note_raw"]})
        has_bag = (not lead_hc) and has_checked_baggage_included({"tickets": raw_tks})
        if lead_hc:
            bag_est = {
                "bag_fee_status": "FORBIDDEN_HIDDEN_CITY",
                "estimated_bag_addon_cny": None,
                "estimated_with_bag_cny": None,
                "bag_fee_note": "⚠甩尾弃程票严禁托运行李(仅限随身个人小包)",
                "bag_fee_note_en": "⚠ Hidden-city ticket: checked baggage strictly forbidden (personal item only)",
            }
            est_with_bag_disp_f = None
        else:
            bag_est = estimate_checked_bag_addon(
                raw_legs, raw_tks, fx_map, ticket_total_cny=tot_cny_dec, already_checked_bag=has_bag
            )
            est_with_bag_disp_f = _to_disp(bag_est.get("estimated_with_bag_cny"))
            if est_with_bag_disp_f is None:
                est_with_bag_disp_f = tot_disp_f
        if elig and (not lead_hc) and est_with_bag_disp_f is not None:
            if kpi_est_bag_low is None or est_with_bag_disp_f < kpi_est_bag_low:
                kpi_est_bag_low = est_with_bag_disp_f

        separate = bool(
            leg_info["self_transfer"]
            or leg_info["cross"]
            or len(raw_tks) > 1
            or str(lead["purchase_structure"] or "").upper().startswith("DIY")
        )
        kind_lbl = _classify_kind(
            stops=leg_info["stops"],
            n_legs=len(leg_info["legs"]),
            separate=separate,
            purchase_structure=lead["purchase_structure"],
            is_en=is_en,
        )

        # Build same-flight quotes[]
        quotes_out: list[dict[str, Any]] = []
        seen_quote_sigs: set[tuple[Any, ...]] = set()
        any_l3 = False
        any_direct = False
        any_hc = lead_hc
        all_boards: set[str] = set()
        all_boards.update(board_by_fkey.get(fkey, set()))

        for rec in recs_sorted:
            all_boards.update(board_by_id.get(rec["itinerary_id"], set()))
            q_price = _to_disp(rec["eff_cny_raw"])
            q_tks = rec["tickets"]
            q_hc = is_hidden_city_itinerary({"tickets": q_tks, "direct_airline_note": rec["direct_note_raw"]})
            if q_hc:
                any_hc = True
            q_desc = describe_itinerary_structure(rec["legs"], q_tks, purchase_structure=rec["purchase_structure"])
            q_seller = _st(rec["seller_summary"] or "OTA")
            q_platform = _normalize_platform(q_seller)
            q_tier = rec["tier"]
            if q_tier == "BOOKING_CHECKED":
                any_l3 = True
            if rec["seller_type_summary"] == "DIRECT_AIRLINE":
                any_direct = True
            q_bag = _st(q_desc.get("baggage_combined_text") or "") or ("Unverified" if is_en else "待核实")
            q_url = _safe_href(q_desc.get("primary_booking_url"))
            q_sep = bool(len(q_tks) > 1 or str(rec["purchase_structure"] or "").upper().startswith("DIY") or leg_info["self_transfer"])
            q_kind = _classify_kind(
                stops=leg_info["stops"],
                n_legs=len(leg_info["legs"]),
                separate=q_sep,
                purchase_structure=rec["purchase_structure"],
                is_en=is_en,
            )
            q_tags: list[str] = []
            if q_hc:
                q_tags.append("Hidden-City · No Checked Bag" if is_en else "甩尾弃程票·严禁托运")
            if q_tier == "BOOKING_CHECKED":
                q_tags.append("L3 Checkout Verified" if is_en else "L3 预订页实核")
            if rec["seller_type_summary"] == "DIRECT_AIRLINE":
                q_tags.append("Direct Airline" if is_en else "航司直出")
            if rec["elim_reason"]:
                q_tags.append(_localize_reason(rec["elim_reason"], is_en))

            q_amt_num = _safe_float(rec["orig_amt"])
            sig = (round(q_price, 2) if q_price is not None else None, q_seller, q_tier, q_bag, q_url, q_hc)
            if sig in seen_quote_sigs:
                continue
            seen_quote_sigs.add(sig)
            quotes_out.append({
                "price": round(q_price, 2) if q_price is not None else None,
                "seller": q_seller,
                "platform": q_platform,
                "kind": q_kind,
                "bag": q_bag,
                "tier": q_tier,
                "refs": rec["itinerary_id"],
                "tags": q_tags,
                "orig": rec["orig_ccy"],
                "amt": round(q_amt_num, 2) if q_amt_num is not None else rec["orig_amt"],
                "dates": rec["quoted_at"],
                "url": q_url,
                "approx": False,
                "hidden_city": q_hc,
            })
        if lead_hc:
            all_boards.discard("checked_bag")

        # Parts (individual tickets of the lead quote)
        parts_out: list[dict[str, Any]] = []
        for idx_t, tk in enumerate(raw_tks, start=1):
            parts_out.append({
                "label": (f"Ticket {idx_t}: {tk.get('seller') or 'OTA'}" if is_en else f"票{idx_t}：{tk.get('seller') or 'OTA'}"),
                "bag": _st(str(tk.get("baggage_summary") or "")) or ("Unverified" if is_en else "待核实"),
                "seller": str(tk.get("seller") or lead["seller_summary"] or ""),
                "currency": str(tk.get("currency") or eff_ccy),
                "amount": _safe_float(tk.get("orig_sum") or tk.get("price_orig")),
                "url": _safe_href(tk.get("booking_url")),
            })
        if not parts_out:
            parts_out.append({
                "label": lead["seller_summary"] or "OTA",
                "bag": _st(desc.get("baggage_combined_text") or "") or ("Unverified" if is_en else "待核实"),
                "seller": lead["seller_summary"] or "OTA",
                "currency": eff_ccy,
                "amount": round(tot_disp_f, 2) if tot_disp_f is not None else None,
                "url": _safe_href(desc.get("primary_booking_url")),
            })

        # Alerts & Reasons
        alerts: list[str] = []
        if lead_hc:
            alerts.append("Hidden-City (no checked bag)" if is_en else "甩尾弃程票(严禁托运)")
        if leg_info["cross"]:
            alerts.append("Airport change" if is_en else "跨机场换乘")
        if leg_info["short_wait"]:
            alerts.append("Short layover (<90m)" if is_en else "短中转")
        if separate:
            alerts.append("Separate / Self-transfer" if is_en else "分票或自转")
        visa_disp = _vn(lead["visa_raw"])
        if "⚠" in lead["visa_raw"]:
            alerts.append("Transit visa check" if is_en else "过境/入境签待核")
        if not any_l3:
            alerts.append("Unverified checkout" if is_en else "待预订页实核")

        reasons: list[str] = []
        if not elig:
            r_txt = _localize_reason(lead["elim_reason"], is_en) or ("Excluded by rules" if is_en else "不满足筛选条件")
            reasons.append(r_txt)
            held_idx += 1
            ref_code = f"S{held_idx:04d}"
        else:
            eligible_idx += 1
            ref_code = f"R{eligible_idx:04d}"

        segs_flat = [s for leg in leg_info["legs"] for s in leg]
        path_str = " / ".join(
            "–".join([leg[0]["a"]] + [s["b"] for s in leg])
            for leg in leg_info["legs"]
            if leg
        )
        flighttext = " / ".join(s["no"] or "—" for s in segs_flat)
        bag_note_loc = localize_cny_text_to_currency(
            bag_est["bag_fee_note_en"] if is_en else bag_est["bag_fee_note"], eff_ccy, fx_map
        )
        direct_note_loc = localize_cny_text_to_currency(_st(lead["direct_note_raw"]), eff_ccy, fx_map)

        viewer_rows.append({
            "legs": leg_info["legs"],
            "p": round(tot_disp_f, 2) if tot_disp_f is not None else None,
            "price": round(tot_disp_f, 2) if tot_disp_f is not None else None,
            "est_bag": round(est_with_bag_disp_f, 2) if est_with_bag_disp_f is not None else None,
            "bag_fee_status": bag_est["bag_fee_status"],
            "bag_fee_note": bag_note_loc,
            "ccy": eff_ccy,
            "quotes": quotes_out,
            "channel": _normalize_platform(lead["seller_summary"]),
            "kind": kind_lbl,
            "parts": parts_out,
            "stops": leg_info["stops"],
            "buff": leg_info["buff"],
            "total": leg_info["total"],
            "fly": leg_info["fly"],
            "wait": leg_info["wait"],
            "separate": separate,
            "cross": leg_info["cross"],
            "is_l3": any_l3,
            "is_direct": any_direct,
            "has_bag": has_bag,
            "hidden_city": lead_hc,
            "any_hidden_city": any_hc,
            "tier": lead["tier"],
            "boards": sorted(all_boards),
            "visa": visa_disp,
            "direct_note": direct_note_loc,
            "alerts": alerts,
            "reasons": reasons,
            "stamp": lead["quoted_at"],
            "path": path_str,
            "flighttext": flighttext,
            "ref": ref_code,
        })

    # Build localized airport name map (ZERO CJK when is_en=True!)
    names_map: dict[str, str] = {}
    for code in sorted(used_iatas):
        if is_en:
            ap = airports.get(code) or {}
            names_map[code] = str(ap.get("city") or ap.get("name") or code)
        else:
            if code in _ZH_AIRPORT_NAMES:
                names_map[code] = _ZH_AIRPORT_NAMES[code]
            else:
                ap = airports.get(code) or {}
                names_map[code] = str(ap.get("city") or code)

    # Historical price series for SVG trend chart (shown in methodology/analytics modal)
    hist_rows = conn.execute(
        "SELECT beijing_time, lowest_cny, booking_checked_lowest_cny FROM run_summary WHERE task_key = ? ORDER BY run_utc ASC",
        (task_key,),
    ).fetchall()
    hist_pts: list[dict[str, Any]] = []
    for hr in hist_rows:
        lv = _to_disp(hr["lowest_cny"])
        if lv is not None:
            l3v = _to_disp(hr["booking_checked_lowest_cny"])
            hist_pts.append({
                "ts": str(hr["beijing_time"] or "")[:16],
                "lowest": round(lv, 2),
                "l3": round(l3v, 2) if l3v is not None else None,
            })

    from time_gate import normalize_search_mode
    s_mode = normalize_search_mode(analytics.get("search_mode"))
    mode_lbl = (
        {"hybrid": "Hybrid (Rule B)", "browser_only": "Browser-Only (Rule A)", "dual_compare": "Dual-Compare (A+B)"}
        if is_en
        else {"hybrid": "混合模式（规则 B）", "browser_only": "纯浏览器兜底（规则 A）", "dual_compare": "双模式对照（规则 A+B）"}
    )[s_mode]

    low_f = _to_disp(rs["lowest_cny"])
    bc_f = _to_disp(rs["booking_checked_lowest_cny"])
    d_rem = rs["days_remaining"]
    excel_fn = str(rs["excel_filename"] or "").strip()

    # Hero chips
    trip_type_raw = str((config or {}).get("trip_type") or "").upper()
    trip_lbl = (
        {"ONE_WAY": "One-Way", "ROUND_TRIP": "Round-Trip", "OPEN_JAW": "Open-Jaw"}.get(trip_type_raw, "")
        if is_en
        else {"ONE_WAY": "单程", "ROUND_TRIP": "往返", "OPEN_JAW": "开口程"}.get(trip_type_raw, "")
    )
    origin_cnt = len({r["legs"][0][0]["a"] for r in viewer_rows if r["legs"] and r["legs"][0] and not r["reasons"]})
    chips: list[str] = []
    if trip_lbl:
        chips.append(trip_lbl)
    chips.append(main_board_lbl)
    chips.append(eff_ccy)
    if low_f is not None:
        chips.append((f"Lowest {_fmt_money(low_f)}" if is_en else f"最低 {_fmt_money(low_f)}"))
    if bc_f is not None:
        chips.append((f"L3 {_fmt_money(bc_f)}" if is_en else f"L3 实核 {_fmt_money(bc_f)}"))
    if kpi_est_bag_low is not None:
        chips.append((f"+20kg Bag {_fmt_money(kpi_est_bag_low)}" if is_en else f"含20kg托运 ≈ {_fmt_money(kpi_est_bag_low)}"))
    if origin_cnt > 1:
        chips.append(f"{origin_cnt} origin airports" if is_en else f"{origin_cnt} 个出发机场")
    chips.append(mode_lbl)
    if d_rem is not None:
        chips.append(f"{d_rem}d to departure" if is_en else f"距出发 {d_rem} 天")

    # Build methodology & insights HTML for dialog#about
    about_blocks: list[str] = []
    if advice and advice.get("action") and advice["action"] != "INSUFFICIENT_DATA":
        act = str(advice["action"])
        conf = str(advice.get("confidence") or "")
        reason = str((advice.get("reason_en") if is_en else advice.get("reason_zh")) or "")
        cls_a = "adv-buy" if act == "BUY_NOW" else ("adv-soon" if act == "BOOK_SOON" else "adv-wait")
        lbl_a = "Booking-Timing Advice" if is_en else "购票时机建议"
        about_blocks.append(
            f'<div class="banner {cls_a}"><b>{_esc(lbl_a)}: {_esc(act)} · {_esc(conf)}</b><span>{_esc(reason)}</span></div>'
        )
    flex_tip = analytics.get("flex_date_savings") if isinstance(analytics.get("flex_date_savings"), dict) else None
    if flex_tip:
        ftxt = localize_cny_text_to_currency(str((flex_tip.get("tip_en") if is_en else flex_tip.get("tip_zh")) or ""), eff_ccy, fx_map)
        if ftxt:
            about_blocks.append(f'<div class="banner adv-flex"><b>{"Flex-Date Savings" if is_en else "错峰省钱提示"}</b><span>{_esc(ftxt)}</span></div>')

    mc_data = analytics.get("mode_comparison") if isinstance(analytics.get("mode_comparison"), dict) else None
    if mc_data:
        mc_parts: list[str] = []
        for k_cny, lbl_e, lbl_z in (
            ("rule_a_lowest_cny", "Rule A", "规则 A"),
            ("rule_b_lowest_cny", "Rule B", "规则 B"),
            ("rule_b_l3_lowest_cny", "L3 Verified", "L3 实核"),
        ):
            v_disp = _to_disp(mc_data.get(k_cny))
            if v_disp is not None:
                mc_parts.append(f"{lbl_e if is_en else lbl_z}: {_fmt_money(v_disp)}")
        verdict_raw = str((mc_data.get("verdict_en") if is_en else mc_data.get("verdict_zh")) or "").strip()
        if verdict_raw:
            mc_parts.append(localize_cny_text_to_currency(verdict_raw, eff_ccy, fx_map))
        if mc_parts:
            about_blocks.append(
                f'<div class="banner adv-soon"><b>{"Mode A vs Mode B Cross-Check" if is_en else "规则 A vs 规则 B 双模式交叉验真对照"}</b>'
                f'<span>{_esc(" · ".join(mc_parts))}</span></div>'
            )

    gw_sum = analytics.get("nearby_gateway_summary") if isinstance(analytics.get("nearby_gateway_summary"), list) else []
    if gw_sum:
        gw_items: list[str] = []
        arr_s = "->" if is_en else "→"
        for g in gw_sum[:8]:
            if not isinstance(g, dict):
                continue
            gc = str(g.get("gateway") or "").strip().upper()
            if not gc:
                continue
            comb = _to_disp(g.get("combined_flight_est_cny"))
            lh = g.get("long_haul_best") if isinstance(g.get("long_haul_best"), dict) else None
            fd = g.get("feeder_best") if isinstance(g.get("feeder_best"), dict) else None
            if comb is not None:
                g_dir = str(g.get("direction") or "").strip().upper()
                is_origin_gw = (g_dir == "ORIGIN") or (
                    not g_dir
                    and bool(
                        lh
                        and str(lh.get("origin") or "").strip().upper() == gc
                        and str(lh.get("dest") or "").strip().upper() not in ("", gc)
                    )
                )
                lh_b = ""
                lh_v = _to_disp(lh.get("approx_cny")) if lh else None
                if lh and lh_v is not None:
                    lh_o = str(lh.get("origin") or (gc if is_origin_gw else "")).strip().upper()
                    lh_d = str(lh.get("dest") or ("" if is_origin_gw else gc)).strip().upper()
                    lh_rt = f"{lh_o}{arr_s}{lh_d}" if (lh_o and lh_d) else gc
                    lh_b = f"{lh_rt} {_fmt_money(lh_v)}"
                fd_b = ""
                fd_v = _to_disp(fd.get("approx_cny")) if fd else None
                if fd and fd_v is not None:
                    fd_o = str(fd.get("origin") or ("" if is_origin_gw else gc)).strip().upper()
                    fd_d = str(fd.get("dest") or (gc if is_origin_gw else "")).strip().upper()
                    fd_rt = f"{fd_o}{arr_s}{fd_d}" if (fd_o and fd_d) else gc
                    fd_m = (" [HSR]" if is_en else " [高铁]") if str(fd.get("mode") or "").strip().upper() == "HSR" else ""
                    fd_b = f"{fd_rt}{fd_m} {_fmt_money(fd_v)}"
                db = [b for b in ((fd_b, lh_b) if is_origin_gw else (lh_b, fd_b)) if b]
                det = f" ({' + '.join(db)})" if db else ""
                unver = (
                    (" [unverified connection timing]" if is_en else " [⚠独立最低·需核对衔接时间]")
                    if g.get("connection_feasible") is False
                    else ""
                )
                gw_items.append(f"{gc} {_fmt_money(comb)}{det}{unver}")
            elif lh:
                lh_v = _to_disp(lh.get("approx_cny"))
                if lh_v is not None:
                    gw_items.append(f"{gc} {_fmt_money(lh_v)}")
        if gw_items:
            about_blocks.append(
                f'<div class="banner adv-wait"><b>{"Nearby Gateways Ref" if is_en else "周边洲际门户参考"}</b>'
                f'<span>{_esc((" | " if is_en else "｜").join(gw_items))}</span></div>'
            )

    trend_svg = _build_trend_svg(hist_pts, sym=disp_sym, is_en=is_en)
    if trend_svg:
        ct = f"Price History Trend ({eff_ccy})" if is_en else f"历史最低价走势（{eff_ccy}）"
        about_blocks.append(f'<h3>{_esc(ct)}</h3><div class="chart-box">{trend_svg}</div>')

    if is_en:
        about_blocks.append(
            f"<h3>Scope &amp; Methodology</h3>"
            f"<p>Generated locally by Flight Monitor ({_esc(rs['beijing_time'])} UTC+8 · {_esc(mode_lbl)} · Display Currency: {_esc(eff_ccy)}). "
            f"Strictly read-only: never books flights or handles payment credentials.</p>"
            f"<p>Physical itineraries with identical routing, flight numbers, and departure/arrival times are grouped together, displaying the lowest captured fare. "
            f"Click any row to inspect the full timeline, estimated +20kg checked-baggage total, visa notes, and all same-flight platform quotes.</p>"
            f"<h3>Verification &amp; Alerts</h3>"
            f"<p>L3 Checkout Verified (BOOKING_CHECKED) indicates the final checkout page was inspected with screenshot evidence. "
            f"Always verify live seat inventory, transit/entry visa rules, baggage allowance, and final settlement total before purchasing.</p>"
        )
    else:
        about_blocks.append(
            f"<h3>数据口径与分组规则</h3>"
            f"<p>由 Flight Monitor 本地生成（更新时间 {_esc(rs['beijing_time'])} 北京时间 · {_esc(mode_lbl)} · 展示币种 {_esc(eff_ccy)}）。"
            f"严格只查不订不付款，所有价格以航司/平台实时结算页为准。</p>"
            f"<p>同物理航段（航路、航班号及起降时刻一致）的多平台报价自动归并展示最低票面价；点击任意行程即可在右侧查看登机牌式航程时间轴、预估含 20kg 托运参考价、签证提示及全部同班多平台报价。</p>"
            f"<h3>核验等级与风险提示</h3>"
            f"<p>标有「L3 预订页实核」的报价已进入真实结账页核验并留存截图；未 L3 实核报价或标有短中转、跨机场、自转/分票、过境签提醒的行程，下单前务必逐项核对实时余票、行李直挂、过境资格与结算总价。</p>"
        )

    ver_panel_html = _build_ver_panel_html(
        browser_verification_plan, is_en=is_en, to_disp=_to_disp, fmt_money=_fmt_money
    )

    # Pure single-language UI dictionary passed to inline JS
    i18n = (
        {
            "en": True,
            "sym": disp_sym,
            "ccy": eff_ccy,
            "tabs": ["Eligible Deals", "Nonstop", "All Quotes", "Held / Excluded"],
            "tabNotice": [
                "Sorted by fare; includes transit & visa alerts where applicable",
                "Nonstop itineraries only; verify operating carrier & baggage",
                "Every captured seller/platform quote for eligible flights",
                "Excluded or constrained records retained for zero-omission audit",
            ],
            "snapshotNotice": f"Snapshot {rs['beijing_time']} (UTC+8)",
            "clearFilters": "Clear Filters",
            "viewMethod": "Methodology",
            "originCol": "Origin",
            "destCol": "Destination",
            "allDates": "All Dates",
            "itemsUnit": " deals",
            "quotesUnit": " quotes",
            "showAll": "Show All",
            "loadMore": "Load More",
            "emptyTitle": "No matching itineraries",
            "emptySub": "Try clearing filters or switching tabs.",
            "nonstop": "Nonstop",
            "stopsUnit": " stop",
            "stopsPlural": " stops",
            "multiLeg": "total",
            "totalLbl": "Total ",
            "flyLbl": "Flight ",
            "waitLbl": "Layover ",
            "depLbl": "Depart",
            "arrLbl": "Arrive",
            "arrDest": "Arrive at destination",
            "sameAirport": " (same airport)",
            "airportChange": " Airport change ",
            "legTimeline": "Itinerary Timeline",
            "localTime": "Local time",
            "overDeadline": "Past Deadline",
            "bufferLbl": "Arrival Buffer",
            "ticketType": "Ticket",
            "baggage": "Baggage",
            "estBag": "Est. +20kg Bag",
            "alertsLbl": "Checks",
            "visaLbl": "Visa Note",
            "verifyLbl": "Verification",
            "platformLbl": "Platform",
            "sameQuotes": "Same-Flight Quotes",
            "origCcy": "Original",
            "capturedAt": "Captured",
            "refId": "Ref",
            "bookNow": "Open Booking",
            "jumpQuotes": "All Quotes ",
            "backTop": "Back to Top ",
            "addCmp": "Compare",
            "remCmp": "Remove",
            "viewCmp": "View Compare",
            "compareBtn": "Compare ",
            "compareTitle": "Itinerary Comparison ",
            "compareEmptyTitle": "No itineraries selected",
            "compareEmptySub": "Click + on up to 3 flights to compare side by side.",
            "compareFull": "Max 3 itineraries selected. Remove one to add another.",
            "compareNote": "Verify live fare, baggage, and transit rules before booking.",
            "cmpRoute": "Route",
            "cmpFare": "Fare",
            "cmpEstBag": "Est. +20kg Bag",
            "cmpDep": "Depart",
            "cmpArr": "Arrive",
            "cmpTotal": "Total Time",
            "cmpFly": "Flight Time",
            "cmpStops": "Stops / Wait",
            "cmpBuff": "Deadline",
            "cmpFlight": "Flights",
            "cmpPlatform": "Platform",
            "cmpKind": "Ticket Type",
            "cmpBag": "Baggage",
            "cmpAlerts": "Alerts",
            "cmpStamp": "Captured",
            "latePrefix": "Late ",
            "earlyPrefix": "Buffer ",
            "addedToast": "Added to comparison",
            "removedToast": "Removed from comparison",
            "filterBtn": "Filter",
            "fMax": f"Max Fare ({eff_ccy})",
            "fStart": "Origin Airport",
            "fAllStart": "All Origins",
            "fEnd": "Destination Airport",
            "fAllEnd": "All Destinations",
            "fStops": "Stops",
            "fAny": "Any",
            "fStops0": "Nonstop only",
            "fStops1": "≤ 1 stop",
            "fStops2": "≤ 2 stops",
            "fSeller": "Platform",
            "fAllSeller": "All Platforms",
            "fBoard": "Specialty Board",
            "fAllBoard": "All Eligible",
            "fBoards": [
                ["main", main_board_lbl],
                ["zero_transit", "Zero Transit-Visa TOP5"],
                ["checked_bag", "Checked-Bag TOP5"],
                ["city_best", "Best by Airport TOP10"],
            ],
            "fL3": "L3 Checkout Verified only",
            "fDirect": "Direct Airline only",
            "fBag": "Checked baggage included only",
            "fNoHc": "Hide hidden-city / throwaway tickets",
            "hcBadge": "Hidden-City",
            "fSecure": "Hide short layover / visa / self-transfer alerts",
            "fNoself": "Hide self-transfer / separate tickets",
            "fNocross": "No airport change",
            "fEarly": "At least 2h buffer before deadline",
            "fNote": "Switch to 'All Quotes' tab to filter across every seller.",
            "showResults": "Show Results ",
            "selectPrompt": "Select an itinerary to inspect details",
            "detailTitle": "Itinerary Details ",
            "sortOpts": [
                ["price", "Lowest Fare"],
                ["est_bag", "Est. +20kg Bag"],
                ["total", "Shortest Total"],
                ["fly", "Shortest Flight"],
                ["dep", "Earliest Departure"],
                ["arr", "Earliest Arrival"],
                ["stops", "Fewest Stops"],
            ],
            "sortBuff": ["buff", "Most Arrival Buffer"],
            "deadlineIncl": "Latest Arrival (incl.)",
            "deadlineExcl": "Arrive Before",
            "depDatesLbl": "Departure Dates",
            "verifyHint": "Verify live fare, baggage, transit visa & settlement total",
            "searchPhFull": "Search city, airport, flight no., airline or platform",
            "searchPhMid": "City / Flight No.",
            "searchPhMini": "Search",
            "hourU": "h ",
            "minU": "m",
            "viewMethodLink": "View methodology & notes",
            "riskRe": "Airport change|Short layover|Self-transfer|Separate ticket|Hidden-City|Throwaway|visa",
        }
        if is_en
        else {
            "en": False,
            "sym": disp_sym,
            "ccy": eff_ccy,
            "tabs": ["合格方案", "直飞", "逐条报价", "单独列示"],
            "tabNotice": [
                "按票面总价排序，含转机与签证核对提示",
                "仅展示直飞方案，下单前请核对实际执飞与行李额",
                "保留全部合格行程的各平台卖家报价，便于交叉比价",
                "保留超时或未达约束条件的记录，确保零遗漏可审计",
            ],
            "snapshotNotice": f"快照 {rs['beijing_time']} (北京时间)",
            "clearFilters": "清除筛选",
            "viewMethod": "查看口径",
            "originCol": "出发城市",
            "destCol": "到达城市",
            "allDates": "全部日期",
            "itemsUnit": " 条行程",
            "quotesUnit": " 组报价",
            "showAll": "展开全部",
            "loadMore": "加载更多",
            "emptyTitle": "当前列表无匹配行程",
            "emptySub": "请尝试清除筛选条件或切换其他榜单，无匹配不代表无票。",
            "nonstop": "直飞",
            "stopsUnit": " 次中转",
            "stopsPlural": " 次中转",
            "multiLeg": "合计",
            "totalLbl": "总计 ",
            "flyLbl": "飞行 ",
            "waitLbl": "中转 ",
            "depLbl": "出发",
            "arrLbl": "抵达",
            "arrDest": "抵达目的地",
            "sameAirport": "（同机场）",
            "airportChange": "　换机场 ",
            "legTimeline": "航程节点",
            "localTime": "当地时间",
            "overDeadline": "超过期限",
            "bufferLbl": "抵达余量",
            "ticketType": "票制",
            "baggage": "行李",
            "estBag": "预估含托运",
            "alertsLbl": "核对事项",
            "visaLbl": "签证提示",
            "verifyLbl": "核验等级",
            "platformLbl": "报价平台",
            "sameQuotes": "同班报价",
            "origCcy": "原币",
            "capturedAt": "采集时间",
            "refId": "编号",
            "bookNow": "直达购票页",
            "jumpQuotes": "同班报价 ",
            "backTop": "回到航程 ",
            "addCmp": "加入对比",
            "remCmp": "移出对比",
            "viewCmp": "查看对比",
            "compareBtn": "对比 ",
            "compareTitle": "行程对比　",
            "compareEmptyTitle": "还没选择行程",
            "compareEmptySub": "点击航班右侧的加号，可并排查看最多 3 条行程。",
            "compareFull": "已选满 3 条。移除一条后可再添加。",
            "compareNote": "各报价独立复核。起降为当地时间，耗时合计各程。",
            "cmpRoute": "行程",
            "cmpFare": "票价",
            "cmpEstBag": "预估含托运",
            "cmpDep": "出发",
            "cmpArr": "到达",
            "cmpTotal": "总耗时",
            "cmpFly": "飞行",
            "cmpStops": "中转",
            "cmpBuff": "距截止",
            "cmpFlight": "航班号",
            "cmpPlatform": "平台",
            "cmpKind": "票制",
            "cmpBag": "行李",
            "cmpAlerts": "核对事项",
            "cmpStamp": "记录时间",
            "latePrefix": "晚 ",
            "earlyPrefix": "余 ",
            "addedToast": "已加入对比",
            "removedToast": "已移出对比",
            "filterBtn": "筛选",
            "fMax": f"最高票价 ({eff_ccy})",
            "fStart": "出发机场",
            "fAllStart": "全部出发机场",
            "fEnd": "抵达机场",
            "fAllEnd": "全部抵达机场",
            "fStops": "中转次数",
            "fAny": "不限",
            "fStops0": "只看直飞",
            "fStops1": "≤ 1 次",
            "fStops2": "≤ 2 次",
            "fSeller": "报价平台",
            "fAllSeller": "全部平台",
            "fBoard": "专题榜单",
            "fAllBoard": "全部合格",
            "fBoards": [
                ["main", main_board_lbl],
                ["zero_transit", "零待核过境签最优 TOP5"],
                ["checked_bag", "含托运行李最优 TOP5"],
                ["city_best", "分机场最优速览 TOP10"],
            ],
            "fL3": "仅看 L3 预订页实核",
            "fDirect": "仅看航司直出",
            "fBag": "仅看含免费托运行李",
            "fNoHc": "隐藏甩尾/弃程票",
            "hcBadge": "甩尾禁托运",
            "fSecure": "隐藏短中转、换机场、自转或过境签提醒",
            "fNoself": "隐藏标有自转或分票的行程",
            "fNocross": "不换机场",
            "fEarly": "至少提前 2 小时抵达截止时间",
            "fNote": "可在「逐条报价」中按全部卖家筛选。隐藏风险标记后仍需逐票核验。",
            "showResults": "查看结果 ",
            "selectPrompt": "请选择一条行程查看详情",
            "detailTitle": "行程详情　",
            "sortOpts": [
                ["price", "价格从低到高"],
                ["est_bag", "预估含托运最低"],
                ["total", "总耗时最短"],
                ["fly", "飞行时间最短"],
                ["dep", "最早起飞"],
                ["arr", "最早抵达"],
                ["stops", "中转最少"],
            ],
            "sortBuff": ["buff", "抵达余量最多"],
            "deadlineIncl": "最晚抵达（含）",
            "deadlineExcl": "须早于此时抵达",
            "depDatesLbl": "当地出发日期",
            "verifyHint": "需核对时刻、证件、过境、托运行李、联程保障及结算总价",
            "searchPhFull": "搜索城市、机场、航班号、航司或平台",
            "searchPhMid": "城市 / 航班号",
            "searchPhMini": "搜索航班",
            "hourU": "小时",
            "minU": "分",
            "viewMethodLink": "查看口径与筛选说明",
            "riskRe": "甩尾|弃程|换乘|短中转|自转|分票|签|Hidden-City|Throwaway|Airport change|Short layover|Self-transfer|visa",
        }
    )

    airdata = {
        "rows": viewer_rows,
        "names": names_map,
        "en": is_en,
        "title": _split_route_title(route_label),
        "chips": chips,
        "dates": cfg_dates,
        "deadline": deadline_info,
        "stamp": str(rs["beijing_time"] or "")[:16],
        "i18n": i18n,
    }

    page_title = (
        f"{route_label} · Flight Deals｜Flight Monitor"
        if is_en
        else f"{route_label} · 机票比价交互看板｜Flight Monitor"
    )
    excel_link_html = (
        f'<a href="./{_esc(excel_fn)}">{"Excel Workbook" if is_en else "Excel 全量表"}</a>'
        if excel_fn
        else ""
    )
    ver_btn_html = (
        f'<button data-go="verlinks" id="verBtn" class="link">{"Cross-Check Links" if is_en else "双源待核直链"}</button>'
        if ver_panel_html
        else ""
    )
    board_pills_html = "".join(
        f'<button type="button" class="bpill" data-go="board" data-board="{_esc(b_key)}" aria-pressed="false">{_esc(b_lbl)}</button>'
        for b_key, _, b_lbl in board_specs
    )
    ver_dialog_html = (
        f'<dialog id="verlinks" class="info" aria-labelledby="vtitle">'
        f'<div class="dialoghead"><h2 id="vtitle">{"Browser Cross-Check Links" if is_en else "浏览器双源待核直链"}</h2>'
        f'<button class="close" data-go="close" aria-label="{"Close" if is_en else "关闭"}"><i data-i="x"></i></button></div>'
        f'<div class="modalcontent">{ver_panel_html}</div></dialog>'
        if ver_panel_html
        else ""
    )

    html_doc = f"""<!doctype html>
<html lang="{'en' if is_en else 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; object-src 'none'; form-action 'none'; connect-src 'none'; frame-src 'self' about:">
<title>{_esc(page_title)}</title>
<meta name="generator" content="flight-monitor-fare-viewer-v2">
<style>
:root{{--ink:#10192d;--muted:#506174;--line:#d4dde5;--sub:#edf2f6;--accent:#008975;--teal:#006859;--mint:#e9f9f6;--amber:#a45709;--danger:#bb3f2f;--side:clamp(16px,1.65vw,34px);--gap:clamp(14px,1.26vw,24px);--cell:clamp(13px,1.25vw,24px);--soft:#f7fafc;--type:14px}}
*{{box-sizing:border-box}}
body{{font:var(--type)/1.45 "Segoe UI","PingFang SC","Microsoft YaHei UI","Microsoft YaHei","Noto Sans CJK SC",system-ui,sans-serif;font-variant-numeric:tabular-nums;color:var(--ink);background:#f9fbfc;margin:0;-webkit-font-smoothing:antialiased}}
button,input,select{{font:inherit;color:inherit;line-height:1.4}}button,input,select,a{{-webkit-tap-highlight-color:transparent}}
button,select{{cursor:pointer}}button{{background:none;border:none;white-space:nowrap;padding:0}}
button:disabled{{opacity:.5;cursor:default}}a{{color:var(--teal);font-weight:600}}button:hover:not(:disabled),a:hover{{color:var(--teal)}}
:focus-visible{{outline:3px solid #00a18a;outline-offset:2px}}button:focus-visible{{outline-offset:-3px}}input:focus{{outline:none}}
svg{{display:inline-block;flex-shrink:0;vertical-align:middle;width:1.24em;height:1.24em}}
svg.ic{{stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}}
strong,b,h1,h2,h3,h4{{font-weight:700}}p,h1,h2,h3,h4,ol,dl,dd{{margin:0}}h2{{font-size:20px}}h3{{font-size:16px}}
.flex,.btn,.brand,.route,.hd,.date,.sort,.search,.rowact,.meterkey,.cabin,.brandtools,.src{{display:flex;align-items:center}}
.btn{{gap:8px;justify-content:center;padding:0 14px;height:40px;border-radius:7px;border:1px solid #bbc8d4;font-weight:550;background:white;transition:background .16s,border-color .16s}}
.btn:hover:not(:disabled){{background:#eefaf7;border-color:var(--accent)}}
.btn.outline{{color:var(--teal);border-color:var(--teal);background:white}}.btn.outline:hover,.btn.active{{background:var(--mint);color:var(--teal);border-color:var(--accent)}}
.btn.dark,.btn.dark:hover:not(:disabled){{color:white;background:var(--teal);border-color:var(--teal)}}.btn.dark:hover:not(:disabled){{background:#005448}}
.wrap{{max-width:1760px;margin:0 auto;padding-inline:var(--side)}}
.top{{background:white;border-bottom:1px solid var(--line)}}.top>.wrap{{height:56px;display:flex;align-items:center;justify-content:space-between;gap:12px}}
.brand{{font-weight:750;letter-spacing:-.8px;font-size:22px;gap:10px}}.brand svg{{color:var(--accent);width:32px;height:32px}}
.brandtools{{gap:18px}}.stamp{{font-size:14px;display:flex;gap:8px;align-items:center;color:var(--muted)}}.stamp svg{{width:18px;height:18px}}.stamp time{{font-size:13px}}.divider{{height:20px;border-left:1px solid var(--line)}}
#vsBtn{{height:36px;font-size:15px;color:var(--ink);gap:8px;min-width:117px}}#vsBtn svg{{color:var(--teal)}}
.hero{{display:flex;justify-content:space-between;align-items:center;padding:18px 4px 16px;gap:14px}}
.route{{gap:18px}}h1{{font-size:clamp(30px,2.6vw,44px);display:flex;gap:14px;align-items:center;line-height:1.18;letter-spacing:-.8px;overflow-wrap:anywhere;flex-wrap:wrap}}h1 svg{{width:1.05em;height:1.05em;color:var(--accent);stroke-width:2.6!important}}
.cabin{{margin-top:8px;color:var(--muted);gap:0;line-height:1.3;font-size:14px;flex-wrap:wrap;row-gap:6px}}
.cabin span{{padding:0 12px;border-left:1px solid #bcc9d2}}.cabin span:first-child{{padding-left:0;border:0}}.cabin span:last-child{{padding-right:0}}
.deadline{{display:flex;align-items:center;gap:14px;border-left:1px solid #bfccd6;padding:0 5px 0 clamp(20px,2.2vw,42px);flex-shrink:0}}
.deadline .ic{{width:40px;height:40px;stroke-width:1.55;color:#314354}}.deadline .dim{{font-weight:500;font-size:14px}}.deadline b{{font-size:clamp(22px,1.9vw,32px);line-height:1.25;letter-spacing:.2px}}.deadline small{{font-size:13px;margin-left:10px;color:#405063}}.dim{{color:var(--muted)}}
#dates{{display:flex;overflow:auto;border-radius:9px;border:1px solid #bdcbd5;background:#fff;margin-bottom:var(--gap)}}
#dates .date{{flex:1 0 auto;min-width:115px;position:relative;justify-content:center;flex-direction:column;gap:3px;color:#233248;padding:11px 8px;min-height:72px;border-left:1px solid #c5d1db}}
#dates .date:first-child{{border:none;border-radius:8px 0 0 8px}}#dates .date:last-child{{border-radius:0 8px 8px 0}}
.date strong{{font-size:18px;line-height:1.35;white-space:nowrap}}.date:hover{{background:#f1fbf9}}.date[aria-pressed=true]{{background:#dbf5f2;color:#005f54;box-shadow:0 0 0 2px var(--accent);border-color:transparent;z-index:1}}
.date small{{font-size:13px;line-height:1.4;color:var(--muted)}}.date small span{{margin-left:10px;padding-left:10px;border-left:1px solid #c1ced5}}
.date small span:only-child{{border:0;padding:0;margin:0;display:inline}}.date small b{{font-weight:600;color:#26394b;white-space:nowrap}}.date[aria-pressed=true] small,.date[aria-pressed=true] small b{{color:var(--teal)}}
main.wrap{{display:flex;flex-direction:column}}
.deck{{display:grid;grid-template-columns:minmax(0,1.53fr) minmax(0,1fr);gap:var(--gap);min-height:0;flex:1}}
.panel{{min-width:0;border:1px solid #cbd6df;border-radius:11px;background:white;box-shadow:0 2px 5px #132c3e05;overflow:hidden}}
.listbox,.inspector,.ticket{{display:flex;flex-direction:column;min-height:0}}
.tabs{{display:flex;gap:clamp(14px,1.8vw,32px);justify-content:space-between;margin:0 var(--cell);border-bottom:1px solid #c9d3dd;height:55px;flex:none;overflow-x:auto}}
.tabs button{{font-size:clamp(15px,1.2vw,19px);font-weight:550;position:relative;color:#445065;padding:0 6px;flex-shrink:0;white-space:nowrap}}
.tabs button[aria-pressed=true]{{color:var(--teal);font-weight:700}}.tabs button[aria-pressed=true]::after{{content:'';position:absolute;left:0;right:0;bottom:-1px;height:4px;border-radius:4px;background:var(--accent)}}
.tabs small{{font-size:12px;opacity:.85;font-variant-numeric:tabular-nums}}.tabs button[aria-pressed=true] small{{opacity:1}}
.toolbar{{display:flex;align-items:stretch;gap:11px;padding:15px var(--cell)}}
.search,.sort,.field input,.field select{{border:1px solid #c1ced9;border-radius:7px;background:#fff;height:42px}}
.search{{flex:1;min-width:80px;gap:9px;padding:0 11px;color:#617082}}
.search:focus-within,.sort:focus-within,.field input:focus{{border-color:var(--accent);box-shadow:0 0 0 2px #00957b21}}.search input{{border:none;color:var(--ink);width:100%;min-width:0;background:transparent;height:100%;padding:0}}
.search input::placeholder{{color:#667689}}.search svg{{width:18px;height:18px}}
.sort{{position:relative;flex:none}}.sort select{{appearance:none;border:none;border-radius:7px;height:100%;padding:0 34px 0 11px;font-weight:550;color:#233248;background:transparent}}
.sort .ic{{position:absolute;pointer-events:none;right:10px;width:16px}}
#filters{{height:auto;gap:7px;min-width:96px}}#filters svg:last-child{{width:15px}}
.boards{{display:flex;flex-wrap:wrap;gap:6px;margin:0 var(--cell) 8px}}
.bpill{{font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;border:1px solid #cbd6df;background:#f8fbfc;color:#394b60;transition:background .14s,border-color .14s}}
.bpill:hover{{border-color:var(--accent);background:#eefaf7;color:var(--teal)}}
.bpill[aria-pressed=true]{{background:var(--mint);border-color:var(--accent);color:var(--teal)}}
#notice{{margin:0 var(--cell) 10px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:13px;color:#4a6171;line-height:1.5}}
#notice span{{flex:1;overflow-wrap:anywhere}}#notice #age{{color:#924d08}}#notice:empty{{display:none}}.link{{color:var(--teal);font-weight:650;text-decoration:none}}.link:hover{{text-decoration:underline}}
.cols,.rowline{{display:grid;grid-template-columns:7% 14.5% 33.5% 22% 16.5% 6.5%;align-items:center}}
.cols{{background:#edf2f6;border-radius:6px;margin:0 6px 5px;color:#34435a;font-size:14px;min-height:40px;font-weight:550;flex:none}}
.cols span:first-child,.rank{{text-align:center}}.cols span:nth-child(3){{text-align:center}}.cols span:nth-child(4){{padding-left:8px}}.cols span:nth-child(5){{text-align:right;padding-right:9px}}
#rows,.detailbody,.modalcontent{{scrollbar-width:thin;scrollbar-color:#bfccd3 transparent}}
#rows{{overflow:auto;overscroll-behavior:contain;margin:0 5px;min-height:0;scroll-padding-top:2px}}
.rowline{{position:relative;min-height:98px;isolation:isolate;border-bottom:1px solid #dce4ea;font-size:14px;line-height:1.4;padding:12px 0}}
.rowline.selected,.rowline:has(.hit:hover){{background:#f4fbfa}}.rowline.selected{{background:#e2f7f4;border-color:#c8e6e2;border-radius:4px}}
.rowline.selected::before{{content:"";background:var(--accent);width:4px;border-radius:3px;position:absolute;top:2px;bottom:2px;left:0}}
.rowline .hit{{position:absolute;inset:0;z-index:1;width:100%;border-radius:4px;white-space:normal}}
.rank{{font-size:14px;color:var(--teal);font-weight:700}}
.place{{min-width:0;display:flex;gap:4px;flex-direction:column;padding:0 3px 0 0}}.place b{{font-size:clamp(15px,1.25vw,21px);line-height:1.25;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}}
.place small,.fare small,.clock small,.via small,.foot,.note{{color:var(--muted);font-size:13px}}
.tripline{{display:grid;grid-template-columns:max-content 1fr max-content;align-items:center;gap:6px;text-align:center;padding-right:10px}}
.clock{{display:flex;flex-direction:column;gap:5px}}.clock strong{{position:relative;font-size:clamp(19px,1.52vw,25px);line-height:1.2;letter-spacing:-.45px;white-space:nowrap}}
.clock small{{font-size:13px;white-space:nowrap}}.clock sup{{position:absolute;top:0;left:calc(100% + 1px);font-size:11px;letter-spacing:0;color:#455467}}
.clock+.shaft+.clock{{margin-right:12px}}.shaft{{height:2px;background:#819c9c;position:relative;display:flex;justify-content:space-evenly;align-items:center;gap:1px;margin-bottom:20px}}
.shaft i{{height:9px;width:9px;border:2px solid var(--accent);border-radius:50%;background:white;flex:none}}
.shaft span{{position:absolute;bottom:6px;font-size:12px;color:#3b545a;line-height:1.25;font-weight:550;white-space:nowrap}}
.shaft svg{{width:19px;height:19px;color:var(--teal);background:white;flex:none}}
.via,.fare{{display:flex;flex-direction:column;gap:3px;min-width:0}}
.via{{padding-left:9px}}.via>strong{{font-weight:600;font-size:13px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}}
.flag{{display:inline-flex;align-items:center;gap:4px;font-weight:600;line-height:1.35;font-size:13px;color:var(--muted);max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.flag .ic{{height:15px;width:15px;stroke-width:2;margin-right:1px}}.good{{color:#007563!important}}.warn{{color:var(--amber)!important}}.red{{color:var(--danger)!important}}
.hc-badge{{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:4px;background:#fdecea;color:#b42318;border:1px solid #f5c2c0;font-size:11.5px;font-weight:700;line-height:1.35;vertical-align:middle}}
.fare{{text-align:right;padding-right:9px;overflow-wrap:anywhere}}.fare strong{{white-space:nowrap;font-weight:700;font-size:clamp(19px,1.48vw,24px);line-height:1.18;letter-spacing:-.5px}}.fare small{{font-size:13px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}}
.rowact{{justify-content:center;position:relative;z-index:2}}.plus{{height:32px;width:32px;display:grid;place-items:center;border-radius:7px;color:var(--teal);border:1.5px solid #268775}}.plus .ic{{width:19px;height:19px}}
.plus:hover{{background:#e1f6f1}}.plus.added,.plus.added:hover{{background:var(--teal);color:white}}
.foot{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 12px;margin:0 var(--cell);padding:9px 0;font-size:12px;border-top:1px solid #e2eaf0;min-height:40px}}
.foot a,.foot button{{display:inline-flex;gap:4px;align-items:center;flex:none;color:var(--teal);text-decoration:none;font-weight:600}}
#count{{flex:1;text-align:center}}#count .link{{cursor:pointer}}
.tipempty{{text-align:center;padding:56px 15px;color:var(--muted)}}.tipempty h3{{color:var(--ink);margin-bottom:8px}}.tipempty .btn{{margin:14px auto}}
.hd{{justify-content:space-between;gap:8px}}.inspector>.hd{{padding:13px var(--cell) 9px;flex:none}}
.pos{{font-size:13px;color:var(--muted);font-weight:500;white-space:nowrap;display:flex;align-items:center;gap:10px}}.pos b{{font-size:16px;color:var(--teal)}}
#insBody{{display:flex;min-height:0;flex:1;flex-direction:column}}
.ticket{{flex:1;overflow:hidden}}.detailbody{{overflow:auto;padding:0 var(--cell) 8px;overscroll-behavior:contain;flex:1;min-height:0;scrollbar-gutter:stable}}
.pass{{background:#00645c;position:relative;overflow:hidden;border-radius:8px;height:clamp(88px,7.2vw,118px);isolation:isolate;color:white;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:0 5.2%}}
.pass .map{{position:absolute;inset:-20% 0 auto;width:100%;height:156%;opacity:.44;z-index:-1}}
.pass .arc{{position:absolute;top:16%;left:26%;width:48%;height:64%;z-index:-1}}
.port{{display:flex;flex-direction:column;align-items:flex-start;max-width:39%}}.port:last-child{{align-items:flex-end;text-align:right}}
.port b{{font-size:clamp(25px,2.2vw,38px);line-height:1.13;letter-spacing:.25px}}.port small{{margin-top:3px;font-size:15px;font-weight:600;line-height:1.15;text-shadow:0 1px 4px #00433e}}
.triptitle{{font-size:17px;line-height:1.45;margin:12px 0 4px;gap:5px;font-weight:700;overflow-wrap:anywhere}}.triptitle .ic{{color:var(--accent);stroke-width:2.5}}
.summary{{display:flex;flex-wrap:wrap;gap:4px 13px;font-size:13px;color:#405163;align-items:center}}.summary b{{font-weight:600;color:#203545}}
.bar{{display:flex;align-items:center;width:100%;height:24px;overflow:hidden;border-radius:6px;background:#ffdfa6;margin:11px 0 6px;font-weight:600;font-size:12px}}
.bar span{{height:100%;display:flex;align-items:center;justify-content:center;text-align:center;overflow:hidden;white-space:nowrap}}.airbar{{background:#008c7c;color:white}}.laybar{{color:#72400d;background:#ffe5b6}}
.meterkey{{gap:4px 18px;color:#405067;flex-wrap:wrap;font-size:13px}}.meterkey span{{display:flex;align-items:center;gap:7px}}.meterkey span:before{{content:'';width:11px;height:11px;border-radius:3px;background:#008c7c}}.meterkey span+span:before{{background:#ffdfa6}}
.subtopic{{margin:14px 0 9px;font-size:15px;font-weight:700;display:flex;align-items:center;justify-content:space-between;gap:6px}}.subtopic small{{font-weight:500;color:var(--muted);font-size:12px}}
.otherleg{{padding:10px 0 6px;margin-top:10px;border-top:1px solid var(--line);font-size:14px;color:var(--teal)}}
.timeline{{list-style:none;padding:0 0 0 8px}}.node{{position:relative;border-left:2px solid #4cb3a4;padding:0 0 11px 20px;display:grid;grid-template-columns:82px minmax(0,1fr);gap:6px}}
.node:last-child{{border-color:transparent;padding-bottom:2px}}.node.start:before{{content:"";position:absolute;background:white;top:0;left:-3px;height:9px;width:4px}}.node:after{{content:'';position:absolute;top:6px;left:-7px;width:8px;height:8px;background:white;border:2px solid var(--accent);border-radius:100%}}
.node:last-child:after{{background:var(--accent)}}.node b{{font-size:15px;display:block;line-height:1.35}}
.node small{{display:block;font-size:13px;color:#526075;margin-top:1px;line-height:1.4}}.node .airport{{font-size:15px}}.node .airport em{{font-size:13px;font-style:normal;color:#485970;font-weight:550}}
.waitnode{{border-left:2px dotted #4cb3a4;padding:0 0 10px 17px;margin-top:-4px;position:relative}}
.waitnode div{{display:flex;gap:6px;align-items:center;justify-content:center;background:#fff2da;color:#8b4908;border-radius:6px;padding:5px 10px;font-size:13px;font-weight:550;line-height:1.35}}
.waitnode div.short{{color:var(--danger);background:#fff0ec}}
.meta{{display:grid;grid-template-columns:80px 1fr;gap:7px 12px;align-items:start;border-top:1px solid var(--line);margin:12px 0 10px;padding-top:11px;font-size:13px}}
.meta dt{{border-radius:5px;background:var(--sub);padding:3px 6px;font-weight:600;text-align:center;color:#33465a}}.meta dd{{min-width:0;overflow-wrap:anywhere;padding-top:2px}}
.meta dt.attn{{background:#fff0d8;color:#925419}}.src{{gap:8px;flex-wrap:wrap;justify-content:space-between;color:var(--muted);font-size:13px;margin:8px 0}}
.src strong{{color:var(--ink);font-size:17px}}.bookbar{{display:flex;flex-wrap:wrap;gap:6px}}
.booklink{{display:inline-flex;align-items:center;gap:4px;padding:5px 11px;border-radius:6px;background:var(--teal);color:#fff!important;font-size:12.5px;font-weight:600;text-decoration:none}}.booklink:hover{{background:#005448}}
.offerlist{{margin:14px 0;padding-bottom:22px}}
.offerlist .offer{{border:1px solid #dbe3e8;background:#f8fbfc;margin:7px 0;padding:9px 12px;border-radius:8px}}
.offerlist summary{{font-size:14px;font-weight:550;cursor:pointer;color:var(--teal);padding:4px 0;overflow-wrap:anywhere}}
.offerlist summary b{{font-size:16px;color:#00675c}}
.offerlist p{{font-size:13px;line-height:1.6;margin:4px 0;color:#425267;overflow-wrap:anywhere}}
.overflow-guide{{background:linear-gradient(0deg,#fff,transparent);height:10px;pointer-events:none;margin-top:-10px;flex:none;position:relative;z-index:3}}
.actionbar{{flex:none;background:white;padding:10px var(--cell) 12px;border-top:1px solid #dbe3ea;display:flex;gap:8px}}
.actionbar .btn{{flex:1;font-size:14px;height:40px;padding-inline:8px}}
.actionbar .jumpmeta{{flex:0 1 auto;color:#365367;gap:4px}}.jumpmeta[data-up="true"] svg{{transform:rotate(180deg)}}
dialog{{margin:auto;border:1px solid #d3dce2;background:white;border-radius:15px;padding:0;color:var(--ink);width:min(490px,calc(100% - 28px));max-width:none;max-height:90vh;max-height:90dvh;box-shadow:0 20px 70px #10253821;overflow:hidden}}
dialog[open]{{display:flex;flex-direction:column}}dialog::backdrop{{background:#10273963;backdrop-filter:blur(2px)}}
.dialoghead{{display:flex;align-items:center;justify-content:space-between;gap:14px;border-bottom:1px solid var(--line);padding:14px 20px;flex:none}}
.dialoghead h2{{font-size:19px}}.close{{display:grid;place-items:center;width:34px;height:34px;border-radius:8px;border:1px solid #d7e0e5}}.close:hover{{background:var(--soft)}}
.modalcontent{{padding:18px 21px;overflow:auto;overscroll-behavior:contain}}.modalbottom{{display:flex;gap:12px;padding:14px 20px;border-top:1px solid var(--line);flex:none}}.modalbottom .btn{{flex:1}}
.field{{display:flex;justify-content:space-between;align-items:center;gap:12px;font-weight:550;margin-bottom:13px}}.field input,.field select{{width:55%;padding:0 10px;font-weight:400}}.chk{{display:flex;gap:10px;align-items:center;font-size:14px;cursor:pointer;padding:9px 0;border-top:1px solid #e6edf1}}.chk input{{width:17px;height:17px;accent-color:var(--teal);margin:0;cursor:pointer}}
.note{{line-height:1.65;margin:6px 0 10px}}.info{{width:min(640px,calc(100% - 28px))}}.info h3{{margin:14px 0 6px}}.info h3:first-child{{margin-top:0}}.info p{{font-size:14px;line-height:1.68;color:#394b60;margin:5px 0;overflow-wrap:anywhere}}
.banner{{border-radius:8px;padding:10px 13px;margin:0 0 10px;font-size:13px;display:flex;flex-direction:column;gap:4px;border:1px solid var(--line);background:var(--soft)}}
.banner.adv-buy{{background:#e9f9f6;border-color:#9bdcd0;color:#005448}}.banner.adv-soon{{background:#fff7e8;border-color:#f4d08c;color:#7a4408}}.banner.adv-wait{{background:#f0f6fc;border-color:#bfd6ec;color:#1b446c}}.banner.adv-flex{{background:#f4f1fe;border-color:#d4c8fa;color:#4a2b8c}}
.chart-box{{border:1px solid var(--line);border-radius:8px;padding:10px;background:#fff;margin:8px 0 12px}}
.ver-panel{{border:1px solid var(--line);border-radius:9px;padding:10px 13px;background:#f8fbfc}}.ver-panel summary{{cursor:pointer;font-weight:700;color:var(--teal);font-size:14px}}
.ver-body{{margin-top:10px;display:grid;gap:10px}}.ver-note{{font-size:12.5px;color:var(--muted)}}.ver-group h3{{font-size:13px;margin:0 0 6px;color:#283849}}
.ver-row{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;padding:7px 10px;border:1px solid #e1e8ee;border-radius:8px;background:#fff;margin-bottom:6px}}
.ver-meta{{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;font-size:13px}}.ver-sub{{font-size:12px;color:var(--muted)}}
.ver-links{{display:flex;flex-wrap:wrap;gap:6px}}.ver-pill{{display:inline-block;text-decoration:none;font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px}}
.ver-gf{{background:#e3f1fc;color:#145699}}.ver-fb{{background:#fff2da;color:#8b4908}}.ver-tr{{background:#e2f7f4;color:#006859}}.ver-dt{{background:#edf2f6;color:#33465a}}
dialog#compare{{width:min(1130px,calc(100% - 48px))}}.scrolltab{{overflow:auto;padding-bottom:4px}}.comparetable{{border-collapse:separate;border-spacing:0;table-layout:fixed;width:100%;font-size:14px;min-width:calc(94px + 220px * var(--n))}}
.comparetable td,.comparetable th{{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top;text-align:left;overflow-wrap:anywhere}}
.comparetable th{{width:106px;background:#f1f5f7;color:#45556a;position:sticky;left:0;z-index:1}}.comparetable td{{border-right:1px solid #e4e9ed}}.comparetable tr:first-child td{{background:#edfaf7}}.comparetable .fareval{{font-size:20px;color:#006f60}}.cmphead{{display:flex;align-items:center;gap:5px;justify-content:space-between}}.cmphead b{{font-size:16px}}.remove{{color:#50676a;padding-left:4px}}
.comparetable small{{font-size:12px;color:#52647a}}.comparetable .win{{color:#006f60;background:#f0fbf8;font-weight:650}}
#msg{{z-index:100;position:fixed;bottom:max(20px,env(safe-area-inset-bottom));left:50%;transform:translateX(-50%);color:white;background:#123d40;padding:11px 20px;border-radius:9px;font-size:14px;box-shadow:0 4px 20px #234b5524;max-width:92vw;width:max-content;pointer-events:none}}
#msg:empty{{display:none}}#more{{display:flex;gap:12px;justify-content:center;padding:14px 0}}
#mobile{{width:min(calc(100vw - 24px),620px);height:90dvh}}#mobile .dialoghead{{padding:10px var(--cell);border:none}}#mobile .ticket{{overflow:hidden}}#mobile .pass{{height:94px}}
[hidden]{{display:none!important}}
@media(min-width:1081px) and (min-height:660px){{
 body{{height:100vh;height:100dvh;overflow:hidden;display:flex;flex-direction:column}}
 main.wrap{{height:auto;width:100%;min-height:0;flex:1;padding-bottom:var(--gap)}}
 .hero,#dates{{flex:none}}
}}
@media(min-width:1081px) and (max-height:860px){{
 .top>.wrap{{height:48px}}.hero{{padding:12px 3px}}.route h1{{font-size:32px}}#dates .date{{min-height:60px;padding:7px 6px}}.date strong{{font-size:16px}}
 .tabs{{height:46px}}.toolbar{{padding-block:11px}}.search,.sort{{height:37px}}.cols{{min-height:35px}}.rowline{{min-height:88px;padding:9px 0}}
 .pass{{height:78px}}.inspector>.hd{{padding-block:8px 6px}}.node{{padding-bottom:7px}}.actionbar{{padding-block:8px}}.actionbar .btn{{height:36px}}
}}
@media(max-width:1280px){{
 :root{{--side:14px;--gap:12px;--cell:12px}}.deck{{grid-template-columns:minmax(0,1.6fr) minmax(370px,1fr)}}
 .place b{{font-size:16px}}.clock strong,.fare strong{{font-size:19px}}.cols{{font-size:13px}}.tabs button{{font-size:16px}}
}}
@media(max-width:1080px){{
 .deck{{display:block}}.inspector{{display:none}}.listbox{{display:block}}.top{{position:sticky;top:0;z-index:8}}
 .hero{{padding:14px 1px}}main.wrap{{padding-bottom:18px}}.stamp time{{display:none}}
}}
@media(max-width:740px){{
 :root{{--side:12px;--cell:11px}}.top>.wrap{{height:50px}}.brand{{font-size:18px;gap:6px}}.brand svg{{width:24px;height:24px}}.divider{{display:none}}
 .hero{{display:block;padding:12px 2px}}.hero h1{{font-size:clamp(20px,5.8vw,26px)}}.deadline{{border:0;padding:8px 0 0;gap:6px}}.deadline .ic{{width:18px;height:18px}}.deadline b{{font-size:15px}}
 #dates .date{{min-width:26%;min-height:58px;padding:7px 4px}}.date strong{{font-size:14px}}.date small span{{display:none}}
 .tabs{{gap:8px;height:46px}}.tabs button{{flex:1;font-size:13px;padding:0}}.tabs small{{display:block;font-size:11px}}
 .toolbar{{gap:7px;padding:10px var(--cell)}}.search,.sort{{height:36px}}#filters{{min-width:36px;padding:0 7px}}#filters .ic:last-child{{display:none}}
 .cols{{display:none}}#rows{{border-top:1px solid var(--line);margin:0;overflow:visible}}
 .rowline{{grid-template-columns:28px 1fr 1fr 34px;grid-template-rows:auto auto auto;gap:8px 6px;padding:12px 10px 11px 6px}}
 .rank{{grid-column:1;grid-row:1;font-size:12px}}.place{{flex-direction:row;gap:6px;grid-column:2/4;grid-row:1;align-items:center;padding-right:84px;flex-wrap:wrap}}
 .rowact{{grid-column:4;grid-row:1}}.fare{{display:contents}}.fare strong{{grid-column:2/4;justify-self:end;grid-row:1;font-size:19px}}.fare small{{grid-column:3/5;grid-row:3;text-align:right;font-size:12px}}
 .tripline{{grid-column:2/5;grid-row:2;padding:0 8px 0 0}}.via{{display:contents}}.via>strong{{display:none}}.via small{{grid-column:2/5;grid-row:2;justify-self:center;align-self:end;font-size:11px}}.via .flag{{grid-column:2/4;grid-row:3;justify-self:start;font-size:12px}}
 #mobile{{width:100%;margin:auto 0 0;border-radius:16px 16px 0 0;border:0;height:94dvh;max-height:94dvh}}
 dialog#compare{{width:calc(100% - 14px)}}.comparetable th{{width:68px}}.comparetable{{min-width:calc(64px + 136px * var(--n));font-size:13px}}
}}
@media print{{.top,.hero,.listbox,.actionbar,.dialoghead button,.modalbottom,#dates,#msg{{display:none!important}}body,main.wrap,.deck,.inspector,.ticket,.detailbody,.modalcontent,.scrolltab{{display:block;height:auto;max-height:none;overflow:visible}}body:has(dialog[open]) main{{display:none}}dialog[open]{{display:block;position:static;width:100%!important;max-height:none!important;height:auto!important;box-shadow:none}}body{{print-color-adjust:exact}}.panel{{border:none}}}}
</style>
</head>
<body>
<header class="top"><div class="wrap">
<div class="brand"><svg viewBox="0 0 32 32" fill="currentColor" aria-hidden="true"><path d="M1.7 26.2h26v2.6h-26zM3 12.7l3-1 5.2 2.4 4.1-2.2L7 6.4l3.3-1.6 12.5 3 4.1-2.1c4.8-2.5 6.9.9 2.8 3.7L10.8 20c-1.6.7-3.4.6-4.5-.9Z"/></svg>Flight Monitor</div>
<div class="brandtools"><button class="stamp" data-go="about" aria-label="{'View snapshot timestamp and methodology' if is_en else '查看快照采集时间和口径'}"><i data-i="clock"></i><span>{'Snapshot' if is_en else '核价快照'}</span><time>{_esc(str(rs['beijing_time'] or '')[:16])}</time></button><span class="divider"></span><button class="btn outline" id="vsBtn" data-go="vs"></button></div>
</div></header>
<main class="wrap">
<noscript>{'Please enable JavaScript to view the offline itinerary dashboard.' if is_en else '请启用 JavaScript 查看离线机票比价看板，或打开配套 Excel 全量表。'}</noscript>
<section class="hero"><div><div class="route"><h1 id="title"></h1></div>
<div class="cabin" id="cabin"></div></div>
<div class="deadline" id="deadline"></div></section>
<nav id="dates" aria-label="{'Filter by local departure date' if is_en else '按当地出发日查看'}"></nav>
<div class="deck">
<section class="panel listbox" aria-label="{'Flight list' if is_en else '航班列表'}">
<nav class="tabs" id="tabs" aria-label="{'Switch board' if is_en else '切换榜单'}"></nav>
<div class="toolbar"><label class="search"><i data-i="search"></i><input id="search" type="search" autocomplete="off" placeholder="{_esc(i18n['searchPhFull'])}" aria-label="{_esc(i18n['searchPhFull'])}"></label>
<button id="filters" data-go="filters" class="btn" aria-label="{'Open filters' if is_en else '打开筛选条件'}"><i data-i="funnel"></i><span id="ftext">{_esc(i18n['filterBtn'])}</span><i data-i="down"></i></button>
<div class="sort"><select id="sort" aria-label="{'Sort order' if is_en else '排序方式'}"></select><i data-i="down"></i></div></div>
<div class="boards" id="boards" aria-label="{'Specialty boards' if is_en else '专题榜单快捷筛选'}">{board_pills_html}</div>
<div id="notice"></div><div class="cols" aria-hidden="true"><span>{'Rank' if is_en else '名次'}</span><span id="which"></span><span>{'Local Times' if is_en else '起降时间 / 当地'}</span><span>{'Stops & Alerts' if is_en else '中转与提示'}</span><span>{'Fare' if is_en else '票价'}</span></div>
<div id="rows" role="list" aria-label="{'Select a flight to inspect details' if is_en else '选择航班查看详情'}"></div>
<div class="foot">{excel_link_html}{ver_btn_html}<span id="count" aria-live="polite"></span><button data-go="about" class="link"><i data-i="info"></i>{'Methodology & Notes' if is_en else '报价与筛选说明'}</button></div>
</section>
<aside class="panel inspector"><div class="hd"><h2>{'Itinerary Details' if is_en else '行程详情'}</h2><span id="pos" class="pos"></span></div><section id="insBody" aria-label="{'Selected itinerary' if is_en else '已选行程'}"></section></aside>
</div>
</main>
<dialog id="mobile" aria-labelledby="mTitle"><div class="dialoghead"><h2 id="mTitle">{'Itinerary Details' if is_en else '行程详情'}</h2><button class="close" data-go="close" aria-label="{'Close' if is_en else '关闭详情'}"><i data-i="x"></i></button></div><section id="mobilebody" class="ticket"></section></dialog>
<dialog id="tools" aria-labelledby="ftitle"><div class="dialoghead"><h2 id="ftitle">{'Filter Itineraries' if is_en else '筛选行程'}</h2><button class="close" data-go="close" aria-label="{'Close' if is_en else '关闭筛选'}"><i data-i="x"></i></button></div><div class="modalcontent" id="form"></div>
<div class="modalbottom"><button class="btn" data-go="reset-tools">{'Reset' if is_en else '清空条件'}</button><button class="btn dark" data-go="apply" id="showN">{_esc(i18n['showResults'])}</button></div></dialog>
<dialog id="compare" aria-labelledby="cmpTitle"><div class="dialoghead"><h2 id="cmpTitle">{'Itinerary Comparison' if is_en else '行程对比'}</h2><button class="close" data-go="close" aria-label="{'Close' if is_en else '关闭对比'}"><i data-i="x"></i></button></div><div class="modalcontent" id="vsTable"></div>
<div class="modalbottom"><button class="btn" data-go="clear-vs" id="clearVs">{'Clear All' if is_en else '清空对比'}</button><button class="btn dark" data-go="close">{'Continue Browsing' if is_en else '继续选航班'}</button></div></dialog>
<dialog id="about" class="info" aria-labelledby="atitle"><div class="dialoghead"><h2 id="atitle">{'Methodology & Analytics' if is_en else '报价口径与分析说明'}</h2><button class="close" data-go="close" aria-label="{'Close' if is_en else '关闭说明'}"><i data-i="x"></i></button></div><div class="modalcontent"><div id="method">{"".join(about_blocks)}</div></div></dialog>
{ver_dialog_html}
<div role="status" id="msg"></div>
<script type="application/json" id="airdata">{_safe_js_json(airdata)}</script>
<script>(()=>{{'use strict';
const $=id=>document.getElementById(id), esc=v=>String(v??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
const icons={{
 arrow:'M2 12h19m-7-7 7 7-7 7',clock:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M12 6v6l4 2',
 calendar:'M19 9V5a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5M6 1v4M15 1v4M2 8h17m4 9a6 6 0 1 1-12 0 6 6 0 1 1 12 0m-6-3v3l2 1',
 vs:'M7 6H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3m-8-15h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H10a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2',
 funnel:'M3 4h18l-7 9v6l-4 2v-8Z',x:'M6 6l12 12M18 6 6 18',down:'m6 9 6 6 6-6',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',plus:'M4 12h16M12 4v16',check:'M4 12l5 5L20 6',
 warn:'M10.3 4a2 2 0 0 1 3.4 0l8.1 14a2 2 0 0 1-1.7 3H3.9a2 2 0 0 1-1.7-3ZM12 9v5m0 3h.01',
 info:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M12 11v6m0-10h.01',open:'M8 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M10 14 21 3M13 3h8v8'
}};
const ic=k=>'<svg class="ic" aria-hidden="true" viewBox="0 0 24 24"><path d="'+icons[k]+'"/></svg>';
document.querySelectorAll('[data-i]').forEach(n=>n.outerHTML=ic(n.dataset.i));
const plane='<path fill="currentColor" d="M-14 -1.6 -16 -7h2.5l5 5 6.4-.2-5.2-10.2h3.1L5 -2.5l6 .1Q18 0 11 2.4l-6 .1-9.2 9.9h-3.1l5.2-10.2-6.4-.2-5 5h-2.5l2-5.4Z"/>';
const mapSvg='<svg class="map" aria-hidden="true" viewBox="0 0 500 148" preserveAspectRatio="xMidYMid meet"><defs><pattern id="points" width="4.6" height="4.6" patternUnits="userSpaceOnUse"><circle cx="2.3" cy="2.3" r=".95" fill="#c4eee4"/></pattern></defs><g fill="url(#points)"><path d="M40 28 67 18 85 18 90 22 113 14 128 15 149 9 170 17 146 26 132 25 131 36 143 38 155 31 167 43 157 48 134 54 129 63 133 72 118 63 103 65 115 79 128 82 138 78 158 84 166 92 185 99 176 114 160 120 152 130 148 146 143 143 143 112 131 103 129 90 111 83 103 73 93 66 83 47 78 39 63 32 49 36Z M165 13 199 3 222 7 216 16 194 22 181 34 172 29Z M209 32 218 28 224 33 218 37Z"/><path d="M217 58 220 50 234 47 245 38 238 36 252 26 261 26 268 32 277 29 286 31 307 17 322 20 336 12 351 20 362 15 379 22 393 18 403 21 427 22 449 30 426 34 419 45 410 35 391 38 382 47 391 51 383 63 376 62 369 75 360 76 365 89 356 91 345 78 337 75 324 90 316 84 312 73 301 69 296 76 284 82 273 66 265 64 255 58 245 56 239 63 222 60 212 71 222 62 243 63 254 68 267 67 275 83 285 85 277 95 268 100 265 116 256 126 249 125 243 105 239 94 230 91 215 92 205 82 209 72Z M225 41 222 32 229 37 230 44 221 45Z M350 94 356 92 363 99 370 95 383 100 389 106 374 106 363 102Z M383 65 397 48 398 56 391 65Z M380 115 394 110 401 100 411 105 418 101 431 119 425 134 412 135 405 127 385 130Z M439 135 445 128 449 131 442 139Z M279 110 284 104 283 117 279 120Z"/></g></svg>';
const arcSvg='<svg class="arc" viewBox="0 0 240 66" aria-hidden="true"><path d="M0 52 Q120 -10 240 52" stroke="white" fill="none" stroke-width="1.2" opacity=".85"/><g transform="translate(122 21) scale(.93)">'+plane+'</g></svg>';

const data=JSON.parse($('airdata').textContent);
const T=data.i18n;
const riskRe=new RegExp(T.riskRe,'i');
const compact=matchMedia('(max-width:1080px)'), slim=matchMedia('(max-width:740px)');
const planeSmall='<svg viewBox="-18 -16 36 32" aria-hidden="true">'+plane+'</svg>';
const city=c=>Object.hasOwn(data.names,c)?data.names[c]:c||'—';
const money=(v,c)=>v==null?'—':({{CNY:'¥',USD:'US$',EUR:'€',GBP:'£',JPY:'¥',HKD:'HK$'}}[c]||esc(c)+' ')+Number(v).toLocaleString(data.en?'en-US':'zh-CN',{{maximumFractionDigits:2}});
const fare=r=>money(r.price,r.ccy);
const dur=n=>n==null?'—':(n>=60?Math.floor(n/60)+T.hourU:'')+(n%60||!n?n%60+T.minU:'');
const dateStr=d=>/^\\d{{4}}-\\d\\d-\\d\\d/.test(d)?d.slice(5,10).replace('-','/'):'—';
const hourStr=d=>/^\\d{{4}}-\\d\\d-\\d\\d[T ]\\d\\d:\\d\\d/.test(d)?d.slice(11,16):'—';
const norm=v=>String(v).toUpperCase().replace(/\\s/g,'');
const uniq=values=>Array.from(new Set(values));
const all=new Map();
const flagged=r=>r.reasons.length>0;
const rankKey=v=>v==null?Infinity:v;
const byFare=(a,b)=>a.ccy.localeCompare(b.ccy)||rankKey(a.price)-rankKey(b.price)||rankKey(a.total)-rankKey(b.total);
const routeText=r=>city(r.start)+' → '+city(r.end);
const infoText=r=>[...r.reasons,...r.alerts,T.verifyHint].filter(Boolean).join(' · ');
function prepare(r,i){{
 r.id='q'+i;
 const leg=r.legs[0]||[], segments=r.legs.flat();
 r.start=leg[0]?.a||'';r.end=leg.at(-1)?.b||'';
 r.dep=leg[0]?.dep||'';r.arr=leg.at(-1)?.arr||'';
 r.day=dateStr(r.dep)==='—'?'':r.dep.slice(0,10);
 r.via=leg.slice(1).map((s,k)=>s.a===leg[k].b?s.a:leg[k].b+'/'+s.a);
 r.code=r.legs.map(l=>l.map(s=>s.a+'–'+s.b).join(' · ')).join(' / ');
 r.flight=segments.map(s=>s.no||'—').join(' · ');
 r.bag=uniq(r.parts.map(t=>t.bag||'—')).join(' / ');
 r.text=norm([r.ref,r.code,r.dep,r.arr,r.kind,r.flight,r.channel,r.price,r.visa,infoText(r),...segments.flatMap(s=>[city(s.a),city(s.b),s.airline,s.no])].join(' '));
 r.flag=flagged(r)?r.reasons[0]:(r.alerts[0]||(r.is_l3?'L3':'—'));
 all.set(r.id,r);
}}
data.rows.forEach(prepare);
const main=data.rows.filter(r=>!flagged(r)).sort(byFare), held=data.rows.filter(flagged);
const starts=uniq((main.length?main:held).map(r=>r.start).filter(Boolean)), ends=uniq((main.length?main:held).map(r=>r.end).filter(Boolean));
const multiOrigin=starts.length>1, multiDest=ends.length>1, locStart=starts.length>=ends.length;
const dates=uniq([...data.dates,...data.rows.map(r=>r.day).filter(Boolean)]).sort();
const hasDeadline=Boolean(data.deadline[0]);
const tag=r=>{{
 const cls=flagged(r)||r.cross||r.hidden_city?'red':r.alerts.length?'warn':r.is_l3?'good':'';
 return '<span class="flag '+cls+'" title="'+esc(infoText(r))+'">'+ic(r.alerts.length||flagged(r)?'warn':'info')+esc(r.flag)+'</span>';
}};
const offers=main.flatMap((r,i)=>r.quotes.map((q,j)=>{{
 const a={{...r,price:q.price,channel:q.platform,kind:q.kind,bag:q.bag,stamp:q.dates,tier:q.tier,is_l3:q.tier==='BOOKING_CHECKED',hidden_city:Boolean(q.hidden_city),quoteIndex:j,id:'o'+i+'_'+j}};
 a.text=norm([r.ref,r.code,r.dep,r.arr,q.kind,r.flight,q.platform,q.seller,q.price,r.visa,infoText(r),...r.legs.flat().flatMap(s=>[city(s.a),city(s.b),s.airline,s.no])].join(' '));
 all.set(a.id,a);return a;
}})).sort(byFare);
const pools=[main,main.filter(r=>r.stops===0),offers,held];
const initialFilters=()=>({{max:'',stops:'',seller:'',start:'',end:'',board:'',l3:false,direct:false,bag:false,nohc:false,secure:false,noself:false,nocross:false,early:false}});
let mode=main.length?0:held.length?3:2,day='',selected='',search='',sort='price',filter=initialFilters(),compared=[],toastTimer,showing=[],shownMax=60,rankMap;
const selectedRow=()=>all.get(selected), seen=id=>compared.includes(id), activeFields=f=>Object.values(f).filter(Boolean).length;
function flash(t){{clearTimeout(toastTimer);$('msg').textContent=t;toastTimer=setTimeout(()=>$('msg').textContent='',2300)}}
function header(){{
 $('title').innerHTML=data.title.map(esc).join(ic('arrow'));
 $('cabin').innerHTML=data.chips.map(x=>'<span>'+esc(x)+'</span>').join('');
 const [end,zone,incl]=data.deadline;
 const range=uniq([dates[0],dates.at(-1)]).filter(Boolean).join(' – ');
 $('deadline').innerHTML=ic('calendar')+'<div><div class="dim">'+(end?(incl?T.deadlineIncl:T.deadlineExcl):T.depDatesLbl)+'</div><b>'+esc(end?end.replace('T',' ').slice(0,16):range||'—')+'</b><small>'+esc(end?zone:'')+'</small></div>';
 $('which').textContent=locStart?T.originCol:T.destCol;
 $('tabs').innerHTML=T.tabs.map((x,i)=>'<button data-go="mode" data-n="'+i+'" aria-pressed="'+(mode===i)+'">'+esc(x)+' <small>'+pools[i].length+'</small></button>').join('');
 const opts=[...T.sortOpts,...(hasDeadline?[T.sortBuff]:[])];
 $('sort').innerHTML=opts.map(([n,l])=>'<option value="'+n+'">'+esc(l)+'</option>').join('');
 $('sort').value=sort;
}}
function getRows(f=filter){{
 const terms=search.trim().split(/\\s+/).map(norm).filter(Boolean);
 return pools[mode].filter(r=>(!f.max||(r.price!=null&&r.price<=Number(f.max)))&&(!f.start||f.start===r.start)&&(!f.end||f.end===r.end)&&(!f.board||(r.boards&&r.boards.includes(f.board)))&&(!f.l3||r.is_l3)&&(!f.direct||r.is_direct)&&(!f.bag||r.has_bag)&&(!f.nohc||!r.hidden_city)&&(!f.secure||(!r.cross&&!r.separate&&!r.hidden_city&&!flagged(r)&&(!hasDeadline||r.buff==null||r.buff>=120)&&!r.alerts.some(t=>riskRe.test(t))))&&(!f.stops||r.stops<=Number(f.stops))&&(!f.seller||r.channel===f.seller)&&(!f.noself||!r.separate)&&(!f.nocross||!r.cross)&&(!f.early||(r.buff!=null&&r.buff>=120))&&terms.every(t=>r.text.includes(t)));
}}
function drawDates(g){{
 const byDate=new Map();
 for(const r of g){{if(!byDate.has(r.day))byDate.set(r.day,[]);byDate.get(r.day).push(r)}}
 $('dates').innerHTML=['',...dates].map(n=>{{
  const subset=n?byDate.get(n)||[]:g, low=n&&mode!==3&&subset.length?subset[0]:null;
  const name=n?(dates[0]?.slice(0,4)===dates.at(-1)?.slice(0,4)?dateStr(n):n):T.allDates;
  return '<button class="date" data-go="date" data-n="'+n+'" aria-pressed="'+(day===n)+'"><strong>'+esc(name)+'</strong><small>'+(low?'<b>'+fare(low)+'</b>':'')+'<span>'+subset.length+(mode===2?T.quotesUnit:T.itemsUnit)+'</span></small></button>';
 }}).join('');
}}
const addText=id=>seen(id)?T.remCmp:T.addCmp;
const plusIcon=id=>'<button class="plus'+(seen(id)?' added':'')+'" data-go="add" data-id="'+id+'" aria-pressed="'+seen(id)+'" aria-label="'+esc(addText(id)+' '+routeText(all.get(id)))+'" title="'+esc(addText(id))+'">'+ic(seen(id)?'check':'plus')+'</button>';
function row(r){{
 const rank=rankMap.get(r.id), loc=locStart?r.start:r.end;
 const via=r.via.join(' · '), direct=r.legs[0]?.length===1?T.nonstop:'—';
 const stopTxt=r.stops===1?T.stopsUnit:T.stopsPlural;
 const info=r.stops?r.stops+stopTxt+' '+(r.legs.length>1?T.multiLeg:via):direct;
 const brief=r.via.length>1?r.via.length+stopTxt:via||direct;
 const dd=(r.arr&&r.day)?Math.round((Date.parse(r.arr.slice(0,10))-Date.parse(r.day))/86400000):0;
 return '<article role="listitem" class="rowline'+(selected===r.id?' selected':'')+'" data-row="'+r.id+'">'+
 '<button class="hit" data-go="pick" data-id="'+r.id+'" aria-label="'+esc([rank,routeText(r),r.dep,r.arr,fare(r)].join(' · '))+'" aria-pressed="'+(r.id===selected)+'"></button>'+
 '<div class="rank">'+rank+'</div><div class="place"><b title="'+esc(routeText(r))+'">'+esc(city(loc))+'</b><small>'+esc(multiOrigin&&multiDest?r.start+' → '+r.end:loc)+'</small></div>'+
 '<div class="tripline"><div class="clock"><strong>'+hourStr(r.dep)+'</strong><small>'+dateStr(r.dep)+'</small></div>'+
 '<div class="shaft"><span>'+esc(brief)+'</span>'+(r.via.length?'<i></i>'.repeat(Math.min(r.via.length,4)):planeSmall)+'</div>'+
 '<div class="clock"><strong>'+hourStr(r.arr)+(dd?'<sup>'+(dd>0?'+':'')+dd+'</sup>':'')+'</strong><small>'+dateStr(r.arr)+'</small></div></div>'+
 '<div class="via"><strong title="'+esc(via)+'">'+esc(info)+'</strong><small>'+T.totalLbl+dur(r.total)+'</small>'+tag(r)+'</div>'+
 '<div class="fare"><strong>'+fare(r)+'</strong><small>'+(r.hidden_city?'<span class="hc-badge">'+esc(T.hcBadge)+'</span> ':'')+esc(r.channel||'—')+(r.quotes.length>1&&mode!==2?' +'+(r.quotes.length-1):'')+'</small></div><div class="rowact">'+plusIcon(r.id)+'</div></article>';
}}
function render(reset=true){{
 const g=getRows();drawDates(g);
 const n=activeFields(filter);
 $('filters').classList.toggle('active',n>0);$('ftext').textContent=T.filterBtn+(n?' '+n:'');
 document.querySelectorAll('#boards .bpill').forEach(b=>b.setAttribute('aria-pressed',String(filter.board===b.dataset.board)));
 $('notice').innerHTML='<span><b id="age">'+esc(T.snapshotNotice)+'</b> · '+esc(T.tabNotice[mode])+'</span>'+((n||search||day)?'<button class="link" data-go="reset">'+esc(T.clearFilters)+'</button>':'<button class="link" data-go="about">'+esc(T.viewMethod)+'</button>');
 rankMap=new Map(pools[mode].map((r,i)=>[r.id,i+1]));
 showing=g.filter(r=>!day||day===r.day);
 if(sort!=='price')showing.sort((a,b)=>['dep','arr'].includes(sort)?(a[sort]||'~').localeCompare(b[sort]||'~'):sort==='buff'?(b.buff??-1)-(a.buff??-1):rankKey(a[sort])-rankKey(b[sort]));
 if(reset||!showing.some(x=>x.id===selected))selected=showing[0]?.id||'';
 shownMax=60;
 const rows=$('rows');
 rows.innerHTML=showing.length?showing.slice(0,shownMax).map(row).join(''):'<div class="tipempty"><h3>'+esc(T.emptyTitle)+'</h3><p>'+esc(T.emptySub)+'</p><button class="btn outline" data-go="reset">'+esc(T.clearFilters)+'</button></div>';
 if(reset)rows.scrollTop=0;
 $('count').innerHTML=showing.length+(mode===2?T.quotesUnit:T.itemsUnit)+(showing.length>shownMax?'　<button data-go="full" class="link">'+esc(T.showAll)+'</button>':'');
 appendMore();showDetail(false);refreshButtons();
}}
function appendMore(){{
 $('more')?.remove();
 if(showing.length<=shownMax)return;
 const bar=document.createElement('div');bar.id='more';
 bar.innerHTML='<button class="btn outline" data-go="more">'+esc(T.loadMore)+' ('+shownMax+' / '+showing.length+')</button><button class="btn dark" data-go="all">'+esc(T.showAll)+'</button>';
 $('rows').append(bar);
}}
function nodes(leg){{
 const airport=c=>'<b class="airport">'+esc(city(c))+' <em>'+esc(c)+'</em></b>';
 const clock=d=>'<div title="'+esc(d)+'"><b>'+hourStr(d)+'</b><small>'+dateStr(d)+'</small></div>';
 return leg.map((s,j)=>{{
  const next=leg[j+1], changed=next&&s.b!==next.a;
  return '<li class="node'+(!j?' start':'')+'">'+clock(s.dep)+'<div>'+airport(s.a)+'<small>'+esc(s.airline)+' '+esc(s.no||'—')+'　'+T.flyLbl+dur(s.minutes)+'</small></div></li>'+
  '<li class="node">'+clock(s.arr)+'<div>'+airport(s.b)+(next?'':'<small>'+esc(T.arrDest)+'</small>')+'</div></li>'+
  (next?'<li class="waitnode"><div class="'+(changed||(s.wait!=null&&s.wait<90)?'short':'')+'">'+ic('clock')+T.waitLbl+dur(s.wait)+(changed?T.airportChange+esc(s.b+' → '+next.a):T.sameAirport)+'</div></li>':'');
 }}).join('');
}}
function addLabel(id){{return ic(seen(id)?'check':'plus')+esc(addText(id))+' ('+compared.length+'/3)'}}
function ticket(r){{
 const pct=r.total&&r.fly!=null?Math.min(100,Math.max(0,r.fly*100/r.total)):0;
 const meta=(k,v,cls='')=>v?'<dt class="'+cls+'">'+esc(k)+'</dt><dd>'+v+'</dd>':'';
 const sp=r.buff==null?'':meta(r.buff<=0?T.overDeadline:T.bufferLbl,dur(Math.abs(r.buff)));
 const links=r.parts.filter(p=>p.url).map(p=>'<a class="booklink" href="'+esc(p.url)+'" target="_blank" rel="noopener noreferrer">'+esc(p.label||T.bookNow)+' '+ic('open')+'</a>').join('');
 const quote='<div class="src"><div><strong>'+fare(r)+'</strong>　'+esc(r.channel)+'</div>'+(links?'<div class="bookbar">'+links+'</div>':'')+'</div>';
 const route=r.legs.map((leg,j)=>(j?'<h3 class="otherleg">'+esc(leg[0]?.a||'—')+' → '+esc(leg.at(-1)?.b||'—')+'</h3>':'')+'<ol class="timeline">'+nodes(leg)+'</ol>').join('');
 const offersHTML=r.quotes.map((q,i)=>'<details class="offer" '+(i===(r.quoteIndex??0)?'open':'')+'><summary><b>'+money(q.price,r.ccy)+'</b>　'+esc(q.seller)+(q.hidden_city?' <span class="hc-badge">'+esc(T.hcBadge)+'</span>':'')+'</summary><p>'+esc(q.kind+' · '+q.bag)+'</p>'+(q.orig&&q.orig!==r.ccy&&q.amt!=null?'<p>'+esc(T.origCcy)+' '+esc(q.orig)+' '+esc(q.amt)+'</p>':'')+(q.tags?.length?'<p class="warn">'+esc(q.tags.join(' · '))+'</p>':'')+(q.dates?'<p>'+esc(T.capturedAt)+'　'+esc(q.dates)+'</p>':'')+(q.url?'<p><a href="'+esc(q.url)+'" target="_blank" rel="noopener noreferrer">'+esc(T.bookNow)+'</a></p>':'')+'</details>').join('');
 return '<div class="ticket"><div class="detailbody">'+
 '<div class="pass">'+mapSvg+arcSvg+'<div class="port"><b>'+esc(r.start||'—')+'</b><small>'+esc(city(r.start))+'</small></div><div class="port"><b>'+esc(r.end||'—')+'</b><small>'+esc(city(r.end))+'</small></div></div>'+
 '<h3 class="triptitle">'+esc(city(r.start))+' '+esc(r.start)+' '+ic('arrow')+' '+esc(city(r.end))+' '+esc(r.end)+(r.hidden_city?' <span class="hc-badge">'+esc(T.hcBadge)+'</span>':'')+'</h3>'+
 '<div class="summary"><span>'+dateStr(r.dep)+' '+esc(T.depLbl)+'</span><span>'+dateStr(r.arr)+' '+esc(T.arrLbl)+'</span><b>'+T.totalLbl+dur(r.total)+'</b></div>'+
 (r.total&&r.fly!=null&&r.wait!=null?'<div class="bar" aria-hidden="true"><span class="airbar" style="width:'+pct.toFixed(2)+'%">'+(pct>=21?T.flyLbl+Math.round(pct)+'%':'')+'</span><span class="laybar" style="flex:1">'+(100-pct>=21?T.waitLbl+(100-Math.round(pct))+'%':'')+'</span></div>':'')+
 '<div class="meterkey"><span>'+T.flyLbl+dur(r.fly)+'</span><span>'+T.waitLbl+dur(r.wait)+'</span></div>'+
 '<div class="subtopic">'+esc(T.legTimeline)+'<small>'+esc(T.localTime)+'</small></div>'+route+
 '<dl class="meta">'+sp+meta(T.ticketType,esc(r.kind))+meta(T.baggage,esc(r.bag))+
 (r.est_bag!=null?meta(T.estBag,esc(money(r.est_bag,r.ccy)+(r.bag_fee_note?' · '+r.bag_fee_note:''))):'')+
 (r.visa?meta(T.visaLbl,esc(r.visa),r.visa.includes('⚠')?'attn':''):'')+
 meta(T.verifyLbl,esc(r.tier+(r.direct_note?' · '+r.direct_note:'')))+
 meta(T.alertsLbl,'<span class="'+(flagged(r)||r.hidden_city?'red':'warn')+'">'+esc(infoText(r))+'</span>','attn')+
 meta(T.platformLbl,esc(r.channel||'—'))+'</dl>'+quote+
 '<div class="offerlist"><div class="subtopic">'+esc(T.sameQuotes)+' · '+r.quotes.length+'<small>'+esc(r.ref)+'</small></div>'+offersHTML+'<button class="link" data-go="about">'+esc(T.viewMethodLink)+'</button></div></div>'+
 '<div class="overflow-guide"></div><div class="actionbar"><button class="btn jumpmeta" data-go="meta">'+esc(T.jumpQuotes)+ic('down')+'</button><button class="btn outline addMain" data-go="add" data-id="'+r.id+'">'+addLabel(r.id)+'</button><button class="btn dark seeMain" data-go="vs">'+esc(T.viewCmp)+'</button></div></div>';
}}
function showDetail(open){{
 const r=selectedRow();
 $('pos').innerHTML=r?esc(r.ref)+'　<b>'+fare(r)+'</b>':'';
 $('insBody').innerHTML=!compact.matches?(r?ticket(r):'<div class="tipempty">'+esc(T.selectPrompt)+'</div>'):'';
 if(compact.matches&&open&&r){{
  $('mobilebody').innerHTML=ticket(r);$('mTitle').textContent=T.detailTitle+fare(r);$('mobile').showModal();
 }}
 refreshButtons();
}}
function refreshButtons(){{
 $('vsBtn').innerHTML=ic('vs')+esc(T.compareBtn)+compared.length+'/3';
 document.querySelectorAll('.plus').forEach(el=>{{const on=seen(el.dataset.id);if(on===el.classList.contains('added'))return;el.classList.toggle('added',on);el.setAttribute('aria-pressed',String(on));el.title=addText(el.dataset.id);el.innerHTML=ic(on?'check':'plus')}});
 document.querySelectorAll('.addMain').forEach(el=>{{el.innerHTML=addLabel(el.dataset.id);el.classList.toggle('active',seen(el.dataset.id))}});
 document.querySelectorAll('.seeMain').forEach(el=>{{el.hidden=!compared.length}});
}}
function compareUI(){{
 const a=compared.map(x=>all.get(x)).filter(Boolean);
 $('cmpTitle').textContent=T.compareTitle+a.length+'/3';
 $('clearVs').disabled=!a.length;
 if(!a.length){{$('vsTable').innerHTML='<div class="tipempty"><h3>'+esc(T.compareEmptyTitle)+'</h3><p>'+esc(T.compareEmptySub)+'</p></div>';return}}
 const same=a.length>1&&a.every(r=>!flagged(r)&&r.ccy===a[0].ccy);
 const tr=(lbl,fn,key)=>'<tr><th scope="row">'+esc(lbl)+'</th>'+a.map(r=>'<td class="'+(same&&key&&r[key]!=null&&r[key]===Math.min(...a.map(s=>rankKey(s[key])))?'win':'')+'">'+fn(r)+'</td>').join('')+'</tr>';
 $('vsTable').innerHTML='<p class="note">'+esc(T.compareNote)+'</p><div class="scrolltab"><table class="comparetable" style="--n:'+a.length+'"><tbody>'+
 tr(T.cmpRoute,r=>'<div class="cmphead"><b>'+esc(routeText(r))+'</b><button class="remove" data-go="remove" data-id="'+r.id+'">'+ic('x')+'</button></div><small>'+esc(r.code)+'</small>')+
 tr(T.cmpFare,r=>'<b class="fareval">'+fare(r)+'</b>','price')+
 tr(T.cmpEstBag,r=>money(r.est_bag,r.ccy),'est_bag')+
 tr(T.cmpDep,r=>esc(r.dep))+tr(T.cmpArr,r=>esc(r.arr))+
 tr(T.cmpTotal,r=>dur(r.total),'total')+tr(T.cmpFly,r=>dur(r.fly),'fly')+tr(T.cmpStops,r=>r.stops+' · '+dur(r.wait),'wait')+
 (a.some(r=>r.buff!=null)?tr(T.cmpBuff,r=>r.buff==null?'—':(r.buff<0?T.latePrefix:T.earlyPrefix)+dur(Math.abs(r.buff))):'')+
 tr(T.cmpFlight,r=>esc(r.flight))+tr(T.cmpPlatform,r=>esc(r.channel))+
 tr(T.cmpKind,r=>esc(r.kind))+tr(T.cmpBag,r=>esc(r.bag))+tr(T.cmpAlerts,r=>tag(r)+'<br>'+esc(infoText(r)))+
 tr(T.cmpStamp,r=>esc(r.stamp||data.stamp))+'</tbody></table></div>';
}}
function openVS(){{$('msg').textContent='';if($('mobile').open)$('mobile').close();compareUI();$('compare').showModal()}}
function changeCompare(id){{
 if(seen(id))compared=compared.filter(i=>i!==id);
 else if(compared.length>=3){{openVS();$('vsTable').querySelector('p').textContent=T.compareFull;return}}
 else compared.push(id);
 refreshButtons();
 if($('compare').open)compareUI();else if(!$('mobile').open)flash(seen(id)?T.addedToast:T.removedToast);
}}
function selectControl(t,id,values,value){{
 return '<label class="field">'+esc(t)+'<select id="f-'+id+'">'+values.map(([v,l])=>'<option value="'+esc(v)+'" '+(v===value?'selected':'')+'>'+esc(l)+'</option>').join('')+'</select></label>';
}}
function formFill(f){{
 const ck=(id,t)=>'<label class="chk"><input type="checkbox" id="f-'+id+'" '+(f[id]?'checked':'')+'>'+esc(t)+'</label>';
 const sellers=uniq(pools[mode].map(r=>r.channel).filter(Boolean)).sort();
 const origOpts=uniq(pools[mode].map(r=>r.start).filter(Boolean)).sort().map(c=>[c,c+' · '+city(c)]);
 const destOpts=uniq(pools[mode].map(r=>r.end).filter(Boolean)).sort().map(c=>[c,c+' · '+city(c)]);
 $('form').innerHTML='<label class="field">'+esc(T.fMax)+'<input type="number" min="0" step="any" id="f-max" inputmode="decimal" value="'+esc(f.max)+'"></label>'+
 selectControl(T.fStart,'start',[['',T.fAllStart],...origOpts],f.start)+
 selectControl(T.fEnd,'end',[['',T.fAllEnd],...destOpts],f.end)+
 selectControl(T.fStops,'stops',[['',T.fAny],['0',T.fStops0],['1',T.fStops1],['2',T.fStops2]],f.stops)+
 selectControl(T.fSeller,'seller',[['',T.fAllSeller],...sellers.map(v=>[v,v])],f.seller)+
 selectControl(T.fBoard,'board',[['',T.fAllBoard],...T.fBoards],f.board)+
 ck('l3',T.fL3)+ck('direct',T.fDirect)+ck('bag',T.fBag)+ck('nohc',T.fNoHc)+ck('secure',T.fSecure)+ck('noself',T.fNoself)+ck('nocross',T.fNocross)+
 (hasDeadline?ck('early',T.fEarly):'')+'<p class="note">'+esc(T.fNote)+'</p>';
 updateN();
}}
function formRead(){{
 const result=initialFilters();
 for(const k in result){{const el=$('f-'+k);if(el)result[k]=el.type==='checkbox'?el.checked:el.value}}
 return result;
}}
function updateN(){{
 const f=formRead(), results=getRows(f).filter(r=>!day||day===r.day);
 $('showN').textContent=T.showResults+results.length;$('showN').disabled=!$('f-max').validity.valid;
}}
function reset(){{day='';search='';filter=initialFilters();sort='price';$('search').value='';header();render()}}
function jump(id){{
 if(!all.has(id))return;
 document.querySelectorAll('#rows .selected').forEach(x=>{{x.classList.remove('selected');x.querySelector('.hit').setAttribute('aria-pressed','false')}});
 selected=id;
 const line=document.querySelector('[data-row="'+id+'"]');
 if(line){{line.classList.add('selected');line.querySelector('.hit').setAttribute('aria-pressed','true')}}
 showDetail(true);
}}
function restore(btn){{const n=btn.dataset.n;document.querySelector('[data-go="'+btn.dataset.go+'"][data-n="'+n+'"]')?.focus({{preventScroll:true}})}}
document.addEventListener('click',ev=>{{
 const btn=ev.target.closest('button[data-go]');
 if(!btn)return;
 const {{go,id,n}}=btn.dataset;
 switch(go){{
  case 'close':btn.closest('dialog').close();break;
  case 'mode':if(mode!==+n){{mode=+n;reset();restore(btn)}}break;
  case 'board':{{const b=btn.dataset.board||'';filter.board=(filter.board===b)?'':b;render();break;}}
  case 'date':day=n;render();restore(btn);break;
  case 'pick':jump(id);break;
  case 'meta':{{
   const box=btn.closest('.ticket').querySelector('.detailbody'), meta=box.querySelector('.offerlist');
   if(box.scrollTop>0&&box.scrollTop+box.clientHeight>=box.scrollHeight-4){{box.scrollTop=0}}
   else if(meta){{box.scrollTop=box.scrollTop+meta.getBoundingClientRect().top-box.getBoundingClientRect().top-7}}
   break;
  }}
  case 'full':case 'all':$('count').querySelector('button')?.remove();$('more')?.remove();$('rows').insertAdjacentHTML('beforeend',showing.slice(shownMax).map(row).join(''));shownMax=showing.length;break;
  case 'more':$('more').remove();$('rows').insertAdjacentHTML('beforeend',showing.slice(shownMax,shownMax+60).map(row).join(''));shownMax+=60;if(shownMax>=showing.length)$('count').querySelector('button')?.remove();appendMore();break;
  case 'filters':formFill(filter);$('tools').showModal();break;
  case 'apply':filter=formRead();$('tools').close();render();break;
  case 'reset-tools':formFill(initialFilters());break;
  case 'reset':reset();break;
  case 'add':case 'remove':changeCompare(id);break;
  case 'clear-vs':compared=[];compareUI();refreshButtons();break;
  case 'vs':openVS();break;
  case 'about':$('about').showModal();$('about').querySelector('.modalcontent').scrollTop=0;break;
  case 'verlinks':$('verlinks')?.showModal();break;
 }}
}});
document.addEventListener('scroll',e=>{{
 if(!e.target?.classList?.contains('detailbody'))return;
 const box=e.target, btn=box.closest('.ticket').querySelector('.jumpmeta');
 if(!btn)return;
 const bottom=box.scrollTop>0&&box.scrollTop+box.clientHeight>=box.scrollHeight-4;
 if(btn.dataset.up===String(bottom))return;
 btn.dataset.up=String(bottom);
 btn.innerHTML=esc(bottom?T.backTop:T.jumpQuotes)+ic('down');
}},true);
$('form').addEventListener('input',updateN);
$('sort').addEventListener('change',e=>{{sort=e.target.value;render()}});
$('search').addEventListener('input',e=>{{search=e.target.value;render()}});
$('mobile').addEventListener('close',()=>{{$('mobilebody').replaceChildren()}});
document.querySelectorAll('dialog').forEach(d=>d.addEventListener('click',e=>{{
 if(e.target!==d)return;const t=d.getBoundingClientRect();
 if(e.clientX<t.left||e.clientX>t.right||e.clientY<t.top||e.clientY>t.bottom)d.close();
}}));
compact.addEventListener('change',()=>{{if($('mobile').open)$('mobile').close();showDetail(false)}});
function hint(){{$('search').placeholder=innerWidth<400?T.searchPhMini:slim.matches?T.searchPhMid:T.searchPhFull}}
window.addEventListener('resize',hint);hint();reset();
}})();</script>
</body>
</html>
"""
    out_path.write_text(html_doc, encoding="utf-8")

    pruned_files: list[str] = []
    if keep_latest is not None and int(keep_latest) > 0:
        existing_html = sorted(
            [p for p in exports_dir.glob("*.html") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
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
        "viewer_version": "fare-viewer-v2",
        "items_count": len(viewer_rows),
        "eligible_count": eligible_idx,
        "held_count": held_idx,
        "quotes_count": sum(len(r["quotes"]) for r in viewer_rows),
        "has_trend_chart": len(hist_pts) >= 2,
        "verification_links_included": bool(ver_panel_html),
        "bytes": out_path.stat().st_size,
        "pruned_old_exports": pruned_files,
    }
