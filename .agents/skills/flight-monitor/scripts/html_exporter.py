"""Zero-dependency single-file offline interactive HTML flight-deals dashboard exporter (--lang en|zh)."""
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
    localize_cny_text_to_currency,
    localize_structure_text,
    localize_visa_note,
    resolve_display_currency,
)


def _esc(val: Any) -> str:
    return html_mod.escape("" if val is None else str(val), quote=True)


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(Decimal(str(val)))
    except (InvalidOperation, ValueError):
        return None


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
) -> dict[str, Any]:
    """Generate a self-contained single-file interactive HTML dashboard from SQLite ledger (zero external CDN)."""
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
    analytics = json.loads(rs["analytics_json"] or "{}")
    fx_map = _load_fx_map(conn, rid)
    eff_ccy, _, disp_sym = resolve_display_currency(display_currency, fx_map)

    def _to_disp(val: Any) -> float | None:
        conv = convert_cny_to_display(val, eff_ccy, fx_map)
        return float(conv) if conv is not None else None

    flex_tip = analytics.get("flex_date_savings") if isinstance(analytics.get("flex_date_savings"), dict) else None

    # Gather board items across Main board (adapting to rank_mode) + Zero Transit-Visa TOP5 + Checked-Baggage TOP5
    if main_mode == "AIRPORT_TOP10":
        main_board_lbl = "Airport TOP10" if is_en else "出发机场 TOP10"
    elif main_mode == "ITINERARY_TOP5":
        main_board_lbl = "Main TOP5" if is_en else "主榜 TOP5"
    else:
        main_board_lbl = "Main TOP10" if is_en else "主榜 TOP10"
    board_specs = [
        ("main", main_mode, main_board_lbl),
        ("zero_transit", "ZERO_TRANSIT_TOP5", "Zero Transit-Visa TOP5" if is_en else "零待核过境签最优 TOP5"),
        ("checked_bag", "CHECKED_BAG_TOP5", "Checked-Baggage TOP5" if is_en else "含托运行李最优 TOP5"),
        ("city_best", "CITY_BEST_TOP10", "Best by Airport TOP10" if is_en else "分机场最优速览 TOP10"),
    ]
    items_data: list[dict[str, Any]] = []
    kpi_zero_low: float | None = None
    kpi_bag_low: float | None = None
    kpi_est_bag_low: float | None = None

    for b_key, q_mode, b_label in board_specs:
        rows = conn.execute(
            "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC",
            (rid, q_mode),
        ).fetchall()
        for r in rows:
            legs = json.loads(r["legs_json"] or "[]")
            tks = json.loads(r["tickets_json"] or "[]")
            desc = describe_itinerary_structure(legs, tks, purchase_structure=str(r["purchase_structure"] or ""))
            is_exec_basis = str(rs["price_basis"] or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL"
            eff_cny_raw = (r["executable_known_cny"] or r["total_cny"]) if is_exec_basis else r["total_cny"]
            tot_cny_dec = Decimal(str(eff_cny_raw)) if eff_cny_raw else None
            tot_disp_f = _to_disp(eff_cny_raw) or 0.0
            has_bag = has_checked_baggage_included({"tickets": tks})
            bag_est = estimate_checked_bag_addon(
                legs, tks, fx_map, ticket_total_cny=tot_cny_dec, already_checked_bag=has_bag
            )
            est_with_bag_disp_f = _to_disp(bag_est.get("estimated_with_bag_cny")) or tot_disp_f
            if b_key == "zero_transit" and (kpi_zero_low is None or tot_disp_f < kpi_zero_low):
                kpi_zero_low = tot_disp_f
            if b_key == "checked_bag" and (kpi_bag_low is None or tot_disp_f < kpi_bag_low):
                kpi_bag_low = tot_disp_f
            if kpi_est_bag_low is None or est_with_bag_disp_f < kpi_est_bag_low:
                kpi_est_bag_low = est_with_bag_disp_f

            visa_raw = str((r["visa_note"] if "visa_note" in r.keys() else "") or "").strip()
            visa_disp = _vn(visa_raw)
            has_visa_warn = "⚠" in visa_raw
            tier = str(r["effective_tier"] or "DISCOVERED")
            seller_type = str(r["seller_type_summary"] or "OTA")
            primary_url = str(desc.get("primary_booking_url") or "")
            if not primary_url.startswith(("https://", "http://")):
                primary_url = ""
            ticket_links: list[dict[str, str]] = []
            for idx_t, tk in enumerate(tks, start=1):
                u = str(tk.get("booking_url") or "").strip()
                if u.startswith(("https://", "http://")):
                    ticket_links.append(
                        {
                            "label": (f"Ticket {idx_t}: {tk.get('seller')}" if is_en else f"票{idx_t}：{tk.get('seller')}"),
                            "url": u,
                            "price": f"{tk.get('currency') or 'CNY'} {tk.get('orig_sum') or tk.get('price_orig') or ''}",
                        }
                    )

            segs_ui: list[dict[str, str]] = []
            for sg in desc.get("segments_enriched") or []:
                segs_ui.append(
                    {
                        "ticket_no": str(sg.get("ticket_no") or "1"),
                        "direction": _st(str(sg.get("leg_direction") or "")),
                        "flight_no": str(sg.get("operating_flight_no") or ""),
                        "dep": str(sg.get("dep_iata") or ""),
                        "arr": str(sg.get("arr_iata") or ""),
                        "dep_local": str(sg.get("dep_local") or "")[:16].replace("T", " "),
                        "arr_local": str(sg.get("arr_local") or "")[:16].replace("T", " "),
                        "duration": _st(str(sg.get("flight_duration_text") or "")),
                        "layover": _st(str(sg.get("layover_wait_text") or "")),
                    }
                )

            items_data.append(
                {
                    "board": b_key,
                    "board_label": b_label,
                    "rank": int(r["rank_num"]),
                    "itinerary_id": str(r["itinerary_id"]),
                    "route": _st(desc["route_overview"]),
                    "structure": _st(desc["ticket_structure_summary"]),
                    "price_cny": round(tot_disp_f, 2),
                    "est_with_bag_cny": round(est_with_bag_disp_f, 2),
                    "bag_fee_status": bag_est["bag_fee_status"],
                    "bag_fee_note": localize_cny_text_to_currency(bag_est["bag_fee_note_en"] if is_en else bag_est["bag_fee_note"], eff_ccy, fx_map),
                    "baggage": _st(desc["baggage_combined_text"]) or ("Unverified" if is_en else "待核实"),
                    "has_bag": has_bag,
                    "tier": tier,
                    "is_l3": tier == "BOOKING_CHECKED",
                    "seller": str(r["seller_summary"] or ""),
                    "seller_type": seller_type,
                    "is_direct": seller_type == "DIRECT_AIRLINE",
                    "direct_note": localize_cny_text_to_currency(_st(str(r["direct_airline_note"] or "")), eff_ccy, fx_map),
                    "visa_note": visa_disp,
                    "has_visa_warn": has_visa_warn,
                    "primary_url": primary_url,
                    "ticket_links": ticket_links,
                    "segments": segs_ui,
                }
            )

    # Historical price series for interactive SVG trend chart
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

    from time_gate import normalize_search_mode
    s_mode = normalize_search_mode(analytics.get("search_mode"))
    mode_lbl = (
        {"hybrid": "Hybrid (Rule B)", "browser_only": "Browser-Only Fallback (Rule A)", "dual_compare": "Dual-Compare (Rule A + B)"}
        if is_en
        else {"hybrid": "混合模式（规则 B）", "browser_only": "纯浏览器兜底（规则 A）", "dual_compare": "双模式对照（规则 A+B）"}
    )[s_mode]

    # Pure single-language UI copy dictionary
    t = (
        {
            "title": f"Flight Monitor · {route_label}",
            "subtitle": f"Updated {rs['beijing_time']} (UTC+8) · {mode_lbl} · Read-Only Verified Flight Deals ({eff_ccy})",
            "kpi_lowest": "Lowest Found",
            "kpi_l3": "L3 Checkout Verified",
            "kpi_est_bag": "Est. With 20kg Bag",
            "kpi_zero": "Zero Transit-Visa Best",
            "kpi_bag": "Checked-Bag Included",
            "kpi_days": "Days Until Departure",
            "advice_lbl": "Booking-Timing Advice",
            "tab_all": "All Boards",
            "tab_main": main_board_lbl,
            "tab_zero": "Zero Transit-Visa TOP5",
            "tab_bag": "Checked-Bag TOP5",
            "tab_city": "Best by Airport TOP10",
            "tog_l3": "L3 Verified Only",
            "tog_dir": "Direct Airline Only",
            "tog_est": "Sort by Est. +20kg Bag",
            "search_ph": "Filter by airport, airline, or flight no (e.g. MAD, CX, BCN)...",
            "chart_title": f"Price History Trend ({eff_ccy})",
            "btn_book": "Open Booking Page",
            "btn_segs": "Segment Details",
            "visa_clear": "No transit-visa alert",
            "bare_lbl": "Ticket Total",
            "est_lbl": "Est. w/ 20kg Bag",
            "no_match": "No itineraries match the current filters.",
            "footer": "Generated locally by Flight Monitor · Strictly read-only (never books or handles payment details).",
            "col_dir": "Leg",
            "col_fno": "Flight",
            "col_rt": "Route",
            "col_tm": "Local Times",
            "col_dur": "Duration",
            "col_lay": "Layover / Transfer",
            "leg_low": "Lowest",
            "leg_l3": "L3 Verified",
            "sym": disp_sym,
            "ccy": eff_ccy,
        }
        if is_en
        else {
            "title": f"机票比价交互看板 · {route_label}",
            "subtitle": f"更新时间 {rs['beijing_time']} (北京时间) · {mode_lbl} · 纯只读确定性核价结果（展示币种：{eff_ccy}）",
            "kpi_lowest": "本轮最低价",
            "kpi_l3": "预订页 L3 实核最低",
            "kpi_est_bag": "预估含托运最低",
            "kpi_zero": "零待核过境签最优",
            "kpi_bag": "含免费托运最优",
            "kpi_days": "距出发剩余",
            "advice_lbl": "购票时机建议",
            "tab_all": "全部榜单",
            "tab_main": main_board_lbl,
            "tab_zero": "零待核过境签 TOP5",
            "tab_bag": "含托运行李 TOP5",
            "tab_city": "分机场最优 TOP10",
            "tog_l3": "仅看 L3 实核",
            "tog_dir": "仅看航司直出",
            "tog_est": "按预估含托运总价排序",
            "search_ph": "搜索机场、航司或航班号（如 MAD、CX、BCN、直飞）...",
            "chart_title": f"历史最低价走势图（{eff_ccy}）",
            "btn_book": "直达购票页",
            "btn_segs": "展开逐段明细",
            "visa_clear": "无过境签提示",
            "bare_lbl": "机票总价",
            "est_lbl": "预估含托运",
            "no_match": "当前筛选条件下暂无匹配方案。",
            "footer": "由 Flight Monitor 本地生成 · 严格只查不订不付款，所有价格均以航司/平台实时结算页为准。",
            "col_dir": "航向",
            "col_fno": "航班号",
            "col_rt": "航段",
            "col_tm": "当地起降",
            "col_dur": "航程",
            "col_lay": "中途等待与衔接",
            "leg_low": "最低价",
            "leg_l3": "L3 实核",
            "sym": disp_sym,
            "ccy": eff_ccy,
        }
    )

    def _fmt_cny(v: float | None) -> str:
        return f"{disp_sym}{v:,.0f}" if v is not None else "N/A"

    days_disp = (f"{d_rem}d" if is_en else f"{d_rem} 天") if d_rem is not None else "N/A"

    advice_banner = ""
    if advice and advice.get("action") and advice["action"] != "INSUFFICIENT_DATA":
        act = str(advice["action"])
        conf = str(advice.get("confidence") or "")
        reason = str(advice.get("reason_en") if is_en else advice.get("reason_zh") or "")
        cls_a = "adv-buy" if act == "BUY_NOW" else ("adv-soon" if act == "BOOK_SOON" else "adv-wait")
        advice_banner = (
            f'<div class="banner {cls_a}">'
            f'<span class="badge-act">{_esc(t["advice_lbl"])}: {_esc(act)} · {_esc(conf)}</span>'
            f'<span>{_esc(reason)}</span>'
            f"</div>"
        )

    flex_banner = ""
    if flex_tip:
        ftxt = localize_cny_text_to_currency(str(flex_tip.get("tip_en") if is_en else flex_tip.get("tip_zh") or ""), eff_ccy, fx_map)
        if ftxt:
            flex_banner = f'<div class="banner adv-flex"><strong>📅</strong> <span>{_esc(ftxt)}</span></div>'

    mode_compare_banner = ""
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
                mc_parts.append(f"{lbl_e if is_en else lbl_z}: {_fmt_cny(v_disp)}")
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
            mode_compare_banner = (
                f'<div class="banner adv-soon">'
                f'<span class="badge-act">{_esc(mc_badge)}</span>'
                f'<span>{_esc(" · ".join(mc_parts))}</span>'
                f"</div>"
            )

    gateway_banner = ""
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
                    lh_b = f"{lh_rt} {_fmt_cny(_to_disp(lh.get('approx_cny')))}"
                fd_b = ""
                if fd and _to_disp(fd.get("approx_cny")) is not None:
                    fd_o = str(fd.get("origin") or ("" if is_origin_gw else gc)).strip().upper()
                    fd_d = str(fd.get("dest") or (gc if is_origin_gw else "")).strip().upper()
                    fd_rt = f"{fd_o}{arr_h}{fd_d}" if (fd_o and fd_d) else gc
                    fd_m = (" [HSR]" if is_en else " [高铁]") if str(fd.get("mode") or "").strip().upper() == "HSR" else ""
                    fd_b = f"{fd_rt}{fd_m} {_fmt_cny(_to_disp(fd.get('approx_cny')))}"
                db = [b for b in ((fd_b, lh_b) if is_origin_gw else (lh_b, fd_b)) if b]
                det = f" ({' + '.join(db)})" if db else ""
                unver = (
                    (" [unverified connection timing]" if is_en else " [⚠独立最低·需核对衔接时间]")
                    if g.get("connection_feasible") is False
                    else ""
                )
                gw_items_h.append(f"{gc} {_fmt_cny(comb_h)}{det}{unver}")
            elif lh and _to_disp(lh.get("approx_cny")) is not None:
                gw_items_h.append(f"{gc} {_fmt_cny(_to_disp(lh.get('approx_cny')))}")
        if gw_items_h:
            gw_badge = "Nearby Gateways Ref" if is_en else "周边洲际门户参考"
            gateway_banner = (
                f'<div class="banner adv-wait">'
                f'<span class="badge-act">{_esc(gw_badge)}</span>'
                f'<span>{_esc((" | " if is_en else "｜").join(gw_items_h))}</span>'
                f"</div>"
            )

    # Embed JSON safely for inline JS (escape <, >, U+2028, U+2029 against any HTML5 script-data breakout)
    def _safe_js_json(obj: Any) -> str:
        return (
            json.dumps(obj, ensure_ascii=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    safe_items_json = _safe_js_json(items_data)
    safe_hist_json = _safe_js_json(hist_pts)
    safe_i18n_json = _safe_js_json(t)
    city_tab_btn = (
        f'<button class="btn" data-board="city_best">{_esc(t["tab_city"])}</button>'
        if any(it.get("board") == "city_best" for it in items_data)
        else ""
    )

    html_doc = f"""<!doctype html>
<html lang="{'en' if is_en else 'zh-CN'}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(t['title'])}</title>
<style>
  :root {{
    --bg: #f1f5f9; --card: #ffffff; --ink: #0f172a; --muted: #64748b; --line: #e2e8f0;
    --brand: #1d4ed8; --brand-soft: #eff6ff; --ok: #047857; --ok-bg: #ecfdf5;
    --warn: #b45309; --warn-bg: #fffbeb; --danger: #b91c1c; --danger-bg: #fef2f2;
    --navy: #0f172a;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif; background: var(--bg); color: var(--ink); line-height: 1.5; }}
  .hero {{ background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%); color: #fff; padding: 24px 20px 28px; }}
  .wrap {{ max-width: 1220px; margin: 0 auto; }}
  .hero h1 {{ font-size: 22px; font-weight: 800; letter-spacing: -0.01em; }}
  .hero .sub {{ font-size: 13px; color: #cbd5e1; margin-top: 4px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-top: 18px; }}
  .kpi {{ background: rgba(255,255,255,.10); border: 1px solid rgba(255,255,255,.16); border-radius: 12px; padding: 12px 14px; backdrop-filter: blur(6px); }}
  .kpi .lbl {{ font-size: 11.5px; color: #cbd5e1; }}
  .kpi .val {{ font-size: 21px; font-weight: 800; margin-top: 2px; color: #fff; }}
  .kpi .val.green {{ color: #6ee7b7; }}
  .kpi .val.amber {{ color: #fde68a; }}
  .main {{ padding: 18px 20px 44px; }}
  .banner {{ border-radius: 12px; padding: 12px 16px; margin-bottom: 12px; display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 13.5px; border: 1px solid transparent; }}
  .adv-buy {{ background: var(--ok-bg); color: #065f46; border-color: #a7f3d0; }}
  .adv-soon {{ background: var(--warn-bg); color: #92400e; border-color: #fde68a; }}
  .adv-wait {{ background: var(--brand-soft); color: #1e40af; border-color: #bfdbfe; }}
  .adv-flex {{ background: #f5f3ff; color: #5b21b6; border-color: #ddd6fe; }}
  .badge-act {{ font-weight: 800; padding: 3px 9px; border-radius: 999px; background: rgba(0,0,0,.07); font-size: 12px; }}
  .controls {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; margin-bottom: 16px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; box-shadow: 0 2px 8px rgba(15,23,42,.04); }}
  .tabs, .toggles {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .btn {{ border: 1px solid var(--line); background: #fff; color: #334155; padding: 7px 13px; border-radius: 999px; font-size: 12.5px; font-weight: 600; cursor: pointer; transition: all .15s; }}
  .btn:hover {{ border-color: var(--brand); color: var(--brand); }}
  .btn.active {{ background: var(--brand); color: #fff; border-color: var(--brand); }}
  .btn.tog.active {{ background: #0f172a; color: #fff; border-color: #0f172a; }}
  .search-box {{ flex: 1 1 240px; min-width: 220px; border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; font-size: 13px; outline: none; }}
  .search-box:focus {{ border-color: var(--brand); box-shadow: 0 0 0 3px rgba(29,78,216,.12); }}
  .chart-card {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 14px 18px; margin-bottom: 16px; }}
  .chart-card h2 {{ font-size: 14px; font-weight: 700; color: #1e3a8a; margin-bottom: 8px; }}
  .cards {{ display: grid; gap: 12px; }}
  .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px; box-shadow: 0 2px 8px rgba(15,23,42,.04); transition: border-color .15s; }}
  .card:hover {{ border-color: #93c5fd; }}
  .card-top {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; }}
  .left-meta {{ flex: 1 1 480px; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; align-items: center; }}
  .pill {{ font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px; }}
  .p-main {{ background: #dbeafe; color: #1d4ed8; }}
  .p-zero {{ background: #d1fae5; color: #047857; }}
  .p-bag {{ background: #fef3c7; color: #b45309; }}
  .p-city {{ background: #e0e7ff; color: #3730a3; }}
  .p-l3 {{ background: #dcfce7; color: #15803d; }}
  .p-disc {{ background: #f1f5f9; color: #475569; }}
  .route-title {{ font-size: 16.5px; font-weight: 800; color: var(--ink); }}
  .struct {{ font-size: 12.5px; color: var(--muted); margin-top: 2px; }}
  .price-col {{ text-align: right; min-width: 170px; }}
  .price-big {{ font-size: 24px; font-weight: 900; color: #b91c1c; letter-spacing: -0.02em; }}
  .price-sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; font-size: 12px; }}
  .tag-ok {{ background: var(--ok-bg); color: var(--ok); padding: 3px 9px; border-radius: 8px; font-weight: 600; }}
  .tag-warn {{ background: var(--danger-bg); color: var(--danger); padding: 3px 9px; border-radius: 8px; font-weight: 600; }}
  .tag-info {{ background: #f8fafc; color: #334155; border: 1px solid var(--line); padding: 3px 9px; border-radius: 8px; }}
  .actions {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; align-items: center; }}
  .link-btn {{ display: inline-block; text-decoration: none; background: var(--brand); color: #fff; font-size: 12.5px; font-weight: 700; padding: 7px 14px; border-radius: 9px; }}
  .link-btn:hover {{ background: #1e40af; }}
  .link-btn.sec {{ background: #f1f5f9; color: #1e293b; border: 1px solid #cbd5e1; }}
  .seg-box {{ margin-top: 12px; border-top: 1px dashed var(--line); padding-top: 10px; overflow-x: auto; }}
  .seg-table {{ width: 100%; border-collapse: collapse; font-size: 12.2px; }}
  .seg-table th {{ text-align: left; color: var(--muted); font-weight: 700; padding: 6px 8px; border-bottom: 1px solid var(--line); }}
  .seg-table td {{ padding: 6px 8px; border-bottom: 1px solid #f1f5f9; }}
  .mono {{ font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace; font-size: 11.8px; }}
  .empty {{ text-align: center; padding: 36px; color: var(--muted); background: var(--card); border-radius: 14px; border: 1px dashed var(--line); }}
  footer {{ text-align: center; font-size: 12px; color: var(--muted); margin-top: 28px; }}
</style>
</head>
<body>
  <header class="hero">
    <div class="wrap">
      <h1>✈️ {_esc(t['title'])}</h1>
      <div class="sub">{_esc(t['subtitle'])}</div>
      <div class="kpis">
        <div class="kpi"><div class="lbl">{_esc(t['kpi_lowest'])}</div><div class="val">{_esc(_fmt_cny(low_f))}</div></div>
        <div class="kpi"><div class="lbl">{_esc(t['kpi_l3'])}</div><div class="val green">{_esc(_fmt_cny(bc_f))}</div></div>
        <div class="kpi"><div class="lbl">{_esc(t['kpi_est_bag'])}</div><div class="val amber">{_esc(_fmt_cny(kpi_est_bag_low))}</div></div>
        <div class="kpi"><div class="lbl">{_esc(t['kpi_zero'])}</div><div class="val">{_esc(_fmt_cny(kpi_zero_low))}</div></div>
        <div class="kpi"><div class="lbl">{_esc(t['kpi_bag'])}</div><div class="val">{_esc(_fmt_cny(kpi_bag_low))}</div></div>
        <div class="kpi"><div class="lbl">{_esc(t['kpi_days'])}</div><div class="val">{_esc(days_disp)}</div></div>
      </div>
    </div>
  </header>
  <main class="main">
    <div class="wrap">
      {advice_banner}
      {mode_compare_banner}
      {gateway_banner}
      {flex_banner}
      <section id="chartWrap" class="chart-card" style="display:none">
        <h2>📈 {_esc(t['chart_title'])}</h2>
        <div id="chartSvg"></div>
      </section>
      <section class="controls">
        <div class="tabs" id="boardTabs">
          <button class="btn active" data-board="main">{_esc(t['tab_main'])}</button>
          <button class="btn" data-board="zero_transit">{_esc(t['tab_zero'])}</button>
          <button class="btn" data-board="checked_bag">{_esc(t['tab_bag'])}</button>
          {city_tab_btn}
          <button class="btn" data-board="all">{_esc(t['tab_all'])}</button>
        </div>
        <div class="toggles">
          <button class="btn tog" id="togL3">{_esc(t['tog_l3'])}</button>
          <button class="btn tog" id="togDir">{_esc(t['tog_dir'])}</button>
          <button class="btn tog" id="togEst">{_esc(t['tog_est'])}</button>
        </div>
        <input class="search-box" id="qInput" type="search" placeholder="{_esc(t['search_ph'])}" />
      </section>
      <section id="cards" class="cards"></section>
      <footer>{_esc(t['footer'])}</footer>
    </div>
  </main>
<script>
const ITEMS = {safe_items_json};
const HIST = {safe_hist_json};
const I18N = {safe_i18n_json};
const state = {{ board: 'main', l3: false, direct: false, estBag: false, q: '' }};

function esc(s) {{
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}
function fmtCny(v) {{
  return (I18N.sym || '¥') + Number(v || 0).toLocaleString(undefined, {{ maximumFractionDigits: 0 }});
}}
function renderChart() {{
  if (!HIST || HIST.length < 2) return;
  document.getElementById('chartWrap').style.display = 'block';
  const W = 920, H = 180, padL = 62, padR = 46, padT = 24, padB = 34;
  const allVals = HIST.flatMap(p => p.l3 != null ? [p.lowest, p.l3] : [p.lowest]);
  const minV = Math.min(...allVals) * 0.96, maxV = Math.max(...allVals) * 1.04;
  const span = Math.max(1, maxV - minV);
  const px = i => padL + (i / Math.max(1, HIST.length - 1)) * (W - padL - padR);
  const py = v => H - padB - ((v - minV) / span) * (H - padT - padB);
  const poly = HIST.map((p, i) => px(i).toFixed(1) + ',' + py(p.lowest).toFixed(1)).join(' ');
  const l3Pts = HIST.map((p, i) => p.l3 != null ? {{ i, v: p.l3, ts: p.ts }} : null).filter(Boolean);
  const l3Poly = l3Pts.length >= 2
    ? `<polyline fill="none" stroke="#10b981" stroke-width="2.2" stroke-dasharray="5,4" points="${{l3Pts.map(q => px(q.i).toFixed(1) + ',' + py(q.v).toFixed(1)).join(' ')}}"/>`
      + l3Pts.map(q => `<circle cx="${{px(q.i).toFixed(1)}}" cy="${{py(q.v).toFixed(1)}}" r="3.8" fill="#10b981" stroke="#fff" stroke-width="1.5"><title>L3 ${{esc(q.ts)}}: ${{fmtCny(q.v)}}</title></circle>`).join('')
    : '';
  const step = Math.max(1, Math.ceil(HIST.length / 9));
  const dots = HIST.map((p, i) => {{
    const x = px(i).toFixed(1), y = py(p.lowest).toFixed(1);
    const showLbl = (i === 0 || i === HIST.length - 1 || i % step === 0);
    const lblY = (p.l3 != null && p.l3 > p.lowest) ? (Number(y) + 17).toFixed(1) : (Number(y) - 10).toFixed(1);
    return `<circle cx="${{x}}" cy="${{y}}" r="5" fill="#2563eb" stroke="#fff" stroke-width="2"><title>${{esc(p.ts)}}: ${{fmtCny(p.lowest)}}</title></circle>` +
      (showLbl ? `<text x="${{x}}" y="${{lblY}}" text-anchor="middle" font-size="11" font-weight="700" fill="#1e3a8a">${{fmtCny(p.lowest)}}</text>` : '') +
      (showLbl ? `<text x="${{x}}" y="${{H - 10}}" text-anchor="middle" font-size="10.5" fill="#64748b">${{esc(p.ts.slice(0, 10))}}</text>` : '');
  }}).join('');
  const legend = l3Pts.length >= 2
    ? `<g font-size="10.5" font-weight="600"><line x1="${{W - 220}}" y1="12" x2="${{W - 200}}" y2="12" stroke="#2563eb" stroke-width="3"/><text x="${{W - 195}}" y="15" fill="#1e3a8a">${{esc(I18N.leg_low)}}</text><line x1="${{W - 135}}" y1="12" x2="${{W - 115}}" y2="12" stroke="#10b981" stroke-width="2.2" stroke-dasharray="4,3"/><text x="${{W - 110}}" y="15" fill="#047857">${{esc(I18N.leg_l3)}}</text></g>`
    : '';
  document.getElementById('chartSvg').innerHTML =
    `<svg viewBox="0 0 ${{W}} ${{H}}" style="width:100%;height:auto;max-height:195px">` +
    `${{legend}}<line x1="${{padL}}" y1="${{padT}}" x2="${{padL}}" y2="${{H - padB}}" stroke="#cbd5e1"/>` +
    `<line x1="${{padL}}" y1="${{H - padB}}" x2="${{W - padR}}" y2="${{H - padB}}" stroke="#cbd5e1"/>` +
    `${{l3Poly}}<polyline fill="none" stroke="#2563eb" stroke-width="3" points="${{poly}}"/>${{dots}}</svg>`;
}}
function renderCards() {{
  let list = ITEMS.filter(it => {{
    if (state.board !== 'all' && it.board !== state.board) return false;
    if (state.l3 && !it.is_l3) return false;
    if (state.direct && !it.is_direct) return false;
    if (state.q) {{
      const hay = (it.route + ' ' + it.seller + ' ' + it.structure + ' ' + it.visa_note + ' ' + it.segments.map(s => s.flight_no + ' ' + s.dep + ' ' + s.arr).join(' ')).toLowerCase();
      if (!hay.includes(state.q)) return false;
    }}
    return true;
  }});
  if (state.estBag) {{
    list = [...list].sort((a, b) => a.est_with_bag_cny - b.est_with_bag_cny);
  }}
  const root = document.getElementById('cards');
  if (!list.length) {{
    root.innerHTML = `<div class="empty">${{esc(I18N.no_match)}}</div>`;
    return;
  }}
  root.innerHTML = list.map((it, idx) => {{
    const pCls = it.board === 'main' ? 'p-main' : (it.board === 'zero_transit' ? 'p-zero' : (it.board === 'city_best' ? 'p-city' : 'p-bag'));
    const tCls = it.is_l3 ? 'p-l3' : 'p-disc';
    const shownPrice = state.estBag ? it.est_with_bag_cny : it.price_cny;
    const altPriceLine = state.estBag
      ? `${{esc(I18N.bare_lbl)}}: ${{fmtCny(it.price_cny)}}`
      : (it.bag_fee_status === 'ESTIMATED' ? `${{esc(I18N.est_lbl)}}: ${{fmtCny(it.est_with_bag_cny)}}` : esc(it.bag_fee_note));
    const visaHtml = it.has_visa_warn
      ? `<span class="tag-warn">${{esc(it.visa_note)}}</span>`
      : `<span class="tag-ok">✓ ${{esc(it.visa_note || I18N.visa_clear)}}</span>`;
    const linksHtml = it.ticket_links.map(lk => `<a class="link-btn" href="${{esc(lk.url)}}" target="_blank" rel="noopener noreferrer">${{esc(lk.label)}} · ${{esc(lk.price)}}</a>`).join('');
    const segRows = it.segments.map(s =>
      `<tr><td>${{esc(s.direction)}}</td><td class="mono"><strong>${{esc(s.flight_no)}}</strong></td><td>${{esc(s.dep)}} → ${{esc(s.arr)}}</td><td class="mono">${{esc(s.dep_local)}} → ${{esc(s.arr_local)}}</td><td>${{esc(s.duration)}}</td><td>${{esc(s.layover)}}</td></tr>`
    ).join('');
    return `<article class="card">
      <div class="card-top">
        <div class="left-meta">
          <div class="pills">
            <span class="pill ${{pCls}}">${{esc(it.board_label)}} #${{it.rank}}</span>
            <span class="pill ${{tCls}}">${{esc(it.tier)}} · ${{esc(it.seller_type)}}</span>
          </div>
          <div class="route-title">${{esc(it.route)}}</div>
          <div class="struct">${{esc(it.structure)}} · ${{esc(it.seller)}}</div>
        </div>
        <div class="price-col">
          <div class="price-big">${{fmtCny(shownPrice)}}</div>
          <div class="price-sub">${{altPriceLine}}</div>
        </div>
      </div>
      <div class="tags">
        ${{visaHtml}}
        <span class="tag-info">🧳 ${{esc(it.baggage)}}</span>
        ${{it.bag_fee_status === 'ESTIMATED' ? `<span class="tag-info">⚖️ ${{esc(it.bag_fee_note)}}</span>` : ''}}
        ${{it.direct_note ? `<span class="tag-info">✈️ ${{esc(it.direct_note)}}</span>` : ''}}
      </div>
      <div class="actions">
        ${{linksHtml}}
        <button class="btn" onclick="const b=document.getElementById('seg-${{idx}}');b.style.display=b.style.display==='none'?'block':'none';">${{esc(I18N.btn_segs)}} (${{it.segments.length}})</button>
      </div>
      <div class="seg-box" id="seg-${{idx}}" style="display:${{idx < 2 ? 'block' : 'none'}}">
        <table class="seg-table">
          <thead><tr><th>${{esc(I18N.col_dir)}}</th><th>${{esc(I18N.col_fno)}}</th><th>${{esc(I18N.col_rt)}}</th><th>${{esc(I18N.col_tm)}}</th><th>${{esc(I18N.col_dur)}}</th><th>${{esc(I18N.col_lay)}}</th></tr></thead>
          <tbody>${{segRows}}</tbody>
        </table>
      </div>
    </article>`;
  }}).join('');
}}

document.querySelectorAll('#boardTabs .btn').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('#boardTabs .btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    state.board = btn.dataset.board;
    renderCards();
  }});
}});
document.getElementById('togL3').addEventListener('click', e => {{ state.l3 = !state.l3; e.target.classList.toggle('active', state.l3); renderCards(); }});
document.getElementById('togDir').addEventListener('click', e => {{ state.direct = !state.direct; e.target.classList.toggle('active', state.direct); renderCards(); }});
document.getElementById('togEst').addEventListener('click', e => {{ state.estBag = !state.estBag; e.target.classList.toggle('active', state.estBag); renderCards(); }});
document.getElementById('qInput').addEventListener('input', e => {{ state.q = e.target.value.trim().toLowerCase(); renderCards(); }});
renderChart();
renderCards();
</script>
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
        "items_count": len(items_data),
        "has_trend_chart": len(hist_pts) >= 2,
        "bytes": out_path.stat().st_size,
        "pruned_old_exports": pruned_files,
    }
