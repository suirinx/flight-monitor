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


def _google_metro_target(iatas: list[str], *, target_iata: str | None = None) -> str:
    """Resolve a Chrome-verified Google Flights city Freebase MID (e.g. '/m/06wjf' for Shanghai PVG+SHA)
    ONLY on a non-region pool (<8 airports) containing >=2 airports of that metro. Falls back cleanly to IATA."""
    clean = [str(x or "").strip().upper() for x in iatas if str(x or "").strip()]
    fallback = str(target_iata or (clean[0] if clean else "")).strip().upper()
    if not clean or len(clean) < 2 or len(clean) >= 8:
        return fallback
    cset = set(clean)
    anchor = fallback or clean[0]
    for metro_name, members in _METRO_CITY_GROUPS:
        if len(cset & members) >= 2 and anchor in members:
            mid = _GOOGLE_METRO_MIDS.get(metro_name)
            if mid:
                return mid
    return fallback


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


def expand_airport_spec(spec: str | list[str]) -> list[str]:
    """Expand comma-separated IATA codes and/or region/city presets into deduplicated uppercase airport IATA codes."""
    raw_items = spec.split(",") if isinstance(spec, str) else list(spec)
    out: list[str] = []
    for raw in raw_items:
        tok = str(raw or "").strip().upper()
        if not tok:
            continue
        if tok in REGION_PRESETS:
            for code in REGION_PRESETS[tok]:
                if code not in out:
                    out.append(code)
        elif re.fullmatch(r"[A-Z]{3}", tok):
            if tok not in out:
                out.append(tok)
        else:
            # Allow slash-separated combos such as "PVG/SHA"
            for sub in re.split(r"[/\s]+", tok):
                if sub in REGION_PRESETS:
                    for code in REGION_PRESETS[sub]:
                        if code not in out:
                            out.append(code)
                elif re.fullmatch(r"[A-Z]{3}", sub) and sub not in out:
                    out.append(sub)
    return out


class ProviderChallengeError(RuntimeError):
    """Raised when an upstream provider returns a CAPTCHA, verification wall, or gRPC challenge."""

    def __init__(self, status: str, message: str, manual_url: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.manual_url = manual_url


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


def _pb_gf_location(loc: str) -> bytes:
    """Encode a Google Flights Airport (type=1 IATA) or City/Entity Freebase MID (type=2 /m/...)."""
    raw = str(loc or "").strip()
    if raw.startswith(("/m/", "/g/")):
        return _pb_field_varint(1, 2) + _pb_field_str(2, raw)
    mid = _GOOGLE_METRO_MIDS.get(raw)
    if mid:
        return _pb_field_varint(1, 2) + _pb_field_str(2, mid)
    return _pb_field_varint(1, 1) + _pb_field_str(2, raw.upper())


def _norm_gf_loc_list(val: Any) -> list[str]:
    if isinstance(val, (list, tuple)):
        out = [str(x or "").strip() for x in val if str(x or "").strip()]
    else:
        s = str(val or "").strip()
        out = [s] if s else []
    return [x if x.startswith(("/m/", "/g/")) or x in _GOOGLE_METRO_MIDS else x.upper() for x in out]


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
    """
    tfs = encode_google_tfs(legs, cabin=cabin, trip_type=trip_type, adults=adults)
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

    # Path A: GetShoppingResults RPC
    rpc_err: ProviderChallengeError | None = None
    try:
        f_req = build_google_shopping_f_req(legs, cabin=cabin, adults=adults, sort_cheapest=True)
        rpc_qs = urllib.parse.urlencode({"hl": "en", "gl": gl, "curr": curr})
        rpc_url = f"{GOOGLE_SHOPPING_RPC_URL}?{rpc_qs}"
        status, body, _ = _http_request(
            rpc_url,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            data=f"f.req={f_req}".encode("utf-8"),
            timeout=timeout,
        )
        if status == 429 or status == 403:
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Flights HTTP {status}", manual_url)
        if status != 200:
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Flights HTTP {status}", manual_url)
        payloads = parse_google_batchexecute(body.decode("utf-8", errors="replace"))
        if payloads:
            its, insights = decode_google_payload(
                payloads[0], currency=curr, booking_url=manual_url, max_results=max_results, expected_legs=len(legs)
            )
            # Round-trip 2nd-leg pairing when RPC returns a valid outbound return-selection token (1 polite call for top pick)
            if len(legs) == 2 and its and its[0].get("_gf_return_token"):
                top_out = its[0]
                tok = str(top_out.pop("_gf_return_token"))
                try:
                    f_req2 = build_google_shopping_f_req(
                        legs, cabin=cabin, adults=adults, sort_cheapest=True, selected_outbound_token=tok
                    )
                    st2, body2, _ = _http_request(
                        rpc_url,
                        method="POST",
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                            "Accept-Language": "en-US,en;q=0.9",
                        },
                        data=f"f.req={f_req2}".encode("utf-8"),
                        timeout=min(timeout, 10.0),
                    )
                    if st2 == 200:
                        pl2 = parse_google_batchexecute(body2.decode("utf-8", errors="replace"))
                        if pl2:
                            ret_its, _ = decode_google_payload(pl2[0], currency=curr, booking_url=manual_url, max_results=3)
                            if ret_its and ret_its[0].get("legs"):
                                top_out["legs"].append(ret_its[0]["legs"][0])
                                tot_s = sum(len(lg["segments"]) for lg in top_out["legs"])
                                top_out["tickets"][0]["segment_indices"] = list(range(tot_s))
                                top_out["tickets"][0]["price_orig"] = ret_its[0]["tickets"][0]["price_orig"]
                                top_out["tickets"][0].pop("note", None)
                except Exception:
                    pass
            for it in its:
                it.pop("_gf_return_token", None)
            return {
                "provider": "Google_Flights",
                "status": "PRICED" if its else "NO_FARE",
                "method": "RPC_GET_SHOPPING_RESULTS",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": its,
                "price_insights": insights,
                "manual_url": manual_url,
            }
    except ProviderChallengeError as pe:
        if pe.status == "BLOCKED_BY_CAPTCHA":
            # Strict CAPTCHA / rate-limit circuit breaker: NEVER send a second request to Google!
            return {
                "provider": "Google_Flights",
                "status": pe.status,
                "method": "CIRCUIT_BROKEN",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "price_insights": None,
                "manual_url": manual_url,
                "error": str(pe),
                "remediation": "Use remaining live providers or open manual_url via Antigravity browser subagent (never bypass CAPTCHA).",
            }
        rpc_err = pe
    except Exception as exc:
        rpc_err = ProviderChallengeError("FAILED", str(exc), manual_url)

    # Path B: Single polite fallback to Protobuf `tfs` HTML GET (only on non-CAPTCHA RPC schema/edge mismatch)
    try:
        status, body, _ = _http_request(
            manual_url,
            method="GET",
            headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Cookie": "CONSENT=PENDING+987; SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiAo_CmBg",
            },
            timeout=timeout,
        )
        if status in (403, 429):
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Flights HTML HTTP {status}", manual_url)
        if status != 200:
            raise ProviderChallengeError("UPSTREAM_CHALLENGE", f"Google Flights HTML HTTP {status}", manual_url)
        ds1 = parse_google_html_ds1(body.decode("utf-8", errors="replace"))
        its, insights = decode_google_payload(
            ds1, currency=curr, booking_url=manual_url, max_results=max_results, expected_legs=len(legs)
        )
        for _it in its:
            _it.pop("_gf_return_token", None)
        return {
            "provider": "Google_Flights",
            "status": "PRICED" if its else "NO_FARE",
            "method": "PROTOBUF_TFS_HTML",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": its,
            "price_insights": insights,
            "manual_url": manual_url,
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
        "remediation": "Use remaining live providers or open manual_url via Antigravity browser subagent (never bypass CAPTCHA).",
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
        status, body, _ = _http_request(
            f"{GOOGLE_CALENDAR_RPC_URL}?{cal_qs}",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
            data=f"f.req={f_req}".encode("utf-8"),
            timeout=timeout,
        )
        if status in (403, 429):
            raise ProviderChallengeError("BLOCKED_BY_CAPTCHA", f"Google Calendar HTTP {status}", manual_url)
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
) -> list[dict[str, Any]]:
    """Convert Kiwi MCP JSON payload into Flight Monitor itineraries."""
    curr = str(resp_obj.get("currency") or default_currency or "EUR").strip().upper()
    allowed_airlines = {a.strip().upper() for a in (airlines or []) if a.strip()}
    itineraries: list[dict[str, Any]] = []

    for idx, item in enumerate(resp_obj.get("itineraries") or []):
        if len(itineraries) >= max_results:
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
    return itineraries


_KIWI_TRANSIENT_HTTP_CODES = frozenset({502, 503, 504})
_KIWI_TRANSIENT_RETRY_SLEEP = 2.5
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
) -> tuple[int, bytes, dict[str, str]]:
    """POST to KIWI_MCP_URL with at most 1 backoff retry on HTTP 502/503/504 or pure transport-layer transient drops.

    STRICT COMPLIANCE: NEVER retries HTTP 403/429 or any CAPTCHA/WAF/Turnstile/Cloudflare block.
    """
    req_kw: dict[str, Any] = {
        "method": "POST",
        "headers": headers,
        "data": data,
        "timeout": timeout,
    }
    if want_response_headers:
        req_kw["want_response_headers"] = True
    for attempt in range(2):
        try:
            st, body, hdrs = _http_request(KIWI_MCP_URL, **req_kw)
        except Exception as exc:
            if attempt == 0 and _is_kiwi_transient_transport_error(exc):
                time.sleep(_KIWI_TRANSIENT_RETRY_SLEEP)
                continue
            raise
        if attempt == 0 and st in _KIWI_TRANSIENT_HTTP_CODES:
            # Single backoff retry ONLY on transient gateway 502/503/504 (NEVER retry 403/429/CAPTCHA!)
            time.sleep(_KIWI_TRANSIENT_RETRY_SLEEP)
            continue
        return st, body, hdrs
    raise RuntimeError("Kiwi MCP retry loop exited unexpectedly")


def _init_kiwi_session(timeout: float = 12.0) -> tuple[int, str]:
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
    st_i, _, hdrs_i = _kiwi_http_post_with_retry(
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        data=init_payload,
        timeout=timeout,
        want_response_headers=True,
    )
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
            st_i, sid = _init_kiwi_session(timeout=min(timeout, 12.0))
            if st_i in (403, 429):
                return {
                    "provider": "Kiwi",
                    "status": "BLOCKED_BY_CAPTCHA",
                    "elapsed_seconds": round(time.perf_counter() - t0, 2),
                    "itineraries": [],
                    "manual_url": manual_url,
                    "error": f"Kiwi MCP init HTTP {st_i}",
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
        )
        if st_c in (400, 404) and (skip_init or used_pre_sid):
            # Fallback re-init ONCE if stateless/shared session unexpectedly rejected with 400/404.
            st_fb, sid_fb = _init_kiwi_session(timeout=min(timeout, 12.0))
            sid_fb = str(sid_fb or "").strip()
            if st_fb in (403, 429):
                return {
                    "provider": "Kiwi",
                    "status": "BLOCKED_BY_CAPTCHA",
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
                )
            elif used_pre_sid and st_c == 404 and st_fb == 200 and not sid_fb:
                # Server transitioned from stateful to stateless mid-sweep: drop stale header and retry once.
                sid = ""
                call_headers.pop("Mcp-Session-Id", None)
                st_c, body_c, _ = _kiwi_http_post_with_retry(
                    headers=call_headers,
                    data=call_payload,
                    timeout=timeout,
                )
        if st_c in (403, 429):
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_c}",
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
        its = parse_kiwi_response(
            parsed,
            default_currency=curr,
            max_stops=max_stops,
            airlines=airlines,
            max_results=max_results,
        )
        out_ok: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "PRICED" if its else "NO_FARE",
            "method": "KIWI_OFFICIAL_MCP",
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "itineraries": its,
            "manual_url": manual_url,
        }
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
    except urllib.error.HTTPError as he:
        st_he = int(getattr(he, "code", 0) or 0)
        if st_he in (403, 429):
            return {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "manual_url": manual_url,
                "error": f"Kiwi MCP HTTP {st_he}",
            }
        out_he: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "FAILED",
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
        out_exc: dict[str, Any] = {
            "provider": "Kiwi",
            "status": "FAILED",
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
        st, body, _ = _http_request(url, headers={"Accept": "application/json"}, timeout=timeout)
        if st in (403, 429):
            return {
                "provider": "Ryanair",
                "status": "BLOCKED_BY_CAPTCHA",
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


def _heal_wizz_version(current: str, *, timeout: float = 6.0) -> str | None:
    """Self-heal Wizz Air API version rotation via Api/asset/culture within a strict total time budget (thread-safe)."""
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
            rem = deadline - time.monotonic()
            if rem <= 0.5:
                break
            try:
                st, _, _ = _http_request(
                    f"{WIZZAIR_HOST}/{cand}/Api/asset/culture",
                    method="GET",
                    headers={"Accept": "application/json"},
                    timeout=min(2.5, rem),
                )
                if st in (200, 405):
                    _WIZZ_ACTIVE_VERSION = cand
                    return cand
            except Exception:
                continue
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
        st, body, _ = _http_request(
            f"{WIZZAIR_HOST}/{ver}/Api/search/timetable",
            method="POST",
            headers=hdrs,
            data=body_bytes,
            timeout=timeout,
        )
        if st == 404:
            healed = _heal_wizz_version(ver, timeout=min(timeout, 6.0))
            if healed:
                ver = healed
                st, body, _ = _http_request(
                    f"{WIZZAIR_HOST}/{ver}/Api/search/timetable",
                    method="POST",
                    headers=hdrs,
                    data=body_bytes,
                    timeout=timeout,
                )
        wizz_drift: dict[str, str] | None = None
        if ver != WIZZAIR_DEFAULT_VERSION:
            wizz_drift = _make_drift_signal(
                "WizzAir",
                "API_VERSION_BUMP",
                f"{WIZZAIR_DEFAULT_VERSION}->{ver}",
                message_zh=f"Wizz Air 接口版本已从 {WIZZAIR_DEFAULT_VERSION} 升级至 {ver}（本次查询已临时自愈适配）",
                message_en=f"Wizz Air API version rotated from {WIZZAIR_DEFAULT_VERSION} to {ver} (auto-healed for this run)",
            )
        if st in (403, 429):
            return {
                "provider": "WizzAir",
                "status": "BLOCKED_BY_CAPTCHA",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "itineraries": [],
                "calendar": [],
                "manual_url": manual_url,
                "error": f"Wizz Air HTTP {st}",
            }
        if st == 400 or st == 404:
            # Wizz Air returns 400/empty when airport pair isn't served; 404 after failed heal can signal version drift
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
    orig = origin.strip() if origin.strip() in _GOOGLE_METRO_MIDS else origin.strip().upper()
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
    if (not hint_s) or hint_s.startswith(("/m/", "/g/")) or (hint_s in _GOOGLE_REGION_MIDS):
        tfs = encode_google_explore_tfs(
            origin,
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
        origin,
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


def _build_short_wave_session_protocol() -> dict[str, Any]:
    """Return the standardized short-wave browser subagent reset & wave_audit zero-omission gate contract."""
    return {
        "enabled": True,
        "reset_scope": "BROWSER_SUBAGENT_LLM_CONTEXT_PER_WAVE",
        "max_gf_batches_per_wave": 3,
        "max_trip_hubs_per_wave": 6,
        "max_l3_candidates_per_wave": 2,
        "atomic_hub_date_window": True,
        "persist_each_wave_json_immediately": True,
        "require_wave_audit_block": True,
        "required_wave_audit_fields": [
            "wave_id",
            "phase",
            "planned_units",
            "checked_units",
            "blocked_or_failed_units",
            "multi_day_window_complete",
            "dynamic_leads",
        ],
        "phase_conditional_wave_audit_fields": {
            "GF_L1_AND_FOLLOWUP": [
                "gf_batch_card_counts (each item: batch_id, batch_hubs, date, direction, total_cards, card_counts_by_hub; optional no_flights_confirmed on 0-card solo requery)",
            ],
            "TRIP_L1_L2": [
                "trip_filter_reset_confirmed (MUST be true)",
                "trip_standard_adult_confirmed (recommended true; false is rejected)",
                "trip_hubs_checked",
            ],
        },
        "preserve_runner_up_candidates_per_hub_date": True,
        "pass_v_best_between_waves": True,
        "forbid_wave_reset_captcha_retry": True,
        "l3_separate_wave_with_immediate_screenshot_handoff": True,
        "parent_tracks_airline_l3_cooldown_seconds": 10,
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
        else (len(metro_origins) >= 8 and len(metro_destinations) < 8 and not return_date)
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
        for o_fallback in origins:
            if o_fallback not in rev_top_origs:
                rev_top_origs.append(o_fallback)
            if len(rev_top_origs) >= 6:
                break
        for hub_o in rev_top_origs[:6]:
            if hub_o == prim_dest:
                continue
            eff_dep_r = rev_orig_dates.get(hub_o) or departure_date
            gf_urls.append(
                {
                    "kind": "ONE_WAY",
                    "route": f"{hub_o}->{dest_city_label if rev_gf_dest != prim_dest else prim_dest}",
                    "date": eff_dep_r,
                    "url": build_google_flights_url(
                        [{"origin": hub_o, "destination": rev_gf_dest, "date": eff_dep_r}],
                        cabin=cabin, adults=adults, currency=gf_curr,
                    ),
                    "url_fallback": build_google_flights_url(
                        [{"origin": hub_o, "destination": rev_gf_dest, "date": eff_dep_r}],
                        cabin=cabin, adults=adults, currency=None,
                    ),
                }
            )
            trip_urls.append(
                {
                    "kind": "ONE_WAY",
                    "route": f"{hub_o}->{rev_trip_dest}",
                    "date": eff_dep_r,
                    "url": build_trip_com_search_url(
                        hub_o, rev_trip_dest, eff_dep_r, return_date=None, cabin=cabin, adults=adults, currency=curr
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
        """Map each hub to its cheapest itinerary's longest/intercontinental trunk flight signature (for single-trunk feeder capping)."""
        import math
        from time_gate import airport_tz, parse_dt_to_utc

        out_t: dict[str, str] = {}

        def _seg_duration_minutes(seg_x: dict[str, Any]) -> float:
            d_raw = seg_x.get("duration_min")
            if d_raw is not None and not isinstance(d_raw, bool):
                try:
                    d_val = float(d_raw)
                    if math.isfinite(d_val) and d_val > 0:
                        return d_val
                except Exception:
                    pass
            dep_s = str(seg_x.get("dep_local") or "").strip()
            arr_s = str(seg_x.get("arr_local") or "").strip()
            if dep_s and arr_s:
                try:
                    d_ap = str(seg_x.get("dep_iata") or "").strip().upper()
                    a_ap = str(seg_x.get("arr_iata") or "").strip().upper()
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

        def _record_segs(segs_x: list[dict[str, Any]]) -> None:
            if not segs_x:
                return
            hub_c = str((segs_x[0].get("dep_iata") if reverse else segs_x[-1].get("arr_iata")) or "").strip().upper()
            if not hub_c or hub_c in out_t:
                return
            # Identify the true longest/intercontinental trunk segment (e.g. CX297 890m HKG->MAD inside
            # PVG/SHA->HKG->MAD->STN/LTN) rather than a short regional feeder; tie-break by direction.
            if len(segs_x) == 1:
                trunk_seg = segs_x[0]
            else:
                durs = [_seg_duration_minutes(s) for s in segs_x]
                if all(d > 0 for d in durs) or max(durs) >= 300.0:
                    best_i = max(range(len(segs_x)), key=lambda i: (durs[i], i if reverse else -i))
                    trunk_seg = segs_x[best_i]
                else:
                    trunk_seg = segs_x[-1] if reverse else segs_x[0]
            raw_fno = str(trunk_seg.get("operating_flight_no") or trunk_seg.get("flight_no") or "")
            trunk_fno = re.sub(r"[^A-Z0-9]", "", raw_fno.upper())
            if not trunk_fno:
                t_dep = str(trunk_seg.get("dep_iata") or "").strip().upper()
                t_arr = str(trunk_seg.get("arr_iata") or "").strip().upper()
                if t_dep and t_arr:
                    trunk_fno = f"{t_dep}->{t_arr}"
            if trunk_fno:
                out_t[hub_c] = trunk_fno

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
    ) -> list[str]:
        """Select up to `cap` Trip.com hubs guaranteeing core intercontinental hubs + capping non-core single-trunk floods."""
        if len(ranked_pool) <= cap:
            return list(ranked_pool)
        pool_set = set(ranked_pool)
        eu_core_list = [h for h in REGION_PRESETS["EUROPE_CORE"] if h in pool_set]
        if len(eu_core_list) >= 8:
            guaranteed_core = eu_core_list[:cap]
        elif len(raw_pool) >= 16:
            guaranteed_core = [h for h in raw_pool[:12] if h in pool_set][:cap]
        else:
            guaranteed_core = []
        selected: set[str] = set(guaranteed_core)
        trunk_counts: dict[str, int] = {}
        # Phase 1: Add trunk-diversified non-core dynamic winners (<= max_noncore_per_trunk per shared trunk)
        for h in ranked_pool:
            if len(selected) >= cap:
                break
            if h in selected:
                continue
            tk_sig = trunk_by_hub.get(h) or f"UNIQUE:{h}"
            if trunk_counts.get(tk_sig, 0) >= max_noncore_per_trunk:
                continue
            selected.add(h)
            trunk_counts[tk_sig] = trunk_counts.get(tk_sig, 0) + 1
        # Phase 2: Backfill any remaining slots up to `cap` in ranked price order
        for h in ranked_pool:
            if len(selected) >= cap:
                break
            if h not in selected:
                selected.add(h)
        # Preserve price-priority ordering among selected hubs (with guaranteed core hubs preserved even if ranked later)
        ordered = [h for h in ranked_pool if h in selected]
        for h in guaranteed_core:
            if h in selected and h not in ordered:
                ordered.append(h)
        return ordered[:cap]

    gf_batches: list[dict[str, Any]] = []
    trip_interleaved: list[dict[str, Any]] = []
    if is_rev_region:
        dest_city_q = dest_city_label
        orig_best_date: dict[str, str] = {}
        ranked_origs: list[str] = []
        for it_t in top_itineraries[:500]:
            lgs_t = it_t.get("legs") or []
            s0_t = (lgs_t[0].get("segments") or []) if lgs_t else []
            if s0_t:
                oi_t = str(s0_t[0].get("dep_iata") or "").strip().upper()
                dt_t = str(s0_t[0].get("dep_local") or "")[:10]
                if oi_t and oi_t not in orig_best_date and len(dt_t) == 10:
                    orig_best_date[oi_t] = dt_t
                if oi_t and oi_t not in ranked_origs:
                    ranked_origs.append(oi_t)
        for o_i in origins:
            if o_i not in ranked_origs:
                ranked_origs.append(o_i)
        for bi in range(0, len(ranked_origs), 4):
            chunk = ranked_origs[bi : bi + 4]
            b_dt = orig_best_date.get(chunk[0]) or departure_date
            batch_gf_url = build_google_flights_url(
                [{"origin": chunk, "destination": rev_gf_dest, "date": b_dt}],
                cabin=cabin, adults=adults, currency=gf_curr,
                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
            )
            batch_gf_url_fb = build_google_flights_url(
                [{"origin": chunk, "destination": rev_gf_dest, "date": b_dt}],
                cabin=cabin, adults=adults, currency=None,
                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
            )
            batch_rec: dict[str, Any] = {
                "batch_no": (bi // 4) + 1,
                "origins": chunk,
                "destination_query": dest_city_q,
                "dates": dep_dates_sorted,
                "wave": (bi // 4) + 1,
                "google_flights_url": batch_gf_url,
                "google_flights_url_fallback": batch_gf_url_fb,
                "note": "Open google_flights_url (and every date in google_flights_urls_by_date on <=4d windows) directly — pre-encodes <=4 origins + metro city entity and opens Cheapest tab pre-expanded; if '&curr=CNY' triggers Google Flights 'Oops' on a non-CN IP, immediately open google_flights_url_fallback (currency-free) and let FX convert to CNY; tally per-hub cards and re-query any hub with <=10 cards when total hits >=295.",
            }
            if short_gf_all_dates:
                batch_rec["google_flights_urls_by_date"] = {
                    d_str: build_google_flights_url(
                        [{"origin": chunk, "destination": rev_gf_dest, "date": d_str}],
                        cabin=cabin, adults=adults, currency=gf_curr,
                        tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                    )
                    for d_str in dep_dates_sorted
                }
                batch_rec["google_flights_urls_by_date_fallback"] = {
                    d_str: build_google_flights_url(
                        [{"origin": chunk, "destination": rev_gf_dest, "date": d_str}],
                        cabin=cabin, adults=adults, currency=None,
                        tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                    )
                    for d_str in dep_dates_sorted
                }
            gf_batches.append(batch_rec)
        trip_hub_cap = max(16, min(24, len(ranked_origs)))
        rev_trunks = _extract_hub_trunk_map(top_itineraries, reverse=True)
        trip_selected_origs = _select_trip_hubs_with_core_floor(ranked_origs, origins, rev_trunks, trip_hub_cap)
        for idx_h, hub_o in enumerate(trip_selected_origs):
            b_dt = orig_best_date.get(hub_o) or departure_date
            trip_interleaved.append(
                {
                    "hub": hub_o,
                    "route": f"{hub_o}->{dest_city_q}",
                    "wave": (idx_h // 4) + 1,
                    "best_date": b_dt,
                    "trip_com_url": build_trip_com_search_url(
                        hub_o, rev_trip_dest, b_dt, return_date=None, cabin=cabin, adults=adults, currency=curr
                    ),
                    "action": "READ_PRICE_AND_BAGGAGE_ONLY_NO_CHECKOUT",
                }
            )
    else:
        orig_city_q = orig_city_label
        ranked_dests: list[str] = list(top_dest_hubs)
        for it_tf in top_itineraries[:500]:
            lgs_tf = it_tf.get("legs") or []
            s0_tf = (lgs_tf[0].get("segments") or []) if lgs_tf else []
            if s0_tf:
                di_tf = str(s0_tf[-1].get("arr_iata") or "").strip().upper()
                dt_tf = str(s0_tf[0].get("dep_local") or "")[:10]
                if di_tf and di_tf not in hub_out_best_date and len(dt_tf) == 10:
                    hub_out_best_date[di_tf] = dt_tf
                if di_tf and di_tf not in ranked_dests and di_tf != prim_orig:
                    ranked_dests.append(di_tf)
        for d_i in destinations:
            if d_i not in ranked_dests and d_i != prim_orig:
                ranked_dests.append(d_i)
        for bi in range(0, len(ranked_dests), 4):
            chunk = ranked_dests[bi : bi + 4]
            b_dt = hub_out_best_date.get(chunk[0]) or departure_date
            b_rt = (hub_in_best_date.get(chunk[0]) or return_date) if return_date else None
            legs_b: list[dict[str, Any]] = [{"origin": fwd_gf_orig, "destination": chunk, "date": b_dt}]
            if b_rt:
                legs_b.append({"origin": chunk, "destination": fwd_gf_orig, "date": b_rt})
            batch_gf_url = build_google_flights_url(
                legs_b, cabin=cabin, adults=adults, currency=gf_curr,
                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
            )
            batch_gf_url_fb = build_google_flights_url(
                legs_b, cabin=cabin, adults=adults, currency=None,
                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
            )
            batch_rec_f: dict[str, Any] = {
                "batch_no": (bi // 4) + 1,
                "origin_query": orig_city_q,
                "origins": [orig_city_q] if len(metro_origins) > 4 else list(metro_origins),
                "destinations": chunk,
                "destination_query": chunk[0] if len(chunk) == 1 else " / ".join(chunk),
                "dates": dep_dates_sorted,
                "wave": (bi // 4) + 1,
                "google_flights_url": batch_gf_url,
                "google_flights_url_fallback": batch_gf_url_fb,
                "note": "Open google_flights_url (and every date in google_flights_urls_by_date on <=4d windows) directly — pre-encodes metro origin entity + <=4 batch destinations and opens Cheapest tab pre-expanded; if '&curr=CNY' triggers Google Flights 'Oops' on a non-CN IP, immediately open google_flights_url_fallback (currency-free) and let FX convert to CNY; tally per-hub cards and re-query any hub with <=10 cards when total hits >=295.",
            }
            by_dt_map: dict[str, str] = {}
            by_dt_map_fb: dict[str, str] = {}
            if not return_date:
                if short_gf_all_dates:
                    by_dt_map = {
                        d_str: build_google_flights_url(
                            [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}],
                            cabin=cabin, adults=adults, currency=gf_curr,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                        for d_str in dep_dates_sorted
                    }
                    by_dt_map_fb = {
                        d_str: build_google_flights_url(
                            [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}],
                            cabin=cabin, adults=adults, currency=None,
                            tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                        for d_str in dep_dates_sorted
                    }
            else:
                eff_ret_dates = ret_dates_sorted or [return_date]
                if (
                    1 <= len(dep_dates_sorted) <= 4
                    and 1 <= len(eff_ret_dates) <= 4
                    and 2 <= (len(dep_dates_sorted) * len(eff_ret_dates)) <= 9
                ):
                    if len(eff_ret_dates) == 1:
                        r_fix = eff_ret_dates[0]
                        by_dt_map = {
                            d_str: build_google_flights_url(
                                [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fwd_gf_orig, "date": r_fix}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                            if r_fix >= d_str
                        }
                        by_dt_map_fb = {
                            d_str: build_google_flights_url(
                                [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fwd_gf_orig, "date": r_fix}],
                                cabin=cabin, adults=adults, currency=None,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                            if r_fix >= d_str
                        }
                    else:
                        by_dt_map = {
                            f"{d_str}..{r_str}": build_google_flights_url(
                                [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fwd_gf_orig, "date": r_str}],
                                cabin=cabin, adults=adults, currency=gf_curr,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                            for r_str in eff_ret_dates
                            if r_str >= d_str
                        }
                        by_dt_map_fb = {
                            f"{d_str}..{r_str}": build_google_flights_url(
                                [{"origin": fwd_gf_orig, "destination": chunk, "date": d_str}, {"origin": chunk, "destination": fwd_gf_orig, "date": r_str}],
                                cabin=cabin, adults=adults, currency=None,
                                tfu=GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            for d_str in dep_dates_sorted
                            for r_str in eff_ret_dates
                            if r_str >= d_str
                        }
            if by_dt_map:
                batch_rec_f["google_flights_urls_by_date"] = by_dt_map
                batch_rec_f["google_flights_urls_by_date_fallback"] = by_dt_map_fb
            gf_batches.append(batch_rec_f)
        trip_hub_cap = max(16, min(24, len(ranked_dests))) if len(ranked_dests) >= 16 else len(ranked_dests)
        fwd_trunks = _extract_hub_trunk_map(top_itineraries, reverse=False, fallback_oneways=outbound_oneways)
        trip_selected_dests = _select_trip_hubs_with_core_floor(ranked_dests, destinations, fwd_trunks, trip_hub_cap)
        for idx_h, hub_d in enumerate(trip_selected_dests):
            b_dt = hub_out_best_date.get(hub_d) or departure_date
            b_rt = (hub_in_best_date.get(hub_d) or return_date) if return_date else None
            trip_interleaved.append(
                {
                    "hub": hub_d,
                    "route": f"{orig_city_q}<->{hub_d}" if b_rt else f"{orig_city_q}->{hub_d}",
                    "wave": (idx_h // 4) + 1,
                    "best_date": b_dt,
                    "trip_com_url": build_trip_com_search_url(
                        fwd_trip_orig, hub_d, b_dt, return_date=b_rt, cabin=cabin, adults=adults, currency=curr
                    ),
                    "action": "READ_PRICE_AND_BAGGAGE_ONLY_NO_CHECKOUT",
                }
            )

    browser_execution_rules = {
        "forbid_google_clk_redirect": True,
        "prefer_direct_tfs_entry_url": True,
        "gf_currency": gf_curr or "AUTO",
        "gf_currency_fallback_on_oops": True,
        "gf_cheapest_expanded_tfu": GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
        "gf_short_window_preencoded_all_dates_max_days": 4,
        "max_origins_per_gf_batch": 4,
        "use_city_entity_for_multi_airport_metro": True,
        "gf_300_card_starvation_requery_guard": True,
        "gf_300_card_starvation_threshold": 10,
        "interleave_gf_and_trip": True,
        "l1_l2_price_only_skip_checkout": True,
        "stagger_dual_worker_domains": True,
        "forbid_screenshot_on_busy_or_error_page": True,
        "trip_com_reset_checked_bag_filter_between_navigations": True,
        "trip_com_reset_all_filters_nonstop_and_baggage": True,
        "trip_com_short_window_force_all_dates_max_days": 4,
        "trip_com_standard_adult_fare_only": True,
        "trip_com_guaranteed_core_hubs_floor": True,
        "trip_com_max_noncore_feeders_per_trunk": max_noncore_per_trunk,
        "trip_com_decouple_l1_l2_from_l3_session": True,
        "trip_com_l1_l2_max_continuous_queries_before_l3": 24,
        "l3_priority_order": ["Airline_Direct", "Kiwi_Native_Shortlink", "Trip_Com_Fresh_Or_Cooled_Session"],
        "l3_airline_same_domain_cooldown_seconds": 10,
        "l3_interleave_different_airlines": True,
        "l3_cn_login_wall_fallback_global_pos": True,
        "short_wave_session_reset_guard": True,
        "short_wave_session_protocol": _build_short_wave_session_protocol(),
        "browser_driver_modes": {
            "builtin_webview": "Primary isolated Antigravity browser subagent (webview_browser): fast page-load probe (no Allow popup), screenshots auto-saved under browser_evidence/<subagent_id>/final_step_<N>.png and host-verified via BROWSER_HOST_FACTS.",
            "external_chrome_devtools": "Fallback external Chrome DevTools MCP: call list_pages first and wait for user to click 'Allow' on Chrome remote debugging prompt; screenshots under Temp\\chrome-devtools-mcp-*\\screenshot.png or .system_generated/steps/<N>/media_0.png.",
        },
        "page_load_timeout_seconds": 30,
        "note": (
            "Preserve broad Google Flights & Trip.com hub coverage (guaranteeing core intercontinental hubs and capping non-core single-trunk feeders at <=3 per trunk so LCC feeders never crowd out major hubs); "
            "stagger dual browser workers across domains (e.g., Worker 1 starts on Trip.com while Worker 2 starts on Google Flights) "
            "to avoid simultaneous cold-starts on the same domain; "
            "open each batch's pre-encoded google_flights_url (and every date in google_flights_urls_by_date on <=4d windows) directly — "
            "lands straight on the expanded Cheapest tab (zero ~4s View-more render lag) while keeping Best tab 1 click away for nonstop baselines; "
            "chunk Google Flights multi-hub queries to <=4 airports + metro city entity; "
            "GF 300-CARD STARVATION & NEAR-STARVATION GUARD: on Google Flights 'Cheapest' expanded view, Google hard-caps total cards at 300 across the batch — "
            "ALWAYS tally returned card counts per batch hub, and whenever total cards hit >=295 and ANY batch hub has <=10 cards (0-card full starvation OR 1-10 card near-starvation), "
            "MUST re-query the starved/near-starved hub(s) solo or in a 2-hub follow-up; "
            "interleave Trip.com (3-4 hubs/wave) and Google Flights waves to prevent burst WAF; "
            "on Trip.com, ALWAYS verify/uncheck BOTH 'Nonstop' (Stops) AND 'Checked baggage' (clear all active filters) BEFORE reading bare-fare lowest "
            "(Trip.com persists Checked baggage in session storage and can auto-check Nonstop on hubs like FRA), then toggle Checked baggage ON for checked-bag lowest and immediately uncheck again; "
            "ALWAYS read/select Standard Adult Economy fares on Trip.com (NEVER mix restricted Student/Youth 3rd-column or sidebar promo prices into adult rankings); "
            "on short multi-day windows (<=4 days), click EVERY window date on Trip.com regardless of 7-day strip numbers (stale numeric strip prices can exceed live fares by CNY 480-1,400); "
            "verify live flight prices & baggage on L1/L2 search/drawer only (do NOT click checkout on every hub); "
            "TRIP.COM L1/L2 vs L3 SESSION DECOUPLING: never click Select/Book into Trip.com L3 checkout immediately after >24 continuous L1/L2 search queries in the same session (high anti-bot trigger risk) — "
            "decouple L3 checkout by prioritizing Airline Direct websites and Kiwi native shortlinks first, and use a fresh or cooled session if Trip.com L3 checkout is needed; "
            "L3 AIRLINE DIRECT ANTI-WAF & CN LOGIN-WALL GUARD: when verifying multiple candidates on Airline Direct websites, "
            "interleave different airline domains (e.g. MU -> CX -> MF -> CX) and keep >=8-10s cooldown between consecutive L3 searches on the same Akamai/WAF-protected airline site (e.g. Cathay Pacific); "
            "if a Mainland China airline site (e.g. XiamenAir en-cn) enforces a member login wall before fare selection, NEVER bypass login — "
            "switch directly to that airline's guest-accessible Global/English POS (e.g. en-ww / global.*) or fall back to Kiwi/Trip.com L3, and disclose any POS settlement-currency difference honestly; "
            "NEVER call take_screenshot on busy/loading or network-error pages — "
            "if a page exceeds 30s timeout, immediately reload or switch/skip instead of hanging 3 minutes; "
            "NEVER click Google Flights /travel/clk/f redirects — use Airline Direct URLs, direct Kiwi shortlinks, "
            "or fresh/cooled Trip.com midpolicyid links for final TOP L3 verification; "
            "SHORT-WAVE SESSION RESET + WAVE_AUDIT ZERO-OMISSION GATE: when executing via browser subagents, reset subagent LLM context per short wave "
            "(<=3 GF batches, <=6 Trip.com hubs / 1-2 micro-waves, <=2 L3 items per wave) to prevent 511K context-rot omissions; "
            "keep each hub's full multi-day Branch-and-Bound window atomic within one wave, preserve runner-up candidates per hub/date, "
            "persist each wave's raw JSON + wave_audit block to disk (wave_<N>.json) and gate with merge-quotes --require-wave-audit --strict-wave-gate "
            "(resolving any GF 300-card starved hub or open dynamic lead via a follow-up wave, handing off L3 screenshots immediately, "
            "and NEVER spawning a fresh wave to retry/bypass a BLOCKED_BY_CAPTCHA source)."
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
            "MANDATORY: Probe 1 browser subagent FIRST — for built-in isolated webview_browser, verify connectivity/page load directly "
            "(no remote-debugging popup required; screenshots auto-saved under browser_evidence/<subagent_id>/ and verified via BROWSER_HOST_FACTS); "
            "for external Chrome DevTools MCP, call list_pages and wait until the user clicks 'Allow' on Chrome's "
            "remote debugging prompt before running the full workflow so Google Flights & Trip.com are never skipped."
        ),
        "google_flights_policy": "BROWSER_SUBAGENT_ONLY_SLOW_PACED (never bulk-hammer Google Flights via headless urllib)",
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
    max_deep_hubs: int = 10,
    max_trip_hubs: int = 8,
    open_jaw: bool = True,
    expand_origin_gateways_opt: bool = False,
    expand_dest_gateways_opt: bool = False,
) -> dict[str, Any]:
    """Generate a zero-API, pure-browser Rule A fallback plan (Explore RT+OW 15-25 city radar + Top 8-10 hub deep dive; symmetric for reverse-region)."""
    orig_list = expand_airport_spec(origins)
    dest_list = expand_airport_spec(destinations)
    if not orig_list or not dest_list:
        raise ValueError(f"Empty airport pool for browser-only plan: origins={origins!r}, destinations={destinations!r}")
    base_orig_list = list(orig_list)
    base_dest_list = list(dest_list)
    is_rev_b = len(base_orig_list) >= 8 and len(base_dest_list) < 8 and not return_date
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
    is_region_preset = (
        isinstance(destinations, str)
        and any(tok.strip().upper() in REGION_PRESETS for tok in destinations.split(",") if tok.strip())
    ) or any(base_dest_list == v for v in REGION_PRESETS.values()) or is_rev_b
    all_valid_dests = [h for h in (base_orig_list if is_rev_b else dest_list) if h != (prim_dest if is_rev_b else prim_orig)]
    if is_region_preset:
        deep_cap = max(1, min(16 if is_rev_b else 12, int(max_deep_hubs or (16 if is_rev_b else 10))))
        trip_cap = max(1, min(deep_cap, int(max_trip_hubs or (16 if is_rev_b else 8))))
        deep_hubs = all_valid_dests[:deep_cap]
    else:
        # User explicitly named specific cities/airports -> check ALL named cities without truncating!
        deep_hubs = all_valid_dests
        trip_cap = len(deep_hubs)

    dep_win_b = _resolve_date_window(departure_date, departure_date_end, flex_days=departure_flex_days)
    ret_win_b = _resolve_date_window(return_date, return_date_end, flex_days=return_flex_days) if return_date else None
    eff_dep_b = dep_win_b["center"]
    eff_ret_b = ret_win_b["center"] if ret_win_b else None
    is_multi_day_b = dep_win_b["span_days"] > 1 or bool(ret_win_b and ret_win_b["span_days"] > 1)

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

    gf_urls: list[dict[str, str]] = []
    trip_urls: list[dict[str, str]] = []
    rev_trip_dest_b = _trip_com_metro_code(base_dest_list) or prim_dest
    fwd_trip_orig_b = _trip_com_metro_code(base_orig_list) or prim_orig
    rev_gf_dest_b = _google_metro_target(base_dest_list) or prim_dest
    fwd_gf_orig_b = _google_metro_target(base_orig_list) or prim_orig
    for idx_h, hub in enumerate(deep_hubs):
        if is_rev_b:
            gf_urls.append(
                {
                    "kind": "ONE_WAY",
                    "route": f"{hub}->{prim_dest}",
                    "date": eff_dep_b,
                    "url": build_google_flights_url(
                        [{"origin": hub, "destination": rev_gf_dest_b, "date": eff_dep_b}],
                        cabin=cabin, adults=adults, currency=gf_curr,
                    ),
                    "url_fallback": build_google_flights_url(
                        [{"origin": hub, "destination": rev_gf_dest_b, "date": eff_dep_b}],
                        cabin=cabin, adults=adults, currency=None,
                    ),
                }
            )
            if idx_h < trip_cap:
                trip_urls.append(
                    {
                        "kind": "ONE_WAY",
                        "route": f"{hub}->{rev_trip_dest_b}",
                        "date": eff_dep_b,
                        "url": build_trip_com_search_url(
                            hub, rev_trip_dest_b, eff_dep_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                        ),
                    }
                )
            continue
        legs_rt = [{"origin": fwd_gf_orig_b, "destination": hub, "date": eff_dep_b}]
        if eff_ret_b:
            legs_rt.append({"origin": hub, "destination": fwd_gf_orig_b, "date": eff_ret_b})
        gf_urls.append(
            {
                "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
                "route": f"{prim_orig}<->{hub}" if eff_ret_b else f"{prim_orig}->{hub}",
                "date": f"{eff_dep_b}..{eff_ret_b}" if eff_ret_b else eff_dep_b,
                "url": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=gf_curr),
                "url_fallback": build_google_flights_url(legs_rt, cabin=cabin, adults=adults, currency=None),
            }
        )
        if open_jaw and eff_ret_b:
            gf_urls.append(
                {
                    "kind": "OUTBOUND_ONE_WAY",
                    "route": f"{prim_orig}->{hub}",
                    "date": eff_dep_b,
                    "url": build_google_flights_url(
                        [{"origin": fwd_gf_orig_b, "destination": hub, "date": eff_dep_b}],
                        cabin=cabin, adults=adults, currency=gf_curr,
                    ),
                    "url_fallback": build_google_flights_url(
                        [{"origin": fwd_gf_orig_b, "destination": hub, "date": eff_dep_b}],
                        cabin=cabin, adults=adults, currency=None,
                    ),
                }
            )
            gf_urls.append(
                {
                    "kind": "INBOUND_ONE_WAY",
                    "route": f"{hub}->{prim_orig}",
                    "date": eff_ret_b,
                    "url": build_google_flights_url(
                        [{"origin": hub, "destination": fwd_gf_orig_b, "date": eff_ret_b}],
                        cabin=cabin, adults=adults, currency=gf_curr,
                    ),
                    "url_fallback": build_google_flights_url(
                        [{"origin": hub, "destination": fwd_gf_orig_b, "date": eff_ret_b}],
                        cabin=cabin, adults=adults, currency=None,
                    ),
                }
            )
        if idx_h < trip_cap:
            trip_urls.append(
                {
                    "kind": "ROUND_TRIP" if eff_ret_b else "ONE_WAY",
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
                        "route": f"{hub}->{fwd_trip_orig_b}",
                        "date": eff_ret_b,
                        "url": build_trip_com_search_url(
                            hub, fwd_trip_orig_b, eff_ret_b, return_date=None, cabin=cabin, adults=adults, currency=curr
                        ),
                    }
                )

    return {
        "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "search_mode": "browser_only",
        "rule_label": "RULE_A_BROWSER_ONLY_FALLBACK",
        "query": {
            "origins": orig_list,
            "origin_gateways_expanded": bool(expand_origin_gateways_opt),
            "origin_gateways_added": origin_gateways_added,
            "destinations": dest_list,
            "dest_gateways_expanded": bool(expand_dest_gateways_opt),
            "dest_gateways_added": dest_gateways_added,
            "deep_dive_hubs": deep_hubs,
            "trip_com_hubs": deep_hubs[:trip_cap],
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
            "cabin": cabin.upper(),
            "adults": adults,
            "currency": curr,
            "gf_currency": gf_curr or "AUTO",
            "providers": ["browser_google_flights", "browser_trip_com", "browser_airline_direct"],
        },
        "preflight_gate": (
            "MANDATORY: Probe 1 browser subagent FIRST — for built-in isolated webview_browser, verify connectivity/page load directly "
            "(no remote-debugging popup required; screenshots auto-saved under browser_evidence/<subagent_id>/ and verified via BROWSER_HOST_FACTS); "
            "for external Chrome DevTools MCP, call list_pages and wait until the user clicks 'Allow' on Chrome's "
            "remote debugging prompt before starting Rule A browser verification."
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
            "stagger_dual_worker_domains": True,
            "forbid_screenshot_on_busy_or_error_page": True,
            "page_load_timeout_seconds": 30,
            "short_wave_session_protocol": _build_short_wave_session_protocol(),
            "pacing": "Slow-paced real Chrome session (stagger dual workers across Trip.com vs Google Flights to avoid same-domain cold-start collisions; when using browser subagents, reset LLM context per short wave <=3 GF batches / <=6 Trip.com hubs with immediate wave_<N>.json persistence and wave_audit gap gating; 2-3s between navigations; NEVER call take_screenshot on busy/error pages; reload or switch/skip after 30s timeout; strict 0 CAPTCHA bypass).",
            "target_hub_count": len(deep_hubs),
            "deep_dive_hubs": deep_hubs,
            "trip_com_focus_hubs": deep_hubs[:trip_cap],
            "google_flights_browser_urls": gf_urls,
            "trip_com_browser_urls": trip_urls,
        },
        "stage3_l3_verification": {
            "decouple_trip_com_l1_l2_from_l3": True,
            "trip_com_l1_l2_max_continuous_queries_before_l3": 24,
            "max_candidates_per_wave": 2,
            "immediate_screenshot_handoff": True,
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
            "Rule A pure browser-only plan generated with 0 aggregator API calls. Execute via <=2 browser subagents "
            "(built-in isolated webview_browser probe with BROWSER_HOST_FACTS, or external Chrome DevTools list_pages + Allow handshake), "
            "decoupling Trip.com L1/L2 sweeps from L3 checkout."
        ),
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
    coverage: list[dict[str, Any]] = []
    provider_statuses: list[dict[str, Any]] = []
    raw_drift_signals: list[dict[str, Any]] = []
    price_insights: dict[str, Any] | None = None
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for pname in prov_list:
        res = results_by_prov.get(pname) or {"provider": pname, "status": "FAILED", "itineraries": []}
        prov_label = str(res.get("provider") or pname)
        its = res.get("itineraries") or []
        all_itineraries.extend(its)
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
            "status": str(res.get("status") or "FAILED"),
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
    )
    drift_alerts = _collect_drift_alerts(raw_drift_signals)
    res_conc: dict[str, Any] = {
        "run_utc": now_iso,
        "query": {
            "origin": orig,
            "destination": dest,
            "departure_date": departure_date,
            "return_date": return_date,
            "cabin": cabin.upper(),
            "adults": adults,
            "currency": curr,
            "max_stops": max_stops,
            "airlines": airlines or [],
            "providers": prov_list,
        },
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "provider_statuses": provider_statuses,
        "price_insights": price_insights,
        "upstream_drift_alerts": drift_alerts,
        "currencies_seen": currencies_seen,
        "mixed_currencies": mixed_ccy,
        "itineraries_count": len(all_itineraries),
        "itineraries": all_itineraries,
        "raw_search_records_count": len(raw_conc_records),
        "raw_search_records": raw_conc_records,
        "coverage": coverage,
        "browser_verification_plan": browser_plan,
        "verification_note": (
            "Fast-search results are honestly marked DISCOVERED. "
            "Follow browser_verification_plan (built-in isolated webview_browser probe with BROWSER_HOST_FACTS, "
            "or external Chrome DevTools list_pages + Allow handshake -> browser subagent slow-paced "
            "Google Flights tfs= + Trip.com dual-source cross-check -> decoupled L3 checkout verification BOOKING_CHECKED)."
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

    def _cal_one(p: str) -> dict[str, Any]:
        if p == "google":
            return search_google_calendar(
                orig, dest, from_date, to_date,
                return_trip_days=return_trip_days, cabin=cabin, adults=adults, currency=curr,
                max_stops=max_stops, airlines=airlines, timeout=timeout,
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
                adults=adults, currency=curr, timeout=timeout, max_results=60,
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
            open_jaw=bool(open_jaw or smart_diy3),
            expand_origin_gateways_opt=expand_origin_gateways_opt,
            expand_dest_gateways_opt=expand_dest_gateways_opt,
        )

    t0 = time.perf_counter()
    orig_list = expand_airport_spec(origins)
    dest_list = expand_airport_spec(destinations)
    if not orig_list or not dest_list:
        raise ValueError(f"Empty airport pool after expanding origins={origins!r}, destinations={destinations!r}")
    base_orig_list = list(orig_list)
    base_dest_list = list(dest_list)
    is_reverse_region = len(base_orig_list) >= 8 and len(base_dest_list) < 8
    is_forward_region = len(base_dest_list) >= 8 and len(base_orig_list) < 8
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

    # Shared Google & Kiwi circuit-breakers across pairs: never keep hammering a rate-limited/challenged provider!
    google_tripped = threading.Event()
    google_trip_lock = threading.Lock()
    google_trip_err = {"msg": ""}
    kiwi_tripped = threading.Event()
    kiwi_trip_lock = threading.Lock()
    kiwi_trip_state: dict[str, Any] = {"consec_blocked": 0, "msg": ""}

    # Shared/stateless Kiwi MCP session probe across the entire multi-airport sweep (halves HTTP round-trips):
    # - HTTP 200 + non-empty mcp-session-id -> "shared" (reuse session_id on every tools/call)
    # - HTTP 200 + empty mcp-session-id     -> "stateless" (skip per-call initialize; fallback re-init only on 400/404)
    # - non-200 or probe failure            -> "per_call" (each call initializes normally; 403/429 counts toward circuit breaker)
    shared_kiwi_sid = ""
    kiwi_session_mode = "per_call"
    if "kiwi" in prov_list:
        try:
            st_k, sid_k = _init_kiwi_session(timeout=min(timeout, 12.0))
            sid_k = str(sid_k or "").strip()
            if st_k == 200:
                if sid_k:
                    shared_kiwi_sid = sid_k
                    kiwi_session_mode = "shared"
                else:
                    kiwi_session_mode = "stateless"
            elif st_k in (403, 429):
                kiwi_trip_state["consec_blocked"] = 1
                kiwi_trip_state["msg"] = f"Kiwi MCP init HTTP {st_k}"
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
                cabin=cabin, adults=adults, currency=curr,
            )
            return direction, orig, dest, prov, {
                "provider": "Google_Flights",
                "status": "BLOCKED_BY_CAPTCHA",
                "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [],
                "manual_url": man_url,
                "error": google_trip_err["msg"] or "Circuit-broken after earlier pair challenge",
            }, allowed_orig_filter, allowed_dest_filter
        if prov == "kiwi" and kiwi_tripped.is_set():
            k_o = _norm_kiwi_loc(orig)
            k_d = _norm_kiwi_loc(dest)
            k_url = f"https://www.kiwi.com/en/search/results/{urllib.parse.quote(k_o)}/{urllib.parse.quote(k_d)}/{dep_d}"
            if ret_d:
                k_url += f"/{ret_d}"
            return direction, orig, dest, prov, {
                "provider": "Kiwi",
                "status": "BLOCKED_BY_CAPTCHA",
                "method": "SHARED_CIRCUIT_BREAKER",
                "itineraries": [],
                "manual_url": k_url,
                "error": kiwi_trip_state["msg"] or "Circuit-broken after consecutive Kiwi HTTP 403/429 responses",
            }, allowed_orig_filter, allowed_dest_filter
        with sems[prov]:
            if prov == "google":
                if google_tripped.is_set():
                    man_url = build_google_flights_url(
                        [{"origin": orig, "destination": dest, "date": dep_d}]
                        + ([{"origin": dest, "destination": orig, "date": ret_d}] if ret_d else []),
                        cabin=cabin, adults=adults, currency=curr,
                    )
                    return direction, orig, dest, prov, {
                        "provider": "Google_Flights",
                        "status": "BLOCKED_BY_CAPTCHA",
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": man_url,
                        "error": google_trip_err["msg"] or "Circuit-broken after earlier pair challenge",
                    }, allowed_orig_filter, allowed_dest_filter
                res = search_google_flights(
                    orig, dest, dep_d, return_date=ret_d, cabin=cabin, adults=adults, currency=curr,
                    max_stops=max_stops, airlines=airlines, timeout=timeout, max_results=max_results_per_pair,
                )
                if res.get("status") in ("BLOCKED_BY_CAPTCHA", "UPSTREAM_CHALLENGE"):
                    with google_trip_lock:
                        google_trip_err["msg"] = str(res.get("error") or f"Google {res.get('status')}")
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
                        "status": "BLOCKED_BY_CAPTCHA",
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": k_url,
                        "error": kiwi_trip_state["msg"] or "Circuit-broken after consecutive Kiwi HTTP 403/429 responses",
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
                        "status": "BLOCKED_BY_CAPTCHA",
                        "method": "SHARED_CIRCUIT_BREAKER",
                        "itineraries": [],
                        "manual_url": k_url,
                        "error": kiwi_trip_state["msg"] or "Circuit-broken after consecutive Kiwi HTTP 403/429 responses",
                    }, allowed_orig_filter, allowed_dest_filter
                t_kw = time.perf_counter()
                res = search_kiwi_direct(
                    orig, dest, dep_d, return_date=ret_d, cabin=cabin, adults=adults, currency=curr,
                    departure_flex_days=dep_fl, return_flex_days=ret_fl if ret_d else 0,
                    max_stops=max_stops, airlines=airlines, checked_bags=checked_bags,
                    timeout=timeout, max_results=max_results_per_pair,
                    session_id=shared_kiwi_sid or None,
                    skip_init=(kiwi_session_mode == "stateless"),
                )
                dt_kw = time.perf_counter() - t_kw
                with kiwi_pace_lock:
                    kiwi_pace_state["samples"] += 1
                    kiwi_pace_state["total_dur"] += dt_kw
                with kiwi_trip_lock:
                    if str(res.get("status") or "").upper() in ("BLOCKED_BY_CAPTCHA", "UPSTREAM_CHALLENGE"):
                        kiwi_trip_state["consec_blocked"] += 1
                        kiwi_trip_state["msg"] = str(res.get("error") or "Kiwi HTTP 403/429")
                        if kiwi_trip_state["consec_blocked"] >= 3:
                            kiwi_tripped.set()
                    else:
                        kiwi_trip_state["consec_blocked"] = 0
                return direction, orig, dest, prov, res, allowed_orig_filter, allowed_dest_filter
            if prov in ("ryanair", "wizzair"):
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
                    )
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
                )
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
    _WILDCARD_REGIONS = {"EUROPE", "EU_ALL", "SE_ASIA", "US_WEST", "US_EAST", "AU_NZ", "MEDITERRANEAN", "NORDIC", "GULF"}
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
        for sd, sfl in dep_slices:
            _enqueue_job(
                phase1_jobs,
                "RADAR_MAIN",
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

        # Opt-in destination nearby intercontinental gateways on reverse regional sweeps
        # Per-day full-window feeder coverage: [dep_win.start .. min(dep_win.end + 1d, arrive_before_local_date)]!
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
                    _enqueue_job(phase1_jobs, "GATEWAY_DEST", gw_orig_lbl, gw, sd, None, "kiwi", sfl, 0, None, {gw})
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
        nonlocal price_insights, dep_cutoff_pruned_count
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
                except Exception:
                    prov_tallies.setdefault("error", {"priced": 0, "no_fare": 0, "blocked": 0, "failed": 0})["failed"] += 1
                    _maybe_emit_batch_progress()
                    continue
                plbl = str(res.get("provider") or prov)
                st = str(res.get("status") or "FAILED").upper()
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
                its = res.get("itineraries") or []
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
                    # Respect origin/destination membership filters on metro-merged & region-radar calls
                    if allowed_o is not None and dep_ap not in allowed_o:
                        continue
                    if allowed_d is not None and arr_ap_last not in allowed_d:
                        continue
                    if direction == "RADAR_ROUNDTRIP" and radar_allowed_dest is not None and arr_ap_first not in radar_allowed_dest:
                        continue
                    # Strict multi-day window pruning (eliminates spillover days on even-day/asymmetric ranges)
                    if not _in_allowed_date_window(direction, it_legs):
                        continue

                    if direction in ("GATEWAY_DEST", "GATEWAY_FEEDER", "GATEWAY_ORIGIN", "GATEWAY_ORIGIN_FEEDER"):
                        gw_cutoff_missed = False
                        gw_cutoff_reason = ""
                        if dep_cutoff_utc is not None and direction in ("GATEWAY_ORIGIN", "GATEWAY_ORIGIN_FEEDER"):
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
                    if direction in ("OUTBOUND", "RADAR_OUTBOUND", "ROUND_TRIP", "RADAR_ROUNDTRIP"):
                        hub_cand = arr_ap_first
                        q_tok = dest
                    elif direction in ("INBOUND", "RADAR_INBOUND", "RADAR_MAIN"):
                        hub_cand = dep_ap
                        q_tok = orig
                    else:
                        hub_cand = dep_ap if is_reverse_region else arr_ap_first
                        q_tok = orig if is_reverse_region else dest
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

    # Phase 2: Dynamic Top-K Round-Trip Hub Pairing (ranks ALL discovered hubs + radar dark horses by Phase 1 lowest fare!)
    phase2_jobs: list[JobTuple] = []
    dynamic_rt_hubs: list[str] = []
    phase2_elapsed = 0.0
    if use_open_jaw and include_roundtrip and return_date and ret_slices:
        best_out_by_hub: dict[str, float] = {}
        best_out_day_by_hub: dict[str, str] = {}
        for ow in outbound_oneways:
            segs = ow.get("segments") or []
            if segs:
                h = str(segs[-1].get("arr_iata") or "").strip().upper()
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
                h = str(segs[0].get("dep_iata") or "").strip().upper()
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
                h = str(s0[-1].get("arr_iata") or "").strip().upper()
                sc = _approx_cny_total(rt_it.get("tickets") or [])
                if h and (h not in best_rt_by_hub or sc < best_rt_by_hub[h]):
                    best_rt_by_hub[h] = sc

        candidate_hubs: list[str] = []
        for h in list(dest_list) + list(radar_dark_horse_hubs):
            if h and h not in orig_set and h not in candidate_hubs:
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
            orig_rank = dest_list.index(h) if h in dest_list else (len(dest_list) + 1)
            return (est, orig_rank)

        ranked_hubs = sorted(candidate_hubs, key=_hub_rt_score)
        rt_cap = _parse_max_rt_hubs(max_roundtrip_hubs, len(ranked_hubs))
        dynamic_rt_hubs = ranked_hubs[:rt_cap]
        for d in dynamic_rt_hubs:
            for p in prov_list:
                # Merge same-metro RT origins (e.g. "Shanghai" <-> hub) on >=15-hub Kiwi sweeps to halve RT calls without losing SHA
                rt_targets = inbound_kiwi_targets[:2] if (p == "kiwi" and use_inbound_merge) else [(o, {o}) for o in orig_list[:2]]
                for o_rt, allowed_o_rt in rt_targets:
                    if o_rt == d or (len(allowed_o_rt) == 1 and d in allowed_o_rt):
                        continue
                    # Avoid quadratic D_dep x D_ret blowup in Phase 2 when per-day Cartesian > 2:
                    # query hub's empirically cheapest Phase-1 exact day pair (flex=0) + 1 compact merged-window RT fallback!
                    if len(dep_slices) * len(ret_slices) > 2 and ret_win_merged:
                        rt_date_pairs: list[tuple[str, int, str, int]] = []
                        win_d = best_out_day_by_hub.get(d)
                        win_r = best_in_day_by_hub.get(d)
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
                        _enqueue_job(
                            phase2_jobs,
                            "ROUND_TRIP",
                            o_rt,
                            d,
                            sd,
                            rd,
                            p,
                            sfl,
                            rfl,
                            allowed_o_rt if o_rt not in orig_set else None,
                            allowed_o_rt if o_rt not in orig_set else None,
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
            with ry_sem:
                r_ry = search_ryanair_direct(
                    a_from, a_to, d_f, to_date=d_t, adults=adults, currency="EUR",
                    timeout=min(timeout, 10.0), max_results=3,
                )
            if isinstance(r_ry.get("upstream_drift_signal"), dict):
                with multi_drift_lock:
                    multi_drift_signals.append(r_ry["upstream_drift_signal"])
            for idx_r, it_r in enumerate(r_ry.get("itineraries") or []):
                segs_r = (it_r.get("legs") or [{}])[0].get("segments") or []
                tks_r = it_r.get("tickets") or []
                if segs_r and tks_r:
                    found.append({"id": f"ry-{a_from.lower()}-{a_to.lower()}-{idx_r+1}", "coverage_unit": f"Ryanair|DIY3_{kind}|{a_from}|{a_to}|{d_f}", "segments": segs_r, "tickets": tks_r, "provider": "Ryanair"})
            if not found and ("BUD" in (a_from, a_to) or "LTN" in (a_from, a_to) or "WAW" in (a_from, a_to) or "VIE" in (a_from, a_to) or "FCO" in (a_from, a_to)):
                with wz_sem:
                    r_wz = search_wizzair_direct(
                        a_from, a_to, d_f, to_date=d_t, adults=adults,
                        timeout=min(timeout, 10.0), max_results=3,
                    )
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
            if p in ("google", "ryanair", "wizzair") and not (p == "google" and google_tripped.is_set())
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
                )
                flex_calendar_pts = cal_r.get("calendar") or []
            except Exception:
                flex_calendar_pts = []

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
        is_reverse_region=bool(is_reverse_region and not return_date),
        base_origins=base_orig_list,
        base_destinations=base_dest_list,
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
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool, int | None]:
        """Pick the cheapest chronologically feasible (long_haul, feeder) pair enforcing self-transfer MCT (>=180m),
        also competing against deterministic HSR rail feeders when defined for nearby domestic hubs (HGH/NKG/PEK/PKX).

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
            for lh in lh_s:
                hsr_ok = True
                if direction == "ORIGIN" and depart_after_utc is not None:
                    dep_u_h = lh.get("_dep_utc")
                    if dep_u_h is None or (dep_u_h - timedelta(minutes=rail_m + buf_m)) < depart_after_utc:
                        hsr_ok = False
                if direction == "DEST" and cutoff_utc is not None:
                    arr_u = lh.get("_arr_utc")
                    if arr_u is None or (arr_u + timedelta(minutes=rail_m + buf_m)) >= cutoff_utc:
                        hsr_ok = False
                if not hsr_ok:
                    continue
                tot_h = float(lh["approx_cny"]) + hsr_cny
                cand_h = (tot_h, float(buf_m))
                if best_pair is None or cand_h < (best_pair[0], best_pair[1]):
                    best_pair = (tot_h, float(buf_m), lh, hsr_fd_template)
                break  # lh_s is sorted ascending by price; first feasible HSR match is cheapest HSR pair

        if best_pair is not None:
            return (
                _strip_gw_priv(best_pair[2]),
                _strip_gw_priv(best_pair[3]),
                True,
                int(round(best_pair[1])),
            )
        if lh_s and fd_s and hsr_fd_template is not None:
            best_infeas_fd = (
                dict(hsr_fd_template)
                if float(hsr_fd_template["approx_cny"]) < float(fd_s[0]["approx_cny"])
                else _strip_gw_priv(fd_s[0])
            )
            return _strip_gw_priv(lh_s[0]), best_infeas_fd, False, None
        if lh_s and fd_s:
            return _strip_gw_priv(lh_s[0]), _strip_gw_priv(fd_s[0]), False, None
        if lh_s and hsr_fd_template is not None:
            return _strip_gw_priv(lh_s[0]), dict(hsr_fd_template), False, None
        return (
            _strip_gw_priv(lh_s[0]) if lh_s else None,
            _strip_gw_priv(fd_s[0]) if fd_s else None,
            False,
            None,
        )

    nearby_gateway_summary: list[dict[str, Any]] = []
    if origin_gateways_added and (gateway_origin_cands or gateway_origin_feeder_cands):
        for gw in origin_gateways_added:
            go, gof, conn_ok, lay_m = _select_best_gateway_pair(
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
                elif comb is not None:
                    gw_rec["feasibility_note"] = "⚠参考独立最低·需核对衔接时间"
                nearby_gateway_summary.append(gw_rec)
    if dest_gateways_added and (gateway_dest_cands or gateway_feeder_cands):
        for gw in dest_gateways_added:
            gd, gf, conn_ok, lay_m = _select_best_gateway_pair(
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
                elif comb is not None:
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
                    if _au_dt is not None and _au_dt > _co_utc:
                        _over_cnt += 1
                    else:
                        _pass_cnt += 1
                cutoff_audit.update({
                    "arrive_before_local": arrive_before_local,
                    "arrive_before_tz": _co_tz,
                    "arrive_before_utc": _co_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "within_cutoff_count": _pass_cnt,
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
            "origin_gateways_expanded": bool(expand_origin_gateways_opt),
            "origin_gateways_added": origin_gateways_added,
            "destinations": dest_list,
            "dest_gateways_expanded": bool(expand_dest_gateways_opt),
            "dest_gateways_added": dest_gateways_added,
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
            "kiwi_circuit_broken": kiwi_tripped.is_set(),
            "pruned_out_of_network_jobs": pruned_out_of_network_jobs,
            "shared_kiwi_session": bool(shared_kiwi_sid),
            "kiwi_session_mode": kiwi_session_mode if "kiwi" in prov_list else None,
        },
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "provider_summary": prov_tallies,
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
        "raw_search_records_count": len(raw_search_records),
        "raw_search_records": raw_search_records,
        "calendar_points": flex_calendar_pts,
        "coverage": coverage,
        "browser_verification_plan": browser_plan,
        "verification_note": (
            "Multi-airport fast sweep uses Kiwi/Ryanair/WizzAir (DISCOVERED only; Ryanair/WizzAir automatically pruned on intercontinental pairs). "
            "Google Flights & Trip.com MUST be checked slow-paced via browser subagent (built-in isolated webview_browser probe with BROWSER_HOST_FACTS, "
            "or external Chrome DevTools list_pages + Allow handshake) using browser_verification_plan (decoupling Trip.com L1/L2 sweeps from L3 checkout) "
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

    # 2. Wizz Air API version rotation check
    try:
        cur_wizz = _wizz_version()
        st_w, _, _ = _http_request(
            f"{WIZZAIR_HOST}/{cur_wizz}/Api/asset/culture",
            method="GET",
            headers={"Accept": "application/json"},
            timeout=min(timeout, 6.0),
        )
        healed = None
        if st_w not in (200, 405):
            healed = _heal_wizz_version(cur_wizz, timeout=min(timeout, 6.0))
        checks["wizzair"] = {
            "status": "OK" if (st_w in (200, 405) or healed) else f"HTTP_{st_w}",
            "default_version": WIZZAIR_DEFAULT_VERSION,
            "live_version": healed or cur_wizz,
        }
        if healed and healed != WIZZAIR_DEFAULT_VERSION:
            drifts.append(
                {
                    "severity": "MEDIUM",
                    "component": "Wizz Air",
                    "summary_zh": f"Wizz Air 接口版本已升级：{WIZZAIR_DEFAULT_VERSION} → {healed}",
                    "summary_en": f"Wizz Air API version rotated: {WIZZAIR_DEFAULT_VERSION} -> {healed}",
                }
            )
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
                        "http_status": int(exc_code) if exc_code in (403, 429) else 403,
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
