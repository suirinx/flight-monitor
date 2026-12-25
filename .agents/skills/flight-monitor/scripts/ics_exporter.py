"""Zero-dependency RFC 5545 (.ics) flight itinerary calendar exporter (IANA UTC + check-in reminders)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from ranking_engine import describe_itinerary_structure, localize_structure_text, localize_visa_note
from time_gate import airport_tz, parse_dt_to_utc, resolve_segment_utc_times
from travel_bridge import sanitize_text


def sanitize_filename_token(val: str, default: str = "itinerary") -> str:
    """Restrict user/config tokens used in .ics filenames to safe ASCII chars (no traversal/Windows-illegal chars)."""
    tok = re.sub(r"[^A-Za-z0-9._-]+", "_", str(val or "").strip()).strip("._-")
    return (tok[:80] if tok else default)


def _ics_escape(val: str) -> str:
    s = sanitize_text(str(val or ""))
    return (
        s.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _fold_ics_line(line: str) -> str:
    """Fold RFC 5545 lines to <= 75 UTF-8 octets with CRLF + single-space continuation."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    chunks: list[str] = []
    cur = ""
    cur_len = 0
    limit = 75
    for ch in line:
        ch_len = len(ch.encode("utf-8"))
        if cur_len + ch_len > limit and cur:
            chunks.append(cur)
            cur = " " + ch
            cur_len = 1 + ch_len
            limit = 75
        else:
            cur += ch
            cur_len += ch_len
    if cur:
        chunks.append(cur)
    return "\r\n".join(chunks)


def _fmt_ics_utc(dt_utc: datetime) -> str:
    return dt_utc.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def render_itinerary_ics(
    *,
    itinerary_id: str,
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    route_label: str = "",
    visa_note: str = "",
    lang: str = "zh",
    now_utc: datetime | None = None,
    warnings_out: list[str] | None = None,
) -> str:
    """Render one flight itinerary into a clean RFC 5545 .ics calendar string (zero PII/PNR)."""
    is_en = str(lang or "zh").strip().lower() == "en"
    _st = (lambda s: localize_structure_text(s, "en")) if is_en else (lambda s: s)
    _vn = (lambda s: localize_visa_note(s, "en")) if is_en else (lambda s: s)
    stamp = _fmt_ics_utc(now_utc or datetime.now(timezone.utc))
    desc = describe_itinerary_structure(legs, tickets)
    visa_clean = _vn(str(visa_note or "").strip())

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Flight Monitor//Flight Itinerary Calendar 1.0//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(route_label or itinerary_id)}",
    ]

    segs_enriched = desc.get("segments_enriched") or []
    prev_arr_utc: datetime | None = None
    for idx, sg in enumerate(segs_enriched, start=1):
        dep_i = str(sg.get("dep_iata") or "").strip().upper()
        arr_i = str(sg.get("arr_iata") or "").strip().upper()
        fno = str(sg.get("operating_flight_no") or f"SEG{idx}").strip().upper()
        dep_local = str(sg.get("dep_local") or "").strip()
        arr_local = str(sg.get("arr_local") or "").strip()
        if not dep_i or not arr_i or not dep_local or not arr_local:
            continue
        dep_tz_resolved = sg.get("dep_tz") or airport_tz(dep_i)
        arr_tz_resolved = sg.get("arr_tz") or airport_tz(arr_i)
        tz_warns: list[str] = []
        if not dep_tz_resolved:
            dep_tz = "UTC"
            tz_warns.append(f"UNKNOWN_AIRPORT_TZ:{dep_i} ({fno} dep fell back to UTC)")
        else:
            dep_tz = str(dep_tz_resolved)
        if not arr_tz_resolved:
            arr_tz = "UTC"
            tz_warns.append(f"UNKNOWN_AIRPORT_TZ:{arr_i} ({fno} arr fell back to UTC)")
        else:
            arr_tz = str(arr_tz_resolved)
        if tz_warns and warnings_out is not None:
            warnings_out.extend(tz_warns)
        try:
            dt_start, dt_end, _, _ = resolve_segment_utc_times(
                dep_local, dep_tz, arr_local, arr_tz, prev_arr_utc=prev_arr_utc
            )
        except Exception:
            continue
        if dt_end <= dt_start:
            continue
        prev_arr_utc = dt_end

        dir_lbl = _st(str(sg.get("leg_direction") or ""))
        dur_txt = _st(str(sg.get("flight_duration_text") or ""))
        lay_txt = _st(str(sg.get("layover_wait_text") or ""))
        seller = str(sg.get("seller") or "")
        bag = _st(str(sg.get("baggage_summary") or ""))
        burl = str(sg.get("booking_url") or "").strip()
        if not burl.startswith(("https://", "http://")):
            burl = ""

        summary = (
            f"Flight {fno}: {dep_i} -> {arr_i} ({dir_lbl})"
            if is_en
            else f"航班 {fno}：{dep_i} → {arr_i}（{dir_lbl}）"
        )
        desc_parts = [
            f"Route: {_st(desc.get('route_overview') or route_label)}" if is_en else f"路线：{_st(desc.get('route_overview') or route_label)}",
            f"Ticket: #{sg.get('ticket_no')} · {seller}" if is_en else f"所属机票：票{sg.get('ticket_no')} · {seller}",
            f"Local Time: {dep_local[:16].replace('T', ' ')} ({dep_tz}) -> {arr_local[:16].replace('T', ' ')} ({arr_tz})"
            if is_en
            else f"当地时间：{dep_local[:16].replace('T', ' ')} ({dep_tz}) → {arr_local[:16].replace('T', ' ')} ({arr_tz})",
        ]
        if dur_txt:
            desc_parts.append(f"Duration: {dur_txt}" if is_en else f"飞行时长：{dur_txt}")
        if lay_txt:
            desc_parts.append(f"Connection: {lay_txt}" if is_en else f"衔接提醒：{lay_txt}")
        if bag:
            desc_parts.append(f"Baggage: {bag}" if is_en else f"行李额：{bag}")
        if visa_clean:
            desc_parts.append(f"Visa: {visa_clean}" if is_en else f"签证提示：{visa_clean}")
        if tz_warns:
            desc_parts.append(
                f"Timezone Warning: {'; '.join(tz_warns)} — verify local departure/arrival time with airline"
                if is_en
                else f"时区告警：{'; '.join(tz_warns)}（未知机场时区已回退 UTC，请以航司当地时刻为准）"
            )
        if burl:
            desc_parts.append(f"Booking URL: {burl}" if is_en else f"购票链接：{burl}")

        uid = f"fm-{itinerary_id}-seg{idx}-{fno}-{dt_start.strftime('%Y%m%d%H%M')}@flight-monitor.local"
        ev_lines = [
            "BEGIN:VEVENT",
            f"UID:{_ics_escape(uid)}",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{_fmt_ics_utc(dt_start)}",
            f"DTEND:{_fmt_ics_utc(dt_end)}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"LOCATION:{_ics_escape(f'{dep_i} Airport -> {arr_i} Airport')}",
            f"DESCRIPTION:{_ics_escape(chr(10).join(desc_parts))}",
        ]
        if burl:
            safe_url = re.sub(r"[\r\n\x00-\x1f]+", "", str(burl)).strip()
            if safe_url.startswith(("http://", "https://")):
                ev_lines.append(f"URL:{safe_url}")
        # Add 24h online check-in alarm and 3h airport arrival alarm
        ev_lines.extend(
            [
                "BEGIN:VALARM",
                "TRIGGER:-PT24H",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_ics_escape(f'Online check-in opens for {fno} ({dep_i}->{arr_i})' if is_en else f'提醒：{fno}（{dep_i}→{arr_i}）开放值机，核对护照与行李')}",
                "END:VALARM",
                "BEGIN:VALARM",
                "TRIGGER:-PT3H",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_ics_escape(f'Head to airport for {fno} departing {dep_i}' if is_en else f'出发提醒：{fno} 即将从 {dep_i} 起飞，请提前抵达机场')}",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
        lines.extend(ev_lines)

    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold_ics_line(ln) for ln in lines) + "\r\n"


def export_itinerary_ics_from_ledger(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    route_label: str,
    output_path: Path,
    itinerary_id: str | None = None,
    run_id: str | None = None,
    lang: str = "zh",
) -> dict[str, Any]:
    """Read one itinerary (defaulting to latest run's #1 ranked deal) from SQLite and write an .ics file."""
    if run_id:
        rs = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
    else:
        rs = conn.execute(
            "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (task_key,)
        ).fetchone()
    if rs is None:
        raise ValueError(f"No runs found in ledger for task_key={task_key!r}")
    rid = str(rs["run_id"])
    row = None
    if itinerary_id:
        row = conn.execute(
            "SELECT * FROM top_history WHERE run_id = ? AND itinerary_id = ? LIMIT 1", (rid, itinerary_id)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM candidate_quotes WHERE run_id = ? AND itinerary_id = ? AND COALESCE(raw_itinerary_json, '') != '' LIMIT 1",
                (rid, itinerary_id),
            ).fetchone()
    else:
        main_mode = str(rs["rank_mode"] or "ITINERARY_TOP10").upper()
        row = conn.execute(
            "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC LIMIT 1",
            (rid, main_mode),
        ).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM top_history WHERE run_id = ? ORDER BY rank_num ASC LIMIT 1", (rid,)).fetchone()
    if row is None:
        raise ValueError(f"No matching itinerary found for task_key={task_key!r} run_id={rid!r} itinerary_id={itinerary_id!r}")

    iid = str(row["itinerary_id"])
    row_keys = set(row.keys())
    if "legs_json" in row_keys and "tickets_json" in row_keys:
        legs = json.loads(row["legs_json"] or "[]")
        tks = json.loads(row["tickets_json"] or "[]")
    else:
        raw_obj = json.loads(row["raw_itinerary_json"] or "{}") if "raw_itinerary_json" in row_keys else {}
        legs = list(raw_obj.get("legs") or [])
        tks = list(raw_obj.get("tickets") or [])
    visa_note = str((row["visa_note"] if "visa_note" in row_keys else "") or "")
    ics_warnings: list[str] = []
    ics_text = render_itinerary_ics(
        itinerary_id=iid,
        legs=legs,
        tickets=tks,
        route_label=route_label,
        visa_note=visa_note,
        lang=lang,
        warnings_out=ics_warnings,
    )
    if output_path.is_symlink() or (hasattr(output_path, "is_junction") and output_path.is_junction()):
        raise ValueError(f"Refusing to write ICS through symlink/junction: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.fm_tmp_{os.getpid()}")
    try:
        tmp_path.write_text(ics_text, encoding="utf-8", newline="")
        os.replace(tmp_path, output_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    emitted_events = ics_text.count("BEGIN:VEVENT")
    return {
        "ics_path": str(output_path),
        "filename": output_path.name,
        "run_id": rid,
        "itinerary_id": iid,
        "events_count": emitted_events,
        "warnings": ics_warnings,
        "lang": "en" if str(lang or "zh").strip().lower() == "en" else "zh",
    }
