"""Deterministic human-readable multi-sheet Excel workbook exporter and post-export verification assertions."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import posixpath
import re
import sqlite3
from typing import Any
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ranking_engine import describe_itinerary_structure, localize_structure_text, localize_visa_note

HEADER_FILL = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Microsoft YaHei", size=10, color="111827")
LINK_FONT = Font(name="Microsoft YaHei", size=10, color="0563C1", underline="single")
HEADER_FONT_EN = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
BODY_FONT_EN = Font(name="Calibri", size=10, color="111827")
LINK_FONT_EN = Font(name="Calibri", size=10, color="0563C1", underline="single")
ALIGN_HEADER = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_NUM = Alignment(horizontal="right", vertical="top")
ALIGN_WRAP = Alignment(horizontal="left", vertical="top", wrap_text=True)
ALIGN_LEFT = Alignment(horizontal="left", vertical="top")

GROUP_FILLS = {
    "主榜TOP10": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "主榜TOP5": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "机场TOP10": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "零待核过境签最优TOP5": PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid"),
    "含托运行李最优TOP5": PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid"),
    "分机场最优速览TOP10": PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid"),
    "签证剔除备选(有签可备选)": PatternFill(start_color="FDF2F8", end_color="FDF2F8", fill_type="solid"),
    "Main TOP10": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "Main TOP5": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "Airport TOP10": PatternFill(start_color="F0F6FC", end_color="F0F6FC", fill_type="solid"),
    "Zero Transit-Visa TOP5": PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid"),
    "Checked-Baggage TOP5": PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid"),
    "Best by Airport TOP10": PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid"),
    "Visa-Excluded Alternative": PatternFill(start_color="FDF2F8", end_color="FDF2F8", fill_type="solid"),
}
ZEBRA_ALT_FILL = PatternFill(start_color="F9FAFB", end_color="F9FAFB", fill_type="solid")
THIN_BORDER = Border(
    left=Side(style="thin", color="D1D5DB"),
    right=Side(style="thin", color="D1D5DB"),
    top=Side(style="thin", color="D1D5DB"),
    bottom=Side(style="thin", color="D1D5DB"),
)

EXCEL_ERROR_TOKENS = ("#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#N/A", "#NULL!")
_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FIRST_URL_RE = re.compile(r"https?://[^\s]+")

CORE_SHEETS = [
    "精选方案速览",
    "分票明细",
    "全量检索底表",
    "总览",
    "轮次汇总",
    "TOP5历史",
    "航班记录",
    "覆盖与异常",
    "任务配置",
    "汇率快照",
    "候选报价",
    "提醒记录",
]

CORE_SHEETS_EN = [
    "Top Picks Overview",
    "Ticket & Segment Details",
    "Full Search Archive",
    "Overview",
    "Run Summary",
    "TOP5 History",
    "Flight Records",
    "Coverage & Anomalies",
    "Task Config",
    "FX Snapshots",
    "Candidate Quotes",
    "Reminders",
]

_SHEET_MAP_EN = {
    "精选方案速览": "Top Picks Overview",
    "分票明细": "Ticket & Segment Details",
    "全量检索底表": "Full Search Archive",
    "总览": "Overview",
    "轮次汇总": "Run Summary",
    "TOP10历史": "TOP10 History",
    "专题TOP5历史": "Specialty TOP5 History",
    "TOP5历史": "TOP5 History",
    "机场TOP10历史": "Airport TOP10 History",
    "航班记录": "Flight Records",
    "覆盖与异常": "Coverage & Anomalies",
    "任务配置": "Task Config",
    "汇率快照": "FX Snapshots",
    "候选报价": "Candidate Quotes",
    "提醒记录": "Reminders",
}


_FORMULA_INJECT_RE = re.compile(r"^[+-](?:\s*[A-Za-z_@(=]|\d[\d.,]*\s*[+\-*/])")


def _sanitize_cell(val: Any) -> Any:
    """Strip illegal XML control chars and neutralize accidental formula injection (=, @, formula-like +/-)."""
    if not isinstance(val, str):
        return val
    cleaned = _ILLEGAL_XML_RE.sub("", val)
    stripped = cleaned.lstrip()
    if stripped.startswith(("=", "@")) or _FORMULA_INJECT_RE.match(stripped):
        return "'" + cleaned
    return cleaned


def _to_number(val: Any) -> float | None:
    """Convert numeric string to finite float for true Excel numeric cells; return None if blank/non-numeric."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else None
    s = str(val).strip()
    if not s:
        return None
    try:
        f = float(s)
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def _display_width(text: str) -> int:
    """Calculate max single-line visual width treating East-Asian wide/fullwidth chars as 2 units."""
    max_w = 0
    for line in str(text).splitlines() or [""]:
        if line.isascii():
            w = len(line)
        else:
            w = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in line)
        if w > max_w:
            max_w = w
    return max_w


def _estimate_wrapped_lines(val: Any, col_width: int) -> int:
    if val is None:
        return 1
    s = str(val)
    if not s:
        return 1
    eff_w = max(10, col_width - 3)
    total = 0
    for line in s.splitlines() or [""]:
        lw = (
            len(line)
            if line.isascii()
            else sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in line)
        )
        total += max(1, math.ceil(lw / eff_w))
    return total


def _write_table_sheet(
    wb: Workbook,
    title: str,
    headers: list[str],
    rows: list[list[Any]],
    *,
    num_formats: dict[int, str] | None = None,
    hyperlink_cols: set[int] | None = None,
    wrap_cols: set[int] | None = None,
    col_width_overrides: dict[int, int] | None = None,
    row_fill_by_col1: bool = False,
    lang: str = "zh",
) -> Any:
    ws = wb.create_sheet(title=title)
    is_en = str(lang or "zh").strip().lower() == "en"
    hdr_font = HEADER_FONT_EN if is_en else HEADER_FONT
    body_font = BODY_FONT_EN if is_en else BODY_FONT
    link_font = LINK_FONT_EN if is_en else LINK_FONT
    ws.append(headers)
    ws.row_dimensions[1].height = 26
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = hdr_font
        cell.alignment = ALIGN_HEADER
        cell.border = THIN_BORDER

    sanitized_rows = [[_sanitize_cell(v) for v in row] for row in rows]
    fmts = num_formats or {}
    h_cols = hyperlink_cols or set()
    w_cols = wrap_cols or set()
    w_over = col_width_overrides or {}

    # Compute column widths first so row heights account for wrapping
    col_widths: dict[int, int] = {}
    for c_idx, h in enumerate(headers, start=1):
        if c_idx in w_over:
            col_widths[c_idx] = w_over[c_idx]
        else:
            max_len = max(
                [_display_width(str(h))]
                + [
                    _display_width(str(r[c_idx - 1]))
                    for r in sanitized_rows[:200]
                    if c_idx - 1 < len(r) and r[c_idx - 1] is not None
                ]
            )
            col_widths[c_idx] = min(max(max_len + 4, 12), 54)
        ws.column_dimensions[get_column_letter(c_idx)].width = col_widths[c_idx]

    for row_i, row in enumerate(sanitized_rows):
        ws.append(row)
        r_idx = ws.max_row
        fill_for_row = None
        if row_fill_by_col1 and row:
            fill_for_row = GROUP_FILLS.get(str(row[0] or ""))
        elif row_i % 2 == 1:
            fill_for_row = ZEBRA_ALT_FILL

        max_lines = 1
        for c_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=c_idx)
            c.font = body_font
            c.border = THIN_BORDER
            if fill_for_row is not None:
                c.fill = fill_for_row

            is_wrap = (c_idx in w_cols) or (isinstance(c.value, str) and "\n" in c.value)
            if c_idx in fmts and isinstance(c.value, (int, float)):
                c.number_format = fmts[c_idx]
                c.alignment = ALIGN_NUM
            elif is_wrap:
                c.alignment = ALIGN_WRAP
            else:
                c.alignment = ALIGN_LEFT

            if c_idx in h_cols and isinstance(c.value, str) and c.value.strip():
                m = _FIRST_URL_RE.search(c.value)
                if m:
                    c.hyperlink = m.group(0)
                    c.font = link_font

            if is_wrap:
                est = _estimate_wrapped_lines(c.value, col_widths[c_idx])
                if est > max_lines:
                    max_lines = est

        if max_lines > 1:
            ws.row_dimensions[r_idx].height = min(max(22, max_lines * 15 + 8), 240)
        else:
            ws.row_dimensions[r_idx].height = 20

    ws.freeze_panes = "A2"
    if sanitized_rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(sanitized_rows) + 1}"
    return ws


def _describe_top_row(r: sqlite3.Row) -> dict[str, Any]:
    try:
        legs = json.loads(r["legs_json"] or "[]")
    except Exception:
        legs = []
    try:
        tickets = json.loads(r["tickets_json"] or "[]")
    except Exception:
        tickets = []
    return describe_itinerary_structure(legs, tickets, purchase_structure=str(r["purchase_structure"] or ""))


def _describe_candidate_row(r: sqlite3.Row) -> dict[str, Any]:
    empty_desc = {
        "route_overview": "",
        "ticket_structure_summary": "",
        "outbound_detail_text": "",
        "inbound_detail_text": "",
        "other_legs_detail_text": "",
        "ticket_price_breakdown_text": "",
        "baggage_combined_text": "",
        "booking_urls_text": "",
        "primary_booking_url": "",
    }
    raw_s = (r["raw_itinerary_json"] if "raw_itinerary_json" in r.keys() else "") or ""
    if not raw_s:
        return dict(empty_desc)
    try:
        raw_obj = json.loads(raw_s)
    except Exception:
        return dict(empty_desc)
    return describe_itinerary_structure(
        raw_obj.get("legs") or [],
        raw_obj.get("tickets") or [],
        purchase_structure=str(raw_obj.get("purchase_structure") or ""),
    )


def _combine_return_and_other_legs(desc: dict[str, Any]) -> str:
    """Combine Leg 2 (return) and Leg 3+ (multi-city extra legs) without short-circuit dropping."""
    parts = [
        str(desc.get("inbound_detail_text") or "").strip(),
        str(desc.get("other_legs_detail_text") or "").strip(),
    ]
    return "\n\n".join(p for p in parts if p)


def _resolve_sheet_zip_maps(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str]]:
    """Map worksheet XML paths and worksheet .rels paths in the zip to worksheet titles."""
    ws_to_sheet: dict[str, str] = {}
    rels_to_sheet: dict[str, str] = {}
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
        return ws_to_sheet, rels_to_sheet
    try:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        wb_rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    except ET.ParseError:
        return ws_to_sheet, rels_to_sheet

    rid_to_target: dict[str, str] = {}
    for rel in wb_rels_root:
        if rel.tag == "Relationship" or rel.tag.endswith("}Relationship"):
            rid = rel.attrib.get("Id")
            target = rel.attrib.get("Target")
            if rid and target:
                norm = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
                rid_to_target[rid] = norm

    for elem in wb_root.iter():
        if elem.tag == "sheet" or elem.tag.endswith("}sheet"):
            sheet_name = elem.attrib.get("name")
            rel_id = None
            for attr_k, attr_v in elem.attrib.items():
                if attr_k == "id" or attr_k.endswith("}id"):
                    rel_id = attr_v
                    break
            if sheet_name and rel_id and rel_id in rid_to_target:
                ws_path = rid_to_target[rel_id]
                ws_to_sheet[ws_path] = sheet_name
                ws_dir, ws_base = posixpath.split(ws_path)
                rels_path = f"{ws_dir}/_rels/{ws_base}.rels" if ws_dir else f"_rels/{ws_base}.rels"
                rels_to_sheet[rels_path] = sheet_name
    return ws_to_sheet, rels_to_sheet


def verify_excel_workbook(
    out_path: Path,
    expected_counts: dict[str, int],
    *,
    lang: str | None = None,
) -> list[str]:
    """Stream-verify sheet ordering, CORE_SHEETS (zh or en), exact row counts, zero formula errors, and hyperlink targets."""
    is_en = (
        str(lang or "").strip().lower() == "en"
        or (lang is None and "Top Picks Overview" in expected_counts)
    )
    req_core = CORE_SHEETS_EN if is_en else CORE_SHEETS
    first_expected = req_core[0]
    verify_errors: list[str] = []
    vb = load_workbook(out_path, read_only=True, data_only=False)
    try:
        sheetnames = list(vb.sheetnames)
        if not sheetnames or sheetnames[0] != first_expected:
            verify_errors.append(f"FIRST_SHEET_NOT_CURATED:{sheetnames[0] if sheetnames else 'NONE'}")
        sheet_set = set(sheetnames)
        for req_sheet in req_core:
            if req_sheet not in sheet_set:
                verify_errors.append(f"MISSING_SHEET:{req_sheet}")
        for sheet_name, exp_rows in expected_counts.items():
            if sheet_name not in sheet_set:
                verify_errors.append(f"MISSING_EXPECTED_SHEET:{sheet_name}")
                continue
            ws = vb[sheet_name]
            total_rows = 0
            for row_vals in ws.iter_rows(values_only=True):
                total_rows += 1
                for val in row_vals:
                    if isinstance(val, str):
                        s_val = val.strip()
                        if s_val in EXCEL_ERROR_TOKENS or s_val.startswith("="):
                            verify_errors.append(f"EXCEL_ERROR_TOKEN:{sheet_name}:{val}")
                    elif hasattr(val, "text") and isinstance(getattr(val, "text", None), str):
                        s_val = val.text.strip()
                        if s_val in EXCEL_ERROR_TOKENS or s_val.startswith("="):
                            verify_errors.append(f"EXCEL_ERROR_TOKEN:{sheet_name}:{val.text}")
            if total_rows == 0:
                verify_errors.append(f"MISSING_HEADER:{sheet_name}")
                if exp_rows > 0:
                    verify_errors.append(f"ROW_MISMATCH:{sheet_name}:0!={exp_rows}")
            else:
                actual_data_rows = total_rows - 1
                if actual_data_rows != exp_rows:
                    verify_errors.append(f"ROW_MISMATCH:{sheet_name}:{actual_data_rows}!={exp_rows}")
    finally:
        vb.close()

    with zipfile.ZipFile(out_path, "r") as zf:
        ws_to_sheet, rels_to_sheet = _resolve_sheet_zip_maps(zf)
        zip_entries = zf.namelist()
        hyperlink_rids_by_rels: dict[str, set[str]] = {}
        for entry in zip_entries:
            if entry.startswith("xl/worksheets/_rels/") and entry.endswith(".rels"):
                sheet_label = rels_to_sheet.get(entry, Path(entry).name)
                rids: set[str] = set()
                try:
                    rels_root = ET.fromstring(zf.read(entry))
                except ET.ParseError as exc:
                    verify_errors.append(f"INVALID_RELS_XML:{sheet_label}:{exc}")
                    hyperlink_rids_by_rels[entry] = rids
                    continue
                for rel in rels_root:
                    if rel.tag == "Relationship" or rel.tag.endswith("}Relationship"):
                        rel_type = str(rel.attrib.get("Type") or "").rstrip("/")
                        if rel_type.endswith("/hyperlink"):
                            tgt = str(rel.attrib.get("Target") or "").strip()
                            rid = str(rel.attrib.get("Id") or "?")
                            rids.add(rid)
                            if not tgt.startswith(("http://", "https://")):
                                verify_errors.append(f"INVALID_HYPERLINK:{sheet_label}:{rid}:{tgt}")
                hyperlink_rids_by_rels[entry] = rids

        for entry in zip_entries:
            if entry.startswith("xl/worksheets/") and entry.endswith(".xml") and "/_rels/" not in entry:
                raw_xml = zf.read(entry)
                if b"hyperlink" not in raw_xml:
                    continue
                sheet_label = ws_to_sheet.get(entry, Path(entry).name)
                ws_dir, ws_base = posixpath.split(entry)
                rels_path = f"{ws_dir}/_rels/{ws_base}.rels" if ws_dir else f"_rels/{ws_base}.rels"
                known_rids = hyperlink_rids_by_rels.get(rels_path, set())
                try:
                    for _, elem in ET.iterparse(io.BytesIO(raw_xml), events=("end",)):
                        if elem.tag == "hyperlink" or elem.tag.endswith("}hyperlink"):
                            ref = str(elem.attrib.get("ref") or "?")
                            has_loc = "location" in elem.attrib
                            loc = str(elem.attrib.get("location") or "").strip()
                            rid = None
                            for attr_k, attr_v in elem.attrib.items():
                                if attr_k == "id" or attr_k.endswith("}id"):
                                    rid = str(attr_v or "").strip()
                                    break
                            if not rid or has_loc:
                                verify_errors.append(f"INVALID_HYPERLINK:{sheet_label}:{ref}:{loc or 'MISSING_RID'}")
                            elif rid not in known_rids:
                                verify_errors.append(f"INVALID_HYPERLINK:{sheet_label}:{ref}:MISSING_REL:{rid}")
                        elem.clear()
                except ET.ParseError as exc:
                    verify_errors.append(f"INVALID_SHEET_XML:{sheet_label}:{exc}")

    return verify_errors


def export_and_verify_excel(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    route_label: str,
    exports_dir: Path,
    run_id: str | None = None,
    now_utc: datetime | None = None,
    keep_latest: int | None = None,
    lang: str = "zh",
    display_currency: str = "CNY",
) -> dict[str, Any]:
    """Read strictly back from SQLite, export human-readable multi-sheet .xlsx (zh or en), and verify integrity."""
    from decimal import Decimal
    from fx_engine import FxRate
    from ranking_engine import convert_cny_to_display, localize_cny_text_to_currency, resolve_display_currency

    norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
    is_en = norm_lang == "en"

    def _sn(zh_name: str) -> str:
        return _SHEET_MAP_EN.get(zh_name, zh_name) if is_en else zh_name

    def _st(text: str) -> str:
        return localize_structure_text(text, norm_lang) if is_en else text

    def _vn(text: str) -> str:
        return localize_visa_note(text, norm_lang) if is_en else text

    def _yn(flag: Any) -> str:
        if is_en:
            return "Yes" if flag else "No"
        return "是" if flag else "否"

    exports_dir.mkdir(parents=True, exist_ok=True)
    ts_bj = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    route_owner_id = hashlib.sha256(f"{task_key}\x00{route_label}".encode("utf-8")).hexdigest()[:16]
    safe_task_fallback = (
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
        or safe_task_fallback
    )
    if len(raw_safe_route) > 40:
        trunc_prefix = raw_safe_route[:31].rstrip("_-") or safe_task_fallback[:31].rstrip("_-") or "flight"
        safe_route = f"{trunc_prefix}_{route_owner_id[:8]}"
    else:
        safe_route = raw_safe_route
    file_tag = "Flight_Deals" if is_en else "机票比价"
    filename = f"{safe_route}_{file_tag}_{ts_bj.strftime('%Y%m%d_%H%M')}.xlsx"
    out_path = exports_dir / filename
    if out_path.exists():
        filename = f"{safe_route}_{file_tag}_{ts_bj.strftime('%Y%m%d_%H%M%S')}.xlsx"
        out_path = exports_dir / filename
    suffix = 1
    while out_path.exists():
        filename = f"{safe_route}_{file_tag}_{ts_bj.strftime('%Y%m%d_%H%M%S')}_{suffix}.xlsx"
        out_path = exports_dir / filename
        suffix += 1

    wb = Workbook()
    wb.properties.keywords = f"fm-route-id:{route_owner_id}"
    wb.remove(wb.active)
    expected_counts: dict[str, int] = {}

    ov_rows = conn.execute("SELECT * FROM overview WHERE task_key = ?", (task_key,)).fetchall()
    latest_rid_from_ov = str(ov_rows[0]["last_run_id"]) if (ov_rows and ov_rows[0]["last_run_id"]) else None
    effective_target_rid = run_id or latest_rid_from_ov
    if not effective_target_rid:
        r_last = conn.execute(
            "SELECT run_id FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (task_key,)
        ).fetchone()
        effective_target_rid = str(r_last["run_id"]) if r_last else None

    # Load run FX snapshot once for both checked-baggage estimation and optional --display-currency conversion
    run_fx_map: dict[str, FxRate] = {}
    if effective_target_rid:
        for fx_r in conn.execute("SELECT * FROM fx_snapshots WHERE run_id = ?", (effective_target_rid,)).fetchall():
            ccy_k = str(fx_r["currency"] or "").strip().upper()
            if ccy_k:
                run_fx_map[ccy_k] = FxRate(
                    currency=ccy_k,
                    rate_to_cny=str(fx_r["rate_to_cny"]),
                    source_name=str(fx_r["source_name"] or ""),
                    source_url=str(fx_r["source_url"] or ""),
                    quote_unit=str(fx_r["quote_unit"] or "1"),
                    quote_direction=str(fx_r["quote_direction"] or ""),
                    data_date=str(fx_r["data_date"] or ""),
                    published_at=str(fx_r["published_at"] or ""),
                    fetched_at_utc=str(fx_r["fetched_at_utc"] or ""),
                    conversion_path=str(fx_r["conversion_path"] or ""),
                    raw_value=str(fx_r["raw_value"] or ""),
                    fallback_reason=str(fx_r["fallback_reason"] or ""),
                )
    eff_ccy, _, _ = resolve_display_currency(display_currency, run_fx_map)

    def _to_disp_num(val: Any) -> float | None:
        if eff_ccy == "CNY":
            return _to_number(val)
        conv = convert_cny_to_display(val, eff_ccy, run_fx_map)
        return float(conv) if conv is not None else None

    # Fetch specialty lows for Overview (always from latest_rid_from_ov to stay consistent with Overview cols 2/7/8)
    # and resolve active rank_mode/price_basis for the target run shown in 精选方案速览.
    zero_low_cny: float | None = None
    bag_low_cny: float | None = None
    cur_price_basis = "TICKET_TOTAL"
    cur_main_mode = "ITINERARY_TOP10"
    if effective_target_rid:
        rs_cur = conn.execute(
            "SELECT rank_mode, price_basis FROM run_summary WHERE run_id = ?", (effective_target_rid,)
        ).fetchone()
        if rs_cur:
            cur_main_mode = str(rs_cur["rank_mode"] or "ITINERARY_TOP10").upper()
            cur_price_basis = str(rs_cur["price_basis"] or "TICKET_TOTAL").upper()

    ov_specialty_rid = latest_rid_from_ov or effective_target_rid
    if ov_specialty_rid:
        rs_ov = conn.execute("SELECT price_basis FROM run_summary WHERE run_id = ?", (ov_specialty_rid,)).fetchone()
        ov_basis = str(rs_ov["price_basis"] or "TICKET_TOTAL").upper() if rs_ov else "TICKET_TOTAL"

        def _ov_eff_price(row_obj: sqlite3.Row) -> float | None:
            if ov_basis == "EXECUTABLE_TOTAL" and row_obj["executable_known_cny"]:
                return _to_number(row_obj["executable_known_cny"])
            return _to_number(row_obj["total_cny"])

        z_row = conn.execute(
            "SELECT total_cny, executable_known_cny FROM top_history WHERE run_id = ? AND rank_mode = 'ZERO_TRANSIT_TOP5' ORDER BY rank_num ASC LIMIT 1",
            (ov_specialty_rid,),
        ).fetchone()
        if z_row:
            zero_low_cny = _ov_eff_price(z_row)
        b_row = conn.execute(
            "SELECT total_cny, executable_known_cny FROM top_history WHERE run_id = ? AND rank_mode = 'CHECKED_BAG_TOP5' ORDER BY rank_num ASC LIMIT 1",
            (ov_specialty_rid,),
        ).fetchone()
        if b_row:
            bag_low_cny = _ov_eff_price(b_row)

    # 1. 精选方案速览 / Top Picks Overview
    def _cny_txt(val: str) -> str:
        return localize_cny_text_to_currency(val, eff_ccy, run_fx_map) if eff_ccy != "CNY" else val

    disp_num_fmt = "#,##0" if eff_ccy in ("JPY", "KRW") else "#,##0.00"

    curated_rows: list[list[Any]] = []
    if effective_target_rid:
        main_group_label = (
            {
                "ITINERARY_TOP10": "Main TOP10",
                "ITINERARY_TOP5": "Main TOP5",
                "AIRPORT_TOP10": "Airport TOP10",
            }
            if is_en
            else {
                "ITINERARY_TOP10": "主榜TOP10",
                "ITINERARY_TOP5": "主榜TOP5",
                "AIRPORT_TOP10": "机场TOP10",
            }
        ).get(cur_main_mode, "Main TOP10" if is_en else "主榜TOP10")

        section_specs = [
            (cur_main_mode, main_group_label),
            ("ZERO_TRANSIT_TOP5", "Zero Transit-Visa TOP5" if is_en else "零待核过境签最优TOP5"),
            ("CHECKED_BAG_TOP5", "Checked-Baggage TOP5" if is_en else "含托运行李最优TOP5"),
            ("CITY_BEST_TOP10", "Best by Airport TOP10" if is_en else "分机场最优速览TOP10"),
        ]
        from ranking_engine import estimate_checked_bag_addon, has_checked_baggage_included

        for q_mode, g_label in section_specs:
            sec_rows = conn.execute(
                "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC",
                (effective_target_rid, q_mode),
            ).fetchall()
            for r in sec_rows:
                desc = _describe_top_row(r)
                tier_disp = f"{r['effective_tier']}({r['seller_type_summary']})"
                eff_cny_raw = (r["executable_known_cny"] or r["total_cny"]) if cur_price_basis == "EXECUTABLE_TOTAL" else r["total_cny"]
                eff_price = _to_disp_num(eff_cny_raw)
                legs_j = json.loads(r["legs_json"] or "[]")
                tks_j = json.loads(r["tickets_json"] or "[]")
                tot_dec = Decimal(str(eff_cny_raw)) if eff_cny_raw else None
                bag_est = estimate_checked_bag_addon(
                    legs_j, tks_j, run_fx_map, ticket_total_cny=tot_dec,
                    already_checked_bag=has_checked_baggage_included({"tickets": tks_j}),
                )
                curated_rows.append(
                    [
                        g_label,
                        int(r["rank_num"]),
                        _st(desc["route_overview"]),
                        _st(desc["ticket_structure_summary"]),
                        eff_price,
                        tier_disp,
                        _cny_txt(_st(r["direct_airline_note"] or "")),
                        _st(desc["outbound_detail_text"]),
                        _st(_combine_return_and_other_legs(desc)),
                        _cny_txt(_st(desc["ticket_price_breakdown_text"])),
                        _st(desc["baggage_combined_text"]),
                        _vn((r["visa_note"] if "visa_note" in r.keys() else "") or ""),
                        re.sub(r"(?m)^票(\d+)\(", r"Ticket \1(", desc["booking_urls_text"]) if is_en else desc["booking_urls_text"],
                        r["itinerary_id"],
                        _to_disp_num(bag_est.get("estimated_with_bag_cny")),
                        _cny_txt(bag_est["bag_fee_note_en"] if is_en else bag_est["bag_fee_note"]),
                    ]
                )

        # Also include HARD_FILTER visa alternatives (e.g. unheld transit-visa hubs) clearly labeled at bottom
        alt_sort_col = (
            "COALESCE(NULLIF(executable_known_cny, ''), NULLIF(ticket_total_cny, ''), '9999999')"
            if cur_price_basis == "EXECUTABLE_TOTAL"
            else "COALESCE(NULLIF(ticket_total_cny, ''), '9999999')"
        )
        visa_alt_rows = conn.execute(
            f"""
            SELECT * FROM candidate_quotes
            WHERE run_id = ? AND eligible = 0 AND COALESCE(alt_tag, '') != ''
            ORDER BY CAST({alt_sort_col} AS REAL) ASC
            """,
            (effective_target_rid,),
        ).fetchall()
        for v_idx, vr in enumerate(visa_alt_rows, start=1):
            desc = _describe_candidate_row(vr)
            tier_disp = f"{vr['effective_tier']}({vr['seller_type_summary'] or 'OTA'})"
            v_note_col = str((vr["visa_note"] if "visa_note" in vr.keys() else "") or "").strip()
            alt_lbl = _vn(vr["alt_tag"] or ("Eligible if visa held" if is_en else "如果有签证可备选"))
            v_risk_txt = (
                f"{_vn(v_note_col)} | {alt_lbl}" if is_en else f"{v_note_col}｜{vr['alt_tag'] or '如果有签证可备选'}"
            ) if v_note_col else (
                f"⚠ Excluded ({vr['elimination_reason'] or ''}) | {alt_lbl}"
                if is_en
                else f"⚠已剔除({vr['elimination_reason'] or ''})｜{vr['alt_tag'] or '如果有签证可备选'}"
            )
            raw_v = json.loads(vr["raw_itinerary_json"] or "{}") if "raw_itinerary_json" in vr.keys() else {}
            v_eff_raw = (
                (vr["executable_known_cny"] if "executable_known_cny" in vr.keys() and vr["executable_known_cny"] else vr["ticket_total_cny"])
                if cur_price_basis == "EXECUTABLE_TOTAL"
                else vr["ticket_total_cny"]
            )
            v_tot_dec = Decimal(str(v_eff_raw)) if v_eff_raw else None
            v_bag_est = estimate_checked_bag_addon(
                raw_v.get("legs") or [], raw_v.get("tickets") or [], run_fx_map, ticket_total_cny=v_tot_dec,
                already_checked_bag=has_checked_baggage_included({"tickets": raw_v.get("tickets") or []}),
            ) if raw_v else {"estimated_with_bag_cny": v_eff_raw, "bag_fee_note": "", "bag_fee_note_en": ""}
            curated_rows.append(
                [
                    "Visa-Excluded Alternative" if is_en else "签证剔除备选(有签可备选)",
                    v_idx,
                    _st(desc["route_overview"]),
                    _st(desc["ticket_structure_summary"]),
                    _to_disp_num(v_eff_raw),
                    tier_disp,
                    alt_lbl,
                    _st(desc["outbound_detail_text"]),
                    _st(_combine_return_and_other_legs(desc)),
                    _cny_txt(_st(desc["ticket_price_breakdown_text"])),
                    _st(desc["baggage_combined_text"]),
                    v_risk_txt,
                    re.sub(r"(?m)^票(\d+)\(", r"Ticket \1(", desc["booking_urls_text"]) if is_en else desc["booking_urls_text"],
                    vr["itinerary_id"],
                    _to_disp_num(v_bag_est.get("estimated_with_bag_cny")),
                    _cny_txt(v_bag_est["bag_fee_note_en"] if is_en else v_bag_est["bag_fee_note"]),
                ]
            )

    _write_table_sheet(
        wb,
        _sn("精选方案速览"),
        (
            [
                "Board",
                "Rank",
                "Route Overview",
                "Ticket Structure",
                f"Total Price ({eff_ccy})",
                "Verification Tier",
                "Direct / L3 Note",
                "Outbound Segments (Flight · Times · Duration · Layover)",
                "Return / Other Segments (Flight · Times · Duration · Layover)",
                "Per-Ticket Price Breakdown",
                "Baggage Summary",
                "Visa & Risk Alerts",
                "Booking Link (Click to Open)",
                "Itinerary ID",
                f"Est. With 20kg Bag ({eff_ccy})",
                "Checked-Bag Fee Estimate",
            ]
            if is_en
            else [
                "榜单分组",
                "名次",
                "路线概览",
                "票务结构标注",
                f"整程总价({eff_ccy})",
                "核验等级",
                "同程L3/官网提示",
                "去程逐段明细（航班号·起降·航程·中途等待）",
                "返程逐段明细（航班号·起降·航程·中途等待）",
                "逐票价格拆分",
                "行李摘要",
                "签证与风险提示",
                "购买链接（点击直达·多票全链见分票明细）",
                "行程ID",
                f"预估含托运({eff_ccy})",
                "托运加价估算",
            ]
        ),
        curated_rows,
        num_formats={5: disp_num_fmt, 15: disp_num_fmt},
        hyperlink_cols={13},
        wrap_cols={3, 4, 7, 8, 9, 10, 11, 12, 13, 16},
        col_width_overrides={
            1: 24, 2: 7, 3: 28, 4: 34, 5: 16, 6: 24, 7: 30,
            8: 54, 9: 54, 10: 38, 11: 34, 12: 34, 13: 46, 14: 26, 15: 18, 16: 32,
        },
        row_fill_by_col1=True,
        lang=norm_lang,
    )
    expected_counts[_sn("精选方案速览")] = len(curated_rows)

    # 2. 分票明细 (Sheet #2 — Granular Per-Segment Table ordered by Main TOP1..10 -> Specialty TOP5 -> L3, with clickable links)
    sp_rows = conn.execute(
        """
        SELECT s.* FROM split_ticket_details s
        LEFT JOIN run_summary rs ON rs.run_id = s.run_id
        LEFT JOIN (
            SELECT run_id, itinerary_id,
                   MIN(CASE
                       WHEN rank_mode NOT IN ('ZERO_TRANSIT_TOP5', 'CHECKED_BAG_TOP5', 'CITY_BEST_TOP10') THEN rank_num
                       WHEN rank_mode = 'ZERO_TRANSIT_TOP5' THEN 100 + rank_num
                       WHEN rank_mode = 'CHECKED_BAG_TOP5' THEN 200 + rank_num
                       WHEN rank_mode = 'CITY_BEST_TOP10' THEN 300 + rank_num
                       ELSE 400 + rank_num
                   END) AS sort_rank
            FROM top_history
            GROUP BY run_id, itinerary_id
        ) tr ON tr.run_id = s.run_id AND tr.itinerary_id = s.itinerary_id
        ORDER BY COALESCE(rs.run_utc, s.run_id) ASC,
                 COALESCE(tr.sort_rank, 999) ASC,
                 s.itinerary_id ASC,
                 s.ticket_no ASC,
                 s.segment_seq ASC
        """
    ).fetchall()
    _write_table_sheet(
        wb,
        _sn("分票明细"),
        (
            [
                "Run ID", "Itinerary ID", "Ticket #", "Ticket Ownership", "Direction", "Seg #",
                "Flight No", "Origin", "Dest", "Dep Local", "Arr Local", "Duration",
                "Layover & Transfer", "Fare Class", "Baggage", "Currency",
                "Ticket Price (Orig)", f"Ticket Price ({eff_ccy})", "Verification Tier",
                "Seller", "Seller Type", "Evidence Path", "Booking Link", "Flight UID",
            ]
            if is_en
            else [
                "轮次ID", "行程ID", "票号", "票务归属标注", "航向", "航段序号",
                "航班号", "起飞机场", "抵达机场", "当地起飞", "当地抵达", "单段航程",
                "中途等待与衔接", "票型", "行李", "原币",
                "该票原币总价", f"该票折合{eff_ccy}", "核验等级",
                "卖方", "卖方类型", "证据路径", "购买链接", "航班标识",
            ]
        ),
        [
            [
                r["run_id"],
                r["itinerary_id"],
                r["ticket_no"],
                _st((r["ticket_structure_label"] if "ticket_structure_label" in r.keys() else "") or ""),
                _st((r["leg_direction"] if "leg_direction" in r.keys() else "") or ""),
                r["segment_seq"],
                (r["operating_flight_no"] if "operating_flight_no" in r.keys() else "") or str(r["flight_uid"]).split("|")[0],
                (r["dep_iata"] if "dep_iata" in r.keys() else "") or "",
                (r["arr_iata"] if "arr_iata" in r.keys() else "") or "",
                (r["dep_local"] if "dep_local" in r.keys() else "") or "",
                (r["arr_local"] if "arr_local" in r.keys() else "") or "",
                _st((r["flight_duration_text"] if "flight_duration_text" in r.keys() else "") or ""),
                _st((r["layover_wait_text"] if "layover_wait_text" in r.keys() else "") or ""),
                r["fare_class"],
                _st(r["baggage_summary"] or ""),
                r["currency"],
                _to_number(r["price_orig"]),
                _to_disp_num(r["total_cny"]),
                r["effective_tier"],
                r["seller"],
                r["seller_type"],
                r["evidence_path"],
                r["booking_url"],
                r["flight_uid"],
            ]
            for r in sp_rows
        ],
        num_formats={17: "#,##0.00", 18: disp_num_fmt},
        hyperlink_cols={23},
        wrap_cols={4, 13, 15, 23},
        col_width_overrides={
            2: 28, 4: 30, 5: 10, 6: 9, 7: 11, 8: 10, 9: 10,
            10: 18, 11: 18, 12: 11, 13: 32, 15: 32, 23: 44,
        },
        lang=norm_lang,
    )
    expected_counts[_sn("分票明细")] = len(sp_rows)

    # 2b. 全量检索底表 / Full Search Archive (Searchable flat master archive of ALL searched flights, schedules & prices)
    has_archive_tbl = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='search_archive'"
        ).fetchone()
    )
    arch_rows = (
        conn.execute(
            """
            SELECT a.* FROM search_archive a
            LEFT JOIN run_summary rs ON rs.run_id = a.run_id
            ORDER BY COALESCE(rs.run_utc, a.run_id) ASC,
                     CASE
                         WHEN a.status_note LIKE 'RANKED_TOP%' THEN 0
                         WHEN a.record_type = 'L3_BOOKING_CHECKED' THEN 1
                         WHEN a.record_type IN ('ROUND_TRIP', 'RADAR_ROUNDTRIP', 'OPEN_JAW', 'SPLIT_RT', 'SMART_DIY3') THEN 2
                         WHEN a.record_type IN ('OUTBOUND_ONEWAY', 'RADAR_OUTBOUND') THEN 3
                         WHEN a.record_type IN ('INBOUND_ONEWAY', 'RADAR_INBOUND') THEN 4
                         WHEN a.record_type = 'LCC_HOP' THEN 5
                         ELSE 6
                     END ASC,
                     CASE WHEN a.status_note LIKE 'CUTOFF_PRUNED%' OR a.status_note LIKE 'ELIMINATED%' THEN 1 ELSE 0 END ASC,
                     CAST(COALESCE(NULLIF(a.total_cny, ''), '9999999') AS REAL) ASC,
                     a.origin_iata ASC,
                     a.dest_iata ASC,
                     a.dep_local ASC
            """
        ).fetchall()
        if has_archive_tbl
        else []
    )

    _rec_type_zh = {
        "L3_BOOKING_CHECKED": "L3预订页终核",
        "ROUND_TRIP": "往返联程整票",
        "RADAR_ROUNDTRIP": "全区雷达·往返",
        "OPEN_JAW": "异地开口程(2票)",
        "SPLIT_RT": "同城分票往返(2票)",
        "SMART_DIY3": "Smart DIY3(3票)",
        "OUTBOUND_ONEWAY": "去程单程",
        "RADAR_OUTBOUND": "全区雷达·去程",
        "INBOUND_ONEWAY": "返程单程",
        "RADAR_INBOUND": "全区雷达·返程",
        "ONE_WAY": "单程",
        "LCC_HOP": "欧洲廉航短驳",
    }
    _rec_type_en = {
        "L3_BOOKING_CHECKED": "L3 Checkout Verified",
        "ROUND_TRIP": "Round-Trip Ticket",
        "RADAR_ROUNDTRIP": "Region Radar RT",
        "OPEN_JAW": "Open-Jaw (2-Ticket)",
        "SPLIT_RT": "Split Round-Trip (2-Ticket)",
        "SMART_DIY3": "Smart DIY3 (3-Ticket)",
        "OUTBOUND_ONEWAY": "Outbound One-Way",
        "RADAR_OUTBOUND": "Region Radar Outbound",
        "INBOUND_ONEWAY": "Return One-Way",
        "RADAR_INBOUND": "Region Radar Return",
        "ONE_WAY": "One-Way",
        "LCC_HOP": "Regional LCC Hop",
    }
    _dir_zh = {"OUTBOUND": "去程", "RETURN": "返程", "ROUND_TRIP": "往返", "OPEN_JAW": "开口往返", "REGIONAL_HOP": "短驳"}
    _dir_en = {"OUTBOUND": "Outbound", "RETURN": "Return", "ROUND_TRIP": "Round-Trip", "OPEN_JAW": "Open-Jaw", "REGIONAL_HOP": "Regional Hop"}
    _mode_zh = {"hybrid": "混合(规则B)", "browser_only": "纯浏览器(规则A)", "dual_compare": "双模式(A+B)"}
    _mode_en = {"hybrid": "Hybrid (Rule B)", "browser_only": "Browser-Only (Rule A)", "dual_compare": "Dual-Compare (A+B)"}

    def _fmt_arch_status(raw_st: str) -> str:
        s = str(raw_st or "").strip()
        if not s:
            return ""
        if is_en:
            return _vn(_st(s))
        if s == "INCLUDED":
            return "已收录"
        if s == "ELIGIBLE":
            return "合格候选"
        if s.startswith("RANKED_TOP#"):
            return "入榜 " + s.replace("RANKED_TOP", "TOP")
        if s.startswith("CUTOFF_PRUNED"):
            return s.replace("CUTOFF_PRUNED", "超最晚抵达截止")
        if s.startswith("VISA_ALT:"):
            return "签证备选：" + s[9:]
        if s.startswith("ELIMINATED:"):
            return "淘汰：" + s[11:]
        return s

    arch_data_rows: list[list[Any]] = []
    for r in arch_rows:
        rt_raw = str(r["record_type"] or "")
        dir_raw = str(r["direction"] or "")
        m_raw = str(r["search_mode"] or "hybrid").lower()
        sched_txt = str(r["schedule_detail"] or "")
        lay_txt = str(r["layover_summary"] or "")
        bag_txt = str(r["baggage_summary"] or "")
        if is_en:
            rt_disp = _rec_type_en.get(rt_raw, rt_raw)
            dir_disp = _dir_en.get(dir_raw, dir_raw)
            m_disp = _mode_en.get(m_raw, m_raw)
            sched_disp = _st(sched_txt)
            lay_disp = _st(lay_txt)
            bag_disp = _st(bag_txt)
        else:
            rt_disp = _rec_type_zh.get(rt_raw, rt_raw)
            dir_disp = _dir_zh.get(dir_raw, dir_raw)
            m_disp = _mode_zh.get(m_raw, m_raw)
            sched_disp = sched_txt.replace("[Layover ", "[中转 ").replace("[L1] ", "[去程] ").replace("[L2] ", "[返程] ")
            lay_disp = "直飞" if lay_txt == "Direct" else lay_txt
            bag_disp = (
                bag_txt.replace("0 checked bag", "0件托运(裸票)").replace("Checked bag incl.", "含托运行李")
            )
        arch_data_rows.append(
            [
                r["run_id"],
                m_disp,
                rt_disp,
                dir_disp,
                r["origin_iata"],
                r["dest_iata"],
                _st(r["route_overview"] or ""),
                r["airlines"],
                r["flight_nos"],
                int(r["stops"] or 0),
                r["dep_local"],
                r["arr_local"],
                r["total_duration_text"],
                lay_disp,
                sched_disp,
                r["currency"],
                _to_number(r["price_orig"]),
                _to_disp_num(r["total_cny"]),
                r["seller"],
                r["source"],
                r["verification_tier"],
                _fmt_arch_status(r["status_note"]),
                bag_disp,
                _vn(r["visa_note"] or ""),
                r["booking_url"],
                r["coverage_unit"],
            ]
        )

    _write_table_sheet(
        wb,
        _sn("全量检索底表"),
        (
            [
                "Run ID", "Mode", "Record Type", "Direction", "Origin", "Dest", "Route", "Airlines",
                "Flight No(s)", "Stops", "Dep Local", "Arr Local", "Total Duration", "Layovers",
                "Full Schedule & Layover Details", "Currency", "Orig Price", f"Total ({eff_ccy})",
                "Seller", "Source", "Verification Tier", "Status / Filter Note", "Baggage",
                "Visa Alert", "Booking Link", "Coverage Unit",
            ]
            if is_en
            else [
                "轮次ID", "查票模式", "记录类型", "航向", "起飞机场", "到达机场", "航线经停", "航司",
                "航班号", "中转次数", "当地起飞", "当地抵达", "总耗时", "中转等待",
                "完整行程与时刻明细", "原币", "原币总价", f"折合{eff_ccy}",
                "卖方", "票源", "核验等级", "状态/入榜或过滤说明", "行李说明",
                "签证提示", "购买链接", "覆盖单元",
            ]
        ),
        arch_data_rows,
        num_formats={10: "0", 17: "#,##0.00", 18: disp_num_fmt},
        hyperlink_cols={25},
        wrap_cols={14, 15, 22, 23, 24, 25},
        col_width_overrides={
            2: 16, 3: 18, 4: 10, 5: 9, 6: 9, 7: 24, 8: 10, 9: 22, 10: 9,
            11: 19, 12: 19, 13: 11, 14: 24, 15: 62, 17: 13, 18: 14,
            19: 18, 20: 14, 21: 18, 22: 24, 23: 24, 24: 30, 25: 44, 26: 28,
        },
        lang=norm_lang,
    )
    expected_counts[_sn("全量检索底表")] = len(arch_data_rows)

    # 3. 总览 / Overview (Preserves col A..N exact positions including K2 = exports/...)
    def _fmt_gw_summary(an_dict: dict[str, Any]) -> str:
        gws = an_dict.get("nearby_gateway_summary") if isinstance(an_dict.get("nearby_gateway_summary"), list) else []
        if not gws:
            return ""
        parts_g: list[str] = []
        for g in gws[:8]:
            if not isinstance(g, dict):
                continue
            gc = str(g.get("gateway") or "").strip().upper()
            if not gc:
                continue
            comb = _to_disp_num(g.get("combined_flight_est_cny"))
            lh = g.get("long_haul_best") if isinstance(g.get("long_haul_best"), dict) else None
            fd = g.get("feeder_best") if isinstance(g.get("feeder_best"), dict) else None
            if comb is not None:
                arr_s = "->" if is_en else "→"
                g_dir = str(g.get("direction") or "").strip().upper()
                is_origin_gw = (g_dir == "ORIGIN") or (
                    not g_dir
                    and bool(lh and str(lh.get("origin") or "").strip().upper() == gc and str(lh.get("dest") or "").strip().upper() not in ("", gc))
                )
                lh_b = ""
                if lh and _to_disp_num(lh.get("approx_cny")) is not None:
                    lh_o = str(lh.get("origin") or (gc if is_origin_gw else "")).strip().upper()
                    lh_d = str(lh.get("dest") or ("" if is_origin_gw else gc)).strip().upper()
                    lh_rt = f"{lh_o}{arr_s}{lh_d}" if (lh_o and lh_d) else gc
                    lh_b = f"{lh_rt} {eff_ccy} {_to_disp_num(lh.get('approx_cny')):,.0f}"
                fd_b = ""
                if fd and _to_disp_num(fd.get("approx_cny")) is not None:
                    fd_o = str(fd.get("origin") or ("" if is_origin_gw else gc)).strip().upper()
                    fd_d = str(fd.get("dest") or (gc if is_origin_gw else "")).strip().upper()
                    fd_rt = f"{fd_o}{arr_s}{fd_d}" if (fd_o and fd_d) else gc
                    fd_m = (" [HSR]" if is_en else " [高铁]") if str(fd.get("mode") or "").strip().upper() == "HSR" else ""
                    fd_b = f"{fd_rt}{fd_m} {eff_ccy} {_to_disp_num(fd.get('approx_cny')):,.0f}"
                db = [b for b in ((fd_b, lh_b) if is_origin_gw else (lh_b, fd_b)) if b]
                det = f" ({' + '.join(db)})" if db else ""
                unver = (
                    (" [unverified connection timing]" if is_en else " [⚠独立最低·需核对衔接时间]")
                    if g.get("connection_feasible") is False
                    else ""
                )
                parts_g.append(f"{gc} {eff_ccy} {comb:,.0f}{det}{unver}")
            elif lh and _to_disp_num(lh.get("approx_cny")) is not None:
                parts_g.append(f"{gc} {eff_ccy} {_to_disp_num(lh.get('approx_cny')):,.0f}")
        return (" | " if is_en else "｜").join(parts_g)

    latest_an_for_ov: dict[str, Any] = {}
    if effective_target_rid:
        r_ov_an = conn.execute("SELECT analytics_json FROM run_summary WHERE run_id = ?", (effective_target_rid,)).fetchone()
        if r_ov_an and r_ov_an["analytics_json"]:
            try:
                latest_an_for_ov = json.loads(r_ov_an["analytics_json"] or "{}")
            except Exception:
                latest_an_for_ov = {}
    ov_gw_text = _fmt_gw_summary(latest_an_for_ov)

    ov_headers = (
        [
            "Task Key", "Last Run ID", "Last Run UTC", "Last Success UTC", "Exec Status", "Fare Status",
            f"Latest Lowest ({eff_ccy})", f"Checkout-Verified Lowest ({eff_ccy})", "Coverage Summary", "Reminders Summary",
            "Latest Excel Path", "Excel Exported UTC", "Cloud Sync Status", "Updated UTC",
            f"Zero Transit-Visa Lowest ({eff_ccy})", f"Checked-Baggage Lowest ({eff_ccy})",
        ]
        if is_en
        else [
            "任务标识", "最近轮次", "最近执行UTC", "最近成功UTC", "执行状态", "票价状态",
            f"最新最低价({eff_ccy})", f"预订页已核最低({eff_ccy})", "覆盖摘要", "提醒摘要",
            "最新Excel路径", "Excel导出UTC", "云端同步状态", "更新时间UTC",
            f"零待核过境签最低({eff_ccy})", f"含托运行李最低({eff_ccy})",
        ]
    )
    if ov_gw_text:
        ov_headers.append("Nearby Gateways Summary" if is_en else "周边门户组合参考")
    ov_data_rows = []
    for r in ov_rows:
        row_ov = [
            r["task_key"], r["last_run_id"], r["last_run_utc"], r["last_success_utc"],
            r["last_exec_status"], r["last_fare_status"], _to_disp_num(r["latest_lowest_cny"]),
            _to_disp_num(r["latest_booking_checked_cny"]), _st(r["latest_coverage_summary"] or ""), _st(r["reminders_summary"] or ""),
            f"exports/{filename}", ts_bj.astimezone(timezone.utc).isoformat(timespec="seconds"),
            r["latest_cloud_sync_status"], r["updated_at_utc"],
            _to_disp_num(zero_low_cny), _to_disp_num(bag_low_cny),
        ]
        if ov_gw_text:
            row_ov.append(ov_gw_text)
        ov_data_rows.append(row_ov)
    _write_table_sheet(
        wb,
        _sn("总览"),
        ov_headers,
        ov_data_rows,
        num_formats={7: disp_num_fmt, 8: disp_num_fmt, 15: disp_num_fmt, 16: disp_num_fmt},
        wrap_cols={17} if ov_gw_text else set(),
        col_width_overrides={17: 56} if ov_gw_text else None,
        lang=norm_lang,
    )
    expected_counts[_sn("总览")] = len(ov_rows)

    # 4. 轮次汇总 / Run Summary (+ embedded Price Trend LineChart when >=2 priced runs exist!)
    from time_gate import normalize_search_mode

    def _run_notes_with_mode(row_r: sqlite3.Row) -> str:
        base_n = str(row_r["notes"] or "").strip()
        try:
            an = json.loads(row_r["analytics_json"] or "{}")
        except Exception:
            an = {}
        sm = normalize_search_mode(an.get("search_mode"))
        mode_lbls = (
            {"hybrid": "Hybrid (Rule B)", "browser_only": "Browser-Only (Rule A)", "dual_compare": "Dual-Compare (A+B)"}
            if is_en
            else {"hybrid": "混合模式(规则B)", "browser_only": "纯浏览器兜底(规则A)", "dual_compare": "双模式对照(A+B)"}
        )
        parts_r: list[str] = []
        if sm != "hybrid" or isinstance(an.get("mode_comparison"), dict):
            parts_r.append(f"[Mode: {mode_lbls[sm]}]" if is_en else f"[查票模式:{mode_lbls[sm]}]")
        mc = an.get("mode_comparison")
        if isinstance(mc, dict) and mc:
            mc_bits: list[str] = []
            for k_cny, lbl_e, lbl_z in (
                ("rule_a_lowest_cny", "Rule A", "规则A"),
                ("rule_b_lowest_cny", "Rule B", "规则B"),
                ("rule_b_l3_lowest_cny", "L3", "L3实核"),
            ):
                v_num = _to_disp_num(mc.get(k_cny))
                if v_num is not None:
                    mc_bits.append(f"{lbl_e if is_en else lbl_z} {eff_ccy} {v_num:,.0f}")
            if mc.get("phantom_busted_count"):
                mc_bits.append(
                    f"Phantom busted: {mc['phantom_busted_count']}"
                    if is_en
                    else f"击穿幽灵价:{mc['phantom_busted_count']}"
                )
            verd = str((mc.get("verdict_en") if is_en else mc.get("verdict_zh")) or "").strip()
            if verd:
                mc_bits.append(_cny_txt(verd))
            if mc_bits:
                parts_r.append(("A vs B: " if is_en else "A/B对照: ") + " | ".join(mc_bits))
        gw_r = _fmt_gw_summary(an)
        if gw_r:
            parts_r.append(("Nearby Gateways: " if is_en else "周边门户参考: ") + gw_r)
        if base_n:
            parts_r.append(_cny_txt(base_n) if is_en else base_n)
        return " ; ".join(parts_r)

    rs_rows = conn.execute("SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc ASC", (task_key,)).fetchall()
    rs_ws = _write_table_sheet(
        wb,
        _sn("轮次汇总"),
        (
            [
                "Run ID", "Attempt", "Manual", "Run UTC", "Timestamp (UTC+8)", "Days Out (D)", "Conditions Key", "Price Basis",
                "Rank Mode", "Exec Status", "Fare Status", f"Lowest Price ({eff_ccy})", f"Checkout-Verified Lowest ({eff_ccy})",
                "Planned", "Completed", "Dual Overlap", "New Flights", "Added Quotes", "Excel File", "Cloud Sync", "Notes",
            ]
            if is_en
            else [
                "轮次ID", "重试次", "手动轮", "执行UTC", "北京时间", "距出发D", "条件指纹", "价格口径",
                "榜单模式", "执行状态", "票价状态", f"最低价({eff_ccy})", f"预订页已核最低({eff_ccy})",
                "计划覆盖", "完成覆盖", "双源交集", "新发现航班数", "新增报价行数", "附件名", "同步状态", "备注",
            ]
        ),
        [
            [
                r["run_id"], r["attempt_id"], _yn(r["is_manual"]), r["run_utc"], r["beijing_time"],
                r["days_remaining"], r["conditions_key"], r["price_basis"], r["rank_mode"],
                r["exec_status"], r["fare_status"], _to_disp_num(r["lowest_cny"]), _to_disp_num(r["booking_checked_lowest_cny"]),
                r["coverage_planned"], r["coverage_completed"], r["dual_intersection"],
                r["new_flights_count"], r["added_quotes_count"],
                filename if (effective_target_rid and r["run_id"] == effective_target_rid) else (r["excel_filename"] or ""),
                r["cloud_sync_status"], _run_notes_with_mode(r),
            ]
            for r in rs_rows
        ],
        num_formats={12: disp_num_fmt, 13: disp_num_fmt},
        lang=norm_lang,
    )
    expected_counts[_sn("轮次汇总")] = len(rs_rows)

    has_trend_chart = False
    priced_run_count = sum(1 for r in rs_rows if _to_number(r["lowest_cny"]) is not None)
    if len(rs_rows) >= 2 and priced_run_count >= 2:
        from openpyxl.chart import LineChart, Reference

        chart = LineChart()
        chart.title = f"Price History Trend ({eff_ccy})" if is_en else f"历史最低价走势 ({eff_ccy})"
        chart.style = 10
        chart.y_axis.title = eff_ccy
        chart.x_axis.title = "Run" if is_en else "巡检时间"
        chart.width = 18
        chart.height = 10
        data_ref = Reference(rs_ws, min_col=12, max_col=13, min_row=1, max_row=len(rs_rows) + 1)
        cats_ref = Reference(rs_ws, min_col=5, min_row=2, max_row=len(rs_rows) + 1)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        rs_ws.add_chart(chart, "W2")
        has_trend_chart = True

    # 5. Main Historical Rankings
    top_headers = (
        [
            "Run ID", "Rank", "Itinerary ID", "Origin", "Structure", f"Total ({eff_ccy})", f"Executable Known ({eff_ccy})",
            "Transit (min)", "Risk Score", "Verification Tier", "Seller", "Seller Type", "Direct / L3 Note", "Visa Alert",
            "Stopover", "Playable (min)", "Same-Flight Delta JSON",
            "Route Overview", "Ticket Structure", "Outbound Details", "Return Details", "Baggage Summary", "Booking Link",
        ]
        if is_en
        else [
            "轮次ID", "名次", "行程ID", "首发机场", "购买结构", f"总价({eff_ccy})", f"综合成本已知({eff_ccy})",
            "交通时长(分)", "风险分", "核验等级", "卖方", "卖方类型", "官网/L3提示", "签证提示",
            "顺路游", "可玩时长(分)", "同程变化JSON",
            "路线概览", "票务结构标注", "去程逐段明细", "返程逐段明细", "行李摘要", "购买链接",
        ]
    )

    def _top_row_values(r: sqlite3.Row) -> list[Any]:
        desc = _describe_top_row(r)
        return [
            r["run_id"], r["rank_num"], r["itinerary_id"], r["first_dep_iata"], r["purchase_structure"],
            _to_disp_num(r["total_cny"]), _to_disp_num(r["executable_known_cny"]), r["transit_minutes"], r["risk_score"],
            r["effective_tier"], r["seller_summary"], r["seller_type_summary"], _cny_txt(_st(r["direct_airline_note"] or "")),
            _vn((r["visa_note"] if "visa_note" in r.keys() else "") or ""),
            _yn(r["is_optional_stopover"]), r["playable_minutes"], r["same_itinerary_change_json"],
            _st(desc["route_overview"]), _st(desc["ticket_structure_summary"]),
            _st(desc["outbound_detail_text"]), _st(_combine_return_and_other_legs(desc)),
            _st(desc["baggage_combined_text"]),
            re.sub(r"(?m)^票(\d+)\(", r"Ticket \1(", desc["booking_urls_text"]) if is_en else desc["booking_urls_text"],
        ]

    top10_it_rows = conn.execute(
        """
        SELECT t.* FROM top_history t
        LEFT JOIN run_summary rs ON rs.run_id = t.run_id
        WHERE t.rank_mode = 'ITINERARY_TOP10'
        ORDER BY COALESCE(rs.run_utc, t.run_id) ASC, t.rank_num ASC
        """
    ).fetchall()
    if top10_it_rows:
        _write_table_sheet(
            wb,
            _sn("TOP10历史"),
            top_headers,
            [_top_row_values(r) for r in top10_it_rows],
            num_formats={6: disp_num_fmt, 7: disp_num_fmt},
            hyperlink_cols={23},
            wrap_cols={13, 14, 19, 20, 21, 22, 23},
            col_width_overrides={18: 26, 19: 32, 20: 50, 21: 50, 22: 32, 23: 44},
            lang=norm_lang,
        )
        expected_counts[_sn("TOP10历史")] = len(top10_it_rows)

    spec_rows = conn.execute(
        """
        SELECT t.* FROM top_history t
        LEFT JOIN run_summary rs ON rs.run_id = t.run_id
        WHERE t.rank_mode IN ('ZERO_TRANSIT_TOP5', 'CHECKED_BAG_TOP5', 'CITY_BEST_TOP10')
        ORDER BY COALESCE(rs.run_utc, t.run_id) ASC,
                 CASE t.rank_mode WHEN 'ZERO_TRANSIT_TOP5' THEN 1 WHEN 'CHECKED_BAG_TOP5' THEN 2 ELSE 3 END ASC,
                 t.rank_num ASC
        """
    ).fetchall()
    if spec_rows:
        spec_labels = (
            {
                "ZERO_TRANSIT_TOP5": "Zero Transit-Visa TOP5",
                "CHECKED_BAG_TOP5": "Checked-Baggage TOP5",
                "CITY_BEST_TOP10": "Best by Airport TOP10",
            }
            if is_en
            else {
                "ZERO_TRANSIT_TOP5": "零待核过境签最优TOP5",
                "CHECKED_BAG_TOP5": "含托运行李最优TOP5",
                "CITY_BEST_TOP10": "分机场最优速览TOP10",
            }
        )
        _write_table_sheet(
            wb,
            _sn("专题TOP5历史"),
            ["Specialty Board" if is_en else "专题栏目"] + top_headers,
            [[spec_labels.get(str(r["rank_mode"]), str(r["rank_mode"]))] + _top_row_values(r) for r in spec_rows],
            num_formats={7: disp_num_fmt, 8: disp_num_fmt},
            hyperlink_cols={24},
            wrap_cols={14, 15, 20, 21, 22, 23, 24},
            col_width_overrides={1: 24, 19: 26, 20: 32, 21: 50, 22: 50, 23: 32, 24: 44},
            row_fill_by_col1=True,
            lang=norm_lang,
        )
        expected_counts[_sn("专题TOP5历史")] = len(spec_rows)

    top5_rows = conn.execute(
        """
        SELECT t.* FROM top_history t
        LEFT JOIN run_summary rs ON rs.run_id = t.run_id
        WHERE t.rank_mode = 'ITINERARY_TOP5'
           OR (t.rank_mode = 'ITINERARY_TOP10' AND t.rank_num <= 5)
        ORDER BY COALESCE(rs.run_utc, t.run_id) ASC, t.rank_num ASC
        """
    ).fetchall()
    _write_table_sheet(
        wb,
        _sn("TOP5历史"),
        top_headers,
        [_top_row_values(r) for r in top5_rows],
        num_formats={6: disp_num_fmt, 7: disp_num_fmt},
        hyperlink_cols={23},
        wrap_cols={13, 14, 19, 20, 21, 22, 23},
        col_width_overrides={18: 26, 19: 32, 20: 50, 21: 50, 22: 32, 23: 44},
        lang=norm_lang,
    )
    expected_counts[_sn("TOP5历史")] = len(top5_rows)

    airport_top10_rows = conn.execute(
        """
        SELECT t.* FROM top_history t
        LEFT JOIN run_summary rs ON rs.run_id = t.run_id
        WHERE t.rank_mode = 'AIRPORT_TOP10'
        ORDER BY COALESCE(rs.run_utc, t.run_id) ASC, t.rank_num ASC
        """
    ).fetchall()
    if airport_top10_rows:
        _write_table_sheet(
            wb,
            _sn("机场TOP10历史"),
            top_headers,
            [_top_row_values(r) for r in airport_top10_rows],
            num_formats={6: disp_num_fmt, 7: disp_num_fmt},
            hyperlink_cols={23},
            wrap_cols={13, 14, 19, 20, 21, 22, 23},
            col_width_overrides={18: 26, 19: 32, 20: 50, 21: 50, 22: 32, 23: 44},
            lang=norm_lang,
        )
        expected_counts[_sn("机场TOP10历史")] = len(airport_top10_rows)

    # 6. 航班记录 / Flight Records
    fl_rows = conn.execute(
        """
        SELECT f.* FROM flight_records f
        LEFT JOIN run_summary rs ON rs.run_id = f.run_id
        ORDER BY COALESCE(rs.run_utc, f.run_id) ASC, f.dep_utc ASC, f.flight_uid ASC
        """
    ).fetchall()
    _write_table_sheet(
        wb,
        _sn("航班记录"),
        (
            [
                "Run ID", "Flight UID", "Operating Flight", "Origin", "Dest", "Dep Local", "Arr Local",
                "Dep UTC", "Arr UTC", "Dep TZ", "Arr TZ", "Source", "First Seen", "Ranked",
            ]
            if is_en
            else [
                "轮次ID", "航班标识", "实际承运航班号", "起飞机场", "抵达机场", "当地起飞", "当地抵达",
                "UTC起飞", "UTC抵达", "起飞时区", "抵达时区", "来源", "是否首次发现", "是否入榜",
            ]
        ),
        [
            [
                r["run_id"], r["flight_uid"], r["operating_flight_no"], r["dep_iata"], r["arr_iata"],
                r["dep_local"], r["arr_local"], r["dep_utc"], r["arr_utc"], r["dep_tz"], r["arr_tz"],
                r["source"], ("New" if r["is_new"] else "Seen") if is_en else ("新增" if r["is_new"] else "已见"),
                _yn(r["in_ranked_top"]),
            ]
            for r in fl_rows
        ],
        lang=norm_lang,
    )
    expected_counts[_sn("航班记录")] = len(fl_rows)

    # 7. 覆盖与异常 / Coverage & Anomalies
    cov_rows = conn.execute(
        """
        SELECT c.* FROM coverage_anomalies c
        LEFT JOIN run_summary rs ON rs.run_id = c.run_id
        ORDER BY COALESCE(rs.run_utc, c.run_id) ASC, c.unit_key ASC
        """
    ).fetchall()
    _write_table_sheet(
        wb,
        _sn("覆盖与异常"),
        (
            [
                "Run ID", "Unit Key", "Source", "Structure", "Origin", "Dest Scope", "Date Cond",
                "Planned", "Attempted", "Status", "Queried UTC", "Evidence", "Cycle ID", "Error Detail", "Remediation",
            ]
            if is_en
            else [
                "轮次ID", "单元键", "来源", "结构", "起飞机场", "目的范围", "日期条件",
                "计划", "尝试", "状态", "查询UTC", "证据", "周期ID", "异常详情", "修复结果",
            ]
        ),
        [
            [
                r["run_id"], r["unit_key"], r["source"], r["purchase_structure"], r["dep_iata"],
                r["dest_scope"], r["date_cond"], r["planned"], r["attempted"], r["status"],
                r["queried_at_utc"], r["evidence"], r["cycle_id"], r["error_detail"], r["remediation"],
            ]
            for r in cov_rows
        ],
        lang=norm_lang,
    )
    expected_counts[_sn("覆盖与异常")] = len(cov_rows)

    # 8. 任务配置 / Task Config
    cfg_rows = conn.execute("SELECT * FROM task_config_history WHERE task_key = ? ORDER BY id ASC", (task_key,)).fetchall()
    _write_table_sheet(
        wb,
        _sn("任务配置"),
        (
            ["Record ID", "Task Key", "Effective UTC", "Conditions Key", "Rules Version", "Revision Date", "Change Reason", "Full Config JSON"]
            if is_en
            else ["记录ID", "任务标识", "生效UTC", "条件指纹", "规则版本", "修订日期", "变更原因", "完整配置JSON"]
        ),
        [
            [
                r["id"], r["task_key"], r["effective_utc"], r["conditions_key"],
                r["rules_version"], r["revision_date"], r["change_reason"], r["config_json"],
            ]
            for r in cfg_rows
        ],
        lang=norm_lang,
    )
    expected_counts[_sn("任务配置")] = len(cfg_rows)

    # 9. 汇率快照 / FX Snapshots
    fx_rows = conn.execute(
        """
        SELECT x.* FROM fx_snapshots x
        LEFT JOIN run_summary rs ON rs.run_id = x.run_id
        ORDER BY COALESCE(rs.run_utc, x.run_id) ASC, x.currency ASC
        """
    ).fetchall()
    _write_table_sheet(
        wb,
        _sn("汇率快照"),
        (
            [
                "Run ID", "Currency", "CNY per 1 Unit", "Source", "Source URL", "Quote Unit", "Direction",
                "Data Date", "Published At", "Fetched UTC", "Conversion Path", "Raw Value", "Fallback Reason",
            ]
            if is_en
            else [
                "轮次ID", "币种", "每1外币折合CNY", "来源", "来源链接", "报价单位", "方向",
                "数据日期", "发布时间", "获取UTC", "换算路径", "原始数值", "备用原因",
            ]
        ),
        [
            [
                r["run_id"], r["currency"], _to_number(r["rate_to_cny"]), r["source_name"], r["source_url"],
                r["quote_unit"], r["quote_direction"], r["data_date"], r["published_at"],
                r["fetched_at_utc"], r["conversion_path"], r["raw_value"], r["fallback_reason"],
            ]
            for r in fx_rows
        ],
        num_formats={3: "0.0000####"},
        hyperlink_cols={5},
        lang=norm_lang,
    )
    expected_counts[_sn("汇率快照")] = len(fx_rows)

    # 10. 候选报价 / Candidate Quotes
    cq_rows = conn.execute(
        """
        SELECT q.* FROM candidate_quotes q
        LEFT JOIN run_summary rs ON rs.run_id = q.run_id
        ORDER BY COALESCE(rs.run_utc, q.run_id) ASC,
                 CASE WHEN q.eligible = 1 THEN 0 ELSE 1 END ASC,
                 CAST(COALESCE(q.ticket_total_cny, '9999999') AS REAL) ASC,
                 q.itinerary_id ASC
        """
    ).fetchall()
    cq_data_rows: list[list[Any]] = []
    for r in cq_rows:
        desc = _describe_candidate_row(r)
        cq_data_rows.append(
            [
                r["run_id"], r["quote_key"], r["itinerary_id"], r["first_dep_iata"], r["seller_summary"],
                r["seller_type_summary"], r["fare_class"], r["primary_currency"], _to_number(r["primary_orig_price"]),
                _to_disp_num(r["ticket_total_cny"]),
                _to_disp_num((r["executable_known_cny"] if "executable_known_cny" in r.keys() else "") or ""),
                r["effective_tier"], _yn(r["eligible"]),
                _yn(r["in_ranked_top"]), r["elimination_reason"],
                _vn((r["alt_tag"] if "alt_tag" in r.keys() else "") or ""),
                r["quoted_at_utc"], r["evidence_path"],
                _st(desc["route_overview"]), _st(desc["ticket_structure_summary"]),
                _st(desc["outbound_detail_text"]), _st(_combine_return_and_other_legs(desc)),
                _st(desc["baggage_combined_text"]),
                re.sub(r"(?m)^票(\d+)\(", r"Ticket \1(", desc["booking_urls_text"]) if is_en else desc["booking_urls_text"],
                _vn((r["visa_note"] if "visa_note" in r.keys() else "") or ""),
            ]
        )
    _write_table_sheet(
        wb,
        _sn("候选报价"),
        (
            [
                "Run ID", "Quote Key", "Itinerary ID", "Origin", "Seller", "Seller Type", "Fare Class", "Currency",
                "Orig Price", f"Total ({eff_ccy})", f"Executable Known ({eff_ccy})", "Verification Tier", "Eligible", "Ranked",
                "Elimination Reason", "Alt Tag", "Quoted UTC", "Evidence Path",
                "Route Overview", "Ticket Structure", "Outbound Details", "Return Details", "Baggage Summary", "Booking Link", "Visa Alert",
            ]
            if is_en
            else [
                "轮次ID", "报价键", "行程ID", "首发机场", "卖方", "卖方类型", "票型", "原币",
                "原币总价", f"折合{eff_ccy}", f"综合成本已知({eff_ccy})", "核验等级", "合格", "入榜", "淘汰原因", "备选标注", "核价UTC", "证据路径",
                "路线概览", "票务结构标注", "去程逐段明细", "返程逐段明细", "行李摘要", "购买链接", "签证提示",
            ]
        ),
        cq_data_rows,
        num_formats={9: "#,##0.00", 10: disp_num_fmt, 11: disp_num_fmt},
        hyperlink_cols={24},
        wrap_cols={15, 20, 21, 22, 23, 24, 25},
        col_width_overrides={19: 26, 20: 32, 21: 50, 22: 50, 23: 32, 24: 44, 25: 32},
        lang=norm_lang,
    )
    expected_counts[_sn("候选报价")] = len(cq_data_rows)

    # 11. 提醒记录 / Reminders
    rm_rows = conn.execute("SELECT * FROM reminders WHERE task_key = ? ORDER BY id ASC", (task_key,)).fetchall()
    _write_table_sheet(
        wb,
        _sn("提醒记录"),
        (
            ["Record ID", "Task Key", "Anchor Date", "Threshold D", "Reason", "Planned UTC", "Sent UTC", "Status", "Channel", "Delivery Ref", "Retry State"]
            if is_en
            else ["记录ID", "任务标识", "基准日", "阈值D", "原因", "计划UTC", "实际发送UTC", "状态", "通道", "投递回执", "补发状态"]
        ),
        [
            [
                r["id"], r["task_key"], r["anchor_date"], r["threshold"], r["reason"],
                r["planned_utc"], r["sent_utc"], r["status"], r["channel"], r["delivery_ref"], r["retry_state"],
            ]
            for r in rm_rows
        ],
        lang=norm_lang,
    )
    expected_counts[_sn("提醒记录")] = len(rm_rows)

    try:
        wb.save(out_path)
    finally:
        wb.close()
    del wb

    # Post-export streaming verification (read_only=True + zip rels hyperlink check)
    verify_errors = (
        verify_excel_workbook(out_path, expected_counts, lang=norm_lang)
        if norm_lang != "zh"
        else verify_excel_workbook(out_path, expected_counts)
    )

    verified = len(verify_errors) == 0
    verified_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with conn:
        ov_cur = conn.execute("SELECT last_run_id FROM overview WHERE task_key = ?", (task_key,)).fetchone()
        latest_rid = str(ov_cur["last_run_id"]) if ov_cur and ov_cur["last_run_id"] else None
        target_rid = run_id or latest_rid
        if target_rid:
            conn.execute(
                "UPDATE run_summary SET excel_filename = ?, excel_verified = ? WHERE run_id = ?",
                (filename if verified else None, 1 if verified else 0, target_rid),
            )
        if verified and (latest_rid is None or target_rid == latest_rid):
            conn.execute(
                "UPDATE overview SET latest_excel_path = ?, latest_excel_verified_at = ? WHERE task_key = ?",
                (str(out_path), verified_utc, task_key),
            )

    pruned_files: list[str] = []
    if verified and keep_latest is not None and int(keep_latest) > 0:
        route_prefix = f"{safe_route}_{file_tag}_"
        ts_suffix_re = re.compile(r"^\d{8}_\d{4}(?:\d{2})?(?:_\d+)?$")
        owner_kw_re = re.compile(r"fm-route-id:([0-9a-f]+)", re.I)
        is_legacy_trunc_boundary = len(safe_route) >= 40
        other_ledger_excel_paths: set[str] = set()
        try:
            for r_ov in conn.execute(
                "SELECT latest_excel_path FROM overview WHERE latest_excel_path IS NOT NULL AND task_key != ?",
                (task_key,),
            ).fetchall():
                ep = str(r_ov["latest_excel_path"] or "").strip()
                if ep:
                    try:
                        other_ledger_excel_paths.add(str(Path(ep).resolve()))
                    except OSError:
                        other_ledger_excel_paths.add(ep)
        except sqlite3.Error:
            pass

        def _matches_owned_xlsx(p: Path) -> bool:
            if not p.is_file() or p.is_symlink() or not p.name.startswith(route_prefix):
                return False
            if not ts_suffix_re.fullmatch(p.stem[len(route_prefix):]):
                return False
            try:
                if str(p.resolve()) in other_ledger_excel_paths:
                    return False
            except OSError:
                pass
            has_owner_kw = False
            try:
                with zipfile.ZipFile(p, "r") as zf:
                    if "docProps/core.xml" in zf.namelist():
                        core_txt = zf.read("docProps/core.xml")[:4096].decode("utf-8", errors="ignore")
                        m_kw = owner_kw_re.search(core_txt)
                        if m_kw:
                            has_owner_kw = True
                            return m_kw.group(1).lower() == route_owner_id
            except (zipfile.BadZipFile, OSError):
                # Allow legacy/synthetic dummy .xlsx test fixtures that match the strict short route+timestamp filename
                pass
            if not has_owner_kw and is_legacy_trunc_boundary:
                # Legacy pre-N14 exports truncated long routes at 40 chars without fm-route-id; preserve ambiguous legacy files.
                return False
            return True

        existing_xlsx = sorted(
            [p for p in exports_dir.glob("*.xlsx") if _matches_owned_xlsx(p)],
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        for old_p in existing_xlsx[int(keep_latest):]:
            if old_p.resolve() == out_path.resolve():
                continue
            try:
                old_p.unlink()
                pruned_files.append(old_p.name)
            except OSError:
                pass

    return {
        "excel_path": str(out_path),
        "filename": filename,
        "lang": norm_lang,
        "display_currency": eff_ccy,
        "has_trend_chart": has_trend_chart,
        "verified": verified,
        "sheet_names": list(expected_counts.keys()),
        "row_counts": expected_counts,
        "verify_errors": verify_errors,
        "pruned_old_exports": pruned_files,
    }
