"""Zero-API-key concurrent fast-search engine (Google Flights Protobuf/RPC, Kiwi, Ryanair, Wizz Air).

Design principles:
- Pure Python stdlib (zero extra third-party dependencies, ultra-fast lazy import, tiny footprint).
- Serves as the 1-3s L0/L1 fast-discovery and flexible-calendar layer; results stay honestly tagged
  `DISCOVERED` so the browser subagent can focus on Trip.com complementarity and L3 checkout verification.
- Strictly respects anti-bot / CAPTCHA circuit breakers: NEVER attempts to solve or bypass challenges.
  When any provider returns a challenge, rate-limit, or error envelope, it records an explicit status
  (`BLOCKED_BY_CAPTCHA` / `UPSTREAM_CHALLENGE` / `TIMEOUT`) with a manual search URL and lets the
  remaining concurrent providers finish gracefully.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

GOOGLE_SHOPPING_RPC_URL = (
    "https://www.google.com/_/FlightsFrontendUi/data/"
    "travel.frontend.flights.FlightsFrontendService/GetShoppingResults"
)
GOOGLE_CALENDAR_RPC_URL = (
    "https://www.google.com/_/FlightsFrontendUi/data/"
    "travel.frontend.flights.FlightsFrontendService/GetCalendarGraph"
)
KIWI_MCP_URL = "https://mcp.kiwi.com"
RYANAIR_ONEWAY_URL = "https://services-api.ryanair.com/farfnd/v4/oneWayFares"
RYANAIR_ROUNDTRIP_URL = "https://services-api.ryanair.com/farfnd/v4/roundTripFares"
WIZZAIR_DEFAULT_VERSION = "29.33.0"
WIZZAIR_HOST = "https://be.wizzair.com"

_WIZZ_ACTIVE_VERSION: str | None = None

_CABIN_TO_GF: dict[str, int] = {
    "ECONOMY": 1,
    "PREMIUM_ECONOMY": 2,
    "BUSINESS": 3,
    "FIRST": 4,
}
_CABIN_TO_KIWI: dict[str, str] = {
    "ECONOMY": "M",
    "PREMIUM_ECONOMY": "W",
    "BUSINESS": "C",
    "FIRST": "F",
}
_CURRENCY_TO_GL: dict[str, str] = {
    "CNY": "CN",
    "USD": "US",
    "EUR": "DE",
    "GBP": "GB",
    "JPY": "JP",
    "HKD": "HK",
    "SGD": "SG",
    "AUD": "AU",
    "CAD": "CA",
}
_PROVIDER_ALIASES: dict[str, str] = {
    "google": "google",
    "google_flights": "google",
    "gf": "google",
    "kiwi": "kiwi",
    "kiwi.com": "kiwi",
    "ryanair": "ryanair",
    "fr": "ryanair",
    "wizz": "wizzair",
    "wizzair": "wizzair",
    "w6": "wizzair",
}

# Empirically benchmarked safe concurrency ceilings (live 24-airport sweep 2026-12-21):
# Kiwi MCP delivers 24/24 (100%) at <=8 workers and silently drops to 58% at 16 / 4% at 24.
DEFAULT_MAX_CONCURRENCY = 6
PROVIDER_MAX_CONCURRENCY: dict[str, int] = {
    "kiwi": 6,      # Safe default 6, hard ceiling 8 to avoid silent empty-list rate limiting
    "ryanair": 8,   # 12/12 in 0.48s at 8 workers
    "wizzair": 6,   # 8/8 in 0.72s at 8 workers
    "google": 2,    # Polite limit + immediate shared circuit-breaker on 403/429
}
PROVIDER_HARD_CEILING: dict[str, int] = {
    "kiwi": 8,
    "ryanair": 12,
    "wizzair": 8,
    "google": 2,
}

KIWI_EXPECTED_PARAMS: frozenset[str] = frozenset(
    {
        "flyFrom",
        "flyTo",
        "departureDate",
        "departureDateFlexDays",
        "departureDateTo",
        "returnDate",
        "returnDateFlexDays",
        "returnDateTo",
        "adults",
        "children",
        "infants",
        "cabinClass",
        "currency",
        "locale",
        "sort",
        "max_sector_stopovers",
        "select_airlines",
        "adults_hold_bags",
        "allow_self_transfer",
        "allow_overnight_stopovers",
        "allow_diff_airport_connection",
    }
)

UPSTREAM_ECOSYSTEM_REPOS: tuple[dict[str, str], ...] = (
    {"name": "fast-flights", "repo": "AWeirdDev/flights", "focus": "Google Flights Protobuf tfs / RPC"},
    {"name": "ryanair-py", "repo": "cohaolain/ryanair-py", "focus": "Ryanair farfnd/v4 API"},
    {"name": "fli", "repo": "punitarani/fli", "focus": "Google Flights batchexecute RPC & calendar"},
)

REGION_PRESETS: dict[str, list[str]] = {
    "SHANGHAI": ["PVG", "SHA"],
    "BEIJING": ["PEK", "PKX"],
    "CHENGDU": ["TFU", "CTU"],
    "GREATER_BAY": ["HKG", "CAN", "SZX"],
    "CN_HUBS": ["PVG", "SHA", "PEK", "PKX", "CAN", "SZX", "TFU", "CTU", "XMN", "HGH", "XIY", "CKG", "TAO", "HKG"],
    "LONDON": ["LHR", "LGW", "STN", "LTN"],
    "PARIS": ["CDG", "ORY"],
    "MILAN": ["MXP", "BGY", "LIN"],
    "TOKYO": ["NRT", "HND"],
    "SEOUL": ["ICN", "GMP"],
    "NEW_YORK": ["JFK", "EWR", "LGA"],
    "UK": ["LHR", "LGW", "STN", "MAN", "EDI"],
    "WEST_EUROPE": ["LHR", "CDG", "AMS", "FRA", "BRU", "DUB"],
    "SOUTH_EUROPE": ["MAD", "BCN", "FCO", "MXP", "ATH", "LIS", "VCE"],
    "MEDITERRANEAN": ["MAD", "BCN", "FCO", "MXP", "ATH", "LIS", "VCE"],
    "CENTRAL_EUROPE": ["FRA", "MUC", "PRG", "VIE", "BUD", "ZRH", "WAW"],
    "NORDIC": ["CPH", "ARN", "OSL", "HEL"],
    "SCHENGEN": ["MAD", "BCN", "CDG", "FRA", "AMS", "FCO", "MXP", "PRG", "VIE", "BUD", "ATH", "LIS", "WAW", "MUC", "ZRH", "CPH"],
    "EUROPE_CORE": ["MAD", "BCN", "LHR", "CDG", "FRA", "AMS", "FCO", "MXP", "PRG", "VIE", "BUD", "ATH", "IST", "LIS", "WAW", "MUC"],
    "EUROPE": [
        # 16 core gateways
        "MAD", "BCN", "LHR", "CDG", "FRA", "AMS", "FCO", "MXP",
        "PRG", "VIE", "BUD", "ATH", "IST", "LIS", "WAW", "MUC",
        # +12 CN-direct / Western / Nordic / Balkan gateways (28)
        "HEL", "BRU", "MAN", "BEG", "LGW", "CPH", "ARN", "OSL",
        "ZRH", "BER", "DUB", "VCE",
        # +8 Eastern / Southern / LCC bases (36)
        "OTP", "SOF", "SAW", "STN", "BGY", "OPO", "NAP", "EDI",
        # +3 secondary & Swiss gateways (39)
        "ORY", "GVA", "LTN",
    ],
    "EUROPE_GATEWAYS": ["LHR", "STN", "LTN", "IST", "BUD", "MXP", "BGY", "AMS", "FRA", "MAD", "BCN", "ATH", "WAW", "PRG", "VIE", "CDG", "FCO", "ORY", "GVA"],
    "JAPAN": ["NRT", "HND", "KIX", "FUK", "CTS"],
    "JP": ["NRT", "HND", "KIX", "FUK", "CTS"],
    "EAST_ASIA": ["NRT", "HND", "KIX", "ICN", "HKG", "TPE"],
    "SE_ASIA": ["SIN", "BKK", "KUL", "SGN", "HAN", "MNL", "DPS"],
    "GULF": ["DXB", "AUH", "DOH", "MCT", "BAH"],
    "AU_NZ": ["SYD", "MEL", "BNE", "AKL"],
    "US_WEST": ["LAX", "SFO", "SEA", "SAN", "LAS"],
    "US_EAST": ["JFK", "EWR", "BOS", "IAD", "MIA"],
    "NORTH_AMERICA": ["LAX", "SFO", "JFK", "YVR", "YYZ", "SEA", "ORD"],
}


_METRO_CITY_GROUPS: tuple[tuple[str, frozenset[str]], ...] = (
    ("Shanghai", frozenset({"PVG", "SHA"})),
    ("Beijing", frozenset({"PEK", "PKX"})),
    ("Chengdu", frozenset({"TFU", "CTU"})),
    ("Tokyo", frozenset({"NRT", "HND"})),
    ("Seoul", frozenset({"ICN", "GMP"})),
    ("London", frozenset({"LHR", "LGW", "STN", "LTN", "LCY"})),
    ("Paris", frozenset({"CDG", "ORY", "BVA"})),
    ("Milan", frozenset({"MXP", "BGY", "LIN"})),
    ("Rome", frozenset({"FCO", "CIA"})),
    ("Istanbul", frozenset({"IST", "SAW"})),
    ("New York", frozenset({"JFK", "EWR", "LGA"})),
    ("Taipei", frozenset({"TPE", "TSA"})),
)

# Trip.com all-airports city codes (applied ONLY on non-region pools <8 airports containing >=2 metro airports;
# NEVER collapses regional pools like EUROPE so LHR/LGW/MXP/BGY/IST/SAW stay 100% independent).
_TRIP_METRO_CITY_CODES: dict[str, str] = {
    "Shanghai": "SHA",
    "Beijing": "BJS",
    "Chengdu": "CTU",
    "Tokyo": "TYO",
    "Seoul": "SEL",
    "London": "LON",
    "Paris": "PAR",
    "Milan": "MIL",
    "Rome": "ROM",
    "Istanbul": "IST",
    "New York": "NYC",
    "Taipei": "TPE",
}

# Chrome-verified Google Flights city Freebase MIDs (strictly verified entries only to avoid broken tfs).
_GOOGLE_METRO_MIDS: dict[str, str] = {
    "Shanghai": "/m/06wjf",
}

# Case-insensitive single-airport city name -> exact 3-letter IATA aliases for safe Google Flights tfs encoding.
# Multi-airport metros without Chrome-verified MIDs (e.g. Beijing/Tokyo/Seoul/London) safely fall back to ?q=...
_GOOGLE_SINGLE_AIRPORT_CITY_ALIASES: dict[str, str] = {
    "hangzhou": "HGH",
    "nanjing": "NKG",
    "guangzhou": "CAN",
    "shenzhen": "SZX",
    "xiamen": "XMN",
    "hong kong": "HKG",
    "hongkong": "HKG",
    "chongqing": "CKG",
    "macau": "MFM",
    "macao": "MFM",
    "qingdao": "TAO",
    "xian": "XIY",
    "xi'an": "XIY",
    "singapore": "SIN",
    "fukuoka": "FUK",
    "busan": "PUS",
    "sapporo": "CTS",
    "manila": "MNL",
    "hanoi": "HAN",
    "ho chi minh city": "SGN",
    "kuala lumpur": "KUL",
    "sydney": "SYD",
    "melbourne": "MEL",
    "auckland": "AKL",
    "doha": "DOH",
    "abu dhabi": "AUH",
    "vancouver": "YVR",
    "munich": "MUC",
    "amsterdam": "AMS",
    "madrid": "MAD",
    "barcelona": "BCN",
    "zurich": "ZRH",
    "geneva": "GVA",
    "vienna": "VIE",
    "prague": "PRG",
    "budapest": "BUD",
    "athens": "ATH",
    "lisbon": "LIS",
    "helsinki": "HEL",
    "dublin": "DUB",
    "copenhagen": "CPH",
    "brussels": "BRU",
    "sofia": "SOF",
    "belgrade": "BEG",
    "porto": "OPO",
    "naples": "NAP",
    "edinburgh": "EDI",
    "manchester": "MAN",
}

# R1: Post-GF Targeted Trip.com hard caps & secondary pure-LCC auto-exclusion set (applied only on regional pools >12 hubs
# unless explicitly requested by user; zero impact on Kiwi / Ryanair / Wizz Air / Google Flights coverage).
TRIP_COM_SECONDARY_LCC_EXCLUSIONS: frozenset[str] = frozenset({
    "HHN", "BGY", "LTN", "STN", "TRF", "WMI", "TSF", "CRL",
})
TRIP_COM_MAX_HUBS: int = 20
TRIP_COM_MAX_TOTAL_VIEWS: int = 70

# R3: Google Flights 3-tier volume batching (eliminates 300-card starvation while keeping wave_audit gate as double safety).
GF_TIER1_MEGA_HUBS: frozenset[str] = frozenset({
    "LHR", "CDG", "FRA", "AMS", "MAD", "BCN", "FCO", "MXP", "IST", "MUC",
    "JFK", "EWR", "LAX", "SFO", "ORD", "NRT", "HND", "ICN", "HKG", "SIN",
    "DXB", "DOH", "SYD", "MEL", "PVG", "PEK", "PKX", "CAN", "BKK",
})
# Tier 3 is reserved for low-volume ultra-LCC / secondary dark-horse airports (incl. ORY, SOF);
# mid/high-volume hubs (EDI/OTP/OPO/NAP/BEG/SAW) stay in TIER2_MAJOR (3 hubs/batch).
GF_TIER3_SECONDARY_LCC_HUBS: frozenset[str] = frozenset({
    "STN", "LTN", "BGY", "ORY", "SOF",
    "HHN", "CRL", "WMI", "TRF", "TSF", "RDO", "CIA", "BVA", "NYO", "EIN",
    "GRO", "REU", "PIK", "KRK", "GDN", "KTW", "WRO", "POZ", "SKG", "MLA",
    "LCA", "TIA", "SJJ", "TGD", "SKP", "PRN", "CLJ", "IAS", "TSR", "VAR", "BOJ",
})


def compute_trip_com_hub_cap(
    pool_len: int,
    window_days: int,
    *,
    max_hubs: int = TRIP_COM_MAX_HUBS,
    max_views: int = TRIP_COM_MAX_TOTAL_VIEWS,
) -> int:
    """Compute post-GF Trip.com hub cap strictly enforcing <=TRIP_COM_MAX_HUBS (20) AND <=TRIP_COM_MAX_TOTAL_VIEWS (70)."""
    eff_max_hubs = min(TRIP_COM_MAX_HUBS, max(0, int(max_hubs)))
    eff_max_views = min(TRIP_COM_MAX_TOTAL_VIEWS, max(0, int(max_views)))
    if pool_len <= 0 or eff_max_hubs <= 0 or eff_max_views <= 0:
        return 0
    days = max(1, int(window_days or 1))
    view_cap = eff_max_views // days
    return min(int(pool_len), eff_max_hubs, view_cap)


_HTTP_CAPTCHA_NEG_RE = re.compile(
    r"(?:\b(?:no|not(?:\s+a)?|without|non)[\s-]+(?:re|h)?captcha\b|\bnot\s+(?:a\s+)?(?:bot\s+)?challenge\b|"
    r"\"?captcha_required\"?\s*[:=]\s*\"?(?:false|0|no|none|null)\b|非验证码|无人机验证|不是验证码)",
    re.IGNORECASE,
)
_HTTP_CAPTCHA_BODY_RE = re.compile(
    r"(?:g-recaptcha|h-captcha|cf-turnstile|challenges\.cloudflare\.com|/cdn-cgi/challenge-platform|"
    r"google\.com/sorry|unusual\s+traffic\s+from\s+your\s+computer|"
    r"px-captcha|perimeterx|datadome|geo\.captcha-delivery\.com|captcha-delivery|whaleguard|"
    r"\"?captcha_required\"?\s*[:=]\s*\"?(?:true|1|yes)\b|\"(?:error|code|status|type)\"\s*:\s*\"(?:re|h)?captcha(?:_required)?\"|"
    r"please\s+(?:solve|complete)\s+(?:the\s+)?(?:re|h)?captcha|(?:solve|complete)\s+(?:the\s+)?(?:re|h)?captcha|"
    r"(?:please\s+)?(?:verify|confirm|prove)\s+(?:that\s+)?you(?:'re|\s+are)\s+(?:a\s+)?human|"
    r"human\s+verification|are\s+you\s+a\s+robot|bot\s+verification|recaptcha/api\.js|"
    r"人机验证|滑块验证|滑动验证|点选验证|安全验证|验证您是真人)",
    re.IGNORECASE,
)


def _body_has_captcha_challenge(body: bytes | str) -> str:
    """Return matched challenge signature when an HTTP response body contains a real CAPTCHA/anti-bot page.
    Scans the FULL received body (no 32KB truncation), unescapes JSON-embedded quotes (e.g. MCP content[].text),
    and excludes explicit negation prose / false boolean flags."""
    if not body:
        return ""
    txt = body.decode("utf-8", errors="ignore") if isinstance(body, (bytes, bytearray)) else str(body)
    txt_norm = txt.replace('\\"', '"').replace("\\'", "'")
    cleaned = _HTTP_CAPTCHA_NEG_RE.sub("", txt_norm)
    m = _HTTP_CAPTCHA_BODY_RE.search(cleaned)
    return m.group(0) if m else ""


def _distinct_metro_groups(iatas: list[str]) -> list[str]:
    """Map airport codes to distinct metro-group identifiers so multi-airport cities count as 1 city."""
    out_m: list[str] = []
    for raw_c in iatas:
        c = str(raw_c or "").strip().upper()
        if not c:
            continue
        grp = c
        for metro_name, members in _METRO_CITY_GROUPS:
            if c in members:
                grp = f"METRO:{metro_name}"
                break
        if grp not in out_m:
            out_m.append(grp)
    return out_m


def _is_single_city_or_airport(iatas: list[str]) -> bool:
    clean = [str(x or "").strip().upper() for x in iatas if str(x or "").strip()]
    if len(clean) <= 1:
        return True
    return len(_distinct_metro_groups(clean)) <= 1


def _is_reverse_regional_pool(base_origs: list[str], base_dests: list[str]) -> bool:
    """True when origins form a multi-city/regional pool (e.g. NORDIC 4 hubs, NORTH_AMERICA 7 hubs, EUROPE 39 hubs)
    and destinations are a single-city anchor or strictly smaller city pool (symmetric for one-way and round-trip)."""
    o_clean = [str(x or "").strip().upper() for x in base_origs if str(x or "").strip()]
    d_clean = [str(x or "").strip().upper() for x in base_dests if str(x or "").strip()]
    if not o_clean or not d_clean:
        return False
    o_metros = _distinct_metro_groups(o_clean)
    d_metros = _distinct_metro_groups(d_clean)
    if len(o_metros) <= 1:
        return False
    if len(d_metros) == 1 and len(o_metros) >= 2:
        return True
    return len(o_metros) >= 4 and len(o_metros) > len(d_metros)


def _extract_longest_trunk_sig(segs_x: list[dict[str, Any]], *, reverse: bool) -> str:
    """Identify the longest/intercontinental trunk segment flight signature for single-trunk feeder diversity capping."""
    import math
    from time_gate import airport_tz, parse_dt_to_utc

    if not segs_x:
        return ""

    def _seg_dur_m(seg_x: dict[str, Any]) -> float:
        d_raw = seg_x.get("duration_min")
        if d_raw is not None and not isinstance(d_raw, bool):
            try:
                d_val = float(d_raw)
                if math.isfinite(d_val) and d_val > 0:
                    return d_val
            except Exception:
                pass
        dep_s = str(seg_x.get("dep_local") or seg_x.get("dep") or seg_x.get("dep_time") or "").strip()
        arr_s = str(seg_x.get("arr_local") or seg_x.get("arr") or seg_x.get("arr_time") or "").strip()
        if dep_s and arr_s:
            try:
                d_ap = str(seg_x.get("dep_iata") or seg_x.get("origin") or seg_x.get("from") or "").strip().upper()
                a_ap = str(seg_x.get("arr_iata") or seg_x.get("dest") or seg_x.get("destination") or seg_x.get("to") or "").strip().upper()
                d_tz = str(seg_x.get("dep_tz") or "").strip() or (airport_tz(d_ap) if d_ap else None)
                a_tz = str(seg_x.get("arr_tz") or "").strip() or (airport_tz(a_ap) if a_ap else None)
                dt_d = parse_dt_to_utc(dep_s, d_tz)
                dt_a = parse_dt_to_utc(arr_s, a_tz)
                diff_m = (dt_a - dt_d).total_seconds() / 60.0
                if math.isfinite(diff_m) and diff_m > 0:
                    return diff_m
            except Exception:
                pass
        return -1.0

    if len(segs_x) == 1:
        trunk_seg = segs_x[0]
    else:
        durs = [_seg_dur_m(s) for s in segs_x]
        if all(d > 0 for d in durs) or max(durs) >= 300.0:
            best_i = max(range(len(segs_x)), key=lambda i: (durs[i], i if reverse else -i))
            trunk_seg = segs_x[best_i]
        else:
            trunk_seg = segs_x[-1] if reverse else segs_x[0]
    raw_fno = str(trunk_seg.get("operating_flight_no") or trunk_seg.get("flight_no") or trunk_seg.get("flight") or "")
    trunk_fno = re.sub(r"[^A-Z0-9]", "", raw_fno.upper())
    if not trunk_fno:
        t_dep = str(trunk_seg.get("dep_iata") or trunk_seg.get("origin") or trunk_seg.get("from") or "").strip().upper()
        t_arr = str(trunk_seg.get("arr_iata") or trunk_seg.get("dest") or trunk_seg.get("destination") or trunk_seg.get("to") or "").strip().upper()
        if t_dep and t_arr:
            trunk_fno = f"{t_dep}->{t_arr}"
    return trunk_fno


def _select_post_gf_trip_hubs(
    eligible_pool: list[str],
    raw_pool: list[str],
    trunk_by_hub: dict[str, str],
    cap: int,
    *,
    priced_hubs: set[str] | None = None,
    explicit_hubs: set[str] | None = None,
    max_noncore_per_trunk: int = 3,
) -> tuple[list[str], dict[str, str], list[str], list[str]]:
    """Unified post-GF Trip.com hub selector balancing explicit overrides, Top-30 priced dark horses, core hub floor, and <=3 single-trunk diversity."""
    explicit_set = {str(h).strip().upper() for h in (explicit_hubs or set()) if str(h).strip()}
    priced_set = {str(h).strip().upper() for h in (priced_hubs or set()) if str(h).strip()}
    if cap <= 0 or not eligible_pool:
        un_p = [h for h in eligible_pool if h in priced_set]
        un_e = [h for h in eligible_pool if h in explicit_set]
        return [], {}, un_p, un_e

    pool_set = set(eligible_pool)
    eu_core_set = set(REGION_PRESETS["EUROPE_CORE"])
    eu_core_in_pool = [h for h in REGION_PRESETS["EUROPE_CORE"] if h in pool_set]
    if len(eu_core_in_pool) >= 8:
        core_ranked = [h for h in eligible_pool if h in eu_core_set]
        for h_c in eu_core_in_pool:
            if h_c not in core_ranked:
                core_ranked.append(h_c)
    else:
        # Only apply core-hub floor to approved core sets (e.g. EUROPE_CORE); non-European pools rank priced candidates first!
        core_ranked = []
    core_set_all = set(core_ranked)

    selected: list[str] = []
    selected_set: set[str] = set()
    trunk_counts: dict[str, int] = {}
    priority_reason: dict[str, str] = {}

    for h_ex in eligible_pool:
        if len(selected) >= cap:
            break
        if h_ex in explicit_set and h_ex not in selected_set:
            selected.append(h_ex)
            selected_set.add(h_ex)
            priority_reason[h_ex] = "EXPLICIT_USER_OVERRIDE"

    avail = cap - len(selected)
    core_rem = [h for h in core_ranked if h not in selected_set]
    if avail > 0:
        priced_top30_core_or_noncore: list[str] = []
        sim_trunks: dict[str, int] = {}
        for h_p in eligible_pool[:30]:
            if h_p in selected_set or h_p not in priced_set:
                continue
            if h_p not in core_set_all:
                tk_p = trunk_by_hub.get(h_p) or f"UNIQUE:{h_p}"
                if sim_trunks.get(tk_p, 0) >= max_noncore_per_trunk:
                    continue
                sim_trunks[tk_p] = sim_trunks.get(tk_p, 0) + 1
            priced_top30_core_or_noncore.append(h_p)

        if cap >= TRIP_COM_MAX_HUBS and avail >= len(core_rem):
            core_targets = set(core_rem)
        else:
            priced_taken = priced_top30_core_or_noncore[:avail]
            rem_after_priced = max(0, avail - len(priced_taken))
            core_targets = set(h for h in priced_taken if h in core_set_all)
            for h_c in core_rem:
                if rem_after_priced <= 0:
                    break
                if h_c not in core_targets:
                    core_targets.add(h_c)
                    rem_after_priced -= 1

        noncore_budget = max(0, cap - len(selected_set | core_targets))
        noncore_taken = 0
        for idx_r, h in enumerate(eligible_pool):
            if len(selected) >= cap:
                break
            if h in selected_set:
                continue
            if h in core_targets:
                selected.append(h)
                selected_set.add(h)
                priority_reason[h] = "TOP30_CORE" if (idx_r < 30 and h in priced_set) else "EUROPE_CORE_FLOOR"
            elif idx_r < 30 and h in priced_set and noncore_taken < noncore_budget:
                tk_sig = trunk_by_hub.get(h) or f"UNIQUE:{h}"
                if trunk_counts.get(tk_sig, 0) >= max_noncore_per_trunk:
                    continue
                selected.append(h)
                selected_set.add(h)
                trunk_counts[tk_sig] = trunk_counts.get(tk_sig, 0) + 1
                noncore_taken += 1
                priority_reason[h] = "TOP30_NONCORE"

        for h in core_rem:
            if len(selected) >= cap:
                break
            if h in core_targets and h not in selected_set:
                selected.append(h)
                selected_set.add(h)
                priority_reason[h] = "EUROPE_CORE_FLOOR"

        for h in eligible_pool:
            if len(selected) >= cap:
                break
            if h in selected_set:
                continue
            tk_sig = trunk_by_hub.get(h) or f"UNIQUE:{h}"
            if h not in core_set_all and trunk_counts.get(tk_sig, 0) >= max_noncore_per_trunk:
                continue
            selected.append(h)
            selected_set.add(h)
            if h not in core_set_all:
                trunk_counts[tk_sig] = trunk_counts.get(tk_sig, 0) + 1
            priority_reason[h] = "BACKFILL_RANKED"
        for h in eligible_pool:
            if len(selected) >= cap:
                break
            if h not in selected_set:
                selected.append(h)
                selected_set.add(h)
                priority_reason[h] = "BACKFILL_RANKED"

    rank_idx = {h: i for i, h in enumerate(eligible_pool)}
    selected.sort(key=lambda h: rank_idx.get(h, 9999))
    unselected_priced = [h for h in eligible_pool if h in priced_set and h not in selected_set]
    unselected_explicit = [h for h in eligible_pool if h in explicit_set and h not in selected_set]
    return selected[:cap], priority_reason, unselected_priced, unselected_explicit


def filter_trip_com_eligible_hubs(
    ranked_pool: list[str],
    raw_pool: list[str],
    *,
    explicit_hubs: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Auto-exclude secondary pure-LCC airports from Trip.com on large regional pools (>12 hubs) unless explicitly requested."""
    if len(raw_pool) <= 12:
        return list(ranked_pool), []
    keep_explicit = {str(h).strip().upper() for h in (explicit_hubs or set()) if str(h).strip()}
    eligible: list[str] = []
    excluded: list[str] = []
    for h in ranked_pool:
        hu = str(h).strip().upper()
        if not hu:
            continue
        if hu in TRIP_COM_SECONDARY_LCC_EXCLUSIONS and hu not in keep_explicit:
            if hu not in excluded:
                excluded.append(hu)
            continue
        eligible.append(hu)
    return eligible, excluded


def _partition_gf_tiered_batches(ranked_hubs: list[str]) -> list[tuple[str, int, list[str]]]:
    """Partition hubs into 3 volume-isolated Google Flights tiers (Mega <=2/batch, Major <=3/batch, Secondary/LCC <=3/batch)."""
    dedup: list[str] = []
    seen: set[str] = set()
    for raw_h in ranked_hubs:
        hu = str(raw_h).strip().upper()
        if hu and hu not in seen:
            seen.add(hu)
            dedup.append(hu)
    if not dedup:
        return []
    t1: list[str] = []
    t2: list[str] = []
    t3: list[str] = []
    for h in dedup:
        if h in GF_TIER1_MEGA_HUBS:
            t1.append(h)
        elif h in GF_TIER3_SECONDARY_LCC_HUBS:
            t3.append(h)
        else:
            t2.append(h)
    batches: list[tuple[str, int, list[str]]] = []
    for tier_name, chunk_sz, members in (
        ("TIER1_MEGA", 2, t1),
        ("TIER2_MAJOR", 3, t2),
        ("TIER3_SECONDARY_LCC", 3, t3),
    ):
        for i in range(0, len(members), chunk_sz):
            batches.append((tier_name, chunk_sz, members[i : i + chunk_sz]))
    return batches

# Google Flights Explore region/continent Freebase MIDs (field 22 in Explore tfs protobuf).
_GOOGLE_REGION_MIDS: dict[str, str] = {
    "Europe": "/m/02j9z",
    "Asia": "/m/0j0k",
    "North America": "/m/059g4",
    "South America": "/m/06n3y",
    "Oceania": "/m/05nrg",
    "Africa": "/m/0dg3n1",
}

_SECONDARY_METRO_HINTS: dict[str, str] = {
    "WMI": "WAW",
    "RDO": "WAW",
    "CRL": "BRU",
    "BVA": "CDG",
    "HHN": "FRA",
    "NRN": "DUS",
    "NYO": "ARN",
    "BMA": "ARN",
    "CIA": "FCO",
    "LIN": "MXP",
    "GRO": "BCN",
    "REU": "BCN",
    "TSF": "VCE",
    "TRF": "OSL",
    "SEN": "LHR",
    "LCY": "LHR",
    "EIN": "AMS",
    "RTM": "AMS",
    "FMM": "MUC",
    "PIK": "GLA",
}


def _infer_dark_horse_metro_hint(iata: str, *, query_token: str = "", ap_db: dict[str, Any] | None = None) -> str:
    code = str(iata or "").strip().upper()
    if code in _SECONDARY_METRO_HINTS:
        return _SECONDARY_METRO_HINTS[code]
    for metro_name, members in _METRO_CITY_GROUPS:
        if code in members:
            return metro_name
    qt = str(query_token or "").strip().upper()
    if len(qt) == 3 and qt.isalpha() and qt != code:
        return qt
    info = (ap_db or {}).get(code) or {}
    return str(info.get("city") or "")


def _norm_kiwi_loc(raw: str) -> str:
    """Normalize a Kiwi MCP flyFrom/flyTo location: uppercase 3-letter IATAs, preserve city/region names."""
    s = str(raw or "").strip()
    if re.fullmatch(r"[A-Za-z]{3}", s):
        return s.upper()
    return s


def _collapse_metro_targets(iatas: list[str]) -> tuple[list[tuple[str, set[str]]], bool]:
    """Collapse >=2 airports from the same metro city into one Kiwi metro name (used ONLY for inbound wide sweeps).

    Never loses single-airport origins; returns ([(target_str, allowed_iata_set), ...], did_merge).
    """
    remaining = list(iatas)
    out: list[tuple[str, set[str]]] = []
    did_merge = False
    used: set[str] = set()
    for metro_name, members in _METRO_CITY_GROUPS:
        matched = [c for c in remaining if c in members and c not in used]
        if len(matched) >= 2:
            out.append((metro_name, set(matched)))
            used.update(matched)
            did_merge = True
    for c in remaining:
        if c not in used:
            out.append((c, {c}))
            used.add(c)
    return out, did_merge


def _radar_origin_label(orig_list: list[str]) -> str:
    """Choose the best Kiwi origin label (e.g., 'Shanghai' for PVG+SHA) for the 3-call Region Wide-Radar Seed."""
    if not orig_list:
        return ""
    orig_set = set(orig_list)
    for metro_name, members in _METRO_CITY_GROUPS:
        if len(orig_set & members) >= 2 and orig_list[0] in members:
            return metro_name
    return orig_list[0]


def _trip_com_metro_code(iatas: list[str], *, target_iata: str | None = None) -> str:
    """Resolve Trip.com all-airports city code (e.g. SHA for PVG+SHA, BJS for PEK+PKX, TYO for NRT+HND)
    ONLY on a non-region pool (<8 airports) that explicitly contains >=2 airports of the same metro.
    Never collapses wide regional pools (>=8 airports like EUROPE) or single-airport requests."""
    clean = [str(x or "").strip().upper() for x in iatas if str(x or "").strip()]
    fallback = str(target_iata or (clean[0] if clean else "")).strip().upper()
    if not clean or len(clean) < 2 or len(clean) >= 8:
        return fallback
    cset = set(clean)
    anchor = fallback or clean[0]
    for metro_name, members in _METRO_CITY_GROUPS:
        if len(cset & members) >= 2 and anchor in members:
            return _TRIP_METRO_CITY_CODES.get(metro_name, anchor)
    return fallback


def _distinct_anchor_trip_targets(iatas: list[str]) -> list[tuple[str, str, set[str]]]:
    """Group fixed-end airports into distinct Trip.com metro/airport targets:
    [(display_label, trip_city_code, member_iatas_set), ...]."""
    clean: list[str] = []
    for x in iatas:
        cu = str(x or "").strip().upper()
        if cu and cu not in clean:
            clean.append(cu)
    if not clean:
        return []
    cset = set(clean)
    used: set[str] = set()
    groups: list[tuple[str, str, set[str]]] = []
    for ap in clean:
        if ap in used:
            continue
        matched_metro = None
        for metro_name, members in _METRO_CITY_GROUPS:
            if ap in members and len(cset & members) >= 2:
                matched_metro = (metro_name, _TRIP_METRO_CITY_CODES.get(metro_name, ap), set(cset & members))
                break
        if matched_metro is not None:
            groups.append(matched_metro)
            used.update(matched_metro[2])
        else:
            groups.append((ap, ap, {ap}))
            used.add(ap)
    return groups


def _google_metro_token_groups(iatas: list[str], *, max_per_group: int = 5) -> list[tuple[str | list[str], list[str]]]:
    """Resolve Google Flights fixed-side tokens into chunks of <=max_per_group WITHOUT dropping ANY airport!
    Returns list of (gf_token_or_list, covered_iatas_in_group)."""
    clean: list[str] = []
    for x in iatas:
        cu = str(x or "").strip().upper()
        if cu and cu not in clean:
            clean.append(cu)
    if not clean:
        return []
    cset = set(clean)
    collapsed_members: dict[str, tuple[str, list[str]]] = {}
    for metro_name, members in _METRO_CITY_GROUPS:
        in_m = [ap for ap in clean if ap in members]
        if len(in_m) >= 2:
            mid = _GOOGLE_METRO_MIDS.get(metro_name)
            if mid:
                for m_ap in in_m:
                    collapsed_members[m_ap] = (mid, in_m)
    unit_tokens: list[tuple[str, list[str]]] = []
    seen_tok: set[str] = set()
    for ap in clean:
        tok, cov = collapsed_members.get(ap, (ap, [ap]))
        if tok not in seen_tok:
            seen_tok.add(tok)
            unit_tokens.append((tok, list(cov)))
    cap = max(1, int(max_per_group or 5))
    groups: list[tuple[str | list[str], list[str]]] = []
    for i in range(0, len(unit_tokens), cap):
        chunk = unit_tokens[i : i + cap]
        toks = [t for t, _ in chunk]
        cov_all: list[str] = []
        for _, cv in chunk:
            for c_ap in cv:
                if c_ap not in cov_all:
                    cov_all.append(c_ap)
        groups.append((toks[0] if len(toks) == 1 else toks, cov_all))
    return groups


def _google_metro_target(iatas: list[str], *, target_iata: str | None = None) -> str | list[str]:
    """Resolve Google Flights origin/destination tokens WITHOUT silently dropping ANY requested airport!
    - If an explicit out-of-pool target_iata (e.g. expanded gateway 'HKG' or radar dark horse 'FCO') is passed,
      returns that exact target_iata immediately instead of collapsing to the base pool!"""
    clean: list[str] = []
    for x in iatas:
        cu = str(x or "").strip().upper()
        if cu and cu not in clean:
            clean.append(cu)
    t_u = str(target_iata or "").strip().upper()
    if t_u and t_u not in clean:
        return t_u
    fallback = t_u or (clean[0] if clean else "")
    if not clean:
        return fallback
    if len(clean) == 1:
        return clean[0]
    if len(clean) >= 8:
        return fallback
    groups = _google_metro_token_groups(clean, max_per_group=5)
    return groups[0][0] if groups else fallback


_SHORTHAND_JOIN_CARRIER_SPACE_RE = re.compile(
    r"(?<![A-Z0-9])((?:[A-Z]{2,3}|[A-Z]\d|\d[A-Z]))\s+(\d{1,5}[A-Z]?)(?![A-Z0-9])"
)
_SHORTHAND_FNO_SPLIT_RE = re.compile(
    r"(?:->|→|—|–|(?<=\d)\s*-\s*(?=[A-Z0-9]{2}\d)|[+,/;|\s]+)"
)
SHORTHAND_RT_KEYS: tuple[str, ...] = (
    "return_flights",
    "return_flight_numbers",
    "return_flight_no",
    "inbound_flights",
    "inbound_flight_numbers",
    "inbound_flight_no",
    "return_segments",
    "inbound_segments",
    "return_departure",
    "return_departure_time",
    "return_arrival",
    "return_arrival_time",
    "return_local",
    "return_date",
    "ret_date",
    "inbound",
    "return_leg",
)
SHORTHAND_CONNECTING_KEYS: tuple[str, ...] = (
    "layovers",
    "layover",
    "via",
    "transit",
    "transit_airports",
    "stop_airports",
    "stops_airports",
    "connections",
    "self_transfer",
)


def parse_shorthand_flight_numbers(item: dict[str, Any]) -> list[str]:
    """Parse top-level shorthand flight numbers preserving internal spaces (e.g. 'EY 867' -> 'EY867') while splitting multi-flight packs."""
    raw_flts = (
        item.get("flights")
        or item.get("flight_numbers")
        or item.get("operating_flight_no")
        or item.get("flight_no")
        or item.get("flight_number")
    )
    if not raw_flts:
        return []
    raw_list = raw_flts if isinstance(raw_flts, list) else [raw_flts]
    out_fnos: list[str] = []
    for elem in raw_list:
        s_el = str(elem or "").strip().upper()
        if not s_el:
            continue
        joined = _SHORTHAND_JOIN_CARRIER_SPACE_RE.sub(r"\1\2", s_el)
        for part in _SHORTHAND_FNO_SPLIT_RE.split(joined):
            tok = re.sub(r"\s+", "", part).strip()
            if tok and tok != "-":
                out_fnos.append(tok)
    return out_fnos


def is_shorthand_roundtrip(item: dict[str, Any]) -> bool:
    """Return True if a top-level shorthand itinerary carries any round-trip or return-leg metadata."""
    tt = str(item.get("trip_type") or "").strip().upper()
    if tt in ("ROUND_TRIP", "ROUNDTRIP", "RT"):
        return True
    for k in SHORTHAND_RT_KEYS:
        v = item.get(k)
        if isinstance(v, list):
            if any(str(x or "").strip() for x in v):
                return True
        elif isinstance(v, dict):
            if v:
                return True
        elif str(v or "").strip():
            return True
    return False


_SHORTHAND_NO_STOP_TOKENS: frozenset[str] = frozenset(
    {"", "0", "-", "—", "–", "none", "null", "n/a", "na", "nil", "nonstop", "non-stop", "direct", "无", "直飞", "无中转"}
)


def compose_shorthand_local_iso(raw_ts: Any, base_date: str = "", iata: str = "") -> str:
    """Normalize a top-level shorthand timestamp into airport-local ISO `YYYY-MM-DDTHH:MM:SS`.
    When `raw_ts` carries an explicit UTC/offset suffix (`Z` or `±HH:MM`), converts to `airport_tz(iata)`
    if `iata` resolves, or preserves the normalized offset suffix when `iata` is absent/unknown.
    Combines bare `HH:MM[:SS]` with `base_date` (`YYYY-MM-DD`).
    """
    ts_s = str(raw_ts or "").strip()
    if not ts_s:
        return ""
    m_iso = re.match(
        r"^(\d{4}-\d{2}-\d{2})[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(Z|z|[+-]\d{2}:?\d{2})?$",
        ts_s,
    )
    if m_iso:
        iso_core = f"{m_iso.group(1)}T{int(m_iso.group(2)):02d}:{m_iso.group(3)}:{m_iso.group(4) or '00'}"
        tz_suf = (m_iso.group(5) or "").strip()
        if tz_suf:
            tz_norm = "+00:00" if tz_suf.upper() == "Z" else (f"{tz_suf[:3]}:{tz_suf[3:]}" if len(tz_suf) == 5 else tz_suf)
            if iata:
                try:
                    from time_gate import _zone, airport_tz

                    ap_tz_name = airport_tz(iata)
                    if ap_tz_name:
                        dt_aware = datetime.fromisoformat(f"{iso_core}{tz_norm}")
                        return dt_aware.astimezone(_zone(ap_tz_name)).strftime("%Y-%m-%dT%H:%M:%S")
                except Exception:
                    pass
            return f"{iso_core}{tz_norm}"
        return iso_core
    m_hm = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", ts_s)
    if m_hm and len(base_date) == 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", base_date):
        return f"{base_date}T{int(m_hm.group(1)):02d}:{m_hm.group(2)}:{m_hm.group(3) or '00'}"
    return ""


def shorthand_connecting_min_stops(item: dict[str, Any]) -> int:
    """Return minimum implied stops (>=0) from top-level connecting hints (via/layovers/transit/connections)."""
    min_stops = 0
    for ck in SHORTHAND_CONNECTING_KEYS:
        cv = item.get(ck)
        if cv is None:
            continue
        if isinstance(cv, bool):
            if cv:
                min_stops = max(min_stops, 1)
            continue
        if isinstance(cv, list):
            items_c = [
                x
                for x in cv
                if (isinstance(x, dict) and x)
                or (not isinstance(x, dict) and str(x or "").strip().lower() not in _SHORTHAND_NO_STOP_TOKENS)
            ]
            if items_c:
                min_stops = max(min_stops, len(items_c))
        elif isinstance(cv, dict):
            if cv:
                min_stops = max(min_stops, 1)
        elif isinstance(cv, int):
            if cv > 0:
                min_stops = max(min_stops, cv)
        else:
            s_cv = str(cv).strip()
            if s_cv and s_cv.lower() not in _SHORTHAND_NO_STOP_TOKENS:
                parts_c = [
                    p.strip()
                    for p in re.split(r"[,;/]+", s_cv)
                    if p.strip() and p.strip().lower() not in _SHORTHAND_NO_STOP_TOKENS
                ]
                if parts_c:
                    # Free-text layover prose (e.g. "AUH, 1h45" or "Abu Dhabi, UAE (AUH)") proves >=1 stop;
                    # only increase min_stops beyond 1 for explicit delimited uppercase 3-letter IATA lists ("HKG, MAD").
                    if len(parts_c) >= 2 and all(re.fullmatch(r"[A-Z]{3}", p) for p in parts_c):
                        min_stops = max(min_stops, len(parts_c))
                    else:
                        min_stops = max(min_stops, 1)
    return min_stops


def normalize_segment_aliases(seg: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow normalized copy of a segment dict handling common shorthand aliases."""
    if not isinstance(seg, dict):
        return {}
    out = dict(seg)
    if not out.get("dep_iata"):
        for k in ("departure_airport", "dep_airport", "origin_iata", "origin", "from", "from_iata"):
            if out.get(k):
                out["dep_iata"] = str(out[k]).strip().upper()
                break
    if not out.get("arr_iata"):
        for k in ("arrival_airport", "arr_airport", "dest_iata", "destination_iata", "dest", "destination", "to", "to_iata"):
            if out.get(k):
                out["arr_iata"] = str(out[k]).strip().upper()
                break
    if not out.get("dep_local"):
        for k in ("departure_local", "departure_time", "dep_time", "dep", "depart_local", "depart_time"):
            if out.get(k):
                out["dep_local"] = str(out[k]).strip()
                break
    if not out.get("arr_local"):
        for k in ("arrival_local", "arrival_time", "arr_time", "arr", "arrive_local", "arrive_time"):
            if out.get(k):
                out["arr_local"] = str(out[k]).strip()
                break
    if not out.get("operating_flight_no"):
        for k in ("flight_number", "flight_no", "flight", "marketing_flight_no"):
            if out.get(k):
                out["operating_flight_no"] = re.sub(r"\s+", "", str(out[k]).strip().upper())
                break
    return out


def _resolve_date_window(
    start_str: str,
    end_str: str | None = None,
    *,
    flex_days: int = 0,
    per_day: bool = True,
) -> dict[str, Any]:
    """Convert a single date + optional end date / flex_days into optimal query slices and exact allowed dates.

    - Default (per_day=True): expands any multi-day window (e.g. 2027-02-05..2027-02-07) into individual
      single-day slices with flex=0 so EVERY expected date gets its own full 15-flight quota and invalid/cutoff
      fares on one day can never crowd out valid bargains on adjacent days.
    - Opt-out merged mode (per_day=False): collapses into minimal 7-day blocks (center +/- flex) and marks
      strict_filter=True so any spillover day (e.g. 02-04 on 02-05..02-06) is deterministically pruned.
    """
    s_clean = str(start_str or "").strip()[:10]
    d0 = date.fromisoformat(s_clean)
    e_clean = str(end_str or "").strip()[:10] if end_str else ""
    if e_clean:
        d1 = date.fromisoformat(e_clean)
        if d1 < d0:
            raise ValueError(f"Date window end {e_clean} is earlier than start {s_clean}")
        span = (d1 - d0).days + 1
        exact_dates = [(d0 + timedelta(days=i)).isoformat() for i in range(span)]
        if per_day:
            slices = [(ds, 0) for ds in exact_dates]
        else:
            slices = []
            cur = d0
            while cur <= d1:
                block_end = min(d1, cur + timedelta(days=6))
                mid = cur + timedelta(days=(block_end - cur).days // 2)
                need_flex = max((mid - cur).days, (block_end - mid).days)
                slices.append((mid.isoformat(), min(3, need_flex)))
                cur = block_end + timedelta(days=1)
        return {
            "start": d0.isoformat(),
            "end": d1.isoformat(),
            "center": (d0 + timedelta(days=(d1 - d0).days // 2)).isoformat(),
            "window_label": f"{d0.isoformat()}..{d1.isoformat()}" if d1 > d0 else d0.isoformat(),
            "allowed_dates": set(exact_dates),
            "query_slices": slices,
            "strict_filter": True,
            "span_days": span,
        }

    fl = max(0, min(3, int(flex_days or 0)))
    if fl > 0:
        d_min = d0 - timedelta(days=fl)
        d_max = d0 + timedelta(days=fl)
        exact_dates = [(d_min + timedelta(days=i)).isoformat() for i in range((d_max - d_min).days + 1)]
        slices = [(ds, 0) for ds in exact_dates] if per_day else [(d0.isoformat(), fl)]
        return {
            "start": d_min.isoformat(),
            "end": d_max.isoformat(),
            "center": d0.isoformat(),
            "window_label": f"{d_min.isoformat()}..{d_max.isoformat()}",
            "allowed_dates": set(exact_dates),
            "query_slices": slices,
            "strict_filter": bool(per_day),
            "span_days": len(exact_dates),
        }
    return {
        "start": d0.isoformat(),
        "end": d0.isoformat(),
        "center": d0.isoformat(),
        "window_label": d0.isoformat(),
        "allowed_dates": {d0.isoformat()},
        "query_slices": [(d0.isoformat(), 0)],
        "strict_filter": False,
        "span_days": 1,
    }


_CITY_PRESET_KEYS: frozenset[str] = frozenset({
    "SHANGHAI", "BEIJING", "CHENGDU", "GREATER_BAY", "LONDON", "PARIS", "MILAN", "TOKYO", "SEOUL", "NEW_YORK",
})


def parse_airport_spec_details(spec: str | list[str]) -> dict[str, list[str]]:
    """Expand airport spec while preserving the exact distinction between user-explicit IATAs and named presets."""
    raw_items = spec.split(",") if isinstance(spec, str) else list(spec)
    iatas: list[str] = []
    explicit_iatas: list[str] = []
    preset_iatas: list[str] = []
    presets: list[str] = []
    region_presets: list[str] = []

    def _add_tok(tok: str) -> None:
        if tok in REGION_PRESETS:
            if tok not in presets:
                presets.append(tok)
            if tok not in _CITY_PRESET_KEYS and tok not in region_presets:
                region_presets.append(tok)
            for code in REGION_PRESETS[tok]:
                if code not in iatas:
                    iatas.append(code)
                if code not in preset_iatas:
                    preset_iatas.append(code)
        elif re.fullmatch(r"[A-Z]{3}", tok):
            if tok not in iatas:
                iatas.append(tok)
            if tok not in explicit_iatas:
                explicit_iatas.append(tok)

    for raw in raw_items:
        tok = str(raw or "").strip().upper()
        if not tok:
            continue
        if tok in REGION_PRESETS or re.fullmatch(r"[A-Z]{3}", tok):
            _add_tok(tok)
        else:
            for sub in re.split(r"[/\s]+", tok):
                if sub:
                    _add_tok(sub)
    return {
        "iatas": iatas,
        "explicit_iatas": explicit_iatas,
        "preset_iatas": preset_iatas,
        "presets": presets,
        "region_presets": region_presets,
    }


def expand_airport_spec(spec: str | list[str]) -> list[str]:
    """Expand comma-separated IATA codes and/or region/city presets into deduplicated uppercase airport IATA codes."""
    return parse_airport_spec_details(spec)["iatas"]


class ProviderChallengeError(RuntimeError):
    """Raised when an upstream provider returns a CAPTCHA, verification wall, or gRPC challenge."""

    def __init__(self, status: str, message: str, manual_url: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.manual_url = manual_url


class _AbortedByBreakerError(RuntimeError):
    """Raised when a shared provider circuit-breaker tripped before or during backoff wait."""


def _wait_or_abort(delay_s: float, abort_event: threading.Event | None = None) -> None:
    """Sleep `delay_s` seconds, aborting immediately if `abort_event` is set."""
    if abort_event is not None:
        if abort_event.is_set() or abort_event.wait(timeout=max(0.0, float(delay_s))):
            raise _AbortedByBreakerError("Provider circuit-breaker tripped during backoff wait")
    else:
        time.sleep(max(0.0, float(delay_s)))


def _http_request_with_r2_retry(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 15.0,
    want_response_headers: bool = False,
    follow_redirects: bool = True,
    abort_event: threading.Event | None = None,
    label: str = "Provider",
    manual_url: str = "",
) -> tuple[int, bytes, dict[str, str]]:
    """Unified R2 transport wrapper across ALL providers."""
    req_kw: dict[str, Any] = {
        "method": method,
        "headers": headers,
        "data": data,
        "timeout": timeout,
    }
    if want_response_headers:
        req_kw["want_response_headers"] = True
    if not follow_redirects:
        req_kw["follow_redirects"] = False
    for attempt in range(2):
        if abort_event is not None and abort_event.is_set():
            raise _AbortedByBreakerError(f"{label} aborted by shared circuit-breaker before request")
        try:
            st, body, hdrs = _http_request(url, **req_kw)
        except Exception as exc:
            if _is_kiwi_transient_transport_error(exc):
                if attempt == 0:
                    _wait_or_abort(_transient_backoff_seconds(), abort_event)
                    continue
                raise ProviderChallengeError(
                    "TIMEOUT_RETRY_EXHAUSTED",
                    f"{label} timeout/disconnect persisted after 1 backoff retry: {exc}",
                    manual_url,
                )
            raise
        if _body_has_captcha_challenge(body):
            return st, body, hdrs
        if attempt == 0 and st in _KIWI_TRANSIENT_HTTP_CODES:
            _wait_or_abort(_transient_backoff_seconds(), abort_event)
            continue
        return st, body, hdrs
    raise RuntimeError(f"{label} retry loop exited unexpectedly")


_EXTRA_METRO_CODE_ALIASES: dict[str, frozenset[str]] = {
    "STO": frozenset({"ARN", "BMA", "NYO", "VST"}),
    "MOS": frozenset({"SVO", "DME", "VKO", "ZIA"}),
    "WAS": frozenset({"IAD", "DCA", "BWI"}),
    "CHI": frozenset({"ORD", "MDW"}),
    "OSA": frozenset({"KIX", "ITM", "UKB"}),
    "YTO": frozenset({"YYZ", "YTZ"}),
    "YMQ": frozenset({"YUL"}),
    "RIO": frozenset({"GIG", "SDU"}),
    "SAO": frozenset({"GRU", "CGH", "VCP"}),
    "BUE": frozenset({"EZE", "AEP"}),
    "BUH": frozenset({"OTP", "BBU"}),
    "BER": frozenset({"BER"}),
}


def _date_window_set_rt(start_d: str | None, end_d: str | None = None, flex_days: int = 0) -> set[str] | None:
    s0 = str(start_d or "").strip()[:10]
    if len(s0) != 10:
        return None
    try:
        d0 = date.fromisoformat(s0)
    except ValueError:
        return None
    s1 = str(end_d or "").strip()[:10]
    d1 = d0
    if len(s1) == 10:
        try:
            d1 = max(d0, date.fromisoformat(s1))
        except ValueError:
            d1 = d0
    fl = max(0, int(flex_days or 0))
    lo = d0 - timedelta(days=fl)
    hi = d1 + timedelta(days=fl)
    out_d: set[str] = set()
    cur = lo
    while cur <= hi:
        out_d.add(cur.isoformat())
        cur += timedelta(days=1)
    return out_d


def _same_metro_or_iata_rt(a1: str, a2: str) -> bool:
    c1, c2 = str(a1 or "").strip().upper(), str(a2 or "").strip().upper()
    if not c1 or not c2:
        return False
    if c1 == c2:
        return True
    for _mn, mems in _METRO_CITY_GROUPS:
        mc = _TRIP_METRO_CITY_CODES.get(_mn, "")
        full_m = mems | ({mc} if mc else set())
        if c1 in full_m and c2 in full_m:
            return True
    for mc, mems in _EXTRA_METRO_CODE_ALIASES.items():
        full_m = mems | {mc}
        if c1 in full_m and c2 in full_m:
            return True
    return False


def _expand_metro_pool_rt(codes: list[str] | set[str] | None) -> set[str]:
    out_p: set[str] = set()
    for raw in (codes or []):
        s = str(raw or "").strip()
        if not s:
            continue
        c = s.upper()
        matched_metro = False
        for mn, mems in _METRO_CITY_GROUPS:
            mc = _TRIP_METRO_CITY_CODES.get(mn, "")
            if c == mn.upper() or (mc and c == mc) or c in mems:
                out_p.update(mems)
                if mc:
                    out_p.add(mc)
                matched_metro = True
        for mc, mems in _EXTRA_METRO_CODE_ALIASES.items():
            if c == mc or c in mems:
                out_p.update(mems)
                out_p.add(mc)
                matched_metro = True
        if len(c) == 3 and c.isalpha():
            out_p.add(c)
        elif not matched_metro and c in REGION_PRESETS:
            out_p.update(REGION_PRESETS[c])
    return out_p


def _split_roundtrip_complete_and_leads(
    its: list[dict[str, Any]],
    *,
    is_roundtrip: bool,
    orig_pool: list[str] | set[str] | None = None,
    dest_pool: list[str] | set[str] | None = None,
    allowed_dep_dates: set[str] | None = None,
    allowed_ret_dates: set[str] | None = None,
    require_same_hub: bool = False,
    gap_reason: str = "MISSING_RETURN_LEG",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Enforce strict round-trip structural, directional & chronological completeness across all providers.
    Unpaired 1-leg records or same-direction duplicate legs move to outbound_leads (never entering formal RT itineraries)."""
    if not is_roundtrip:
        return list(its), []
    orig_m = _expand_metro_pool_rt(orig_pool)
    dest_m = _expand_metro_pool_rt(dest_pool)
    paired: list[dict[str, Any]] = []
    leads: list[dict[str, Any]] = []
    for it in its:
        if not isinstance(it, dict):
            continue
        lgs = it.get("legs") or []
        valid_legs = [
            lg for lg in lgs
            if isinstance(lg, dict) and isinstance(lg.get("segments"), list) and len(lg["segments"]) > 0
        ]
        if len(valid_legs) < 2:
            ld = dict(it)
            ld.setdefault("gap_reason", gap_reason)
            leads.append(ld)
            continue
        s0_l = valid_legs[0]["segments"]
        s1_l = valid_legs[1]["segments"]
        o_dep = str(s0_l[0].get("dep_iata") or "").strip().upper()
        o_arr = str(s0_l[-1].get("arr_iata") or "").strip().upper()
        r_dep = str(s1_l[0].get("dep_iata") or "").strip().upper()
        r_arr = str(s1_l[-1].get("arr_iata") or "").strip().upper()
        if o_dep and o_arr and r_dep and r_arr and _same_metro_or_iata_rt(o_dep, r_dep) and _same_metro_or_iata_rt(o_arr, r_arr):
            ld = dict(it)
            ld["gap_reason"] = "INVALID_ROUND_TRIP_DIRECTION"
            leads.append(ld)
            continue
        if orig_m and o_dep and o_dep not in orig_m:
            ld = dict(it)
            ld["gap_reason"] = "OUTBOUND_ORIGIN_MISMATCH"
            leads.append(ld)
            continue
        if orig_m and r_arr and r_arr not in orig_m:
            ld = dict(it)
            ld["gap_reason"] = "RETURN_DESTINATION_MISMATCH"
            leads.append(ld)
            continue
        if dest_m and o_arr and o_arr not in dest_m:
            ld = dict(it)
            ld["gap_reason"] = "OUTBOUND_DESTINATION_MISMATCH"
            leads.append(ld)
            continue
        if dest_m and r_dep and r_dep not in dest_m:
            ld = dict(it)
            ld["gap_reason"] = "RETURN_ORIGIN_MISMATCH"
            leads.append(ld)
            continue
        if dest_m and orig_m and not (orig_m & dest_m) and r_dep and r_dep in orig_m:
            ld = dict(it)
            ld["gap_reason"] = "INVALID_ROUND_TRIP_DIRECTION"
            leads.append(ld)
            continue
        if require_same_hub and o_arr and r_dep and not _same_metro_or_iata_rt(o_arr, r_dep):
            ld = dict(it)
            ld["gap_reason"] = "ASYMMETRIC_OPEN_JAW_NOT_ALLOWED"
            leads.append(ld)
            continue
        o_dt = str(s0_l[0].get("dep_local") or "")[:10]
        r_dt = str(s1_l[0].get("dep_local") or "")[:10]
        if len(o_dt) == 10 and len(r_dt) == 10 and r_dt < o_dt:
            ld = dict(it)
            ld["gap_reason"] = "RETURN_BEFORE_OUTBOUND"
            leads.append(ld)
            continue
        if allowed_dep_dates and len(o_dt) == 10 and o_dt not in allowed_dep_dates:
            ld = dict(it)
            ld["gap_reason"] = "OUTBOUND_DATE_OUT_OF_WINDOW"
            leads.append(ld)
            continue
        if allowed_ret_dates and len(r_dt) == 10 and r_dt not in allowed_ret_dates:
            ld = dict(it)
            ld["gap_reason"] = "RETURN_DATE_OUT_OF_WINDOW"
            leads.append(ld)
            continue
        paired.append(it)
    return paired, leads


# ---------------------------------------------------------------------------
# Minimal zero-dependency HTTP helper (urllib + Windows Schannel curl.exe fallback)
# ---------------------------------------------------------------------------

def _is_cert_verify_error(exc: BaseException) -> bool:
    cur: Any = exc
    seen: set[int] = set()
    while isinstance(cur, BaseException) and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
        if "CERTIFICATE_VERIFY_FAILED" in str(cur):
            return True
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException):
            cur = reason
            continue
        if reason is not None and "CERTIFICATE_VERIFY_FAILED" in str(reason):
            return True
        cur = getattr(cur, "__cause__", None) or getattr(cur, "__context__", None)
    return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects for security-sensitive outbound calls (e.g., webhook POSTs)."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code} -> {newurl})", headers, fp)


def _http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 15.0,
    want_response_headers: bool = False,
    follow_redirects: bool = True,
) -> tuple[int, bytes, dict[str, str]]:
    """Perform HTTP request via stdlib urllib with automatic Windows Schannel curl.exe fallback."""
    hdrs = {"User-Agent": _DEFAULT_UA}
    if headers:
        hdrs.update(headers)

    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    opener = urllib.request.urlopen if follow_redirects else urllib.request.build_opener(_NoRedirectHandler()).open
    try:
        with opener(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()} if want_response_headers else {}
            return status, body, resp_hdrs
    except urllib.error.HTTPError as he:
        body = he.read() if he.fp else b""
        resp_hdrs = {k.lower(): v for k, v in he.headers.items()} if (want_response_headers and he.headers) else {}
        return int(he.code), body, resp_hdrs
    except Exception as exc:
        if os.name == "nt" and _is_cert_verify_error(exc):
            return _curl_fallback(
                url,
                method=method,
                headers=hdrs,
                data=data,
                timeout=timeout,
                want_response_headers=want_response_headers,
                follow_redirects=follow_redirects,
            )
        raise


def _curl_fallback(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    data: bytes | None,
    timeout: float,
    want_response_headers: bool,
    follow_redirects: bool = True,
) -> tuple[int, bytes, dict[str, str]]:
    """Fallback to Windows native curl.exe (Schannel TLS) only when Python cert store lacks an issuer."""
    cmd = ["curl.exe", "-sS"]
    if follow_redirects:
        cmd.append("-L")
    cmd += ["--max-time", str(max(3, int(timeout))), "-w", "\n__FM_STATUS__:%{http_code}"]
    if want_response_headers:
        cmd.append("-i")
    if method.upper() != "GET":
        cmd += ["-X", method.upper()]
    for k, v in headers.items():
        cmd += ["-H", f"{k}: {v}"]
    if data is not None:
        cmd += ["--data-binary", "@-"]
    cmd += ["--", url]
    proc = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout + 5)
    raw = proc.stdout
    marker = b"\n__FM_STATUS__:"
    status = 0
    if marker in raw:
        raw, status_b = raw.rsplit(marker, 1)
        try:
            status = int(status_b.decode("ascii", errors="ignore").strip())
        except ValueError:
            status = 200 if proc.returncode == 0 else 0
    elif proc.returncode == 0:
        status = 200

    if proc.returncode != 0 or status == 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip() or f"curl exited {proc.returncode} (http_status={status})"
        if proc.returncode == 28 or "timed out" in err_msg.lower():
            raise TimeoutError(err_msg)
        raise ConnectionResetError(err_msg)

    resp_hdrs: dict[str, str] = {}
    body = raw
    if want_response_headers:
        # Handle redirected/100-continue header blocks: take the final HTTP header block before body
        parts = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)
        while len(parts) == 2 and parts[0].startswith(b"HTTP/") and parts[1].startswith(b"HTTP/"):
            parts = re.split(rb"\r?\n\r?\n", parts[1], maxsplit=1)
        if len(parts) == 2 and parts[0].startswith(b"HTTP/"):
            hdr_block, body = parts[0], parts[1]
            for line in hdr_block.decode("iso-8859-1", errors="replace").splitlines()[1:]:
                if ":" in line:
                    hk, hv = line.split(":", 1)
                    resp_hdrs[hk.strip().lower()] = hv.strip()
    return status, body, resp_hdrs


# ---------------------------------------------------------------------------
# 1. Google Flights: Zero-dep Protobuf tfs encoder + RPC/HTML/Insights/Calendar
# ---------------------------------------------------------------------------

def _pb_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_field_varint(field_num: int, value: int) -> bytes:
    return _pb_varint((field_num << 3) | 0) + _pb_varint(value)


def _pb_field_bytes(field_num: int, data: bytes) -> bytes:
    return _pb_varint((field_num << 3) | 2) + _pb_varint(len(data)) + data


def _pb_field_str(field_num: int, text: str) -> bytes:
    return _pb_field_bytes(field_num, text.encode("utf-8"))


def _resolve_gf_location_token(loc: str) -> tuple[int, str] | None:
    """Resolve a Google Flights Location into (type=1 IATA | type=2 verified MID) or None if unverified city text."""
    raw = str(loc or "").strip()
    if not raw:
        return None
    if raw.startswith(("/m/", "/g/")):
        return (2, raw)
    mid = _GOOGLE_METRO_MIDS.get(raw)
    if mid:
        return (2, mid)
    low = raw.lower()
    for k_mid, v_mid in _GOOGLE_METRO_MIDS.items():
        if k_mid.lower() == low:
            return (2, v_mid)
    if re.fullmatch(r"[A-Za-z]{3}", raw):
        return (1, raw.upper())
    single_iata = _GOOGLE_SINGLE_AIRPORT_CITY_ALIASES.get(low)
    if single_iata:
        return (1, single_iata)
    return None


def _pb_gf_location(loc: str) -> bytes:
    """Encode a Google Flights Airport (type=1 3-letter IATA) or verified City Freebase MID (type=2 /m/...)."""
    resolved = _resolve_gf_location_token(loc)
    if resolved is None:
        raise ValueError(
            f"Unsupported Google Flights tfs location {loc!r}: pass a 3-letter IATA code, verified city MID, "
            "or use build_google_explore_url() which falls back safely to ?q=..."
        )
    loc_type, loc_code = resolved
    return _pb_field_varint(1, loc_type) + _pb_field_str(2, loc_code)


def _norm_gf_loc_list(val: Any) -> list[str]:
    if isinstance(val, (list, tuple)):
        out = [str(x or "").strip() for x in val if str(x or "").strip()]
    else:
        s = str(val or "").strip()
        out = [s] if s else []
    normed: list[str] = []
    for x in out:
        res = _resolve_gf_location_token(x)
        if res is not None:
            normed.append(res[1])
        else:
            normed.append(x.upper())
    return normed


def encode_google_tfs(
    legs: list[dict[str, Any]],
    *,
    cabin: str = "ECONOMY",
    trip_type: str | None = None,
    adults: int = 1,
    children: int = 0,
    infants_in_seat: int = 0,
    infants_on_lap: int = 0,
    exclude_basic_economy: bool = False,
) -> str:
    """Encode a Google Flights search into the Base64 URL-safe `tfs` Protobuf query string.

    Wire layout (verified against live Google Flights Chrome URLs):
      Location { int32 type = 1 (1=IATA airport, 2=Freebase city MID); string code = 2; }
      FlightData { string date = 2; optional int32 max_stops = 5; repeated string airlines = 6;
                   repeated Location from_flight = 13; repeated Location to_flight = 14; }
      Info { int32 f1 = 1 (28); int32 page_type = 2 (2=search); repeated FlightData data = 3;
             repeated Passenger passengers = 8; Seat seat = 9; int32 date_mode = 14 (1=specific);
             FilterMask f16 = 16; Trip trip = 19; optional bool exclude_basic_economy = 25; }
    """
    if not legs:
        raise ValueError("At least one flight leg is required to encode Google Flights tfs")
    buf = bytearray()
    buf += _pb_field_varint(1, 28)
    buf += _pb_field_varint(2, 2)
    norm_legs: list[tuple[list[str], list[str]]] = []
    for leg in legs:
        orig_locs = _norm_gf_loc_list(leg.get("origin"))
        dest_locs = _norm_gf_loc_list(leg.get("destination"))
        dt = str(leg.get("date") or "").strip()
        if not orig_locs or not dest_locs or not dt:
            raise ValueError(f"Invalid leg for Google Flights tfs: {leg!r}")
        norm_legs.append((orig_locs, dest_locs))
        ld = bytearray()
        ld += _pb_field_str(2, dt)
        if leg.get("max_stops") is not None:
            ld += _pb_field_varint(5, max(0, int(leg["max_stops"])))
        for al in leg.get("airlines") or []:
            code = str(al).strip().upper()
            if code:
                ld += _pb_field_str(6, code)
        for o_loc in orig_locs:
            ld += _pb_field_bytes(13, _pb_gf_location(o_loc))
        for d_loc in dest_locs:
            ld += _pb_field_bytes(14, _pb_gf_location(d_loc))
        buf += _pb_field_bytes(3, bytes(ld))

    for _ in range(max(1, int(adults))):
        buf += _pb_field_varint(8, 1)  # ADULT
    for _ in range(max(0, int(children))):
        buf += _pb_field_varint(8, 2)  # CHILD
    for _ in range(max(0, int(infants_in_seat))):
        buf += _pb_field_varint(8, 3)  # INFANT_IN_SEAT
    for _ in range(max(0, int(infants_on_lap))):
        buf += _pb_field_varint(8, 4)  # INFANT_ON_LAP

    seat_val = _CABIN_TO_GF.get(str(cabin or "ECONOMY").strip().upper(), 1)
    buf += _pb_field_varint(9, seat_val)
    buf += _pb_field_varint(14, 1)  # Specific date mode
    buf += _pb_field_bytes(16, _pb_field_varint(1, -1))

    t_norm = str(trip_type or "").strip().upper()
    is_sym_rt = (
        len(norm_legs) == 2
        and norm_legs[0][0] == norm_legs[1][1]
        and norm_legs[0][1] == norm_legs[1][0]
    )
    if t_norm == "ROUND_TRIP" or (not t_norm and is_sym_rt):
        trip_val = 1
    elif t_norm in ("MULTI_CITY", "OPEN_JAW") or (not t_norm and len(legs) >= 2):
        trip_val = 3  # MULTI_CITY / OPEN_JAW
    else:
        trip_val = 2  # ONE_WAY
    buf += _pb_field_varint(19, trip_val)

    if exclude_basic_economy:
        buf += _pb_field_varint(25, 1)

    return base64.urlsafe_b64encode(bytes(buf)).decode("ascii").rstrip("=")


def encode_google_explore_tfs(
    origin: str,
    *,
    destination_hint: str = "Europe",
    depart_date: str | None = None,
    return_date: str | None = None,
    one_way: bool = False,
    cabin: str = "ECONOMY",
    adults: int = 1,
) -> str:
    """Encode a Google Flights Explore `tfs` Protobuf query string matching Chrome's native Explore wire layout.

    Verified against live Chrome Explore URLs:
      - field 1=28, field 2=3 (Explore)
      - field 3 (outbound leg): optional date (f2) + origin Location (f13); NO f14 inside leg!
      - optional second field 3 (return leg for RT): return date (f2) + origin Location as return dest (f14)
      - field 8=passengers, field 9=seat, field 14=1 (specific date) or 2 (flexible), field 16={f1=-1}, field 19=trip
      - field 22={f2=region_mid} (top-level Explore destination region Freebase MID, e.g. '/m/02j9z' for Europe)
    """
    orig_raw = str(origin or "").strip()
    if not orig_raw:
        raise ValueError("Origin is required for Google Explore tfs")
    is_ow = bool(one_way or not return_date)
    has_date = bool(depart_date and str(depart_date).strip())
    buf = bytearray()
    buf += _pb_field_varint(1, 28)
    buf += _pb_field_varint(2, 3)  # Explore page type

    leg1 = bytearray()
    if has_date:
        leg1 += _pb_field_str(2, str(depart_date).strip()[:10])
    leg1 += _pb_field_bytes(13, _pb_gf_location(orig_raw))
    buf += _pb_field_bytes(3, bytes(leg1))

    if (not is_ow) and return_date and str(return_date).strip():
        leg2 = bytearray()
        leg2 += _pb_field_str(2, str(return_date).strip()[:10])
        leg2 += _pb_field_bytes(14, _pb_gf_location(orig_raw))
        buf += _pb_field_bytes(3, bytes(leg2))

    for _ in range(max(1, int(adults))):
        buf += _pb_field_varint(8, 1)
    seat_val = _CABIN_TO_GF.get(str(cabin or "ECONOMY").strip().upper(), 1)
    buf += _pb_field_varint(9, seat_val)
    buf += _pb_field_varint(14, 1 if has_date else 2)  # 1=specific date, 2=flexible
    buf += _pb_field_bytes(16, _pb_field_varint(1, -1))
    buf += _pb_field_varint(19, 2 if is_ow else 1)

    hint_s = str(destination_hint or "").strip()
    region_mid = hint_s if hint_s.startswith(("/m/", "/g/")) else _GOOGLE_REGION_MIDS.get(hint_s, "")
    if region_mid:
        buf += _pb_field_bytes(22, _pb_field_str(2, region_mid))

    return base64.urlsafe_b64encode(bytes(buf)).decode("ascii").rstrip("=")


# Google Flights UI-state `tfu` token that opens the `Cheapest` tab already expanded (eliminates ~4s async render lag)
GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU = "EgoIABABGAAgAigB"


_GF_AUTO_CURRENCY_TOKENS = {"AUTO", "NONE", "OMIT", "LOCAL"}


def _normalize_gf_currency(gf_currency: str | None, fallback_currency: str = "CNY") -> str | None:
    """Resolve Google Flights URL currency: None means omit &curr= (visitor POS auto-currency)."""
    if gf_currency is None or not str(gf_currency).strip():
        fb = str(fallback_currency or "CNY").strip().upper()
        return None if fb in _GF_AUTO_CURRENCY_TOKENS else (fb or "CNY")
    tok = str(gf_currency).strip().upper()
    if tok in _GF_AUTO_CURRENCY_TOKENS:
        return None
    return tok


def build_google_flights_url(
    legs: list[dict[str, Any]],
    *,
    cabin: str = "ECONOMY",
    trip_type: str | None = None,
    adults: int = 1,
    currency: str | None = "CNY",
    hl: str = "en",
    tfu: str | None = None,
) -> str:
    """Build a direct, clickable Google Flights search URL using the encoded Protobuf `tfs`.

    Pass `currency=None` or `currency="auto"` to omit `&curr=` (prevents Google Flights "Oops" on non-CN IPs).
    Safely falls back to a human-readable `?q=...` URL if a caller passes an unverified multi-airport city name.
    """
    try:
        tfs = encode_google_tfs(legs, cabin=cabin, trip_type=trip_type, adults=adults)
    except ValueError:
        if not legs:
            raise
        l0 = legs[0]
        o0 = l0.get("origin")
        d0 = l0.get("destination")
        o_txt = " ".join(str(x) for x in o0) if isinstance(o0, (list, tuple)) else str(o0 or "")
        d_txt = " ".join(str(x) for x in d0) if isinstance(d0, (list, tuple)) else str(d0 or "")
        dt0 = str(l0.get("date") or "").strip()
        q_s = f"Flights from {o_txt} to {d_txt}" + (f" on {dt0}" if dt0 else "")
        if len(legs) >= 2 and str(legs[1].get("date") or "").strip():
            q_s += f" through {str(legs[1]['date']).strip()}"
        fb_p: dict[str, str] = {"q": q_s, "hl": hl}
        if currency is not None:
            c_tok = str(currency).strip().upper()
            if c_tok and c_tok not in _GF_AUTO_CURRENCY_TOKENS:
                fb_p["curr"] = c_tok
        return f"https://www.google.com/travel/flights?{urllib.parse.urlencode(fb_p)}"
    params: dict[str, str] = {"tfs": tfs}
    if tfu and str(tfu).strip():
        params["tfu"] = str(tfu).strip()
    params["hl"] = hl
    if currency is not None:
        c_tok = str(currency).strip().upper()
        if c_tok and c_tok not in _GF_AUTO_CURRENCY_TOKENS:
            params["curr"] = c_tok
    qs = urllib.parse.urlencode(params)
    return f"https://www.google.com/travel/flights/search?{qs}"


def _build_gf_rpc_segment(leg: dict[str, Any]) -> list[Any]:
    max_stops = leg.get("max_stops")
    stops_val = 0 if max_stops is None else max(0, int(max_stops)) + 1
    airlines = [str(a).strip().upper() for a in (leg.get("airlines") or []) if str(a).strip()] or None
    return [
        [[[str(leg["origin"]).strip().upper(), 0]]],
        [[[str(leg["destination"]).strip().upper(), 0]]],
        None,
        stops_val,
        airlines,
        None,
        str(leg["date"]).strip(),
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        3,
    ]


def build_google_shopping_f_req(
    legs: list[dict[str, Any]],
    *,
    cabin: str = "ECONOMY",
    adults: int = 1,
    children: int = 0,
    infants_in_seat: int = 0,
    infants_on_lap: int = 0,
    sort_cheapest: bool = True,
    exclude_basic_economy: bool = False,
    selected_outbound_token: str | None = None,
) -> str:
    """Build URL-encoded `f.req` form value for Google Flights GetShoppingResults RPC (outbound or 2nd-leg return)."""
    seat_val = _CABIN_TO_GF.get(str(cabin or "ECONOMY").strip().upper(), 1)
    is_sym_rt = (
        len(legs) == 2
        and str(legs[0].get("origin") or "").strip().upper() == str(legs[1].get("destination") or "").strip().upper()
        and str(legs[0].get("destination") or "").strip().upper() == str(legs[1].get("origin") or "").strip().upper()
    )
    trip_val = 2 if len(legs) <= 1 else (1 if is_sym_rt else 3)
    segments = [_build_gf_rpc_segment(lg) for lg in legs]
    settings = [
        None, None, trip_val, None, [], seat_val,
        [max(1, int(adults)), max(0, int(children)), max(0, int(infants_in_seat)), max(0, int(infants_on_lap))],
        None, None, None, None, None, None,
        segments,
        None, None, None, 1,
        None, None, None, None, None, None, None, None, None, None,
        1 if exclude_basic_economy else 0,
    ]
    selected_arr = [selected_outbound_token] if selected_outbound_token else []
    filters = [selected_arr, settings, 2 if sort_cheapest else 1, 1, 0, 1]
    wrapped = json.dumps([None, json.dumps(filters, separators=(",", ":"))], separators=(",", ":"))
    return urllib.parse.quote(wrapped)


def build_google_calendar_f_req(
    origin: str,
    destination: str,
    from_date: str,
    to_date: str,
    *,
    return_trip_days: int | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    max_stops: int | None = None,
    airlines: list[str] | None = None,
) -> str:
    """Build URL-encoded `f.req` form value for Google Flights GetCalendarGraph RPC."""
    seat_val = _CABIN_TO_GF.get(str(cabin or "ECONOMY").strip().upper(), 1)
    is_rt = bool(return_trip_days and int(return_trip_days) > 0)
    trip_val = 1 if is_rt else 2
    out_seg = _build_gf_rpc_segment(
        {"origin": origin, "destination": destination, "date": from_date, "max_stops": max_stops, "airlines": airlines}
    )
    segs = [out_seg]
    if is_rt:
        ret_seg = _build_gf_rpc_segment(
            {"origin": destination, "destination": origin, "date": to_date, "max_stops": max_stops, "airlines": airlines}
        )
        ret_seg[-1] = 1
        segs.append(ret_seg)
    settings = [
        None, None, trip_val, None, [], seat_val,
        [max(1, int(adults)), 0, 0, 0],
        None, None, None, None, None, None,
        segs,
        None, None, None, 1,
    ]
    if is_rt:
        inner = [None, settings, [from_date, to_date], None, [int(return_trip_days), int(return_trip_days)]]
    else:
        inner = [None, settings, [from_date, to_date]]
    wrapped = json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":"))
    return urllib.parse.quote(wrapped)


def _safe_idx(obj: Any, path: list[int], default: Any = None) -> Any:
    cur = obj
    for idx in path:
        if not isinstance(cur, list) or idx < 0 or idx >= len(cur):
            return default
        cur = cur[idx]
    return cur


def _fmt_gf_local_dt(date_arr: Any, time_arr: Any) -> str:
    if not isinstance(date_arr, list) or len(date_arr) < 3:
        return ""
    try:
        y, m, d = int(date_arr[0]), int(date_arr[1]), int(date_arr[2])
    except (TypeError, ValueError):
        return ""
    hh, mm = 0, 0
    if isinstance(time_arr, list):
        if len(time_arr) >= 1 and time_arr[0] is not None:
            hh = int(time_arr[0])
        if len(time_arr) >= 2 and time_arr[1] is not None:
            mm = int(time_arr[1])
    return f"{y:04d}-{m:02d}-{d:02d}T{hh:02d}:{mm:02d}:00"


def extract_google_price_insights(payload: list[Any], *, currency: str = "USD") -> dict[str, Any] | None:
    """Extract Google Flights Price Insights (low/typical/high + typical price range) from payload[5]."""
    block = _safe_idx(payload, [5])
    if not isinstance(block, list) or not block:
        return None
    # Observed Google Flights shapes:
    #   [lowest_price_block, level_or_range, [low_typ, high_typ], ...]
    #   e.g. [[None, 3120], 1, [[None, 3800], [None, 5400]], ...] or [3120, "low", [3800, 5400]]
    def _num(x: Any) -> float | None:
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            return float(x)
        if isinstance(x, list):
            for el in x:
                if isinstance(el, (int, float)) and not isinstance(el, bool) and el > 0:
                    return float(el)
        return None

    lowest = _num(_safe_idx(block, [0]))
    level_raw = _safe_idx(block, [1])
    level_map = {1: "low", 2: "typical", 3: "high"}
    if isinstance(level_raw, int) and level_raw in level_map:
        level = level_map[level_raw]
    elif isinstance(level_raw, str) and level_raw.strip().lower() in ("low", "typical", "high"):
        level = level_raw.strip().lower()
    else:
        level = "unknown"

    typical_low: float | None = None
    typical_high: float | None = None
    rng = _safe_idx(block, [2])
    if isinstance(rng, list) and len(rng) >= 2:
        typical_low = _num(rng[0])
        typical_high = _num(rng[1])

    # Guard against non-price metadata/enum integers (e.g. [5, None, [None, 2705]]) in ds:1 payload[5]
    min_sane_fare = 20.0
    if lowest is not None and (lowest < min_sane_fare or (typical_high is not None and typical_high >= 100 and lowest < typical_high * 0.05)):
        lowest = None
    if typical_low is not None and typical_low < min_sane_fare:
        typical_low = None
    if typical_high is not None and typical_high < min_sane_fare:
        typical_high = None
    if typical_low is not None and typical_high is not None and typical_low > typical_high:
        typical_low, typical_high = typical_high, typical_low

    if level == "unknown" and (lowest is None or typical_low is None or typical_high is None):
        return None
    if lowest is None and typical_low is None and level == "unknown":
        return None
    if level == "unknown" and lowest is not None and typical_low is not None and typical_high is not None:
        if lowest < typical_low:
            level = "low"
        elif lowest > typical_high:
            level = "high"
        else:
            level = "typical"

    return {
        "source": "Google_Flights",
        "currency": currency.upper(),
        "level": level,
        "lowest_price": round(lowest, 2) if lowest is not None else None,
        "typical_low": round(typical_low, 2) if typical_low is not None else None,
        "typical_high": round(typical_high, 2) if typical_high is not None else None,
    }


def decode_google_payload(
    payload: list[Any],
    *,
    currency: str = "USD",
    booking_url: str = "",
    max_results: int = 30,
    expected_legs: int = 1,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Decode Google Flights nested-list payload (from GetShoppingResults RPC or HTML ds:1)."""
    if not isinstance(payload, list):
        return [], None
    insights = extract_google_price_insights(payload, currency=currency)
    best = _safe_idx(payload, [2, 0]) or []
    other = _safe_idx(payload, [3, 0]) or []
    raw_items: list[Any] = []
    if isinstance(best, list):
        raw_items.extend(best)
    if isinstance(other, list):
        raw_items.extend(other)

    itineraries: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_items):
        if len(itineraries) >= max_results:
            break
        flight_obj = _safe_idx(entry, [0])
        fare_obj = _safe_idx(entry, [1, 0])
        price = _safe_idx(fare_obj, [1]) if isinstance(fare_obj, list) else None
        if not isinstance(flight_obj, list) or not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
            continue
        raw_segs = _safe_idx(flight_obj, [2])
        if not isinstance(raw_segs, list) or not raw_segs:
            continue

        segs: list[dict[str, Any]] = []
        airlines_seen: list[str] = []
        for s in raw_segs:
            if not isinstance(s, list):
                continue
            dep_iata = str(_safe_idx(s, [3]) or "").strip().upper()
            arr_iata = str(_safe_idx(s, [6]) or "").strip().upper()
            dep_local = _fmt_gf_local_dt(_safe_idx(s, [20]), _safe_idx(s, [8]))
            arr_local = _fmt_gf_local_dt(_safe_idx(s, [21]), _safe_idx(s, [10]))
            carrier = str(_safe_idx(s, [22, 0]) or "").strip().upper()
            fnum = str(_safe_idx(s, [22, 1]) or "").strip()
            op_fno = f"{carrier}{fnum}" if (carrier or fnum) else f"GF{idx+1}"
            al_name = str(_safe_idx(s, [22, 3]) or "").strip()
            if al_name and al_name not in airlines_seen:
                airlines_seen.append(al_name)
            dur_min = _safe_idx(s, [11])
            if not dep_iata or not arr_iata or not dep_local or not arr_local:
                continue
            seg_rec: dict[str, Any] = {
                "operating_flight_no": op_fno,
                "dep_iata": dep_iata,
                "arr_iata": arr_iata,
                "dep_local": dep_local,
                "arr_local": arr_local,
            }
            if isinstance(dur_min, int) and dur_min > 0:
                seg_rec["duration_min"] = dur_min
            if al_name:
                seg_rec["airline"] = al_name
            aircraft = _safe_idx(s, [17])
            if isinstance(aircraft, str) and aircraft.strip():
                seg_rec["aircraft"] = aircraft.strip()
            segs.append(seg_rec)

        if not segs:
            continue
        seller_suffix = f" ({'/'.join(airlines_seen[:2])})" if airlines_seen else ""
        tk_obj: dict[str, Any] = {
            "seller": f"Google Flights{seller_suffix}",
            "seller_type": "OTA",
            "verification_tier": "DISCOVERED",
            "currency": currency.upper(),
            "price_orig": str(round(float(price), 2)),
            "baggage_summary": "未核实（待L3预订页确认）",
            "booking_url": booking_url,
            "segment_indices": list(range(len(segs))),
        }
        if expected_legs > 1:
            tk_obj["note"] = "Google RPC outbound slice (round-trip starting total; verify full return leg on L3)"
        ret_token = _safe_idx(entry, [1, 1])
        dep_ymd_gf = re.sub(r"[^0-9]", "", str(segs[0].get("dep_local") or "")[:10])
        fno_slug_gf = re.sub(r"[^a-z0-9]", "", str(segs[0].get("operating_flight_no") or segs[0].get("flight_no") or "").lower())
        gf_id_parts = ["gf"]
        if len(dep_ymd_gf) == 8:
            gf_id_parts.append(dep_ymd_gf)
        gf_id_parts.extend([segs[0]["dep_iata"].lower(), segs[-1]["arr_iata"].lower()])
        if fno_slug_gf:
            gf_id_parts.append(fno_slug_gf)
        gf_id_parts.append(f"{idx+1:02d}")
        it_obj: dict[str, Any] = {
            "itinerary_id": "-".join(gf_id_parts),
            "provider": "Google_Flights",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": segs}],
            "tickets": [tk_obj],
        }
        if expected_legs > 1 and isinstance(ret_token, str) and ret_token.strip():
            it_obj["_gf_return_token"] = ret_token.strip()
        itineraries.append(it_obj)
    return itineraries, insights


def parse_google_batchexecute(raw_text: str) -> list[Any]:
    """Decode anti-XSSI Google batchexecute / RPC response lines and detect ErrorResponse challenges."""
    cleaned = raw_text.lstrip()
    if cleaned.startswith(")]}'"):
        cleaned = cleaned[4:].lstrip()
    if not cleaned:
        raise ProviderChallengeError("UPSTREAM_CHALLENGE", "Empty Google RPC response")

    payloads: list[Any] = []
    for line in cleaned.splitlines():
        ln = line.strip()
        if not ln.startswith("["):
            continue
        try:
            frames = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not isinstance(frames, list):
            continue
        for fr in frames:
            if not isinstance(fr, list) or not fr:
                continue
            if fr[0] == "er":
                code = fr[5] if len(fr) > 5 else "unknown"
                raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google RPC error frame ({code})")
            if fr[0] == "wrb.fr":
                if len(fr) >= 3 and isinstance(fr[2], str) and fr[2].strip():
                    try:
                        payloads.append(json.loads(fr[2]))
                    except json.JSONDecodeError:
                        continue
                elif len(fr) >= 6 and isinstance(fr[5], list) and fr[5]:
                    grpc_code = fr[5][0]
                    if isinstance(grpc_code, int) and not isinstance(grpc_code, bool) and grpc_code != 0:
                        raise ProviderChallengeError(
                            "UPSTREAM_CHALLENGE",
                            f"Google Flights RPC returned gRPC status {grpc_code} (edge verification/rate guard)",
                        )
    return payloads


def parse_google_html_ds1(html: str) -> list[Any]:
    """Extract `AF_initDataCallback({key:'ds:1', data:...})` payload from Google Flights HTML."""
    head_low = html[:32768].lower()
    if (
        "<title>verifying" in head_low
        or "sorry/index" in head_low
        or "g-recaptcha" in head_low
        or "captcha" in head_low
        or "g-recaptcha" in html.lower()
    ):
        raise ProviderChallengeError(
            "BLOCKED_BY_CAPTCHA",
            "Google Flights returned an anti-bot verification challenge (circuit-broken; no bypass attempted)",
        )
    m = re.search(r"AF_initDataCallback\(\{key:\s*'ds:1'[^}]*?data:(.*?),\s*sideChannel:", html, re.S)
    if not m:
        m = re.search(r'<script[^>]*class="ds:1"[^>]*>.*?data:(.*?)(?:,\s*sideChannel:|\}\);)', html, re.S)
    if not m:
        raise ProviderChallengeError("UPSTREAM_CHALLENGE", "Google Flights HTML did not include ds:1 flight data")
    data_str = m.group(1).strip()
    if data_str.endswith("errorHasStatus: true"):
        return []
    return json.loads(data_str)


def parse_google_calendar_payload(payload: list[Any], *, currency: str = "USD") -> list[dict[str, Any]]:
    """Decode Google Flights GetCalendarGraph payload into sorted `{date, return_date, price, currency}` points."""
    entries = _safe_idx(payload, [1])
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for row in entries:
        if not isinstance(row, list) or len(row) < 3:
            continue
        dep_d = str(row[0] or "").strip()
        ret_d = str(row[1] or "").strip() or None
        price = _safe_idx(row, [2, 0, 1])
        if not dep_d or not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
            continue
        out.append(
            {
                "provider": "Google_Flights",
                "date": dep_d,
                "return_date": ret_d,
                "price": round(float(price), 2),
                "currency": currency.upper(),
            }
        )
    out.sort(key=lambda x: (x["date"], x["price"]))
    return out


def search_google_flights(
    origin: str,
    destination: str,
    departure_date: str,
    *,
    return_date: str | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    timeout: float = 15.0,
    max_results: int = 25,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Query Google Flights directly via RPC (`GetShoppingResults`) with `tfs` Protobuf fallback."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    curr = currency.strip().upper() or "CNY"
    legs: list[dict[str, Any]] = [
        {"origin": orig, "destination": dest, "date": departure_date, "max_stops": max_stops, "airlines": airlines}
    ]
    if return_date:
        legs.append(
            {"origin": dest, "destination": orig, "date": return_date, "max_stops": max_stops, "airlines": airlines}
        )
    manual_url = build_google_flights_url(legs, cabin=cabin, adults=adults, currency=curr)
    gl = _CURRENCY_TO_GL.get(curr, "US")

    # Path A: GetShoppingResults RPC (R2: 1x 15-30s backoff ONLY on pure transient timeout/reset/504; ZERO retry on CAPTCHA/403/429/502/503)
    rpc_err: ProviderChallengeError | None = None
    try:
        f_req = build_google_shopping_f_req(legs, cabin=cabin, adults=adults, sort_cheapest=True)
        rpc_qs = urllib.parse.urlencode({"hl": "en", "gl": gl, "curr": curr})
        rpc_url = f"{GOOGLE_SHOPPING_RPC_URL}?{rpc_qs}"
        status, body, _ = _http_request_with_r2_retry(
            rpc_url,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            data=f"f.req={f_req}".encode("utf-8"),
            timeout=timeout,
            abort_event=abort_event,
            label="Google Flights RPC",
            manual_url=manual_url,
        )
        cap_sig = _body_has_captcha_challenge(body)
        if cap_sig:
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Flights challenge ({cap_sig}, HTTP {status})", manual_url)
        if status == 403:
            raise ProviderChallengeError("BLOCKED_BY_ACCESS_DENIED", f"Google Flights HTTP {status}", manual_url)
        if status == 429:
            raise ProviderChallengeError("RATE_LIMITED", f"Google Flights HTTP {status}", manual_url)
        if status == 504:
            raise ProviderChallengeError("TIMEOUT_RETRY_EXHAUSTED", "Google Flights RPC HTTP 504 persisted after 1 backoff retry", manual_url)
        if status in (502, 503):
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Flights HTTP {status}", manual_url)
        if status != 200:
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Flights HTTP {status}", manual_url)
        payloads = parse_google_batchexecute(body.decode("utf-8", errors="replace"))
        if payloads:
            its, insights = decode_google_payload(
                payloads[0], currency=curr, booking_url=manual_url, max_results=max_results, expected_legs=len(legs)
            )
            if len(legs) == 2 and its and its[0].get("_gf_return_token"):
                top_out = its[0]
                tok = str(top_out.pop("_gf_return_token"))
                try:
                    st2, body2, _ = _http_request_with_r2_retry(
                        rpc_url,
                        method="POST",
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                            "Accept-Language": "en-US,en;q=0.9",
                        },
                        data=f"f.req={build_google_shopping_f_req(legs, cabin=cabin, adults=adults, sort_cheapest=True, selected_outbound_token=tok)}".encode("utf-8"),
                        timeout=min(timeout, 10.0),
                        abort_event=abort_event,
                        label="Google Flights return-leg RPC",
                        manual_url=manual_url,
                    )
                except ProviderChallengeError as pe2:
                    for _it_c in its:
                        _it_c.pop("_gf_return_token", None)
                        _it_c.setdefault("gap_reason", pe2.status)
                    return {
                        "provider": "Google_Flights",
                        "status": pe2.status,
                        "method": "CIRCUIT_BROKEN",
                        "elapsed_seconds": round(time.perf_counter() - t0, 2),
                        "itineraries": [],
                        "outbound_leads": its,
                        "price_insights": insights,
                        "manual_url": manual_url,
                        "error": str(pe2),
                    }
                cap_sig2 = _body_has_captcha_challenge(body2)
                if cap_sig2:
                    for _it_c in its:
                        _it_c.pop("_gf_return_token", None)
                        _it_c.setdefault("gap_reason", "RETURN_LEG_CAPTCHA")
                    return {
                        "provider": "Google_Flights",
                        "status": "BLOCKED_BY_CAPTCHA",
                        "method": "CIRCUIT_BROKEN",
                        "elapsed_seconds": round(time.perf_counter() - t0, 2),
                        "itineraries": [],
                        "outbound_leads": its,
                        "price_insights": insights,
                        "manual_url": manual_url,
                        "error": f"Google Flights return-leg challenge ({cap_sig2}, HTTP {st2})",
                        "remediation": "Return-leg RPC hit CAPTCHA; outbound leads preserved separately without emitting unpaired RT. Open manual_url without automation.",
                    }
                if st2 in (403, 429, 502, 503, 504) or st2 != 200:
                    st2_lbl = (
                        "BLOCKED_BY_ACCESS_DENIED" if st2 == 403
                        else ("RATE_LIMITED" if st2 == 429
                              else ("TIMEOUT_RETRY_EXHAUSTED" if st2 == 504 else "UPSTREAM_CHALLENGE"))
                    )
                    for _it_c in its:
                        _it_c.pop("_gf_return_token", None)
                        _it_c.setdefault("gap_reason", st2_lbl)
                    return {
                        "provider": "Google_Flights",
                        "status": st2_lbl,
                        "method": "CIRCUIT_BROKEN",
                        "elapsed_seconds": round(time.perf_counter() - t0, 2),
                        "itineraries": [],
                        "outbound_leads": its,
                        "price_insights": insights,
                        "manual_url": manual_url,
                        "error": f"Google Flights return-leg HTTP {st2}",
                    }
                if st2 == 200:
                    try:
                        pl2 = parse_google_batchexecute(body2.decode("utf-8", errors="replace"))
                        if pl2:
                            ret_its, _ = decode_google_payload(pl2[0], currency=curr, booking_url=manual_url, max_results=10)
                            out_segs0 = (top_out.get("legs") or [{}])[0].get("segments") or []
                            o0_dep_g = str(out_segs0[0].get("dep_iata") or "").upper() if out_segs0 else ""
                            o0_arr_g = str(out_segs0[-1].get("arr_iata") or "").upper() if out_segs0 else ""
                            o0_dt_g = str(out_segs0[0].get("dep_local") or "")[:10] if out_segs0 else ""
                            _gf_o_pool = _expand_metro_pool_rt(_norm_gf_loc_list(legs[0].get("origin"))) if legs else set()
                            _gf_d_pool = _expand_metro_pool_rt(_norm_gf_loc_list(legs[0].get("destination"))) if legs else set()
                            _gf_exp_ret_d = str(legs[1].get("date") or "")[:10] if len(legs) >= 2 else ""
                            matched_ret = None
                            for r_cand in (ret_its or []):
                                r_lgs = r_cand.get("legs") or []
                                if not r_lgs or not r_lgs[0].get("segments"):
                                    continue
                                rs0 = r_lgs[0]["segments"]
                                rd_i = str(rs0[0].get("dep_iata") or "").upper()
                                ra_i = str(rs0[-1].get("arr_iata") or "").upper()
                                r_dt_g = str(rs0[0].get("dep_local") or "")[:10]
                                if o0_dep_g and o0_arr_g and _same_metro_or_iata_rt(o0_dep_g, rd_i) and _same_metro_or_iata_rt(o0_arr_g, ra_i):
                                    continue
                                if _gf_o_pool and ra_i and ra_i not in _gf_o_pool:
                                    continue
                                if not _gf_o_pool and o0_dep_g and ra_i and not _same_metro_or_iata_rt(o0_dep_g, ra_i):
                                    continue
                                if _gf_d_pool and rd_i and rd_i not in _gf_d_pool:
                                    continue
                                if not _gf_d_pool and o0_arr_g and rd_i and not _same_metro_or_iata_rt(o0_arr_g, rd_i):
                                    continue
                                if len(o0_dt_g) == 10 and len(r_dt_g) == 10 and r_dt_g < o0_dt_g:
                                    continue
                                if len(_gf_exp_ret_d) == 10 and len(r_dt_g) == 10 and r_dt_g != _gf_exp_ret_d:
                                    continue
                                matched_ret = r_cand
                                break
                            if matched_ret is not None:
                                top_out["legs"].append(matched_ret["legs"][0])
                                tot_s = sum(len(lg["segments"]) for lg in top_out["legs"])
                                top_out["tickets"][0]["segment_indices"] = list(range(tot_s))
                                top_out["tickets"][0]["price_orig"] = matched_ret["tickets"][0]["price_orig"]
                                top_out["tickets"][0].pop("note", None)
                    except Exception:
                        pass
            for it in its:
                it.pop("_gf_return_token", None)
            _gf_orig_p = _norm_gf_loc_list(legs[0].get("origin")) if legs else None
            _gf_dest_p = _norm_gf_loc_list(legs[0].get("destination")) if legs else None
            _gf_dep_ds = {str(legs[0].get("date") or "")[:10]} if (legs and len(str(legs[0].get("date") or "")) >= 10) else None
            _gf_ret_ds = {str(legs[1].get("date") or "")[:10]} if (len(legs) >= 2 and len(str(legs[1].get("date") or "")) >= 10) else None
            paired_rt, unpaired_out = _split_roundtrip_complete_and_leads(
                its,
                is_roundtrip=(len(legs) == 2),
                orig_pool=_gf_orig_p,
                dest_pool=_gf_dest_p,
                allowed_dep_dates=_gf_dep_ds,
                allowed_ret_dates=_gf_ret_ds,
            )
            if len(legs) == 2 and unpaired_out and not paired_rt:
                return {
                    "provider": "Google_Flights",
                    "status": "PARTIAL_OUTBOUND_ONLY",
                    "method": "RPC_GET_SHOPPING_RESULTS_UNPAIRED",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "outbound_leads": unpaired_out,
                    "price_insights": insights,
                    "manual_url": manual_url,
                }
            its = paired_rt
            res_ok_g: dict[str, Any] = {
                "provider": "Google_Flights",
                "status": "PRICED" if its else "NO_FARE",
                "method": "RPC_GET_SHOPPING_RESULTS",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": its,
                "price_insights": insights,
                "manual_url": manual_url,
            }
            if unpaired_out:
                res_ok_g["outbound_leads"] = unpaired_out
            return res_ok_g
    except _AbortedByBreakerError as ab_e:
        return {
            "provider": "Google_Flights",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "price_insights": None,
            "manual_url": manual_url,
            "error": str(ab_e),
        }
    except ProviderChallengeError as pe:
        return {
            "provider": "Google_Flights",
            "status": pe.status,
            "method": "CIRCUIT_BROKEN",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "price_insights": None,
            "manual_url": manual_url,
            "error": str(pe),
            "remediation": "Use remaining live providers or open manual_url via local Chrome CDP (never bypass CAPTCHA).",
        }
    except Exception as exc:
        rpc_err = ProviderChallengeError("FAILED", str(exc), manual_url)

    # Path B: Single polite fallback to Protobuf `tfs` HTML GET (ONLY on HTTP 200 RPC schema mismatch)
    try:
        status, body, _ = _http_request_with_r2_retry(
            manual_url,
            method="GET",
            headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Cookie": "CONSENT=PENDING+987; SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiAo_CmBg",
            },
            timeout=timeout,
            abort_event=abort_event,
            label="Google Flights HTML",
            manual_url=manual_url,
        )
        cap_sig_b = _body_has_captcha_challenge(body)
        if cap_sig_b:
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Flights HTML challenge ({cap_sig_b}, HTTP {status})", manual_url)
        if status == 403:
            raise ProviderChallengeError("BLOCKED_BY_ACCESS_DENIED", f"Google Flights HTML HTTP {status}", manual_url)
        if status == 429:
            raise ProviderChallengeError("RATE_LIMITED", f"Google Flights HTML HTTP {status}", manual_url)
        if status == 504:
            raise ProviderChallengeError("TIMEOUT_RETRY_EXHAUSTED", "Google Flights HTML HTTP 504 persisted after 1 backoff retry", manual_url)
        if status != 200:
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Flights HTML HTTP {status}", manual_url)
        ds1 = parse_google_html_ds1(body.decode("utf-8", errors="replace"))
        its, insights = decode_google_payload(
            ds1, currency=curr, booking_url=manual_url, max_results=max_results, expected_legs=len(legs)
        )
        for _it in its:
            _it.pop("_gf_return_token", None)
        paired_b, unpaired_b = _split_roundtrip_complete_and_leads(
            its,
            is_roundtrip=(len(legs) == 2),
            orig_pool=_norm_gf_loc_list(legs[0].get("origin")) if legs else None,
            dest_pool=_norm_gf_loc_list(legs[0].get("destination")) if legs else None,
            allowed_dep_dates={str(legs[0].get("date") or "")[:10]} if (legs and legs[0].get("date")) else None,
            allowed_ret_dates={str(legs[1].get("date") or "")[:10]} if (len(legs) >= 2 and legs[1].get("date")) else None,
        )
        if len(legs) == 2 and unpaired_b and not paired_b:
            return {
                "provider": "Google_Flights",
                "status": "NO_FARE",
                "method": "PROTOBUF_TFS_HTML_UNPAIRED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "outbound_leads": unpaired_b,
                "price_insights": insights,
                "manual_url": manual_url,
            }
        res_b: dict[str, Any] = {
            "provider": "Google_Flights",
            "status": "PRICED" if paired_b else "NO_FARE",
            "method": "PROTOBUF_TFS_HTML",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": paired_b,
            "price_insights": insights,
            "manual_url": manual_url,
        }
        if unpaired_b:
            res_b["outbound_leads"] = unpaired_b
        return res_b
    except _AbortedByBreakerError as ab_b:
        return {
            "provider": "Google_Flights",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "price_insights": None,
            "manual_url": manual_url,
            "error": str(ab_b),
        }
    except ProviderChallengeError as pe:
        err_status = pe.status
        err_msg = str(pe)
    except Exception as exc:
        err_status = rpc_err.status if rpc_err else "FAILED"
        err_msg = f"{rpc_err}; html fallback: {exc}" if rpc_err else str(exc)

    return {
        "provider": "Google_Flights",
        "status": err_status,
        "method": "CIRCUIT_BROKEN",
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "itineraries": [],
        "price_insights": None,
        "manual_url": manual_url,
        "error": err_msg,
        "remediation": "Use remaining live providers or open manual_url via local Chrome CDP (never bypass CAPTCHA).",
    }


def search_google_calendar(
    origin: str,
    destination: str,
    from_date: str,
    to_date: str,
    *,
    return_trip_days: int | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    timeout: float = 15.0,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Query Google Flights GetCalendarGraph RPC for multi-day lowest fares."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    curr = currency.strip().upper() or "CNY"
    gl = _CURRENCY_TO_GL.get(curr, "US")
    manual_url = build_google_flights_url(
        [{"origin": orig, "destination": dest, "date": from_date, "max_stops": max_stops, "airlines": airlines}],
        cabin=cabin,
        adults=adults,
        currency=curr,
    )
    try:
        f_req = build_google_calendar_f_req(
            orig,
            dest,
            from_date,
            to_date,
            return_trip_days=return_trip_days,
            cabin=cabin,
            adults=adults,
            max_stops=max_stops,
            airlines=airlines,
        )
        cal_qs = urllib.parse.urlencode({"hl": "en", "gl": gl, "curr": curr})
        status, body, _ = _http_request_with_r2_retry(
            f"{GOOGLE_CALENDAR_RPC_URL}?{cal_qs}",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
            data=f"f.req={f_req}".encode("utf-8"),
            timeout=timeout,
            abort_event=abort_event,
            label="Google Calendar",
            manual_url=manual_url,
        )
        cap_cal = _body_has_captcha_challenge(body)
        if cap_cal:
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Calendar challenge ({cap_cal}, HTTP {status})", manual_url)
        if status == 403:
            raise ProviderChallengeError("BLOCKED_BY_ACCESS_DENIED", f"Google Calendar HTTP {status}", manual_url)
        if status == 429:
            raise ProviderChallengeError("RATE_LIMITED", f"Google Calendar HTTP {status}", manual_url)
        if status == 504:
            raise ProviderChallengeError("TIMEOUT_RETRY_EXHAUSTED", "Google Calendar HTTP 504 persisted after 1 backoff retry", manual_url)
        if status != 200:
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Calendar HTTP {status}", manual_url)
        payloads = parse_google_batchexecute(body.decode("utf-8", errors="replace"))
        pts = parse_google_calendar_payload(payloads[0], currency=curr) if payloads else []
        return {
            "provider": "Google_Flights",
            "status": "PRICED" if pts else "NO_FARE",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "calendar": pts,
            "manual_url": manual_url,
        }
    except _AbortedByBreakerError as ab_c:
        return {
            "provider": "Google_Flights",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "calendar": [],
            "manual_url": manual_url,
            "error": str(ab_c),
        }
    except ProviderChallengeError as pe:
        return {
            "provider": "Google_Flights",
            "status": pe.status,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "calendar": [],
            "manual_url": manual_url,
            "error": str(pe),
        }
    except Exception as exc:
        return {
            "provider": "Google_Flights",
            "status": "FAILED",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "calendar": [],
            "manual_url": manual_url,
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# 2. Kiwi.com Direct (Official zero-API-key Streamable HTTP MCP: https://mcp.kiwi.com)
# ---------------------------------------------------------------------------

def _fmt_kiwi_date(iso_date: str) -> str:
    d = date.fromisoformat(iso_date.strip()[:10])
    return d.strftime("%d/%m/%Y")


def _make_drift_signal(
    provider: str,
    kind: str,
    detail: str,
    *,
    message_zh: str,
    message_en: str,
) -> dict[str, str]:
    """Build a passive, zero-extra-HTTP upstream interface drift alert discovered during normal flight search."""
    return {
        "provider": provider,
        "kind": kind,
        "detail": detail,
        "message_zh": message_zh,
        "message_en": message_en,
        "action_required": "PROACTIVELY_NOTIFY_USER_AND_ASK_CONFIRMATION_BEFORE_EDITING",
    }


def _collect_drift_alerts(signals: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, str]] = []
    for sig in signals:
        if not isinstance(sig, dict):
            continue
        key = (
            str(sig.get("provider") or ""),
            str(sig.get("kind") or ""),
            str(sig.get("detail") or ""),
        )
        if not key[0] or key in seen:
            continue
        seen.add(key)
        out.append({k: str(v) for k, v in sig.items()})
    return out


def _extract_kiwi_rpc_payload(raw_bytes: bytes) -> dict[str, Any]:
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        raise ValueError("Empty Kiwi MCP response")
    rpc_obj: dict[str, Any] | None = None
    if text.startswith("{"):
        rpc_obj = json.loads(text)
    else:
        for line in text.splitlines():
            ln = line.strip()
            if ln.startswith("data:"):
                cand = ln[5:].strip()
                if cand.startswith("{"):
                    rpc_obj = json.loads(cand)
                    break
    if not isinstance(rpc_obj, dict):
        raise ValueError("Unrecognized Kiwi MCP framing")
    if "error" in rpc_obj and rpc_obj["error"]:
        raise RuntimeError(f"Kiwi MCP RPC error: {rpc_obj['error']}")
    res_obj = rpc_obj.get("result") or {}
    if isinstance(res_obj, dict) and res_obj.get("isError"):
        err_texts = [
            str(item.get("text") or "").strip()
            for item in (res_obj.get("content") or [])
            if isinstance(item, dict) and item.get("text")
        ]
        raise RuntimeError(f"Kiwi MCP tool error: {' | '.join(err_texts) or 'isError=true'}")
    content = res_obj.get("content") or [] if isinstance(res_obj, dict) else []
    for item in content:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            t = item["text"].strip()
            if t.startswith("{"):
                return json.loads(t)
    raise ValueError("Kiwi MCP response contained no JSON search payload")


def _norm_iso_local(dt_str: str) -> str:
    s = str(dt_str or "").strip()
    if not s:
        return ""
    # Strip trailing Z or offset so Flight Monitor interprets as airport local time cleanly
    s = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", s)
    s = s.replace(" ", "T")
    if len(s) == 16:
        s += ":00"
    return s


def parse_kiwi_response(
    resp_obj: dict[str, Any],
    *,
    default_currency: str = "EUR",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    max_results: int = 25,
    is_roundtrip: bool = False,
) -> list[dict[str, Any]]:
    """Convert Kiwi MCP JSON payload into Flight Monitor itineraries.
    When `is_roundtrip=True`, unpaired 1-leg items do NOT consume the `max_results` quota for complete 2-leg RT fares."""
    curr = str(resp_obj.get("currency") or default_currency or "EUR").strip().upper()
    allowed_airlines = {a.strip().upper() for a in (airlines or []) if a.strip()}
    itineraries: list[dict[str, Any]] = []
    paired_rt_count = 0

    for idx, item in enumerate(resp_obj.get("itineraries") or []):
        if not is_roundtrip and len(itineraries) >= max_results:
            break
        if not isinstance(item, dict):
            continue
        price = item.get("price")
        if not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
            continue
        out_leg = item.get("outbound")
        if not isinstance(out_leg, dict):
            continue
        raw_legs = [out_leg]
        if isinstance(item.get("inbound"), dict):
            raw_legs.append(item["inbound"])

        fm_legs: list[dict[str, Any]] = []
        total_segs = 0
        carriers_seen: set[str] = set()
        stops_exceeded = False
        airline_mismatch = False
        virtual_interline = False

        for rleg in raw_legs:
            rsegs = rleg.get("segments") or []
            if not isinstance(rsegs, list) or not rsegs:
                # Fallback to leg-level endpoints when segments omitted
                dep_i = str(rleg.get("from") or "").strip().upper()
                arr_i = str(rleg.get("to") or "").strip().upper()
                dep_t = _norm_iso_local(rleg.get("departureTime") or "")
                arr_t = _norm_iso_local(rleg.get("arrivalTime") or "")
                if dep_i and arr_i and dep_t and arr_t:
                    rsegs = [{"from": dep_i, "to": arr_i, "departureTime": dep_t, "arrivalTime": arr_t, "carrier": "KIWI", "flightNumber": str(idx + 1)}]
                else:
                    fm_legs = []
                    break
            stops_cnt = max(0, len(rsegs) - 1)
            if max_stops is not None and stops_cnt > int(max_stops):
                stops_exceeded = True
                break
            leg_segs: list[dict[str, Any]] = []
            prev_carrier = ""
            for s_i, sg in enumerate(rsegs):
                dep_i = str(sg.get("from") or "").strip().upper()
                arr_i = str(sg.get("to") or "").strip().upper()
                dep_t = _norm_iso_local(sg.get("departureTime") or "")
                arr_t = _norm_iso_local(sg.get("arrivalTime") or "")
                carrier = str(sg.get("carrier") or "").strip().upper()
                fno = str(sg.get("flightNumber") or "").strip()
                op_fno = fno if (fno and fno.upper().startswith(carrier)) else f"{carrier}{fno}"
                if not op_fno:
                    op_fno = f"KW{idx+1}{s_i+1}"
                if carrier:
                    carriers_seen.add(carrier)
                if not dep_i or not arr_i or not dep_t or not arr_t:
                    continue
                seg_dict: dict[str, Any] = {
                    "operating_flight_no": op_fno,
                    "dep_iata": dep_i,
                    "arr_iata": arr_i,
                    "dep_local": dep_t,
                    "arr_local": arr_t,
                }
                dur_s = sg.get("durationSeconds")
                if isinstance(dur_s, (int, float)) and dur_s > 0:
                    seg_dict["duration_min"] = int(round(dur_s / 60))
                cname = str(sg.get("carrierName") or "").strip()
                if cname:
                    seg_dict["airline"] = cname
                if s_i > 0 and prev_carrier and carrier and carrier != prev_carrier:
                    # Distinct carriers inside a Kiwi itinerary commonly indicate virtual interlining (self-transfer)
                    seg_dict["self_transfer"] = True
                    virtual_interline = True
                prev_carrier = carrier
                leg_segs.append(seg_dict)
            if not leg_segs:
                fm_legs = []
                break
            fm_legs.append({"segments": leg_segs})
            total_segs += len(leg_segs)

        if stops_exceeded or not fm_legs:
            continue
        if allowed_airlines and not (carriers_seen & allowed_airlines):
            airline_mismatch = True
        if airline_mismatch:
            continue

        booking_url = str(item.get("bookingUrl") or "https://www.kiwi.com/en/").strip()
        carriers_txt = "+".join(sorted(carriers_seen)[:3])
        seller_lbl = f"Kiwi.com ({carriers_txt})" if carriers_txt else "Kiwi.com"
        _hc_flag_keys = (
            "isHiddenCity",
            "hiddenCity",
            "throwawayTicketing",
            "isThrowaway",
            "is_hidden_city",
            "throwaway_ticketing",
            "hidden_city",
        )
        is_hidden_city = any(bool(item.get(k)) for k in _hc_flag_keys)
        if not is_hidden_city:
            for _hk in ("hiddenDestination", "hidden_destination", "hiddenSegments", "hidden_segments"):
                if item.get(_hk):
                    is_hidden_city = True
                    break
        if not is_hidden_city:
            for _tk in ("type", "itineraryType", "hackType", "travelHack", "tags"):
                _tv = str(item.get(_tk) or "").lower()
                if "hidden" in _tv or "throwaway" in _tv:
                    is_hidden_city = True
                    break
        if not is_hidden_city:
            _burl_l = booking_url.lower()
            if any(
                m in _burl_l
                for m in (
                    "hiddencity=1",
                    "hiddencity=true",
                    "hidden_city=1",
                    "hidden_city=true",
                    "throwaway=1",
                    "throwaway=true",
                    "hidden-city",
                )
            ):
                is_hidden_city = True
        if not is_hidden_city:
            def _scan_nested_hc(node: Any, depth: int = 0) -> bool:
                if depth > 4:
                    return False
                if isinstance(node, dict):
                    if any(bool(node.get(k)) for k in (*_hc_flag_keys, "isHidden", "is_hidden")):
                        return True
                    if node.get("hiddenDestination") or node.get("hidden_destination"):
                        return True
                    return any(
                        _scan_nested_hc(v, depth + 1)
                        for k, v in node.items()
                        if k in ("legs", "sector", "sectorSegments", "segments", "segment", "outbound", "inbound", "travelHack", "hacks")
                    )
                if isinstance(node, list):
                    return any(_scan_nested_hc(x, depth + 1) for x in node)
                return False

            is_hidden_city = _scan_nested_hc(item)
        # Extract real included baggage from Kiwi MCP payload (`{personalItem, cabinBag, checkedBag}`)
        bag_obj = item.get("baggage") if isinstance(item.get("baggage"), dict) else {}
        checked_cnt = int(bag_obj.get("checkedBag") or 0) if isinstance(bag_obj.get("checkedBag"), (int, float)) and not isinstance(bag_obj.get("checkedBag"), bool) else 0
        cabin_cnt = int(bag_obj.get("cabinBag") or 0) if isinstance(bag_obj.get("cabinBag"), (int, float)) and not isinstance(bag_obj.get("cabinBag"), bool) else 0
        if is_hidden_city:
            bag_summary = "⚠甩尾弃程票(Hidden-City·严禁托运行李/仅限随身个人小包)"
        elif checked_cnt >= 1:
            bag_summary = f"全程含{checked_cnt}件免费托运（待L3核实重量）"
        elif cabin_cnt >= 1:
            bag_summary = "含手提行李，无免费托运（托运另购）"
        else:
            bag_summary = "仅随身小包（待L3核实托运加价）"
        first_seg_kw = fm_legs[0]["segments"][0]
        last_seg_kw = fm_legs[0]["segments"][-1]
        dep_ymd_kw = re.sub(r"[^0-9]", "", str(first_seg_kw.get("dep_local") or "")[:10])
        fno_slug_kw = re.sub(r"[^a-z0-9]", "", str(first_seg_kw.get("operating_flight_no") or first_seg_kw.get("flight_no") or "").lower())
        kw_id_parts = ["kiwi"]
        if len(dep_ymd_kw) == 8:
            kw_id_parts.append(dep_ymd_kw)
        kw_id_parts.extend([first_seg_kw["dep_iata"].lower(), last_seg_kw["arr_iata"].lower()])
        if fno_slug_kw:
            kw_id_parts.append(fno_slug_kw)
        kw_id_parts.append(f"{idx+1:02d}")
        tk_kw: dict[str, Any] = {
            "seller": seller_lbl,
            "seller_type": "OTA",
            "verification_tier": "DISCOVERED",
            "currency": curr,
            "price_orig": str(round(float(price), 2)),
            "baggage_summary": bag_summary,
            "booking_url": booking_url,
            "segment_indices": list(range(total_segs)),
        }
        if is_hidden_city:
            tk_kw["hidden_city"] = True
            tk_kw["checked_bag_included"] = False
            tk_kw["checked_baggage_included"] = False
            tk_kw["note"] = "⚠甩尾弃程票(Hidden-City): 票面终点非实际下机站，严禁办理托运行李且慎带大号登机箱防登机口强制托运"
        it_kw: dict[str, Any] = {
            "itinerary_id": "-".join(kw_id_parts),
            "provider": "Kiwi",
            "purchase_structure": "DIY2" if virtual_interline else "SINGLE",
            "legs": fm_legs,
            "tickets": [tk_kw],
        }
        if is_hidden_city:
            it_kw["hidden_city"] = True
        itineraries.append(it_kw)
        if is_roundtrip and len(fm_legs) >= 2:
            paired_rt_count += 1
    return itineraries


_KIWI_TRANSIENT_HTTP_CODES = frozenset({504})
_KIWI_TRANSIENT_RETRY_MIN_SLEEP = 15.0
_KIWI_TRANSIENT_RETRY_MAX_SLEEP = 30.0
_KIWI_TRANSIENT_RETRY_SLEEP = 15.0


def _transient_backoff_seconds() -> float:
    import random

    return random.uniform(_KIWI_TRANSIENT_RETRY_MIN_SLEEP, _KIWI_TRANSIENT_RETRY_MAX_SLEEP)
_KIWI_TRANSIENT_ERRNOS = frozenset({32, 53, 54, 60, 103, 104, 110, 10053, 10054, 10060})
_KIWI_NEVER_RETRY_TEXT_MARKERS = (
    "forbidden",
    "too many requests",
    "unauthorized",
    "access denied",
    "captcha",
    "turnstile",
    "cloudflare",
    "akamai",
    "perimeterx",
)
_KIWI_NEVER_RETRY_CODE_RE = re.compile(r"\b(?:401|403|429)\b")
_KIWI_SSL_LINE_RE = re.compile(r"_ssl\.c:\d+")
_KIWI_TRANSIENT_STR_MARKERS = (
    "eof",
    "unexpected_eof",
    "connection reset",
    "connection aborted",
    "broken pipe",
    "timed out",
    "timeout",
    "remote end closed",
    "temporarily unavailable",
    "10054",
    "10053",
    "10060",
)


def _has_kiwi_never_retry_signal(text: str, *, check_codes: bool = True) -> bool:
    t_l = text.lower()
    if any(tok in t_l for tok in _KIWI_NEVER_RETRY_TEXT_MARKERS):
        return True
    if check_codes:
        cleaned = _KIWI_SSL_LINE_RE.sub("", t_l)
        if _KIWI_NEVER_RETRY_CODE_RE.search(cleaned):
            return True
    return False


def _is_kiwi_transient_transport_error(exc: BaseException, *, _depth: int = 0) -> bool:
    """Return True ONLY for pure transport-layer transient network/TLS drops eligible for 1 backoff retry.

    STRICT COMPLIANCE: NEVER returns True for HTTP 403/429, HTTPError, SSL cert errors, or any CAPTCHA/WAF/Turnstile block.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if _is_cert_verify_error(exc):
        return False
    if isinstance(exc, urllib.error.URLError):
        if _depth > 4:
            return False
        reason = getattr(exc, "reason", None)
        if isinstance(reason, BaseException):
            return _is_kiwi_transient_transport_error(reason, _depth=_depth + 1)
        if isinstance(reason, str):
            if _has_kiwi_never_retry_signal(reason, check_codes=True):
                return False
            r_l = reason.lower()
            return any(tok in r_l for tok in _KIWI_TRANSIENT_STR_MARKERS)
        return False
    import http.client
    import socket

    msg_s = str(exc)
    if _has_kiwi_never_retry_signal(msg_s, check_codes=not isinstance(exc, http.client.IncompleteRead)):
        return False
    if isinstance(
        exc,
        (
            ssl.SSLEOFError,
            ssl.SSLZeroReturnError,
            ConnectionResetError,
            ConnectionAbortedError,
            BrokenPipeError,
            TimeoutError,
            socket.timeout,
            http.client.RemoteDisconnected,
            http.client.IncompleteRead,
        ),
    ):
        return True
    if isinstance(exc, ssl.SSLError):
        err_no = getattr(exc, "errno", None)
        win_err = getattr(exc, "winerror", None)
        if err_no in _KIWI_TRANSIENT_ERRNOS or win_err in _KIWI_TRANSIENT_ERRNOS:
            return True
        msg_l = msg_s.lower()
        return any(
            tok in msg_l
            for tok in ("eof", "unexpected_eof", "timed out", "connection reset", "10054", "10053", "10060")
        )
    if isinstance(exc, OSError):
        err_no = getattr(exc, "errno", None)
        win_err = getattr(exc, "winerror", None)
        if err_no in _KIWI_TRANSIENT_ERRNOS or win_err in _KIWI_TRANSIENT_ERRNOS:
            return True
    return False


def _kiwi_http_post_with_retry(
    *,
    headers: dict[str, str],
    data: bytes,
    timeout: float,
    want_response_headers: bool = False,
    abort_event: threading.Event | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    """POST to KIWI_MCP_URL with at most 1 backoff retry (15-30s) ONLY on pure transport timeouts/resets or HTTP 504 Gateway Timeout."""
    return _http_request_with_r2_retry(
        KIWI_MCP_URL,
        method="POST",
        headers=headers,
        data=data,
        timeout=timeout,
        want_response_headers=want_response_headers,
        abort_event=abort_event,
        label="Kiwi MCP",
    )


def _init_kiwi_session(timeout: float = 12.0, *, abort_event: threading.Event | None = None) -> tuple[int, str]:
    """Initialize one Kiwi MCP session and return (http_status, session_id) for reuse across a sweep."""
    init_payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "flight-monitor", "version": "1.1.0"},
            },
        }
    ).encode("utf-8")
    st_i, body_i, hdrs_i = _kiwi_http_post_with_retry(
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        data=init_payload,
        timeout=timeout,
        want_response_headers=True,
        abort_event=abort_event,
    )
    if _body_has_captcha_challenge(body_i):
        return 403, "__CAPTCHA__"
    return st_i, str(hdrs_i.get("mcp-session-id") or "").strip()


def search_kiwi_direct(
    origin: str,
    destination: str,
    departure_date: str,
    *,
    return_date: str | None = None,
    departure_date_to: str | None = None,
    return_date_to: str | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    children: int = 0,
    infants: int = 0,
    currency: str = "CNY",
    departure_flex_days: int = 0,
    return_flex_days: int = 0,
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    checked_bags: int = 0,
    allow_self_transfer: bool = True,
    allow_overnight_stopovers: bool = True,
    allow_diff_airport_connection: bool = True,
    timeout: float = 20.0,
    max_results: int = 25,
    session_id: str | None = None,
    skip_init: bool = False,
    abort_event: threading.Event | None = None,
    allowed_dep_dates: set[str] | None = None,
    allowed_ret_dates: set[str] | None = None,
) -> dict[str, Any]:
    """Query Kiwi.com's official zero-API-key Streamable HTTP MCP endpoint (`https://mcp.kiwi.com`).

    Uses the verified live Kiwi MCP parameter names (`departureDateFlexDays`, `returnDateFlexDays`,
    `currency`, top-level `adults`, `adults_hold_bags`, `max_sector_stopovers`, `select_airlines`).
    Supports both stateful (`session_id`) and stateless (`skip_init=True`) MCP reuse with single
    400/404 fallback re-initialization and single transport-layer transient retry (never 403/429).
    """
    t0 = time.perf_counter()
    orig = _norm_kiwi_loc(origin)
    dest = _norm_kiwi_loc(destination)
    curr = currency.strip().upper() or "CNY"
    n_adults = max(1, int(adults))
    n_children = max(0, int(children or 0))
    n_infants = max(0, int(infants or 0))
    n_bags = max(0, min(2, int(checked_bags or 0)))
    manual_url = f"https://www.kiwi.com/en/search/results/{urllib.parse.quote(orig)}/{urllib.parse.quote(dest)}/{departure_date}"
    if return_date:
        manual_url += f"/{return_date}"
    try:
        sid = str(session_id or "").strip()
        used_pre_sid = bool(sid)
        if not sid and not skip_init:
            st_i, sid = _init_kiwi_session(timeout=min(timeout, 12.0), abort_event=abort_event)
            if sid == "__CAPTCHA__":
                return {
                    "provider": "Kiwi",
                    "status": "BLOCKED_BY_CAPTCHA",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP init challenge (HTTP {st_i})",
                }
            if st_i == 403:
                return {
                    "provider": "Kiwi",
                    "status": "BLOCKED_BY_ACCESS_DENIED",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP init HTTP {st_i}",
                }
            if st_i == 429:
                return {
                    "provider": "Kiwi",
                    "status": "RATE_LIMITED",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP init HTTP {st_i}",
                }
            if st_i in (502, 503):
                return {
                    "provider": "Kiwi",
                    "status": "UPSTREAM_CHALLENGE",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP init HTTP {st_i}",
                }
            if st_i == 504:
                return {
                    "provider": "Kiwi",
                    "status": "TIMEOUT_RETRY_EXHAUSTED",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": "Kiwi MCP init HTTP 504 persisted after 1 backoff retry",
                }

        args: dict[str, Any] = {
            "flyFrom": orig,
            "flyTo": dest,
            "departureDate": _fmt_kiwi_date(departure_date),
            "adults": n_adults,
            "sort": "price",
            "currency": curr,
            "locale": "en",
            "adults_hold_bags": [n_bags] * n_adults,
            "allow_self_transfer": bool(allow_self_transfer),
            "allow_overnight_stopovers": bool(allow_overnight_stopovers),
            "allow_diff_airport_connection": bool(allow_diff_airport_connection),
        }
        if n_children > 0:
            args["children"] = n_children
        if n_infants > 0:
            args["infants"] = n_infants
        k_cab = _CABIN_TO_KIWI.get(str(cabin or "ECONOMY").strip().upper())
        if k_cab:
            args["cabinClass"] = k_cab
        if departure_date_to:
            args["departureDateTo"] = _fmt_kiwi_date(departure_date_to)
        else:
            dflex = max(0, min(3, int(departure_flex_days or 0)))
            if dflex > 0:
                args["departureDateFlexDays"] = dflex
        if return_date:
            args["returnDate"] = _fmt_kiwi_date(return_date)
            if return_date_to:
                args["returnDateTo"] = _fmt_kiwi_date(return_date_to)
            else:
                rflex = max(0, min(3, int(return_flex_days or 0)))
                if rflex > 0:
                    args["returnDateFlexDays"] = rflex
        if max_stops is not None and int(max_stops) >= 0:
            args["max_sector_stopovers"] = int(max_stops)
        clean_airlines = sorted({a.strip().upper() for a in (airlines or []) if str(a).strip()})
        if clean_airlines:
            args["select_airlines"] = ",".join(clean_airlines)

        call_headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if sid:
            call_headers["Mcp-Session-Id"] = sid
        call_payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "search-flight", "arguments": args},
            }
        ).encode("utf-8")
        st_c, body_c, _ = _kiwi_http_post_with_retry(
            headers=call_headers,
            data=call_payload,
            timeout=timeout,
            abort_event=abort_event,
        )
        cap_kiwi = _body_has_captcha_challenge(body_c)
        if cap_kiwi:
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP challenge ({cap_kiwi}, HTTP {st_c})",
            }
        if st_c in (400, 404) and (skip_init or used_pre_sid):
            st_fb, sid_fb = _init_kiwi_session(timeout=min(timeout, 12.0), abort_event=abort_event)
            sid_fb = str(sid_fb or "").strip()
            if sid_fb == "__CAPTCHA__":
                return {
                    "provider": "Kiwi",
                    "status": "BLOCKED_BY_CAPTCHA",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP fallback init challenge (HTTP {st_fb})",
                }
            if st_fb in (403, 429, 504):
                st_fb_lbl = "BLOCKED_BY_ACCESS_DENIED" if st_fb == 403 else ("RATE_LIMITED" if st_fb == 429 else "TIMEOUT_RETRY_EXHAUSTED")
                return {
                    "provider": "Kiwi",
                    "status": st_fb_lbl,
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP fallback init HTTP {st_fb}",
                }
            if st_fb == 200 and sid_fb and sid_fb != sid:
                sid = sid_fb
                call_headers["Mcp-Session-Id"] = sid
                st_c, body_c, _ = _kiwi_http_post_with_retry(
                    headers=call_headers,
                    data=call_payload,
                    timeout=timeout,
                    abort_event=abort_event,
                )
            elif used_pre_sid and st_c == 404 and st_fb == 200 and not sid_fb:
                sid = ""
                call_headers.pop("Mcp-Session-Id", None)
                st_c, body_c, _ = _kiwi_http_post_with_retry(
                    headers=call_headers,
                    data=call_payload,
                    timeout=timeout,
                    abort_event=abort_event,
                )
        cap_kiwi2 = _body_has_captcha_challenge(body_c)
        if cap_kiwi2:
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP challenge ({cap_kiwi2}, HTTP {st_c})",
            }
        if st_c == 403:
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_ACCESS_DENIED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_c}",
            }
        if st_c == 429:
            return {
                "provider": "Kiwi",
                "status": "RATE_LIMITED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_c}",
            }
        if st_c == 504:
            return {
                "provider": "Kiwi",
                "status": "TIMEOUT_RETRY_EXHAUSTED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": "Kiwi MCP HTTP 504 Gateway Timeout persisted after 1 backoff retry",
            }
        if st_c != 200:
            out_err: dict[str, Any] = {
                "provider": "Kiwi",
                "status": "FAILED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_c}",
            }
            if st_c in (400, 404, 410, 422):
                out_err["upstream_drift_signal"] = _make_drift_signal(
                    "Kiwi",
                    "SCHEMA_OR_ENDPOINT_CHANGE",
                    f"HTTP {st_c}",
                    message_zh=f"Kiwi MCP 返回 HTTP {st_c}，疑似接口路径或参数规范发生变动",
                    message_en=f"Kiwi MCP returned HTTP {st_c}, indicating a possible endpoint or parameter schema change",
                )
            return out_err
        parsed = _extract_kiwi_rpc_payload(body_c)
        its_raw = parse_kiwi_response(
            parsed,
            default_currency=curr,
            max_stops=max_stops,
            airlines=airlines,
            max_results=max_results,
            is_roundtrip=bool(return_date),
        )
        _RADAR_REG_SET = {"EUROPE", "ASIA", "NORTH AMERICA", "SOUTH AMERICA", "OCEANIA", "AFRICA"}
        _k_orig_p = [orig] if (orig and orig.upper() not in _RADAR_REG_SET) else None
        _k_dest_p = [dest] if (dest and dest.upper() not in _RADAR_REG_SET) else None
        _k_dep_ds = _date_window_set_rt(departure_date, departure_date_to, int(departure_flex_days or 0))
        if allowed_dep_dates:
            _k_dep_ds = (_k_dep_ds & set(allowed_dep_dates)) if _k_dep_ds else set(allowed_dep_dates)
        _k_ret_ds = _date_window_set_rt(return_date, return_date_to, int(return_flex_days or 0)) if return_date else None
        if return_date and allowed_ret_dates:
            _k_ret_ds = (_k_ret_ds & set(allowed_ret_dates)) if _k_ret_ds else set(allowed_ret_dates)
        its, unpaired_k = _split_roundtrip_complete_and_leads(
            its_raw,
            is_roundtrip=bool(return_date),
            orig_pool=_k_orig_p,
            dest_pool=_k_dest_p,
            allowed_dep_dates=_k_dep_ds,
            allowed_ret_dates=_k_ret_ds,
        )
        its = its[:max_results]
        out_ok: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "PRICED" if its else ("PARTIAL_OUTBOUND_ONLY" if unpaired_k else "NO_FARE"),
            "method": "KIWI_OFFICIAL_MCP",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": its,
            "manual_url": manual_url,
        }
        if unpaired_k:
            out_ok["outbound_leads"] = unpaired_k
            if not its:
                out_ok["error"] = "Kiwi returned outbound-only legs on a round-trip request; preserved in outbound_leads."
        if isinstance(parsed, dict) and parsed and "itineraries" not in parsed:
            keys_s = ",".join(sorted(str(k) for k in parsed.keys())[:6])
            out_ok["upstream_drift_signal"] = _make_drift_signal(
                "Kiwi",
                "RESPONSE_SCHEMA_CHANGED",
                f"missing itineraries (keys={keys_s})",
                message_zh=f"Kiwi MCP 返回结构中缺少 itineraries 字段（实际键：{keys_s}），疑似返回格式变更",
                message_en=f"Kiwi MCP payload missing 'itineraries' key (observed keys: {keys_s}), indicating a response schema change",
            )
        return out_ok
    except _AbortedByBreakerError as ab_k:
        return {
            "provider": "Kiwi",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "manual_url": manual_url,
            "error": str(ab_k),
        }
    except ProviderChallengeError as pe_k:
        return {
            "provider": "Kiwi",
            "status": pe_k.status,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "manual_url": manual_url,
            "error": str(pe_k),
        }
    except urllib.error.HTTPError as he:
        st_he = int(getattr(he, "code", 0) or 0)
        if st_he in (403, 429):
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_ACCESS_DENIED" if st_he == 403 else "RATE_LIMITED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_he}",
            }
        out_he: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "TIMEOUT_RETRY_EXHAUSTED" if st_he == 504 else "FAILED",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "manual_url": manual_url,
            "error": f"Kiwi MCP HTTP {st_he}" if st_he else str(he),
        }
        if st_he in (400, 404, 410, 422):
            out_he["upstream_drift_signal"] = _make_drift_signal(
                "Kiwi",
                "SCHEMA_OR_ENDPOINT_CHANGE",
                f"HTTP {st_he}",
                message_zh=f"Kiwi MCP 返回 HTTP {st_he}，疑似接口路径或参数规范发生变动",
                message_en=f"Kiwi MCP returned HTTP {st_he}, indicating a possible endpoint or parameter schema change",
            )
        return out_he
    except Exception as exc:
        err_s = str(exc)
        is_tr_ex = _is_kiwi_transient_transport_error(exc)
        out_exc: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "TIMEOUT_RETRY_EXHAUSTED" if is_tr_ex else "FAILED",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "manual_url": manual_url,
            "error": err_s,
        }
        if any(tok in err_s for tok in ("Kiwi MCP RPC error", "Kiwi MCP tool error", "Unrecognized Kiwi MCP framing", "no JSON search payload")):
            out_exc["upstream_drift_signal"] = _make_drift_signal(
                "Kiwi",
                "SCHEMA_OR_PARAM_ERROR",
                err_s[:160],
                message_zh=f"Kiwi MCP 调用触发结构/参数报错（{err_s[:120]}），疑似接口参数或协议变更",
                message_en=f"Kiwi MCP returned a schema/protocol error ({err_s[:120]}), indicating a possible interface change",
            )
        return out_exc


# ---------------------------------------------------------------------------
# 3. Ryanair Direct (`services-api.ryanair.com/farfnd/v4/...`, zero API key)
# ---------------------------------------------------------------------------

def parse_ryanair_fares(
    resp_obj: dict[str, Any],
    *,
    is_roundtrip: bool = False,
    adults: int = 1,
    max_results: int = 25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Ryanair farfnd/v4 JSON into Flight Monitor itineraries and calendar points."""
    fares = resp_obj.get("fares") or []
    itineraries: list[dict[str, Any]] = []
    calendar_pts: list[dict[str, Any]] = []
    n_adults = max(1, int(adults))

    for idx, fare in enumerate(fares):
        if not isinstance(fare, dict):
            continue
        out = fare.get("outbound")
        if not isinstance(out, dict):
            continue
        dep_i = str((out.get("departureAirport") or {}).get("iataCode") or "").strip().upper()
        arr_i = str((out.get("arrivalAirport") or {}).get("iataCode") or "").strip().upper()
        dep_dt = _norm_iso_local(out.get("departureDate") or "")
        arr_dt = _norm_iso_local(out.get("arrivalDate") or "")
        fno = str(out.get("flightNumber") or f"FR{idx+1}").replace(" ", "").upper()
        out_price_obj = out.get("price") or {}
        summary_price = (fare.get("summary") or {}).get("price") or out_price_obj
        val = summary_price.get("value")
        curr = str(summary_price.get("currencyCode") or "EUR").strip().upper()
        if not dep_i or not arr_i or not dep_dt or not arr_dt or not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
            continue

        fm_legs = [
            {
                "segments": [
                    {
                        "operating_flight_no": fno,
                        "dep_iata": dep_i,
                        "arr_iata": arr_i,
                        "dep_local": dep_dt,
                        "arr_local": arr_dt,
                    }
                ]
            }
        ]
        ret_date_str: str | None = None
        if is_roundtrip and isinstance(fare.get("inbound"), dict):
            inb = fare["inbound"]
            r_dep_i = str((inb.get("departureAirport") or {}).get("iataCode") or "").strip().upper()
            r_arr_i = str((inb.get("arrivalAirport") or {}).get("iataCode") or "").strip().upper()
            r_dep_dt = _norm_iso_local(inb.get("departureDate") or "")
            r_arr_dt = _norm_iso_local(inb.get("arrivalDate") or "")
            r_fno = str(inb.get("flightNumber") or f"FRR{idx+1}").replace(" ", "").upper()
            if r_dep_i and r_arr_i and r_dep_dt and r_arr_dt:
                fm_legs.append(
                    {
                        "segments": [
                            {
                                "operating_flight_no": r_fno,
                                "dep_iata": r_dep_i,
                                "arr_iata": r_arr_i,
                                "dep_local": r_dep_dt,
                                "arr_local": r_arr_dt,
                            }
                        ]
                    }
                )
                ret_date_str = r_dep_dt[:10]
        if is_roundtrip and len(fm_legs) < 2:
            continue

        total_val = round(float(val) * n_adults, 2)
        calendar_pts.append(
            {
                "provider": "Ryanair",
                "date": dep_dt[:10],
                "return_date": ret_date_str,
                "price": total_val,
                "currency": curr,
            }
        )
        if len(itineraries) < max_results:
            book_url = (
                f"https://www.ryanair.com/gb/en/trip/flights/select?adults={n_adults}&dateOut={dep_dt[:10]}"
                f"&originIata={dep_i}&destinationIata={arr_i}"
                + (f"&dateIn={ret_date_str}&isReturn=true" if ret_date_str else "&isReturn=false")
            )
            seg_cnt = sum(len(lg["segments"]) for lg in fm_legs)
            tk_obj: dict[str, Any] = {
                "seller": "Ryanair Direct",
                "seller_type": "DIRECT_AIRLINE",
                "verification_tier": "DISCOVERED",
                "currency": curr,
                "price_orig": str(total_val),
                "baggage_summary": "仅1件随身小包（40×20×25cm，托运另购）",
                "booking_url": book_url,
                "segment_indices": list(range(seg_cnt)),
            }
            if n_adults > 1:
                tk_obj["note"] = f"Ryanair farfnd 1-adult base x{n_adults} (verify live L3 checkout)"
            itineraries.append(
                {
                    "itinerary_id": f"fr-{dep_i.lower()}-{arr_i.lower()}-{dep_dt[:10]}-{idx+1:02d}",
                    "provider": "Ryanair",
                    "purchase_structure": "SINGLE",
                    "legs": fm_legs,
                    "tickets": [tk_obj],
                }
            )

    calendar_pts.sort(key=lambda x: (x["date"], x["price"]))
    return itineraries, calendar_pts


def search_ryanair_direct(
    origin: str,
    destination: str,
    from_date: str,
    *,
    to_date: str | None = None,
    return_from_date: str | None = None,
    return_to_date: str | None = None,
    adults: int = 1,
    currency: str = "EUR",
    timeout: float = 15.0,
    max_results: int = 25,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Query Ryanair public farfnd/v4 endpoint directly (zero API key, ~0.7s)."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    n_adults = max(1, int(adults))
    # Ryanair farfnd supports EUR/GBP/USD/PLN etc.; default to EUR for CNY/unsupported currencies
    ry_curr = currency.strip().upper()
    if ry_curr not in ("EUR", "GBP", "USD", "PLN", "SEK", "NOK", "DKK", "CHF", "CZK", "HUF", "RON"):
        ry_curr = "EUR"
    end_d = to_date or from_date
    is_rt = bool(return_from_date)
    params: dict[str, str] = {
        "departureAirportIataCode": orig,
        "arrivalAirportIataCode": dest,
        "outboundDepartureDateFrom": from_date,
        "outboundDepartureDateTo": end_d,
        "currency": ry_curr,
        "limit": str(max(16, max_results)),
    }
    base = RYANAIR_ONEWAY_URL
    if is_rt and return_from_date:
        base = RYANAIR_ROUNDTRIP_URL
        params["inboundDepartureDateFrom"] = return_from_date
        params["inboundDepartureDateTo"] = return_to_date or return_from_date

    url = f"{base}?{urllib.parse.urlencode(params)}"
    manual_url = f"https://www.ryanair.com/gb/en/trip/flights/select?adults={n_adults}&dateOut={from_date}&originIata={orig}&destinationIata={dest}"
    try:
        st, body, _ = _http_request_with_r2_retry(
            url,
            headers={"Accept": "application/json"},
            timeout=timeout,
            abort_event=abort_event,
            label="Ryanair",
            manual_url=manual_url,
        )
        cap_ry = _body_has_captcha_challenge(body)
        if cap_ry:
            return {
                "provider": "Ryanair",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Ryanair challenge ({cap_ry}, HTTP {st})",
            }
        if st in (403, 429, 504):
            ry_st = "BLOCKED_BY_ACCESS_DENIED" if st == 403 else ("RATE_LIMITED" if st == 429 else "TIMEOUT_RETRY_EXHAUSTED")
            return {
                "provider": "Ryanair",
                "status": ry_st,
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Ryanair HTTP {st}",
            }
        if st != 200:
            ry_err: dict[str, Any] = {
                "provider": "Ryanair",
                "status": "NO_FARE" if st == 400 else "FAILED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Ryanair HTTP {st}",
            }
            if st in (404, 410, 422):
                ry_err["upstream_drift_signal"] = _make_drift_signal(
                    "Ryanair",
                    "ENDPOINT_CHANGED",
                    f"HTTP {st}",
                    message_zh=f"Ryanair farfnd/v4 返回 HTTP {st}，疑似接口路径或参数变更",
                    message_en=f"Ryanair farfnd/v4 returned HTTP {st}, indicating a possible endpoint or parameter change",
                )
            return ry_err
        obj = json.loads(body.decode("utf-8"))
        its, cal = parse_ryanair_fares(obj, is_roundtrip=is_rt, adults=n_adults, max_results=max_results)
        ry_ok: dict[str, Any] = {
            "provider": "Ryanair",
            "status": "PRICED" if (its or cal) else "NO_FARE",
            "method": "RYANAIR_FARFND_V4",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": its,
            "calendar": cal,
            "manual_url": manual_url,
        }
        if isinstance(obj, dict) and obj and "fares" not in obj:
            keys_s = ",".join(sorted(str(k) for k in obj.keys())[:6])
            ry_ok["upstream_drift_signal"] = _make_drift_signal(
                "Ryanair",
                "RESPONSE_SCHEMA_CHANGED",
                f"missing fares (keys={keys_s})",
                message_zh=f"Ryanair 返回结构缺少 fares 字段（实际键：{keys_s}），疑似返回格式变更",
                message_en=f"Ryanair payload missing 'fares' key (observed keys: {keys_s}), indicating a response schema change",
            )
        return ry_ok
    except _AbortedByBreakerError as ab_ry:
        return {
            "provider": "Ryanair",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(ab_ry),
        }
    except ProviderChallengeError as pe_ry:
        return {
            "provider": "Ryanair",
            "status": pe_ry.status,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(pe_ry),
        }
    except Exception as exc:
        return {
            "provider": "Ryanair",
            "status": "FAILED",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# 4. Wizz Air Direct (`be.wizzair.com/{version}/Api/search/timetable`, self-healing)
# ---------------------------------------------------------------------------

def _wizz_version() -> str:
    global _WIZZ_ACTIVE_VERSION
    env_v = os.environ.get("WIZZAIR_API_VERSION", "").strip()
    if env_v:
        return env_v
    return _WIZZ_ACTIVE_VERSION or WIZZAIR_DEFAULT_VERSION


_WIZZ_HEAL_LOCK = threading.Lock()


def _heal_wizz_version(current: str, *, timeout: float = 6.0, abort_event: threading.Event | None = None) -> str | None:
    """Self-heal Wizz Air API version rotation via Api/asset/culture within a strict total time budget (thread-safe).
    Aborts immediately on CAPTCHA / HTTP 403 / HTTP 429 / exhausted timeout instead of hammering additional versions."""
    global _WIZZ_ACTIVE_VERSION
    if os.environ.get("WIZZAIR_API_VERSION") or os.environ.get("WIZZAIR_NO_AUTOHEAL") == "1":
        return None
    with _WIZZ_HEAL_LOCK:
        if _WIZZ_ACTIVE_VERSION and _WIZZ_ACTIVE_VERSION != current:
            return _WIZZ_ACTIVE_VERSION
        m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", current)
        cands: list[str] = []
        if m:
            maj, minor = int(m.group(1)), int(m.group(2))
            for dm in range(1, 6):
                cands.append(f"{maj}.{minor + dm}.0")
            cands.append(f"{maj + 1}.0.0")
        deadline = time.monotonic() + min(max(2.0, timeout), 8.0)
        for cand in cands:
            if abort_event is not None and abort_event.is_set():
                return "__ABORTED__"
            rem = deadline - time.monotonic()
            if rem <= 0.5:
                break
            try:
                st, body_h, _ = _http_request_with_r2_retry(
                    f"{WIZZAIR_HOST}/{cand}/Api/asset/culture",
                    method="GET",
                    headers={"Accept": "application/json"},
                    timeout=min(2.5, rem),
                    abort_event=abort_event,
                    label="Wizz Air version probe",
                )
                if _body_has_captcha_challenge(body_h):
                    return "__CAPTCHA__"
                if st == 403:
                    return "__ACCESS_DENIED__"
                if st == 429:
                    return "__RATE_LIMITED__"
                if st == 504:
                    return "__TIMEOUT_EXHAUSTED__"
                if st in (200, 405):
                    _WIZZ_ACTIVE_VERSION = cand
                    return cand
                if st != 404:
                    return None
            except _AbortedByBreakerError:
                return "__ABORTED__"
            except ProviderChallengeError as pe_h:
                if pe_h.status == "TIMEOUT_RETRY_EXHAUSTED":
                    return "__TIMEOUT_EXHAUSTED__"
                return None
            except Exception:
                return None
        return None


def parse_wizzair_timetable(
    resp_obj: dict[str, Any],
    *,
    target_date: str | None = None,
    target_return_date: str | None = None,
    allowed_dates: set[str] | None = None,
    allowed_return_dates: set[str] | None = None,
    return_trip_days: int | None = None,
    adults: int = 1,
    max_results: int = 25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Wizz Air timetable JSON into Flight Monitor itineraries (one-way or round-trip) and calendar points."""
    out_flights = resp_obj.get("outboundFlights") or []
    ret_flights = resp_obj.get("returnFlights") or []
    itineraries: list[dict[str, Any]] = []
    calendar_pts: list[dict[str, Any]] = []
    n_adults = max(1, int(adults))

    def _parse_wizz_leg(row: dict[str, Any], idx: int, prefix: str = "W6") -> dict[str, Any] | None:
        dep_i = str(row.get("departureStation") or "").strip().upper()
        arr_i = str(row.get("arrivalStation") or "").strip().upper()
        price_obj = row.get("price") or row.get("originalPrice") or {}
        amt = price_obj.get("amount")
        curr = str(price_obj.get("currencyCode") or "EUR").strip().upper()
        dep_dates = row.get("departureDates") or []
        raw_dt = str(dep_dates[0] if dep_dates else row.get("departureDate") or "").strip()
        dep_local = _norm_iso_local(raw_dt)
        if not dep_i or not arr_i or not dep_local or not isinstance(amt, (int, float)) or isinstance(amt, bool) or amt <= 0:
            return None
        arr_raw = str(row.get("arrivalDate") or "").strip()
        if arr_raw:
            arr_local = _norm_iso_local(arr_raw)
        else:
            try:
                dt_d = datetime.fromisoformat(dep_local)
                arr_local = (dt_d + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
            except ValueError:
                arr_local = dep_local
        fno = str(row.get("flightNumber") or f"{prefix}{idx+100}").replace(" ", "").upper()
        return {
            "dep_iata": dep_i,
            "arr_iata": arr_i,
            "dep_local": dep_local,
            "arr_local": arr_local,
            "day": dep_local[:10],
            "amount": float(amt),
            "currency": curr,
            "flight_no": fno,
        }

    all_out: list[dict[str, Any]] = []
    parsed_out: list[dict[str, Any]] = []
    for idx, row in enumerate(out_flights):
        if not isinstance(row, dict):
            continue
        p = _parse_wizz_leg(row, idx)
        if not p:
            continue
        all_out.append(p)
        if not return_trip_days and not target_return_date and allowed_return_dates is None:
            calendar_pts.append(
                {
                    "provider": "WizzAir",
                    "date": p["day"],
                    "return_date": None,
                    "price": round(p["amount"], 2),
                    "currency": p["currency"],
                }
            )
        if allowed_dates is not None:
            if p["day"] in allowed_dates:
                parsed_out.append(p)
        elif not target_date or p["day"] == target_date:
            parsed_out.append(p)
    parsed_out.sort(key=lambda x: (x["amount"], x["dep_local"]))

    # Round-trip calendar mode: pair (d, d + return_trip_days) strictly in matching currency (never mix 1-way!)
    if return_trip_days and int(return_trip_days) > 0:
        ret_by_day: dict[tuple[str, str], float] = {}
        for idx, row in enumerate(ret_flights):
            if not isinstance(row, dict):
                continue
            rp = _parse_wizz_leg(row, idx)
            if rp:
                key = (rp["day"], rp["currency"])
                if key not in ret_by_day or rp["amount"] < ret_by_day[key]:
                    ret_by_day[key] = rp["amount"]
        for o in all_out:
            try:
                ret_day = (date.fromisoformat(o["day"]) + timedelta(days=int(return_trip_days))).isoformat()
            except ValueError:
                continue
            r_amt = ret_by_day.get((ret_day, o["currency"]))
            if r_amt is not None:
                calendar_pts.append(
                    {
                        "provider": "WizzAir",
                        "date": o["day"],
                        "return_date": ret_day,
                        "price": round(o["amount"] + r_amt, 2),
                        "currency": o["currency"],
                    }
                )

    if target_return_date or allowed_return_dates is not None:
        parsed_ret: list[dict[str, Any]] = []
        for idx, row in enumerate(ret_flights):
            if not isinstance(row, dict):
                continue
            p = _parse_wizz_leg(row, idx)
            if not p:
                continue
            if allowed_return_dates is not None:
                if p["day"] in allowed_return_dates:
                    parsed_ret.append(p)
            elif p["day"] == target_return_date:
                parsed_ret.append(p)
        parsed_ret.sort(key=lambda x: (x["amount"], x["dep_local"]))
        # Only pair genuine round-trip itineraries (same currency) so 1-way fares never mix into round-trip results
        pair_idx = 0
        for o in parsed_out:
            for r in parsed_ret:
                if len(itineraries) >= max_results:
                    break
                if o["currency"] != r["currency"]:
                    continue
                pair_idx += 1
                total_amt = round(o["amount"] + r["amount"], 2)
                if not return_trip_days:
                    calendar_pts.append(
                        {
                            "provider": "WizzAir",
                            "date": o["day"],
                            "return_date": r["day"],
                            "price": total_amt,
                            "currency": o["currency"],
                        }
                    )
                book_url = (
                    f"https://wizzair.com/en-gb/booking/select-flight/"
                    f"{o['dep_iata']}/{o['arr_iata']}/{o['day']}/{r['day']}/{n_adults}/0/0/null"
                )
                itineraries.append(
                    {
                        "itinerary_id": f"w6-rt-{o['dep_iata'].lower()}-{o['arr_iata'].lower()}-{o['day']}-{r['day']}-{pair_idx:02d}",
                        "provider": "WizzAir",
                        "purchase_structure": "SINGLE",
                        "legs": [
                            {
                                "segments": [
                                    {
                                        "operating_flight_no": o["flight_no"],
                                        "dep_iata": o["dep_iata"],
                                        "arr_iata": o["arr_iata"],
                                        "dep_local": o["dep_local"],
                                        "arr_local": o["arr_local"],
                                    }
                                ]
                            },
                            {
                                "segments": [
                                    {
                                        "operating_flight_no": r["flight_no"],
                                        "dep_iata": r["dep_iata"],
                                        "arr_iata": r["arr_iata"],
                                        "dep_local": r["dep_local"],
                                        "arr_local": r["arr_local"],
                                    }
                                ]
                            },
                        ],
                        "tickets": [
                            {
                                "seller": "Wizz Air Direct",
                                "seller_type": "DIRECT_AIRLINE",
                                "verification_tier": "DISCOVERED",
                                "currency": o["currency"],
                                "price_orig": str(total_amt),
                                "baggage_summary": "仅1件随身小包（40×30×20cm，托运另购）",
                                "booking_url": book_url,
                                "segment_indices": [0, 1],
                            }
                        ],
                    }
                )
    else:
        for idx, o in enumerate(parsed_out):
            if len(itineraries) >= max_results:
                break
            book_url = f"https://wizzair.com/en-gb/booking/select-flight/{o['dep_iata']}/{o['arr_iata']}/{o['day']}/null/{n_adults}/0/0/null"
            itineraries.append(
                {
                    "itinerary_id": f"w6-{o['dep_iata'].lower()}-{o['arr_iata'].lower()}-{o['day']}-{idx+1:02d}",
                    "provider": "WizzAir",
                    "purchase_structure": "SINGLE",
                    "legs": [
                        {
                            "segments": [
                                {
                                    "operating_flight_no": o["flight_no"],
                                    "dep_iata": o["dep_iata"],
                                    "arr_iata": o["arr_iata"],
                                    "dep_local": o["dep_local"],
                                    "arr_local": o["arr_local"],
                                }
                            ]
                        }
                    ],
                    "tickets": [
                        {
                            "seller": "Wizz Air Direct",
                            "seller_type": "DIRECT_AIRLINE",
                            "verification_tier": "DISCOVERED",
                            "currency": o["currency"],
                            "price_orig": str(round(o["amount"], 2)),
                            "baggage_summary": "仅1件随身小包（40×30×20cm，托运另购）",
                            "booking_url": book_url,
                            "segment_indices": [0],
                        }
                    ],
                }
            )

    calendar_pts.sort(key=lambda x: (x["date"], x["price"]))
    return itineraries, calendar_pts


def search_wizzair_direct(
    origin: str,
    destination: str,
    from_date: str,
    *,
    to_date: str | None = None,
    target_date: str | None = None,
    return_from_date: str | None = None,
    return_to_date: str | None = None,
    target_return_date: str | None = None,
    allowed_dates: set[str] | None = None,
    allowed_return_dates: set[str] | None = None,
    return_trip_days: int | None = None,
    adults: int = 1,
    timeout: float = 15.0,
    max_results: int = 25,
    abort_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Query Wizz Air public timetable endpoint (zero API key, ~0.75s, auto-heals version rotations)."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    d_from = date.fromisoformat(from_date[:10])
    d_to = date.fromisoformat((to_date or from_date)[:10])
    if (d_to - d_from).days > 41:
        d_to = d_from + timedelta(days=41)
    flight_list: list[dict[str, str]] = [
        {
            "departureStation": orig,
            "arrivalStation": dest,
            "from": d_from.isoformat(),
            "to": d_to.isoformat(),
        }
    ]
    ret_seg_url = "null"
    if return_from_date:
        r_from = date.fromisoformat(return_from_date[:10])
        r_to = date.fromisoformat((return_to_date or return_from_date)[:10])
        if (r_to - r_from).days > 41:
            r_to = r_from + timedelta(days=41)
        flight_list.append(
            {
                "departureStation": dest,
                "arrivalStation": orig,
                "from": r_from.isoformat(),
                "to": r_to.isoformat(),
            }
        )
        ret_seg_url = r_from.isoformat()
    manual_url = f"https://wizzair.com/en-gb/booking/select-flight/{orig}/{dest}/{from_date[:10]}/{ret_seg_url}/{max(1, int(adults))}/0/0/null"
    body_bytes = json.dumps(
        {
            "flightList": flight_list,
            "priceType": "regular",
            "adultCount": max(1, int(adults)),
            "childCount": 0,
            "infantCount": 0,
        }
    ).encode("utf-8")
    hdrs = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://wizzair.com",
        "Referer": "https://wizzair.com/",
    }

    ver = _wizz_version()
    try:
        st, body, _ = _http_request_with_r2_retry(
            f"{WIZZAIR_HOST}/{ver}/Api/search/timetable",
            method="POST",
            headers=hdrs,
            data=body_bytes,
            timeout=timeout,
            abort_event=abort_event,
            label="Wizz Air",
            manual_url=manual_url,
        )
        cap_wz0 = _body_has_captcha_challenge(body)
        if cap_wz0:
            return {
                "provider": "WizzAir",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Wizz Air challenge ({cap_wz0}, HTTP {st})",
            }
        if st == 404:
            healed = _heal_wizz_version(ver, timeout=min(timeout, 6.0), abort_event=abort_event)
            _sentinel_map = {
                "__CAPTCHA__": ("BLOCKED_BY_CAPTCHA", "Wizz Air version-probe challenge"),
                "__ACCESS_DENIED__": ("BLOCKED_BY_ACCESS_DENIED", "Wizz Air version-probe HTTP 403"),
                "__RATE_LIMITED__": ("RATE_LIMITED", "Wizz Air version-probe HTTP 429"),
                "__TIMEOUT_EXHAUSTED__": ("TIMEOUT_RETRY_EXHAUSTED", "Wizz Air version-probe timeout/504 exhausted"),
                "__ABORTED__": ("BLOCKED_BY_CAPTCHA", "Wizz Air version-probe aborted by circuit-breaker"),
            }
            if healed in _sentinel_map:
                s_code, s_msg = _sentinel_map[healed]
                return {
                    "provider": "WizzAir",
                    "status": s_code,
                    **({"method": "SHARED_CIRCUIT_BREAKER"} if healed == "__ABORTED__" else {}),
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "calendar": [],
                    "manual_url": manual_url,
                    "error": s_msg,
                }
            if healed:
                ver = healed
                st, body, _ = _http_request_with_r2_retry(
                    f"{WIZZAIR_HOST}/{ver}/Api/search/timetable",
                    method="POST",
                    headers=hdrs,
                    data=body_bytes,
                    timeout=timeout,
                    abort_event=abort_event,
                    label="Wizz Air",
                    manual_url=manual_url,
                )
                cap_wz1 = _body_has_captcha_challenge(body)
                if cap_wz1:
                    return {
                        "provider": "WizzAir",
                        "status": "BLOCKED_BY_CAPTCHA",
                        "elapsed_seconds": round(time.perf_counter() - t0, 2),
                        "itineraries": [],
                        "calendar": [],
                        "manual_url": manual_url,
                        "error": f"Wizz Air challenge ({cap_wz1}, HTTP {st})",
                    }
        wizz_drift: dict[str, str] | None = None
        if ver != WIZZAIR_DEFAULT_VERSION:
            wizz_drift = _make_drift_signal(
                "WizzAir",
                "API_VERSION_BUMP",
                f"{WIZZAIR_DEFAULT_VERSION}->{ver}",
                message_zh=f"Wizz Air 接口版本已从 {WIZZAIR_DEFAULT_VERSION} 升级至 {ver}（本次查询已临时自愈适配）",
                message_en=f"Wizz Air API version rotated from {WIZZAIR_DEFAULT_VERSION} to {ver} (auto-healed for this run)",
            )
        if st in (403, 429, 504):
            wz_st = "BLOCKED_BY_ACCESS_DENIED" if st == 403 else ("RATE_LIMITED" if st == 429 else "TIMEOUT_RETRY_EXHAUSTED")
            return {
                "provider": "WizzAir",
                "status": wz_st,
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Wizz Air HTTP {st}",
            }
        if st == 400 or st == 404:
            wz_nf: dict[str, Any] = {
                "provider": "WizzAir",
                "status": "NO_FARE",
                "method": f"WIZZAIR_TIMETABLE_{ver}",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
            }
            if wizz_drift:
                wz_nf["upstream_drift_signal"] = wizz_drift
            elif st == 404:
                wz_nf["upstream_drift_signal"] = _make_drift_signal(
                    "WizzAir",
                    "API_VERSION_NOT_FOUND",
                    f"HTTP 404 at {ver}",
                    message_zh=f"Wizz Air 在版本 {ver} 返回 HTTP 404 且自愈探测未命中，疑似接口版本或路径改版",
                    message_en=f"Wizz Air returned HTTP 404 at version {ver} after auto-heal probe, indicating an API version/endpoint change",
                )
            return wz_nf
        if st != 200:
            return {
                "provider": "WizzAir",
                "status": "FAILED",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Wizz Air HTTP {st}",
            }
        obj = json.loads(body.decode("utf-8"))
        its, cal = parse_wizzair_timetable(
            obj,
            target_date=target_date,
            target_return_date=target_return_date,
            allowed_dates=allowed_dates,
            allowed_return_dates=allowed_return_dates,
            return_trip_days=return_trip_days,
            adults=adults,
            max_results=max_results,
        )
        wz_ok: dict[str, Any] = {
            "provider": "WizzAir",
            "status": "PRICED" if (its or cal) else "NO_FARE",
            "method": f"WIZZAIR_TIMETABLE_{ver}",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": its,
            "calendar": cal,
            "manual_url": manual_url,
        }
        if wizz_drift:
            wz_ok["upstream_drift_signal"] = wizz_drift
        return wz_ok
    except _AbortedByBreakerError as ab_wz:
        return {
            "provider": "WizzAir",
            "status": "BLOCKED_BY_CAPTCHA",
            "method": "SHARED_CIRCUIT_BREAKER",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(ab_wz),
        }
    except ProviderChallengeError as pe_wz:
        return {
            "provider": "WizzAir",
            "status": pe_wz.status,
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(pe_wz),
        }
    except Exception as exc:
        return {
            "provider": "WizzAir",
            "status": "FAILED",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": [],
            "calendar": [],
            "manual_url": manual_url,
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# 5. Concurrent Multi-Provider Orchestrator + Price Calendar Fusion
# ---------------------------------------------------------------------------

def normalize_providers(raw: str | list[str] | None, *, default_fast: bool = False) -> list[str]:
    if not raw:
        return ["kiwi", "ryanair", "wizzair"] if default_fast else ["google", "kiwi", "ryanair", "wizzair"]
    tokens = [t.strip().lower() for t in (raw.split(",") if isinstance(raw, str) else raw) if str(t).strip()]
    out: list[str] = []
    for tok in tokens:
        if tok in ("fast", "keyless", "no_google"):
            for fp in ("kiwi", "ryanair", "wizzair"):
                if fp not in out:
                    out.append(fp)
            continue
        if tok == "all":
            return ["google", "kiwi", "ryanair", "wizzair"]
        mapped = _PROVIDER_ALIASES.get(tok)
        if mapped and mapped not in out:
            out.append(mapped)
    if out:
        return out
    return ["kiwi", "ryanair", "wizzair"] if default_fast else ["google", "kiwi", "ryanair", "wizzair"]


_EU_LCC_EXTRA_TZS = frozenset({
    "Atlantic/Canary", "Atlantic/Madeira", "Atlantic/Azores", "Atlantic/Reykjavik",
    "Africa/Casablanca", "Africa/Algiers", "Africa/Tunis", "Africa/Cairo",
    "Asia/Amman", "Asia/Dubai", "Asia/Qatar", "Asia/Bahrain", "Asia/Kuwait",
    "Asia/Muscat", "Asia/Riyadh", "Asia/Jerusalem", "Asia/Nicosia",
    "Asia/Yerevan", "Asia/Baku", "Asia/Tbilisi", "Asia/Almaty", "Asia/Samarkand",
    "Asia/Tashkent", "Asia/Bishkek", "Asia/Aqtau", "Asia/Istanbul", "Asia/Beirut",
})

# Opt-in nearby intercontinental & domestic HSR origin/destination gateways
# (DEFAULT OFF — enabled only when user opts in via --expand-gateways / --expand-origin-gateways / --expand-dest-gateways)
ORIGIN_GATEWAY_EXPANSIONS: dict[str, list[str]] = {
    "PVG": ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"],
    "SHA": ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"],
    "HGH": ["PVG", "SHA", "HKG", "ICN"],
    "NKG": ["PVG", "SHA", "HKG", "ICN"],
    "PEK": ["ICN", "HKG", "PVG"],
    "PKX": ["ICN", "HKG", "PVG"],
    "CAN": ["HKG", "XMN", "MFM"],
    "SZX": ["HKG", "CAN", "MFM"],
    "CTU": ["HKG", "CAN", "PKX"],
    "TFU": ["HKG", "CAN", "PKX"],
    "CKG": ["HKG", "CAN", "PKX"],
    "NRT": ["ICN", "TPE", "HKG"],
    "HND": ["ICN", "TPE", "HKG"],
    "KIX": ["ICN", "TPE", "HKG"],
    "SIN": ["KUL", "BKK", "HKG"],
}

# Deterministic High-Speed Rail (HSR) feeder references for nearby domestic hubs around major metros.
# hsr_only=True hubs (e.g. HGH/NKG for Shanghai) skip useless Kiwi air-feeder calls that return NO_FARE.
NEARBY_HSR_GATEWAY_REFS: dict[tuple[str, str], dict[str, Any]] = {
    ("SHANGHAI", "HGH"): {"est_cny": 73.0, "rail_minutes": 45, "min_buffer_minutes": 180, "hsr_only": True, "home_iata": "SHA"},
    ("SHANGHAI", "NKG"): {"est_cny": 135.0, "rail_minutes": 60, "min_buffer_minutes": 180, "hsr_only": True, "home_iata": "SHA"},
    ("SHANGHAI", "PEK"): {"est_cny": 553.0, "rail_minutes": 270, "min_buffer_minutes": 240, "hsr_only": False, "home_iata": "SHA"},
    ("SHANGHAI", "PKX"): {"est_cny": 553.0, "rail_minutes": 270, "min_buffer_minutes": 240, "hsr_only": False, "home_iata": "SHA"},
}


def _get_hsr_gateway_ref(home_airports: list[str], gateway: str) -> dict[str, Any] | None:
    """Return deterministic HSR rail feeder reference for (home metro, gateway) if defined."""
    gw = str(gateway or "").strip().upper()
    if not gw:
        return None
    home_set = {str(a).strip().upper() for a in home_airports if str(a).strip()}
    if home_set & {"PVG", "SHA"}:
        return NEARBY_HSR_GATEWAY_REFS.get(("SHANGHAI", gw))
    return None


# Realistic Chinese HSR operating departure windows in local China time (Asia/Shanghai, inclusive):
# - Long-haul HSR (rail_minutes >= 180, e.g. SHA<->PEK/PKX): 06:30-19:30
# - Short-haul HSR (rail_minutes < 180, e.g. SHA<->HGH/NKG): 06:00-22:30
HSR_LONG_HAUL_MIN_MINUTES: int = 180
HSR_LONG_HAUL_WINDOW_LOCAL: tuple[tuple[int, int], tuple[int, int]] = ((6, 30), (19, 30))
HSR_SHORT_HAUL_WINDOW_LOCAL: tuple[tuple[int, int], tuple[int, int]] = ((6, 0), (22, 30))


def _hsr_china_tz() -> Any:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Asia/Shanghai")
    except Exception:
        return timezone(timedelta(hours=8))


def _hsr_operating_hours_for_rail_minutes(rail_minutes: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return ((open_h, open_m), (close_h, close_m)) in Asia/Shanghai local time for Chinese HSR."""
    if int(rail_minutes) >= HSR_LONG_HAUL_MIN_MINUTES:
        return HSR_LONG_HAUL_WINDOW_LOCAL
    return HSR_SHORT_HAUL_WINDOW_LOCAL


def _hsr_effective_layover_minutes(
    earliest_board_utc: datetime,
    latest_board_utc: datetime,
    rail_minutes: int,
    min_buffer_minutes: int,
    *,
    direction: str = "ORIGIN",
    strict_latest_exclusive: bool = False,
) -> tuple[bool, str | None, int | None]:
    """Compute Chinese HSR operating-window feasibility AND real minimum airport layover minutes.

    When the feasible boarding window forces catching the prior day's closing train (ORIGIN) or
    next morning's opening train (DEST), adds the unavoidable off-hours wait onto min_buffer_minutes
    so nearby_gateway_summary reports realistic layover duration.
    """
    cn_tz = _hsr_china_tz()
    earliest_loc = earliest_board_utc.astimezone(cn_tz)
    latest_loc = latest_board_utc.astimezone(cn_tz)
    if strict_latest_exclusive:
        if latest_loc <= earliest_loc:
            return False, "TIME_BUDGET_INSUFFICIENT", None
    else:
        if latest_loc < earliest_loc:
            return False, "TIME_BUDGET_INSUFFICIENT", None

    (open_h, open_m), (close_h, close_m) = _hsr_operating_hours_for_rail_minutes(rail_minutes)
    dir_u = str(direction or "ORIGIN").strip().upper()
    if (latest_loc - earliest_loc) >= timedelta(hours=24):
        if dir_u == "DEST":
            cur_date = earliest_loc.date()
            end_date = earliest_loc.date() + timedelta(days=1)
        else:
            cur_date = latest_loc.date() - timedelta(days=1)
            end_date = latest_loc.date()
    else:
        cur_date = earliest_loc.date()
        end_date = latest_loc.date()

    best_board_loc: datetime | None = None
    while cur_date <= end_date:
        slot_start = datetime(cur_date.year, cur_date.month, cur_date.day, open_h, open_m, tzinfo=cn_tz)
        slot_end = datetime(cur_date.year, cur_date.month, cur_date.day, close_h, close_m, tzinfo=cn_tz)
        ov_start = max(earliest_loc, slot_start)
        ov_end = min(latest_loc, slot_end)
        valid = (ov_start < latest_loc and ov_start <= ov_end) if strict_latest_exclusive else (ov_start <= ov_end)
        if valid:
            if dir_u == "DEST":
                if best_board_loc is None or ov_start < best_board_loc:
                    best_board_loc = ov_start
            else:
                cand_board = ov_end
                if strict_latest_exclusive and cand_board >= latest_loc:
                    cand_board = latest_loc - timedelta(seconds=1)
                if best_board_loc is None or cand_board > best_board_loc:
                    best_board_loc = cand_board
        cur_date += timedelta(days=1)

    if best_board_loc is None:
        return False, "RAIL_OUTSIDE_OPERATING_HOURS", None

    if dir_u == "DEST":
        extra_gap_m = max(0, int(round((best_board_loc - earliest_loc).total_seconds() / 60.0)))
    else:
        extra_gap_m = max(0, int(round((latest_loc - best_board_loc).total_seconds() / 60.0)))
    return True, None, int(min_buffer_minutes) + extra_gap_m


def _hsr_boarding_window_overlaps_operating_hours(
    earliest_board_utc: datetime,
    latest_board_utc: datetime,
    rail_minutes: int,
    *,
    strict_latest_exclusive: bool = False,
) -> tuple[bool, str | None]:
    """Check whether [earliest_board_local, latest_board_local] in Asia/Shanghai overlaps realistic Chinese HSR hours."""
    ok, reason, _ = _hsr_effective_layover_minutes(
        earliest_board_utc,
        latest_board_utc,
        rail_minutes,
        0,
        direction="ORIGIN",
        strict_latest_exclusive=strict_latest_exclusive,
    )
    return ok, reason


def expand_origin_gateways(origins: list[str], *, max_added: int = 8) -> tuple[list[str], list[str]]:
    """Expand origin airports with optional nearby intercontinental & HSR hubs (opt-in feeder/self-positioning)."""
    base = [str(o).strip().upper() for o in origins if str(o).strip()]
    seen = set(base)
    added: list[str] = []
    for o in base:
        for gw in ORIGIN_GATEWAY_EXPANSIONS.get(o, []):
            if gw not in seen:
                seen.add(gw)
                added.append(gw)
                if len(added) >= max_added:
                    return base + added, added
    return base + added, added


NEARBY_GATEWAY_EXPANSIONS = ORIGIN_GATEWAY_EXPANSIONS


def expand_dest_gateways(destinations: list[str], *, max_added: int = 8) -> tuple[list[str], list[str]]:
    """Expand destination airports with optional nearby intercontinental & HSR hubs (symmetric counterpart of expand_origin_gateways)."""
    return expand_origin_gateways(destinations, max_added=max_added)


def _is_eu_lcc_reachable(iata: str, airports_db: dict[str, Any] | None = None) -> bool:
    """Return True if airport is inside Ryanair / Wizz Air's Europe/MENA/Central-Asia network (fail-open if unknown)."""
    code = str(iata or "").strip().upper()
    if not code:
        return True
    db = airports_db
    if db is None:
        try:
            from time_gate import load_airports
            db = load_airports()
        except Exception:
            return True
    rec = db.get(code)
    if not isinstance(rec, dict):
        return True
    tz = str(rec.get("tz") or "").strip()
    if not tz:
        return True
    return tz.startswith("Europe/") or tz in _EU_LCC_EXTRA_TZS


def _infer_region_hint(destinations: list[str]) -> str:
    """Derive a Google Flights Explore region hint dynamically from airports.min.json IANA TZ prefixes."""
    if len(destinations) == 1:
        return destinations[0]
    if not destinations:
        return ""
    try:
        from time_gate import load_airports
        ap_db = load_airports()
        reg_counts: dict[str, int] = {}
        for dc in destinations:
            rec = ap_db.get(dc) or {}
            tz_pref = str(rec.get("tz") or "").split("/")[0].strip()
            cc = str(rec.get("country") or "").strip().upper()
            reg = ""
            if tz_pref == "Europe":
                reg = "Europe"
            elif tz_pref == "Asia":
                reg = "Asia"
            elif tz_pref in ("Australia", "Pacific"):
                reg = "Oceania"
            elif tz_pref == "Africa":
                reg = "Africa"
            elif tz_pref == "America":
                reg = "North America" if cc in ("US", "CA", "MX") else "South America"
            if reg:
                reg_counts[reg] = reg_counts.get(reg, 0) + 1
        if reg_counts:
            top_reg, top_cnt = max(reg_counts.items(), key=lambda kv: kv[1])
            if top_cnt / max(1, len(destinations)) >= 0.7:
                return top_reg
    except Exception:
        return ""
    return ""


def build_google_explore_query_url(
    origin: str,
    *,
    destination_hint: str = "Europe",
    depart_date: str | None = None,
    return_date: str | None = None,
    one_way: bool = False,
    currency: str | None = "CNY",
    lang: str = "en",
) -> str:
    """Build a human-readable ?q=... Google Flights Explore fallback URL."""
    raw_o = str(origin or "").strip()
    orig = raw_o.upper() if re.fullmatch(r"[A-Za-z]{3}", raw_o) else raw_o
    q_parts = [f"Flights from {orig}"]
    if destination_hint and destination_hint.strip():
        q_parts.append(f"to {destination_hint.strip()}")
    if depart_date:
        q_parts.append(f"on {depart_date[:10]}")
    if one_way or not return_date:
        q_parts.append("one way")
    else:
        q_parts.append(f"returning {return_date[:10]}")
    q = urllib.parse.quote(" ".join(q_parts))
    hl_s = lang.strip() or "en"
    if currency is not None:
        c_tok = str(currency).strip().upper()
        if c_tok and c_tok not in _GF_AUTO_CURRENCY_TOKENS:
            return f"https://www.google.com/travel/explore?q={q}&curr={c_tok}&hl={hl_s}"
    return f"https://www.google.com/travel/explore?q={q}&hl={hl_s}"


def build_google_explore_url(
    origin: str,
    *,
    destination_hint: str = "Europe",
    depart_date: str | None = None,
    return_date: str | None = None,
    one_way: bool = False,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str | None = "CNY",
    lang: str = "en",
) -> str:
    """Build a Google Flights Explore URL (RT or One-Way; STRICTLY expansion radar — NEVER narrows an explicit pool).

    Uses Chrome-verified native `tfs=` Protobuf encoding when destination_hint is empty or a verified continent MID
    so Explore opens directly on the requested specific date without resetting to flexible 6-month dates;
    falls back to ?q=... for custom city/country text hints.
    """
    hint_s = str(destination_hint or "").strip()
    c_tok: str | None = None
    if currency is not None:
        raw_c = str(currency).strip().upper()
        if raw_c and raw_c not in _GF_AUTO_CURRENCY_TOKENS:
            c_tok = raw_c
    hl = lang.strip() or "en"
    orig_s = str(origin or "").strip()
    orig_resolved = _resolve_gf_location_token(orig_s)
    if (
        orig_resolved is not None
        and ((not hint_s) or hint_s.startswith(("/m/", "/g/")) or (hint_s in _GOOGLE_REGION_MIDS))
    ):
        tfs = encode_google_explore_tfs(
            orig_resolved[1],
            destination_hint=hint_s,
            depart_date=depart_date,
            return_date=return_date,
            one_way=one_way,
            cabin=cabin,
            adults=adults,
        )
        qs_params: dict[str, str] = {"tfs": tfs, "tfu": "GgA", "hl": hl}
        if c_tok:
            qs_params["curr"] = c_tok
        qs = urllib.parse.urlencode(qs_params)
        return f"https://www.google.com/travel/explore?{qs}"
    return build_google_explore_query_url(
        orig_s,
        destination_hint=hint_s,
        depart_date=depart_date,
        return_date=return_date,
        one_way=one_way,
        currency=c_tok,
        lang=hl,
    )


def build_trip_com_search_url(
    origin: str,
    destination: str,
    depart_date: str,
    *,
    return_date: str | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
) -> str:
    """Build a direct Trip.com search URL for browser subagent Asia/China fare complement & cross-verification."""
    o = origin.strip().lower()
    d = destination.strip().lower()
    cab_map = {"ECONOMY": "y", "PREMIUM_ECONOMY": "s", "BUSINESS": "c", "FIRST": "f"}
    cab_c = cab_map.get(str(cabin or "ECONOMY").strip().upper(), "y")
    trip_t = "rt" if return_date else "ow"
    params = [
        f"dcity={o}",
        f"acity={d}",
        f"ddate={depart_date[:10]}",
        f"triptype={trip_t}",
        f"class={cab_c}",
        f"quantity={max(1, int(adults or 1))}",
        "lowpricesource=searchform",
        f"curr={currency.strip().upper() or 'CNY'}",
    ]
    if return_date:
        params.append(f"rdate={return_date[:10]}")
    return "https://www.trip.com/flights/showfarefirst?" + "&".join(params)


def _build_short_wave_session_protocol(*, is_multi_day: bool = True) -> dict[str, Any]:
    """Return the standardized short-wave browser subagent reset & wave_audit zero-omission gate contract."""
    return {
        "enabled": True,
        "reset_scope": "BROWSER_SUBAGENT_LLM_CONTEXT_PER_WAVE",
        "max_gf_batches_per_wave": 2 if is_multi_day else 3,
        "max_gf_batches_per_wave_single_day": 3,
        "max_gf_batches_per_wave_warning_threshold": 3,
        "max_trip_hubs_per_wave": 4,
        "max_trip_hubs_per_wave_warning_threshold": 6,
        "max_l3_candidates_per_wave": 2,
        "atomic_hub_date_window": True,
        "persist_each_wave_json_immediately": True,
        "require_wave_audit_block": True,
        "wave_audit_first_key_required": True,
        "dynamic_leads_machine_keys_only": True,
        "captcha_policy": "IMMEDIATE_CIRCUIT_BREAK_ZERO_BYPASS",
        "non_captcha_transient_timeout_max_retries": 1,
        "non_captcha_transient_timeout_backoff_seconds": [15, 30],
        "required_wave_audit_fields": [
            "wave_id",
            "phase",
            "planned_units",
            "checked_units",
            "blocked_or_failed_units",
            "multi_day_window_complete",
            "dynamic_leads (machine-resolvable unit keys ONLY; put explanatory prose in 'notes')",
        ],
        "phase_conditional_wave_audit_fields": {
            "GF_L1_AND_FOLLOWUP": [
                "gf_batch_card_counts (each item: batch_id, batch_hubs, date, direction, total_cards, card_counts_by_hub; set no_flights_confirmed: true when a solo GF follow-up genuinely returns HTTP 200 'No options matching your search' / total_cards=0 so --strict-wave-gate closes the starved hub cleanly)",
            ],
            "TRIP_L1_L2": [
                "trip_filter_reset_confirmed (MUST be true on every executed Trip.com wave)",
                "trip_standard_adult_confirmed (MUST be true on every executed Trip.com wave; empty all-terminal-blocked waves retain A2 exemption)",
                "trip_hubs_checked",
            ],
        },
        "non_blocking_hygiene_warning_codes": [
            "TRIP_BUDGET_EXCEEDED",
            "TIMEOUT_RETRY_LIMIT_EXCEEDED",
            "CAPTCHA_RETRY_FORBIDDEN",
            "CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES",
        ],
        "non_blocking_hygiene_note": (
            "TRIP_BUDGET_EXCEEDED, TIMEOUT_RETRY_LIMIT_EXCEEDED, and cross-wave CAPTCHA re-run checks "
            "(CAPTCHA_RETRY_FORBIDDEN / CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES) are non-blocking hygiene_warnings / "
            "disclosed notices in merge-quotes so legitimate manual/IP-switch reruns never deadlock; "
            "AI runtime still strictly obeys zero-bypass CAPTCHA circuit-breaking."
        ),
        "gf_tier_reclassification": {
            "tier2_major_hubs_promoted": ["BEG", "EDI", "NAP", "OPO", "OTP", "SAW"],
            "tier3_secondary_lcc_hubs_sample": ["BGY", "CRL", "HHN", "LTN", "ORY", "SOF", "STN", "TRF", "TSF", "WMI"],
        },
        "trip_com_homepage_warmup_recommended": True,
        "trip_com_homepage_warmup_url": "https://www.trip.com/flights/",
        "trip_com_homepage_warmup_note": (
            "Before opening Trip.com deep-link shortlist URLs, gently warm up once on https://www.trip.com/flights/ "
            "to establish clean homepage cookies/locale (strictly zero-bypass: immediately circuit-break on any CAPTCHA)."
        ),
        "preserve_runner_up_candidates_per_hub_date": True,
        "pass_v_best_between_waves": True,
        "forbid_wave_reset_captcha_retry": True,
        "l3_separate_wave_with_immediate_screenshot_handoff": True,
        "parent_tracks_airline_l3_cooldown_seconds": 10,
        "subagent_model_policy": "STRICT_INHERIT_MAIN_MODEL",
        "compact_return_body_max_kb": 22,
        "stage2_0_dom_selector_probe_once_per_task": True,
        "dom_recipe_artifact": "dom_recipe.json",
        "dom_selector_strategy": "TWO_TIER_SEMANTIC_BASELINE_PLUS_STAGE2_0_LIVE_LOCK",
        "dom_selector_baselines": {
            "google_flights": {
                "cheapest_tab": '[role="tab"] matching /Cheapest/i (wait until !/Fetching results/i)',
                "card_hint": "li.pIav2d (native <li>, NOT [role='listitem'])",
                "view_more_button": "button matching /View more flights/i",
                "expand_button": 'button[aria-label^="Flight details"]',
            },
            "trip_com": {
                "list_container": ".m-result-list",
                "card_hint": ".result-item.J_FlightItem",
                "filter_wrapper": "div.filter-item-wrapper (verify Nonstop, Checked baggage included, Student tickets all unchecked)",
                "cheapest_sort": ".sort-type-item matching /Cheapest/i",
                "date_bar": ".m-lowpricecalendar .calendar-item",
            },
        },
        "single_script_batch_per_page": True,
        "gf_card_expansion_policy": "FULL_300_CARD_COUNT_PLUS_4_MANDATORY_CLASSES",
        "gf_four_mandatory_expansion_classes": [
            "1. price <= max(global_V_best * 1.6, zero_visa_best * 1.4): cheapest valid per each distinct carrier (no artificial carrier cap)",
            "2. cheapest 1 valid itinerary per hub/day regardless of price (benchmark)",
            "3. cheapest 1 valid SINGLE (non-self-transfer) itinerary per hub/day",
            "4. cheapest 1 valid non-visa-risk itinerary per hub/day (unconditional union with classes 1-3, avoiding UK/IE self-transfer or transit-visa hubs)",
        ],
    }


def build_browser_verification_plan(
    *,
    origins: list[str],
    destinations: list[str],
    departure_date: str,
    return_date: str | None,
    departure_date_end: str | None = None,
    return_date_end: str | None = None,
    cabin: str,
    adults: int,
    currency: str,
    gf_currency: str | None = "auto",
    top_itineraries: list[dict[str, Any]],
    outbound_oneways: list[dict[str, Any]],
    inbound_oneways: list[dict[str, Any]],
    per_day_active: bool = True,
    is_reverse_region: bool | None = None,
    base_origins: list[str] | None = None,
    base_destinations: list[str] | None = None,
    explicit_hubs: set[str] | None = None,
    captcha_blocked_sources: list[str] | None = None,
) -> dict[str, Any]:
    """Generate a browser-first Google Flights (tfs= + Explore radar) & Trip.com cross-verification plan.

    Avoids triggering Google Flights edge rate limits via headless urllib by routing Google Flights
    exclusively to the browser subagent (real Chrome session) with exact pre-filtered tfs= URLs.
    """
    curr = currency.strip().upper() or "CNY"
    gf_curr = _normalize_gf_currency(gf_currency, curr)
    top_dest_hubs: list[str] = []
    hub_out_best_date: dict[str, str] = {}
    hub_in_best_date: dict[str, str] = {}
    for ow in outbound_oneways[:20]:
        segs = ow.get("segments") or []
        if segs:
            arr_i = str(segs[-1].get("arr_iata") or "").upper()
            dep_dt = str(segs[0].get("dep_local") or "")[:10]
            if arr_i:
                if arr_i not in hub_out_best_date and len(dep_dt) == 10:
                    hub_out_best_date[arr_i] = dep_dt
                if arr_i not in top_dest_hubs and len(top_dest_hubs) < 5:
                    top_dest_hubs.append(arr_i)
    for iw in inbound_oneways[:20]:
        segs = iw.get("segments") or []
        if segs:
            dep_i = str(segs[0].get("dep_iata") or "").upper()
            dep_dt = str(segs[0].get("dep_local") or "")[:10]
            if dep_i:
                if dep_i not in hub_in_best_date and len(dep_dt) == 10:
                    hub_in_best_date[dep_i] = dep_dt
                if dep_i not in top_dest_hubs and len(top_dest_hubs) < 8:
                    top_dest_hubs.append(dep_i)
    # Also populate cheapest observed dates from combined round-trip / top_itineraries when open_jaw=False
    for it_t in top_itineraries[:20]:
        it_lgs = it_t.get("legs") or []
        if it_lgs:
            s0 = it_lgs[0].get("segments") or []
            if s0:
                ai0 = str(s0[-1].get("arr_iata") or "").upper()
                dt0 = str(s0[0].get("dep_local") or "")[:10]
                if ai0 and ai0 not in hub_out_best_date and len(dt0) == 10:
                    hub_out_best_date[ai0] = dt0
                if ai0 and ai0 not in top_dest_hubs and len(top_dest_hubs) < 6:
                    top_dest_hubs.append(ai0)
        if len(it_lgs) >= 2:
            s1 = it_lgs[1].get("segments") or []
            if s1:
                di1 = str(s1[0].get("dep_iata") or "").upper()
                dt1 = str(s1[0].get("dep_local") or "")[:10]
                if di1 and di1 not in hub_in_best_date and len(dt1) == 10:
                    hub_in_best_date[di1] = dt1
    for d in destinations:
        if d not in top_dest_hubs:
            top_dest_hubs.append(d)
        if len(top_dest_hubs) >= 6:
            break

    metro_origins = list(base_origins) if base_origins else list(origins)
    metro_destinations = list(base_destinations) if base_destinations else list(destinations)
    prim_orig = metro_origins[0] if metro_origins else (origins[0] if origins else "PVG")
    prim_dest = metro_destinations[0] if metro_destinations else (destinations[0] if destinations else "PVG")
    is_rev_region_early = (
        bool(is_reverse_region)
        if is_reverse_region is not None
        else _is_reverse_regional_pool(metro_origins, metro_destinations)
    )
    dest_hint = _infer_region_hint(metro_destinations)
    orig_city_label = _radar_origin_label(metro_origins) or prim_orig
    dest_city_label = _radar_origin_label(metro_destinations) or prim_dest
    fwd_trip_orig = _trip_com_metro_code(metro_origins) or prim_orig
    rev_trip_dest = _trip_com_metro_code(metro_destinations) or prim_dest
    fwd_gf_orig = _google_metro_target(metro_origins) or prim_orig
    rev_gf_dest = _google_metro_target(metro_destinations) or prim_dest

    dep_win_lbl = f"{departure_date[:10]}..{departure_date_end[:10]}" if (departure_date_end and departure_date_end[:10] > departure_date[:10]) else departure_date[:10]
    ret_win_lbl = (
        f"{return_date[:10]}..{return_date_end[:10]}"
        if (return_date and return_date_end and return_date_end[:10] > return_date[:10])
        else (return_date[:10] if return_date else None)
    )
    dep_win_meta = _resolve_date_window(departure_date, departure_date_end, per_day=True)
    ret_win_meta = _resolve_date_window(return_date, return_date_end, per_day=True) if return_date else None
    is_multi_day = dep_win_meta["span_days"] > 1 or bool(ret_win_meta and ret_win_meta["span_days"] > 1)
    explore_dep_date = dep_win_meta["center"]
    explore_ret_date = ret_win_meta["center"] if ret_win_meta else return_date

    explore_radar: list[dict[str, Any]] = []
    if is_rev_region_early:
        explore_radar.append(
            {
                "origin": _infer_region_hint(origins) or "REGION",
                "destination": dest_city_label,
                "kind": "REVERSE_REGION_MULTI_ORIGIN_BATCHES",
                "role": "USE_GOOGLE_FLIGHTS_BATCHES_INSTEAD_OF_SINGLE_ORIGIN_EXPLORE",
                "note": "Google Explore maps are single-origin; for reverse regional sweeps (e.g. EUROPE->SHANGHAI), execute google_flights_batches (<=4 origins/batch + city entity) for comprehensive coverage.",
            }
        )
    else:
        explore_origs = [orig_city_label] if orig_city_label in _GOOGLE_METRO_MIDS else list(metro_origins[:2])
        for o in explore_origs:
            if return_date:
                explore_radar.append(
                    {
                        "origin": o,
                        "destination_hint": dest_hint,
                        "kind": "ROUND_TRIP",
                        "role": "EXPANSION_RADAR_ONLY_NEVER_NARROW_POOL",
                        "note": "Optional dark-horse city discovery (Round-Trip map) — add cheap cities to the pool; NEVER drop or narrow planned hubs.",
                        "url": build_google_explore_url(
                            o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=explore_ret_date, one_way=False, cabin=cabin, adults=adults, currency=gf_curr
                        ),
                        "url_fallback": build_google_explore_url(
                            o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=explore_ret_date, one_way=False, cabin=cabin, adults=adults, currency=None
                        ),
                        "query_fallback_url": build_google_explore_query_url(
                            o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=explore_ret_date, one_way=False, currency=gf_curr
                        ),
                    }
                )
            explore_radar.append(
                {
                    "origin": o,
                    "destination_hint": dest_hint,
                    "kind": "OUTBOUND_ONE_WAY",
                    "role": "EXPANSION_RADAR_ONLY_NEVER_NARROW_POOL",
                    "note": "Optional dark-horse city discovery (One-Way map, surfaces open-jaw bargains missed by RT maps) — NEVER narrow planned hubs.",
                    "url": build_google_explore_url(
                        o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=None, one_way=True, cabin=cabin, adults=adults, currency=gf_curr
                    ),
                    "url_fallback": build_google_explore_url(
                        o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=None, one_way=True, cabin=cabin, adults=adults, currency=None
                    ),
                    "query_fallback_url": build_google_explore_query_url(
                        o, destination_hint=dest_hint, depart_date=explore_dep_date, return_date=None, one_way=True, currency=gf_curr
                    ),
                }
            )

    gf_urls: list[dict[str, str]] = []
    trip_urls: list[dict[str, str]] = []
    if is_rev_region_early:
        rev_orig_dates: dict[str, str] = {}
        rev_top_origs: list[str] = []
        rev_orig_ret_dates: dict[str, str] = {}
        for it_r in top_itineraries[:30]:
            lgs_r = it_r.get("legs") or []
            s0_r = (lgs_r[0].get("segments") or []) if lgs_r else []
            if s0_r:
                oi_r = str(s0_r[0].get("dep_iata") or "").strip().upper()
                dt_r = str(s0_r[0].get("dep_local") or "")[:10]
                if oi_r and oi_r not in rev_orig_dates and len(dt_r) == 10:
                    rev_orig_dates[oi_r] = dt_r
                if oi_r and oi_r not in rev_top_origs:
                    rev_top_origs.append(oi_r)
                if len(lgs_r) >= 2 and oi_r and oi_r not in rev_orig_ret_dates:
                    s1_r = lgs_r[1].get("segments") or []
                    if s1_r:
                        rdt_r = str(s1_r[0].get("dep_local") or "")[:10]
                        if len(rdt_r) == 10:
                            rev_orig_ret_dates[oi_r] = rdt_r
        for o_fallback in origins:
            if o_fallback not in rev_top_origs:
                rev_top_origs.append(o_fallback)
            if len(rev_top_origs) >= 6:
                break
        for hub_o in rev_top_origs[:6]:
            if hub_o == prim_dest:
                continue
            eff_dep_r = rev_orig_dates.get(hub_o) or departure_date
            eff_ret_r = (rev_orig_ret_dates.get(hub_o) or return_date) if return_date else None
            if eff_ret_r and eff_ret_r < eff_dep_r:
                eff_ret_r = return_date
            if eff_ret_r and eff_ret_r < eff_dep_r:
                eff_dep_r = departure_date
            legs_rev_top = [{"origin": hub_o, "destination": rev_gf_dest, "date": eff_dep_r}]
            if eff_ret_r:
                legs_rev_top.append({"origin": rev_gf_dest, "destination": hub_o, "date": eff_ret_r})
            gf_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret_r else "ONE_WAY",
                    "route": (f"{hub_o}<->{dest_city_label if rev_gf_dest != prim_dest else prim_dest}" if eff_ret_r else f"{hub_o}->{dest_city_label if rev_gf_dest != prim_dest else prim_dest}"),
                    "date": f"{eff_dep_r}..{eff_ret_r}" if eff_ret_r else eff_dep_r,
                    "url": build_google_flights_url(legs_rev_top, cabin=cabin, adults=adults, currency=gf_curr),
                    "url_fallback": build_google_flights_url(legs_rev_top, cabin=cabin, adults=adults, currency=None),
                }
            )
            trip_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret_r else "ONE_WAY",
                    "route": f"{hub_o}<->{rev_trip_dest}" if eff_ret_r else f"{hub_o}->{rev_trip_dest}",
                    "date": f"{eff_dep_r}..{eff_ret_r}" if eff_ret_r else eff_dep_r,
                    "url": build_trip_com_search_url(
                        hub_o, rev_trip_dest, eff_dep_r, return_date=eff_ret_r, cabin=cabin, adults=adults, currency=curr
                    ),
                }
            )
    else:
        fwd_gf_route_o = orig_city_label if fwd_gf_orig != prim_orig else prim_orig
        for hub in top_dest_hubs[:6]:
            if hub == prim_orig:
                continue
            eff_dep = hub_out_best_date.get(hub) or departure_date
            eff_ret = (hub_in_best_date.get(hub) or return_date) if return_date else None
            if eff_ret and eff_ret < eff_dep:
                eff_ret = return_date
            if eff_ret and eff_ret < eff_dep:
                eff_dep = departure_date
            legs_rt = [{"origin": fwd_gf_orig, "destination": hub, "date": eff_dep}]
            if eff_ret:
                legs_rt.append({"origin": hub, "destination": fwd_gf_orig, "date": eff_ret})
            gf_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret else "ONE_WAY",
                    "route": f"{fwd_gf_route_o}<->{hub}" if eff_ret else f"{fwd_gf_route_o}->{hub}",
                    "date": f"{eff_dep}..{eff_ret}" if eff_ret else eff_dep,
                    "url": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=gf_curr),
                    "url_fallback": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=None),
                }
            )
            trip_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret else "ONE_WAY",
                    "route": f"{fwd_trip_orig}<->{hub}" if eff_ret else f"{fwd_trip_orig}->{hub}",
                    "date": f"{eff_dep}..{eff_ret}" if eff_ret else eff_dep,
                    "url": build_trip_com_search_url(
                        fwd_trip_orig, hub, eff_dep, return_date=eff_ret, cabin=cabin, adults=adults, currency=curr
                    ),
                }
            )
            if return_date:
                in_dt = hub_in_best_date.get(hub) or return_date
                gf_urls.append(
                    {
                        "kind": "OUTBOUND_ONE_WAY",
                        "route": f"{fwd_gf_route_o}->{hub}",
                        "date": eff_dep,
                        "url": build_google_flights_url(
                            [{"origin": fwd_gf_orig, "destination": hub, "date": eff_dep}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                        ),
                        "url_fallback": build_google_flights_url(
                            [{"origin": fwd_gf_orig, "destination": hub, "date": eff_dep}],
                            cabin=cabin, adults=adults, currency=None,
                        ),
                    }
                )
                gf_urls.append(
                    {
                        "kind": "INBOUND_ONE_WAY",
                        "route": f"{hub}->{fwd_gf_route_o}",
                        "date": in_dt,
                        "url": build_google_flights_url(
                            [{"origin": hub, "destination": fwd_gf_orig, "date": in_dt}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                        ),
                        "url_fallback": build_google_flights_url(
                            [{"origin": hub, "destination": fwd_gf_orig, "date": in_dt}],
                            cabin=cabin, adults=adults, currency=None,
                        ),
                    }
                )

    cand_targets: list[dict[str, Any]] = []
    seen_t: set[str] = set()
    for it in top_itineraries[:40]:
        it_legs = it.get("legs") or []
        segs_all = [s for lg in it_legs for s in (lg.get("segments") or [])]
        fnos = [str(s.get("operating_flight_no") or s.get("flight_no") or "") for s in segs_all if (s.get("operating_flight_no") or s.get("flight_no"))]
        sig = "|".join(fnos)
        if not sig or sig in seen_t:
            continue
        seen_t.add(sig)
        exact_leg_urls: list[dict[str, str]] = []
        tks_it = it.get("tickets") or []
        is_single_sym_rt = (
            len(it_legs) == 2
            and len(tks_it) == 1
            and bool(it_legs[0].get("segments"))
            and bool(it_legs[1].get("segments"))
            and str(it_legs[0]["segments"][0].get("dep_iata") or "").strip().upper()
            == str(it_legs[1]["segments"][-1].get("arr_iata") or "").strip().upper()
            and str(it_legs[0]["segments"][-1].get("arr_iata") or "").strip().upper()
            == str(it_legs[1]["segments"][0].get("dep_iata") or "").strip().upper()
        )
        if is_single_sym_rt:
            l0_s, l1_s = it_legs[0]["segments"], it_legs[1]["segments"]
            lo = str(l0_s[0].get("dep_iata") or "").strip().upper()
            ld = str(l0_s[-1].get("arr_iata") or "").strip().upper()
            d_out = str(l0_s[0].get("dep_local") or "")[:10]
            d_ret = str(l1_s[0].get("dep_local") or "")[:10]
            if lo and ld and len(d_out) == 10 and len(d_ret) == 10:
                trip_o = _trip_com_metro_code(metro_origins, target_iata=lo)
                trip_d = _trip_com_metro_code(metro_destinations, target_iata=ld)
                gf_o = _google_metro_target(metro_origins, target_iata=lo)
                gf_d = _google_metro_target(metro_destinations, target_iata=ld)
                exact_leg_urls.append(
                    {
                        "leg": "ROUND_TRIP",
                        "route": f"{lo}<->{ld}",
                        "date": f"{d_out}..{d_ret}",
                        "google_flights_url": build_google_flights_url(
                            [{"origin": gf_o, "destination": gf_d, "date": d_out}, {"origin": gf_d, "destination": gf_o, "date": d_ret}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                        ),
                        "google_flights_url_fallback": build_google_flights_url(
                            [{"origin": gf_o, "destination": gf_d, "date": d_out}, {"origin": gf_d, "destination": gf_o, "date": d_ret}],
                            cabin=cabin, adults=adults, currency=None,
                        ),
                        "trip_com_url": build_trip_com_search_url(
                            trip_o, trip_d, d_out, return_date=d_ret, cabin=cabin, adults=adults, currency=curr,
                        ),
                    }
                )
        else:
            for l_idx, lg in enumerate(it_legs):
                l_segs = lg.get("segments") or []
                if not l_segs:
                    continue
                lo = str(l_segs[0].get("dep_iata") or "").strip().upper()
                ld = str(l_segs[-1].get("arr_iata") or "").strip().upper()
                ldt = str(l_segs[0].get("dep_local") or "")[:10]
                if lo and ld and len(ldt) == 10:
                    o_pool = metro_destinations if l_idx == 1 else metro_origins
                    d_pool = metro_origins if l_idx == 1 else metro_destinations
                    trip_o = _trip_com_metro_code(o_pool, target_iata=lo)
                    trip_d = _trip_com_metro_code(d_pool, target_iata=ld)
                    gf_o = _google_metro_target(o_pool, target_iata=lo)
                    gf_d = _google_metro_target(d_pool, target_iata=ld)
                    exact_leg_urls.append(
                        {
                            "leg": "OUTBOUND" if l_idx == 0 else ("RETURN" if l_idx == 1 else f"LEG_{l_idx + 1}"),
                            "route": f"{lo}->{ld}",
                            "date": ldt,
                            "google_flights_url": build_google_flights_url(
                                [{"origin": gf_o, "destination": gf_d, "date": ldt}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                            ),
                            "google_flights_url_fallback": build_google_flights_url(
                                [{"origin": gf_o, "destination": gf_d, "date": ldt}],
                                cabin=cabin, adults=adults, currency=None,
                            ),
                            "trip_com_url": build_trip_com_search_url(
                                trip_o, trip_d, ldt, return_date=None, cabin=cabin, adults=adults, currency=curr,
                            ),
                        }
                    )
        s0_first = (it_legs[0].get("segments") or []) if it_legs else []
        hub_key = (
            str(s0_first[0].get("dep_iata") or "").strip().upper()
            if (is_rev_region_early and s0_first)
            else (str(s0_first[-1].get("arr_iata") or "").strip().upper() if s0_first else "")
        )
        cand_targets.append(
            {
                "_hub_key": hub_key,
                "itinerary_id": it.get("itinerary_id") or "",
                "purchase_structure": it.get("purchase_structure") or "",
                "flights": fnos,
                "tickets": [
                    {"seller": t.get("seller"), "price_orig": t.get("price_orig"), "currency": t.get("currency")}
                    for t in (it.get("tickets") or [])
                ],
                "exact_date_urls": exact_leg_urls,
                "action": "Cross-verify each leg on Google Flights (exact-date browser tfs=) + Trip.com / Airline Direct to achieve >=2 independent sources before L3 checkout check.",
            }
        )

    # Diversify cross_verify_targets: preserve TOP 1-2 unconditionally, then prefer distinct European/regional hubs
    # so 5 feeder variants of one carrier (e.g. 5x MAD CX297) never monopolize the priority cross-check list!
    picked_idxs: list[int] = []
    seen_hubs: set[str] = set()
    for i_c in range(min(2, len(cand_targets))):
        picked_idxs.append(i_c)
        if cand_targets[i_c]["_hub_key"]:
            seen_hubs.add(cand_targets[i_c]["_hub_key"])
    for i_c in range(2, len(cand_targets)):
        if len(picked_idxs) >= 5:
            break
        hk = cand_targets[i_c]["_hub_key"]
        if hk and hk not in seen_hubs:
            picked_idxs.append(i_c)
            seen_hubs.add(hk)
    for i_c in range(len(cand_targets)):
        if len(picked_idxs) >= 5:
            break
        if i_c not in picked_idxs:
            picked_idxs.append(i_c)
    targets: list[dict[str, Any]] = [
        {k: v for k, v in cand_targets[i_c].items() if k != "_hub_key"}
        for i_c in picked_idxs
    ]

    # Comprehensive interleaved browser plan (honors broad multi-hub verification without shrinking coverage):
    # - Google Flights batches capped at <=4 hubs/batch with metro city entity (prevents >4-airport "Oops" errors)
    #   and pre-encode google_flights_urls_by_date for short multi-day windows (2-4d) so no boundary date is skipped
    # - Trip.com enforces a guaranteed core intercontinental hub floor (e.g. all 16 EUROPE_CORE hubs) + single-trunk
    #   non-core feeder diversity cap (<=3 per long-haul trunk) so LCC feeders into one cheap trunk never crowd out
    #   major direct/1-stop hubs (CDG/FRA/AMS/ATH/IST/MUC/etc.)
    # - Decouples high-volume Trip.com L1/L2 sweeps from Trip.com L3 checkout (Airline Direct & Kiwi shortlink first)
    is_rev_region = is_rev_region_early
    dep_dates_sorted = sorted(dep_win_meta["allowed_dates"])
    ret_dates_sorted = sorted(ret_win_meta["allowed_dates"]) if ret_win_meta else []
    max_noncore_per_trunk = 3
    short_gf_all_dates = 2 <= len(dep_dates_sorted) <= 4

    def _extract_hub_trunk_map(
        items: list[dict[str, Any]],
        *,
        reverse: bool,
        fallback_oneways: list[dict[str, Any]] | None = None,
    ) -> dict[str, str]:
        """Map each hub to its cheapest itinerary's longest/intercontinental trunk flight signature."""
        out_t: dict[str, str] = {}

        def _record_segs(segs_x: list[dict[str, Any]]) -> None:
            if not segs_x:
                return
            hub_c = str((segs_x[0].get("dep_iata") if reverse else segs_x[-1].get("arr_iata")) or "").strip().upper()
            if not hub_c or hub_c in out_t:
                return
            tk_sig = _extract_longest_trunk_sig(segs_x, reverse=reverse)
            if tk_sig:
                out_t[hub_c] = tk_sig

        for it_x in items[:500]:
            lgs_x = it_x.get("legs") or []
            s0_x = (lgs_x[0].get("segments") or []) if lgs_x else []
            _record_segs(s0_x)
        for ow_x in (fallback_oneways or [])[:500]:
            _record_segs(ow_x.get("segments") or [])
        return out_t

    def _select_trip_hubs_with_core_floor(
        ranked_pool: list[str],
        raw_pool: list[str],
        trunk_by_hub: dict[str, str],
        cap: int,
        *,
        priced_hubs: set[str] | None = None,
        explicit_hubs: set[str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Select up to `cap` post-GF Trip.com hubs via shared `_select_post_gf_trip_hubs`."""
        eligible_pool, excluded_lcc = filter_trip_com_eligible_hubs(
            ranked_pool, raw_pool, explicit_hubs=explicit_hubs
        )
        ordered, _, _, _ = _select_post_gf_trip_hubs(
            eligible_pool,
            raw_pool,
            trunk_by_hub,
            cap,
            priced_hubs=priced_hubs,
            explicit_hubs=explicit_hubs,
            max_noncore_per_trunk=max_noncore_per_trunk,
        )
        return ordered, excluded_lcc

    eff_ret_dates_plan = ret_dates_sorted if ret_dates_sorted else ([return_date] if return_date else [])
    rt_date_pairs_plan = (
        [(d_s, r_s) for d_s in dep_dates_sorted for r_s in eff_ret_dates_plan if r_s >= d_s]
        if return_date
        else []
    )
    short_rt_pairs_plan = bool(
        return_date
        and 1 <= len(dep_dates_sorted) <= 4
        and 1 <= len(eff_ret_dates_plan) <= 4
        and 2 <= len(rt_date_pairs_plan) <= 9
    )
    trip_win_days = max(1, len(rt_date_pairs_plan)) if return_date else max(1, int(dep_win_meta["span_days"]))
    trip_excluded_lcc_hubs: list[str] = []
    trip_effective_hub_cap = 0
    gf_batches: list[dict[str, Any]] = []
    trip_interleaved: list[dict[str, Any]] = []
    if is_rev_region:
        dest_city_q = dest_city_label
        orig_best_date: dict[str, str] = {}
        orig_best_ret_date: dict[str, str] = {}
        ranked_origs: list[str] = []
        rev_priced_hubs: set[str] = set()
        for it_t in top_itineraries[:500]:
            lgs_t = it_t.get("legs") or []
            s0_t = (lgs_t[0].get("segments") or []) if lgs_t else []
            if s0_t:
                oi_t = str(s0_t[0].get("dep_iata") or "").strip().upper()
                dt_t = str(s0_t[0].get("dep_local") or "")[:10]
                if oi_t:
                    rev_priced_hubs.add(oi_t)
                if oi_t and oi_t not in orig_best_date and len(dt_t) == 10:
                    orig_best_date[oi_t] = dt_t
                if oi_t and oi_t not in ranked_origs:
                    ranked_origs.append(oi_t)
                if len(lgs_t) >= 2:
                    s1_t = lgs_t[1].get("segments") or []
                    if s1_t and oi_t and oi_t not in orig_best_ret_date:
                        rdt_t = str(s1_t[0].get("dep_local") or "")[:10]
                        if len(rdt_t) == 10:
                            orig_best_ret_date[oi_t] = rdt_t
        for o_i in origins:
            if o_i not in ranked_origs:
                ranked_origs.append(o_i)
        rev_fixed_groups = _google_metro_token_groups(metro_destinations, max_per_group=5) or [(rev_gf_dest, list(metro_destinations))]
        b_idx = 0
        for fg_tok_r, fg_cov_r in rev_fixed_groups:
            fg_tok_r_list = list(fg_tok_r) if isinstance(fg_tok_r, list) else [fg_tok_r]
            fg_dest_q = _radar_origin_label(fg_cov_r) or (fg_cov_r[0] if fg_cov_r else dest_city_q)
            for tier_name, tier_max, chunk in _partition_gf_tiered_batches(ranked_origs):
                b_idx += 1
                b_dt = orig_best_date.get(chunk[0]) or departure_date
                b_rt = (orig_best_ret_date.get(chunk[0]) or return_date) if return_date else None
                legs_rb: list[dict[str, Any]] = [{"origin": chunk, "destination": fg_tok_r, "date": b_dt}]
                if b_rt:
                    legs_rb.append({"origin": fg_tok_r, "destination": chunk, "date": b_rt})
                batch_gf_url = build_google_flights_url(
                    legs_rb, cabin=cabin, adults=adults, currency=gf_curr,
                    tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                )
                batch_gf_url_fb = build_google_flights_url(
                    legs_rb, cabin=cabin, adults=adults, currency=None,
                    tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                )
                batch_rec: dict[str, Any] = {
                    "batch_no": b_idx,
                    "tier": tier_name,
                    "max_hubs_in_tier": tier_max,
                    "direction_side": "origins",
                    "origins": chunk,
                    "destinations": list(fg_cov_r),
                    "gf_origin_tokens": list(chunk),
                    "gf_dest_tokens": list(fg_tok_r_list),
                    "destination_query": fg_dest_q,
                    "cabin": cabin,
                    "adults": adults,
                    "best_date": b_dt,
                    **({"best_return_date": b_rt, "return_dates": list(eff_ret_dates_plan)} if return_date else {}),
                    "dates": dep_dates_sorted,
                    "wave": b_idx,
                    "google_flights_url": batch_gf_url,
                    "google_flights_url_fallback": batch_gf_url_fb,
                    "note": "Open google_flights_url (and every date in google_flights_urls_by_date on <=4d windows) directly — tiered batching isolates mega-hubs (<=2/batch), major hubs (<=3/batch), and secondary/LCC airports (<=3/batch) to eliminate 300-card starvation; still tally per-hub cards and re-query any hub with <=10 cards when total hits >=295.",
                }
                by_dt_r: dict[str, str] = {}
                by_dt_r_fb: dict[str, str] = {}
                if not return_date:
                    if short_gf_all_dates:
                        by_dt_r = {
                            d_str: build_google_flights_url(
                                [{"origin": chunk, "destination": fg_tok_r, "date": d_str}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                        }
                        by_dt_r_fb = {
                            d_str: build_google_flights_url(
                                [{"origin": chunk, "destination": fg_tok_r, "date": d_str}],
                                cabin=cabin, adults=adults, currency=None,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                        }
                elif short_rt_pairs_plan:
                    for d_str, r_str in rt_date_pairs_plan:
                        k_pair = d_str if len(eff_ret_dates_plan) == 1 else f"{d_str}..{r_str}"
                        by_dt_r[k_pair] = build_google_flights_url(
                            [{"origin": chunk, "destination": fg_tok_r, "date": d_str}, {"origin": fg_tok_r, "destination": chunk, "date": r_str}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                        by_dt_r_fb[k_pair] = build_google_flights_url(
                            [{"origin": chunk, "destination": fg_tok_r, "date": d_str}, {"origin": fg_tok_r, "destination": chunk, "date": r_str}],
                            cabin=cabin, adults=adults, currency=None,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                if by_dt_r:
                    batch_rec["google_flights_urls_by_date"] = by_dt_r
                    batch_rec["google_flights_urls_by_date_fallback"] = by_dt_r_fb
                gf_batches.append(batch_rec)
        trip_effective_hub_cap = compute_trip_com_hub_cap(len(ranked_origs), trip_win_days)
        rev_trunks = _extract_hub_trunk_map(top_itineraries, reverse=True)
        trip_selected_origs, trip_excluded_lcc_hubs = _select_trip_hubs_with_core_floor(
            ranked_origs, origins, rev_trunks, trip_effective_hub_cap, priced_hubs=rev_priced_hubs, explicit_hubs=explicit_hubs
        )
        for idx_h, hub_o in enumerate(trip_selected_origs):
            b_dt = orig_best_date.get(hub_o) or departure_date
            b_rt = (orig_best_ret_date.get(hub_o) or return_date) if return_date else None
            row_tr: dict[str, Any] = {
                "hub": hub_o,
                "direction_side": "origins",
                "anchor_iatas": list(metro_destinations),
                "route": f"{hub_o}<->{dest_city_q}" if b_rt else f"{hub_o}->{dest_city_q}",
                "stage": "POST_GF_TARGETED",
                "wave": (idx_h // 4) + 1,
                "best_date": b_dt,
                **({"best_return_date": b_rt} if b_rt else {}),
                "trip_com_url": build_trip_com_search_url(
                    hub_o, rev_trip_dest, b_dt, return_date=b_rt, cabin=cabin, adults=adults, currency=curr
                ),
                "action": "READ_PRICE_AND_BAGGAGE_ONLY_NO_CHECKOUT",
            }
            if not b_rt and short_gf_all_dates:
                row_tr["trip_com_urls_by_date"] = {
                    d_str: build_trip_com_search_url(
                        hub_o, rev_trip_dest, d_str, return_date=None, cabin=cabin, adults=adults, currency=curr
                    )
                    for d_str in dep_dates_sorted
                }
            elif b_rt and short_rt_pairs_plan:
                row_tr["trip_com_urls_by_date"] = {
                    f"{d_str}..{r_str}": build_trip_com_search_url(
                        hub_o, rev_trip_dest, d_str, return_date=r_str, cabin=cabin, adults=adults, currency=curr
                    )
                    for d_str, r_str in rt_date_pairs_plan
                }
            trip_interleaved.append(row_tr)
    else:
        orig_city_q = orig_city_label
        ranked_dests: list[str] = list(top_dest_hubs)
        fwd_priced_hubs: set[str] = set()
        for ow_f in outbound_oneways[:500]:
            s_ow = ow_f.get("segments") or []
            if s_ow:
                ai_ow = str(s_ow[-1].get("arr_iata") or "").strip().upper()
                if ai_ow and ai_ow != prim_orig:
                    fwd_priced_hubs.add(ai_ow)
        for it_tf in top_itineraries[:500]:
            lgs_tf = it_tf.get("legs") or []
            s0_tf = (lgs_tf[0].get("segments") or []) if lgs_tf else []
            if s0_tf:
                di_tf = str(s0_tf[-1].get("arr_iata") or "").strip().upper()
                dt_tf = str(s0_tf[0].get("dep_local") or "")[:10]
                if di_tf and di_tf != prim_orig:
                    fwd_priced_hubs.add(di_tf)
                if di_tf and di_tf not in hub_out_best_date and len(dt_tf) == 10:
                    hub_out_best_date[di_tf] = dt_tf
                if di_tf and di_tf not in ranked_dests and di_tf != prim_orig:
                    ranked_dests.append(di_tf)
        for d_i in destinations:
            if d_i not in ranked_dests and d_i != prim_orig:
                ranked_dests.append(d_i)
        fwd_fixed_groups = _google_metro_token_groups(metro_origins, max_per_group=5) or [(fwd_gf_orig, list(metro_origins))]
        b_idx = 0
        for fg_tok_f, fg_cov_f in fwd_fixed_groups:
            fg_tok_f_list = list(fg_tok_f) if isinstance(fg_tok_f, list) else [fg_tok_f]
            fg_orig_q = _radar_origin_label(fg_cov_f) or (fg_cov_f[0] if fg_cov_f else orig_city_q)
            for tier_name, tier_max, chunk in _partition_gf_tiered_batches(ranked_dests):
                b_idx += 1
                b_dt = hub_out_best_date.get(chunk[0]) or departure_date
                b_rt = (hub_in_best_date.get(chunk[0]) or return_date) if return_date else None
                legs_b: list[dict[str, Any]] = [{"origin": fg_tok_f, "destination": chunk, "date": b_dt}]
                if b_rt:
                    legs_b.append({"origin": chunk, "destination": fg_tok_f, "date": b_rt})
                batch_gf_url = build_google_flights_url(
                    legs_b, cabin=cabin, adults=adults, currency=gf_curr,
                    tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                )
                batch_gf_url_fb = build_google_flights_url(
                    legs_b, cabin=cabin, adults=adults, currency=None,
                    tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                )
                batch_rec_f: dict[str, Any] = {
                    "batch_no": b_idx,
                    "tier": tier_name,
                    "max_hubs_in_tier": tier_max,
                    "direction_side": "destinations",
                    "origin_query": fg_orig_q,
                    "origins": list(fg_cov_f),
                    "destinations": chunk,
                    "gf_origin_tokens": list(fg_tok_f_list),
                    "gf_dest_tokens": list(chunk),
                    "destination_query": chunk[0] if len(chunk) == 1 else " / ".join(chunk),
                    "cabin": cabin,
                    "adults": adults,
                    "best_date": b_dt,
                    **({"best_return_date": b_rt, "return_dates": list(eff_ret_dates_plan)} if return_date else {}),
                    "dates": dep_dates_sorted,
                    "wave": b_idx,
                    "google_flights_url": batch_gf_url,
                    "google_flights_url_fallback": batch_gf_url_fb,
                    "note": "Open google_flights_url (and every date in google_flights_urls_by_date on <=4d windows) directly — tiered batching isolates mega-hubs (<=2/batch), major hubs (<=3/batch), and secondary/LCC airports (<=3/batch) to eliminate 300-card starvation; still tally per-hub cards and re-query any hub with <=10 cards when total hits >=295.",
                }
                by_dt_map: dict[str, str] = {}
                by_dt_map_fb: dict[str, str] = {}
                if not return_date:
                    if short_gf_all_dates:
                        by_dt_map = {
                            d_str: build_google_flights_url(
                                [{"origin": fg_tok_f, "destination": chunk, "date": d_str}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                        }
                        by_dt_map_fb = {
                            d_str: build_google_flights_url(
                                [{"origin": fg_tok_f, "destination": chunk, "date": d_str}],
                                cabin=cabin, adults=adults, currency=None,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                        }
                elif short_rt_pairs_plan:
                    for d_str, r_str in rt_date_pairs_plan:
                        k_pair = d_str if len(eff_ret_dates_plan) == 1 else f"{d_str}..{r_str}"
                        by_dt_map[k_pair] = build_google_flights_url(
                            [{"origin": fg_tok_f, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fg_tok_f, "date": r_str}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                        by_dt_map_fb[k_pair] = build_google_flights_url(
                            [{"origin": fg_tok_f, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fg_tok_f, "date": r_str}],
                            cabin=cabin, adults=adults, currency=None,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                if by_dt_map:
                    batch_rec_f["google_flights_urls_by_date"] = by_dt_map
                    batch_rec_f["google_flights_urls_by_date_fallback"] = by_dt_map_fb
                gf_batches.append(batch_rec_f)
        trip_effective_hub_cap = compute_trip_com_hub_cap(len(ranked_dests), trip_win_days)
        fwd_trunks = _extract_hub_trunk_map(top_itineraries, reverse=False, fallback_oneways=outbound_oneways)
        trip_selected_dests, trip_excluded_lcc_hubs = _select_trip_hubs_with_core_floor(
            ranked_dests, destinations, fwd_trunks, trip_effective_hub_cap, priced_hubs=fwd_priced_hubs, explicit_hubs=explicit_hubs
        )
        for idx_h, hub_d in enumerate(trip_selected_dests):
            b_dt = hub_out_best_date.get(hub_d) or departure_date
            b_rt = (hub_in_best_date.get(hub_d) or return_date) if return_date else None
            row_tf: dict[str, Any] = {
                "hub": hub_d,
                "direction_side": "destinations",
                "anchor_iatas": list(metro_origins),
                "route": f"{orig_city_q}<->{hub_d}" if b_rt else f"{orig_city_q}->{hub_d}",
                "stage": "POST_GF_TARGETED",
                "wave": (idx_h // 4) + 1,
                "best_date": b_dt,
                **({"best_return_date": b_rt} if b_rt else {}),
                "trip_com_url": build_trip_com_search_url(
                    fwd_trip_orig, hub_d, b_dt, return_date=b_rt, cabin=cabin, adults=adults, currency=curr
                ),
                "action": "READ_PRICE_AND_BAGGAGE_ONLY_NO_CHECKOUT",
            }
            if not b_rt and short_gf_all_dates:
                row_tf["trip_com_urls_by_date"] = {
                    d_str: build_trip_com_search_url(
                        fwd_trip_orig, hub_d, d_str, return_date=None, cabin=cabin, adults=adults, currency=curr
                    )
                    for d_str in dep_dates_sorted
                }
            elif b_rt and short_rt_pairs_plan:
                row_tf["trip_com_urls_by_date"] = {
                    f"{d_str}..{r_str}": build_trip_com_search_url(
                        fwd_trip_orig, hub_d, d_str, return_date=r_str, cabin=cabin, adults=adults, currency=curr
                    )
                    for d_str, r_str in rt_date_pairs_plan
                }
            trip_interleaved.append(row_tf)

    _gf_blocked_in_base = any(
        str(src or "").strip().upper() in ("GOOGLE_FLIGHTS", "GOOGLE", "GF", "GOOGLE_FLIGHTS_HTML")
        for src in (captcha_blocked_sources or [])
    )
    if _gf_blocked_in_base:
        for _gfb in gf_batches:
            _gfb["status"] = "SKIPPED_SOURCE_BLOCKED"
            _gfb["skip_reason"] = (
                "Google Flights previously hit CAPTCHA in this run; manual URLs preserved for human inspection "
                "(do not retry Google Flights in automated browser)."
            )

    browser_execution_rules = {
        "forbid_google_clk_redirect": True,
        "prefer_direct_tfs_entry_url": True,
        "gf_currency": gf_curr or "AUTO",
        "gf_currency_fallback_on_oops": True,
        "gf_cheapest_expanded_tfu": GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
        "gf_short_window_preencoded_all_dates_max_days": 4,
        "max_origins_per_gf_batch": 3,
        "gf_tiered_batching": True,
        "gf_tier_batch_sizes": {"TIER1_MEGA": 2, "TIER2_MAJOR": 3, "TIER3_SECONDARY_LCC": 3},
        "use_city_entity_for_multi_airport_metro": True,
        "gf_300_card_starvation_requery_guard": True,
        "gf_300_card_starvation_threshold": 10,
        "trip_com_execution_stage": "POST_GF_TARGETED",
        "post_gf_targeted_trip_com": True,
        "interleave_gf_and_trip": False,
        "trip_com_max_hubs": TRIP_COM_MAX_HUBS,
        "trip_com_max_total_views": TRIP_COM_MAX_TOTAL_VIEWS,
        "trip_com_window_days": trip_win_days,
        "trip_com_effective_hub_cap": trip_effective_hub_cap,
        "trip_com_excluded_secondary_lcc_hubs": trip_excluded_lcc_hubs,
        "l1_l2_price_only_skip_checkout": True,
        "stagger_dual_worker_domains": False,
        "forbid_screenshot_on_busy_or_error_page": True,
        "trip_com_reset_checked_bag_filter_between_navigations": True,
        "trip_com_reset_all_filters_nonstop_and_baggage": True,
        "trip_com_short_window_force_all_dates_max_days": 4,
        "trip_com_standard_adult_fare_only": True,
        "airline_direct_standard_adult_fare_only": True,
        "non_captcha_timeout_backoff_retry_once": True,
        "non_captcha_timeout_backoff_seconds": [15, 30],
        "trip_com_guaranteed_core_hubs_floor": True,
        "trip_com_homepage_warmup_recommended": True,
        "trip_com_homepage_warmup_url": "https://www.trip.com/flights/",
        "trip_com_max_noncore_feeders_per_trunk": max_noncore_per_trunk,
        "trip_com_decouple_l1_l2_from_l3_session": True,
        "trip_com_l1_l2_max_continuous_queries_before_l3": 24,
        "l3_priority_order": ["Airline_Direct", "Kiwi_Native_Shortlink", "Trip_Com_Fresh_Or_Cooled_Session"],
        "l3_airline_same_domain_cooldown_seconds": 10,
        "l3_interleave_different_airlines": True,
        "l3_cn_login_wall_fallback_global_pos": True,
        "short_wave_session_reset_guard": True,
        "short_wave_session_protocol": _build_short_wave_session_protocol(is_multi_day=is_multi_day),
        "primary_browser_driver": "local_chrome_cdp",
        "forbid_webview_browser_fallback": True,
        "stage2_0_dom_selector_probe_once_per_task": True,
        "dom_recipe_artifact": "dom_recipe.json",
        "subagent_model_policy": "STRICT_INHERIT_MAIN_MODEL",
        "compact_return_body_max_kb": 22,
        "gf_card_expansion_policy": "FULL_300_CARD_COUNT_PLUS_4_MANDATORY_CLASSES",
        "browser_driver_modes": {
            "local_chrome_cdp": "Primary Gemini App local Chrome CDP driver (`verify-cdp --probe-only` -> `verify-cdp --plan ... --verify-l3`, loopback 127.0.0.1/[::1] only; confirm isolated Chrome launch with user first, never touch user tabs).",
            "fallback_browser_subagent": "Optional browser-subagent fallback: external real Chrome DevTools MCP ONLY (`list_pages` + Allow handshake; hard pause if unavailable — NO fallback to slow webview_browser), one-time ~30s Stage 2.0 DOM selector probe locking dom_recipe.json, 1 page = 1 navigate_page + 1 aggregated evaluate_script under strict Model='inherit', full 300-card count + 4 mandatory GF expansion classes, <22KB compact returns.",
        },
        "page_load_timeout_seconds": 30,
        "note": (
            "POST-GF TARGETED TRIP.COM (<=20 hubs AND <=70 views): execute Google Flights tiered batches FIRST (Tier 1 mega-hubs <=2/batch, Tier 2 major hubs <=3/batch incl. EDI/OTP/OPO/NAP/BEG/SAW, Tier 3 secondary/LCC airports <=3/batch incl. LTN/STN/BGY/ORY/SOF/HHN/WMI/TRF/TSF/CRL isolated to eliminate 300-card starvation), "
            "then run `plan-trip-shortlist --base <search.json> --extra wave_*_gf.json` (or `verify-cdp` post-GF phase) to rank (Kiwi+GF) Top-30 hubs + remaining EUROPE_CORE China-carrier hubs into <=20 hubs / <=70 total views (3-4 hubs/wave, auto-excluding secondary pure-LCCs HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL unless explicitly requested); "
            "before opening Trip.com deep-link shortlist URLs, a gentle one-time warmup on https://www.trip.com/flights/ is recommended (strictly zero-bypass on any CAPTCHA); "
            "GF 300-CARD STARVATION & NEAR-STARVATION GUARD (double protection): ALWAYS tally returned card counts per batch hub, and whenever total cards hit >=295 and ANY batch hub has <=10 cards, MUST re-query the starved hub(s) solo or in a 2-hub follow-up (if a solo follow-up genuinely returns HTTP 200 'No options matching your search' / total_cards=0, set no_flights_confirmed: true in gf_batch_card_counts so --strict-wave-gate closes it cleanly); "
            "on Trip.com, ALWAYS clear BOTH 'Nonstop' AND 'Checked baggage' filters BEFORE reading bare-fare lowest; "
            "ALWAYS read/select Standard Adult unrestricted Economy fares on BOTH Trip.com AND Airline Direct websites (NEVER mix restricted Student/Youth or 55+ Senior Group / Member-only promos); "
            "decouple Trip.com L1/L2 (>24 continuous queries) from L3 checkout (prioritize Airline Direct -> Kiwi shortlink -> fresh/cooled Trip.com); "
            "L3 AIRLINE DIRECT ANTI-WAF & CN LOGIN-WALL GUARD: interleave different airline domains and keep >=8-10s cooldown between consecutive L3 searches on the same Akamai/WAF-protected airline site; "
            "if a Mainland China airline site enforces a member login wall before fare selection, NEVER bypass login — switch directly to its guest-accessible Global/English POS (en-ww/global.*) or Kiwi/Trip.com L3, and disclose POS settlement currency honestly; "
            "CAPTCHA vs NON-CAPTCHA TIMEOUT POLICY: NEVER crack, click through, wait out, or bypass real CAPTCHA/anti-bot challenges (immediate BLOCKED_BY_CAPTCHA into disclosed_gaps); "
            "for non-CAPTCHA transient network/page timeouts, perform at most 1 backoff retry (15-30s) and if still failing disclose as TIMEOUT_RETRY_EXHAUSTED; "
            "NEVER call take_screenshot on busy/loading or network-error pages (30s page timeout); NEVER click Google Flights /travel/clk/f redirects; "
            "when executing via browser subagents, reset LLM context per short wave (multi-day GF <=2 batches, Trip.com 3-4 hubs, L3 <=2 items) with 'wave_audit' as the FIRST JSON key, machine-resolvable keys only in 'dynamic_leads', persist waves as wave_<N>_<stage>.json (e.g. wave_01_gf.json, wave_03_trip.json), and gate with merge-quotes --base <search.json> --extra wave_*.json --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json>."
        ),
    }

    short_win_trip_all_days = bool(dep_win_meta["span_days"] <= 4)
    multi_day_fallback_rule = (
        {
            "rule": "BRANCH_AND_BOUND_VALID_VS_VALID",
            "trip_com_zero_omission_guard": True,
            "trip_com_force_all_dates_short_window": short_win_trip_all_days,
            "per_day_keyless_active": bool(per_day_active),
            "departure_dates": sorted(dep_win_meta["allowed_dates"]),
            "return_dates": sorted(ret_win_meta["allowed_dates"]) if ret_win_meta else [],
            "procedure": (
                "1. Open 1 tab on the winning/center date (on Trip.com FIRST clear/uncheck BOTH 'Nonstop' and 'Checked baggage' filters) and read Google Flights Date Grid / Trip.com top 7-day price strip headline H(day) for EVERY date inside the allowed window. "
                "2. TRIP.COM ZERO-OMISSION GUARD: On short windows (<=4 days), ALWAYS click EVERY date inside the window on Trip.com without pruning by the 7-day strip (live audits proved stale numeric strip prices can be CNY 480-720 above real fares); on longer windows, whenever Trip.com shows 'View' OR pinned cross-airport cards inflate the 7-day strip (e.g., MXP pinned above BGY, LHR pinned above STN/LTN), NEVER skip by the top bar — MUST click each date and scroll the main flight list to confirm the true airport-specific lowest fare. "
                "3. Inspect dates in ascending order of H(day) and apply ALL hard constraints (arrival cutoff, excluded transit/visa rules, stop limits) to get current cheapest VALID fare V_best. "
                "4. ZERO-MISS FALLBACK: While ANY uninspected date inside the window has H(other) < V_best (or unpriced 'View'/pinned-inflated Trip.com cell or short-window <=4d Trip.com date), you MUST switch to and inspect that date too (compare valid-vs-valid; never stop on a headline-lowest day whose valid fares cost more than adjacent window days). "
                "5. Stop ONLY when all uninspected dates inside the window have confirmed non-View, non-pinned-inflated H(other) >= V_best (and every date in <=4d Trip.com windows has been clicked)."
            ),
            "stop_condition": (
                "all_short_window_trip_dates_clicked_and_all(H(uninspected_day) >= V_best)"
                if short_win_trip_all_days
                else "all(H(uninspected_day) >= V_best for uninspected_day in window) and no_unverified_trip_view_or_pinned_cards"
            ),
        }
        if is_multi_day
        else None
    )

    return {
        "preflight_gate": (
            "MANDATORY (Gemini App Edition): Run `verify-cdp --probe-only` FIRST to confirm local isolated Chrome CDP "
            "(loopback 127.0.0.1/[::1] only; if port is closed, ask user confirmation before launching isolated Chrome — never touch user tabs). "
            "If explicitly falling back to browser subagents, connect via external Chrome DevTools MCP ONLY (`list_pages` + Allow handshake; "
            "hard pause if unavailable with NO slow webview_browser fallback) and run a one-time ~30s Stage 2.0 DOM selector probe locking dom_recipe.json under strict Model='inherit'."
        ),
        "google_flights_policy": "LOCAL_CHROME_CDP_OR_BROWSER_SLOW_PACED (never bulk-hammer Google Flights via headless urllib)",
        "dual_source_rule": "Every TOP5 candidate should be cross-verified across >=2 independent sources (Kiwi + Trip.com or Google Flights / Airline Direct).",
        "departure_window": dep_win_lbl,
        "return_window": ret_win_lbl,
        "multi_day_strategy": (
            "Multi-day window active (Branch-and-Bound Valid-vs-Valid + Trip.com Full-Filter-Reset & Short-Window All-Day Guard): open 1 tab on the winning/center date, on Trip.com clear BOTH 'Nonstop' and 'Checked baggage' filters first, read Google Flights Date Grid / Trip.com top 7-day price strip headline H(day) across ALL window dates (on <=4d Trip.com windows ALWAYS click every window date regardless of stale strip numbers; on longer windows never skip 'View' or pinned cross-airport cards), inspect in ascending H(day) order to get cheapest VALID fare V_best, and MUST keep switching to any uninspected window date with H(other) < V_best until all remaining uninspected dates satisfy H(other) >= V_best."
            if is_multi_day
            else "Single exact date window."
        ),
        "multi_day_fallback_rule": multi_day_fallback_rule,
        "browser_execution_rules": browser_execution_rules,
        "google_flights_batches": gf_batches,
        "trip_com_interleaved_schedule": trip_interleaved,
        "google_explore_radar": explore_radar,
        "google_flights_browser_urls": gf_urls,
        "trip_com_browser_urls": trip_urls,
        "cross_verify_targets": targets,
        "captcha_blocked_sources": sorted(captcha_blocked_sources or []),
    }


def build_browser_only_plan(
    *,
    origins: str | list[str],
    destinations: str | list[str],
    departure_date: str,
    return_date: str | None = None,
    departure_date_end: str | None = None,
    return_date_end: str | None = None,
    departure_flex_days: int = 0,
    return_flex_days: int = 0,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    gf_currency: str | None = "auto",
    depart_after_local: str | None = None,
    depart_after_tz: str | None = None,
    arrive_before_local: str | None = None,
    arrive_before_tz: str | None = None,
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    checked_bags: int = 0,
    max_deep_hubs: int = 10,
    max_trip_hubs: int = 8,
    open_jaw: bool = True,
    expand_origin_gateways_opt: bool = False,
    expand_dest_gateways_opt: bool = False,
) -> dict[str, Any]:
    """Generate a zero-API, pure-browser Rule A fallback plan (Explore RT+OW 15-25 city radar + Top 8-10 hub deep dive; symmetric for reverse-region)."""
    orig_details = parse_airport_spec_details(origins)
    dest_details = parse_airport_spec_details(destinations)
    orig_list = list(orig_details["iatas"])
    dest_list = list(dest_details["iatas"])
    if not orig_list or not dest_list:
        raise ValueError(f"Empty airport pool for browser-only plan: origins={origins!r}, destinations={destinations!r}")
    base_orig_list = list(orig_list)
    base_dest_list = list(dest_list)
    is_rev_b = _is_reverse_regional_pool(base_orig_list, base_dest_list)
    origin_gateways_added: list[str] = []
    if expand_origin_gateways_opt:
        _exp_ob, origin_gateways_added = expand_origin_gateways(base_orig_list)
        if origin_gateways_added:
            orig_list = _exp_ob
    dest_gateways_added: list[str] = []
    if expand_dest_gateways_opt:
        _exp_db, dest_gateways_added = expand_dest_gateways(base_dest_list)
        if dest_gateways_added and not is_rev_b:
            dest_list = _exp_db
    curr = currency.strip().upper() or "CNY"
    gf_curr = _normalize_gf_currency(gf_currency, curr)
    prim_orig = base_orig_list[0]
    prim_dest = base_dest_list[0]
    dest_hint = _infer_region_hint(base_dest_list)
    hub_details = orig_details if is_rev_b else dest_details
    all_valid_dests = [h for h in (base_orig_list if is_rev_b else dest_list) if h != (prim_dest if is_rev_b else prim_orig)]
    raw_hub_spec = origins if is_rev_b else destinations
    is_preexpanded_large_preset = (
        isinstance(raw_hub_spec, (list, tuple))
        and len(all_valid_dests) > 20
        and any(set(all_valid_dests) == set(v) for v in REGION_PRESETS.values() if len(v) > 20)
    )
    is_region_preset = bool(hub_details["region_presets"]) or is_preexpanded_large_preset
    explicit_hub_list = [h for h in hub_details["explicit_iatas"] if h in all_valid_dests] if not is_preexpanded_large_preset else []
    explicit_hub_set = set(explicit_hub_list)

    dep_win_b = _resolve_date_window(departure_date, departure_date_end, flex_days=departure_flex_days)
    ret_win_b = _resolve_date_window(return_date, return_date_end, flex_days=return_flex_days) if return_date else None
    eff_dep_b = dep_win_b["center"]
    eff_ret_b = ret_win_b["center"] if ret_win_b else None
    is_multi_day_b = dep_win_b["span_days"] > 1 or bool(ret_win_b and ret_win_b["span_days"] > 1)
    dep_dates_b = sorted(dep_win_b["allowed_dates"])
    ret_dates_b = sorted(ret_win_b["allowed_dates"]) if ret_win_b else []
    rt_pairs_b = [(d_s, r_s) for d_s in dep_dates_b for r_s in ret_dates_b if r_s >= d_s] if ret_win_b else []
    if ret_win_b and open_jaw:
        trip_views_per_hub_b = max(1, len(rt_pairs_b)) + max(1, len(dep_dates_b)) + max(1, len(ret_dates_b))
    elif ret_win_b:
        trip_views_per_hub_b = max(1, len(rt_pairs_b))
    else:
        trip_views_per_hub_b = max(1, int(dep_win_b["span_days"]))

    if is_region_preset:
        deep_cap = max(1, min(16 if is_rev_b else 12, int(max_deep_hubs or (16 if is_rev_b else 10))))
        raw_trip_cap = max(1, min(deep_cap + len(explicit_hub_list), int(max_trip_hubs or (16 if is_rev_b else 8)) + len(explicit_hub_list)))
        preset_only_hubs = [h for h in all_valid_dests if h not in explicit_hub_set]
        deep_hubs = preset_only_hubs[:deep_cap]
        for eh in explicit_hub_list:
            if eh not in deep_hubs:
                deep_hubs.append(eh)
    else:
        deep_hubs = list(all_valid_dests)
        raw_trip_cap = len(deep_hubs)
    trip_eligible_hubs_b, trip_excluded_lcc_b = filter_trip_com_eligible_hubs(
        deep_hubs, all_valid_dests, explicit_hubs=explicit_hub_set
    )
    trip_cap = compute_trip_com_hub_cap(
        len(trip_eligible_hubs_b),
        trip_views_per_hub_b,
        max_hubs=min(TRIP_COM_MAX_HUBS, raw_trip_cap),
        max_views=TRIP_COM_MAX_TOTAL_VIEWS,
    )
    trip_selected_hubs_b = trip_eligible_hubs_b[:trip_cap]
    trip_overflow_hubs_b = trip_eligible_hubs_b[trip_cap:]

    explore_urls: list[dict[str, str]] = []
    bo_orig_city = _radar_origin_label(base_orig_list) or prim_orig
    if not is_rev_b:
        bo_explore_origs = [bo_orig_city] if bo_orig_city in _GOOGLE_METRO_MIDS else list(base_orig_list[:2])
        for o in bo_explore_origs:
            if eff_ret_b:
                explore_urls.append(
                    {
                        "origin": o,
                        "destination_hint": dest_hint,
                        "kind": "ROUND_TRIP",
                        "role": "EXPLORE_WIDE_SCAN_15_TO_25_CITIES",
                        "url": build_google_explore_url(
                            o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=eff_ret_b, one_way=False, cabin=cabin, adults=adults, currency=gf_curr
                        ),
                        "url_fallback": build_google_explore_url(
                            o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=eff_ret_b, one_way=False, cabin=cabin, adults=adults, currency=None
                        ),
                        "query_fallback_url": build_google_explore_query_url(
                            o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=eff_ret_b, one_way=False, currency=gf_curr
                        ),
                    }
                )
            explore_urls.append(
                {
                    "origin": o,
                    "destination_hint": dest_hint,
                    "kind": "OUTBOUND_ONE_WAY",
                    "role": "EXPLORE_WIDE_SCAN_15_TO_25_CITIES",
                    "url": build_google_explore_url(
                        o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=None, one_way=True, cabin=cabin, adults=adults, currency=gf_curr
                    ),
                    "url_fallback": build_google_explore_url(
                        o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=None, one_way=True, cabin=cabin, adults=adults, currency=None
                    ),
                    "query_fallback_url": build_google_explore_query_url(
                        o, destination_hint=dest_hint, depart_date=eff_dep_b, return_date=None, one_way=True, currency=gf_curr
                    ),
                }
            )

    gf_urls: list[dict[str, Any]] = []
    trip_urls: list[dict[str, Any]] = []
    gateway_browser_urls: list[dict[str, Any]] = []
    rev_trip_dest_b = _trip_com_metro_code(base_dest_list) or prim_dest
    fwd_trip_orig_b = _trip_com_metro_code(base_orig_list) or prim_orig
    rev_gf_groups_b = _google_metro_token_groups(base_dest_list, max_per_group=5) or [(prim_dest, list(base_dest_list))]
    fwd_gf_groups_b = _google_metro_token_groups(base_orig_list, max_per_group=5) or [(prim_orig, list(base_orig_list))]
    trip_selected_set_b = set(trip_selected_hubs_b)
    for hub in deep_hubs:
        if is_rev_b:
            for g_tok_r, g_cov_r in rev_gf_groups_b:
                g_lbl_r = g_cov_r[0] if g_cov_r else prim_dest
                legs_rb_bo = [{"origin": hub, "destination": g_tok_r, "date": eff_dep_b}]
                if eff_ret_b:
                    legs_rb_bo.append({"origin": g_tok_r, "destination": hub, "date": eff_ret_b})
                gf_urls.append(
                    {
                        "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
                        "hub": hub,
                        "direction_side": "origins",
                        "anchor_iatas": list(g_cov_r),
                        "route": f"{hub}<->{g_lbl_r}" if eff_ret_b else f"{hub}->{g_lbl_r}",
                        "date": f"{eff_dep_b}..{eff_ret_b}" if eff_ret_b else eff_dep_b,
                        "url": build_google_flights_url(legs_rb_bo, cabin=cabin, adults=adults, currency=gf_curr),
                        "url_fallback": build_google_flights_url(legs_rb_bo, cabin=cabin, adults=adults, currency=None),
                    }
                )
                if open_jaw and eff_ret_b:
                    gf_urls.append(
                        {
                            "kind": "OUTBOUND_ONE_WAY",
                            "hub": hub,
                            "direction_side": "origins",
                            "anchor_iatas": list(g_cov_r),
                            "route": f"{hub}->{g_lbl_r}",
                            "date": eff_dep_b,
                            "url": build_google_flights_url(
                                [{"origin": hub, "destination": g_tok_r, "date": eff_dep_b}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                            ),
                            "url_fallback": build_google_flights_url(
                                [{"origin": hub, "destination": g_tok_r, "date": eff_dep_b}],
                                cabin=cabin, adults=adults, currency=None,
                            ),
                        }
                    )
                    gf_urls.append(
                        {
                            "kind": "INBOUND_ONE_WAY",
                            "hub": hub,
                            "direction_side": "origins",
                            "anchor_iatas": list(g_cov_r),
                            "route": f"{g_lbl_r}->{hub}",
                            "date": eff_ret_b,
                            "url": build_google_flights_url(
                                [{"origin": g_tok_r, "destination": hub, "date": eff_ret_b}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                            ),
                            "url_fallback": build_google_flights_url(
                                [{"origin": g_tok_r, "destination": hub, "date": eff_ret_b}],
                                cabin=cabin, adults=adults, currency=None,
                            ),
                        }
                    )
            if hub in trip_selected_set_b:
                trip_urls.append(
                    {
                        "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
                        "hub": hub,
                        "direction_side": "origins",
                        "anchor_iatas": list(base_dest_list),
                        "route": f"{hub}<->{rev_trip_dest_b}" if eff_ret_b else f"{hub}->{rev_trip_dest_b}",
                        "date": f"{eff_dep_b}..{eff_ret_b}" if eff_ret_b else eff_dep_b,
                        "url": build_trip_com_search_url(
                            hub, rev_trip_dest_b, eff_dep_b, return_date=eff_ret_b, cabin=cabin, adults=adults, currency=curr
                        ),
                    }
                )
                if open_jaw and eff_ret_b:
                    trip_urls.append(
                        {
                            "kind": "OUTBOUND_ONE_WAY",
                            "hub": hub,
                            "direction_side": "origins",
                            "anchor_iatas": list(base_dest_list),
                            "route": f"{hub}->{rev_trip_dest_b}",
                            "date": eff_dep_b,
                            "url": build_trip_com_search_url(
                                hub, rev_trip_dest_b, eff_dep_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                            ),
                        }
                    )
                    trip_urls.append(
                        {
                            "kind": "INBOUND_ONE_WAY",
                            "hub": hub,
                            "direction_side": "origins",
                            "anchor_iatas": list(base_dest_list),
                            "route": f"{rev_trip_dest_b}->{hub}",
                            "date": eff_ret_b,
                            "url": build_trip_com_search_url(
                                rev_trip_dest_b, hub, eff_ret_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                            ),
                        }
                    )
            continue
        for g_tok_f, g_cov_f in fwd_gf_groups_b:
            g_lbl_f = g_cov_f[0] if g_cov_f else prim_orig
            legs_rt = [{"origin": g_tok_f, "destination": hub, "date": eff_dep_b}]
            if eff_ret_b:
                legs_rt.append({"origin": hub, "destination": g_tok_f, "date": eff_ret_b})
            gf_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
                    "hub": hub,
                    "direction_side": "destinations",
                    "anchor_iatas": list(g_cov_f),
                    "route": f"{g_lbl_f}<->{hub}" if eff_ret_b else f"{g_lbl_f}->{hub}",
                    "date": f"{eff_dep_b}..{eff_ret_b}" if eff_ret_b else eff_dep_b,
                    "url": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=gf_curr),
                    "url_fallback": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=None),
                }
            )
            if open_jaw and eff_ret_b:
                gf_urls.append(
                    {
                        "kind": "OUTBOUND_ONE_WAY",
                        "hub": hub,
                        "direction_side": "destinations",
                        "anchor_iatas": list(g_cov_f),
                        "route": f"{g_lbl_f}->{hub}",
                        "date": eff_dep_b,
                        "url": build_google_flights_url(
                            [{"origin": g_tok_f, "destination": hub, "date": eff_dep_b}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                        ),
                        "url_fallback": build_google_flights_url(
                            [{"origin": g_tok_f, "destination": hub, "date": eff_dep_b}],
                            cabin=cabin, adults=adults, currency=None,
                        ),
                    }
                )
                gf_urls.append(
                    {
                        "kind": "INBOUND_ONE_WAY",
                        "hub": hub,
                        "direction_side": "destinations",
                        "anchor_iatas": list(g_cov_f),
                        "route": f"{hub}->{g_lbl_f}",
                        "date": eff_ret_b,
                        "url": build_google_flights_url(
                            [{"origin": hub, "destination": g_tok_f, "date": eff_ret_b}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                        ),
                        "url_fallback": build_google_flights_url(
                            [{"origin": hub, "destination": g_tok_f, "date": eff_ret_b}],
                            cabin=cabin, adults=adults, currency=None,
                        ),
                    }
                )
        if hub in trip_selected_set_b:
            trip_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
                    "hub": hub,
                    "direction_side": "destinations",
                    "anchor_iatas": list(base_orig_list),
                    "route": f"{fwd_trip_orig_b}<->{hub}" if eff_ret_b else f"{fwd_trip_orig_b}->{hub}",
                    "date": f"{eff_dep_b}..{eff_ret_b}" if eff_ret_b else eff_dep_b,
                    "url": build_trip_com_search_url(
                        fwd_trip_orig_b, hub, eff_dep_b, return_date=eff_ret_b, cabin=cabin, adults=adults, currency=curr
                    ),
                }
            )
            if open_jaw and eff_ret_b:
                trip_urls.append(
                    {
                        "kind": "OUTBOUND_ONE_WAY",
                        "hub": hub,
                        "direction_side": "destinations",
                        "anchor_iatas": list(base_orig_list),
                        "route": f"{fwd_trip_orig_b}->{hub}",
                        "date": eff_dep_b,
                        "url": build_trip_com_search_url(
                            fwd_trip_orig_b, hub, eff_dep_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                        ),
                    }
                )
                trip_urls.append(
                    {
                        "kind": "INBOUND_ONE_WAY",
                        "hub": hub,
                        "direction_side": "destinations",
                        "anchor_iatas": list(base_orig_list),
                        "route": f"{hub}->{fwd_trip_orig_b}",
                        "date": eff_ret_b,
                        "url": build_trip_com_search_url(
                            hub, fwd_trip_orig_b, eff_ret_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                        ),
                    }
                )

    gw_hubs_sample = deep_hubs[:3]
    if is_rev_b and dest_gateways_added and gw_hubs_sample:
        for gw_d in dest_gateways_added:
            legs_gwd = [{"origin": gw_hubs_sample, "destination": gw_d, "date": eff_dep_b}]
            if eff_ret_b and not open_jaw:
                legs_gwd.append({"origin": gw_d, "destination": gw_hubs_sample, "date": eff_ret_b})
            gateway_browser_urls.append(
                {
                    "gateway": gw_d,
                    "direction_side": "origins",
                    "hubs": list(gw_hubs_sample),
                    "route": f"{'/'.join(gw_hubs_sample)}->{gw_d}",
                    "date": eff_dep_b,
                    "google_flights_url": build_google_flights_url(legs_gwd, cabin=cabin, adults=adults, currency=gf_curr),
                    "trip_com_url": build_trip_com_search_url(
                        gw_hubs_sample[0], gw_d, eff_dep_b, return_date=(eff_ret_b if not open_jaw else None), cabin=cabin, adults=adults, currency=curr
                    ),
                }
            )
    elif (not is_rev_b) and origin_gateways_added and gw_hubs_sample:
        for gw_o in origin_gateways_added:
            legs_gwo = [{"origin": gw_o, "destination": gw_hubs_sample, "date": eff_dep_b}]
            if eff_ret_b and not open_jaw:
                legs_gwo.append({"origin": gw_hubs_sample, "destination": gw_o, "date": eff_ret_b})
            gateway_browser_urls.append(
                {
                    "gateway": gw_o,
                    "direction_side": "destinations",
                    "hubs": list(gw_hubs_sample),
                    "route": f"{gw_o}->{'/'.join(gw_hubs_sample)}",
                    "date": eff_dep_b,
                    "google_flights_url": build_google_flights_url(legs_gwo, cabin=cabin, adults=adults, currency=gf_curr),
                    "trip_com_url": build_trip_com_search_url(
                        gw_o, gw_hubs_sample[0], eff_dep_b, return_date=(eff_ret_b if not open_jaw else None), cabin=cabin, adults=adults, currency=curr
                    ),
                }
            )

    return {
        "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "search_mode": "browser_only",
        "rule_label": "RULE_A_BROWSER_ONLY_FALLBACK",
        "query": {
            "origins": orig_list,
            "base_origins": base_orig_list,
            "explicit_origins": list(orig_details["explicit_iatas"]),
            "origin_presets": list(orig_details["presets"]),
            "origin_gateways_expanded": bool(expand_origin_gateways_opt),
            "origin_gateways_added": origin_gateways_added,
            "destinations": dest_list,
            "base_destinations": base_dest_list,
            "explicit_destinations": list(dest_details["explicit_iatas"]),
            "dest_presets": list(dest_details["presets"]),
            "dest_gateways_expanded": bool(expand_dest_gateways_opt),
            "dest_gateways_added": dest_gateways_added,
            "is_reverse_region": bool(is_rev_b),
            "deep_dive_hubs": deep_hubs,
            "trip_com_hubs": trip_selected_hubs_b,
            "trip_com_excluded_secondary_lcc_hubs": trip_excluded_lcc_b,
            "departure_date": dep_win_b["start"],
            "departure_date_end": dep_win_b["end"] if dep_win_b["span_days"] > 1 else None,
            "departure_window": dep_win_b["window_label"],
            "return_date": ret_win_b["start"] if ret_win_b else None,
            "return_date_end": ret_win_b["end"] if (ret_win_b and ret_win_b["span_days"] > 1) else None,
            "return_window": ret_win_b["window_label"] if ret_win_b else None,
            "open_jaw": bool(open_jaw and eff_ret_b),
            "depart_after_local": depart_after_local,
            "depart_after_tz": depart_after_tz,
            "arrive_before_local": arrive_before_local,
            "arrive_before_tz": arrive_before_tz,
            "max_stops": max_stops,
            "airlines": airlines or [],
            "checked_bags": max(0, min(2, int(checked_bags or 0))),
            "cabin": cabin.upper(),
            "adults": adults,
            "currency": curr,
            "gf_currency": gf_curr or "AUTO",
            "providers": ["browser_google_flights", "browser_trip_com", "browser_airline_direct"],
        },
        "preflight_gate": (
            "MANDATORY (Gemini App Edition): Run `verify-cdp --probe-only` FIRST to confirm local isolated Chrome CDP "
            "(loopback 127.0.0.1/[::1] only; confirm isolated Chrome launch with user before starting Rule A browser verification). "
            "If falling back to browser subagents, connect via external Chrome DevTools MCP ONLY (`list_pages` + Allow handshake; "
            "hard pause if unavailable with NO slow webview_browser fallback) and lock dom_recipe.json via a one-time ~30s Stage 2.0 probe under strict Model='inherit'."
        ),
        "multi_day_strategy": (
            f"Multi-day window ({dep_win_b['window_label']}"
            + (f" / return {ret_win_b['window_label']}" if ret_win_b else "")
            + ", Branch-and-Bound Valid-vs-Valid + Trip.com Full-Filter-Reset & Short-Window All-Day Guard): open 1 tab on the center date, on Trip.com clear BOTH 'Nonstop' and 'Checked baggage' filters first, read Google Flights Date Grid / Trip.com 7-day price bar headline H(day) for ALL window dates (on <=4d Trip.com windows ALWAYS click every window date regardless of stale strip numbers; on longer windows never skip 'View' or pinned cross-airport cards), inspect in ascending H(day) order to get cheapest VALID fare V_best, and MUST inspect every uninspected window date with H(other) < V_best until all remaining dates satisfy H(other) >= V_best."
            if is_multi_day_b
            else "Single exact date window."
        ),
        "multi_day_fallback_rule": (
            {
                "rule": "BRANCH_AND_BOUND_VALID_VS_VALID",
                "trip_com_zero_omission_guard": True,
                "trip_com_force_all_dates_short_window": bool(dep_win_b["span_days"] <= 4),
                "departure_dates": sorted(dep_win_b["allowed_dates"]),
                "return_dates": sorted(ret_win_b["allowed_dates"]) if ret_win_b else [],
                "procedure": (
                    "1. Open 1 tab on the center date (on Trip.com FIRST clear/uncheck BOTH 'Nonstop' and 'Checked baggage' filters) and read Google Flights Date Grid / Trip.com 7-day price bar headline H(day) for EVERY date inside the allowed window. "
                    "2. TRIP.COM ZERO-OMISSION GUARD: On short windows (<=4 days), ALWAYS click EVERY date inside the window on Trip.com without pruning by the 7-day strip (live audits proved stale numeric strip prices can be CNY 480-720 above real fares); on longer windows, when Trip.com shows 'View' (no headline price) on any window date OR pinned cross-airport cards inflate the 7-day price strip (e.g., MXP pinned above BGY), NEVER skip dates based on the top price bar alone — MUST click each date in the window and scroll the main flight list to confirm the true airport-specific lowest fare. "
                    "3. Inspect dates in ascending order of H(day) and apply ALL hard constraints (arrival cutoff, excluded transit/visa rules, stop limits) to get current cheapest VALID fare V_best. "
                    "4. ZERO-MISS FALLBACK: While ANY uninspected date inside the window has H(other) < V_best (or unpriced 'View'/pinned-inflated Trip.com cell or short-window <=4d Trip.com date), switch to and inspect that date too (compare valid-vs-valid). "
                    "5. Stop ONLY when all uninspected dates inside the window have confirmed non-View, non-pinned-inflated H(other) >= V_best (and every date in <=4d Trip.com windows has been clicked)."
                ),
                "stop_condition": (
                    "all_short_window_trip_dates_clicked_and_all(H(uninspected_day) >= V_best)"
                    if dep_win_b["span_days"] <= 4
                    else "all(H(uninspected_day) >= V_best for uninspected_day in window) and no_unverified_trip_view_or_pinned_cards"
                ),
            }
            if is_multi_day_b
            else None
        ),
        "stage1_explore_radar": {
            "strategy": "Load Round-Trip + Outbound One-Way Explore maps (2 page loads) to surface 15-25 regional city lows; merge Top 4-5 Explore dark-horse cities with core regional gateways into 8-10 deep-dive hubs (NEVER drop user-named hubs).",
            "urls": explore_urls,
        },
        "stage2_deep_dive": {
            "max_parallel_browser_workers": 2,
            "stagger_dual_worker_domains": False,
            "forbid_screenshot_on_busy_or_error_page": True,
            "page_load_timeout_seconds": 30,
            "short_wave_session_protocol": _build_short_wave_session_protocol(is_multi_day=is_multi_day_b),
            "pacing": "Slow-paced real Chrome session (execute Google Flights deep-dive first, then targeted Trip.com <=20 hubs / <=70 views; when using browser subagents, reset LLM context per short wave <=2 multi-day GF batches / 3-4 Trip.com hubs with wave_audit placed FIRST in JSON, immediate wave_<N>.json persistence and wave_audit gap gating; 2-3s between navigations; NEVER call take_screenshot on busy/error pages; 1x backoff retry 15-30s on non-CAPTCHA timeouts; strict 0 CAPTCHA bypass).",
            "target_hub_count": len(deep_hubs),
            "deep_dive_hubs": deep_hubs,
            "trip_com_focus_hubs": trip_selected_hubs_b,
            "trip_com_excluded_secondary_lcc_hubs": trip_excluded_lcc_b,
            "trip_com_budget_overflow_hubs": trip_overflow_hubs_b,
            "trip_com_views_per_hub": trip_views_per_hub_b,
            "google_flights_browser_urls": gf_urls,
            "trip_com_browser_urls": trip_urls,
            **({"gateway_browser_urls": gateway_browser_urls} if gateway_browser_urls else {}),
        },
        "stage3_l3_verification": {
            "decouple_trip_com_l1_l2_from_l3": True,
            "trip_com_l1_l2_max_continuous_queries_before_l3": 24,
            "max_candidates_per_wave": 2,
            "immediate_screenshot_handoff": True,
            "airline_direct_standard_adult_fare_only": True,
            "l3_priority_order": ["Airline_Direct", "Kiwi_Native_Shortlink", "Trip_Com_Fresh_Or_Cooled_Session"],
            "l3_airline_same_domain_cooldown_seconds": 10,
            "l3_interleave_different_airlines": True,
            "l3_cn_login_wall_fallback_global_pos": True,
            "rule": "Decouple Trip.com L1/L2 sweeps from L3 checkout (prioritize Airline Direct websites and Kiwi native shortlinks first; use a fresh/cooled session if Trip.com L3 checkout is required after >24 hub-date queries). Interleave different airline domains during Airline Direct L3 with >=8-10s same-domain cooldown on Akamai/WAF sites (e.g., Cathay Pacific), and switch to guest-accessible Global/English POS (en-ww/global.*, disclosing settlement currency) if a CN domestic site (e.g., XiamenAir en-cn) enforces a member login wall (never bypass login). Close intermediate search tabs first; reuse 1 tab serially to enter checkout/fare-summary (strictly BEFORE passenger/ID/payment fields) for TOP3 & anomalous discounts, verify exact tax-inclusive price + baggage + transit baggage re-check, and capture WebP screenshots.",
        },
        "itineraries_count": 0,
        "itineraries": [],
        "coverage": [],
        "verification_note": (
            "Rule A pure browser-only plan generated with 0 aggregator API calls. Execute via local Chrome CDP "
            "(`verify-cdp --probe-only` -> `verify-cdp --plan ... --verify-l3`, or optional browser subagent fallback), "
            "decoupling Trip.com L1/L2 sweeps from L3 checkout."
        ),
    }


_SHORTLIST_APPROX_TO_CNY: dict[str, float] = {
    "CNY": 1.0, "RMB": 1.0, "USD": 7.25, "EUR": 7.85, "GBP": 9.15, "HKD": 0.93,
    "JPY": 0.048, "KRW": 0.0052, "SGD": 5.35, "CHF": 8.15, "AUD": 4.70, "CAD": 5.20,
    "TWD": 0.225, "MYR": 1.62, "THB": 0.21, "AED": 1.97, "QAR": 1.99, "SAR": 1.93,
    "PLN": 1.82, "CZK": 0.31, "HUF": 0.0195, "RON": 1.58, "SEK": 0.68, "NOK": 0.66,
    "DKK": 1.05, "TRY": 0.21,
}


def build_post_gf_trip_shortlist(
    base_data: dict[str, Any],
    extra_payloads: list[dict[str, Any]] | None = None,
    *,
    max_hubs: int = TRIP_COM_MAX_HUBS,
    max_views: int = TRIP_COM_MAX_TOTAL_VIEWS,
    explicit_include_hubs: list[str] | None = None,
    wave_size: int = 4,
) -> dict[str, Any]:
    """Deterministically fuse base (Kiwi/Ryanair/Wizz) + Google Flights wave JSONs into a post-GF targeted Trip.com plan."""
    from decimal import Decimal, InvalidOperation
    from time_gate import airport_tz, normalize_airport_alias, parse_dt_to_utc

    eff_max_hubs = min(TRIP_COM_MAX_HUBS, max(0, int(max_hubs)))
    eff_max_views = min(TRIP_COM_MAX_TOTAL_VIEWS, max(0, int(max_views)))
    q_meta = base_data.get("query") if isinstance(base_data.get("query"), dict) else {}
    bvp_meta = base_data.get("browser_verification_plan") if isinstance(base_data.get("browser_verification_plan"), dict) else {}
    fx_snap = base_data.get("fx_snapshot") if isinstance(base_data.get("fx_snapshot"), dict) else None
    fx_rates_map = (fx_snap.get("rates") if isinstance(fx_snap.get("rates"), dict) else fx_snap) if fx_snap else {}

    def _norm_ap_list(raw_v: Any) -> list[str]:
        if isinstance(raw_v, str):
            items = [x.strip() for x in re.split(r"[,/\s]+", raw_v) if x.strip()]
        elif isinstance(raw_v, (list, tuple)):
            items = [str(x).strip() for x in raw_v if str(x).strip()]
        else:
            items = []
        out_l: list[str] = []
        for x in items:
            code = normalize_airport_alias(x.upper()) or x.upper()
            if code and code not in out_l:
                out_l.append(code)
        return out_l

    raw_origins = _norm_ap_list(q_meta.get("origins") or q_meta.get("origin") or [])
    raw_dests = _norm_ap_list(q_meta.get("destinations") or q_meta.get("destination") or [])
    orig_gw_added = set(_norm_ap_list(q_meta.get("origin_gateways_added") or []))
    dest_gw_added = set(_norm_ap_list(q_meta.get("dest_gateways_added") or []))
    base_origins_q = _norm_ap_list(q_meta.get("base_origins") or []) or [x for x in raw_origins if x not in orig_gw_added] or list(raw_origins)
    base_dests_q = _norm_ap_list(q_meta.get("base_destinations") or []) or [x for x in raw_dests if x not in dest_gw_added] or list(raw_dests)

    all_its: list[dict[str, Any]] = []
    gateway_trip_com_leads: list[dict[str, Any]] = []
    seen_gw_lead_keys: set[tuple[str, str, str, str]] = set()
    oneway_only_leads: list[dict[str, Any]] = []
    seen_ow_lead_keys: set[tuple[str, str, str]] = set()

    payload_sources = [base_data] + [ep for ep in (extra_payloads or []) if isinstance(ep, dict)]
    for p_src in payload_sources:
        for it_b in (p_src.get("itineraries") or []):
            if isinstance(it_b, dict):
                all_its.append(it_b)
        for ow_k in ("outbound_oneways", "inbound_oneways", "return_oneways"):
            for ow_item in (p_src.get(ow_k) or []):
                if not isinstance(ow_item, dict):
                    continue
                if ow_item.get("legs"):
                    it_w = dict(ow_item)
                elif isinstance(ow_item.get("segments"), list) and ow_item["segments"]:
                    it_w = {
                        "legs": [{"segments": ow_item["segments"]}],
                        "tickets": ow_item.get("tickets") or [],
                        "provider": ow_item.get("provider") or "",
                        "_from_oneway_bucket": ow_k,
                    }
                else:
                    continue
                all_its.append(it_w)
        for ol_item in (p_src.get("outbound_leads") or []):
            if isinstance(ol_item, dict):
                it_ol = dict(ol_item)
                it_ol["_from_outbound_lead"] = True
                all_its.append(it_ol)

    dep_start = str(q_meta.get("departure_date") or "")[:10]
    dep_end = str(q_meta.get("departure_date_end") or "")[:10] or None
    ret_start = str(q_meta.get("return_date") or "")[:10] or None
    ret_end = str(q_meta.get("return_date_end") or "")[:10] or None
    dep_win_meta = _resolve_date_window(dep_start, dep_end, per_day=True) if dep_start else {"allowed_dates": [], "span_days": 1, "start": ""}
    dep_dates_sorted = sorted(dep_win_meta.get("allowed_dates") or ([dep_start] if dep_start else []))
    ret_win_meta = _resolve_date_window(ret_start, ret_end, per_day=True) if ret_start else None
    ret_dates_sorted = sorted(ret_win_meta.get("allowed_dates") or ([ret_start] if ret_start else [])) if ret_win_meta else []
    allowed_date_set = set(dep_dates_sorted)
    allowed_ret_date_set = set(ret_dates_sorted)

    def _extract_all_leg_segs(it_x: dict[str, Any]) -> list[list[dict[str, Any]]]:
        lgs = it_x.get("legs") or []
        if not isinstance(lgs, list) or not lgs:
            # Shortlist-only top-level shorthand extractor (handles raw GF wave cards without legs[] so Top-30 hubs are never missed!)
            if is_shorthand_roundtrip(it_x):
                return []
            dep_sh = normalize_airport_alias(str(it_x.get("dep_iata") or it_x.get("origin") or it_x.get("from") or "").strip().upper())
            arr_sh = normalize_airport_alias(str(it_x.get("arr_iata") or it_x.get("destination") or it_x.get("dest") or it_x.get("to") or "").strip().upper())
            dep_d_sh = ""
            for v_ds in (
                it_x.get("dep_date"),
                it_x.get("departure_date"),
                it_x.get("dep_local"),
                it_x.get("departure"),
                it_x.get("departure_time"),
                it_x.get("dep_time"),
            ):
                s_ds = str(v_ds or "").strip()[:10]
                if re.match(r"^\d{4}-\d{2}-\d{2}$", s_ds):
                    dep_d_sh = s_ds
                    break
            arr_d_sh = ""
            for v_as in (
                it_x.get("arrival_date"),
                it_x.get("arr_date"),
                it_x.get("arr_local"),
                it_x.get("arrival"),
                it_x.get("arrival_time"),
                it_x.get("arr_time"),
            ):
                s_as = str(v_as or "").strip()[:10]
                if re.match(r"^\d{4}-\d{2}-\d{2}$", s_as):
                    arr_d_sh = s_as
                    break
            raw_dep_ts_sh = (
                it_x.get("dep_local")
                or it_x.get("departure")
                or it_x.get("departure_time")
                or it_x.get("dep_time")
            )
            raw_arr_ts_sh = (
                it_x.get("arr_local")
                or it_x.get("arrival")
                or it_x.get("arrival_time")
                or it_x.get("arr_time")
            )
            dep_ts_sh = compose_shorthand_local_iso(raw_dep_ts_sh, dep_d_sh, iata=dep_sh) or dep_d_sh
            eff_dep_d_sh = dep_ts_sh[:10] if (len(dep_ts_sh) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", dep_ts_sh[:10])) else dep_d_sh
            arr_ts_sh = compose_shorthand_local_iso(raw_arr_ts_sh, arr_d_sh or eff_dep_d_sh, iata=arr_sh) or arr_d_sh
            if not (dep_sh and arr_sh and dep_sh != arr_sh and len(dep_ts_sh) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", dep_ts_sh)):
                return []
            fnos_sh = parse_shorthand_flight_numbers(it_x)
            min_stops_sh = shorthand_connecting_min_stops(it_x)
            raw_stops_sh = it_x.get("stops")
            n_stops_sh: int | None = None
            if raw_stops_sh not in (None, "") and not isinstance(raw_stops_sh, bool):
                try:
                    n_stops_sh = max(0, int(str(raw_stops_sh).strip()))
                except Exception:
                    n_stops_sh = None
            seg_cnt_sh = max(1, (n_stops_sh + 1) if n_stops_sh is not None else 1, len(fnos_sh), min_stops_sh + 1)
            synth_segs: list[dict[str, Any]] = []
            for idx_sh in range(seg_cnt_sh):
                fno_cur = fnos_sh[idx_sh] if idx_sh < len(fnos_sh) else (fnos_sh[-1] if fnos_sh else "")
                al_cur = str(it_x.get("airline") or it_x.get("carrier") or "").strip().upper()
                seg_sh: dict[str, Any] = {
                    "dep_iata": dep_sh if idx_sh == 0 else "",
                    "arr_iata": arr_sh if idx_sh == seg_cnt_sh - 1 else "",
                    "dep_local": dep_ts_sh if idx_sh == 0 else "",
                    "arr_local": arr_ts_sh if idx_sh == seg_cnt_sh - 1 else "",
                }
                if fno_cur:
                    seg_sh["operating_flight_no"] = fno_cur
                if al_cur:
                    seg_sh["airline"] = al_cur
                synth_segs.append(seg_sh)
            return [synth_segs]
        if isinstance(lgs[0], dict) and "segments" in lgs[0]:
            out_legs: list[list[dict[str, Any]]] = []
            for lg in lgs:
                if isinstance(lg, dict):
                    sgs = [normalize_segment_aliases(s) for s in (lg.get("segments") or []) if isinstance(s, dict)]
                    if sgs:
                        out_legs.append(sgs)
            return out_legs
        if all(isinstance(s, dict) for s in lgs):
            norm_lgs = [normalize_segment_aliases(s) for s in lgs]
            has_dir_key = any(str(s.get("direction") or s.get("leg_id") or "").strip() for s in norm_lgs)
            if has_dir_key:
                buckets: list[tuple[str, list[dict[str, Any]]]] = []
                for s in norm_lgs:
                    dk = str(s.get("direction") or s.get("leg_id") or "out").strip().upper()
                    if dk in ("INBOUND", "RETURN", "RET", "BACK"):
                        dk = "RET"
                    elif dk in ("OUTBOUND", "OUT", "DEP", "DEPART"):
                        dk = "OUT"
                    if not buckets or buckets[-1][0] != dk:
                        buckets.append((dk, [s]))
                    else:
                        buckets[-1][1].append(s)
                if len(buckets) >= 2:
                    return [b[1] for b in buckets]
            if len(norm_lgs) >= 2:
                o0 = normalize_airport_alias(str(norm_lgs[0].get("dep_iata") or "").strip().upper())
                a_end = normalize_airport_alias(str(norm_lgs[-1].get("arr_iata") or "").strip().upper())
                if o0 and a_end and _same_metro_or_iata_rt(o0, a_end):
                    if len(norm_lgs) == 2:
                        return [[norm_lgs[0]], [norm_lgs[1]]]
                    _cand_splits: list[tuple[int, int, int, int]] = []
                    _dest_hints_sp = set(base_dests_q) | set(base_origins_q)
                    for idx_sp in range(1, len(norm_lgs)):
                        prev_a = normalize_airport_alias(str(norm_lgs[idx_sp - 1].get("arr_iata") or "").strip().upper())
                        cur_d = normalize_airport_alias(str(norm_lgs[idx_sp].get("dep_iata") or "").strip().upper())
                        if not (prev_a and cur_d and _same_metro_or_iata_rt(prev_a, cur_d) and not _same_metro_or_iata_rt(prev_a, o0)):
                            continue
                        t_prev_d = str(norm_lgs[idx_sp - 1].get("arr_local") or "").strip()[:10]
                        t_cur_d = str(norm_lgs[idx_sp].get("dep_local") or "").strip()[:10]
                        ret_match = 1 if (allowed_ret_date_set and len(t_cur_d) == 10 and t_cur_d in allowed_ret_date_set) else 0
                        hub_match = 1 if (prev_a in _dest_hints_sp) else 0
                        gap_days = 0
                        if len(t_prev_d) == 10 and len(t_cur_d) == 10:
                            try:
                                gap_days = (date.fromisoformat(t_cur_d) - date.fromisoformat(t_prev_d)).days
                            except Exception:
                                gap_days = 0
                        if ret_match or gap_days > 0:
                            _cand_splits.append((ret_match, hub_match, gap_days, idx_sp))
                    if _cand_splits:
                        _cand_splits.sort(reverse=True)
                        best_sp = _cand_splits[0][3]
                        return [list(norm_lgs[:best_sp]), list(norm_lgs[best_sp:])]
            return [norm_lgs]
        return []

    if not base_origins_q or not base_dests_q:
        agg_o: list[str] = []
        agg_d: list[str] = []
        for b_bvp in (bvp_meta.get("google_flights_batches") or []):
            if not isinstance(b_bvp, dict):
                continue
            for code_o in _norm_ap_list(b_bvp.get("origins") or []):
                if code_o not in agg_o:
                    agg_o.append(code_o)
            for code_d in _norm_ap_list(b_bvp.get("destinations") or []):
                if code_d not in agg_d:
                    agg_d.append(code_d)
        if not base_origins_q and agg_o:
            base_origins_q = agg_o
        if not base_dests_q and agg_d:
            base_dests_q = agg_d
    if not base_origins_q or not base_dests_q:
        inf_o: list[str] = []
        inf_d: list[str] = []
        for it_inf in all_its:
            lgs_i = _extract_all_leg_segs(it_inf)
            if not lgs_i:
                continue
            s0_i = lgs_i[0][0]
            sl_i = lgs_i[0][-1]
            oa = normalize_airport_alias(str(s0_i.get("dep_iata") or s0_i.get("origin") or s0_i.get("from") or "").strip().upper())
            da = normalize_airport_alias(str(sl_i.get("arr_iata") or sl_i.get("dest") or sl_i.get("destination") or sl_i.get("to") or "").strip().upper())
            if oa and oa not in inf_o:
                inf_o.append(oa)
            if da and da not in inf_d:
                inf_d.append(da)
        if not base_origins_q:
            base_origins_q = inf_o
        if not base_dests_q:
            base_dests_q = inf_d

    cabin = str(q_meta.get("cabin") or "ECONOMY").strip().upper() or "ECONOMY"
    adults = max(1, int(q_meta.get("adults") or 1))
    curr = str(q_meta.get("currency") or "CNY").strip().upper() or "CNY"
    max_stops_q = q_meta.get("max_stops")
    try:
        max_stops_limit = int(max_stops_q) if (max_stops_q is not None and not isinstance(max_stops_q, bool)) else None
    except Exception:
        max_stops_limit = None
    allowed_airlines_q = {
        str(a).strip().upper()
        for a in (q_meta.get("airlines") or [])
        if str(a).strip()
    }

    rt_date_pairs = (
        [(d_s, r_s) for d_s in dep_dates_sorted for r_s in ret_dates_sorted if r_s >= d_s]
        if ret_start
        else []
    )
    rt_date_pair_set = set(rt_date_pairs)
    win_days = max(1, len(dep_dates_sorted))
    views_per_hub = len(rt_date_pairs) if ret_start else win_days

    if "is_reverse_region" in q_meta and isinstance(q_meta.get("is_reverse_region"), bool):
        is_rev = bool(q_meta["is_reverse_region"])
    else:
        is_rev = _is_reverse_regional_pool(base_origins_q, base_dests_q)

    raw_pool = list(base_origins_q if is_rev else base_dests_q)
    anchor_pool = list(base_dests_q if is_rev else base_origins_q)
    allowed_anchor_pool = set(anchor_pool) | (dest_gw_added if is_rev else orig_gw_added)
    diagnostics: list[str] = []
    if not anchor_pool:
        diagnostics.append("ANCHOR_POOL_UNDETERMINED")
    if ret_start and not rt_date_pairs:
        diagnostics.append("NO_VALID_DATE_PAIRS")
    anchor_targets = _distinct_anchor_trip_targets(anchor_pool)
    ap_to_anchor_target: dict[str, tuple[str, str, list[str]]] = {}
    for a_lbl, a_code, a_mems in anchor_targets:
        ordered_m = [ap for ap in anchor_pool if ap in a_mems] or sorted(a_mems)
        for m_ap in a_mems:
            ap_to_anchor_target[m_ap] = (a_lbl, a_code, ordered_m)
    anchor_city_label = (anchor_targets[0][0] if anchor_targets else (_radar_origin_label(anchor_pool) or (anchor_pool[0] if anchor_pool else "")))
    anchor_trip_code = (anchor_targets[0][1] if anchor_targets else (_trip_com_metro_code(anchor_pool) or (anchor_pool[0] if anchor_pool else "")))
    allowed_date_set = set(dep_dates_sorted)
    allowed_ret_date_set = set(ret_dates_sorted)

    dep_after_s = str(q_meta.get("depart_after_local") or "").strip()
    dep_after_tz = str(q_meta.get("depart_after_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    dep_cut_utc = None
    if dep_after_s:
        try:
            dep_cut_utc = parse_dt_to_utc(dep_after_s, dep_after_tz)
        except Exception:
            dep_cut_utc = None

    arr_before_s = str(q_meta.get("arrive_before_local") or "").strip()
    arr_before_tz = str(q_meta.get("arrive_before_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    arr_cut_utc = None
    if arr_before_s:
        try:
            arr_cut_utc = parse_dt_to_utc(arr_before_s, arr_before_tz)
        except Exception:
            arr_cut_utc = None

    _NON_RANKING_TIERS = frozenset({"INDICATIVE", "NOT_VERIFIED", "CACHE_ESTIMATE", "STATIC_START_FROM"})

    def _fx_rate_dec(ccy_code: str) -> Decimal | None:
        c_u = str(ccy_code or "").strip().upper()
        if c_u in ("CNY", "RMB"):
            return Decimal("1")
        if isinstance(fx_rates_map, dict) and c_u in fx_rates_map:
            rv = fx_rates_map[c_u]
            if isinstance(rv, dict):
                rv = rv.get("rate_to_cny") or rv.get("rate")
            try:
                rd = Decimal(str(rv))
                if rd > 0:
                    return rd
            except Exception:
                pass
        approx_v = _SHORTLIST_APPROX_TO_CNY.get(c_u)
        if approx_v is not None:
            return Decimal(str(approx_v))
        return None

    def _est_cny_item(it_x: dict[str, Any]) -> tuple[Decimal | None, str]:
        tks = it_x.get("tickets")
        if isinstance(tks, list) and tks:
            tot = Decimal("0")
            for tk in tks:
                if not isinstance(tk, dict):
                    continue
                vt = str(tk.get("verification_tier") or "").strip().upper()
                if vt in _NON_RANKING_TIERS:
                    return None, "INDICATIVE"
                pv = tk.get("price_orig") if tk.get("price_orig") is not None else tk.get("price")
                ccy = str(tk.get("currency") or "").strip().upper()
                if not ccy:
                    return None, "MISSING_CURRENCY"
                try:
                    p_dec = Decimal(str(pv).replace(",", "").strip())
                except (InvalidOperation, ValueError, TypeError):
                    return None, "INVALID_PRICE"
                if not p_dec.is_finite() or p_dec <= 0:
                    return None, "INVALID_PRICE"
                mf_raw = tk.get("mandatory_fee_orig")
                mf_dec = Decimal("0")
                if mf_raw is not None and str(mf_raw).strip() != "":
                    try:
                        mf_dec = Decimal(str(mf_raw).replace(",", "").strip())
                        if not mf_dec.is_finite() or mf_dec < 0:
                            return None, "INVALID_FEE"
                    except (InvalidOperation, ValueError, TypeError):
                        return None, "INVALID_FEE"
                rate = _fx_rate_dec(ccy)
                if rate is None:
                    return None, f"UNKNOWN_CURRENCY:{ccy}"
                tot += (p_dec + mf_dec) * rate
            return (tot, "") if tot > 0 else (None, "INVALID_PRICE")
        vt0 = str(it_x.get("verification_tier") or "").strip().upper()
        if vt0 in _NON_RANKING_TIERS:
            return None, "INDICATIVE"
        pv0 = it_x.get("price_orig") if it_x.get("price_orig") is not None else it_x.get("price")
        if pv0 is not None:
            ccy0 = str(it_x.get("currency") or "").strip().upper()
            if not ccy0:
                return None, "MISSING_CURRENCY"
            try:
                p_dec0 = Decimal(str(pv0).replace(",", "").strip())
            except (InvalidOperation, ValueError, TypeError):
                return None, "INVALID_PRICE"
            if not p_dec0.is_finite() or p_dec0 <= 0:
                return None, "INVALID_PRICE"
            mf0_raw = it_x.get("mandatory_fee_orig")
            mf0_dec = Decimal("0")
            if mf0_raw is not None and str(mf0_raw).strip() != "":
                try:
                    mf0_dec = Decimal(str(mf0_raw).replace(",", "").strip())
                    if not mf0_dec.is_finite() or mf0_dec < 0:
                        return None, "INVALID_FEE"
                except (InvalidOperation, ValueError, TypeError):
                    return None, "INVALID_FEE"
            rate0 = _fx_rate_dec(ccy0)
            if rate0 is None:
                return None, f"UNKNOWN_CURRENCY:{ccy0}"
            return (p_dec0 + mf0_dec) * rate0, ""
        return None, "INVALID_PRICE"

    def _same_metro_or_iata(ap1: str, ap2: str) -> bool:
        a1, a2 = str(ap1 or "").strip().upper(), str(ap2 or "").strip().upper()
        if not a1 or not a2:
            return False
        if a1 == a2:
            return True
        for _mn, mems in _METRO_CITY_GROUPS:
            if a1 in mems and a2 in mems:
                return True
        return False

    def _add_gw_lead(gw_code: str, hub_code: str, route_txt: str, b_dt_g: str, b_rt_g: str | None, est_v: float, u_g: str) -> None:
        gk = (gw_code, hub_code, route_txt, b_dt_g, b_rt_g or "")
        est_r = round(float(est_v), 2)
        if gk in seen_gw_lead_keys:
            for existing_g in gateway_trip_com_leads:
                if (
                    existing_g.get("gateway") == gw_code
                    and existing_g.get("hub") == hub_code
                    and existing_g.get("route") == route_txt
                    and existing_g.get("best_date") == b_dt_g
                    and (existing_g.get("best_return_date") or "") == (b_rt_g or "")
                ):
                    if est_r < float(existing_g.get("est_cny") or 1e12):
                        existing_g["est_cny"] = est_r
                        existing_g["trip_com_url"] = u_g
                    break
            return
        seen_gw_lead_keys.add(gk)
        rec_g: dict[str, Any] = {
            "gateway": gw_code,
            "hub": hub_code,
            "route": route_txt,
            "best_date": b_dt_g,
            "est_cny": est_r,
            "trip_com_url": u_g,
        }
        if b_rt_g:
            rec_g["best_return_date"] = b_rt_g
        gateway_trip_com_leads.append(rec_g)

    def _add_ow_lead(hub_code: str, route_txt: str, dep_d_l: str, est_v: float, reason_l: str, u_l: str) -> None:
        ok = (hub_code, route_txt, dep_d_l)
        if ok in seen_ow_lead_keys:
            return
        seen_ow_lead_keys.add(ok)
        oneway_only_leads.append({
            "hub": hub_code,
            "route": route_txt,
            "dep_date": dep_d_l,
            "est_cny": round(float(est_v), 2),
            "reason": reason_l,
            "trip_com_url": u_l,
        })

    for p_src in payload_sources:
        for gw_sum in (p_src.get("nearby_gateway_summary") or []):
            if not isinstance(gw_sum, dict):
                continue
            lh_b = gw_sum.get("long_haul_best") if isinstance(gw_sum.get("long_haul_best"), dict) else None
            if not lh_b:
                continue
            gw_ap = normalize_airport_alias(str(gw_sum.get("gateway") or "").strip().upper())
            lh_o = normalize_airport_alias(str(lh_b.get("origin") or "").strip().upper())
            lh_d = normalize_airport_alias(str(lh_b.get("dest") or lh_b.get("destination") or "").strip().upper())
            lh_dt = str(lh_b.get("dep_local") or "")[:10] or dep_start
            lh_cny = lh_b.get("approx_cny")
            if not gw_ap or not lh_o or not lh_d or lh_cny is None:
                continue
            try:
                lh_est = float(lh_cny)
            except Exception:
                continue
            if lh_est <= 0:
                continue
            hub_gw = lh_o if lh_d == gw_ap else lh_d
            u_gw = build_trip_com_search_url(lh_o, lh_d, lh_dt, return_date=None, cabin=cabin, adults=adults, currency=curr)
            _add_gw_lead(gw_ap, hub_gw, f"{lh_o}->{lh_d}", lh_dt, None, lh_est, u_gw)

    pair_best_price: dict[tuple[str, str], Decimal] = {}
    pair_best_date: dict[tuple[str, str], str] = {}
    pair_best_ret_date: dict[tuple[str, str], str] = {}
    pair_best_trunk: dict[tuple[str, str], str] = {}
    pair_best_sources: dict[tuple[str, str], set[str]] = {}
    hub_best_price: dict[str, Decimal] = {}
    hub_best_date: dict[str, str] = {}
    hub_best_ret_date: dict[str, str] = {}
    hub_best_trunk: dict[str, str] = {}
    hub_best_sources: dict[str, set[str]] = {}
    indicative_only_leads: list[str] = []
    unpriced_unknown_currency_hubs: list[str] = []
    unpriced_missing_currency_hubs: list[str] = []
    anchor_set = set(anchor_pool)

    for it_x in all_its:
        all_leg_segs = _extract_all_leg_segs(it_x)
        if not all_leg_segs:
            continue
        out_segs = all_leg_segs[0]
        final_segs = all_leg_segs[-1]
        if max_stops_limit is not None and any((len(l_s) - 1) > max_stops_limit for l_s in all_leg_segs):
            continue
        if allowed_airlines_q:
            seg_carriers = {
                re.sub(r"[^A-Z0-9]", "", str(sg.get("operating_flight_no") or sg.get("airline") or "").upper())[:2]
                for lg_s in all_leg_segs
                for sg in lg_s
            } - {""}
            if seg_carriers and not (seg_carriers & allowed_airlines_q):
                continue
        s0, s_out_last = out_segs[0], out_segs[-1]
        s_final_last = final_segs[-1]
        dep_ap = normalize_airport_alias(str(s0.get("dep_iata") or "").strip().upper())
        arr_ap = normalize_airport_alias(str(s_out_last.get("arr_iata") or "").strip().upper())
        final_arr_ap = normalize_airport_alias(str(s_final_last.get("arr_iata") or "").strip().upper())
        dep_ts = str(s0.get("dep_local") or "").strip()
        final_arr_ts = str(s_final_last.get("arr_local") or "").strip()
        dep_ts_loc = compose_shorthand_local_iso(dep_ts, "", iata=dep_ap) or dep_ts
        dep_dt = dep_ts_loc[:10]
        ret_dt = ""
        if len(all_leg_segs) >= 2 and all_leg_segs[1]:
            ret_s0 = all_leg_segs[1][0]
            ret_dep_ap = normalize_airport_alias(str(ret_s0.get("dep_iata") or "").strip().upper())
            ret_ts_raw = str(ret_s0.get("dep_local") or "").strip()
            ret_ts_loc = compose_shorthand_local_iso(ret_ts_raw, "", iata=ret_dep_ap) or ret_ts_raw
            ret_dt = ret_ts_loc[:10]
        from_ow_bucket = str(it_x.get("_from_oneway_bucket") or "")
        is_inbound_ow_bucket = from_ow_bucket in ("inbound_oneways", "return_oneways")
        if is_inbound_ow_bucket:
            if allowed_ret_date_set and len(dep_dt) == 10 and dep_dt not in allowed_ret_date_set:
                continue
        else:
            if allowed_date_set and len(dep_dt) == 10 and dep_dt not in allowed_date_set:
                continue
        if ret_start and len(all_leg_segs) >= 2:
            if not rt_date_pair_set:
                continue
            if len(dep_dt) == 10 and len(ret_dt) == 10 and (dep_dt, ret_dt) not in rt_date_pair_set:
                continue
            if allowed_ret_date_set and len(ret_dt) == 10 and ret_dt not in allowed_ret_date_set:
                continue
        if dep_cut_utc is not None and dep_ts and not is_inbound_ow_bucket:
            try:
                d_tz = str(s0.get("dep_tz") or "").strip() or (airport_tz(dep_ap) if dep_ap else None) or dep_after_tz
                if parse_dt_to_utc(dep_ts, d_tz) < dep_cut_utc:
                    continue
            except Exception:
                pass
        if arr_cut_utc is not None and final_arr_ts and (not from_ow_bucket or is_inbound_ow_bucket or not ret_start):
            try:
                a_tz = str(s_final_last.get("arr_tz") or "").strip() or (airport_tz(final_arr_ap) if final_arr_ap else None) or arr_before_tz
                if parse_dt_to_utc(final_arr_ts, a_tz) >= arr_cut_utc:
                    continue
            except Exception:
                pass

        if is_inbound_ow_bucket:
            fixed_end = dep_ap if is_rev else arr_ap
            hub_c = arr_ap if is_rev else dep_ap
        else:
            fixed_end = arr_ap if is_rev else dep_ap
            hub_c = dep_ap if is_rev else arr_ap
        if allowed_anchor_pool and fixed_end and fixed_end not in allowed_anchor_pool:
            continue
        if not hub_c or hub_c in anchor_set:
            continue
        est, skip_r = _est_cny_item(it_x)
        if est is None:
            if skip_r == "INDICATIVE" and hub_c not in indicative_only_leads:
                indicative_only_leads.append(hub_c)
            elif skip_r == "MISSING_CURRENCY" and hub_c not in unpriced_missing_currency_hubs:
                unpriced_missing_currency_hubs.append(hub_c)
            elif skip_r.startswith("UNKNOWN_CURRENCY:") and f"{hub_c}({skip_r.split(':', 1)[1]})" not in unpriced_unknown_currency_hubs:
                unpriced_unknown_currency_hubs.append(f"{hub_c}({skip_r.split(':', 1)[1]})")
            continue

        if ret_start and len(all_leg_segs) < 2:
            u_ow = build_trip_com_search_url(dep_ap, arr_ap, dep_dt or dep_start, return_date=None, cabin=cabin, adults=adults, currency=curr)
            reason_ow = (
                "UNPAIRED_OUTBOUND_LEAD"
                if it_x.get("_from_outbound_lead")
                else ("OPEN_JAW_ONEWAY_LEAD" if from_ow_bucket else "ONE_WAY_QUOTE_ON_ROUND_TRIP_QUERY")
            )
            if anchor_set and fixed_end and fixed_end not in anchor_set:
                _add_gw_lead(fixed_end, hub_c, f"{dep_ap}->{arr_ap}", dep_dt or dep_start, None, float(est), u_ow)
            else:
                _add_ow_lead(hub_c, f"{dep_ap}->{arr_ap}", dep_dt or dep_start, float(est), reason_ow, u_ow)
            continue

        if ret_start and len(all_leg_segs) >= 2:
            ret_segs_chk = all_leg_segs[1]
            r_dep_ap = normalize_airport_alias(str(ret_segs_chk[0].get("dep_iata") or "").strip().upper())
            r_arr_ap = normalize_airport_alias(str(ret_segs_chk[-1].get("arr_iata") or "").strip().upper())
            ret_fixed_end = r_dep_ap if is_rev else r_arr_ap
            ret_hub_c = r_arr_ap if is_rev else r_dep_ap
            if allowed_anchor_pool and ret_fixed_end and ret_fixed_end not in allowed_anchor_pool:
                continue
            out_is_gw = bool(anchor_set and fixed_end and fixed_end not in anchor_set)
            ret_is_gw = bool(anchor_set and ret_fixed_end and ret_fixed_end not in anchor_set)
            if out_is_gw or ret_is_gw:
                gw_code_rt = fixed_end if out_is_gw else ret_fixed_end
                route_rt_g = f"{dep_ap}->{arr_ap} // {r_dep_ap}->{r_arr_ap}"
                if out_is_gw and ret_is_gw and _same_metro_or_iata(fixed_end, ret_fixed_end) and _same_metro_or_iata(hub_c, ret_hub_c):
                    u_gw_leg = build_trip_com_search_url(
                        dep_ap,
                        arr_ap,
                        dep_dt or dep_start,
                        return_date=ret_dt or ret_start,
                        cabin=cabin,
                        adults=adults,
                        currency=curr,
                    )
                elif out_is_gw:
                    u_gw_leg = build_trip_com_search_url(
                        dep_ap,
                        arr_ap,
                        dep_dt or dep_start,
                        return_date=None,
                        cabin=cabin,
                        adults=adults,
                        currency=curr,
                    )
                else:
                    u_gw_leg = build_trip_com_search_url(
                        r_dep_ap,
                        r_arr_ap,
                        ret_dt or ret_start,
                        return_date=None,
                        cabin=cabin,
                        adults=adults,
                        currency=curr,
                    )
                _add_gw_lead(gw_code_rt, hub_c, route_rt_g, dep_dt or dep_start, ret_dt or ret_start, float(est), u_gw_leg)
                continue
            if hub_c and ret_hub_c and not _same_metro_or_iata(hub_c, ret_hub_c):
                u_oj_out = build_trip_com_search_url(dep_ap, arr_ap, dep_dt or dep_start, return_date=None, cabin=cabin, adults=adults, currency=curr)
                _add_ow_lead(
                    f"{hub_c}/{ret_hub_c}",
                    f"{dep_ap}->{arr_ap} // {r_dep_ap}->{r_arr_ap}",
                    f"{dep_dt}..{ret_dt}" if (dep_dt and ret_dt) else (dep_dt or dep_start),
                    float(est),
                    "ASYMMETRIC_OPEN_JAW_ROUND_TRIP",
                    u_oj_out,
                )
                continue
            if fixed_end and ret_fixed_end and not _same_metro_or_iata(fixed_end, ret_fixed_end):
                u_oj_f = build_trip_com_search_url(dep_ap, arr_ap, dep_dt or dep_start, return_date=None, cabin=cabin, adults=adults, currency=curr)
                _add_ow_lead(
                    hub_c,
                    f"{dep_ap}->{arr_ap} // {r_dep_ap}->{r_arr_ap}",
                    f"{dep_dt}..{ret_dt}" if (dep_dt and ret_dt) else (dep_dt or dep_start),
                    float(est),
                    "ASYMMETRIC_FIXED_ANCHOR_ROUND_TRIP",
                    u_oj_f,
                )
                continue

        if anchor_set and fixed_end and fixed_end not in anchor_set:
            gw_u = (
                build_trip_com_search_url(hub_c, fixed_end, dep_dt or dep_start, return_date=ret_dt or ret_start, cabin=cabin, adults=adults, currency=curr)
                if is_rev
                else build_trip_com_search_url(fixed_end, hub_c, dep_dt or dep_start, return_date=ret_dt or ret_start, cabin=cabin, adults=adults, currency=curr)
            )
            rt_lbl_g = f"{hub_c}<->{fixed_end}" if (is_rev and ret_start) else (f"{hub_c}->{fixed_end}" if is_rev else (f"{fixed_end}<->{hub_c}" if ret_start else f"{fixed_end}->{hub_c}"))
            _add_gw_lead(fixed_end, hub_c, rt_lbl_g, dep_dt or dep_start, (ret_dt or ret_start) if ret_start else None, float(est), gw_u)
            continue

        _, item_anchor_code, _ = ap_to_anchor_target.get(fixed_end, (anchor_city_label, anchor_trip_code or fixed_end, list(anchor_pool)))
        pair_key = (item_anchor_code, hub_c)
        slr = str(((it_x.get("tickets") or [{}])[0]).get("seller") if isinstance(it_x.get("tickets"), list) and it_x.get("tickets") else (it_x.get("seller") or it_x.get("provider") or "")).strip()
        if slr:
            hub_best_sources.setdefault(hub_c, set()).add(slr)
            pair_best_sources.setdefault(pair_key, set()).add(slr)
        if pair_key not in pair_best_price or est < pair_best_price[pair_key]:
            pair_best_price[pair_key] = est
            if len(dep_dt) == 10:
                pair_best_date[pair_key] = dep_dt
            if len(ret_dt) == 10:
                pair_best_ret_date[pair_key] = ret_dt
            tk_sig_p = _extract_longest_trunk_sig(out_segs, reverse=is_rev)
            if tk_sig_p:
                pair_best_trunk[pair_key] = tk_sig_p
        if hub_c not in hub_best_price or est < hub_best_price[hub_c]:
            hub_best_price[hub_c] = est
            if len(dep_dt) == 10:
                hub_best_date[hub_c] = dep_dt
            if len(ret_dt) == 10:
                hub_best_ret_date[hub_c] = ret_dt
            tk_sig = _extract_longest_trunk_sig(out_segs, reverse=is_rev)
            if tk_sig:
                hub_best_trunk[hub_c] = tk_sig

    ranked_pool = [h for h, _ in sorted(hub_best_price.items(), key=lambda kv: (kv[1], kv[0]))]
    for h_raw in raw_pool:
        if h_raw and h_raw not in ranked_pool and h_raw not in anchor_set:
            ranked_pool.append(h_raw)

    q_explicit_hubs = _norm_ap_list(q_meta.get("explicit_origins" if is_rev else "explicit_destinations") or [])
    explicit_list: list[str] = []
    for h_inc in list(q_explicit_hubs) + list(explicit_include_hubs or []):
        h_u = normalize_airport_alias(str(h_inc).strip().upper()) or str(h_inc).strip().upper()
        if re.fullmatch(r"[A-Z]{3}", h_u) and h_u not in anchor_set and h_u not in explicit_list:
            explicit_list.append(h_u)
            if h_u not in ranked_pool:
                ranked_pool.append(h_u)
    explicit_set = set(explicit_list)

    eligible_pool, excluded_lcc = filter_trip_com_eligible_hubs(
        ranked_pool, raw_pool or ranked_pool, explicit_hubs=explicit_set
    )
    if ret_start and not rt_date_pairs:
        eff_cap = 0
        selected, priority_reason = [], {}
        unselected_priced = [h for h in eligible_pool if h in hub_best_price]
        unselected_explicit = [h for h in eligible_pool if h in explicit_set]
    else:
        eff_cap = compute_trip_com_hub_cap(len(eligible_pool), max(1, views_per_hub), max_hubs=eff_max_hubs, max_views=eff_max_views)
        selected, priority_reason, unselected_priced, unselected_explicit = _select_post_gf_trip_hubs(
            eligible_pool,
            raw_pool or ranked_pool,
            hub_best_trunk,
            eff_cap,
            priced_hubs=set(hub_best_price.keys()),
            explicit_hubs=explicit_set,
            max_noncore_per_trunk=3,
        )
        if eff_cap == 0 and eligible_pool and views_per_hub > eff_max_views:
            diagnostics.append(
                f"BUDGET_OVERFLOW_VIEWS_PER_HUB({views_per_hub}>{eff_max_views}):reduce_window_or_use_branch_and_bound_dates"
            )

    w_sz = max(1, min(4, int(wave_size or 4)))
    expand_ow_dates = (not ret_start) and (2 <= len(dep_dates_sorted) <= 16)
    expand_rt_pairs = bool(ret_start and 2 <= len(rt_date_pairs) <= 16)
    schedule: list[dict[str, Any]] = []
    generated_url_count = 0
    anchor_code_to_meta = {
        a_code: (a_lbl, [ap for ap in anchor_pool if ap in a_mems] or sorted(a_mems))
        for a_lbl, a_code, a_mems in anchor_targets
    }

    scheduled_pairs: list[tuple[str, str]] = []
    max_pair_slots = (eff_max_views // max(1, views_per_hub)) if (views_per_hub > 0 and eff_cap > 0) else 0
    if len(anchor_targets) > 1 and max_pair_slots > 0:
        selected_set_s = set(selected)
        priced_pairs_by_hub: dict[str, list[tuple[str, str]]] = {}
        for pk in sorted([pk for pk in pair_best_price.keys() if pk[1] in selected_set_s], key=lambda pk: (pair_best_price[pk], pk[0])):
            priced_pairs_by_hub.setdefault(pk[1], []).append(pk)
        for h in selected:
            if len(scheduled_pairs) >= max_pair_slots:
                break
            best_pks = priced_pairs_by_hub.get(h) or []
            if best_pks:
                scheduled_pairs.append(best_pks[0])
            else:
                scheduled_pairs.append((anchor_trip_code, h))
        scheduled_pair_set = set(scheduled_pairs)
        secondary_pks = sorted(
            [pk for pk in pair_best_price.keys() if pk[1] in selected_set_s and pk not in scheduled_pair_set],
            key=lambda pk: (pair_best_price[pk], pk[1], pk[0]),
        )
        for pk in secondary_pks:
            if len(scheduled_pairs) >= max_pair_slots:
                break
            scheduled_pairs.append(pk)
            scheduled_pair_set.add(pk)
        actual_sched_hubs = {pk[1] for pk in scheduled_pairs}
        for h_ex in selected:
            if h_ex not in actual_sched_hubs:
                if h_ex in explicit_set and h_ex not in unselected_explicit:
                    unselected_explicit.append(h_ex)
                if h_ex in hub_best_price and h_ex not in unselected_priced:
                    unselected_priced.append(h_ex)
        for pk in secondary_pks:
            if pk not in scheduled_pair_set:
                lbl_ov = f"{pk[0]}->{pk[1]}" if not is_rev else f"{pk[1]}->{pk[0]}"
                if lbl_ov not in unselected_priced:
                    unselected_priced.append(lbl_ov)
    else:
        scheduled_pairs = [(anchor_trip_code, h) for h in selected]
    actual_distinct_hubs_count = len({pk[1] for pk in scheduled_pairs})

    for idx_s, (row_anc_code, h) in enumerate(scheduled_pairs):
        row_anc_lbl, row_anc_iatas = anchor_code_to_meta.get(row_anc_code, (anchor_city_label or row_anc_code, list(anchor_pool)))
        pk = (row_anc_code, h)
        b_dt = pair_best_date.get(pk) or hub_best_date.get(h) or (dep_dates_sorted[0] if dep_dates_sorted else dep_start)
        b_rt = (pair_best_ret_date.get(pk) or hub_best_ret_date.get(h) or (ret_dates_sorted[0] if ret_dates_sorted else ret_start)) if ret_start else None
        if b_rt and b_dt and b_rt < b_dt and rt_date_pairs:
            b_dt, b_rt = rt_date_pairs[0]
        if is_rev:
            route_s = f"{h}<->{row_anc_lbl}" if b_rt else f"{h}->{row_anc_lbl}"
            t_url = build_trip_com_search_url(h, row_anc_code, b_dt, return_date=b_rt, cabin=cabin, adults=adults, currency=curr) if row_anc_code else ""
            if expand_ow_dates and row_anc_code:
                by_d = {d_s: build_trip_com_search_url(h, row_anc_code, d_s, return_date=None, cabin=cabin, adults=adults, currency=curr) for d_s in dep_dates_sorted}
            elif expand_rt_pairs and row_anc_code:
                by_d = {f"{d_s}..{r_s}": build_trip_com_search_url(h, row_anc_code, d_s, return_date=r_s, cabin=cabin, adults=adults, currency=curr) for d_s, r_s in rt_date_pairs}
            else:
                by_d = {}
        else:
            route_s = f"{row_anc_lbl}<->{h}" if b_rt else f"{row_anc_lbl}->{h}"
            t_url = build_trip_com_search_url(row_anc_code, h, b_dt, return_date=b_rt, cabin=cabin, adults=adults, currency=curr) if row_anc_code else ""
            if expand_ow_dates and row_anc_code:
                by_d = {d_s: build_trip_com_search_url(row_anc_code, h, d_s, return_date=None, cabin=cabin, adults=adults, currency=curr) for d_s in dep_dates_sorted}
            elif expand_rt_pairs and row_anc_code:
                by_d = {f"{d_s}..{r_s}": build_trip_com_search_url(row_anc_code, h, d_s, return_date=r_s, cabin=cabin, adults=adults, currency=curr) for d_s, r_s in rt_date_pairs}
            else:
                by_d = {}
        generated_url_count += len(by_d) if by_d else (1 if t_url else 0)
        best_p_row = pair_best_price.get(pk) if pk in pair_best_price else (hub_best_price.get(h) if len(anchor_targets) <= 1 else None)
        srcs_row = pair_best_sources.get(pk) or (hub_best_sources.get(h) if len(anchor_targets) <= 1 else set()) or set()
        rec_s: dict[str, Any] = {
            "hub": h,
            "direction_side": "origins" if is_rev else "destinations",
            "anchor_trip_code": row_anc_code,
            "anchor_iatas": list(row_anc_iatas),
            "route": route_s,
            "stage": "POST_GF_TARGETED",
            "priority_tier": priority_reason.get(h, "TOP30_CORE"),
            "wave": (idx_s // w_sz) + 1,
            "best_est_cny": round(float(best_p_row), 2) if best_p_row is not None else None,
            "best_date": b_dt,
            **({"best_return_date": b_rt} if b_rt else {}),
            "seen_sources": sorted(srcs_row),
            "trip_com_url": t_url,
            "action": "READ_PRICE_AND_BAGGAGE_ONLY_NO_CHECKOUT",
        }
        if by_d:
            rec_s["trip_com_urls_by_date"] = by_d
        schedule.append(rec_s)

    return {
        "execution_stage": "POST_GF_TARGETED",
        "direction_side": "origins" if is_rev else "destinations",
        "anchor_pool": anchor_pool,
        "window_days": win_days,
        "views_per_hub": views_per_hub,
        "departure_dates": dep_dates_sorted,
        **({"return_dates": ret_dates_sorted, "date_pairs_count": len(rt_date_pairs)} if ret_start else {}),
        "max_hubs": eff_max_hubs,
        "max_views": eff_max_views,
        "effective_hub_cap": eff_cap,
        "selected_hubs_count": actual_distinct_hubs_count,
        "scheduled_rows_count": len(schedule),
        "total_planned_views": len(schedule) * views_per_hub,
        "generated_url_count": generated_url_count,
        "branch_and_bound_required": bool(views_per_hub > 16),
        "waves_count": (len(schedule) + w_sz - 1) // w_sz if schedule else 0,
        "excluded_secondary_lcc_hubs": excluded_lcc,
        "unselected_priced_candidates": unselected_priced,
        "unselected_explicit_hubs": unselected_explicit,
        "indicative_only_leads": indicative_only_leads,
        "unpriced_unknown_currency_hubs": unpriced_unknown_currency_hubs,
        "unpriced_missing_currency_hubs": unpriced_missing_currency_hubs,
        **({"oneway_only_leads": oneway_only_leads} if oneway_only_leads else {}),
        **({"gateway_trip_com_leads": gateway_trip_com_leads} if gateway_trip_com_leads else {}),
        **({"diagnostics": diagnostics} if diagnostics else {}),
        "trip_com_schedule": schedule,
    }


def search_flights_concurrent(
    origin: str,
    destination: str,
    departure_date: str,
    *,
    return_date: str | None = None,
    providers: str | list[str] | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    gf_currency: str | None = "auto",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    departure_flex_days: int = 0,
    return_flex_days: int = 0,
    checked_bags: int = 0,
    timeout: float = 18.0,
    max_results_per_provider: int = 20,
) -> dict[str, Any]:
    """Concurrently query Google Flights, Kiwi, Ryanair, and Wizz Air with zero API keys."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    curr = currency.strip().upper() or "CNY"
    prov_list = normalize_providers(providers)

    allowed_airlines = {a.strip().upper() for a in (airlines or []) if str(a).strip()}

    def _run_one(p: str) -> dict[str, Any]:
        if p == "google":
            return search_google_flights(
                orig, dest, departure_date,
                return_date=return_date, cabin=cabin, adults=adults, currency=curr,
                max_stops=max_stops, airlines=airlines, timeout=timeout, max_results=max_results_per_provider,
            )
        if p == "kiwi":
            return search_kiwi_direct(
                orig, dest, departure_date,
                return_date=return_date, cabin=cabin, adults=adults, currency=curr,
                departure_flex_days=departure_flex_days, return_flex_days=return_flex_days,
                max_stops=max_stops, airlines=airlines, checked_bags=checked_bags,
                timeout=timeout, max_results=max_results_per_provider,
            )
        if p == "ryanair":
            if allowed_airlines and not (allowed_airlines & {"FR", "RK", "RYANAIR"}):
                return {"provider": "Ryanair", "status": "NO_FARE", "method": "FILTERED_BY_AIRLINES", "itineraries": [], "calendar": []}
            if not (_is_eu_lcc_reachable(orig) and _is_eu_lcc_reachable(dest)):
                return {"provider": "Ryanair", "status": "NO_FARE", "method": "PRUNED_OUT_OF_LCC_NETWORK", "itineraries": [], "calendar": []}
            if max_stops is not None and max_stops < 0:
                return {"provider": "Ryanair", "status": "NO_FARE", "itineraries": [], "calendar": []}
            d0_ry = date.fromisoformat(departure_date[:10])
            ry_from = (d0_ry - timedelta(days=departure_flex_days)).isoformat() if departure_flex_days > 0 else departure_date
            ry_to = (d0_ry + timedelta(days=departure_flex_days)).isoformat() if departure_flex_days > 0 else departure_date
            ry_r_from = ry_r_to = None
            if return_date:
                rd0_ry = date.fromisoformat(return_date[:10])
                ry_r_from = (rd0_ry - timedelta(days=return_flex_days)).isoformat() if return_flex_days > 0 else return_date
                ry_r_to = (rd0_ry + timedelta(days=return_flex_days)).isoformat() if return_flex_days > 0 else return_date
            return search_ryanair_direct(
                orig, dest, ry_from,
                to_date=ry_to,
                return_from_date=ry_r_from,
                return_to_date=ry_r_to,
                adults=adults,
                currency=curr,
                timeout=timeout,
                max_results=max_results_per_provider,
            )
        if p == "wizzair":
            if allowed_airlines and not (allowed_airlines & {"W6", "W4", "W9", "5W", "WIZZAIR"}):
                return {"provider": "WizzAir", "status": "NO_FARE", "method": "FILTERED_BY_AIRLINES", "itineraries": [], "calendar": []}
            if not (_is_eu_lcc_reachable(orig) and _is_eu_lcc_reachable(dest)):
                return {"provider": "WizzAir", "status": "NO_FARE", "method": "PRUNED_OUT_OF_LCC_NETWORK", "itineraries": [], "calendar": []}
            d0_wz = date.fromisoformat(departure_date[:10])
            wz_from = (d0_wz - timedelta(days=departure_flex_days)).isoformat() if departure_flex_days > 0 else departure_date
            wz_to = (d0_wz + timedelta(days=departure_flex_days)).isoformat() if departure_flex_days > 0 else departure_date
            wz_allowed_d = (
                {(d0_wz + timedelta(days=off)).isoformat() for off in range(-departure_flex_days, departure_flex_days + 1)}
                if departure_flex_days > 0
                else None
            )
            wz_r_from = wz_r_to = None
            wz_allowed_r = None
            if return_date:
                rd0_wz = date.fromisoformat(return_date[:10])
                wz_r_from = (rd0_wz - timedelta(days=return_flex_days)).isoformat() if return_flex_days > 0 else return_date
                wz_r_to = (rd0_wz + timedelta(days=return_flex_days)).isoformat() if return_flex_days > 0 else return_date
                if return_flex_days > 0:
                    wz_allowed_r = {(rd0_wz + timedelta(days=off)).isoformat() for off in range(-return_flex_days, return_flex_days + 1)}
            return search_wizzair_direct(
                orig, dest, wz_from,
                to_date=wz_to,
                target_date=(None if wz_allowed_d is not None else departure_date),
                return_from_date=wz_r_from,
                return_to_date=wz_r_to,
                target_return_date=(None if wz_allowed_r is not None else return_date),
                allowed_dates=wz_allowed_d,
                allowed_return_dates=wz_allowed_r,
                adults=adults,
                timeout=timeout,
                max_results=max_results_per_provider,
            )
        return {"provider": p, "status": "FAILED", "itineraries": [], "error": f"Unknown provider {p}"}

    results_by_prov: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(prov_list)))) as pool:
        futs = {pool.submit(_run_one, p): p for p in prov_list}
        for fut in as_completed(futs):
            pname = futs[fut]
            try:
                results_by_prov[pname] = fut.result()
            except Exception as exc:
                results_by_prov[pname] = {
                    "provider": pname,
                    "status": "FAILED",
                    "itineraries": [],
                    "error": str(exc),
                }

    all_itineraries: list[dict[str, Any]] = []
    all_outbound_leads: list[dict[str, Any]] = []
    captcha_blocked_sources: set[str] = set()
    coverage: list[dict[str, Any]] = []
    provider_statuses: list[dict[str, Any]] = []
    raw_drift_signals: list[dict[str, Any]] = []
    price_insights: dict[str, Any] | None = None
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for pname in prov_list:
        res = results_by_prov.get(pname) or {"provider": pname, "status": "FAILED", "itineraries": []}
        prov_label = str(res.get("provider") or pname)
        its_raw = res.get("itineraries") or []
        its, extra_leads = _split_roundtrip_complete_and_leads(
            its_raw,
            is_roundtrip=bool(return_date),
            orig_pool=[orig] if orig else None,
            dest_pool=[dest] if dest else None,
            allowed_dep_dates=_date_window_set_rt(departure_date, None, int(departure_flex_days or 0)),
            allowed_ret_dates=_date_window_set_rt(return_date, None, int(return_flex_days or 0)) if return_date else None,
        )
        all_itineraries.extend(its)
        for ld_item in list(res.get("outbound_leads") or []) + extra_leads:
            if isinstance(ld_item, dict):
                ld_cp = dict(ld_item)
                ld_cp.setdefault("provider", prov_label)
                all_outbound_leads.append(ld_cp)
        res_st = str(res.get("status") or "FAILED").upper()
        if return_date and extra_leads and not its and res_st == "PRICED":
            res_st = "PARTIAL_OUTBOUND_ONLY"
        if res_st == "BLOCKED_BY_CAPTCHA":
            captcha_blocked_sources.add(prov_label.upper())
        if res.get("price_insights") and price_insights is None:
            price_insights = res["price_insights"]
        if isinstance(res.get("upstream_drift_signal"), dict):
            raw_drift_signals.append(res["upstream_drift_signal"])
        unit_key = f"{prov_label}|FAST|{orig}|{dest}|{departure_date}"
        for it in its:
            it.setdefault("coverage_unit", unit_key)
        cov_entry = {
            "unit_key": unit_key,
            "source": prov_label,
            "purchase_structure": "ROUND_TRIP" if return_date else "ONE_WAY",
            "dep_iata": orig,
            "dest_scope": dest,
            "date_cond": f"{departure_date}..{return_date}" if return_date else departure_date,
            "planned": 1,
            "attempted": 1,
            "status": res_st,
            "queried_at_utc": now_iso,
            "evidence": str(res.get("manual_url") or ""),
            "error_detail": str(res.get("error") or ""),
            "remediation": str(res.get("remediation") or ""),
        }
        coverage.append(cov_entry)
        provider_statuses.append(
            {
                "provider": prov_label,
                "status": cov_entry["status"],
                "method": res.get("method") or "",
                "count": len(its),
                "elapsed_seconds": res.get("elapsed_seconds"),
                "manual_url": res.get("manual_url") or "",
                "error": res.get("error") or "",
            }
        )

    # Sort combined list by (currency, raw price) when mixed currencies exist so FX-normalized ranking happens in ranking_engine
    currencies_seen = sorted({str((it.get("tickets") or [{}])[0].get("currency") or "").upper() for it in all_itineraries if it.get("tickets")})
    mixed_ccy = len(currencies_seen) > 1

    def _sort_price(it: dict[str, Any]) -> tuple[str, float]:
        try:
            tk = it["tickets"][0]
            ccy = str(tk.get("currency") or "")
            return (ccy if mixed_ccy else "", float(tk["price_orig"]))
        except Exception:
            return ("ZZZ", 1e12)

    all_itineraries.sort(key=_sort_price)
    raw_conc_records: list[dict[str, Any]] = []
    seen_conc_keys: set[str] = set()
    for it_c in all_itineraries:
        rec_c = _build_raw_search_record(
            legs=it_c.get("legs") or [],
            tickets=it_c.get("tickets") or [],
            record_type="ROUND_TRIP" if return_date else "ONE_WAY",
            direction="ROUND_TRIP" if return_date else "OUTBOUND",
            search_mode="hybrid",
            source=str(it_c.get("provider") or ((it_c.get("tickets") or [{}])[0].get("seller") or "")),
            status_note="INCLUDED",
            coverage_unit=str(it_c.get("coverage_unit") or ""),
        )
        if rec_c and rec_c["record_key"] not in seen_conc_keys:
            seen_conc_keys.add(rec_c["record_key"])
            raw_conc_records.append(rec_c)
    dep_win_c = _resolve_date_window(departure_date, flex_days=departure_flex_days, per_day=False)
    ret_win_c = _resolve_date_window(return_date, flex_days=return_flex_days, per_day=False) if return_date else None
    browser_plan = build_browser_verification_plan(
        origins=[orig],
        destinations=[dest],
        departure_date=dep_win_c["start"],
        return_date=ret_win_c["start"] if ret_win_c else None,
        departure_date_end=dep_win_c["end"] if dep_win_c["span_days"] > 1 else None,
        return_date_end=ret_win_c["end"] if (ret_win_c and ret_win_c["span_days"] > 1) else None,
        cabin=cabin,
        adults=adults,
        currency=curr,
        gf_currency=gf_currency,
        top_itineraries=all_itineraries,
        outbound_oneways=[],
        inbound_oneways=[],
        per_day_active=False,
        explicit_hubs={dest},
        captcha_blocked_sources=sorted(captcha_blocked_sources),
    )
    drift_alerts = _collect_drift_alerts(raw_drift_signals)
    res_conc: dict[str, Any] = {
        "run_utc": now_iso,
        "query": {
            "origin": orig,
            "destination": dest,
            "origins": [orig],
            "destinations": [dest],
            "explicit_origins": [orig],
            "explicit_destinations": [dest],
            "departure_date": dep_win_c["start"],
            "departure_date_end": dep_win_c["end"] if dep_win_c["span_days"] > 1 else None,
            "departure_window": dep_win_c["window_label"],
            "departure_flex_days": int(departure_flex_days or 0),
            "return_date": ret_win_c["start"] if ret_win_c else None,
            "return_date_end": ret_win_c["end"] if (ret_win_c and ret_win_c["span_days"] > 1) else None,
            "return_window": ret_win_c["window_label"] if ret_win_c else None,
            "return_flex_days": int(return_flex_days or 0) if return_date else 0,
            "per_day": False,
            "cabin": cabin.upper(),
            "adults": adults,
            "currency": curr,
            "gf_currency": _normalize_gf_currency(gf_currency, curr) or "AUTO",
            "max_stops": max_stops,
            "airlines": airlines or [],
            "providers": prov_list,
        },
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "provider_statuses": provider_statuses,
        "captcha_blocked_sources": sorted(captcha_blocked_sources),
        "price_insights": price_insights,
        "upstream_drift_alerts": drift_alerts,
        "currencies_seen": currencies_seen,
        "mixed_currencies": mixed_ccy,
        "itineraries_count": len(all_itineraries),
        "itineraries": all_itineraries,
        **({"outbound_leads": all_outbound_leads} if all_outbound_leads else {}),
        "raw_search_records_count": len(raw_conc_records),
        "raw_search_records": raw_conc_records,
        "coverage": coverage,
        "browser_verification_plan": browser_plan,
        "verification_note": (
            "Fast-search results are honestly marked DISCOVERED. "
            "Follow browser_verification_plan via local Chrome CDP (`verify-cdp --probe-only` -> `verify-cdp --plan ... --verify-l3`), "
            "or external real Chrome DevTools MCP fallback (`list_pages` + Allow + one-time ~30s Stage 2.0 dom_recipe.json lock under Model='inherit'; NO slow webview_browser fallback) -> "
            "Google Flights tfs= + post-GF targeted Trip.com dual-source cross-check -> decoupled L3 checkout verification BOOKING_CHECKED."
            + (" Note: multiple currencies returned; pass through query/ingest for unified official FX ranking." if mixed_ccy else "")
        ),
    }
    if drift_alerts:
        res_conc["upstream_drift_notice_zh"] = (
            "本次查票中顺带发现上游接口变动，请主动告知用户具体变化并询问是否需要更新适配（未获用户明确确认严禁改代码）。"
        )
        res_conc["upstream_drift_notice_en"] = (
            "Upstream interface change(s) detected during search. Proactively inform the user and ask whether to update (never modify code without explicit confirmation)."
        )
    return res_conc


def search_price_calendar(
    origin: str,
    destination: str,
    from_date: str,
    to_date: str,
    *,
    return_trip_days: int | None = None,
    providers: str | list[str] | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    timeout: float = 18.0,
    abort_events: dict[str, threading.Event] | None = None,
) -> dict[str, Any]:
    """Scan a multi-day date window concurrently across Google CalendarGraph, Ryanair, and Wizz Air."""
    t0 = time.perf_counter()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    curr = currency.strip().upper() or "CNY"
    req_provs = [p for p in normalize_providers(providers) if p in ("google", "ryanair", "wizzair")]
    if not req_provs:
        req_provs = ["google", "ryanair", "wizzair"]

    allowed_airlines = {a.strip().upper() for a in (airlines or []) if str(a).strip()}
    ev_map = abort_events or {}

    def _cal_one(p: str) -> dict[str, Any]:
        ab_ev = ev_map.get(p)
        if ab_ev is not None and ab_ev.is_set():
            p_lbl_ab = {"google": "Google_Flights", "ryanair": "Ryanair", "wizzair": "WizzAir"}.get(p, p)
            return {"provider": p_lbl_ab, "status": "BLOCKED_BY_CAPTCHA", "method": "SHARED_CIRCUIT_BREAKER", "calendar": [], "error": "Aborted by shared provider circuit-breaker"}
        if p == "google":
            return search_google_calendar(
                orig, dest, from_date, to_date,
                return_trip_days=return_trip_days, cabin=cabin, adults=adults, currency=curr,
                max_stops=max_stops, airlines=airlines, timeout=timeout, abort_event=ab_ev,
            )
        if p == "ryanair":
            if allowed_airlines and not (allowed_airlines & {"FR", "RK", "RYANAIR"}):
                return {"provider": "Ryanair", "status": "NO_FARE", "calendar": []}
            if not (_is_eu_lcc_reachable(orig) and _is_eu_lcc_reachable(dest)):
                return {"provider": "Ryanair", "status": "NO_FARE", "method": "PRUNED_OUT_OF_LCC_NETWORK", "calendar": []}
            ret_from = None
            ret_to = None
            if return_trip_days and int(return_trip_days) > 0:
                df = date.fromisoformat(from_date[:10])
                dt = date.fromisoformat(to_date[:10])
                ret_from = (df + timedelta(days=int(return_trip_days))).isoformat()
                ret_to = (dt + timedelta(days=int(return_trip_days))).isoformat()
            return search_ryanair_direct(
                orig, dest, from_date,
                to_date=to_date, return_from_date=ret_from, return_to_date=ret_to,
                adults=adults, currency=curr, timeout=timeout, max_results=60, abort_event=ab_ev,
            )
        if p == "wizzair":
            if allowed_airlines and not (allowed_airlines & {"W6", "W4", "W9", "5W", "WIZZAIR"}):
                return {"provider": "WizzAir", "status": "NO_FARE", "calendar": []}
            if not (_is_eu_lcc_reachable(orig) and _is_eu_lcc_reachable(dest)):
                return {"provider": "WizzAir", "status": "NO_FARE", "method": "PRUNED_OUT_OF_LCC_NETWORK", "calendar": []}
            ret_from = None
            ret_to = None
            if return_trip_days and int(return_trip_days) > 0:
                df = date.fromisoformat(from_date[:10])
                dt = date.fromisoformat(to_date[:10])
                ret_from = (df + timedelta(days=int(return_trip_days))).isoformat()
                ret_to = (dt + timedelta(days=int(return_trip_days))).isoformat()
            return search_wizzair_direct(
                orig, dest, from_date,
                to_date=to_date,
                target_date=None,
                return_from_date=ret_from,
                return_to_date=ret_to,
                return_trip_days=return_trip_days,
                adults=adults,
                timeout=timeout,
                max_results=60,
                abort_event=ab_ev,
            )
        return {"provider": p, "status": "FAILED", "calendar": []}

    raw_by_prov: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=len(req_provs)) as pool:
        futs = {pool.submit(_cal_one, p): p for p in req_provs}
        for fut in as_completed(futs):
            pname = futs[fut]
            try:
                raw_by_prov[pname] = fut.result()
            except Exception as exc:
                raw_by_prov[pname] = {"provider": pname, "status": "FAILED", "calendar": [], "error": str(exc)}

    all_pts: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    for pname in req_provs:
        r = raw_by_prov.get(pname) or {}
        pts = r.get("calendar") or []
        all_pts.extend(pts)
        statuses.append(
            {
                "provider": r.get("provider") or pname,
                "status": r.get("status") or "FAILED",
                "days_priced": len(pts),
                "elapsed_seconds": r.get("elapsed_seconds"),
                "manual_url": r.get("manual_url") or "",
                "error": r.get("error") or "",
            }
        )

    all_pts.sort(key=lambda x: (x["date"], x["currency"], x["price"]))
    cal_ccys = sorted({str(x.get("currency") or "").upper() for x in all_pts if x.get("currency")})
    cal_mixed = len(cal_ccys) > 1
    cheapest_by_currency: dict[str, list[dict[str, Any]]] = {}
    for ccy in cal_ccys:
        c_pts = [x for x in all_pts if str(x.get("currency") or "").upper() == ccy]
        cheapest_by_currency[ccy] = sorted(c_pts, key=lambda x: (x["price"], x["date"]))[:5]
    cheapest_days = (
        sorted(all_pts, key=lambda x: (x["currency"], x["price"], x["date"]))[:10]
        if cal_mixed
        else sorted(all_pts, key=lambda x: (x["price"], x["date"]))[:10]
    )
    return {
        "origin": orig,
        "destination": dest,
        "from_date": from_date,
        "to_date": to_date,
        "return_trip_days": return_trip_days,
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "provider_statuses": statuses,
        "currencies_seen": cal_ccys,
        "mixed_currencies": cal_mixed,
        "calendar_days_count": len(all_pts),
        "cheapest_by_currency": cheapest_by_currency,
        "cheapest_days": cheapest_days,
        "calendar": all_pts,
    }


# ---------------------------------------------------------------------------
# 6. Deterministic Booking-Timing Advisor (SQLite history + Google Price Insights + D)
# ---------------------------------------------------------------------------

def compute_buy_recommendation(
    *,
    current_lowest_cny: str | Decimal | None,
    days_remaining: int | None,
    history_stats: dict[str, Any] | None = None,
    recent_prices_cny: list[str | float | Decimal] | None = None,
    price_insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a deterministic, transparent buy-timing recommendation (BUY_NOW / BOOK_SOON / WATCH_WAIT).

    Combines:
      1. Google Price Insights (low / typical / high) when available;
      2. Local SQLite historical percentile & distance to 7d/30d/all-time low;
      3. Recent price momentum (rising vs. falling over recent runs);
      4. Countdown `D` (<=25 urgent, <=45 prime window, >90 early watch).
    """
    try:
        cur_val = Decimal(str(current_lowest_cny)) if current_lowest_cny is not None else None
    except (InvalidOperation, ValueError):
        cur_val = None

    if cur_val is None or cur_val <= 0:
        return {
            "action": "INSUFFICIENT_DATA",
            "confidence": "LOW",
            "reason_zh": "暂无有效实时报价，建议先完成至少一轮查价后再评估购票时机。",
            "reason_en": "No valid live fare yet — run at least one search before timing your booking.",
            "signals": [],
        }

    stats = history_stats or {}
    pct_raw = stats.get("percentile")
    pct = float(pct_raw) if isinstance(pct_raw, (int, float)) else None
    samples = int(stats.get("sample_count") or 0)
    dist_raw = stats.get("distance_to_all_time_low_pct")
    dist_pct = float(dist_raw) if isinstance(dist_raw, (int, float)) else None

    trend = "FLAT"
    vals: list[Decimal] = []
    for p in recent_prices_cny or []:
        try:
            d = Decimal(str(p))
            if d > 0:
                vals.append(d)
        except (InvalidOperation, ValueError):
            continue
    if len(vals) >= 3:
        delta_pct = float((vals[-1] - vals[0]) / vals[0] * Decimal("100"))
        if delta_pct >= 5.0:
            trend = "RISING"
        elif delta_pct <= -5.0:
            trend = "FALLING"

    gf_level = str((price_insights or {}).get("level") or "").strip().lower()
    signals: list[str] = []
    if days_remaining is not None:
        signals.append(f"D={days_remaining}")
    if pct is not None:
        signals.append(f"percentile={pct:.1f}% (n={samples})")
    if dist_pct is not None:
        signals.append(f"vs_all_time_low=+{dist_pct:.1f}%")
    if trend != "FLAT":
        signals.append(f"trend={trend}")
    if gf_level in ("low", "typical", "high"):
        signals.append(f"google_insights={gf_level}")

    # Decision tree (strictly deterministic, conservative about last-minute spikes)
    if days_remaining is not None and days_remaining <= 25:
        return {
            "action": "BOOK_SOON",
            "confidence": "HIGH",
            "reason_zh": f"距出发仅剩 {days_remaining} 天（已进入 ≤25 天临期窗口），余票收缩快，建议核实预订页后尽快锁定低价。",
            "reason_en": f"Only {days_remaining} days left (urgent <=25d window) — inventory tightens quickly; verify checkout and book soon.",
            "signals": signals,
        }

    is_hist_low = (pct is not None and pct <= 25.0) or (dist_pct is not None and dist_pct <= 3.0 and samples >= 3)
    is_gf_low = gf_level == "low"

    if is_hist_low or (is_gf_low and (days_remaining is None or days_remaining <= 90)):
        conf = "HIGH" if (is_hist_low and (is_gf_low or samples >= 5)) else "MEDIUM"
        return {
            "action": "BUY_NOW",
            "confidence": conf,
            "reason_zh": "当前价格处于历史低位区间（或 Google Price Insights 判定偏低），性价比高，建议尽快核价入手。",
            "reason_en": "Fare is near historical lows (or rated 'low' by Google Price Insights) — strong value, consider booking now after L3 checkout check.",
            "signals": signals,
        }

    if days_remaining is not None and days_remaining <= 45:
        if trend == "RISING":
            return {
                "action": "BOOK_SOON",
                "confidence": "HIGH",
                "reason_zh": f"距出发 {days_remaining} 天且近期价格呈上涨趋势，继续观望风险较大，建议优先锁定可接受方案。",
                "reason_en": f"{days_remaining} days out with an upward price trend — waiting carries rising-fare risk; lock in a solid option soon.",
                "signals": signals,
            }
        return {
            "action": "BOOK_SOON",
            "confidence": "MEDIUM",
            "reason_zh": f"已进入出发前 45 天黄金购票窗（剩余 {days_remaining} 天），价格平稳可择优出手，无需过度等待。",
            "reason_en": f"Inside the 45-day booking window ({days_remaining} days left) — fares are stable; pick a verified option soon.",
            "signals": signals,
        }

    if gf_level == "high" or (pct is not None and pct >= 75.0):
        return {
            "action": "WATCH_WAIT",
            "confidence": "HIGH" if samples >= 5 or gf_level == "high" else "MEDIUM",
            "reason_zh": "当前价格偏高（高于历史 75% 分位或 Google 判定偏贵），且距出发时间充裕，建议继续定时盯降价。",
            "reason_en": "Current fare is high (>=75th percentile or rated 'high' by Google) with plenty of time left — keep watching for a dip.",
            "signals": signals,
        }

    if trend == "FALLING":
        return {
            "action": "WATCH_WAIT",
            "confidence": "MEDIUM",
            "reason_zh": "近期报价呈下行趋势且距出发尚早，可继续观察 1–3 天等待更低点，同时设定心理目标价。",
            "reason_en": "Recent prices are trending downward with time to spare — watch for another 1–3 days and set a target-price alert.",
            "signals": signals,
        }

    if samples < 3 and not gf_level:
        return {
            "action": "WATCH_WAIT",
            "confidence": "LOW",
            "reason_zh": "当前历史样本不足 3 轮，建议先连续监测 2–3 天积累价格基线，或核对预订页满意即买。",
            "reason_en": "Fewer than 3 historical runs so far — track for 2–3 days to establish a baseline, or book if the verified total fits your budget.",
            "signals": signals,
        }

    return {
        "action": "WATCH_WAIT",
        "confidence": "MEDIUM",
        "reason_zh": "当前价格处于常态区间且距出发仍有余量，可继续定时监控并在跌破历史低点时入手。",
        "reason_en": "Fare sits in the typical range with comfortable lead time — keep monitoring and buy on a dip.",
        "signals": signals,
    }


# ---------------------------------------------------------------------------
# 7. Multi-Airport Concurrent Sweep + Auto Open-Jaw + ±3d Flex-Date Savings
# ---------------------------------------------------------------------------

def compute_flex_date_savings(
    *,
    target_dates: list[str],
    current_lowest_cny: str | Decimal | float | None,
    calendar_points: list[dict[str, Any]],
    fx_to_cny: dict[str, Decimal | float | str] | None = None,
    window_days: int = 3,
    min_savings_cny: float = 200.0,
    min_savings_pct: float = 5.0,
    require_return: bool = False,
) -> dict[str, Any] | None:
    """Detect whether shifting departure by ±window_days outside target_dates saves >= min_savings_cny or >= min_savings_pct."""
    if not target_dates or current_lowest_cny is None or not calendar_points:
        return None
    try:
        cur_dec = Decimal(str(current_lowest_cny))
    except (InvalidOperation, ValueError):
        return None
    if cur_dec <= 0:
        return None

    parsed_targets: list[date] = []
    target_set: set[str] = set()
    for d_s in target_dates:
        try:
            d_obj = date.fromisoformat(str(d_s).strip()[:10])
            parsed_targets.append(d_obj)
            target_set.add(d_obj.isoformat())
        except ValueError:
            continue
    if not parsed_targets:
        return None

    min_d = min(parsed_targets) - timedelta(days=max(1, int(window_days)))
    max_d = max(parsed_targets) + timedelta(days=max(1, int(window_days)))
    fx_map: dict[str, Decimal] = {"CNY": Decimal("1")}
    for k, v in (fx_to_cny or {}).items():
        try:
            fx_map[str(k).strip().upper()] = Decimal(str(v))
        except (InvalidOperation, ValueError):
            continue

    best_cand: dict[str, Any] | None = None
    for pt in calendar_points:
        if require_return and not pt.get("return_date"):
            continue
        d_raw = str(pt.get("date") or "").strip()[:10]
        if not d_raw or d_raw in target_set:
            continue
        try:
            d_obj = date.fromisoformat(d_raw)
        except ValueError:
            continue
        if not (min_d <= d_obj <= max_d):
            continue
        ccy = str(pt.get("currency") or "CNY").strip().upper()
        rate = fx_map.get(ccy)
        if rate is None:
            continue
        try:
            p_cny = Decimal(str(pt.get("price"))) * rate
        except (InvalidOperation, ValueError, TypeError):
            continue
        if p_cny <= 0 or p_cny >= cur_dec:
            continue
        if best_cand is None or p_cny < best_cand["alt_cny_dec"]:
            nearest_t = min(parsed_targets, key=lambda td: abs((d_obj - td).days))
            shift_days = (d_obj - nearest_t).days
            best_cand = {
                "best_alt_date": d_raw,
                "return_date": pt.get("return_date"),
                "provider": pt.get("provider") or "",
                "alt_orig_price": pt.get("price"),
                "alt_currency": ccy,
                "alt_cny_dec": p_cny,
                "shift_days": shift_days,
            }

    if best_cand is None:
        return None
    savings_dec = cur_dec - best_cand["alt_cny_dec"]
    savings_pct = float((savings_dec / cur_dec) * Decimal("100"))
    if float(savings_dec) < float(min_savings_cny) and savings_pct < float(min_savings_pct):
        return None

    alt_cny_disp = str(best_cand["alt_cny_dec"].quantize(Decimal("0.01")))
    sav_disp = str(savings_dec.quantize(Decimal("0.01")))
    sav_int = int(round(float(savings_dec)))
    shift = int(best_cand["shift_days"])
    shift_zh = f"提前 {abs(shift)} 天" if shift < 0 else f"延后 {shift} 天"
    shift_en = f"{abs(shift)}d earlier" if shift < 0 else f"{shift}d later"
    return {
        "best_alt_date": best_cand["best_alt_date"],
        "return_date": best_cand["return_date"],
        "provider": best_cand["provider"],
        "alt_cny": alt_cny_disp,
        "current_lowest_cny": str(cur_dec.quantize(Decimal("0.01"))),
        "savings_cny": sav_disp,
        "savings_pct": round(savings_pct, 1),
        "shift_days": shift,
        "tip_zh": f"错峰省钱提示：{best_cand['best_alt_date']}（{shift_zh}）低至 ¥{alt_cny_disp}，可再省约 ¥{sav_int}（-{savings_pct:.1f}%）",
        "tip_en": f"Flex-date savings: {best_cand['best_alt_date']} ({shift_en}) drops to CNY {alt_cny_disp}, saving ~CNY {sav_int} (-{savings_pct:.1f}%)",
    }


def _parse_max_rt_hubs(val: int | str | None, total_hubs: int) -> int:
    """Resolve max_roundtrip_hubs (int, 'all', or <=0 meaning all available hubs)."""
    if val is None:
        return min(16, total_hubs)
    if isinstance(val, str):
        sv = val.strip().lower()
        if sv in ("all", "max", "*", "0", "-1"):
            return total_hubs
        try:
            iv = int(sv)
        except ValueError:
            return min(16, total_hubs)
        return total_hubs if iv <= 0 else min(iv, total_hubs)
    iv = int(val)
    return total_hubs if iv <= 0 else min(iv, total_hubs)


def _fmt_mins_hm(mins: int | None) -> str:
    if mins is None or mins < 0:
        return ""
    h, m = divmod(int(mins), 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


def _build_raw_search_record(
    *,
    legs: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    record_type: str,
    direction: str,
    search_mode: str = "hybrid",
    source: str = "",
    status_note: str = "INCLUDED",
    coverage_unit: str = "",
    approx_fx: dict[str, float] | None = None,
    visa_note: str = "",
) -> dict[str, Any] | None:
    """Build a compact, searchable flat archive record for one discovered flight/leg/itinerary."""
    if not legs or not tickets:
        return None
    all_segs = [s for lg in legs for s in (lg.get("segments") or [])]
    if not all_segs:
        return None
    from time_gate import airport_tz, parse_dt_to_utc

    fx_m = approx_fx or {
        "CNY": 1.0, "EUR": 7.85, "USD": 7.25, "GBP": 9.15, "HKD": 0.93, "JPY": 0.048,
        "KRW": 0.0052, "SGD": 5.40, "AUD": 4.70, "CAD": 5.20, "CHF": 8.20, "PLN": 1.82,
        "HUF": 0.0195, "CZK": 0.31, "AED": 1.97, "QAR": 1.99, "TRY": 0.21,
    }
    first_leg_segs = legs[0].get("segments") or []
    last_leg_segs = legs[-1].get("segments") or []
    origin_i = str(first_leg_segs[0].get("dep_iata") or "").strip().upper() if first_leg_segs else ""
    dest_i = str(first_leg_segs[-1].get("arr_iata") or "").strip().upper() if first_leg_segs else ""

    leg_routes: list[str] = []
    leg_sched_parts: list[str] = []
    layover_items: list[str] = []
    fnos: list[str] = []
    airlines: list[str] = []
    total_stops = 0
    total_dur_mins = 0

    for l_idx, lg in enumerate(legs):
        lsegs = lg.get("segments") or []
        if not lsegs:
            continue
        total_stops += max(0, len(lsegs) - 1)
        pts = [str(lsegs[0].get("dep_iata") or "").strip().upper()]
        seg_txts: list[str] = []
        prev_arr_utc: datetime | None = None
        leg_start_utc: datetime | None = None
        leg_end_utc: datetime | None = None
        for s_idx, seg in enumerate(lsegs):
            d_i = str(seg.get("dep_iata") or "").strip().upper()
            a_i = str(seg.get("arr_iata") or "").strip().upper()
            if a_i:
                pts.append(a_i)
            fno = str(seg.get("operating_flight_no") or seg.get("flight_no") or "").strip().upper()
            if fno:
                fnos.append(fno)
                al = re.sub(r"[^A-Z0-9]", "", fno)[:2]
                if al and al not in airlines:
                    airlines.append(al)
            dep_loc = str(seg.get("dep_local") or "").strip()
            arr_loc = str(seg.get("arr_local") or "").strip()
            d_utc = a_utc = None
            dur_m: int | None = None
            try:
                d_utc = parse_dt_to_utc(dep_loc, seg.get("dep_tz") or airport_tz(d_i))
                a_utc = parse_dt_to_utc(arr_loc, seg.get("arr_tz") or airport_tz(a_i))
                dur_m = max(0, int(round((a_utc - d_utc).total_seconds() / 60)))
                if leg_start_utc is None:
                    leg_start_utc = d_utc
                leg_end_utc = a_utc
            except Exception:
                pass
            if s_idx > 0 and prev_arr_utc is not None and d_utc is not None:
                wait_m = max(0, int(round((d_utc - prev_arr_utc).total_seconds() / 60)))
                w_txt = _fmt_mins_hm(wait_m)
                layover_items.append(f"{d_i} {w_txt}")
                seg_txts.append(f"[Layover {d_i} {w_txt}]")
            prev_arr_utc = a_utc
            dep_short = dep_loc[5:16].replace("T", " ") if len(dep_loc) >= 16 else dep_loc
            arr_short = arr_loc[5:16].replace("T", " ") if len(arr_loc) >= 16 else arr_loc
            dur_s = f" ({_fmt_mins_hm(dur_m)})" if dur_m is not None else ""
            seg_txts.append(f"{fno or '?'} {d_i} {dep_short} -> {a_i} {arr_short}{dur_s}")
        if leg_start_utc is not None and leg_end_utc is not None:
            total_dur_mins += max(0, int(round((leg_end_utc - leg_start_utc).total_seconds() / 60)))
        leg_routes.append("->".join(p for p in pts if p))
        pref = f"[L{l_idx + 1}] " if len(legs) > 1 else ""
        leg_sched_parts.append(pref + " | ".join(seg_txts))

    ccys = [str(tk.get("currency") or "CNY").strip().upper() for tk in tickets]
    same_ccy = len(set(ccys)) == 1
    orig_sum = 0.0
    approx_cny_sum = 0.0
    valid_price = True
    sellers: list[str] = []
    tiers: list[str] = []
    bag_notes: list[str] = []
    urls: list[str] = []
    for tk in tickets:
        sl = str(tk.get("seller") or "").strip()
        if sl and sl not in sellers:
            sellers.append(sl)
        tr = str(tk.get("verification_tier") or "DISCOVERED").strip().upper()
        if tr and tr not in tiers:
            tiers.append(tr)
        bu = str(tk.get("booking_url") or tk.get("url") or "").strip()
        if bu and bu not in urls:
            urls.append(bu)
        if tk.get("baggage_summary"):
            bag_notes.append(str(tk["baggage_summary"]).strip())
        elif tk.get("checked_baggage_included") is True:
            bag_notes.append("Checked bag incl.")
        elif tk.get("checked_baggage_included") is False:
            bag_notes.append("0 checked bag")
        try:
            raw_po = str(tk.get("price_orig") or "").replace(",", "").strip()
            c_v = str(tk.get("currency") or "CNY").strip().upper()
            if raw_po:
                pv = float(raw_po)
            else:
                fb_cny = tk.get("price_cny_approx") or tk.get("total_cny")
                raw_fb = str(fb_cny or "").replace(",", "").strip()
                pv = float(raw_fb) if raw_fb else 0.0
                if raw_fb:
                    c_v = "CNY"
            orig_sum += pv
            approx_cny_sum += pv * fx_m.get(c_v, 7.5)
        except Exception:
            valid_price = False

    ccy_str = ccys[0] if same_ccy else "+".join(dict.fromkeys(ccys))
    price_orig_str = f"{orig_sum:.2f}" if (valid_price and same_ccy and orig_sum > 0) else ""
    approx_cny_str = f"{approx_cny_sum:.2f}" if (valid_price and approx_cny_sum > 0) else ""
    dep_first = str(first_leg_segs[0].get("dep_local") or "") if first_leg_segs else ""
    arr_last = str(last_leg_segs[-1].get("arr_local") or "") if last_leg_segs else ""
    seller_str = " + ".join(sellers) or source
    rec_key = (
        f"{record_type}|{'+'.join(fnos)}|{dep_first[:16]}|{arr_last[:16]}|"
        f"{seller_str}|{ccy_str}|{price_orig_str or approx_cny_str}"
    )
    return {
        "record_key": rec_key,
        "record_type": record_type,
        "search_mode": search_mode,
        "direction": direction,
        "origin_iata": origin_i,
        "dest_iata": dest_i,
        "route_overview": " // ".join(leg_routes),
        "airlines": ",".join(airlines),
        "flight_nos": "+".join(fnos),
        "stops": total_stops,
        "dep_local": dep_first,
        "arr_local": arr_last,
        "schedule_detail": " // ".join(leg_sched_parts),
        "total_duration_text": _fmt_mins_hm(total_dur_mins) if total_dur_mins > 0 else "",
        "layover_summary": "; ".join(layover_items) if layover_items else "Direct",
        "currency": ccy_str,
        "price_orig": price_orig_str,
        "approx_cny": approx_cny_str,
        "total_cny": approx_cny_str or "0.00",
        "seller": seller_str,
        "source": source or seller_str,
        "verification_tier": tiers[0] if len(tiers) == 1 else ("/".join(tiers) or "DISCOVERED"),
        "status_note": status_note,
        "baggage_summary": " + ".join(dict.fromkeys(bag_notes)) if bag_notes else "0 checked bag",
        "visa_note": visa_note,
        "booking_url": urls[0] if urls else "",
        "coverage_unit": coverage_unit,
    }


def search_multi_airport(
    origins: str | list[str],
    destinations: str | list[str],
    departure_date: str,
    *,
    return_date: str | None = None,
    departure_date_end: str | None = None,
    return_date_end: str | None = None,
    per_day: bool = True,
    open_jaw: bool = False,
    include_roundtrip: bool = False,
    max_roundtrip_hubs: int | str = 16,
    merge_city_inbound: bool = True,
    merge_city_outbound: bool = False,
    outbound_topup_hubs: int = 8,
    region_radar: bool = True,
    smart_diy3: bool = False,
    expand_origin_gateways_opt: bool = False,
    expand_dest_gateways_opt: bool = False,
    search_mode: str = "hybrid",
    checked_bags: int = 0,
    depart_after_local: str | None = None,
    depart_after_tz: str | None = None,
    arrive_before_local: str | None = None,
    arrive_before_tz: str | None = None,
    providers: str | list[str] | None = None,
    cabin: str = "ECONOMY",
    adults: int = 1,
    currency: str = "CNY",
    gf_currency: str | None = "auto",
    max_stops: int | None = None,
    airlines: list[str] | None = None,
    departure_flex_days: int = 0,
    return_flex_days: int = 0,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: float = 20.0,
    max_results_per_pair: int = 6,
    max_openjaw_pairs: int = 80,
    check_flex: bool = False,
) -> dict[str, Any]:
    """Empirically rate-limited multi-airport/region concurrent search with 39-hub radar, smart inbound merge, dynamic Top-K RT, exact date windows & full archive.

    Enforces per-provider safe concurrency caps (Kiwi <= 6 default / 8 hard ceiling, Ryanair <= 8,
    Wizz Air <= 6, Google <= 2 with immediate shared circuit-breaker on 403/429) and shares one
    Kiwi MCP session across all airport pairs to cut QPS and latency in half.
    """
    from time_gate import airport_tz, load_airports, normalize_search_mode, parse_dt_to_utc

    norm_mode = normalize_search_mode(search_mode)
    if norm_mode == "browser_only":
        return build_browser_only_plan(
            origins=origins,
            destinations=destinations,
            departure_date=departure_date,
            return_date=return_date,
            departure_date_end=departure_date_end,
            return_date_end=return_date_end,
            departure_flex_days=departure_flex_days,
            return_flex_days=return_flex_days,
            cabin=cabin,
            adults=adults,
            currency=currency,
            gf_currency=gf_currency,
            depart_after_local=depart_after_local,
            depart_after_tz=depart_after_tz,
            arrive_before_local=arrive_before_local,
            arrive_before_tz=arrive_before_tz,
            max_stops=max_stops,
            airlines=airlines,
            checked_bags=checked_bags,
            open_jaw=bool(open_jaw or smart_diy3),
            expand_origin_gateways_opt=expand_origin_gateways_opt,
            expand_dest_gateways_opt=expand_dest_gateways_opt,
        )

    t0 = time.perf_counter()
    orig_details = parse_airport_spec_details(origins)
    dest_details = parse_airport_spec_details(destinations)
    orig_list = list(orig_details["iatas"])
    dest_list = list(dest_details["iatas"])
    if not orig_list or not dest_list:
        raise ValueError(f"Empty airport pool after expanding origins={origins!r}, destinations={destinations!r}")
    base_orig_list = list(orig_list)
    base_dest_list = list(dest_list)
    is_reverse_region = _is_reverse_regional_pool(base_orig_list, base_dest_list)
    is_forward_region = (not is_reverse_region) and (len(base_dest_list) >= 8 and len(base_orig_list) < 8)
    origin_gateways_added: list[str] = []
    if expand_origin_gateways_opt:
        _exp_o, origin_gateways_added = expand_origin_gateways(orig_list)
        # Keep PVG/SHA 100% independent across all 39 regional destinations without Cartesian blowup
        # (6 origins x 39 hubs x 3 days = 705 calls): on wide forward-region sweeps, route nearby
        # origin gateways via lightweight symmetric GATEWAY_ORIGIN + GATEWAY_ORIGIN_FEEDER calls.
        if origin_gateways_added and not is_forward_region:
            orig_list = _exp_o
    dest_gateways_added: list[str] = []
    if expand_dest_gateways_opt:
        _exp_d, dest_gateways_added = expand_dest_gateways(dest_list)
        if dest_gateways_added and not is_reverse_region:
            dest_list = _exp_d
    ap_db = load_airports()
    curr = currency.strip().upper() or "CNY"
    orig_set = set(orig_list)
    dest_set = set(dest_list)

    # Resolve exact multi-day departure/return date windows (per_day=True default for 15-flight quota per day,
    # plus compact merged slices for radar RT & wide-sweep RT fallback to prevent quadratic D_dep x D_ret blowups)
    dep_win = _resolve_date_window(
        departure_date, departure_date_end, flex_days=departure_flex_days, per_day=per_day
    )
    ret_win = (
        _resolve_date_window(return_date, return_date_end, flex_days=return_flex_days, per_day=per_day)
        if return_date
        else None
    )
    dep_win_merged = _resolve_date_window(
        departure_date, departure_date_end, flex_days=departure_flex_days, per_day=False
    )
    ret_win_merged = (
        _resolve_date_window(return_date, return_date_end, flex_days=return_flex_days, per_day=False)
        if return_date
        else None
    )
    eff_dep_center = dep_win["center"]
    eff_ret_center = ret_win["center"] if ret_win else None

    # Multi-airport fast sweep defaults to Kiwi/Ryanair/WizzAir (Google Flights is routed to browser subagent via tfs= plan!)
    prov_list = normalize_providers(providers, default_fast=True)
    allowed_airlines = {a.strip().upper() for a in (airlines or []) if str(a).strip()}

    eff_workers = max(1, min(12, int(max_concurrency or DEFAULT_MAX_CONCURRENCY)))
    sems: dict[str, threading.Semaphore] = {}
    effective_caps: dict[str, int] = {}
    for p in prov_list:
        hard_cap = PROVIDER_HARD_CEILING.get(p, 4)
        def_cap = PROVIDER_MAX_CONCURRENCY.get(p, 4)
        cap = max(1, min(eff_workers, hard_cap if max_concurrency != DEFAULT_MAX_CONCURRENCY else def_cap))
        effective_caps[p] = cap
        sems[p] = threading.Semaphore(cap)

    google_tripped = threading.Event()
    google_trip_lock = threading.Lock()
    google_trip_err = {"msg": "", "status": "BLOCKED_BY_CAPTCHA"}
    kiwi_tripped = threading.Event()
    kiwi_trip_lock = threading.Lock()
    kiwi_trip_state: dict[str, Any] = {"consec_blocked": 0, "msg": "", "status": "BLOCKED_BY_CAPTCHA"}
    ryanair_tripped = threading.Event()
    ryanair_trip_lock = threading.Lock()
    ryanair_trip_err = {"msg": ""}
    wizzair_tripped = threading.Event()
    wizzair_trip_lock = threading.Lock()
    wizzair_trip_err = {"msg": ""}
    real_captcha_sources: set[str] = set()
    real_captcha_lock = threading.Lock()

    def _record_real_captcha(src_name: str) -> None:
        with real_captcha_lock:
            real_captcha_sources.add(str(src_name).strip().upper())

    shared_kiwi_sid = ""
    kiwi_session_mode = "per_call"
    if "kiwi" in prov_list:
        try:
            st_k, sid_k = _init_kiwi_session(timeout=min(timeout, 12.0), abort_event=kiwi_tripped)
            sid_k = str(sid_k or "").strip()
            if sid_k == "__CAPTCHA__":
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["status"] = "BLOCKED_BY_CAPTCHA"
                kiwi_trip_state["msg"] = f"Kiwi MCP init real CAPTCHA challenge (HTTP {st_k})"
                _record_real_captcha("KIWI")
                kiwi_tripped.set()
            elif st_k == 200:
                if sid_k:
                    shared_kiwi_sid = sid_k
                    kiwi_session_mode = "shared"
                else:
                    kiwi_session_mode = "stateless"
            elif st_k == 403:
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["status"] = "BLOCKED_BY_ACCESS_DENIED"
                kiwi_trip_state["msg"] = f"Kiwi MCP init HTTP {st_k}"
                kiwi_tripped.set()
            elif st_k == 429:
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["status"] = "RATE_LIMITED"
                kiwi_trip_state["msg"] = f"Kiwi MCP init HTTP {st_k}"
                kiwi_session_mode = "stateless"
            elif st_k in (502, 503):
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["status"] = "UPSTREAM_CHALLENGE"
                kiwi_trip_state["msg"] = f"Kiwi MCP init HTTP {st_k}"
                kiwi_tripped.set()
            elif st_k == 504:
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["status"] = "TIMEOUT_RETRY_EXHAUSTED"
                kiwi_trip_state["msg"] = "Kiwi MCP init HTTP 504 persisted after 1 backoff retry"
                kiwi_tripped.set()
        except ProviderChallengeError as pe_ki:
            kiwi_trip_state["consec_blocked"] = 1
            kiwi_trip_state["status"] = pe_ki.status
            kiwi_trip_state["msg"] = str(pe_ki)
            if pe_ki.status == "BLOCKED_BY_CAPTCHA":
                _record_real_captcha("KIWI")
            kiwi_tripped.set()
        except Exception:
            shared_kiwi_sid = ""
            kiwi_session_mode = "per_call"

    # Adaptive Kiwi token-bucket limiter (empirically calibrated from 39-hub live stress test 2026-12-22):
    # Kiwi MCP grants a ~32-40 request burst at full concurrency, then refills ~1 token per ~2.05s;
    # exceeding that silently drops ~80% of remaining queries to empty NO_FARE without HTTP 429!
    # Auto-activates ONLY on real network latency (>=0.15s) so mocked unit tests stay instant.
    kiwi_pace_lock = threading.Lock()
    kiwi_pace_state: dict[str, Any] = {
        "dispatched": 0,
        "next_allowed": 0.0,
        "samples": 0,
        "total_dur": 0.0,
        "burst": 32,
        "refill_s": 2.05,
        "paced_waits": 0,
    }

    def _kiwi_acquire_slot() -> None:
        wait_s = 0.0
        with kiwi_pace_lock:
            kiwi_pace_state["dispatched"] += 1
            idx_k = kiwi_pace_state["dispatched"]
            avg_d = (kiwi_pace_state["total_dur"] / kiwi_pace_state["samples"]) if kiwi_pace_state["samples"] else 0.0
            is_real_net = kiwi_pace_state["samples"] >= 3 and avg_d >= 0.15
            if idx_k > kiwi_pace_state["burst"] and is_real_net:
                now_m = time.monotonic()
                slot_t = max(now_m, kiwi_pace_state["next_allowed"])
                wait_s = max(0.0, slot_t - now_m)
                kiwi_pace_state["next_allowed"] = slot_t + kiwi_pace_state["refill_s"]
                if wait_s > 0.01:
                    kiwi_pace_state["paced_waits"] += 1
            else:
                kiwi_pace_state["next_allowed"] = time.monotonic() + kiwi_pace_state["refill_s"]
        if wait_s > 0:
            kiwi_tripped.wait(timeout=wait_s)

    def _query_pair_provider(
        direction: str,
        orig: str,
        dest: str,
        dep_d: str,
        ret_d: str | None,
        prov: str,
        dep_fl: int,
        ret_fl: int,
        allowed_orig_filter: set[str] | None,
        allowed_dest_filter: set[str] | None,
    ) -> tuple[str, str, str, str, dict[str, Any], set[str] | None, set[str] | None]:
        if prov == "google" and google_tripped.is_set():
            man_url = build_google_flights_url(
                [{"origin": orig, "destination": dest, "date": dep_d}]
                + ([{"origin": dest, "destination": orig, "date": ret_d}] if ret_d else []),
                cabin=cabin, adults=adults, currency=_normalize_gf_currency(gf_currency, curr),
            )
            return direction, orig, dest, prov, {
                "provider": "Google_Flights",
                "status": google_trip_err["status"],
                "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [],
                "manual_url": man_url,
                "error": google_trip_err["msg"] or "Circuit-broken after earlier pair challenge/rate-limit",
            }, allowed_orig_filter, allowed_dest_filter
        if prov == "kiwi" and kiwi_tripped.is_set():
            k_o = _norm_kiwi_loc(orig)
            k_d = _norm_kiwi_loc(dest)
            k_url = f"https://www.kiwi.com/en/search/results/{urllib.parse.quote(k_o)}/{urllib.parse.quote(k_d)}/{dep_d}"
            if ret_d:
                k_url += f"/{ret_d}"
            return direction, orig, dest, prov, {
                "provider": "Kiwi",
                "status": kiwi_trip_state.get("status") or "BLOCKED_BY_CAPTCHA",
                "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [],
                "manual_url": k_url,
                "error": kiwi_trip_state["msg"] or "Circuit-broken after Kiwi challenge/rate-limit",
            }, allowed_orig_filter, allowed_dest_filter
        if prov == "ryanair" and ryanair_tripped.is_set():
            return direction, orig, dest, prov, {
                "provider": "Ryanair", "status": "BLOCKED_BY_CAPTCHA", "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [], "calendar": [],
                "error": ryanair_trip_err["msg"] or "Circuit-broken after earlier Ryanair CAPTCHA",
            }, allowed_orig_filter, allowed_dest_filter
        if prov == "wizzair" and wizzair_tripped.is_set():
            return direction, orig, dest, prov, {
                "provider": "WizzAir", "status": "BLOCKED_BY_CAPTCHA", "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [], "calendar": [],
                "error": wizzair_trip_err["msg"] or "Circuit-broken after earlier Wizz Air CAPTCHA",
            }, allowed_orig_filter, allowed_dest_filter
        with sems[prov]:
            if prov == "google":
                if google_tripped.is_set():
                    man_url = build_google_flights_url(
                        [{"origin": orig, "destination": dest, "date": dep_d}]
                        + ([{"origin": dest, "destination": orig, "date": ret_d}] if ret_d else []),
                        cabin=cabin, adults=adults, currency=_normalize_gf_currency(gf_currency, curr),
                    )
                    return direction, orig, dest, prov, {
                        "provider": "Google_Flights",
                        "status": google_trip_err["status"],
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": man_url,
                        "error": google_trip_err["msg"] or "Circuit-broken after earlier pair challenge/rate-limit",
                    }, allowed_orig_filter, allowed_dest_filter
                res = search_google_flights(
                    orig, dest, dep_d, return_date=ret_d, cabin=cabin, adults=adults, currency=curr,
                    max_stops=max_stops, airlines=airlines, timeout=timeout, max_results=max_results_per_pair,
                    abort_event=google_tripped,
                )
                if res.get("method") == "SHARED_CIRCUIT_BREAKER":
                    res["status"] = google_trip_err["status"]
                    res["error"] = google_trip_err["msg"] or res.get("error") or "Aborted by shared breaker"
                elif res.get("status") in ("BLOCKED_BY_CAPTCHA", "RATE_LIMITED"):
                    with google_trip_lock:
                        if not google_tripped.is_set() or res.get("status") == "BLOCKED_BY_CAPTCHA":
                            google_trip_err["status"] = str(res.get("status"))
                            google_trip_err["msg"] = str(res.get("error") or f"Google {res.get('status')}")
                        if res.get("status") == "BLOCKED_BY_CAPTCHA":
                            _record_real_captcha("GOOGLE_FLIGHTS")
                        google_tripped.set()
                return direction, orig, dest, prov, res, allowed_orig_filter, allowed_dest_filter
            if prov == "kiwi":
                if kiwi_tripped.is_set():
                    k_o = _norm_kiwi_loc(orig)
                    k_d = _norm_kiwi_loc(dest)
                    k_url = f"https://www.kiwi.com/en/search/results/{urllib.parse.quote(k_o)}/{urllib.parse.quote(k_d)}/{dep_d}"
                    if ret_d:
                        k_url += f"/{ret_d}"
                    return direction, orig, dest, prov, {
                        "provider": "Kiwi",
                        "status": kiwi_trip_state.get("status") or "BLOCKED_BY_CAPTCHA",
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": k_url,
                        "error": kiwi_trip_state["msg"] or "Circuit-broken after Kiwi challenge/rate-limit",
                    }, allowed_orig_filter, allowed_dest_filter
                _kiwi_acquire_slot()
                if kiwi_tripped.is_set():
                    k_o = _norm_kiwi_loc(orig)
                    k_d = _norm_kiwi_loc(dest)
                    k_url = f"https://www.kiwi.com/en/search/results/{urllib.parse.quote(k_o)}/{urllib.parse.quote(k_d)}/{dep_d}"
                    if ret_d:
                        k_url += f"/{ret_d}"
                    return direction, orig, dest, prov, {
                        "provider": "Kiwi",
                        "status": kiwi_trip_state.get("status") or "BLOCKED_BY_CAPTCHA",
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": k_url,
                        "error": kiwi_trip_state["msg"] or "Circuit-broken after Kiwi challenge/rate-limit",
                    }, allowed_orig_filter, allowed_dest_filter
                t_kw = time.perf_counter()
                _kw_allowed_dep = dep_win["allowed_dates"] if direction in ("MAIN", "ROUND_TRIP", "RADAR_ROUNDTRIP", "OUTBOUND", "RADAR_OUTBOUND") else None
                _kw_allowed_ret = ret_win["allowed_dates"] if (ret_d and ret_win) else None
                res = search_kiwi_direct(
                    orig, dest, dep_d, return_date=ret_d, cabin=cabin, adults=adults, currency=curr,
                    departure_flex_days=dep_fl, return_flex_days=ret_fl if ret_d else 0,
                    max_stops=max_stops, airlines=airlines, checked_bags=checked_bags,
                    timeout=timeout, max_results=max_results_per_pair,
                    session_id=shared_kiwi_sid or None,
                    skip_init=(kiwi_session_mode == "stateless"),
                    abort_event=kiwi_tripped,
                    allowed_dep_dates=_kw_allowed_dep,
                    allowed_ret_dates=_kw_allowed_ret,
                )
                dt_kw = time.perf_counter() - t_kw
                with kiwi_pace_lock:
                    kiwi_pace_state["samples"] += 1
                    kiwi_pace_state["total_dur"] += dt_kw
                if res.get("method") == "SHARED_CIRCUIT_BREAKER":
                    res["status"] = kiwi_trip_state.get("status") or "BLOCKED_BY_CAPTCHA"
                    res["error"] = kiwi_trip_state.get("msg") or res.get("error") or "Aborted by shared breaker"
                else:
                    with kiwi_trip_lock:
                        st_kw_u = str(res.get("status") or "").upper()
                        if st_kw_u == "BLOCKED_BY_CAPTCHA":
                            kiwi_trip_state["consec_blocked"] += 1
                            kiwi_trip_state["status"] = "BLOCKED_BY_CAPTCHA"
                            kiwi_trip_state["msg"] = str(res.get("error") or "Kiwi real CAPTCHA challenge")
                            _record_real_captcha("KIWI")
                            kiwi_tripped.set()
                        elif st_kw_u in ("RATE_LIMITED", "BLOCKED_BY_ACCESS_DENIED", "UPSTREAM_CHALLENGE"):
                            kiwi_trip_state["consec_blocked"] += 1
                            if not kiwi_tripped.is_set():
                                kiwi_trip_state["status"] = st_kw_u
                                kiwi_trip_state["msg"] = str(res.get("error") or f"Kiwi {st_kw_u}")
                            if kiwi_trip_state["consec_blocked"] >= 3:
                                kiwi_tripped.set()
                        else:
                            kiwi_trip_state["consec_blocked"] = 0
                return direction, orig, dest, prov, res, allowed_orig_filter, allowed_dest_filter
            if prov in ("ryanair", "wizzair"):
                if prov == "ryanair" and ryanair_tripped.is_set():
                    return direction, orig, dest, prov, {
                        "provider": "Ryanair", "status": "BLOCKED_BY_CAPTCHA", "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [], "calendar": [],
                        "error": ryanair_trip_err["msg"] or "Circuit-broken after earlier Ryanair CAPTCHA",
                    }, allowed_orig_filter, allowed_dest_filter
                if prov == "wizzair" and wizzair_tripped.is_set():
                    return direction, orig, dest, prov, {
                        "provider": "WizzAir", "status": "BLOCKED_BY_CAPTCHA", "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [], "calendar": [],
                        "error": wizzair_trip_err["msg"] or "Circuit-broken after earlier Wizz Air CAPTCHA",
                    }, allowed_orig_filter, allowed_dest_filter
                if prov == "ryanair" and allowed_airlines and not (allowed_airlines & {"FR", "RK", "RYANAIR"}):
                    return direction, orig, dest, prov, {"provider": "Ryanair", "status": "NO_FARE", "method": "FILTERED_BY_AIRLINES", "itineraries": [], "calendar": []}, allowed_orig_filter, allowed_dest_filter
                if prov == "wizzair" and allowed_airlines and not (allowed_airlines & {"W6", "W4", "W9", "5W", "WIZZAIR"}):
                    return direction, orig, dest, prov, {"provider": "WizzAir", "status": "NO_FARE", "method": "FILTERED_BY_AIRLINES", "itineraries": [], "calendar": []}, allowed_orig_filter, allowed_dest_filter
                active_d_win = ret_win if (direction in ("INBOUND", "RADAR_INBOUND") and ret_win) else dep_win
                d0 = date.fromisoformat(dep_d[:10])
                from_dt = (d0 - timedelta(days=dep_fl)) if dep_fl > 0 else d0
                to_dt = (d0 + timedelta(days=dep_fl)) if dep_fl > 0 else d0
                if active_d_win and active_d_win.get("strict_filter"):
                    w_start = date.fromisoformat(active_d_win["start"][:10])
                    w_end = date.fromisoformat(active_d_win["end"][:10])
                    from_dt = max(from_dt, w_start)
                    to_dt = min(to_dt, w_end)
                    if to_dt < from_dt:
                        from_dt = to_dt = d0
                from_d, to_d = from_dt.isoformat(), to_dt.isoformat()
                r_from = r_to = None
                if ret_d:
                    rd0 = date.fromisoformat(ret_d[:10])
                    r_from_dt = (rd0 - timedelta(days=ret_fl)) if ret_fl > 0 else rd0
                    r_to_dt = (rd0 + timedelta(days=ret_fl)) if ret_fl > 0 else rd0
                    if ret_win and ret_win.get("strict_filter"):
                        rw_start = date.fromisoformat(ret_win["start"][:10])
                        rw_end = date.fromisoformat(ret_win["end"][:10])
                        r_from_dt = max(r_from_dt, rw_start)
                        r_to_dt = min(r_to_dt, rw_end)
                        if r_to_dt < r_from_dt:
                            r_from_dt = r_to_dt = rd0
                    r_from, r_to = r_from_dt.isoformat(), r_to_dt.isoformat()
                if prov == "ryanair":
                    res = search_ryanair_direct(
                        orig, dest, from_d, to_date=to_d, return_from_date=r_from, return_to_date=r_to,
                        adults=adults, currency=curr, timeout=timeout, max_results=max_results_per_pair,
                        abort_event=ryanair_tripped,
                    )
                    if str(res.get("status") or "").upper() == "BLOCKED_BY_CAPTCHA" and res.get("method") != "SHARED_CIRCUIT_BREAKER":
                        with ryanair_trip_lock:
                            ryanair_trip_err["msg"] = str(res.get("error") or "Ryanair real CAPTCHA")
                            _record_real_captcha("RYANAIR")
                            ryanair_tripped.set()
                    return direction, orig, dest, prov, res, allowed_orig_filter, allowed_dest_filter
                wz_allow_d = (
                    {(from_dt + timedelta(days=off)).isoformat() for off in range((to_dt - from_dt).days + 1)}
                    if to_dt > from_dt
                    else None
                )
                wz_allow_r = None
                if ret_d and r_from and r_to and r_to > r_from:
                    rf_dt = date.fromisoformat(r_from)
                    rt_dt = date.fromisoformat(r_to)
                    wz_allow_r = {(rf_dt + timedelta(days=off)).isoformat() for off in range((rt_dt - rf_dt).days + 1)}
                res = search_wizzair_direct(
                    orig, dest, from_d, to_date=to_d,
                    target_date=(None if wz_allow_d is not None else from_d),
                    return_from_date=r_from, return_to_date=r_to,
                    target_return_date=(None if wz_allow_r is not None else r_from),
                    allowed_dates=wz_allow_d,
                    allowed_return_dates=wz_allow_r,
                    adults=adults, timeout=timeout, max_results=max_results_per_pair,
                    abort_event=wizzair_tripped,
                )
                if str(res.get("status") or "").upper() == "BLOCKED_BY_CAPTCHA" and res.get("method") != "SHARED_CIRCUIT_BREAKER":
                    with wizzair_trip_lock:
                        wizzair_trip_err["msg"] = str(res.get("error") or "Wizz Air real CAPTCHA")
                        _record_real_captcha("WIZZAIR")
                        wizzair_tripped.set()
                return direction, orig, dest, prov, res, allowed_orig_filter, allowed_dest_filter
            return direction, orig, dest, prov, {"provider": prov, "status": "FAILED", "itineraries": []}, allowed_orig_filter, allowed_dest_filter

    JobTuple = tuple[str, str, str, str, str | None, str, int, int, set[str] | None, set[str] | None]
    phase1_jobs: list[JobTuple] = []
    pruned_out_of_network_jobs = 0

    def _enqueue_job(
        target_list: list[JobTuple],
        direction: str,
        o_i: str,
        d_i: str,
        dep_d: str,
        ret_d: str | None,
        prov_name: str,
        dep_fl: int,
        ret_fl: int,
        allowed_o: set[str] | None = None,
        allowed_d: set[str] | None = None,
    ) -> None:
        nonlocal pruned_out_of_network_jobs
        if prov_name in ("ryanair", "wizzair") and not (
            _is_eu_lcc_reachable(o_i, ap_db) and _is_eu_lcc_reachable(d_i, ap_db)
        ):
            pruned_out_of_network_jobs += 1
            return
        target_list.append((direction, o_i, d_i, dep_d, ret_d, prov_name, dep_fl, ret_fl, allowed_o, allowed_d))

    # Auto-enable open-jaw one-way sweeps when smart_diy3 is requested with a return_date
    use_open_jaw = bool((open_jaw or smart_diy3) and return_date)
    dep_slices: list[tuple[str, int]] = dep_win["query_slices"]
    ret_slices: list[tuple[str, int]] = ret_win["query_slices"] if ret_win else []
    wide_main_rt = bool(
        (not use_open_jaw)
        and return_date
        and ret_slices
        and len(dest_list) >= 8
        and len(dep_slices) * len(ret_slices) > 3
        and ret_win_merged
    )

    # Smart metro merge on INBOUND + RT for wide sweeps (>=15 dest hubs) ONLY when inbound/RT metro merge actually runs,
    # AND symmetric destination metro merge on reverse regional one-way sweeps (>=15 origin hubs -> PVG+SHA -> "Shanghai")!
    # Forward OUTBOUND (and forward ONE-WAY) ALWAYS keeps primary & secondary origins separate!
    use_inbound_merge = bool(
        merge_city_inbound and (use_open_jaw or wide_main_rt) and len(dest_list) >= 15 and "kiwi" in prov_list
    )
    if use_inbound_merge:
        inbound_kiwi_targets, merge_city_inbound_applied = _collapse_metro_targets(orig_list)
    else:
        inbound_kiwi_targets, merge_city_inbound_applied = [(o, {o}) for o in orig_list], False

    use_reverse_dest_merge = bool(
        merge_city_inbound and (not return_date) and len(orig_list) >= 15 and len(dest_list) >= 2 and "kiwi" in prov_list
    )
    if use_reverse_dest_merge:
        reverse_dest_kiwi_targets, merge_city_dest_applied = _collapse_metro_targets(dest_list)
    else:
        reverse_dest_kiwi_targets, merge_city_dest_applied = [(d, {d}) for d in dest_list], False

    # Opt-in forward outbound metro merge (default OFF so full-saturation wide regions like EUROPE run direct
    # per-airport concurrent sweeps without wasteful Phase 1A + full Phase 1B double-querying; opt-in via
    # --merge-city-outbound still enforces strict 0-omission via Phase-1B per-airport top-up).
    use_outbound_merge = bool(
        merge_city_outbound
        and (not is_reverse_region)
        and (not wide_main_rt)
        and len(dest_list) >= 15
        and len(orig_list) >= 2
        and "kiwi" in prov_list
    )
    if use_outbound_merge:
        outbound_kiwi_targets, merge_city_outbound_applied = _collapse_metro_targets(orig_list)
    else:
        outbound_kiwi_targets, merge_city_outbound_applied = [(o, {o}) for o in orig_list], False

    primary_out_origins: list[str] = []
    secondary_out_origins: list[str] = []
    if use_inbound_merge and merge_city_inbound_applied:
        for _m_tgt, m_members in inbound_kiwi_targets:
            ordered_m = [o for o in orig_list if o in m_members]
            if ordered_m:
                primary_out_origins.append(ordered_m[0])
                secondary_out_origins.extend(ordered_m[1:])
    else:
        primary_out_origins = list(orig_list)

    # Enqueue 3-Call Region Wide-Radar Seed FIRST (calls #1-#3) so it ALWAYS executes inside the initial burst!
    # Supports BOTH forward regional sweeps (PVG,SHA -> EUROPE) AND reverse regional sweeps (EUROPE -> PVG,SHA)!
    dest_region_hint = _infer_region_hint(dest_list)
    orig_region_hint = _infer_region_hint(orig_list)
    radar_orig = _radar_origin_label(orig_list)
    radar_dest = _radar_origin_label(dest_list)
    raw_dest_tokens = {
        tok.strip().upper()
        for tok in (destinations.split(",") if isinstance(destinations, str) else destinations)
        if str(tok).strip()
    }
    raw_orig_tokens = {
        tok.strip().upper()
        for tok in (origins.split(",") if isinstance(origins, str) else origins)
        if str(tok).strip()
    }
    _WILDCARD_REGIONS = {"EUROPE", "EU_ALL"}
    radar_allows_wildcards = bool(
        raw_dest_tokens & _WILDCARD_REGIONS
        or dest_set >= set(REGION_PRESETS["EUROPE"])
    )
    orig_radar_allows_wildcards = bool(
        raw_orig_tokens & _WILDCARD_REGIONS
        or orig_set >= set(REGION_PRESETS["EUROPE"])
    )
    radar_allowed_dest: set[str] | None = None if radar_allows_wildcards else dest_set
    radar_allowed_orig: set[str] | None = None if orig_radar_allows_wildcards else orig_set
    _VALID_RADAR_REGIONS = ("Europe", "Asia", "North America", "South America", "Oceania", "Africa")
    fwd_region_radar = bool(
        region_radar
        and "kiwi" in prov_list
        and len(dest_list) >= 8
        and radar_orig
        and dest_region_hint in _VALID_RADAR_REGIONS
    )
    rev_region_radar = bool(
        region_radar
        and "kiwi" in prov_list
        and is_reverse_region
        and radar_dest
        and orig_region_hint in _VALID_RADAR_REGIONS
    )
    region_radar_enabled = bool(fwd_region_radar or rev_region_radar)
    if fwd_region_radar:
        if use_open_jaw or not return_date:
            for sd, sfl in dep_slices:
                _enqueue_job(
                    phase1_jobs, "RADAR_OUTBOUND", radar_orig, dest_region_hint, sd, None, "kiwi", sfl, 0, orig_set, radar_allowed_dest
                )
        if use_open_jaw and return_date and ret_slices:
            for rd, rfl in ret_slices:
                _enqueue_job(
                    phase1_jobs, "RADAR_INBOUND", dest_region_hint, radar_orig, rd, None, "kiwi", rfl, 0, radar_allowed_dest, orig_set
                )
        if return_date and ret_slices and (include_roundtrip or not use_open_jaw):
            # Keep radar RT lean: when per-day Cartesian >2 pairs, use compact merged RT slices so radar stays compact
            # while RADAR_OUTBOUND & RADAR_INBOUND still sweep every day individually!
            if len(dep_slices) * len(ret_slices) > 2 and ret_win_merged:
                radar_rt_pairs = [
                    (sd, sfl, rd, rfl)
                    for sd, sfl in dep_win_merged["query_slices"]
                    for rd, rfl in ret_win_merged["query_slices"]
                ][:4]
            else:
                radar_rt_pairs = [(sd, sfl, rd, rfl) for sd, sfl in dep_slices for rd, rfl in ret_slices]
            for sd, sfl, rd, rfl in radar_rt_pairs:
                _enqueue_job(
                    phase1_jobs,
                    "RADAR_ROUNDTRIP",
                    radar_orig,
                    dest_region_hint,
                    sd,
                    rd,
                    "kiwi",
                    sfl,
                    rfl,
                    orig_set,
                    orig_set,
                )
    elif rev_region_radar:
        if use_open_jaw or not return_date:
            for sd, sfl in dep_slices:
                _enqueue_job(
                    phase1_jobs,
                    "RADAR_OUTBOUND" if use_open_jaw else "RADAR_MAIN",
                    orig_region_hint,
                    radar_dest,
                    sd,
                    None,
                    "kiwi",
                    sfl,
                    0,
                    radar_allowed_orig,
                    dest_set,
                )
        if use_open_jaw and return_date and ret_slices:
            for rd, rfl in ret_slices:
                _enqueue_job(
                    phase1_jobs,
                    "RADAR_INBOUND",
                    radar_dest,
                    orig_region_hint,
                    rd,
                    None,
                    "kiwi",
                    rfl,
                    0,
                    dest_set,
                    radar_allowed_orig,
                )
        if return_date and ret_slices and (include_roundtrip or not use_open_jaw):
            if len(dep_slices) * len(ret_slices) > 2 and ret_win_merged:
                rev_rt_pairs = [
                    (sd, sfl, rd, rfl)
                    for sd, sfl in dep_win_merged["query_slices"]
                    for rd, rfl in ret_win_merged["query_slices"]
                ][:4]
            else:
                rev_rt_pairs = [(sd, sfl, rd, rfl) for sd, sfl in dep_slices for rd, rfl in ret_slices]
            for sd, sfl, rd, rfl in rev_rt_pairs:
                _enqueue_job(
                    phase1_jobs,
                    "RADAR_ROUNDTRIP",
                    orig_region_hint,
                    radar_dest,
                    sd,
                    rd,
                    "kiwi",
                    sfl,
                    rfl,
                    radar_allowed_orig,
                    radar_allowed_orig,
                )

    rev_feeder_start: str | None = None
    rev_feeder_end: str | None = None
    fwd_feeder_start: str | None = None
    fwd_feeder_end: str | None = None

    if use_open_jaw and return_date:
        # Inbound FIRST (high priority: return legs carry hard arrival cutoffs & drive total trip feasibility!)
        # Merge same-city metro targets for Kiwi when >=15 hubs (halves inbound calls); keep non-Kiwi / <15 unmerged
        for d in dest_list:
            for p in prov_list:
                targets_in = inbound_kiwi_targets if p == "kiwi" else [(o, {o}) for o in orig_list]
                for o_tgt, allowed_arr in targets_in:
                    if d == o_tgt or (len(allowed_arr) == 1 and d in allowed_arr):
                        continue
                    for rd, rfl in ret_slices:
                        _enqueue_job(
                            phase1_jobs,
                            "INBOUND",
                            d,
                            o_tgt,
                            rd,
                            None,
                            p,
                            rfl,
                            0,
                            None,
                            allowed_arr if o_tgt not in orig_set else None,
                        )
        # Outbound AFTER inbound: primary origins (e.g. PVG) cover 100% of all 39 destination hubs unmerged,
        # OR opt-in collapsed metro origin ("Shanghai") followed by Phase-1B zero-omission per-airport top-up!
        if merge_city_outbound_applied:
            for p in prov_list:
                out_targets_oj = outbound_kiwi_targets if p == "kiwi" else [(o, {o}) for o in primary_out_origins]
                for o_t, allowed_o_t in out_targets_oj:
                    ao_t = allowed_o_t if o_t not in orig_set else None
                    for d in dest_list:
                        if o_t == d or (len(allowed_o_t) == 1 and d in allowed_o_t):
                            continue
                        for sd, sfl in dep_slices:
                            _enqueue_job(phase1_jobs, "OUTBOUND", o_t, d, sd, None, p, sfl, 0, ao_t, None)
        else:
            for o in primary_out_origins:
                for d in dest_list:
                    if o == d:
                        continue
                    for p in prov_list:
                        for sd, sfl in dep_slices:
                            _enqueue_job(phase1_jobs, "OUTBOUND", o, d, sd, None, p, sfl, 0)
    else:
        main_dep_sl = dep_win_merged["query_slices"] if wide_main_rt else dep_slices
        main_ret_sl = (ret_win_merged["query_slices"] if (wide_main_rt and ret_win_merged) else ret_slices)
        for p in prov_list:
            main_orig_targets = (
                inbound_kiwi_targets
                if (wide_main_rt and p == "kiwi" and use_inbound_merge)
                else (
                    outbound_kiwi_targets
                    if ((not return_date) and p == "kiwi" and merge_city_outbound_applied)
                    else [(o, {o}) for o in orig_list]
                )
            )
            main_dest_targets = (
                reverse_dest_kiwi_targets
                if ((not return_date) and p == "kiwi" and merge_city_dest_applied)
                else [(d, {d}) for d in dest_list]
            )
            for o_m, allowed_m in main_orig_targets:
                for d_m, allowed_dm in main_dest_targets:
                    if o_m == d_m or (len(allowed_m) == 1 and d_m in allowed_m) or (len(allowed_dm) == 1 and o_m in allowed_dm):
                        continue
                    ao_m = allowed_m if o_m not in orig_set else None
                    ad_m = allowed_dm if d_m not in dest_set else None
                    if return_date and main_ret_sl:
                        for sd, sfl in main_dep_sl:
                            for rd, rfl in main_ret_sl:
                                _enqueue_job(phase1_jobs, "MAIN", o_m, d_m, sd, rd, p, sfl, rfl, ao_m, ao_m)
                    else:
                        for sd, sfl in dep_slices:
                            _enqueue_job(phase1_jobs, "MAIN", o_m, d_m, sd, None, p, sfl, 0, ao_m, ad_m)

    if expand_dest_gateways_opt and is_reverse_region and dest_gateways_added and "kiwi" in prov_list:
        gw_orig_lbl = orig_region_hint if orig_region_hint in _VALID_RADAR_REGIONS else orig_list[0]
        gw_dest_lbl = radar_dest or dest_list[0]
        rev_feeder_start = dep_win["start"]
        rev_feeder_end = dep_win["end"]
        try:
            d_start_rev = date.fromisoformat(dep_win["start"])
            d_end_rev = date.fromisoformat(dep_win["end"])
            next_d = d_end_rev + timedelta(days=1)
            if arrive_before_local:
                arr_d_str = str(arrive_before_local)[:10]
                rev_feeder_end = arr_d_str if next_d.isoformat() > arr_d_str else next_d.isoformat()
            else:
                rev_feeder_end = next_d.isoformat()
            if rev_feeder_end < rev_feeder_start:
                rev_feeder_end = rev_feeder_start
            rev_span = (date.fromisoformat(rev_feeder_end) - d_start_rev).days + 1
        except ValueError:
            rev_feeder_end = dep_win["end"]
            rev_span = 1
        rev_feeder_win = _resolve_date_window(
            rev_feeder_start, rev_feeder_end, per_day=bool(per_day and rev_span <= 14)
        )
        for gw in dest_gateways_added:
            for sd, sfl in dep_slices:
                _enqueue_job(phase1_jobs, "GATEWAY_DEST", gw_orig_lbl, gw, sd, None, "kiwi", sfl, 0, radar_allowed_orig, {gw})
            hsr_ref_d = _get_hsr_gateway_ref(dest_list, gw)
            if not (hsr_ref_d and hsr_ref_d.get("hsr_only")):
                for fd, ffl in rev_feeder_win["query_slices"]:
                    _enqueue_job(phase1_jobs, "GATEWAY_FEEDER", gw, gw_dest_lbl, fd, None, "kiwi", ffl, 0, {gw}, dest_set)

    # Symmetric opt-in origin nearby intercontinental gateways on wide forward-region sweeps
    # Per-day full-window feeder coverage: [dep_win.start - 1d .. dep_win.end] (no missed same-day feeders on last window day!)
    if expand_origin_gateways_opt and is_forward_region and origin_gateways_added and "kiwi" in prov_list:
        gw_o_dest_lbl = dest_region_hint if dest_region_hint in _VALID_RADAR_REGIONS else dest_list[0]
        gw_o_orig_lbl = radar_orig or orig_list[0]
        fwd_feeder_start = dep_win["start"]
        fwd_feeder_end = dep_win["end"]
        try:
            d_start_fwd = date.fromisoformat(dep_win["start"])
            d_end_fwd = date.fromisoformat(dep_win["end"])
            fwd_feeder_start = (d_start_fwd - timedelta(days=1)).isoformat()
            if depart_after_local:
                dep_d_str = str(depart_after_local)[:10]
                if len(dep_d_str) == 10 and dep_d_str > fwd_feeder_start:
                    fwd_feeder_start = dep_d_str
            if fwd_feeder_start > fwd_feeder_end:
                fwd_feeder_start = fwd_feeder_end
            fwd_span = (d_end_fwd - date.fromisoformat(fwd_feeder_start)).days + 1
        except ValueError:
            fwd_feeder_start = dep_win["start"]
            fwd_span = 1
        fwd_feeder_win = _resolve_date_window(
            fwd_feeder_start, fwd_feeder_end, per_day=bool(per_day and fwd_span <= 14)
        )
        for gw in origin_gateways_added:
            for sd, sfl in dep_slices:
                _enqueue_job(phase1_jobs, "GATEWAY_ORIGIN", gw, gw_o_dest_lbl, sd, None, "kiwi", sfl, 0, {gw}, radar_allowed_dest)
            hsr_ref_o = _get_hsr_gateway_ref(orig_list, gw)
            if not (hsr_ref_o and hsr_ref_o.get("hsr_only")):
                for fd, ffl in fwd_feeder_win["query_slices"]:
                    _enqueue_job(phase1_jobs, "GATEWAY_ORIGIN_FEEDER", gw_o_orig_lbl, gw, fd, None, "kiwi", ffl, 0, orig_set, {gw})

    outbound_oneways: list[dict[str, Any]] = []
    inbound_oneways: list[dict[str, Any]] = []
    direct_itineraries: list[dict[str, Any]] = []
    outbound_leads: list[dict[str, Any]] = []
    out_of_region_radar_leads: list[dict[str, Any]] = []
    raw_search_records: list[dict[str, Any]] = []
    seen_archive_keys: set[str] = set()
    seen_ow_keys: set[str] = set()
    seen_rt_keys: set[str] = set()
    radar_dark_horse_hubs: list[str] = []
    radar_dark_horse_details: list[dict[str, str]] = []
    gateway_dest_cands: dict[str, list[dict[str, Any]]] = {}
    gateway_feeder_cands: dict[str, list[dict[str, Any]]] = {}
    gateway_origin_cands: dict[str, list[dict[str, Any]]] = {}
    gateway_origin_feeder_cands: dict[str, list[dict[str, Any]]] = {}
    coverage: list[dict[str, Any]] = []
    prov_tallies: dict[str, dict[str, int]] = {}
    multi_drift_signals: list[dict[str, Any]] = []
    multi_drift_lock = threading.Lock()
    price_insights: dict[str, Any] | None = None
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Optional hard earliest-departure cutoff & arrival cutoff pruning
    dep_cutoff_utc: datetime | None = None
    dep_cutoff_pruned_count = 0
    if depart_after_local:
        dep_cutoff_utc = parse_dt_to_utc(depart_after_local, depart_after_tz or "Asia/Shanghai")
    arr_cutoff_utc: datetime | None = None
    arr_cutoff_pruned_count = 0
    if arrive_before_local:
        arr_cutoff_utc = parse_dt_to_utc(arrive_before_local, arrive_before_tz or "Asia/Shanghai")

    # Lightweight approximate FX rates ONLY for pre-screen mixed-currency sorting (never replaces official CFETS/ECB FX!)
    approx_fx_sort: dict[str, float] = {
        "CNY": 1.0, "EUR": 7.85, "USD": 7.25, "GBP": 9.15, "HKD": 0.93, "JPY": 0.048,
        "KRW": 0.0052, "SGD": 5.40, "AUD": 4.70, "CAD": 5.20, "CHF": 8.20, "THB": 0.21,
        "MYR": 1.63, "PLN": 1.82, "HUF": 0.0195, "CZK": 0.31, "AED": 1.97, "QAR": 1.99,
        "TRY": 0.21, "SEK": 0.68, "NOK": 0.66, "DKK": 1.05,
    }
    try:
        from ranking_engine import load_baggage_fees as _lbf
        for _fk, _fv in ((_lbf().get("approx_fx_to_cny") or {})).items():
            approx_fx_sort[str(_fk).upper()] = float(_fv)
    except Exception:
        pass

    def _approx_cny_total(tks_list: list[dict[str, Any]]) -> float:
        tot = 0.0
        for _tk in tks_list:
            try:
                p_v = float(_tk.get("price_orig") or 0)
            except Exception:
                return 1e12
            c_v = str(_tk.get("currency") or "CNY").strip().upper()
            tot += p_v * approx_fx_sort.get(c_v, 7.5)
        return tot if tot > 0 else 1e12

    def _archive_record(rec: dict[str, Any] | None) -> None:
        if rec and rec["record_key"] not in seen_archive_keys:
            seen_archive_keys.add(rec["record_key"])
            raw_search_records.append(rec)

    def _it_dedup_sig(legs_in: list[dict[str, Any]], tks_in: list[dict[str, Any]]) -> str:
        fn_parts = [
            f"{s.get('operating_flight_no') or s.get('flight_no') or ''}@{str(s.get('dep_local') or '')[:16]}"
            for lg in legs_in
            for s in (lg.get("segments") or [])
        ]
        tk_parts = [f"{t.get('seller') or ''}:{t.get('currency') or ''}:{t.get('price_orig') or ''}" for t in tks_in]
        return "|".join(fn_parts) + "#" + "|".join(tk_parts)

    def _in_allowed_date_window(direction_lbl: str, legs_in: list[dict[str, Any]]) -> bool:
        if direction_lbl == "GATEWAY_FEEDER":
            if not legs_in:
                return False
            s0_r = legs_in[0].get("segments") or []
            if not s0_r:
                return False
            d0_r = str(s0_r[0].get("dep_local") or "")[:10]
            if len(d0_r) == 10:
                if rev_feeder_start and d0_r < rev_feeder_start:
                    return False
                if rev_feeder_end and d0_r > rev_feeder_end:
                    return False
            return True
        if direction_lbl == "GATEWAY_ORIGIN_FEEDER":
            if not legs_in:
                return False
            s0_f = legs_in[0].get("segments") or []
            if not s0_f:
                return False
            d0_f = str(s0_f[0].get("dep_local") or "")[:10]
            if len(d0_f) == 10:
                if fwd_feeder_start and d0_f < fwd_feeder_start:
                    return False
                if fwd_feeder_end and d0_f > fwd_feeder_end:
                    return False
            return True
        if not legs_in:
            return False
        s0 = legs_in[0].get("segments") or []
        if not s0:
            return False
        d0_str = str(s0[0].get("dep_local") or "")[:10]
        if direction_lbl in ("INBOUND", "RADAR_INBOUND"):
            if ret_win and ret_win["strict_filter"] and len(d0_str) == 10 and d0_str not in ret_win["allowed_dates"]:
                return False
            return True
        if dep_win["strict_filter"] and len(d0_str) == 10 and d0_str not in dep_win["allowed_dates"]:
            return False
        if len(legs_in) >= 2 and ret_win and ret_win["strict_filter"]:
            s1 = legs_in[1].get("segments") or []
            if s1:
                d1_str = str(s1[0].get("dep_local") or "")[:10]
                if len(d1_str) == 10 and d1_str not in ret_win["allowed_dates"]:
                    return False
        return True

    def _process_job_batch(batch: list[JobTuple]) -> None:
        nonlocal price_insights, dep_cutoff_pruned_count, arr_cutoff_pruned_count
        if not batch:
            return
        import sys

        multi_dep_slice = len(dep_slices) > 1
        multi_ret_slice = len(ret_slices) > 1
        batch_total = len(batch)
        batch_done = 0
        batch_t0 = time.monotonic()

        def _maybe_emit_batch_progress() -> None:
            if batch_total < 20 or (batch_done % 25 != 0 and batch_done != batch_total):
                return
            el_b = time.monotonic() - batch_t0
            if el_b < 2.0:
                return
            try:
                tot_pr = sum(int(v.get("priced", 0)) for v in prov_tallies.values())
                tot_blk = sum(int(v.get("blocked", 0)) for v in prov_tallies.values())
                tot_fl = sum(int(v.get("failed", 0)) for v in prov_tallies.values())
                sys.stderr.write(
                    f"[flight-monitor] sweep progress {batch_done}/{batch_total} "
                    f"({el_b:.1f}s, kiwi_mode={kiwi_session_mode if 'kiwi' in prov_list else 'unused'}, "
                    f"priced={tot_pr}, blocked={tot_blk}, failed={tot_fl})\n"
                )
                sys.stderr.flush()
            except Exception:
                pass

        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            futs = {pool.submit(_query_pair_provider, *j): j for j in batch}
            for fut in as_completed(futs):
                batch_done += 1
                j_meta = futs[fut]
                j_dep_d, j_ret_d, j_dep_fl, j_ret_fl = j_meta[3], j_meta[4], j_meta[6], j_meta[7]
                try:
                    direction, orig, dest, prov, res, allowed_o, allowed_d = fut.result()
                except Exception as fut_exc:
                    direction, orig, dest, _, _, prov, _, _, allowed_o, allowed_d = j_meta
                    prov_lbl_ex = {"kiwi": "Kiwi", "google": "Google_Flights", "ryanair": "Ryanair", "wizzair": "WizzAir"}.get(prov, str(prov))
                    res = {
                        "provider": prov_lbl_ex,
                        "status": "FAILED",
                        "itineraries": [],
                        "error": f"Worker exception: {fut_exc}",
                    }
                plbl = str(res.get("provider") or prov)
                st = str(res.get("status") or "FAILED").upper()
                is_rt_job = bool(direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP") or (direction == "MAIN" and return_date))
                its_raw_j = res.get("itineraries") or []
                _rt_orig_p = list(allowed_o) if allowed_o else ([orig] if (orig and len(str(orig)) == 3) else None)
                _rt_dest_p = (
                    [dest]
                    if (not direction.startswith("RADAR_") and dest and len(str(dest)) == 3)
                    else (list(dest_set) if (direction == "RADAR_ROUNDTRIP" and not radar_allows_wildcards) else None)
                )
                its, extra_unpaired_j = _split_roundtrip_complete_and_leads(
                    its_raw_j,
                    is_roundtrip=is_rt_job,
                    orig_pool=_rt_orig_p,
                    dest_pool=_rt_dest_p,
                    allowed_dep_dates=(dep_win["allowed_dates"] if (is_rt_job and dep_win) else None),
                    allowed_ret_dates=(ret_win["allowed_dates"] if (is_rt_job and ret_win) else None),
                    require_same_hub=(is_rt_job and not open_jaw),
                )
                if is_rt_job and extra_unpaired_j and not its and st == "PRICED":
                    st = "PARTIAL_OUTBOUND_ONLY"
                for ld_j in list(res.get("outbound_leads") or []) + extra_unpaired_j:
                    if isinstance(ld_j, dict):
                        ld_cp = dict(ld_j)
                        ld_cp.setdefault("provider", plbl)
                        ld_cp.setdefault("direction", direction)
                        outbound_leads.append(ld_cp)
                tally = prov_tallies.setdefault(plbl, {"priced": 0, "no_fare": 0, "blocked": 0, "failed": 0})
                if st == "PRICED":
                    tally["priced"] += 1
                elif st == "NO_FARE":
                    tally["no_fare"] += 1
                elif "BLOCKED" in st:
                    tally["blocked"] += 1
                else:
                    tally["failed"] += 1
                _maybe_emit_batch_progress()
                if res.get("price_insights") and price_insights is None:
                    price_insights = res["price_insights"]
                if isinstance(res.get("upstream_drift_signal"), dict):
                    with multi_drift_lock:
                        multi_drift_signals.append(res["upstream_drift_signal"])

                if direction in ("INBOUND", "RADAR_INBOUND"):
                    date_lbl = j_dep_d if multi_ret_slice else (ret_win["window_label"] if ret_win else (return_date or j_dep_d))
                elif (direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP", "MAIN")) and j_ret_d:
                    d_part = (f"{j_dep_d}f{j_dep_fl}" if j_dep_fl > 0 else j_dep_d) if multi_dep_slice else dep_win["window_label"]
                    r_part = (f"{j_ret_d}f{j_ret_fl}" if j_ret_fl > 0 else j_ret_d) if multi_ret_slice else (ret_win["window_label"] if ret_win else j_ret_d)
                    date_lbl = f"{d_part}..{r_part}"
                elif direction in ("GATEWAY_FEEDER", "GATEWAY_ORIGIN_FEEDER"):
                    date_lbl = f"{j_dep_d}f{j_dep_fl}" if j_dep_fl > 0 else j_dep_d
                else:
                    date_lbl = j_dep_d if multi_dep_slice else dep_win["window_label"]
                unit_key = f"{plbl}|MULTI_{direction}|{orig}|{dest}|{date_lbl}"
                coverage.append(
                    {
                        "unit_key": unit_key,
                        "source": plbl,
                        "purchase_structure": "ROUND_TRIP" if (direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP") or (not use_open_jaw and return_date)) else "ONE_WAY",
                        "dep_iata": orig,
                        "dest_scope": dest,
                        "date_cond": date_lbl,
                        "planned": 1,
                        "attempted": 1,
                        "status": st,
                        "queried_at_utc": now_iso,
                        "evidence": str(res.get("manual_url") or ""),
                        "error_detail": str(res.get("error") or ""),
                        "remediation": str(res.get("remediation") or ""),
                    }
                )
                # Track metro-merged outbound Kiwi saturation/empty hubs for Phase-1B 0-omission per-airport top-up
                if (
                    merge_city_outbound_applied
                    and prov == "kiwi"
                    and allowed_o is not None
                    and len(allowed_o) >= 2
                    and direction in ("OUTBOUND", "MAIN")
                    and dest in dest_set
                ):
                    if len(its) >= 14 or len(its) == 0 or st != "PRICED":
                        p1_out_saturated_dests.add(dest)
                    for _it_m in its:
                        _tks_m = _it_m.get("tickets") or []
                        if _tks_m:
                            _cny_m = _approx_cny_total(_tks_m)
                            if dest not in p1_out_best_by_dest or _cny_m < p1_out_best_by_dest[dest]:
                                p1_out_best_by_dest[dest] = _cny_m
                is_radar = direction.startswith("RADAR_")
                for idx_i, it in enumerate(its):
                    it_legs = it.get("legs") or []
                    tks = it.get("tickets") or []
                    if not it_legs or not tks:
                        continue
                    s_first = it_legs[0].get("segments") or []
                    s_last = it_legs[-1].get("segments") or []
                    if not s_first or not s_last:
                        continue
                    dep_ap = str(s_first[0].get("dep_iata") or "").strip().upper()
                    arr_ap_first = str(s_first[-1].get("arr_iata") or "").strip().upper()
                    arr_ap_last = str(s_last[-1].get("arr_iata") or "").strip().upper()
                    out_of_scope = False
                    if allowed_o is not None and dep_ap not in allowed_o:
                        out_of_scope = True
                    if allowed_d is not None and arr_ap_last not in allowed_d:
                        out_of_scope = True
                    if direction == "RADAR_ROUNDTRIP":
                        if is_reverse_region:
                            if arr_ap_first not in dest_set:
                                out_of_scope = True
                            if radar_allowed_orig is not None and dep_ap not in radar_allowed_orig:
                                out_of_scope = True
                        elif radar_allowed_dest is not None and arr_ap_first not in radar_allowed_dest:
                            out_of_scope = True
                    if out_of_scope:
                        if is_radar:
                            out_of_region_radar_leads.append({
                                "direction": direction,
                                "provider": plbl,
                                "origin": dep_ap,
                                "dest": arr_ap_first,
                                "approx_cny": round(_approx_cny_total(tks), 2),
                                "dep_local": str(s_first[0].get("dep_local") or ""),
                                "booking_url": str(tks[0].get("booking_url") or ""),
                                "reason": "OUT_OF_REQUESTED_REGION_POOL",
                            })
                        continue
                    # Strict multi-day window pruning (eliminates spillover days on even-day/asymmetric ranges)
                    if not _in_allowed_date_window(direction, it_legs):
                        continue

                    if direction in ("GATEWAY_DEST", "GATEWAY_FEEDER", "GATEWAY_ORIGIN", "GATEWAY_ORIGIN_FEEDER"):
                        gw_cutoff_missed = False
                        gw_cutoff_reason = ""
                        if dep_cutoff_utc is not None and direction in ("GATEWAY_ORIGIN", "GATEWAY_ORIGIN_FEEDER", "GATEWAY_DEST"):
                            first_s_gw = s_first[0]
                            dc_gw = str(first_s_gw.get("dep_iata") or "").strip().upper()
                            try:
                                d_u_gw = parse_dt_to_utc(str(first_s_gw["dep_local"]), first_s_gw.get("dep_tz") or airport_tz(dc_gw))
                                if d_u_gw < dep_cutoff_utc:
                                    gw_cutoff_missed = True
                                    gw_cutoff_reason = f"{direction}_DEP_CUTOFF_PRUNED (<{depart_after_local})"
                            except Exception:
                                pass
                        if (not gw_cutoff_missed) and arr_cutoff_utc is not None and (direction in ("GATEWAY_DEST", "GATEWAY_FEEDER") or not use_open_jaw):
                            last_s_gw = s_last[-1]
                            ac_gw = str(last_s_gw.get("arr_iata") or "").strip().upper()
                            try:
                                a_u_gw = parse_dt_to_utc(str(last_s_gw["arr_local"]), last_s_gw.get("arr_tz") or airport_tz(ac_gw))
                                if a_u_gw >= arr_cutoff_utc:
                                    gw_cutoff_missed = True
                                    gw_cutoff_reason = f"{direction}_CUTOFF_PRUNED (>{arrive_before_local})"
                            except Exception:
                                pass
                        gw_note = (
                            gw_cutoff_reason
                            if gw_cutoff_missed
                            else ("NEARBY_GATEWAY_REF" if direction in ("GATEWAY_DEST", "GATEWAY_ORIGIN") else "GATEWAY_FEEDER_REF")
                        )
                        _archive_record(
                            _build_raw_search_record(
                                legs=it_legs,
                                tickets=tks,
                                record_type=direction,
                                direction="OUTBOUND",
                                search_mode=norm_mode,
                                source=plbl,
                                status_note=gw_note,
                                coverage_unit=unit_key,
                                approx_fx=approx_fx_sort,
                            )
                        )
                        if gw_cutoff_missed:
                            continue
                        cny_est = _approx_cny_total(tks)
                        dep_loc_gw = str(s_first[0].get("dep_local") or "")
                        arr_loc_gw = str(s_last[-1].get("arr_local") or "")
                        dep_u_gw = arr_u_gw = None
                        try:
                            dep_u_gw = parse_dt_to_utc(dep_loc_gw, s_first[0].get("dep_tz") or airport_tz(dep_ap))
                        except Exception:
                            dep_u_gw = None
                        try:
                            arr_u_gw = parse_dt_to_utc(arr_loc_gw, s_last[-1].get("arr_tz") or airport_tz(arr_ap_last))
                        except Exception:
                            arr_u_gw = None
                        if direction == "GATEWAY_DEST":
                            gw_k = arr_ap_last
                            if gw_k:
                                gateway_dest_cands.setdefault(gw_k, []).append(
                                    {
                                        "gateway": gw_k,
                                        "origin": dep_ap,
                                        "dest": arr_ap_last,
                                        "dep_local": dep_loc_gw,
                                        "arr_local": arr_loc_gw,
                                        "approx_cny": round(cny_est, 2),
                                        "flights": "+".join(str(s.get("operating_flight_no") or "") for s in s_first),
                                        "booking_url": str(tks[0].get("booking_url") or ""),
                                        "_dep_utc": dep_u_gw,
                                        "_arr_utc": arr_u_gw,
                                    }
                                )
                        elif direction == "GATEWAY_FEEDER":
                            gw_k = dep_ap
                            if gw_k:
                                gateway_feeder_cands.setdefault(gw_k, []).append(
                                    {
                                        "gateway": gw_k,
                                        "origin": dep_ap,
                                        "dest": arr_ap_last,
                                        "dep_local": dep_loc_gw,
                                        "arr_local": arr_loc_gw,
                                        "approx_cny": round(cny_est, 2),
                                        "flights": "+".join(str(s.get("operating_flight_no") or "") for s in s_first),
                                        "booking_url": str(tks[0].get("booking_url") or ""),
                                        "_dep_utc": dep_u_gw,
                                        "_arr_utc": arr_u_gw,
                                    }
                                )
                        elif direction == "GATEWAY_ORIGIN":
                            gw_k = dep_ap
                            if gw_k:
                                gateway_origin_cands.setdefault(gw_k, []).append(
                                    {
                                        "gateway": gw_k,
                                        "origin": dep_ap,
                                        "dest": arr_ap_last,
                                        "dep_local": dep_loc_gw,
                                        "arr_local": arr_loc_gw,
                                        "approx_cny": round(cny_est, 2),
                                        "flights": "+".join(str(s.get("operating_flight_no") or "") for s in s_first),
                                        "booking_url": str(tks[0].get("booking_url") or ""),
                                        "_dep_utc": dep_u_gw,
                                        "_arr_utc": arr_u_gw,
                                    }
                                )
                        else:  # GATEWAY_ORIGIN_FEEDER
                            gw_k = arr_ap_last
                            if gw_k:
                                gateway_origin_feeder_cands.setdefault(gw_k, []).append(
                                    {
                                        "gateway": gw_k,
                                        "origin": dep_ap,
                                        "dest": arr_ap_last,
                                        "dep_local": dep_loc_gw,
                                        "arr_local": arr_loc_gw,
                                        "approx_cny": round(cny_est, 2),
                                        "flights": "+".join(str(s.get("operating_flight_no") or "") for s in s_first),
                                        "booking_url": str(tks[0].get("booking_url") or ""),
                                        "_dep_utc": dep_u_gw,
                                        "_arr_utc": arr_u_gw,
                                    }
                                )
                        continue

                    # Track newly discovered out-of-preset dark-horse airports across ALL non-gateway jobs
                    # (captures both RADAR_* finds like KRK and city-level secondary airports like WMI/CRL!).
                    if is_reverse_region:
                        if direction in ("INBOUND", "RADAR_INBOUND"):
                            hub_cand = arr_ap_first
                            q_tok = dest
                        else:
                            hub_cand = dep_ap
                            q_tok = orig
                    elif direction in ("OUTBOUND", "RADAR_OUTBOUND", "ROUND_TRIP", "RADAR_ROUNDTRIP"):
                        hub_cand = arr_ap_first
                        q_tok = dest
                    elif direction in ("INBOUND", "RADAR_INBOUND", "RADAR_MAIN"):
                        hub_cand = dep_ap
                        q_tok = orig
                    else:
                        hub_cand = arr_ap_first
                        q_tok = dest
                    if hub_cand and hub_cand not in dest_set and hub_cand not in orig_set and hub_cand not in radar_dark_horse_hubs:
                        radar_dark_horse_hubs.append(hub_cand)
                        cc_dh = str((ap_db.get(hub_cand) or {}).get("country") or "")
                        radar_dark_horse_details.append(
                            {
                                "iata": hub_cand,
                                "country": cc_dh,
                                "metro_hint": _infer_dark_horse_metro_hint(hub_cand, query_token=q_tok, ap_db=ap_db),
                                "discovered_via": direction,
                            }
                        )

                    # Evaluate earliest-departure & arrival deadline cutoffs
                    cutoff_missed = False
                    cutoff_reason_lbl = ""
                    if dep_cutoff_utc is not None and direction in ("MAIN", "OUTBOUND", "RADAR_OUTBOUND", "RADAR_MAIN", "ROUND_TRIP", "RADAR_ROUNDTRIP"):
                        first_s = s_first[0]
                        dc_m = str(first_s.get("dep_iata") or "").strip().upper()
                        try:
                            d_u_m = parse_dt_to_utc(str(first_s["dep_local"]), first_s.get("dep_tz") or airport_tz(dc_m))
                            if d_u_m < dep_cutoff_utc:
                                cutoff_missed = True
                                cutoff_reason_lbl = f"DEP_CUTOFF_PRUNED (<{depart_after_local})"
                                dep_cutoff_pruned_count += 1
                        except Exception:
                            pass
                    if (not cutoff_missed) and arr_cutoff_utc is not None and (
                        direction in ("INBOUND", "RADAR_INBOUND", "ROUND_TRIP", "RADAR_ROUNDTRIP", "RADAR_MAIN")
                        or (not use_open_jaw)
                    ):
                        last_s = s_last[-1]
                        ac = str(last_s.get("arr_iata") or "").strip().upper()
                        try:
                            a_u = parse_dt_to_utc(str(last_s["arr_local"]), last_s.get("arr_tz") or airport_tz(ac))
                            if a_u >= arr_cutoff_utc:
                                cutoff_missed = True
                                cutoff_reason_lbl = f"CUTOFF_PRUNED (>{arrive_before_local})"
                                arr_cutoff_pruned_count += 1
                        except Exception:
                            pass

                    rec_type_map = {
                        "OUTBOUND": "OUTBOUND_ONEWAY",
                        "INBOUND": "INBOUND_ONEWAY",
                        "ROUND_TRIP": "ROUND_TRIP",
                        "RADAR_OUTBOUND": "RADAR_OUTBOUND",
                        "RADAR_INBOUND": "RADAR_INBOUND",
                        "RADAR_ROUNDTRIP": "RADAR_ROUNDTRIP",
                        "RADAR_MAIN": "RADAR_ONEWAY",
                        "MAIN": "ROUND_TRIP" if return_date else "ONE_WAY",
                    }
                    dir_lbl = (
                        "RETURN" if direction in ("INBOUND", "RADAR_INBOUND")
                        else ("ROUND_TRIP" if direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP") or (direction == "MAIN" and return_date) else "OUTBOUND")
                    )
                    _archive_record(
                        _build_raw_search_record(
                            legs=it_legs,
                            tickets=tks,
                            record_type=rec_type_map.get(direction, direction),
                            direction=dir_lbl,
                            search_mode=norm_mode,
                            source=plbl,
                            status_note=(cutoff_reason_lbl if cutoff_missed else "INCLUDED"),
                            coverage_unit=unit_key,
                            approx_fx=approx_fx_sort,
                        )
                    )
                    if cutoff_missed:
                        continue

                    it_copy = dict(it)
                    it_copy.setdefault("coverage_unit", unit_key)
                    if not use_open_jaw or direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP"):
                        if return_date and len(it_legs) < 2:
                            continue
                        rt_sig = _it_dedup_sig(it_legs, tks)
                        if rt_sig in seen_rt_keys:
                            continue
                        seen_rt_keys.add(rt_sig)
                        if direction in ("ROUND_TRIP", "RADAR_ROUNDTRIP"):
                            it_copy["itinerary_id"] = f"rt-{plbl[:2].lower()}-{dep_ap.lower()}-{arr_ap_first.lower()}-{len(direct_itineraries)+1:03d}"
                        direct_itineraries.append(it_copy)
                        continue

                    ow_dir = "OUTBOUND" if direction in ("OUTBOUND", "RADAR_OUTBOUND") else "INBOUND"
                    ow_sig = ow_dir + "|" + _it_dedup_sig(it_legs[:1], tks)
                    if ow_sig in seen_ow_keys:
                        continue
                    seen_ow_keys.add(ow_sig)
                    ow_obj = {
                        "id": f"{ow_dir[:2].lower()}-{plbl[:2].lower()}-{dep_ap.lower()}-{arr_ap_first.lower()}-{len(seen_ow_keys):03d}",
                        "coverage_unit": unit_key,
                        "segments": s_first,
                        "tickets": tks,
                        "price_sort": _approx_cny_total(tks),
                    }
                    if ow_dir == "OUTBOUND":
                        outbound_oneways.append(ow_obj)
                    else:
                        inbound_oneways.append(ow_obj)

    # Execute Phase 1A: 3-call Region Wide-Radar (first!) + primary outbound 39 hubs + inbound 39 hubs
    p1_out_best_by_dest: dict[str, float] = {}
    p1_out_saturated_dests: set[str] = set()
    outbound_topup_hub_list: list[str] = []
    t_p1 = time.perf_counter()
    _process_job_batch(phase1_jobs)

    # Phase 1B:
    # (a) Opt-in --merge-city-outbound zero-omission per-airport top-up on Top-K cheapest hubs + ALL saturated/empty hubs
    # (b) Otherwise, secondary same-metro origins (e.g. SHA) query Top 12 dynamically cheapest hubs separately
    phase1b_jobs: list[JobTuple] = []
    if merge_city_outbound_applied:
        top_k_out = max(4, int(outbound_topup_hubs or 8))
        ranked_out_dests = sorted(
            [h for h in dest_list if h not in orig_set],
            key=lambda h: (p1_out_best_by_dest.get(h, 1e12), dest_list.index(h)),
        )
        topup_set: set[str] = set(ranked_out_dests[:top_k_out]) | (p1_out_saturated_dests & dest_set)
        outbound_topup_hub_list = [h for h in ranked_out_dests if h in topup_set]
        topup_dir = "OUTBOUND" if (use_open_jaw and return_date) else "MAIN"
        collapsed_orig_members: list[str] = []
        for _mt, m_set in outbound_kiwi_targets:
            if len(m_set) >= 2:
                for _om in orig_list:
                    if _om in m_set and _om not in collapsed_orig_members:
                        collapsed_orig_members.append(_om)
        for o_indiv in collapsed_orig_members:
            for d_tu in outbound_topup_hub_list:
                if o_indiv == d_tu:
                    continue
                for sd, sfl in dep_slices:
                    _enqueue_job(phase1b_jobs, topup_dir, o_indiv, d_tu, sd, None, "kiwi", sfl, 0)
        _process_job_batch(phase1b_jobs)
    elif use_open_jaw and return_date and secondary_out_origins:
        best_p1_out: dict[str, float] = {}
        for ow in outbound_oneways:
            segs = ow.get("segments") or []
            if segs:
                h = str(segs[-1].get("arr_iata") or "").strip().upper()
                if h and (h not in best_p1_out or ow["price_sort"] < best_p1_out[h]):
                    best_p1_out[h] = ow["price_sort"]
        sec_hub_pool = sorted(
            [h for h in dest_list if h not in orig_set],
            key=lambda h: (best_p1_out.get(h, 1e12), dest_list.index(h)),
        )[:12]
        for o_sec in secondary_out_origins:
            for d_sec in sec_hub_pool:
                if o_sec == d_sec:
                    continue
                for p in prov_list:
                    for sd, sfl in dep_slices:
                        _enqueue_job(phase1b_jobs, "OUTBOUND", o_sec, d_sec, sd, None, p, sfl, 0)
        _process_job_batch(phase1b_jobs)
    phase1_elapsed = round(time.perf_counter() - t_p1, 2)

    outbound_oneways.sort(key=lambda x: x["price_sort"])
    inbound_oneways.sort(key=lambda x: x["price_sort"])

    # Phase 2: Dynamic Top-K Round-Trip Hub Pairing (symmetric for forward AND reverse open-jaw!)
    phase2_jobs: list[JobTuple] = []
    dynamic_rt_hubs: list[str] = []
    phase2_elapsed = 0.0
    if use_open_jaw and include_roundtrip and return_date and ret_slices:
        best_out_by_hub: dict[str, float] = {}
        best_out_day_by_hub: dict[str, str] = {}
        for ow in outbound_oneways:
            segs = ow.get("segments") or []
            if segs:
                h = str((segs[0].get("dep_iata") if is_reverse_region else segs[-1].get("arr_iata")) or "").strip().upper()
                d_day = str(segs[0].get("dep_local") or "")[:10]
                if h and (h not in best_out_by_hub or ow["price_sort"] < best_out_by_hub[h]):
                    best_out_by_hub[h] = ow["price_sort"]
                    if len(d_day) == 10:
                        best_out_day_by_hub[h] = d_day
        best_in_by_hub: dict[str, float] = {}
        best_in_day_by_hub: dict[str, str] = {}
        for iw in inbound_oneways:
            segs = iw.get("segments") or []
            if segs:
                h = str((segs[-1].get("arr_iata") if is_reverse_region else segs[0].get("dep_iata")) or "").strip().upper()
                r_day = str(segs[0].get("dep_local") or "")[:10]
                if h and (h not in best_in_by_hub or iw["price_sort"] < best_in_by_hub[h]):
                    best_in_by_hub[h] = iw["price_sort"]
                    if len(r_day) == 10:
                        best_in_day_by_hub[h] = r_day
        best_rt_by_hub: dict[str, float] = {}
        for rt_it in direct_itineraries:
            lgs = rt_it.get("legs") or []
            s0 = (lgs[0].get("segments") or []) if lgs else []
            if s0:
                h = str((s0[0].get("dep_iata") if is_reverse_region else s0[-1].get("arr_iata")) or "").strip().upper()
                sc = _approx_cny_total(rt_it.get("tickets") or [])
                if h and (h not in best_rt_by_hub or sc < best_rt_by_hub[h]):
                    best_rt_by_hub[h] = sc

        hub_source_list = orig_list if is_reverse_region else dest_list
        anchor_excl_set = dest_set if is_reverse_region else orig_set
        candidate_hubs: list[str] = []
        for h in list(hub_source_list) + list(radar_dark_horse_hubs):
            if h and h not in anchor_excl_set and h not in candidate_hubs:
                candidate_hubs.append(h)

        def _hub_rt_score(h: str) -> tuple[float, int]:
            o_p = best_out_by_hub.get(h)
            i_p = best_in_by_hub.get(h)
            r_p = best_rt_by_hub.get(h)
            est = 1e12
            if o_p is not None and i_p is not None:
                est = min(est, o_p + i_p)
            elif o_p is not None:
                est = min(est, o_p * 2.05)
            elif i_p is not None:
                est = min(est, i_p * 2.05)
            if r_p is not None:
                est = min(est, r_p)
            orig_rank = hub_source_list.index(h) if h in hub_source_list else (len(hub_source_list) + 1)
            return (est, orig_rank)

        ranked_hubs = sorted(candidate_hubs, key=_hub_rt_score)
        rt_cap = _parse_max_rt_hubs(max_roundtrip_hubs, len(ranked_hubs))
        dynamic_rt_hubs = ranked_hubs[:rt_cap]
        for hub_rt in dynamic_rt_hubs:
            for p in prov_list:
                if is_reverse_region:
                    anchor_rt_targets = reverse_dest_kiwi_targets[:2] if (p == "kiwi" and merge_city_dest_applied) else [(d_a, {d_a}) for d_a in dest_list[:2]]
                else:
                    anchor_rt_targets = inbound_kiwi_targets[:2] if (p == "kiwi" and use_inbound_merge) else [(o_a, {o_a}) for o_a in orig_list[:2]]
                for anc_rt, allowed_anc_rt in anchor_rt_targets:
                    if anc_rt == hub_rt or (len(allowed_anc_rt) == 1 and hub_rt in allowed_anc_rt):
                        continue
                    if len(dep_slices) * len(ret_slices) > 2 and ret_win_merged:
                        rt_date_pairs: list[tuple[str, int, str, int]] = []
                        win_d = best_out_day_by_hub.get(hub_rt)
                        win_r = best_in_day_by_hub.get(hub_rt)
                        if win_d and win_r and win_d <= win_r:
                            rt_date_pairs.append((win_d, 0, win_r, 0))
                        for m_sd, m_sfl in dep_win_merged["query_slices"]:
                            for m_rd, m_rfl in ret_win_merged["query_slices"]:
                                pair_t = (m_sd, m_sfl, m_rd, m_rfl)
                                if pair_t not in rt_date_pairs:
                                    rt_date_pairs.append(pair_t)
                    else:
                        rt_date_pairs = [(sd, sfl, rd, rfl) for sd, sfl in dep_slices for rd, rfl in ret_slices]
                    for sd, sfl, rd, rfl in rt_date_pairs:
                        if is_reverse_region:
                            _enqueue_job(
                                phase2_jobs,
                                "ROUND_TRIP",
                                hub_rt,
                                anc_rt,
                                sd,
                                rd,
                                p,
                                sfl,
                                rfl,
                                None,
                                None,
                            )
                        else:
                            _enqueue_job(
                                phase2_jobs,
                                "ROUND_TRIP",
                                anc_rt,
                                hub_rt,
                                sd,
                                rd,
                                p,
                                sfl,
                                rfl,
                                allowed_anc_rt if anc_rt not in orig_set else None,
                                allowed_anc_rt if anc_rt not in orig_set else None,
                            )

        t_p2 = time.perf_counter()
        _process_job_batch(phase2_jobs)
        phase2_elapsed = round(time.perf_counter() - t_p2, 2)

    jobs_executed_total = len(phase1_jobs) + len(phase1b_jobs) + len(phase2_jobs)

    composed_itineraries: list[dict[str, Any]] = []
    if use_open_jaw and outbound_oneways and inbound_oneways:
        from ranking_engine import compose_open_jaw_itineraries

        def _diverse_top(items: list[dict[str, Any]], cap: int = 48, per_pair: int = 2) -> list[dict[str, Any]]:
            ordered = sorted(items, key=lambda x: x["price_sort"])
            picked: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            pair_cnt: dict[tuple[str, str], int] = {}
            # First pass: guarantee cheapest `per_pair` per (dep, arr) city pair so every hub competes fairly
            for obj in ordered:
                segs = obj.get("segments") or []
                if not segs:
                    continue
                pk = (str(segs[0].get("dep_iata") or ""), str(segs[-1].get("arr_iata") or ""))
                if pair_cnt.get(pk, 0) < per_pair:
                    pair_cnt[pk] = pair_cnt.get(pk, 0) + 1
                    picked.append(obj)
                    seen_ids.add(id(obj))
                    if len(picked) >= cap:
                        return picked
            # Second pass: fill remaining slots with overall cheapest legs
            for obj in ordered:
                if id(obj) not in seen_ids:
                    picked.append(obj)
                    if len(picked) >= cap:
                        break
            return picked

        top_out = _diverse_top(outbound_oneways, cap=48, per_pair=2)
        top_in = _diverse_top(inbound_oneways, cap=48, per_pair=2)
        composed_itineraries = compose_open_jaw_itineraries(top_out, top_in, max_pairs=max_openjaw_pairs)
        all_itineraries = composed_itineraries + direct_itineraries
    else:
        all_itineraries = direct_itineraries

    # Optional Smart DIY3: Intercontinental Gateway + European/Regional LCC Short-Haul (Ryanair/Wizz Air) 3-ticket stitcher
    diy3_count = 0
    if smart_diy3 and use_open_jaw and outbound_oneways and inbound_oneways and return_date:
        from ranking_engine import compose_smart_diy3

        lcc_co_city: dict[str, list[str]] = {
            "LHR": ["STN", "LTN", "LGW"],
            "LGW": ["LGW", "STN", "LTN"],
            "MXP": ["BGY", "MXP"],
            "FCO": ["FCO", "CIA"],
            "FRA": ["HHN", "FRA"],
            "CDG": ["ORY", "CDG"],
            "BUD": ["BUD"],
            "BCN": ["BCN"],
            "MAD": ["MAD"],
            "PRG": ["PRG"],
            "VIE": ["VIE"],
            "WAW": ["WAW"],
            "ATH": ["ATH"],
            "LIS": ["LIS"],
            "AMS": ["AMS"],
        }
        gw_out_apts: list[str] = []
        for ow in outbound_oneways[:12]:
            arr_a = str((ow.get("segments") or [{}])[-1].get("arr_iata") or "").upper()
            for cand_a in lcc_co_city.get(arr_a, [arr_a]):
                if cand_a and cand_a not in gw_out_apts:
                    gw_out_apts.append(cand_a)
            if len(gw_out_apts) >= 5:
                break
        gw_in_apts: list[str] = []
        for iw in inbound_oneways[:12]:
            dep_a = str((iw.get("segments") or [{}])[0].get("dep_iata") or "").upper()
            for cand_a in lcc_co_city.get(dep_a, [dep_a]):
                if cand_a and cand_a not in gw_in_apts:
                    gw_in_apts.append(cand_a)
            if len(gw_in_apts) >= 5:
                break
        target_lcc = [d for d in (dynamic_rt_hubs[:8] or dest_list[:8]) if d not in orig_list]
        d_out0 = date.fromisoformat(dep_win["start"])
        d_out1 = date.fromisoformat(dep_win["end"])
        out_lcc_from = d_out0.isoformat()
        out_lcc_to = (d_out1 + timedelta(days=2)).isoformat()
        d_in0 = date.fromisoformat(ret_win["start"]) if ret_win else date.fromisoformat(return_date[:10])
        d_in1 = date.fromisoformat(ret_win["end"]) if ret_win else d_in0
        in_lcc_from = (d_in0 - timedelta(days=1)).isoformat()
        in_lcc_to = d_in1.isoformat()

        lcc_jobs_out: list[tuple[str, str, str, str, str]] = []
        lcc_jobs_in: list[tuple[str, str, str, str, str]] = []
        seen_lcc_pair: set[tuple[str, str, str]] = set()
        for gw in gw_out_apts[:4]:
            for td_a in target_lcc[:5]:
                if gw != td_a and ("OUT", gw, td_a) not in seen_lcc_pair:
                    seen_lcc_pair.add(("OUT", gw, td_a))
                    lcc_jobs_out.append(("OUT", gw, td_a, out_lcc_from, out_lcc_to))
        for td_a in target_lcc[:5]:
            for gw in gw_in_apts[:4]:
                if td_a != gw and ("IN", td_a, gw) not in seen_lcc_pair:
                    seen_lcc_pair.add(("IN", td_a, gw))
                    lcc_jobs_in.append(("IN", td_a, gw, in_lcc_from, in_lcc_to))
        # Balance OUT & IN regional LCC hops evenly (12 OUT + 12 IN max) so Type B inbound feeders are never starved
        lcc_jobs: list[tuple[str, str, str, str, str]] = []
        for idx_b in range(12):
            if idx_b < len(lcc_jobs_out):
                lcc_jobs.append(lcc_jobs_out[idx_b])
            if idx_b < len(lcc_jobs_in):
                lcc_jobs.append(lcc_jobs_in[idx_b])

        regional_hops: list[dict[str, Any]] = []
        ry_sem = threading.Semaphore(PROVIDER_MAX_CONCURRENCY["ryanair"])
        wz_sem = threading.Semaphore(PROVIDER_MAX_CONCURRENCY["wizzair"])

        def _fetch_lcc_hop(kind: str, a_from: str, a_to: str, d_f: str, d_t: str) -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            if not (_is_eu_lcc_reachable(a_from, ap_db) and _is_eu_lcc_reachable(a_to, ap_db)):
                return found
            if not ryanair_tripped.is_set():
                with ry_sem:
                    if not ryanair_tripped.is_set():
                        r_ry = search_ryanair_direct(
                            a_from, a_to, d_f, to_date=d_t, adults=adults, currency="EUR",
                            timeout=min(timeout, 10.0), max_results=3, abort_event=ryanair_tripped,
                        )
                    else:
                        r_ry = {}
                if str(r_ry.get("status") or "").upper() == "BLOCKED_BY_CAPTCHA" and r_ry.get("method") != "SHARED_CIRCUIT_BREAKER":
                    with ryanair_trip_lock:
                        ryanair_trip_err["msg"] = str(r_ry.get("error") or "Ryanair real CAPTCHA")
                        _record_real_captcha("RYANAIR")
                        ryanair_tripped.set()
                if isinstance(r_ry.get("upstream_drift_signal"), dict):
                    with multi_drift_lock:
                        multi_drift_signals.append(r_ry["upstream_drift_signal"])
                for idx_r, it_r in enumerate(r_ry.get("itineraries") or []):
                    segs_r = (it_r.get("legs") or [{}])[0].get("segments") or []
                    tks_r = it_r.get("tickets") or []
                    if segs_r and tks_r:
                        found.append({"id": f"ry-{a_from.lower()}-{a_to.lower()}-{idx_r+1}", "coverage_unit": f"Ryanair|DIY3_{kind}|{a_from}|{a_to}|{d_f}", "segments": segs_r, "tickets": tks_r, "provider": "Ryanair"})
            if (not found) and (not wizzair_tripped.is_set()) and ("BUD" in (a_from, a_to) or "LTN" in (a_from, a_to) or "WAW" in (a_from, a_to) or "VIE" in (a_from, a_to) or "FCO" in (a_from, a_to)):
                with wz_sem:
                    if not wizzair_tripped.is_set():
                        r_wz = search_wizzair_direct(
                            a_from, a_to, d_f, to_date=d_t, adults=adults,
                            timeout=min(timeout, 10.0), max_results=3, abort_event=wizzair_tripped,
                        )
                    else:
                        r_wz = {}
                if str(r_wz.get("status") or "").upper() == "BLOCKED_BY_CAPTCHA" and r_wz.get("method") != "SHARED_CIRCUIT_BREAKER":
                    with wizzair_trip_lock:
                        wizzair_trip_err["msg"] = str(r_wz.get("error") or "Wizz Air real CAPTCHA")
                        _record_real_captcha("WIZZAIR")
                        wizzair_tripped.set()
                if isinstance(r_wz.get("upstream_drift_signal"), dict):
                    with multi_drift_lock:
                        multi_drift_signals.append(r_wz["upstream_drift_signal"])
                for idx_w, it_w in enumerate(r_wz.get("itineraries") or []):
                    segs_w = (it_w.get("legs") or [{}])[0].get("segments") or []
                    tks_w = it_w.get("tickets") or []
                    if segs_w and tks_w:
                        found.append({"id": f"wz-{a_from.lower()}-{a_to.lower()}-{idx_w+1}", "coverage_unit": f"WizzAir|DIY3_{kind}|{a_from}|{a_to}|{d_f}", "segments": segs_w, "tickets": tks_w, "provider": "WizzAir"})
            return found

        if lcc_jobs:
            with ThreadPoolExecutor(max_workers=min(8, max(2, eff_workers))) as lcc_pool:
                for fut_l in as_completed([lcc_pool.submit(_fetch_lcc_hop, *lj) for lj in lcc_jobs[:24]]):
                    try:
                        regional_hops.extend(fut_l.result())
                    except Exception:
                        continue
        for hop in regional_hops:
            _archive_record(
                _build_raw_search_record(
                    legs=[{"leg_id": "hop", "segments": hop["segments"]}],
                    tickets=hop["tickets"],
                    record_type="LCC_HOP",
                    direction="REGIONAL_HOP",
                    search_mode=norm_mode,
                    source=str(hop.get("provider") or "LCC"),
                    status_note="INCLUDED",
                    coverage_unit=str(hop.get("coverage_unit") or ""),
                    approx_fx=approx_fx_sort,
                )
            )
        if regional_hops:
            best_existing_cny = min((_approx_cny_total(it.get("tickets") or []) for it in all_itineraries), default=None)
            prune_cap = (best_existing_cny * 1.12) if (best_existing_cny and best_existing_cny < 1e11) else None
            diy3_its = compose_smart_diy3(
                outbound_oneways[:16],
                inbound_oneways[:16],
                regional_hops,
                max_diy3_pairs=30,
                max_total_cny=prune_cap,
                approx_fx=approx_fx_sort,
            )
            diy3_count = len(diy3_its)
            for dit in diy3_its:
                _archive_record(
                    _build_raw_search_record(
                        legs=dit.get("legs") or [],
                        tickets=dit.get("tickets") or [],
                        record_type="SMART_DIY3",
                        direction="OPEN_JAW",
                        search_mode=norm_mode,
                        source="Smart_DIY3",
                        status_note="INCLUDED",
                        coverage_unit=str(dit.get("coverage_unit") or ""),
                        approx_fx=approx_fx_sort,
                    )
                )
            all_itineraries.extend(diy3_its)

    currencies_seen = sorted(
        {str(tk.get("currency") or "").upper() for it in all_itineraries for tk in (it.get("tickets") or []) if tk.get("currency")}
    )
    mixed_ccy = len(currencies_seen) > 1

    _seen_it_ids: set[str] = set()
    for _it_u in all_itineraries:
        _base_id = str(_it_u.get("itinerary_id") or "it").strip() or "it"
        if _base_id not in _seen_it_ids:
            _seen_it_ids.add(_base_id)
            continue
        _f_segs = ((_it_u.get("legs") or [{}])[0].get("segments") or [{}])
        _ymd = re.sub(r"[^0-9]", "", str((_f_segs[0] if _f_segs else {}).get("dep_local") or "")[:10])
        _cand = f"{_base_id}-{_ymd}" if (_ymd and _ymd not in _base_id) else _base_id
        _seq = 2
        while _cand in _seen_it_ids:
            _cand = f"{_base_id}-{_ymd + '-' if (_ymd and _ymd not in _base_id) else ''}d{_seq}"
            _seq += 1
        _it_u["itinerary_id"] = _cand
        _seen_it_ids.add(_cand)

    all_itineraries.sort(key=lambda it: _approx_cny_total(it.get("tickets") or []))

    flex_calendar_pts: list[dict[str, Any]] = []
    if check_flex and orig_list and dest_list:
        cal_provs = [
            p for p in prov_list
            if p in ("google", "ryanair", "wizzair")
            and not (p == "google" and google_tripped.is_set())
            and not (p == "ryanair" and ryanair_tripped.is_set())
            and not (p == "wizzair" and wizzair_tripped.is_set())
        ]
        if cal_provs:
            d_mid = date.fromisoformat(eff_dep_center)
            c_start = (d_mid - timedelta(days=3)).isoformat()
            c_end = (d_mid + timedelta(days=3)).isoformat()
            rt_days: int | None = None
            if eff_ret_center:
                try:
                    rt_days = max(1, (date.fromisoformat(eff_ret_center) - d_mid).days)
                except ValueError:
                    rt_days = None
            try:
                cal_r = search_price_calendar(
                    orig_list[0], dest_list[0], c_start, c_end,
                    return_trip_days=rt_days,
                    cabin=cabin,
                    adults=adults,
                    max_stops=max_stops,
                    airlines=airlines,
                    providers=cal_provs,
                    currency=curr, timeout=min(timeout, 12.0),
                    abort_events={"google": google_tripped, "ryanair": ryanair_tripped, "wizzair": wizzair_tripped},
                )
                flex_calendar_pts = cal_r.get("calendar") or []
                for c_st in (cal_r.get("provider_statuses") or []):
                    c_prov = str(c_st.get("provider") or "")
                    c_status = str(c_st.get("status") or "").upper()
                    if c_status == "BLOCKED_BY_CAPTCHA":
                        _record_real_captcha(c_prov)
                        if "GOOGLE" in c_prov.upper():
                            google_trip_err["status"] = "BLOCKED_BY_CAPTCHA"
                            google_trip_err["msg"] = str(c_st.get("error") or "Google Calendar CAPTCHA")
                            google_tripped.set()
                        elif "RYANAIR" in c_prov.upper():
                            ryanair_trip_err["msg"] = str(c_st.get("error") or "Ryanair Calendar CAPTCHA")
                            ryanair_tripped.set()
                        elif "WIZZ" in c_prov.upper():
                            wizzair_trip_err["msg"] = str(c_st.get("error") or "Wizz Air Calendar CAPTCHA")
                            wizzair_tripped.set()
                    if c_status and c_status not in ("PRICED", "OK", "NO_FARE"):
                        c_tally = prov_tallies.setdefault(c_prov, {"priced": 0, "no_fare": 0, "blocked": 0, "failed": 0})
                        if "BLOCKED" in c_status or c_status == "RATE_LIMITED":
                            c_tally["blocked"] += 1
                        else:
                            c_tally["failed"] += 1
                        coverage.append({
                            "unit_key": f"{c_prov}|CALENDAR|{orig_list[0]}|{dest_list[0]}|{c_start}..{c_end}",
                            "source": c_prov,
                            "purchase_structure": "ROUND_TRIP" if rt_days else "ONE_WAY",
                            "dep_iata": orig_list[0],
                            "dest_scope": dest_list[0],
                            "date_cond": f"{c_start}..{c_end}",
                            "planned": 1,
                            "attempted": 1,
                            "status": c_status,
                            "queried_at_utc": now_iso,
                            "evidence": str(c_st.get("manual_url") or ""),
                            "error_detail": str(c_st.get("error") or c_status),
                            "remediation": (
                                "Flex calendar provider hit CAPTCHA; circuit-broken cleanly."
                                if c_status == "BLOCKED_BY_CAPTCHA"
                                else f"Flex calendar provider returned {c_status}; disclosed cleanly."
                            ),
                        })
            except Exception:
                flex_calendar_pts = []

    explicit_hub_set_m = set(orig_details["explicit_iatas"] if is_reverse_region else dest_details["explicit_iatas"])
    browser_plan = build_browser_verification_plan(
        origins=orig_list,
        destinations=dest_list,
        departure_date=dep_win["start"],
        return_date=ret_win["start"] if ret_win else None,
        departure_date_end=dep_win["end"] if dep_win["span_days"] > 1 else None,
        return_date_end=ret_win["end"] if (ret_win and ret_win["span_days"] > 1) else None,
        cabin=cabin,
        adults=adults,
        currency=curr,
        gf_currency=gf_currency,
        top_itineraries=all_itineraries,
        outbound_oneways=outbound_oneways,
        inbound_oneways=inbound_oneways,
        per_day_active=bool(per_day),
        is_reverse_region=bool(is_reverse_region),
        base_origins=base_orig_list,
        base_destinations=base_dest_list,
        explicit_hubs=explicit_hub_set_m,
        captcha_blocked_sources=sorted(real_captcha_sources),
    )

    def _strip_gw_priv(rec: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(rec, dict):
            return None
        return {k: v for k, v in rec.items() if not k.startswith("_")}

    def _select_best_gateway_pair(
        lh_cands: list[dict[str, Any]],
        fd_cands: list[dict[str, Any]],
        *,
        direction: str,
        gateway: str = "",
        hsr_ref: dict[str, Any] | None = None,
        cutoff_utc: datetime | None = None,
        depart_after_utc: datetime | None = None,
        min_layover_min: int = 180,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool, int | None, str | None]:
        """Pick the cheapest chronologically feasible (long_haul, feeder) pair enforcing self-transfer MCT (>=180m),
        also competing against deterministic HSR rail feeders when defined for nearby domestic hubs (HGH/NKG/PEK/PKX),
        including realistic Chinese HSR operating departure windows (06:30-19:30 for >=180m, 06:00-22:30 for <180m).

        Symmetric:
          - direction == 'ORIGIN' (forward): feeder arrives at gateway BEFORE long_haul departs (+ >=180m).
          - direction == 'DEST' (reverse): long_haul arrives at gateway BEFORE feeder departs (+ >=180m).
        Gracefully falls back to independent minimums with connection_feasible=False if no valid connection exists.
        """
        def _dedup_sort(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            seen_g: set[tuple[str, str, str, float]] = set()
            out_g: list[dict[str, Any]] = []
            for x in sorted(items, key=lambda r: (r["approx_cny"], r.get("dep_local") or "")):
                k = (str(x.get("flights") or ""), str(x.get("dep_local") or ""), str(x.get("arr_local") or ""), float(x["approx_cny"]))
                if k in seen_g:
                    continue
                seen_g.add(k)
                out_g.append(x)
                if len(out_g) >= 200:
                    break
            return out_g

        lh_s = _dedup_sort(lh_cands)
        fd_s = _dedup_sort(fd_cands)
        best_pair: tuple[float, float, dict[str, Any], dict[str, Any]] | None = None
        if lh_s and fd_s:
            for lh in lh_s:
                for fd in fd_s:
                    if direction == "ORIGIN":
                        t1, t2 = fd.get("_arr_utc"), lh.get("_dep_utc")
                    else:
                        t1, t2 = lh.get("_arr_utc"), fd.get("_dep_utc")
                    if t1 is None or t2 is None:
                        continue
                    gap_m = (t2 - t1).total_seconds() / 60.0
                    if gap_m < min_layover_min:
                        continue
                    tot = float(lh["approx_cny"]) + float(fd["approx_cny"])
                    cand_key = (tot, gap_m)
                    if best_pair is None or cand_key < (best_pair[0], best_pair[1]):
                        best_pair = (tot, gap_m, lh, fd)

        # Evaluate deterministic HSR rail feeder option if configured for this (metro, gateway)
        hsr_fd_template: dict[str, Any] | None = None
        hsr_reject_reason: str | None = None
        if hsr_ref and lh_s:
            home_code = str(hsr_ref.get("home_iata") or "").strip().upper()
            gw_u = str(gateway or lh_s[0].get("gateway") or "").strip().upper()
            rail_m = int(hsr_ref.get("rail_minutes") or 60)
            buf_m = int(hsr_ref.get("min_buffer_minutes") or 180)
            hsr_cny = float(hsr_ref["est_cny"])
            hsr_fd_template = {
                "gateway": gw_u,
                "origin": home_code if direction == "ORIGIN" else gw_u,
                "dest": gw_u if direction == "ORIGIN" else home_code,
                "approx_cny": hsr_cny,
                "flights": "HSR",
                "mode": "HSR",
                "rail_minutes": rail_m,
                "booking_url": "https://www.12306.cn/",
            }
            best_hsr_price: float | None = None
            for idx_lh, lh in enumerate(lh_s):
                if best_hsr_price is not None and float(lh["approx_cny"]) > best_hsr_price:
                    break  # lh_s is sorted ascending by price; past all ties on cheapest feasible HSR long-haul
                hsr_ok = True
                rej_r: str | None = None
                eff_lay_m: int = int(buf_m)
                if direction == "ORIGIN":
                    dep_u_h = lh.get("_dep_utc")
                    if dep_u_h is not None:
                        latest_b = dep_u_h - timedelta(minutes=rail_m + buf_m)
                        earliest_b_eff = depart_after_utc if depart_after_utc is not None else (latest_b - timedelta(hours=24))
                        hsr_ok, rej_r, lay_opt = _hsr_effective_layover_minutes(
                            earliest_b_eff,
                            latest_b,
                            rail_m,
                            buf_m,
                            direction="ORIGIN",
                            strict_latest_exclusive=False,
                        )
                        if lay_opt is not None:
                            eff_lay_m = lay_opt
                    elif depart_after_utc is not None:
                        hsr_ok = False
                        rej_r = "TIME_BUDGET_INSUFFICIENT"
                elif direction == "DEST":
                    arr_u = lh.get("_arr_utc")
                    if arr_u is not None:
                        earliest_b = arr_u + timedelta(minutes=buf_m)
                        latest_b_eff = (cutoff_utc - timedelta(minutes=rail_m)) if cutoff_utc is not None else (earliest_b + timedelta(hours=24))
                        hsr_ok, rej_r, lay_opt = _hsr_effective_layover_minutes(
                            earliest_b,
                            latest_b_eff,
                            rail_m,
                            buf_m,
                            direction="DEST",
                            strict_latest_exclusive=(cutoff_utc is not None),
                        )
                        if lay_opt is not None:
                            eff_lay_m = lay_opt
                    elif cutoff_utc is not None:
                        hsr_ok = False
                        rej_r = "TIME_BUDGET_INSUFFICIENT"
                if not hsr_ok:
                    if idx_lh == 0 and rej_r:
                        hsr_reject_reason = rej_r
                    elif hsr_reject_reason is None and rej_r:
                        hsr_reject_reason = rej_r
                    continue
                if best_hsr_price is None:
                    best_hsr_price = float(lh["approx_cny"])
                tot_h = float(lh["approx_cny"]) + hsr_cny
                cand_h = (tot_h, float(eff_lay_m))
                if best_pair is None or cand_h < (best_pair[0], best_pair[1]):
                    best_pair = (tot_h, float(eff_lay_m), lh, hsr_fd_template)

        if best_pair is not None:
            return (
                _strip_gw_priv(best_pair[2]),
                _strip_gw_priv(best_pair[3]),
                True,
                int(round(best_pair[1])),
                hsr_reject_reason if (best_pair[3] or {}).get("mode") != "HSR" else None,
            )
        if lh_s and fd_s and hsr_fd_template is not None:
            best_infeas_fd = (
                dict(hsr_fd_template)
                if float(hsr_fd_template["approx_cny"]) < float(fd_s[0]["approx_cny"])
                else _strip_gw_priv(fd_s[0])
            )
            return _strip_gw_priv(lh_s[0]), best_infeas_fd, False, None, hsr_reject_reason
        if lh_s and fd_s:
            return _strip_gw_priv(lh_s[0]), _strip_gw_priv(fd_s[0]), False, None, hsr_reject_reason
        if lh_s and hsr_fd_template is not None:
            return _strip_gw_priv(lh_s[0]), dict(hsr_fd_template), False, None, hsr_reject_reason
        return (
            _strip_gw_priv(lh_s[0]) if lh_s else None,
            _strip_gw_priv(fd_s[0]) if fd_s else None,
            False,
            None,
            hsr_reject_reason,
        )

    nearby_gateway_summary: list[dict[str, Any]] = []
    if origin_gateways_added and (gateway_origin_cands or gateway_origin_feeder_cands):
        for gw in origin_gateways_added:
            go, gof, conn_ok, lay_m, hsr_rej = _select_best_gateway_pair(
                gateway_origin_cands.get(gw) or [],
                gateway_origin_feeder_cands.get(gw) or [],
                direction="ORIGIN",
                gateway=gw,
                hsr_ref=_get_hsr_gateway_ref(orig_list, gw),
                depart_after_utc=dep_cutoff_utc,
            )
            if go or gof:
                comb = (
                    round(go["approx_cny"] + gof["approx_cny"], 2)
                    if (go and gof)
                    else None
                )
                gw_rec: dict[str, Any] = {
                    "gateway": gw,
                    "direction": "ORIGIN",
                    "long_haul_best": go,
                    "feeder_best": gof,
                    "combined_flight_est_cny": comb,
                    "connection_feasible": bool(conn_ok) if comb is not None else None,
                }
                if lay_m is not None:
                    gw_rec["layover_minutes"] = lay_m
                    if hsr_rej == "RAIL_OUTSIDE_OPERATING_HOURS" and (gof or {}).get("mode") != "HSR":
                        gw_rec["hsr_excluded_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                elif comb is not None:
                    if hsr_rej == "RAIL_OUTSIDE_OPERATING_HOURS" and (gof or {}).get("mode") == "HSR":
                        gw_rec["infeasible_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                        gw_rec["feasibility_note"] = "⚠参考独立最低·高铁停运时段(RAIL_OUTSIDE_OPERATING_HOURS)"
                    else:
                        if hsr_rej == "RAIL_OUTSIDE_OPERATING_HOURS":
                            gw_rec["hsr_excluded_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                        gw_rec["feasibility_note"] = "⚠参考独立最低·需核对衔接时间"
                nearby_gateway_summary.append(gw_rec)
    if dest_gateways_added and (gateway_dest_cands or gateway_feeder_cands):
        for gw in dest_gateways_added:
            gd, gf, conn_ok, lay_m, hsr_rej_d = _select_best_gateway_pair(
                gateway_dest_cands.get(gw) or [],
                gateway_feeder_cands.get(gw) or [],
                direction="DEST",
                gateway=gw,
                hsr_ref=_get_hsr_gateway_ref(dest_list, gw),
                cutoff_utc=arr_cutoff_utc,
            )
            if gd or gf:
                comb = (
                    round(gd["approx_cny"] + gf["approx_cny"], 2)
                    if (gd and gf)
                    else None
                )
                gw_rec_d: dict[str, Any] = {
                    "gateway": gw,
                    "direction": "DEST",
                    "long_haul_best": gd,
                    "feeder_best": gf,
                    "combined_flight_est_cny": comb,
                    "connection_feasible": bool(conn_ok) if comb is not None else None,
                }
                if lay_m is not None:
                    gw_rec_d["layover_minutes"] = lay_m
                    if hsr_rej_d == "RAIL_OUTSIDE_OPERATING_HOURS" and (gf or {}).get("mode") != "HSR":
                        gw_rec_d["hsr_excluded_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                elif comb is not None:
                    if hsr_rej_d == "RAIL_OUTSIDE_OPERATING_HOURS" and (gf or {}).get("mode") == "HSR":
                        gw_rec_d["infeasible_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                        gw_rec_d["feasibility_note"] = "⚠参考独立最低·高铁停运时段(RAIL_OUTSIDE_OPERATING_HOURS)"
                    else:
                        if hsr_rej_d == "RAIL_OUTSIDE_OPERATING_HOURS":
                            gw_rec_d["hsr_excluded_reason"] = "RAIL_OUTSIDE_OPERATING_HOURS"
                        gw_rec_d["feasibility_note"] = "⚠参考独立最低·需核对衔接时间"
                nearby_gateway_summary.append(gw_rec_d)

    if nearby_gateway_summary:
        import math

        def _gw_sort_key(g: dict[str, Any]) -> tuple[int, float]:
            comb_v = g.get("combined_flight_est_cny")
            try:
                c_num = float(comb_v) if comb_v is not None else float("nan")
            except Exception:
                c_num = float("nan")
            if math.isfinite(c_num):
                feas = g.get("connection_feasible")
                f_tier = 0 if feas is True else (1 if feas is None else 2)
                return (f_tier, c_num)
            lh_v = (g.get("long_haul_best") or {}).get("approx_cny") if isinstance(g.get("long_haul_best"), dict) else None
            try:
                lh_num = float(lh_v) if lh_v is not None else float("nan")
            except Exception:
                lh_num = float("nan")
            if math.isfinite(lh_num):
                return (3, lh_num)
            return (4, float("inf"))

        nearby_gateway_summary.sort(key=_gw_sort_key)

    cutoff_audit: dict[str, Any] | None = None
    if arrive_before_local or depart_after_local:
        cutoff_audit = {"total_itineraries": len(all_itineraries)}
        if depart_after_local and dep_cutoff_utc is not None:
            cutoff_audit.update({
                "depart_after_local": depart_after_local,
                "depart_after_tz": depart_after_tz or "Asia/Shanghai",
                "depart_after_utc": dep_cutoff_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "before_depart_cutoff_pruned_count": dep_cutoff_pruned_count,
            })
        if arrive_before_local:
            _co_tz = arrive_before_tz or "Asia/Shanghai"
            try:
                _co_utc = parse_dt_to_utc(arrive_before_local, _co_tz)
            except Exception:
                _co_utc = None
            if _co_utc is not None:
                _pass_cnt = 0
                _over_cnt = 0
                for _it_c in all_itineraries:
                    _lgs_c = _it_c.get("legs") or []
                    _sgs_c = (_lgs_c[-1].get("segments") or []) if _lgs_c else []
                    _last_s = _sgs_c[-1] if _sgs_c else {}
                    _al_s = str(_last_s.get("arr_local") or "").strip()
                    _ai_s = str(_last_s.get("arr_iata") or "").strip().upper()
                    _atz_s = _last_s.get("arr_tz") or ((ap_db.get(_ai_s) or {}).get("tz") if _ai_s else None) or _co_tz
                    try:
                        _au_dt = parse_dt_to_utc(_al_s, _atz_s) if _al_s else None
                    except Exception:
                        _au_dt = None
                    if _au_dt is not None and _au_dt >= _co_utc:
                        _over_cnt += 1
                    else:
                        _pass_cnt += 1
                cutoff_audit.update({
                    "arrive_before_local": arrive_before_local,
                    "arrive_before_tz": _co_tz,
                    "arrive_before_utc": _co_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "within_cutoff_count": _pass_cnt,
                    "after_arrive_cutoff_pruned_count": arr_cutoff_pruned_count,
                    "after_cutoff_retained_for_audit_count": _over_cnt,
                })

    # Within-window per-day flex savings fallback when --check-flex has no external calendar points (e.g. intercontinental fast sweep)
    window_flex_savings: dict[str, Any] | None = None
    if check_flex and not flex_calendar_pts and dep_win["span_days"] >= 2 and all_itineraries:
        by_day_min: dict[str, tuple[float, str]] = {}
        for _it_f in all_itineraries:
            _lgs_f = _it_f.get("legs") or []
            _sgs_f = (_lgs_f[0].get("segments") or []) if _lgs_f else []
            if not _sgs_f:
                continue
            _d_f = str(_sgs_f[0].get("dep_local") or "")[:10]
            if len(_d_f) != 10:
                continue
            _p_f = _approx_cny_total(_it_f.get("tickets") or [])
            if _p_f >= 1e11:
                continue
            _rt_f = f"{_sgs_f[0].get('dep_iata', '')}->{_sgs_f[-1].get('arr_iata', '')}"
            if _d_f not in by_day_min or _p_f < by_day_min[_d_f][0]:
                by_day_min[_d_f] = (round(_p_f, 2), _rt_f)
        if len(by_day_min) >= 2:
            _sorted_days = sorted(by_day_min.items(), key=lambda kv: kv[1][0])
            _best_d, (_best_p, _best_rt) = _sorted_days[0]
            _worst_d, (_worst_p, _worst_rt) = _sorted_days[-1]
            _save_p = round(_worst_p - _best_p, 2)
            window_flex_savings = {
                "source": "WINDOW_PER_DAY_SWEEP",
                "best_date": _best_d,
                "best_cny": _best_p,
                "best_route": _best_rt,
                "worst_date": _worst_d,
                "worst_cny": _worst_p,
                "max_saving_cny": _save_p,
                "by_date": {dk: {"min_cny": dv[0], "route": dv[1]} for dk, dv in sorted(by_day_min.items())},
                "tip_zh": f"窗内错峰提示：{_best_d} 最低约 ¥{_best_p:.0f} ({_best_rt})，较 {_worst_d} (¥{_worst_p:.0f}) 省约 ¥{_save_p:.0f}",
                "tip_en": f"Within-window flex tip: {_best_d} lowest ~¥{_best_p:.0f} ({_best_rt}), saving ~¥{_save_p:.0f} vs {_worst_d} (¥{_worst_p:.0f})",
            }

    multi_drift_alerts = _collect_drift_alerts(multi_drift_signals)
    out_dict: dict[str, Any] = {
        "run_utc": now_iso,
        "search_mode": norm_mode,
        **({"cutoff_audit": cutoff_audit} if cutoff_audit is not None else {}),
        **({"flex_date_savings": window_flex_savings} if window_flex_savings is not None else {}),
        "query": {
            "search_mode": norm_mode,
            "origins": orig_list,
            "base_origins": base_orig_list,
            "explicit_origins": list(orig_details["explicit_iatas"]),
            "origin_presets": list(orig_details["presets"]),
            "origin_gateways_expanded": bool(expand_origin_gateways_opt),
            "origin_gateways_added": origin_gateways_added,
            "destinations": dest_list,
            "base_destinations": base_dest_list,
            "explicit_destinations": list(dest_details["explicit_iatas"]),
            "dest_presets": list(dest_details["presets"]),
            "dest_gateways_expanded": bool(expand_dest_gateways_opt),
            "dest_gateways_added": dest_gateways_added,
            "is_reverse_region": bool(is_reverse_region),
            "departure_date": dep_win["start"],
            "departure_date_end": dep_win["end"] if dep_win["span_days"] > 1 else None,
            "departure_window": dep_win["window_label"],
            "return_date": ret_win["start"] if ret_win else None,
            "return_date_end": ret_win["end"] if (ret_win and ret_win["span_days"] > 1) else None,
            "return_window": ret_win["window_label"] if ret_win else None,
            "per_day": bool(per_day),
            "open_jaw": use_open_jaw,
            "include_roundtrip": bool(include_roundtrip and use_open_jaw),
            "max_roundtrip_hubs": max_roundtrip_hubs,
            "dynamic_roundtrip_hubs": dynamic_rt_hubs,
            "merge_city_inbound": bool(merge_city_inbound),
            "merge_city_inbound_applied": bool(merge_city_inbound_applied),
            "merge_city_dest_applied": bool(merge_city_dest_applied),
            "merge_city_outbound": bool(merge_city_outbound),
            "merge_city_outbound_applied": bool(merge_city_outbound_applied),
            "outbound_topup_hubs": outbound_topup_hub_list,
            "region_radar_enabled": bool(region_radar_enabled),
            "radar_dark_horse_hubs": radar_dark_horse_hubs,
            "radar_dark_horse_details": radar_dark_horse_details,
            "smart_diy3": bool(smart_diy3),
            "checked_bags": max(0, min(2, int(checked_bags or 0))),
            "depart_after_local": depart_after_local,
            "depart_after_tz": depart_after_tz,
            "arrive_before_local": arrive_before_local,
            "arrive_before_tz": arrive_before_tz,
            "cabin": cabin.upper(),
            "adults": adults,
            "currency": curr,
            "gf_currency": _normalize_gf_currency(gf_currency, curr) or "AUTO",
            "max_stops": max_stops,
            "airlines": airlines or [],
            "providers": prov_list,
        },
        "nearby_gateway_summary": nearby_gateway_summary,
        "concurrency": {
            "requested_workers": eff_workers,
            "provider_caps": effective_caps,
            "jobs_executed": jobs_executed_total,
            "phase1_jobs": len(phase1_jobs) + len(phase1b_jobs),
            "phase1_elapsed_seconds": phase1_elapsed,
            "phase2_rt_jobs": len(phase2_jobs),
            "phase2_elapsed_seconds": phase2_elapsed,
            "kiwi_paced_waits": kiwi_pace_state["paced_waits"],
            "google_circuit_broken": google_tripped.is_set(),
            "kiwi_circuit_broken": kiwi_tripped.is_set(),
            "ryanair_circuit_broken": ryanair_tripped.is_set(),
            "wizzair_circuit_broken": wizzair_tripped.is_set(),
            "pruned_out_of_network_jobs": pruned_out_of_network_jobs,
            "shared_kiwi_session": bool(shared_kiwi_sid),
            "kiwi_session_mode": kiwi_session_mode if "kiwi" in prov_list else None,
        },
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "provider_summary": prov_tallies,
        "captcha_blocked_sources": sorted(real_captcha_sources),
        "price_insights": price_insights,
        "upstream_drift_alerts": multi_drift_alerts,
        "currencies_seen": currencies_seen,
        "mixed_currencies": mixed_ccy,
        "outbound_oneways_count": len(outbound_oneways),
        "inbound_oneways_count": len(inbound_oneways),
        "roundtrip_count": len(direct_itineraries) if use_open_jaw else 0,
        "smart_diy3_count": diy3_count,
        "itineraries_count": len(all_itineraries),
        "itineraries": all_itineraries,
        "outbound_oneways": outbound_oneways[:40],
        "inbound_oneways": inbound_oneways[:40],
        **({"outbound_leads": outbound_leads} if outbound_leads else {}),
        **({"out_of_region_radar_leads": out_of_region_radar_leads} if out_of_region_radar_leads else {}),
        "raw_search_records_count": len(raw_search_records),
        "raw_search_records": raw_search_records,
        "calendar_points": flex_calendar_pts,
        "coverage": coverage,
        "browser_verification_plan": browser_plan,
        "verification_note": (
            "Multi-airport fast sweep uses Kiwi/Ryanair/WizzAir (DISCOVERED only; Ryanair/WizzAir automatically pruned on intercontinental pairs). "
            "Google Flights & Trip.com MUST be checked slow-paced via local Chrome CDP (`verify-cdp --probe-only` -> `verify-cdp --plan ... --verify-l3`) "
            "or external real Chrome DevTools MCP fallback (`list_pages` + Allow + Stage 2.0 dom_recipe.json lock under Model='inherit'; NO slow webview_browser fallback) "
            "using browser_verification_plan (decoupling Trip.com L1/L2 sweeps from L3 checkout) "
            "to achieve dual-source cross-verification (>=2 independent sources) and L3 checkout verification (BOOKING_CHECKED)."
        ),
    }
    if multi_drift_alerts:
        out_dict["upstream_drift_notice_zh"] = (
            "本次查票中顺带发现上游接口变动，请主动告知用户具体变化并询问是否需要更新适配（未获用户明确确认严禁改代码）。"
        )
        out_dict["upstream_drift_notice_en"] = (
            "Upstream interface change(s) detected during search. Proactively inform the user and ask whether to update (never modify code without explicit confirmation)."
        )
    if norm_mode == "dual_compare":
        out_dict["browser_only_plan"] = build_browser_only_plan(
            origins=origins,
            destinations=destinations,
            departure_date=dep_win["start"],
            return_date=ret_win["start"] if ret_win else None,
            departure_date_end=dep_win["end"] if dep_win["span_days"] > 1 else None,
            return_date_end=ret_win["end"] if (ret_win and ret_win["span_days"] > 1) else None,
            cabin=cabin,
            adults=adults,
            currency=curr,
            gf_currency=gf_currency,
            depart_after_local=depart_after_local,
            depart_after_tz=depart_after_tz,
            arrive_before_local=arrive_before_local,
            arrive_before_tz=arrive_before_tz,
            max_stops=max_stops,
            airlines=airlines,
            checked_bags=checked_bags,
            open_jaw=bool(use_open_jaw),
            expand_origin_gateways_opt=expand_origin_gateways_opt,
            expand_dest_gateways_opt=expand_dest_gateways_opt,
        )
    return out_dict


# ---------------------------------------------------------------------------
# 6. Upstream Interface & Open-Source Ecosystem Drift Watcher (Read-Only)
# ---------------------------------------------------------------------------

def watch_upstream_interfaces(
    *,
    baseline_path: Path | None = None,
    check_github: bool = False,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Read-only drift monitor for Kiwi MCP schema, Ryanair, Wizz Air version, Google Flights & open-source repos.

    Never bypasses CAPTCHAs and never auto-modifies code — outputs structured diff & bilingual notification
    asking the user for confirmation before applying updates.
    """
    import hashlib

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if baseline_path is None:
        baseline_path = Path(__file__).resolve().parent.parent / "assets" / "upstream_baseline.json"
    baseline: dict[str, Any] = {}
    if baseline_path and baseline_path.is_file():
        try:
            baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        except Exception:
            baseline = {}

    drifts: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    # 1. Kiwi MCP live `tools/list` schema fingerprint + expected parameter diff
    try:
        st_i, sid = _init_kiwi_session(timeout=min(timeout, 10.0))
        if st_i == 200:
            hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            if sid:
                hdrs["Mcp-Session-Id"] = sid
            st_t, body_t, _ = _http_request(
                KIWI_MCP_URL,
                method="POST",
                headers=hdrs,
                data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8"),
                timeout=min(timeout, 10.0),
            )
            if st_t == 200:
                txt_t = body_t.decode("utf-8", errors="replace")
                rpc_obj = None
                for ln in txt_t.splitlines():
                    if ln.startswith("data:"):
                        try:
                            rpc_obj = json.loads(ln[5:].strip())
                        except Exception:
                            pass
                if rpc_obj is None:
                    rpc_obj = json.loads(txt_t)
                tools = (rpc_obj.get("result") or {}).get("tools") or []
                sf_tool = next((t for t in tools if t.get("name") == "search-flight"), tools[0] if tools else {})
                live_props = sorted(((sf_tool.get("inputSchema") or {}).get("properties") or {}).keys())
                schema_sha = hashlib.sha256(json.dumps(live_props).encode("utf-8")).hexdigest()[:16]
                missing = sorted(p for p in KIWI_EXPECTED_PARAMS if p not in set(live_props))
                base_props = set((baseline.get("kiwi") or {}).get("properties") or [])
                added = sorted(set(live_props) - base_props) if base_props else []
                removed = sorted(base_props - set(live_props)) if base_props else []
                checks["kiwi_mcp"] = {
                    "status": "OK",
                    "tool_name": sf_tool.get("name") or "",
                    "schema_sha256": schema_sha,
                    "properties_count": len(live_props),
                    "properties": live_props,
                    "missing_expected_params": missing,
                    "added_since_baseline": added,
                    "removed_since_baseline": removed,
                }
                if missing:
                    drifts.append(
                        {
                            "severity": "HIGH",
                            "component": "Kiwi MCP",
                            "summary_zh": f"Kiwi MCP 参数名变更：代码依赖的参数已失效 {missing}",
                            "summary_en": f"Kiwi MCP schema drift: expected params missing {missing}",
                        }
                    )
                elif added or removed or (baseline.get("kiwi", {}).get("schema_sha256") and baseline["kiwi"]["schema_sha256"] != schema_sha):
                    drifts.append(
                        {
                            "severity": "INFO",
                            "component": "Kiwi MCP",
                            "summary_zh": f"Kiwi MCP Schema 更新（新增 {added or '无'}，移除 {removed or '无'}）",
                            "summary_en": f"Kiwi MCP schema updated (added={added}, removed={removed})",
                        }
                    )
            else:
                checks["kiwi_mcp"] = {"status": f"HTTP_{st_t}"}
        else:
            checks["kiwi_mcp"] = {"status": f"INIT_HTTP_{st_i}"}
    except Exception as exc:
        checks["kiwi_mcp"] = {"status": "ERROR", "error": str(exc)}

    # 2. Wizz Air API version rotation check (check CAPTCHA/403/429/502/503 BEFORE probing versions; never treat sentinel as live version!)
    try:
        cur_wizz = _wizz_version()
        st_w, body_w, _ = _http_request(
            f"{WIZZAIR_HOST}/{cur_wizz}/Api/asset/culture",
            method="GET",
            headers={"Accept": "application/json"},
            timeout=min(timeout, 6.0),
        )
        cap_w = _body_has_captcha_challenge(body_w)
        if cap_w:
            checks["wizzair"] = {"status": "BLOCKED_BY_CAPTCHA", "default_version": WIZZAIR_DEFAULT_VERSION, "error": f"CAPTCHA ({cap_w})"}
        elif st_w == 403:
            checks["wizzair"] = {"status": "BLOCKED_BY_ACCESS_DENIED", "default_version": WIZZAIR_DEFAULT_VERSION, "error": "HTTP 403"}
        elif st_w == 429:
            checks["wizzair"] = {"status": "RATE_LIMITED", "default_version": WIZZAIR_DEFAULT_VERSION, "error": "HTTP 429"}
        elif st_w in (502, 503):
            checks["wizzair"] = {"status": "UPSTREAM_CHALLENGE", "default_version": WIZZAIR_DEFAULT_VERSION, "error": f"HTTP {st_w}"}
        elif st_w in (200, 405):
            checks["wizzair"] = {"status": "OK", "default_version": WIZZAIR_DEFAULT_VERSION, "live_version": cur_wizz}
        else:
            healed = _heal_wizz_version(cur_wizz, timeout=min(timeout, 6.0)) if st_w == 404 else None
            _sentinel_map = {
                "__CAPTCHA__": "BLOCKED_BY_CAPTCHA",
                "__ACCESS_DENIED__": "BLOCKED_BY_ACCESS_DENIED",
                "__RATE_LIMITED__": "RATE_LIMITED",
                "__TIMEOUT_EXHAUSTED__": "TIMEOUT_RETRY_EXHAUSTED",
                "__ABORTED__": "ABORTED",
            }
            if healed in _sentinel_map:
                checks["wizzair"] = {"status": _sentinel_map[healed], "default_version": WIZZAIR_DEFAULT_VERSION}
            elif healed and not str(healed).startswith("__"):
                checks["wizzair"] = {"status": "OK", "default_version": WIZZAIR_DEFAULT_VERSION, "live_version": healed}
                if healed != WIZZAIR_DEFAULT_VERSION:
                    drifts.append(
                        {
                            "severity": "MEDIUM",
                            "component": "Wizz Air",
                            "summary_zh": f"Wizz Air 接口版本已升级：{WIZZAIR_DEFAULT_VERSION} → {healed}",
                            "summary_en": f"Wizz Air API version rotated: {WIZZAIR_DEFAULT_VERSION} -> {healed}",
                        }
                    )
            else:
                checks["wizzair"] = {"status": f"HTTP_{st_w}", "default_version": WIZZAIR_DEFAULT_VERSION}
    except Exception as exc:
        checks["wizzair"] = {"status": "ERROR", "error": str(exc)}

    # 3. Ryanair farfnd/v4 read-only health check
    try:
        d_probe = (date.today() + timedelta(days=45)).isoformat()
        r_ry = search_ryanair_direct("STN", "BCN", d_probe, to_date=d_probe, timeout=min(timeout, 8.0), max_results=2)
        checks["ryanair"] = {"status": r_ry.get("status"), "count": len(r_ry.get("itineraries") or [])}
        if r_ry.get("status") == "FAILED":
            drifts.append(
                {
                    "severity": "MEDIUM",
                    "component": "Ryanair",
                    "summary_zh": f"Ryanair farfnd/v4 探测异常：{r_ry.get('error') or 'FAILED'}",
                    "summary_en": f"Ryanair farfnd/v4 probe failed: {r_ry.get('error') or 'FAILED'}",
                }
            )
    except Exception as exc:
        checks["ryanair"] = {"status": "ERROR", "error": str(exc)}

    # 4. Google Flights read-only RPC probe (strict single-shot, never bypasses CAPTCHA)
    try:
        d_probe = (date.today() + timedelta(days=45)).isoformat()
        r_gf = search_google_flights("LHR", "BCN", d_probe, timeout=min(timeout, 8.0), max_results=2)
        checks["google_flights"] = {
            "status": r_gf.get("status"),
            "method": r_gf.get("method"),
            "count": len(r_gf.get("itineraries") or []),
        }
    except Exception as exc:
        checks["google_flights"] = {"status": "ERROR", "error": str(exc)}

    # 5. Open-source flight ecosystem GitHub release/commit watcher (Google Flights / Ryanair / fli)
    eco_results: dict[str, Any] = {}
    if check_github:
        gh_hdrs = {"Accept": "application/vnd.github+json", "User-Agent": "flight-monitor-upstream-watcher/1.0"}
        gh_tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if gh_tok:
            gh_hdrs["Authorization"] = f"Bearer {gh_tok}"
        base_eco = baseline.get("ecosystem") or {}
        for item in UPSTREAM_ECOSYSTEM_REPOS:
            r_slug = item["repo"]
            r_name = item["name"]
            prev_sha = str((base_eco.get(r_name) or {}).get("latest_sha") or "")
            try:
                st_r, b_r, _ = _http_request(
                    f"https://api.github.com/repos/{r_slug}/commits?per_page=1",
                    method="GET",
                    headers=gh_hdrs,
                    timeout=min(timeout, 8.0),
                )
                if st_r == 200:
                    arr = json.loads(b_r.decode("utf-8", errors="replace"))
                    top = arr[0] if isinstance(arr, list) and arr else {}
                    sha_short = str(top.get("sha") or "")[:12]
                    c_date = str(((top.get("commit") or {}).get("committer") or {}).get("date") or "")[:10]
                    c_msg = str(((top.get("commit") or {}).get("message") or "")).splitlines()[0][:100]
                    eco_results[r_name] = {
                        "repo": r_slug,
                        "focus": item["focus"],
                        "latest_sha": sha_short,
                        "commit_date": c_date,
                        "message": c_msg,
                        "url": f"https://github.com/{r_slug}/commits",
                    }
                    if prev_sha and sha_short and prev_sha != sha_short:
                        drifts.append(
                            {
                                "severity": "INFO",
                                "component": f"OSS:{r_name}",
                                "summary_zh": f"开源参考库 {r_slug}（{item['focus']}）有新提交 {prev_sha} → {sha_short}（{c_date}）：{c_msg}",
                                "summary_en": f"Reference repo {r_slug} ({item['focus']}) updated {prev_sha} -> {sha_short} ({c_date}): {c_msg}",
                            }
                        )
                elif st_r in (403, 429):
                    eco_results[r_name] = {
                        "repo": r_slug,
                        "focus": item["focus"],
                        "status": "RATE_LIMITED_UNAUTHENTICATED" if not gh_tok else "RATE_LIMITED",
                        "http_status": st_r,
                        "soft_degraded": True,
                        "baseline_sha": prev_sha,
                        "latest_sha": prev_sha,
                        "hint": "Set GITHUB_TOKEN or GH_TOKEN to raise GitHub API quota from 60 to 5000 req/hr.",
                    }
                else:
                    eco_results[r_name] = {"repo": r_slug, "status": f"HTTP_{st_r}"}
            except Exception as exc:
                exc_code = getattr(exc, "code", None)
                if exc_code in (403, 429) or re.search(r"\b(?:403|429)\b", str(exc)):
                    eco_results[r_name] = {
                        "repo": r_slug,
                        "focus": item["focus"],
                        "status": "RATE_LIMITED_UNAUTHENTICATED" if not gh_tok else "RATE_LIMITED",
                        "http_status": int(exc_code) if exc_code in (403, 429) else (429 if re.search(r"\b429\b", str(exc)) else 403),
                        "soft_degraded": True,
                        "baseline_sha": prev_sha,
                        "latest_sha": prev_sha,
                        "hint": "Set GITHUB_TOKEN or GH_TOKEN to raise GitHub API quota from 60 to 5000 req/hr.",
                    }
                else:
                    eco_results[r_name] = {"repo": r_slug, "status": "ERROR", "error": str(exc)}
    checks["ecosystem"] = eco_results

    has_drift = bool(drifts)
    if has_drift:
        lines_zh = ["⚠️ 检测到上游机票接口 / 参考生态变更（仅监控通知，未自动改代码）："]
        lines_en = ["⚠️ Upstream flight API / ecosystem updates detected (read-only alert; no code modified):"]
        for d in drifts:
            lines_zh.append(f"- [{d['severity']}] {d['component']}：{d['summary_zh']}")
            lines_en.append(f"- [{d['severity']}] {d['component']}: {d['summary_en']}")
        lines_zh.append("请回复确认是否需要我依据上述变更执行代码适配与回归测试。")
        lines_en.append("Please confirm if you would like me to update the adapters and run regression tests.")
        note_zh = "\n".join(lines_zh)
        note_en = "\n".join(lines_en)
    else:
        note_zh = "✅ 上游接口与参考生态检查完毕，当前无破坏性变更或新版本需要适配。"
        note_en = "✅ Upstream APIs and reference ecosystem checked — all adapters are up to date."

    return {
        "checked_at_utc": now_iso,
        "upstream_changed": has_drift,
        "drift_count": len(drifts),
        "drifts": drifts,
        "checks": checks,
        "requires_user_confirmation": has_drift,
        "notification_zh": note_zh,
        "notification_en": note_en,
    }
