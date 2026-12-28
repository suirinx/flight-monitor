"""Deterministic pricing, verification-tier guarding, dedup, ranking, and SMART coverage planner."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import functools
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from fx_engine import FxRate, convert_to_cny
from time_gate import (
    airport_country,
    airport_tz,
    coerce_code_list,
    load_airports,
    normalize_airport_alias,
    normalize_country_code,
    parse_dt_to_utc,
    resolve_segment_utc_times,
    validate_itinerary_windows,
)

VALID_RANKED_TIERS = ("DISCOVERED", "REFRESHED", "BOOKING_CHECKED")
TIER_ORDER = {
    "INDICATIVE": 0,
    "NOT_VERIFIED": 0,
    "DISCOVERED": 1,
    "REFRESHED": 2,
    "BOOKING_CHECKED": 3,
}
TIER_BY_SCORE = {
    0: "INDICATIVE",
    1: "DISCOVERED",
    2: "REFRESHED",
    3: "BOOKING_CHECKED",
}

_LONDON_AIRPORTS = {"LHR", "LGW", "STN", "LTN", "LCY", "SEN"}
_TAIWAN_AIRPORTS = {"TPE", "TSA", "KHH", "RMQ"}
_NON_AIRPORT_ACRONYMS = {
    "OTA", "PNR", "MCT", "CNY", "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "SGD", "DIY", "VOA",
    "ETA", "ANA", "JAL", "KLM", "EVA", "SAS", "LOT", "TAP", "FIN", "PDF", "PNG", "URL", "WAF",
    "API", "UTC", "GMT", "DST", "POS", "STD",
}
_FALLBACK_SCHENGEN_COUNTRIES = {
    "AT", "BE", "BG", "HR", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU",
    "IS", "IT", "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO",
    "SK", "SI", "ES", "SE", "CH",
}
_NON_SCHENGEN_EUROPE_VISA_COUNTRIES = {"GB", "IE", "CY", "AD", "MC", "SM", "VA", "UA", "MD", "MK", "ME", "XK"}
_PAREN_GRP_RE = re.compile(r"[\(（]([^\)）]*)[\)）]")
_IATA3_RE = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])")
_FLIGHT_NO_CLEAN_RE = re.compile(r"[^A-Za-z0-9]")
_EVIDENCE_IMAGE_EXTS = (".webp", ".jpg", ".jpeg", ".png")


@functools.lru_cache(maxsize=1)
def load_visa_policy() -> dict[str, Any]:
    """Load the 199-country PRC ordinary passport visa policy database."""
    path = Path(__file__).resolve().parent.parent / "assets" / "cn_passport_visa_policy.json"
    if not path.is_file():
        return {"_meta": {}, "countries": {}}
    return json.loads(path.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def load_multi_passport_visa_policy() -> dict[str, Any]:
    """Load compact global multi-passport visa & ETA/eTA matrix (40+ passports, default-closed)."""
    path = Path(__file__).resolve().parent.parent / "assets" / "multi_passport_visa_policy.min.json"
    if not path.is_file():
        return {"_meta": {}, "groups": {}, "passports": {}}
    return json.loads(path.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def load_baggage_fees() -> dict[str, Any]:
    """Load static carrier 1x20-23kg checked-baggage fee estimates for bare-fare pre-screening."""
    path = Path(__file__).resolve().parent.parent / "assets" / "airline_baggage_fees.min.json"
    if not path.is_file():
        return {"_meta": {}, "defaults": {}, "approx_fx_to_cny": {}, "carriers": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _expand_mp_group_set(tokens: list[str], groups: dict[str, list[str]]) -> set[str]:
    out: set[str] = set()
    for tok in tokens or []:
        t = str(tok or "").strip().upper()
        if not t:
            continue
        if t in groups:
            out.update(str(x).strip().upper() for x in groups[t])
        else:
            out.add(t)
    return out


def _resolve_mp_profile(passport_cc: str) -> dict[str, Any] | None:
    """Resolve one passport ISO-2 code into its multi-passport policy profile (or None if unlisted/CN)."""
    cc = normalize_country_code(passport_cc)
    if not cc or cc == "CN":
        return None
    db = load_multi_passport_visa_policy()
    groups = db.get("groups") or {}
    passports = db.get("passports") or {}
    if cc in passports:
        return passports[cc]
    for prof in passports.values():
        applies = _expand_mp_group_set(prof.get("applies_to") or [], groups)
        if cc in applies:
            return prof
    return None


def multi_passport_country_status(
    passports: list[str],
    dest_cc: str,
    dest_iata: str = "",
) -> tuple[str, str]:
    """Evaluate best entry status across all held passports for a destination/transit country.

    Returns (status, detail_label):
      - ('VISA_FREE', '')           : at least one held passport enters visa-free without ETA
      - ('ETA', 'UK ETA')           : requires lightweight electronic travel authorization (e.g., UK ETA, US ESTA, ETIAS)
      - ('EVISA', '')               : requires eVisa / VOA
      - ('VISA_REQUIRED', '')       : requires traditional visa
      - ('UNKNOWN', '')             : passport/country unlisted (default-closed -> emit conservative verify prompt)
    """
    cc = normalize_country_code(dest_cc)
    if not cc:
        return ("UNKNOWN", "")
    db = load_multi_passport_visa_policy()
    groups = db.get("groups") or {}
    schengen_set = _schengen_countries()

    best_rank = 99
    best_res: tuple[str, str] = ("UNKNOWN", "")
    rank_order = {"VISA_FREE": 0, "ETA": 1, "EVISA": 2, "VISA_REQUIRED": 3, "UNKNOWN": 4}

    for pp in passports:
        pcc = normalize_country_code(pp)
        if not pcc:
            continue
        if pcc == cc or (pcc == "US" and cc == "PR"):
            return ("VISA_FREE", "")
        if pcc == "CN":
            pol = country_visa_policy(cc)
            en = str(pol.get("entry") or "VISA_REQUIRED").upper()
            if en in ("DOMESTIC", "VISA_FREE") or is_visa_free_for_airport(cc, dest_iata):
                return ("VISA_FREE", "")
            cand = ("EVISA", "") if en in ("EVISA", "VOA", "EVISA_OR_VOA") else ("VISA_REQUIRED", "")
        else:
            prof = _resolve_mp_profile(pcc)
            if not prof:
                cand = ("UNKNOWN", "")
            else:
                vf_set = _expand_mp_group_set(prof.get("visa_free") or [], groups)
                evisa_set = _expand_mp_group_set(prof.get("evisa") or [], groups)
                vr_set = _expand_mp_group_set(prof.get("visa_required") or [], groups)
                eta_map = prof.get("eta") or {}
                if cc in vf_set:
                    return ("VISA_FREE", "")
                eta_lbl = eta_map.get(cc) or (eta_map.get("SCHENGEN") if cc in schengen_set else None)
                if eta_lbl:
                    cand = ("ETA", str(eta_lbl))
                elif cc in evisa_set:
                    cand = ("EVISA", "")
                elif cc in vr_set:
                    cand = ("VISA_REQUIRED", "")
                else:
                    cand = ("UNKNOWN", "")
        r = rank_order.get(cand[0], 4)
        if r < best_rank:
            best_rank = r
            best_res = cand
    return best_res


def multi_passport_airside_ok(passports: list[str], transit_cc: str) -> bool:
    """Return True if at least one listed non-CN passport allows visa-free airside transit in transit_cc."""
    cc = normalize_country_code(transit_cc)
    if not cc:
        return False
    db = load_multi_passport_visa_policy()
    groups = db.get("groups") or {}
    for pp in passports:
        prof = _resolve_mp_profile(pp)
        if not prof:
            continue
        ok_set = _expand_mp_group_set(prof.get("airside_ok") or [], groups)
        if cc in ok_set:
            return True
    return False


def estimate_checked_bag_addon(
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    fx_snapshot: dict[str, FxRate] | None = None,
    *,
    ticket_total_cny: Decimal | None = None,
    already_checked_bag: bool | None = None,
) -> dict[str, Any]:
    """Estimate transparent 1x20-23kg checked-baggage add-on for bare/personal-item fares (ESTIMATED only).

    Never mutates official `ticket_total_cny`; superseded whenever L3 checkout confirms exact baggage total.
    """
    if already_checked_bag is None:
        already_checked_bag = has_checked_baggage_included({"tickets": tickets})
    if already_checked_bag:
        base_s = str(ticket_total_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if ticket_total_cny is not None else None
        return {
            "bag_fee_status": "INCLUDED",
            "estimated_bag_addon_cny": "0.00",
            "estimated_with_bag_cny": base_s,
            "bag_fee_note": "已含免费托运",
            "bag_fee_note_en": "Checked bag included",
        }

    db = load_baggage_fees()
    carriers_db = db.get("carriers") or {}
    defaults = db.get("defaults") or {}
    approx_fx = db.get("approx_fx_to_cny") or {"CNY": 1.0, "EUR": 7.85, "USD": 7.25, "GBP": 9.15}
    airports = load_airports()

    flat_segs: list[tuple[int, dict[str, Any]]] = []
    for li, leg in enumerate(legs or []):
        for seg in leg.get("segments") or []:
            flat_segs.append((li, seg))
    t_map = assign_segments_to_tickets(legs or [], tickets or [])

    total_addon_cny = Decimal("0")
    parts_zh: list[str] = []
    parts_en: list[str] = []

    for t_idx, tk in enumerate(tickets or []):
        if ticket_has_checked_baggage(tk):
            continue
        seg_idxs = t_map[t_idx] if t_idx < len(t_map) else []
        # Split virtual-interline / internal self-transfer chunks (e.g., Kiwi MU551 + FR5995) so each separate check-in carrier is estimated!
        sub_chunks: list[list[int]] = []
        for idx_pos, si in enumerate(seg_idxs):
            if not (0 <= si < len(flat_segs)):
                continue
            if not sub_chunks:
                sub_chunks.append([si])
                continue
            prev_li, prev_seg = flat_segs[sub_chunks[-1][-1]]
            cur_li, cur_seg = flat_segs[si]
            prev_arr = str(prev_seg.get("arr_iata") or "").strip().upper()
            cur_dep = str(cur_seg.get("dep_iata") or "").strip().upper()
            is_virtual_break = (
                cur_li == prev_li
                and (
                    bool(cur_seg.get("self_transfer") or prev_seg.get("self_transfer_after"))
                    or (prev_arr and cur_dep and prev_arr != cur_dep)
                )
            )
            if is_virtual_break:
                sub_chunks.append([si])
            else:
                sub_chunks[-1].append(si)
        if not sub_chunks:
            sub_chunks = [[]]

        for chunk in sub_chunks:
            covered_legs = sorted({flat_segs[i][0] for i in chunk if 0 <= i < len(flat_segs)})
            num_dirs = max(1, len(covered_legs))
            is_long_haul = False
            first_carrier = ""
            for i in chunk:
                seg = flat_segs[i][1]
                fno = _norm_flight_no(seg)
                c_code = fno[:2] if len(fno) >= 2 else ""
                if c_code and not first_carrier:
                    first_carrier = c_code
                dep_i = str(seg.get("dep_iata") or "").upper()
                arr_i = str(seg.get("arr_iata") or "").upper()
                dep_tz = str(seg.get("dep_tz") or (airports.get(dep_i) or {}).get("tz") or "")
                arr_tz = str(seg.get("arr_tz") or (airports.get(arr_i) or {}).get("tz") or "")
                if dep_tz and arr_tz and dep_tz.split("/")[0] != arr_tz.split("/")[0]:
                    is_long_haul = True
                dur_m = seg.get("duration_min")
                if not isinstance(dur_m, (int, float)) and seg.get("dep_local") and seg.get("arr_local") and dep_tz and arr_tz:
                    try:
                        d_u, a_u, _, _ = resolve_segment_utc_times(str(seg["dep_local"]), dep_tz, str(seg["arr_local"]), arr_tz)
                        dur_m = int((a_u - d_u).total_seconds() // 60)
                    except Exception:
                        dur_m = None
                if isinstance(dur_m, (int, float)) and dur_m >= 360:
                    is_long_haul = True

            rec = carriers_db.get(first_carrier)
            if not rec:
                rec = defaults.get("lcc") or {"currency": "EUR", "short_haul": 45, "long_haul": 65, "kg": 20}
                c_lbl = first_carrier or "LCC"
            else:
                c_lbl = first_carrier

            fee_ccy = str(rec.get("currency") or "EUR").upper()
            fee_per_dir = Decimal(str(rec.get("long_haul" if is_long_haul else "short_haul") or 45))
            kg = int(rec.get("kg") or 20)
            fee_orig = fee_per_dir * Decimal(num_dirs)

            cny_val: Decimal | None = None
            if fx_snapshot:
                cny_val = convert_to_cny(fee_orig, fee_ccy, fx_snapshot)
            if cny_val is None:
                rate = Decimal(str(approx_fx.get(fee_ccy, 7.85)))
                cny_val = fee_orig * rate

            total_addon_cny += cny_val
            parts_zh.append(f"{c_lbl} {fee_ccy} {int(fee_orig)}/{kg}kg")
            parts_en.append(f"{c_lbl} {fee_ccy} {int(fee_orig)}/{kg}kg")

    addon_disp = total_addon_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    est_total = (
        (ticket_total_cny + total_addon_cny).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if ticket_total_cny is not None
        else None
    )
    addon_round = int(addon_disp.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    detail_s = "+".join(parts_zh)
    return {
        "bag_fee_status": "ESTIMATED",
        "estimated_bag_addon_cny": str(addon_disp),
        "estimated_with_bag_cny": str(est_total) if est_total is not None else None,
        "bag_fee_note": f"预估加托运≈+¥{addon_round} ({detail_s}，待L3实核)" if detail_s else f"预估加托运≈+¥{addon_round}",
        "bag_fee_note_en": f"Est. +1 bag ≈+¥{addon_round} ({detail_s}; verify L3)" if detail_s else f"Est. +1 bag ≈+¥{addon_round}",
    }


@functools.lru_cache(maxsize=1)
def _schengen_countries() -> frozenset[str]:
    countries = load_visa_policy().get("countries") or {}
    from_db = frozenset(cc for cc, rec in countries.items() if isinstance(rec, dict) and rec.get("schengen"))
    return from_db or frozenset(_FALLBACK_SCHENGEN_COUNTRIES)


def country_visa_policy(cc: str) -> dict[str, Any]:
    """Look up PRC ordinary passport policy for ISO-2 country code. Default-closed to VISA_REQUIRED for unlisted foreign codes."""
    code = str(cc or "").strip().upper()
    if not code:
        return {"name_zh": "", "entry": "VISA_REQUIRED", "airside": "CHECK", "schengen": False, "visa_free_airports": []}
    if code == "SCHENGEN":
        return {"name_zh": "申根", "entry": "VISA_REQUIRED", "airside": "OK", "schengen": True, "visa_free_airports": []}
    countries = load_visa_policy().get("countries") or {}
    rec = countries.get(code)
    if isinstance(rec, dict):
        return rec
    return {
        "name_zh": code,
        "entry": "VISA_REQUIRED",
        "airside": "CHECK",
        "schengen": False,
        "visa_free_airports": [],
        "note": "未收录国家/地区，默认按需签处理",
    }


def is_visa_free_for_airport(cc: str, iata: str) -> bool:
    """Return True iff PRC ordinary passport has visa-free entry at this country/airport (incl. domestic & port-limited trials)."""
    code = str(cc or "").strip().upper()
    apt = str(iata or "").strip().upper()
    if not code:
        return False
    pol = country_visa_policy(code)
    entry = str(pol.get("entry") or "VISA_REQUIRED").upper()
    if entry in ("DOMESTIC", "VISA_FREE"):
        return True
    vf_apts = {str(x).strip().upper() for x in (pol.get("visa_free_airports") or [])}
    return bool(apt and apt in vf_apts)


def _safe_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    return d


def _cc_label(cc: str) -> str:
    code = str(cc or "").strip().upper()
    if not code:
        return ""
    if code == "SCHENGEN":
        return "申根"
    return str(country_visa_policy(code).get("name_zh") or code)


def _visa_word_compact(entry: str) -> str:
    e = str(entry or "VISA_REQUIRED").upper()
    if e == "EVISA":
        return "电子签"
    if e == "EVISA_OR_VOA":
        return "电子签/落地签"
    if e == "VOA":
        return "落地签"
    if e == "HK_MO_TRANSIT_7D":
        return "港澳通行证"
    return "签"


def _visa_word_dest(entry: str, regime: str = "") -> str:
    e = str(entry or "VISA_REQUIRED").upper()
    if regime == "SCHENGEN":
        return "申根签"
    if e == "HK_MO_TRANSIT_7D":
        return "港澳通行证"
    if e == "EVISA":
        return f"{_cc_label(regime)}电子签"
    if e == "EVISA_OR_VOA":
        return f"{_cc_label(regime)}电子签/落地签"
    if e == "VOA":
        return f"{_cc_label(regime)}落地签"
    return f"{_cc_label(regime)}签证"


def _extract_paren_iatas(text: str) -> set[str]:
    """Extract 3-letter IATA airport codes appearing inside parentheses (CJK-safe, airport-verified so HKD/MCT work and ANA/ETA are ignored)."""
    codes: set[str] = set()
    airports = load_airports()
    for grp in _PAREN_GRP_RE.findall(str(text or "")):
        for m in _IATA3_RE.finditer(grp):
            tok = m.group(0)
            rec = airports.get(tok)
            if rec and rec.get("country"):
                codes.add(tok)
                continue
            if tok in _NON_AIRPORT_ACRONYMS:
                continue
            # Fallback for synthetic/unlisted 3-letter airport codes only when in airport-list position (start or adjacent to → / / 入境)
            before = grp[: m.start()].rstrip()
            after = grp[m.end() :].lstrip()
            if not before or before.endswith(("→", "/", "·")) or after.startswith(("→", "/", "入境", "，", ",")):
                codes.add(tok)
    return codes


def _append_unique(items: list[str], val: str) -> None:
    if val and val not in items:
        items.append(val)


def _norm_flight_no(seg: dict[str, Any]) -> str:
    raw = str(seg.get("operating_flight_no") or seg.get("flight_no") or "")
    cleaned = _FLIGHT_NO_CLEAN_RE.sub("", raw).upper()
    return re.sub(r"^([A-Z0-9]{2}?)0+(\d+)$", r"\1\2", cleaned)


def _natural_ticket_chunks(legs: list[dict[str, Any]]) -> list[list[int]]:
    """Split flat segment indices into natural ticket groups using leg, self-transfer, and cross-airport breaks."""
    chunks: list[list[int]] = []
    flat_idx = 0
    for leg in legs:
        segs = leg.get("segments") or []
        if not segs:
            continue
        cur_chunk: list[int] = [flat_idx]
        for s_idx in range(1, len(segs)):
            prev_s, cur_s = segs[s_idx - 1], segs[s_idx]
            a1 = str(prev_s.get("arr_iata") or "").strip().upper()
            d2 = str(cur_s.get("dep_iata") or "").strip().upper()
            is_break = bool(cur_s.get("self_transfer") or prev_s.get("self_transfer_after") or (a1 and d2 and a1 != d2))
            if is_break:
                chunks.append(cur_chunk)
                cur_chunk = [flat_idx + s_idx]
            else:
                cur_chunk.append(flat_idx + s_idx)
        chunks.append(cur_chunk)
        flat_idx += len(segs)
    return chunks


def assign_segments_to_tickets(
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    *,
    return_authoritative: bool = False,
) -> Any:
    """Deterministically map each ticket index to the flat segment indices it covers.

    Priority:
    1. Explicit `segment_indices` on tickets (authoritative).
    2. Exact match with natural self-transfer/cross-airport/leg chunks (authoritative).
    3. Exact 1-to-1 leg mapping when len(tickets) == len(legs) (authoritative).
    4. Sequential leftover fallback (non-authoritative: must NOT trigger hard is_diff_ticket rejection).
    """
    leg_ranges: list[list[int]] = []
    flat_idx = 0
    for leg in legs:
        segs = leg.get("segments") or []
        leg_ranges.append(list(range(flat_idx, flat_idx + len(segs))))
        flat_idx += len(segs)
    total_segs = flat_idx
    if not tickets:
        return ([], True) if return_authoritative else []
    if len(tickets) == 1:
        res = [list(range(total_segs))]
        return (res, True) if return_authoritative else res

    assigned: list[list[int]] = [[] for _ in tickets]
    claimed: set[int] = set()
    authoritative = True
    # 1. Explicit segment_indices take priority
    for t_idx, tk in enumerate(tickets):
        raw_indices = tk.get("segment_indices")
        if isinstance(raw_indices, list) and raw_indices:
            valid = [i for i in raw_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < total_segs]
            assigned[t_idx] = list(dict.fromkeys(valid))
            claimed.update(assigned[t_idx])

    unassigned_tickets = [t_idx for t_idx, segs in enumerate(assigned) if not segs]
    if unassigned_tickets:
        # 2. Natural chunks from self-transfer / cross-airport / leg boundaries
        nat_chunks = [[i for i in ch if i not in claimed] for ch in _natural_ticket_chunks(legs)]
        nat_chunks = [ch for ch in nat_chunks if ch]
        if len(nat_chunks) == len(unassigned_tickets):
            for t_idx, ch in zip(unassigned_tickets, nat_chunks):
                assigned[t_idx] = ch
                claimed.update(ch)
            unassigned_tickets = []
        elif len(tickets) == len(legs):
            # 3. Align 1-to-1 with corresponding leg's unclaimed segments
            for t_idx in list(unassigned_tickets):
                cand = [i for i in leg_ranges[t_idx] if i not in claimed]
                if cand:
                    assigned[t_idx] = cand
                    claimed.update(cand)
                    unassigned_tickets.remove(t_idx)

        # 4. Remaining fallback (best-effort display mapping only; NOT authoritative for hard self-transfer rejection)
        if unassigned_tickets:
            authoritative = False
            leftover = [i for i in range(total_segs) if i not in claimed]
            for pos, t_idx in enumerate(unassigned_tickets):
                if not leftover:
                    break
                if pos == len(unassigned_tickets) - 1:
                    assigned[t_idx] = leftover
                    leftover = []
                else:
                    assigned[t_idx] = [leftover.pop(0)]
    return (assigned, authoritative) if return_authoritative else assigned


def flight_uid(seg: dict[str, Any]) -> str:
    """Canonical flight identifier: operating_flight_no|DEP-ARR|DEP_UTC."""
    fno = _norm_flight_no(seg)
    dep = str(seg.get("dep_iata") or "").strip().upper()
    arr = str(seg.get("arr_iata") or "").strip().upper()
    dep_tz = seg.get("dep_tz") or (airport_tz(dep) if dep else None)
    try:
        dep_utc = parse_dt_to_utc(str(seg["dep_local"]), dep_tz).strftime("%Y-%m-%dT%H:%MZ")
    except Exception:
        dep_utc = str(seg.get("dep_local") or "UNKNOWN")
    return f"{fno}|{dep}-{arr}|{dep_utc}"


def _resolve_leg_segment_utcs(
    segs: list[dict[str, Any]],
    airports: dict[str, Any],
    *,
    prev_arr_utc: Any = None,
) -> tuple[list[tuple[Any, Any] | None], Any]:
    """Resolve sequential (dep_utc, arr_utc) pairs for a leg using DST-aware resolve_segment_utc_times."""
    resolved: list[tuple[Any, Any] | None] = []
    cur_prev = prev_arr_utc
    for seg in segs:
        dep_i = str(seg.get("dep_iata") or "").strip().upper()
        arr_i = str(seg.get("arr_iata") or "").strip().upper()
        dep_tz = seg.get("dep_tz") or ((airports.get(dep_i) or {}).get("tz") if dep_i else None)
        arr_tz = seg.get("arr_tz") or ((airports.get(arr_i) or {}).get("tz") if arr_i else None)
        try:
            dep_u, arr_u, _, _ = resolve_segment_utc_times(
                str(seg["dep_local"]),
                dep_tz,
                str(seg["arr_local"]),
                arr_tz,
                prev_arr_utc=cur_prev,
            )
            resolved.append((dep_u, arr_u))
            cur_prev = arr_u
        except Exception:
            resolved.append(None)
    return resolved, cur_prev


def itinerary_flight_set_key(itinerary: dict[str, Any]) -> str:
    """Unique dedup key across all segments of an itinerary (same operating flights + full UTC dep/arr)."""
    airports = load_airports()
    parts: list[str] = []
    prev_arr_utc: Any = None
    for leg in itinerary.get("legs") or []:
        segs = leg.get("segments") or []
        leg_utcs, prev_arr_utc = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc)
        for seg, u_pair in zip(segs, leg_utcs):
            fno = _norm_flight_no(seg)
            dep = str(seg.get("dep_iata") or "").strip().upper()
            arr = str(seg.get("arr_iata") or "").strip().upper()
            if u_pair is not None:
                d_utc = u_pair[0].strftime("%Y-%m-%dT%H:%MZ")
                a_utc = u_pair[1].strftime("%Y-%m-%dT%H:%MZ")
            else:
                dep_tz = seg.get("dep_tz") or ((airports.get(dep) or {}).get("tz") if dep else None)
                arr_tz = seg.get("arr_tz") or ((airports.get(arr) or {}).get("tz") if arr else None)
                try:
                    d_utc = parse_dt_to_utc(str(seg["dep_local"]), dep_tz).strftime("%Y-%m-%dT%H:%MZ")
                except Exception:
                    d_utc = str(seg.get("dep_local") or "UNKNOWN")
                try:
                    a_utc = parse_dt_to_utc(str(seg["arr_local"]), arr_tz).strftime("%Y-%m-%dT%H:%MZ")
                except Exception:
                    a_utc = str(seg.get("arr_local") or "UNKNOWN")
            parts.append(f"{fno}:{dep}@{d_utc}->{arr}@{a_utc}")
    return "||".join(parts)


def compute_transit_minutes(itinerary: dict[str, Any]) -> int:
    """Total flight + transit duration in minutes (excluding multi-city stopover sightseeing time)."""
    airports = load_airports()
    total = 0
    prev_arr_utc: Any = None
    for leg in itinerary.get("legs") or []:
        segs = leg.get("segments") or []
        if not segs:
            continue
        leg_utcs, prev_arr_utc = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc)
        if leg_utcs[0] is not None and leg_utcs[-1] is not None:
            dep_utc = leg_utcs[0][0]
            arr_utc = leg_utcs[-1][1]
        else:
            first = segs[0]
            last = segs[-1]
            dep_code = str(first.get("dep_iata") or "").strip().upper()
            arr_code = str(last.get("arr_iata") or "").strip().upper()
            try:
                dep_utc = parse_dt_to_utc(
                    str(first["dep_local"]),
                    first.get("dep_tz") or ((airports.get(dep_code) or {}).get("tz") if dep_code else None),
                )
                arr_utc = parse_dt_to_utc(
                    str(last["arr_local"]),
                    last.get("arr_tz") or ((airports.get(arr_code) or {}).get("tz") if arr_code else None),
                )
            except Exception:
                continue
        mins = int((arr_utc - dep_utc).total_seconds() // 60)
        if mins > 0:
            total += mins
    return total


def _resolve_itinerary_baggage_recheck_junctions(
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    seg_owner: dict[int, int] | None = None,
    *,
    allow_unmapped_fallback: bool = False,
) -> set[tuple[int, int]]:
    """Resolve exact (leg_idx, seg_idx) transit junctions requiring baggage re-check.

    Scoping is strictly PER-TICKET so one ticket's directional segment flag never masks
    another ticket's independent baggage_recheck_required obligation. Shared by visa check,
    MCT check, and L3 display alerts so all three stay 100% consistent.
    """
    owner_map = seg_owner
    if owner_map is None:
        t_smap, t_auth = assign_segments_to_tickets(legs, tickets, return_authoritative=True)
        owner_map = {}
        if t_auth:
            for ti_m, sl_m in enumerate(t_smap):
                for si_m in sl_m:
                    owner_map[si_m] = ti_m

    explicit_seg_j: set[tuple[int, int]] = set()
    all_j_meta: dict[tuple[int, int], tuple[str, str, int | None, int | None, bool, bool]] = {}
    tk_all_j: dict[int, set[tuple[int, int]]] = {i: set() for i in range(len(tickets))}
    tk_internal_self_j: dict[int, set[tuple[int, int]]] = {i: set() for i in range(len(tickets))}
    tk_boundary_j: dict[int, set[tuple[int, int]]] = {i: set() for i in range(len(tickets))}
    tk_has_explicit_seg: dict[int, bool] = {i: False for i in range(len(tickets))}

    flat_off = 0
    for l_i, lg in enumerate(legs):
        segs = (lg.get("segments") or []) if isinstance(lg, dict) else []
        for s_i in range(len(segs) - 1):
            s1, s2 = segs[s_i], segs[s_i + 1]
            a1 = str(s1.get("arr_iata") or "").strip().upper()
            d2 = str(s2.get("dep_iata") or "").strip().upper()
            o1 = owner_map.get(flat_off + s_i)
            o2 = owner_map.get(flat_off + s_i + 1)
            is_diff = o1 is not None and o2 is not None and o1 != o2
            is_cross = bool(a1 and d2 and a1 != d2)
            is_self = bool(s2.get("self_transfer") or s1.get("self_transfer_after") or is_diff)
            is_s1_exp = bool(
                s1.get("baggage_recheck_required")
                or s1.get("baggage_recheck_after")
                or s1.get("collect_and_recheck_baggage")
            )
            is_s2_exp = bool(s2.get("baggage_recheck_before"))
            is_seg_exp = is_s1_exp or is_s2_exp
            jk = (l_i, s_i)
            all_j_meta[jk] = (a1, d2, o1, o2, is_self, is_cross)
            if is_seg_exp:
                explicit_seg_j.add(jk)
            # Attribute directional segment recheck strictly to the side/ticket that owns that segment:
            # s1 flags (required/after/collect) belong to o1; s2 flags (before) belong to o2!
            if is_s1_exp and o1 is not None and 0 <= o1 < len(tickets):
                tk_has_explicit_seg[o1] = True
            if is_s2_exp and o2 is not None and 0 <= o2 < len(tickets):
                tk_has_explicit_seg[o2] = True
            for ti_m in {o1, o2}:
                if ti_m is not None and 0 <= ti_m < len(tickets):
                    tk_all_j[ti_m].add(jk)
                    if is_diff:
                        tk_boundary_j[ti_m].add(jk)
                    elif o1 == ti_m and o2 == ti_m and (is_self or is_cross):
                        tk_internal_self_j[ti_m].add(jk)
        flat_off += len(segs)

    recheck_j: set[tuple[int, int]] = set(explicit_seg_j)
    for ti_m, tk_obj in enumerate(tickets):
        if not isinstance(tk_obj, dict):
            continue
        raw_rc = tk_obj.get("baggage_recheck_airports")
        rc_list = [raw_rc] if isinstance(raw_rc, str) else list(raw_rc or [])
        rc_aps = {str(x).strip().upper() for x in rc_list if str(x).strip()}
        scope_j = tk_all_j[ti_m]
        used_unmapped = False
        if not scope_j and allow_unmapped_fallback and all_j_meta:
            scope_j = set(all_j_meta.keys())
            used_unmapped = True
        if not scope_j:
            continue
        if rc_aps:
            for jk in scope_j:
                a1_j, d2_j = all_j_meta[jk][0], all_j_meta[jk][1]
                if a1_j in rc_aps or (d2_j and d2_j in rc_aps):
                    recheck_j.add(jk)
        elif tk_obj.get("baggage_recheck_required") is True:
            if used_unmapped:
                if any(jk in explicit_seg_j for jk in scope_j):
                    continue
                unmapped_self = {jk for jk in scope_j if all_j_meta[jk][4] or all_j_meta[jk][5]}
                recheck_j.update(unmapped_self or scope_j)
            elif tk_has_explicit_seg[ti_m]:
                continue
            elif tk_internal_self_j[ti_m]:
                recheck_j.update(tk_internal_self_j[ti_m] | tk_boundary_j[ti_m])
            else:
                recheck_j.update(scope_j)
    return recheck_j


def evaluate_itinerary(
    itinerary: dict[str, Any],
    config: dict[str, Any],
    fx_snapshot: dict[str, FxRate],
    *,
    require_booking_evidence: bool = True,
) -> dict[str, Any]:
    """Evaluate one candidate itinerary: hard filters, FX conversion, totals, weakest-ticket tier."""
    reasons: list[str] = []
    notes: list[str] = []
    tickets = itinerary.get("tickets") or []
    legs = itinerary.get("legs") or []
    config_legs = config.get("legs") or []
    airports = load_airports()

    def _ap_cc(code: str) -> str:
        rec = airports.get(code) if code else None
        return str(rec.get("country") or "").upper() if rec else ""

    def _ap_tz(code: str) -> str | None:
        rec = airports.get(code) if code else None
        return rec.get("tz") if rec else None

    # 1. Time window & UTC order check + origin airport pool guard
    segs_by_leg = [leg.get("segments") or [] for leg in legs]
    ok_time, time_errs = validate_itinerary_windows(segs_by_leg, config_legs)
    if not ok_time:
        reasons.extend(time_errs)

    pool_airports_raw = (config.get("airport_pool") or {}).get("airports") or []
    if isinstance(pool_airports_raw, list) and pool_airports_raw and legs and (legs[0].get("segments") or []):
        allowed_origins = {str(a).strip().upper() for a in pool_airports_raw if str(a).strip()}
        dep0 = str(legs[0]["segments"][0].get("dep_iata") or "").strip().upper()
        if allowed_origins and dep0 and dep0 not in allowed_origins:
            reasons.append(f"ORIGIN_OUTSIDE_AIRPORT_POOL:{dep0}")

    # 2. Multi-passport & tiered visa inspection (default ANNOTATE_ONLY preserves ultra-low fares with concise visa tags;
    #    HARD_FILTER keeps strict exclusion when explicitly requested)
    visa_policy = str(config.get("visa_policy") or "ANNOTATE_ONLY").upper()
    user_visas = config.get("user_visas") if isinstance(config.get("user_visas"), dict) else {}
    passenger_cfg = config.get("passenger") if isinstance(config.get("passenger"), dict) else {}
    raw_passport = (
        user_visas.get("passport")
        if user_visas.get("passport") is not None
        else (
            user_visas.get("passports")
            if user_visas.get("passports") is not None
            else (
                config.get("passport_country")
                if config.get("passport_country") is not None
                else (config.get("citizenship") if config.get("citizenship") is not None else passenger_cfg.get("citizenship"))
            )
        )
    )
    passports = coerce_code_list(raw_passport) or ["CN"]
    has_cn_passport = "CN" in passports
    is_cn_only_passport = passports == ["CN"]
    passport_lbl = "/".join(f"{_cc_label(p) or p}" for p in passports) + "护照"

    schengen_set = _schengen_countries()
    held_visas = (
        set(coerce_code_list(user_visas.get("held")))
        | set(coerce_code_list(config.get("held_visas")))
        | set(coerce_code_list(passenger_cfg.get("held_visas")))
    )
    effective_held = set(held_visas)
    # Home passport countries (and Schengen zone for Schengen-state passports) never require a visa
    for p_cc in passports:
        effective_held.add(p_cc)
        if p_cc in schengen_set:
            effective_held.add("SCHENGEN")
            effective_held |= schengen_set
    # US passport OR US visa covers Puerto Rico (PR)
    if "US" in effective_held:
        effective_held.add("PR")
    if "SCHENGEN" in effective_held:
        effective_held |= schengen_set
    unsupported_countries = set(coerce_code_list(config.get("excluded_transit_countries"))) | set(
        coerce_code_list(user_visas.get("unsupported"))
    )
    # Explicit held visas & home passports (including SCHENGEN expansion) override unsupported flags
    unsupported_countries -= effective_held

    visa_warnings: list[str] = []
    explicit_visa_alt_tag = str(itinerary.get("visa_alt_tag") or "").strip()

    hit_by_cc: dict[str, list[str]] = {}
    hit_transits: list[str] = []
    schengen_unsupported = "SCHENGEN" in unsupported_countries and "SCHENGEN" not in effective_held
    if unsupported_countries:
        for leg in legs:
            for seg in leg.get("segments") or []:
                for field_name in ("dep_iata", "arr_iata"):
                    iata = str(seg.get(field_name) or "").strip().upper()
                    if not iata:
                        continue
                    cc = normalize_country_code(seg.get(f"{field_name[:3]}_country")) or _ap_cc(iata)
                    if not cc:
                        continue
                    if cc in unsupported_countries:
                        hit_by_cc.setdefault(cc, [])
                        _append_unique(hit_by_cc[cc], iata)
                        _append_unique(hit_transits, f"{cc}:{iata}")
                    elif schengen_unsupported and cc in schengen_set and cc not in effective_held:
                        hit_by_cc.setdefault("SCHENGEN", [])
                        _append_unique(hit_by_cc["SCHENGEN"], iata)
                        _append_unique(hit_transits, f"SCHENGEN:{iata}")

    for cc, iatas in hit_by_cc.items():
        _append_unique(visa_warnings, f"⚠需{_cc_label(cc)}签({'/'.join(iatas)})")

    excluded_airports = {
        normalize_airport_alias(a)
        for a in (config.get("excluded_transit_airports") or [])
        if str(a).strip()
    }
    hit_airports: list[str] = []
    if excluded_airports:
        for leg in legs:
            for seg in leg.get("segments") or []:
                for field_name in ("dep_iata", "arr_iata"):
                    iata = normalize_airport_alias(seg.get(field_name))
                    if iata and iata in excluded_airports:
                        _append_unique(hit_airports, iata)
    if hit_airports:
        _append_unique(visa_warnings, f"⚠排除机场({'/'.join(hit_airports)})")

    if visa_policy in ("HARD_FILTER", "EXCLUDE_ONLY"):
        if hit_transits:
            reasons.append(f"EXCLUDED_TRANSIT_COUNTRY:{','.join(hit_transits)}")
        if hit_airports:
            reasons.append(f"EXCLUDED_TRANSIT_AIRPORT:{','.join(hit_airports)}")

    # Build segment -> ticket owner map only when mapping is authoritative (never falsely split through-tickets!)
    ticket_seg_map, seg_map_authoritative = assign_segments_to_tickets(legs, tickets, return_authoritative=True)
    seg_owner: dict[int, int] = {}
    if seg_map_authoritative:
        for t_idx, s_list in enumerate(ticket_seg_map):
            for si in s_list:
                seg_owner[si] = t_idx
    recheck_junctions = _resolve_itinerary_baggage_recheck_junctions(legs, tickets, seg_owner)

    # Layer B: Global 199-country automated transit/self-transfer/cross-airport visa checkpoints
    flat_offset = 0
    for l_idx_v, leg in enumerate(legs):
        segs = leg.get("segments") or []
        if not segs:
            continue
        leg_orig_iata = str(segs[0].get("dep_iata") or "").strip().upper()
        leg_dest_iata = str(segs[-1].get("arr_iata") or "").strip().upper()
        leg_orig_cc = normalize_country_code(segs[0].get("dep_country")) or _ap_cc(leg_orig_iata)
        leg_dest_cc = normalize_country_code(segs[-1].get("arr_country")) or _ap_cc(leg_dest_iata)
        leg_endpoint_in_schengen = (leg_orig_cc in schengen_set) or (leg_dest_cc in schengen_set)
        # Count distinct Schengen intermediate stops on this leg (to detect double-Schengen transit on non-Schengen trips)
        leg_schengen_stops: list[str] = []
        for s_mid in range(len(segs) - 1):
            mid_a = str(segs[s_mid].get("arr_iata") or "").strip().upper()
            mid_cc = normalize_country_code(segs[s_mid].get("arr_country")) or _ap_cc(mid_a)
            if mid_cc in schengen_set and mid_a:
                _append_unique(leg_schengen_stops, mid_a)

        domestic_hop_exits: set[tuple[str, str]] = set()
        for s_idx in range(len(segs) - 1):
            s1, s2 = segs[s_idx], segs[s_idx + 1]
            a1 = str(s1.get("arr_iata") or "").strip().upper()
            d2 = str(s2.get("dep_iata") or "").strip().upper()
            if not a1 or not d2:
                continue
            cc1 = normalize_country_code(s1.get("arr_country")) or _ap_cc(a1)
            cc2 = normalize_country_code(s2.get("dep_country")) or _ap_cc(d2)
            s1_dep_iata = str(s1.get("dep_iata") or "").strip().upper()
            s1_dep_cc = normalize_country_code(s1.get("dep_country")) or _ap_cc(s1_dep_iata)
            s2_arr_iata = str(s2.get("arr_iata") or "").strip().upper()
            s2_arr_cc = normalize_country_code(s2.get("arr_country")) or _ap_cc(s2_arr_iata)
            is_cross = a1 != d2
            is_cross_border = bool(is_cross and cc2 and cc1 and cc2 != cc1)
            owner1 = seg_owner.get(flat_offset + s_idx)
            owner2 = seg_owner.get(flat_offset + s_idx + 1)
            is_diff_ticket = (owner1 is not None and owner2 is not None and owner1 != owner2)
            is_self = bool(s2.get("self_transfer") or s1.get("self_transfer_after") or is_diff_ticket)
            is_bag_recheck = (l_idx_v, s_idx) in recheck_junctions
            # True iff every segment up through s_idx stayed strictly inside cc1 (domestic feeder inside origin country)
            # or strictly inside Schengen (intra-Schengen feeder on a Schengen-origin leg) -> no new immigration entry at a1!
            stayed_in_origin_cc1 = bool(cc1) and all(
                (normalize_country_code(sp.get("dep_country")) or _ap_cc(str(sp.get("dep_iata") or "").strip().upper())) == cc1
                and (normalize_country_code(sp.get("arr_country")) or _ap_cc(str(sp.get("arr_iata") or "").strip().upper())) == cc1
                for sp in segs[: s_idx + 1]
            )
            # Port-limited visa-free exit (e.g. CJU->ICN->PVG, PQC->HAN->PVG, MNL->CRK->PVG):
            # a port-limited airport waiver does NOT allow entering a non-exempt mainland hub without a visa!
            if (
                stayed_in_origin_cc1
                and has_cn_passport
                and is_visa_free_for_airport(leg_orig_cc, leg_orig_iata)
                and not is_visa_free_for_airport(cc1, a1)
            ):
                stayed_in_origin_cc1 = False
            stayed_in_origin_schengen = bool(cc1 in schengen_set) and all(
                (normalize_country_code(sp.get("dep_country")) or _ap_cc(str(sp.get("dep_iata") or "").strip().upper())) in schengen_set
                and (normalize_country_code(sp.get("arr_country")) or _ap_cc(str(sp.get("arr_iata") or "").strip().upper())) in schengen_set
                for sp in segs[: s_idx + 1]
            )
            is_domestic_origin_feeder = stayed_in_origin_cc1 or stayed_in_origin_schengen

            if not cc1:
                _append_unique(visa_warnings, f"⚠未知机场国籍核签({a1})")
            elif not is_cn_only_passport:
                # Non-CN or dual passport: consult compact multi-passport global visa/ETA matrix (40+ passports, default-closed!)
                pol1 = country_visa_policy(cc1)
                is_sch1 = bool(pol1.get("schengen"))
                mp_status1, mp_detail1 = multi_passport_country_status(passports, cc1, a1)
                already_cov1 = (
                    (cc1 in effective_held)
                    or (cc1 in hit_by_cc)
                    or (schengen_unsupported and is_sch1)
                    or (mp_status1 == "VISA_FREE")
                    or (has_cn_passport and (str(pol1.get("entry") or "").upper() in ("DOMESTIC", "HK_MO_TRANSIT_7D") or is_visa_free_for_airport(cc1, a1)))
                )
                if not already_cov1 and not is_domestic_origin_feeder:
                    is_foreign_domestic_hop = bool(s2_arr_cc and s2_arr_cc == cc1 and d2 != s2_arr_iata)
                    if has_cn_passport:
                        leg_endpoint_needs_same_cc = (
                            (leg_orig_cc == cc1 and not is_visa_free_for_airport(leg_orig_cc, leg_orig_iata))
                            or (leg_dest_cc == cc1 and not is_visa_free_for_airport(leg_dest_cc, leg_dest_iata))
                        )
                    else:
                        leg_endpoint_needs_same_cc = cc1 in (leg_orig_cc, leg_dest_cc)
                    if is_cross_border:
                        # Handled once by the unified cross-border block below (prevents duplicate warnings for the same hop)
                        pass
                    elif is_cross:
                        if mp_status1 == "ETA":
                            _append_unique(visa_warnings, f"⚠跨机场换场需电子授权({mp_detail1}·{a1}→{d2})")
                        elif mp_status1 in ("VISA_REQUIRED", "EVISA"):
                            _append_unique(visa_warnings, f"⚠跨机场需{_cc_label(cc1)}{'电子签' if mp_status1 == 'EVISA' else '签'}({a1}→{d2})")
                        else:
                            _append_unique(visa_warnings, f"⚠跨机场换场核签({passport_lbl}·{a1}→{d2})")
                    elif is_self:
                        if mp_status1 == "ETA":
                            _append_unique(visa_warnings, f"⚠自转入境需电子授权({mp_detail1}·{a1})")
                        elif mp_status1 in ("VISA_REQUIRED", "EVISA"):
                            _append_unique(visa_warnings, f"⚠自转入境需{_cc_label(cc1)}{'电子签' if mp_status1 == 'EVISA' else '签'}({a1})")
                        else:
                            _append_unique(visa_warnings, f"⚠自转入境核签({passport_lbl}·{a1})")
                    elif is_sch1 and not leg_endpoint_in_schengen and len(leg_schengen_stops) >= 2:
                        if mp_status1 == "ETA":
                            _append_unique(visa_warnings, f"⚠双申根中转需电子授权({mp_detail1}·{'→'.join(leg_schengen_stops)})")
                        else:
                            _append_unique(visa_warnings, f"⚠双申根中转核签({passport_lbl}·{'→'.join(leg_schengen_stops)})")
                    elif leg_endpoint_needs_same_cc or (is_sch1 and leg_endpoint_in_schengen):
                        pass
                    elif (cc1, a1) in domestic_hop_exits and s1_dep_cc == cc1:
                        pass
                    elif is_foreign_domestic_hop:
                        if mp_status1 == "ETA":
                            _append_unique(visa_warnings, f"⚠境内中转需电子授权({mp_detail1}·{a1}→{s2_arr_iata})")
                        elif mp_status1 in ("VISA_REQUIRED", "EVISA"):
                            _append_unique(visa_warnings, f"⚠境内中转入境需{_cc_label(cc1)}{'电子签' if mp_status1 == 'EVISA' else '签'}({a1}→{s2_arr_iata})")
                        else:
                            _append_unique(visa_warnings, f"⚠境内中转入境核签({passport_lbl}·{a1}→{s2_arr_iata})")
                        domestic_hop_exits.add((cc1, s2_arr_iata))
                    else:
                        is_intl_airside = bool(s1_dep_cc and s1_dep_cc != cc1 and s2_arr_cc and s2_arr_cc != cc1)
                        if is_intl_airside and multi_passport_airside_ok(passports, cc1):
                            pass
                        elif mp_status1 == "ETA":
                            _append_unique(visa_warnings, f"⚠过境需电子授权({mp_detail1}·{a1})")
                        elif mp_status1 == "VISA_REQUIRED":
                            _append_unique(visa_warnings, f"⚠过境需{_cc_label(cc1)}签({a1})")
                        elif mp_status1 == "EVISA":
                            _append_unique(visa_warnings, f"⚠过境核实({_cc_label(cc1)}·{a1}，出关/重挂需电子签)")
                        else:
                            _append_unique(visa_warnings, f"⚠过境按{passport_lbl}核签({_cc_label(cc1)}·{a1})")
                    if is_bag_recheck and not is_self and not is_cross:
                        _append_unique(visa_warnings, f"⚠中转行李非直挂·若托运需核实过境/入境签({a1})")
            else:
                pol1 = country_visa_policy(cc1)
                entry1 = str(pol1.get("entry") or "VISA_REQUIRED").upper()
                airside1 = str(pol1.get("airside") or "CHECK").upper()
                is_sch1 = bool(pol1.get("schengen"))
                already_cov1 = (
                    (cc1 in effective_held)
                    or (cc1 in hit_by_cc)
                    or (schengen_unsupported and is_sch1)
                )
                is_vf1 = is_visa_free_for_airport(cc1, a1)

                if (a1 in _TAIWAN_AIRPORTS or cc1 == "TW") and not already_cov1 and not is_domestic_origin_feeder:
                    if is_cross or is_self:
                        _append_unique(visa_warnings, f"⚠自转/换场需入台证({a1})")
                    else:
                        _append_unique(visa_warnings, f"⚠核实经台转机规定({a1})")
                        if is_bag_recheck:
                            _append_unique(visa_warnings, f"⚠中转行李非直挂·若托运需核实过境/入境签({a1})")
                elif entry1 in ("DOMESTIC", "HK_MO_TRANSIT_7D") or is_vf1 or already_cov1 or is_domestic_origin_feeder:
                    pass
                elif is_cross:
                    if cc1 == "GB":
                        if a1 in _LONDON_AIRPORTS and d2 in _LONDON_AIRPORTS:
                            _append_unique(visa_warnings, f"⚠伦敦跨机场需英签({a1}→{d2})")
                        else:
                            _append_unique(visa_warnings, f"⚠跨机场需英签({a1}→{d2})")
                    elif is_sch1:
                        _append_unique(visa_warnings, f"⚠跨机场入境需申根签({a1}→{d2})")
                    else:
                        _append_unique(visa_warnings, f"⚠跨机场需{_cc_label(cc1)}{_visa_word_compact(entry1)}({a1}→{d2})")
                elif is_self:
                    if cc1 == "GB":
                        _append_unique(visa_warnings, f"⚠自转入境需英签({a1})")
                    elif cc1 == "VN":
                        _append_unique(visa_warnings, f"⚠自转入境需越签({a1})")
                    elif cc1 == "KG":
                        _append_unique(visa_warnings, f"⚠自转入境需吉尔吉斯斯坦签({a1})")
                    elif is_sch1:
                        _append_unique(visa_warnings, f"⚠自转入境核申根签({a1})")
                    else:
                        _append_unique(visa_warnings, f"⚠自转入境需{_cc_label(cc1)}{_visa_word_compact(entry1)}({a1})")
                else:
                    # Same-airport through-ticket transit through a non-visa-free country
                    is_foreign_domestic_hop = bool(s2_arr_cc and s2_arr_cc == cc1 and d2 != s2_arr_iata)
                    # Suppress extra transit warning when this leg's own origin/destination is ALREADY a visa-required airport of cc1
                    # (e.g., PVG->HND->KIX where KIX already needs JP visa; NOT suppressed for PVG->ICN->CJU where CJU is visa-free!)
                    leg_endpoint_needs_same_cc = (
                        (leg_orig_cc == cc1 and not is_visa_free_for_airport(leg_orig_cc, leg_orig_iata))
                        or (leg_dest_cc == cc1 and not is_visa_free_for_airport(leg_dest_cc, leg_dest_iata))
                    )
                    if is_sch1:
                        if leg_endpoint_in_schengen:
                            # Intra-Schengen entry/exit hop for a Schengen-bound/departing leg (no extra transit visa)
                            pass
                        elif len(leg_schengen_stops) >= 2:
                            _append_unique(visa_warnings, f"⚠双申根中转需申根签({'→'.join(leg_schengen_stops)})")
                        else:
                            _append_unique(visa_warnings, f"⚠过境核实({_cc_label(cc1)}·{a1}，出关/重挂需申根签)")
                    elif leg_endpoint_needs_same_cc:
                        # Domestic entry/exit hop inside the leg's own destination/origin country (covered by destination entry visa)
                        pass
                    elif (cc1, a1) in domestic_hop_exits and s1_dep_cc == cc1:
                        # Exit leg of a foreign domestic hop already flagged at entry (e.g., KIX after HND→KIX)
                        pass
                    elif is_foreign_domestic_hop:
                        # A domestic flight inside a third-country non-visa-free country ALWAYS requires clearing immigration!
                        lbl_dom = "英签" if cc1 == "GB" else f"{_cc_label(cc1)}{_visa_word_compact(entry1)}"
                        _append_unique(visa_warnings, f"⚠境内中转入境需{lbl_dom}({a1}→{s2_arr_iata})")
                        domestic_hop_exits.add((cc1, s2_arr_iata))
                    elif cc1 == "GB":
                        _append_unique(visa_warnings, f"⚠核实英签过境豁免({a1})")
                    elif a1 == "ALG":
                        _append_unique(visa_warnings, "⚠核实阿尔及尔过境规定(ALG)")
                    elif cc1 == "AU":
                        _append_unique(visa_warnings, f"⚠过境需澳大利亚签({a1})")
                    elif airside1 == "REQUIRED":
                        _append_unique(visa_warnings, f"⚠过境需{_cc_label(cc1)}签({a1})")
                    elif airside1 == "CHECK":
                        _append_unique(visa_warnings, f"⚠核实{_cc_label(cc1)}过境规定({a1})")
                    else:
                        _append_unique(
                            visa_warnings,
                            f"⚠过境核实({_cc_label(cc1)}·{a1}，出关/重挂需{_visa_word_compact(entry1)})",
                        )
                    if is_bag_recheck and not is_self and not is_cross:
                        _append_unique(visa_warnings, f"⚠中转行李非直挂·若托运需核实过境/入境签({a1})")

            # Cross-border airport change: also verify d2's country if distinct from cc1
            if is_cross and d2 != a1:
                if not cc2:
                    _append_unique(visa_warnings, f"⚠未知机场国籍核签({d2})")
                elif cc2 != cc1:
                    pol2 = country_visa_policy(cc2)
                    entry2 = str(pol2.get("entry") or "VISA_REQUIRED").upper()
                    is_sch2 = bool(pol2.get("schengen"))
                    already_cov2 = (
                        (cc2 in effective_held)
                        or (cc2 in hit_by_cc)
                        or (schengen_unsupported and is_sch2)
                    )
                    if not is_cn_only_passport:
                        need_c1 = False
                        if cc1 and not is_domestic_origin_feeder:
                            pol1_cb = country_visa_policy(cc1)
                            is_sch1_cb = bool(pol1_cb.get("schengen"))
                            mp1_cb, _ = multi_passport_country_status(passports, cc1, a1)
                            cov1_cb = (
                                (cc1 in effective_held)
                                or (cc1 in hit_by_cc)
                                or (schengen_unsupported and is_sch1_cb)
                                or (mp1_cb == "VISA_FREE")
                                or (has_cn_passport and (str(pol1_cb.get("entry") or "").upper() in ("DOMESTIC", "HK_MO_TRANSIT_7D") or is_visa_free_for_airport(cc1, a1)))
                            )
                            need_c1 = not cov1_cb
                        mp2_cb, _ = multi_passport_country_status(passports, cc2, d2)
                        need_c2 = (not already_cov2) and (mp2_cb != "VISA_FREE") and not (
                            has_cn_passport and (entry2 in ("DOMESTIC", "HK_MO_TRANSIT_7D") or is_visa_free_for_airport(cc2, d2))
                        )
                        if need_c1 or need_c2:
                            _append_unique(visa_warnings, f"⚠跨国换场核签({passport_lbl}·{_cc_label(cc1)}{a1}→{_cc_label(cc2)}{d2})")
                    elif entry2 not in ("DOMESTIC", "HK_MO_TRANSIT_7D") and not is_visa_free_for_airport(cc2, d2) and not already_cov2:
                        lbl2 = "申根签" if is_sch2 else f"{_cc_label(cc2)}{_visa_word_compact(entry2)}"
                        _append_unique(visa_warnings, f"⚠跨国换场需{lbl2}({a1}→{d2})")
        flat_offset += len(segs)

    # Layer C: Global destination & turnaround endpoint entry visa detection
    dest_candidates: list[tuple[str, str]] = []
    home_origin_cc = ""
    if legs and (legs[0].get("segments") or []):
        h_iata = str(legs[0]["segments"][0].get("dep_iata") or "").strip().upper()
        home_origin_cc = normalize_country_code(legs[0]["segments"][0].get("dep_country")) or _ap_cc(h_iata)
        s_end0 = legs[0]["segments"][-1]
        d0_iata = str(s_end0.get("arr_iata") or "").strip().upper()
        d0_cc = normalize_country_code(s_end0.get("arr_country")) or _ap_cc(d0_iata)
        if d0_iata:
            dest_candidates.append((d0_iata, d0_cc))
    if len(legs) >= 2:
        for l_idx in range(1, len(legs)):
            l_segs = legs[l_idx].get("segments") or []
            if not l_segs:
                continue
            s_start = l_segs[0]
            dep_i = str(s_start.get("dep_iata") or "").strip().upper()
            dep_c = normalize_country_code(s_start.get("dep_country")) or _ap_cc(dep_i)
            if dep_i:
                dest_candidates.append((dep_i, dep_c))
            # Intermediate multi-city leg destinations (or final leg ending in a different foreign country than origin)
            s_end = l_segs[-1]
            arr_i = str(s_end.get("arr_iata") or "").strip().upper()
            arr_c = normalize_country_code(s_end.get("arr_country")) or _ap_cc(arr_i)
            if arr_i and (l_idx < len(legs) - 1 or (arr_c and arr_c != home_origin_cc)):
                dest_candidates.append((arr_i, arr_c))

    dest_regimes: dict[str, list[str]] = {}
    for d_iata, d_cc in dest_candidates:
        if not d_cc:
            _append_unique(visa_warnings, f"⚠未知目的地国籍核签({d_iata})")
            continue
        pol_d = country_visa_policy(d_cc)
        entry_d = str(pol_d.get("entry") or "VISA_REQUIRED").upper()
        is_sch_d = bool(pol_d.get("schengen"))
        if d_cc in effective_held or d_cc in hit_by_cc or (schengen_unsupported and is_sch_d):
            continue
        if is_cn_only_passport:
            if entry_d == "DOMESTIC":
                continue
            if is_visa_free_for_airport(d_cc, d_iata):
                continue
        else:
            mp_d_st, _ = multi_passport_country_status(passports, d_cc, d_iata)
            if mp_d_st == "VISA_FREE":
                continue
            if has_cn_passport and (entry_d == "DOMESTIC" or is_visa_free_for_airport(d_cc, d_iata)):
                continue
        regime = "SCHENGEN" if is_sch_d else d_cc
        dest_regimes.setdefault(regime, [])
        _append_unique(dest_regimes[regime], d_iata)

    cfg_dest0 = str((config_legs[0] if config_legs else {}).get("destination") or "").strip().upper()
    route_lbl_u = str(config.get("route_label") or "").upper()
    is_broad_europe = (
        cfg_dest0 in ("EU", "EUR", "EUROPE")
        or any(k in cfg_dest0 or k in route_lbl_u for k in ("EUROPE", "欧洲", "全欧"))
    )
    multi_regime = len(dest_regimes) >= 2
    destination_visa_notes: list[str] = []
    for regime, r_iatas in dest_regimes.items():
        r_pol = country_visa_policy(regime)
        r_entry = str(r_pol.get("entry") or "VISA_REQUIRED").upper()
        iata_str = "/".join(r_iatas)
        if not is_cn_only_passport:
            sample_cc = next((dc for di, dc in dest_candidates if di in r_iatas and dc), regime)
            mp_r_st, mp_r_det = multi_passport_country_status(passports, sample_cc, r_iatas[0] if r_iatas else "")
            if mp_r_st == "ETA":
                note_txt = f"目的地电子授权({mp_r_det}·{iata_str})"
            elif mp_r_st == "EVISA":
                note_txt = f"目的地需{_cc_label(regime)}电子签({iata_str})"
            elif mp_r_st == "VISA_REQUIRED":
                note_txt = f"目的地需{_cc_label(regime)}签证({iata_str})"
            else:
                note_txt = f"目的地按{passport_lbl}核签({_cc_label(regime)}·{iata_str})"
            _append_unique(destination_visa_notes, note_txt)
            _append_unique(visa_warnings, note_txt)
            continue
        dest_v_txt = _visa_word_dest(r_entry, regime)
        if regime == "GB" and (multi_regime or is_broad_europe):
            _append_unique(visa_warnings, f"⚠需英国签证({iata_str}入境)")
        elif is_broad_europe and regime in _NON_SCHENGEN_EUROPE_VISA_COUNTRIES:
            _append_unique(visa_warnings, f"⚠需{dest_v_txt}({iata_str}入境)")
        elif multi_regime and regime != "SCHENGEN":
            _append_unique(visa_warnings, f"⚠多签区需{dest_v_txt}({iata_str}入境)")
        else:
            note_txt = f"目的地需{dest_v_txt}({iata_str})"
            _append_unique(destination_visa_notes, note_txt)
            _append_unique(visa_warnings, note_txt)

    explicit_visa_note = str(itinerary.get("visa_note") or "").strip()
    if explicit_visa_note:
        for raw_part in explicit_visa_note.split(" ; "):
            part = raw_part.strip()
            if not part:
                continue
            m_codes = _extract_paren_iatas(part)
            if "⚠" in part:
                replaced = False
                for idx_w, existing_w in enumerate(list(visa_warnings)):
                    if existing_w == part:
                        replaced = True
                        break
                    e_codes = _extract_paren_iatas(existing_w)
                    if existing_w.startswith("⚠") and m_codes and e_codes and e_codes == m_codes:
                        if len(part) >= len(existing_w):
                            visa_warnings[idx_w] = part
                        replaced = True
                        break
                    if existing_w.startswith("⚠") and m_codes and e_codes and e_codes < m_codes and ("入境" in part or "入境" in existing_w):
                        if len(part) >= len(existing_w):
                            visa_warnings[idx_w] = part
                        replaced = True
                        break
                # Remove redundant auto non-⚠ destination note already explicitly covered inside part (e.g. '⚠需英国签证(LHR入境)+申根签(BCN)')
                if m_codes:
                    visa_warnings = [
                        w for w in visa_warnings
                        if w.startswith("⚠") or not (_extract_paren_iatas(w) and _extract_paren_iatas(w) <= m_codes)
                    ]
                    destination_visa_notes = [
                        w for w in destination_visa_notes
                        if not (_extract_paren_iatas(w) and _extract_paren_iatas(w) <= m_codes)
                    ]
                if not replaced:
                    _append_unique(visa_warnings, part)
            else:
                _append_unique(visa_warnings, part)

    if visa_policy == "HARD_FILTER":
        visa_status = str(itinerary.get("visa_status") or "UNKNOWN").upper()
        if visa_status == "VISA_REQUIRED":
            if not hit_transits:
                reasons.append("VISA_HARD_FILTER_EXCLUDED")
        elif visa_status != "OK" and not hit_transits:
            reasons.append("VISA_UNVERIFIED_RESERVE")
    else:
        if str(itinerary.get("visa_status") or "").upper() == "VISA_REQUIRED" and not any("⚠" in w for w in visa_warnings):
            _append_unique(visa_warnings, "⚠需核实过境/入境签证")

    transit_visa_warnings = [w for w in visa_warnings if "⚠" in w]
    visa_note = " ; ".join(visa_warnings)

    # 2b. Automated MCT / self-transfer / cross-airport buffer validation (Section 06)
    min_through_m = int((config.get("transfer_rules") or {}).get("min_through_minutes", 45))
    min_self_m = int((config.get("transfer_rules") or {}).get("min_self_transfer_minutes", 120))
    min_cross_m = int((config.get("transfer_rules") or {}).get("min_cross_airport_minutes", 180))
    flat_offset = 0
    prev_arr_utc_mct: Any = None
    for l_idx, leg in enumerate(legs):
        segs = leg.get("segments") or []
        leg_utcs_mct, prev_arr_utc_mct = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc_mct)
        for s_idx in range(len(segs) - 1):
            s1, s2 = segs[s_idx], segs[s_idx + 1]
            a1 = str(s1.get("arr_iata") or "").strip().upper()
            d2 = str(s2.get("dep_iata") or "").strip().upper()
            u1 = leg_utcs_mct[s_idx]
            u2 = leg_utcs_mct[s_idx + 1]
            if u1 is None or u2 is None:
                continue
            arr_u1 = u1[1]
            dep_u2 = u2[0]
            gap_sec = (dep_u2 - arr_u1).total_seconds()
            if gap_sec <= 0:
                continue  # Already caught by UTC_ORDER_VIOLATION in validate_itinerary_windows
            gap_m = int(gap_sec // 60)
            is_cross = a1 != d2
            owner1 = seg_owner.get(flat_offset + s_idx)
            owner2 = seg_owner.get(flat_offset + s_idx + 1)
            is_diff_ticket = (owner1 is not None and owner2 is not None and owner1 != owner2)
            is_self = bool(s2.get("self_transfer") or s1.get("self_transfer_after") or is_diff_ticket)
            is_bag_recheck = (l_idx, s_idx) in recheck_junctions
            bag_req_mct = str(config.get("baggage") or "NONE").upper() not in (
                "UNKNOWN",
                "NONE",
                "PERSONAL_ONLY",
                "CARRY_ON_ONLY",
                "BACKPACK_ONLY",
            )
            if is_cross and gap_m < min_cross_m:
                reasons.append(f"TRANSFER_IMPOSSIBLE_CROSS_AIRPORT_LEG{l_idx}:{a1}->{d2}:{gap_m}m")
            elif is_self and gap_m < min_self_m:
                reasons.append(f"TRANSFER_IMPOSSIBLE_SELF_LEG{l_idx}:{a1}:{gap_m}m")
            elif is_bag_recheck and not is_cross and not is_self and bag_req_mct and gap_m < min_self_m:
                reasons.append(f"TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG{l_idx}:{a1}:{gap_m}m")
            elif not is_cross and not is_self and gap_m < min_through_m:
                reasons.append(f"TRANSFER_IMPOSSIBLE_MCT_LEG{l_idx}:{a1}:{gap_m}m")
            elif is_cross and gap_m < min_cross_m + 60:
                notes.append(f"TIGHT_CROSS_AIRPORT:{a1}->{d2}:{gap_m}m")
            elif is_self and gap_m < min_self_m + 60:
                notes.append(f"TIGHT_SELF_TRANSFER:{a1}:{gap_m}m")
            elif is_bag_recheck and not is_cross and not is_self and gap_m < min_self_m:
                notes.append(f"TIGHT_BAGGAGE_RECHECK:{a1}:{gap_m}m")
            elif not is_cross and not is_self and min_through_m <= gap_m < max(60, min_through_m + 15):
                notes.append(f"TIGHT_THROUGH_MCT:{a1}:{gap_m}m")
        flat_offset += len(segs)

    # 3. Ticket completeness, FX, baggage, and weakest-ticket verification tier
    if not tickets:
        reasons.append("NO_TICKETS")

    ticket_total_cny = Decimal("0")
    price_and_fx_complete = bool(tickets)
    weakest_tier_score = 3
    has_ota = False
    has_direct = False
    all_direct_airline = bool(tickets)
    baggage_required = str(config.get("baggage") or "NONE").upper() not in (
        "UNKNOWN",
        "NONE",
        "PERSONAL_ONLY",
        "CARRY_ON_ONLY",
        "BACKPACK_ONLY",
    )

    workspace_dir_raw = str(config.get("workspace_dir") or "").strip()
    workspace_root = Path(workspace_dir_raw) if workspace_dir_raw else None

    evaluated_tickets: list[dict[str, Any]] = []
    for t_idx, t in enumerate(tickets):
        tier_raw = str(t.get("verification_tier") or "INDICATIVE").upper()
        tier_score = TIER_ORDER.get(tier_raw, 0)
        evidence_path = str(t.get("evidence_path") or "").strip()

        if tier_raw == "BOOKING_CHECKED" and require_booking_evidence:
            ev_valid = False
            if evidence_path:
                ev_p = Path(evidence_path)
                if not ev_p.is_absolute() and workspace_root is not None:
                    ev_p = workspace_root / ev_p
                try:
                    ev_valid = ev_p.is_file() and ev_p.stat().st_size > 0
                    if not ev_valid and not ev_p.exists() and ev_p.suffix.lower() in _EVIDENCE_IMAGE_EXTS:
                        for alt_ext in _EVIDENCE_IMAGE_EXTS:
                            if alt_ext == ev_p.suffix.lower():
                                continue
                            alt_p = ev_p.with_suffix(alt_ext)
                            if alt_p.is_file() and alt_p.stat().st_size > 0:
                                ev_valid = True
                                break
                except OSError:
                    ev_valid = False
            if not ev_valid:
                tier_raw = "REFRESHED"
                tier_score = TIER_ORDER["REFRESHED"]
                notes.append(f"TICKET_{t_idx + 1}_DOWNGRADED_MISSING_EVIDENCE")

        weakest_tier_score = min(weakest_tier_score, tier_score)
        if tier_score == 0:
            reasons.append(f"INDICATIVE_OR_UNVERIFIED_TICKET_{t_idx + 1}")

        seller_type = _normalize_seller_type(t.get("seller_type"))
        if seller_type == "DIRECT_AIRLINE":
            has_direct = True
        else:
            has_ota = True
            all_direct_airline = False

        orig_price = t.get("price_orig")
        ccy = str(t.get("currency") or "").strip().upper()
        if orig_price is None or not ccy:
            reasons.append(f"INCOMPLETE_TICKET_PRICE_{t_idx + 1}")
            price_and_fx_complete = False
            evaluated_tickets.append({**t, "seller_type": seller_type, "effective_tier": tier_raw, "total_cny": None})
            continue

        orig_dec = _safe_decimal(orig_price)
        if orig_dec is None or orig_dec <= 0:
            reasons.append(f"INVALID_TICKET_PRICE_{t_idx + 1}")
            price_and_fx_complete = False
            evaluated_tickets.append({**t, "seller_type": seller_type, "effective_tier": tier_raw, "total_cny": None})
            continue

        # Baggage & mandatory fees
        mandatory_fee_dec = _safe_decimal(t.get("mandatory_fee_orig") if t.get("mandatory_fee_orig") is not None else 0)
        if mandatory_fee_dec is None or mandatory_fee_dec < 0:
            reasons.append(f"INVALID_MANDATORY_FEE_{t_idx + 1}")
            price_and_fx_complete = False
            evaluated_tickets.append({**t, "seller_type": seller_type, "effective_tier": tier_raw, "total_cny": None})
            continue

        baggage_fee_orig = t.get("requested_baggage_fee_orig")
        baggage_included = t.get("requested_baggage_included")

        if baggage_required and baggage_included is not True:
            if baggage_fee_orig is None:
                reasons.append(f"UNKNOWN_REQUIRED_BAGGAGE_FEE_{t_idx + 1}")
                bag_add = Decimal("0")
            else:
                bag_dec = _safe_decimal(baggage_fee_orig)
                if bag_dec is None or bag_dec < 0:
                    reasons.append(f"INVALID_BAGGAGE_FEE_{t_idx + 1}")
                    price_and_fx_complete = False
                    evaluated_tickets.append({**t, "seller_type": seller_type, "effective_tier": tier_raw, "total_cny": None})
                    continue
                bag_add = bag_dec
        else:
            # Never double-charge baggage fee when baggage isn't required or is already included
            bag_add = Decimal("0")

        t_orig_sum = orig_dec + mandatory_fee_dec + bag_add
        t_cny = convert_to_cny(t_orig_sum, ccy, fx_snapshot)
        if t_cny is None:
            reasons.append(f"MISSING_RELIABLE_FX_{ccy}")
            price_and_fx_complete = False
            evaluated_tickets.append({**t, "seller_type": seller_type, "effective_tier": tier_raw, "total_cny": None})
            continue

        ticket_total_cny += t_cny
        evaluated_tickets.append(
            {
                **t,
                "seller_type": seller_type,
                "effective_tier": tier_raw,
                "orig_sum": str(t_orig_sum),
                "total_cny": str(t_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "total_cny_exact": str(t_cny),
            }
        )

    effective_tier = TIER_BY_SCORE[weakest_tier_score] if tickets else "NOT_VERIFIED"
    if effective_tier == "BOOKING_CHECKED":
        booking_subtype = "DIRECT_AIRLINE" if all_direct_airline else ("MIXED" if has_direct and has_ota else "OTA_CHECKED")
    else:
        if all_direct_airline:
            booking_subtype = "DIRECT_AIRLINE"
        elif has_direct and has_ota:
            booking_subtype = "MIXED"
        elif has_ota:
            booking_subtype = "OTA"
        else:
            booking_subtype = "UNKNOWN"

    # 4. Executable total (never fills unknown required extras with 0, never guesses currency)
    extra_known_cny = Decimal("0")
    unknown_extras: list[str] = []
    for extra in itinerary.get("required_extras") or []:
        label = str(extra.get("label") or "UNKNOWN_EXTRA")
        if extra.get("amount_orig") is None:
            unknown_extras.append(label)
            continue
        e_dec = _safe_decimal(extra.get("amount_orig"))
        if e_dec is None or e_dec < 0:
            unknown_extras.append(f"{label}(INVALID_AMOUNT)")
            continue
        e_ccy = str(extra.get("currency") or "").strip().upper()
        if not e_ccy:
            unknown_extras.append(f"{label}(MISSING_CURRENCY)")
            continue
        e_cny = convert_to_cny(e_dec, e_ccy, fx_snapshot)
        if e_cny is None:
            unknown_extras.append(f"{label}(MISSING_FX_{e_ccy})")
        else:
            extra_known_cny += e_cny

    executable_complete = (len(reasons) == 0) and (len(unknown_extras) == 0)
    executable_total_cny = ticket_total_cny + extra_known_cny if price_and_fx_complete else None

    # Classify as visa/exclusion alternative if ALL elimination reasons are visa/excluded-airport reasons
    is_visa_only_exclusion = (
        visa_policy in ("HARD_FILTER", "EXCLUDE_ONLY")
        and bool(reasons)
        and all(
            r.startswith(("EXCLUDED_TRANSIT_COUNTRY:", "EXCLUDED_TRANSIT_AIRPORT:", "VISA_HARD_FILTER_EXCLUDED"))
            for r in reasons
        )
    )
    excluded_by_visa_alt = is_visa_only_exclusion
    visa_alt_tag = (explicit_visa_alt_tag or "如果有签证可备选") if is_visa_only_exclusion else ""

    first_dep_iata = ""
    if legs and (legs[0].get("segments") or []):
        first_dep_iata = str(legs[0]["segments"][0].get("dep_iata") or "").strip().upper()

    fkey = itinerary_flight_set_key(itinerary)
    seller_summary_str = " + ".join(str(t.get("seller") or "UNKNOWN") for t in tickets)
    fare_class_sig = " + ".join(str(t.get("fare_class") or "STD") for t in tickets)
    bag_sig = " + ".join(str(t.get("baggage_summary") or "") for t in tickets)
    auto_id_seed = f"{fkey}||{seller_summary_str}||{fare_class_sig}||{bag_sig}"
    itinerary_id = (
        str(itinerary.get("itinerary_id") or "").strip()
        or f"it-{hashlib.sha256(auto_id_seed.encode('utf-8')).hexdigest()[:12]}"
    )
    raw_risk = itinerary.get("risk_score")
    default_risk = 2 if len(tickets) > 1 else 0
    if raw_risk is not None and not isinstance(raw_risk, bool) and str(raw_risk).strip() != "":
        try:
            risk_score = int(raw_risk)
        except (ValueError, TypeError):
            risk_score = default_risk
    else:
        risk_score = default_risk

    is_hc = is_hidden_city_itinerary(itinerary) or any(ticket_is_hidden_city(et) for et in evaluated_tickets)
    if is_hc:
        for _et in evaluated_tickets:
            _et["hidden_city"] = True
            _et["checked_bag_included"] = False
            _et["checked_baggage_included"] = False

    bag_est = estimate_checked_bag_addon(
        legs,
        evaluated_tickets,
        fx_snapshot,
        ticket_total_cny=ticket_total_cny if price_and_fx_complete else None,
        already_checked_bag=(not is_hc) and has_checked_baggage_included({"tickets": evaluated_tickets}),
    )
    if is_hc:
        bag_est = {
            "bag_fee_status": "FORBIDDEN_HIDDEN_CITY",
            "estimated_bag_addon_cny": None,
            "estimated_with_bag_cny": None,
            "bag_fee_note": "⚠甩尾弃程票严禁托运行李(仅限随身个人小包)",
            "bag_fee_note_en": "⚠ Hidden-city ticket: checked baggage strictly forbidden (personal item only)",
        }

    return {
        "itinerary_id": itinerary_id,
        "flight_set_key": fkey,
        "first_dep_iata": first_dep_iata,
        "hidden_city": is_hc,
        "seller_summary": " + ".join(str(t.get("seller") or "UNKNOWN") for t in tickets),
        "seller_type_summary": booking_subtype,
        "purchase_structure": str(itinerary.get("purchase_structure") or ("DIY" + str(len(tickets)) if len(tickets) > 1 else "SINGLE")),
        "is_optional_stopover": bool(itinerary.get("is_optional_stopover", False)),
        "playable_minutes": itinerary.get("playable_minutes"),
        "transit_minutes": compute_transit_minutes(itinerary),
        "risk_score": risk_score,
        "effective_tier": effective_tier,
        "eligible": len(reasons) == 0,
        "excluded_by_visa_alt": excluded_by_visa_alt,
        "visa_alt_tag": visa_alt_tag,
        "visa_warnings": visa_warnings,
        "transit_visa_warnings": transit_visa_warnings,
        "destination_visa_notes": destination_visa_notes,
        "visa_note": visa_note,
        "elimination_reasons": reasons,
        "notes": notes,
        "ticket_total_cny_exact": str(ticket_total_cny) if price_and_fx_complete else None,
        "ticket_total_cny": str(ticket_total_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if price_and_fx_complete else None,
        "bag_fee_status": bag_est["bag_fee_status"],
        "estimated_bag_addon_cny": bag_est["estimated_bag_addon_cny"],
        "estimated_with_bag_cny": bag_est["estimated_with_bag_cny"],
        "bag_fee_note": bag_est["bag_fee_note"],
        "bag_fee_note_en": bag_est["bag_fee_note_en"],
        "executable_known_cny_exact": str(executable_total_cny) if executable_total_cny is not None else None,
        "executable_known_cny": str(executable_total_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if executable_total_cny is not None else None,
        "executable_complete": executable_complete,
        "unknown_extras": unknown_extras,
        "tickets": evaluated_tickets,
        "legs": legs,
        "raw": itinerary,
    }


def effective_basis_cny_exact(item: dict[str, Any], price_basis: str) -> str | None:
    """Return exact Decimal string in CNY according to active price_basis (TICKET_TOTAL vs EXECUTABLE_TOTAL)."""
    if str(price_basis or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL":
        val = item.get("executable_known_cny_exact") or item.get("executable_known_cny")
        if val is not None:
            return str(val)
    return item.get("ticket_total_cny_exact")


def effective_basis_cny_display(item: dict[str, Any], price_basis: str) -> str | None:
    """Return 2-decimal display CNY string according to active price_basis."""
    if str(price_basis or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL":
        val = item.get("executable_known_cny")
        if val is not None:
            return str(val)
    return item.get("ticket_total_cny")


_TIER_TIEBREAK_RANK = {
    "BOOKING_CHECKED": 0,
    "REFRESHED": 1,
    "DISCOVERED": 2,
}


def _rank_sort_key(item: dict[str, Any], price_basis: str) -> tuple[Any, ...]:
    tier_ord = _TIER_TIEBREAK_RANK.get(str(item.get("effective_tier") or "").strip().upper(), 3)
    if price_basis == "EXECUTABLE_TOTAL":
        eff_price = Decimal(effective_basis_cny_exact(item, price_basis) or item["ticket_total_cny_exact"])
        return (
            0 if item.get("executable_complete") else 1,
            eff_price,
            item["transit_minutes"],
            item["risk_score"],
            0 if item["seller_type_summary"] == "DIRECT_AIRLINE" else 1,
            tier_ord,
        )
    return (
        Decimal(item["ticket_total_cny_exact"]),
        item["transit_minutes"],
        item["risk_score"],
        0 if item["seller_type_summary"] == "DIRECT_AIRLINE" else 1,
        tier_ord,
    )


def format_duration_hm(minutes: int | None) -> str:
    """Format integer minutes as compact human-readable duration (e.g., 3h05m)."""
    if minutes is None or minutes < 0:
        return ""
    h, m = divmod(int(minutes), 60)
    return f"{h}h{m:02d}m"


def has_pending_transit_visa(item: dict[str, Any]) -> bool:
    """Return True if itinerary carries any unresolved '⚠' transit/entry/self-transfer/multi-regime visa warning."""
    if "transit_visa_warnings" in item:
        return bool(item.get("transit_visa_warnings"))
    for w in item.get("visa_warnings") or []:
        if "⚠" in str(w):
            return True
    return "⚠" in str(item.get("visa_note") or "")


_DIRECT_AIRLINE_SELLER_TYPE_ALIASES: frozenset[str] = frozenset({
    "DIRECT_AIRLINE", "AIRLINE", "AIRLINE_DIRECT", "DIRECT", "CARRIER",
})


def _normalize_seller_type(raw: Any) -> str:
    st = str(raw or "OTA").strip().upper()
    if not st:
        return "OTA"
    if st in _DIRECT_AIRLINE_SELLER_TYPE_ALIASES:
        return "DIRECT_AIRLINE"
    return st


_CHECKED_BAG_NO_FEE_PHRASE_RE = re.compile(
    r"(?:\b(?:at\s+)?no\s+(?:extra|additional)?\s*(?:fee|charge|cost)s?\b|\bwithout\s+(?:extra|additional)?\s*(?:fee|charge)s?\b|"
    r"无额外(?:费用|收费)|免(?:额外)?收费|不另收费)",
    re.IGNORECASE,
)
_CHECKED_BAG_NEGATIVE_RE = re.compile(
    r"(不含(?:免费)?托运|无(?:免费)?托运|未含(?:免费)?托运|没有(?:免费)?托运|"
    r"托运(?:行李)?(?:需|要)?(?:另(?:购|买|付|收费|行付费)|付费|收费|自理|额外|按)|"
    r"(?:加购|另购|需加购|可加购|额外加购)\s*(?:\d+\s*[×x*]\s*)?\d*\s*(?:kg|件|pc|pcs)?\s*(?:托运|checked|hold)|"
    r"(?:托运(?:行李)?|checked(?:\s*(?:bag(?:gage)?|luggage))?|hold(?:\s*bag(?:gage)?)?)\s*[:：]?\s*(?:(?:\d+\s*[×x*]\s*)?\d+\s*(?:kg|件|pc|pcs)?\s*)?[\(（][^\)）]*(?:付费|另付费|另付|收费|另购|需付费|需另行付费|不含|不包含|paid|fee|extra|surcharge|charged|not\s+included|excluded|not\s+free|(?:€|\$|£|¥|￥|CNY|EUR|USD|GBP|HK\$|US\$)\s*\d|\d+\s*(?:元|EUR|USD|GBP|CNY))[^\)）]*[\)）]|"
    r"(?:\d+\s*[×x*]\s*)?\d+\s*kg\s*(?:托运|checked(?:\s*(?:bag(?:gage)?|luggage))?|hold(?:\s*bag(?:gage)?)?)\s*[\(（][^\)）]*(?:付费|另付费|另付|收费|另购|需付费|需另行付费|不含|不包含|paid|fee|extra|surcharge|charged|not\s+included|excluded|not\s+free|(?:€|\$|£|¥|￥|CNY|EUR|USD|GBP|HK\$|US\$)\s*\d|\d+\s*(?:元|EUR|USD|GBP|CNY))[^\)）]*[\)）]|"
    r"(?:托运(?:行李)?|checked(?:\s*(?:bag(?:gage)?|luggage))?|hold(?:\s*bag(?:gage)?)?)\b[^|;；\n]*(?:\bfor\s+a\s+fee\b|\bat\s+a\s+fee\b|\bfee\s+applies\b|\badditional\s+fee\b|\bextra\s+fee\b|\bsurcharge\b|\bpaid\b|\bnot\s+included\b|\bexcluded\b|\bnot\s+free\b|需另(?:行)?付费|需付费|另付费|另收费)|"
    r"仅随身|仅手提|需核实\s*OTA|"
    r"(?<!\d)0\s*(?:(?:件|pc|pcs|piece)\s*)?(?:[×x*]?\s*\d+\s*kg\s*)?(?:件|pc|pcs|kg)?\s*(?:免费)?(?:托运|(?:free\s+)?(?:checked|hold(?:\s*bag(?:gage)?)?))|"
    r"(?:checked|hold)(?:\s+(?:bag(?:gage)?|luggage))?\s*[:：]?\s*0\s*(?:[×x*]\s*\d+\s*kg|pc|pcs|kg|件)?\b|"
    r"no\s+(?:free\s+)?(?:checked|hold)|paid\s+(?:checked|hold)|"
    r"(?:checked|hold)(?:\s+(?:bag(?:gage)?|luggage))?\s*[:：]\s*(?:paid|not\s+included|extra|none|0\b)|"
    r"(?:checked|hold)\s+bag(?:gage)?\s*[:：]?\s*(?:paid|not\s+included|extra|none|0\b)|"
    r"hold\s*bag(?:gage)?\s*not\s+included|(?:hand|cabin|carry[\s-]?on)\s+bag(?:gage)?\s+only|personal\s+item\s+only|"
    r"light\s*fare\s*\(?no\s*bag)",
    re.IGNORECASE,
)
_CHECKED_BAG_POSITIVE_RE = re.compile(
    r"(免费托运|托运行李全含|托运全含|含(?:免费)?托运(?:行李)?|托运行李(?:已)?含|"
    r"托运(?:行李)?\s*[:：]?\s*(?:[1-9]\d*\s*(?:件|pc|pcs)?\s*[×x*]?\s*)?[1-9]\d*\s*kg|"
    r"含\s*(?:[1-9]\d*\s*[×x*]\s*)?[1-9]\d*\s*kg\s*(?:免费)?托运|"
    r"含\s*[1-9]\d*\s*件\s*(?:[1-9]\d*\s*kg\s*)?(?:免费)?托运|"
    r"(?:[1-9]\d*\s*[×x*]\s*)?[1-9]\d*\s*kg\s*(?:免费)?托运|"
    r"[1-9]\d*\s*(?:件|pc|pcs)\s*(?:[×x*]?\s*[1-9]\d*\s*kg\s*)?(?:免费)?托运|"
    r"(?:checked|hold)\s*(?:bag(?:gage)?|luggage)?\s*[:：]\s*(?:(?:[1-9]\d*\s*(?:pc|pcs|pieces?)?\s*[×x*]?\s*)?[1-9]\d*\s*kg|[1-9]\d*\s*(?:pc|pcs|pieces?)|(?:is\s+)?included|free|yes\b)|"
    r"(?:checked|hold)\s*(?:bag(?:gage)?|luggage)\s*[:：]?\s*(?:(?:[1-9]\d*\s*(?:pc|pcs|pieces?)?\s*[×x*]?\s*)?[1-9]\d*\s*kg|[1-9]\d*\s*(?:pc|pcs|pieces?)|(?:is\s+)?included|free)|"
    r"free\s+(?:checked|hold)|"
    r"[1-9]\d*\s*(?:(?:pc|pcs|pieces?)\s*)?(?:free\s+)?(?:checked|hold)\s*(?:bags?|baggage|luggage)|"
    r"[1-9]\d*\s*(?:pc|pcs|pieces?)\s*(?:free\s+)?(?:checked|hold)|"
    r"(?:[1-9]\d*\s*(?:pc|pcs|pieces?)?\s*[×x*]?\s*)?[1-9]\d*\s*kg\s*(?:free\s+)?(?:checked|hold)(?:\s*bag(?:gage)?)?)",
    re.IGNORECASE,
)
_CHECKED_BAG_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[|;；\n]+|[,，]\s*(?=(?:\+|加购|另购|可加购|需加购|额外加购|第\s*[2-9]|second\b|2nd\b|3rd\b|add\s+|optional\s+|(?:extra|additional)\s+(?:checked|hold|bag|luggage|fee|\d)|fee\s+applies|fees\s+apply|charges\s+apply|checked\s*bag|hold\s*bag|carry[\s-]?on)))",
    re.IGNORECASE,
)
_CHECKED_BAG_PRICE_TOKEN_RE = re.compile(
    r"(?:(?:JP¥|HK\$|US\$|A\$|C\$|S\$|NT\$|€|\$|£|¥|￥|CNY|RMB|EUR|USD|GBP|JPY|HKD|SGD|AUD|CAD|CHF|KRW|TWD|THB|MYR)\s*\d|"
    r"\d+(?:\.\d+)?\s*(?:元|円|块|(?:CNY|RMB|EUR|USD|GBP|JPY|HKD|SGD|AUD|CAD|CHF|KRW|TWD|THB|MYR)\b))",
    re.IGNORECASE,
)
_CHECKED_BAG_FREE_HINT_RE = re.compile(r"\b(?:free|included)\b|免费|全含|已含", re.IGNORECASE)
_CHECKED_BAG_2ND_OR_EXTRA_BAG_RE = re.compile(
    r"(?:\b(?:second|2nd|3rd)\b|第\s*[2-9]\s*(?:件|个)?|"
    r"\b(?:extra|additional)\s+(?:checked|hold|bag(?:gage)?|luggage|\d)|"
    r"(?:额外|另行)?加购\s*(?:第\s*[2-9]|额外|多))",
    re.IGNORECASE,
)
_CHECKED_BAG_EXTRA_BAG_CLAUSE_RE = re.compile(
    r"^\s*(?:加购|另购|可加购|需加购|额外加购|add\s+|optional\s+|second\s+|2nd\s+|3rd\s+|第\s*[2-9]\s*(?:件|个)?|(?:extra|additional)\s+(?:checked|hold|bag(?:gage)?|luggage|\d))",
    re.IGNORECASE,
)
_CHECKED_BAG_FEE_APPLIES_RE = re.compile(
    r"(?:\b(?:additional\s+fee|extra\s+fee|fee\s+applies|fees\s+apply|charges\s+apply|for\s+a\s+fee|subject\s+to\s+fee|not\s+free|paid\s+(?:checked|hold|bag(?:gage)?|luggage))\b|"
    r"另收费|需另付|需付费|另付费|额外收费|收取费用|收费托运|付费托运)",
    re.IGNORECASE,
)
_CHECKED_BAG_PAREN_RE = re.compile(r"[\(（][^\)）]*[\)）]")
_CHECKED_BAG_PAREN_ADDON_HINT_RE = re.compile(
    r"(?:加购|另购|加\s*\d|add\s+|optional\s+|\+\s*(?:(?:JP¥|HK\$|US\$|A\$|C\$|S\$|NT\$|€|\$|£|¥|￥|CNY|RMB|EUR|USD|GBP|JPY|HKD|SGD|AUD|CAD|CHF|KRW|TWD|THB|MYR)\s*\d|\d+(?:\.\d+)?\s*(?:元|円|块|(?:CNY|RMB|EUR|USD|GBP|JPY|HKD|SGD|AUD|CAD|CHF|KRW|TWD|THB|MYR)\b)))",
    re.IGNORECASE,
)
_CHECKED_BAG_BAG_NOUN_RE = re.compile(r"(?:托运|checked|hold(?:\s*bag)?|bag(?:gage)?|luggage)", re.IGNORECASE)
_CARRYON_ONLY_HINT_RE = re.compile(
    r"(手提|随身|登机箱|cabin|carry[\s-]?on|hand\s*bag|personal)",
    re.IGNORECASE,
)


def _strip_safe_addon_parens(clause: str) -> str:
    """Strip ONLY parentheticals that describe a 2nd/extra bag add-on OR an add-on bag attached to a non-checked clause.
    NEVER strips a primary-bag price parenthetical like `Checked: 20kg (+¥350)` or `Checked: 20kg (JPY 3500)`."""
    if "(" not in clause and "（" not in clause:
        return clause
    outside = _CHECKED_BAG_PAREN_RE.sub("", clause).strip()
    outside_is_checked = bool(_CHECKED_BAG_POSITIVE_RE.search(outside))

    def _repl(m: re.Match[str]) -> str:
        p = m.group(0)
        if _CHECKED_BAG_2ND_OR_EXTRA_BAG_RE.search(p):
            return ""
        if not outside_is_checked and _CHECKED_BAG_PAREN_ADDON_HINT_RE.search(p) and _CHECKED_BAG_BAG_NOUN_RE.search(p):
            return ""
        return p

    return _CHECKED_BAG_PAREN_RE.sub(_repl, clause).strip()


def _is_addon_bag_clause(clause: str) -> bool:
    """Return True iff clause describes a paid/2nd/extra add-on bag (never a free primary checked bag or primary fee warning)."""
    if _CHECKED_BAG_2ND_OR_EXTRA_BAG_RE.search(clause):
        return True
    if _CHECKED_BAG_EXTRA_BAG_CLAUSE_RE.search(clause):
        return True
    if clause.lstrip().startswith("+"):
        has_price = bool(_CHECKED_BAG_PRICE_TOKEN_RE.search(clause))
        has_paid_or_2nd = bool(
            re.search(
                r"\b(?:paid|fee|surcharge|extra|additional|second|2nd|optional|add)\b|加购|另购|另付|收费|付费|第\s*[2-9]",
                clause,
                re.IGNORECASE,
            )
        )
        if has_price or (has_paid_or_2nd and not _CHECKED_BAG_FREE_HINT_RE.search(clause)):
            return True
    return False


_HIDDEN_CITY_NEG_RE = re.compile(
    r"(?:\b(?:no|not(?:\s+a)?|without|non)[\s-]+(?:hidden[\s_-]*city|throwaway\s*ticket|skip[\s_-]*lag)|非甩尾|非弃程|不是甩尾|不是弃程|无弃程)",
    re.IGNORECASE,
)
_HIDDEN_CITY_TEXT_RE = re.compile(
    r"(甩尾|弃程|hidden[\s_-]*city|throwaway\s*ticket|skip[\s_-]*lag)",
    re.IGNORECASE,
)


def _text_has_hidden_city(txt: str) -> bool:
    if not txt:
        return False
    cleaned = _HIDDEN_CITY_NEG_RE.sub("", txt)
    return bool(_HIDDEN_CITY_TEXT_RE.search(cleaned))


def ticket_is_hidden_city(ticket: dict[str, Any]) -> bool:
    """Return True if a ticket carries explicit or textual hidden-city / throwaway ticketing markers."""
    if not isinstance(ticket, dict):
        return False
    if any(
        ticket.get(k) is True
        for k in ("hidden_city", "is_hidden_city", "isHiddenCity", "throwaway_ticketing", "throwawayTicketing")
    ):
        return True
    for fld in ("baggage_summary", "note"):
        txt = str(ticket.get(fld) or "")
        if _text_has_hidden_city(txt):
            return True
    b_url = str(ticket.get("booking_url") or "").lower()
    if any(m in b_url for m in ("hiddencity=1", "hiddencity=true", "hidden_city=1", "hidden_city=true", "throwaway=1", "throwaway=true")):
        return True
    return False


def is_hidden_city_itinerary(item: dict[str, Any]) -> bool:
    """Return True if an itinerary or any of its tickets is a hidden-city / throwaway ticket."""
    if not isinstance(item, dict):
        return False
    if any(item.get(k) is True for k in ("hidden_city", "is_hidden_city", "isHiddenCity")):
        return True
    for fld in ("direct_airline_note", "notes"):
        val = item.get(fld)
        txt = " ".join(str(x) for x in val) if isinstance(val, list) else str(val or "")
        if _text_has_hidden_city(txt):
            return True
    return any(ticket_is_hidden_city(t) for t in (item.get("tickets") or []))


def ticket_has_checked_baggage(ticket: dict[str, Any]) -> bool:
    """Deterministically check whether a single ticket explicitly includes free checked baggage (clause-aware)."""
    if ticket_is_hidden_city(ticket):
        return False
    explicit = ticket.get("checked_baggage_included")
    if isinstance(explicit, bool):
        return explicit
    raw = str(ticket.get("baggage_summary") or "").strip()
    if raw:
        saw_positive = False
        saw_carryon_only = False
        saw_addon_only = False
        for raw_clause in _CHECKED_BAG_CLAUSE_SPLIT_RE.split(raw):
            clause = raw_clause.strip()
            if not clause:
                continue
            cleaned = _strip_safe_addon_parens(clause)
            if not cleaned or _is_addon_bag_clause(cleaned):
                saw_addon_only = True
                continue
            neg_check_str = _CHECKED_BAG_NO_FEE_PHRASE_RE.sub("", cleaned)
            if _CHECKED_BAG_NEGATIVE_RE.search(neg_check_str):
                return False
            if _CHECKED_BAG_FEE_APPLIES_RE.search(neg_check_str):
                return False
            if _CHECKED_BAG_POSITIVE_RE.search(cleaned):
                if _CHECKED_BAG_PRICE_TOKEN_RE.search(neg_check_str):
                    return False
                saw_positive = True
                continue
            if _CARRYON_ONLY_HINT_RE.search(cleaned):
                saw_carryon_only = True
        if saw_positive:
            return True
        if saw_carryon_only or saw_addon_only:
            return False
    return ticket.get("requested_baggage_included") is True


def has_checked_baggage_included(item: dict[str, Any]) -> bool:
    """Return True iff EVERY ticket in the itinerary includes free checked baggage."""
    if is_hidden_city_itinerary(item):
        return False
    tickets = item.get("tickets") or []
    if not tickets:
        return False
    return all(ticket_has_checked_baggage(t) for t in tickets)


def _short_local_dt(ts: str) -> str:
    s = str(ts or "").strip().replace("T", " ")
    if len(s) >= 16 and s[4] == "-" and s[7] == "-":
        return s[5:16]  # MM-DD HH:MM
    return s


def describe_itinerary_structure(
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    *,
    purchase_structure: str = "",
) -> dict[str, Any]:
    """Build deterministic human-readable route, ticket-structure, segment-duration, and layover details."""
    airports = load_airports()
    seg_mapping = assign_segments_to_tickets(legs, tickets)
    seg_owner: dict[int, int] = {}
    for t_idx, s_list in enumerate(seg_mapping):
        for si in s_list:
            seg_owner[si] = t_idx

    # Determine leg directions
    n_legs = len(legs)
    leg_labels: list[str] = []
    for l_i in range(n_legs):
        if n_legs == 1:
            leg_labels.append("单程")
        elif n_legs == 2:
            leg_labels.append("去程" if l_i == 0 else "返程")
        else:
            leg_labels.append(f"第{l_i + 1}段")

    # Map each flat segment to its leg index
    seg_to_leg: dict[int, int] = {}
    flat_idx = 0
    for l_i, leg in enumerate(legs):
        for _ in (leg.get("segments") or []):
            seg_to_leg[flat_idx] = l_i
            flat_idx += 1

    # Route overview (detect round-trip vs open-jaw vs one-way vs multi-city)
    leg_endpoints: list[tuple[str, str]] = []
    for leg in legs:
        segs = leg.get("segments") or []
        if segs:
            leg_endpoints.append(
                (str(segs[0].get("dep_iata") or "").upper(), str(segs[-1].get("arr_iata") or "").upper())
            )
    trip_kind = "单程"
    route_overview = ""
    if len(leg_endpoints) == 1:
        trip_kind = "单程"
        route_overview = f"{leg_endpoints[0][0]}→{leg_endpoints[0][1]} (单程)"
    elif len(leg_endpoints) == 2:
        o1, d1 = leg_endpoints[0]
        o2, d2 = leg_endpoints[1]
        if d1 == o2:
            if o1 == d2:
                trip_kind = "往返"
                route_overview = f"{o1}⇄{d1} (同城往返)"
            else:
                c_o1 = str((airports.get(o1) or {}).get("city") or "").strip().lower()
                c_d2 = str((airports.get(d2) or {}).get("city") or "").strip().lower()
                if c_o1 and c_d2 and c_o1 == c_d2:
                    trip_kind = "往返"
                    route_overview = f"{o1}→{d1}→{d2} (同城异场往返)"
                else:
                    trip_kind = "开口程"
                    route_overview = f"{o1}→{d1} // {o2}→{d2} (异地回程开口)"
        else:
            trip_kind = "开口程"
            route_overview = f"{o1}→{d1} // {o2}→{d2} (异地开口程)"
    elif len(leg_endpoints) > 2:
        trip_kind = "多城"
        route_overview = " // ".join(f"{o}→{d}" for o, d in leg_endpoints) + " (多城)"

    # Pre-scan internal self-transfer / cross-airport breaks per ticket BEFORE building per_ticket_labels
    n_tickets = len(tickets)
    ps_upper = str(purchase_structure or "").upper()
    ticket_has_internal_self: dict[int, bool] = {i: False for i in range(n_tickets)}
    has_any_self_transfer = False
    scan_offset = 0
    for leg in legs:
        segs = leg.get("segments") or []
        for s_i in range(len(segs) - 1):
            s1, s2 = segs[s_i], segs[s_i + 1]
            a1 = str(s1.get("arr_iata") or "").strip().upper()
            d2 = str(s2.get("dep_iata") or "").strip().upper()
            o1 = seg_owner.get(scan_offset + s_i, 0)
            o2 = seg_owner.get(scan_offset + s_i + 1, 0)
            is_cross = bool(a1 and d2 and a1 != d2)
            is_self = bool(s2.get("self_transfer") or s1.get("self_transfer_after") or (o1 != o2))
            if is_cross or is_self:
                has_any_self_transfer = True
                if o1 == o2:
                    ticket_has_internal_self[o1] = True
        scan_offset += len(segs)

    # Per-ticket human-readable ownership/structure label
    per_ticket_labels: list[str] = []
    for t_idx in range(n_tickets):
        t_segs = seg_mapping[t_idx] if t_idx < len(seg_mapping) else []
        covered_legs = sorted({seg_to_leg[si] for si in t_segs if si in seg_to_leg})
        seg_cnt = len(t_segs)
        internal_self = ticket_has_internal_self.get(t_idx, False)
        if n_tickets == 1:
            if internal_self:
                per_ticket_labels.append(f"平台非联程打包(1笔下单·含自转·{seg_cnt}段)")
            elif ps_upper.startswith("DIY") and seg_cnt > 1:
                per_ticket_labels.append(f"平台分票打包(1笔下单·{trip_kind}分票·{seg_cnt}段)")
            elif len(covered_legs) >= 2:
                per_ticket_labels.append(f"单一联程{trip_kind}(1张票·含{seg_cnt}段)")
            elif seg_cnt > 1:
                per_ticket_labels.append(f"单一联程票(1张票·含{seg_cnt}段)")
            else:
                per_ticket_labels.append("单一单程直飞票(1张票)")
        else:
            dir_txt = "+".join(leg_labels[li] for li in covered_legs) if covered_legs else ""
            if internal_self:
                kind_txt = f"{dir_txt}含自转·{seg_cnt}段"
            elif len(covered_legs) >= 2:
                kind_txt = f"联程{trip_kind}·{seg_cnt}段"
            elif seg_cnt > 1:
                kind_txt = f"{dir_txt}联程·{seg_cnt}段"
            else:
                kind_txt = f"{dir_txt}单独段·1段"
            per_ticket_labels.append(f"单独票{t_idx + 1}/{n_tickets}({kind_txt})")

    # Enrich every segment with exact UTC flight duration and layover wait time
    segments_enriched: list[dict[str, Any]] = []
    leg_detail_lines: list[list[str]] = [[] for _ in range(n_legs)]
    flat_offset = 0
    prev_arr_utc_desc: Any = None
    for l_i, leg in enumerate(legs):
        segs = leg.get("segments") or []
        leg_utcs_desc, prev_arr_utc_desc = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc_desc)
        for s_i, seg in enumerate(segs):
            fi = flat_offset + s_i
            t_idx = seg_owner.get(fi, 0)
            tk = tickets[t_idx] if 0 <= t_idx < n_tickets else {}
            t_label = per_ticket_labels[t_idx] if 0 <= t_idx < len(per_ticket_labels) else f"票{t_idx + 1}"
            dep_iata = str(seg.get("dep_iata") or "").strip().upper()
            arr_iata = str(seg.get("arr_iata") or "").strip().upper()
            dep_tz = seg.get("dep_tz") or ((airports.get(dep_iata) or {}).get("tz") if dep_iata else None)
            arr_tz = seg.get("arr_tz") or ((airports.get(arr_iata) or {}).get("tz") if arr_iata else None)
            fno = str(seg.get("operating_flight_no") or seg.get("flight_no") or "").strip().upper()

            dur_m: int | None = None
            arr_u = None
            u_cur = leg_utcs_desc[s_i]
            if u_cur is not None:
                dep_u, arr_u = u_cur
                dur_m = max(0, int((arr_u - dep_u).total_seconds() // 60))
            dur_txt = format_duration_hm(dur_m)

            wait_m: int | None = None
            wait_txt = "终点落地"
            if s_i < len(segs) - 1:
                nxt = segs[s_i + 1]
                nxt_dep_iata = str(nxt.get("dep_iata") or "").strip().upper()
                nxt_owner = seg_owner.get(fi + 1, t_idx)
                is_cross = bool(arr_iata and nxt_dep_iata and arr_iata != nxt_dep_iata)
                is_diff_ticket = nxt_owner != t_idx
                is_self = bool(nxt.get("self_transfer") or seg.get("self_transfer_after") or is_diff_ticket)
                if is_self or is_cross:
                    has_any_self_transfer = True
                u_nxt = leg_utcs_desc[s_i + 1]
                if arr_u is not None and u_nxt is not None:
                    wait_m = max(0, int((u_nxt[0] - arr_u).total_seconds() // 60))
                w_hm = format_duration_hm(wait_m) or "待核"
                if is_cross:
                    wait_txt = f"⚠跨机场自转等待 {w_hm} ({arr_iata}→{nxt_dep_iata}·需换机场/重挂)"
                elif is_self:
                    wait_txt = f"⚠自转等待 {w_hm} ({arr_iata}·单独出票/需重挂)"
                else:
                    wait_txt = f"{arr_iata}同票中转等待 {w_hm}"

            line_seg = (
                f"【{t_label}】{fno} {dep_iata} {_short_local_dt(str(seg.get('dep_local') or ''))}"
                f" → {arr_iata} {_short_local_dt(str(seg.get('arr_local') or ''))}"
                + (f" (航程{dur_txt})" if dur_txt else "")
            )
            leg_detail_lines[l_i].append(line_seg)
            if s_i < len(segs) - 1:
                leg_detail_lines[l_i].append(f"  ↳ {wait_txt}")

            segments_enriched.append(
                {
                    "leg_idx": l_i,
                    "leg_direction": leg_labels[l_i],
                    "seg_idx_in_leg": s_i + 1,
                    "flat_idx": fi,
                    "ticket_no": t_idx + 1,
                    "ticket_structure_label": t_label,
                    "flight_uid": flight_uid(seg),
                    "operating_flight_no": fno,
                    "dep_iata": dep_iata,
                    "arr_iata": arr_iata,
                    "dep_local": str(seg.get("dep_local") or ""),
                    "arr_local": str(seg.get("arr_local") or ""),
                    "dep_tz": str(dep_tz or ""),
                    "arr_tz": str(arr_tz or ""),
                    "flight_duration_minutes": dur_m,
                    "flight_duration_text": dur_txt,
                    "layover_wait_minutes": wait_m,
                    "layover_wait_text": wait_txt,
                    "fare_class": str(tk.get("fare_class") or ""),
                    "baggage_summary": str(tk.get("baggage_summary") or ""),
                    "currency": str(tk.get("currency") or ""),
                    "price_orig": str(tk.get("orig_sum") or tk.get("price_orig") or ""),
                    "total_cny": str(tk.get("total_cny") or ""),
                    "effective_tier": str(tk.get("effective_tier") or tk.get("verification_tier") or ""),
                    "seller": str(tk.get("seller") or ""),
                    "seller_type": str(tk.get("seller_type") or ""),
                    "evidence_path": str(tk.get("evidence_path") or ""),
                    "booking_url": str(tk.get("booking_url") or ""),
                }
            )
        flat_offset += len(segs)

    # Top-level ticket structure summary
    ps = str(purchase_structure or "").upper()
    if n_tickets == 1:
        if has_any_self_transfer:
            ticket_structure_summary = f"平台非联程打包({ps or 'DIY'}·含中转自转，共{flat_offset}段)"
        elif ps.startswith("DIY"):
            ticket_structure_summary = f"平台分票打包({ps}·1笔下单往返分票，共{flat_offset}段)"
        else:
            ticket_structure_summary = f"单一联程{trip_kind}票(1张票·1 PNR·含{flat_offset}段)"
    else:
        detail_bits = " + ".join(per_ticket_labels)
        ticket_structure_summary = f"{n_tickets}张单独出票({detail_bits})"

    # Per-ticket prices, baggage, and links
    price_lines: list[str] = []
    url_lines: list[str] = []
    bag_lines: list[str] = []
    first_url = ""
    for t_idx, tk in enumerate(tickets):
        lbl = per_ticket_labels[t_idx] if t_idx < len(per_ticket_labels) else f"票{t_idx + 1}"
        ccy = str(tk.get("currency") or "CNY")
        orig = str(tk.get("orig_sum") or tk.get("price_orig") or "")
        cny = str(tk.get("total_cny") or "")
        seller = str(tk.get("seller") or "UNKNOWN")
        cny_part = f" (折合¥{cny})" if (cny and ccy != "CNY") else ""
        price_lines.append(f"{lbl}: {seller} {ccy} {orig}{cny_part}")
        b_txt = str(tk.get("baggage_summary") or "").strip()
        if b_txt:
            bag_lines.append(f"{lbl}: {b_txt}" if n_tickets > 1 else b_txt)
        u_txt = str(tk.get("booking_url") or "").strip()
        if u_txt:
            if not first_url:
                first_url = u_txt
            url_lines.append(f"票{t_idx + 1}({seller}): {u_txt}" if n_tickets > 1 else u_txt)

    return {
        "trip_kind": trip_kind,
        "route_overview": route_overview,
        "ticket_structure_summary": ticket_structure_summary,
        "per_ticket_labels": per_ticket_labels,
        "outbound_detail_text": "\n".join(leg_detail_lines[0]) if n_legs >= 1 else "",
        "inbound_detail_text": "\n".join(leg_detail_lines[1]) if n_legs >= 2 else "",
        "other_legs_detail_text": "\n\n".join(
            f"[{leg_labels[i]}]\n" + "\n".join(leg_detail_lines[i]) for i in range(2, n_legs)
        ) if n_legs > 2 else "",
        "ticket_price_breakdown_text": "\n".join(price_lines),
        "baggage_combined_text": "\n".join(bag_lines),
        "booking_urls_text": "\n".join(url_lines),
        "primary_booking_url": first_url,
        "segments_enriched": segments_enriched,
    }


def _dedup_and_annotate_group(
    group: list[dict[str, Any]],
    price_basis: str,
    max_diff_cny: Decimal,
    max_diff_pct: Decimal,
    *,
    mark_losers: bool = False,
) -> dict[str, Any]:
    """Select cheapest quote within a flight_set_key group and attach Direct-Airline & L3-checked notes."""
    group.sort(key=lambda x: _rank_sort_key(x, price_basis))
    winner = dict(group[0])
    winner["alt_sellers_count"] = len(group) - 1
    note_parts: list[str] = []

    win_cny = Decimal(effective_basis_cny_exact(winner, price_basis) or winner["ticket_total_cny_exact"])

    # 1. Direct-airline preference highlight (supports both pure DIRECT_AIRLINE and MIXED containing a direct leg)
    if winner["seller_type_summary"] != "DIRECT_AIRLINE":
        direct_candidates = [
            g for g in group[1:]
            if g["seller_type_summary"] == "DIRECT_AIRLINE"
            or (
                winner["seller_type_summary"] not in ("DIRECT_AIRLINE", "MIXED")
                and g["seller_type_summary"] == "MIXED"
                and any(_normalize_seller_type(t.get("seller_type")) == "DIRECT_AIRLINE" for t in (g.get("tickets") or []))
            )
        ]
        if direct_candidates:
            best_direct = direct_candidates[0]
            dir_cny = Decimal(effective_basis_cny_exact(best_direct, price_basis) or best_direct["ticket_total_cny_exact"])
            dir_disp = effective_basis_cny_display(best_direct, price_basis) or best_direct["ticket_total_cny"]
            diff = dir_cny - win_cny
            pct = (diff / win_cny * Decimal("100")) if win_cny > 0 else Decimal("999")
            if diff <= max_diff_cny or pct <= max_diff_pct:
                prefix = "官网直出" if best_direct["seller_type_summary"] == "DIRECT_AIRLINE" else "含官网直出分票"
                note_parts.append(
                    f"{prefix} ¥{dir_disp}（仅贵 ¥{diff.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)} / "
                    f"{pct.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%），优先推荐直出"
                )

    # 2. Same-flight L3 BOOKING_CHECKED highlight when winner is still DISCOVERED/REFRESHED
    winner["l3_checked_note"] = ""
    if winner["effective_tier"] != "BOOKING_CHECKED":
        l3_candidates = [g for g in group[1:] if g["effective_tier"] == "BOOKING_CHECKED"]
        if l3_candidates:
            best_l3 = l3_candidates[0]
            l3_cny = Decimal(effective_basis_cny_exact(best_l3, price_basis) or best_l3["ticket_total_cny_exact"])
            l3_disp = effective_basis_cny_display(best_l3, price_basis) or best_l3["ticket_total_cny"]
            l3_diff = (l3_cny - win_cny).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            l3_txt = f"同程L3已核 ¥{l3_disp}({best_l3['seller_summary']}，差¥{l3_diff})"
            winner["l3_checked_note"] = l3_txt
            if not any(f"¥{l3_disp}" in p for p in note_parts):
                note_parts.append(l3_txt)

    # 2b. Propagate L3-verified transit baggage re-check / extra check-in alerts (even on visa-free hubs like CIT!)
    #     Shares the exact per-ticket resolver used by evaluate_itinerary (visa + MCT) so all three agree 100%.
    recheck_aps_all: list[str] = []
    for g_l3 in group:
        if g_l3.get("effective_tier") != "BOOKING_CHECKED":
            continue
        l3_legs = g_l3.get("legs") or []
        l3_tks = g_l3.get("tickets") or []
        l3_recheck_j = _resolve_itinerary_baggage_recheck_junctions(l3_legs, l3_tks, allow_unmapped_fallback=True)
        for l_i, lg in enumerate(l3_legs):
            segs_l = (lg.get("segments") or []) if isinstance(lg, dict) else []
            for s_i in range(len(segs_l) - 1):
                if (l_i, s_i) not in l3_recheck_j:
                    continue
                s1 = segs_l[s_i]
                s2 = segs_l[s_i + 1]
                a1 = str(s1.get("arr_iata") or "").strip().upper()
                d2 = str(s2.get("dep_iata") or "").strip().upper()
                ap_lbl = a1 if (not d2 or a1 == d2) else f"{a1}→{d2}"
                if ap_lbl and ap_lbl not in recheck_aps_all:
                    recheck_aps_all.append(ap_lbl)

    win_visa_str = str(winner.get("visa_note") or "")
    recheck_aps_new = [
        ap for ap in recheck_aps_all
        if not (ap in win_visa_str and ("行李非直挂" in win_visa_str or "自转入境" in win_visa_str))
    ]
    winner["l3_baggage_recheck_airports"] = recheck_aps_new
    if recheck_aps_new:
        note_parts.append(f"⚠L3实核中转需重托/二次值机({', '.join(recheck_aps_new)})")

    # 3. Record merged cross-carrier codeshare aliases (e.g. FM870 <-> MU8640)
    win_fnos = {
        _norm_flight_no(s)
        for lg in (winner.get("legs") or [])
        for s in (lg.get("segments") or [])
        if _norm_flight_no(s)
    }
    aliases: list[str] = []
    for g in group[1:]:
        for lg in (g.get("legs") or []):
            for s in (lg.get("segments") or []):
                fn = _norm_flight_no(s)
                if fn and fn not in win_fnos and fn not in aliases:
                    aliases.append(fn)
    winner["codeshare_aliases"] = aliases
    if aliases:
        note_parts.append(f"同机代码共享: {'/'.join(aliases[:3])}")

    winner["direct_airline_note"] = "；".join(note_parts)

    if mark_losers:
        win_disp = effective_basis_cny_display(winner, price_basis) or winner["ticket_total_cny"]
        for loser in group[1:]:
            loser["elimination_reasons"] = list(loser["elimination_reasons"]) + [
                f"DEDUP_HIGHER_THAN_{winner['seller_summary']}_¥{win_disp}"
            ]
    return winner


def canonical_source_family(seller: str, seller_type: str = "") -> str:
    """Normalize raw ticket seller string into an independent canonical source family for dual-source verification."""
    s = str(seller or "").strip()
    low = s.lower()
    st = _normalize_seller_type(seller_type) if str(seller_type or "").strip() else ""
    if "kiwi" in low:
        return "Kiwi"
    if "trip.com" in low or "ctrip" in low or "携程" in s:
        return "Trip.com"
    if "google" in low:
        return "Google Flights"
    if "ryanair" in low:
        return "Ryanair Direct"
    if "wizz" in low:
        return "Wizz Air Direct"
    if "skyscanner" in low:
        return "Skyscanner"
    if st == "DIRECT_AIRLINE" or "direct" in low or "官网" in s or "直出" in s:
        return "Airline Direct"
    return s.split("(")[0].strip() or "OTA"


def _leg_flight_key(leg: dict[str, Any]) -> tuple[str, ...]:
    segs = leg.get("segments") or []
    out: list[str] = []
    for s in segs:
        try:
            out.append(flight_uid(s))
        except Exception:
            dep_norm = str(s.get("dep_local") or "").strip().replace(" ", "T")[:16]
            out.append(f"{_norm_flight_no(s)}|{str(s.get('dep_iata') or '').upper()}|{str(s.get('arr_iata') or '').upper()}|{dep_norm}")
    return tuple(out)


def _leg_physical_key(leg: dict[str, Any], *, prev_arr_utc: Any = None) -> tuple[str, ...]:
    """Flight-number-agnostic physical-aircraft key (dep_iata, arr_iata, UTC 5-min dep/arr buckets) for codeshare matching (e.g. FM870 == MU8640)."""
    segs = leg.get("segments") or []
    airports = load_airports()
    leg_utcs, _ = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc)
    out: list[str] = []
    for s, u_pair in zip(segs, leg_utcs):
        di = str(s.get("dep_iata") or "").strip().upper()
        ai = str(s.get("arr_iata") or "").strip().upper()
        if u_pair is not None:
            du, au = u_pair
            d_b = round(du.timestamp() / 300)
            a_b = round(au.timestamp() / 300)
            out.append(f"{di}->{ai}|{d_b}|{a_b}")
        else:
            dl = str(s.get("dep_local") or "").strip().replace(" ", "T")[:16]
            al = str(s.get("arr_local") or "").strip().replace(" ", "T")[:16]
            out.append(f"{di}->{ai}|{dl}|{al}")
    return tuple(out)


def _itinerary_leg_physical_keys(legs: list[dict[str, Any]]) -> list[tuple[str, ...]]:
    """Compute per-leg physical-aircraft keys sequentially across all legs so cross-leg DST fall-back resolves continuously."""
    airports = load_airports()
    prev_arr_utc: Any = None
    keys: list[tuple[str, ...]] = []
    for lg in legs:
        segs = lg.get("segments") or []
        leg_utcs, prev_arr_utc = _resolve_leg_segment_utcs(segs, airports, prev_arr_utc=prev_arr_utc)
        out: list[str] = []
        for s, u_pair in zip(segs, leg_utcs):
            di = str(s.get("dep_iata") or "").strip().upper()
            ai = str(s.get("arr_iata") or "").strip().upper()
            if u_pair is not None:
                du, au = u_pair
                d_b = round(du.timestamp() / 300)
                a_b = round(au.timestamp() / 300)
                out.append(f"{di}->{ai}|{d_b}|{a_b}")
            else:
                dl = str(s.get("dep_local") or "").strip().replace(" ", "T")[:16]
                al = str(s.get("arr_local") or "").strip().replace(" ", "T")[:16]
                out.append(f"{di}->{ai}|{dl}|{al}")
        keys.append(tuple(out))
    return keys


def _build_cross_source_index(
    eligible: list[dict[str, Any]],
) -> tuple[
    dict[str, set[str]],
    dict[tuple[str, ...], set[str]],
    dict[tuple[str, ...], set[str]],
    dict[tuple[str, ...], dict[str, Decimal]],
    dict[tuple[tuple[str, ...], ...], dict[str, Decimal]],
]:
    """Index distinct source families and per-family min CNY prices per exact leg, physical codeshare leg, and physical itinerary."""
    fset_sources: dict[str, set[str]] = {}
    leg_sources: dict[tuple[str, ...], set[str]] = {}
    leg_phys_sources: dict[tuple[str, ...], set[str]] = {}
    leg_phys_prices: dict[tuple[str, ...], dict[str, Decimal]] = {}
    it_phys_prices: dict[tuple[tuple[str, ...], ...], dict[str, Decimal]] = {}
    for item in eligible:
        fkey = str(item.get("flight_set_key") or "")
        legs = item.get("legs") or []
        tickets = item.get("tickets") or []
        raw_it = item.get("raw") if isinstance(item.get("raw"), dict) else (
            item.get("raw_itinerary") if isinstance(item.get("raw_itinerary"), dict) else {}
        )
        explicit_srcs = [
            canonical_source_family(str(x))
            for x in (item.get("cross_verified_sources") or raw_it.get("cross_verified_sources") or [])
            if str(x).strip()
        ]
        seg_map = assign_segments_to_tickets(legs, tickets)
        seg_src: dict[int, str] = {}
        item_fams: set[str] = set(explicit_srcs)
        for ti, tk in enumerate(tickets):
            fam = canonical_source_family(str(tk.get("seller") or ""), str(tk.get("seller_type") or ""))
            item_fams.add(fam)
            tk_expl = [canonical_source_family(str(x)) for x in (tk.get("cross_verified_sources") or []) if str(x).strip()]
            item_fams.update(tk_expl)
            if ti < len(seg_map):
                for si in seg_map[ti]:
                    seg_src[si] = fam
        if fkey:
            fset_sources.setdefault(fkey, set()).update(item_fams)

        phys_legs: list[tuple[str, ...]] = []
        leg_pks = _itinerary_leg_physical_keys(legs)
        flat_i = 0
        for lg, pk in zip(legs, leg_pks):
            lk = _leg_flight_key(lg)
            n_s = len(lg.get("segments") or [])
            if pk:
                phys_legs.append(pk)
            leg_fams_here: set[str] = set(explicit_srcs)
            for offset in range(n_s):
                f_seg = seg_src.get(flat_i + offset)
                if f_seg:
                    leg_fams_here.add(f_seg)
            for ti, tk in enumerate(tickets):
                if ti < len(seg_map):
                    t_segs = seg_map[ti]
                    if any(flat_i <= si < flat_i + n_s for si in t_segs):
                        for x in (tk.get("cross_verified_sources") or []):
                            if str(x).strip():
                                leg_fams_here.add(canonical_source_family(str(x)))
                    # Record exact 1-ticket == 1-leg price per source family for outlier phantom-fare detection
                    if pk and n_s > 0 and sorted(t_segs) == list(range(flat_i, flat_i + n_s)):
                        fam_t = canonical_source_family(str(tk.get("seller") or ""), str(tk.get("seller_type") or ""))
                        p_dec = _safe_decimal(tk.get("total_cny"))
                        if p_dec is not None and p_dec > 0:
                            pmap = leg_phys_prices.setdefault(pk, {})
                            if fam_t not in pmap or p_dec < pmap[fam_t]:
                                pmap[fam_t] = p_dec
            if lk:
                leg_sources.setdefault(lk, set()).update(leg_fams_here)
            if pk:
                leg_phys_sources.setdefault(pk, set()).update(leg_fams_here)
            flat_i += n_s

        if phys_legs and len(tickets) == 1:
            fam0 = canonical_source_family(str(tickets[0].get("seller") or ""), str(tickets[0].get("seller_type") or ""))
            tot_d = _safe_decimal(item.get("ticket_total_cny_exact") or item.get("ticket_total_cny"))
            if tot_d is not None and tot_d > 0:
                ipk = tuple(phys_legs)
                imap = it_phys_prices.setdefault(ipk, {})
                if fam0 not in imap or tot_d < imap[fam0]:
                    imap[fam0] = tot_d

    return fset_sources, leg_sources, leg_phys_sources, leg_phys_prices, it_phys_prices


def _apply_dual_source_badge(
    item: dict[str, Any],
    fset_sources: dict[str, set[str]],
    leg_sources: dict[tuple[str, ...], set[str]],
    leg_phys_sources: dict[tuple[str, ...], set[str]] | None = None,
    leg_phys_prices: dict[tuple[str, ...], dict[str, Decimal]] | None = None,
    it_phys_prices: dict[tuple[tuple[str, ...], ...], dict[str, Decimal]] | None = None,
) -> None:
    """Attach deterministic dual-source verification status, codeshare physical alignment & phantom-fare outlier alert."""
    fkey = str(item.get("flight_set_key") or "")
    legs = item.get("legs") or []
    tickets = item.get("tickets") or []
    f_fams = sorted(fset_sources.get(fkey) or set())
    leg_fam_lists: list[list[str]] = []
    phys_legs: list[tuple[str, ...]] = []
    leg_pks = _itinerary_leg_physical_keys(legs)
    for lg, pk in zip(legs, leg_pks):
        lk = _leg_flight_key(lg)
        if pk:
            phys_legs.append(pk)
        merged_f: set[str] = set()
        if lk:
            merged_f.update(leg_sources.get(lk) or set())
        if pk and leg_phys_sources:
            merged_f.update(leg_phys_sources.get(pk) or set())
        if lk or pk:
            leg_fam_lists.append(sorted(merged_f))

    all_fams_union: set[str] = set()
    for fl in leg_fam_lists:
        all_fams_union.update(fl)
    if not all_fams_union:
        all_fams_union.update(f_fams)
    ordered_fams = sorted(all_fams_union)

    # Require EVERY leg to have >=2 independent source families (prevents a 2-ticket Kiwi+Trip open-jaw where neither leg was cross-checked from falsely claiming DUAL_VERIFIED!)
    dual_by_all_legs = bool(leg_fam_lists) and all(len(fl) >= 2 for fl in leg_fam_lists)
    unverified_legs = sum(1 for fl in leg_fam_lists if len(fl) < 2)

    if dual_by_all_legs:
        status = "DUAL_VERIFIED"
        badge = f"✓双源认证({'+'.join(ordered_fams[:3])})"
    elif leg_fam_lists and unverified_legs < len(leg_fam_lists):
        status = "PARTIAL_VERIFIED"
        badge = f"⚠部分单源(已核:{'+'.join(ordered_fams[:3])}·尚缺{unverified_legs}段交叉核价)"
    else:
        status = "SINGLE_SOURCE_WARN"
        only_src = "+".join(ordered_fams[:2]) if ordered_fams else "OTA"
        badge = f"⚠仅单源({only_src}·未交叉核价)"

    # Two-Tier Cross-Source Outlier / Phantom-Fare Detection:
    # - Before L3 verification: warn as Suspected Phantom Cache Fare (verify L3 first)
    # - After L3 verification (self BOOKING_CHECKED or same-aircraft l3_checked_note) yet still >=35% & >=CNY 1500 below peers:
    #   upgrade to Extreme Cross-Source Low Fare (L3 held, still monitor airline live ticketing!)
    phantom_warn = ""
    l3_already_held = (
        str(item.get("effective_tier") or "").upper() == "BOOKING_CHECKED"
        or bool(item.get("l3_checked_note"))
    )
    worst_drop_pct = Decimal("0")
    worst_diff_cny = Decimal("0")
    if leg_phys_prices:
        seg_map = assign_segments_to_tickets(legs, tickets)
        flat_i = 0
        for lg, pk in zip(legs, leg_pks):
            n_s = len(lg.get("segments") or [])
            if pk and n_s > 0 and pk in leg_phys_prices:
                fam_map = leg_phys_prices[pk]
                if len(fam_map) >= 2:
                    for ti, tk in enumerate(tickets):
                        if ti < len(seg_map) and sorted(seg_map[ti]) == list(range(flat_i, flat_i + n_s)):
                            fam_t = canonical_source_family(str(tk.get("seller") or ""), str(tk.get("seller_type") or ""))
                            p_self = _safe_decimal(tk.get("total_cny"))
                            peer_vals = [v for f, v in fam_map.items() if f != fam_t]
                            if p_self is not None and p_self > 0 and peer_vals:
                                peer_ref = min(peer_vals)
                                diff = peer_ref - p_self
                                if peer_ref > 0 and diff >= Decimal("1500") and (diff / peer_ref) >= Decimal("0.35"):
                                    pct = (diff / peer_ref) * Decimal("100")
                                    if diff > worst_diff_cny:
                                        worst_diff_cny = diff
                                        worst_drop_pct = pct
            flat_i += n_s
    if worst_diff_cny == 0 and it_phys_prices and phys_legs and len(tickets) == 1:
        ipk = tuple(phys_legs)
        imap = it_phys_prices.get(ipk) or {}
        if len(imap) >= 2:
            fam0 = canonical_source_family(str(tickets[0].get("seller") or ""), str(tickets[0].get("seller_type") or ""))
            p_self = _safe_decimal(item.get("ticket_total_cny_exact") or item.get("ticket_total_cny"))
            peer_vals = [v for f, v in imap.items() if f != fam0]
            if p_self is not None and p_self > 0 and peer_vals:
                peer_ref = min(peer_vals)
                diff = peer_ref - p_self
                if peer_ref > 0 and diff >= Decimal("1500") and (diff / peer_ref) >= Decimal("0.35"):
                    worst_diff_cny = diff
                    worst_drop_pct = (diff / peer_ref) * Decimal("100")
    if worst_diff_cny > 0:
        pct_i = int(worst_drop_pct.quantize(Decimal("1")))
        diff_i = int(worst_diff_cny.quantize(Decimal("1")))
        if l3_already_held:
            phantom_warn = f"⚠极端跨源低价(L3未跳价·仍较他源低{pct_i}%/差¥{diff_i}·请留意航司实时验舱风险)"
        else:
            phantom_warn = f"⚠疑似幽灵缓存价(较他源低{pct_i}%/差¥{diff_i}·禁直接采信·优先L3验真)"

    is_hc_item = is_hidden_city_itinerary(item)
    hc_warn = "⚠甩尾弃程票(严禁托运/标准登机箱)" if is_hc_item else ""
    l3_hc_audit_req = (
        (not l3_already_held)
        and (worst_diff_cny >= Decimal("1500"))
        and (worst_drop_pct > Decimal("45"))
    )
    item["hidden_city"] = is_hc_item
    item["l3_hidden_city_audit_required"] = bool(l3_hc_audit_req)
    item["source_verification_status"] = status
    item["verified_source_families"] = ordered_fams
    item["phantom_fare_suspected"] = bool(phantom_warn) and (not l3_already_held)
    item["extreme_cross_source_low"] = bool(phantom_warn) and l3_already_held
    item["phantom_fare_warning"] = phantom_warn
    existing = str(item.get("direct_airline_note") or "").strip()
    existing_parts = [p.strip() for p in existing.split("；") if p.strip()]
    dedup_parts: list[str] = []
    for p in [badge, hc_warn, phantom_warn, *existing_parts]:
        if p and p not in dedup_parts:
            dedup_parts.append(p)
    if dedup_parts:
        item["direct_airline_note"] = "；".join(dedup_parts)


def _carrier_prefix(fno: str) -> str:
    """Extract 2-char IATA carrier prefix from a normalized flight number (e.g. 'FM870' -> 'FM', '6E1902' -> '6E')."""
    s = re.sub(r"\s+", "", str(fno or "").upper())
    m = re.match(r"^([A-Z0-9]{2}?)(?=\d)", s)
    return m.group(1) if m else s[:2]


def _seg_fno_list(item: dict[str, Any]) -> list[str]:
    return [
        _norm_flight_no(s)
        for lg in (item.get("legs") or [])
        for s in (lg.get("segments") or [])
    ]


def _are_codeshare_siblings(item_a: dict[str, Any], item_b: dict[str, Any]) -> bool:
    """Return True if two items in the same physical-aircraft bucket are identical OR cross-carrier codeshares (FM870 == MU8640),
    while keeping distinct flight numbers of the SAME carrier (e.g. MU501 vs MU502) strictly separate."""
    if item_a.get("flight_set_key") == item_b.get("flight_set_key"):
        return True
    fnos_a = _seg_fno_list(item_a)
    fnos_b = _seg_fno_list(item_b)
    if not fnos_a or len(fnos_a) != len(fnos_b):
        return False
    for fa, fb in zip(fnos_a, fnos_b):
        if fa == fb:
            continue
        ca, cb = _carrier_prefix(fa), _carrier_prefix(fb)
        if not ca or not cb or ca == cb:
            return False
    return True


def _group_dedup_buckets(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group itineraries by physical aircraft (merging cross-carrier codeshares like FM870/MU8640),
    without ever colliding distinct flight numbers of the same carrier."""
    phys_buckets: dict[Any, list[dict[str, Any]]] = {}
    for item in items:
        legs = item.get("legs") or []
        p_key = tuple(_itinerary_leg_physical_keys(legs)) if legs else ()
        bucket_key: Any = p_key if (p_key and all(p_key)) else ("FSET", item["flight_set_key"])
        phys_buckets.setdefault(bucket_key, []).append(item)

    groups: list[list[dict[str, Any]]] = []
    for bucket in phys_buckets.values():
        subgroups: list[list[dict[str, Any]]] = []
        for it in bucket:
            placed = False
            for sg in subgroups:
                if all(_are_codeshare_siblings(it, existing) for existing in sg):
                    sg.append(it)
                    placed = True
                    break
            if not placed:
                subgroups.append([it])
        groups.extend(subgroups)
    return groups


def rank_itineraries(
    evaluated: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicate by physical aircraft (merging cross-carrier codeshares), apply direct-airline/L3/dual-source highlights, and rank TOP10 (default), TOP5, or AIRPORT_TOP10."""
    rank_mode = str(config.get("rank_mode") or "ITINERARY_TOP10").upper()
    price_basis = str(config.get("price_basis") or "TICKET_TOTAL").upper()
    direct_cfg = config.get("direct_airline_preference") or {}
    max_diff_cny = Decimal(str(direct_cfg.get("highlight_if_diff_lte_cny", 100)))
    max_diff_pct = Decimal(str(direct_cfg.get("highlight_if_diff_lte_pct", 2.0)))

    eligible = [e for e in evaluated if e["eligible"]]
    fset_sources, leg_sources, leg_phys_sources, leg_phys_prices, it_phys_prices = _build_cross_source_index(eligible)

    deduped: list[dict[str, Any]] = []
    for group in _group_dedup_buckets(eligible):
        win = _dedup_and_annotate_group(group, price_basis, max_diff_cny, max_diff_pct, mark_losers=True)
        _apply_dual_source_badge(win, fset_sources, leg_sources, leg_phys_sources, leg_phys_prices, it_phys_prices)
        deduped.append(win)

    deduped.sort(key=lambda x: _rank_sort_key(x, price_basis))

    if rank_mode == "AIRPORT_TOP10":
        ranked: list[dict[str, Any]] = []
        seen_airports: set[str] = set()
        for item in deduped:
            dep = item["first_dep_iata"]
            if dep in seen_airports:
                continue
            seen_airports.add(dep)
            item["rank"] = len(ranked) + 1
            ranked.append(item)
            if len(ranked) >= 10:
                break
    else:
        limit = 5 if rank_mode == "ITINERARY_TOP5" else 10
        ranked = []
        for idx, item in enumerate(deduped[:limit], start=1):
            item["rank"] = idx
            ranked.append(item)

    return ranked, evaluated


def rank_specialty_lists(
    evaluated: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    top_n: int = 5,
    city_top_n: int = 10,
) -> dict[str, list[dict[str, Any]]]:
    """Compute deterministic specialty rankings (zero-omission additive views):
    1. ZERO_TRANSIT_TOP5: Zero pending transit/entry/self-transfer visa warnings ('⚠').
    2. CHECKED_BAG_TOP5: Free checked baggage included across ALL tickets in the itinerary.
    3. CITY_BEST_TOP10: Best itinerary per distinct hub airport (auto-symmetric: destination airport on
       forward/RT regional sweeps, origin airport on reverse regional sweeps; omitted on single-pair routes).

    Filters eligible candidates BEFORE flight_set_key dedup so checked-bag / L3 variants on the same
    flight set are never shadowed by bare-fare OTA winners from the main board.
    """
    price_basis = str(config.get("price_basis") or "TICKET_TOTAL").upper()
    direct_cfg = config.get("direct_airline_preference") or {}
    max_diff_cny = Decimal(str(direct_cfg.get("highlight_if_diff_lte_cny", 100)))
    max_diff_pct = Decimal(str(direct_cfg.get("highlight_if_diff_lte_pct", 2.0)))

    eligible = [e for e in evaluated if e["eligible"]]
    fset_sources, leg_sources, leg_phys_sources, leg_phys_prices, it_phys_prices = _build_cross_source_index(eligible)

    def _dedup_ranked(subset: list[dict[str, Any]]) -> list[dict[str, Any]]:
        winners: list[dict[str, Any]] = []
        for g in _group_dedup_buckets(subset):
            w = _dedup_and_annotate_group(g, price_basis, max_diff_cny, max_diff_pct, mark_losers=False)
            _apply_dual_source_badge(w, fset_sources, leg_sources, leg_phys_sources, leg_phys_prices, it_phys_prices)
            winners.append(w)
        winners.sort(key=lambda x: _rank_sort_key(x, price_basis))
        return winners

    def _build_top(subset: list[dict[str, Any]], cap: int = top_n) -> list[dict[str, Any]]:
        winners = _dedup_ranked(subset)
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(winners[: int(cap)], start=1):
            rec = dict(item)
            rec["rank"] = idx
            out.append(rec)
        return out

    def _build_city_best(subset: list[dict[str, Any]], cap: int = city_top_n) -> list[dict[str, Any]]:
        winners = _dedup_ranked(subset)
        if not winners:
            return []

        def _leg0_ends(it: dict[str, Any]) -> tuple[str, str]:
            lgs = it.get("legs") or []
            if not lgs:
                return "", ""
            segs = lgs[0].get("segments") or []
            if not segs:
                return "", ""
            return (
                str(segs[0].get("dep_iata") or "").strip().upper(),
                str(segs[-1].get("arr_iata") or "").strip().upper(),
            )

        dep_airports: set[str] = set()
        arr_airports: set[str] = set()
        ends_cache: list[tuple[str, str]] = []
        for w in winners:
            dep_a, arr_a = _leg0_ends(w)
            ends_cache.append((dep_a, arr_a))
            if dep_a:
                dep_airports.add(dep_a)
            if arr_a:
                arr_airports.add(arr_a)
        # Auto-symmetric hub axis: reverse regional sweeps diversify by origin airport; forward/RT diversify by dest airport.
        # Keep every distinct airport separate (never merge co-city airports like LHR/LGW or MXP/BGY!).
        use_origin_axis = len(dep_airports) > len(arr_airports)
        diverse_pool = dep_airports if use_origin_axis else arr_airports
        if len(diverse_pool) < 2:
            return []
        seen_hubs: set[str] = set()
        out: list[dict[str, Any]] = []
        for w, (dep_a, arr_a) in zip(winners, ends_cache):
            hub = dep_a if use_origin_axis else arr_a
            if not hub or hub in seen_hubs:
                continue
            seen_hubs.add(hub)
            rec = dict(w)
            rec["rank"] = len(out) + 1
            out.append(rec)
            if len(out) >= int(cap):
                break
        return out

    zero_transit = _build_top([e for e in eligible if not has_pending_transit_visa(e)])
    checked_bag = _build_top([e for e in eligible if has_checked_baggage_included(e)])
    city_best = _build_city_best(eligible, cap=city_top_n)
    out_specs: dict[str, list[dict[str, Any]]] = {
        "ZERO_TRANSIT_TOP5": zero_transit,
        "CHECKED_BAG_TOP5": checked_bag,
    }
    if city_best:
        out_specs["CITY_BEST_TOP10"] = city_best
    return out_specs


CURRENCY_SYMBOLS: dict[str, str] = {
    "CNY": "¥",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "HKD": "HK$",
    "SGD": "S$",
    "AUD": "A$",
    "CAD": "C$",
    "KRW": "₩",
    "CHF": "CHF ",
    "THB": "฿",
    "TWD": "NT$",
}


def resolve_display_currency(
    display_currency: str | None,
    fx_snapshot: dict[str, FxRate] | None = None,
) -> tuple[str, Decimal, str]:
    """Resolve requested display currency into (effective_ccy, cny_per_unit_rate, symbol).

    Canonical ledger values remain exact CNY. To convert CNY -> display_currency, divide CNY by `cny_per_unit_rate`.
    If a non-CNY currency lacks an official rate in `fx_snapshot`, falls back honestly to CNY (rate=1).
    """
    req = str(display_currency or "CNY").strip().upper() or "CNY"
    if req == "CNY":
        return ("CNY", Decimal("1"), CURRENCY_SYMBOLS["CNY"])
    if fx_snapshot and req in fx_snapshot:
        r = _safe_decimal(fx_snapshot[req].rate_to_cny)
        if r is not None and r > 0:
            return (req, r, CURRENCY_SYMBOLS.get(req, f"{req} "))
    return ("CNY", Decimal("1"), CURRENCY_SYMBOLS["CNY"])


def convert_cny_to_display(
    amount_cny: str | Decimal | float | int | None,
    display_currency: str | None = "CNY",
    fx_snapshot: dict[str, FxRate] | None = None,
) -> Decimal | None:
    """Convert a canonical CNY amount into `display_currency` using exact Decimal division."""
    dec = _safe_decimal(amount_cny)
    if dec is None:
        return None
    eff_ccy, rate, _ = resolve_display_currency(display_currency, fx_snapshot)
    if eff_ccy == "CNY" or rate == Decimal("1"):
        return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    q = Decimal("1") if eff_ccy in ("JPY", "KRW") else Decimal("0.01")
    return (dec / rate).quantize(q, rounding=ROUND_HALF_UP)


def format_display_money(
    amount_cny: str | Decimal | float | int | None,
    display_currency: str | None = "CNY",
    fx_snapshot: dict[str, FxRate] | None = None,
    *,
    decimals: int | None = 2,
) -> str:
    """Format a canonical CNY amount into `display_currency` with proper currency symbol."""
    conv = convert_cny_to_display(amount_cny, display_currency, fx_snapshot)
    if conv is None:
        return "N/A"
    eff_ccy, _, sym = resolve_display_currency(display_currency, fx_snapshot)
    eff_dec = 0 if eff_ccy in ("JPY", "KRW") else (2 if decimals is None else decimals)
    if eff_dec == 0:
        val_i = int(conv.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return f"{sym}{val_i:,}"
    return f"{sym}{float(conv):,.{eff_dec}f}"


_INLINE_CNY_RE = re.compile(r"(?:CNY\s*|¥\s*)(\d+(?:,\d{3})*(?:\.\d+)?)")


def localize_cny_text_to_currency(text: str, display_currency: str, fx_snapshot: dict[str, FxRate] | None) -> str:
    """Convert inline '¥1234.56' or 'CNY 1234.56' amounts inside prose/notes to display_currency when != CNY."""
    if not text:
        return text
    eff_ccy, _, _ = resolve_display_currency(display_currency, fx_snapshot)
    if eff_ccy == "CNY":
        return text

    def _repl(m: re.Match[str]) -> str:
        raw_num = m.group(1).replace(",", "")
        formatted = format_display_money(raw_num, eff_ccy, fx_snapshot)
        return formatted if formatted != "N/A" else m.group(0)

    return _INLINE_CNY_RE.sub(_repl, str(text))


def compose_smart_diy3(
    longhaul_outbounds: list[dict[str, Any]],
    longhaul_inbounds: list[dict[str, Any]],
    regional_hops: list[dict[str, Any]],
    *,
    co_city_groups: dict[str, list[str]] | None = None,
    min_self_minutes: int = 180,
    min_cross_minutes: int = 240,
    max_layover_hours: int = 28,
    max_diy3_pairs: int = 40,
    max_total_cny: float | None = None,
    approx_fx: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically stitch 3-ticket extreme-backpacker combinations (Smart DIY3):
    Long-haul intercontinental gateway + regional LCC short-haul hop (Ryanair/Wizz Air/Kiwi) + return leg.

    Validates exact UTC self-transfer / cross-airport buffer rules and prunes by approximate CNY lower bound
    so hidden deals missed by single-OTA engines surface cleanly with explicit DIY3 segment_indices.
    """
    if not regional_hops or not longhaul_outbounds or not longhaul_inbounds:
        return []
    airports = load_airports()
    fx_map = dict(approx_fx or {"CNY": 1.0, "EUR": 7.85, "USD": 7.25, "GBP": 9.15, "HKD": 0.93})
    try:
        for fk, fv in (load_baggage_fees().get("approx_fx_to_cny") or {}).items():
            fx_map.setdefault(str(fk).upper(), float(fv))
    except Exception:
        pass

    default_co_city: dict[str, list[str]] = {
        "LHR": ["LHR", "STN", "LTN", "LGW"],
        "LGW": ["LHR", "STN", "LTN", "LGW"],
        "STN": ["LHR", "STN", "LTN", "LGW"],
        "LTN": ["LHR", "STN", "LTN", "LGW"],
        "MXP": ["MXP", "BGY", "LIN"],
        "BGY": ["MXP", "BGY", "LIN"],
        "CDG": ["CDG", "ORY"],
        "ORY": ["CDG", "ORY"],
        "FRA": ["FRA", "HHN"],
        "IST": ["IST", "SAW"],
        "SAW": ["IST", "SAW"],
        "FCO": ["FCO", "CIA"],
        "PVG": ["PVG", "SHA"],
        "SHA": ["PVG", "SHA"],
        "NRT": ["NRT", "HND"],
        "HND": ["NRT", "HND"],
    }
    if co_city_groups:
        default_co_city.update(co_city_groups)

    def _ap_tz(code: str) -> str | None:
        rec = airports.get(code) if code else None
        return rec.get("tz") if rec else None

    def _approx_price(tks: list[dict[str, Any]]) -> float:
        tot = 0.0
        for tk in tks:
            try:
                p = float(tk.get("price_orig") or 0)
            except Exception:
                return 1e12
            c = str(tk.get("currency") or "CNY").strip().upper()
            tot += p * fx_map.get(c, 7.5)
        return tot if tot > 0 else 1e12

    def _prep_leg(obj: dict[str, Any], idx_fb: int, prefix: str) -> dict[str, Any] | None:
        raw_segs = obj.get("segments")
        if not raw_segs and isinstance(obj.get("legs"), list) and obj["legs"]:
            raw_segs = (obj["legs"][0] or {}).get("segments")
        segs = list(raw_segs or [])
        tks = list(obj.get("tickets") or ([obj["ticket"]] if obj.get("ticket") else []))
        if not segs or not tks:
            return None
        dep_i = str(segs[0].get("dep_iata") or "").strip().upper()
        arr_i = str(segs[-1].get("arr_iata") or "").strip().upper()
        try:
            dep_u = parse_dt_to_utc(str(segs[0]["dep_local"]), segs[0].get("dep_tz") or _ap_tz(dep_i))
            arr_u = parse_dt_to_utc(str(segs[-1]["arr_local"]), segs[-1].get("arr_tz") or _ap_tz(arr_i))
        except Exception:
            return None
        return {
            "id": str(obj.get("id") or obj.get("itinerary_id") or f"{prefix}{idx_fb + 1}"),
            "coverage_unit": str(obj.get("coverage_unit") or ""),
            "segments": segs,
            "tickets": tks,
            "dep_iata": dep_i,
            "arr_iata": arr_i,
            "dep_utc": dep_u,
            "arr_utc": arr_u,
            "price_cny": _approx_price(tks),
            "visa_status": str(obj.get("visa_status") or "OK").strip().upper(),
            "visa_note": str(obj.get("visa_note") or "").strip(),
        }

    p_outs = [x for i, o in enumerate(longhaul_outbounds) if (x := _prep_leg(o, i, "lo")) is not None]
    p_ins = [x for i, o in enumerate(longhaul_inbounds) if (x := _prep_leg(o, i, "li")) is not None]
    p_hops = [x for i, o in enumerate(regional_hops) if (x := _prep_leg(o, i, "rh")) is not None]
    if not p_outs or not p_ins or not p_hops:
        return []

    p_outs.sort(key=lambda x: x["price_cny"])
    p_ins.sort(key=lambda x: x["price_cny"])
    p_hops.sort(key=lambda x: x["price_cny"])

    hops_by_dep: dict[str, list[dict[str, Any]]] = {}
    hops_by_arr: dict[str, list[dict[str, Any]]] = {}
    for hp in p_hops:
        hops_by_dep.setdefault(hp["dep_iata"], []).append(hp)
        hops_by_arr.setdefault(hp["arr_iata"], []).append(hp)

    max_layover_m = max(min_cross_minutes, int(max_layover_hours) * 60)
    candidates: list[tuple[float, dict[str, Any]]] = []
    seen_sigs: set[tuple[str, ...]] = set()

    def _build_diy3(
        out_segs: list[dict[str, Any]],
        out_tks: list[dict[str, Any]],
        in_segs: list[dict[str, Any]],
        in_tks: list[dict[str, Any]],
        item_id: str,
        cov_u: str,
        v_notes: list[str],
        est_cny: float,
        v_statuses: list[str] | None = None,
    ) -> None:
        sig = tuple(
            f"{_norm_flight_no(s)}:{s.get('dep_iata')}:{s.get('arr_iata')}:{str(s.get('dep_local') or '')[:16]}"
            for s in (out_segs + in_segs)
        )
        if sig in seen_sigs:
            return
        seen_sigs.add(sig)
        n_o = len(out_segs)
        o_map = assign_segments_to_tickets([{"segments": out_segs}], out_tks)
        i_map = assign_segments_to_tickets([{"segments": in_segs}], in_tks)
        comb_tks: list[dict[str, Any]] = []
        for ti, tk in enumerate(out_tks):
            tc = dict(tk)
            tc["segment_indices"] = list(o_map[ti]) if ti < len(o_map) else list(range(n_o))
            comb_tks.append(tc)
        for ti, tk in enumerate(in_tks):
            tc = dict(tk)
            base_i = i_map[ti] if ti < len(i_map) else list(range(len(in_segs)))
            tc["segment_indices"] = [int(x) + n_o for x in base_i]
            comb_tks.append(tc)
        vs_set = {str(vs or "OK").strip().upper() for vs in (v_statuses or ["OK"])}
        eff_vs = "VISA_REQUIRED" if "VISA_REQUIRED" in vs_set else ("OK" if vs_set <= {"OK"} else "UNKNOWN")
        candidates.append(
            (
                est_cny,
                {
                    "itinerary_id": item_id,
                    "coverage_unit": cov_u,
                    "purchase_structure": f"DIY{len(comb_tks)}",
                    "is_optional_stopover": False,
                    "playable_minutes": None,
                    "risk_score": 3,
                    "visa_status": eff_vs,
                    "visa_note": " ; ".join(n for n in v_notes if n),
                    "visa_alt_tag": "",
                    "legs": [{"segments": out_segs}, {"segments": in_segs}],
                    "tickets": comb_tks,
                },
            )
        )

    # Type A: Long-haul Outbound -> Gateway G -> Regional LCC Hop (G -> Target) + Long-haul Inbound
    min_in_cny = p_ins[0]["price_cny"]
    for ob in p_outs[:16]:
        gw_apts = default_co_city.get(ob["arr_iata"], [ob["arr_iata"]])
        for dep_cand in gw_apts:
            for hp in hops_by_dep.get(dep_cand, [])[:8]:
                if hp["arr_iata"] == ob["dep_iata"]:
                    continue
                gap_m = int((hp["dep_utc"] - ob["arr_utc"]).total_seconds() // 60)
                is_cross = ob["arr_iata"] != hp["dep_iata"]
                req_m = min_cross_minutes if is_cross else min_self_minutes
                if not (req_m <= gap_m <= max_layover_m):
                    continue
                if max_total_cny is not None and (ob["price_cny"] + hp["price_cny"] + min_in_cny) > max_total_cny:
                    continue
                hp_segs = [dict(s) for s in hp["segments"]]
                hp_segs[0]["self_transfer"] = True
                stitched_out_segs = [dict(s) for s in ob["segments"]] + hp_segs
                n_ob = len(ob["segments"])
                ob_map = assign_segments_to_tickets([{"segments": ob["segments"]}], ob["tickets"])
                hp_map = assign_segments_to_tickets([{"segments": hp_segs}], hp["tickets"])
                stitched_out_tks: list[dict[str, Any]] = []
                for idx_t, tk in enumerate(ob["tickets"]):
                    tc = dict(tk)
                    tc["segment_indices"] = list(ob_map[idx_t]) if idx_t < len(ob_map) else list(range(n_ob))
                    stitched_out_tks.append(tc)
                for idx_t, tk in enumerate(hp["tickets"]):
                    tc = dict(tk)
                    base_h = hp_map[idx_t] if idx_t < len(hp_map) else list(range(len(hp_segs)))
                    tc["segment_indices"] = [int(x) + n_ob for x in base_h]
                    stitched_out_tks.append(tc)
                for ib in p_ins[:12]:
                    if ib["dep_utc"] <= hp["arr_utc"]:
                        continue
                    tot_est = ob["price_cny"] + hp["price_cny"] + ib["price_cny"]
                    if max_total_cny is not None and tot_est > max_total_cny:
                        continue
                    _build_diy3(
                        stitched_out_segs,
                        stitched_out_tks,
                        [dict(s) for s in ib["segments"]],
                        [dict(t) for t in ib["tickets"]],
                        f"diy3-out-{ob['id']}_{hp['id']}__{ib['id']}",
                        ob["coverage_unit"] or hp["coverage_unit"],
                        [ob["visa_note"], hp["visa_note"], ib["visa_note"]],
                        tot_est,
                        [ob["visa_status"], hp["visa_status"], ib["visa_status"]],
                    )

    # Type B: Long-haul Outbound + Regional LCC Feeder (Target -> Gateway G) -> Long-haul Inbound
    min_out_cny = p_outs[0]["price_cny"]
    for ib in p_ins[:16]:
        gw_apts = default_co_city.get(ib["dep_iata"], [ib["dep_iata"]])
        for arr_cand in gw_apts:
            for hp in hops_by_arr.get(arr_cand, [])[:8]:
                if hp["dep_iata"] == ib["arr_iata"]:
                    continue
                gap_m = int((ib["dep_utc"] - hp["arr_utc"]).total_seconds() // 60)
                is_cross = hp["arr_iata"] != ib["dep_iata"]
                req_m = min_cross_minutes if is_cross else min_self_minutes
                if not (req_m <= gap_m <= max_layover_m):
                    continue
                if max_total_cny is not None and (min_out_cny + hp["price_cny"] + ib["price_cny"]) > max_total_cny:
                    continue
                ib_segs = [dict(s) for s in ib["segments"]]
                ib_segs[0]["self_transfer"] = True
                stitched_in_segs = [dict(s) for s in hp["segments"]] + ib_segs
                n_hp = len(hp["segments"])
                hp_map = assign_segments_to_tickets([{"segments": hp["segments"]}], hp["tickets"])
                ib_map = assign_segments_to_tickets([{"segments": ib_segs}], ib["tickets"])
                stitched_in_tks: list[dict[str, Any]] = []
                for idx_t, tk in enumerate(hp["tickets"]):
                    tc = dict(tk)
                    tc["segment_indices"] = list(hp_map[idx_t]) if idx_t < len(hp_map) else list(range(n_hp))
                    stitched_in_tks.append(tc)
                for idx_t, tk in enumerate(ib["tickets"]):
                    tc = dict(tk)
                    base_ib = ib_map[idx_t] if idx_t < len(ib_map) else list(range(len(ib_segs)))
                    tc["segment_indices"] = [int(x) + n_hp for x in base_ib]
                    stitched_in_tks.append(tc)
                for ob in p_outs[:12]:
                    if hp["dep_utc"] <= ob["arr_utc"]:
                        continue
                    tot_est = ob["price_cny"] + hp["price_cny"] + ib["price_cny"]
                    if max_total_cny is not None and tot_est > max_total_cny:
                        continue
                    _build_diy3(
                        [dict(s) for s in ob["segments"]],
                        [dict(t) for t in ob["tickets"]],
                        stitched_in_segs,
                        stitched_in_tks,
                        f"diy3-in-{ob['id']}__{hp['id']}_{ib['id']}",
                        ib["coverage_unit"] or hp["coverage_unit"],
                        [ob["visa_note"], hp["visa_note"], ib["visa_note"]],
                        tot_est,
                        [ob["visa_status"], hp["visa_status"], ib["visa_status"]],
                    )

    candidates.sort(key=lambda pair: pair[0])
    return [item for _, item in candidates[: max(1, int(max_diy3_pairs))]]


def compose_open_jaw_itineraries(
    outbound_oneways: list[dict[str, Any]],
    inbound_oneways: list[dict[str, Any]],
    *,
    max_pairs: int = 80,
) -> list[dict[str, Any]]:
    """Deterministically compose open-jaw / split-ticket 2-leg itineraries from outbound + inbound one-way lists."""
    airports = load_airports()

    def _ap_tz(code: str) -> str | None:
        rec = airports.get(code) if code else None
        return rec.get("tz") if rec else None

    prepared_inbounds: list[tuple[int, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], Any, list[list[int]]]] = []
    for i_idx, ib in enumerate(inbound_oneways):
        i_segs = list(ib.get("segments") or [])
        i_tks = list(ib.get("tickets") or ([ib["ticket"]] if ib.get("ticket") else []))
        if not i_segs or not i_tks:
            continue
        i_first = i_segs[0]
        i_code = str(i_first.get("dep_iata") or "").strip().upper()
        try:
            i_dep_utc = parse_dt_to_utc(
                str(i_first["dep_local"]),
                i_first.get("dep_tz") or _ap_tz(i_code),
            )
        except Exception:
            continue
        i_map = assign_segments_to_tickets([{"segments": i_segs}], i_tks)
        prepared_inbounds.append((i_idx, ib, i_segs, i_tks, i_dep_utc, i_map))

    composed: list[dict[str, Any]] = []
    for o_idx, ob in enumerate(outbound_oneways):
        o_segs = list(ob.get("segments") or [])
        o_tks = list(ob.get("tickets") or ([ob["ticket"]] if ob.get("ticket") else []))
        if not o_segs or not o_tks:
            continue
        o_last = o_segs[-1]
        o_code = str(o_last.get("arr_iata") or "").strip().upper()
        try:
            o_arr_utc = parse_dt_to_utc(
                str(o_last["arr_local"]),
                o_last.get("arr_tz") or _ap_tz(o_code),
            )
        except Exception:
            continue

        n_o = len(o_segs)
        o_map = assign_segments_to_tickets([{"segments": o_segs}], o_tks)

        for i_idx, ib, i_segs, i_tks, i_dep_utc, i_map in prepared_inbounds:
            if i_dep_utc <= o_arr_utc:
                continue

            # Re-index segment_indices cleanly across combined legs using assign_segments_to_tickets (supports >=2 tickets per one-way!)
            combined_tickets: list[dict[str, Any]] = []
            for t_i, tk in enumerate(o_tks):
                tk_copy = dict(tk)
                tk_copy["segment_indices"] = list(o_map[t_i]) if t_i < len(o_map) else list(range(n_o))
                combined_tickets.append(tk_copy)
            for t_i, tk in enumerate(i_tks):
                tk_copy = dict(tk)
                base_i = i_map[t_i] if t_i < len(i_map) else list(range(len(i_segs)))
                tk_copy["segment_indices"] = [int(x) + n_o for x in base_i]
                combined_tickets.append(tk_copy)

            ob_id = str(ob.get("id") or f"out{o_idx + 1}")
            ib_id = str(ib.get("id") or f"in{i_idx + 1}")
            v_statuses = {str(ob.get("visa_status") or "OK").upper(), str(ib.get("visa_status") or "OK").upper()}
            visa_status = "VISA_REQUIRED" if "VISA_REQUIRED" in v_statuses else ("UNKNOWN" if "UNKNOWN" in v_statuses else "OK")
            v_notes = [s for s in (str(ob.get("visa_note") or "").strip(), str(ib.get("visa_note") or "").strip()) if s]
            alt_tag = str(ob.get("visa_alt_tag") or ib.get("visa_alt_tag") or "").strip()
            combined_extras = list(ob.get("required_extras") or []) + list(ib.get("required_extras") or [])
            total_tks = len(combined_tickets)
            comp_item: dict[str, Any] = {
                "itinerary_id": f"oj-{ob_id}__{ib_id}",
                "coverage_unit": str(ob.get("coverage_unit") or ib.get("coverage_unit") or ""),
                "purchase_structure": f"DIY{total_tks}",
                "is_optional_stopover": bool(ob.get("is_optional_stopover") or ib.get("is_optional_stopover")),
                "playable_minutes": int(ob.get("playable_minutes") or 0) + int(ib.get("playable_minutes") or 0) or None,
                "risk_score": max(int(ob.get("risk_score", 1)), int(ib.get("risk_score", 1))) + 1,
                "visa_status": visa_status,
                "visa_note": " ; ".join(v_notes),
                "visa_alt_tag": alt_tag,
                "legs": [{"segments": o_segs}, {"segments": i_segs}],
                "tickets": combined_tickets,
            }
            if combined_extras:
                comp_item["required_extras"] = combined_extras
            composed.append(comp_item)
            if len(composed) >= int(max_pairs):
                return composed
    return composed


def plan_coverage_units(
    all_units: list[str],
    completed_in_cycle: set[str],
    mandatory_units: set[str],
    *,
    remaining_runs_including_current: int = 1,
    coverage_mode: str = "SMART",
) -> dict[str, Any]:
    """Compute per-run coverage plan matching Section 05 ceil(remaining_gaps / remaining_runs)."""
    mode = coverage_mode.upper()
    ordered_all = list(dict.fromkeys(all_units))
    if mode == "FULL":
        return {
            "mode": "FULL",
            "planned_units": ordered_all,
            "mandatory_count": len([u for u in ordered_all if u in mandatory_units]),
            "gap_quota": len([u for u in ordered_all if u not in completed_in_cycle]),
            "total_pool": len(ordered_all),
        }

    remaining_runs = max(1, int(remaining_runs_including_current))
    remaining_gaps = [u for u in ordered_all if u not in completed_in_cycle]
    gap_quota = math.ceil(len(remaining_gaps) / remaining_runs) if remaining_gaps else 0

    planned: list[str] = []
    # 1. Mandatory units always included
    for u in ordered_all:
        if u in mandatory_units and u not in planned:
            planned.append(u)
    # 2. Fill remaining gaps up to at least gap_quota
    gaps_covered = sum(1 for u in planned if u in remaining_gaps)
    for u in remaining_gaps:
        if gaps_covered >= gap_quota:
            break
        if u not in planned:
            planned.append(u)
            gaps_covered += 1

    return {
        "mode": "SMART",
        "planned_units": planned,
        "mandatory_count": len([u for u in planned if u in mandatory_units]),
        "remaining_gaps_before_run": len(remaining_gaps),
        "remaining_runs_including_current": remaining_runs,
        "min_gap_quota": gap_quota,
        "gaps_scheduled": gaps_covered,
        "total_pool": len(ordered_all),
    }


def _zh_to_en_country_name(zh_name: str) -> str:
    """Resolve Chinese country label to ISO-2 or concise English name for bilingual output."""
    common = {
        "中国内地": "China", "中国香港": "Hong Kong", "中国澳门": "Macau", "中国台湾": "Taiwan",
        "美国": "US", "加拿大": "Canada", "英国": "UK", "英": "UK", "法国": "France", "德国": "Germany",
        "西班牙": "Spain", "意大利": "Italy", "荷兰": "Netherlands", "瑞士": "Switzerland",
        "日本": "Japan", "韩国": "South Korea", "新加坡": "Singapore", "澳大利亚": "Australia",
        "新西兰": "New Zealand", "土耳其": "Turkey", "阿联酋": "UAE", "卡塔尔": "Qatar",
        "沙特阿拉伯": "Saudi Arabia", "吉尔吉斯斯坦": "Kyrgyzstan", "越南": "Vietnam",
        "菲律宾": "Philippines", "申根": "Schengen", "波多黎各": "Puerto Rico",
        "爱尔兰": "Ireland", "白俄罗斯": "Belarus", "俄罗斯": "Russia", "捷克": "Czechia", "奥地利": "Austria",
        "波兰": "Poland", "希腊": "Greece", "葡萄牙": "Portugal", "比利时": "Belgium",
        "阿尔及利亚": "Algeria", "巴西": "Brazil", "墨西哥": "Mexico", "泰国": "Thailand",
        "刚果(金)": "DR Congo", "刚果(布)": "Republic of the Congo",
    }
    key = zh_name.strip()
    if key in common:
        return common[key]
    for cc, rec in (load_visa_policy().get("countries") or {}).items():
        if isinstance(rec, dict) and str(rec.get("name_zh") or "").strip() == key:
            return cc
    return key


def _translate_zh_geo_tokens(text: str) -> str:
    """Translate embedded Chinese passport/country labels inside parenthesized visa notes (longest-match first)."""
    out = text
    out = out.replace("护照", " passport").replace("入境", " entry")
    mapping: dict[str, str] = {
        "中国内地": "China", "中国香港": "Hong Kong", "中国澳门": "Macau", "中国台湾": "Taiwan",
        "美国": "US", "加拿大": "Canada", "英国": "UK", "法国": "France", "德国": "Germany",
        "西班牙": "Spain", "意大利": "Italy", "荷兰": "Netherlands", "瑞士": "Switzerland",
        "日本": "Japan", "韩国": "South Korea", "新加坡": "Singapore", "澳大利亚": "Australia",
        "新西兰": "New Zealand", "土耳其": "Turkey", "阿联酋": "UAE", "卡塔尔": "Qatar",
        "沙特阿拉伯": "Saudi Arabia", "吉尔吉斯斯坦": "Kyrgyzstan", "越南": "Vietnam",
        "菲律宾": "Philippines", "申根": "Schengen", "波多黎各": "Puerto Rico",
        "爱尔兰": "Ireland", "白俄罗斯": "Belarus", "俄罗斯": "Russia", "捷克": "Czechia", "奥地利": "Austria",
        "波兰": "Poland", "希腊": "Greece", "葡萄牙": "Portugal", "比利时": "Belgium",
        "阿尔及利亚": "Algeria", "巴西": "Brazil", "墨西哥": "Mexico", "泰国": "Thailand",
        "刚果(金)": "DR Congo", "刚果(布)": "Republic of the Congo",
    }
    for cc, rec in (load_visa_policy().get("countries") or {}).items():
        if isinstance(rec, dict):
            nm = str(rec.get("name_zh") or "").strip()
            if nm and nm not in mapping:
                mapping[nm] = cc
    for zh_k, en_v in sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True):
        if zh_k in out:
            out = out.replace(zh_k, en_v)
    return re.sub(r"\s+", " ", out).strip()


def localize_visa_note(note: str, lang: str = "zh") -> str:
    """Translate structured Chinese visa alerts to crisp English when lang == 'en' (no-op for 'zh')."""
    if not note or str(lang or "zh").strip().lower() != "en":
        return note
    out_parts: list[str] = []
    for raw in note.split(" ; "):
        part = raw.strip()
        if not part:
            continue
        p = part
        p = re.sub(r"⚠排除机场\(([^)]+)\)", r"⚠ Excluded airport (\1)", p)
        p = re.sub(r"⚠跨机场换场需电子授权\(([^·]+)·([^)]+)\)", r"⚠ \1 required for airport swap (\2)", p)
        p = re.sub(r"⚠自转入境需电子授权\(([^·]+)·([^)]+)\)", r"⚠ \1 required for self-transfer (\2)", p)
        p = re.sub(r"⚠双申根中转需电子授权\(([^·]+)·([^)]+)\)", r"⚠ \1 required for double-Schengen transit (\2)", p)
        p = re.sub(r"⚠境内中转需电子授权\(([^·]+)·([^)]+)\)", r"⚠ \1 required for domestic hop (\2)", p)
        p = re.sub(r"⚠过境需电子授权\(([^·]+)·([^)]+)\)", r"⚠ \1 required for transit (\2)", p)
        p = re.sub(r"目的地电子授权\(([^·]+)·([^)]+)\)", r"Destination authorization: \1 (\2)", p)
        p = re.sub(r"⚠伦敦跨机场需英签\(([^)]+)\)", r"⚠ UK visa required for London airport swap (\1)", p)
        p = re.sub(r"⚠跨机场需英签\(([^)]+)\)", r"⚠ UK visa required for airport swap (\1)", p)
        p = re.sub(r"⚠跨机场入境需申根签\(([^)]+)\)", r"⚠ Schengen visa required for airport swap (\1)", p)
        p = re.sub(r"⚠自转入境需英签\(([^)]+)\)", r"⚠ UK visa required for self-transfer (\1)", p)
        p = re.sub(r"⚠自转入境需越签\(([^)]+)\)", r"⚠ Vietnam visa required for self-transfer (\1)", p)
        p = re.sub(r"⚠自转入境需吉尔吉斯斯坦签\(([^)]+)\)", r"⚠ Kyrgyzstan visa required for self-transfer (\1)", p)
        p = re.sub(r"⚠自转入境核申根签\(([^)]+)\)", r"⚠ Verify Schengen visa for self-transfer (\1)", p)
        p = re.sub(r"⚠核实英签过境豁免\(([^)]+)\)", r"⚠ Verify UK DATV transit exemption (\1)", p)
        p = re.sub(r"⚠核实阿尔及尔过境规定\(([^)]+)\)", r"⚠ Verify Algiers transit rules (\1)", p)
        p = re.sub(r"⚠过境需澳大利亚签\(([^)]+)\)", r"⚠ Australia transit visa required (\1)", p)
        p = re.sub(r"⚠核实经台转机规定\(([^)]+)\)", r"⚠ Verify Taiwan transit rules (\1)", p)
        p = re.sub(r"⚠自转/换场需入台证\(([^)]+)\)", r"⚠ Taiwan entry permit required for self-transfer (\1)", p)
        _cn_tok = r"(?:刚果\([金布]\)|[^签电落(]+)"
        p = re.sub(
            rf"⚠多签区需({_cn_tok})(?:电子签/落地签|电子签|落地签|签证|签)\(([^)]+)入境\)",
            lambda m: f"⚠ Multi-regime trip requires {_zh_to_en_country_name(m.group(1))} entry visa ({m.group(2)})",
            p,
        )
        p = re.sub(
            rf"⚠需({_cn_tok})(?:电子签/落地签|电子签|落地签|签证|签)\(([^)]+)入境\)",
            lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} entry visa required ({m.group(2)})",
            p,
        )
        p = re.sub(r"⚠自转入境需港澳通行证\(([^)]+?)(?:入境)?\)", r"⚠ HK/Macau Travel Permit required for self-transfer (\1)", p)
        p = re.sub(r"⚠多签区需港澳通行证\(([^)]+?)(?:入境)?\)", r"⚠ Multi-regime trip requires HK/Macau Travel Permit (\1)", p)
        p = re.sub(r"⚠需港澳通行证\(([^)]+?)(?:入境)?\)", r"⚠ HK/Macau Travel Permit required (\1)", p)
        p = re.sub(r"⚠双申根中转需申根签\(([^)]+)\)", r"⚠ Schengen visa required for double-Schengen transit (\1)", p)
        p = re.sub(r"⚠未知机场国籍核签\(([^)]+)\)", r"⚠ Unknown airport country — verify visa (\1)", p)
        p = re.sub(r"⚠未知目的地国籍核签\(([^)]+)\)", r"⚠ Unknown destination country — verify visa (\1)", p)
        p = re.sub(rf"⚠过境需({_cn_tok})签\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} transit visa required ({m.group(2)})", p)
        p = re.sub(rf"⚠需({_cn_tok})签\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} visa required ({m.group(2)})", p)
        p = re.sub(r"⚠核实((?:刚果\([金布]\)|[^过(]+))过境规定\(([^)]+)\)", lambda m: f"⚠ Verify {_zh_to_en_country_name(m.group(1))} transit rules ({m.group(2)})", p)
        p = re.sub(r"⚠过境核实\(([^·]+)·([^，)]+)，出关/重挂需([^)]+)\)", lambda m: f"⚠ Verify transit at {_zh_to_en_country_name(m.group(1))} ({m.group(2)}; visa needed if exiting/re-checking)", p)
        p = re.sub(rf"⚠自转入境需({_cn_tok})(?:电子签/落地签|电子签|落地签|签)\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} entry visa required for self-transfer ({m.group(2)})", p)
        p = re.sub(rf"⚠跨机场需({_cn_tok})(?:电子签/落地签|电子签|落地签|签)\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} visa required for airport swap ({m.group(2)})", p)
        p = re.sub(rf"⚠境内中转入境需({_cn_tok})(?:电子签/落地签|电子签|落地签|签)\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} entry visa required for domestic hop ({m.group(2)})", p)
        p = re.sub(rf"⚠跨国换场需({_cn_tok})(?:电子签/落地签|电子签|落地签|签)\(([^)]+)\)", lambda m: f"⚠ {_zh_to_en_country_name(m.group(1))} visa required for cross-border swap ({m.group(2)})", p)
        _kind_map = {
            "跨机场换场": "airport swap",
            "自转入境": "self-transfer",
            "境内中转入境": "domestic hop",
            "双申根中转": "double-Schengen transit",
            "跨国换场": "cross-border swap",
            "过境按": "transit",
        }
        p = re.sub(
            r"⚠(跨机场换场|自转入境|境内中转入境|双申根中转|跨国换场|过境按)(.*?)核签\((.+)\)$",
            lambda m: f"⚠ Verify {_kind_map.get(m.group(1), 'transit')} visa ({_translate_zh_geo_tokens(m.group(3))})",
            p,
        )
        p = re.sub(
            r"目的地按(.*?)核签\(([^·]+)·(.+)\)$",
            lambda m: f"Verify destination visa for {_translate_zh_geo_tokens(m.group(1))} ({_zh_to_en_country_name(m.group(2))} · {m.group(3)})",
            p,
        )
        p = re.sub(r"目的地需港澳通行证\(([^)]+)\)", r"Destination requires HK/Macau Travel Permit (\1)", p)
        p = re.sub(r"目的地需申根签\(([^)]+)\)", r"Destination requires Schengen visa (\1)", p)
        p = re.sub(rf"目的地需({_cn_tok})(?:电子签/落地签|电子签|落地签|签证|签)\(([^)]+)\)", lambda m: f"Destination requires {_zh_to_en_country_name(m.group(1))} visa ({m.group(2)})", p)
        p = re.sub(
            r"⚠中转行李非直挂·若托运需核实过境/入境签\(([^)]+)\)",
            r"⚠ Transit baggage re-check required (\1) — verify entry/transit visa if checking bags",
            p,
        )
        p = p.replace("如果有签证可备选", "Eligible if visa held")
        p = p.replace("甩尾弃程票", "Hidden-city ticket")
        p = p.replace("严禁托运行李", "checked baggage forbidden")
        p = p.replace("严禁托运", "no checked bag")
        p = p.replace("⚠需核实过境/入境签证", "⚠ Verify transit/entry visa")
        p = p.replace("｜", " | ")
        out_parts.append(p)
    return " ; ".join(out_parts)


def localize_structure_text(text: str, lang: str = "zh") -> str:
    """Translate compact Chinese itinerary/ticket structure & baggage phrases to crisp English when lang == 'en'."""
    if not text or str(lang or "zh").strip().lower() != "en":
        return text
    s = str(text)
    # 1. Exact long phrases FIRST (before any shorter substrings or punctuation replacements!)
    replacements = [
        ("⚠甩尾弃程票(Hidden-City·严禁托运行李/仅限随身个人小包)", "⚠ Hidden-City Ticket (checked baggage strictly forbidden; personal item only)"),
        ("⚠甩尾弃程票(Hidden-City): 票面终点非实际下机站，严禁办理托运行李且慎带大号登机箱防登机口强制托运", "⚠ Hidden-City Ticket: ticketed beyond your stop; checked baggage forbidden and avoid large carry-on"),
        ("⚠甩尾弃程票严禁托运行李(仅限随身个人小包)", "⚠ Hidden-City Ticket: checked baggage strictly forbidden (personal item only)"),
        ("⚠甩尾弃程票(严禁托运/标准登机箱)", "⚠ Hidden-City Ticket (no checked bag / no full-size roller)"),
        ("甩尾弃程票·严禁托运", "Hidden-City · No Checked Bag"),
        ("甩尾弃程票(严禁托运)", "Hidden-City (no checked bag)"),
        ("甩尾禁托运", "Hidden-City"),
        ("甩尾弃程票", "Hidden-City Ticket"),
        ("甩尾", "Hidden-City"),
        ("弃程", "Throwaway"),
        ("严禁托运行李", "checked baggage forbidden"),
        ("严禁托运", "no checked bag"),
        ("标准登机箱", "full-size carry-on"),
        ("仅限随身个人小包", "personal item only"),
        ("浏览器实盘卡片核验", "Browser card verified"),
        ("浏览器新发现低价", "Browser newly discovered fare"),
        ("⚠极端跨源低价(L3未跳价·仍较他源低", "⚠ Extreme Cross-Source Low Fare (L3 held, -"),
        ("·请留意航司实时验舱风险)", " below peers — monitor airline live ticketing)"),
        ("⚠疑似幽灵缓存价(较他源低", "⚠ Suspected Phantom Cache Fare (-"),
        ("·禁直接采信·优先L3验真)", " below peers — verify L3 before trusting)"),
        ("同机代码共享: ", "Codeshare same aircraft: "),
        ("%/差", "% / "),
        ("✓双源认证", "✓ Dual-Source Verified"),
        ("⚠部分单源", "⚠ Partial Single-Source"),
        ("⚠仅单源", "⚠ Single-Source Only"),
        ("已核:", "Verified: "),
        ("·未交叉核价", " · unverified"),
        ("段交叉核价", " leg(s) unverified"),
        ("·尚缺", " · "),
        ("仅1件随身小包（40×20×25cm，托运另购）", "1 personal item (40x20x25cm, checked bag extra)"),
        ("仅1件随身小包（40×30×20cm，托运另购）", "1 personal item (40x30x20cm, checked bag extra)"),
        ("含手提行李，无免费托运（托运另购）", "Carry-on included, no free checked bag (extra fee)"),
        ("（待L3核实重量）", " (verify weight at L3)"),
        ("件免费托运", " free checked bag(s)"),
        ("件托运", " checked bag(s)"),
        ("仅随身小包（待L3核实托运加价）", "Personal item only (verify checked bag fee at L3)"),
        ("未核实（待L3预订页确认）", "Unverified (confirm on L3 checkout)"),
        ("平台非联程打包", "OTA Self-Transfer Bundle"),
        ("平台分票打包", "OTA Split-Ticket Bundle"),
        ("1笔下单往返分票", "1 checkout split round-trip"),
        ("1笔下单", "1 checkout"),
        ("往返分票", "split round-trip"),
        ("含中转自转", "incl. self-transfer"),
        ("单一联程往返票", "Single Through Round-Trip"),
        ("单一联程开口程票", "Single Through Open-Jaw"),
        ("单一联程单程票", "Single Through One-Way"),
        ("单一联程多城票", "Single Through Multi-City"),
        ("单一单程直飞票", "Single Nonstop One-Way"),
        ("单一联程往返", "Single Through Round-Trip"),
        ("单一联程开口程", "Single Through Open-Jaw"),
        ("单一联程多城", "Single Through Multi-City"),
        ("单一联程单程", "Single Through One-Way"),
        ("单一单程直飞", "Single Nonstop One-Way"),
        ("单一联程票", "Single Through Ticket"),
        ("同城异场往返", "Same-City Alt-Airport Round-Trip"),
        ("同城往返", "Same-City Round-Trip"),
        ("异地回程开口", "Open-Jaw Return"),
        ("异地开口程", "Open-Jaw"),
        ("开口程往返", "Open-Jaw Round-Trip"),
        ("双源交集", "Dual Overlap"),
        ("无提醒", "No reminders"),
        ("往返整票", "Combined Round-Trip Ticket"),
        ("单程整票", "Single One-Way Ticket"),
        ("单票联程", "Single Through-Ticket"),
        ("分票拼接", "Separate tickets"),
        ("张独立票", " separate tickets"),
        ("张单独出票", " separate tickets"),
        ("张单独票", " separate tickets"),
        ("张整票", " combined tickets"),
        ("1张票", "1 ticket"),
        ("单独出票/需重挂", "separate tickets / re-check bags"),
        ("需换机场/重挂", "airport swap / re-check bags"),
        ("⚠跨机场自转等待", "⚠ Cross-airport self-transfer wait"),
        ("⚠自转等待", "⚠ Self-transfer wait"),
        ("跨机场换场等待", " cross-airport swap wait"),
        ("非联程自转等待", " self-transfer wait"),
        ("同票中转等待", " same-ticket layover"),
        ("终点落地", "Final arrival"),
        ("含官网直出分票", "Incl. airline-direct split"),
        ("同程官网直出", "Airline-direct"),
        ("官网直出", "Airline-direct"),
        ("同程L3已核", "L3 checkout-verified"),
        ("⚠L3实核中转需重托/二次值机", "⚠ L3-verified transit bag re-check/extra check-in required"),
        ("优先推荐直出", "direct recommended"),
        ("仅贵", "only +"),
        ("（价差", " (diff "),
        ("，差", ", diff "),
        ("仅手提，托运付费", "Carry-on only, checked bag extra"),
        ("（仅手提）", " (Carry-on only)"),
        ("(仅手提)", " (Carry-on only)"),
        ("仅手提", "Carry-on only"),
        ("不含免费托运(含手提)", "No free checked bag (carry-on incl.)"),
        ("不含免费托运", "No free checked bag"),
        ("无免费托运", "No free checked bag"),
        ("不含托运", "No checked bag"),
        ("仅随身小包", "Personal item only"),
        ("含免费托运行李+手提行李", "Free checked bag + carry-on incl."),
        ("含免费托运+手提", "Free checked bag + carry-on incl."),
        ("含托运行李+手提行李", "Checked bag + carry-on incl."),
        ("含托运行李", "Checked bag incl."),
        ("托运行李已含", "Checked bag incl."),
        ("免费托运行李", "free checked bag"),
        ("托运行李", "checked bag"),
        ("手提行李", "carry-on"),
        ("(含手提)", " (carry-on incl.)"),
        ("含手提", "carry-on incl."),
        ("托运另购", "checked bag extra"),
        ("免费托运", " free checked bag"),
        ("托运", " checked bag"),
        ("全程含", "Includes "),
        ("含联程", " incl. through-ticket"),
        ("含自转", " incl. self-transfer"),
        ("去程联程", "Outbound Through"),
        ("返程联程", "Return Through"),
        ("去程单独段", "Outbound Single Seg"),
        ("返程单独段", "Return Single Seg"),
        ("去程含自转", "Outbound incl. self-transfer"),
        ("返程含自转", "Return incl. self-transfer"),
        ("（开口程）", " (Open-Jaw)"),
        ("（往返）", " (Round-Trip)"),
        ("（单程）", " (One-Way)"),
        ("（多城）", " (Multi-City)"),
        ("(多城)", "(Multi-City)"),
        ("多城", "Multi-City"),
        ("开口程", "Open-Jaw"),
        ("分票", "split tickets"),
        ("单独出票", "Separate Ticket"),
        ("单独段", "Single Seg"),
        ("单独票", "Separate Ticket "),
        ("联程往返", "Through Round-Trip"),
        ("联程", " Through"),
        ("往返", "Round-Trip"),
        ("直飞", "Nonstop"),
        ("折合", "approx. "),
        ("航程", "Flight "),
        ("去程", "Outbound"),
        ("返程", "Return"),
        ("单程", "One-Way"),
        ("其余段", "Extra Leg"),
        ("待核", "TBD"),
        ("票#", "Ticket #"),
        ("共", "total "),
        ("含", "incl. "),
    ]
    for src, dst in replacements:
        s = s.replace(src, dst)
    # 2. Structural regexes for dynamic numbers/labels (e.g., 票1, 3段, 第3段, 2小时15分, 1件23kg)
    s = re.sub(r"第(\d+)段", r"Leg \1", s)
    s = re.sub(r"票(\d+)", r"Ticket \1", s)
    s = re.sub(r"(\d+)段", r"\1 seg(s)", s)
    s = re.sub(r"(\d+)\s*件\s*(\d+\s*kg)", r"\1x\2", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+)\s*件", r"\1pc", s)
    s = re.sub(r"(\d+)小时(\d+)分", r"\1h \2m", s)
    s = re.sub(r"(\d+)小时", r"\1h", s)
    # 3. Clean CJK punctuation last
    s = s.replace("【", "[").replace("】", "]").replace("（", " (").replace("）", ")").replace("｜", " | ").replace("；", "; ").replace("，", ", ")
    return s
