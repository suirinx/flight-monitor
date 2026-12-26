"""Zero-dependency local MCP (Model Context Protocol) stdio server for Flight Monitor.

Works out of the box with Antigravity or any standard MCP-compatible AI agent/host.
- Pure Python stdlib JSON-RPC 2.0 over stdio (supports both newline-delimited MCP stdio and Content-Length framing).
- Lazy-imports flight engines only on tool call (<50ms startup, minimal RAM, zero extra dependencies).
- Strictly read-only: NEVER books tickets, enters passport/payment info, pays, or bypasses CAPTCHAs.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SERVER_INFO = {"name": "flight-monitor", "version": "1.1.0"}
PROTOCOL_VERSION = "2025-06-18"
MAX_RPC_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MiB safety cap on JSON-RPC Content-Length
DEFAULT_MCP_MAX_ROWS = 100
DEFAULT_MCP_MAX_CHARS = 120000
_FORBIDDEN_EXPORT_SEGMENTS = frozenset({".git", ".agents"})


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or bool(hasattr(path, "is_junction") and path.is_junction())


def _allowed_export_roots() -> list[Path]:
    """Return allowed output directories for MCP exports (exports/, MONITORS_DIR/FLIGHT_MONITOR_DATA_DIR, or opt-in env allowlist)."""
    roots: list[Path] = []
    try:
        import flight_cli

        proj_root = Path(flight_cli.PROJECT_ROOT).resolve()
        roots.append((proj_root / "exports").resolve())
        if hasattr(flight_cli, "MONITORS_DIR"):
            roots.append(Path(flight_cli.MONITORS_DIR).resolve())
    except Exception:
        roots.append((SCRIPTS_DIR.parents[3] / "exports").resolve())

    env_data = os.environ.get("FLIGHT_MONITOR_DATA_DIR", "").strip()
    if env_data:
        roots.append(Path(env_data).resolve())

    extra_env = os.environ.get("FLIGHT_MONITOR_ALLOWED_EXPORT_DIRS", "").strip()
    if extra_env:
        for tok in extra_env.split(os.pathsep):
            t = tok.strip()
            if t:
                roots.append(Path(t).resolve())

    dedup: list[Path] = []
    seen: set[Path] = set()
    for r in roots:
        if r not in seen:
            seen.add(r)
            dedup.append(r)
    return dedup


def _validate_export_path(
    raw_path: Any,
    *,
    is_dir: bool,
    expected_suffix: str | None = None,
) -> Path:
    """Validate MCP export target path against allowlist, traversal, symlinks/junctions, and protected dirs."""
    raw_s = str(raw_path or "").strip()
    if not raw_s or "\x00" in raw_s:
        raise ValueError("Invalid export path: empty or contains NUL byte")
    p_raw = Path(raw_s)
    if ".." in p_raw.parts:
        raise ValueError(f"Export path must not contain '..' traversal segments: {raw_s!r}")

    allowed_roots = _allowed_export_roots()

    def _within_allowed(cand: Path) -> bool:
        return any(cand == root or cand.is_relative_to(root) for root in allowed_roots)

    if _is_link_or_junction(p_raw):
        raise ValueError(f"Export path must not be a symlink/junction: {raw_s!r}")
    for node in p_raw.parents:
        try:
            if _is_link_or_junction(node):
                if not _within_allowed(node.resolve()):
                    raise ValueError(f"Export path traverses symlink/junction outside allowed roots: {raw_s!r}")
        except OSError:
            continue

    resolved = p_raw.resolve()
    if any(part.lower() in _FORBIDDEN_EXPORT_SEGMENTS for part in resolved.parts):
        raise ValueError(f"Export path targets protected repository directory: {raw_s!r}")
    if not _within_allowed(resolved):
        raise ValueError(
            f"Export path outside allowed directories: {raw_s!r} "
            "(allowed: exports/, FLIGHT_MONITOR_DATA_DIR, or FLIGHT_MONITOR_ALLOWED_EXPORT_DIRS)"
        )
    if expected_suffix and resolved.suffix.lower() != expected_suffix.lower():
        raise ValueError(f"Export path must end with {expected_suffix!r}: {raw_s!r}")
    if not is_dir and resolved.exists() and resolved.is_dir():
        raise ValueError(f"Expected file path but got directory: {raw_s!r}")
    return resolved


def _mcp_cache_dir() -> Path:
    roots = _allowed_export_roots()
    env_data = os.environ.get("FLIGHT_MONITOR_DATA_DIR", "").strip()
    base = Path(env_data).resolve() if env_data else roots[0]
    cache_dir = base / "_mcp_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _smooth_row_steps(start_rows: int, floor_rows: int = 0) -> list[int]:
    """Generate strictly decreasing proportional row caps (~0.8x per step) down to floor_rows."""
    steps: list[int] = []
    cur = max(0, int(start_rows))
    floor = max(0, min(cur, int(floor_rows)))
    while cur > floor:
        nxt = int(cur * 0.8)
        if nxt >= cur:
            nxt = cur - 1
        if nxt < floor:
            nxt = floor
        steps.append(nxt)
        cur = nxt
    return steps


def _cap_mcp_result(tool_name: str, result: Any) -> Any:
    """Enforce MCP response row & character token budgets (dicts AND bare lists); spill full payload to _mcp_cache when trimmed."""
    if not isinstance(result, (dict, list)):
        return result
    try:
        max_rows = max(1, int(os.environ.get("FLIGHT_MONITOR_MCP_MAX_ROWS", str(DEFAULT_MCP_MAX_ROWS))))
    except ValueError:
        max_rows = DEFAULT_MCP_MAX_ROWS
    try:
        max_chars = max(512, int(os.environ.get("FLIGHT_MONITOR_MCP_MAX_CHARS", str(DEFAULT_MCP_MAX_CHARS))))
    except ValueError:
        max_chars = DEFAULT_MCP_MAX_CHARS

    raw_text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if isinstance(result, list):
        if len(raw_text) <= max_chars and len(result) <= max_rows:
            return result
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_tool = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(tool_name)) or "tool"
        cache_path = _mcp_cache_dir() / f"{safe_tool}_{ts_tag}_{os.getpid()}_{uuid.uuid4().hex[:8]}.json"
        cache_path.write_text(raw_text, encoding="utf-8")
        cap_items = result[:max_rows]
        wrapped: dict[str, Any] = {
            "items": cap_items,
            "total_count": len(result),
            "truncated": True,
            "full_result_path": str(cache_path),
            "truncation_note": (
                f"MCP list response capped to <= {max_rows} rows / <= {max_chars} chars; full untruncated JSON saved at full_result_path."
            ),
        }
        if len(json.dumps(wrapped, ensure_ascii=False, separators=(",", ":"))) > max_chars:
            for row_cap in _smooth_row_steps(len(cap_items), 0):
                wrapped["items"] = cap_items[:row_cap]
                if len(json.dumps(wrapped, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
                    break
        return wrapped
    list_keys = (
        "itineraries",
        "raw_search_records",
        "outbound_oneways",
        "inbound_oneways",
        "calendar",
        "points",
        "coverage",
    )
    has_oversized_list = any(isinstance(result.get(k), list) and len(result[k]) > max_rows for k in list_keys)
    if len(raw_text) <= max_chars and not has_oversized_list:
        return result

    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_tool = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(tool_name)) or "tool"
    cache_path = _mcp_cache_dir() / f"{safe_tool}_{ts_tag}_{os.getpid()}_{uuid.uuid4().hex[:8]}.json"
    cache_path.write_text(raw_text, encoding="utf-8")

    trimmed: dict[str, Any] = dict(result)
    summary_counts: dict[str, int] = {}
    for k in list_keys:
        val = trimmed.get(k)
        if isinstance(val, list):
            summary_counts[f"{k}_total"] = len(val)
            cap_k = min(5, max_rows) if k == "raw_search_records" else max_rows
            if len(val) > cap_k:
                trimmed[k] = val[:cap_k]

    trimmed["truncated"] = True
    trimmed["full_result_path"] = str(cache_path)
    trimmed["summary_counts"] = summary_counts
    trimmed["truncation_note"] = (
        f"MCP response capped to <= {max_rows} rows / <= {max_chars} chars; full untruncated JSON saved at full_result_path."
    )

    def _encoded_len(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

    if _encoded_len(trimmed) <= max_chars:
        return trimmed

    for drop_k in ("raw_search_records", "outbound_oneways", "inbound_oneways", "coverage"):
        if drop_k in trimmed:
            trimmed.pop(drop_k, None)
            if _encoded_len(trimmed) <= max_chars:
                return trimmed

    primary_keys = ("itineraries", "calendar", "points")
    max_primary_len = max((len(trimmed[k]) for k in primary_keys if isinstance(trimmed.get(k), list)), default=0)
    # Keep a protected floor of primary rows before compacting verbose browser_verification_plan
    protected_floor = min(10, max_primary_len) if isinstance(trimmed.get("browser_verification_plan"), dict) else 0
    for row_cap in _smooth_row_steps(max_primary_len, protected_floor):
        for k in primary_keys:
            if isinstance(trimmed.get(k), list) and len(trimmed[k]) > row_cap:
                trimmed[k] = trimmed[k][:row_cap]
        if _encoded_len(trimmed) <= max_chars:
            return trimmed

    if isinstance(trimmed.get("browser_verification_plan"), dict):
        bvp = trimmed["browser_verification_plan"]
        trimmed["browser_verification_plan"] = {
            "summary": "Omitted verbose verification plan due to MCP response cap; read full_result_path.",
            "cross_verify_targets_count": len(bvp.get("cross_verify_targets") or []),
            "google_flights_batches_count": len(bvp.get("google_flights_batches") or []),
        }
        if _encoded_len(trimmed) <= max_chars:
            return trimmed

    if protected_floor > 0:
        for row_cap in _smooth_row_steps(protected_floor, 0):
            for k in primary_keys:
                if isinstance(trimmed.get(k), list) and len(trimmed[k]) > row_cap:
                    trimmed[k] = trimmed[k][:row_cap]
            if _encoded_len(trimmed) <= max_chars:
                return trimmed

    for str_k in sorted((k for k, v in trimmed.items() if isinstance(v, str) and k not in ("full_result_path", "truncation_note")), key=lambda k: len(trimmed[k]), reverse=True):
        overflow = _encoded_len(trimmed) - max_chars
        if overflow <= 0:
            break
        keep_n = max(64, len(trimmed[str_k]) - overflow - 32)
        if keep_n < len(trimmed[str_k]):
            trimmed[str_k] = trimmed[str_k][:keep_n] + "... [truncated; see full_result_path]"

    if _encoded_len(trimmed) > max_chars:
        return {
            "truncated": True,
            "full_result_path": str(cache_path),
            "summary_counts": summary_counts,
            "truncation_note": f"Full output ({len(raw_text)} chars) saved at full_result_path.",
        }
    return trimmed

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "search_cheap_flights",
        "description": (
            "Zero-API-key concurrent direct search across Kiwi, Ryanair, and Wizz Air (default: fast), emitting a "
            "browser_verification_plan with exact Google Flights tfs= URLs, optional Explore expansion-radar URL, and Trip.com URLs "
            "for slow-paced browser subagent cross-verification and L3 checkout confirmation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Origin IATA(s) or preset (e.g. PVG, PVG,SHA, SHANGHAI)"},
                "destination": {"type": "string", "description": "Destination IATA(s) or preset (e.g. MAD, EUROPE, SCHENGEN)"},
                "depart_date": {"type": "string", "description": "Departure date YYYY-MM-DD (or window start when depart_date_end is set)"},
                "depart_date_end": {"type": "string", "description": "Optional exact departure window end YYYY-MM-DD (strictly prunes spillover days)"},
                "return_date": {"type": "string", "description": "Optional return date YYYY-MM-DD (or window start when return_date_end is set)"},
                "return_date_end": {"type": "string", "description": "Optional exact return window end YYYY-MM-DD (strictly prunes spillover days)"},
                "per_day": {"type": "boolean", "default": True, "description": "Query every date in a multi-day window individually so each day gets its own 15-flight quota (default: true; set false for merged-slice mode)"},
                "open_jaw": {"type": "boolean", "default": False, "description": "Sweep outbound & inbound one-ways concurrently and auto-compose open-jaw pairs"},
                "include_roundtrip": {"type": "boolean", "default": True, "description": "When open_jaw+return_date are set, also blend combined round-trip through-tickets across dynamic Top-K hubs"},
                "max_roundtrip_hubs": {"type": ["integer", "string"], "default": 16, "description": "Dynamic Top-K hubs for blended round-trip checks (integer or 'all')"},
                "merge_city_inbound": {"type": "boolean", "default": True, "description": "Merge same-city metro targets on inbound wide sweeps (>=15 hubs)"},
                "merge_city_outbound": {"type": "boolean", "default": False, "description": "Default false (direct per-airport concurrent sweep on saturated wide regions like EUROPE to avoid Phase 1A+1B double-querying); set true to collapse same-metro outbound origins in Phase 1A + Phase 1B zero-omission top-up"},
                "outbound_topup_hubs": {"type": "integer", "default": 8, "minimum": 0, "description": "Top-K cheapest hubs (plus all saturated/empty hubs) for Phase 1B per-airport top-up when merge_city_outbound is true"},
                "region_radar": {"type": "boolean", "default": True, "description": "Enable 3-call Kiwi Region Wide-Radar Seed on regional sweeps"},
                "smart_diy3": {"type": "boolean", "default": False, "description": "Also sweep European regional LCCs (Ryanair/Wizz Air) and auto-stitch 3-ticket gateway+hop DIY itineraries"},
                "expand_origin_gateways": {"type": "boolean", "default": False, "description": "Opt-in (default false): also expand origin pool with nearby intercontinental/1h-HSR hubs (e.g. HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG for PVG/SHA)"},
                "expand_dest_gateways": {"type": "boolean", "default": False, "description": "Opt-in (default false): also expand destination nearby intercontinental hubs + feeders (symmetric for reverse regional sweeps like EUROPE->SHANGHAI)"},
                "expand_gateways": {"type": "boolean", "default": False, "description": "Opt-in bidirectional alias: automatically expands nearby intercontinental hubs on whichever side is the single-city metro end"},
                "search_mode": {"type": "string", "enum": ["hybrid", "browser_only", "dual_compare"], "default": "hybrid", "description": "hybrid (Rule B default), browser_only (Rule A zero-API Explore+8-10 hub plan), or dual_compare (Rule A+B cross-check)"},
                "checked_bags": {"type": "integer", "default": 0, "minimum": 0, "maximum": 2, "description": "Checked hold bags per adult (0 = extreme backpacker bare fare; 0-2)"},
                "depart_after_local": {"type": "string", "description": "Optional earliest outbound departure cutoff YYYY-MM-DDTHH:MM:SS"},
                "depart_after_tz": {"type": "string", "default": "Asia/Shanghai"},
                "arrive_before_local": {"type": "string", "description": "Optional return arrival deadline YYYY-MM-DDTHH:MM:SS"},
                "arrive_before_tz": {"type": "string", "default": "Asia/Shanghai"},
                "providers": {"type": "string", "description": "Comma-separated: fast (kiwi,ryanair,wizzair — default; Google routed to browser), google, kiwi, ryanair, wizzair, or all"},
                "cabin": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"], "default": "ECONOMY"},
                "adults": {"type": "integer", "default": 1, "minimum": 1},
                "currency": {"type": "string", "default": "CNY"},
                "gf_currency": {"type": "string", "default": "auto", "description": "Google Flights URL currency override ('auto'/'none' omits &curr= by default to avoid Oops on non-CN IPs; or explicit ISO code like CNY/USD)"},
                "max_stops": {"type": "integer", "minimum": 0},
                "airlines": {"type": "array", "items": {"type": "string"}},
                "flex_days": {"type": "integer", "default": 0, "minimum": 0, "maximum": 3},
                "max_concurrency": {"type": "integer", "default": 6, "minimum": 1, "maximum": 12},
                "check_flex": {"type": "boolean", "default": False},
                "timeout": {"type": "number", "default": 20.0},
            },
            "required": ["origin", "destination", "depart_date"],
        },
    },
    {
        "name": "check_price_calendar",
        "description": (
            "Zero-API-key flexible multi-day price calendar scan across Google CalendarGraph, Ryanair, and Wizz Air "
            "to spot the cheapest departure dates across a date range."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Origin IATA (e.g. STN, BUD, PVG)"},
                "destination": {"type": "string", "description": "Destination IATA (e.g. BCN, LTN, MAD)"},
                "start_date": {"type": "string", "description": "Window start YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "Window end YYYY-MM-DD"},
                "trip_days": {"type": "integer", "description": "Optional round-trip stay length in days"},
                "providers": {"type": "string", "default": "all"},
                "currency": {"type": "string", "default": "CNY"},
                "max_stops": {"type": "integer", "minimum": 0},
            },
            "required": ["origin", "destination", "start_date", "end_date"],
        },
    },
    {
        "name": "rank_and_export_excel",
        "description": (
            "Run deterministic multi-passport 199-country visa checks, open-jaw pairing, Main TOP10 + Zero Transit-Visa TOP5 "
            "+ Checked-Baggage TOP5 ranking, and optional verified bilingual (en/zh) Excel export from candidate itineraries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "config": {"type": "object", "description": "Trip config dict (legs, user_visas {passport, held, unsupported}, visa_policy, currency)"},
                "itineraries": {"type": "array", "items": {"type": "object"}, "description": "Candidate itinerary objects"},
                "outbound_oneways": {"type": "array", "items": {"type": "object"}, "description": "Optional outbound one-ways for open-jaw pairing"},
                "inbound_oneways": {"type": "array", "items": {"type": "object"}, "description": "Optional inbound one-ways for open-jaw pairing"},
                "raw_search_records": {"type": "array", "items": {"type": "object"}, "description": "Optional untruncated raw search records to persist into the Excel Full Search Archive sheet"},
                "fx_rates": {"type": "object", "description": "Optional offline FX dict keyed by currency (live official FX fetched automatically when omitted)"},
                "price_insights": {"type": "object", "description": "Optional Google Price Insights dict (level, lowest_price, typical_low, typical_high)"},
                "calendar_points": {"type": "array", "items": {"type": "object"}, "description": "Optional +/-3d calendar points for flex-date savings tips"},
                "search_mode": {"type": "string", "enum": ["hybrid", "browser_only", "dual_compare"], "default": "hybrid", "description": "Active search mode label for Brief/Excel/HTML"},
                "mode_comparison": {"type": "object", "description": "Optional Mode A vs Mode B cross-check summary dict for dual_compare output"},
                "lang": {"type": "string", "enum": ["zh", "en"], "default": "en"},
                "display_currency": {"type": "string", "default": "CNY", "description": "Display currency for Excel/HTML/Brief (e.g. CNY, USD, EUR, GBP, JPY); SQLite stays canonical CNY"},
                "export_excel_dir": {"type": "string", "description": "Optional directory path to write verified .xlsx"},
                "export_html_dir": {"type": "string", "description": "Optional directory path to write single-file interactive .html dashboard"},
                "browser_verification_plan": {"type": "object", "description": "Optional browser_verification_plan dict to embed clickable Google Flights + Trip.com verification links in the HTML dashboard"},
                "export_ics_dir": {"type": "string", "description": "Optional directory path to write an RFC 5545 .ics calendar file for the #1 ranked itinerary"},
            },
            "required": ["config"],
        },
    },
    {
        "name": "manage_flight_monitor",
        "description": (
            "Inspect local SQLite flight monitors or upstream API drift: list/check status, evaluate schedule gate, "
            "compute SQLite historical booking-timing advice (buy_advice), export sanitized booked flights, "
            "export RFC 5545 .ics calendar reminders (export_ics), or run read-only upstream drift detection (watch_upstream)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "gate", "buy_advice", "export_for_travel", "export_ics", "watch_upstream"]},
                "task_key": {"type": "string", "description": "Monitor task_key (optional for status; not used for watch_upstream)"},
                "itinerary_id": {"type": "string", "description": "Itinerary ID (required for export_for_travel; optional for export_ics)"},
                "out_path": {"type": "string", "description": "Optional output .ics file path when action == export_ics"},
                "check_github": {"type": "boolean", "default": False, "description": "For watch_upstream: also check reference OSS flight-scraper repos for recent commits"},
                "lang": {"type": "string", "enum": ["zh", "en"], "default": "en"},
            },
            "required": ["action"],
        },
    },
]


def dispatch_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute one MCP tool call cleanly and return a JSON-serializable result dict."""
    args = arguments if isinstance(arguments, dict) else {}

    if name == "search_cheap_flights":
        from search_engine import build_browser_only_plan, expand_airport_spec, search_flights_concurrent, search_multi_airport
        from time_gate import normalize_search_mode

        s_mode = normalize_search_mode(args.get("search_mode"))
        origs = expand_airport_spec(str(args["origin"]))
        dests = expand_airport_spec(str(args["destination"]))
        exp_both = bool(args.get("expand_gateways", False))
        exp_gw = bool(args.get("expand_origin_gateways", False)) or (exp_both and len(origs) <= len(dests))
        exp_dest_gw = bool(args.get("expand_dest_gateways", False)) or (exp_both and len(dests) < len(origs))
        if s_mode == "browser_only":
            return build_browser_only_plan(
                origins=str(args["origin"]),
                destinations=str(args["destination"]),
                departure_date=str(args["depart_date"]),
                return_date=args.get("return_date"),
                departure_date_end=args.get("depart_date_end"),
                return_date_end=args.get("return_date_end"),
                departure_flex_days=int(args.get("flex_days") or 0),
                return_flex_days=int(args.get("flex_days") or 0) if args.get("return_date") else 0,
                cabin=str(args.get("cabin") or "ECONOMY"),
                adults=int(args.get("adults") or 1),
                currency=str(args.get("currency") or "CNY"),
                gf_currency=args.get("gf_currency") or "auto",
                depart_after_local=args.get("depart_after_local"),
                depart_after_tz=args.get("depart_after_tz") or "Asia/Shanghai",
                arrive_before_local=args.get("arrive_before_local"),
                arrive_before_tz=args.get("arrive_before_tz") or "Asia/Shanghai",
                open_jaw=bool(args.get("open_jaw") or args.get("smart_diy3")),
                expand_origin_gateways_opt=exp_gw,
                expand_dest_gateways_opt=exp_dest_gw,
            )

        per_day_opt = bool(args.get("per_day", True))
        use_multi = (
            len(origs) > 1
            or len(dests) > 1
            or bool(args.get("open_jaw"))
            or bool(args.get("smart_diy3"))
            or exp_gw
            or exp_dest_gw
            or s_mode == "dual_compare"
            or bool(args.get("depart_date_end"))
            or bool(args.get("return_date_end"))
            or (per_day_opt and int(args.get("flex_days") or 0) > 0)
            or bool(args.get("check_flex"))
            or bool(args.get("depart_after_local"))
            or bool(args.get("arrive_before_local"))
        )
        if use_multi:
            return search_multi_airport(
                str(args["origin"]),
                str(args["destination"]),
                str(args["depart_date"]),
                return_date=args.get("return_date"),
                departure_date_end=args.get("depart_date_end"),
                return_date_end=args.get("return_date_end"),
                per_day=per_day_opt,
                open_jaw=bool(args.get("open_jaw")),
                include_roundtrip=bool(args.get("include_roundtrip", True)),
                max_roundtrip_hubs=args.get("max_roundtrip_hubs", 16),
                merge_city_inbound=bool(args.get("merge_city_inbound", True)),
                merge_city_outbound=bool(args.get("merge_city_outbound", False)),
                outbound_topup_hubs=int(args.get("outbound_topup_hubs") if args.get("outbound_topup_hubs") is not None else 8),
                region_radar=bool(args.get("region_radar", True)),
                smart_diy3=bool(args.get("smart_diy3")),
                expand_origin_gateways_opt=exp_gw,
                expand_dest_gateways_opt=exp_dest_gw,
                search_mode=s_mode,
                depart_after_local=args.get("depart_after_local"),
                depart_after_tz=args.get("depart_after_tz") or "Asia/Shanghai",
                arrive_before_local=args.get("arrive_before_local"),
                arrive_before_tz=args.get("arrive_before_tz") or "Asia/Shanghai",
                providers=args.get("providers") or "fast",
                cabin=str(args.get("cabin") or "ECONOMY"),
                adults=int(args.get("adults") or 1),
                checked_bags=max(0, int(args.get("checked_bags") or 0)),
                currency=str(args.get("currency") or "CNY"),
                gf_currency=args.get("gf_currency", "auto"),
                max_stops=args.get("max_stops"),
                airlines=args.get("airlines"),
                departure_flex_days=int(args.get("flex_days") or 0),
                return_flex_days=int(args.get("flex_days") or 0) if args.get("return_date") else 0,
                max_concurrency=int(args.get("max_concurrency") or 6),
                check_flex=bool(args.get("check_flex")),
                timeout=float(args.get("timeout") or 20.0),
            )
        return search_flights_concurrent(
            origs[0] if origs else str(args["origin"]),
            dests[0] if dests else str(args["destination"]),
            str(args["depart_date"]),
            return_date=args.get("return_date"),
            providers=args.get("providers") or "fast",
            cabin=str(args.get("cabin") or "ECONOMY"),
            adults=int(args.get("adults") or 1),
            checked_bags=max(0, int(args.get("checked_bags") or 0)),
            currency=str(args.get("currency") or "CNY"),
            gf_currency=args.get("gf_currency", "auto"),
            max_stops=args.get("max_stops"),
            airlines=args.get("airlines"),
            departure_flex_days=int(args.get("flex_days") or 0),
            return_flex_days=int(args.get("flex_days") or 0) if args.get("return_date") else 0,
            timeout=float(args.get("timeout") or 18.0),
        )

    if name == "check_price_calendar":
        from search_engine import search_price_calendar

        return search_price_calendar(
            str(args["origin"]),
            str(args["destination"]),
            str(args["start_date"]),
            str(args["end_date"]),
            return_trip_days=args.get("trip_days"),
            providers=args.get("providers", "all"),
            currency=str(args.get("currency") or "CNY"),
            max_stops=args.get("max_stops"),
        )

    if name == "rank_and_export_excel":
        from datetime import datetime, timezone
        from decimal import Decimal
        import sqlite3
        from zoneinfo import ZoneInfo

        from fx_engine import FxRate, cny_identity_rate, fetch_live_fx
        from ledger_db import SCHEMA_SQL, compute_history_analytics, record_config_version, record_run_atomic, save_fx_snapshot
        from ranking_engine import (
            compose_open_jaw_itineraries,
            effective_basis_cny_display,
            effective_basis_cny_exact,
            evaluate_itinerary,
            rank_itineraries,
            rank_specialty_lists,
            resolve_display_currency,
        )
        from time_gate import compute_conditions_key, normalize_search_mode
        import flight_cli

        cfg = dict(args.get("config") or {})
        eff_mode = normalize_search_mode(args.get("search_mode") or cfg.get("search_mode"))
        cfg["search_mode"] = eff_mode
        lang = "en" if str(args.get("lang") or "en").lower() == "en" else "zh"
        display_currency = flight_cli._resolve_display_currency(args.get("display_currency"), cfg)
        now_utc = datetime.now(timezone.utc)
        run_utc = now_utc.isoformat(timespec="seconds")
        bj_str = now_utc.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
        task_key = str(cfg.get("task_key") or "mcp-query")
        run_id = f"{task_key}_MCP_{now_utc.strftime('%Y%m%dT%H%M%SZ')}"

        raw_its = list(args.get("itineraries") or [])
        already_composed = bool(raw_its and isinstance(args.get("query"), dict) and args["query"].get("open_jaw"))
        if args.get("outbound_oneways") and args.get("inbound_oneways") and not already_composed:
            existing_ids = {str(it.get("itinerary_id") or "").strip() for it in raw_its if it.get("itinerary_id")}
            for comp in compose_open_jaw_itineraries(list(args["outbound_oneways"]), list(args["inbound_oneways"])):
                cid = str(comp.get("itinerary_id") or "").strip()
                if cid and cid in existing_ids:
                    continue
                if cid:
                    existing_ids.add(cid)
                raw_its.append(comp)

        fx_snap: dict[str, FxRate] = {"CNY": cny_identity_rate(run_utc)}
        for k, v in (args.get("fx_rates") or {}).items():
            ccy = str(k).strip().upper()
            if isinstance(v, dict) and v.get("rate_to_cny"):
                fx_snap[ccy] = FxRate(**v)
            elif isinstance(v, (int, float, str)) and not isinstance(v, bool):
                fx_snap[ccy] = FxRate(
                    currency=ccy,
                    rate_to_cny=str(v),
                    source_name="MCP_INPUT",
                    source_url="",
                    quote_unit="1",
                    quote_direction=f"1 {ccy} = {v} CNY",
                    data_date=run_utc[:10],
                    published_at=run_utc,
                    fetched_at_utc=run_utc,
                    conversion_path=f"{ccy}->CNY",
                    raw_value=str(v),
                )
        # Auto-fetch official live FX for any non-CNY ticket/extra/archive currency missing from fx_rates
        needed_ccys = {
            str(tk.get("currency") or "").strip().upper()
            for it in raw_its
            for tk in (it.get("tickets") or [])
            if str(tk.get("currency") or "").strip().upper() not in ("", "CNY")
        } | {
            str(ex.get("currency") or "").strip().upper()
            for it in raw_its
            for ex in (it.get("required_extras") or [])
            if str(ex.get("currency") or "").strip().upper() not in ("", "CNY")
        } | {
            part.strip().upper()
            for rec in (args.get("raw_search_records") or [])
            if isinstance(rec, dict)
            for part in str(rec.get("currency") or "").split("+")
            if part.strip().upper() not in ("", "CNY")
        }
        if display_currency != "CNY":
            needed_ccys.add(display_currency)
        missing_ccys = sorted(c for c in needed_ccys if c not in fx_snap)
        if missing_ccys:
            try:
                live_fx, _ = fetch_live_fx(missing_ccys)
                for ccy, rate in live_fx.items():
                    fx_snap.setdefault(ccy, rate)
            except Exception:
                pass
        display_currency, _, _ = resolve_display_currency(display_currency, fx_snap)

        evaluated = [evaluate_itinerary(it, cfg, fx_snap, require_booking_evidence=False) for it in raw_its]
        ranked, evaluated = rank_itineraries(evaluated, cfg)
        spec = rank_specialty_lists(evaluated, cfg, top_n=5)
        ckey = compute_conditions_key(cfg)
        price_basis = str(cfg.get("price_basis") or "TICKET_TOTAL").upper()
        rank_mode = str(cfg.get("rank_mode") or "ITINERARY_TOP10").upper()
        cur_low_dec = (
            Decimal(effective_basis_cny_exact(ranked[0], price_basis) or ranked[0]["ticket_total_cny_exact"])
            if ranked
            else None
        )
        cur_low = (
            effective_basis_cny_display(ranked[0], price_basis) or ranked[0]["ticket_total_cny"]
            if ranked
            else None
        )

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA_SQL)
        try:
            record_config_version(conn, task_key=task_key, conditions_key=ckey, config=cfg, reason="MCP_QUERY", effective_utc=run_utc)
            save_fx_snapshot(conn, run_id, fx_snap)
            analytics = compute_history_analytics(
                conn, run_id=run_id, run_utc=run_utc, conditions_key=ckey, price_basis=price_basis,
                is_manual=True, current_lowest_cny=cur_low_dec, current_completed_units=set(),
                current_ranked=ranked, current_evaluated=evaluated, current_fx=fx_snap, specialty_rankings=spec,
            )
            analytics["search_mode"] = eff_mode
            if isinstance(args.get("mode_comparison"), dict):
                analytics["mode_comparison"] = args["mode_comparison"]
            if isinstance(args.get("upstream_drift_alerts"), list) and args["upstream_drift_alerts"]:
                analytics["upstream_drift_alerts"] = args["upstream_drift_alerts"]
            if isinstance(args.get("price_insights"), dict):
                analytics["price_insights"] = args["price_insights"]
            if isinstance(args.get("calendar_points"), list) and args["calendar_points"] and cur_low_dec is not None:
                from search_engine import compute_flex_date_savings
                fsav = compute_flex_date_savings(
                    target_dates=flight_cli._extract_target_dep_dates(cfg),
                    current_lowest_cny=cur_low_dec,
                    calendar_points=args["calendar_points"],
                    fx_to_cny={k: v.rate_to_cny for k, v in fx_snap.items()},
                    require_return=(len(cfg.get("legs") or []) >= 2),
                )
                if fsav:
                    analytics["flex_date_savings"] = fsav
            record_run_atomic(
                conn, run_id=run_id, task_key=task_key, is_manual=True, run_utc=run_utc, beijing_time=bj_str,
                days_remaining=None, conditions_key=ckey, price_basis=price_basis, rank_mode=rank_mode,
                ranked=ranked, evaluated=evaluated, coverage_records=[], extra_unranked_flights=[],
                analytics=analytics, notes="MCP query", specialty_rankings=spec,
                search_archive_records=list(args.get("raw_search_records") or []),
                fx_snap=fx_snap,
            )
            excel_res = None
            export_dir = (
                _validate_export_path(args["export_excel_dir"], is_dir=True)
                if args.get("export_excel_dir")
                else None
            )
            if export_dir is not None:
                from excel_exporter import export_and_verify_excel

                excel_res = export_and_verify_excel(
                    conn, task_key=task_key, route_label=str(cfg.get("route_label") or task_key),
                    exports_dir=export_dir, run_id=run_id, now_utc=now_utc, lang=lang,
                    display_currency=display_currency,
                )
            html_res = None
            html_dir = (
                _validate_export_path(args["export_html_dir"], is_dir=True)
                if args.get("export_html_dir")
                else None
            )
            if html_dir is not None:
                from html_exporter import export_interactive_html

                rs_m = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
                adv_m = flight_cli._compute_buy_advice_for_run(conn, task_key=task_key, rs=rs_m, analytics=analytics) if rs_m else None
                html_res = export_interactive_html(
                    conn, task_key=task_key, route_label=str(cfg.get("route_label") or task_key),
                    exports_dir=html_dir, run_id=run_id, now_utc=now_utc, lang=lang, advice=adv_m,
                    display_currency=display_currency,
                    browser_verification_plan=args.get("browser_verification_plan") if isinstance(args.get("browser_verification_plan"), dict) else None,
                    config=cfg,
                )
            ics_res = None
            ics_dir = (
                _validate_export_path(args["export_ics_dir"], is_dir=True)
                if args.get("export_ics_dir")
                else None
            )
            if ics_dir is not None and ranked:
                from ics_exporter import export_itinerary_ics_from_ledger, sanitize_filename_token

                safe_tk = sanitize_filename_token(task_key, "flight")
                ics_out_path = _validate_export_path(
                    ics_dir / f"{safe_tk}_top1.ics", is_dir=False, expected_suffix=".ics"
                )
                ics_res = export_itinerary_ics_from_ledger(
                    conn,
                    task_key=task_key,
                    route_label=str(cfg.get("route_label") or task_key),
                    output_path=ics_out_path,
                    run_id=run_id,
                    lang=lang,
                )
            brief = flight_cli._render_brief_from_conn(
                conn, cfg=cfg, task_key=task_key, run_id=run_id, exports_dir=export_dir,
                is_ephemeral_query=True, lang=lang, display_currency=display_currency,
            )
        finally:
            conn.close()

        return {
            "ranked_count": len(ranked),
            "specialty_counts": {k: len(v) for k, v in spec.items()},
            "lowest_cny": cur_low,
            "display_currency": display_currency,
            "excel": excel_res,
            "html": html_res,
            "ics": ics_res,
            "brief": brief,
        }

    if name == "manage_flight_monitor":
        import io
        from contextlib import redirect_stdout
        import flight_cli

        action = str(args.get("action") or "").strip().lower()
        raw_tk = args.get("task_key")
        tk = flight_cli._validate_task_key(str(raw_tk)) if raw_tk is not None and str(raw_tk).strip() != "" else None
        lang = str(args.get("lang") or "en").strip().lower()
        argv: list[str]
        if action == "status":
            argv = ["status"] + ([tk] if tk else [])
        elif action == "gate":
            if not tk:
                raise ValueError("task_key is required for action='gate'")
            argv = ["gate", tk, "--dry-run"]
        elif action == "buy_advice":
            if not tk:
                raise ValueError("task_key is required for action='buy_advice'")
            argv = ["buy-advice", tk, "--lang", "en" if lang == "en" else "zh"]
        elif action == "export_for_travel":
            it_id = str(args.get("itinerary_id") or "").strip()
            if not tk or not it_id:
                raise ValueError("task_key and itinerary_id are required for action='export_for_travel'")
            argv = ["export-for-travel", tk, f"--itinerary-id={it_id}"]
        elif action == "export_ics":
            if not tk:
                raise ValueError("task_key is required for action='export_ics'")
            argv = ["export-ics", tk, "--lang", "en" if lang == "en" else "zh"]
            it_id = str(args.get("itinerary_id") or "").strip()
            if it_id:
                argv.append(f"--itinerary-id={it_id}")
            if args.get("out_path"):
                safe_ics_out = _validate_export_path(args["out_path"], is_dir=False, expected_suffix=".ics")
                argv.append(f"--output={safe_ics_out}")
        elif action == "watch_upstream":
            argv = ["watch-upstream"]
            if args.get("check_github"):
                argv.append("--check-github")
        else:
            raise ValueError(f"Unsupported monitor action: {action!r}")

        buf = io.StringIO()
        with redirect_stdout(buf):
            flight_cli.main(argv)
        return json.loads(buf.getvalue())

    raise ValueError(f"Unknown MCP tool: {name!r}")


def handle_rpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request and return response dict (or None for notifications)."""
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # JSON-RPC 2.0 notifications omit "id" and produce no reply
    if "id" not in msg:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}
    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            result = _cap_mcp_result(tname, dispatch_tool_call(tname, targs))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}],
                    "isError": False,
                },
            }
        except SystemExit as exc:
            if exc.code in (None, 0):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"status": "ok"}, ensure_ascii=False, separators=(",", ":"))}],
                        "isError": False,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": f"Command exited with code {exc.code}"}, ensure_ascii=False, separators=(",", ":"))}],
                    "isError": True,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False, separators=(",", ":"))}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_message(stream: Any) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message (supports both Content-Length/Content-Type framed and newline-delimited stdio)."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        line_s = line.decode("utf-8", errors="replace") if isinstance(line, bytes) else str(line)
        stripped = line_s.strip()
        if not stripped:
            continue
        if stripped.startswith("{") or stripped.startswith("["):
            return json.loads(stripped), False
        # Header-framed LSP/MCP transport (Content-Length / Content-Type in any order)
        headers: dict[str, str] = {}
        cur = stripped
        while True:
            if ":" in cur:
                hk, hv = cur.split(":", 1)
                headers[hk.strip().lower()] = hv.strip()
            nxt = stream.readline()
            if not nxt:
                return None, True
            cur = (nxt.decode("utf-8", errors="replace") if isinstance(nxt, bytes) else str(nxt)).strip()
            if cur == "":
                break
        if "content-length" not in headers:
            raise ValueError("Missing Content-Length header in framed JSON-RPC message")
        length = int(headers["content-length"])
        if length < 0 or length > MAX_RPC_CONTENT_LENGTH:
            raise ValueError(f"Invalid Content-Length {length} (must be 0..{MAX_RPC_CONTENT_LENGTH})")
        body = stream.read(length)
        raw = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
        return json.loads(raw), True


def _write_message(stream: Any, payload: dict[str, Any], framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio() -> int:
    inp = sys.stdin.buffer
    out = sys.stdout.buffer
    while True:
        try:
            msg, framed = _read_message(inp)
        except Exception as exc:
            _write_message(out, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}, False)
            continue
        if msg is None:
            break
        if not isinstance(msg, dict):
            _write_message(
                out,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object"}},
                framed,
            )
            continue
        try:
            resp = handle_rpc_message(msg)
        except Exception as exc:
            _write_message(
                out,
                {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": str(exc)}},
                framed,
            )
            continue
        if resp is not None:
            _write_message(out, resp, framed)
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
