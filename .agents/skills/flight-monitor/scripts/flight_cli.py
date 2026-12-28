"""Unified deterministic CLI for Flight Monitor."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ASSETS_DIR = SCRIPT_DIR.parent / "assets"
_IS_WHEEL_RUNTIME = (
    SCRIPT_DIR.parent.name == "_runtime"
    and len(SCRIPT_DIR.parents) >= 2
    and SCRIPT_DIR.parents[1].name == "flight_monitor"
)
PROJECT_ROOT = Path.cwd() if _IS_WHEEL_RUNTIME else SCRIPT_DIR.parents[3]
MONITORS_DIR = Path(os.environ["FLIGHT_MONITOR_DATA_DIR"]) if os.environ.get("FLIGHT_MONITOR_DATA_DIR") else (PROJECT_ROOT / "monitors")
_TASK_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
_PROTECTED_CONFIG_KEYS = {"task_key", "workspace_dir", "sidecar_id"}
_EVIDENCE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
_PROTECTED_PROJECT_MARKERS: frozenset[str] = frozenset(
    {".git", "pyproject.toml", "package.json", "config.yaml", "ledger.sqlite", "cargo.toml", "go.mod"}
)


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or bool(hasattr(path, "is_junction") and path.is_junction())


def _dir_is_project_root(path: Path) -> bool:
    """Protect repository/project roots (.git, pyproject.toml, package.json, config.yaml, ledger.sqlite) from accidental pruning."""
    try:
        for child in path.iterdir():
            if child.name.lower() in _PROTECTED_PROJECT_MARKERS:
                return True
    except OSError:
        return True
    return False


def _dir_has_nested_project_marker(path: Path) -> bool:
    """Return True if path or any non-symlink descendant directory contains a VCS/project/ledger marker."""
    if _dir_is_project_root(path):
        return True
    try:
        for root_s, dirs, files in os.walk(path, topdown=True, followlinks=False):
            names_l = {n.lower() for n in dirs} | {n.lower() for n in files}
            if names_l & _PROTECTED_PROJECT_MARKERS:
                return True
            dirs[:] = [
                d for d in dirs
                if not _is_link_or_junction(Path(root_s) / d)
            ]
    except OSError:
        return True
    return False


def _validate_task_key(task_key: str) -> str:
    if not task_key or ".." in task_key or not _TASK_KEY_RE.fullmatch(task_key):
        raise ValueError(f"Invalid task_key (must be safe identifier without path traversal): {task_key!r}")
    return task_key


def _validate_run_id(run_id: str) -> str:
    if not run_id or ".." in run_id or not _TASK_KEY_RE.fullmatch(run_id):
        raise ValueError(f"Invalid run_id (must be safe path segment without colons/slashes): {run_id!r}")
    return run_id


def _resolve_active_cycle_id(
    cfg: dict[str, Any],
    now_utc: datetime,
    explicit_cycle_id: str | None = None,
) -> tuple[str, bool]:
    """Return (cycle_id, is_auto_calendar_day). Auto-rotates past expired cycle.deadline."""
    if explicit_cycle_id and str(explicit_cycle_id).strip():
        return str(explicit_cycle_id).strip(), False
    from time_gate import _zone, parse_dt_to_utc

    sched_tz = str((cfg.get("schedule") or {}).get("tz") or "Asia/Shanghai")
    cyc = cfg.get("cycle") or {}
    cfg_cid = str(cyc.get("id") or "").strip()
    deadline_s = cyc.get("deadline")
    if cfg_cid:
        if deadline_s:
            try:
                dl_utc = parse_dt_to_utc(str(deadline_s), sched_tz)
                if now_utc < dl_utc:
                    return cfg_cid, False
            except Exception:
                return cfg_cid, False
        else:
            return cfg_cid, False
    local_day = now_utc.astimezone(_zone(sched_tz)).strftime("%Y-%m-%d")
    return local_day, True


def _task_dir(task_key: str) -> Path:
    return MONITORS_DIR / _validate_task_key(task_key)


def _load_config(task_key: str) -> dict[str, Any]:
    import yaml

    cfg_path = _task_dir(task_key) / "config.yaml"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Config not found: {cfg_path}")
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}


def _save_config(task_key: str, cfg: dict[str, Any]) -> Path:
    import yaml

    cfg_path = _task_dir(task_key) / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".yaml.tmp")
    tmp_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp_path, cfg_path)
    return cfg_path


def _parse_now(now_str: str | None) -> datetime:
    from datetime import datetime, timezone

    if not now_str:
        return datetime.now(timezone.utc)
    from time_gate import parse_dt_to_utc

    return parse_dt_to_utc(now_str, "UTC")


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def _parse_cli_value(raw_val: str) -> Any:
    """Parse CLI --set value strictly via JSON (avoiding YAML 1.1 date/16:00/NO coercions).

    Also cleanly handles PowerShell unquoted bracket lists such as `[SCHENGEN,JP]` or `[08:00,16:00]`.
    """
    trimmed = raw_val.strip()
    if trimmed == "":
        return ""
    try:
        return json.loads(trimmed)
    except Exception:
        if trimmed.startswith("[") and trimmed.endswith("]"):
            inner = trimmed[1:-1].strip()
            if not inner:
                return []
            items: list[Any] = []
            for tok in inner.split(","):
                t = tok.strip()
                if not t:
                    continue
                if (len(t) >= 2) and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")):
                    t = t[1:-1]
                items.append(t)
            return items
        return raw_val


def _set_dotted_key(cfg: dict[str, Any], expr: str) -> None:
    if "=" not in expr:
        raise ValueError(f"Invalid --set expression (expected key=value): {expr!r}")
    key_path, raw_val = expr.split("=", 1)
    parts = [p.strip() for p in key_path.split(".") if p.strip()]
    if not parts:
        raise ValueError(f"Empty key path in --set: {expr!r}")
    if parts[0] in _PROTECTED_CONFIG_KEYS:
        raise ValueError(f"Cannot modify protected identity field via update: {parts[0]!r}")
    val = _parse_cli_value(raw_val)
    cur: Any = cfg
    for part in parts[:-1]:
        if isinstance(cur, list):
            if not part.isdigit():
                raise ValueError(f"Expected integer index for list segment {part!r} in {key_path!r}")
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                raise ValueError(f"List index {idx} out of range in {key_path!r}")
            cur = cur[idx]
        elif isinstance(cur, dict):
            nxt = cur.get(part)
            if nxt is None:
                nxt = {}
                cur[part] = nxt
            elif not isinstance(nxt, (dict, list)):
                raise ValueError(f"Cannot traverse scalar field {part!r} in {key_path!r}")
            cur = nxt
        else:
            raise ValueError(f"Cannot traverse non-container at {part!r} in {key_path!r}")

    last = parts[-1]
    if isinstance(cur, list):
        if not last.isdigit():
            raise ValueError(f"Expected integer index for list target {last!r} in {key_path!r}")
        idx = int(last)
        if idx < 0 or idx >= len(cur):
            raise ValueError(f"List index {idx} out of range in {key_path!r}")
        cur[idx] = val
    elif isinstance(cur, dict):
        existing_val = cur.get(last)
        norm_key = ".".join(parts)
        if norm_key in ("user_visas.passport", "user_visas.passports", "passport_country"):
            if val is None:
                pass
            elif isinstance(val, str):
                val = val.strip()
                if not val:
                    raise ValueError(f"Field {norm_key!r} cannot be an empty string")
            elif isinstance(val, list) and all(isinstance(x, str) and x.strip() for x in val):
                val = [x.strip() for x in val]
            else:
                raise ValueError(
                    f"Field {norm_key!r} expects a country-code string, list of country-code strings, or null; got {val!r}"
                )
        else:
            if isinstance(existing_val, list) and not isinstance(val, list):
                raise ValueError(f"Field {key_path!r} is a list; pass a JSON/bracket list value instead of {val!r}")
            if isinstance(existing_val, dict) and val is not None and not isinstance(val, dict):
                raise ValueError(f"Field {key_path!r} is a mapping; pass a JSON object or dotted subkey instead of {val!r}")
        cur[last] = val
    else:
        raise ValueError(f"Cannot set {last!r} on non-container in {key_path!r}")


def _build_coverage_units_from_config(
    cfg: dict[str, Any],
    *,
    force_region_granularity: bool = False,
) -> tuple[list[str], set[str]]:
    pool = cfg.get("airport_pool") or {}
    airports = list(pool.get("airports") or [])
    dest_airports = list(pool.get("destination_airports") or [])
    gran = str(cfg.get("coverage_granularity") or "").strip().upper()
    use_dest_airports = bool(dest_airports) and (not force_region_granularity) and (gran != "REGION")
    mandatory_airports = set(pool.get("mandatory") or [])
    has_explicit_mandatory_dests = "mandatory_destinations" in pool and pool.get("mandatory_destinations") is not None
    mandatory_dests = (
        set(pool.get("mandatory_destinations") or [])
        if has_explicit_mandatory_dests
        else set(dest_airports[: min(3, len(dest_airports))])
    )
    sources = list((cfg.get("sources") or {}).get("l1_primary") or ["Google_Flights", "Trip.com"])
    dest = str((cfg.get("legs") or [{}])[0].get("destination") or "DEST")
    dep_wins = (cfg.get("legs") or [{}])[0].get("departure_windows") or [{}]
    d_start = str(dep_wins[0].get("start") or "WINDOW")[:10]
    d_end = str(dep_wins[-1].get("end") or "")[:10]
    date_cond = f"{d_start}..{d_end}" if (d_end and d_end != d_start and use_dest_airports) else d_start

    all_units: list[str] = []
    mandatory_units: set[str] = set()
    if use_dest_airports:
        for src in sources:
            for ap in airports:
                for dap in dest_airports:
                    u = f"{src}|BASE|{ap}|{dap}|{date_cond}"
                    all_units.append(u)
                    if ap in mandatory_airports and dap in mandatory_dests:
                        mandatory_units.add(u)
    else:
        for src in sources:
            for ap in airports:
                u = f"{src}|BASE|{ap}|{dest}|{date_cond}"
                all_units.append(u)
                if ap in mandatory_airports:
                    mandatory_units.add(u)
    return all_units, mandatory_units


def _which_fast(cmd: str) -> str | None:
    """Lightweight executable lookup on PATH without importing shutil/bz2/lzma."""
    if os.path.dirname(cmd):
        return cmd if os.path.isfile(cmd) and os.access(cmd, os.X_OK) else None
    path_env = os.environ.get("PATH") or os.defpath
    exts = [""]
    if os.name == "nt":
        pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        ext_list = [e.lower() for e in pathext.split(os.pathsep) if e]
        cmd_lower = cmd.lower()
        exts = [""] if any(cmd_lower.endswith(e) for e in ext_list) else ext_list
    for directory in path_env.split(os.pathsep):
        d = directory.strip('"')
        if not d:
            continue
        for ext in exts:
            cand = os.path.join(d, cmd + ext)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return None


def cmd_doctor(_args: argparse.Namespace) -> int:
    airports_path = ASSETS_DIR / "airports.min.json"
    visa_path = ASSETS_DIR / "cn_passport_visa_policy.json"
    airports_loaded = 0
    if airports_path.is_file():
        raw_airports = json.loads(airports_path.read_text(encoding="utf-8"))
        if isinstance(raw_airports, dict):
            airports_loaded = sum(1 for k in raw_airports if k != "_meta")
    visa_db: dict[str, Any] = (
        json.loads(visa_path.read_text(encoding="utf-8"))
        if visa_path.is_file()
        else {"_meta": {}, "countries": {}}
    )
    visa_meta = visa_db.get("_meta") or {}
    visa_countries = visa_db.get("countries") or {}
    bag_path = ASSETS_DIR / "airline_baggage_fees.min.json"
    mp_path = ASSETS_DIR / "multi_passport_visa_policy.min.json"
    bag_carriers = len((json.loads(bag_path.read_text(encoding="utf-8")).get("carriers") or {})) if bag_path.is_file() else 0
    mp_profiles = len((json.loads(mp_path.read_text(encoding="utf-8")).get("passports") or {})) if mp_path.is_file() else 0
    info = {
        "python": sys.version.split()[0],
        "project_root": str(PROJECT_ROOT),
        "airports_loaded": airports_loaded,
        "airports_path": str(airports_path),
        "visa_policy_countries_loaded": len(visa_countries),
        "visa_policy_schengen_count": sum(1 for v in visa_countries.values() if isinstance(v, dict) and v.get("schengen")),
        "visa_policy_verified_date": str(visa_meta.get("verified_date") or ""),
        "visa_policy_path": str(visa_path),
        "multi_passport_profiles_loaded": mp_profiles,
        "baggage_carriers_loaded": bag_carriers,
        "uv_found": _which_fast("uv") is not None,
        "ffmpeg_found": (_which_fast("ffmpeg") or _which_fast("ffmpeg.exe")) is not None,
        "browser_policy": "EXTERNAL_CHROME_DEVTOOLS_ONLY_FLIGHT_MONITOR",
        "recommended_browser_driver": "EXTERNAL_CHROME_DEVTOOLS",
        "max_parallel_browser_workers": 2,
        "status": "OK" if (airports_loaded > 0 and len(visa_countries) >= 190) else "DEGRADED",
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    import yaml

    from ledger_db import connect_db, record_config_version
    from time_gate import _zone, compute_conditions_key, compute_switch_at_utc, resolve_anchor

    task_key = _validate_task_key(args.task_key)
    tdir = _task_dir(task_key)
    existing_cfg = tdir / "config.yaml"
    if existing_cfg.exists() and not getattr(args, "force", False):
        raise FileExistsError(f"Monitor already exists: {existing_cfg}. Use `update` to modify or pass --force to re-init.")

    src_cfg = Path(args.config)
    cfg = yaml.safe_load(src_cfg.read_text(encoding="utf-8")) or {}
    cfg["task_key"] = task_key
    cfg["sidecar_id"] = f"flight-monitor-{task_key}"
    cfg["workspace_dir"] = str(tdir).replace("\\", "/")
    anchor_date, anchor_tz = resolve_anchor(cfg)
    cfg.setdefault("schedule", {})
    sched_tz = str(cfg["schedule"].get("tz") or "Asia/Shanghai")
    switch_days = int((cfg["schedule"].get("far") or {}).get("days_gt", 90))
    cfg["schedule"]["anchor_date"] = anchor_date.isoformat()
    cfg["schedule"]["anchor_tz"] = anchor_tz
    cfg["schedule"]["switch_at"] = compute_switch_at_utc(anchor_date, anchor_tz, switch_days=switch_days).astimezone(_zone(sched_tz)).isoformat()
    ckey = compute_conditions_key(cfg)
    cfg["conditions_key"] = ckey
    if not cfg.get("task_state") or str(cfg.get("task_state")).upper() == "PLANNED":
        cfg["task_state"] = "ACTIVE"

    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "evidence").mkdir(exist_ok=True)
    (tdir / "exports").mkdir(exist_ok=True)

    conn = connect_db(tdir / "ledger.sqlite")
    try:
        record_config_version(conn, task_key=task_key, conditions_key=ckey, config=cfg, reason="INITIAL_CREATE")
    finally:
        conn.close()
    cfg_path = _save_config(task_key, cfg)

    print(
        json.dumps(
            {
                "task_key": task_key,
                "config_path": str(cfg_path),
                "sqlite_path": str(tdir / "ledger.sqlite"),
                "conditions_key": ckey,
                "anchor_date": anchor_date.isoformat(),
                "anchor_tz": anchor_tz,
                "switch_at": cfg["schedule"]["switch_at"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    from ledger_db import connect_db, record_config_version
    from time_gate import _zone, compute_conditions_key, compute_switch_at_utc, resolve_anchor

    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    old_ckey = compute_conditions_key(cfg)
    old_dep_wins_json = json.dumps((cfg.get("legs") or [{}])[0].get("departure_windows"), sort_keys=True, default=str)

    if not args.patch_json and not args.set_items:
        raise ValueError("update requires --patch-json and/or at least one --set key=value")

    explicit_anchor_set = False
    if args.patch_json:
        p = Path(args.patch_json)
        raw_text = p.read_text(encoding="utf-8") if p.exists() else args.patch_json
        patch_obj = json.loads(raw_text)
        if not isinstance(patch_obj, dict):
            raise ValueError("--patch-json must decode to a JSON object")
        bad_keys = _PROTECTED_CONFIG_KEYS & set(patch_obj.keys())
        if bad_keys:
            raise ValueError(f"Cannot modify protected identity fields via update: {sorted(bad_keys)}")
        if isinstance(patch_obj.get("schedule"), dict) and "anchor_date" in patch_obj["schedule"]:
            explicit_anchor_set = True
        cfg = _deep_merge(cfg, patch_obj)

    for expr in args.set_items or []:
        if expr.split("=", 1)[0].strip() == "schedule.anchor_date":
            explicit_anchor_set = True
        _set_dotted_key(cfg, expr)

    # Recompute anchor only if --recompute-anchor, missing, or Leg 0 departure_windows changed without explicit anchor_date
    dep_wins_changed = (
        json.dumps((cfg.get("legs") or [{}])[0].get("departure_windows"), sort_keys=True, default=str) != old_dep_wins_json
    )
    cfg.setdefault("schedule", {})
    if args.recompute_anchor or (dep_wins_changed and not explicit_anchor_set) or not cfg["schedule"].get("anchor_date"):
        cfg["schedule"]["anchor_date"] = None
        cfg["schedule"]["anchor_tz"] = None
    anchor_date, anchor_tz = resolve_anchor(cfg)
    sched_tz = str(cfg["schedule"].get("tz") or "Asia/Shanghai")
    switch_days = int((cfg["schedule"].get("far") or {}).get("days_gt", 90))
    cfg["schedule"]["anchor_date"] = anchor_date.isoformat()
    cfg["schedule"]["anchor_tz"] = anchor_tz
    cfg["schedule"]["switch_at"] = compute_switch_at_utc(anchor_date, anchor_tz, switch_days=switch_days).astimezone(_zone(sched_tz)).isoformat()

    new_ckey = compute_conditions_key(cfg)
    cfg["conditions_key"] = new_ckey
    reason = str(args.reason or "CONFIG_UPDATE")

    # Write SQLite audit record FIRST so any serialization/DB failure leaves config.yaml untouched
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        record_config_version(conn, task_key=args.task_key, conditions_key=new_ckey, config=cfg, reason=reason)
    finally:
        conn.close()
    cfg_path = _save_config(args.task_key, cfg)

    print(
        json.dumps(
            {
                "task_key": args.task_key,
                "config_path": str(cfg_path),
                "old_conditions_key": old_ckey,
                "new_conditions_key": new_ckey,
                "conditions_changed": old_ckey != new_ckey,
                "task_state": cfg.get("task_state"),
                "anchor_date": anchor_date.isoformat(),
                "reason": reason,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _set_task_state(
    task_key: str,
    new_state: str,
    reason: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    from ledger_db import connect_db, record_config_version
    from time_gate import compute_conditions_key

    cfg = _load_config(task_key)
    tdir = _task_dir(task_key)
    old_state = str(cfg.get("task_state") or "ACTIVE").upper()
    terminal_states = {"STOPPED", "PURCHASED", "CANCELLED"}
    if not force and old_state in terminal_states and new_state in ("PAUSED", "ACTIVE"):
        raise ValueError(
            f"Cannot transition task {task_key!r} from terminal state {old_state} to {new_state} without --force"
        )
    cfg["task_state"] = new_state
    ckey = compute_conditions_key(cfg)
    cfg["conditions_key"] = ckey

    conn = connect_db(tdir / "ledger.sqlite")
    try:
        record_config_version(conn, task_key=task_key, conditions_key=ckey, config=cfg, reason=reason)
    finally:
        conn.close()
    cfg_path = _save_config(task_key, cfg)

    return {
        "task_key": task_key,
        "old_state": old_state,
        "new_state": new_state,
        "conditions_key": ckey,
        "config_path": str(cfg_path),
        "reason": reason,
        "ledger_preserved": True,
    }


def cmd_pause(args: argparse.Namespace) -> int:
    res = _set_task_state(args.task_key, "PAUSED", str(args.reason or "USER_PAUSED"), force=bool(getattr(args, "force", False)))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    res = _set_task_state(args.task_key, "ACTIVE", str(args.reason or "USER_RESUMED"), force=bool(getattr(args, "force", False)))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    res = _set_task_state(args.task_key, "STOPPED", str(args.reason or "USER_STOPPED"), force=True)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    from ledger_db import connect_db, get_last_run_utc, get_sent_reminder_thresholds
    from time_gate import evaluate_schedule_gate, resolve_anchor

    cfg = _load_config(args.task_key)
    now_utc = _parse_now(args.now)
    tdir = _task_dir(args.task_key)
    anchor_date, _ = resolve_anchor(cfg)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        sent = get_sent_reminder_thresholds(conn, args.task_key, anchor_date.isoformat())
        last_run_utc = get_last_run_utc(conn, args.task_key, scheduled_only=True)
    finally:
        conn.close()
    res = evaluate_schedule_gate(
        cfg,
        now_utc,
        sent_thresholds=sent,
        manual=bool(args.manual),
        slot_minutes=args.slot_minutes,
        last_run_utc=last_run_utc,
    )
    # Section 03/11: auto-lock task_state=STOPPED on expiry/stop_at and emit first_stop_notice once (skipped on --dry-run)
    if res.get("decision") == "STOPPED":
        cur_state = str(cfg.get("task_state") or "ACTIVE").upper()
        if cur_state not in ("STOPPED", "CANCELLED", "PURCHASED"):
            if not getattr(args, "dry_run", False):
                _set_task_state(args.task_key, "STOPPED", f"AUTO_STOPPED:{res.get('reason')}", force=True)
            res["first_stop_notice"] = True
            if getattr(args, "dry_run", False):
                res["dry_run"] = True
        else:
            res["first_stop_notice"] = False
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_fx(args: argparse.Namespace) -> int:
    from fx_engine import FxRate, cny_identity_rate, fetch_live_fx
    from ledger_db import connect_db, load_fx_snapshot, save_fx_snapshot

    _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    ev_dir = tdir / "evidence" / args.run_id / "fx"

    conn = connect_db(tdir / "ledger.sqlite")
    try:
        existing_snap = load_fx_snapshot(conn, args.run_id)
        if args.offline_json:
            raw = json.loads(Path(args.offline_json).read_text(encoding="utf-8"))
            snapshot: dict[str, FxRate] = dict(existing_snap)
            snapshot.setdefault("CNY", cny_identity_rate())
            for k, v in raw.items():
                snapshot[k.upper()] = FxRate(**v)
            errors: list[str] = []
        else:
            force_refresh = bool(getattr(args, "force_refresh", False))
            ccys = list((cfg.get("fx") or {}).get("prefetch") or ["HKD", "USD", "EUR"])
            disp_c_cfg = str(cfg.get("display_currency") or "").strip().upper()
            if disp_c_cfg and disp_c_cfg != "CNY":
                ccys.append(disp_c_cfg)
            if args.currencies:
                ccys.extend([c.strip().upper() for c in args.currencies.split(",") if c.strip()])
            wanted = {c.strip().upper() for c in ccys if c and c.strip()} | {"CNY"}
            if force_refresh or not existing_snap:
                snapshot, errors = fetch_live_fx(sorted(wanted), evidence_dir=ev_dir)
            else:
                missing_ccys = sorted(wanted - set(existing_snap.keys()))
                snapshot = dict(existing_snap)
                errors = []
                if missing_ccys:
                    supp_dir = ev_dir / "supplement" if ev_dir.exists() else ev_dir
                    fetched, errors = fetch_live_fx(missing_ccys, evidence_dir=supp_dir)
                    for k, v in fetched.items():
                        if k not in snapshot:
                            snapshot[k] = v

        save_fx_snapshot(conn, args.run_id, snapshot)
    finally:
        conn.close()

    print(
        json.dumps(
            {
                "run_id": args.run_id,
                "currencies": {k: v.to_dict() for k, v in snapshot.items()},
                "errors": errors,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_plan_coverage(args: argparse.Namespace) -> int:
    from datetime import timedelta, timezone

    from ledger_db import connect_db
    from ranking_engine import plan_coverage_units
    from time_gate import _zone

    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    now_utc = _parse_now(getattr(args, "now", None))
    all_units, mandatory_units = _build_coverage_units_from_config(cfg)

    completed: set[str] = set()
    effective_cycle_id, is_auto_day = _resolve_active_cycle_id(cfg, now_utc, explicit_cycle_id=args.cycle_id)
    sched_tz = str((cfg.get("schedule") or {}).get("tz") or "Asia/Shanghai")
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        if not is_auto_day:
            rows = conn.execute(
                """
                SELECT DISTINCT ca.unit_key
                FROM coverage_anomalies ca
                JOIN run_summary rs ON rs.run_id = ca.run_id
                WHERE rs.task_key = ? AND ca.cycle_id = ? AND ca.planned = 1
                  AND ca.status IN ('PRICED','NO_FARE','OK')
                """,
                (args.task_key, effective_cycle_id),
            ).fetchall()
            completed = {str(r["unit_key"]) for r in rows}
        else:
            # Strict local calendar day window in schedule.tz (never collides with yesterday's 08:02 finish!)
            local_now = now_utc.astimezone(_zone(sched_tz))
            day_start_utc = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(timespec="seconds")
            day_end_utc = (local_now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
            rows = conn.execute(
                """
                SELECT DISTINCT ca.unit_key
                FROM coverage_anomalies ca
                JOIN run_summary rs ON rs.run_id = ca.run_id
                WHERE rs.task_key = ? AND ca.planned = 1
                  AND ca.status IN ('PRICED','NO_FARE','OK')
                  AND (ca.cycle_id = ? OR (COALESCE(ca.cycle_id, '') = '' AND rs.run_utc >= ? AND rs.run_utc < ?))
                """,
                (args.task_key, effective_cycle_id, day_start_utc, day_end_utc),
            ).fetchall()
            completed = {str(r["unit_key"]) for r in rows}
    finally:
        conn.close()

    plan = plan_coverage_units(
        all_units,
        completed,
        mandatory_units,
        remaining_runs_including_current=int(args.remaining_runs),
        coverage_mode=str(cfg.get("coverage_mode") or "SMART"),
    )
    plan["cycle_id"] = effective_cycle_id
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    from decimal import Decimal

    from fx_engine import cny_identity_rate
    from ledger_db import (
        compute_history_analytics,
        connect_db,
        evaluate_price_triggers,
        get_sent_reminder_thresholds,
        load_completed_units_for_run,
        load_fx_snapshot,
        record_run_atomic,
        save_fx_snapshot,
    )
    from ranking_engine import (
        compose_open_jaw_itineraries,
        effective_basis_cny_exact,
        evaluate_itinerary,
        itinerary_flight_set_key,
        rank_itineraries,
        rank_specialty_lists,
        resolve_display_currency,
    )
    from time_gate import _zone, compute_conditions_key, evaluate_alert_threshold, normalize_search_mode, resolve_anchor

    _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    # Portable workspace_dir fallback if monitor directory was moved
    ws_raw = str(cfg.get("workspace_dir") or "").strip()
    if not ws_raw or not Path(ws_raw).exists():
        cfg = dict(cfg)
        cfg["workspace_dir"] = str(tdir).replace("\\", "/")
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    eff_search_mode = _resolve_search_mode(args, cfg, payload)
    if cfg.get("search_mode") != eff_search_mode:
        cfg = dict(cfg)
        cfg["search_mode"] = eff_search_mode
    now_utc = _parse_now(payload.get("run_utc") or args.now)
    run_utc = now_utc.isoformat(timespec="seconds")
    bj_str = now_utc.astimezone(_zone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")

    conn = connect_db(tdir / "ledger.sqlite")
    try:
        fx_snap = load_fx_snapshot(conn, args.run_id)
        if "CNY" not in fx_snap:
            fx_snap["CNY"] = cny_identity_rate(run_utc)
            save_fx_snapshot(conn, args.run_id, fx_snap)

        raw_itineraries = list(payload.get("itineraries") or [])
        already_composed = bool(raw_itineraries and isinstance(payload.get("query"), dict) and payload["query"].get("open_jaw"))
        if payload.get("outbound_oneways") and payload.get("inbound_oneways") and not already_composed:
            existing_ids = {str(it.get("itinerary_id") or "").strip() for it in raw_itineraries if it.get("itinerary_id")}
            for comp in compose_open_jaw_itineraries(
                list(payload.get("outbound_oneways") or []),
                list(payload.get("inbound_oneways") or []),
                max_pairs=int(payload.get("max_openjaw_pairs") or 80),
            ):
                cid = str(comp.get("itinerary_id") or "").strip()
                if cid and cid in existing_ids:
                    continue
                if cid:
                    existing_ids.add(cid)
                raw_itineraries.append(comp)
        partial_retry = bool(getattr(args, "partial_retry", False) or payload.get("partial_retry", False))
        if partial_retry:
            # Preserve ALL prior attempt's non-overlapping eligible quotes (main TOP10 + specialty TOP5 + non-top L3/direct quotes!)
            # using quote-identity dedup (itinerary_id, seller_summary, fare_class) so alternate sellers on same flight are never dropped.
            def _raw_quote_sig(it_obj: dict[str, Any]) -> tuple[str, str, str, str]:
                tks_o = it_obj.get("tickets") or []
                iid_o = str(it_obj.get("itinerary_id") or "").strip()
                sell_o = " + ".join(str(t.get("seller") or "UNKNOWN") for t in tks_o)
                fc_o = " + ".join(str(t.get("fare_class") or "STD") for t in tks_o)
                bag_o = " + ".join(str(t.get("baggage_summary") or "") for t in tks_o)
                return (iid_o, sell_o, fc_o, bag_o)

            incoming_sigs: set[tuple[str, str, str, str]] = set()
            incoming_fkey_sigs: set[tuple[str, str, str, str]] = set()
            incoming_id_sellers: dict[str, set[str]] = {}
            for it_in in raw_itineraries:
                sig = _raw_quote_sig(it_in)
                incoming_sigs.add(sig)
                fkey_in = itinerary_flight_set_key(it_in)
                if fkey_in:
                    incoming_fkey_sigs.add((fkey_in, sig[1], sig[2], sig[3]))
                if sig[0]:
                    incoming_id_sellers.setdefault(sig[0], set()).add(sig[1])

            seen_restored_sigs: set[tuple[str, str, str, str]] = set()
            seen_restored_fkeys: set[tuple[str, str, str, str]] = set()
            seen_restored_iids: set[str] = set()

            # 1. Restore all eligible candidate_quotes with raw_itinerary_json (captures non-top L3/Direct/Checked-Bag variants!)
            prev_cqs = conn.execute(
                """
                SELECT itinerary_id, flight_set_key, seller_summary, fare_class, coverage_unit, raw_itinerary_json
                FROM candidate_quotes
                WHERE run_id = ? AND eligible = 1 AND COALESCE(raw_itinerary_json, '') != ''
                ORDER BY in_ranked_top DESC,
                         CASE WHEN effective_tier = 'BOOKING_CHECKED' THEN 0 ELSE 1 END ASC,
                         CAST(COALESCE(ticket_total_cny, '9999999') AS REAL) ASC
                """,
                (args.run_id,),
            ).fetchall()
            for cq in prev_cqs:
                cq_iid = str(cq["itinerary_id"])
                cq_fkey = str(cq["flight_set_key"] or "")
                cq_sell = str(cq["seller_summary"] or "")
                cq_fc = str(cq["fare_class"] or "")
                try:
                    restored = json.loads(str(cq["raw_itinerary_json"]))
                except Exception:
                    continue
                if not (isinstance(restored, dict) and restored.get("legs") and restored.get("tickets")):
                    continue
                cq_bag = " + ".join(str(t.get("baggage_summary") or "") for t in (restored.get("tickets") or []))
                cq_sig = (cq_iid, cq_sell, cq_fc, cq_bag)
                cq_fkey_sig = (cq_fkey, cq_sell, cq_fc, cq_bag)
                if cq_sig in incoming_sigs or cq_sig in seen_restored_sigs:
                    continue
                if cq_fkey and (cq_fkey_sig in incoming_fkey_sigs or cq_fkey_sig in seen_restored_fkeys):
                    continue
                # If incoming explicitly replaced this exact itinerary_id (same seller or single-ID update), skip stale copy
                if cq_iid in incoming_id_sellers and (cq_sell in incoming_id_sellers[cq_iid] or len(incoming_id_sellers[cq_iid]) == 1):
                    continue
                if not restored.get("itinerary_id"):
                    restored["itinerary_id"] = cq_iid
                if not restored.get("coverage_unit") and cq["coverage_unit"]:
                    restored["coverage_unit"] = str(cq["coverage_unit"])
                raw_itineraries.append(restored)
                seen_restored_sigs.add(cq_sig)
                if cq_fkey:
                    seen_restored_fkeys.add(cq_fkey_sig)
                seen_restored_iids.add(cq_iid)

            # 2. Fallback to top_history for any legacy DB rows lacking candidate_quotes.raw_itinerary_json
            prev_rs = conn.execute("SELECT rank_mode FROM run_summary WHERE run_id = ?", (args.run_id,)).fetchone()
            prev_rm = str(prev_rs["rank_mode"]) if (prev_rs and prev_rs["rank_mode"]) else str(cfg.get("rank_mode") or "ITINERARY_TOP10").upper()
            prev_tops = conn.execute(
                """
                SELECT * FROM top_history
                WHERE run_id = ?
                ORDER BY CASE WHEN rank_mode = ? THEN 0 ELSE 1 END ASC, rank_num ASC
                """,
                (args.run_id, prev_rm),
            ).fetchall()
            cq_cov_rows = conn.execute(
                "SELECT itinerary_id, coverage_unit FROM candidate_quotes WHERE run_id = ? AND COALESCE(coverage_unit, '') != ''",
                (args.run_id,),
            ).fetchall()
            cov_by_iid = {str(r["itinerary_id"]): str(r["coverage_unit"]) for r in cq_cov_rows}
            for pt in prev_tops:
                pt_iid = str(pt["itinerary_id"])
                pt_fkey = str(pt["flight_set_key"] or "")
                pt_sell = str(pt["seller_summary"] or "")
                pt_tks = json.loads(pt["tickets_json"] or "[]")
                pt_fc = " + ".join(str(t.get("fare_class") or "STD") for t in pt_tks)
                pt_bag = " + ".join(str(t.get("baggage_summary") or "") for t in pt_tks)
                pt_sig = (pt_iid, pt_sell, pt_fc, pt_bag)
                pt_fkey_sig = (pt_fkey, pt_sell, pt_fc, pt_bag)
                if pt_sig in incoming_sigs or pt_sig in seen_restored_sigs or pt_iid in seen_restored_iids:
                    continue
                if pt_fkey and (pt_fkey_sig in incoming_fkey_sigs or pt_fkey_sig in seen_restored_fkeys):
                    continue
                if pt_iid in incoming_id_sellers and (pt_sell in incoming_id_sellers[pt_iid] or len(incoming_id_sellers[pt_iid]) == 1):
                    continue
                seen_restored_sigs.add(pt_sig)
                if pt_fkey:
                    seen_restored_fkeys.add(pt_fkey_sig)
                seen_restored_iids.add(pt_iid)
                raw_json_s = (pt["raw_itinerary_json"] if "raw_itinerary_json" in pt.keys() else "") or ""
                if raw_json_s:
                    try:
                        restored = json.loads(raw_json_s)
                        if isinstance(restored, dict) and restored.get("legs") and restored.get("tickets"):
                            if not restored.get("itinerary_id"):
                                restored["itinerary_id"] = pt_iid
                            raw_itineraries.append(restored)
                            continue
                    except Exception:
                        pass
                raw_itineraries.append(
                    {
                        "itinerary_id": pt["itinerary_id"],
                        "coverage_unit": cov_by_iid.get(str(pt["itinerary_id"]), ""),
                        "purchase_structure": pt["purchase_structure"],
                        "is_optional_stopover": bool(pt["is_optional_stopover"]),
                        "playable_minutes": pt["playable_minutes"],
                        "risk_score": pt["risk_score"],
                        "visa_status": "OK",
                        "visa_note": (pt["visa_note"] if "visa_note" in pt.keys() else "") or "",
                        "legs": json.loads(pt["legs_json"] or "[]"),
                        "tickets": pt_tks,
                    }
                )

        evaluated = [
            evaluate_itinerary(
                it,
                cfg,
                fx_snap,
                require_booking_evidence=not bool(args.allow_missing_evidence),
            )
            for it in raw_itineraries
        ]
        ranked, evaluated = rank_itineraries(evaluated, cfg)
        specialty_rankings = rank_specialty_lists(evaluated, cfg, top_n=5)

        anchor_date, anchor_tz = resolve_anchor(cfg)
        days_rem = (anchor_date - now_utc.astimezone(_zone(anchor_tz)).date()).days
        # Always compute fresh conditions_key from active config (never trust stale stored value)
        ckey = compute_conditions_key(cfg)
        price_basis = str(cfg.get("price_basis") or "TICKET_TOTAL").upper()
        rank_mode = str(cfg.get("rank_mode") or "ITINERARY_TOP10").upper()
        is_manual = bool(payload.get("is_manual", "_MANUAL_" in args.run_id))

        cov_records = list(payload.get("coverage") or [])
        # Merge persisted completed planned units from prior attempt of same run_id before computing MoM analytics
        prior_completed = load_completed_units_for_run(conn, args.run_id)
        cur_completed_units = set(prior_completed)
        for c in cov_records:
            if int(c.get("planned", 1)) == 1 and str(c.get("status") or "").upper() in ("PRICED", "NO_FARE", "OK"):
                uk = str(
                    c.get("unit_key")
                    or f"{c.get('source','')}|{c.get('purchase_structure','')}|{c.get('dep_iata','')}|{c.get('dest_scope','')}|{c.get('date_cond','')}"
                )
                cur_completed_units.add(uk)
        cur_low = (
            Decimal(effective_basis_cny_exact(ranked[0], price_basis) or ranked[0]["ticket_total_cny_exact"])
            if ranked
            else None
        )

        analytics = compute_history_analytics(
            conn,
            run_id=args.run_id,
            run_utc=run_utc,
            conditions_key=ckey,
            price_basis=price_basis,
            is_manual=is_manual,
            current_lowest_cny=cur_low,
            current_completed_units=cur_completed_units,
            current_ranked=ranked,
            current_evaluated=evaluated,
            current_fx=fx_snap,
            specialty_rankings=specialty_rankings,
        )

        # Compute due reminders directly (independent of slot/expiry boundary crossings) and commit atomically
        reminders_to_record: list[dict[str, Any]] = []
        mode = str(cfg.get("mode") or "MONITOR").upper()
        if mode == "MONITOR":
            alerts_cfg = cfg.get("alerts") or {}
            raw_days = alerts_cfg.get("days")
            thresholds = [int(x) for x in ([45, 30, 25] if raw_days is None else raw_days)]
            late_policy = str(alerts_cfg.get("late") or "MOST_URGENT_ONLY")
            sent_before = get_sent_reminder_thresholds(conn, args.task_key, anchor_date.isoformat())
            due_t, skipped_ts = evaluate_alert_threshold(days_rem, thresholds, sent_before, late_policy=late_policy)
            for skipped_t in skipped_ts:
                reminders_to_record.append(
                    {
                        "anchor_date": anchor_date.isoformat(),
                        "threshold": int(skipped_t),
                        "reason": f"SKIPPED_WHEN_D={days_rem}",
                        "status": "SKIPPED_BY_LATER_THRESHOLD",
                        "planned_utc": run_utc,
                    }
                )
            if due_t is not None:
                reminders_to_record.append(
                    {
                        "anchor_date": anchor_date.isoformat(),
                        "threshold": int(due_t),
                        "reason": f"ENTERED_D<={due_t}_AT_D={days_rem}",
                        "status": "SENT",
                        "planned_utc": run_utc,
                        "sent_utc": run_utc,
                        "delivery_ref": args.run_id,
                    }
                )

        analytics["price_trigger_hits"] = evaluate_price_triggers(cfg, cur_low)
        analytics["search_mode"] = eff_search_mode
        if isinstance(payload.get("mode_comparison"), dict):
            analytics["mode_comparison"] = payload["mode_comparison"]
        if isinstance(payload.get("upstream_drift_alerts"), list) and payload["upstream_drift_alerts"]:
            analytics["upstream_drift_alerts"] = payload["upstream_drift_alerts"]
        if isinstance(payload.get("nearby_gateway_summary"), list) and payload["nearby_gateway_summary"]:
            analytics["nearby_gateway_summary"] = payload["nearby_gateway_summary"]
        if isinstance(payload.get("cutoff_audit"), dict) and payload["cutoff_audit"]:
            analytics["cutoff_audit"] = payload["cutoff_audit"]
        if isinstance(payload.get("price_insights"), dict):
            analytics["price_insights"] = payload["price_insights"]
        cal_pts_in = payload.get("calendar_points")
        if isinstance(cal_pts_in, list) and cal_pts_in and cur_low is not None:
            from search_engine import compute_flex_date_savings
            target_ds = _extract_target_dep_dates(cfg)
            fx_rates_simple = {k: v.rate_to_cny for k, v in fx_snap.items()}
            flex_sav = compute_flex_date_savings(
                target_dates=target_ds, current_lowest_cny=cur_low, calendar_points=cal_pts_in,
                fx_to_cny=fx_rates_simple, require_return=(len(cfg.get("legs") or []) >= 2),
            )
            if flex_sav:
                analytics["flex_date_savings"] = flex_sav

        l1_srcs = set((cfg.get("sources") or {}).get("l1_primary") or ["Google_Flights", "Trip.com", "Kiwi", "Kiwi.com"])
        summary = record_run_atomic(
            conn,
            run_id=args.run_id,
            task_key=args.task_key,
            is_manual=is_manual,
            run_utc=run_utc,
            beijing_time=bj_str,
            days_remaining=days_rem,
            conditions_key=ckey,
            price_basis=price_basis,
            rank_mode=rank_mode,
            ranked=ranked,
            evaluated=evaluated,
            coverage_records=cov_records,
            extra_unranked_flights=list(payload.get("unranked_flights") or []),
            analytics=analytics,
            notes=str(payload.get("notes") or ""),
            l1_sources=l1_srcs,
            anchor_date=anchor_date.isoformat(),
            reminders_to_record=reminders_to_record,
            specialty_rankings=specialty_rankings,
            search_archive_records=list(payload.get("raw_search_records") or []),
            fx_snap=fx_snap,
        )
        eff_lang = _resolve_lang(args, cfg)
        eff_disp_ccy, _, _ = resolve_display_currency(_resolve_display_currency(args, cfg), fx_snap)
        out_payload: dict[str, Any] = {
            "summary": summary,
            "analytics": analytics,
            "ranked_count": len(ranked),
            "specialty_counts": {k: len(v) for k, v in specialty_rankings.items()},
            "price_trigger_hits": analytics["price_trigger_hits"],
            "display_currency": eff_disp_ccy,
            "search_mode": eff_search_mode,
        }
        exit_code = 0
        if getattr(args, "export_excel", False):
            from excel_exporter import export_and_verify_excel

            ex_res = export_and_verify_excel(
                conn,
                task_key=args.task_key,
                route_label=str(cfg.get("route_label") or args.task_key),
                exports_dir=tdir / "exports",
                run_id=args.run_id,
                keep_latest=getattr(args, "keep_latest", None),
                lang=eff_lang,
                display_currency=eff_disp_ccy,
            )
            out_payload["excel"] = ex_res
            if not ex_res.get("verified"):
                exit_code = 2
        if getattr(args, "export_html", False):
            from html_exporter import export_interactive_html

            rs_cur = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (args.run_id,)).fetchone()
            adv_cur = _compute_buy_advice_for_run(conn, task_key=args.task_key, rs=rs_cur, analytics=analytics) if rs_cur else None
            out_payload["html"] = export_interactive_html(
                conn,
                task_key=args.task_key,
                route_label=str(cfg.get("route_label") or args.task_key),
                exports_dir=tdir / "exports",
                run_id=args.run_id,
                keep_latest=getattr(args, "keep_latest", None),
                lang=eff_lang,
                advice=adv_cur,
                display_currency=eff_disp_ccy,
                browser_verification_plan=payload.get("browser_verification_plan") if isinstance(payload, dict) else None,
                config=cfg,
            )
        if getattr(args, "export_ics", False) and ranked:
            from ics_exporter import export_itinerary_ics_from_ledger

            ics_p = tdir / "exports" / f"{args.task_key}_top1.ics"
            out_payload["ics"] = export_itinerary_ics_from_ledger(
                conn,
                task_key=args.task_key,
                route_label=str(cfg.get("route_label") or args.task_key),
                output_path=ics_p,
                run_id=args.run_id,
                lang=eff_lang,
            )
        if getattr(args, "render_brief", False):
            brief_txt = _render_brief_from_conn(
                conn,
                cfg=cfg,
                task_key=args.task_key,
                run_id=args.run_id,
                exports_dir=tdir / "exports",
                lang=eff_lang,
                display_currency=eff_disp_ccy,
            )
            if isinstance(out_payload.get("html"), dict) and out_payload["html"].get("html_path"):
                hp = Path(out_payload["html"]["html_path"])
                h_lbl = "Interactive HTML" if eff_lang == "en" else "交互看板"
                brief_txt += f"\n{h_lbl}  [{hp.name}]({hp.resolve().as_uri()}) | [File Preview](sidecar://file-preview/viewer/?auto_open=false)"
            if isinstance(out_payload.get("ics"), dict) and out_payload["ics"].get("ics_path"):
                ip = Path(out_payload["ics"]["ics_path"])
                i_lbl = "Calendar (.ics)" if eff_lang == "en" else "日历导出(.ics)"
                brief_txt += f"\n{i_lbl}  [{ip.name}]({ip.resolve().as_uri()})"
            out_payload["brief"] = brief_txt
    finally:
        conn.close()

    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return exit_code


def _resolve_display_currency(args: Any, cfg: dict[str, Any] | None = None) -> str:
    if isinstance(args, str):
        cli_c = args.strip().upper()
    elif isinstance(args, dict):
        cli_c = str(args.get("display_currency") or "").strip().upper()
    else:
        cli_c = str(getattr(args, "display_currency", None) or "").strip().upper()
    if cli_c:
        return cli_c
    if isinstance(cfg, dict):
        cfg_c = str(cfg.get("display_currency") or "").strip().upper()
        if cfg_c:
            return cfg_c
    return "CNY"


def _resolve_search_mode(
    args: Any,
    cfg: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> str:
    from time_gate import normalize_search_mode

    raw_cli = (
        args.strip()
        if isinstance(args, str)
        else (args.get("search_mode") if isinstance(args, dict) else getattr(args, "search_mode", None))
    )
    if raw_cli:
        return normalize_search_mode(raw_cli)
    if isinstance(payload, dict):
        p_mode = payload.get("search_mode") or (
            (payload.get("query") or {}).get("search_mode") if isinstance(payload.get("query"), dict) else None
        )
        if p_mode:
            return normalize_search_mode(p_mode)
    if isinstance(cfg, dict) and cfg.get("search_mode"):
        return normalize_search_mode(cfg.get("search_mode"))
    return "hybrid"


def _format_search_mode_label(mode: str, is_en: bool) -> str:
    from time_gate import normalize_search_mode

    nm = normalize_search_mode(mode)
    if is_en:
        return {
            "hybrid": "Hybrid (Rule B)",
            "browser_only": "Browser-Only Fallback (Rule A)",
            "dual_compare": "Dual-Compare (Rule A + B)",
        }[nm]
    return {
        "hybrid": "混合模式(规则B)",
        "browser_only": "纯浏览器兜底(规则A)",
        "dual_compare": "双模式对照(规则A+B)",
    }[nm]


def cmd_export_ics(args: argparse.Namespace) -> int:
    from ics_exporter import export_itinerary_ics_from_ledger, sanitize_filename_token
    from ledger_db import connect_db

    if args.run_id:
        _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    route_label = str(cfg.get("route_label") or args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    safe_tk = sanitize_filename_token(args.task_key, "flight")
    safe_iid = sanitize_filename_token(args.itinerary_id or "top1", "top1")
    out_p = Path(args.output).resolve() if getattr(args, "output", None) else (
        tdir / "exports" / f"{safe_tk}_{safe_iid}.ics"
    )
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        res = export_itinerary_ics_from_ledger(
            conn,
            task_key=args.task_key,
            route_label=route_label,
            output_path=out_p,
            itinerary_id=getattr(args, "itinerary_id", None),
            run_id=args.run_id,
            lang=eff_lang,
        )
    finally:
        conn.close()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_compose_diy3(args: argparse.Namespace) -> int:
    from ranking_engine import compose_smart_diy3

    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out_ows = list(raw.get("outbound_oneways") or raw.get("longhaul_outbounds") or [])
    in_ows = list(raw.get("inbound_oneways") or raw.get("longhaul_inbounds") or [])
    hops = list(raw.get("regional_hops") or raw.get("lcc_hops") or [])
    res = compose_smart_diy3(
        out_ows,
        in_ows,
        hops,
        max_diy3_pairs=int(args.max_pairs),
        max_total_cny=float(args.max_total_cny) if args.max_total_cny is not None else None,
    )
    out_obj = {"composed_count": len(res), "itineraries": res}
    if args.output:
        op = Path(args.output)
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    return 0


def cmd_watch_upstream(args: argparse.Namespace) -> int:
    from search_engine import watch_upstream_interfaces

    base_p = Path(args.baseline).resolve() if getattr(args, "baseline", None) else (ASSETS_DIR / "upstream_baseline.json")
    res = watch_upstream_interfaces(
        baseline_path=base_p,
        check_github=bool(getattr(args, "check_github", False)),
        timeout=float(getattr(args, "timeout", 12.0)),
    )
    if getattr(args, "save_baseline", None):
        save_p = Path(args.save_baseline)
        save_p.parent.mkdir(parents=True, exist_ok=True)
        prev_snap: dict[str, Any] = {}
        if save_p.is_file():
            try:
                prev_snap = json.loads(save_p.read_text(encoding="utf-8"))
            except Exception:
                prev_snap = {}
        k_chk = (res.get("checks") or {}).get("kiwi_mcp") or {}
        w_chk = (res.get("checks") or {}).get("wizzair") or {}
        eco_chk = (res.get("checks") or {}).get("ecosystem") or {}
        kiwi_snap = (
            {"schema_sha256": k_chk.get("schema_sha256") or "", "properties": k_chk.get("properties") or []}
            if (k_chk.get("status") == "OK" and k_chk.get("properties"))
            else (prev_snap.get("kiwi") or {"schema_sha256": "", "properties": []})
        )
        wizz_snap = (
            {"version": w_chk.get("live_version") or w_chk.get("default_version") or ""}
            if w_chk.get("status") == "OK"
            else (prev_snap.get("wizzair") or {"version": ""})
        )
        eco_snap = dict(prev_snap.get("ecosystem") or {})
        for k, v in eco_chk.items():
            if isinstance(v, dict) and v.get("latest_sha"):
                eco_snap[k] = {"repo": v.get("repo"), "latest_sha": v.get("latest_sha"), "commit_date": v.get("commit_date")}
        snap = {
            "updated_utc": res["checked_at_utc"],
            "kiwi": kiwi_snap,
            "wizzair": wizz_snap,
            "ecosystem": eco_snap,
        }
        save_p.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        res["baseline_saved"] = str(save_p)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_upstream_sidecar_template(args: argparse.Namespace) -> int:
    cron = str(getattr(args, "cron", None) or "CRON_TZ=Asia/Shanghai 0 9 * * 1")
    prompt = (
        f"按 {PROJECT_ROOT.as_posix()}/.agents/skills/flight-monitor/SKILL.md 运行只读上游接口监控："
        f"执行 .\\fcli.ps1 watch-upstream --check-github（或 ./fcli.sh watch-upstream --check-github）。"
        f"若 upstream_changed == false 则简短记录无变更并退出；"
        f"若 upstream_changed == true（检测到 Google Flights 参考库 / Kiwi MCP Schema / Ryanair / Wizz Air 更新），"
        f"请立即把 notification_zh 变更摘要发给用户并明确询问“是否确认让我根据上述变更更新代码并跑回归测试”，"
        f"在得到用户明确确认前严禁自行修改任何代码或推送 GitHub！"
    )
    tpl = {
        "builtin": "schedule",
        "state": "DISABLED",
        "args": [cron, "agentapi", "new-conversation", "--", prompt],
        "restart_policy": "always",
        "display_name": "机票接口上游监控 · Google Flights / Kiwi / LCC",
        "description": f"每周按 {cron} 只读检查上游机票接口与开源生态变更，发现更新主动通知用户确认后再改动（默认 DISABLED）。",
        "agent_permissions": {
            "workspace_uris": [PROJECT_ROOT.resolve().as_uri()],
            "access_grants": [
                "command(./fcli.ps1)",
                "command(./fcli.sh)",
                "command(.venv/Scripts/python.exe)",
                "command(.venv/bin/python)",
                "command(uv run python)",
            ],
        },
        "_note": "Sidecar MUST remain DISABLED until explicitly enabled by the user via the Automations UI card.",
    }
    print(json.dumps(tpl, ensure_ascii=False, indent=2))
    return 0


def cmd_export_html(args: argparse.Namespace) -> int:
    from html_exporter import export_interactive_html
    from ledger_db import connect_db

    if args.run_id:
        _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    route_label = str(cfg.get("route_label") or args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    eff_disp_ccy = _resolve_display_currency(args, cfg)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        if args.run_id:
            rs = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (args.run_id,)).fetchone()
        else:
            rs = conn.execute(
                "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (args.task_key,)
            ).fetchone()
        adv = _compute_buy_advice_for_run(conn, task_key=args.task_key, rs=rs, analytics=json.loads(rs["analytics_json"] or "{}")) if rs else None
        plan_obj: dict[str, Any] | None = None
        if getattr(args, "plan_json", None):
            p_raw = json.loads(Path(args.plan_json).read_text(encoding="utf-8-sig"))
            if isinstance(p_raw, dict):
                plan_obj = p_raw.get("browser_verification_plan") if isinstance(p_raw.get("browser_verification_plan"), dict) else p_raw
        res = export_interactive_html(
            conn,
            task_key=args.task_key,
            route_label=route_label,
            exports_dir=tdir / "exports",
            run_id=args.run_id,
            keep_latest=getattr(args, "keep_latest", None),
            lang=eff_lang,
            advice=adv,
            display_currency=eff_disp_ccy,
            browser_verification_plan=plan_obj,
            config=cfg,
        )
    finally:
        conn.close()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_export_excel(args: argparse.Namespace) -> int:
    from excel_exporter import export_and_verify_excel
    from ledger_db import connect_db

    if args.run_id:
        _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    route_label = str(cfg.get("route_label") or args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    eff_disp_ccy = _resolve_display_currency(args, cfg)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        res = export_and_verify_excel(
            conn,
            task_key=args.task_key,
            route_label=route_label,
            exports_dir=tdir / "exports",
            run_id=args.run_id,
            keep_latest=getattr(args, "keep_latest", None),
            lang=eff_lang,
            display_currency=eff_disp_ccy,
        )
    finally:
        conn.close()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["verified"] else 2


def cmd_record_sync(args: argparse.Namespace) -> int:
    from ledger_db import connect_db, update_cloud_sync_status

    _validate_run_id(args.run_id)
    _load_config(args.task_key)  # verify task exists
    tdir = _task_dir(args.task_key)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        update_cloud_sync_status(conn, task_key=args.task_key, run_id=args.run_id, status=args.status)
    finally:
        conn.close()
    print(json.dumps({"task_key": args.task_key, "run_id": args.run_id, "cloud_sync_status": args.status.upper()}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from time_gate import compute_conditions_key

    if args.task_key:
        keys = [_validate_task_key(args.task_key)]
    else:
        keys = sorted(p.name for p in MONITORS_DIR.iterdir() if p.is_dir() and (p / "config.yaml").is_file()) if MONITORS_DIR.exists() else []
    items: list[dict[str, Any]] = []
    connect_db_fn = None
    for tk in keys:
        cfg = _load_config(tk)
        tdir = _task_dir(tk)
        entry: dict[str, Any] = {
            "task_key": tk,
            "route_label": cfg.get("route_label") or tk,
            "task_state": cfg.get("task_state") or "ACTIVE",
            "mode": cfg.get("mode") or "MONITOR",
            "visa_policy": cfg.get("visa_policy") or "ANNOTATE_ONLY",
            "price_basis": cfg.get("price_basis") or "TICKET_TOTAL",
            "conditions_key": compute_conditions_key(cfg),
            "anchor_date": (cfg.get("schedule") or {}).get("anchor_date"),
        }
        db_p = tdir / "ledger.sqlite"
        if db_p.is_file():
            if connect_db_fn is None:
                from ledger_db import connect_db as connect_db_fn
            conn = connect_db_fn(db_p)
            try:
                ov = conn.execute("SELECT * FROM overview WHERE task_key = ?", (tk,)).fetchone()
                cnt = int(conn.execute("SELECT COUNT(*) FROM run_summary WHERE task_key = ?", (tk,)).fetchone()[0])
                entry["total_runs"] = cnt
                if ov:
                    entry["last_run_id"] = ov["last_run_id"]
                    entry["last_run_utc"] = ov["last_run_utc"]
                    entry["last_exec_status"] = ov["last_exec_status"]
                    entry["last_fare_status"] = ov["last_fare_status"]
                    entry["latest_lowest_cny"] = ov["latest_lowest_cny"]
                    entry["latest_booking_checked_cny"] = ov["latest_booking_checked_cny"]
                    entry["latest_excel_verified"] = bool(ov["latest_excel_verified_at"])
            finally:
                conn.close()
        items.append(entry)
    print(json.dumps(items[0] if args.task_key and items else items, ensure_ascii=False, indent=2))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    """Stateless one-shot QUERY execution (in-memory SQLite; creates ZERO monitors/<task_key>/ files)."""
    from decimal import Decimal
    import sqlite3

    import yaml

    from fx_engine import FxRate, cny_identity_rate, fetch_live_fx
    from ledger_db import (
        SCHEMA_SQL,
        compute_history_analytics,
        record_config_version,
        record_run_atomic,
        save_fx_snapshot,
    )
    from ranking_engine import (
        compose_open_jaw_itineraries,
        effective_basis_cny_exact,
        evaluate_itinerary,
        rank_itineraries,
        rank_specialty_lists,
    )
    from time_gate import _zone, compute_conditions_key

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    cfg["mode"] = "QUERY"
    # Optional CLI exclusion overrides (auto-activates EXCLUDE_ONLY so non-excluded flights stay eligible with full annotations!)
    cli_excl_cc = [c.strip().upper() for c in str(getattr(args, "exclude_countries", "") or "").split(",") if c.strip()]
    cli_excl_ap = [a.strip().upper() for a in str(getattr(args, "exclude_airports", "") or "").split(",") if a.strip()]
    cli_vpol = getattr(args, "visa_policy", None)
    if cli_excl_cc:
        cfg["excluded_transit_countries"] = list(dict.fromkeys(list(cfg.get("excluded_transit_countries") or []) + cli_excl_cc))
    if cli_excl_ap:
        cfg["excluded_transit_airports"] = list(dict.fromkeys(list(cfg.get("excluded_transit_airports") or []) + cli_excl_ap))
    if cli_vpol:
        cfg["visa_policy"] = str(cli_vpol).strip().upper()
    elif (cli_excl_cc or cli_excl_ap) and str(cfg.get("visa_policy") or "ANNOTATE_ONLY").upper() == "ANNOTATE_ONLY":
        cfg["visa_policy"] = "EXCLUDE_ONLY"
    task_key = str(cfg.get("task_key") or "ephemeral-query")
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    if not cfg.get("legs") and isinstance(payload.get("query"), dict):
        pq = payload["query"]

        def _join_spec(val: Any, fallback: str) -> str:
            if isinstance(val, list):
                s = ",".join(str(x).strip().upper() for x in val if str(x).strip())
                return s or fallback
            s = str(val or "").strip()
            return s or fallback

        orig_spec = _join_spec(pq.get("origins") or pq.get("origin"), "ORIGIN")
        dest_spec = _join_spec(pq.get("destinations") or pq.get("destination"), "DEST")
        dep_s = str(pq.get("departure_date") or "").strip()
        dep_e = str(pq.get("departure_date_end") or dep_s).strip()
        dep_after_loc = str(pq.get("depart_after_local") or "").strip()
        dep_after_tz = str(pq.get("depart_after_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        synth_legs: list[dict[str, Any]] = []
        if dep_s:
            dep_win_1: dict[str, Any] = {
                "start": dep_after_loc if dep_after_loc else f"{dep_s}T00:00:00",
                "end": f"{dep_e}T23:59:59",
                "tz": "LOCAL",
            }
            if dep_after_loc:
                dep_win_1["start_tz"] = dep_after_tz
                dep_win_1["end_tz"] = "LOCAL"
            leg1: dict[str, Any] = {
                "leg_index": 1,
                "origin": orig_spec,
                "destination": dest_spec,
                "departure_windows": [dep_win_1],
            }
            if pq.get("arrive_before_local") and not pq.get("return_date"):
                leg1["arrival_window"] = {
                    "end": str(pq["arrive_before_local"]),
                    "tz": str(pq.get("arrive_before_tz") or "Asia/Shanghai"),
                    "include_end": False,
                }
            synth_legs.append(leg1)
        ret_s = str(pq.get("return_date") or "").strip()
        if ret_s:
            ret_e = str(pq.get("return_date_end") or ret_s).strip()
            leg2: dict[str, Any] = {
                "leg_index": 2,
                "origin": dest_spec,
                "destination": orig_spec,
                "departure_windows": [{
                    "start": f"{ret_s}T00:00:00",
                    "end": f"{ret_e}T23:59:59",
                    "tz": "LOCAL",
                }],
            }
            if pq.get("arrive_before_local"):
                leg2["arrival_window"] = {
                    "end": str(pq["arrive_before_local"]),
                    "tz": str(pq.get("arrive_before_tz") or "Asia/Shanghai"),
                    "include_end": False,
                }
            synth_legs.append(leg2)
        if synth_legs:
            cfg["legs"] = synth_legs
    eff_search_mode_q = _resolve_search_mode(args, cfg, payload)
    cfg["search_mode"] = eff_search_mode_q
    now_utc = _parse_now(payload.get("run_utc") or args.now)
    run_utc = now_utc.isoformat(timespec="seconds")
    bj_str = now_utc.astimezone(_zone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
    run_id = f"{task_key}_QUERY_{now_utc.strftime('%Y%m%dT%H%M%SZ')}"

    raw_q_itineraries = list(payload.get("itineraries") or [])
    already_composed = bool((payload.get("query") or {}).get("open_jaw")) and bool(raw_q_itineraries)
    if (not already_composed) and payload.get("outbound_oneways") and payload.get("inbound_oneways"):
        existing_q_ids = {str(it.get("itinerary_id") or "").strip() for it in raw_q_itineraries if it.get("itinerary_id")}
        for comp in compose_open_jaw_itineraries(
            list(payload.get("outbound_oneways") or []),
            list(payload.get("inbound_oneways") or []),
            max_pairs=int(payload.get("max_openjaw_pairs") or 80),
        ):
            cid = str(comp.get("itinerary_id") or "").strip()
            if cid and cid in existing_q_ids:
                continue
            if cid:
                existing_q_ids.add(cid)
            raw_q_itineraries.append(comp)

    eff_disp_ccy_q = _resolve_display_currency(args, cfg)
    if args.offline_fx:
        raw_fx = json.loads(Path(args.offline_fx).read_text(encoding="utf-8"))
        fx_snap: dict[str, FxRate] = {"CNY": cny_identity_rate(run_utc)}
        for k, v in raw_fx.items():
            fx_snap[k.upper()] = FxRate(**v)
    else:
        ccys = list((cfg.get("fx") or {}).get("prefetch") or ["HKD", "USD", "EUR"])
        if eff_disp_ccy_q != "CNY" and eff_disp_ccy_q not in ccys:
            ccys.append(eff_disp_ccy_q)
        if args.currencies:
            ccys.extend([c.strip().upper() for c in args.currencies.split(",") if c.strip()])
        for it in raw_q_itineraries:
            for tk in it.get("tickets") or []:
                c = str(tk.get("currency") or "").strip().upper()
                if c and c != "CNY" and c not in ccys:
                    ccys.append(c)
            for ex in it.get("required_extras") or []:
                c = str(ex.get("currency") or "").strip().upper()
                if c and c != "CNY" and c not in ccys:
                    ccys.append(c)
        for ar in payload.get("raw_search_records") or []:
            if isinstance(ar, dict):
                c = str(ar.get("currency") or "").strip().upper()
                if c and "+" not in c and c != "CNY" and c not in ccys:
                    ccys.append(c)
        fx_snap, _ = fetch_live_fx(ccys)

    evaluated = [
        evaluate_itinerary(
            it,
            cfg,
            fx_snap,
            require_booking_evidence=not bool(args.allow_missing_evidence),
        )
        for it in raw_q_itineraries
    ]
    ranked, evaluated = rank_itineraries(evaluated, cfg)
    specialty_rankings = rank_specialty_lists(evaluated, cfg, top_n=5)

    price_basis = str(cfg.get("price_basis") or "TICKET_TOTAL").upper()
    rank_mode = str(cfg.get("rank_mode") or "ITINERARY_TOP10").upper()
    ckey = compute_conditions_key(cfg)
    cur_low = (
        Decimal(effective_basis_cny_exact(ranked[0], price_basis) or ranked[0]["ticket_total_cny_exact"])
        if ranked
        else None
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    try:
        record_config_version(
            conn,
            task_key=task_key,
            conditions_key=ckey,
            config=cfg,
            reason="ONE_SHOT_QUERY",
            effective_utc=run_utc,
        )
        save_fx_snapshot(conn, run_id, fx_snap)
        cov_records = list(payload.get("coverage") or [])
        cur_completed = {
            str(
                c.get("unit_key")
                or f"{c.get('source','')}|{c.get('purchase_structure','')}|{c.get('dep_iata','')}|{c.get('dest_scope','')}|{c.get('date_cond','')}"
            )
            for c in cov_records
            if int(c.get("planned", 1)) == 1 and str(c.get("status") or "").upper() in ("PRICED", "NO_FARE", "OK")
        }
        analytics = compute_history_analytics(
            conn,
            run_id=run_id,
            run_utc=run_utc,
            conditions_key=ckey,
            price_basis=price_basis,
            is_manual=True,
            current_lowest_cny=cur_low,
            current_completed_units=cur_completed,
            current_ranked=ranked,
            current_evaluated=evaluated,
            current_fx=fx_snap,
            specialty_rankings=specialty_rankings,
        )
        if isinstance(payload.get("price_insights"), dict):
            analytics["price_insights"] = payload["price_insights"]
        analytics["search_mode"] = eff_search_mode_q
        if isinstance(payload.get("mode_comparison"), dict):
            analytics["mode_comparison"] = payload["mode_comparison"]
        if isinstance(payload.get("upstream_drift_alerts"), list) and payload["upstream_drift_alerts"]:
            analytics["upstream_drift_alerts"] = payload["upstream_drift_alerts"]
        if isinstance(payload.get("nearby_gateway_summary"), list) and payload["nearby_gateway_summary"]:
            analytics["nearby_gateway_summary"] = payload["nearby_gateway_summary"]
        if isinstance(payload.get("cutoff_audit"), dict) and payload["cutoff_audit"]:
            analytics["cutoff_audit"] = payload["cutoff_audit"]
        cal_pts_q = payload.get("calendar_points")
        if isinstance(cal_pts_q, list) and cal_pts_q and cur_low is not None:
            from search_engine import compute_flex_date_savings
            target_ds_q = _extract_target_dep_dates(cfg)
            fx_rates_q = {k: v.rate_to_cny for k, v in fx_snap.items()}
            flex_sav_q = compute_flex_date_savings(
                target_dates=target_ds_q, current_lowest_cny=cur_low, calendar_points=cal_pts_q,
                fx_to_cny=fx_rates_q, require_return=(len(cfg.get("legs") or []) >= 2),
            )
            if flex_sav_q:
                analytics["flex_date_savings"] = flex_sav_q
        l1_srcs = set((cfg.get("sources") or {}).get("l1_primary") or ["Google_Flights", "Trip.com", "Kiwi", "Kiwi.com"])
        record_run_atomic(
            conn,
            run_id=run_id,
            task_key=task_key,
            is_manual=True,
            run_utc=run_utc,
            beijing_time=bj_str,
            days_remaining=None,
            conditions_key=ckey,
            price_basis=price_basis,
            rank_mode=rank_mode,
            ranked=ranked,
            evaluated=evaluated,
            coverage_records=cov_records,
            extra_unranked_flights=list(payload.get("unranked_flights") or []),
            analytics=analytics,
            notes=str(payload.get("notes") or ""),
            l1_sources=l1_srcs,
            specialty_rankings=specialty_rankings,
            search_archive_records=list(payload.get("raw_search_records") or []),
            fx_snap=fx_snap,
        )
        eff_lang = _resolve_lang(args, cfg)
        export_dir = Path(args.export_excel_dir).resolve() if args.export_excel_dir else None
        export_ok = True
        if export_dir is not None:
            from excel_exporter import export_and_verify_excel

            ex_res = export_and_verify_excel(
                conn,
                task_key=task_key,
                route_label=str(cfg.get("route_label") or task_key),
                exports_dir=export_dir,
                run_id=run_id,
                now_utc=now_utc,
                lang=eff_lang,
                display_currency=eff_disp_ccy_q,
            )
            export_ok = bool(ex_res.get("verified"))
            if not export_ok:
                print(
                    f"[ERROR] Excel verification failed: {ex_res.get('verify_errors')}",
                    file=sys.stderr,
                )
        html_export_dir = Path(args.export_html_dir).resolve() if getattr(args, "export_html_dir", None) else None
        html_res_q: dict[str, Any] | None = None
        if html_export_dir is not None:
            from html_exporter import export_interactive_html

            rs_q = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
            adv_q = _compute_buy_advice_for_run(conn, task_key=task_key, rs=rs_q, analytics=analytics) if rs_q else None
            html_res_q = export_interactive_html(
                conn,
                task_key=task_key,
                route_label=str(cfg.get("route_label") or task_key),
                exports_dir=html_export_dir,
                run_id=run_id,
                now_utc=now_utc,
                lang=eff_lang,
                advice=adv_q,
                display_currency=eff_disp_ccy_q,
                browser_verification_plan=payload.get("browser_verification_plan") if isinstance(payload, dict) else None,
                config=cfg,
            )
        ics_export_dir = Path(args.export_ics_dir).resolve() if getattr(args, "export_ics_dir", None) else None
        ics_res_q: dict[str, Any] | None = None
        if ics_export_dir is not None and ranked:
            from ics_exporter import export_itinerary_ics_from_ledger, sanitize_filename_token

            safe_tk_q = sanitize_filename_token(task_key, "query")
            ics_res_q = export_itinerary_ics_from_ledger(
                conn,
                task_key=task_key,
                route_label=str(cfg.get("route_label") or task_key),
                output_path=ics_export_dir / f"{safe_tk_q}_top1.ics",
                run_id=run_id,
                lang=eff_lang,
            )
        brief_text = _render_brief_from_conn(
            conn, cfg=cfg, task_key=task_key, run_id=run_id, exports_dir=export_dir,
            is_ephemeral_query=True, lang=eff_lang, display_currency=eff_disp_ccy_q,
        )
        if html_res_q is not None:
            hp = Path(html_res_q["html_path"]).resolve()
            brief_text += f"\n{'HTML Dashboard' if eff_lang == 'en' else '交互看板'}  [{hp.name}]({hp.as_uri()}) | [File Preview](sidecar://file-preview/viewer/?auto_open=false)"
        if ics_res_q is not None:
            ip = Path(ics_res_q["ics_path"]).resolve()
            brief_text += f"\n{'Calendar (.ics)' if eff_lang == 'en' else '日历导出(.ics)'}  [{ip.name}]({ip.as_uri()})"
    finally:
        conn.close()
    print(brief_text)
    return 0 if export_ok else 2


def _extract_target_dep_dates(cfg: dict[str, Any]) -> list[str]:
    """Expand outbound leg departure_windows into YYYY-MM-DD date list for ±3d flex-date savings comparison."""
    from datetime import date, timedelta

    dates: list[str] = []
    legs = cfg.get("legs") or []
    if not legs:
        return dates
    for win in (legs[0].get("departure_windows") or []):
        s_raw = str(win.get("start") or "")[:10]
        e_raw = str(win.get("end") or "")[:10]
        if not s_raw:
            continue
        try:
            d0 = date.fromisoformat(s_raw)
            d1 = date.fromisoformat(e_raw) if e_raw else d0
            if not win.get("include_end", False) and str(win.get("end") or "").endswith("T00:00:00") and d1 > d0:
                d1 -= timedelta(days=1)
            cur = d0
            while cur <= d1 and len(dates) < 31:
                iso = cur.isoformat()
                if iso not in dates:
                    dates.append(iso)
                cur += timedelta(days=1)
        except ValueError:
            continue
    return dates


def _resolve_lang(args: argparse.Namespace, cfg: dict[str, Any] | None = None) -> str:
    cli_lang = getattr(args, "lang", None)
    if cli_lang:
        return "en" if str(cli_lang).strip().lower() == "en" else "zh"
    cfg_lang = str((cfg or {}).get("language") or "").strip().lower()
    if cfg_lang.startswith("en"):
        return "en"
    return "zh"


def _compute_buy_advice_for_run(conn: Any, *, task_key: str, rs: Any, analytics: dict[str, Any]) -> dict[str, Any]:
    from search_engine import compute_buy_recommendation

    hist_rows = conn.execute(
        """
        SELECT lowest_cny FROM run_summary
        WHERE task_key = ? AND conditions_key = ? AND lowest_cny IS NOT NULL AND run_utc <= ?
        ORDER BY run_utc ASC
        """,
        (task_key, str(rs["conditions_key"]), str(rs["run_utc"])),
    ).fetchall()
    recent = [str(r["lowest_cny"]) for r in hist_rows[-5:] if r["lowest_cny"]]
    h_stats = {
        "percentile": analytics.get("percentile"),
        "sample_count": len(hist_rows),
        "distance_to_all_time_low_pct": analytics.get("dist_from_all_low_pct"),
    }
    return compute_buy_recommendation(
        current_lowest_cny=rs["lowest_cny"],
        days_remaining=rs["days_remaining"],
        history_stats=h_stats,
        recent_prices_cny=recent,
        price_insights=analytics.get("price_insights") if isinstance(analytics.get("price_insights"), dict) else None,
    )


def _render_brief_from_conn(
    conn: Any,
    *,
    cfg: dict[str, Any],
    task_key: str,
    run_id: str | None = None,
    exports_dir: Path | None = None,
    is_ephemeral_query: bool = False,
    lang: str = "zh",
    display_currency: str = "CNY",
) -> str:
    from datetime import datetime, timezone
    from decimal import Decimal
    from urllib.parse import quote as url_quote

    from fx_engine import FxRate
    from ledger_db import get_prior_source_reference
    from ranking_engine import (
        _cc_label,
        _schengen_countries,
        describe_itinerary_structure,
        format_display_money,
        localize_cny_text_to_currency,
        localize_structure_text,
        localize_visa_note,
        resolve_display_currency,
    )
    from time_gate import _zone, coerce_code_list

    norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
    is_en = norm_lang == "en"
    _st = (lambda s: localize_structure_text(s, "en")) if is_en else (lambda s: s)
    _vn = (lambda s: localize_visa_note(s, "en")) if is_en else (lambda s: s)

    if run_id:
        rs = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
    else:
        rs = conn.execute(
            "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (task_key,)
        ).fetchone()
    if rs is None:
        raise ValueError("No runs found in ledger")
    rid = str(rs["run_id"])
    fx_rows_all = conn.execute("SELECT * FROM fx_snapshots WHERE run_id = ?", (rid,)).fetchall()
    fx_brief_map: dict[str, FxRate] = {}
    for fr in fx_rows_all:
        ck = str(fr["currency"] or "").strip().upper()
        if ck:
            fx_brief_map[ck] = FxRate(
                currency=ck,
                rate_to_cny=str(fr["rate_to_cny"]),
                source_name=str(fr["source_name"] or ""),
                source_url=str(fr["source_url"] or ""),
                quote_unit=str(fr["quote_unit"] or "1"),
                quote_direction=str(fr["quote_direction"] or ""),
                data_date=str(fr["data_date"] or ""),
                published_at=str(fr["published_at"] or ""),
                fetched_at_utc=str(fr["fetched_at_utc"] or ""),
                conversion_path=str(fr["conversion_path"] or ""),
                raw_value=str(fr["raw_value"] or ""),
                fallback_reason=str(fr["fallback_reason"] or ""),
            )
    eff_ccy, _, _ = resolve_display_currency(display_currency, fx_brief_map)

    def _fmt_m(cny_val: Any) -> str:
        if cny_val is None or cny_val == "":
            return "N/A" if is_en else "暂无"
        if eff_ccy == "CNY":
            return f"¥{cny_val}"
        return format_display_money(cny_val, eff_ccy, fx_brief_map, decimals=2)

    def _fmt_delta_m(cny_delta: Any) -> str:
        if cny_delta is None or cny_delta == "":
            return "N/A"
        try:
            d_dec = Decimal(str(cny_delta))
        except Exception:
            return str(cny_delta)
        if eff_ccy == "CNY":
            return str(cny_delta)
        sign = "-" if d_dec < 0 else ("+" if d_dec > 0 else "")
        return f"{sign}{format_display_money(abs(d_dec), eff_ccy, fx_brief_map, decimals=2)}"

    def _cny_txt_b(s: str) -> str:
        return localize_cny_text_to_currency(s, eff_ccy, fx_brief_map) if eff_ccy != "CNY" else s
    main_rank_mode = str(rs["rank_mode"] or cfg.get("rank_mode") or "ITINERARY_TOP10").upper()
    tops = conn.execute(
        "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = ? ORDER BY rank_num ASC",
        (rid, main_rank_mode),
    ).fetchall()
    zero_transit_tops = conn.execute(
        "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = 'ZERO_TRANSIT_TOP5' ORDER BY rank_num ASC",
        (rid,),
    ).fetchall()
    checked_bag_tops = conn.execute(
        "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = 'CHECKED_BAG_TOP5' ORDER BY rank_num ASC",
        (rid,),
    ).fetchall()
    city_best_tops = conn.execute(
        "SELECT * FROM top_history WHERE run_id = ? AND rank_mode = 'CITY_BEST_TOP10' ORDER BY rank_num ASC",
        (rid,),
    ).fetchall()
    ov = conn.execute("SELECT * FROM overview WHERE task_key = ?", (task_key,)).fetchone()
    covs = conn.execute("SELECT * FROM coverage_anomalies WHERE run_id = ? ORDER BY source, unit_key", (rid,)).fetchall()
    fxs = conn.execute("SELECT * FROM fx_snapshots WHERE run_id = ? AND currency != 'CNY' ORDER BY currency", (rid,)).fetchall()
    alt_order_expr = (
        "COALESCE(NULLIF(executable_known_cny, ''), NULLIF(ticket_total_cny, ''), '9999999')"
        if str(rs["price_basis"] or "TICKET_TOTAL").upper() == "EXECUTABLE_TOTAL"
        else "COALESCE(NULLIF(ticket_total_cny, ''), '9999999')"
    )
    visa_alts = conn.execute(
        f"SELECT itinerary_id, seller_summary, ticket_total_cny, executable_known_cny, fare_class, elimination_reason, alt_tag "
        f"FROM candidate_quotes WHERE run_id = ? AND eligible = 0 AND COALESCE(alt_tag, '') != '' "
        f"ORDER BY CAST({alt_order_expr} AS REAL) ASC",
        (rid,),
    ).fetchall()
    triggered_rems = conn.execute(
        """
        SELECT threshold FROM reminders
        WHERE task_key = ? AND status = 'SENT' AND (delivery_ref = ? OR sent_utc = ?)
        ORDER BY threshold ASC
        """,
        (task_key, rid, rs["run_utc"]),
    ).fetchall()

    # 24h cycle cumulative deduplicated progress (strictly <= rs['run_utc'], zero future leakage)
    run_dt = datetime.fromisoformat(str(rs["run_utc"]).replace("Z", "+00:00"))
    explicit_cov_cid = next((str(c["cycle_id"]) for c in covs if str(c["cycle_id"] or "").strip()), "")
    active_cycle_id, is_auto_day = _resolve_active_cycle_id(cfg, run_dt, explicit_cycle_id=explicit_cov_cid or None)
    sched_tz = str((cfg.get("schedule") or {}).get("tz") or "Asia/Shanghai")

    if not is_auto_day:
        done_rows = conn.execute(
            """
            SELECT DISTINCT ca.unit_key
            FROM coverage_anomalies ca
            JOIN run_summary rsum ON rsum.run_id = ca.run_id
            WHERE rsum.task_key = ? AND ca.cycle_id = ? AND ca.planned = 1
              AND rsum.run_utc <= ? AND ca.status IN ('PRICED','NO_FARE','OK')
            """,
            (task_key, active_cycle_id, str(rs["run_utc"])),
        ).fetchall()
        seen_rows = conn.execute(
            """
            SELECT DISTINCT ca.unit_key
            FROM coverage_anomalies ca
            JOIN run_summary rsum ON rsum.run_id = ca.run_id
            WHERE rsum.task_key = ? AND ca.cycle_id = ? AND ca.planned = 1
              AND rsum.run_utc <= ?
            """,
            (task_key, active_cycle_id, str(rs["run_utc"])),
        ).fetchall()
    else:
        local_dt = run_dt.astimezone(_zone(sched_tz))
        day_start_utc = local_dt.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(timespec="seconds")
        done_rows = conn.execute(
            """
            SELECT DISTINCT ca.unit_key
            FROM coverage_anomalies ca
            JOIN run_summary rsum ON rsum.run_id = ca.run_id
            WHERE rsum.task_key = ? AND ca.planned = 1
              AND rsum.run_utc >= ? AND rsum.run_utc <= ?
              AND ca.status IN ('PRICED','NO_FARE','OK')
            """,
            (task_key, day_start_utc, str(rs["run_utc"])),
        ).fetchall()
        seen_rows = conn.execute(
            """
            SELECT DISTINCT ca.unit_key
            FROM coverage_anomalies ca
            JOIN run_summary rsum ON rsum.run_id = ca.run_id
            WHERE rsum.task_key = ? AND ca.planned = 1
              AND rsum.run_utc >= ? AND rsum.run_utc <= ?
            """,
            (task_key, day_start_utc, str(rs["run_utc"])),
        ).fetchall()
    done_unit_keys = {str(r["unit_key"]) for r in done_rows}
    seen_unit_keys = {str(r["unit_key"]) for r in seen_rows}

    # Reconcile regional vs per-airport L1 BASE coverage pool granularity (ignoring L3 single-airport verification units)
    leg0_dest = str((cfg.get("legs") or [{}])[0].get("destination") or "").strip().upper()
    dest_airports_set = {str(a).strip().upper() for a in ((cfg.get("airport_pool") or {}).get("destination_airports") or [])}
    l1_src_set = {str(s).strip() for s in ((cfg.get("sources") or {}).get("l1_primary") or ["Google_Flights", "Trip.com"])}
    seen_l1_dest_scopes = {
        parts[3].strip().upper()
        for uk in seen_unit_keys
        for parts in [uk.split("|")]
        if len(parts) >= 4 and parts[0].strip() in l1_src_set and parts[1].strip().upper() == "BASE"
    }
    is_region_scan = bool(
        dest_airports_set and leg0_dest and (leg0_dest in seen_l1_dest_scopes) and not (seen_l1_dest_scopes & dest_airports_set)
    )
    cfg_pool_units, _ = _build_coverage_units_from_config(cfg, force_region_granularity=is_region_scan)
    cyc_done = len(done_unit_keys)
    cyc_pool = len(set(cfg_pool_units) | seen_unit_keys) if (cfg_pool_units or seen_unit_keys) else 0

    planned_covs = [c for c in covs if int(c["planned"]) == 1]
    _ok_cov_st = ("PRICED", "NO_FARE", "OK")
    _blk_cov_st = (
        "BLOCKED_BY_CAPTCHA",
        "BLOCKED_BY_WAF",
        "BLOCKED_BY_ACCESS_DENIED",
        "BLOCKED_BY_LOGIN_WALL",
        "LOGIN_WALL",
        "RATE_LIMITED",
        "TIMEOUT_RETRY_EXHAUSTED",
        "FAILED",
    )
    blocked_covs = [c for c in planned_covs if str(c["status"] or "").upper() in _blk_cov_st]
    gap_covs = [c for c in planned_covs if str(c["status"] or "").upper() not in _ok_cov_st]
    prior_refs = (
        get_prior_source_reference(
            conn,
            current_run_id=rid,
            current_run_utc=str(rs["run_utc"]),
            conditions_key=str(rs["conditions_key"]),
            price_basis=str(rs["price_basis"]),
            blocked_sources=[str(c["source"]) for c in blocked_covs],
        )
        if blocked_covs
        else []
    )
    analytics = json.loads(rs["analytics_json"] or "{}")

    lines: list[str] = []
    d_rem = rs["days_remaining"]
    if triggered_rems:
        t_hit = int(triggered_rems[0]["threshold"])
        if is_en:
            lines.append(f"[Booking Reminder] {d_rem} days left (inside {t_hit}-day window) — verify checkout totals and book soon.")
        else:
            rem_copy = {
                45: f"【购票节点提醒】距出发还有 {d_rem} 天，已进入 45 天内。请尽快确认行程、行李和证件，合适就尽快买票。",
                30: f"【购票节点提醒】距出发还有 {d_rem} 天，已进入 30 天内。请优先复核最低价和可接受的备选，尽快买票。",
                25: f"【购票节点提醒】距出发还有 {d_rem} 天，已进入 25 天内。请尽快核实最终支付价和衔接，尽快完成购票。",
            }.get(t_hit, f"【购票节点提醒】距出发还有 {d_rem} 天，已进入 {t_hit} 天内，请尽快核价买票。")
            lines.append(rem_copy)
    for hit in analytics.get("price_trigger_hits") or []:
        if is_en:
            lines.append(f"[Target Price Hit] {hit['label']}: current lowest {_fmt_m(hit['current_cny'])} <= target {_fmt_m(hit['threshold_cny'])}.")
        else:
            lines.append(f"【目标价触发】{hit['label']}：本轮最低 {_fmt_m(hit['current_cny'])} ≤ 目标 {_fmt_m(hit['threshold_cny'])}。")
    if not is_ephemeral_query and str(cfg.get("task_state") or "ACTIVE").upper() == "STOPPED":
        lines.append(
            "[Monitor Stopped & Archived] State is STOPPED; automated checks halted and full ledger preserved."
            if is_en
            else "【任务已停止归档】本任务当前状态为 STOPPED，已停止自动查票并完整保留历史账本。"
        )
    if is_ephemeral_query:
        lines.append(
            "[One-Shot Search] Stateless query only — no recurring schedule or ledger created."
            if is_en
            else "【单次查询】本次为单次查询，未建立定时任务与长期账本。"
        )

    route_label = str(cfg.get("route_label") or task_key)
    price_basis = str(rs["price_basis"] or "TICKET_TOTAL").upper()
    is_exec_basis = price_basis == "EXECUTABLE_TOTAL"
    eff_mode_b = _resolve_search_mode(None, cfg, analytics)
    mode_lbl_b = _format_search_mode_label(eff_mode_b, is_en)
    ccy_hdr = (f" | {eff_ccy}" if is_en else f"｜{eff_ccy}") if eff_ccy != "CNY" else ""
    if is_en:
        lines.append(f"Flight Deals | {rs['beijing_time']} | {route_label} | {rs['rank_mode']} | {mode_lbl_b}{ccy_hdr} | Flight Monitor")
    else:
        lines.append(f"航班比价｜{rs['beijing_time']}｜{route_label}｜{rs['rank_mode']}｜{mode_lbl_b}{ccy_hdr}｜Antigravity")
    mom = analytics.get("mom_scope") or {}
    mom_inter = analytics.get("mom_intersection") or {}
    if mom.get("comparable"):
        mom_txt = f"{_fmt_delta_m(mom['delta_cny'])} ({mom['delta_pct']}%)"
    elif mom_inter.get("comparable"):
        mom_txt = (
            f"Full N/A ({mom.get('reason', 'scope changed')}); Overlap({mom_inter.get('intersection_size', 0)}) {_fmt_delta_m(mom_inter['delta_cny'])} ({mom_inter['delta_pct']}%)"
            if is_en
            else f"全范围N/A（{mom.get('reason', '范围变化')}）；共同范围({mom_inter.get('intersection_size', 0)}项) {_fmt_delta_m(mom_inter['delta_cny'])} ({mom_inter['delta_pct']}%)"
        )
    else:
        mom_txt = f"N/A ({mom.get('reason', 'no prior comparable run')})" if is_en else f"N/A（{mom.get('reason', '无可比上轮')}）"
    low_disp = _fmt_m(rs["lowest_cny"])
    bc_disp = _fmt_m(rs["booking_checked_lowest_cny"])
    if is_en:
        lines.append(f"Lowest Found {low_disp} | vs Prior {mom_txt} | Checkout-Verified Lowest {bc_disp}")
    else:
        lines.append(f"本轮已查最低 {low_disp}｜上轮 {mom_txt}｜预订页已核最低 {bc_disp}")
    if tops:
        top5_slice = tops[:5]
        dual_cnt = sum(1 for r in top5_slice if "双源认证" in str(r["direct_airline_note"] or ""))
        single_cnt = len(top5_slice) - dual_cnt
        phantom_cnt = sum(1 for r in top5_slice if "疑似幽灵缓存价" in str(r["direct_airline_note"] or ""))
        extreme_l3_cnt = sum(1 for r in top5_slice if "极端跨源低价" in str(r["direct_airline_note"] or ""))
        if is_en:
            warn_s = " — cross-check single-source fares on Trip.com / Google Flights (browser)" if single_cnt > 0 else f" — all TOP{len(top5_slice)} cross-verified"
            lines.append(f"Dual-Source Check  {dual_cnt}/{len(top5_slice)} of TOP{len(top5_slice)} verified across >=2 sources{warn_s}")
            if phantom_cnt > 0:
                thr_disp = _fmt_m("1500")
                lines.append(f"Phantom-Fare Alert  ⚠ {phantom_cnt} TOP{len(top5_slice)} fare(s) show extreme outlier spread (>=35% & >={thr_disp} below peers) — prioritize L3 checkout verification before trusting!")
            if extreme_l3_cnt > 0:
                lines.append(f"Cross-Source Spread  ⚠ {extreme_l3_cnt} TOP{len(top5_slice)} fare(s) held steady at L3 checkout yet remain >=35% below peer OTAs — monitor airline live ticketing!")
        else:
            warn_s = "（存在单源报价，建议由浏览器补查 Trip.com / Google Flights 交叉核价压低溢价）" if single_cnt > 0 else "（TOP 方案均已双源交叉核价）"
            lines.append(f"双源交叉认证  TOP{len(top5_slice)} 中 {dual_cnt}/{len(top5_slice)} 条已通过 ≥2 源交叉认证{warn_s}")
            if phantom_cnt > 0:
                thr_disp = _fmt_m("1500")
                lines.append(f"幽灵价预警  ⚠ TOP{len(top5_slice)} 中有 {phantom_cnt} 条报价较他源异常偏低（≥35% 且差价 ≥{thr_disp}），禁直接采信，请优先由浏览器 L3 结账页验真！")
            if extreme_l3_cnt > 0:
                lines.append(f"跨源极端低价提示  ⚠ TOP{len(top5_slice)} 中有 {extreme_l3_cnt} 条方案 L3 结账前实核未跳价但仍较他源低 ≥35%，请留意航司实时验舱出票风险！")

    mc_b = analytics.get("mode_comparison") if isinstance(analytics.get("mode_comparison"), dict) else None
    if mc_b:
        mc_bits_b: list[str] = []
        for k_cny, lbl_e, lbl_z in (
            ("rule_a_lowest_cny", "Rule A (Browser-Only)", "规则A(纯浏览器)"),
            ("rule_b_lowest_cny", "Rule B (Hybrid)", "规则B(混合)"),
            ("rule_b_l3_lowest_cny", "L3 Checkout Verified", "双段L3实核"),
        ):
            raw_mc_v = mc_b.get(k_cny)
            if raw_mc_v is not None and str(raw_mc_v).strip() != "":
                mc_bits_b.append(f"{lbl_e if is_en else lbl_z} {_fmt_m(raw_mc_v)}")
        if mc_b.get("rule_a_hubs") is not None and mc_b.get("rule_b_hubs") is not None:
            mc_bits_b.append(
                f"Hubs A {mc_b['rule_a_hubs']} vs B {mc_b['rule_b_hubs']}"
                if is_en
                else f"覆盖枢纽 A {mc_b['rule_a_hubs']}城 vs B {mc_b['rule_b_hubs']}城"
            )
        if mc_b.get("phantom_busted_count"):
            mc_bits_b.append(
                f"Phantom busted: {mc_b['phantom_busted_count']}"
                if is_en
                else f"L3击穿幽灵价 {mc_b['phantom_busted_count']}条"
            )
        verd_b = str((mc_b.get("verdict_en") if is_en else mc_b.get("verdict_zh")) or "").strip()
        if verd_b:
            mc_bits_b.append(_cny_txt_b(verd_b))
        if mc_bits_b:
            if is_en:
                lines.append("Mode A vs B Check  " + " | ".join(mc_bits_b))
            else:
                lines.append("双模式对照(A vs B)  " + "｜".join(mc_bits_b))

    drift_b = analytics.get("upstream_drift_alerts")
    if isinstance(drift_b, list) and drift_b:
        d_msgs: list[str] = []
        for da in drift_b[:5]:
            if isinstance(da, dict):
                txt_d = str((da.get("message_en") if is_en else da.get("message_zh")) or da.get("detail") or "").strip()
                if txt_d:
                    d_msgs.append(txt_d)
        if d_msgs:
            if is_en:
                lines.append(
                    "Upstream API Notice  ⚠ Detected upstream interface change(s) during search: "
                    + " ; ".join(d_msgs)
                    + " — please confirm whether you would like to review and update (no code is modified without your approval)."
                )
            else:
                lines.append(
                    "上游接口变动提醒  ⚠ 本次查票中顺带发现接口变化："
                    + "；".join(d_msgs)
                    + " —— 请确认是否需要为您核查并更新适配（未获明确确认绝不擅自改代码）。"
                )

    uv_cfg = cfg.get("user_visas") if isinstance(cfg.get("user_visas"), dict) else {}
    raw_pp = uv_cfg.get("passport") if uv_cfg.get("passport") is not None else (
        uv_cfg.get("passports") if uv_cfg.get("passports") is not None else cfg.get("passport_country")
    )
    pp_list = coerce_code_list(raw_pp)
    held_list = coerce_code_list(uv_cfg.get("held"))
    raw_unsup_list = list(
        dict.fromkeys(
            coerce_code_list(uv_cfg.get("unsupported"))
            + coerce_code_list(cfg.get("excluded_transit_countries"))
        )
    )
    excl_ap_list = list(
        dict.fromkeys(
            str(a).strip().upper()
            for a in (cfg.get("excluded_transit_airports") or [])
            if str(a).strip()
        )
    )
    if pp_list or held_list or raw_unsup_list or excl_ap_list:
        pp_eff = pp_list or ["CN"]
        sch_set = _schengen_countries()
        eff_held = set(held_list)
        for p_cc in pp_eff:
            eff_held.add(p_cc)
            if p_cc in sch_set:
                eff_held.add("SCHENGEN")
                eff_held |= sch_set
        if "US" in eff_held:
            eff_held.add("PR")
        if "SCHENGEN" in eff_held:
            eff_held |= sch_set
        unsup_list = [u for u in raw_unsup_list if u not in eff_held]
        v_pol = str(cfg.get("visa_policy") or "ANNOTATE_ONLY").upper()
        if is_en:
            pp_disp = "/".join(pp_eff)
            held_disp = ", ".join(held_list) if held_list else "None"
            parts_doc = [f"Traveler Docs: Passport {pp_disp}", f"Held Visas: {held_disp}"]
            avoid_en = list(unsup_list) + [f"Airport:{a}" for a in excl_ap_list]
            if avoid_en:
                parts_doc.append("Avoid/Unheld: " + ", ".join(avoid_en))
            parts_doc.append(f"Policy: {v_pol}")
            lines.append(" | ".join(parts_doc))
        else:
            pp_disp = "/".join(_cc_label(p) or p for p in pp_eff) + "护照"
            held_disp = "、".join(_cc_label(v) or v for v in held_list) if held_list else "无/未填"
            parts_doc = [f"证件口径：{pp_disp}", f"已有签证：{held_disp}"]
            avoid_zh = [_cc_label(u) or u for u in unsup_list] + [f"机场:{a}" for a in excl_ap_list]
            if avoid_zh:
                parts_doc.append("未持/避开：" + "、".join(avoid_zh))
            parts_doc.append(f"策略：{v_pol}")
            lines.append("｜".join(parts_doc))

    # Deterministic Booking-Timing Advisor (SQLite history + Google Price Insights + D)
    advice = _compute_buy_advice_for_run(conn, task_key=task_key, rs=rs, analytics=analytics)
    if advice.get("action") and advice["action"] != "INSUFFICIENT_DATA":
        if is_en:
            lines.append(f"Booking Advice: [{advice['action']} · {advice['confidence']}] {advice['reason_en']}")
        else:
            lines.append(f"购票时机建议：[{advice['action']}·{advice['confidence']}] {advice['reason_zh']}")
    flex_tip = analytics.get("flex_date_savings") if isinstance(analytics.get("flex_date_savings"), dict) else None
    if flex_tip:
        lines.append(_cny_txt_b(str(flex_tip.get("tip_en") if is_en else flex_tip.get("tip_zh") or "")))
    lines.append("")

    best_exec_rank = None
    best_exec_val = None
    best_play_rank = None
    best_play_mins = -1
    best_play_diff = None
    top1_val = Decimal(tops[0]["total_cny"]) if tops else None

    for r in tops:
        chg = json.loads(r["same_itinerary_change_json"] or "{}")
        chg_s = chg.get("status", "N/A")
        if chg_s == "MATCHED":
            chg_s = f"{_fmt_delta_m(chg.get('delta_cny'))} ({chg.get('delta_pct')}%)"
            if chg.get("price_effect_cny") is not None and chg.get("fx_effect_cny") is not None:
                pe_s = _fmt_delta_m(chg["price_effect_cny"])
                fe_s = _fmt_delta_m(chg["fx_effect_cny"])
                if is_en:
                    if chg.get("extras_effect_cny") is not None:
                        ee_s = _fmt_delta_m(chg["extras_effect_cny"])
                        chg_s += f" [fare {pe_s}/FX {fe_s}/extras {ee_s}]"
                    else:
                        chg_s += f" [fare {pe_s}/FX {fe_s}]"
                else:
                    if chg.get("extras_effect_cny") is not None:
                        ee_s = _fmt_delta_m(chg["extras_effect_cny"])
                        chg_s += f" [原币{pe_s}/汇率{fe_s}/额外费{ee_s}]"
                    else:
                        chg_s += f" [原币{pe_s}/汇率{fe_s}]"
        if is_exec_basis and r["executable_known_cny"] and r["executable_known_cny"] != r["total_cny"]:
            price_hdr = f"{_fmt_m(r['executable_known_cny'])} ({'tickets' if is_en else '机票'} {_fmt_m(r['total_cny'])})"
        else:
            price_hdr = _fmt_m(r["total_cny"])
        legs = json.loads(r["legs_json"])
        tks = json.loads(r["tickets_json"])
        desc = describe_itinerary_structure(legs, tks, purchase_structure=str(r["purchase_structure"] or ""))
        sep = " | " if is_en else "｜"
        lines.append(
            f"TOP{r['rank_num']}  {price_hdr}  {chg_s}  {r['effective_tier']}({r['seller_type_summary']})"
            f"{sep}{_st(desc['route_overview'])}{sep}{_st(desc['ticket_structure_summary'])}"
        )
        if desc["outbound_detail_text"]:
            out_label = ("One-Way" if len(legs) == 1 else "Outbound") if is_en else ("单程" if len(legs) == 1 else "去程")
            lines.append(f"{out_label}  " + " ; ".join(_st(line.strip()) for line in desc["outbound_detail_text"].splitlines()))
        if desc["inbound_detail_text"]:
            in_lbl = "Return" if is_en else "返程"
            lines.append(f"{in_lbl}  " + " ; ".join(_st(line.strip()) for line in desc["inbound_detail_text"].splitlines()))
        if desc["other_legs_detail_text"]:
            ot_lbl = "Extra" if is_en else "其余段"
            lines.append(f"{ot_lbl}  " + " ; ".join(_st(line.strip()) for line in desc["other_legs_detail_text"].splitlines()))
        no_url_lbl = "no direct link" if is_en else "无直链"
        src_parts = [f"{t.get('seller')} {t.get('currency')} {t.get('orig_sum') or t.get('price_orig')} ({t.get('booking_url') or no_url_lbl})" for t in tks]
        meta_bits: list[str] = []
        bags = [_st(str(t.get("baggage_summary") or "").strip()) for t in tks if t.get("baggage_summary")]
        if bags:
            meta_bits.append(("Baggage: " if is_en else "行李: ") + " / ".join(dict.fromkeys(bags)))
        fclasses = [str(t.get("fare_class") or "").strip() for t in tks if t.get("fare_class")]
        if fclasses:
            meta_bits.append(("Fare: " if is_en else "票型: ") + " ; ".join(dict.fromkeys(fclasses)))
        t_notes = [str(t.get("note") or "").strip() for t in tks if t.get("note")]
        if t_notes:
            meta_bits.append(("Note: " if is_en else "备注: ") + " ; ".join(dict.fromkeys(t_notes)))
        visa_note_s = _vn(str((r["visa_note"] if "visa_note" in r.keys() else "") or "").strip())
        if visa_note_s:
            meta_bits.append(("Visa: " if is_en else "签证: ") + visa_note_s)
        unk_ex = json.loads(r["unknown_extras_json"] or "[]")
        if not is_exec_basis and r["executable_known_cny"] and r["executable_known_cny"] != r["total_cny"]:
            meta_bits.append((f"Incl. known extras {_fmt_m(r['executable_known_cny'])}" if is_en else f"含已知额外费 {_fmt_m(r['executable_known_cny'])}"))
        if unk_ex:
            meta_bits.append(("Unknown extras: " if is_en else "未知额外费: ") + ", ".join(unk_ex))
        if r["playable_minutes"]:
            meta_bits.append(f"Playable layover ~{r['playable_minutes']}m" if is_en else f"中转可玩约 {r['playable_minutes']} 分钟")
        if r["direct_airline_note"]:
            meta_bits.append(_cny_txt_b(_st(str(r["direct_airline_note"]))))
        extra_str = (sep + sep.join(meta_bits)) if meta_bits else ""
        lines.append(("Sources  " if is_en else "票源  ") + " ; ".join(src_parts) + extra_str)
        lines.append("")

        if r["executable_known_cny"]:
            ev_d = Decimal(r["executable_known_cny"])
            if not unk_ex and (best_exec_val is None or ev_d < best_exec_val):
                best_exec_val = ev_d
                best_exec_rank = r["rank_num"]
        if r["playable_minutes"] and int(r["playable_minutes"]) > best_play_mins:
            best_play_mins = int(r["playable_minutes"])
            best_play_rank = r["rank_num"]
            if top1_val is not None:
                best_play_diff = Decimal(r["total_cny"]) - top1_val

    if tops:
        cheapest_tk_row = min(tops, key=lambda x: (Decimal(x["total_cny"]), int(x["rank_num"])))
        if is_en:
            exec_txt = f"TOP{best_exec_rank} ({_fmt_m(best_exec_val)})" if best_exec_rank else "see details for pending extras"
            play_txt = f"TOP{best_play_rank} (~{best_play_mins}m, {'+' if (best_play_diff or 0) >= 0 else '-'}{_fmt_m(abs(best_play_diff or 0))})" if (best_play_rank is not None and best_play_diff is not None) else "None"
            lines.append(f"Lowest Ticket TOP{cheapest_tk_row['rank_num']} ({_fmt_m(cheapest_tk_row['total_cny'])}) | Lowest All-In {exec_txt} | Longest Stopover {play_txt}")
        else:
            exec_txt = f"TOP{best_exec_rank} ({_fmt_m(best_exec_val)})" if best_exec_rank else "含待核额外项见分票"
            if best_play_rank is not None and best_play_diff is not None:
                diff_str = f"+{_fmt_m(best_play_diff)}" if best_play_diff >= 0 else f"-{_fmt_m(abs(best_play_diff))}"
                play_txt = f"TOP{best_play_rank} (约{best_play_mins}分, {diff_str})"
            else:
                play_txt = "无"
            lines.append(
                f"最低机票 TOP{cheapest_tk_row['rank_num']} ({_fmt_m(cheapest_tk_row['total_cny'])})｜"
                f"必要开支计入后最省 {exec_txt}｜可玩时间最长 {play_txt}"
            )

    def _append_specialty_block(title: str, sp_rows: list[Any]) -> None:
        if not sp_rows:
            return
        sep_s = " | " if is_en else "｜"
        lines.append("")
        lines.append(f"[{title}]" if is_en else f"【{title}】")
        for sr in sp_rows:
            s_legs = json.loads(sr["legs_json"])
            s_tks = json.loads(sr["tickets_json"])
            s_desc = describe_itinerary_structure(s_legs, s_tks, purchase_structure=str(sr["purchase_structure"] or ""))
            s_bags = " / ".join(
                dict.fromkeys(_st(str(t.get("baggage_summary") or "").strip()) for t in s_tks if t.get("baggage_summary"))
            )
            s_visa = _vn(str((sr["visa_note"] if "visa_note" in sr.keys() else "") or "").strip())
            if is_exec_basis and sr["executable_known_cny"] and sr["executable_known_cny"] != sr["total_cny"]:
                s_price_hdr = f"{_fmt_m(sr['executable_known_cny'])} ({'tickets' if is_en else '机票'} {_fmt_m(sr['total_cny'])})"
            else:
                s_price_hdr = _fmt_m(sr["total_cny"])
            lines.append(
                f"  #{sr['rank_num']}  {s_price_hdr}  {sr['effective_tier']}({sr['seller_type_summary']})"
                f"{sep_s}{_st(s_desc['route_overview'])}{sep_s}{_st(s_desc['ticket_structure_summary'])}"
                + (f"{sep_s}{'Baggage: ' if is_en else '行李: '}{s_bags}" if s_bags else "")
                + (f"{sep_s}{'Visa: ' if is_en else '签证: '}{s_visa}" if s_visa else "")
            )
            if s_desc["outbound_detail_text"]:
                s_out_lbl = ("One-Way" if len(s_legs) == 1 else "Outbound") if is_en else ("单程" if len(s_legs) == 1 else "去程")
                lines.append(f"    {s_out_lbl}  " + " ; ".join(_st(x.strip()) for x in s_desc["outbound_detail_text"].splitlines()))
            if s_desc["inbound_detail_text"]:
                lines.append(f"    {'Return' if is_en else '返程'}  " + " ; ".join(_st(x.strip()) for x in s_desc["inbound_detail_text"].splitlines()))
            if s_desc["other_legs_detail_text"]:
                lines.append(f"    {'Extra' if is_en else '其余段'}  " + " ; ".join(_st(x.strip()) for x in s_desc["other_legs_detail_text"].splitlines()))
            if s_desc["booking_urls_text"]:
                b_urls = re.sub(r"(?m)^票(\d+)\(", r"Ticket \1(", s_desc["booking_urls_text"]) if is_en else s_desc["booking_urls_text"]
                lines.append(f"    {'Links' if is_en else '链接'}  " + " ; ".join(x.strip() for x in b_urls.splitlines()))

    _append_specialty_block("Specialty · Zero Transit-Visa TOP5" if is_en else "专题 · 零待核过境签最优 TOP5", zero_transit_tops)
    _append_specialty_block("Specialty · Checked-Baggage-Included TOP5" if is_en else "专题 · 含托运行李最优 TOP5", checked_bag_tops)
    _append_specialty_block("Specialty · Best by Airport TOP10 (Zero-Omission Diversity)" if is_en else "专题 · 分机场最优速览 TOP10（各枢纽最低价）", city_best_tops)

    if visa_alts:
        def _v_eff(v: Any) -> Any:
            if is_exec_basis and "executable_known_cny" in v.keys() and v["executable_known_cny"]:
                return v["executable_known_cny"]
            return v["ticket_total_cny"]

        alt_preview = " ; ".join(
            f"{v['seller_summary']} {_fmt_m(_v_eff(v)) if _v_eff(v) else 'N/A'} [{_vn(v['alt_tag'])}]"
            for v in visa_alts[:3]
        )
        if is_en:
            lines.append(f"Visa-Excluded Alternatives (not counted, {len(visa_alts)} total)  {alt_preview}")
        else:
            lines.append(f"签证剔除备选（不计入榜/数量，共 {len(visa_alts)} 条）  {alt_preview}")

    gw_sum = analytics.get("nearby_gateway_summary") if isinstance(analytics.get("nearby_gateway_summary"), list) else []
    if gw_sum:
        gw_parts: list[str] = []
        for g in gw_sum[:8]:
            if not isinstance(g, dict):
                continue
            gw_code = str(g.get("gateway") or "").strip().upper()
            lh = g.get("long_haul_best") if isinstance(g.get("long_haul_best"), dict) else None
            fd = g.get("feeder_best") if isinstance(g.get("feeder_best"), dict) else None
            comb = g.get("combined_flight_est_cny")
            if not gw_code:
                continue
            if comb is not None:
                c_disp = _fmt_m(comb)
                arr_s = "->" if is_en else "→"
                g_dir = str(g.get("direction") or "").strip().upper()
                is_origin_gw = (g_dir == "ORIGIN") or (
                    not g_dir
                    and bool(lh and str(lh.get("origin") or "").strip().upper() == gw_code and str(lh.get("dest") or "").strip().upper() not in ("", gw_code))
                )
                lh_bit = ""
                if lh and lh.get("approx_cny") is not None:
                    lh_o = str(lh.get("origin") or (gw_code if is_origin_gw else "")).strip().upper()
                    lh_d = str(lh.get("dest") or ("" if is_origin_gw else gw_code)).strip().upper()
                    lh_rt = f"{lh_o}{arr_s}{lh_d}" if (lh_o and lh_d) else gw_code
                    lh_bit = f"{lh_rt} {_fmt_m(lh['approx_cny'])}"
                fd_bit = ""
                if fd and fd.get("approx_cny") is not None:
                    fd_o = str(fd.get("origin") or ("" if is_origin_gw else gw_code)).strip().upper()
                    fd_d = str(fd.get("dest") or (gw_code if is_origin_gw else "")).strip().upper()
                    fd_rt = f"{fd_o}{arr_s}{fd_d}" if (fd_o and fd_d) else gw_code
                    fd_mode_tag = (
                        (" [HSR]" if is_en else " [高铁]")
                        if str(fd.get("mode") or "").strip().upper() == "HSR"
                        else ""
                    )
                    fd_bit = f"{fd_rt}{fd_mode_tag} {_fmt_m(fd['approx_cny'])}"
                detail_bits = [b for b in ((fd_bit, lh_bit) if is_origin_gw else (lh_bit, fd_bit)) if b]
                det_s = f" ({' + '.join(detail_bits)})" if detail_bits else ""
                unver_s = (
                    (" [unverified connection timing]" if is_en else " [⚠独立最低·需核对衔接时间]")
                    if g.get("connection_feasible") is False
                    else ""
                )
                gw_parts.append(
                    f"{gw_code} combined est {c_disp}{det_s}{unver_s}"
                    if is_en
                    else f"{gw_code} 联程+短驳估约 {c_disp}{det_s}{unver_s}"
                )
            elif lh and lh.get("approx_cny") is not None:
                gw_parts.append(f"{gw_code} {_fmt_m(lh['approx_cny'])}")
        if gw_parts:
            if is_en:
                lines.append("Nearby Gateways Ref  " + " | ".join(gw_parts))
            else:
                lines.append("周边门户参考  " + "｜".join(gw_parts))

    l7 = (analytics.get("low_7d") or {}).get("low_cny")
    l30 = (analytics.get("low_30d") or {}).get("low_cny")
    lall = (analytics.get("low_all") or {}).get("low_cny")
    pct = analytics.get("percentile")
    pct_txt = f"{pct}%" if pct is not None else "N/A"
    dist_val = analytics.get("dist_from_all_low_pct")
    dist_txt = f"{dist_val}%" if dist_val is not None else "N/A"
    if not is_ephemeral_query:
        l7_s = _fmt_m(l7) if l7 else "N/A"
        l30_s = _fmt_m(l30) if l30 else "N/A"
        lall_s = _fmt_m(lall) if lall else "N/A"
        if is_en:
            lines.append(
                f"Historical Lows  7d {l7_s} / 30d {l30_s} / All-Time {lall_s} | "
                f"vs Low {dist_txt} | Percentile {pct_txt} (prior samples {analytics.get('percentile_prior_samples', 0)})"
            )
        elif rs["is_manual"] and lall is None and rs["lowest_cny"]:
            lines.append(
                f"历史低价  首次手动轮参考 {_fmt_m(rs['lowest_cny'])}（未计入计划轮序列）｜"
                f"百分位 N/A（先验样本 {analytics.get('percentile_prior_samples', 0)}）"
            )
        else:
            lines.append(
                f"历史低价  7天 {l7_s} / 30天 {l30_s} / 本条件以来 {lall_s}｜"
                f"距低点 {dist_txt}｜百分位 {pct_txt}（先验样本 {analytics.get('percentile_prior_samples', 0)}）"
            )
    if gap_covs:
        gap_grouped: dict[tuple[str, str, str], int] = {}
        for c in gap_covs:
            g_src = str(c["source"])
            g_st = str(c["status"])
            g_msg = str(c["remediation"] or c["error_detail"] or ("none" if is_en else "无")).strip()
            gap_grouped[(g_src, g_st, g_msg)] = gap_grouped.get((g_src, g_st, g_msg), 0) + 1
        gap_parts: list[str] = []
        for (g_src, g_st, g_msg), cnt in gap_grouped.items():
            cnt_s = f" ×{cnt}" if cnt > 1 else ""
            gap_parts.append(f"{g_src}:{g_st}{cnt_s}({g_msg})")
        gap_txt = " ; ".join(gap_parts)
    else:
        gap_txt = "None" if is_en else "无"
    cyc_txt = (
        (f" | 24h {cyc_done}/{cyc_pool}" if is_en else f"｜24h累计 {cyc_done}/{cyc_pool}")
        if (not is_ephemeral_query and cyc_pool > 0)
        else ""
    )
    if is_en:
        lines.append(f"Coverage  Run {rs['coverage_completed']}/{rs['coverage_planned']} | L1 Overlap {rs['dual_intersection']}{cyc_txt} | Gaps {gap_txt}")
    else:
        lines.append(f"覆盖  本轮 {rs['coverage_completed']}/{rs['coverage_planned']}｜L1双源交集 {rs['dual_intersection']}{cyc_txt}｜受阻/缺口 {gap_txt}")
    if prior_refs:
        ref_txt = " ; ".join(
            f"{pr['source']} prior({pr['prev_beijing_time']}) {_fmt_m(pr['lowest_cny'])} [{pr['effective_tier']}]"
            if is_en
            else f"{pr['source']} 前轮({pr['prev_beijing_time']}) {_fmt_m(pr['lowest_cny'])} [{pr['effective_tier']}]"
            for pr in prior_refs
        )
        lines.append(("Blocked Source Prior Ref (unranked)  " if is_en else "受阻源前轮参考（不入本轮榜）  ") + ref_txt)

    src_stats: dict[str, dict[str, int]] = {}
    for c in planned_covs:
        s = str(c["source"])
        st = str(c["status"]).upper()
        d = src_stats.setdefault(s, {"ok": 0, "blocked": 0, "other": 0})
        if st in ("PRICED", "NO_FARE", "OK"):
            d["ok"] += 1
        elif st in ("BLOCKED_BY_CAPTCHA", "BLOCKED_BY_WAF", "BLOCKED_BY_ACCESS_DENIED", "BLOCKED_BY_LOGIN_WALL", "LOGIN_WALL", "RATE_LIMITED"):
            d["blocked"] += 1
        else:
            d["other"] += 1
    plat_parts: list[str] = []
    for k, v in src_stats.items():
        if is_en:
            plat_parts.append(f"{k}(ok:{v['ok']},blocked:{v['blocked']}" + (f",gap:{v['other']})" if v["other"] > 0 else ")"))
        elif v["other"] > 0:
            plat_parts.append(f"{k}(有效{v['ok']},受阻{v['blocked']},失败/缺口{v['other']})")
        else:
            plat_parts.append(f"{k}(有效{v['ok']},受阻{v['blocked']})")
    plat_txt = " / ".join(plat_parts) or ("None" if is_en else "无")
    fx_srcs = sorted({f"{r['source_name']}@{r['data_date']}" for r in fxs})
    fx_txt = ", ".join(fx_srcs) if fx_srcs else "CNY"
    if is_en:
        lines.append(f"Providers  {plat_txt} | FX {fx_txt}")
        lines.append(f"Status  {rs['exec_status']}·{rs['fare_status']} | New Flights {rs['new_flights_count']}, Quotes +{rs['added_quotes_count']} | Cloud Sync {rs['cloud_sync_status']}")
    else:
        lines.append(f"平台  {plat_txt}｜外币 {fx_txt}")
        lines.append(
            f"状态  {rs['exec_status']}·{rs['fare_status']}｜新发现 {rs['new_flights_count']} 个航班，追加 {rs['added_quotes_count']} 条有效报价｜"
            f"Sheets同步 {rs['cloud_sync_status']}"
        )
    excel_path_resolved: Path | None = None
    if exports_dir is not None and rs["excel_filename"] and int(rs["excel_verified"] or 0) == 1:
        cand = exports_dir / str(rs["excel_filename"])
        if cand.is_file():
            excel_path_resolved = cand
    elif not is_ephemeral_query and ov and ov["latest_excel_path"] and ov["last_run_id"] == rid and ov["latest_excel_verified_at"]:
        cand = Path(str(ov["latest_excel_path"]))
        if cand.is_file():
            excel_path_resolved = cand
    if excel_path_resolved is not None:
        url_p = excel_path_resolved.resolve().as_uri()
        if is_en:
            lines.append(f"Excel  [{excel_path_resolved.name}]({url_p}) | [File Preview](sidecar://file-preview/viewer/?auto_open=false)")
        else:
            lines.append(f"附件  [{excel_path_resolved.name}]({url_p}) ｜ [File Preview](sidecar://file-preview/viewer/?auto_open=false)")
    elif not is_ephemeral_query:
        lines.append(
            "Excel  No verified workbook yet for this run (run export-excel)"
            if is_en
            else "附件  本轮尚未生成已核验 Excel（请执行 export-excel）"
        )
    if not is_ephemeral_query:
        lines.append(f"{'Evidence' if is_en else '证据'}  evidence/{rid}/")
    return "\n".join(lines)


def cmd_compose_openjaw(args: argparse.Namespace) -> int:
    """Deterministically compose open-jaw itineraries from outbound_oneways + inbound_oneways JSON."""
    from ranking_engine import compose_open_jaw_itineraries

    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    composed = compose_open_jaw_itineraries(
        list(payload.get("outbound_oneways") or []),
        list(payload.get("inbound_oneways") or []),
        max_pairs=int(args.max_pairs),
    )
    out_obj = {"composed_count": len(composed), "itineraries": composed}
    if args.output:
        Path(args.output).write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"composed_count": len(composed), "output": args.output or "stdout"}, ensure_ascii=False, indent=2))
    return 0


def cmd_render_brief(args: argparse.Namespace) -> int:
    from ledger_db import connect_db

    if args.run_id:
        _validate_run_id(args.run_id)
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    eff_disp_ccy = _resolve_display_currency(args, cfg)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        text = _render_brief_from_conn(
            conn, cfg=cfg, task_key=args.task_key, run_id=args.run_id,
            exports_dir=tdir / "exports", lang=eff_lang, display_currency=eff_disp_ccy,
        )
    finally:
        conn.close()
    print(text)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    """Zero-API-key concurrent direct search (single pair OR multi-airport/region + open-jaw + RT blending + Smart DIY3) or Rule A browser-only plan."""
    from search_engine import build_browser_only_plan, expand_airport_spec, search_flights_concurrent, search_multi_airport
    from time_gate import normalize_search_mode

    norm_mode = normalize_search_mode(getattr(args, "search_mode", None))
    is_oj = bool(getattr(args, "open_jaw", False))
    use_diy3 = bool(getattr(args, "smart_diy3", False))
    exp_gw_both = bool(getattr(args, "expand_gateways", False))
    orig_expanded = expand_airport_spec(args.origin)
    dest_expanded = expand_airport_spec(args.destination)
    exp_gw = bool(getattr(args, "expand_origin_gateways", False)) or (exp_gw_both and len(orig_expanded) <= len(dest_expanded))
    exp_dest_gw = bool(getattr(args, "expand_dest_gateways", False)) or (exp_gw_both and len(dest_expanded) < len(orig_expanded))
    dep_end = getattr(args, "depart_end", None)
    ret_end = getattr(args, "return_end", None)
    per_day_opt = bool(getattr(args, "per_day", True))
    gf_curr_opt = getattr(args, "gf_currency", "auto")
    airlines = [a.strip().upper() for a in str(args.airlines or "").split(",") if a.strip()] or None
    checked_bags = max(0, min(2, int(getattr(args, "checked_bags", 0) or 0)))
    if norm_mode == "browser_only":
        res = build_browser_only_plan(
            origins=args.origin,
            destinations=args.destination,
            departure_date=args.depart,
            return_date=args.return_date,
            departure_date_end=dep_end,
            return_date_end=ret_end,
            departure_flex_days=int(args.flex_days),
            return_flex_days=int(args.flex_days) if args.return_date else 0,
            cabin=args.cabin,
            adults=int(args.adults),
            currency=args.currency,
            gf_currency=gf_curr_opt,
            depart_after_local=getattr(args, "depart_after", None),
            depart_after_tz=getattr(args, "depart_tz", None),
            arrive_before_local=getattr(args, "arrive_before", None),
            arrive_before_tz=getattr(args, "arrive_tz", None),
            max_stops=getattr(args, "max_stops", None),
            airlines=airlines,
            checked_bags=checked_bags,
            open_jaw=bool(is_oj or use_diy3),
            expand_origin_gateways_opt=exp_gw,
            expand_dest_gateways_opt=exp_dest_gw,
        )
        if args.output:
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    inc_rt = bool(getattr(args, "include_roundtrip", False)) or (
        is_oj and bool(args.return_date) and not bool(getattr(args, "no_include_roundtrip", False))
    )
    use_multi = (
        len(orig_expanded) > 1
        or len(dest_expanded) > 1
        or is_oj
        or use_diy3
        or exp_gw
        or exp_dest_gw
        or norm_mode == "dual_compare"
        or bool(dep_end)
        or bool(ret_end)
        or (per_day_opt and int(getattr(args, "flex_days", 0) or 0) > 0)
        or bool(getattr(args, "check_flex", False))
        or bool(getattr(args, "depart_after", None))
        or bool(getattr(args, "arrive_before", None))
    )
    if use_multi:
        res = search_multi_airport(
            args.origin,
            args.destination,
            args.depart,
            return_date=args.return_date,
            departure_date_end=dep_end,
            return_date_end=ret_end,
            per_day=per_day_opt,
            open_jaw=is_oj,
            include_roundtrip=inc_rt,
            max_roundtrip_hubs=getattr(args, "max_roundtrip_hubs", "16"),
            merge_city_inbound=not bool(getattr(args, "no_merge_city_inbound", False)),
            region_radar=not bool(getattr(args, "no_region_radar", False)),
            smart_diy3=use_diy3,
            expand_origin_gateways_opt=exp_gw,
            expand_dest_gateways_opt=exp_dest_gw,
            search_mode=norm_mode,
            checked_bags=checked_bags,
            depart_after_local=getattr(args, "depart_after", None),
            depart_after_tz=getattr(args, "depart_tz", None),
            arrive_before_local=getattr(args, "arrive_before", None),
            arrive_before_tz=getattr(args, "arrive_tz", None),
            providers=args.providers or "fast",
            cabin=args.cabin,
            adults=int(args.adults),
            currency=args.currency,
            gf_currency=gf_curr_opt,
            max_stops=args.max_stops,
            airlines=airlines,
            departure_flex_days=int(args.flex_days),
            return_flex_days=int(args.flex_days) if args.return_date else 0,
            max_concurrency=int(getattr(args, "max_concurrency", 6)),
            timeout=float(args.timeout),
            max_results_per_pair=int(args.limit),
            max_openjaw_pairs=int(getattr(args, "max_openjaw_pairs", 80)),
            check_flex=bool(getattr(args, "check_flex", False)),
        )
    else:
        res = search_flights_concurrent(
            orig_expanded[0] if orig_expanded else args.origin,
            dest_expanded[0] if dest_expanded else args.destination,
            args.depart,
            return_date=args.return_date,
            providers=args.providers or "fast",
            cabin=args.cabin,
            adults=int(args.adults),
            currency=args.currency,
            gf_currency=gf_curr_opt,
            max_stops=args.max_stops,
            airlines=airlines,
            departure_flex_days=int(args.flex_days),
            return_flex_days=int(args.flex_days) if args.return_date else 0,
            checked_bags=checked_bags,
            timeout=float(args.timeout),
            max_results_per_provider=int(args.limit),
        )
    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_calendar(args: argparse.Namespace) -> int:
    """Zero-API-key flexible multi-day price calendar sweep (Google CalendarGraph, Ryanair, Wizz Air)."""
    from search_engine import search_price_calendar

    airlines = [a.strip().upper() for a in str(args.airlines or "").split(",") if a.strip()] or None
    res = search_price_calendar(
        args.origin,
        args.destination,
        args.start_date,
        args.end_date,
        return_trip_days=args.trip_days,
        providers=args.providers,
        cabin=args.cabin,
        adults=int(args.adults),
        currency=args.currency,
        max_stops=args.max_stops,
        airlines=airlines,
        timeout=float(args.timeout),
    )
    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_buy_advice(args: argparse.Namespace) -> int:
    """Deterministic SQLite history + Google Price Insights booking-timing advisor."""
    from ledger_db import connect_db

    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        if args.run_id:
            _validate_run_id(args.run_id)
            rs = conn.execute("SELECT * FROM run_summary WHERE run_id = ?", (args.run_id,)).fetchone()
        else:
            rs = conn.execute(
                "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (args.task_key,)
            ).fetchone()
        if rs is None:
            raise ValueError(f"No runs recorded yet for monitor {args.task_key!r}")
        analytics = json.loads(rs["analytics_json"] or "{}")
        advice = _compute_buy_advice_for_run(conn, task_key=args.task_key, rs=rs, analytics=analytics)
        out = {
            "task_key": args.task_key,
            "run_id": rs["run_id"],
            "lang": eff_lang,
            "current_lowest_cny": rs["lowest_cny"],
            "booking_checked_lowest_cny": rs["booking_checked_lowest_cny"],
            "days_remaining": rs["days_remaining"],
            "low_7d_cny": (analytics.get("low_7d") or {}).get("low_cny"),
            "low_30d_cny": (analytics.get("low_30d") or {}).get("low_cny"),
            "low_all_cny": (analytics.get("low_all") or {}).get("low_cny"),
            "percentile": analytics.get("percentile"),
            "price_insights": analytics.get("price_insights"),
            "recommendation": advice,
            "summary": advice["reason_en"] if eff_lang == "en" else advice["reason_zh"],
        }
    finally:
        conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _validate_public_https_webhook(url: str) -> None:
    """Enforce HTTPS-only public webhook targets and reject localhost / private / link-local SSRF addresses."""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("Webhook URL must use https:// (plaintext http:// is rejected for security)")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Webhook URL is missing a valid hostname")
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"Webhook host {host!r} is blocked (loopback/internal domain)")

    def _check_ip(ip_str: str) -> None:
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            (not ip_obj.is_global)
            or ip_obj.is_multicast
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Webhook destination IP {ip_str} is non-public and blocked for SSRF safety")

    try:
        _check_ip(host)
        return
    except ValueError as ve:
        if "non-public" in str(ve):
            raise
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Unable to resolve webhook host {host!r}: {exc}") from exc
    if not infos:
        raise ValueError(f"Webhook host {host!r} resolved to no addresses")
    for info in infos:
        _check_ip(str(info[4][0]))


def cmd_notify(args: argparse.Namespace) -> int:
    """Send sanitized price-drop / status alert to an opt-in HTTPS webhook (generic/telegram/feishu/discord/bark)."""
    from ledger_db import connect_db
    from search_engine import _http_request
    from travel_bridge import sanitize_text

    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    eff_lang = _resolve_lang(args, cfg)
    is_en = eff_lang == "en"
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        rs = conn.execute(
            "SELECT * FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1", (args.task_key,)
        ).fetchone()
        if rs is None:
            raise ValueError(f"No runs recorded yet for monitor {args.task_key!r}")
        analytics = json.loads(rs["analytics_json"] or "{}")
        advice = _compute_buy_advice_for_run(conn, task_key=args.task_key, rs=rs, analytics=analytics)
        route_label = str(cfg.get("route_label") or args.task_key)
        low_txt = f"¥{rs['lowest_cny']}" if rs["lowest_cny"] else "N/A"
        bc_txt = f"¥{rs['booking_checked_lowest_cny']}" if rs["booking_checked_lowest_cny"] else "N/A"
        d_rem = rs["days_remaining"]
        d_en = str(d_rem) if d_rem is not None else "N/A"
        d_zh = f"{d_rem}天" if d_rem is not None else "N/A"
        if is_en:
            title = f"✈️ Flight Monitor · {route_label}"
            body = (
                f"Lowest: {low_txt} | Checkout-Verified: {bc_txt} | Days Out: {d_en}\n"
                f"Advice [{advice['action']}]: {advice['reason_en']}"
            )
        else:
            title = f"✈️ 机票监控提醒 · {route_label}"
            body = (
                f"当前最低：{low_txt}｜预订页已核：{bc_txt}｜距出发：{d_zh}\n"
                f"建议 [{advice['action']}]：{advice['reason_zh']}"
            )
        title = sanitize_text(title)
        body = sanitize_text(body)
    finally:
        conn.close()

    provider = str(args.provider or "generic").strip().lower()
    url = str(
        args.webhook_url
        or ((cfg.get("alerts") or {}).get("webhook_url") or "")
        or ((cfg.get("notification") or {}).get("webhook_url") or "")
    ).strip()
    if provider == "feishu":
        payload_obj: dict[str, Any] = {"msg_type": "text", "content": {"text": f"{title}\n{body}"}}
    elif provider == "discord":
        payload_obj = {"content": f"**{title}**\n{body}"}
    elif provider == "telegram":
        payload_obj = {"chat_id": str(args.chat_id or ""), "text": f"{title}\n{body}"}
    elif provider == "bark":
        payload_obj = {"title": title, "body": body}
    else:
        payload_obj = {
            "task_key": args.task_key,
            "title": title,
            "message": body,
            "lowest_cny": rs["lowest_cny"],
            "booking_checked_lowest_cny": rs["booking_checked_lowest_cny"],
            "advice": advice["action"],
        }

    if args.dry_run or not url:
        print(
            json.dumps(
                {"delivered": False, "dry_run": True, "provider": provider, "url_configured": bool(url), "payload": payload_obj},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if provider == "telegram" and not str(args.chat_id or "").strip():
        raise ValueError("--chat-id is required when sending live alerts with --provider telegram")
    _validate_public_https_webhook(url)
    st, resp_b, _ = _http_request(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload_obj, ensure_ascii=False).encode("utf-8"),
        timeout=12.0,
        follow_redirects=False,
    )
    ok = 200 <= st < 300
    print(
        json.dumps(
            {
                "delivered": ok,
                "status_code": st,
                "provider": provider,
                "response_preview": sanitize_text(resp_b.decode("utf-8", errors="replace")[:200]),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 2


def cmd_export_for_travel(args: argparse.Namespace) -> int:
    from ledger_db import connect_db
    from travel_bridge import export_itinerary_for_travel

    tdir = _task_dir(args.task_key)
    conn = connect_db(tdir / "ledger.sqlite")
    try:
        out = export_itinerary_for_travel(
            conn,
            itinerary_id=args.itinerary_id,
            run_id=args.run_id,
            status=args.status,
        )
    finally:
        conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _compress_image_ffmpeg(
    ffmpeg_bin: str,
    src: Path,
    tmp_out: Path,
    *,
    fmt: str,
    max_width: int,
    quality: int,
    orig_size: int,
) -> tuple[bool, str]:
    """Compress image with native ffmpeg; for WebP tries lossless fallback on small/flat PNGs."""
    import subprocess

    def _run_ff(cmd: list[str]) -> tuple[int, str]:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            return proc.returncode, (proc.stderr or "").strip()
        except Exception as exc:
            return 1, str(exc)

    if fmt == "webp":
        vf = f"scale='min({max_width},iw)':'min(16383,ih)':force_original_aspect_ratio=decrease"
        rc, err = _run_ff(
            [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src),
                "-frames:v", "1",
                "-vf", vf,
                "-c:v", "libwebp",
                "-q:v", str(quality),
                "-compression_level", "4",
                str(tmp_out),
            ]
        )
        lossy_size = tmp_out.stat().st_size if (rc == 0 and tmp_out.is_file()) else 0
        if rc != 0 and "unknown encoder" in err.lower():
            return False, f"MISSING_LIBWEBP:{err}"
        if lossy_size == 0 or lossy_size >= orig_size or orig_size <= 32768:
            tmp_ll = tmp_out.with_name(f".{src.stem}.fm_tmp_ll_{os.getpid()}.webp")
            try:
                rc_ll, err_ll = _run_ff(
                    [
                        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(src),
                        "-frames:v", "1",
                        "-vf", vf,
                        "-c:v", "libwebp",
                        "-lossless", "1",
                        "-compression_level", "6",
                        str(tmp_ll),
                    ]
                )
                ll_size = tmp_ll.stat().st_size if (rc_ll == 0 and tmp_ll.is_file()) else 0
                if ll_size > 0 and (lossy_size == 0 or ll_size < lossy_size):
                    os.replace(tmp_ll, tmp_out)
                    return True, ""
                if lossy_size > 0:
                    return True, ""
                return False, err_ll or err
            finally:
                if tmp_ll.exists():
                    try:
                        tmp_ll.unlink()
                    except OSError:
                        pass
        return lossy_size > 0, err

    # fmt == "jpg"
    qscale = max(2, min(31, round(31 - (quality / 100.0) * 29)))
    vf = f"scale='min({max_width},iw)':'min(65500,ih)':force_original_aspect_ratio=decrease,format=yuvj420p"
    rc, err = _run_ff(
        [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-frames:v", "1",
            "-vf", vf,
            "-qscale:v", str(qscale),
            str(tmp_out),
        ]
    )
    ok = rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0
    return ok, err


def _compress_image_powershell(
    ps_bin: str,
    src: Path,
    tmp_out: Path,
    *,
    max_width: int,
    quality: int,
) -> tuple[bool, str]:
    """Fallback zero-dependency JPEG compression via Windows .NET System.Drawing."""
    import subprocess

    ps_script = (
        "Add-Type -AssemblyName System.Drawing; "
        "$img = [System.Drawing.Image]::FromFile($env:FM_SRC); "
        "try { "
        "$w = $img.Width; $h = $img.Height; $maxW = [int]$env:FM_MAXW; "
        "if ($w -gt $maxW) { $nh = [Math]::Max(1, [int][Math]::Round($h * ($maxW / [double]$w))); $nw = $maxW } "
        "else { $nw = $w; $nh = $h }; "
        "$bmp = New-Object System.Drawing.Bitmap($nw, $nh); "
        "try { "
        "$g = [System.Drawing.Graphics]::FromImage($bmp); "
        "try { "
        "$g.Clear([System.Drawing.Color]::White); "
        "$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
        "$g.DrawImage($img, 0, 0, $nw, $nh) "
        "} finally { $g.Dispose() }; "
        "$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | "
        "Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1; "
        "$ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
        "$ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]$env:FM_QUAL); "
        "$bmp.Save($env:FM_DST, $codec, $ep) "
        "} finally { $bmp.Dispose() } "
        "} finally { $img.Dispose() }"
    )
    env = dict(
        os.environ,
        FM_SRC=str(src),
        FM_DST=str(tmp_out),
        FM_MAXW=str(max_width),
        FM_QUAL=str(quality),
    )
    try:
        proc = subprocess.run(
            [ps_bin, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:
        return False, str(exc)
    ok = proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0
    return ok, (proc.stderr or "").strip()


def cmd_compress_evidence(args: argparse.Namespace) -> int:
    """Zero-dependency L3 evidence screenshot compression (ffmpeg WebP / PowerShell System.Drawing JPEG) & retention."""
    import shutil

    target = Path(args.target_path)
    if not target.exists():
        raise FileNotFoundError(f"Evidence target not found: {target}")

    max_width = max(16, int(args.max_width))
    quality = max(1, min(100, int(args.quality)))
    req_fmt = str(args.fmt or "webp").strip().lower()
    in_place = bool(getattr(args, "in_place", False))
    keep_latest = getattr(args, "keep_latest", None)
    if keep_latest is not None:
        keep_latest = int(keep_latest)
        if keep_latest < 1:
            raise ValueError("--keep-latest must be >= 1")

    pruned: list[dict[str, Any]] = []
    skipped_protected_dirs: list[dict[str, str]] = []
    protected_dir_set: set[Path] = set()
    pruned_bytes = 0
    if target.is_dir() and keep_latest is not None:
        if _dir_is_project_root(target):
            skipped_protected_dirs.append({"path": str(target), "reason": "CONTAINS_PROJECT_OR_VCS_MARKER"})
            protected_dir_set.add(target.resolve())
        else:
            children = [p for p in target.iterdir() if not p.name.startswith(".")]
            prunable_dirs: list[Path] = []
            for p in children:
                if p.is_dir():
                    if _is_link_or_junction(p):
                        skipped_protected_dirs.append({"path": str(p), "reason": "SYMLINK_OR_JUNCTION"})
                        protected_dir_set.add(p)
                    elif _dir_has_nested_project_marker(p):
                        skipped_protected_dirs.append({"path": str(p), "reason": "CONTAINS_PROJECT_OR_VCS_MARKER"})
                        protected_dir_set.add(p.resolve())
                    else:
                        prunable_dirs.append(p)
            child_dirs = sorted(
                prunable_dirs,
                key=lambda p: (p.stat().st_mtime_ns, p.name),
                reverse=True,
            )
            for old_d in child_dirs[keep_latest:]:
                sz = _dir_size_bytes(old_d)
                shutil.rmtree(old_d)
                pruned_bytes += sz
                pruned.append({"path": str(old_d), "type": "dir", "reclaimed_bytes": sz})

            child_imgs = sorted(
                [p for p in children if p.is_file() and p.suffix.lower() in _EVIDENCE_IMAGE_EXTS],
                key=lambda p: (p.stat().st_mtime_ns, p.name),
                reverse=True,
            )
            for old_f in child_imgs[keep_latest:]:
                sz = old_f.stat().st_size
                old_f.unlink()
                pruned_bytes += sz
                pruned.append({"path": str(old_f), "type": "file", "reclaimed_bytes": sz})

    ffmpeg_bin = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    ps_bin = (shutil.which("powershell.exe") or shutil.which("powershell")) if os.name == "nt" else None
    if ffmpeg_bin:
        backend = "ffmpeg"
        actual_fmt = req_fmt
    elif ps_bin:
        backend = "powershell_system_drawing"
        actual_fmt = "jpg"
    else:
        print(
            json.dumps(
                {
                    "target": str(target),
                    "backend": "none",
                    "requested_format": req_fmt,
                    "actual_format": req_fmt,
                    "in_place": in_place,
                    "status": "SKIPPED_NO_ENCODER",
                    "files_scanned": 0,
                    "files_compressed": 0,
                    "files_skipped": 0,
                    "files_failed": 0,
                    "original_bytes": 0,
                    "compressed_bytes": 0,
                    "saved_bytes": 0,
                    "saved_pct": 0.0,
                    "pruned_count": len(pruned),
                    "pruned_bytes": pruned_bytes,
                    "pruned": pruned,
                    "skipped_protected_dirs": skipped_protected_dirs,
                    "items": [],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    candidates: list[Path] = []
    if target.is_file():
        candidates = [target]
    elif _dir_is_project_root(target):
        if not any(x.get("path") == str(target) for x in skipped_protected_dirs):
            skipped_protected_dirs.append({"path": str(target), "reason": "CONTAINS_PROJECT_OR_VCS_MARKER"})
    else:
        for root_s, dirs, files in os.walk(target, topdown=True, followlinks=False):
            root_p = Path(root_s)
            kept_dirs: list[str] = []
            for d in sorted(dirs):
                if d.startswith("."):
                    continue
                sub = root_p / d
                if _is_link_or_junction(sub):
                    if not any(x.get("path") == str(sub) for x in skipped_protected_dirs):
                        skipped_protected_dirs.append({"path": str(sub), "reason": "SYMLINK_OR_JUNCTION"})
                    continue
                if sub in protected_dir_set or sub.resolve() in protected_dir_set or _dir_is_project_root(sub):
                    if not any(x.get("path") == str(sub) for x in skipped_protected_dirs):
                        skipped_protected_dirs.append({"path": str(sub), "reason": "CONTAINS_PROJECT_OR_VCS_MARKER"})
                    continue
                kept_dirs.append(d)
            dirs[:] = kept_dirs
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                fp = root_p / fn
                if fp.suffix.lower() in _EVIDENCE_IMAGE_EXTS and not _is_link_or_junction(fp):
                    candidates.append(fp)
        candidates.sort()

    items: list[dict[str, Any]] = []
    files_compressed = 0
    files_skipped = 0
    files_failed = 0
    total_orig = 0
    total_comp = 0

    for src in candidates:
        if not src.is_file():
            continue
        ext_l = src.suffix.lower()
        if ext_l not in _EVIDENCE_IMAGE_EXTS:
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_UNSUPPORTED_EXT"})
            continue

        same_fmt_exts = {".webp"} if actual_fmt == "webp" else {".jpg", ".jpeg"}
        if ext_l in same_fmt_exts and (target.is_dir() or not in_place):
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
            continue

        src_stat = src.stat()
        orig_size = src_stat.st_size
        if orig_size <= 0:
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_EMPTY_SOURCE", "original_bytes": 0})
            continue

        out_ext = ".webp" if actual_fmt == "webp" else ".jpg"
        tmp_out = src.with_name(f".{src.stem}.fm_tmp_{os.getpid()}{out_ext}")
        try:
            if backend == "ffmpeg" and ffmpeg_bin:
                ok, err = _compress_image_ffmpeg(
                    ffmpeg_bin,
                    src,
                    tmp_out,
                    fmt=actual_fmt,
                    max_width=max_width,
                    quality=quality,
                    orig_size=orig_size,
                )
                if not ok and err.startswith("MISSING_LIBWEBP:") and ps_bin:
                    if tmp_out.exists():
                        tmp_out.unlink()
                    backend = "powershell_system_drawing"
                    actual_fmt = "jpg"
                    out_ext = ".jpg"
                    same_fmt_exts = {".jpg", ".jpeg"}
                    if ext_l in same_fmt_exts and (target.is_dir() or not in_place):
                        files_skipped += 1
                        items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
                        continue
                    tmp_out = src.with_name(f".{src.stem}.fm_tmp_{os.getpid()}.jpg")
                    ok, err = _compress_image_powershell(
                        ps_bin,
                        src,
                        tmp_out,
                        max_width=max_width,
                        quality=quality,
                    )
            elif ps_bin:
                ok, err = _compress_image_powershell(
                    ps_bin,
                    src,
                    tmp_out,
                    max_width=max_width,
                    quality=quality,
                )
            else:
                ok, err = False, "NO_ENCODER"

            if not ok or not tmp_out.is_file():
                files_failed += 1
                items.append(
                    {
                        "source": str(src),
                        "status": "SKIPPED_ENCODE_ERROR",
                        "original_bytes": orig_size,
                        "error": err[:300],
                    }
                )
                continue

            new_size = tmp_out.stat().st_size
            if new_size <= 0 or new_size >= orig_size:
                files_skipped += 1
                items.append(
                    {
                        "source": str(src),
                        "status": "SKIPPED_NOT_SMALLER",
                        "original_bytes": orig_size,
                        "candidate_bytes": new_size,
                        "saved_bytes": 0,
                    }
                )
                continue

            dst = src if (ext_l in same_fmt_exts and in_place) else src.with_suffix(out_ext)
            if not in_place and dst.resolve() == src.resolve():
                files_skipped += 1
                items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
                continue
            os.replace(tmp_out, dst)
            try:
                os.utime(dst, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
            except OSError:
                pass

            deleted_original = False
            if in_place and dst.resolve() != src.resolve():
                if dst.is_file() and dst.stat().st_size > 0 and dst.stat().st_size < orig_size:
                    src.unlink()
                    deleted_original = True

            saved = orig_size - new_size
            files_compressed += 1
            total_orig += orig_size
            total_comp += new_size
            items.append(
                {
                    "source": str(src),
                    "output": str(dst),
                    "status": "COMPRESSED",
                    "original_bytes": orig_size,
                    "compressed_bytes": new_size,
                    "saved_bytes": saved,
                    "deleted_original": deleted_original,
                }
            )
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

    total_saved = total_orig - total_comp
    saved_pct = round((total_saved / total_orig) * 100.0, 2) if total_orig > 0 else 0.0
    print(
        json.dumps(
            {
                "target": str(target),
                "backend": backend,
                "requested_format": req_fmt,
                "actual_format": actual_fmt,
                "in_place": in_place,
                "status": "PARTIAL" if files_failed > 0 else "OK",
                "files_scanned": len(candidates),
                "files_compressed": files_compressed,
                "files_skipped": files_skipped,
                "files_failed": files_failed,
                "original_bytes": total_orig,
                "compressed_bytes": total_comp,
                "saved_bytes": total_saved,
                "saved_pct": saved_pct,
                "pruned_count": len(pruned),
                "pruned_bytes": pruned_bytes,
                "pruned": pruned,
                "skipped_protected_dirs": skipped_protected_dirs,
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _expand_extra_paths(raw_extras: list[Any] | None) -> list[str]:
    """Flatten repeated/multi-value --extra entries and deterministically expand wildcard globs (PowerShell & POSIX safe)."""
    import glob as _glob_mod

    out: list[str] = []
    for entry in (raw_extras or []):
        items = list(entry) if isinstance(entry, (list, tuple)) else [entry]
        for raw in items:
            s = str(raw or "").strip()
            if not s:
                continue
            if any(ch in s for ch in ("*", "?", "[")):
                matches = sorted(_glob_mod.glob(s))
                if matches:
                    out.extend(matches)
                else:
                    raise FileNotFoundError(f"--extra pattern matched 0 files: {s}")
            else:
                out.append(s)
    return out


def _audit_browser_waves(
    extra_wave_records: list[tuple[str, dict[str, Any]]],
    *,
    require_wave_audit: bool,
    normalize_airport_alias_fn: Any,
    base_data: dict[str, Any] | None = None,
    missing_evidence: list[str] | None = None,
    strict_wave_gate: bool = False,
    fatal_schema_errors: list[str] | None = None,
    normalized_its_by_file: dict[str, list[dict[str, Any]]] | None = None,
    normalized_base_its: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministically audit short-wave browser session handoffs to catch zero-omission gaps across waves."""

    def _add_unique(bucket: list[str], item: str) -> None:
        if item and item not in bucket:
            bucket.append(item)

    def _canon_key(raw_s: str) -> str:
        return re.sub(r"\s+", "", str(raw_s or "").strip()).lower()

    def _extract_unit_key(raw_item: Any) -> str:
        if isinstance(raw_item, str):
            return raw_item.strip()
        if isinstance(raw_item, dict):
            for k in ("unit_key", "unit", "lead_id", "id"):
                v = str(raw_item.get(k) or "").strip()
                if v:
                    return v
            src_p = str(raw_item.get("source") or raw_item.get("provider") or "").strip()
            route_v = str(raw_item.get("route") or "").strip()
            if not route_v:
                orig_v = str(raw_item.get("origin") or raw_item.get("dep_iata") or "").strip().upper()
                dest_v = str(raw_item.get("destination") or raw_item.get("arr_iata") or "").strip().upper()
                if orig_v and dest_v:
                    route_v = f"{orig_v}-{dest_v}"
            hub_v = str(raw_item.get("hub") or raw_item.get("airport") or raw_item.get("city") or "").strip().upper()
            flt_v = str(raw_item.get("flight") or raw_item.get("flight_no") or "").strip().upper()
            dep_dt_v = str(raw_item.get("date") or raw_item.get("dep_date") or "").strip()
            ret_dt_v = str(raw_item.get("return_date") or raw_item.get("ret_date") or "").strip()
            if dep_dt_v and ret_dt_v and ".." not in dep_dt_v:
                dt_v = f"{dep_dt_v[:10]}..{ret_dt_v[:10]}"
            else:
                dt_v = dep_dt_v
            dir_v = str(raw_item.get("direction") or "").strip().upper()
            parts: list[str] = []
            if src_p:
                parts.append(src_p.lower())
            core_v = route_v or hub_v or flt_v
            if core_v:
                parts.append(core_v)
            if dt_v:
                parts.append(dt_v)
            if dir_v and core_v:
                parts.append(dir_v)
            if parts and core_v:
                return ":".join(parts)
            url_v = str(raw_item.get("url") or raw_item.get("booking_url") or "").strip()
            if url_v:
                return url_v
            return core_v
        return ""

    def _parse_nonneg_int(val: Any) -> int | None:
        if isinstance(val, bool) or val is None:
            return None
        if isinstance(val, int):
            return val if val >= 0 else None
        if isinstance(val, float):
            if val.is_integer() and val >= 0:
                return int(val)
            return None
        s = str(val).strip()
        if s.isdigit():
            return int(s)
        return None

    def _parse_bool_strict(val: Any) -> bool | None:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            sl = val.strip().lower()
            if sl in ("true", "1", "yes"):
                return True
            if sl in ("false", "0", "no"):
                return False
        return None

    def _is_captcha_or_waf(reason: str) -> bool:
        """True ONLY for genuine CAPTCHA / anti-bot challenges (excludes negated phrases like 'not a CAPTCHA' / 'no reCAPTCHA', plain LOGIN_WALL/403, or bare vendor mentions)."""
        cleaned = re.sub(
            r"\b(?:no|not|without|non)(?:\s+(?:a|an|the))?[\s_-]*(?:re|h)?(?:captcha|waf|anti[\s_-]*bot|bot[\s_-]*check|human[\s_-]*verification|challenge|turnstile|datadome|perimeterx)\b|无验证码|非验证码|不含验证码|不是验证码|非人机验证|无人机验证",
            " ",
            str(reason or ""),
            flags=re.IGNORECASE,
        )
        if re.search(r"人机验证|滑块验证|滑动验证|点选验证|安全验证|反爬验证|图形验证|验证您是真人|请完成验证|完成人机验证", cleaned):
            return True
        ru = cleaned.upper()
        if any(
            tok in ru
            for tok in (
                "CAPTCHA",
                "RECAPTCHA",
                "HCAPTCHA",
                "WAF",
                "ANTI_BOT",
                "BOT_CHECK",
                "HUMAN_VERIFICATION",
                "VERIFY_HUMAN",
                "TURNSTILE",
                "PERIMETERX",
                "SLIDER",
                "DATADOME",
                "CAPTCHA-DELIVERY",
                "WHALEGUARD",
            )
        ):
            return True
        if re.search(
            r"\b(?:PLEASE\s+)?(?:VERIFY|CONFIRM|PROVE)\s+(?:THAT\s+)?YOU(?:'RE|\s+ARE)\s+(?:A\s+)?HUMAN\b"
            r"|\bARE\s+YOU\s+(?:A\s+)?(?:HUMAN|ROBOT)\b"
            r"|\b(?:PLEASE\s+)?SOLVE\s+(?:THE\s+)?(?:CAPTCHA|PUZZLE|CHALLENGE)\b"
            r"|\bBOT\s+VERIFICATION\b|\bPRESS\s+AND\s+HOLD\b|\bUNUSUAL\s+TRAFFIC\b|\bI\s+AM\s+NOT\s+A\s+ROBOT\b",
            ru,
        ):
            return True
        if "CLOUDFLARE" in ru and re.search(
            r"CLOUDFLARE[^,;\n]{0,40}(?:CHALLENGE|TURNSTILE|RAY|BLOCK|BOT|HUMAN|VERIFY|WAF|CAPTCHA)|(?:CHALLENGE|TURNSTILE|BLOCK|WAF|CAPTCHA)[^,;\n]{0,40}CLOUDFLARE|CF-TURNSTILE|CF_CHL",
            ru,
        ):
            return True
        return False

    def _is_login_or_access_wall(reason: str) -> bool:
        ru = str(reason or "").upper()
        return any(tok in ru for tok in ("LOGIN_WALL", "LOGIN_REQUIRED", "AUTH_WALL", "ACCESS_DENIED", "FORBIDDEN", "403", "RATE_LIMITED", "429"))

    def _is_unexecuted_disclosure(raw_entry: Any, reason: str) -> bool:
        if isinstance(raw_entry, dict):
            att = raw_entry.get("attempted")
            if att in (0, False, "0", "false", "False"):
                return True
            st_u = str(raw_entry.get("status") or "").strip().upper()
            if st_u.startswith(("SKIPPED_", "UNEXECUTED", "NOT_ATTEMPTED", "DISCLOSED_")):
                return True
        ru = str(reason or "").upper()
        return any(
            tok in ru
            for tok in ("SKIPPED_SOURCE_BLOCKED", "SKIPPED_BLOCKED", "SKIPPED_BY_BREAKER", "SKIPPED_CAPTCHA", "SKIPPED_HOST_LOGIN_WALL", "NOT_ATTEMPTED", "UNEXECUTED")
        )

    def _is_transient_timeout(reason: str) -> bool:
        ru = str(reason or "").upper()
        if "TIMEOUT_RETRY_EXHAUSTED" in ru:
            return False
        return any(tok in ru for tok in ("TIMEOUT", "TIMED_OUT", "NETWORK_RESET", "CONNECTION_RESET", "TRANSIENT_TIMEOUT", "GATEWAY_TIMEOUT", "504"))

    def _is_terminal_block(reason: str) -> bool:
        ru = str(reason or "").upper()
        return _is_captcha_or_waf(ru) or _is_login_or_access_wall(ru) or any(tok in ru for tok in ("EXHAUSTED", "PERMANENT", "SKIPPED_SOURCE_BLOCKED", "SKIPPED_BLOCKED", "SKIPPED_BY_BREAKER", "SKIPPED_CAPTCHA"))

    def _is_timeout_exhausted(reason: str) -> bool:
        ru = str(reason or "").upper()
        return "TIMEOUT_RETRY_EXHAUSTED" in ru

    def _is_prose_dynamic_lead(raw_dl: Any, extracted_key: str) -> bool:
        """Distinguish explanatory free-text prose notes from machine-resolvable dynamic lead unit keys."""
        if isinstance(raw_dl, dict):
            return False
        s = str(extracted_key or "").strip()
        if not s:
            return False
        s_norm = re.sub(r"\s*([:/]|->|→|<->|⇄)\s*", r"\1", s)
        if re.search(r"[\u4e00-\u9fff，。；！？（）]", s_norm):
            return True
        if (
            re.match(
                r"^(?:gf|google[_ -]?flights?|trip(?:\.com)?|l[123]|kiwi|air|airline|explore|route|hub|batch|diy[23]?|open[_-]?jaw)[a-z0-9_.-]*[:/][^\s]+",
                s_norm,
                flags=re.IGNORECASE,
            )
            and len(s_norm.split()) <= 3
        ):
            return False
        if re.search(r"(?<![A-Za-z])[A-Z]{3}(?:->|→|<->|⇄|-)[A-Z]{3}(?![A-Za-z])", s_norm) and len(s_norm.split()) <= 3:
            return False
        if (
            re.search(r"(?<![A-Za-z0-9])[A-Z0-9]{2}\d{2,4}(?![A-Za-z0-9])", s_norm)
            and re.search(r"\b20\d{2}-\d{2}-\d{2}\b", s_norm)
            and len(s_norm.split()) <= 4
        ):
            return False
        if " " not in s_norm and (":" in s_norm or "/" in s_norm or "_" in s_norm or "-" in s_norm) and not re.search(r"[,;!?]", s_norm):
            return False
        if len(s_norm.split()) >= 2:
            return True
        return False

    def _extract_iata_tokens(text: str) -> set[str]:
        return set(re.findall(r"(?<![A-Z])[A-Z]{3}(?![A-Z])", str(text or "").upper()))

    def _mentions_trip_com(text: str) -> bool:
        cleaned = re.sub(r"(?:(?<=[^A-Za-z])|^)(?:round|multi|one[_-]?way)[_-]?trip(?=$|[^A-Za-z])", " ", str(text or ""), flags=re.IGNORECASE)
        return bool(re.search(r"(?:^|[:/_.\-\s])trip(?:\.com)?(?:$|[:/_.\-\s])", cleaned, flags=re.IGNORECASE))

    def _mentions_google_flights(text: str) -> bool:
        return bool(re.search(r"(?:^|[:/_.\-\s])(?:gf(?![-_ ]?\d)|google[_ -]?flights?)(?:$|[:/_.\-\s])", str(text or ""), flags=re.IGNORECASE))

    def _norm_source_family(text: str) -> str:
        if _mentions_trip_com(text):
            return "TRIP"
        if _mentions_google_flights(text):
            return "GF"
        tl = str(text or "").lower()
        if "kiwi" in tl:
            return "KIWI"
        if "ryanair" in tl:
            return "RYANAIR"
        if "wizz" in tl:
            return "WIZZAIR"
        return str(text or "BROWSER").strip().upper() or "BROWSER"

    _MULTI_LABEL_PUBLIC_SUFFIXES = {
        "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
        "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk",
        "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
        "com.au", "net.au", "org.au", "edu.au", "gov.au",
        "com.hk", "org.hk", "edu.hk", "gov.hk",
        "com.tw", "org.tw", "edu.tw", "gov.tw",
        "com.sg", "org.sg", "edu.sg", "gov.sg",
        "co.kr", "or.kr", "ne.kr",
        "com.my", "com.br", "com.mx", "com.tr", "co.nz", "co.za", "co.in", "com.vn", "co.th", "com.ph", "co.id",
    }

    def _registrable_domain(raw_host: str) -> str:
        host = str(raw_host or "").split(":")[0].strip().lower().rstrip(".")
        if not host:
            return ""
        labels = [p for p in host.split(".") if p]
        if len(labels) <= 2:
            return ".".join(labels)
        last2 = ".".join(labels[-2:])
        if last2 in _MULTI_LABEL_PUBLIC_SUFFIXES:
            return ".".join(labels[-3:]) if len(labels) >= 3 else host
        return last2

    def _scope_from_host(raw_host: str) -> str:
        dom = _registrable_domain(raw_host)
        if not dom:
            return ""
        if dom in ("google.com", "google.co.uk", "google.com.hk", "google.cn") or dom.startswith("google."):
            return "GF"
        if dom in ("trip.com", "ctrip.com"):
            return "TRIP"
        if dom == "kiwi.com":
            return "KIWI"
        if dom == "ryanair.com":
            return "RYANAIR"
        if dom == "wizzair.com":
            return "WIZZAIR"
        return f"DOMAIN:{dom.upper()}"

    def _captcha_source_scope(unit_disp: str, fallback_source: str = "", fallback_phase: str = "", extra_url: str = "") -> str:
        """Resolve source-level CAPTCHA halt scope (GF / TRIP / KIWI / RYANAIR / WIZZAIR / DOMAIN:<reg_domain> / AIRLINE:<carrier>)."""
        u = str(unit_disp or "").strip()
        ul = u.lower()
        for url_cand in (u, str(extra_url or "").strip(), str(fallback_source or "").strip()):
            m_url = re.search(r"https?://([^/\s:?#]+)", url_cand.lower())
            if m_url:
                sc_h = _scope_from_host(m_url.group(1))
                if sc_h:
                    return sc_h
        # Preserve already-canonicalized scopes idempotently (ONLY AFTER URL resolution, and normalize flight-no suffixes!)
        for _can_raw in (u, str(fallback_source or "").strip()):
            _can_u = _can_raw.upper()
            if _can_u in ("GF", "TRIP", "KIWI", "RYANAIR", "WIZZAIR"):
                return _can_u
            if re.fullmatch(r"DOMAIN:[A-Z0-9-]+(?:\.[A-Z0-9-]+)+", _can_u):
                return _can_u
            if _can_u.startswith("AIRLINE:") and not re.search(r"\s", _can_u):
                _at = _can_u.split(":", 1)[1].strip()
                if _at and "." in _at:
                    sc_ad = _scope_from_host(_at)
                    if sc_ad:
                        return sc_ad
                m_afn = re.match(r"^([A-Z]{2}|[A-Z]\d|\d[A-Z])\d{2,4}$", _at)
                if m_afn:
                    return f"AIRLINE:{m_afn.group(1)}"
                if _at and _at not in ("CHECKOUT", "TICKET", "VERIFY"):
                    return f"AIRLINE:{_at}"
        if _mentions_google_flights(u):
            return "GF"
        if _mentions_trip_com(u):
            return "TRIP"
        if "kiwi" in ul:
            return "KIWI"
        if "ryanair" in ul:
            return "RYANAIR"
        if "wizz" in ul:
            return "WIZZAIR"
        m_air_explicit = re.match(r"^(?:air|airline|direct[_-]?airline)[:/_-]+([a-z0-9_.-]+)", ul)
        if m_air_explicit:
            tok = m_air_explicit.group(1).strip().upper()
            if tok and tok not in ("CHECKOUT", "TICKET", "VERIFY"):
                if "." in tok:
                    return _scope_from_host(tok)
                m_fn = re.match(r"^([A-Z]{2}|[A-Z]\d|\d[A-Z])\d{2,4}$", tok)
                return f"AIRLINE:{m_fn.group(1) if m_fn else tok}"
        # Prioritize structured fallback_source (e.g. source="Trip.com" on l3:MF811:...) BEFORE l3:<flight_no>!
        fb_s = str(fallback_source or "").strip()
        if fb_s:
            fam_s = _norm_source_family(fb_s)
            if fam_s in ("GF", "TRIP", "KIWI", "RYANAIR", "WIZZAIR"):
                return fam_s
            if "." in fb_s and not re.search(r"\s", fb_s):
                sc_d = _scope_from_host(fb_s)
                if sc_d:
                    return sc_d
            if fb_s.upper() not in ("L3", "L3_CHECKOUT", "CHECKOUT", "BROWSER", "AIRLINE", "OTA", "DIRECT", "DIRECT_AIRLINE"):
                return f"AIRLINE:{fb_s.upper()}"
        fam_p = _norm_source_family(fallback_phase)
        if fam_p in ("GF", "TRIP", "KIWI", "RYANAIR", "WIZZAIR"):
            return fam_p
        # Bare hostname without scheme inside unit_disp (e.g. "l3:www.airchina.com.cn:2027-02-05")
        m_bare_dom = re.search(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+)\b", ul)
        if m_bare_dom and not re.match(r"^\d+\.\d+$", m_bare_dom.group(1)):
            sc_bd = _scope_from_host(m_bare_dom.group(1))
            if sc_bd:
                return sc_bd
        m_l3 = re.match(r"^l3[:/_-]+([a-z0-9_.-]+)", ul)
        if m_l3:
            tok = m_l3.group(1).strip().upper()
            if tok and tok not in ("CHECKOUT", "TICKET", "VERIFY"):
                m_fn = re.match(r"^([A-Z]{2}|[A-Z]\d|\d[A-Z])\d{2,4}$", tok)
                return f"AIRLINE:{m_fn.group(1) if m_fn else tok}"
        return ""

    def _norm_direction(val: Any, *, fallback: str = "") -> str:
        d = str(val or "").strip().upper()
        if d in ("OUT", "OUTBOUND", "DEP", "DEPART", "DEPARTURE"):
            return "OUTBOUND"
        if d in ("IN", "INBOUND", "RET", "RETURN", "BACK"):
            return "INBOUND"
        if d in ("RT", "ROUND_TRIP", "ROUNDTRIP"):
            return "ROUND_TRIP"
        return d or fallback

    def _norm_date_key(val: Any) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        if ".." in s:
            parts = [p.strip() for p in s.split("..", 1)]
            p0 = parts[0][:10] if re.match(r"^\d{4}-\d{2}-\d{2}", parts[0]) else parts[0]
            p1 = parts[1][:10] if re.match(r"^\d{4}-\d{2}-\d{2}", parts[1]) else parts[1]
            return f"{p0}..{p1}"
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            return s[:10]
        return s

    def _parse_blocked_entry(raw_b: Any) -> tuple[str, str]:
        if isinstance(raw_b, dict):
            uk = _extract_unit_key(raw_b)
            # Inspect ALL of status, reason, error; genuine CAPTCHA/WAF status ALWAYS takes priority over plain HTTP 403/reason!
            fields = [str(raw_b.get(k) or "").strip() for k in ("status", "reason", "error") if str(raw_b.get(k) or "").strip()]
            for fv in fields:
                if _is_captcha_or_waf(fv):
                    return uk, fv
            for fv in fields:
                if _is_terminal_block(fv):
                    return uk, fv
            rsn = str(raw_b.get("reason") or raw_b.get("status") or raw_b.get("error") or "BLOCKED_OR_FAILED").strip() or "BLOCKED_OR_FAILED"
            return uk, rsn
        if isinstance(raw_b, str):
            s = raw_b.strip()
            if not s:
                return "", "BLOCKED_OR_FAILED"
            _rsn_rx = r"(?:CAPTCHA|RECAPTCHA|HCAPTCHA|DATADOME|WAF|LOGIN_WALL|LOGIN_REQUIRED|AUTH_WALL|ACCESS_DENIED|RATE_LIMITED|ANTI_BOT|BOT_CHECK|HUMAN_VERIFICATION|TURNSTILE|PERIMETERX|CLOUDFLARE|SLIDER|FORBIDDEN|403|429|NETWORK_RESET|CONNECTION_RESET|TIMEOUT_RETRY_EXHAUSTED|TIMED_OUT|TIMEOUT|SSL_ERROR|ERROR|FAILED|EXHAUSTED|PERMANENT|BLOCKED|人机验证|滑块验证|安全验证)"
            m_par = re.match(r"^(.*?)\s*\(([^()]+)\)$", s)
            if m_par and re.search(_rsn_rx, m_par.group(2), flags=re.IGNORECASE):
                return m_par.group(1).strip(), m_par.group(2).strip()
            if ":" in s:
                left, right = s.rsplit(":", 1)
                if left.strip() and re.search(_rsn_rx, right, flags=re.IGNORECASE):
                    return left.strip(), right.strip()
            return s, "BLOCKED_OR_FAILED"
        return "", "BLOCKED_OR_FAILED"

    def _extract_wave_num(wid_s: str) -> int | None:
        m = re.search(r"(?:^|[_-])(?:wave|w)[_-]?0*(\d+)", wid_s, flags=re.IGNORECASE)
        return int(m.group(1)) if m else None

    def _fmt_starved_scope(hub: str, dt: str, direction: str) -> str:
        if dt and direction:
            return f"{hub}@{dt}/{direction}"
        if dt:
            return f"{hub}@{dt}"
        if direction:
            return f"{hub}/{direction}"
        return hub

    def _ensure_list_field(wa_obj: dict[str, Any], field_name: str, wid_s: str, bg_bucket: list[str]) -> list[Any]:
        if field_name not in wa_obj or wa_obj[field_name] is None:
            return []
        val = wa_obj[field_name]
        if isinstance(val, list):
            return val
        _add_unique(bg_bucket, f"WAVE_AUDIT_INVALID_FIELD({wid_s}:{field_name})")
        return []

    def _norm_hub_code(raw_h: Any) -> str:
        hs = str(raw_h or "").strip().upper()
        if not hs:
            return ""
        return normalize_airport_alias_fn(hs) or hs

    # Inspect base_data for multi-day query detection, default direction, and planned GF batches
    q_meta = base_data.get("query") if isinstance(base_data, dict) and isinstance(base_data.get("query"), dict) else {}
    bvp_meta = base_data.get("browser_verification_plan") if isinstance(base_data, dict) and isinstance(base_data.get("browser_verification_plan"), dict) else {}
    bop_meta = base_data.get("browser_only_plan") if isinstance(base_data, dict) and isinstance(base_data.get("browser_only_plan"), dict) else {}
    dep_s_base = str(q_meta.get("departure_date") or "")[:10]
    dep_e_base = str(q_meta.get("departure_date_end") or "")[:10]
    ret_s_base = str(q_meta.get("return_date") or "")[:10]
    ret_e_base = str(q_meta.get("return_date_end") or "")[:10]
    is_multi_day_query = bool(
        (dep_e_base and dep_e_base != dep_s_base)
        or (ret_e_base and ret_e_base != ret_s_base)
        or bvp_meta.get("multi_day_fallback_rule")
        or bop_meta.get("multi_day_fallback_rule")
    )
    default_dir = "OUTBOUND" if (q_meta and not ret_s_base) else ""

    base_gf_batch_hubs: dict[str, list[str]] = {}
    base_gf_batch_meta: dict[str, dict[str, Any]] = {}
    q_orig_list = [_norm_hub_code(x) for x in (q_meta.get("origins") or []) if _norm_hub_code(x)]
    q_dest_list = [_norm_hub_code(x) for x in (q_meta.get("destinations") or []) if _norm_hub_code(x)]
    q_orig_pool = set(q_orig_list)
    q_dest_pool = set(q_dest_list)
    q_is_rt_default = bool(ret_s_base) and not bool(q_meta.get("open_jaw"))
    _all_planned_gf_batches = list(bvp_meta.get("google_flights_batches") or []) + list(
        ((bop_meta.get("stage2_deep_dive") or {}).get("google_flights_batches") or [])
        if isinstance(bop_meta.get("stage2_deep_dive"), dict)
        else []
    )
    for bb in _all_planned_gf_batches:
        if not isinstance(bb, dict):
            continue
        bb_origs = [_norm_hub_code(x) for x in (bb.get("origins") or []) if _norm_hub_code(x)]
        bb_dests = [_norm_hub_code(x) for x in (bb.get("destinations") or []) if _norm_hub_code(x)]
        bb_dside = str(bb.get("direction_side") or "").strip().lower()
        if bb_dside == "origins" and bb_origs:
            bb_hubs = bb_origs
        elif bb_dside == "destinations" and bb_dests:
            bb_hubs = bb_dests
        elif bb_origs and not bb_dests:
            bb_hubs = bb_origs
        elif bb_dests and not bb_origs:
            bb_hubs = bb_dests
        elif len(q_orig_pool) > len(q_dest_pool) and bb_origs:
            bb_hubs = bb_origs
        else:
            bb_hubs = bb_dests if bb_dests else bb_origs
        if not bb_hubs:
            continue
        bb_meta_entry = {
            "origins": bb_origs,
            "destinations": bb_dests,
            "direction_side": bb_dside,
            "hubs": bb_hubs,
            "origin_query": str(bb.get("origin_query") or "").strip(),
            "destination_query": str(bb.get("destination_query") or "").strip(),
        }
        bno = bb.get("batch_no")
        if bno is not None and not isinstance(bno, bool):
            bno_s = str(bno).strip().lower()
            for alias_k in (bno_s, f"b{bno_s}", f"batch_{bno_s}", f"batch-{bno_s}", f"gf:b{bno_s}", f"gf:batch_{bno_s}"):
                base_gf_batch_hubs[alias_k] = bb_hubs
                base_gf_batch_meta[alias_k] = bb_meta_entry
        bid_b = str(bb.get("batch_id") or "").strip().lower()
        if bid_b:
            base_gf_batch_hubs[bid_b] = bb_hubs
            base_gf_batch_hubs[f"gf:{bid_b}"] = bb_hubs
            base_gf_batch_meta[bid_b] = bb_meta_entry
            base_gf_batch_meta[f"gf:{bid_b}"] = bb_meta_entry

    def _normalize_gf_batch_card_counts(raw_gfb: Any) -> tuple[list[dict[str, Any]], bool]:
        """Accept canonical list-of-dicts OR dict-format gf_batch_card_counts (e.g. {'b1:2027-02-05': {...}})."""
        def _norm_one_gfb_rec(raw_rec: dict[str, Any], key_hint: str = "") -> dict[str, Any]:
            rec = dict(raw_rec)
            bid_alias = str(
                rec.get("batch_id")
                or rec.get("batch")
                or rec.get("batch_name")
                or rec.get("batch_code")
                or ""
            ).strip()
            if bid_alias:
                rec["batch_id"] = bid_alias
            k_str = str(key_hint or rec.get("unit") or "").strip()
            if k_str:
                m_dt_k = re.search(r"(?<![0-9])(20\d{2}-\d{2}-\d{2}(?:\.\.20\d{2}-\d{2}-\d{2})?)(?![0-9])", k_str)
                if m_dt_k and not str(rec.get("date") or "").strip():
                    rec["date"] = m_dt_k.group(1)
                m_dir_k = re.search(r"(?:^|[:/@_\-\s])(OUTBOUND|INBOUND|RETURN|ROUND_TRIP)(?:$|[:/@_\-\s])", k_str, flags=re.IGNORECASE)
                if m_dir_k and not str(rec.get("direction") or "").strip():
                    rec["direction"] = m_dir_k.group(1).upper()
                if not str(rec.get("batch_id") or "").strip():
                    bid_cand = re.sub(r"^gf[:/_-]+", "", k_str, flags=re.IGNORECASE)
                    if m_dt_k:
                        bid_cand = re.sub(rf"[:/@_\-\s]*{re.escape(m_dt_k.group(1))}", "", bid_cand, count=1)
                    bid_cand = re.sub(r"[:/@_\-\s]*(?:OUTBOUND|INBOUND|RETURN|ROUND_TRIP)$", "", bid_cand, flags=re.IGNORECASE)
                    bid_cand = bid_cand.strip(":/@_- ")
                    rec["batch_id"] = bid_cand or k_str
            return rec

        if raw_gfb is None:
            return [], False
        if isinstance(raw_gfb, list):
            return [_norm_one_gfb_rec(x) for x in raw_gfb if isinstance(x, dict)], any(not isinstance(x, dict) for x in raw_gfb)
        if isinstance(raw_gfb, dict):
            if not raw_gfb:
                return [], False
            if "total_cards" in raw_gfb and not all(isinstance(v, dict) for v in raw_gfb.values()):
                return [_norm_one_gfb_rec(raw_gfb)], False
            norm_list: list[dict[str, Any]] = []
            has_bad = False
            for raw_k, raw_v in raw_gfb.items():
                if not isinstance(raw_v, dict):
                    has_bad = True
                    continue
                norm_list.append(_norm_one_gfb_rec(raw_v, key_hint=str(raw_k or "")))
            return norm_list, has_bad
        return [], True

    def _unit_linked_hubs(disp_str: str) -> set[str]:
        hubs = _extract_iata_tokens(disp_str)
        low = str(disp_str or "").strip().lower()
        for tok in [low, *re.split(r"[:/\s]+", low)]:
            if tok and tok in base_gf_batch_hubs:
                hubs.update(base_gf_batch_hubs[tok])
        m_bn = re.search(r"(?:^|[:/_-])(?:b|batch[_-]?)(\d+)(?:$|[:/_-])", low)
        if m_bn and f"b{m_bn.group(1)}" in base_gf_batch_hubs:
            hubs.update(base_gf_batch_hubs[f"b{m_bn.group(1)}"])
        return hubs

    blocking_gaps: list[str] = []
    disclosed_gaps: list[str] = []
    hygiene_warnings: list[str] = []

    collected_waves: list[tuple[int, str, dict[str, Any], list[dict[str, Any]], int]] = []
    collected_cdp_audits: list[tuple[int, str, dict[str, Any], dict[str, Any]]] = []
    missing_audit_files: list[str] = []

    norm_map = normalized_its_by_file or {}
    for idx_f, (fname, ex_data) in enumerate(extra_wave_records, start=1):
        file_its = list(norm_map[fname]) if fname in norm_map else (list(ex_data.get("itineraries") or []) if isinstance(ex_data.get("itineraries"), list) else [])
        has_single = "wave_audit" in ex_data
        has_multi = "wave_audits" in ex_data
        if not has_single and not has_multi:
            if isinstance(ex_data.get("cdp_audit_summary"), dict):
                collected_cdp_audits.append((idx_f, fname, ex_data["cdp_audit_summary"], ex_data))
            else:
                missing_audit_files.append(fname)
            continue
        if has_single and next(iter(ex_data.keys()), "") != "wave_audit":
            _add_unique(hygiene_warnings, f"WAVE_AUDIT_NOT_FIRST_KEY({fname})")
        file_audits: list[dict[str, Any]] = []
        if has_single:
            wa_s = ex_data.get("wave_audit")
            if isinstance(wa_s, dict):
                file_audits.append(wa_s)
            else:
                _add_unique(blocking_gaps, f"WAVE_AUDIT_INVALID({fname})")
        if has_multi:
            wa_m = ex_data.get("wave_audits")
            if isinstance(wa_m, list) and wa_m and all(isinstance(x, dict) for x in wa_m):
                file_audits.extend(wa_m)
            else:
                _add_unique(blocking_gaps, f"WAVE_AUDIT_INVALID({fname})")
        for wa in file_audits:
            collected_waves.append((idx_f, fname, wa, file_its, len(file_audits)))

    base_its_for_ev = normalized_base_its if normalized_base_its is not None else ((base_data.get("itineraries") or []) if isinstance(base_data, dict) else [])

    if not collected_waves and not collected_cdp_audits and not blocking_gaps and not require_wave_audit:
        # Even in legacy non-wave mode, --strict-wave-gate still enforces L3 evidence honesty & fatal schema integrity
        if strict_wave_gate:
            for me_item in (missing_evidence or []):
                _add_unique(blocking_gaps, f"L3_EVIDENCE_FILE_MISSING_OR_EMPTY({me_item})")
            for fe_item in (fatal_schema_errors or []):
                if "BOOKING_CHECKED_MISSING_EVIDENCE_PATH" not in fe_item:
                    _add_unique(blocking_gaps, f"FATAL_SCHEMA_ERROR({fe_item})")
            for raw_it_b in base_its_for_ev:
                if not isinstance(raw_it_b, dict):
                    continue
                it_lbl_b = str(raw_it_b.get("itinerary_id") or "base").strip() or "base"
                for tk_it_b in (raw_it_b.get("tickets") or []):
                    if not isinstance(tk_it_b, dict):
                        continue
                    vt_u_b = str(tk_it_b.get("verification_tier") or "").strip().upper()
                    if vt_u_b in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT"):
                        if not any(str(tk_it_b.get(ek) or "").strip() for ek in ("evidence_path", "evidence", "screenshot_path")):
                            _add_unique(blocking_gaps, f"L3_MISSING_EVIDENCE_PATH({it_lbl_b})")
            for fname_it, ex_d_it in extra_wave_records:
                src_its_leg = norm_map[fname_it] if fname_it in norm_map else (ex_d_it.get("itineraries") or [])
                for raw_it in src_its_leg:
                    if not isinstance(raw_it, dict):
                        continue
                    it_lbl = str(raw_it.get("itinerary_id") or fname_it).strip() or fname_it
                    for tk_it in (raw_it.get("tickets") or []):
                        if not isinstance(tk_it, dict):
                            continue
                        vt_u = str(tk_it.get("verification_tier") or "").strip().upper()
                        if vt_u in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT"):
                            if not any(str(tk_it.get(ek) or "").strip() for ek in ("evidence_path", "evidence", "screenshot_path")):
                                _add_unique(blocking_gaps, f"L3_MISSING_EVIDENCE_PATH({it_lbl})")
        if not blocking_gaps:
            return {
                "gate_status": "NOT_APPLICABLE",
                "waves_audited": 0,
                "cdp_files_audited": 0,
                "planned_units_count": 0,
                "checked_units_count": 0,
                "blocking_gaps_count": 0,
                "blocking_gaps": [],
                "disclosed_gaps_count": 0,
                "disclosed_gaps": [],
                "hygiene_warnings_count": 0,
                "hygiene_warnings": [],
                "unresolved_starved_hubs": [],
                "resolved_starved_hubs": [],
                "unresolved_dynamic_leads": [],
                "disclosed_gap_records": [],
                "gf_coverage_records": [],
            }
        return {
            "gate_status": "BLOCKED_BY_GAPS",
            "waves_audited": 0,
            "cdp_files_audited": 0,
            "planned_units_count": 0,
            "checked_units_count": 0,
            "blocking_gaps_count": len(blocking_gaps),
            "blocking_gaps": blocking_gaps,
            "disclosed_gaps_count": 0,
            "disclosed_gaps": [],
            "hygiene_warnings_count": 0,
            "hygiene_warnings": [],
            "unresolved_starved_hubs": [],
            "resolved_starved_hubs": [],
            "unresolved_dynamic_leads": [],
            "disclosed_gap_records": [],
            "gf_coverage_records": [],
        }

    if require_wave_audit and not extra_wave_records:
        _add_unique(blocking_gaps, "WAVE_AUDIT_MISSING(no_extra_wave_files)")
    for mf in missing_audit_files:
        _add_unique(blocking_gaps, f"WAVE_AUDIT_MISSING({mf})")

    seen_wave_ids: set[str] = set()
    planned_units: dict[str, str] = {}   # canon_key -> display
    checked_units: dict[str, str] = {}   # canon_key -> display
    blocked_units: dict[str, tuple[str, str]] = {}  # canon_key -> (display, reason)
    blocked_unit_unexec: dict[str, bool] = {}  # canon_key -> True if ONLY unexecuted disclosures
    wave_meta_for_captcha: list[dict[str, Any]] = []
    starved_scopes: dict[tuple[str, str, str], None] = {}
    resolved_starved_scopes: dict[tuple[str, str, str], None] = {}
    open_dynamic_leads: dict[str, str] = {}  # canon_key -> display
    resolved_dynamic_leads: set[str] = set()
    uninspected_vbest_items: dict[str, str] = {}  # canon_key -> display
    incomplete_window_waves: list[tuple[str, list[str], list[str], list[str], list[tuple[str, str, str]]]] = []
    split_hub_windows: dict[tuple[str, str, str], bool] = {}
    split_hub_terminally_blocked: dict[tuple[str, str, str], bool] = {}
    all_checked_gf_batch_nums: set[str] = set()
    any_gf_wave_audited = False
    cumulative_trip_hubs: set[str] = set()
    cumulative_trip_views = 0
    disclosed_gap_records: list[dict[str, Any]] = []
    gf_coverage_records: list[dict[str, Any]] = []
    gf_batch_seen_hub_dates: set[tuple[str, str]] = set()

    def _record_disclosed_gap_rec(unit_disp: str, reason: str, *, source_hint: str = "", attempted: int = 1) -> None:
        src_fam = _captcha_source_scope(unit_disp, source_hint, "") or _norm_source_family(source_hint or unit_disp)
        src_map = {"GF": "Google Flights", "TRIP": "Trip.com", "KIWI": "Kiwi", "RYANAIR": "Ryanair", "WIZZAIR": "WizzAir"}
        src_lbl = src_map.get(src_fam, src_fam or "Browser")
        rsn_u = str(reason or "BLOCKED").strip()
        if _is_captcha_or_waf(rsn_u):
            st_norm = "BLOCKED_BY_CAPTCHA"
        elif _is_timeout_exhausted(rsn_u):
            st_norm = "TIMEOUT_RETRY_EXHAUSTED"
        elif "LOGIN_WALL" in rsn_u.upper() or "LOGIN_REQUIRED" in rsn_u.upper() or "AUTH_WALL" in rsn_u.upper():
            st_norm = "BLOCKED_BY_LOGIN_WALL"
        elif "ACCESS_DENIED" in rsn_u.upper() or "FORBIDDEN" in rsn_u.upper() or "403" in rsn_u.upper():
            st_norm = "BLOCKED_BY_ACCESS_DENIED"
        elif "RATE_LIMITED" in rsn_u.upper() or "429" in rsn_u.upper():
            st_norm = "RATE_LIMITED"
        elif "SKIPPED" in rsn_u.upper() or "UNEXECUTED" in rsn_u.upper():
            st_norm = "SKIPPED_SOURCE_BLOCKED"
        else:
            st_norm = rsn_u[:48]
        disclosed_gap_records.append({
            "unit_key": f"WAVE_GAP|{src_lbl}|{unit_disp}",
            "source": src_lbl,
            "unit_disp": unit_disp,
            "status": st_norm,
            "error_detail": rsn_u,
            "attempted": int(attempted),
        })

    # Seed base search captcha_blocked_sources as earliest-stage breaker events (so later executed manual waves cannot retry a CAPTCHA-halted source!)
    base_cap_srcs: set[str] = set()
    for raw_bcs in [
        *((base_data.get("captcha_blocked_sources") or []) if isinstance(base_data, dict) else []),
        *(bvp_meta.get("captcha_blocked_sources") or []),
    ]:
        sc_base = _captcha_source_scope(str(raw_bcs), str(raw_bcs), "")
        if sc_base:
            base_cap_srcs.add(sc_base)
    if base_cap_srcs:
        wave_meta_for_captcha.append({
            "idx": 0,
            "wid": "base_search",
            "wnum": 0,
            "order_key": (0, 0, 0, 0),
            "source_u": "BASE_SEARCH",
            "phase_u": "BASE_SEARCH",
            "planned": [],
            "checked": [],
            "blocked": [],
            "captcha_keys": set(),
            "captcha_sources": base_cap_srcs,
            "exhausted_keys": set(),
            "transient_timeout_keys": [],
        })

    # Harvest CDP audit summaries (mixed CDP extra.json + manual wave_*.json support)
    for idx_cf, c_fname, cdp_sum, cdp_raw in collected_cdp_audits:
        c_blocked_srcs: set[str] = set()
        for bs in (cdp_sum.get("blocked_sources") or []):
            sc_b = _captcha_source_scope(str(bs), str(bs), "")
            if sc_b:
                c_blocked_srcs.add(sc_b)
                _add_unique(disclosed_gaps, f"cdp:{c_fname}:{sc_b}:BLOCKED_BY_CAPTCHA")
                _record_disclosed_gap_rec(f"cdp:{c_fname}:{sc_b}", "BLOCKED_BY_CAPTCHA", source_hint=sc_b, attempted=1)
        for u_field, lbl_prefix in (
            ("unexecuted_tasks", "cdp_unexecuted_task"),
            ("unexecuted_starved_followups", "cdp_unexecuted_starved_followup"),
            ("unexecuted_explore_urls", "cdp_unexecuted_explore"),
            ("unexecuted_l3_tasks", "cdp_unexecuted_l3"),
        ):
            for ut in (cdp_sum.get(u_field) or []):
                uk_c = _extract_unit_key(ut) or (str(ut)[:80] if ut else "")
                if not uk_c:
                    continue
                rsn_c = str(ut.get("reason") or ut.get("status") or "UNEXECUTED_CDP_TASK") if isinstance(ut, dict) else "UNEXECUTED_CDP_TASK"
                _add_unique(disclosed_gaps, f"{lbl_prefix}:{uk_c}:{rsn_c}")
                _record_disclosed_gap_rec(f"{lbl_prefix}:{uk_c}", rsn_c, source_hint=str(ut.get("source") or "") if isinstance(ut, dict) else "", attempted=0)
        if int(cdp_sum.get("date_resolution_failed_count") or 0) > 0:
            _add_unique(disclosed_gaps, f"cdp:{c_fname}:DATE_RESOLUTION_FAILED({cdp_sum['date_resolution_failed_count']})")
        if cdp_sum.get("plan_parse_warning"):
            _add_unique(disclosed_gaps, f"cdp:{c_fname}:PLAN_PARSE_WARNING({cdp_sum['plan_parse_warning']})")
        if c_blocked_srcs:
            wave_meta_for_captcha.append({
                "idx": idx_cf,
                "wid": f"cdp:{c_fname}",
                "wnum": idx_cf,
                "order_key": (1, 50, idx_cf, idx_cf),
                "source_u": "CDP",
                "phase_u": "CDP",
                "planned": [],
                "checked": [],
                "blocked": [],
                "captcha_keys": set(),
                "captcha_sources": c_blocked_srcs,
                "exhausted_keys": set(),
                "transient_timeout_keys": [],
            })

    # Multi-audit file tracking (P1-2) keyed by unique (file_index, fname) to avoid cross-folder basename collisions
    file_audit_tracker: dict[tuple[int, str], dict[str, Any]] = {}

    def _count_unique_l3_candidates(its_l: list[Any]) -> int:
        seen_l3: set[tuple[Any, ...]] = set()
        for idx_u, it in enumerate(its_l):
            if not isinstance(it, dict):
                continue
            if not any(
                str(t.get("verification_tier") or "").strip().upper() in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT")
                for t in (it.get("tickets") or [])
                if isinstance(t, dict)
            ):
                continue
            seg_sig = tuple(
                (
                    re.sub(
                        r"^([A-Z0-9]{2})0+(\d+)$",
                        r"\1\2",
                        re.sub(
                            r"[^A-Z0-9]",
                            "",
                            str(s.get("operating_flight_no") or s.get("flight_no") or s.get("flight_number") or "").strip().upper(),
                        ),
                    ),
                    str(s.get("dep_iata") or s.get("dep_airport") or s.get("origin_iata") or s.get("origin") or "").strip().upper(),
                    str(s.get("arr_iata") or s.get("arr_airport") or s.get("dest_iata") or s.get("destination_iata") or s.get("destination") or "").strip().upper(),
                    str(s.get("dep_local") or s.get("departure_local") or s.get("dep_time") or "").strip()[:16],
                )
                for lg in (it.get("legs") or [])
                if isinstance(lg, dict)
                for s in (lg.get("segments") or [])
                if isinstance(s, dict)
            )
            if seg_sig and any(any(x for x in tup) for tup in seg_sig):
                seen_l3.add(("segs", seg_sig))
            else:
                raw_id_u = re.sub(r"-(?:seller|fare)\d+$", "", str(it.get("itinerary_id") or "").strip())
                seen_l3.add(("id", raw_id_u or f"#{idx_u}"))
        return len(seen_l3)

    for idx_w, (idx_f, fname, wa, file_its, audits_in_file) in enumerate(collected_waves, start=1):
        wid = str(wa.get("wave_id") or f"{fname}#w{idx_w}").strip()
        if wid in seen_wave_ids:
            _add_unique(hygiene_warnings, f"DUPLICATE_WAVE_ID({wid})")
        else:
            seen_wave_ids.add(wid)

        f_track = file_audit_tracker.setdefault(
            (idx_f, fname),
            {
                "fname": fname,
                "file_its": file_its,
                "audits_in_file": audits_in_file,
                "trip_reset_ok": False,
                "trip_adult_ok": False,
                "gf_counts_present": False,
                "l3_audit_count": 0,
            },
        )

        phase_u = str(wa.get("phase") or "").strip().upper()
        source_u = str(wa.get("source") or "").strip().upper()

        w_planned: list[tuple[str, str, str, str]] = []  # (ck, disp, src_hint, url_hint)
        for raw_u in _ensure_list_field(wa, "planned_units", wid, blocking_gaps):
            uk = _extract_unit_key(raw_u)
            ck = _canon_key(uk)
            if ck:
                u_sh = str(raw_u.get("source") or "") if isinstance(raw_u, dict) else ""
                u_uh = str(raw_u.get("url") or raw_u.get("booking_url") or "") if isinstance(raw_u, dict) else ""
                w_planned.append((ck, uk, u_sh, u_uh))
                planned_units.setdefault(ck, uk)

        w_checked: list[tuple[str, str, str, str]] = []  # (ck, disp, src_hint, url_hint)
        for raw_u in _ensure_list_field(wa, "checked_units", wid, blocking_gaps):
            uk = _extract_unit_key(raw_u)
            ck = _canon_key(uk)
            if ck:
                u_sh = str(raw_u.get("source") or "") if isinstance(raw_u, dict) else ""
                u_uh = str(raw_u.get("url") or raw_u.get("booking_url") or "") if isinstance(raw_u, dict) else ""
                w_checked.append((ck, uk, u_sh, u_uh))
                checked_units.setdefault(ck, uk)

        w_blocked: list[tuple[str, str, str, bool, str, str]] = []  # (ck, disp, rsn, is_unexec, src_hint, url_hint)
        w_captcha_keys: set[str] = set()
        w_captcha_sources: set[str] = set()
        w_exhausted_keys: set[str] = set()
        w_transient_timeout_keys: list[tuple[str, str]] = []
        for raw_b in _ensure_list_field(wa, "blocked_or_failed_units", wid, blocking_gaps):
            uk, rsn = _parse_blocked_entry(raw_b)
            ck = _canon_key(uk)
            if not ck:
                continue
            b_sh = str(raw_b.get("source") or "") if isinstance(raw_b, dict) else ""
            b_uh = str(raw_b.get("url") or raw_b.get("booking_url") or "") if isinstance(raw_b, dict) else ""
            is_unexec = _is_unexecuted_disclosure(raw_b, rsn)
            w_blocked.append((ck, uk, rsn, is_unexec, b_sh, b_uh))
            if not is_unexec:
                if _is_captcha_or_waf(rsn):
                    w_captcha_keys.add(ck)
                    c_src = _captcha_source_scope(uk, b_sh or source_u, phase_u, extra_url=b_uh)
                    if c_src:
                        w_captcha_sources.add(c_src)
                if _is_timeout_exhausted(rsn):
                    w_exhausted_keys.add(ck)
                elif _is_transient_timeout(rsn):
                    w_transient_timeout_keys.append((ck, uk))
            # Never downgrade a terminal block (CAPTCHA/WAF/EXHAUSTED) to a non-terminal reason regardless of --extra order
            prev_blk = blocked_units.get(ck)
            if prev_blk is None or (not _is_terminal_block(prev_blk[1]) and _is_terminal_block(rsn)) or (not _is_terminal_block(prev_blk[1])):
                blocked_units[ck] = (uk, rsn)
            blocked_unit_unexec[ck] = blocked_unit_unexec.get(ck, True) and is_unexec

        # Validate gf_batch_card_counts (accepts both canonical list-of-dicts AND dict-format mapping)
        gf_batches_list: list[dict[str, Any]] = []
        if "gf_batch_card_counts" in wa and wa["gf_batch_card_counts"] is not None:
            gf_batches_list, gfb_has_invalid = _normalize_gf_batch_card_counts(wa["gf_batch_card_counts"])
            if gfb_has_invalid:
                _add_unique(blocking_gaps, f"GF_BATCH_CARD_COUNTS_INVALID({wid})")
        if gf_batches_list:
            f_track["gf_counts_present"] = True

        trip_hubs_raw = _ensure_list_field(wa, "trip_hubs_checked", wid, blocking_gaps)

        if not w_planned and not w_checked and not w_blocked and not gf_batches_list and not trip_hubs_raw:
            _add_unique(blocking_gaps, f"EMPTY_WAVE_AUDIT({wid})")

        # Google Flights 300-card starvation & near-starvation check (P0-1, P1-1, P2-1, R2-P1-16/18)
        logical_gf_batch_ids: set[str] = set()
        reported_gf_batch_nums: set[str] = set()
        reported_gf_batch_num_dates: set[tuple[str, str]] = set()
        is_followup_phase = any(tok in phase_u for tok in ("FOLLOWUP", "FOLLOW_UP", "SOLO"))
        all_gf_batches_solo = bool(gf_batches_list) and is_followup_phase
        for b_idx, b_rec in enumerate(gf_batches_list, start=1):
            bid = str(b_rec.get("batch_id") or b_rec.get("batch") or b_rec.get("batch_name") or f"batch#{b_idx}").strip()
            bid_base = re.sub(r"(?:[_-]d\d+|[_-]\d{4}-\d{2}-\d{2})$", "", bid.lower())
            bno_val = b_rec.get("batch_no")
            logical_bid = f"no:{bno_val}" if (bno_val is not None and not isinstance(bno_val, bool)) else bid_base
            logical_gf_batch_ids.add(logical_bid)
            dt_s = _norm_date_key(b_rec.get("date"))
            if bno_val is not None and not isinstance(bno_val, bool):
                bn_norm = str(bno_val).strip()
                reported_gf_batch_nums.add(bn_norm)
                if dt_s:
                    reported_gf_batch_num_dates.add((bn_norm, dt_s))
            m_bid_n = re.search(r"(?:^|[:/_-])(?:b|batch[_-]?)(\d+)(?:$|[:/_-])", bid.lower())
            if m_bid_n:
                bn_norm2 = m_bid_n.group(1)
                reported_gf_batch_nums.add(bn_norm2)
                if dt_s:
                    reported_gf_batch_num_dates.add((bn_norm2, dt_s))
            dir_s = _norm_direction(b_rec.get("direction"), fallback=default_dir)
            tot_n = _parse_nonneg_int(b_rec.get("total_cards"))
            counts = b_rec.get("card_counts_by_hub")
            no_flights_ok = _parse_bool_strict(b_rec.get("no_flights_confirmed")) is True

            # Collect expected hubs respecting direction_side (so reverse regional batches LAX,SFO -> PVG,SHA never check PVG/SHA!)
            expected_hubs: list[str] = []
            for eh_key in ("batch_hubs", "expected_hubs", "hubs"):
                eh_val = b_rec.get(eh_key)
                if isinstance(eh_val, list):
                    for h_item in eh_val:
                        hn = _norm_hub_code(h_item)
                        if hn and hn not in expected_hubs:
                            expected_hubs.append(hn)
            is_followup_or_solo = is_followup_phase or any(
                tok in bid.upper() for tok in ("FOLLOWUP", "FOLLOW_UP", "SOLO")
            )
            if (not is_followup_or_solo) or (not expected_hubs):
                for lk_cand in (
                    str(bno_val).strip().lower() if (bno_val is not None and not isinstance(bno_val, bool)) else "",
                    bid.lower(),
                    bid_base,
                ):
                    if lk_cand and lk_cand in base_gf_batch_hubs:
                        for hn in base_gf_batch_hubs[lk_cand]:
                            if hn not in expected_hubs:
                                expected_hubs.append(hn)
                        break
            if not expected_hubs:
                rec_dests = [_norm_hub_code(h) for h in (b_rec.get("destinations") or []) if _norm_hub_code(h)] if isinstance(b_rec.get("destinations"), list) else []
                rec_origs = [_norm_hub_code(h) for h in (b_rec.get("origins") or []) if _norm_hub_code(h)] if isinstance(b_rec.get("origins"), list) else []
                rec_dside = str(b_rec.get("direction_side") or "").strip().lower()
                if rec_dside == "origins" and rec_origs:
                    chosen_side = rec_origs
                elif rec_dside == "destinations" and rec_dests:
                    chosen_side = rec_dests
                elif rec_origs and not rec_dests:
                    chosen_side = rec_origs
                elif rec_dests and not rec_origs:
                    chosen_side = rec_dests
                elif len(q_orig_pool) > len(q_dest_pool) and rec_origs:
                    chosen_side = rec_origs
                else:
                    chosen_side = rec_dests if rec_dests else rec_origs
                for hn in chosen_side:
                    if hn not in expected_hubs:
                        expected_hubs.append(hn)
            if all_gf_batches_solo and not (len(expected_hubs) <= 1 and (not isinstance(counts, dict) or len(counts) <= 1)):
                all_gf_batches_solo = False

            explicit_starved: set[str] = set()
            for sh_raw in (b_rec.get("starved_hubs") or []) if isinstance(b_rec.get("starved_hubs"), list) else []:
                sh_norm = _norm_hub_code(sh_raw)
                if sh_norm:
                    explicit_starved.add(sh_norm)
                    starved_scopes[(sh_norm, dt_s, dir_s)] = None

            if tot_n is None:
                _add_unique(blocking_gaps, f"GF_BATCH_INVALID_TOTAL_CARDS({wid}:{bid})")
                continue
            if tot_n >= 295 and is_multi_day_query and not dt_s:
                _add_unique(blocking_gaps, f"GF_BATCH_MISSING_DATE_ON_MULTIDAY({wid}:{bid})")
            if tot_n >= 295 and (not isinstance(counts, dict) or not counts):
                _add_unique(blocking_gaps, f"GF_BATCH_MISSING_HUB_CARD_COUNTS({wid}:{bid})")
                continue

            norm_counts: dict[str, int] = {}
            if isinstance(counts, dict):
                for raw_h, raw_c in counts.items():
                    h_norm = _norm_hub_code(raw_h)
                    if not h_norm:
                        continue
                    c_n = _parse_nonneg_int(raw_c)
                    if c_n is None:
                        _add_unique(blocking_gaps, f"GF_BATCH_INVALID_HUB_COUNT({wid}:{bid}:{h_norm})")
                        continue
                    norm_counts[h_norm] = c_n
                    sc = (h_norm, dt_s, dir_s)
                    if tot_n >= 295 and c_n <= 10:
                        starved_scopes[sc] = None
                    elif h_norm not in explicit_starved and (
                        (tot_n > 0 and (tot_n < 295 or c_n > 10))
                        or (tot_n == 0 and no_flights_ok)
                    ):
                        resolved_starved_scopes[sc] = None

            # P0-1: Any expected hub absent from card_counts_by_hub on a >=295 saturated batch had 0 rendered cards -> STARVED!
            if tot_n >= 295 and expected_hubs:
                for eh in expected_hubs:
                    if eh not in norm_counts:
                        starved_scopes[(eh, dt_s, dir_s)] = None

            # Helpful non-blocking hint when a solo/follow-up GF batch returns 0 cards without no_flights_confirmed=true
            single_hub_zero = (
                expected_hubs[0]
                if len(expected_hubs) == 1
                else (next(iter(norm_counts)) if (not expected_hubs and len(norm_counts) == 1) else "")
            )
            if tot_n == 0 and (not no_flights_ok) and single_hub_zero:
                _z_scope = f"{single_hub_zero}@{dt_s}" if dt_s else single_hub_zero
                _add_unique(
                    hygiene_warnings,
                    f"GF_ZERO_CARDS_NEED_NO_FLIGHTS_CONFIRMED({wid}:{bid}:{_z_scope}; set no_flights_confirmed=true if GF genuinely has 0 flights)",
                )

            # Collect GF platform coverage synthesis candidates from gf_batch_card_counts
            bmeta_cur: dict[str, Any] = {}
            for lk_m in (
                str(bno_val).strip().lower() if (bno_val is not None and not isinstance(bno_val, bool)) else "",
                bid.lower(),
                bid_base,
            ):
                if lk_m and lk_m in base_gf_batch_meta:
                    bmeta_cur = base_gf_batch_meta[lk_m]
                    break
            cov_origs = (
                [_norm_hub_code(h) for h in (b_rec.get("origins") or []) if _norm_hub_code(h)]
                if isinstance(b_rec.get("origins"), list)
                else []
            ) or list(bmeta_cur.get("origins") or []) or list(q_orig_list)
            cov_dests = (
                [_norm_hub_code(h) for h in (b_rec.get("destinations") or []) if _norm_hub_code(h)]
                if isinstance(b_rec.get("destinations"), list)
                else []
            ) or list(bmeta_cur.get("destinations") or []) or list(q_dest_list)
            cov_dside = str(b_rec.get("direction_side") or bmeta_cur.get("direction_side") or "").strip().lower()
            synth_hubs = list(dict.fromkeys([*expected_hubs, *norm_counts.keys()]))
            if dir_s == "INBOUND":
                is_hub_origin_c = True
                if q_orig_list and not (set(q_orig_list) & set(synth_hubs)):
                    anchor_cands_c = list(q_orig_list)
                else:
                    anchor_cands_c = cov_dests or cov_origs
            elif cov_dside == "origins":
                is_hub_origin_c = True
                anchor_cands_c = cov_dests or list(q_dest_list)
            elif cov_dside == "destinations":
                is_hub_origin_c = False
                anchor_cands_c = cov_origs or list(q_orig_list)
            elif len(q_orig_list) > len(q_dest_list) and q_dest_list and not (set(synth_hubs) <= set(q_dest_list)):
                is_hub_origin_c = True
                anchor_cands_c = cov_dests or list(q_dest_list)
            else:
                is_hub_origin_c = False
                anchor_cands_c = cov_origs or list(q_orig_list)
            eff_dt_c = dt_s or (
                f"{dep_s_base}..{ret_s_base}" if (q_is_rt_default and dep_s_base and ret_s_base) else dep_s_base
            )
            ps_hint_c = (
                "ROUND_TRIP"
                if (
                    (".." in eff_dt_c and bool(ret_s_base))
                    or dir_s == "ROUND_TRIP"
                    or "ROUND_TRIP" in phase_u
                    or (q_is_rt_default and dir_s not in ("OUTBOUND", "INBOUND"))
                )
                else "ONE_WAY"
            )
            if not synth_hubs:
                synth_hubs = cov_origs if is_hub_origin_c else cov_dests
            def _clean_metro_q_lbl(val: Any) -> str:
                s_q = str(val or "").strip()
                if not s_q or "/" in s_q or "," in s_q or len(s_q) <= 3:
                    return ""
                return s_q

            def _derive_metro_q_lbl(iata_l: list[str]) -> str:
                if len(iata_l) < 2:
                    return ""
                try:
                    from search_engine import _radar_origin_label as _se_rad_lbl
                    ml = str(_se_rad_lbl(iata_l) or "").strip()
                    if ml and len(ml) > 3 and "/" not in ml and "," not in ml:
                        return ml
                except Exception:
                    pass
                return ""

            if is_hub_origin_c:
                explicit_metro_c = _clean_metro_q_lbl(
                    b_rec.get("destination_query")
                    or bmeta_cur.get("destination_query")
                    or (bmeta_cur.get("origin_query") if dir_s == "INBOUND" else "")
                )
            else:
                explicit_metro_c = _clean_metro_q_lbl(b_rec.get("origin_query") or bmeta_cur.get("origin_query"))
            derived_metro_c = explicit_metro_c or _derive_metro_q_lbl(anchor_cands_c)

            for sh_c in synth_hubs:
                gf_batch_seen_hub_dates.add((sh_c, eff_dt_c))
                c_val_c = norm_counts.get(sh_c)
                if c_val_c is not None and c_val_c > 0:
                    st_gf_c = "PRICED"
                elif tot_n == 0 and no_flights_ok:
                    st_gf_c = "NO_FARE"
                elif c_val_c == 0 and 0 < tot_n < 295:
                    st_gf_c = "NO_FARE"
                elif c_val_c is None and 0 < tot_n < 295:
                    st_gf_c = "PRICED"
                else:
                    continue
                gf_coverage_records.append(
                    {
                        "hub": sh_c,
                        "anchor_cands": list(anchor_cands_c),
                        "metro_hint": derived_metro_c,
                        "explicit_metro_query": explicit_metro_c,
                        "is_hub_origin": is_hub_origin_c,
                        "date_cond": eff_dt_c,
                        "purchase_structure": ps_hint_c,
                        "status": st_gf_c,
                    }
                )

        # Phase / source classification (P0-2, P0-3, P1-2, P1-6)
        is_pure_l3 = ("L3" in phase_u or "CHECKOUT" in phase_u) and ("L1" not in phase_u and "L2" not in phase_u)
        if is_pure_l3:
            f_track["l3_audit_count"] += 1
        has_non_explore_checked = any(
            _mentions_google_flights(u_disp)
            or _mentions_trip_com(u_disp)
            or bool(re.match(r"^(?:gf|trip|l[123])[:/_-]", u_disp, flags=re.IGNORECASE))
            for _, u_disp, _, _ in w_checked
        )
        is_pure_explore = (
            ("EXPLORE" in phase_u)
            and not any(tok in phase_u for tok in ("L1", "L2", "L3", "BATCH", "FOLLOWUP", "FOLLOW_UP", "DEEP", "TRIP", "SOLO"))
            and not gf_batches_list
            and not trip_hubs_raw
            and not has_non_explore_checked
        )

        has_trip_ticket = (audits_in_file == 1) and any(
            "trip.com" in str(t.get("seller") or "").lower()
            for it in file_its
            if isinstance(it, dict)
            for t in (it.get("tickets") or [])
            if isinstance(t, dict)
        )
        has_gf_ticket = (audits_in_file == 1) and any(
            "google" in str(t.get("seller") or "").lower()
            for it in file_its
            if isinstance(it, dict)
            for t in (it.get("tickets") or [])
            if isinstance(t, dict)
        )
        touches_trip_l1_l2 = (not is_pure_l3) and (
            _mentions_trip_com(phase_u)
            or _mentions_trip_com(source_u)
            or bool(trip_hubs_raw)
            or has_trip_ticket
            or any(_mentions_trip_com(u_disp) for _, u_disp, _, _ in w_checked)
        )
        touches_gf_l1_l2 = (not is_pure_l3) and (not is_pure_explore) and (
            _mentions_google_flights(phase_u)
            or _mentions_google_flights(source_u)
            or has_gf_ticket
            or any(_mentions_google_flights(u_disp) for _, u_disp, _, _ in w_checked)
        )
        if touches_gf_l1_l2:
            any_gf_wave_audited = True
            all_checked_gf_batch_nums.update(reported_gf_batch_nums)
            # Fallback GF coverage synthesis from checked_units for hubs/dates not already emitted by gf_batch_card_counts
            for _, u_disp_gf, u_sh_gf, _ in w_checked:
                if not (
                    _mentions_google_flights(u_disp_gf)
                    or _mentions_google_flights(u_sh_gf)
                    or _mentions_google_flights(phase_u)
                    or _mentions_google_flights(source_u)
                ):
                    continue
                m_udt_p = re.search(r"(?<![0-9])(20\d{2}-\d{2}-\d{2}\.\.20\d{2}-\d{2}-\d{2})(?![0-9])", u_disp_gf)
                m_udt_s = re.search(r"(?<![0-9])(20\d{2}-\d{2}-\d{2})(?![0-9])", u_disp_gf)
                u_dt_gf = (
                    m_udt_p.group(1)
                    if m_udt_p
                    else (
                        m_udt_s.group(1)
                        if m_udt_s
                        else (f"{dep_s_base}..{ret_s_base}" if (q_is_rt_default and dep_s_base and ret_s_base) else dep_s_base)
                    )
                )
                u_ps_gf = (
                    "ROUND_TRIP"
                    if ((".." in u_dt_gf and bool(ret_s_base)) or "ROUND_TRIP" in phase_u or "ROUND_TRIP" in u_disp_gf.upper() or q_is_rt_default)
                    else "ONE_WAY"
                )
                m_arr_u = re.split(r"<->|->|→|⇄|(?<=[A-Z]{3})-(?=[A-Z]{3})", u_disp_gf)
                if len(m_arr_u) >= 2:
                    u_o_l = sorted(_extract_iata_tokens(m_arr_u[0]))
                    u_d_l = sorted(_extract_iata_tokens(m_arr_u[1]))
                    if u_o_l and u_d_l:
                        if len(u_o_l) > len(u_d_l):
                            for uh in u_o_l:
                                if (uh, u_dt_gf) not in gf_batch_seen_hub_dates:
                                    gf_coverage_records.append({"hub": uh, "anchor_cands": u_d_l, "is_hub_origin": True, "date_cond": u_dt_gf, "purchase_structure": u_ps_gf, "status": "PRICED"})
                        else:
                            for uh in u_d_l:
                                if (uh, u_dt_gf) not in gf_batch_seen_hub_dates:
                                    gf_coverage_records.append({"hub": uh, "anchor_cands": u_o_l, "is_hub_origin": False, "date_cond": u_dt_gf, "purchase_structure": u_ps_gf, "status": "PRICED"})
                        continue
                u_hubs_gf = sorted(_unit_linked_hubs(u_disp_gf))
                u_is_orig_side = len(q_orig_list) > len(q_dest_list) and bool(q_dest_list)
                u_anchors = list(q_dest_list) if u_is_orig_side else list(q_orig_list)
                u_metro_hint = ""
                if len(u_anchors) >= 2:
                    try:
                        from search_engine import _radar_origin_label as _se_rad_lbl_u
                        _uml = str(_se_rad_lbl_u(u_anchors) or "").strip()
                        if _uml and len(_uml) > 3 and "/" not in _uml and "," not in _uml:
                            u_metro_hint = _uml
                    except Exception:
                        pass
                for uh in u_hubs_gf:
                    if uh in u_anchors:
                        continue
                    if (uh, u_dt_gf) not in gf_batch_seen_hub_dates:
                        gf_coverage_records.append({"hub": uh, "anchor_cands": u_anchors, "metro_hint": u_metro_hint, "explicit_metro_query": "", "is_hub_origin": u_is_orig_side, "date_cond": u_dt_gf, "purchase_structure": u_ps_gf, "status": "PRICED"})

        # P0-2 + R2-P1-18 + R3 exact date-pair match: GF L1/follow-up waves with checked units or GF tickets MUST report gf_batch_card_counts for EVERY checked (batch, full_date)
        if touches_gf_l1_l2 and (w_checked or has_gf_ticket):
            if not gf_batches_list:
                _add_unique(blocking_gaps, f"GF_BATCH_CARD_COUNTS_MISSING({wid})")
            else:
                for _, u_disp, _, _ in w_checked:
                    if not (_mentions_google_flights(u_disp) or _mentions_google_flights(phase_u) or _mentions_google_flights(source_u)):
                        continue
                    m_cbn = re.search(r"(?:^|[:/_-])(?:b|batch[_-]?)(\d+)(?:$|[:/_-])", u_disp.lower())
                    if not m_cbn:
                        continue
                    cbn = m_cbn.group(1)
                    all_checked_gf_batch_nums.add(cbn)
                    m_cdt_pair = re.search(r"\b(20\d{2}-\d{2}-\d{2}\.\.20\d{2}-\d{2}-\d{2})\b", u_disp)
                    m_cdt_single = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", u_disp)
                    cdt = m_cdt_pair.group(1) if m_cdt_pair else (m_cdt_single.group(1) if m_cdt_single else "")
                    if cbn not in reported_gf_batch_nums:
                        _add_unique(blocking_gaps, f"GF_BATCH_CARD_COUNTS_INCOMPLETE({wid}:b{cbn})")
                    elif cdt and is_multi_day_query and not any(
                        r_bn == cbn and r_dt == cdt for r_bn, r_dt in reported_gf_batch_num_dates
                    ):
                        _add_unique(blocking_gaps, f"GF_BATCH_CARD_COUNTS_INCOMPLETE({wid}:b{cbn}@{cdt})")

        # P0-3, P1-6 & R2-P1-18: Enforce Trip.com filter reset AND standard adult strictly when Trip L1/L2 actually executed
        trip_reset_val = _parse_bool_strict(wa.get("trip_filter_reset_confirmed"))
        trip_adult_val = _parse_bool_strict(wa.get("trip_standard_adult_confirmed"))
        if trip_reset_val is True and not is_pure_l3:
            f_track["trip_reset_ok"] = True
        if trip_adult_val is True and not is_pure_l3:
            f_track["trip_adult_ok"] = True
        if touches_trip_l1_l2 and (w_checked or has_trip_ticket or bool(trip_hubs_raw)):
            if trip_reset_val is not True:
                _add_unique(blocking_gaps, f"TRIP_FILTER_RESET_UNCONFIRMED({wid})")
            if trip_adult_val is not True:
                _add_unique(blocking_gaps, f"TRIP_STANDARD_ADULT_UNCONFIRMED({wid})")

        # P0-5 & R2-P1-4: Multi-day Branch-and-Bound completeness & atomic hub window guards
        wave_uninspected_c_keys: list[str] = []
        for uv in _ensure_list_field(wa, "uninspected_dates_below_vbest", wid, blocking_gaps):
            uv_k = _extract_unit_key(uv)
            uv_ck = _canon_key(uv_k)
            if uv_ck:
                wave_uninspected_c_keys.append(uv_ck)
                uninspected_vbest_items.setdefault(uv_ck, uv_k)

        md_present = "multi_day_window_complete" in wa and wa["multi_day_window_complete"] is not None
        md_val = _parse_bool_strict(wa.get("multi_day_window_complete")) if md_present else None

        # Same-wave hub_windows_checked combines with AND; cross-wave resolution allowed by a later wave with all-True
        wave_hw_status: dict[tuple[str, str, str], bool] = {}
        wave_hw_term_blk: dict[tuple[str, str, str], bool] = {}
        for hw in _ensure_list_field(wa, "hub_windows_checked", wid, blocking_gaps):
            if isinstance(hw, dict) and str(hw.get("hub") or "").strip():
                hw_src = _norm_source_family(str(hw.get("source") or phase_u or "BROWSER"))
                hw_hub = _norm_hub_code(hw.get("hub"))
                hw_dir = _norm_direction(hw.get("direction"), fallback=default_dir)
                hw_done = _parse_bool_strict(hw.get("window_complete")) is True
                hw_key = (hw_src, hw_hub, hw_dir)
                if hw_key in wave_hw_status:
                    wave_hw_status[hw_key] = wave_hw_status[hw_key] and hw_done
                else:
                    wave_hw_status[hw_key] = hw_done
                hw_rsn = " ".join(str(hw.get(k) or "") for k in ("status", "reason", "error")).strip()
                if _is_terminal_block(hw_rsn):
                    wave_hw_term_blk[hw_key] = True
                elif not hw_done and any(
                    _is_terminal_block(b_rsn)
                    and (hw_hub in _unit_linked_hubs(b_disp))
                    and (hw_src == "BROWSER" or _norm_source_family(b_disp) == hw_src)
                    for _, b_disp, b_rsn, _, _, _ in w_blocked
                ):
                    wave_hw_term_blk[hw_key] = True
        for hw_key, hw_all_done in wave_hw_status.items():
            split_hub_windows[hw_key] = bool(split_hub_windows.get(hw_key)) or hw_all_done
            if wave_hw_term_blk.get(hw_key):
                split_hub_terminally_blocked[hw_key] = True

        if md_val is False:
            incomplete_window_waves.append(
                (wid, wave_uninspected_c_keys, [ck for ck, _, _, _ in w_planned], [ck for ck, _, _, _ in w_checked], list(wave_hw_status.keys()))
            )
        elif md_present and md_val is None:
            _add_unique(blocking_gaps, f"WAVE_AUDIT_INVALID_FIELD({wid}:multi_day_window_complete)")
        elif is_multi_day_query and (not is_pure_l3) and (not is_pure_explore) and w_checked and md_val is not True:
            _add_unique(blocking_gaps, f"MULTI_DAY_WINDOW_UNCONFIRMED({wid})")

        # Dynamic leads (P0-4 + R2-P0-6 + R3 execution timeline & structured dict key check; A3 prose hygiene note)
        for dl_idx, dl in enumerate(_ensure_list_field(wa, "dynamic_leads", wid, blocking_gaps), start=1):
            lk = _extract_unit_key(dl)
            lck = _canon_key(lk)
            if not lck:
                if isinstance(dl, dict):
                    _add_unique(blocking_gaps, f"DYNAMIC_LEAD_UNPARSEABLE_STRUCTURED({wid}:#{dl_idx})")
                continue
            if _is_prose_dynamic_lead(dl, lk):
                snip = lk[:48] + ("..." if len(lk) > 48 else "")
                _add_unique(hygiene_warnings, f"DYNAMIC_LEAD_PROSE_NOTE({wid}:{snip}; move prose to 'notes')")
                continue
            if isinstance(dl, dict):
                dl_st_raw = str(dl.get("status") or "OPEN").strip().upper()
                dl_fields = [str(dl.get(k) or "").strip() for k in ("status", "reason", "error") if str(dl.get(k) or "").strip()]
                dl_cap_rsn = next((fv for fv in dl_fields if _is_captcha_or_waf(fv)), "")
                dl_lgn_rsn = next((fv for fv in dl_fields if _is_login_or_access_wall(fv)), "")
                dl_trm_rsn = next((fv for fv in dl_fields if _is_terminal_block(fv)), "")
                dl_tto_rsn = next((fv for fv in dl_fields if _is_transient_timeout(fv)), "")
                dl_src_h = str(dl.get("source") or dl.get("provider") or "")
                dl_url_h = str(dl.get("url") or dl.get("booking_url") or "")
                dl_is_unexec = _is_unexecuted_disclosure(dl, " ".join(dl_fields))
            else:
                dl_st_raw = "OPEN"
                dl_cap_rsn = dl_lgn_rsn = dl_trm_rsn = dl_tto_rsn = dl_src_h = dl_url_h = ""
                dl_is_unexec = False
            if dl_st_raw in {"CHECKED", "PRICED", "VERIFIED", "DONE", "NO_FARE", "FOUND"} and not dl_cap_rsn and not dl_is_unexec:
                resolved_dynamic_leads.add(lck)
                w_checked.append((lck, lk, dl_src_h, dl_url_h))
                checked_units.setdefault(lck, lk)
            elif dl_st_raw in {"RESOLVED", "DISMISSED"} and not dl_cap_rsn:
                resolved_dynamic_leads.add(lck)
            elif dl_cap_rsn or dl_lgn_rsn or dl_trm_rsn or dl_st_raw in {"BLOCKED", "BLOCKED_BY_CAPTCHA", "BLOCKED_BY_WAF"}:
                eff_dl_rsn = dl_cap_rsn or dl_lgn_rsn or dl_trm_rsn or dl_st_raw
                resolved_dynamic_leads.add(lck)
                _add_unique(disclosed_gaps, f"{lk}:{eff_dl_rsn}")
                _record_disclosed_gap_rec(lk, eff_dl_rsn, source_hint=dl_src_h or source_u, attempted=0 if dl_is_unexec else 1)
                w_blocked.append((lck, lk, eff_dl_rsn, dl_is_unexec, dl_src_h, dl_url_h))
                if not dl_is_unexec:
                    if _is_captcha_or_waf(eff_dl_rsn):
                        w_captcha_keys.add(lck)
                        c_src_dl = _captcha_source_scope(lk, dl_src_h or source_u, phase_u, extra_url=dl_url_h)
                        if c_src_dl:
                            w_captcha_sources.add(c_src_dl)
                    elif _is_timeout_exhausted(eff_dl_rsn):
                        w_exhausted_keys.add(lck)
                prev_b = blocked_units.get(lck)
                if prev_b is None or not _is_terminal_block(prev_b[1]):
                    blocked_units[lck] = (lk, eff_dl_rsn)
                blocked_unit_unexec[lck] = blocked_unit_unexec.get(lck, True) and dl_is_unexec
            elif dl_tto_rsn and not dl_is_unexec:
                w_blocked.append((lck, lk, dl_tto_rsn, False, dl_src_h, dl_url_h))
                w_transient_timeout_keys.append((lck, lk))
                prev_b = blocked_units.get(lck)
                if prev_b is None or not _is_terminal_block(prev_b[1]):
                    blocked_units[lck] = (lk, dl_tto_rsn)
                blocked_unit_unexec[lck] = False
            else:
                open_dynamic_leads.setdefault(lck, lk)
        for rl in _ensure_list_field(wa, "resolved_leads", wid, blocking_gaps):
            rk = _canon_key(_extract_unit_key(rl))
            if rk:
                resolved_dynamic_leads.add(rk)

        # Same-wave contradiction guard (R2-P0-6 / P1-17): same key cannot be BOTH CAPTCHA/EXHAUSTED-blocked AND checked in one wave
        w_checked_map = {ck: disp for ck, disp, _, _ in w_checked}
        for ck_cap in sorted(w_captcha_keys):
            if ck_cap in w_checked_map:
                _add_unique(blocking_gaps, f"CAPTCHA_SAME_WAVE_CONTRADICTION({wid}:{w_checked_map[ck_cap]})")
        for ck_exh in sorted(w_exhausted_keys):
            if ck_exh in w_checked_map:
                _add_unique(blocking_gaps, f"TIMEOUT_EXHAUSTED_SAME_WAVE_CONTRADICTION({wid}:{w_checked_map[ck_exh]})")

        # Cross-stage deterministic execution order key (EXPLORE=90 < GF=100 < TRIP=200 < L3=300); honor explicit phase first!
        wid_low = wid.lower()
        if is_pure_l3 or re.search(r"(?:^|[_-])l3(?:$|[_-])", wid_low):
            stage_rank = 300
        elif is_pure_explore:
            stage_rank = 90
        elif _mentions_google_flights(phase_u) and not _mentions_trip_com(phase_u):
            stage_rank = 100
        elif _mentions_trip_com(phase_u) and not _mentions_google_flights(phase_u):
            stage_rank = 200
        elif touches_trip_l1_l2 and not touches_gf_l1_l2:
            stage_rank = 200
        elif touches_gf_l1_l2 and not touches_trip_l1_l2:
            stage_rank = 100
        else:
            stage_rank = 100
        explicit_seq = _parse_nonneg_int(wa.get("global_wave_seq") if wa.get("global_wave_seq") is not None else wa.get("wave_seq"))
        wnum_val = _extract_wave_num(wid)
        if explicit_seq is not None:
            w_order_key = (0, explicit_seq, wnum_val if wnum_val is not None else idx_w, idx_w)
        else:
            w_order_key = (1, stage_rank, wnum_val if wnum_val is not None else idx_w, idx_w)

        wave_meta_for_captcha.append(
            {
                "idx": idx_w,
                "wid": wid,
                "wnum": wnum_val,
                "order_key": w_order_key,
                "source_u": source_u,
                "phase_u": phase_u,
                "planned": w_planned,
                "checked": w_checked,
                "blocked": w_blocked,
                "captcha_keys": w_captcha_keys,
                "captcha_sources": w_captcha_sources,
                "exhausted_keys": w_exhausted_keys,
                "transient_timeout_keys": w_transient_timeout_keys,
            }
        )

        # Short-wave capacity hygiene checks (P2-1 / v1.2.2 P2-02: regular GF counts logical batches <=3; pure single-hub GF_FOLLOWUP caps actual solo pages <=6) & cumulative Trip.com budget tracking
        if all_gf_batches_solo and len(gf_batches_list) > 0:
            gf_batch_cap = 6
            gf_batch_count = max(len(logical_gf_batch_ids), len(gf_batches_list))
        else:
            gf_batch_cap = 3
            gf_batch_count = len(logical_gf_batch_ids)
        if gf_batch_count > gf_batch_cap:
            _add_unique(hygiene_warnings, f"WAVE_CAPACITY_EXCEEDED({wid}:gf_batches={gf_batch_count}>{gf_batch_cap})")
        wave_trip_hub_set: set[str] = set()
        if trip_hubs_raw:
            wave_trip_hub_set.update(_norm_hub_code(h) for h in trip_hubs_raw if _norm_hub_code(h))
        elif touches_trip_l1_l2:
            for _, u_disp, _, _ in w_checked:
                u_clean = re.sub(r"(?:(?<=[^A-Za-z])|^)(?:round|multi|one[_-]?way)[_-]?trip(?=$|[^A-Za-z])", " ", u_disp, flags=re.IGNORECASE)
                m_th = re.search(r"(?:^|[:/_.\-\s])trip(?:\.com)?[:/_-]([A-Za-z]{3})(?:$|[:/_.\-\s])", u_clean, flags=re.IGNORECASE)
                if m_th:
                    wave_trip_hub_set.add(m_th.group(1).upper())
        trip_hub_n = len(wave_trip_hub_set)
        if trip_hub_n > 6:
            _add_unique(hygiene_warnings, f"WAVE_CAPACITY_EXCEEDED({wid}:trip_hubs={trip_hub_n}>6)")
        if touches_trip_l1_l2 and not is_pure_l3:
            cumulative_trip_hubs.update(wave_trip_hub_set)
            # Count actual executed Trip views (checked + executed blocked retries)
            exec_trip_views_w = sum(
                1 for _, u_d, u_sh, _ in w_checked if (_mentions_trip_com(u_d) or _mentions_trip_com(u_sh) or _mentions_trip_com(phase_u) or _mentions_trip_com(source_u))
            ) + sum(
                1 for _, b_d, _, is_unex, b_sh, _ in w_blocked
                if (not is_unex) and (_mentions_trip_com(b_d) or _mentions_trip_com(b_sh) or _mentions_trip_com(phase_u) or _mentions_trip_com(source_u))
            )
            explicit_tv = _parse_nonneg_int(wa.get("trip_views_executed"))
            if explicit_tv is not None:
                exec_trip_views_w = max(exec_trip_views_w, explicit_tv)
            cumulative_trip_views += exec_trip_views_w
        if is_pure_l3:
            l3_explicit = _parse_nonneg_int(wa.get("l3_candidates_checked")) or 0
            l3_file_cnt = _count_unique_l3_candidates(file_its) if audits_in_file == 1 else 0
            l3_n = max(l3_explicit, l3_file_cnt) if l3_file_cnt > 0 else max(l3_explicit, len(w_checked))
            if l3_n > 2:
                _add_unique(hygiene_warnings, f"L3_WAVE_CAPACITY_EXCEEDED({wid}:l3_items={l3_n}>2)")

    # P1-2: Multi-audit file-level seller checks (prevents wave_audits:[...] from bypassing Trip/GF/L3 checks)
    for (_, fn_m), ft in file_audit_tracker.items():
        if ft["audits_in_file"] <= 1:
            continue
        f_its = ft["file_its"]
        has_non_l3_trip = any(
            "trip.com" in str(t.get("seller") or "").lower()
            and str(t.get("verification_tier") or "").strip().upper() not in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT")
            for it in f_its
            if isinstance(it, dict)
            for t in (it.get("tickets") or [])
            if isinstance(t, dict)
        )
        if has_non_l3_trip and not ft["trip_reset_ok"]:
            _add_unique(blocking_gaps, f"TRIP_FILTER_RESET_UNCONFIRMED({fn_m})")
        if has_non_l3_trip and not ft["trip_adult_ok"]:
            _add_unique(blocking_gaps, f"TRIP_STANDARD_ADULT_UNCONFIRMED({fn_m})")
        has_non_l3_gf = any(
            "google" in str(t.get("seller") or "").lower()
            and str(t.get("verification_tier") or "").strip().upper() not in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT")
            for it in f_its
            if isinstance(it, dict)
            for t in (it.get("tickets") or [])
            if isinstance(t, dict)
        )
        if has_non_l3_gf and not ft["gf_counts_present"]:
            _add_unique(blocking_gaps, f"GF_BATCH_CARD_COUNTS_MISSING({fn_m})")
        l3_file_total = _count_unique_l3_candidates(f_its)
        if ft["l3_audit_count"] > 0 and l3_file_total > 2 * ft["l3_audit_count"]:
            _add_unique(hygiene_warnings, f"L3_WAVE_CAPACITY_EXCEEDED({fn_m}:l3_items={l3_file_total}>{2 * ft['l3_audit_count']})")

    # Cumulative Trip.com budget notice across waves (soft cap: <=20 hubs, <=70 views — non-blocking hygiene warning)
    if len(cumulative_trip_hubs) > 20:
        _add_unique(hygiene_warnings, f"TRIP_BUDGET_EXCEEDED(hubs={len(cumulative_trip_hubs)}>20)")
    if cumulative_trip_views > 70:
        _add_unique(hygiene_warnings, f"TRIP_BUDGET_EXCEEDED(views={cumulative_trip_views}>70)")

    # Cross-wave cumulative transient timeout tracking (in global execution order: 2 failures -> exhausted; 3rd+ attempt -> non-blocking hygiene warning)
    ordered_waves = sorted(wave_meta_for_captcha, key=lambda w: w["order_key"])
    timeout_fail_counts: dict[str, int] = {}
    auto_exhausted_by_wave: set[str] = set()
    for wm_t in ordered_waves:
        # Check any executed check/blocked attempt on keys already exhausted in earlier waves
        for ck_e, disp_e, _, _ in wm_t["checked"]:
            if ck_e in auto_exhausted_by_wave:
                _add_unique(hygiene_warnings, f"TIMEOUT_RETRY_LIMIT_EXCEEDED({wm_t['wid']}:{disp_e})")
        for ck_b, disp_b, _, is_unex_b, _, _ in wm_t["blocked"]:
            if (not is_unex_b) and ck_b in auto_exhausted_by_wave:
                _add_unique(hygiene_warnings, f"TIMEOUT_RETRY_LIMIT_EXCEEDED({wm_t['wid']}:{disp_b})")
        # Advance cumulative transient timeout counter for this wave
        for ck_tt, _ in wm_t.get("transient_timeout_keys") or []:
            timeout_fail_counts[ck_tt] = timeout_fail_counts.get(ck_tt, 0) + 1
            if timeout_fail_counts[ck_tt] >= 2:
                auto_exhausted_by_wave.add(ck_tt)
                wm_t["exhausted_keys"].add(ck_tt)
        for ck_ex in wm_t["exhausted_keys"]:
            auto_exhausted_by_wave.add(ck_ex)

    # P0-4 + R2-P0-6 + R3 cross-stage ordering & no retroactive blocking & unexecuted disclosure exclusion:
    # v1.2: cross-wave CAPTCHA retry & timeout retry limit are downgraded to non-blocking hygiene_warnings + disclosed_gaps
    # (runtime AI strictly enforces zero-bypass CAPTCHA; merge script never deadlocks manual / IP-switch reruns).
    for wm_src in ordered_waves:
        if not wm_src["captcha_keys"] and not wm_src["captcha_sources"] and not wm_src["exhausted_keys"]:
            continue
        for wm_dst in ordered_waves:
            if wm_dst["idx"] == wm_src["idx"] and wm_dst["wid"] == wm_src["wid"]:
                continue
            if wm_dst["order_key"] <= wm_src["order_key"]:
                continue
            # Build set of keys in wm_dst that ONLY appear as unexecuted disclosures (attempted=0 / SKIPPED_*)
            dst_exec_checked_keys = {ck for ck, _, _, _ in wm_dst["checked"]}
            dst_exec_blocked_keys = {ck for ck, _, _, is_unex, _, _ in wm_dst["blocked"] if not is_unex}
            dst_unexec_only_keys = {
                ck for ck, _, _, is_unex, _, _ in wm_dst["blocked"]
                if is_unex and ck not in dst_exec_checked_keys and ck not in dst_exec_blocked_keys
            }
            dst_events: list[tuple[str, str, str, str]] = []
            for ck, disp, sh, uh in wm_dst["planned"]:
                if ck not in dst_unexec_only_keys:
                    dst_events.append((ck, disp, sh, uh))
            for ck, disp, sh, uh in wm_dst["checked"]:
                dst_events.append((ck, disp, sh, uh))
            for ck, disp, _, is_unex, sh, uh in wm_dst["blocked"]:
                if not is_unex:
                    dst_events.append((ck, disp, sh, uh))
            for ck, disp, sh, uh in dst_events:
                if ck in wm_src["captcha_keys"]:
                    _cap_notice = f"CAPTCHA_RETRY_FORBIDDEN({wm_dst['wid']}:{disp})"
                    _add_unique(hygiene_warnings, _cap_notice)
                    _add_unique(disclosed_gaps, _cap_notice)
                elif wm_src["captcha_sources"]:
                    dst_src = _captcha_source_scope(disp, sh or wm_dst["source_u"], wm_dst["phase_u"], extra_url=uh)
                    if dst_src and dst_src in wm_src["captcha_sources"]:
                        _cap_src_notice = f"CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES({wm_dst['wid']}:{dst_src}:{disp})"
                        _add_unique(hygiene_warnings, _cap_src_notice)
                        _add_unique(disclosed_gaps, _cap_src_notice)
                if ck in wm_src["exhausted_keys"]:
                    _add_unique(hygiene_warnings, f"TIMEOUT_RETRY_LIMIT_EXCEEDED({wm_dst['wid']}:{disp})")

    # Base GF planned batch reconciliation: track uncovered planned batches into disclosed_gaps & uncovered_planned_gf_batches
    # Strictly reconcile against GF units & card counts ONLY (never let Trip.com or a different fixed-anchor group like PVG..WNZ falsely cover YIW!)
    gf_was_captcha_halted = any("GF" in (wm.get("captcha_sources") or set()) for wm in ordered_waves)
    planned_gf_batch_recs: list[tuple[str, set[str], set[str]]] = []
    seen_planned_bno: set[str] = set()
    for bb in _all_planned_gf_batches:
        if isinstance(bb, dict) and bb.get("batch_no") is not None and not isinstance(bb.get("batch_no"), bool):
            bn_s = str(bb.get("batch_no")).strip()
            if bn_s and bn_s not in seen_planned_bno:
                seen_planned_bno.add(bn_s)
                bb_o = {_norm_hub_code(x) for x in (bb.get("origins") or []) if _norm_hub_code(x)}
                bb_d = {_norm_hub_code(x) for x in (bb.get("destinations") or []) if _norm_hub_code(x)}
                planned_gf_batch_recs.append((bn_s, bb_o, bb_d))
    uncovered_planned_gf_batches: list[str] = []
    if planned_gf_batch_recs and (any_gf_wave_audited or (require_wave_audit and extra_wave_records)):
        gf_only_units: list[str] = []
        for wm_gf in ordered_waves:
            for _, u_d, u_sh, _ in [*wm_gf["planned"], *wm_gf["checked"]]:
                if _mentions_google_flights(u_d) or _mentions_google_flights(u_sh) or _mentions_google_flights(wm_gf["source_u"]) or _mentions_google_flights(wm_gf["phase_u"]):
                    gf_only_units.append(u_d)
            for _, b_d, _, _, b_sh, _ in wm_gf["blocked"]:
                if _mentions_google_flights(b_d) or _mentions_google_flights(b_sh) or _mentions_google_flights(wm_gf["source_u"]) or _mentions_google_flights(wm_gf["phase_u"]):
                    gf_only_units.append(b_d)
        gf_only_text = " ".join(gf_only_units).lower()
        distinct_orig_groups = {frozenset(o_s) for _, o_s, _ in planned_gf_batch_recs if o_s}
        single_orig_group = next(iter(distinct_orig_groups)) if len(distinct_orig_groups) == 1 else set()
        distinct_dest_groups = {frozenset(d_s) for _, _, d_s in planned_gf_batch_recs if d_s}
        single_dest_group = next(iter(distinct_dest_groups)) if len(distinct_dest_groups) == 1 else set()
        covered_gf_od_pairs: set[tuple[str, str]] = set()
        for u_v in gf_only_units:
            u_str = str(u_v or "").strip()
            if not u_str:
                continue
            m_arrow = re.split(r"<->|->|→|⇄|(?<=[A-Z]{3})-(?=[A-Z]{3})", u_str)
            if len(m_arrow) >= 2:
                u_o_toks = _extract_iata_tokens(m_arrow[0])
                u_d_toks = _extract_iata_tokens(m_arrow[1])
                for o_t in u_o_toks:
                    for d_t in u_d_toks:
                        if o_t != d_t:
                            covered_gf_od_pairs.add((o_t, d_t))
                            if "<->" in u_str or "⇄" in u_str:
                                covered_gf_od_pairs.add((d_t, o_t))
                continue
            seg_parts = [p for p in re.split(r"[:|/]", u_str) if p.strip()]
            ap_groups = [_extract_iata_tokens(p) for p in seg_parts]
            ap_groups = [g for g in ap_groups if g]
            if len(ap_groups) >= 2:
                for o_t in ap_groups[0]:
                    for d_t in ap_groups[1]:
                        if o_t != d_t:
                            covered_gf_od_pairs.add((o_t, d_t))
            elif len(ap_groups) == 1:
                # Single-airport follow-up unit (e.g. "gf:MAD:2027-02-05") ONLY covers pairs when the fixed anchor side has 1 unambiguous group!
                if single_orig_group and not (ap_groups[0] <= single_orig_group):
                    for o_t in single_orig_group:
                        for d_t in ap_groups[0]:
                            if o_t != d_t:
                                covered_gf_od_pairs.add((o_t, d_t))
                elif single_dest_group and not (ap_groups[0] <= single_dest_group):
                    for o_t in ap_groups[0]:
                        for d_t in single_dest_group:
                            if o_t != d_t:
                                covered_gf_od_pairs.add((o_t, d_t))
        for bn_req, bb_o, bb_d in planned_gf_batch_recs:
            if bn_req in all_checked_gf_batch_nums:
                continue
            if re.search(rf"(?:^|[:/_.\-\s])(?:b|batch[_-]?){re.escape(bn_req)}(?:$|[:/_.\-\s])", gf_only_text):
                continue
            req_pairs = {(o, d) for o in bb_o for d in bb_d if o != d}
            if req_pairs and req_pairs.issubset(covered_gf_od_pairs):
                continue
            uncovered_planned_gf_batches.append(f"b{bn_req}")
            rsn_u_gf = "SKIPPED_SOURCE_BLOCKED" if gf_was_captcha_halted else "GF_PLANNED_BATCH_UNCOVERED"
            _add_unique(disclosed_gaps, f"gf:b{bn_req}:{rsn_u_gf}")
            _record_disclosed_gap_rec(f"gf:b{bn_req}", rsn_u_gf, source_hint="GF", attempted=0)

    # Cross-wave gap aggregation
    for ck, u_disp in planned_units.items():
        if ck not in checked_units and ck not in blocked_units:
            _add_unique(blocking_gaps, f"UNCHECKED_PLANNED_UNIT({u_disp})")

    for ck, (u_disp, rsn) in blocked_units.items():
        if ck in checked_units and not _is_timeout_exhausted(rsn) and not _is_captcha_or_waf(rsn):
            continue
        _add_unique(disclosed_gaps, f"{u_disp}:{rsn}")
        _record_disclosed_gap_rec(u_disp, rsn, attempted=0 if blocked_unit_unexec.get(ck) else 1)
        if not _is_terminal_block(rsn) and ck not in checked_units:
            _add_unique(blocking_gaps, f"UNRESOLVED_FAILED_UNIT({u_disp}:{rsn})")

    resolved_starved_list: list[str] = []
    unresolved_starved_list: list[str] = []
    for sc in starved_scopes:
        lbl = _fmt_starved_scope(*sc)
        s_hub, s_dt, s_dir = sc
        def _blocked_dir_matches(b_disp_s: str, target_dir: str) -> bool:
            if not target_dir:
                return True
            bu = str(b_disp_s or "").upper()
            has_in = bool(re.search(r"(?:^|[:/_\-\s])(INBOUND|RETURN|RET)(?:$|[:/_\-\s])", bu))
            has_out = bool(re.search(r"(?:^|[:/_\-\s])(OUTBOUND|DEPART|DEP)(?:$|[:/_\-\s])", bu))
            if target_dir == "OUTBOUND" and has_in and not has_out:
                return False
            if target_dir == "INBOUND" and has_out and not has_in:
                return False
            return True
        if sc in resolved_starved_scopes:
            resolved_starved_list.append(lbl)
        elif any(
            _is_terminal_block(b_rsn)
            and _mentions_google_flights(b_disp)
            and (s_hub in _unit_linked_hubs(b_disp))
            and (not s_dt or s_dt in b_disp)
            and _blocked_dir_matches(b_disp, s_dir)
            for b_disp, b_rsn in blocked_units.values()
        ):
            _add_unique(disclosed_gaps, f"GF_STARVED_FOLLOWUP_BLOCKED({lbl})")
            _record_disclosed_gap_rec(f"gf:{lbl}", "GF_STARVED_FOLLOWUP_BLOCKED", source_hint="GF", attempted=0)
        else:
            unresolved_starved_list.append(lbl)
            _add_unique(blocking_gaps, f"UNRESOLVED_GF_STARVED_HUB({lbl})")

    # P0-5 + R4/A2 (tightened per R3): Clear multi_day_window_complete=False ONLY when:
    # (a) 100%-terminally-blocked empty wave (0 checked units AND every planned unit terminally blocked), OR
    # (b) wave listed uninspected_dates_below_vbest AND every listed date was checked (resolved) OR (every listed date terminally blocked AND every checked unit in that wave was backed by completed hub_windows_checked).
    for wid_inc, uv_keys, w_pl_keys, w_chk_keys, w_hw_keys in incomplete_window_waves:
        all_uv_closed = bool(uv_keys) and all(
            (uk in checked_units) or (uk in blocked_units and _is_terminal_block(blocked_units[uk][1]))
            for uk in uv_keys
        )
        any_uv_checked = any(uk in checked_units for uk in uv_keys)
        all_hw_complete = bool(w_hw_keys) and all(split_hub_windows.get(hk) is True for hk in w_hw_keys)
        mixed_uv_verified = all_uv_closed and (len(w_chk_keys) == 0 or any_uv_checked or all_hw_complete)
        all_planned_terminally_blocked_empty = (
            bool(w_pl_keys)
            and len(w_chk_keys) == 0
            and (not uv_keys or all_uv_closed)
            and all(
                (pk in blocked_units and _is_terminal_block(blocked_units[pk][1]))
                for pk in w_pl_keys
            )
        )
        if not (mixed_uv_verified or all_planned_terminally_blocked_empty):
            _add_unique(blocking_gaps, f"MULTI_DAY_WINDOW_INCOMPLETE({wid_inc})")

    for uv_ck, uv_disp in uninspected_vbest_items.items():
        if uv_ck not in checked_units and uv_ck not in blocked_units:
            _add_unique(blocking_gaps, f"UNINSPECTED_DATE_BELOW_VBEST({uv_disp})")

    for (hw_src, hw_hub, hw_dir), is_done in split_hub_windows.items():
        if not is_done:
            hw_lbl = f"{hw_src}:{hw_hub}/{hw_dir}" if hw_dir else f"{hw_src}:{hw_hub}"
            has_unblocked_planned_for_hub = any(
                (pk not in checked_units)
                and not (pk in blocked_units and _is_terminal_block(blocked_units[pk][1]))
                and (hw_hub in _unit_linked_hubs(p_disp))
                and (hw_src == "BROWSER" or _norm_source_family(p_disp) == hw_src)
                for pk, p_disp in planned_units.items()
            )
            if split_hub_terminally_blocked.get((hw_src, hw_hub, hw_dir)) and not has_unblocked_planned_for_hub:
                _add_unique(disclosed_gaps, f"SPLIT_HUB_TERMINALLY_BLOCKED({hw_lbl})")
                _record_disclosed_gap_rec(hw_lbl, "SPLIT_HUB_TERMINALLY_BLOCKED", source_hint=hw_src, attempted=0)
            else:
                _add_unique(blocking_gaps, f"SPLIT_HUB_WINDOW_INCOMPLETE({hw_lbl})")

    unresolved_leads: list[str] = []
    for lck, l_disp in open_dynamic_leads.items():
        if lck not in checked_units and lck not in blocked_units and lck not in resolved_dynamic_leads:
            unresolved_leads.append(l_disp)
            _add_unique(blocking_gaps, f"UNRESOLVED_DYNAMIC_LEAD({l_disp})")

    # P1-4, P0-6 & R3 unified base+extra L3 evidence honesty & fatal schema errors MUST block gate_status
    for me_item in (missing_evidence or []):
        _add_unique(blocking_gaps, f"L3_EVIDENCE_FILE_MISSING_OR_EMPTY({me_item})")
    for fe_item in (fatal_schema_errors or []):
        if "BOOKING_CHECKED_MISSING_EVIDENCE_PATH" in fe_item:
            _add_unique(blocking_gaps, f"L3_MISSING_EVIDENCE_PATH({fe_item.split(':', 1)[0]})")
        else:
            _add_unique(blocking_gaps, f"FATAL_SCHEMA_ERROR({fe_item})")
    for raw_it_b in base_its_for_ev:
        if not isinstance(raw_it_b, dict):
            continue
        it_lbl_b = str(raw_it_b.get("itinerary_id") or "base").strip() or "base"
        for tk_it_b in (raw_it_b.get("tickets") or []):
            if not isinstance(tk_it_b, dict):
                continue
            vt_u_b = str(tk_it_b.get("verification_tier") or "").strip().upper()
            if vt_u_b in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT"):
                if not any(str(tk_it_b.get(ek) or "").strip() for ek in ("evidence_path", "evidence", "screenshot_path")):
                    _add_unique(blocking_gaps, f"L3_MISSING_EVIDENCE_PATH({it_lbl_b})")
    for fname_it, ex_d_it in extra_wave_records:
        src_its_ev = norm_map[fname_it] if fname_it in norm_map else (ex_d_it.get("itineraries") or [])
        for raw_it in src_its_ev:
            if not isinstance(raw_it, dict):
                continue
            it_lbl = str(raw_it.get("itinerary_id") or fname_it).strip() or fname_it
            for tk_it in (raw_it.get("tickets") or []):
                if not isinstance(tk_it, dict):
                    continue
                vt_u = str(tk_it.get("verification_tier") or "").strip().upper()
                if vt_u in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT"):
                    has_ev = any(str(tk_it.get(ek) or "").strip() for ek in ("evidence_path", "evidence", "screenshot_path"))
                    if not has_ev:
                        _add_unique(blocking_gaps, f"L3_MISSING_EVIDENCE_PATH({it_lbl})")

    if blocking_gaps:
        gate_status = "BLOCKED_BY_GAPS"
    elif disclosed_gaps:
        gate_status = "PASS_WITH_DISCLOSED_GAPS"
    else:
        gate_status = "PASS"

    all_wave_captcha_sources = sorted({sc for wm in ordered_waves for sc in (wm.get("captcha_sources") or set())})
    return {
        "gate_status": gate_status,
        "waves_audited": len(collected_waves),
        "cdp_files_audited": len(collected_cdp_audits),
        "planned_units_count": len(planned_units),
        "checked_units_count": len(checked_units),
        "cumulative_trip_hubs_count": len(cumulative_trip_hubs),
        "cumulative_trip_views_count": cumulative_trip_views,
        "blocking_gaps_count": len(blocking_gaps),
        "blocking_gaps": blocking_gaps,
        "disclosed_gaps_count": len(disclosed_gaps),
        "disclosed_gaps": disclosed_gaps,
        "hygiene_warnings_count": len(hygiene_warnings),
        "hygiene_warnings": hygiene_warnings,
        "unresolved_starved_hubs": unresolved_starved_list,
        "resolved_starved_hubs": resolved_starved_list,
        "unresolved_dynamic_leads": unresolved_leads,
        "uncovered_planned_gf_batches": uncovered_planned_gf_batches,
        "wave_captcha_sources": all_wave_captcha_sources,
        "disclosed_gap_records": disclosed_gap_records,
        "gf_coverage_records": gf_coverage_records,
    }


def _create_wave_itinerary_normalizer(
    base_data: dict[str, Any],
    *,
    counters: dict[str, int] | None = None,
    schema_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Shared v1.2 wave-itinerary normalizer & multi-seller SINGLE auto-splitter used by BOTH merge-quotes AND plan-trip-shortlist."""
    from datetime import date as _date_cls, datetime as _dt_cls
    from ranking_engine import assign_segments_to_tickets
    from time_gate import normalize_airport_alias

    cnt = counters if counters is not None else {}
    for _ck in ("aliases_normalized", "baggage_aliases_backfilled", "flat_legs_normalized", "tier_aliases_normalized", "evidence_aliases_normalized"):
        cnt.setdefault(_ck, 0)
    sw_list = schema_warnings if schema_warnings is not None else []

    _FLAT_SEG_KEYS = {
        "origin", "origin_iata", "from", "dep_iata", "dep_airport", "departure_airport",
        "dest", "dest_iata", "destination", "destination_iata", "to", "arr_iata", "arr_airport", "arrival_airport",
        "flight", "flight_no", "flight_number", "operating_flight_no",
        "dep", "dep_local", "departure", "departure_local", "dep_time", "departure_time",
        "arr", "arr_local", "arrival", "arrival_local", "arr_time", "arrival_time",
    }
    _FLAT_ALIAS_KEYS_TO_DROP = {
        "origin", "origin_iata", "from", "dep_airport", "departure_airport",
        "dest", "dest_iata", "destination", "destination_iata", "to", "arr_airport", "arrival_airport",
        "flight", "flight_no", "flight_number",
        "dep", "departure", "departure_local", "dep_time", "departure_time",
        "arr", "arrival", "arrival_local", "arr_time", "arrival_time",
        "carrier", "direction", "leg_id",
    }
    _RET_DIR_MARKERS = {"in", "inbound", "ret", "return", "back"}
    _DIRECT_ST_ALIASES = {"DIRECT_AIRLINE", "AIRLINE", "AIRLINE_DIRECT", "DIRECT", "CARRIER"}

    def _norm_local_ts(val: Any) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$", s)
        if m:
            hh = int(m.group(2))
            if 0 <= hh <= 23:
                return f"{m.group(1)}T{hh:02d}:{m.group(3)}:{m.group(4) or '00'}"
        return s

    def _norm_fno_m(raw_f: Any) -> str:
        cleaned = re.sub(r"[^A-Z0-9]", "", str(raw_f or "").upper())
        return re.sub(r"^([A-Z0-9]{2}?)0+(\d+)$", r"\1\2", cleaned)

    def _carrier_pref_m(raw_f: Any) -> str:
        s = _norm_fno_m(raw_f)
        m = re.match(r"^([A-Z0-9]{2}?)(?=\d)", s)
        return m.group(1) if m else s[:2]

    def _seg_carrier_code(seg: dict[str, Any]) -> str:
        """Extract 2-char IATA carrier prefix from operating_flight_no (e.g. CX, MF, EY, FR, W4, W6, W9, U2, 6E, 9C)."""
        fno_clean = re.sub(r"[^A-Z0-9]", "", str(seg.get("operating_flight_no") or seg.get("flight_no") or "").strip().upper())
        m_c = re.match(r"^([A-Z]{2}|[A-Z]\d|\d[A-Z])(?=\d)", fno_clean)
        if m_c:
            return m_c.group(1)
        al_raw = str(seg.get("airline") or seg.get("carrier") or "").strip().upper()
        if re.fullmatch(r"[A-Z]{2}|[A-Z]\d|\d[A-Z]", al_raw):
            return al_raw
        return ""

    def _infer_self_transfer_boundaries(sgs_l: list[dict[str, Any]]) -> list[int]:
        """Infer interior self-transfer boundary indices (>=3-segment legs) from airport changes and carrier changes."""
        inferred: list[int] = []
        for k in range(1, len(sgs_l)):
            prev_s = sgs_l[k - 1]
            cur_s = sgs_l[k]
            prev_arr = normalize_airport_alias(str(prev_s.get("arr_iata") or "").strip().upper()) or ""
            cur_dep = normalize_airport_alias(str(cur_s.get("dep_iata") or "").strip().upper()) or ""
            airport_change = bool(prev_arr and cur_dep and prev_arr != cur_dep)
            c_prev = _seg_carrier_code(prev_s)
            c_cur = _seg_carrier_code(cur_s)
            carrier_change = bool(c_prev and c_cur and c_prev != c_cur)
            if airport_change or carrier_change:
                inferred.append(k)
        return inferred

    from search_engine import (
        compose_shorthand_local_iso as _compose_shorthand_local_iso,
        is_shorthand_roundtrip as _is_shorthand_roundtrip,
        parse_shorthand_flight_numbers as _parse_shorthand_flight_numbers,
        shorthand_connecting_min_stops as _shorthand_connecting_min_stops,
    )

    _SINGLE_FNO_VALID_RE = re.compile(r"^(?:[A-Z]{2,3}|[A-Z]\d|\d[A-Z])\d{1,5}[A-Z]?$")

    def _synthesize_nonstop_shorthand(item: dict[str, Any]) -> bool:
        """Synthesize canonical 1-segment legs[] for single-flight nonstop shorthand (rejects RT, packed multi-seg, stops>=1, layovers, dep==arr)."""
        if item.get("legs") or _is_shorthand_roundtrip(item):
            return False
        fnos_1 = _parse_shorthand_flight_numbers(item)
        if len(fnos_1) != 1 or not _SINGLE_FNO_VALID_RE.fullmatch(fnos_1[0]):
            return False
        stops_v = item.get("stops")
        is_zero_stops = (not isinstance(stops_v, bool)) and (stops_v in (None, "", 0, "0"))
        if not is_zero_stops or _shorthand_connecting_min_stops(item) > 0:
            return False
        raw_dep = str(item.get("dep_iata") or item.get("origin") or item.get("from") or "").strip().upper()
        raw_arr = str(item.get("arr_iata") or item.get("destination") or item.get("dest") or item.get("to") or "").strip().upper()
        dep_c1 = normalize_airport_alias(raw_dep) or raw_dep
        arr_c1 = normalize_airport_alias(raw_arr) or raw_arr
        if not (len(dep_c1) == 3 and dep_c1.isalpha() and len(arr_c1) == 3 and arr_c1.isalpha() and dep_c1 != arr_c1):
            return False
        dep_d1 = ""
        for v_d1 in (item.get("dep_date"), item.get("departure_date"), item.get("dep_local"), item.get("departure"), item.get("departure_time"), item.get("dep_time")):
            s_d1 = str(v_d1 or "").strip()[:10]
            if re.match(r"^\d{4}-\d{2}-\d{2}$", s_d1):
                dep_d1 = s_d1
                break
        arr_d1 = ""
        for v_a1 in (item.get("arrival_date"), item.get("arr_date"), item.get("arr_local"), item.get("arrival"), item.get("arrival_time"), item.get("arr_time")):
            s_a1 = str(v_a1 or "").strip()[:10]
            if re.match(r"^\d{4}-\d{2}-\d{2}$", s_a1):
                arr_d1 = s_a1
                break
        dep_t1 = _compose_shorthand_local_iso(
            item.get("dep_local") or item.get("departure") or item.get("departure_time") or item.get("dep_time") or "",
            dep_d1,
            iata=dep_c1,
        )
        eff_dep_d1 = dep_t1[:10] if (len(dep_t1) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", dep_t1[:10])) else dep_d1
        arr_t1 = _compose_shorthand_local_iso(
            item.get("arr_local") or item.get("arrival") or item.get("arrival_time") or item.get("arr_time") or "",
            arr_d1 or eff_dep_d1,
            iata=arr_c1,
        )
        if not (re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", dep_t1) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", arr_t1)):
            return False
        if dep_c1 != raw_dep:
            cnt["aliases_normalized"] += 1
        if arr_c1 != raw_arr:
            cnt["aliases_normalized"] += 1
        item["legs"] = [
            {
                "leg_id": "out",
                "segments": [
                    {
                        "operating_flight_no": fnos_1[0],
                        "dep_iata": dep_c1,
                        "arr_iata": arr_c1,
                        "dep_local": dep_t1,
                        "arr_local": arr_t1,
                    }
                ],
            }
        ]
        cnt["flat_legs_normalized"] += 1
        return True

    def _item_diag_label(item: dict[str, Any]) -> str:
        raw_iid = str(item.get("itinerary_id") or "").strip()
        if raw_iid:
            return raw_iid
        segs_d = [s for lg in (item.get("legs") or []) if isinstance(lg, dict) for s in (lg.get("segments") or [])]
        dep_d = str(item.get("dep_iata") or item.get("origin") or item.get("from") or (segs_d[0].get("dep_iata") if segs_d else "") or "").strip().upper()
        arr_d = str(item.get("arr_iata") or item.get("destination") or item.get("dest") or item.get("to") or (segs_d[-1].get("arr_iata") if segs_d else "") or "").strip().upper()
        fnos_d = [str(s.get("operating_flight_no") or s.get("flight_no") or "").strip().upper() for s in segs_d]
        fnos_d = [f for f in fnos_d if f]
        if not fnos_d:
            fnos_d = _parse_shorthand_flight_numbers(item)
        rt_lbl = f"{dep_d}->{arr_d}" if (dep_d and arr_d) else (dep_d or arr_d)
        fn_lbl = "+".join(fnos_d[:4])
        if rt_lbl and fn_lbl:
            return f"{rt_lbl}({fn_lbl})"
        if rt_lbl or fn_lbl:
            return rt_lbl or fn_lbl
        tk0 = (item.get("tickets") or [{}])[0] if isinstance(item.get("tickets"), list) and item.get("tickets") else {}
        slr = str(tk0.get("seller") or "").strip()
        return slr or "?"

    def _normalize_seg_aliases(raw_seg: dict[str, Any]) -> dict[str, Any]:
        seg: dict[str, Any] = {k: v for k, v in raw_seg.items() if k not in _FLAT_ALIAS_KEYS_TO_DROP}
        fno = str(
            raw_seg.get("operating_flight_no")
            or raw_seg.get("flight_no")
            or raw_seg.get("flight")
            or raw_seg.get("flight_number")
            or ""
        ).strip()
        if fno:
            fno = re.sub(r"\s+", "", fno)
            seg["operating_flight_no"] = fno
        dep_c = str(
            raw_seg.get("dep_iata")
            or raw_seg.get("origin_iata")
            or raw_seg.get("origin")
            or raw_seg.get("from")
            or raw_seg.get("dep_airport")
            or raw_seg.get("departure_airport")
            or ""
        ).strip().upper()
        if dep_c:
            seg["dep_iata"] = dep_c
        arr_c = str(
            raw_seg.get("arr_iata")
            or raw_seg.get("dest_iata")
            or raw_seg.get("destination_iata")
            or raw_seg.get("dest")
            or raw_seg.get("destination")
            or raw_seg.get("to")
            or raw_seg.get("arr_airport")
            or raw_seg.get("arrival_airport")
            or ""
        ).strip().upper()
        if arr_c:
            seg["arr_iata"] = arr_c
        dep_ts = _norm_local_ts(
            raw_seg.get("dep_local")
            or raw_seg.get("departure_local")
            or raw_seg.get("dep")
            or raw_seg.get("departure")
            or raw_seg.get("dep_time")
            or raw_seg.get("departure_time")
        )
        if dep_ts:
            seg["dep_local"] = dep_ts
        arr_ts = _norm_local_ts(
            raw_seg.get("arr_local")
            or raw_seg.get("arrival_local")
            or raw_seg.get("arr")
            or raw_seg.get("arrival")
            or raw_seg.get("arr_time")
            or raw_seg.get("arrival_time")
        )
        if arr_ts:
            seg["arr_local"] = arr_ts
        raw_car = str(raw_seg.get("airline") or raw_seg.get("carrier") or "").strip()
        car_v = raw_car.upper() if (raw_car and len(raw_car) <= 3) else raw_car
        if not car_v and fno:
            car_v = _carrier_pref_m(fno)
        if car_v:
            seg["airline"] = car_v
        return seg

    _flat_q_meta = base_data.get("query") if isinstance(base_data, dict) and isinstance(base_data.get("query"), dict) else {}
    _flat_ret_start = str(_flat_q_meta.get("return_date") or "")[:10]
    _flat_ret_end = str(_flat_q_meta.get("return_date_end") or "")[:10] or None
    _flat_ret_dates: set[str] = set()
    if len(_flat_ret_start) == 10:
        try:
            from search_engine import _resolve_date_window as _se_resolve_date_window
            _flat_ret_dates = set((_se_resolve_date_window(_flat_ret_start, _flat_ret_end, per_day=True) or {}).get("allowed_dates") or [_flat_ret_start])
        except Exception:
            _flat_ret_dates = {_flat_ret_start}
    _flat_hub_hints: set[str] = set()
    for _fk in ("origins", "destinations", "origin", "destination"):
        _fv = _flat_q_meta.get(_fk)
        if isinstance(_fv, list):
            for _x in _fv:
                _c = normalize_airport_alias(str(_x or "").strip().upper())
                if _c:
                    _flat_hub_hints.add(_c)
        elif isinstance(_fv, str) and _fv.strip():
            for _x in re.split(r"[,/\s]+", _fv):
                _c = normalize_airport_alias(_x.strip().upper())
                if _c:
                    _flat_hub_hints.add(_c)

    def _normalize_flat_legs(item: dict[str, Any]) -> None:
        lgs = item.get("legs")
        if not isinstance(lgs, list) or not lgs:
            return
        if not all(isinstance(x, dict) and "segments" not in x for x in lgs):
            return
        if not any(any(k in x for k in _FLAT_SEG_KEYS) for x in lgs):
            return
        out_segs: list[dict[str, Any]] = []
        in_segs: list[dict[str, Any]] = []
        has_explicit_dir = False
        for raw_seg in lgs:
            seg = _normalize_seg_aliases(raw_seg)
            dir_tok = str(raw_seg.get("direction") or raw_seg.get("leg_id") or "").strip().lower()
            if dir_tok:
                has_explicit_dir = True
            if dir_tok in _RET_DIR_MARKERS:
                in_segs.append(seg)
            else:
                out_segs.append(seg)
        # Directionless flat round-trip loop (e.g. PVG->DXB +1d ->OTP ->PVG): split at scored turnaround hub!
        if (not in_segs) and (not has_explicit_dir) and len(out_segs) >= 2:
            try:
                from search_engine import _same_metro_or_iata_rt as _se_same_metro_rt
            except Exception:
                _se_same_metro_rt = lambda a, b: str(a or "").upper() == str(b or "").upper()
            o0 = normalize_airport_alias(str(out_segs[0].get("dep_iata") or "").strip().upper())
            a_end = normalize_airport_alias(str(out_segs[-1].get("arr_iata") or "").strip().upper())
            if o0 and a_end and _se_same_metro_rt(o0, a_end):
                _flat_open_jaw = bool(_flat_q_meta.get("open_jaw", True))
                if len(out_segs) == 2:
                    p0_a = normalize_airport_alias(str(out_segs[0].get("arr_iata") or "").strip().upper())
                    p1_d = normalize_airport_alias(str(out_segs[1].get("dep_iata") or "").strip().upper())
                    t1_d = str(out_segs[1].get("dep_local") or "").strip()[:10]
                    t0_d = str(out_segs[0].get("dep_local") or "").strip()[:10]
                    hub_ok = bool(p0_a and p1_d and (_se_same_metro_rt(p0_a, p1_d) or (_flat_open_jaw and (not _flat_hub_hints or p1_d in _flat_hub_hints))))
                    date_ok = (not (len(t0_d) == 10 and len(t1_d) == 10 and t1_d < t0_d)) and (not _flat_ret_dates or not len(t1_d) == 10 or t1_d in _flat_ret_dates)
                    if hub_ok and date_ok:
                        in_segs = [out_segs[1]]
                        out_segs = [out_segs[0]]
                else:
                    cand_splits: list[tuple[int, int, int, int]] = []
                    for idx_sp in range(1, len(out_segs)):
                        prev_a = normalize_airport_alias(str(out_segs[idx_sp - 1].get("arr_iata") or "").strip().upper())
                        cur_d = normalize_airport_alias(str(out_segs[idx_sp].get("dep_iata") or "").strip().upper())
                        if not (prev_a and cur_d and _se_same_metro_rt(prev_a, cur_d) and not _se_same_metro_rt(prev_a, o0)):
                            continue
                        t_prev_d = str(out_segs[idx_sp - 1].get("arr_local") or "").strip()[:10]
                        t_cur_d = str(out_segs[idx_sp].get("dep_local") or "").strip()[:10]
                        if _flat_ret_dates and len(t_cur_d) == 10 and t_cur_d not in _flat_ret_dates:
                            continue
                        ret_match = 1 if (_flat_ret_dates and len(t_cur_d) == 10 and t_cur_d in _flat_ret_dates) else 0
                        hub_match = 1 if (prev_a in _flat_hub_hints) else 0
                        gap_days = 0
                        if len(t_prev_d) == 10 and len(t_cur_d) == 10:
                            try:
                                gap_days = (_date_cls.fromisoformat(t_cur_d) - _date_cls.fromisoformat(t_prev_d)).days
                            except Exception:
                                gap_days = 0
                        if ret_match or gap_days > 0:
                            cand_splits.append((ret_match, hub_match, gap_days, idx_sp))
                    if cand_splits:
                        cand_splits.sort(reverse=True)
                        best_sp = cand_splits[0][3]
                        in_segs = list(out_segs[best_sp:])
                        out_segs = list(out_segs[:best_sp])
        new_legs: list[dict[str, Any]] = []
        if out_segs:
            new_legs.append({"leg_id": "out", "segments": out_segs})
        if in_segs:
            new_legs.append({"leg_id": "in", "segments": in_segs})
        if new_legs:
            item["legs"] = new_legs
            cnt["flat_legs_normalized"] += 1

    def _pre_normalize_it(it: dict[str, Any]) -> dict[str, Any]:
        item = json.loads(json.dumps(it, ensure_ascii=False))
        if not str(item.get("itinerary_id") or "").strip() and str(item.get("id") or "").strip():
            item["itinerary_id"] = str(item["id"]).strip()
        if not str(item.get("purchase_structure") or "").strip():
            for _ps_alias in ("ticket_structure", "structure"):
                _ps_v = str(item.get(_ps_alias) or "").strip()
                if _ps_v:
                    item["purchase_structure"] = _ps_v
                    break
        _ps_upper = str(item.get("purchase_structure") or "").strip().upper()
        if _ps_upper == "SINGLE_TICKET":
            item["purchase_structure"] = "SINGLE"
            cnt["aliases_normalized"] += 1
        elif _ps_upper in ("SELF_TRANSFER", "OTA_SELF_TRANSFER", "VIRTUAL_INTERLINE", "SELF_TRANSFER_BUNDLE"):
            item["purchase_structure"] = "DIY2"
            _has_explicit_st_idx = isinstance(item.get("self_transfer_after_segment_indices"), list) or any(
                isinstance(_lgx, dict) and isinstance(_lgx.get("self_transfer_after_segment_indices"), list)
                for _lgx in (item.get("legs") or [])
            )
            if item.get("self_transfer") is None and not _has_explicit_st_idx:
                item["self_transfer"] = True
            cnt["aliases_normalized"] += 1
        if not item.get("legs") and isinstance(item.get("segments"), list) and item["segments"]:
            _raw_top_sgs = [s for s in item["segments"] if isinstance(s, dict)]
            if _raw_top_sgs:
                # Move top-level segments into item["legs"] so _normalize_flat_legs handles BOTH OW and directionless RT splitting!
                if any(any(k in s for k in _FLAT_SEG_KEYS) for s in _raw_top_sgs):
                    item["legs"] = _raw_top_sgs
                else:
                    item["legs"] = [{"leg_id": "out", "segments": _raw_top_sgs}]
                item.pop("segments", None)
        _normalize_flat_legs(item)
        # Compact wave JSON single-ticket shorthand normalization (honest: NEVER guesses currency or upgrades verification_tier!)
        if not item.get("tickets") and (item.get("price_orig") is not None or item.get("price") is not None):
            _sh_seller = str(item.get("seller") or item.get("provider") or "").strip()
            if not _sh_seller:
                _src_raw = str(item.get("source") or "").strip()
                _src_map = {
                    "google_flights": "Google Flights",
                    "google flights": "Google Flights",
                    "gf": "Google Flights",
                    "trip.com": "Trip.com",
                    "trip": "Trip.com",
                    "kiwi": "Kiwi.com",
                    "kiwi.com": "Kiwi.com",
                }
                if _src_raw:
                    _sh_seller = _src_map.get(_src_raw.lower(), _src_raw)
                else:
                    _u_low = str(item.get("unit") or "").strip().lower()
                    if _u_low.startswith("gf:"):
                        _sh_seller = "Google Flights"
                    elif _u_low.startswith("trip:"):
                        _sh_seller = "Trip.com"
                    else:
                        _sh_seller = "Browser"
            sh_tk: dict[str, Any] = {
                "seller": _sh_seller,
                "seller_type": str(item.get("seller_type") or "OTA").strip().upper(),
                "verification_tier": str(item.get("verification_tier") or "DISCOVERED").strip().upper(),
                "currency": str(item.get("currency") or item.get("currency_orig") or "").strip().upper(),
                "price_orig": item.get("price_orig") if item.get("price_orig") is not None else item.get("price"),
            }
            for src_k, dst_k in (
                ("booking_url", "booking_url"),
                ("url", "booking_url"),
                ("baggage_summary", "baggage_summary"),
                ("baggage", "baggage_summary"),
                ("baggage_note", "baggage_summary"),
                ("baggage_notes", "baggage_summary"),
                ("evidence_path", "evidence_path"),
                ("evidence", "evidence_path"),
                ("screenshot_path", "evidence_path"),
                ("fare_class", "fare_class"),
                ("note", "note"),
            ):
                if not sh_tk.get(dst_k) and str(item.get(src_k) or "").strip():
                    sh_tk[dst_k] = str(item.get(src_k)).strip()
            for passthrough_k in (
                "mandatory_fee_orig",
                "requested_baggage_fee_orig",
                "requested_baggage_included",
                "hidden_city",
                "baggage_recheck_required",
                "baggage_recheck_airports",
                "segment_indices",
            ):
                if passthrough_k in item and item[passthrough_k] is not None:
                    sh_tk[passthrough_k] = item[passthrough_k]
            for b_k in ("checked_baggage_included", "checked_bag_included"):
                if isinstance(item.get(b_k), bool):
                    sh_tk["checked_baggage_included"] = item[b_k]
                    break
            item["tickets"] = [sh_tk]
        # Normalize nested segment aliases identically to flat legs (R2-P1-20 + v1.2.2 drifted aliases)
        for lg in item.get("legs") or []:
            if not isinstance(lg, dict) or not isinstance(lg.get("segments"), list):
                continue
            norm_sgs: list[dict[str, Any]] = []
            for raw_sg in lg.get("segments") or []:
                if not isinstance(raw_sg, dict):
                    continue
                if any(k in raw_sg for k in _FLAT_ALIAS_KEYS_TO_DROP):
                    cnt["aliases_normalized"] += 1
                seg = _normalize_seg_aliases(raw_sg)
                for fld in ("dep_iata", "arr_iata"):
                    raw_c = str(seg.get(fld) or "").strip().upper()
                    norm_c = normalize_airport_alias(raw_c)
                    if norm_c and norm_c != raw_c:
                        seg[fld] = norm_c
                        cnt["aliases_normalized"] += 1
                for tfld in ("dep_local", "arr_local"):
                    raw_ts = seg.get(tfld)
                    if raw_ts:
                        norm_ts = _norm_local_ts(raw_ts)
                        if norm_ts and norm_ts != raw_ts:
                            seg[tfld] = norm_ts
                norm_sgs.append(seg)
            lg["segments"] = norm_sgs
        for tk in item.get("tickets") or []:
            if not isinstance(tk, dict):
                continue
            if tk.get("price_orig") is None and tk.get("price") is not None:
                tk["price_orig"] = tk["price"]
            if not str(tk.get("currency") or "").strip() and str(tk.get("currency_orig") or "").strip():
                tk["currency"] = str(tk["currency_orig"]).strip().upper()
            if not str(tk.get("booking_url") or "").strip() and str(tk.get("url") or "").strip():
                tk["booking_url"] = str(tk["url"]).strip()
            raw_st = str(tk.get("seller_type") or "").strip().upper()
            if raw_st in _DIRECT_ST_ALIASES:
                tk["seller_type"] = "DIRECT_AIRLINE"
            if str(tk.get("verification_tier") or "").strip().upper() == "CHECKOUT_SCREENSHOT":
                tk["verification_tier"] = "BOOKING_CHECKED"
                cnt["tier_aliases_normalized"] += 1
            if not str(tk.get("baggage_summary") or "").strip():
                for _bg_alias in ("baggage_note", "baggage_notes", "baggage"):
                    if str(tk.get(_bg_alias) or "").strip():
                        tk["baggage_summary"] = str(tk[_bg_alias]).strip()
                        cnt["baggage_aliases_backfilled"] += 1
                        break
            if tk.get("checked_baggage_included") is None:
                if isinstance(tk.get("checked_bag_included"), bool):
                    tk["checked_baggage_included"] = tk["checked_bag_included"]
                elif len(item.get("tickets") or []) == 1:
                    for _tb_k in ("checked_baggage_included", "checked_bag_included"):
                        if isinstance(item.get(_tb_k), bool):
                            tk["checked_baggage_included"] = item[_tb_k]
                            break
            if not str(tk.get("evidence_path") or "").strip():
                for _ev_alias in ("evidence", "screenshot_path"):
                    _ev_val = str(tk.get(_ev_alias) or "").strip()
                    if _ev_val:
                        tk["evidence_path"] = _ev_val
                        cnt["evidence_aliases_normalized"] += 1
                        break
        _propagate_top_level_recheck_and_self_transfer(item)
        return item

    def _propagate_top_level_recheck_and_self_transfer(item: dict[str, Any]) -> None:
        """Unified multi-leg top-level self_transfer & baggage_recheck_required propagation (deferred until legs exist!).
        Used identically by BOTH `_pre_normalize_it` (full legs) AND `_apply_aligned_leg_segments` (shorthand aligned from base).
        Never smears auto-derived recheck airports onto tickets (segment flags carry exact leg+seg coordinates!), and never
        clobbers a ticket's pre-existing unscoped baggage_recheck_required=True obligation.
        """
        lgs_all = [lg for lg in (item.get("legs") or []) if isinstance(lg, dict) and (lg.get("segments") or [])]
        if not lgs_all:
            return
        # v1.2.2 (P1-01): honor explicit self_transfer_after_segment_indices on leg AND/OR top-level (single-leg or multi-leg global indexing),
        # distinguishing explicit [] from omitted, warning on invalid indices without heuristic smearing, and deferring top-level self_transfer=True promotion
        # until AFTER fallback smearing so an outbound leg's explicit index NEVER contaminates an inbound leg!
        _lgs_all_raw = item.get("legs") or []
        _leg_spans: list[tuple[int, dict[str, Any], list[Any], int]] = []
        _g_cursor = 0
        for _lg_i_s, _lg_s in enumerate(_lgs_all_raw):
            _sgs_s = (_lg_s.get("segments") or []) if isinstance(_lg_s, dict) else []
            if isinstance(_lg_s, dict):
                _leg_spans.append((_lg_i_s, _lg_s, _sgs_s, _g_cursor))
            _g_cursor += len(_sgs_s)
        _explicit_st_legs: set[int] = set()
        _leg_level_explicit_legs: set[int] = set()
        _stamped_any_explicit = False
        _has_unpopulated_leg = any(not _sgs_u for _, _, _sgs_u, _ in _leg_spans)
        _deferred_explicit_st = False

        def _append_sw_once(msg: str) -> None:
            if msg not in sw_list:
                sw_list.append(msg)

        # 1) Leg-level explicit self_transfer_after_segment_indices (takes precedence per leg)
        for _lg_i_e, _lg_e, _sgs_e, _ in _leg_spans:
            _leg_st_raw = _lg_e.get("self_transfer_after_segment_indices")
            if not isinstance(_leg_st_raw, list):
                continue
            _explicit_st_legs.add(_lg_i_e)
            _leg_level_explicit_legs.add(_lg_i_e)
            if not _sgs_e:
                if _leg_st_raw:
                    _deferred_explicit_st = True
                continue
            for _st_idx in _leg_st_raw:
                if isinstance(_st_idx, int) and not isinstance(_st_idx, bool) and 0 <= _st_idx < len(_sgs_e) - 1:
                    _sgs_e[_st_idx + 1]["self_transfer"] = True
                    _stamped_any_explicit = True
                else:
                    _append_sw_once(f"{_item_diag_label(item)}:leg{_lg_i_e}:INVALID_SELF_TRANSFER_INDEX({_st_idx!r})")

        # 2) Top-level explicit self_transfer_after_segment_indices (global segment indices across all legs)
        # Defer until ALL legs have populated segments so pre-alignment 0-segment legs never shift global indices!
        _top_st_after_raw = item.get("self_transfer_after_segment_indices")
        if isinstance(_top_st_after_raw, list):
            for _lg_i_e, _, _, _ in _leg_spans:
                _explicit_st_legs.add(_lg_i_e)
            if _has_unpopulated_leg:
                _deferred_explicit_st = True
            else:
                for _st_idx in _top_st_after_raw:
                    if not (isinstance(_st_idx, int) and not isinstance(_st_idx, bool) and _st_idx >= 0):
                        _append_sw_once(f"{_item_diag_label(item)}:INVALID_SELF_TRANSFER_INDEX({_st_idx!r})")
                        continue
                    _matched_span = False
                    for _lg_i_e, _lg_e, _sgs_e, _g_start in _leg_spans:
                        if _g_start <= _st_idx < _g_start + len(_sgs_e):
                            _matched_span = True
                            _loc_idx = _st_idx - _g_start
                            if 0 <= _loc_idx < len(_sgs_e) - 1:
                                if _lg_i_e not in _leg_level_explicit_legs:
                                    _sgs_e[_loc_idx + 1]["self_transfer"] = True
                                    _stamped_any_explicit = True
                            else:
                                _append_sw_once(f"{_item_diag_label(item)}:INVALID_SELF_TRANSFER_INDEX({_st_idx!r})")
                            break
                    if not _matched_span:
                        _append_sw_once(f"{_item_diag_label(item)}:INVALID_SELF_TRANSFER_INDEX({_st_idx!r})")

        _skip_fallback_for_explicit = bool(_explicit_st_legs and (_stamped_any_explicit or _deferred_explicit_st))
        if item.get("self_transfer") is True and not _skip_fallback_for_explicit and not _has_unpopulated_leg:
            lgs_st = item.get("legs") or []
            tks_st = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
            boundary_global_indices: set[int] = set()
            has_auth_st = False
            if len(tks_st) >= 2:
                try:
                    seg_map_st, is_auth_st = assign_segments_to_tickets(lgs_st, tks_st, return_authoritative=True)
                    if is_auth_st:
                        has_auth_st = True
                        seg_to_tk: dict[int, int] = {}
                        for ti_st, s_l in enumerate(seg_map_st):
                            for si_st in s_l:
                                seg_to_tk[si_st] = ti_st
                        g_off = 0
                        for lg_st in lgs_st:
                            sgs_st = (lg_st.get("segments") or []) if isinstance(lg_st, dict) else []
                            for k_s in range(1, len(sgs_st)):
                                t_prev = seg_to_tk.get(g_off + k_s - 1)
                                t_cur = seg_to_tk.get(g_off + k_s)
                                if t_prev is not None and t_cur is not None and t_prev != t_cur:
                                    boundary_global_indices.add(g_off + k_s)
                            g_off += len(sgs_st)
                except Exception:
                    pass
            g_off = 0
            for lg_i_st, lg_st in enumerate(lgs_st):
                if not isinstance(lg_st, dict):
                    continue
                sgs_st = lg_st.get("segments") or []
                if lg_i_st in _explicit_st_legs:
                    g_off += len(sgs_st)
                    continue
                if len(sgs_st) >= 2 and not any(sg.get("self_transfer") or sg.get("self_transfer_after") for sg in sgs_st):
                    leg_bounds = [k_s for k_s in range(1, len(sgs_st)) if (g_off + k_s) in boundary_global_indices]
                    if leg_bounds:
                        for k_b in leg_bounds:
                            sgs_st[k_b]["self_transfer"] = True
                    elif has_auth_st:
                        # Authoritative ticket mapping proves all segments in this leg are on the SAME ticket -> do NOT fabricate self_transfer!
                        pass
                    elif len(sgs_st) == 2:
                        sgs_st[1]["self_transfer"] = True
                    else:
                        inferred_st = _infer_self_transfer_boundaries(sgs_st)
                        if inferred_st:
                            for k_inf in inferred_st:
                                sgs_st[k_inf]["self_transfer"] = True
                        else:
                            for k_s in range(1, len(sgs_st)):
                                sgs_st[k_s]["self_transfer"] = True
                            _append_sw_once(f"{_item_diag_label(item)}:leg{lg_i_st}:AMBIGUOUS_SELF_TRANSFER_BOUNDARY")
                g_off += len(sgs_st)
        if _stamped_any_explicit:
            if item.get("self_transfer") is False:
                _append_sw_once(f"{_item_diag_label(item)}:SELF_TRANSFER_FLAG_CONFLICT_PROMOTED_TRUE")
            item["self_transfer"] = True
        if item.get("baggage_recheck_required") is True and not _deferred_explicit_st and not _has_unpopulated_leg:
            lgs_rc = [lg for lg in (item.get("legs") or []) if isinstance(lg, dict)]
            tks_rc = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
            rc_boundary_global: set[int] = set()
            rc_seg_to_tk: dict[int, int] = {}
            has_auth_rc = False
            if len(tks_rc) >= 2 and lgs_rc:
                try:
                    seg_map_rc, is_auth_rc = assign_segments_to_tickets(lgs_rc, tks_rc, return_authoritative=True)
                    if is_auth_rc:
                        has_auth_rc = True
                        for ti_rc, s_l in enumerate(seg_map_rc):
                            for si_rc in s_l:
                                rc_seg_to_tk[si_rc] = ti_rc
                        g_off_rc = 0
                        for lg_r in lgs_rc:
                            sgs_r = lg_r.get("segments") or []
                            for k_r in range(1, len(sgs_r)):
                                tp_rc = rc_seg_to_tk.get(g_off_rc + k_r - 1)
                                tc_rc = rc_seg_to_tk.get(g_off_rc + k_r)
                                if tp_rc is not None and tc_rc is not None and tp_rc != tc_rc:
                                    rc_boundary_global.add(g_off_rc + k_r)
                            g_off_rc += len(sgs_r)
                except Exception:
                    pass
            top_rc_aps: set[str] = set()
            raw_top_rc = item.get("baggage_recheck_airports")
            for ap_x in ([raw_top_rc] if isinstance(raw_top_rc, str) else list(raw_top_rc or [])):
                ap_u = str(ap_x or "").strip().upper()
                if ap_u:
                    top_rc_aps.add(ap_u)
            tk_rc_aps_map: dict[int, set[str]] = {}
            for ti_ap, tk_ap in enumerate(tks_rc):
                raw_t_rc = tk_ap.get("baggage_recheck_airports")
                aps_t = {str(ap_x or "").strip().upper() for ap_x in ([raw_t_rc] if isinstance(raw_t_rc, str) else list(raw_t_rc or [])) if str(ap_x or "").strip()}
                if aps_t:
                    tk_rc_aps_map[ti_ap] = aps_t
            any_leg_has_seg_rc = any(
                sg.get("baggage_recheck_required")
                or sg.get("baggage_recheck_after")
                or sg.get("collect_and_recheck_baggage")
                or sg.get("baggage_recheck_before")
                for lg_r in lgs_rc
                for sg in (lg_r.get("segments") or [])
            )
            explicit_ap_targets: list[tuple[int, int, int]] = []
            boundary_st_targets: list[tuple[int, int, int]] = []
            g_off_rc = 0
            for lg_i_r, lg_r in enumerate(lgs_rc):
                sgs_r = lg_r.get("segments") or []
                for k_r in range(1, len(sgs_r)):
                    a_prev = str(sgs_r[k_r - 1].get("arr_iata") or "").strip().upper()
                    d_cur = str(sgs_r[k_r].get("dep_iata") or "").strip().upper()
                    g_prev = g_off_rc + k_r - 1
                    g_cur = g_off_rc + k_r
                    j_aps_cur = {x for x in (a_prev, d_cur) if x}
                    matched_exp_ap = bool(top_rc_aps and (j_aps_cur & top_rc_aps))
                    if not matched_exp_ap and tk_rc_aps_map and j_aps_cur:
                        if has_auth_rc:
                            touch_tks = {rc_seg_to_tk.get(g_prev), rc_seg_to_tk.get(g_cur)}
                            matched_exp_ap = any(
                                (ti_k in touch_tks) and bool(j_aps_cur & aps_k)
                                for ti_k, aps_k in tk_rc_aps_map.items()
                            )
                        else:
                            matched_exp_ap = any(bool(j_aps_cur & aps_k) for aps_k in tk_rc_aps_map.values())
                    if matched_exp_ap:
                        explicit_ap_targets.append((lg_i_r, k_r - 1, g_prev))
                    if (
                        sgs_r[k_r].get("self_transfer") is True
                        or sgs_r[k_r - 1].get("self_transfer_after") is True
                        or g_cur in rc_boundary_global
                        or (a_prev and d_cur and a_prev != d_cur)
                    ):
                        boundary_st_targets.append((lg_i_r, k_r - 1, g_prev))
                g_off_rc += len(sgs_r)
            tk_has_pre_seg_rc: dict[int, bool] = {i_t: False for i_t in range(len(tks_rc))}
            if has_auth_rc:
                g_off_pre = 0
                for lg_r in lgs_rc:
                    sgs_r = lg_r.get("segments") or []
                    for k_r in range(len(sgs_r)):
                        sg_p = sgs_r[k_r]
                        t_own = rc_seg_to_tk.get(g_off_pre + k_r)
                        if t_own is not None and (
                            sg_p.get("baggage_recheck_required")
                            or sg_p.get("baggage_recheck_after")
                            or sg_p.get("collect_and_recheck_baggage")
                            or sg_p.get("baggage_recheck_before")
                        ):
                            tk_has_pre_seg_rc[t_own] = True
                    g_off_pre += len(sgs_r)
            pre_existing_unscoped_tks: set[int] = (
                {
                    ti_u
                    for ti_u, tk_u in enumerate(tks_rc)
                    if tk_u.get("baggage_recheck_required") is True
                    and not tk_u.get("baggage_recheck_airports")
                    and not tk_has_pre_seg_rc.get(ti_u, False)
                }
                if has_auth_rc
                else set()
            )
            chosen_targets = explicit_ap_targets or boundary_st_targets
            if chosen_targets:
                # Stamp exact (leg, seg) junctions (union with any pre-existing segment flags), never smearing onto
                # tickets (so same-airport return legs stay untouched!) and never suppressing pre_existing_unscoped_tks!
                for lg_i_r, p_idx, g_p_idx in chosen_targets:
                    sgs_t = lgs_rc[lg_i_r]["segments"]
                    p_own = rc_seg_to_tk.get(g_p_idx) if has_auth_rc else None
                    n_own = rc_seg_to_tk.get(g_p_idx + 1) if has_auth_rc else None
                    if p_own is not None and p_own in pre_existing_unscoped_tks:
                        if n_own is not None and n_own != p_own and n_own not in pre_existing_unscoped_tks and (p_idx + 1) < len(sgs_t):
                            sgs_t[p_idx + 1]["baggage_recheck_before"] = True
                    else:
                        sgs_t[p_idx]["baggage_recheck_required"] = True
            elif not any_leg_has_seg_rc and not any(isinstance(_lg_u, dict) and not (_lg_u.get("segments") or []) for _lg_u in _lgs_all_raw):
                for lg_r in lgs_rc:
                    sgs_r = lg_r.get("segments") or []
                    if len(sgs_r) >= 2:
                        for sg_r in sgs_r[:-1]:
                            sg_r["baggage_recheck_required"] = True
                for tk_r in tks_rc:
                    if tk_r.get("baggage_recheck_required") is None:
                        tk_r["baggage_recheck_required"] = True
                        if top_rc_aps and not tk_r.get("baggage_recheck_airports"):
                            tk_r["baggage_recheck_airports"] = sorted(top_rc_aps)

    def _expand_multi_seller_single(item: dict[str, Any]) -> list[dict[str, Any]]:
        """Auto-split SINGLE itineraries containing >=2 competing full-itinerary quotes from distinct sellers so ranking_engine never sums them."""
        ps_u = str(item.get("purchase_structure") or "").strip().upper()
        tks_all = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
        if ps_u != "SINGLE" or len(tks_all) < 2:
            return [item]
        lgs_ex = [lg for lg in (item.get("legs") or []) if isinstance(lg, dict)]
        total_segs_ex = sum(len((lg.get("segments") or [])) for lg in lgs_ex)
        total_legs_ex = len(lgs_ex)
        sole_leg_id_ex = str(lgs_ex[0].get("leg_id") or "").strip().lower() if total_legs_ex == 1 else ""
        _OUT_LEG_ALIASES = {"out", "outbound", "dep", "depart", "departure", "one_way", "oneway", "ow", "leg0", "leg_0", "1"}
        _RET_LEG_ALIASES = {"in", "inbound", "ret", "return", "back"}

        def _matches_sole_leg_label(raw_lbl: str, *, is_direction: bool = False) -> bool:
            lbl = raw_lbl.strip().lower()
            if not lbl:
                return False
            if sole_leg_id_ex:
                if lbl == sole_leg_id_ex:
                    return True
                if sole_leg_id_ex in _RET_LEG_ALIASES:
                    return lbl in _RET_LEG_ALIASES
                if is_direction or sole_leg_id_ex in _OUT_LEG_ALIASES:
                    return lbl in _OUT_LEG_ALIASES
                return False
            return lbl in _OUT_LEG_ALIASES

        def _tk_is_subset_partition(tk: dict[str, Any]) -> bool:
            raw_lidx = tk.get("leg_index")
            if raw_lidx not in (None, "", []):
                if total_legs_ex != 1:
                    return True
                if isinstance(raw_lidx, bool):
                    return True
                if isinstance(raw_lidx, int):
                    if raw_lidx != 0:
                        return True
                elif str(raw_lidx).strip() != "0":
                    return True
            raw_lid = str(tk.get("leg_id") or "").strip()
            if raw_lid:
                if total_legs_ex != 1 or not _matches_sole_leg_label(raw_lid):
                    return True
            raw_dir = str(tk.get("direction") or "").strip()
            if raw_dir:
                dir_l = raw_dir.lower()
                if total_legs_ex == 1:
                    if not _matches_sole_leg_label(dir_l, is_direction=True):
                        return True
                elif not (total_legs_ex >= 2 and dir_l in ("round_trip", "roundtrip", "rt")):
                    return True
            raw_lids = tk.get("leg_ids")
            if raw_lids not in (None, "", []):
                if not isinstance(raw_lids, list) or total_legs_ex <= 0:
                    return True
                tk_lids_list = [str(x or "").strip() for x in raw_lids if str(x or "").strip()]
                if not tk_lids_list:
                    return True
                if total_legs_ex == 1:
                    if not all(_matches_sole_leg_label(x) for x in tk_lids_list):
                        return True
                else:
                    all_lids = {str(lg.get("leg_id") or "").strip().lower() for lg in lgs_ex}
                    tk_lids = {x.lower() for x in tk_lids_list}
                    if ("" in all_lids) or len(all_lids) != total_legs_ex or tk_lids != all_lids:
                        return True
            raw_si = tk.get("segment_indices")
            if raw_si not in (None, "", []):
                if not isinstance(raw_si, list) or total_segs_ex <= 0:
                    return True
                if not all(isinstance(x, int) and not isinstance(x, bool) for x in raw_si):
                    return True
                if set(raw_si) != set(range(total_segs_ex)):
                    return True
            raw_li = tk.get("leg_indices")
            if raw_li not in (None, "", []):
                if not isinstance(raw_li, list) or total_legs_ex <= 0:
                    return True
                if not all(isinstance(x, int) and not isinstance(x, bool) for x in raw_li):
                    return True
                if set(raw_li) != set(range(total_legs_ex)):
                    return True
            return False

        # Keep SINGLE with genuine subset split-leg/segment partitions flagged as SINGLE_STRUCTURE_MULTIPLE_TICKETS
        if any(_tk_is_subset_partition(tk) for tk in tks_all):
            return [item]
        sellers_norm = [str(tk.get("seller") or "").strip().lower() for tk in tks_all]
        if not all(sellers_norm):
            return [item]
        if len(set(sellers_norm)) >= 2:
            base_id = str(item.get("itinerary_id") or "").strip() or _item_diag_label(item)
            sw_list.append(f"{base_id}:SINGLE_MULTI_SELLER_AUTO_SPLIT({len(tks_all)})")
            split_items: list[dict[str, Any]] = []
            for s_idx, tk in enumerate(tks_all, start=1):
                cloned_it = json.loads(json.dumps(item, ensure_ascii=False))
                tk_one = json.loads(json.dumps(tk, ensure_ascii=False))
                if "ticket_no" in tk_one:
                    tk_one["ticket_no"] = 1
                cloned_it["itinerary_id"] = f"{base_id}-seller{s_idx}"
                cloned_it["tickets"] = [tk_one]
                split_items.append(cloned_it)
            return split_items

        # Same-seller competing full-itinerary fare tiers (e.g., Etihad Economy Basic vs Economy Value):
        # auto-split ONLY when EVERY pair of tickets differs on at least one comparable explicit fare axis
        # where BOTH tickets populate that axis (NEVER splits on verification_tier, missing-vs-present fields, or generic baggage prose!)
        _fare_fam_re = re.compile(
            r"\b(?:"
            r"(?:economy|eco|fare)\s+(?:basic|light|lite|saver|value|standard|classic|comfort|flex|flexi|deluxe|essential|choice(?:\s+plus)?|plus|super|extra)"
            r"|(?:basic|light|lite|saver|value|standard|classic|comfort|flex|flexi|deluxe|essential)\s+(?:economy|fare)"
            r"|bare\s+fare|choice\s+plus"
            r")\b",
            re.IGNORECASE,
        )
        fare_attrs: list[tuple[bool | None, bool | None, str, tuple[str, ...]]] = []
        for tk in tks_all:
            bag_f = tk.get("checked_baggage_included") if isinstance(tk.get("checked_baggage_included"), bool) else None
            req_bag_f = tk.get("requested_baggage_included") if isinstance(tk.get("requested_baggage_included"), bool) else None
            f_cls = str(tk.get("fare_class") or tk.get("fare_brand") or tk.get("fare_family") or "").strip().lower()
            f_txt = " ".join(
                str(tk.get(k) or "") for k in ("fare_class", "fare_brand", "fare_family", "baggage_summary", "note")
            )
            f_toks = tuple(sorted({re.sub(r"\s+", " ", m.group(0).lower()) for m in _fare_fam_re.finditer(f_txt)}))
            fare_attrs.append((bag_f, req_bag_f, f_cls, f_toks))

        def _pair_has_comparable_fare_diff(a: tuple[bool | None, bool | None, str, tuple[str, ...]], b: tuple[bool | None, bool | None, str, tuple[str, ...]]) -> bool:
            if a[0] is not None and b[0] is not None and a[0] != b[0]:
                return True
            if a[1] is not None and b[1] is not None and a[1] != b[1]:
                return True
            if a[2] and b[2] and a[2] != b[2]:
                return True
            if a[3] and b[3] and a[3] != b[3]:
                return True
            return False

        same_seller_multi_fare = all(
            _pair_has_comparable_fare_diff(fare_attrs[i_f], fare_attrs[j_f])
            for i_f in range(len(fare_attrs))
            for j_f in range(i_f + 1, len(fare_attrs))
        )
        if not same_seller_multi_fare:
            return [item]
        base_id = str(item.get("itinerary_id") or "").strip() or _item_diag_label(item)
        sw_list.append(f"{base_id}:SINGLE_MULTI_FARE_AUTO_SPLIT({len(tks_all)})")
        split_items_f: list[dict[str, Any]] = []
        for s_idx, tk in enumerate(tks_all, start=1):
            cloned_it = json.loads(json.dumps(item, ensure_ascii=False))
            tk_one = json.loads(json.dumps(tk, ensure_ascii=False))
            if "ticket_no" in tk_one:
                tk_one["ticket_no"] = 1
            cloned_it["itinerary_id"] = f"{base_id}-fare{s_idx}"
            cloned_it["tickets"] = [tk_one]
            split_items_f.append(cloned_it)
        return split_items_f

    def _parse_wall_seconds(ts: str) -> int | None:
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?", str(ts or "").strip())
        if not m:
            return None
        try:
            d_obj = _dt_cls(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6) or 0))
            return int((d_obj - _dt_cls(1970, 1, 1)).total_seconds())
        except Exception:
            return None

    def _seg_chain_key(segs_l: list[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
        return tuple(
            (normalize_airport_alias(s.get("dep_iata")) or "", normalize_airport_alias(s.get("arr_iata")) or "")
            for s in segs_l
        )

    def _pick_unique_physical_flight(
        cands_raw: list[tuple[int, list[dict[str, Any]]]],
        *,
        min_rank: int = 1,
        expected_dep: str = "",
        expected_arr: str = "",
        expected_chain: tuple[tuple[str, str], ...] | None = None,
        expected_partial_chain: tuple[tuple[str, str], ...] | None = None,
        expected_stops: int | None = None,
        target_dep_sec: int | str | None = None,
        target_arr_sec: int | str | None = None,
        target_seg_times: list[tuple[int | str | None, int | str | None]] | None = None,
        max_endpoint_drift_sec: int = 300,
    ) -> tuple[list[dict[str, Any]] | None, int, int]:
        """Group candidates into distinct physical flights first; returns (matched_segs, top_authority_rank, n_clusters_or_ties)."""
        filtered: list[tuple[int, list[dict[str, Any]], tuple[str, ...], tuple[tuple[str, str], ...], list[tuple[int, int]], str]] = []
        for r, segs in cands_raw:
            if r < min_rank or not segs:
                continue
            if expected_stops is not None and (len(segs) - 1) != expected_stops:
                continue
            d_i = normalize_airport_alias(segs[0].get("dep_iata")) or ""
            a_i = normalize_airport_alias(segs[-1].get("arr_iata")) or ""
            if expected_dep and d_i != expected_dep:
                continue
            if expected_arr and a_i != expected_arr:
                continue
            chain = _seg_chain_key(segs)
            if expected_chain is not None and chain != expected_chain:
                continue
            if expected_partial_chain is not None:
                if len(chain) != len(expected_partial_chain):
                    continue
                if any((ed and gd != ed) or (ea and ga != ea) for (ed, ea), (gd, ga) in zip(expected_partial_chain, chain)):
                    continue
            seg_times: list[tuple[int, int]] = []
            seg_airports: list[tuple[str, str]] = []
            sig_parts: list[str] = []
            ts_ok = True
            for s in segs:
                s_di = normalize_airport_alias(s.get("dep_iata")) or ""
                s_ai = normalize_airport_alias(s.get("arr_iata")) or ""
                s_dep_loc = _compose_shorthand_local_iso(s.get("dep_local"), "", iata=s_di) or str(s.get("dep_local") or "")
                s_arr_loc = _compose_shorthand_local_iso(s.get("arr_local"), "", iata=s_ai) or str(s.get("arr_local") or "")
                ds = _parse_wall_seconds(s_dep_loc)
                as_ = _parse_wall_seconds(s_arr_loc)
                if ds is None or as_ is None:
                    ts_ok = False
                    break
                seg_times.append((ds, as_))
                seg_airports.append((s_di, s_ai))
                sig_parts.append(
                    f"{_norm_fno_m(s.get('operating_flight_no') or s.get('flight_no'))}:{s_di}->{s_ai}:{s_dep_loc[:19]}:{s_arr_loc[:19]}"
                )
            if not ts_ok or not seg_times:
                continue
            d_sec, a_sec = seg_times[0][0], seg_times[-1][1]
            eff_t_dep = (
                _parse_wall_seconds(_compose_shorthand_local_iso(target_dep_sec, "", iata=seg_airports[0][0]) or target_dep_sec)
                if isinstance(target_dep_sec, str)
                else target_dep_sec
            )
            eff_t_arr = (
                _parse_wall_seconds(_compose_shorthand_local_iso(target_arr_sec, "", iata=seg_airports[-1][1]) or target_arr_sec)
                if isinstance(target_arr_sec, str)
                else target_arr_sec
            )
            if eff_t_dep is not None and abs(d_sec - eff_t_dep) > max_endpoint_drift_sec:
                continue
            if eff_t_arr is not None and abs(a_sec - eff_t_arr) > max_endpoint_drift_sec:
                continue
            if target_seg_times is not None and len(target_seg_times) == len(seg_times):
                seg_mismatch = False
                for (td_raw, ta_raw), (cd_s, ca_s), (c_di, c_ai) in zip(target_seg_times, seg_times, seg_airports):
                    td_s = (
                        _parse_wall_seconds(_compose_shorthand_local_iso(td_raw, "", iata=c_di) or td_raw)
                        if isinstance(td_raw, str)
                        else td_raw
                    )
                    ta_s = (
                        _parse_wall_seconds(_compose_shorthand_local_iso(ta_raw, "", iata=c_ai) or ta_raw)
                        if isinstance(ta_raw, str)
                        else ta_raw
                    )
                    if td_s is not None and abs(cd_s - td_s) > max_endpoint_drift_sec:
                        seg_mismatch = True
                        break
                    if ta_s is not None and abs(ca_s - ta_s) > max_endpoint_drift_sec:
                        seg_mismatch = True
                        break
                if seg_mismatch:
                    continue
            fnos_k = tuple(_norm_fno_m(s.get("operating_flight_no") or s.get("flight_no")) for s in segs)
            sig = "|".join(sig_parts)
            filtered.append((r, segs, fnos_k, chain, seg_times, sig))
        if not filtered:
            return None, 0, 0
        clusters: list[list[tuple[int, list[dict[str, Any]], tuple[str, ...], tuple[tuple[str, str], ...], list[tuple[int, int]], str]]] = []
        for entry in filtered:
            placed = False
            for cl in clusters:
                rep = cl[0]
                if (
                    entry[2] == rep[2]
                    and entry[3] == rep[3]
                    and len(entry[4]) == len(rep[4])
                    and all(abs(e_d - r_d) <= 300 and abs(e_a - r_a) <= 300 for (e_d, e_a), (r_d, r_a) in zip(entry[4], rep[4]))
                ):
                    cl.append(entry)
                    placed = True
                    break
            if not placed:
                clusters.append([entry])
        if len(clusters) != 1:
            return None, 0, len(clusters)
        cl0 = clusters[0]
        top_r = max(e[0] for e in cl0)
        by_sig: dict[str, list[dict[str, Any]]] = {}
        for e in cl0:
            if e[0] == top_r:
                by_sig[e[5]] = e[1]
        if len(by_sig) == 1:
            return next(iter(by_sig.values())), top_r, 1
        return None, top_r, len(by_sig)

    return {
        "pre_normalize_it": _pre_normalize_it,
        "propagate_recheck_self_transfer": _propagate_top_level_recheck_and_self_transfer,
        "expand_multi_seller_single": _expand_multi_seller_single,
        "infer_self_transfer_boundaries": _infer_self_transfer_boundaries,
        "parse_shorthand_flight_numbers": _parse_shorthand_flight_numbers,
        "is_shorthand_roundtrip": _is_shorthand_roundtrip,
        "shorthand_connecting_min_stops": _shorthand_connecting_min_stops,
        "compose_shorthand_local_iso": _compose_shorthand_local_iso,
        "synthesize_nonstop_shorthand": _synthesize_nonstop_shorthand,
        "parse_wall_seconds": _parse_wall_seconds,
        "seg_chain_key": _seg_chain_key,
        "pick_unique_physical_flight": _pick_unique_physical_flight,
        "item_diag_label": _item_diag_label,
        "norm_local_ts": _norm_local_ts,
        "norm_fno_m": _norm_fno_m,
        "carrier_pref_m": _carrier_pref_m,
    }


def cmd_merge_quotes(args: argparse.Namespace) -> int:
    """Deterministically merge base keyless search JSON + browser/L3 supplemental JSON(s) with alias normalization & evidence validation."""
    from datetime import datetime, timezone

    from search_engine import _build_raw_search_record
    from time_gate import LEGACY_AIRPORT_ALIASES, normalize_airport_alias

    base_path = Path(args.base).resolve()
    base_data = json.loads(base_path.read_text(encoding="utf-8"))
    ev_dir = Path(args.evidence_dir).resolve() if getattr(args, "evidence_dir", None) else None

    itineraries: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    raw_records: list[dict[str, Any]] = []
    seen_raw_keys: set[str] = set()
    notes_parts: list[str] = [str(base_data.get("notes") or "").strip()]
    price_insights = base_data.get("price_insights")
    mode_comparison = base_data.get("mode_comparison")
    query_meta = base_data.get("query")
    browser_verification_plan = base_data.get("browser_verification_plan")
    browser_only_plan = base_data.get("browser_only_plan")
    flex_date_savings = base_data.get("flex_date_savings")
    cutoff_audit = base_data.get("cutoff_audit")
    nearby_gateway_summary = list(base_data.get("nearby_gateway_summary") or [])
    upstream_drift_alerts = list(base_data.get("upstream_drift_alerts") or [])
    calendar_points = list(base_data.get("calendar_points") or [])
    search_mode = base_data.get("search_mode") or "hybrid"
    extra_files = _expand_extra_paths(getattr(args, "extra", None))
    keep_base_ts = bool(getattr(args, "keep_base_timestamp", False))
    now_merge_dt = datetime.now(timezone.utc)
    now_merge_utc = now_merge_dt.isoformat(timespec="seconds")
    base_run_utc = str(base_data.get("run_utc") or "").strip()
    run_utc = base_run_utc or now_merge_utc
    if extra_files and not keep_base_ts:
        if base_run_utc:
            try:
                b_dt = datetime.fromisoformat(base_run_utc.replace("Z", "+00:00"))
                if b_dt.tzinfo is None:
                    b_dt = b_dt.replace(tzinfo=timezone.utc)
                run_utc = base_run_utc if b_dt > now_merge_dt else now_merge_utc
            except Exception:
                run_utc = now_merge_utc
        else:
            run_utc = now_merge_utc

    norm_counters: dict[str, int] = {
        "aliases_normalized": 0,
        "baggage_aliases_backfilled": 0,
        "flat_legs_normalized": 0,
        "tier_aliases_normalized": 0,
        "evidence_aliases_normalized": 0,
    }
    aligned_count = 0
    missing_evidence: list[str] = []
    alignment_warnings: list[str] = []
    schema_warnings: list[str] = []
    align_from_base = bool(getattr(args, "align_schedule_from_base", False))

    _norm_kit = _create_wave_itinerary_normalizer(
        base_data,
        counters=norm_counters,
        schema_warnings=schema_warnings,
    )
    _pre_normalize_it = _norm_kit["pre_normalize_it"]
    _propagate_recheck_self_transfer = _norm_kit["propagate_recheck_self_transfer"]
    _expand_multi_seller_single = _norm_kit["expand_multi_seller_single"]
    _infer_self_transfer_boundaries = _norm_kit["infer_self_transfer_boundaries"]
    _parse_shorthand_flight_numbers = _norm_kit["parse_shorthand_flight_numbers"]
    _is_shorthand_roundtrip = _norm_kit["is_shorthand_roundtrip"]
    _shorthand_connecting_min_stops = _norm_kit["shorthand_connecting_min_stops"]
    _compose_shorthand_local_iso = _norm_kit["compose_shorthand_local_iso"]
    _synthesize_nonstop_shorthand = _norm_kit["synthesize_nonstop_shorthand"]
    _parse_wall_seconds = _norm_kit["parse_wall_seconds"]
    _seg_chain_key = _norm_kit["seg_chain_key"]
    _pick_unique_physical_flight = _norm_kit["pick_unique_physical_flight"]
    _item_diag_label = _norm_kit["item_diag_label"]
    _norm_local_ts = _norm_kit["norm_local_ts"]
    _norm_fno_m = _norm_kit["norm_fno_m"]
    _carrier_pref_m = _norm_kit["carrier_pref_m"]

    def _norm_raw_rec(rec_in: dict[str, Any]) -> dict[str, Any]:
        rec = dict(rec_in)
        for fld in ("origin", "destination", "origin_iata", "dest_iata"):
            v = str(rec.get(fld) or "").strip().upper()
            nv = normalize_airport_alias(v)
            if nv and nv != v:
                rec[fld] = nv
                norm_counters["aliases_normalized"] += 1
        for tfld in ("route", "route_overview", "schedule_detail"):
            rt = str(rec.get(tfld) or "")
            if rt:
                new_rt = rt
                for old_c, new_c in LEGACY_AIRPORT_ALIASES.items():
                    replaced = re.sub(rf"(?<![A-Za-z]){re.escape(old_c)}(?![A-Za-z])", new_c, new_rt)
                    if replaced != new_rt:
                        norm_counters["aliases_normalized"] += 1
                        new_rt = replaced
                rec[tfld] = new_rt
        return rec

    for r0 in base_data.get("raw_search_records") or []:
        if isinstance(r0, dict):
            rk0 = str(r0.get("record_key") or "")
            if rk0 and rk0 not in seen_raw_keys:
                seen_raw_keys.add(rk0)
                raw_records.append(_norm_raw_rec(r0))
    base_had_raw = bool(seen_raw_keys)

    def _resolve_evidence_file(ev_p: Path) -> Path | None:
        if ev_p.is_file() and ev_p.stat().st_size > 0:
            return ev_p
        for ext in (".webp", ".jpg", ".jpeg", ".png"):
            cand = ev_p.with_suffix(ext)
            if cand != ev_p and cand.is_file() and cand.stat().st_size > 0:
                return cand
        return None

    # Build cross-wave real-schedule catalog (per-leg, evidence-verified weakest-ticket authority, distinct physical flight grouping)
    from datetime import date as _date_cls, timedelta as _td_cls
    from ranking_engine import assign_segments_to_tickets

    catalog_by_fnos_date_route: dict[tuple[tuple[str, ...], str, str, str], dict[str, tuple[int, list[dict[str, Any]]]]] = {}
    base_by_fnos_date: dict[tuple[tuple[str, ...], str], dict[str, tuple[int, list[dict[str, Any]]]]] = {}
    base_by_route_date_car: dict[tuple[str, str, str, str], dict[str, tuple[int, list[dict[str, Any]]]]] = {}
    verified_ev_ticket_ids: set[int] = set()

    def _adjacent_iso_dates(iso_d: str) -> list[str]:
        if len(iso_d) != 10:
            return [iso_d] if iso_d else []
        try:
            d0 = _date_cls.fromisoformat(iso_d)
            return [d0.isoformat(), (d0 - _td_cls(days=1)).isoformat(), (d0 + _td_cls(days=1)).isoformat()]
        except Exception:
            return [iso_d]

    def _resolve_item_evidence_pass1(item: dict[str, Any], *, is_extra: bool) -> None:
        iid = _item_diag_label(item)
        for tk in item.get("tickets") or []:
            if not isinstance(tk, dict):
                continue
            ev_p_raw = str(tk.get("evidence_path") or "").strip()
            if ev_p_raw:
                ev_p = Path(ev_p_raw)
                ev_was_relative = not ev_p.is_absolute()
                if ev_was_relative and ev_dir is not None:
                    ev_p = (ev_dir / ev_p).resolve()
                resolved_ev = _resolve_evidence_file(ev_p)
                if resolved_ev is not None:
                    tk["evidence_path"] = str(resolved_ev)
                    verified_ev_ticket_ids.add(id(tk))
                else:
                    if ev_was_relative and ev_dir is not None:
                        tk["evidence_path"] = str(ev_p)
                    missing_evidence.append(f"{iid}:{ev_p}")
            elif str(tk.get("verification_tier") or "").strip().upper() in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT"):
                schema_warnings.append(f"{iid}:BOOKING_CHECKED_MISSING_EVIDENCE_PATH")

    _VALID_SCHEDULE_TIERS = {
        "BOOKING_CHECKED", "CHECKOUT_SCREENSHOT", "VERIFIED", "REFRESHED",
        "DISCOVERED", "API_LIVE", "LIVE_VERIFIED",
    }

    def _ticket_authority_rank(tk: dict[str, Any]) -> int:
        vt = str(tk.get("verification_tier") or "").strip().upper()
        if vt not in _VALID_SCHEDULE_TIERS:
            return 0
        st = str(tk.get("seller_type") or "").strip().upper()
        slr = str(tk.get("seller") or "").strip().lower()
        if vt in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT") and id(tk) in verified_ev_ticket_ids:
            return 3
        if st in ("DIRECT_AIRLINE", "AIRLINE", "AIRLINE_DIRECT") or any(tok in slr for tok in ("trip.com", "kiwi", "ryanair", "wizz")):
            return 2
        return 1

    def _segment_authority_ranks(item: dict[str, Any], leg_seg_indices: list[int], *, for_protection: bool = False) -> list[int]:
        """Compute per-segment schedule authority. When `for_protection=True`, top-level `approximate_intermediate_times` NEVER strips rank-3 BOOKING_CHECKED protection from individually verified segments, AND explicit per-ticket `segment_indices` are always honored even if sibling tickets omit them!"""
        is_approx_top = bool(item.get("approximate_intermediate_times") is True or item.get("synthetic_schedule") is True)
        if is_approx_top and not for_protection:
            return [0 for _ in leg_seg_indices]
        tks = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
        if not tks:
            return [0 for _ in leg_seg_indices]
        tk_ranks = [_ticket_authority_rank(t) for t in tks]
        seg_to_ranks: dict[int, list[int]] = {}
        # Always preserve explicit valid per-ticket segment_indices first (e.g. DIY3 Ticket 0 BOOKING_CHECKED segment_indices=[0] while Tickets 1-2 omit indices!)
        total_segs_item = sum(len((lg.get("segments") or [])) for lg in (item.get("legs") or []) if isinstance(lg, dict))
        for ti, tk in enumerate(tks):
            raw_si = tk.get("segment_indices")
            if isinstance(raw_si, list) and raw_si:
                for si_val in raw_si:
                    if isinstance(si_val, int) and not isinstance(si_val, bool) and 0 <= si_val < total_segs_item:
                        seg_to_ranks.setdefault(si_val, []).append(tk_ranks[ti])
        try:
            seg_map, is_auth = assign_segments_to_tickets(item.get("legs") or [], tks, return_authoritative=True)
            if is_auth:
                for ti, s_idx_l in enumerate(seg_map):
                    for si in s_idx_l:
                        if si not in seg_to_ranks:
                            seg_to_ranks.setdefault(si, []).append(tk_ranks[ti])
        except Exception:
            pass
        fallback_r = (0 if is_approx_top else (min(tk_ranks) if tk_ranks else 0))
        out_ranks: list[int] = []
        for si in leg_seg_indices:
            if si in seg_to_ranks:
                sr = max(seg_to_ranks[si])
                out_ranks.append(sr if (not is_approx_top or sr >= 3) else 0)
            else:
                out_ranks.append(fallback_r)
        return out_ranks

    def _schedule_authority_rank(item: dict[str, Any], *, leg_seg_indices: set[int] | None = None) -> int:
        if item.get("approximate_intermediate_times") is True or item.get("synthetic_schedule") is True:
            return 0
        tks = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
        if not tks:
            return 0
        if leg_seg_indices:
            per_s = _segment_authority_ranks(item, sorted(leg_seg_indices), for_protection=False)
            return min(per_s) if per_s else 0
        ranks = [_ticket_authority_rank(tk) for tk in tks]
        return min(ranks) if ranks else 0

    def _index_schedule_item(item: dict[str, Any]) -> None:
        if not align_from_base:
            return
        lgs = item.get("legs") or []
        seg_off = 0
        for lg in lgs:
            if not isinstance(lg, dict):
                continue
            segs = lg.get("segments") or []
            n_s = len(segs)
            leg_indices = set(range(seg_off, seg_off + n_s))
            seg_off += n_s
            if not segs or not all(s.get("dep_local") and s.get("arr_local") for s in segs):
                continue
            auth_r = _schedule_authority_rank(item, leg_seg_indices=leg_indices)
            if auth_r <= 0:
                continue
            fnos = tuple(_norm_fno_m(s.get("operating_flight_no") or s.get("flight_no")) for s in segs)
            dep_i = normalize_airport_alias(segs[0].get("dep_iata")) or ""
            arr_i = normalize_airport_alias(segs[-1].get("arr_iata")) or ""
            dep_loc_0 = _compose_shorthand_local_iso(segs[0].get("dep_local"), "", iata=dep_i) or str(segs[0].get("dep_local") or "")
            dep_d = dep_loc_0[:10]
            sig = "|".join(
                f"{_norm_fno_m(s.get('operating_flight_no') or s.get('flight_no'))}:{normalize_airport_alias(s.get('dep_iata'))}->{normalize_airport_alias(s.get('arr_iata'))}:{(_compose_shorthand_local_iso(s.get('dep_local'), '', iata=normalize_airport_alias(s.get('dep_iata')) or '') or str(s.get('dep_local') or ''))[:19]}:{(_compose_shorthand_local_iso(s.get('arr_local'), '', iata=normalize_airport_alias(s.get('arr_iata')) or '') or str(s.get('arr_local') or ''))[:19]}"
                for s in segs
            )
            tmpl = json.loads(json.dumps(segs, ensure_ascii=False))

            def _store(bucket: dict[Any, dict[str, tuple[int, list[dict[str, Any]]]]], key: Any) -> None:
                slot = bucket.setdefault(key, {})
                prev = slot.get(sig)
                if prev is None or auth_r > prev[0]:
                    slot[sig] = (auth_r, tmpl)

            if all(fnos) and len(dep_d) == 10:
                _store(base_by_fnos_date, (fnos, dep_d))
                _store(base_by_fnos_date, (fnos, ""))
                if dep_i and arr_i:
                    _store(catalog_by_fnos_date_route, (fnos, dep_d, dep_i, arr_i))
            raw_al0 = str(segs[0].get("airline") or "").strip().upper()
            pref0 = _carrier_pref_m(fnos[0] if fnos else "")
            car_keys = {ck for ck in (raw_al0, pref0) if ck}
            if dep_i and arr_i and len(dep_d) == 10 and car_keys and len(segs) == 1:
                for ck in car_keys:
                    _store(base_by_route_date_car, (dep_i, arr_i, dep_d, ck))

    def _seg_loc_iso(seg: dict[str, Any], ts_k: str, ap_k: str, fallback_ap: str = "") -> str:
        raw_v = str(seg.get(ts_k) or "").strip()
        if not raw_v:
            return ""
        ap_v = normalize_airport_alias(seg.get(ap_k)) or fallback_ap
        return _compose_shorthand_local_iso(raw_v, "", iata=ap_v) or raw_v

    def _seg_time_spec(seg: dict[str, Any], ts_k: str, ap_k: str, fallback_ap: str = "") -> int | str | None:
        loc_v = _seg_loc_iso(seg, ts_k, ap_k, fallback_ap)
        if not loc_v:
            return None
        if re.search(r"(?:Z|[+-]\d{2}:?\d{2})$", loc_v, re.IGNORECASE):
            return loc_v
        return _parse_wall_seconds(loc_v)

    def _apply_aligned_leg_segments(
        item: dict[str, Any],
        lg_idx: int | None,
        matched_segs: list[dict[str, Any]],
        *,
        seg_auth_ranks: list[int] | None = None,
        cand_auth: int = 0,
        iid: str = "",
    ) -> bool:
        """Patch ONLY verified schedule fields onto target leg, respecting per-segment ticket authority & preserving transfer/recheck semantics."""
        ps_u = str(item.get("purchase_structure") or "").strip().upper()
        item_st = item.get("self_transfer")

        def _clone_matched_respecting_semantics() -> list[dict[str, Any]]:
            cloned = json.loads(json.dumps(matched_segs, ensure_ascii=False))
            _target_lg_has_explicit_st = (
                lg_idx is not None
                and 0 <= lg_idx < len(item.get("legs") or [])
                and isinstance((item.get("legs") or [])[lg_idx], dict)
                and isinstance((item.get("legs") or [])[lg_idx].get("self_transfer_after_segment_indices"), list)
            )
            _item_has_explicit_st = isinstance(item.get("self_transfer_after_segment_indices"), list) or _target_lg_has_explicit_st
            strip_st = (item_st is False) or (ps_u == "SINGLE" and item_st is not True) or _item_has_explicit_st
            for ms in cloned:
                ms.pop("baggage_recheck_required", None)
                ms.pop("baggage_recheck_after", None)
                ms.pop("baggage_recheck_before", None)
                ms.pop("collect_and_recheck_baggage", None)
                if strip_st:
                    ms.pop("self_transfer", None)
                    ms.pop("self_transfer_after", None)
                elif not ps_u.startswith("DIY") and item_st is not True:
                    ms.pop("self_transfer", None)
                    ms.pop("self_transfer_after", None)
            # When the target itinerary carries authoritative multi-ticket segment ownership, clear any template-inferred
            # self_transfer flags that conflict with same-ticket segment pairs (e.g., Kiwi template carrier-change flag on LHR 90m!).
            tks_cl = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
            if len(tks_cl) >= 2 and len(cloned) >= 2:
                try:
                    probe_lgs = json.loads(json.dumps(item.get("legs") or [], ensure_ascii=False))
                    leg_offset_cl = 0
                    if lg_idx is not None and 0 <= lg_idx < len(probe_lgs) and isinstance(probe_lgs[lg_idx], dict):
                        leg_offset_cl = sum(
                            len((lg_p.get("segments") or []))
                            for lg_p in probe_lgs[:lg_idx]
                            if isinstance(lg_p, dict)
                        )
                        probe_lgs[lg_idx]["segments"] = cloned
                    else:
                        probe_lgs = [{"leg_id": "out", "segments": cloned}]
                    smap_cl, is_auth_cl = assign_segments_to_tickets(probe_lgs, tks_cl, return_authoritative=True)
                    if is_auth_cl:
                        s2t_cl = {si_c: ti_c for ti_c, sl_c in enumerate(smap_cl) for si_c in sl_c}
                        for k_c in range(1, len(cloned)):
                            o_prev_c = s2t_cl.get(leg_offset_cl + k_c - 1)
                            o_cur_c = s2t_cl.get(leg_offset_cl + k_c)
                            if o_prev_c is not None and o_cur_c is not None and o_prev_c == o_cur_c:
                                cloned[k_c].pop("self_transfer", None)
                                cloned[k_c - 1].pop("self_transfer_after", None)
                except Exception:
                    pass
            return cloned

        if lg_idx is not None:
            lgs_e = item.get("legs") or []
            if 0 <= lg_idx < len(lgs_e) and isinstance(lgs_e[lg_idx], dict):
                orig_segs = lgs_e[lg_idx].get("segments") or []
                if len(orig_segs) == len(matched_segs):
                    mutated = False
                    for idx_s, (osg, nsg) in enumerate(zip(orig_segs, matched_segs)):
                        own_r = seg_auth_ranks[idx_s] if (seg_auth_ranks and idx_s < len(seg_auth_ranks)) else 0
                        is_protected_seg = bool(own_r >= 3 or (cand_auth > 0 and own_r >= cand_auth))
                        for ts_k, ap_k in (("dep_local", "dep_iata"), ("arr_local", "arr_iata")):
                            cur_v = str(osg.get(ts_k) or "").strip()
                            new_v = str(nsg.get(ts_k) or "").strip()
                            if not new_v:
                                continue
                            cur_loc = _seg_loc_iso(osg, ts_k, ap_k, normalize_airport_alias(nsg.get(ap_k)) or "")
                            new_loc = _seg_loc_iso(nsg, ts_k, ap_k, normalize_airport_alias(osg.get(ap_k)) or "")
                            if cur_v and is_protected_seg:
                                if cur_loc[:19] != new_loc[:19]:
                                    alignment_warnings.append(f"{iid or _item_diag_label(item)}:leg{lg_idx}:seg{idx_s}:ALIGNMENT_CONFLICT_PROTECTED_SEGMENT")
                            elif (not cur_v) or (cur_loc[:19] != new_loc[:19]):
                                osg[ts_k] = new_v
                                mutated = True
                        for k_fill in ("dep_iata", "arr_iata", "dep_tz", "arr_tz", "airline", "operating_flight_no", "duration_min"):
                            if not osg.get(k_fill) and nsg.get(k_fill) is not None:
                                osg[k_fill] = nsg[k_fill]
                    return mutated
                lgs_e[lg_idx]["segments"] = _clone_matched_respecting_semantics()
                _propagate_recheck_self_transfer(item)
                return True
        item["legs"] = [{"leg_id": "out", "segments": _clone_matched_respecting_semantics()}]
        _propagate_recheck_self_transfer(item)
        return True

    def _try_align_extra(item: dict[str, Any]) -> None:
        nonlocal aligned_count
        if not align_from_base:
            return
        iid = _item_diag_label(item)
        lgs = item.get("legs") or []

        # Case 1: Empty legs (top-level `flights` / `flight_numbers` / `flight_no` shorthand without `legs[]`)
        # Date-only shorthand has NO time-of-day: strictly match exact `dep_d` (NEVER shift across +/-1d!).
        # Round-trip shorthand MUST NOT collapse into a 1-leg OW via Case 1!
        if not lgs:
            if _is_shorthand_roundtrip(item):
                return
            fnos = tuple(_norm_fno_m(f) for f in _parse_shorthand_flight_numbers(item) if _norm_fno_m(f))

            def _extract_iso_date_prefix(*vals: Any) -> str:
                for v in vals:
                    s_v = str(v or "").strip()[:10]
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", s_v):
                        return s_v
                return ""

            dep_d = _extract_iso_date_prefix(
                item.get("dep_date"),
                item.get("departure_date"),
                item.get("dep_local"),
                item.get("departure"),
                item.get("departure_time"),
                item.get("dep_time"),
            )
            arr_d_hint = _extract_iso_date_prefix(
                item.get("arrival_date"),
                item.get("arr_date"),
                item.get("arr_local"),
                item.get("arrival"),
                item.get("arrival_time"),
                item.get("arr_time"),
            )
            dep_i = normalize_airport_alias(item.get("dep_iata") or item.get("origin") or item.get("from")) or ""
            arr_i = normalize_airport_alias(item.get("arr_iata") or item.get("destination") or item.get("dest") or item.get("to")) or ""
            car = str(item.get("airline") or item.get("carrier") or "").strip().upper()
            raw_stops = item.get("stops")
            exp_stops: int | None = None
            if raw_stops not in (None, "") and not isinstance(raw_stops, bool):
                try:
                    exp_stops = int(str(raw_stops).strip())
                except Exception:
                    exp_stops = None
            min_stops_hint = _shorthand_connecting_min_stops(item)
            if exp_stops is not None and exp_stops < min_stops_hint:
                alignment_warnings.append(f"{iid}:STOPS_MISMATCH({exp_stops}<{min_stops_hint})")
                return
            is_nonstop_hint = (exp_stops in (None, 0)) and (min_stops_hint == 0)

            sh_dep_iso = _compose_shorthand_local_iso(
                item.get("dep_local") or item.get("departure") or item.get("dep_time") or item.get("departure_time"),
                dep_d,
                iata=dep_i,
            )
            if len(sh_dep_iso) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", sh_dep_iso[:10]):
                dep_d = sh_dep_iso[:10]
            sh_arr_iso = _compose_shorthand_local_iso(
                item.get("arr_local") or item.get("arrival") or item.get("arr_time") or item.get("arrival_time"),
                arr_d_hint or dep_d,
                iata=arr_i,
            )
            if len(sh_arr_iso) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", sh_arr_iso[:10]):
                arr_d_hint = sh_arr_iso[:10]
            sh_dep_sec = _parse_wall_seconds(sh_dep_iso) if sh_dep_iso else None
            sh_arr_sec = _parse_wall_seconds(sh_arr_iso) if sh_arr_iso else None
            raw_cands: list[tuple[int, list[dict[str, Any]]]] = []
            if fnos:
                if dep_d:
                    raw_cands.extend((base_by_fnos_date.get((fnos, dep_d)) or {}).values())
                else:
                    raw_cands.extend((base_by_fnos_date.get((fnos, "")) or {}).values())
            elif dep_i and arr_i and len(dep_d) == 10 and car and is_nonstop_hint:
                raw_cands.extend((base_by_route_date_car.get((dep_i, arr_i, dep_d, car)) or {}).values())
            raw_cands_filtered = (
                [(rk, sg_c) for (rk, sg_c) in raw_cands if (len(sg_c) - 1) >= min_stops_hint]
                if min_stops_hint > 0
                else raw_cands
            )
            matched_segs, cand_auth, n_cands = _pick_unique_physical_flight(
                raw_cands_filtered,
                min_rank=1,
                expected_dep=dep_i,
                expected_arr=arr_i,
                expected_stops=exp_stops,
                target_dep_sec=sh_dep_sec,
                target_arr_sec=sh_arr_sec,
                max_endpoint_drift_sec=300,
            )
            if matched_segs is not None and n_cands == 1:
                got_dep_iso = _compose_shorthand_local_iso(
                    matched_segs[0].get("dep_local"),
                    "",
                    iata=normalize_airport_alias(matched_segs[0].get("dep_iata")) or dep_i,
                ) or str(matched_segs[0].get("dep_local") or "")
                got_arr_iso = _compose_shorthand_local_iso(
                    matched_segs[-1].get("arr_local"),
                    "",
                    iata=normalize_airport_alias(matched_segs[-1].get("arr_iata")) or arr_i,
                ) or str(matched_segs[-1].get("arr_local") or "")
                got_dep_d = got_dep_iso[:10]
                got_arr_d = got_arr_iso[:10]
                if len(dep_d) == 10 and got_dep_d and got_dep_d != dep_d:
                    alignment_warnings.append(f"{iid}:DEP_DATE_MISMATCH({dep_d}!={got_dep_d})")
                    return
                if len(arr_d_hint) == 10 and got_arr_d and got_arr_d != arr_d_hint:
                    alignment_warnings.append(f"{iid}:ARR_DATE_MISMATCH({arr_d_hint}!={got_arr_d})")
                    return
                _apply_aligned_leg_segments(item, None, matched_segs, cand_auth=cand_auth, iid=iid)
                # Preserve verified shorthand endpoint timestamps when shorthand ticket authority >= 3 or >= template authority!
                sh_tks = [t for t in (item.get("tickets") or []) if isinstance(t, dict)]
                sh_own_r = max((_ticket_authority_rank(t) for t in sh_tks), default=0)
                if (sh_own_r >= 3 or (cand_auth > 0 and sh_own_r >= cand_auth)) and item.get("legs") and item["legs"][0].get("segments"):
                    al_segs0 = item["legs"][0]["segments"]
                    al_dep_loc = _compose_shorthand_local_iso(
                        al_segs0[0].get("dep_local"),
                        "",
                        iata=normalize_airport_alias(al_segs0[0].get("dep_iata")) or dep_i,
                    ) or str(al_segs0[0].get("dep_local") or "")
                    al_arr_loc = _compose_shorthand_local_iso(
                        al_segs0[-1].get("arr_local"),
                        "",
                        iata=normalize_airport_alias(al_segs0[-1].get("arr_iata")) or arr_i,
                    ) or str(al_segs0[-1].get("arr_local") or "")
                    if sh_dep_iso and al_dep_loc[:19] != sh_dep_iso[:19]:
                        al_segs0[0]["dep_local"] = sh_dep_iso
                        alignment_warnings.append(f"{iid}:leg0:seg0:ALIGNMENT_CONFLICT_PROTECTED_SEGMENT")
                    if sh_arr_iso and al_arr_loc[:19] != sh_arr_iso[:19]:
                        al_segs0[-1]["arr_local"] = sh_arr_iso
                        alignment_warnings.append(f"{iid}:leg0:seg{len(al_segs0)-1}:ALIGNMENT_CONFLICT_PROTECTED_SEGMENT")
                if got_dep_d and item.get("dep_date") is not None:
                    item["dep_date"] = got_dep_d
                item.pop("approximate_intermediate_times", None)
                item.pop("synthetic_schedule", None)
                aligned_count += 1
            elif n_cands > 1:
                alignment_warnings.append(f"{iid}:AMBIGUOUS_BASE_CANDIDATES({n_cands})")
            elif raw_cands:
                # Base already contains candidate(s) for this exact flight/date, but endpoint/time/stops conflicted -> NEVER fabricate a nonstop leg over a conflict!
                unfiltered_segs, _, n_unf = _pick_unique_physical_flight(
                    raw_cands_filtered,
                    min_rank=1,
                    expected_dep=dep_i,
                    expected_arr=arr_i,
                    expected_stops=exp_stops,
                )
                if unfiltered_segs is not None and n_unf == 1:
                    u_dep_d = (
                        _compose_shorthand_local_iso(
                            unfiltered_segs[0].get("dep_local"),
                            "",
                            iata=normalize_airport_alias(unfiltered_segs[0].get("dep_iata")) or dep_i,
                        )
                        or str(unfiltered_segs[0].get("dep_local") or "")
                    )[:10]
                    u_arr_d = (
                        _compose_shorthand_local_iso(
                            unfiltered_segs[-1].get("arr_local"),
                            "",
                            iata=normalize_airport_alias(unfiltered_segs[-1].get("arr_iata")) or arr_i,
                        )
                        or str(unfiltered_segs[-1].get("arr_local") or "")
                    )[:10]
                    if len(dep_d) == 10 and u_dep_d and u_dep_d != dep_d:
                        alignment_warnings.append(f"{iid}:DEP_DATE_MISMATCH({dep_d}!={u_dep_d})")
                    elif len(arr_d_hint) == 10 and u_arr_d and u_arr_d != arr_d_hint:
                        alignment_warnings.append(f"{iid}:ARR_DATE_MISMATCH({arr_d_hint}!={u_arr_d})")
                    else:
                        alignment_warnings.append(f"{iid}:NO_BASE_MATCH")
                else:
                    alignment_warnings.append(f"{iid}:NO_BASE_MATCH")
            elif not _synthesize_nonstop_shorthand(item):
                alignment_warnings.append(f"{iid}:NO_BASE_MATCH")
            return

        # Case 2: Per-leg alignment (preserves multi-leg RT / open-jaw legs, per-segment ticket authority, and strict 300s endpoints!)
        is_explicit_approx = bool(item.get("approximate_intermediate_times") is True or item.get("synthetic_schedule") is True)
        seg_off = 0
        any_leg_aligned = False
        all_legs_complete_after = True
        for lg_idx, lg in enumerate(lgs):
            if not isinstance(lg, dict):
                continue
            segs_cur = lg.get("segments") or []
            n_s = len(segs_cur)
            leg_seg_idx_list = list(range(seg_off, seg_off + n_s))
            seg_off += n_s
            leg_has_full_ts = bool(segs_cur) and all(s.get("dep_local") and s.get("arr_local") for s in segs_cur)

            if leg_has_full_ts:
                if len(segs_cur) < 2:
                    continue
                seg_ranks = _segment_authority_ranks(item, leg_seg_idx_list, for_protection=True)
                min_seg_auth = min(seg_ranks) if seg_ranks else 0
                if min_seg_auth >= 3:
                    continue
                fnos_c = tuple(_norm_fno_m(s.get("operating_flight_no") or s.get("flight_no")) for s in segs_cur)
                dep_i_c = normalize_airport_alias(segs_cur[0].get("dep_iata")) or ""
                arr_i_c = normalize_airport_alias(segs_cur[-1].get("arr_iata")) or ""
                dep_loc_c = _seg_loc_iso(segs_cur[0], "dep_local", "dep_iata", dep_i_c)
                arr_loc_c = _seg_loc_iso(segs_cur[-1], "arr_local", "arr_iata", arr_i_c)
                dep_d_c = dep_loc_c[:10]
                chain_c = _seg_chain_key(segs_cur)
                d_cur_s = _parse_wall_seconds(dep_loc_c)
                a_cur_s = _parse_wall_seconds(arr_loc_c)
                if not (all(fnos_c) and len(dep_d_c) == 10 and dep_i_c and arr_i_c and d_cur_s is not None and a_cur_s is not None):
                    if is_explicit_approx:
                        all_legs_complete_after = False
                    continue
                raw_cands_l: list[tuple[int, list[dict[str, Any]]]] = []
                for d_adj in _adjacent_iso_dates(dep_d_c):
                    raw_cands_l.extend((catalog_by_fnos_date_route.get((fnos_c, d_adj, dep_i_c, arr_i_c)) or {}).values())
                min_r = max(1, min_seg_auth + 1)
                max_seg_auth = max(seg_ranks) if seg_ranks else 0
                is_gf_l1_rough_2seg = (
                    len(segs_cur) == 2
                    and str(item.get("purchase_structure") or "").strip().upper() == "SINGLE"
                    and all(
                        "google" in str(t.get("seller") or "").lower()
                        for t in (item.get("tickets") or [])
                        if isinstance(t, dict)
                    )
                    and bool(item.get("tickets"))
                )
                interm_times = None
                if not is_explicit_approx:
                    if len(segs_cur) >= 3:
                        interm_times = [
                            (
                                _seg_time_spec(s, "dep_local", "dep_iata", dep_i_c if i_sr == 0 else ""),
                                _seg_time_spec(s, "arr_local", "arr_iata", arr_i_c if i_sr == len(segs_cur) - 1 else ""),
                            )
                            for i_sr, s in enumerate(segs_cur)
                        ]
                    elif len(segs_cur) == 2 and not is_gf_l1_rough_2seg:
                        # Enforce strict per-segment operating times on every REFRESHED (rank 2) or non-protected segment;
                        # rank >=3 segments still go through _apply_aligned_leg_segments write-protection (emitting ALIGNMENT_CONFLICT_PROTECTED_SEGMENT),
                        # while rank <=1 DISCOVERED sibling segments can be filled when another segment is rank >=3.
                        if max_seg_auth < 3 or any(r == 2 for r in seg_ranks):
                            interm_times = [
                                (
                                    (
                                        _seg_time_spec(s, "dep_local", "dep_iata", dep_i_c if i_sr == 0 else ""),
                                        _seg_time_spec(s, "arr_local", "arr_iata", arr_i_c if i_sr == len(segs_cur) - 1 else ""),
                                    )
                                    if (max_seg_auth < 3 or (i_sr < len(seg_ranks) and seg_ranks[i_sr] == 2))
                                    else (None, None)
                                )
                                for i_sr, s in enumerate(segs_cur)
                            ]
                matched_segs, cand_auth, n_cands = _pick_unique_physical_flight(
                    raw_cands_l,
                    min_rank=min_r,
                    expected_dep=dep_i_c,
                    expected_arr=arr_i_c,
                    expected_chain=chain_c,
                    target_dep_sec=d_cur_s,
                    target_arr_sec=a_cur_s,
                    target_seg_times=interm_times,
                    max_endpoint_drift_sec=300,
                )
                if n_cands > 1:
                    alignment_warnings.append(f"{iid}:leg{lg_idx}:AMBIGUOUS_SCHEDULE_CANDIDATES({n_cands})")
                    if is_explicit_approx:
                        all_legs_complete_after = False
                    continue
                if not matched_segs or len(matched_segs) != len(segs_cur):
                    if is_explicit_approx:
                        all_legs_complete_after = False
                    continue
                changed = any(
                    (_seg_loc_iso(cs, "dep_local", "dep_iata")[:19] != _seg_loc_iso(ms, "dep_local", "dep_iata")[:19])
                    or (_seg_loc_iso(cs, "arr_local", "arr_iata")[:19] != _seg_loc_iso(ms, "arr_local", "arr_iata")[:19])
                    for cs, ms in zip(segs_cur, matched_segs)
                )
                if changed:
                    if _apply_aligned_leg_segments(item, lg_idx, matched_segs, seg_auth_ranks=seg_ranks, cand_auth=cand_auth, iid=iid):
                        any_leg_aligned = True
                continue

            # Partial / missing timestamps in this specific leg
            fnos_raw = [s.get("operating_flight_no") or s.get("flight_no") for s in segs_cur]
            if not any(fnos_raw) and len(lgs) == 1 and item.get("flights"):
                rf_l = item.get("flights")
                fnos_raw = rf_l if isinstance(rf_l, list) else [x.strip() for x in re.split(r"[+,/\s]+", str(rf_l)) if x.strip()]
            if segs_cur and any(fnos_raw) and not all(fnos_raw):
                alignment_warnings.append(f"{iid}:leg{lg_idx}:PARTIAL_SEGMENT_FLIGHT_NUMBERS")
                all_legs_complete_after = False
                continue
            fnos = tuple(_norm_fno_m(f) for f in fnos_raw if _norm_fno_m(f))
            dep_i = normalize_airport_alias(
                (segs_cur[0].get("dep_iata") if segs_cur else "")
                or ((item.get("dep_iata") or item.get("origin") or item.get("from")) if lg_idx == 0 else "")
            ) or ""
            arr_i = normalize_airport_alias(
                (segs_cur[-1].get("arr_iata") if segs_cur else "")
                or ((item.get("arr_iata") or item.get("destination") or item.get("dest") or item.get("to")) if lg_idx == 0 else "")
            ) or ""
            dep_loc_p = _seg_loc_iso(segs_cur[0], "dep_local", "dep_iata", dep_i) if segs_cur else ""
            dep_d = str(dep_loc_p or (item.get("dep_date") if lg_idx == 0 else "") or "")[:10]
            exp_chain = _seg_chain_key(segs_cur) if (segs_cur and all(s.get("dep_iata") and s.get("arr_iata") for s in segs_cur)) else None
            exp_partial = _seg_chain_key(segs_cur) if (segs_cur and exp_chain is None and any(s.get("dep_iata") or s.get("arr_iata") for s in segs_cur)) else None
            t_dep_s = _seg_time_spec(segs_cur[0], "dep_local", "dep_iata", dep_i) if segs_cur else None
            t_arr_s = _seg_time_spec(segs_cur[-1], "arr_local", "arr_iata", arr_i) if segs_cur else None
            car = str((segs_cur[0].get("airline") if segs_cur else "") or (item.get("airline") or item.get("carrier") if lg_idx == 0 else "") or "").strip().upper()
            raw_stops = item.get("stops") if len(lgs) == 1 else (len(segs_cur) - 1 if segs_cur else None)
            is_nonstop_hint = (raw_stops in (None, "", 0, "0")) and (len(segs_cur) <= 1)

            raw_cands_p: list[tuple[int, list[dict[str, Any]]]] = []
            if fnos:
                if dep_d:
                    for d_cand in (_adjacent_iso_dates(dep_d) if t_dep_s is not None else [dep_d]):
                        raw_cands_p.extend((base_by_fnos_date.get((fnos, d_cand)) or {}).values())
                else:
                    raw_cands_p.extend((base_by_fnos_date.get((fnos, "")) or {}).values())
            elif dep_i and arr_i and len(dep_d) == 10 and car and is_nonstop_hint:
                raw_cands_p.extend((base_by_route_date_car.get((dep_i, arr_i, dep_d, car)) or {}).values())

            seg_ranks_p = _segment_authority_ranks(item, leg_seg_idx_list, for_protection=True) if segs_cur else []
            part_seg_times = None
            if not is_explicit_approx and segs_cur:
                part_seg_times = [
                    (
                        t_dep_s if i_sp == 0 else _seg_time_spec(s, "dep_local", "dep_iata"),
                        t_arr_s if i_sp == len(segs_cur) - 1 else _seg_time_spec(s, "arr_local", "arr_iata"),
                    )
                    for i_sp, s in enumerate(segs_cur)
                ]
            matched_segs, cand_auth, n_cands = _pick_unique_physical_flight(
                raw_cands_p,
                min_rank=1,
                expected_dep=dep_i,
                expected_arr=arr_i,
                expected_chain=exp_chain,
                expected_partial_chain=exp_partial,
                target_dep_sec=t_dep_s,
                target_arr_sec=t_arr_s,
                target_seg_times=part_seg_times,
                max_endpoint_drift_sec=300,
            )
            if matched_segs is not None and n_cands == 1:
                _apply_aligned_leg_segments(item, lg_idx, matched_segs, seg_auth_ranks=seg_ranks_p, cand_auth=cand_auth, iid=iid)
                any_leg_aligned = True
            else:
                all_legs_complete_after = False
                if n_cands > 1:
                    alignment_warnings.append(f"{iid}:leg{lg_idx}:AMBIGUOUS_BASE_CANDIDATES({n_cands})")
                else:
                    alignment_warnings.append(f"{iid}:leg{lg_idx}:NO_BASE_MATCH")

        if any_leg_aligned:
            aligned_count += 1
            if all_legs_complete_after:
                item.pop("approximate_intermediate_times", None)
                item.pop("synthetic_schedule", None)

    def _finalize_it(item: dict[str, Any], *, is_extra: bool) -> dict[str, Any]:
        if is_extra:
            _try_align_extra(item)
        # Only synthesize directly when alignment was NOT run (or non-extra item);
        # when align_from_base=True on extras, Case 1 handles pure NO_BASE_MATCH synthesis while keeping mismatches/ambiguities/RT blocked!
        if (not is_extra or not align_from_base) and not item.get("legs"):
            _synthesize_nonstop_shorthand(item)
        iid = _item_diag_label(item)
        ps_chk = str(item.get("purchase_structure") or "").strip().upper()
        tks_chk_all = item.get("tickets") or []
        if ps_chk == "SINGLE" and len(tks_chk_all) >= 2:
            schema_warnings.append(f"{iid}:SINGLE_STRUCTURE_MULTIPLE_TICKETS({len(tks_chk_all)})")
        lgs_chk = item.get("legs") or []
        if not lgs_chk:
            schema_warnings.append(f"{iid}:MISSING_SEGMENT_TIMESTAMPS")
        else:
            has_missing_ts = False
            for lg_i_c, lg_c in enumerate(lgs_chk):
                sgs_c = (lg_c.get("segments") or []) if isinstance(lg_c, dict) else []
                if not sgs_c:
                    schema_warnings.append(f"{iid}:leg{lg_i_c}:EMPTY_LEG_SEGMENTS")
                elif any((not s.get("dep_local")) or (not s.get("arr_local")) for s in sgs_c):
                    has_missing_ts = True
            if has_missing_ts:
                schema_warnings.append(f"{iid}:MISSING_SEGMENT_TIMESTAMPS")
        if not tks_chk_all or any(t.get("price_orig") in (None, "") or not str(t.get("currency") or "").strip() for t in tks_chk_all):
            schema_warnings.append(f"{iid}:MISSING_TICKET_PRICE_OR_CURRENCY")
        if is_extra or not base_had_raw:
            rec = _build_raw_search_record(
                legs=item.get("legs") or [],
                tickets=item.get("tickets") or [],
                record_type=f"MERGED_{str((item.get('tickets') or [{}])[0].get('verification_tier') or 'DISCOVERED').upper()}",
                direction="ROUND_TRIP" if len(item.get("legs") or []) >= 2 else "OUTBOUND",
                search_mode=str(search_mode or "hybrid"),
                source=str(item.get("provider") or ((item.get("tickets") or [{}])[0].get("seller") or "Merged")),
                status_note="INCLUDED",
                coverage_unit=str(item.get("coverage_unit") or ""),
            )
            if rec and rec["record_key"] not in seen_raw_keys:
                seen_raw_keys.add(rec["record_key"])
                raw_records.append(rec)
        return item

    # Pass 1: Pre-normalize + auto-split multi-seller SINGLE + resolve evidence FIRST, then build evidence-verified cross-wave schedule catalog
    staged_items: list[tuple[bool, dict[str, Any]]] = []
    normalized_base_its: list[dict[str, Any]] = []
    for it in base_data.get("itineraries") or []:
        for norm_b in _expand_multi_seller_single(_pre_normalize_it(it)):
            _resolve_item_evidence_pass1(norm_b, is_extra=False)
            _index_schedule_item(norm_b)
            normalized_base_its.append(norm_b)
            staged_items.append((False, norm_b))
    coverage.extend(base_data.get("coverage") or [])

    def _merge_nearby_gateways(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge & deduplicate nearby_gateway_summary by (gateway, direction), preferring complete/feasible & cheaper entries."""
        import math

        merged_g: list[dict[str, Any]] = []
        idx_by_key: dict[tuple[str, str], int] = {}
        idx_by_gw: dict[str, int] = {}

        def _gw_rank(g: dict[str, Any]) -> tuple[int, float]:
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

        for raw_in in [*existing, *incoming]:
            if not isinstance(raw_in, dict):
                continue
            gw_u = str(raw_in.get("gateway") or "").strip().upper()
            dir_u = str(raw_in.get("direction") or "").strip().upper()
            if not gw_u:
                continue
            hit_idx = idx_by_key.get((gw_u, dir_u))
            upgraded_blank = False
            if hit_idx is None and not dir_u:
                hit_idx = idx_by_gw.get(gw_u)
            elif hit_idx is None and (gw_u, "") in idx_by_key:
                hit_idx = idx_by_key[(gw_u, "")]
                upgraded_blank = True
            if hit_idx is None:
                new_i = len(merged_g)
                merged_g.append(dict(raw_in))
                idx_by_key[(gw_u, dir_u)] = new_i
                idx_by_gw.setdefault(gw_u, new_i)
            else:
                if _gw_rank(raw_in) < _gw_rank(merged_g[hit_idx]):
                    prev_dir = str(merged_g[hit_idx].get("direction") or "").strip().upper()
                    new_obj = dict(raw_in)
                    if not dir_u and prev_dir:
                        new_obj["direction"] = prev_dir
                    merged_g[hit_idx] = new_obj
                    if upgraded_blank or (not prev_dir and dir_u):
                        idx_by_key.pop((gw_u, ""), None)
                        idx_by_key[(gw_u, dir_u)] = hit_idx
                elif upgraded_blank and dir_u:
                    # Existing directionless entry won on rank; preserve its direction if empty or re-key cleanly
                    merged_g[hit_idx].setdefault("direction", dir_u)
                    if not str(merged_g[hit_idx].get("direction") or "").strip():
                        merged_g[hit_idx]["direction"] = dir_u
                    idx_by_key.pop((gw_u, ""), None)
                    idx_by_key[(gw_u, dir_u)] = hit_idx
        merged_g.sort(key=_gw_rank)
        return merged_g

    extra_wave_records: list[tuple[str, dict[str, Any]]] = []
    normalized_its_by_file: dict[str, list[dict[str, Any]]] = {}
    cdp_audit_summaries: list[dict[str, Any]] = []
    if isinstance(base_data.get("cdp_audit_summary"), dict):
        cdp_audit_summaries.append(dict(base_data["cdp_audit_summary"]))
    unverified_browser_leads: list[dict[str, Any]] = list(base_data.get("unverified_browser_leads") or []) if isinstance(base_data.get("unverified_browser_leads"), list) else []
    outbound_leads: list[dict[str, Any]] = list(base_data.get("outbound_leads") or []) if isinstance(base_data.get("outbound_leads"), list) else []
    out_of_region_radar_leads: list[dict[str, Any]] = list(base_data.get("out_of_region_radar_leads") or []) if isinstance(base_data.get("out_of_region_radar_leads"), list) else []
    captcha_blocked_sources_set: set[str] = {str(x).strip() for x in (base_data.get("captcha_blocked_sources") or []) if str(x).strip()}
    _extra_basename_counts: dict[str, int] = {}
    for _ex_r in extra_files:
        _bn = Path(_ex_r).resolve().name
        _extra_basename_counts[_bn] = _extra_basename_counts.get(_bn, 0) + 1
    for _ex_i, extra_raw in enumerate(extra_files, start=1):
        ex_path = Path(extra_raw).resolve()
        ex_data = json.loads(ex_path.read_text(encoding="utf-8"))
        file_disp = f"{ex_path.parent.name}/{ex_path.name}#{_ex_i}" if _extra_basename_counts.get(ex_path.name, 0) > 1 else ex_path.name
        extra_wave_records.append((file_disp, ex_data))
        file_norm_bucket = normalized_its_by_file.setdefault(file_disp, [])
        for it in ex_data.get("itineraries") or []:
            for norm_e in _expand_multi_seller_single(_pre_normalize_it(it)):
                _resolve_item_evidence_pass1(norm_e, is_extra=True)
                _index_schedule_item(norm_e)
                file_norm_bucket.append(norm_e)
                staged_items.append((True, norm_e))
        coverage.extend(ex_data.get("coverage") or [])
        for r in ex_data.get("raw_search_records") or []:
            if isinstance(r, dict):
                rk = str(r.get("record_key") or "")
                if rk and rk not in seen_raw_keys:
                    seen_raw_keys.add(rk)
                    raw_records.append(_norm_raw_rec(r))
        if isinstance(ex_data.get("cdp_audit_summary"), dict):
            cdp_audit_summaries.append(dict(ex_data["cdp_audit_summary"]))
        if isinstance(ex_data.get("unverified_browser_leads"), list):
            unverified_browser_leads.extend(ex_data["unverified_browser_leads"])
        if isinstance(ex_data.get("outbound_leads"), list):
            outbound_leads.extend(ex_data["outbound_leads"])
        if isinstance(ex_data.get("out_of_region_radar_leads"), list):
            out_of_region_radar_leads.extend(ex_data["out_of_region_radar_leads"])
        for bs_x in (ex_data.get("captcha_blocked_sources") or []):
            if str(bs_x).strip():
                captcha_blocked_sources_set.add(str(bs_x).strip())
        if ex_data.get("price_insights") and price_insights is None:
            price_insights = ex_data["price_insights"]
        if ex_data.get("mode_comparison") and mode_comparison is None:
            mode_comparison = ex_data["mode_comparison"]
        if ex_data.get("query") and query_meta is None:
            query_meta = ex_data["query"]
        if ex_data.get("browser_verification_plan") and browser_verification_plan is None:
            browser_verification_plan = ex_data["browser_verification_plan"]
        if ex_data.get("browser_only_plan") and browser_only_plan is None:
            browser_only_plan = ex_data["browser_only_plan"]
        if ex_data.get("flex_date_savings") and flex_date_savings is None:
            flex_date_savings = ex_data["flex_date_savings"]
        if ex_data.get("cutoff_audit") and cutoff_audit is None:
            cutoff_audit = ex_data["cutoff_audit"]
        if isinstance(ex_data.get("nearby_gateway_summary"), list) and ex_data["nearby_gateway_summary"]:
            nearby_gateway_summary = _merge_nearby_gateways(nearby_gateway_summary, ex_data["nearby_gateway_summary"])
        if ex_data.get("upstream_drift_alerts"):
            upstream_drift_alerts.extend(ex_data["upstream_drift_alerts"])
        if ex_data.get("calendar_points"):
            calendar_points.extend(ex_data["calendar_points"])
        if str(ex_data.get("notes") or "").strip():
            notes_parts.append(str(ex_data["notes"]).strip())

    # Pass 2: Finalize alignment (using unified base+extra schedule catalog), evidence validation & raw records
    for is_ex_flag, st_item in staged_items:
        itineraries.append(_finalize_it(st_item, is_extra=is_ex_flag))

    # Deduplicate coverage units preserving latest entry per unit_key, then flag aggregated planned != 0/1
    dedup_cov: list[dict[str, Any]] = []
    seen_cov: dict[str, int] = {}
    for c in coverage:
        uk = str(c.get("unit_key") or "") if isinstance(c, dict) else ""
        if uk:
            if uk in seen_cov:
                dedup_cov[seen_cov[uk]] = c
            else:
                seen_cov[uk] = len(dedup_cov)
                dedup_cov.append(c)
        else:
            dedup_cov.append(c)
    for c_idx, c in enumerate(dedup_cov):
        if isinstance(c, dict) and "planned" in c and c.get("planned") is not None:
            raw_p = c.get("planned")
            is_unit_p = (
                isinstance(raw_p, bool)
                or (isinstance(raw_p, int) and raw_p in (0, 1))
                or (isinstance(raw_p, float) and raw_p in (0.0, 1.0))
            )
            if not is_unit_p:
                try:
                    p_int = int(str(raw_p).strip())
                    is_unit_p = p_int in (0, 1)
                except Exception:
                    is_unit_p = False
            if not is_unit_p:
                c_lbl = str(c.get("unit_key") or f"row#{c_idx}")
                schema_warnings.append(f"coverage:{c_lbl}:NON_UNIT_PLANNED({raw_p})_MUST_BE_0_OR_1")

    # Defense-in-depth: enforce query.depart_after_local AND query.arrive_before_local BEFORE ID disambiguation
    _dep_after_m = str((query_meta or {}).get("depart_after_local") or "").strip() if isinstance(query_meta, dict) else ""
    _dep_after_tz_m = str((query_meta or {}).get("depart_after_tz") or "Asia/Shanghai").strip() if isinstance(query_meta, dict) else "Asia/Shanghai"
    _arr_before_m = str((query_meta or {}).get("arrive_before_local") or "").strip() if isinstance(query_meta, dict) else ""
    _arr_before_tz_m = str((query_meta or {}).get("arrive_before_tz") or "Asia/Shanghai").strip() if isinstance(query_meta, dict) else "Asia/Shanghai"
    depart_after_pruned_count = 0
    arrive_before_pruned_count = 0
    if _dep_after_m or _arr_before_m:
        try:
            from time_gate import airport_tz as _m_ap_tz, parse_dt_to_utc as _m_parse_utc

            _dep_cut_utc_m = _m_parse_utc(_dep_after_m, _dep_after_tz_m or "Asia/Shanghai") if _dep_after_m else None
            _arr_cut_utc_m = _m_parse_utc(_arr_before_m, _arr_before_tz_m or "Asia/Shanghai") if _arr_before_m else None
            _kept_m: list[dict[str, Any]] = []
            for _mit in itineraries:
                _m_lgs = _mit.get("legs") if isinstance(_mit, dict) else None
                _m_lg0 = _m_lgs[0] if (isinstance(_m_lgs, list) and _m_lgs and isinstance(_m_lgs[0], dict)) else {}
                _m_segs = _m_lg0.get("segments") if isinstance(_m_lg0.get("segments"), list) else []
                _m_seg0 = _m_segs[0] if (_m_segs and isinstance(_m_segs[0], dict)) else None
                if _dep_cut_utc_m is not None and _m_seg0 and _m_seg0.get("dep_local"):
                    try:
                        _m_ap = str(_m_seg0.get("dep_iata") or "").strip().upper()
                        _m_tz = _m_seg0.get("dep_tz") or (_m_ap_tz(_m_ap) if _m_ap else None) or _dep_after_tz_m
                        if _m_parse_utc(str(_m_seg0["dep_local"]), _m_tz) < _dep_cut_utc_m:
                            depart_after_pruned_count += 1
                            continue
                    except Exception:
                        pass
                _m_lgl = _m_lgs[-1] if (isinstance(_m_lgs, list) and _m_lgs and isinstance(_m_lgs[-1], dict)) else {}
                _m_segsl = _m_lgl.get("segments") if isinstance(_m_lgl.get("segments"), list) else []
                _m_segl = _m_segsl[-1] if (_m_segsl and isinstance(_m_segsl[-1], dict)) else None
                if _arr_cut_utc_m is not None and _m_segl and _m_segl.get("arr_local"):
                    try:
                        _m_ap_a = str(_m_segl.get("arr_iata") or "").strip().upper()
                        _m_tz_a = _m_segl.get("arr_tz") or (_m_ap_tz(_m_ap_a) if _m_ap_a else None) or _arr_before_tz_m
                        if _m_parse_utc(str(_m_segl["arr_local"]), _m_tz_a) >= _arr_cut_utc_m:
                            arrive_before_pruned_count += 1
                            continue
                    except Exception:
                        pass
                _kept_m.append(_mit)
            itineraries = _kept_m
        except Exception:
            pass
    if isinstance(cutoff_audit, dict) or depart_after_pruned_count > 0 or arrive_before_pruned_count > 0:
        cutoff_audit = dict(cutoff_audit) if isinstance(cutoff_audit, dict) else {}
        cutoff_audit["total_itineraries"] = len(itineraries)
        if depart_after_pruned_count > 0:
            cutoff_audit["before_depart_cutoff_pruned_count"] = (
                int(cutoff_audit.get("before_depart_cutoff_pruned_count") or 0) + depart_after_pruned_count
            )
        if arrive_before_pruned_count > 0:
            cutoff_audit["after_arrive_cutoff_pruned_count"] = (
                int(cutoff_audit.get("after_arrive_cutoff_pruned_count") or 0) + arrive_before_pruned_count
            )

    # Disambiguate duplicate itinerary_id across independent short-wave files so ledger_db PK & change tracking never collide
    _seen_merged_ids: set[str] = set()
    itinerary_ids_disambiguated = 0
    for _mit in itineraries:
        if not isinstance(_mit, dict):
            continue
        _mid = str(_mit.get("itinerary_id") or "").strip()
        if not _mid:
            continue
        if _mid not in _seen_merged_ids:
            _seen_merged_ids.add(_mid)
            continue
        _m_lgs = _mit.get("legs")
        _m_lg0 = _m_lgs[0] if (isinstance(_m_lgs, list) and _m_lgs and isinstance(_m_lgs[0], dict)) else {}
        _m_segs = _m_lg0.get("segments") if isinstance(_m_lg0.get("segments"), list) else []
        _m_seg0 = _m_segs[0] if (_m_segs and isinstance(_m_segs[0], dict)) else {}
        _m_ymd = re.sub(r"[^0-9]", "", str(_m_seg0.get("dep_local") or "")[:10])
        _mcand = f"{_mid}-{_m_ymd}" if (_m_ymd and _m_ymd not in _mid) else _mid
        _mseq = 2
        while _mcand in _seen_merged_ids:
            _mcand = f"{_mid}-{_m_ymd + '-' if (_m_ymd and _m_ymd not in _mid) else ''}m{_mseq}"
            _mseq += 1
        _mit["itinerary_id"] = _mcand
        _seen_merged_ids.add(_mcand)
        itinerary_ids_disambiguated += 1

    _FATAL_SCHEMA_TOKENS = (
        "EMPTY_LEG_SEGMENTS",
        "MISSING_SEGMENT_TIMESTAMPS",
        "MISSING_TICKET_PRICE_OR_CURRENCY",
        "SINGLE_STRUCTURE_MULTIPLE_TICKETS",
        "BOOKING_CHECKED_MISSING_EVIDENCE_PATH",
    )
    fatal_schema_errors = [sw for sw in schema_warnings if any(tok in sw for tok in _FATAL_SCHEMA_TOKENS)]

    require_wave_audit = bool(getattr(args, "require_wave_audit", False))
    strict_wave_gate = bool(getattr(args, "strict_wave_gate", False))
    wave_audit_summary = _audit_browser_waves(
        extra_wave_records,
        require_wave_audit=require_wave_audit,
        normalize_airport_alias_fn=normalize_airport_alias,
        base_data=base_data,
        missing_evidence=missing_evidence,
        strict_wave_gate=strict_wave_gate,
        fatal_schema_errors=fatal_schema_errors,
        normalized_its_by_file=normalized_its_by_file,
        normalized_base_its=normalized_base_its,
    )

    for w_cs in (wave_audit_summary.pop("wave_captcha_sources", None) or []):
        if str(w_cs).strip():
            captcha_blocked_sources_set.add(str(w_cs).strip())

    def _norm_cov_src_cmp(val: Any) -> str:
        return str(val or "").strip().replace("_", " ").replace("-", " ").lower()

    def _norm_cov_scope_preserve_metro(raw_val: Any) -> str:
        s = str(raw_val or "").strip()
        if not s:
            return ""
        if len(s) == 3 and s.isalpha():
            su = s.upper()
            return normalize_airport_alias(su) or su
        return s

    # Synthesize deduplicated Google Flights platform coverage rows from wave_audit (gf_batch_card_counts / checked_units)
    # preserving exact metro-city scope casing (e.g. "Shanghai") from base coverage / origin_query / destination_query
    # so briefs report Google Flights(有效N,受阻M) and non-zero L1双源交集 on BOTH forward and reverse metro queries!
    _non_gf_by_od_dt_ci: dict[tuple[str, str, str], tuple[str, str, set[str]]] = {}
    _non_gf_orig_scopes_ci: dict[str, str] = {}
    _non_gf_dest_scopes_ci: dict[str, str] = {}
    _existing_gf_ok_od_dt_ci: set[tuple[str, str, str]] = set()
    _existing_cov_uks = {str(c.get("unit_key") or "").strip().lower() for c in dedup_cov if isinstance(c, dict)}
    for c_ex in dedup_cov:
        if not isinstance(c_ex, dict):
            continue
        c_src_n = _norm_cov_src_cmp(c_ex.get("source") or c_ex.get("provider"))
        c_o = _norm_cov_scope_preserve_metro(c_ex.get("dep_iata") or c_ex.get("origin"))
        c_d = _norm_cov_scope_preserve_metro(c_ex.get("dest_scope") or c_ex.get("destination"))
        c_dt = str(c_ex.get("date_cond") or c_ex.get("dep_date") or "").strip()
        c_st = str(c_ex.get("status") or "").strip().upper()
        c_ps = str(c_ex.get("purchase_structure") or "").strip().upper()
        if c_src_n == "google flights":
            if c_o and c_d and c_st in ("PRICED", "NO_FARE", "OK"):
                _existing_gf_ok_od_dt_ci.add((c_o.lower(), c_d.lower(), c_dt))
        elif c_o and c_d and c_st in ("PRICED", "NO_FARE", "OK"):
            _non_gf_orig_scopes_ci.setdefault(c_o.lower(), c_o)
            _non_gf_dest_scopes_ci.setdefault(c_d.lower(), c_d)
            k_ci = (c_o.lower(), c_d.lower(), c_dt)
            if k_ci not in _non_gf_by_od_dt_ci:
                _non_gf_by_od_dt_ci[k_ci] = (c_o, c_d, set())
            if c_ps:
                _non_gf_by_od_dt_ci[k_ci][2].add(c_ps)

    _gf_synth_merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    _gf_st_rank = {"PRICED": 2, "NO_FARE": 1}
    for gcr in (wave_audit_summary.pop("gf_coverage_records", None) or []):
        h_g = _norm_cov_scope_preserve_metro(gcr.get("hub"))
        if not h_g:
            continue
        is_h_orig = bool(gcr.get("is_hub_origin"))
        anc_cands = [_norm_cov_scope_preserve_metro(a) for a in (gcr.get("anchor_cands") or []) if _norm_cov_scope_preserve_metro(a)]
        metro_hint = str(gcr.get("metro_hint") or "").strip()
        explicit_metro_q = str(gcr.get("explicit_metro_query") or "").strip()
        dt_g = str(gcr.get("date_cond") or "").strip()
        ps_hint_g = str(gcr.get("purchase_structure") or "ONE_WAY").strip().upper()
        st_g_val = str(gcr.get("status") or "PRICED").strip().upper()
        probe_cands = list(dict.fromkeys(([metro_hint] if metro_hint else []) + anc_cands))
        chosen_anc = ""
        matched_ps_set: set[str] = set()
        for pc in probe_cands:
            probe_ci = (h_g.lower(), pc.lower(), dt_g) if is_h_orig else (pc.lower(), h_g.lower(), dt_g)
            if probe_ci in _non_gf_by_od_dt_ci:
                ex_o, ex_d, ex_ps = _non_gf_by_od_dt_ci[probe_ci]
                chosen_anc = ex_d if is_h_orig else ex_o
                matched_ps_set = ex_ps
                break
        if not chosen_anc:
            side_scopes_ci = _non_gf_dest_scopes_ci if is_h_orig else _non_gf_orig_scopes_ci
            for pc in probe_cands:
                if pc.lower() in side_scopes_ci:
                    chosen_anc = side_scopes_ci[pc.lower()]
                    break
        if not chosen_anc:
            if explicit_metro_q:
                chosen_anc = explicit_metro_q
            elif anc_cands:
                chosen_anc = anc_cands[0]
        orig_g, dest_g = (h_g, chosen_anc) if is_h_orig else (chosen_anc, h_g)
        if not orig_g or not dest_g:
            continue
        m_key_g = (orig_g.lower(), dest_g.lower(), dt_g)
        if m_key_g in _existing_gf_ok_od_dt_ci:
            continue
        ps_eff_g = ps_hint_g
        if len(matched_ps_set) == 1:
            only_ps = next(iter(matched_ps_set))
            if only_ps == ps_hint_g or only_ps == "SINGLE" or (only_ps in ("ONE_WAY", "ROUND_TRIP") and ps_hint_g in ("ONE_WAY", "ROUND_TRIP")):
                ps_eff_g = only_ps
        prev_g = _gf_synth_merged.get(m_key_g)
        if prev_g is None or _gf_st_rank.get(st_g_val, 0) > _gf_st_rank.get(str(prev_g.get("status") or ""), 0):
            _gf_synth_merged[m_key_g] = {
                "unit_key": f"Google Flights|WAVE_{ps_eff_g}|{orig_g}|{dest_g}|{dt_g}",
                "source": "Google Flights",
                "provider": "Google Flights",
                "purchase_structure": ps_eff_g,
                "dep_iata": orig_g,
                "origin": orig_g,
                "dest_scope": dest_g,
                "destination": dest_g,
                "date_cond": dt_g,
                "dep_date": dt_g,
                "planned": 1,
                "attempted": 1,
                "status": st_g_val,
                "queried_at_utc": run_utc,
                "evidence": "",
                "error_detail": "",
                "remediation": "",
            }
    for m_rec_g in _gf_synth_merged.values():
        uk_gf = m_rec_g["unit_key"].lower()
        if uk_gf not in _existing_cov_uks:
            _existing_cov_uks.add(uk_gf)
            dedup_cov.append(m_rec_g)

    # Synthesize deduplicated coverage rows for wave_audit / CDP terminal gaps not already present in dedup_cov
    # so ledger_db / cmd_query / brief / prior-round reference ALWAYS disclose gaps (never "Gaps None"!)
    for dgr in (wave_audit_summary.pop("disclosed_gap_records", None) or []):
        uk_g = str(dgr.get("unit_key") or "").strip()
        if not uk_g or uk_g.lower() in _existing_cov_uks:
            continue
        src_g = str(dgr.get("source") or "Browser").strip()
        udisp_g = str(dgr.get("unit_disp") or "").strip()
        st_g = str(dgr.get("status") or "BLOCKED").strip()
        # Avoid duplicating if an equivalent coverage row for the same source + unit/hub + status already exists
        if any(
            isinstance(c, dict)
            and _norm_cov_src_cmp(c.get("source") or c.get("provider")) == _norm_cov_src_cmp(src_g)
            and str(c.get("status") or "").strip().upper() == st_g.upper()
            and (udisp_g.lower() in str(c.get("unit_key") or "").lower() or str(c.get("unit_key") or "").lower() in udisp_g.lower())
            for c in dedup_cov
        ):
            continue
        _existing_cov_uks.add(uk_g.lower())
        m_dt_g = re.search(r"(?<![0-9])(20\d{2}-\d{2}-\d{2}(?:\.\.20\d{2}-\d{2}-\d{2})?)(?![0-9])", udisp_g)
        dep_c_g = ",".join((query_meta.get("origins") or [])[:2]) if isinstance(query_meta, dict) else ""
        date_c_g = m_dt_g.group(1) if m_dt_g else (str(query_meta.get("departure_date") or "") if isinstance(query_meta, dict) else "")
        dedup_cov.append({
            "unit_key": uk_g,
            "source": src_g,
            "provider": src_g,
            "purchase_structure": "BROWSER_WAVE",
            "dep_iata": dep_c_g,
            "origin": dep_c_g,
            "dest_scope": udisp_g[:64],
            "destination": udisp_g[:64],
            "date_cond": date_c_g,
            "dep_date": date_c_g,
            "planned": 1,
            "attempted": int(dgr.get("attempted", 1)),
            "status": st_g,
            "queried_at_utc": run_utc,
            "error_detail": str(dgr.get("error_detail") or st_g),
        })

    # Merge cdp_audit_summary across base & extra files honestly (NEVER drop PARTIAL or unexecuted tasks!)
    merged_cdp_audit_summary: dict[str, Any] | None = None
    if cdp_audit_summaries:
        any_cdp_partial = any(
            str(cs.get("status") or "").strip().upper() != "COMPLETED" or bool(cs.get("coverage_incomplete"))
            for cs in cdp_audit_summaries
        )
        m_unexec_tasks: list[Any] = []
        m_unexec_starved: list[Any] = []
        m_unexec_explore: list[Any] = []
        m_unexec_l3: list[Any] = []
        m_blocked_srcs: set[str] = set()
        m_blocked_lgn: set[str] = set()
        m_plan_warns: list[str] = []
        for cs in cdp_audit_summaries:
            m_unexec_tasks.extend(cs.get("unexecuted_tasks") or [])
            m_unexec_starved.extend(cs.get("unexecuted_starved_followups") or [])
            m_unexec_explore.extend(cs.get("unexecuted_explore_urls") or [])
            m_unexec_l3.extend(cs.get("unexecuted_l3_tasks") or [])
            m_blocked_srcs.update(str(x) for x in (cs.get("blocked_sources") or []) if str(x).strip())
            m_blocked_lgn.update(str(x) for x in (cs.get("blocked_login_hosts") or []) if str(x).strip())
            if cs.get("plan_parse_warning"):
                m_plan_warns.append(str(cs["plan_parse_warning"]))
        captcha_blocked_sources_set.update(m_blocked_srcs)
        merged_cdp_audit_summary = {
            "status": "PARTIAL" if (any_cdp_partial or m_unexec_tasks or m_unexec_starved or m_unexec_explore or m_unexec_l3 or m_plan_warns) else "COMPLETED",
            "coverage_incomplete": bool(any_cdp_partial or m_unexec_tasks or m_unexec_starved or m_unexec_explore or m_unexec_l3 or m_plan_warns),
            "tasks_available": sum(int(cs.get("tasks_available") or 0) for cs in cdp_audit_summaries),
            "tasks_planned": sum(int(cs.get("tasks_planned") or 0) for cs in cdp_audit_summaries),
            "unexecuted_tasks_count": len(m_unexec_tasks),
            "unexecuted_tasks": m_unexec_tasks,
            "unexecuted_starved_followups": m_unexec_starved,
            "unexecuted_explore_urls": m_unexec_explore,
            "unexecuted_l3_tasks": m_unexec_l3,
            "date_resolution_failed_count": sum(int(cs.get("date_resolution_failed_count") or 0) for cs in cdp_audit_summaries),
            "blocked_sources": sorted(m_blocked_srcs),
            "blocked_login_hosts": sorted(m_blocked_lgn),
            **({"plan_parse_warning": "; ".join(m_plan_warns)} if m_plan_warns else {}),
        }

    merged_payload: dict[str, Any] = {
        "run_utc": run_utc,
        "search_mode": search_mode,
        "upstream_drift_alerts": upstream_drift_alerts,
        "price_insights": price_insights,
        "notes": " ".join(p for p in notes_parts if p),
        "itineraries": itineraries,
        "coverage": dedup_cov,
        "raw_search_records": raw_records,
    }
    if isinstance(query_meta, dict) and query_meta:
        merged_payload["query"] = query_meta
    if isinstance(browser_verification_plan, dict) and browser_verification_plan:
        merged_payload["browser_verification_plan"] = browser_verification_plan
    if isinstance(browser_only_plan, dict) and browser_only_plan:
        merged_payload["browser_only_plan"] = browser_only_plan
    if isinstance(flex_date_savings, dict) and flex_date_savings:
        merged_payload["flex_date_savings"] = flex_date_savings
    if isinstance(cutoff_audit, dict) and cutoff_audit:
        merged_payload["cutoff_audit"] = cutoff_audit
    if nearby_gateway_summary:
        merged_payload["nearby_gateway_summary"] = nearby_gateway_summary
    if mode_comparison:
        merged_payload["mode_comparison"] = mode_comparison
    if calendar_points:
        merged_payload["calendar_points"] = calendar_points
    if merged_cdp_audit_summary is not None:
        merged_payload["cdp_audit_summary"] = merged_cdp_audit_summary
    if unverified_browser_leads:
        merged_payload["unverified_browser_leads"] = unverified_browser_leads
    if outbound_leads:
        merged_payload["outbound_leads"] = outbound_leads
    if out_of_region_radar_leads:
        merged_payload["out_of_region_radar_leads"] = out_of_region_radar_leads
    if captcha_blocked_sources_set:
        merged_payload["captcha_blocked_sources"] = sorted(captcha_blocked_sources_set)
    if wave_audit_summary.get("gate_status") != "NOT_APPLICABLE":
        merged_payload["wave_audit_summary"] = wave_audit_summary

    out_path = Path(args.output).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(merged_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    has_wave_gaps = bool(wave_audit_summary.get("blocking_gaps"))
    has_cdp_partial = bool(merged_cdp_audit_summary and merged_cdp_audit_summary.get("status") != "COMPLETED")
    if missing_evidence and has_wave_gaps:
        merge_status = "WARN_MISSING_EVIDENCE_AND_WAVE_GAPS"
    elif missing_evidence:
        merge_status = "WARN_MISSING_EVIDENCE"
    elif has_wave_gaps:
        merge_status = "WARN_WAVE_AUDIT_GAPS"
    elif strict_wave_gate and fatal_schema_errors:
        merge_status = "WARN_FATAL_SCHEMA_ERRORS"
    elif has_cdp_partial:
        merge_status = "PARTIAL_WITH_DISCLOSED_GAPS"
    else:
        merge_status = "OK"
    summary = {
        "status": merge_status,
        "output": str(out_path),
        "itineraries_count": len(itineraries),
        "coverage_count": len(dedup_cov),
        "raw_search_records_count": len(raw_records),
        "aliases_normalized": norm_counters["aliases_normalized"],
        "baggage_aliases_backfilled": norm_counters["baggage_aliases_backfilled"],
        "flat_legs_normalized": norm_counters["flat_legs_normalized"],
        "tier_aliases_normalized": norm_counters["tier_aliases_normalized"],
        "evidence_aliases_normalized": norm_counters["evidence_aliases_normalized"],
        "itinerary_ids_disambiguated": itinerary_ids_disambiguated,
        "aligned_count": aligned_count,
        "alignment_warnings": alignment_warnings,
        "schema_warnings": schema_warnings,
        "fatal_schema_errors": fatal_schema_errors,
        "depart_after_pruned_count": depart_after_pruned_count,
        "arrive_before_pruned_count": arrive_before_pruned_count,
        "missing_evidence_count": len(missing_evidence),
        "missing_evidence": missing_evidence,
        "wave_audit_summary": wave_audit_summary,
        **({"cdp_audit_summary": merged_cdp_audit_summary} if merged_cdp_audit_summary is not None else {}),
        "unverified_browser_leads_count": len(unverified_browser_leads),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if strict_wave_gate and (has_wave_gaps or bool(missing_evidence) or bool(fatal_schema_errors)):
        return 2
    return 0


def cmd_plan_trip_shortlist(args: argparse.Namespace) -> int:
    """Deterministically generate a post-GF targeted Trip.com shortlist (<=20 hubs / <=70 views) from base + GF waves."""
    from search_engine import TRIP_COM_MAX_HUBS, TRIP_COM_MAX_TOTAL_VIEWS, build_post_gf_trip_shortlist

    base_path = Path(args.base).resolve()
    base_data = json.loads(base_path.read_text(encoding="utf-8"))
    _sl_norm = _create_wave_itinerary_normalizer(base_data)
    _sl_pre = _sl_norm["pre_normalize_it"]
    _sl_exp = _sl_norm["expand_multi_seller_single"]
    _sl_parse_fnos = _sl_norm["parse_shorthand_flight_numbers"]
    _sl_is_rt = _sl_norm["is_shorthand_roundtrip"]
    _sl_min_stops = _sl_norm["shorthand_connecting_min_stops"]
    _sl_compose_iso = _sl_norm["compose_shorthand_local_iso"]
    _sl_synth_nonstop = _sl_norm["synthesize_nonstop_shorthand"]
    _sl_wall_sec = _sl_norm["parse_wall_seconds"]
    _sl_pick_unique = _sl_norm["pick_unique_physical_flight"]
    _sl_norm_fno = _sl_norm["norm_fno_m"]

    # Build base schedule index with shared physical-flight clustering + authority disambiguation (100% identical to merge-quotes!)
    from time_gate import normalize_airport_alias as _sl_norm_ap

    _SL_VALID_TIERS = {
        "BOOKING_CHECKED", "CHECKOUT_SCREENSHOT", "VERIFIED", "REFRESHED",
        "DISCOVERED", "API_LIVE", "LIVE_VERIFIED",
    }

    def _sl_ticket_auth_rank(tk: dict[str, Any]) -> int:
        vt = str(tk.get("verification_tier") or "").strip().upper() or "DISCOVERED"
        if vt not in _SL_VALID_TIERS:
            return 0
        st = str(tk.get("seller_type") or "").strip().upper()
        slr = str(tk.get("seller") or "").strip().lower()
        ev_raw = str(tk.get("evidence_path") or "").strip()
        if vt in ("BOOKING_CHECKED", "CHECKOUT_SCREENSHOT") and ev_raw:
            ev_p = Path(ev_raw)
            if ev_p.is_file() and ev_p.stat().st_size > 0:
                return 3
        if st in ("DIRECT_AIRLINE", "AIRLINE", "AIRLINE_DIRECT") or any(tok in slr for tok in ("trip.com", "kiwi", "ryanair", "wizz")):
            return 2
        return 1

    def _sl_base_auth_rank(b_item: dict[str, Any]) -> int:
        if b_item.get("approximate_intermediate_times") is True or b_item.get("synthetic_schedule") is True:
            return 0
        tks_b = [t for t in (b_item.get("tickets") or []) if isinstance(t, dict)]
        if not tks_b:
            return 1
        return min((_sl_ticket_auth_rank(t) for t in tks_b), default=0)

    sl_base_by_fnos_date: dict[tuple[tuple[str, ...], str], dict[str, tuple[int, list[dict[str, Any]]]]] = {}
    for b_src_it in list(base_data.get("itineraries") or []) + list(base_data.get("outbound_oneways") or []) + list(base_data.get("inbound_oneways") or []) + list(base_data.get("return_oneways") or []):
        if not isinstance(b_src_it, dict):
            continue
        b_auth = _sl_base_auth_rank(b_src_it)
        if b_auth < 1:
            continue
        b_lgs = b_src_it.get("legs") or ([{"segments": b_src_it["segments"]}] if isinstance(b_src_it.get("segments"), list) else [])
        for b_lg in b_lgs:
            b_sgs = (b_lg.get("segments") or []) if isinstance(b_lg, dict) else []
            if not b_sgs:
                continue
            b_fnos = tuple(_sl_norm_fno(s.get("operating_flight_no") or s.get("flight_no")) for s in b_sgs)
            if not all(b_fnos):
                continue
            b_dep_loc_0 = _sl_compose_iso(b_sgs[0].get("dep_local"), "", iata=_sl_norm_ap(b_sgs[0].get("dep_iata")) or "") or str(b_sgs[0].get("dep_local") or "")
            b_dt = b_dep_loc_0[:10]
            sig_k = "|".join(
                f"{_sl_norm_fno(s.get('operating_flight_no') or s.get('flight_no'))}:{_sl_norm_ap(s.get('dep_iata')) or ''}@{(_sl_compose_iso(s.get('dep_local'), '', iata=_sl_norm_ap(s.get('dep_iata')) or '') or str(s.get('dep_local') or ''))[:19]}->{_sl_norm_ap(s.get('arr_iata')) or ''}@{(_sl_compose_iso(s.get('arr_local'), '', iata=_sl_norm_ap(s.get('arr_iata')) or '') or str(s.get('arr_local') or ''))[:19]}"
                for s in b_sgs
            )
            for map_k in ([(b_fnos, b_dt), (b_fnos, "")] if len(b_dt) == 10 else [(b_fnos, "")]):
                bucket = sl_base_by_fnos_date.setdefault(map_k, {})
                prev = bucket.get(sig_k)
                if prev is None or b_auth > prev[0]:
                    bucket[sig_k] = (b_auth, b_sgs)

    def _sl_align_or_synth_shorthand(it_c: dict[str, Any]) -> None:
        if it_c.get("legs") or _sl_is_rt(it_c):
            return
        fnos_c = tuple(_sl_norm_fno(f) for f in _sl_parse_fnos(it_c) if _sl_norm_fno(f))
        dep_d_c = ""
        for v_d in (it_c.get("dep_date"), it_c.get("departure_date"), it_c.get("dep_local"), it_c.get("departure"), it_c.get("departure_time"), it_c.get("dep_time")):
            s_d = str(v_d or "").strip()[:10]
            if re.match(r"^\d{4}-\d{2}-\d{2}$", s_d):
                dep_d_c = s_d
                break
        arr_d_c = ""
        for v_a in (it_c.get("arrival_date"), it_c.get("arr_date"), it_c.get("arr_local"), it_c.get("arrival"), it_c.get("arrival_time"), it_c.get("arr_time")):
            s_a = str(v_a or "").strip()[:10]
            if re.match(r"^\d{4}-\d{2}-\d{2}$", s_a):
                arr_d_c = s_a
                break
        dep_i_c = _sl_norm_ap(it_c.get("dep_iata") or it_c.get("origin") or it_c.get("from")) or ""
        arr_i_c = _sl_norm_ap(it_c.get("arr_iata") or it_c.get("destination") or it_c.get("dest") or it_c.get("to")) or ""
        raw_st_c = it_c.get("stops")
        exp_st_c: int | None = None
        if raw_st_c not in (None, "") and not isinstance(raw_st_c, bool):
            try:
                exp_st_c = int(str(raw_st_c).strip())
            except Exception:
                exp_st_c = None
        min_st_c = _sl_min_stops(it_c)
        if exp_st_c is not None and exp_st_c < min_st_c:
            return
        sh_dep_iso_c = _sl_compose_iso(
            it_c.get("dep_local") or it_c.get("departure") or it_c.get("dep_time") or it_c.get("departure_time"),
            dep_d_c,
            iata=dep_i_c,
        )
        if len(sh_dep_iso_c) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", sh_dep_iso_c[:10]):
            dep_d_c = sh_dep_iso_c[:10]
        sh_arr_iso_c = _sl_compose_iso(
            it_c.get("arr_local") or it_c.get("arrival") or it_c.get("arr_time") or it_c.get("arrival_time"),
            arr_d_c or dep_d_c,
            iata=arr_i_c,
        )
        if len(sh_arr_iso_c) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", sh_arr_iso_c[:10]):
            arr_d_c = sh_arr_iso_c[:10]
        dep_sec_c = _sl_wall_sec(sh_dep_iso_c)
        arr_sec_c = _sl_wall_sec(sh_arr_iso_c)
        if fnos_c:
            raw_map = sl_base_by_fnos_date.get((fnos_c, dep_d_c)) or ({} if dep_d_c else sl_base_by_fnos_date.get((fnos_c, "")) or {})
            raw_cands_sl = list(raw_map.values())
            if min_st_c > 0:
                raw_cands_sl = [(rk, sg_c) for (rk, sg_c) in raw_cands_sl if (len(sg_c) - 1) >= min_st_c]
            matched_segs_sl, cand_auth_sl, n_cands_sl = _sl_pick_unique(
                raw_cands_sl,
                min_rank=1,
                expected_dep=dep_i_c,
                expected_arr=arr_i_c,
                expected_stops=exp_st_c,
                target_dep_sec=dep_sec_c,
                target_arr_sec=arr_sec_c,
                max_endpoint_drift_sec=300,
            )
            if matched_segs_sl is not None and n_cands_sl == 1:
                got_dep_loc_sl = _sl_compose_iso(
                    matched_segs_sl[0].get("dep_local"),
                    "",
                    iata=_sl_norm_ap(matched_segs_sl[0].get("dep_iata")) or dep_i_c,
                ) or str(matched_segs_sl[0].get("dep_local") or "")
                got_arr_loc_sl = _sl_compose_iso(
                    matched_segs_sl[-1].get("arr_local"),
                    "",
                    iata=_sl_norm_ap(matched_segs_sl[-1].get("arr_iata")) or arr_i_c,
                ) or str(matched_segs_sl[-1].get("arr_local") or "")
                got_dep_d = got_dep_loc_sl[:10]
                got_arr_d = got_arr_loc_sl[:10]
                if (len(dep_d_c) == 10 and got_dep_d and got_dep_d != dep_d_c) or (len(arr_d_c) == 10 and got_arr_d and got_arr_d != arr_d_c):
                    return
                al_segs_sl = json.loads(json.dumps(matched_segs_sl, ensure_ascii=False))
                sh_tks_sl = [t for t in (it_c.get("tickets") or []) if isinstance(t, dict)]
                sh_own_r_sl = max((_sl_ticket_auth_rank(t) for t in sh_tks_sl), default=0)
                if sh_own_r_sl >= 3 or (cand_auth_sl > 0 and sh_own_r_sl >= cand_auth_sl):
                    if sh_dep_iso_c and got_dep_loc_sl[:19] != sh_dep_iso_c[:19]:
                        al_segs_sl[0]["dep_local"] = sh_dep_iso_c
                    if sh_arr_iso_c and got_arr_loc_sl[:19] != sh_arr_iso_c[:19]:
                        al_segs_sl[-1]["arr_local"] = sh_arr_iso_c
                it_c["legs"] = [{"leg_id": "out", "segments": al_segs_sl}]
                return
            if raw_map:
                # Base had candidates for this exact flight/date, but arrival/time/stops did not uniquely match;
                # leave legs empty so build_post_gf_trip_shortlist uses the GF card's own verified timestamps!
                return
        _sl_synth_nonstop(it_c)

    extras: list[dict[str, Any]] = []
    for ex_raw in _expand_extra_paths(getattr(args, "extra", None)):
        ex_p = Path(ex_raw).resolve()
        ex_obj = json.loads(ex_p.read_text(encoding="utf-8"))
        if isinstance(ex_obj, dict):
            ex_norm = dict(ex_obj)
            if isinstance(ex_obj.get("itineraries"), list):
                norm_ex_its: list[dict[str, Any]] = []
                for raw_it in ex_obj["itineraries"]:
                    if isinstance(raw_it, dict):
                        for ex_one in _sl_exp(_sl_pre(raw_it)):
                            _sl_align_or_synth_shorthand(ex_one)
                            norm_ex_its.append(ex_one)
                ex_norm["itineraries"] = norm_ex_its
            extras.append(ex_norm)
    raw_inc = str(getattr(args, "include_hubs", "") or "").strip()
    inc_hubs = [h.strip().upper() for h in raw_inc.split(",") if h.strip()] if raw_inc else None
    raw_mh = getattr(args, "max_hubs", None)
    raw_mv = getattr(args, "max_views", None)
    raw_ws = getattr(args, "wave_size", None)
    plan = build_post_gf_trip_shortlist(
        base_data,
        extras,
        max_hubs=int(raw_mh) if raw_mh is not None else TRIP_COM_MAX_HUBS,
        max_views=int(raw_mv) if raw_mv is not None else TRIP_COM_MAX_TOTAL_VIEWS,
        explicit_include_hubs=inc_hubs,
        wave_size=int(raw_ws) if raw_ws is not None else 4,
    )
    out_raw = getattr(args, "output", None)
    if out_raw:
        out_p = Path(out_raw).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        plan["output"] = str(out_p)
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def cmd_rerank(args: argparse.Namespace) -> int:
    """Fast local re-ranking & export from an existing captured payload JSON without re-fetching flights."""
    return cmd_query(args)


def cmd_sidecar_template(args: argparse.Namespace) -> int:
    cfg = _load_config(args.task_key)
    tdir = _task_dir(args.task_key)
    sidecar_id = str(cfg.get("sidecar_id") or f"flight-monitor-{args.task_key}")
    route_label = str(cfg.get("route_label") or args.task_key)
    cron = str((cfg.get("schedule") or {}).get("cron") or "CRON_TZ=Asia/Shanghai 0 0,8,16 * * *")

    prompt = (
        f"按 {PROJECT_ROOT.as_posix()}/.agents/skills/flight-monitor/SKILL.md 执行任务 {args.task_key} 本轮机票监控"
        f"（优先使用工作区根目录 .\\fcli.ps1 或 ./fcli.sh 快速启动器）。"
        f"先运行 gate 门控：若 SKIP_FAR_SLOT / COOLDOWN_SKIP / PAUSED / STOPPED 则直接按规结束；若 RUN 则按序执行："
        f"Stage 2.0 外接真 Chrome（chrome_devtools MCP）前置探活与 DOM 选择器锁盘门禁（强制固定走外接真 Chrome，不保留自动回退内置 webview_browser：先 1 路同主模型子代理调 list_pages 等待用户开启 chrome://inspect/#remote-debugging 并点击“允许/Allow”，未就绪则硬暂停等待用户开启；连通后仅做 1 次约 30s 的 GF + Trip.com DOM 选择器实测探针并锁定 dom_recipe.json 供全波单脚本批跑复用，绝不跳过 Google Flights 或 Trip.com）-> "
        f"fx -> plan-coverage -> "
        f"L0/L1 零 API Key 广域海选（search --providers fast 即 Kiwi 原生参数 / Ryanair / Wizz Air，支持往返联程混合、开口程与 Smart DIY3，不撞 Google urllib 边缘限流，自动输出 browser_verification_plan，标 DISCOVERED）+ "
        f"外接真 Chrome 慢速稳查 Google Flights（精准 tfs= 直链 + 1页=1 navigate_page + 1 聚合 evaluate_script + 全量 300 卡计数零打折 + 仅对四类必展开候选点开航班号；Explore 探索地图仅作可选扩池雷达绝不圈定范围）+ Trip.com（亚洲/中国出发压价与免费托运主力）+ 航司官网，对入围 TOP5 完成 ≥2 独立源双源交叉认证与 L3 终核"
        f"（以极致低价 TICKET_TOTAL 为最高优先级；签证按 user_visas 护照国籍/已有签证 + 全球 40+ 护照 / 199 国签证库自动全量打标，默认 ANNOTATE_ONLY，仅显式 HARD_FILTER 时剔除；"
        f"仅使用外接真 Chrome（chrome_devtools MCP）且子代理模型严格与主模型一致（Model: inherit，严禁降级为 flash），禁用无头 agent-browser 跑三家聚合站，并发上限 <=2，严禁触碰用户原有标签页；"
        f"强制短波次重置子代理对话上下文（多日窗每波 GF <=2 批、单日 <=3 批 / 后置精准 Trip.com 3-4 城每波且总控 <=20 城与 <=70 次视图 / L3 <=2 条，单城多日窗原子不拆、保留次优候选、wave_audit 置顶为 JSON 首键、单波精简返回体 <22KB 防 32KB 截断并由主代理立即补全长链落盘 wave_01_gf.json / wave_01_trip.json / wave_01_l3.json，严禁换波重试 CAPTCHA），"
        f"GF 全量完成后运行 plan-trip-shortlist --base <search.json> --extra wave_*_gf.json 生成后置精准 Trip.com 计划；"
        f"全部波次经 merge-quotes --base <search.json> --extra wave_*.json --evidence-dir evidence/<run_id> --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json> 校验零阻断缺口后再入库；"
        f"Trip.com L1/L2 广度扫价与 L3 结算终核解耦（单会话连查 >24 组后勿直接点结算，L3 优先走航司官网与 Kiwi 原生短链，需 Trip.com L3 时用全新 isolatedContext/冷却会话）；"
        f"航司官网 L3 同样只认成人标准无限制经济舱（剔除 55+ 老年团/学生/青年受限价），优先交替穿插不同航司且同航司连查间隔 >=8–10s 防 Akamai WAF，遇国内站强制登录改切国际站（en-ww/global.*）并如实记录外币 POS 换算；"
        f"非验证码瞬时超时保留最多 1 次退避重试（15–30s），仍失败记 TIMEOUT_RETRY_EXHAUSTED 如实披露；Google Flights 外链 404 时直访航司官网核价；遇 CAPTCHA 立即熔断严禁绕过；"
        f"进入 L3 核价前先关闭中间搜索标签页，顺序 L3 核价每路子代理复用单一标签页以控内存，调用 chrome_devtools:take_screenshot 时省略工作区外 filePath 取默认临时路径并由主代理拷贝至 evidence/<run_id>/ 后执行 compress-evidence evidence/<run_id> --in-place 压缩留证；"
        f"全部查票与截图落盘完成后关闭本次自身新开标签页并按精确 ID 清理对应子代理，严禁 kill_all）-> "
        f"单进程合并执行 ingest {args.task_key} --run-id <run_id> --input <json> --export-excel --export-html --export-ics --render-brief [--lang zh|en] [--display-currency CNY]"
        f"（一次生成主榜 TOP10 + 零待核过境签最优 TOP5 + 含托运行李最优 TOP5 + 双源认证标牌、SQLite 购票时机建议 buy-advice、多币种已核验 Excel、离线交互 HTML 看板、.ics 航班日历及简报）。"
        f"绝不自动订票、不填付款信息、不付款。"
    )
    tpl = {
        "builtin": "schedule",
        "args": [cron, "agentapi", "new-conversation", "--", prompt],
        "restart_policy": "always",
        "display_name": f"机票监控 · {route_label}",
        "description": f"按排程 {cron} 触发（90天外门控仅08:00实查），监控航线 {args.task_key}。",
        "agent_permissions": {
            "workspace_uris": [PROJECT_ROOT.resolve().as_uri()],
            "access_grants": [
                "command(./fcli.ps1)",
                "command(./fcli.sh)",
                "command(.venv/Scripts/python.exe)",
                "command(.venv/bin/python)",
                "command(uv run python)",
                "command(curl.exe)",
                "command(ffmpeg)",
                f"read_file({PROJECT_ROOT.as_posix()})",
                f"write_file({tdir.as_posix()})",
            ],
        },
        "_note_for_agent": "新建自动化默认 DISABLED，严禁自行修改 config.json 启用，必须展示 <automation-card> 由用户亲自 Enable。",
        "_target_path": f"~/.gemini/config/sidecars/{sidecar_id}/sidecar.json",
    }
    print(json.dumps(tpl, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="flight_cli.py", description="Flight Monitor Deterministic CLI v1.0")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Environment and asset check").set_defaults(func=cmd_doctor)

    p_st = sub.add_parser("status", help="Inspect one monitor or list all monitors under monitors/")
    p_st.add_argument("task_key", nargs="?", default=None)
    p_st.set_defaults(func=cmd_status)

    p_s = sub.add_parser("search", help="Zero-API-key concurrent direct search (single pair or multi-airport/region + auto open-jaw)")
    p_s.add_argument("--from", dest="origin", required=True, help="Origin IATA(s) or preset (e.g. PVG, PVG,SHA, SHANGHAI)")
    p_s.add_argument("--to", dest="destination", required=True, help="Destination IATA(s) or preset (e.g. MAD, MAD,BCN,PRG, EUROPE, SCHENGEN)")
    p_s.add_argument("--depart", required=True, help="Departure date YYYY-MM-DD (or window start when --depart-end is set)")
    p_s.add_argument("--depart-end", dest="depart_end", default=None, help="Optional exact departure window end YYYY-MM-DD (auto-prunes spillover days)")
    p_s.add_argument("--return", dest="return_date", default=None, help="Optional return date YYYY-MM-DD (or window start when --return-end is set)")
    p_s.add_argument("--return-end", dest="return_end", default=None, help="Optional exact return window end YYYY-MM-DD (auto-prunes spillover days)")
    p_s.add_argument("--per-day", dest="per_day", action="store_true", default=True, help="Query every date in a multi-day window individually so each day gets its own 15-flight quota (default: ON)")
    p_s.add_argument("--no-per-day", dest="per_day", action="store_false", help="Merge multi-day window into fewer center+/-flex queries instead of querying each day individually")
    p_s.add_argument("--open-jaw", action="store_true", help="Sweep outbound + inbound one-ways concurrently and auto-compose open-jaw pairs")
    p_s.add_argument("--include-roundtrip", action="store_true", help="Also blend combined ROUND_TRIP through-tickets into open-jaw sweeps (default on when --open-jaw + --return)")
    p_s.add_argument("--no-include-roundtrip", action="store_true", help="Disable automatic round-trip blending during --open-jaw sweeps")
    p_s.add_argument("--max-roundtrip-hubs", default="16", help="Dynamic Top-K destination hubs for blended ROUND_TRIP checks (integer or 'all'; default: 16)")
    p_s.add_argument("--no-merge-city-inbound", action="store_true", help="Disable automatic metro city merge on inbound wide sweeps (>=15 hubs)")
    p_s.add_argument("--no-region-radar", action="store_true", help="Disable 3-call Kiwi Region Wide-Radar Seed on regional sweeps")
    p_s.add_argument("--smart-diy3", action="store_true", help="Stitch 3-ticket Smart DIY3 (intercontinental gateway + Ryanair/Wizz Air LCC hop) deals")
    p_s.add_argument("--expand-origin-gateways", action="store_true", help="Opt-in (default OFF): also search nearby intercontinental/1h-HSR origin hubs (e.g. HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG for PVG/SHA)")
    p_s.add_argument("--expand-dest-gateways", action="store_true", help="Opt-in (default OFF): also search nearby intercontinental/1h-HSR destination hubs + feeders (symmetric for reverse regional sweeps like EUROPE->SHANGHAI)")
    p_s.add_argument("--expand-gateways", action="store_true", help="Opt-in bidirectional alias: automatically expands nearby intercontinental hubs on whichever side is the single-city metro end")
    p_s.add_argument("--search-mode", choices=["hybrid", "browser_only", "dual_compare"], default="hybrid", help="hybrid (Rule B default), browser_only (Rule A zero-API Explore+8-10 hub plan), or dual_compare (Rule A+B)")
    p_s.add_argument("--checked-bags", type=int, default=0, choices=[0, 1, 2], help="Checked hold bags per adult for Kiwi native filter (default: 0 for backpacker bare fares)")
    p_s.add_argument("--depart-after", default=None, help="Optional hard earliest outbound departure cutoff YYYY-MM-DDTHH:MM:SS (prunes earlier departures)")
    p_s.add_argument("--depart-tz", default="Asia/Shanghai", help="IANA timezone for --depart-after (default: Asia/Shanghai)")
    p_s.add_argument("--arrive-before", default=None, help="Optional hard return arrival cutoff YYYY-MM-DDTHH:MM:SS (prunes late return legs)")
    p_s.add_argument("--arrive-tz", default="Asia/Shanghai", help="IANA timezone for --arrive-before (default: Asia/Shanghai)")
    p_s.add_argument("--providers", default="fast", help="Comma-separated providers: fast (kiwi,ryanair,wizzair — default; Google Flights routed to browser subagent), google, kiwi, ryanair, wizzair, or all")
    p_s.add_argument("--cabin", default="ECONOMY", choices=["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"])
    p_s.add_argument("--adults", type=int, default=1)
    p_s.add_argument("--currency", default="CNY")
    p_s.add_argument("--gf-currency", dest="gf_currency", default="auto", help="Google Flights URL currency override: 'auto'/'none' omits &curr= by default to avoid Oops on non-CN IPs, or explicit ISO code e.g. CNY/USD")
    p_s.add_argument("--max-stops", type=int, default=None)
    p_s.add_argument("--airlines", default="", help="Optional comma-separated airline IATA filter (e.g. MU,CA)")
    p_s.add_argument("--flex-days", type=int, default=0, help="Flexible +/- days for Kiwi/Ryanair (0-3)")
    p_s.add_argument("--max-concurrency", type=int, default=6, help="Max concurrent workers for multi-airport sweep (default: 6; provider ceilings enforced)")
    p_s.add_argument("--max-openjaw-pairs", type=int, default=80, help="Max composed open-jaw pairs (default: 80)")
    p_s.add_argument("--check-flex", action="store_true", help="Also scan +/-3d price calendar for flex-date savings tips")
    p_s.add_argument("--timeout", type=float, default=20.0)
    p_s.add_argument("--limit", type=int, default=20)
    p_s.add_argument("--output", default=None, help="Optional path to save search JSON for query/ingest")
    p_s.set_defaults(func=cmd_search)

    p_cal = sub.add_parser("calendar", help="Zero-API-key flexible multi-day price calendar sweep")
    p_cal.add_argument("--from", dest="origin", required=True)
    p_cal.add_argument("--to", dest="destination", required=True)
    p_cal.add_argument("--start", dest="start_date", required=True, help="Start date YYYY-MM-DD")
    p_cal.add_argument("--end", dest="end_date", required=True, help="End date YYYY-MM-DD")
    p_cal.add_argument("--trip-days", type=int, default=None, help="Optional round-trip stay length in days")
    p_cal.add_argument("--providers", default="all", help="google,ryanair,wizzair or all")
    p_cal.add_argument("--cabin", default="ECONOMY", choices=["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"])
    p_cal.add_argument("--adults", type=int, default=1)
    p_cal.add_argument("--currency", default="CNY")
    p_cal.add_argument("--max-stops", type=int, default=None)
    p_cal.add_argument("--airlines", default="")
    p_cal.add_argument("--timeout", type=float, default=18.0)
    p_cal.add_argument("--output", default=None)
    p_cal.set_defaults(func=cmd_calendar)

    p_ba = sub.add_parser("buy-advice", help="SQLite historical price analysis & deterministic buy-timing recommendation")
    p_ba.add_argument("task_key")
    p_ba.add_argument("--run-id", default=None)
    p_ba.add_argument("--lang", choices=["zh", "en"], default=None)
    p_ba.set_defaults(func=cmd_buy_advice)

    p_nf = sub.add_parser("notify", help="Send sanitized price-drop alert to an opt-in webhook (generic/telegram/feishu/discord/bark)")
    p_nf.add_argument("task_key")
    p_nf.add_argument("--webhook-url", default="")
    p_nf.add_argument("--provider", choices=["generic", "telegram", "feishu", "discord", "bark"], default="generic")
    p_nf.add_argument("--chat-id", default="", help="Telegram chat_id when --provider telegram")
    p_nf.add_argument("--lang", choices=["zh", "en"], default=None)
    p_nf.add_argument("--dry-run", action="store_true", help="Print sanitized webhook payload without sending")
    p_nf.set_defaults(func=cmd_notify)

    p_q = sub.add_parser("query", help="Stateless one-shot QUERY run (in-memory SQLite, zero monitors/ residue)")
    p_q.add_argument("--config", required=True)
    p_q.add_argument("--input", required=True)
    p_q.add_argument("--offline-fx", default=None)
    p_q.add_argument("--currencies", default="")
    p_q.add_argument("--now", default=None)
    p_q.add_argument("--allow-missing-evidence", action="store_true")
    p_q.add_argument("--export-excel-dir", default=None, help="Optional directory to export one-shot .xlsx")
    p_q.add_argument("--export-html-dir", default=None, help="Optional directory to export single-file interactive .html dashboard")
    p_q.add_argument("--export-ics-dir", default=None, help="Optional directory to export RFC 5545 .ics calendar for TOP1 itinerary")
    p_q.add_argument("--lang", choices=["zh", "en"], default=None, help="Output language for brief, Excel & HTML (zh or en)")
    p_q.add_argument("--display-currency", default=None, help="Display currency for brief, Excel & HTML (CNY/USD/EUR/GBP/JPY/HKD/SGD/AUD/CAD)")
    p_q.add_argument("--search-mode", choices=["hybrid", "browser_only", "dual_compare"], default=None, help="Override search mode label/hash (hybrid, browser_only, dual_compare)")
    p_q.add_argument("--exclude-countries", default="", help="Comma-separated ISO country codes to exclude (auto-enables EXCLUDE_ONLY policy unless --visa-policy is set)")
    p_q.add_argument("--exclude-airports", default="", help="Comma-separated IATA airport codes to exclude (e.g. ALG; auto-enables EXCLUDE_ONLY policy)")
    p_q.add_argument("--visa-policy", choices=["ANNOTATE_ONLY", "EXCLUDE_ONLY", "HARD_FILTER"], default=None, help="Override visa filtering policy")
    p_q.set_defaults(func=cmd_query)

    p_rr = sub.add_parser("rerank", help="Fast local re-ranking & export from a captured payload JSON (supports --exclude-countries / --exclude-airports)")
    p_rr.add_argument("--config", required=True)
    p_rr.add_argument("--input", required=True)
    p_rr.add_argument("--offline-fx", default=None)
    p_rr.add_argument("--currencies", default="")
    p_rr.add_argument("--now", default=None)
    p_rr.add_argument("--allow-missing-evidence", action="store_true")
    p_rr.add_argument("--export-excel-dir", default=None)
    p_rr.add_argument("--export-html-dir", default=None)
    p_rr.add_argument("--export-ics-dir", default=None)
    p_rr.add_argument("--lang", choices=["zh", "en"], default=None)
    p_rr.add_argument("--display-currency", default=None)
    p_rr.add_argument("--search-mode", choices=["hybrid", "browser_only", "dual_compare"], default=None)
    p_rr.add_argument("--exclude-countries", default="", help="Comma-separated country codes to exclude (e.g. DZ)")
    p_rr.add_argument("--exclude-airports", default="", help="Comma-separated airport IATA codes to exclude (e.g. ALG)")
    p_rr.add_argument("--visa-policy", choices=["ANNOTATE_ONLY", "EXCLUDE_ONLY", "HARD_FILTER"], default=None)
    p_rr.set_defaults(func=cmd_rerank)

    p_mq = sub.add_parser("merge-quotes", help="Deterministically merge base keyless search JSON + browser/L3 quote JSONs with alias normalization & evidence validation")
    p_mq.add_argument("--base", required=True, help="Base search JSON path")
    p_mq.add_argument("--extra", nargs="+", action="extend", default=[], help="Additional browser/L3 quote JSON path(s) or wildcard glob (repeatable)")
    p_mq.add_argument("--evidence-dir", default=None, help="Optional evidence directory for resolving relative evidence_path filenames")
    p_mq.add_argument("--align-schedule-from-base", action="store_true", help="Align shorthand extra browser quotes (missing timestamps) to exact unique flight templates in --base (never guesses on ambiguity)")
    p_mq.add_argument("--keep-base-timestamp", action="store_true", help="Keep --base run_utc instead of refreshing to completion UTC when --extra files are merged")
    p_mq.add_argument("--require-wave-audit", action="store_true", help="Require a valid wave_audit block in every --extra browser wave file and flag missing audits as blocking gaps")
    p_mq.add_argument("--strict-wave-gate", action="store_true", help="Exit with code 2 when wave_audit blocking gaps or missing L3 evidence are detected (output JSON & diagnostics are still written)")
    p_mq.add_argument("--output", required=True, help="Merged payload JSON output path")
    p_mq.set_defaults(func=cmd_merge_quotes)

    p_pts = sub.add_parser("plan-trip-shortlist", help="Deterministically build a post-GF targeted Trip.com shortlist (<=20 hubs / <=70 views) from base search + GF wave JSONs")
    p_pts.add_argument("--base", required=True, help="Base keyless search JSON path")
    p_pts.add_argument("--extra", nargs="+", action="extend", default=[], help="Google Flights / browser wave JSON path(s) or wildcard glob (repeatable)")
    p_pts.add_argument("--max-hubs", type=int, default=20, help="Maximum Trip.com hubs (default: 20)")
    p_pts.add_argument("--max-views", type=int, default=70, help="Maximum total Trip.com hub-date views (default: 70)")
    p_pts.add_argument("--wave-size", type=int, default=4, help="Hubs per Trip.com micro-wave (default: 4)")
    p_pts.add_argument("--include-hubs", default="", help="Optional comma-separated IATA hubs to force-include even if secondary LCC")
    p_pts.add_argument("--output", default=None, help="Optional JSON output path")
    p_pts.set_defaults(func=cmd_plan_trip_shortlist)

    p_oj = sub.add_parser("compose-openjaw", help="Compose open-jaw DIY2/DIY3 itineraries from outbound & inbound one-ways")
    p_oj.add_argument("--input", required=True)
    p_oj.add_argument("--output", default=None)
    p_oj.add_argument("--max-pairs", type=int, default=80)
    p_oj.set_defaults(func=cmd_compose_openjaw)

    p_d3 = sub.add_parser("compose-diy3", help="Stitch 3-ticket Smart DIY3 itineraries (intercontinental gateway + regional LCC short-haul hop)")
    p_d3.add_argument("--input", required=True)
    p_d3.add_argument("--output", default=None)
    p_d3.add_argument("--max-pairs", type=int, default=40)
    p_d3.add_argument("--max-total-cny", type=float, default=None)
    p_d3.set_defaults(func=cmd_compose_diy3)

    p_wu = sub.add_parser("watch-upstream", help="Read-only upstream API & open-source ecosystem drift watcher (Google Flights / Kiwi / Ryanair / Wizz Air)")
    p_wu.add_argument("--baseline", default=None, help="Path to upstream baseline JSON (default: assets/upstream_baseline.json)")
    p_wu.add_argument("--save-baseline", default=None, help="Optional path to save updated baseline snapshot JSON")
    p_wu.add_argument("--check-github", action="store_true", help="Also check public GitHub commits on reference flight-scraping projects")
    p_wu.add_argument("--timeout", type=float, default=12.0)
    p_wu.set_defaults(func=cmd_watch_upstream)

    p_usc = sub.add_parser("upstream-sidecar-template", help="Generate DISABLED Antigravity sidecar template for weekly upstream API drift notifications")
    p_usc.add_argument("--cron", default="CRON_TZ=Asia/Shanghai 0 9 * * 1")
    p_usc.set_defaults(func=cmd_upstream_sidecar_template)

    p_init = sub.add_parser("init", help="Initialize monitor directory, config, and SQLite ledger")
    p_init.add_argument("task_key")
    p_init.add_argument("--config", required=True)
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.yaml if monitor already exists")
    p_init.set_defaults(func=cmd_init)

    p_upd = sub.add_parser("update", help="Update monitor config, recompute conditions_key, and record audit history")
    p_upd.add_argument("task_key")
    p_upd.add_argument("--patch-json", default=None, help="Path to JSON patch file or inline JSON object")
    p_upd.add_argument("--set", dest="set_items", action="append", default=[], help="Dot-path override key.sub=val (repeatable)")
    p_upd.add_argument("--reason", default="CONFIG_UPDATE")
    p_upd.add_argument("--recompute-anchor", action="store_true", help="Re-derive anchor_date/anchor_tz from legs[0]")
    p_upd.set_defaults(func=cmd_update)

    p_pause = sub.add_parser("pause", help="Pause a monitor (reversible; gate returns PAUSED)")
    p_pause.add_argument("task_key")
    p_pause.add_argument("--reason", default="USER_PAUSED")
    p_pause.add_argument("--force", action="store_true", help="Force pause even from a terminal state")
    p_pause.set_defaults(func=cmd_pause)

    p_res = sub.add_parser("resume", help="Resume a paused monitor (sets task_state=ACTIVE)")
    p_res.add_argument("task_key")
    p_res.add_argument("--reason", default="USER_RESUMED")
    p_res.add_argument("--force", action="store_true", help="Force resume even from a terminal state")
    p_res.set_defaults(func=cmd_resume)

    p_stop = sub.add_parser("stop", help="Stop and archive a monitor (sets task_state=STOPPED, preserves all data)")
    p_stop.add_argument("task_key")
    p_stop.add_argument("--reason", default="USER_STOPPED")
    p_stop.set_defaults(func=cmd_stop)

    p_gate = sub.add_parser("gate", help="Evaluate countdown D, 90d cadence gate, and 45/30/25 alerts")
    p_gate.add_argument("task_key")
    p_gate.add_argument("--now", default=None)
    p_gate.add_argument("--manual", action="store_true")
    p_gate.add_argument("--slot-minutes", type=int, default=None, help="Slot granularity in minutes for sub-hourly schedules")
    p_gate.add_argument("--dry-run", action="store_true", help="Evaluate gate without mutating config.yaml on auto-stop")
    p_gate.set_defaults(func=cmd_gate)

    p_fx = sub.add_parser("fx", help="Fetch or ingest unified FX snapshot")
    p_fx.add_argument("task_key")
    p_fx.add_argument("--run-id", required=True)
    p_fx.add_argument("--currencies", default="")
    p_fx.add_argument("--live", action="store_true")
    p_fx.add_argument("--force-refresh", action="store_true", help="Re-fetch already cached currencies for this run_id")
    p_fx.add_argument("--offline-json", default=None)
    p_fx.set_defaults(func=cmd_fx)

    p_cov = sub.add_parser("plan-coverage", help="Compute SMART 24h or FULL coverage plan")
    p_cov.add_argument("task_key")
    p_cov.add_argument("--cycle-id", default=None)
    p_cov.add_argument("--now", default=None)
    p_cov.add_argument("--remaining-runs", type=int, default=1)
    p_cov.set_defaults(func=cmd_plan_coverage)

    p_ing = sub.add_parser("ingest", help="Validate, convert FX, rank, compute history stats, and persist run")
    p_ing.add_argument("task_key")
    p_ing.add_argument("--run-id", required=True)
    p_ing.add_argument("--input", required=True)
    p_ing.add_argument("--now", default=None)
    p_ing.add_argument("--allow-missing-evidence", action="store_true")
    p_ing.add_argument("--partial-retry", action="store_true", help="Merge non-overlapping prior ranked itineraries on same-run retry")
    p_ing.add_argument("--export-excel", action="store_true", help="Export and verify .xlsx in the same process after ingest")
    p_ing.add_argument("--export-html", action="store_true", help="Export single-file interactive .html dashboard in the same process")
    p_ing.add_argument("--export-ics", action="store_true", help="Export RFC 5545 .ics calendar for TOP1 itinerary in the same process")
    p_ing.add_argument("--keep-latest", type=int, default=None, help="Optional retention cap for old .xlsx/.html files")
    p_ing.add_argument("--render-brief", action="store_true", help="Render Section 10 Markdown briefing into JSON output['brief'] in the same process")
    p_ing.add_argument("--lang", choices=["zh", "en"], default=None, help="Output language for Excel, HTML & brief (zh or en)")
    p_ing.add_argument("--display-currency", default=None, help="Display currency for Excel, HTML & brief (CNY/USD/EUR/GBP/JPY/HKD/SGD)")
    p_ing.add_argument("--search-mode", choices=["hybrid", "browser_only", "dual_compare"], default=None, help="Override search mode label/hash (hybrid, browser_only, dual_compare)")
    p_ing.set_defaults(func=cmd_ingest)

    p_ex = sub.add_parser("export-excel", help="Export human-readable multi-sheet full-history .xlsx and verify")
    p_ex.add_argument("task_key")
    p_ex.add_argument("--run-id", default=None)
    p_ex.add_argument("--keep-latest", type=int, default=None, help="Optional retention cap for old .xlsx files in exports/")
    p_ex.add_argument("--lang", choices=["zh", "en"], default=None, help="Workbook language (zh or en)")
    p_ex.add_argument("--display-currency", default=None, help="Display currency (CNY/USD/EUR/GBP/JPY/HKD/SGD)")
    p_ex.set_defaults(func=cmd_export_excel)

    p_ht = sub.add_parser("export-html", help="Export single-file offline interactive HTML flight-deals dashboard")
    p_ht.add_argument("task_key")
    p_ht.add_argument("--run-id", default=None)
    p_ht.add_argument("--keep-latest", type=int, default=None, help="Optional retention cap for old .html files in exports/")
    p_ht.add_argument("--lang", choices=["zh", "en"], default=None, help="Dashboard language (zh or en)")
    p_ht.add_argument("--display-currency", default=None, help="Display currency (CNY/USD/EUR/GBP/JPY/HKD/SGD)")
    p_ht.add_argument("--plan-json", dest="plan_json", default=None, help="Optional search/payload JSON containing browser_verification_plan for embedded direct verify links")
    p_ht.set_defaults(func=cmd_export_html)

    p_ics = sub.add_parser("export-ics", help="Export RFC 5545 (.ics) flight calendar with exact UTC times and check-in reminders")
    p_ics.add_argument("task_key")
    p_ics.add_argument("--itinerary-id", default=None, help="Itinerary ID to export (default: latest TOP1)")
    p_ics.add_argument("--run-id", default=None)
    p_ics.add_argument("--output", default=None, help="Optional output .ics path")
    p_ics.add_argument("--lang", choices=["zh", "en"], default=None, help="Calendar event language (zh or en)")
    p_ics.set_defaults(func=cmd_export_ics)

    p_sync = sub.add_parser("record-sync", help="Record Google Sheets cloud sync outcome (SYNCED / SYNC_PENDING / DISABLED)")
    p_sync.add_argument("task_key")
    p_sync.add_argument("--run-id", required=True)
    p_sync.add_argument("--status", required=True)
    p_sync.set_defaults(func=cmd_record_sync)

    p_br = sub.add_parser("render-brief", help="Render Section 10 Markdown briefing from SQLite")
    p_br.add_argument("task_key")
    p_br.add_argument("--run-id", default=None)
    p_br.add_argument("--lang", choices=["zh", "en"], default=None, help="Briefing language (zh or en)")
    p_br.add_argument("--display-currency", default=None, help="Display currency (CNY/USD/EUR/GBP/JPY/HKD/SGD)")
    p_br.set_defaults(func=cmd_render_brief)

    p_tr = sub.add_parser("export-for-travel", help="Export sanitized flights[] JSON for sibling travel workspace")
    p_tr.add_argument("task_key")
    p_tr.add_argument("--itinerary-id", required=True)
    p_tr.add_argument("--run-id", default=None)
    p_tr.add_argument("--status", default="booked")
    p_tr.set_defaults(func=cmd_export_for_travel)

    p_ce = sub.add_parser("compress-evidence", help="Compress L3 evidence screenshots (ffmpeg WebP / PowerShell JPEG fallback) and optionally prune old runs")
    p_ce.add_argument("target_path", help="Single image file or evidence directory (recursive)")
    p_ce.add_argument("--max-width", type=int, default=1440, help="Maximum pixel width (default: 1440; never upscales)")
    p_ce.add_argument("--quality", type=int, default=78, help="Compression quality 1-100 (default: 78)")
    p_ce.add_argument("--format", dest="fmt", choices=["webp", "jpg"], default="webp", help="Output format: webp (default) or jpg")
    p_ce.add_argument("--keep-latest", type=int, default=None, help="Keep only the N newest run subdirectories/files under target directory")
    p_ce.add_argument("--in-place", action="store_true", help="Delete original only after verified non-empty smaller output is written")
    p_ce.set_defaults(func=cmd_compress_evidence)

    p_sc = sub.add_parser("sidecar-template", help="Generate minimal-permission Antigravity sidecar.json template")
    p_sc.add_argument("task_key")
    p_sc.set_defaults(func=cmd_sidecar_template)

    return p


def _configure_utf8_stdio() -> None:
    """Prevent Windows legacy GBK/cp936 consoles from crashing on Unicode symbols (✈️, →, ⇄, ⚠)."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        try:
            enc = (getattr(stream, "encoding", "") or "").lower().replace("_", "-")
            if enc != "utf-8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
