"""Deterministic time-window, countdown gate, reminder, and conditions_key engine."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import functools
import hashlib
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


@functools.lru_cache(maxsize=256)
def _zone(tz_name: str) -> ZoneInfo:
    return ZoneInfo(tz_name)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
AIRPORTS_PATH = ASSETS_DIR / "airports.min.json"

_AIRPORTS_CACHE: dict[str, dict[str, Any]] | None = None


def load_airports() -> dict[str, dict[str, Any]]:
    global _AIRPORTS_CACHE
    if _AIRPORTS_CACHE is None:
        raw = json.loads(AIRPORTS_PATH.read_text(encoding="utf-8"))
        _AIRPORTS_CACHE = {k: v for k, v in raw.items() if k != "_meta"}
    return _AIRPORTS_CACHE


def airport_tz(iata: str) -> str | None:
    code = str(iata or "").strip().upper()
    rec = load_airports().get(code) if code else None
    return rec["tz"] if rec else None


def airport_country(iata: str) -> str | None:
    code = str(iata or "").strip().upper()
    rec = load_airports().get(code) if code else None
    return str(rec.get("country") or "").upper() or None if rec else None


_SCHENGEN_COUNTRIES = {
    "AT", "BE", "BG", "HR", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU",
    "IS", "IT", "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO",
    "SK", "SI", "ES", "SE", "CH",
}

_COUNTRY_CODE_ALIASES: dict[str, str] = {
    "PRC": "CN",
    "CHINA": "CN",
    "CHN": "CN",
    "UK": "GB",
    "GBR": "GB",
    "USA": "US",
    "U.S.": "US",
    "U.S.A.": "US",
    "HKG": "HK",
    "HKSAR": "HK",
    "MAC": "MO",
    "MOSAR": "MO",
    "TWN": "TW",
    "CAN": "CA",
    "AUS": "AU",
    "JPN": "JP",
    "KOR": "KR",
    "SGP": "SG",
    "DEU": "DE",
    "FRA": "FR",
    "NZL": "NZ",
}


def normalize_country_code(code: Any) -> str:
    """Normalize common passport/visa country-code aliases (e.g. UK->GB, USA->US, PRC->CN)."""
    if code is None or isinstance(code, bool):
        return ""
    raw = str(code).strip().upper()
    if not raw:
        return ""
    return _COUNTRY_CODE_ALIASES.get(raw, raw)


def coerce_code_list(raw: Any) -> list[str]:
    """Safely coerce scalar/iterable passport or visa country codes, ignoring bools and non-iterables."""
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, str):
        items: list[Any] = [raw]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return []
    return list(dict.fromkeys(c for c in (normalize_country_code(x) for x in items) if c))


def parse_dt_to_utc(dt_str: str, tz_name: str | None = None, *, fold: int = 0) -> datetime:
    """Parse ISO-8601 datetime string (with optional tz_name) into UTC-aware datetime."""
    cleaned = dt_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        if not tz_name:
            raise ValueError(f"Naive datetime {dt_str!r} requires explicit IANA tz")
        dt = dt.replace(tzinfo=_zone(tz_name), fold=1 if fold else 0)
    return dt.astimezone(timezone.utc)


def resolve_dt_candidates_utc(dt_str: str, tz_name: str | None = None) -> tuple[list[datetime], bool]:
    """Return (unique_utc_candidates, is_nonexistent_dst_gap) handling autumn DST fold=0/1 and spring-forward gaps."""
    cleaned = dt_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is not None:
        return [dt.astimezone(timezone.utc)], False
    if not tz_name:
        raise ValueError(f"Naive datetime {dt_str!r} requires explicit IANA tz")
    zi = _zone(tz_name)
    wall = (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond)
    cands: list[datetime] = []
    for f in (0, 1):
        cand_local = dt.replace(tzinfo=zi, fold=f)
        cand_utc = cand_local.astimezone(timezone.utc)
        rt = cand_utc.astimezone(zi)
        if (rt.year, rt.month, rt.day, rt.hour, rt.minute, rt.second, rt.microsecond) == wall:
            if cand_utc not in cands:
                cands.append(cand_utc)
    if not cands:
        # Spring-forward nonexistent wall time (clock jumped over this local timestamp)
        return [dt.replace(tzinfo=zi, fold=0).astimezone(timezone.utc)], True
    return cands, False


def resolve_segment_utc_times(
    dep_local: str,
    dep_tz: str | None,
    arr_local: str,
    arr_tz: str | None,
    *,
    prev_arr_utc: datetime | None = None,
) -> tuple[datetime, datetime, bool, bool]:
    """Resolve (dep_utc, arr_utc, dep_gap, arr_gap) consistently across validation and ICS export.

    Prefers the earliest valid autumn-DST fold pair satisfying arr_utc > dep_utc and (prev_arr_utc is None or dep_utc > prev_arr_utc).
    """
    dep_cands, dep_gap = resolve_dt_candidates_utc(dep_local, dep_tz)
    arr_cands, arr_gap = resolve_dt_candidates_utc(arr_local, arr_tz)
    chosen_pair: tuple[datetime, datetime] | None = None
    for d_c in dep_cands:
        for a_c in arr_cands:
            if a_c > d_c and (prev_arr_utc is None or d_c > prev_arr_utc):
                chosen_pair = (d_c, a_c)
                break
        if chosen_pair is not None:
            break
    if chosen_pair is None:
        for d_c in dep_cands:
            for a_c in arr_cands:
                if a_c > d_c:
                    chosen_pair = (d_c, a_c)
                    break
            if chosen_pair is not None:
                break
    dep_utc, arr_utc = chosen_pair if chosen_pair is not None else (dep_cands[0], arr_cands[0])
    return dep_utc, arr_utc, dep_gap, arr_gap


def check_time_window(
    dt_utc: datetime,
    window: dict[str, Any],
    *,
    local_tz: str | None = None,
) -> bool:
    """Strictly check dt_utc against a window with include_start/include_end flags.

    Supports tz='LOCAL' / 'AIRPORT_LOCAL' to evaluate boundaries in the actual airport's IANA timezone,
    plus optional per-bound `start_tz` / `end_tz` overrides.
    """
    def _resolve_bound_tz(raw_tz: Any) -> str | None:
        if not raw_tz or str(raw_tz).upper() in ("LOCAL", "AIRPORT_LOCAL"):
            return local_tz
        return str(raw_tz)

    tz_raw = window.get("tz")
    start_tz_name = _resolve_bound_tz(window.get("start_tz") if window.get("start_tz") is not None else tz_raw)
    end_tz_name = _resolve_bound_tz(window.get("end_tz") if window.get("end_tz") is not None else tz_raw)
    start_s = window.get("start")
    end_s = window.get("end")
    include_start = bool(window.get("include_start", True))
    include_end = bool(window.get("include_end", True))

    if start_s:
        start_utc = parse_dt_to_utc(str(start_s), start_tz_name)
        if include_start:
            if dt_utc < start_utc:
                return False
        else:
            if dt_utc <= start_utc:
                return False

    if end_s:
        end_utc = parse_dt_to_utc(str(end_s), end_tz_name)
        if include_end:
            if dt_utc > end_utc:
                return False
        else:
            if dt_utc >= end_utc:
                return False

    return True


def matches_any_window(
    dt_utc: datetime,
    windows: list[dict[str, Any]],
    *,
    local_tz: str | None = None,
) -> bool:
    if not windows:
        return True
    return any(check_time_window(dt_utc, w, local_tz=local_tz) for w in windows)


def _resolve_local_fallback_tz(config: dict[str, Any], leg_idx: int = 0) -> str:
    """Resolve a concrete IANA timezone when a window specifies tz='LOCAL'/'AIRPORT_LOCAL'."""
    sched = config.get("schedule") or {}
    pool = config.get("airport_pool") or {}
    candidates: list[str] = []
    if leg_idx == 0:
        candidates.extend(str(a).strip().upper() for a in (pool.get("airports") or []) if str(a).strip())
    legs = config.get("legs") or []
    if leg_idx < len(legs):
        orig = str(legs[leg_idx].get("origin") or "")
        for part in orig.replace("/", ",").split(","):
            code = part.strip().upper()
            if len(code) == 3 and code.isalpha():
                candidates.append(code)
    for code in candidates:
        tz = airport_tz(code)
        if tz:
            return tz
    return str(sched.get("tz") or "Asia/Shanghai")


def _candidate_origin_tzs(config: dict[str, Any]) -> list[str]:
    """Return distinct IANA timezones for Leg 0 origin airports (preferring resolved airport_pool)."""
    tzs: list[str] = []
    pool = config.get("airport_pool") or {}
    legs = config.get("legs") or []
    codes: list[str] = [str(a).strip().upper() for a in (pool.get("airports") or []) if str(a).strip()]
    if not codes and legs:
        orig = str(legs[0].get("origin") or "")
        for part in orig.replace("/", ",").split(","):
            code = part.strip().upper()
            if len(code) == 3 and code.isalpha():
                codes.append(code)
    for code in codes:
        tz = airport_tz(code)
        if tz and tz not in tzs:
            tzs.append(tz)
    return tzs


def validate_itinerary_windows(
    segments_by_leg: list[list[dict[str, Any]]],
    config_legs: list[dict[str, Any]],
) -> tuple[bool, list[str]]:
    """Validate UTC ordering, departure windows, and arrival hard cutoffs per leg."""
    errors: list[str] = []
    if len(segments_by_leg) != len(config_legs):
        return False, [f"LEG_COUNT_MISMATCH:{len(segments_by_leg)}!={len(config_legs)}"]

    airports = load_airports()
    prev_arr_utc: datetime | None = None
    for idx, (segs, leg_cfg) in enumerate(zip(segments_by_leg, config_legs)):
        if not segs:
            errors.append(f"EMPTY_LEG_{idx}")
            continue
        parsed_times: list[tuple[datetime, datetime]] = []
        leg_parse_failed = False
        for s_idx, seg in enumerate(segs):
            dep_iata = str(seg.get("dep_iata") or "").strip().upper()
            arr_iata = str(seg.get("arr_iata") or "").strip().upper()
            dep_tz = seg.get("dep_tz") or ((airports.get(dep_iata) or {}).get("tz") if dep_iata else None)
            arr_tz = seg.get("arr_tz") or ((airports.get(arr_iata) or {}).get("tz") if arr_iata else None)
            try:
                dep_cands, dep_gap = resolve_dt_candidates_utc(str(seg["dep_local"]), dep_tz)
            except Exception:
                errors.append(f"UNKNOWN_OR_INVALID_DEP_TIME_LEG{idx}_SEG{s_idx}:{dep_iata}")
                leg_parse_failed = True
                continue
            try:
                arr_cands, arr_gap = resolve_dt_candidates_utc(str(seg["arr_local"]), arr_tz)
            except Exception:
                errors.append(f"UNKNOWN_OR_INVALID_ARR_TIME_LEG{idx}_SEG{s_idx}:{arr_iata}")
                leg_parse_failed = True
                continue
            dep_utc, arr_utc, dep_gap, arr_gap = resolve_segment_utc_times(
                str(seg["dep_local"]), dep_tz, str(seg["arr_local"]), arr_tz, prev_arr_utc=prev_arr_utc
            )
            if dep_gap:
                errors.append(f"DST_NONEXISTENT_DEP_TIME_LEG{idx}_SEG{s_idx}:{dep_iata}")
            if arr_gap:
                errors.append(f"DST_NONEXISTENT_ARR_TIME_LEG{idx}_SEG{s_idx}:{arr_iata}")
            if arr_utc <= dep_utc:
                errors.append(f"INVALID_SEGMENT_DURATION_LEG{idx}_SEG{s_idx}")
            if prev_arr_utc is not None and dep_utc <= prev_arr_utc:
                errors.append(f"UTC_ORDER_VIOLATION_LEG{idx}_SEG{s_idx}")
            prev_arr_utc = arr_utc
            parsed_times.append((dep_utc, arr_utc))

        if leg_parse_failed or not parsed_times:
            continue

        first_dep_utc = parsed_times[0][0]
        last_arr_utc = parsed_times[-1][1]
        first_dep_code = str(segs[0].get("dep_iata") or "").strip().upper()
        last_arr_code = str(segs[-1].get("arr_iata") or "").strip().upper()
        first_dep_tz = segs[0].get("dep_tz") or ((airports.get(first_dep_code) or {}).get("tz") if first_dep_code else None)
        last_arr_tz = segs[-1].get("arr_tz") or ((airports.get(last_arr_code) or {}).get("tz") if last_arr_code else None)

        dep_windows = leg_cfg.get("departure_windows") or []
        if dep_windows:
            try:
                if not matches_any_window(first_dep_utc, dep_windows, local_tz=first_dep_tz):
                    errors.append(f"DEP_WINDOW_OUT_OF_BOUNDS_LEG{idx}")
            except Exception:
                errors.append(f"DEP_WINDOW_TZ_ERROR_LEG{idx}")

        arr_win = leg_cfg.get("arrival_window")
        if arr_win:
            try:
                if isinstance(arr_win, list):
                    if not matches_any_window(last_arr_utc, arr_win, local_tz=last_arr_tz):
                        errors.append(f"ARR_WINDOW_OUT_OF_BOUNDS_LEG{idx}")
                elif not check_time_window(last_arr_utc, arr_win, local_tz=last_arr_tz):
                    errors.append(f"ARR_WINDOW_OUT_OF_BOUNDS_LEG{idx}")
            except Exception:
                errors.append(f"ARR_WINDOW_TZ_ERROR_LEG{idx}")

    return len(errors) == 0, errors


def resolve_anchor(config: dict[str, Any]) -> tuple[date, str]:
    """Resolve fixed anchor_date and anchor_tz for countdown D."""
    sched = config.get("schedule") or {}
    if sched.get("anchor_date") and sched.get("anchor_tz"):
        anchor_d = date.fromisoformat(str(sched["anchor_date"]))
        anchor_tz_cfg = str(sched["anchor_tz"])
        if anchor_tz_cfg.upper() in ("LOCAL", "AIRPORT_LOCAL"):
            origin_tzs = _candidate_origin_tzs(config) or [_resolve_local_fallback_tz(config, leg_idx=0)]
            anchor_tz_cfg = min(
                origin_tzs,
                key=lambda tz: parse_dt_to_utc(f"{anchor_d.isoformat()}T00:00:00", tz),
            )
        return anchor_d, anchor_tz_cfg

    legs = config.get("legs") or []
    if not legs:
        raise ValueError("Config has no legs to derive anchor_date")

    earliest_utc: datetime | None = None
    earliest_tz: str | None = None
    origin_tzs = _candidate_origin_tzs(config)
    fallback_tz = _resolve_local_fallback_tz(config, leg_idx=0)
    for win in legs[0].get("departure_windows") or []:
        if not win.get("start"):
            continue
        raw_tz = win.get("tz")
        if not raw_tz or str(raw_tz).upper() in ("LOCAL", "AIRPORT_LOCAL"):
            # Section 03: across multi-TZ origin pool, anchor uses earliest allowed departure UTC instant's airport TZ
            tz_candidates = origin_tzs or [fallback_tz]
        else:
            tz_candidates = [str(raw_tz)]
        for tz_name in tz_candidates:
            dt_utc = parse_dt_to_utc(str(win["start"]), tz_name)
            if earliest_utc is None or dt_utc < earliest_utc:
                earliest_utc = dt_utc
                earliest_tz = tz_name

    if earliest_utc is None or earliest_tz is None:
        raise ValueError("Cannot derive anchor_date: first leg has no departure_windows.start")

    local_dt = earliest_utc.astimezone(_zone(earliest_tz))
    return local_dt.date(), earliest_tz


def all_outbound_windows_expired(config: dict[str, Any], now_utc: datetime) -> bool:
    """Return True if all first-leg departure windows have closed across all valid origin timezones."""
    legs = config.get("legs") or []
    if not legs:
        return True
    windows = legs[0].get("departure_windows") or []
    if not windows:
        return False
    for win in windows:
        end_s = win.get("end")
        if not end_s:
            return False
        include_end = bool(win.get("include_end", True))
        raw_tz = win.get("tz")
        if not raw_tz or str(raw_tz).upper() in ("LOCAL", "AIRPORT_LOCAL"):
            origin_tzs = _candidate_origin_tzs(config)
            if origin_tzs:
                end_candidates = [parse_dt_to_utc(str(end_s), tz) for tz in origin_tzs]
                end_utc = max(end_candidates)
            else:
                # Conservative westernmost bound (UTC-12) so regional LOCAL windows never expire prematurely
                end_utc = parse_dt_to_utc(str(end_s), "Etc/GMT+12")
        else:
            end_utc = parse_dt_to_utc(str(end_s), str(raw_tz))
        if include_end and now_utc <= end_utc:
            return False
        if not include_end and now_utc < end_utc:
            return False
    return True


def compute_switch_at_utc(anchor_date: date, anchor_tz: str, *, switch_days: int = 90) -> datetime:
    """Exact UTC instant when D enters switch_days (default 90: anchor_date - 90 days at 00:00 in anchor_tz)."""
    switch_local_date = anchor_date - timedelta(days=int(switch_days))
    local_midnight = datetime(
        switch_local_date.year,
        switch_local_date.month,
        switch_local_date.day,
        0,
        0,
        0,
        tzinfo=_zone(anchor_tz),
    )
    return local_midnight.astimezone(timezone.utc)


def evaluate_alert_threshold(
    days_remaining: int,
    thresholds: list[int],
    sent_thresholds: set[int],
    late_policy: str = "MOST_URGENT_ONLY",
) -> tuple[int | None, list[int]]:
    """Return (due_threshold, skipped_earlier_thresholds)."""
    unique_thresholds = sorted({int(t) for t in thresholds}, reverse=True)
    eligible = [t for t in unique_thresholds if days_remaining <= t and t not in sent_thresholds]
    if not eligible:
        return None, []
    if late_policy == "MOST_URGENT_ONLY" and len(eligible) > 1:
        most_urgent = eligible[-1]
        skipped = eligible[:-1]
        return most_urgent, skipped
    return eligible[0], []


def _resolve_slot_granularity_minutes(sched: dict[str, Any], override: int | None = None) -> int:
    if override is not None and int(override) > 0:
        return int(override)
    if sched.get("slot_granularity_minutes"):
        return max(1, int(sched["slot_granularity_minutes"]))
    cron_s = str(sched.get("cron") or "").strip()
    parts = [p for p in cron_s.split() if not p.startswith(("CRON_TZ=", "TZ="))]
    if parts and parts[0].startswith("*/"):
        try:
            step = int(parts[0][2:])
            if 1 <= step < 60:
                return step
        except ValueError:
            pass
    return 60


def evaluate_schedule_gate(
    config: dict[str, Any],
    now_utc: datetime,
    sent_thresholds: set[int] | None = None,
    *,
    manual: bool = False,
    slot_minutes: int | None = None,
    last_run_utc: datetime | None = None,
) -> dict[str, Any]:
    """Deterministic schedule gate per Section 03 of Antigravity v1.0 spec."""
    sent = set(sent_thresholds or set())
    task_key = str(config.get("task_key") or "unknown")
    task_state = str(config.get("task_state") or "ACTIVE").upper()
    sched = config.get("schedule") or {}
    sched_tz = str(sched.get("tz") or "Asia/Shanghai")

    anchor_date, anchor_tz = resolve_anchor(config)
    today_in_anchor = now_utc.astimezone(_zone(anchor_tz)).date()
    days_remaining = (anchor_date - today_in_anchor).days
    far_cfg = sched.get("far") or {}
    far_days_gt = int(far_cfg.get("days_gt", 90))
    switch_at_utc = compute_switch_at_utc(anchor_date, anchor_tz, switch_days=far_days_gt)
    switch_at_sched = switch_at_utc.astimezone(_zone(sched_tz))

    # Stop checks (permanent halt)
    stop_reason: str | None = None
    if task_state in ("STOPPED", "CANCELLED", "PURCHASED"):
        stop_reason = f"TASK_STATE_{task_state}"
    elif sched.get("stop_at"):
        stop_utc = parse_dt_to_utc(str(sched["stop_at"]), sched_tz)
        if now_utc >= stop_utc:
            stop_reason = "REACHED_STOP_AT"
    if stop_reason is None and all_outbound_windows_expired(config, now_utc):
        stop_reason = "ALL_OUTBOUND_WINDOWS_EXPIRED"

    if stop_reason is not None:
        return {
            "decision": "STOPPED",
            "reason": stop_reason,
            "task_key": task_key,
            "anchor_date": anchor_date.isoformat(),
            "anchor_tz": anchor_tz,
            "days_remaining": days_remaining,
            "switch_at_local": switch_at_sched.isoformat(),
            "run_id": None,
            "due_threshold": None,
            "skipped_thresholds": [],
        }

    # Pause / unactivated checks
    if task_state == "PLANNED":
        return {
            "decision": "NOT_ACTIVE",
            "reason": "TASK_STATE_PLANNED",
            "task_key": task_key,
            "anchor_date": anchor_date.isoformat(),
            "anchor_tz": anchor_tz,
            "days_remaining": days_remaining,
            "switch_at_local": switch_at_sched.isoformat(),
            "run_id": None,
            "due_threshold": None,
            "skipped_thresholds": [],
        }

    if task_state == "PAUSED":
        return {
            "decision": "PAUSED",
            "reason": "TASK_STATE_PAUSED",
            "task_key": task_key,
            "anchor_date": anchor_date.isoformat(),
            "anchor_tz": anchor_tz,
            "days_remaining": days_remaining,
            "switch_at_local": switch_at_sched.isoformat(),
            "run_id": None,
            "due_threshold": None,
            "skipped_thresholds": [],
        }

    now_sched = now_utc.astimezone(_zone(sched_tz))
    current_slot_exact = f"{now_sched.hour:02d}:{now_sched.minute:02d}"
    current_slot_hour = f"{now_sched.hour:02d}:00"
    raw_far_slots = far_cfg.get("active_slots")
    far_slots = [str(s) for s in (raw_far_slots if isinstance(raw_far_slots, list) and raw_far_slots else ["08:00"])]
    raw_near_slots = (sched.get("near") or {}).get("active_slots")
    near_slots = [str(s) for s in (raw_near_slots if isinstance(raw_near_slots, list) and raw_near_slots else ["00:00", "08:00", "16:00"])]
    slot_matched = (current_slot_exact in far_slots) or (current_slot_hour in far_slots)

    if not manual and days_remaining > far_days_gt and not slot_matched:
        return {
            "decision": "SKIP_FAR_SLOT",
            "reason": f"D={days_remaining}>{far_days_gt}_AND_SLOT_{current_slot_exact}_NOT_IN_{far_slots}",
            "task_key": task_key,
            "anchor_date": anchor_date.isoformat(),
            "anchor_tz": anchor_tz,
            "days_remaining": days_remaining,
            "active_cadence": "24H",
            "switch_at_local": switch_at_sched.isoformat(),
            "run_id": None,
            "due_threshold": None,
            "skipped_thresholds": [],
        }

    # Anti-bot minimum cooldown guardrail (prevents overly frequent automated runs triggering WAF/CAPTCHA)
    min_cooldown_m = int(sched.get("min_cooldown_minutes") or 0)
    if not manual and min_cooldown_m > 0 and last_run_utc is not None:
        elapsed_sec = (now_utc - last_run_utc).total_seconds()
        if 0 <= elapsed_sec < min_cooldown_m * 60:
            next_allowed = (last_run_utc + timedelta(minutes=min_cooldown_m)).astimezone(timezone.utc)
            return {
                "decision": "COOLDOWN_SKIP",
                "reason": f"ANTI_BOT_MIN_COOLDOWN_{min_cooldown_m}M",
                "task_key": task_key,
                "anchor_date": anchor_date.isoformat(),
                "anchor_tz": anchor_tz,
                "days_remaining": days_remaining,
                "active_cadence": "8H" if days_remaining <= far_days_gt else "24H",
                "switch_at_local": switch_at_sched.isoformat(),
                "last_run_utc": last_run_utc.isoformat(timespec="seconds"),
                "next_allowed_utc": next_allowed.isoformat(timespec="seconds"),
                "elapsed_minutes": round(elapsed_sec / 60.0, 2),
                "run_id": None,
                "due_threshold": None,
                "skipped_thresholds": [],
            }

    # Build deterministic run_id (supports sub-hourly slot granularity without collision)
    if manual:
        run_id = f"{task_key}_MANUAL_{now_utc.strftime('%Y%m%dT%H%M%SZ')}"
    else:
        gran = _resolve_slot_granularity_minutes(sched, override=slot_minutes)
        if gran >= 60:
            slot_dt_sched = now_sched.replace(minute=0, second=0, microsecond=0)
        else:
            floored_min = (now_sched.minute // gran) * gran
            slot_dt_sched = now_sched.replace(minute=floored_min, second=0, microsecond=0)
        slot_utc = slot_dt_sched.astimezone(timezone.utc)
        run_id = f"{task_key}_{slot_utc.strftime('%Y%m%dT%H%MZ')}"

    alerts_cfg = config.get("alerts") or {}
    raw_days = alerts_cfg.get("days")
    thresholds = [int(x) for x in ([45, 30, 25] if raw_days is None else raw_days)]
    late_policy = str(alerts_cfg.get("late") or "MOST_URGENT_ONLY")
    mode = str(config.get("mode") or "MONITOR").upper()

    if mode == "MONITOR":
        due_threshold, skipped_thresholds = evaluate_alert_threshold(
            days_remaining, thresholds, sent, late_policy=late_policy
        )
    else:
        due_threshold, skipped_thresholds = None, []

    return {
        "decision": "RUN",
        "reason": "MANUAL_RUN" if manual else ("NEAR_8H" if days_remaining <= far_days_gt else "FAR_24H"),
        "task_key": task_key,
        "anchor_date": anchor_date.isoformat(),
        "anchor_tz": anchor_tz,
        "days_remaining": days_remaining,
        "active_cadence": "8H" if days_remaining <= far_days_gt else "24H",
        "active_slots": near_slots if days_remaining <= far_days_gt else far_slots,
        "switch_at_local": switch_at_sched.isoformat(),
        "run_id": run_id,
        "is_manual": manual,
        "due_threshold": due_threshold,
        "skipped_thresholds": skipped_thresholds,
    }


VALID_SEARCH_MODES = ("hybrid", "browser_only", "dual_compare")

# Legacy IATA airport codes renamed in official schedules (e.g., Trip.com FRU vs Kiwi/Google BSZ for Bishkek Manas)
LEGACY_AIRPORT_ALIASES: dict[str, str] = {
    "FRU": "BSZ",
    "TSE": "NQZ",
}


def normalize_airport_alias(iata: str | None) -> str:
    """Normalize legacy/deprecated IATA airport codes to their current canonical IATA code."""
    code = str(iata or "").strip().upper()
    return LEGACY_AIRPORT_ALIASES.get(code, code)


def normalize_search_mode(raw: Any) -> str:
    """Normalize search_mode aliases into canonical 'hybrid' | 'browser_only' | 'dual_compare'."""
    s = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("browser_only", "browser", "rule_a", "a", "manual_browser", "pure_browser"):
        return "browser_only"
    if s in ("dual_compare", "dual", "both", "a+b", "ab", "compare", "cross_check", "dual_check"):
        return "dual_compare"
    return "hybrid"


def compute_conditions_key(config: dict[str, Any]) -> str:
    """Stable SHA-256 fingerprint of all hard comparison conditions."""
    visa_policy = str(config.get("visa_policy") or "ANNOTATE_ONLY").upper()
    canonical_payload: dict[str, Any] = {
        "trip_type": config.get("trip_type"),
        "legs": config.get("legs"),
        "passengers": config.get("passengers"),
        "cabin": config.get("cabin"),
        "baggage": config.get("baggage"),
        "visa_policy": visa_policy,
        "transfer": sorted(config.get("transfer") or []),
        "required_stops": config.get("required_stops") or [],
        "optional_stops": config.get("optional_stops") or [],
        "search_market": config.get("search_market"),
        "price_basis": str(config.get("price_basis") or "TICKET_TOTAL").upper(),
        "currency": str(config.get("currency") or "CNY").upper(),
    }
    s_mode = normalize_search_mode(config.get("search_mode"))
    if s_mode != "hybrid":
        canonical_payload["search_mode"] = s_mode
    uv = config.get("user_visas") if isinstance(config.get("user_visas"), dict) else {}
    raw_passport = uv.get("passport") if uv.get("passport") is not None else (
        uv.get("passports") if uv.get("passports") is not None else config.get("passport_country")
    )
    passports = sorted(set(coerce_code_list(raw_passport)))
    if passports and passports != ["CN"]:
        canonical_payload["passports"] = passports
    if visa_policy in ("HARD_FILTER", "EXCLUDE_ONLY"):
        held = set(coerce_code_list(uv.get("held")))
        for p_cc in passports or ["CN"]:
            held.add(p_cc)
            if p_cc in _SCHENGEN_COUNTRIES:
                held.add("SCHENGEN")
                held |= _SCHENGEN_COUNTRIES
        if "US" in held:
            held.add("PR")
        if "SCHENGEN" in held:
            held |= _SCHENGEN_COUNTRIES
        excl_set = set(coerce_code_list(config.get("excluded_transit_countries"))) | set(
            coerce_code_list(uv.get("unsupported"))
        )
        if "SCHENGEN" in excl_set:
            excl_set.discard("SCHENGEN")
            excl_set |= _SCHENGEN_COUNTRIES
        excl_set -= held
        excl_cc = sorted(excl_set)
        if excl_cc:
            canonical_payload["excluded_transit_countries"] = excl_cc
        excl_ap = sorted(
            {
                normalize_airport_alias(a)
                for a in (config.get("excluded_transit_airports") or [])
                if str(a).strip()
            }
        )
        if excl_ap:
            canonical_payload["excluded_transit_airports"] = excl_ap
    transfer_rules = config.get("transfer_rules")
    if isinstance(transfer_rules, dict) and transfer_rules:
        canonical_payload["transfer_rules"] = transfer_rules
    encoded = json.dumps(
        canonical_payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]
