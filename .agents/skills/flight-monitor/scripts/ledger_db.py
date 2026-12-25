"""SQLite single-source-of-truth 11-table ledger and deterministic historical analytics."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fx_engine import FxRate


def _compact_json(obj: Any, *, sort_keys: bool = False, default: Any = None) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys, default=default)


def _normalize_utc_iso(ts: str) -> str:
    dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _unit_dep_iata(unit_key: str) -> str:
    parts = str(unit_key or "").split("|")
    return parts[2].strip().upper() if len(parts) >= 3 else ""

SCHEMA_SQL = """
PRAGMA auto_vacuum = INCREMENTAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -4000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS overview (
    task_key TEXT PRIMARY KEY,
    last_run_id TEXT,
    last_run_utc TEXT,
    last_success_utc TEXT,
    last_exec_status TEXT,
    last_fare_status TEXT,
    latest_lowest_cny TEXT,
    latest_booking_checked_cny TEXT,
    latest_coverage_summary TEXT,
    reminders_summary TEXT,
    latest_excel_path TEXT,
    latest_excel_verified_at TEXT,
    latest_cloud_sync_status TEXT,
    updated_at_utc TEXT
);

CREATE TABLE IF NOT EXISTS run_summary (
    run_id TEXT PRIMARY KEY,
    attempt_id INTEGER NOT NULL DEFAULT 1,
    task_key TEXT NOT NULL,
    is_manual INTEGER NOT NULL DEFAULT 0,
    run_utc TEXT NOT NULL,
    beijing_time TEXT NOT NULL,
    days_remaining INTEGER,
    conditions_key TEXT NOT NULL,
    price_basis TEXT NOT NULL,
    rank_mode TEXT NOT NULL,
    exec_status TEXT NOT NULL,
    fare_status TEXT NOT NULL,
    lowest_cny TEXT,
    booking_checked_lowest_cny TEXT,
    coverage_planned INTEGER NOT NULL DEFAULT 0,
    coverage_completed INTEGER NOT NULL DEFAULT 0,
    dual_intersection INTEGER NOT NULL DEFAULT 0,
    new_flights_count INTEGER NOT NULL DEFAULT 0,
    added_quotes_count INTEGER NOT NULL DEFAULT 0,
    excel_filename TEXT,
    excel_verified INTEGER NOT NULL DEFAULT 0,
    cloud_sync_status TEXT NOT NULL DEFAULT 'DISABLED',
    analytics_json TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS top_history (
    run_id TEXT NOT NULL,
    rank_mode TEXT NOT NULL,
    rank_num INTEGER NOT NULL,
    itinerary_id TEXT NOT NULL,
    flight_set_key TEXT NOT NULL,
    first_dep_iata TEXT NOT NULL,
    purchase_structure TEXT NOT NULL,
    total_cny TEXT NOT NULL,
    executable_known_cny TEXT,
    unknown_extras_json TEXT,
    transit_minutes INTEGER NOT NULL,
    risk_score INTEGER NOT NULL,
    effective_tier TEXT NOT NULL,
    seller_summary TEXT NOT NULL,
    seller_type_summary TEXT NOT NULL,
    direct_airline_note TEXT,
    visa_note TEXT DEFAULT '',
    is_optional_stopover INTEGER NOT NULL DEFAULT 0,
    playable_minutes INTEGER,
    same_itinerary_change_json TEXT,
    legs_json TEXT NOT NULL,
    tickets_json TEXT NOT NULL,
    raw_itinerary_json TEXT DEFAULT '',
    PRIMARY KEY (run_id, rank_mode, rank_num)
);

CREATE TABLE IF NOT EXISTS flight_records (
    run_id TEXT NOT NULL,
    flight_uid TEXT NOT NULL,
    operating_flight_no TEXT NOT NULL,
    dep_iata TEXT NOT NULL,
    arr_iata TEXT NOT NULL,
    dep_local TEXT NOT NULL,
    arr_local TEXT NOT NULL,
    dep_utc TEXT NOT NULL,
    arr_utc TEXT NOT NULL,
    dep_tz TEXT,
    arr_tz TEXT,
    source TEXT NOT NULL,
    is_new INTEGER NOT NULL DEFAULT 0,
    in_ranked_top INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, flight_uid)
);

CREATE TABLE IF NOT EXISTS split_ticket_details (
    run_id TEXT NOT NULL,
    itinerary_id TEXT NOT NULL,
    ticket_no INTEGER NOT NULL,
    segment_seq INTEGER NOT NULL,
    flight_uid TEXT NOT NULL,
    leg_direction TEXT DEFAULT '',
    ticket_structure_label TEXT DEFAULT '',
    operating_flight_no TEXT DEFAULT '',
    dep_iata TEXT DEFAULT '',
    arr_iata TEXT DEFAULT '',
    dep_local TEXT DEFAULT '',
    arr_local TEXT DEFAULT '',
    flight_duration_text TEXT DEFAULT '',
    layover_wait_text TEXT DEFAULT '',
    fare_class TEXT,
    baggage_summary TEXT,
    currency TEXT,
    price_orig TEXT,
    total_cny TEXT,
    effective_tier TEXT,
    seller TEXT,
    seller_type TEXT,
    evidence_path TEXT,
    booking_url TEXT,
    PRIMARY KEY (run_id, itinerary_id, ticket_no, segment_seq)
);

CREATE TABLE IF NOT EXISTS coverage_anomalies (
    run_id TEXT NOT NULL,
    unit_key TEXT NOT NULL,
    source TEXT NOT NULL,
    purchase_structure TEXT,
    dep_iata TEXT,
    dest_scope TEXT,
    date_cond TEXT,
    planned INTEGER NOT NULL DEFAULT 1,
    attempted INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    queried_at_utc TEXT,
    evidence TEXT,
    cycle_id TEXT,
    error_detail TEXT,
    remediation TEXT,
    PRIMARY KEY (run_id, unit_key)
);

CREATE TABLE IF NOT EXISTS task_config_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_key TEXT NOT NULL,
    effective_utc TEXT NOT NULL,
    conditions_key TEXT NOT NULL,
    rules_version TEXT NOT NULL,
    revision_date TEXT NOT NULL,
    change_reason TEXT NOT NULL,
    config_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fx_snapshots (
    run_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    rate_to_cny TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT,
    quote_unit TEXT,
    quote_direction TEXT,
    data_date TEXT,
    published_at TEXT,
    fetched_at_utc TEXT,
    conversion_path TEXT,
    raw_value TEXT,
    fallback_reason TEXT,
    PRIMARY KEY (run_id, currency)
);

CREATE TABLE IF NOT EXISTS candidate_quotes (
    run_id TEXT NOT NULL,
    quote_key TEXT NOT NULL,
    itinerary_id TEXT NOT NULL,
    flight_set_key TEXT NOT NULL,
    first_dep_iata TEXT,
    coverage_unit TEXT,
    seller_summary TEXT NOT NULL,
    seller_type_summary TEXT,
    fare_class TEXT,
    primary_currency TEXT,
    primary_orig_price TEXT,
    ticket_total_cny TEXT,
    executable_known_cny TEXT DEFAULT '',
    effective_tier TEXT NOT NULL,
    eligible INTEGER NOT NULL DEFAULT 0,
    in_ranked_top INTEGER NOT NULL DEFAULT 0,
    elimination_reason TEXT,
    alt_tag TEXT DEFAULT '',
    visa_note TEXT DEFAULT '',
    quoted_at_utc TEXT,
    evidence_path TEXT,
    raw_itinerary_json TEXT DEFAULT '',
    PRIMARY KEY (run_id, quote_key)
);

CREATE TABLE IF NOT EXISTS search_archive (
    run_id TEXT NOT NULL,
    record_key TEXT NOT NULL,
    record_type TEXT NOT NULL,
    search_mode TEXT DEFAULT '',
    direction TEXT DEFAULT '',
    origin_iata TEXT DEFAULT '',
    dest_iata TEXT DEFAULT '',
    route_overview TEXT DEFAULT '',
    airlines TEXT DEFAULT '',
    flight_nos TEXT DEFAULT '',
    stops INTEGER DEFAULT 0,
    dep_local TEXT DEFAULT '',
    arr_local TEXT DEFAULT '',
    schedule_detail TEXT DEFAULT '',
    total_duration_text TEXT DEFAULT '',
    layover_summary TEXT DEFAULT '',
    currency TEXT DEFAULT '',
    price_orig TEXT DEFAULT '',
    total_cny TEXT DEFAULT '',
    seller TEXT DEFAULT '',
    source TEXT DEFAULT '',
    verification_tier TEXT DEFAULT '',
    status_note TEXT DEFAULT '',
    baggage_summary TEXT DEFAULT '',
    visa_note TEXT DEFAULT '',
    booking_url TEXT DEFAULT '',
    coverage_unit TEXT DEFAULT '',
    PRIMARY KEY (run_id, record_key)
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_key TEXT NOT NULL,
    anchor_date TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    reason TEXT NOT NULL,
    planned_utc TEXT NOT NULL,
    sent_utc TEXT,
    status TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'BRIEFING',
    delivery_ref TEXT,
    retry_state TEXT,
    UNIQUE (task_key, anchor_date, threshold)
);

CREATE INDEX IF NOT EXISTS idx_rs_task_utc ON run_summary (task_key, run_utc, is_manual);
CREATE INDEX IF NOT EXISTS idx_th_run_mode ON top_history (rank_mode, run_id, rank_num);
CREATE INDEX IF NOT EXISTS idx_cq_run_elig ON candidate_quotes (run_id, eligible, effective_tier);
CREATE INDEX IF NOT EXISTS idx_cq_run_fkey ON candidate_quotes (run_id, flight_set_key);
CREATE INDEX IF NOT EXISTS idx_ca_run_plan ON coverage_anomalies (run_id, planned, status);
CREATE INDEX IF NOT EXISTS idx_fl_run_uid ON flight_records (flight_uid, run_id);
CREATE INDEX IF NOT EXISTS idx_sa_run_type ON search_archive (run_id, record_type, origin_iata, dest_iata);
"""


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    pc_row = conn.execute("PRAGMA page_count").fetchone()
    if int((pc_row[0] if pc_row else 0) or 0) == 0:
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
    jm_row = conn.execute("PRAGMA journal_mode").fetchone()
    if str((jm_row[0] if jm_row else "") or "").lower() != "wal":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA_SQL)
    # Safe additive migrations for existing ledgers
    cq_cols = {r["name"] for r in conn.execute("PRAGMA table_info(candidate_quotes)").fetchall()}
    if "alt_tag" not in cq_cols:
        conn.execute("ALTER TABLE candidate_quotes ADD COLUMN alt_tag TEXT DEFAULT ''")
        conn.commit()
    if "executable_known_cny" not in cq_cols:
        conn.execute("ALTER TABLE candidate_quotes ADD COLUMN executable_known_cny TEXT DEFAULT ''")
        conn.commit()
    if "raw_itinerary_json" not in cq_cols:
        conn.execute("ALTER TABLE candidate_quotes ADD COLUMN raw_itinerary_json TEXT DEFAULT ''")
        conn.commit()
    if "visa_note" not in cq_cols:
        conn.execute("ALTER TABLE candidate_quotes ADD COLUMN visa_note TEXT DEFAULT ''")
        conn.commit()
    th_cols = {r["name"] for r in conn.execute("PRAGMA table_info(top_history)").fetchall()}
    if "visa_note" not in th_cols:
        conn.execute("ALTER TABLE top_history ADD COLUMN visa_note TEXT DEFAULT ''")
        conn.commit()
    if "raw_itinerary_json" not in th_cols:
        conn.execute("ALTER TABLE top_history ADD COLUMN raw_itinerary_json TEXT DEFAULT ''")
        conn.commit()
    sp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(split_ticket_details)").fetchall()}
    for col_name in (
        "leg_direction",
        "ticket_structure_label",
        "operating_flight_no",
        "dep_iata",
        "arr_iata",
        "dep_local",
        "arr_local",
        "flight_duration_text",
        "layover_wait_text",
    ):
        if col_name not in sp_cols:
            conn.execute(f"ALTER TABLE split_ticket_details ADD COLUMN {col_name} TEXT DEFAULT ''")
            conn.commit()
    return conn


def compact_ledger(conn: sqlite3.Connection) -> None:
    """Reclaim free incremental pages and refresh SQLite query planner statistics."""
    conn.execute("PRAGMA incremental_vacuum")
    conn.execute("PRAGMA optimize")


def get_last_run_utc(conn: sqlite3.Connection, task_key: str, *, scheduled_only: bool = True) -> datetime | None:
    """Return the latest recorded run_utc for task_key (scheduled_only=True avoids manual tests skipping scheduled slots)."""
    raw_ts = None
    if scheduled_only:
        row = conn.execute(
            "SELECT run_utc FROM run_summary WHERE task_key = ? AND is_manual = 0 ORDER BY run_utc DESC LIMIT 1",
            (task_key,),
        ).fetchone()
        raw_ts = row["run_utc"] if row and row["run_utc"] else None
    else:
        row = conn.execute("SELECT last_run_utc FROM overview WHERE task_key = ?", (task_key,)).fetchone()
        raw_ts = row["last_run_utc"] if row and row["last_run_utc"] else None
        if not raw_ts:
            row2 = conn.execute(
                "SELECT run_utc FROM run_summary WHERE task_key = ? ORDER BY run_utc DESC LIMIT 1",
                (task_key,),
            ).fetchone()
            raw_ts = row2["run_utc"] if row2 and row2["run_utc"] else None
    if not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def get_prior_source_reference(
    conn: sqlite3.Connection,
    *,
    current_run_id: str,
    current_run_utc: str,
    conditions_key: str,
    price_basis: str,
    blocked_sources: list[str],
) -> list[dict[str, Any]]:
    """Fetch read-only prior-round best comparable quote for each blocked/failed source.

    Strictly for briefing reference; NEVER injected into current TOP5 or lowest_cny.
    """
    norm_cur_utc = _normalize_utc_iso(current_run_utc)
    refs: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for raw_src in blocked_sources:
        src = str(raw_src or "").strip()
        if not src or src in seen_sources:
            continue
        seen_sources.add(src)
        src_spaced = src.replace("_", " ")
        esc_src = _escape_like(src)
        if src.lower() in ("airline_direct", "direct_airline"):
            rows = conn.execute(
                """
                SELECT rs.run_id, rs.run_utc, rs.beijing_time, cq.itinerary_id,
                       cq.seller_summary, cq.ticket_total_cny, cq.executable_known_cny, cq.effective_tier
                FROM candidate_quotes cq
                JOIN run_summary rs ON rs.run_id = cq.run_id
                WHERE rs.run_id != ?
                  AND rs.run_utc < ?
                  AND rs.conditions_key = ?
                  AND rs.price_basis = ?
                  AND cq.eligible = 1
                  AND cq.ticket_total_cny IS NOT NULL
                  AND cq.ticket_total_cny != ''
                  AND (
                      cq.coverage_unit LIKE ? ESCAPE '\\'
                      OR cq.seller_type_summary IN ('DIRECT_AIRLINE', 'MIXED')
                      OR cq.seller_summary LIKE '%Direct%'
                      OR cq.seller_summary LIKE '%官网%'
                  )
                ORDER BY rs.run_utc DESC
                """,
                (current_run_id, norm_cur_utc, conditions_key, price_basis, f"{esc_src}|%"),
            ).fetchall()
        else:
            esc_spaced = _escape_like(src_spaced)
            rows = conn.execute(
                """
                SELECT rs.run_id, rs.run_utc, rs.beijing_time, cq.itinerary_id,
                       cq.seller_summary, cq.ticket_total_cny, cq.executable_known_cny, cq.effective_tier
                FROM candidate_quotes cq
                JOIN run_summary rs ON rs.run_id = cq.run_id
                WHERE rs.run_id != ?
                  AND rs.run_utc < ?
                  AND rs.conditions_key = ?
                  AND rs.price_basis = ?
                  AND cq.eligible = 1
                  AND cq.ticket_total_cny IS NOT NULL
                  AND cq.ticket_total_cny != ''
                  AND (
                      cq.coverage_unit LIKE ? ESCAPE '\\'
                      OR cq.seller_summary = ?
                      OR cq.seller_summary = ?
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                      OR cq.seller_summary LIKE ? ESCAPE '\\'
                  )
                ORDER BY rs.run_utc DESC
                """,
                (
                    current_run_id,
                    norm_cur_utc,
                    conditions_key,
                    price_basis,
                    f"{esc_src}|%",
                    src,
                    src_spaced,
                    f"{esc_src}.%",
                    f"{esc_src}(%",
                    f"{esc_src} (%",
                    f"{esc_spaced}.%",
                    f"{esc_spaced}(%",
                    f"{esc_spaced} (%",
                ),
            ).fetchall()
        if not rows:
            continue
        latest_prev_run_id = str(rows[0]["run_id"])
        same_run_rows = [r for r in rows if str(r["run_id"]) == latest_prev_run_id]
        def _row_basis_val(r: sqlite3.Row) -> Decimal:
            if str(price_basis).upper() == "EXECUTABLE_TOTAL" and "executable_known_cny" in r.keys() and r["executable_known_cny"]:
                return Decimal(str(r["executable_known_cny"]))
            return Decimal(str(r["ticket_total_cny"]))
        best = min(same_run_rows, key=_row_basis_val)
        refs.append(
            {
                "source": src,
                "prev_run_id": latest_prev_run_id,
                "prev_beijing_time": str(best["beijing_time"]),
                "lowest_cny": str(_row_basis_val(best).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "itinerary_id": str(best["itinerary_id"]),
                "seller_summary": str(best["seller_summary"]),
                "effective_tier": str(best["effective_tier"]),
            }
        )
    return refs


def update_cloud_sync_status(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    run_id: str,
    status: str,
) -> None:
    """Persist verified Google Sheets sync outcome (SYNCED / SYNC_PENDING / DISABLED) for a run."""
    st = str(status or "DISABLED").strip().upper()
    with conn:
        conn.execute("UPDATE run_summary SET cloud_sync_status = ? WHERE run_id = ?", (st, run_id))
        ov = conn.execute("SELECT last_run_id FROM overview WHERE task_key = ?", (task_key,)).fetchone()
        if ov and str(ov["last_run_id"] or "") == run_id:
            conn.execute(
                "UPDATE overview SET latest_cloud_sync_status = ?, updated_at_utc = ? WHERE task_key = ?",
                (st, datetime.now(timezone.utc).isoformat(timespec="seconds"), task_key),
            )


def evaluate_price_triggers(config: dict[str, Any], lowest_cny: Decimal | None) -> list[dict[str, Any]]:
    """Evaluate configured notification.price_triggers against current lowest_cny."""
    if lowest_cny is None:
        return []
    triggers = (config.get("notification") or {}).get("price_triggers") or []
    hits: list[dict[str, Any]] = []
    for idx, trig in enumerate(triggers):
        if isinstance(trig, (int, float, str)):
            try:
                th = Decimal(str(trig))
                label = f"TARGET_LTE_{th}"
            except Exception:
                continue
        elif isinstance(trig, dict):
            raw_th = trig.get("max_cny") if trig.get("max_cny") is not None else trig.get("target_cny")
            if raw_th is None:
                continue
            try:
                th = Decimal(str(raw_th))
            except Exception:
                continue
            label = str(trig.get("label") or f"TARGET_LTE_{th}")
        else:
            continue
        if th.is_finite() and lowest_cny <= th:
            hits.append(
                {
                    "index": idx,
                    "label": label,
                    "threshold_cny": str(th.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "current_cny": str(lowest_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                }
            )
    return hits


def record_config_version(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    conditions_key: str,
    config: dict[str, Any],
    reason: str,
    effective_utc: str | None = None,
) -> None:
    now_iso = effective_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO task_config_history
        (task_key, effective_utc, conditions_key, rules_version, revision_date, change_reason, config_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_key,
            now_iso,
            conditions_key,
            str(config.get("rules_version") or "1.0-antigravity"),
            str(config.get("revision_date") or ""),
            reason,
            _compact_json(config, sort_keys=True, default=str),
        ),
    )
    conn.commit()


def save_fx_snapshot(conn: sqlite3.Connection, run_id: str, snapshot: dict[str, FxRate]) -> None:
    with conn:
        for rate in snapshot.values():
            conn.execute(
                """
                INSERT INTO fx_snapshots
                (run_id, currency, rate_to_cny, source_name, source_url, quote_unit,
                 quote_direction, data_date, published_at, fetched_at_utc, conversion_path,
                 raw_value, fallback_reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, currency) DO UPDATE SET
                    rate_to_cny = excluded.rate_to_cny,
                    source_name = excluded.source_name,
                    source_url = excluded.source_url,
                    quote_unit = excluded.quote_unit,
                    quote_direction = excluded.quote_direction,
                    data_date = excluded.data_date,
                    published_at = excluded.published_at,
                    fetched_at_utc = excluded.fetched_at_utc,
                    conversion_path = excluded.conversion_path,
                    raw_value = excluded.raw_value,
                    fallback_reason = excluded.fallback_reason
                """,
                (
                    run_id,
                    rate.currency,
                    rate.rate_to_cny,
                    rate.source_name,
                    rate.source_url,
                    rate.quote_unit,
                    rate.quote_direction,
                    rate.data_date,
                    rate.published_at,
                    rate.fetched_at_utc,
                    rate.conversion_path,
                    rate.raw_value,
                    rate.fallback_reason,
                ),
            )


def load_fx_snapshot(conn: sqlite3.Connection, run_id: str) -> dict[str, FxRate]:
    from fx_engine import FxRate

    rows = conn.execute("SELECT * FROM fx_snapshots WHERE run_id = ?", (run_id,)).fetchall()
    out: dict[str, FxRate] = {}
    for r in rows:
        out[r["currency"]] = FxRate(
            currency=r["currency"],
            rate_to_cny=r["rate_to_cny"],
            source_name=r["source_name"],
            source_url=r["source_url"] or "",
            quote_unit=r["quote_unit"] or "1",
            quote_direction=r["quote_direction"] or "",
            data_date=r["data_date"] or "",
            published_at=r["published_at"] or "",
            fetched_at_utc=r["fetched_at_utc"] or "",
            conversion_path=r["conversion_path"] or "",
            raw_value=r["raw_value"] or "",
            fallback_reason=r["fallback_reason"] or "",
        )
    return out


def get_sent_reminder_thresholds(conn: sqlite3.Connection, task_key: str, anchor_date: str) -> set[int]:
    rows = conn.execute(
        """
        SELECT threshold FROM reminders
        WHERE task_key = ? AND anchor_date = ? AND status IN ('SENT', 'SKIPPED_BY_LATER_THRESHOLD')
        """,
        (task_key, anchor_date),
    ).fetchall()
    return {int(r["threshold"]) for r in rows}


def record_reminder(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    anchor_date: str,
    threshold: int,
    reason: str,
    status: str,
    planned_utc: str,
    sent_utc: str | None = None,
    channel: str = "BRIEFING",
    delivery_ref: str = "",
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO reminders
            (task_key, anchor_date, threshold, reason, planned_utc, sent_utc, status, channel, delivery_ref, retry_state)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_key, anchor_date, threshold) DO UPDATE SET
                sent_utc = COALESCE(excluded.sent_utc, reminders.sent_utc),
                status = CASE
                    WHEN reminders.status = 'SENT' THEN reminders.status
                    ELSE excluded.status
                END,
                delivery_ref = CASE
                    WHEN excluded.delivery_ref != '' THEN excluded.delivery_ref
                    ELSE reminders.delivery_ref
                END
            """,
            (
                task_key,
                anchor_date,
                threshold,
                reason,
                planned_utc,
                sent_utc,
                status,
                channel,
                delivery_ref,
                "NONE" if status in ("SENT", "SKIPPED_BY_LATER_THRESHOLD") else "PENDING_RETRY",
            ),
        )


def _completed_units_for_run(conn: sqlite3.Connection, run_id: str) -> set[str]:
    rows = conn.execute(
        """
        SELECT unit_key FROM coverage_anomalies
        WHERE run_id = ? AND planned = 1 AND status IN ('PRICED', 'NO_FARE', 'OK')
        """,
        (run_id,),
    ).fetchall()
    return {str(r["unit_key"]) for r in rows}


def load_completed_units_for_run(conn: sqlite3.Connection, run_id: str) -> set[str]:
    """Public helper returning persisted completed planned coverage units for run_id."""
    return _completed_units_for_run(conn, run_id)


def compute_history_analytics(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    run_utc: str,
    conditions_key: str,
    price_basis: str,
    is_manual: bool,
    current_lowest_cny: Decimal | None,
    current_completed_units: set[str],
    current_ranked: list[dict[str, Any]],
    current_evaluated: list[dict[str, Any]],
    current_fx: dict[str, FxRate],
    specialty_rankings: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Compute exact Section 08 MoM, intersection, same-seller FX split, 7d/30d/all lows & percentile."""
    from ranking_engine import effective_basis_cny_exact

    norm_run_utc = _normalize_utc_iso(run_utc)
    cur_dt = datetime.fromisoformat(norm_run_utc)

    # Immediately preceding scheduled run (regardless of conditions) for strict adjacency check
    prev_any = conn.execute(
        """
        SELECT * FROM run_summary
        WHERE is_manual = 0 AND run_id != ? AND run_utc < ?
        ORDER BY run_utc DESC LIMIT 1
        """,
        (run_id, norm_run_utc),
    ).fetchone()

    mom_scope: dict[str, Any] = {"comparable": False, "reason": "NO_PRIOR_SCHEDULED_RUN"}
    mom_intersection: dict[str, Any] = {"comparable": False, "intersection_size": 0, "reason": "NO_PRIOR_SCHEDULED_RUN"}

    if prev_any is not None:
        prev_id = str(prev_any["run_id"])
        prev_low = Decimal(prev_any["lowest_cny"]) if prev_any["lowest_cny"] else None
        prev_units = _completed_units_for_run(conn, prev_id)

        if prev_any["conditions_key"] != conditions_key or prev_any["price_basis"] != price_basis:
            mom_scope = {
                "comparable": False,
                "reason": "CONDITIONS_OR_BASIS_CHANGED",
                "prev_run_id": prev_id,
                "prev_lowest_cny": str(prev_low) if prev_low is not None else None,
                "cur_lowest_cny": str(current_lowest_cny) if current_lowest_cny is not None else None,
            }
            mom_intersection = {
                "comparable": False,
                "intersection_size": 0,
                "reason": "CONDITIONS_OR_BASIS_CHANGED",
            }
        elif prev_low is None or prev_low <= 0 or current_lowest_cny is None:
            mom_scope = {
                "comparable": False,
                "reason": "MISSING_VALID_POSITIVE_PRICE",
                "prev_run_id": prev_id,
                "prev_lowest_cny": str(prev_low) if prev_low is not None else None,
                "cur_lowest_cny": str(current_lowest_cny) if current_lowest_cny is not None else None,
            }
        else:
            if prev_units and prev_units == current_completed_units:
                delta = current_lowest_cny - prev_low
                pct = (delta / prev_low) * Decimal("100")
                mom_scope = {
                    "comparable": True,
                    "prev_run_id": prev_id,
                    "prev_lowest_cny": str(prev_low.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "cur_lowest_cny": str(current_lowest_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "delta_cny": str(delta.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "delta_pct": str(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                }
            elif not prev_units and not current_completed_units:
                mom_scope = {
                    "comparable": False,
                    "reason": "EMPTY_COVERAGE_SCOPE",
                    "prev_run_id": prev_id,
                    "prev_lowest_cny": str(prev_low.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "cur_lowest_cny": str(current_lowest_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                }
            else:
                mom_scope = {
                    "comparable": False,
                    "reason": "COVERAGE_SCOPE_DIFFERS",
                    "prev_run_id": prev_id,
                    "prev_lowest_cny": str(prev_low.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                    "cur_lowest_cny": str(current_lowest_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                }

            # Intersection-scope comparison
            common_units = prev_units & current_completed_units
            common_dep_iatas = {_unit_dep_iata(u) for u in common_units if _unit_dep_iata(u)}
            if common_units:
                prev_q_rows = conn.execute(
                    """
                    SELECT ticket_total_cny, executable_known_cny, coverage_unit, first_dep_iata FROM candidate_quotes
                    WHERE run_id = ? AND eligible = 1 AND ticket_total_cny IS NOT NULL AND ticket_total_cny != ''
                    """,
                    (prev_id,),
                ).fetchall()
                is_exec_basis = str(price_basis).upper() == "EXECUTABLE_TOTAL"
                prev_in_common = [
                    Decimal(r["executable_known_cny"]) if (is_exec_basis and r["executable_known_cny"]) else Decimal(r["ticket_total_cny"])
                    for r in prev_q_rows
                    if (r["coverage_unit"] and r["coverage_unit"] in common_units)
                    or (not r["coverage_unit"] and str(r["first_dep_iata"] or "").upper() in common_dep_iatas)
                ]
                cur_in_common = [
                    Decimal(effective_basis_cny_exact(e, price_basis) or e["ticket_total_cny_exact"])
                    for e in current_evaluated
                    if e["eligible"]
                    and e["ticket_total_cny_exact"] is not None
                    and (
                        ((e.get("raw") or {}).get("coverage_unit") in common_units)
                        or (
                            not (e.get("raw") or {}).get("coverage_unit")
                            and str(e.get("first_dep_iata") or "").upper() in common_dep_iatas
                        )
                    )
                ]
                if prev_in_common and cur_in_common:
                    p_min = min(prev_in_common)
                    c_min = min(cur_in_common)
                    if p_min > 0:
                        d_inter = c_min - p_min
                        pct_inter = (d_inter / p_min) * Decimal("100")
                        mom_intersection = {
                            "comparable": True,
                            "intersection_size": len(common_units),
                            "prev_lowest_cny": str(p_min.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                            "cur_lowest_cny": str(c_min.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                            "delta_cny": str(d_inter.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                            "delta_pct": str(pct_inter.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                        }
                    else:
                        mom_intersection = {
                            "comparable": False,
                            "intersection_size": len(common_units),
                            "reason": "NON_POSITIVE_PRIOR_INTERSECTION_PRICE",
                        }
                else:
                    mom_intersection = {
                        "comparable": False,
                        "intersection_size": len(common_units),
                        "reason": "NO_PRICED_QUOTE_IN_INTERSECTION",
                    }
            else:
                mom_intersection = {
                    "comparable": False,
                    "intersection_size": 0,
                    "reason": "EMPTY_COVERAGE_INTERSECTION",
                }

    # Same-itinerary same-seller same-fare comparison against previous comparable scheduled run
    prev_comparable = conn.execute(
        """
        SELECT * FROM run_summary
        WHERE is_manual = 0 AND conditions_key = ? AND price_basis = ?
          AND run_id != ? AND run_utc < ?
        ORDER BY run_utc DESC LIMIT 1
        """,
        (conditions_key, price_basis, run_id, norm_run_utc),
    ).fetchone()

    # Build deduplicated target list covering main ranked + all specialty TOP5 itineraries
    analytics_targets: list[dict[str, Any]] = []
    seen_target_ids: set[str] = set()
    for item in current_ranked:
        iid = str(item["itinerary_id"])
        if iid not in seen_target_ids:
            seen_target_ids.add(iid)
            analytics_targets.append(item)
    for sp_list in (specialty_rankings or {}).values():
        for sp_item in sp_list:
            iid = str(sp_item["itinerary_id"])
            if iid not in seen_target_ids:
                seen_target_ids.add(iid)
                analytics_targets.append(sp_item)

    per_ranked_changes: dict[str, dict[str, Any]] = {}
    if prev_comparable is not None:
        from fx_engine import decompose_price_and_fx_change

        prev_cid = str(prev_comparable["run_id"])
        prev_fx = load_fx_snapshot(conn, prev_cid)
        prev_quotes = conn.execute(
            "SELECT * FROM candidate_quotes WHERE run_id = ? AND eligible = 1 AND ticket_total_cny IS NOT NULL AND ticket_total_cny != ''",
            (prev_cid,),
        ).fetchall()
        prev_top_tickets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        prev_rank_mode = str(prev_comparable["rank_mode"] or "").strip()
        if prev_rank_mode:
            pt_rows = conn.execute(
                """
                SELECT flight_set_key, seller_summary, tickets_json FROM top_history
                WHERE run_id = ?
                ORDER BY CASE WHEN rank_mode = ? THEN 0 ELSE 1 END ASC, rank_num ASC
                """,
                (prev_cid, prev_rank_mode),
            ).fetchall()
        else:
            pt_rows = conn.execute(
                """
                SELECT flight_set_key, seller_summary, tickets_json FROM top_history
                WHERE run_id = ?
                ORDER BY CASE WHEN rank_mode NOT IN ('ZERO_TRANSIT_TOP5', 'CHECKED_BAG_TOP5', 'CITY_BEST_TOP10') THEN 0 ELSE 1 END ASC, rank_num ASC
                """,
                (prev_cid,),
            ).fetchall()
        for pt in pt_rows:
            try:
                pt_list = json.loads(pt["tickets_json"] or "[]")
                pt_fc = " + ".join(str(t.get("fare_class") or "STD") for t in pt_list)
                key_pt = (str(pt["flight_set_key"]), str(pt["seller_summary"]), pt_fc)
                if key_pt not in prev_top_tickets:
                    prev_top_tickets[key_pt] = pt_list
            except Exception:
                pass
        by_fkey: dict[str, list[sqlite3.Row]] = {}
        for pq in prev_quotes:
            by_fkey.setdefault(str(pq["flight_set_key"]), []).append(pq)

        is_exec_basis = str(price_basis).upper() == "EXECUTABLE_TOTAL"
        for item in analytics_targets:
            fkey = item["flight_set_key"]
            cands = by_fkey.get(fkey) or []
            if not cands:
                per_ranked_changes[item["itinerary_id"]] = {"status": "NEW"}
                continue
            same_seller = [c for c in cands if str(c["seller_summary"]) == item["seller_summary"]]
            if not same_seller:
                per_ranked_changes[item["itinerary_id"]] = {
                    "status": "SELLER_CHANGED",
                    "prev_sellers": sorted({str(c["seller_summary"]) for c in cands}),
                }
                continue
            tks = item.get("tickets") or []
            cur_fare_class = " + ".join(str(t.get("fare_class") or "STD") for t in tks)
            same_fare = [c for c in same_seller if str(c["fare_class"] or "") == cur_fare_class]
            if not same_fare:
                per_ranked_changes[item["itinerary_id"]] = {
                    "status": "FARE_CLASS_CHANGED",
                    "prev_fare_classes": sorted({str(c["fare_class"] or "") for c in same_seller}),
                }
                continue
            def _cand_cny(c: sqlite3.Row) -> Decimal:
                if is_exec_basis and "executable_known_cny" in c.keys() and c["executable_known_cny"]:
                    return Decimal(str(c["executable_known_cny"]))
                return Decimal(str(c["ticket_total_cny"]))
            prev_best = min(same_fare, key=_cand_cny)
            cur_cny = Decimal(effective_basis_cny_exact(item, price_basis) or item["ticket_total_cny_exact"])
            prev_cny = _cand_cny(prev_best)
            diff = cur_cny - prev_cny
            pct = (diff / prev_cny * Decimal("100")) if prev_cny > 0 else Decimal("0")
            entry: dict[str, Any] = {
                "status": "MATCHED",
                "prev_run_id": prev_cid,
                "prev_cny": str(prev_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "delta_cny": str(diff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "delta_pct": str(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            }
            # Exact FX vs original price decomposition (single-ticket AND multi-ticket sum; guarded against malformed values)
            if (
                len(tks) == 1
                and prev_best["primary_currency"]
                and prev_best["primary_orig_price"]
                and str(tks[0].get("currency") or "").upper() == str(prev_best["primary_currency"]).upper()
            ):
                ccy = str(prev_best["primary_currency"]).upper()
                if ccy in prev_fx and ccy in current_fx:
                    try:
                        decomp = decompose_price_and_fx_change(
                            prev_orig=prev_best["primary_orig_price"],
                            prev_rate=prev_fx[ccy].rate_to_cny,
                            cur_orig=tks[0]["orig_sum"],
                            cur_rate=current_fx[ccy].rate_to_cny,
                        )
                        entry["currency"] = ccy
                        p_eff = decomp["price_effect_cny"]
                        f_eff = decomp["fx_effect_cny"]
                        entry["price_effect_cny"] = str(p_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        entry["fx_effect_cny"] = str(f_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        if is_exec_basis:
                            ex_eff = diff - (p_eff + f_eff)
                            if abs(ex_eff) >= Decimal("0.005"):
                                entry["extras_effect_cny"] = str(ex_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                    except (ValueError, InvalidOperation):
                        pass
            elif len(tks) > 1:
                prev_tks = prev_top_tickets.get((fkey, item["seller_summary"], cur_fare_class))
                if prev_tks and len(prev_tks) == len(tks):
                    total_p_eff = Decimal("0")
                    total_f_eff = Decimal("0")
                    ok_multi = True
                    ccys_used: list[str] = []
                    for pt_k, ct_k in zip(prev_tks, tks):
                        p_ccy = str(pt_k.get("currency") or "").upper()
                        c_ccy = str(ct_k.get("currency") or "").upper()
                        p_orig = pt_k.get("orig_sum") or pt_k.get("price_orig")
                        c_orig = ct_k.get("orig_sum") or ct_k.get("price_orig")
                        if not p_ccy or p_ccy != c_ccy or p_orig is None or c_orig is None or p_ccy not in prev_fx or p_ccy not in current_fx:
                            ok_multi = False
                            break
                        try:
                            dec_t = decompose_price_and_fx_change(
                                prev_orig=p_orig,
                                prev_rate=prev_fx[p_ccy].rate_to_cny,
                                cur_orig=c_orig,
                                cur_rate=current_fx[p_ccy].rate_to_cny,
                            )
                        except (ValueError, InvalidOperation):
                            ok_multi = False
                            break
                        total_p_eff += dec_t["price_effect_cny"]
                        total_f_eff += dec_t["fx_effect_cny"]
                        if p_ccy not in ccys_used:
                            ccys_used.append(p_ccy)
                    if ok_multi:
                        entry["currency"] = "+".join(ccys_used)
                        entry["price_effect_cny"] = str(total_p_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        entry["fx_effect_cny"] = str(total_f_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        if is_exec_basis:
                            ex_eff = diff - (total_p_eff + total_f_eff)
                            if abs(ex_eff) >= Decimal("0.005"):
                                entry["extras_effect_cny"] = str(ex_eff.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            per_ranked_changes[item["itinerary_id"]] = entry
    else:
        for item in analytics_targets:
            per_ranked_changes[item["itinerary_id"]] = {"status": "NEW"}

    # Stopover diff (optional stopover vs baseline, respecting active price_basis)
    base_lows = [
        Decimal(effective_basis_cny_exact(e, price_basis) or e["ticket_total_cny_exact"])
        for e in current_evaluated
        if e["eligible"] and not e["is_optional_stopover"]
    ]
    opt_lows = [
        Decimal(effective_basis_cny_exact(e, price_basis) or e["ticket_total_cny_exact"])
        for e in current_evaluated
        if e["eligible"] and e["is_optional_stopover"]
    ]
    stopover_diff: str | None = None
    if base_lows and opt_lows:
        stopover_diff = str((min(opt_lows) - min(base_lows)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    # 7d / 30d / all-time comparable scheduled lows + historical percentile (strictly prior scheduled runs)
    prior_sched_rows = conn.execute(
        """
        SELECT run_id, run_utc, lowest_cny FROM run_summary
        WHERE is_manual = 0 AND conditions_key = ? AND price_basis = ?
          AND run_id != ? AND run_utc < ? AND lowest_cny IS NOT NULL AND lowest_cny != ''
        ORDER BY run_utc ASC
        """,
        (conditions_key, price_basis, run_id, norm_run_utc),
    ).fetchall()

    prior_points: list[tuple[datetime, Decimal]] = []
    for r in prior_sched_rows:
        dt = datetime.fromisoformat(str(r["run_utc"]).replace("Z", "+00:00"))
        val = Decimal(str(r["lowest_cny"]))
        if val > 0:
            prior_points.append((dt, val))

    # Include current run in 7d/30d/all lows if valid
    all_points = list(prior_points)
    if current_lowest_cny is not None and current_lowest_cny > 0 and not is_manual:
        all_points.append((cur_dt, current_lowest_cny))

    def _window_stats(days: int | None) -> dict[str, Any]:
        if days is None:
            pts = [v for _, v in all_points]
        else:
            cutoff = cur_dt - timedelta(days=days)
            pts = [v for dt, v in all_points if dt >= cutoff]
        if not pts:
            return {"low_cny": None, "samples": 0}
        return {"low_cny": str(min(pts).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), "samples": len(pts)}

    stats_7d = _window_stats(7)
    stats_30d = _window_stats(30)
    stats_all = _window_stats(None)

    dist_from_low_pct: str | None = None
    if current_lowest_cny is not None and all_points:
        exact_hist_min = min(v for _, v in all_points)
        if exact_hist_min > 0:
            dist = ((current_lowest_cny / exact_hist_min) - Decimal("1")) * Decimal("100")
            q_dist = dist.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if q_dist == 0:
                q_dist = Decimal("0.00")
            dist_from_low_pct = str(q_dist)

    percentile: str | None = None
    prior_vals = [v for _, v in prior_points]
    if current_lowest_cny is not None and len(prior_vals) >= 5:
        lower = sum(1 for v in prior_vals if v < current_lowest_cny)
        equal = sum(1 for v in prior_vals if v == current_lowest_cny)
        pct_val = ((Decimal(lower) + Decimal(equal) * Decimal("0.5")) / Decimal(len(prior_vals))) * Decimal("100")
        percentile = str(pct_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    return {
        "mom_scope": mom_scope,
        "mom_intersection": mom_intersection,
        "per_ranked_changes": per_ranked_changes,
        "stopover_diff_cny": stopover_diff,
        "low_7d": stats_7d,
        "low_30d": stats_30d,
        "low_all": stats_all,
        "dist_from_all_low_pct": dist_from_low_pct,
        "percentile": percentile,
        "percentile_prior_samples": len(prior_vals),
        "manual_reference_cny": (
            str(current_lowest_cny.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            if (is_manual and current_lowest_cny is not None and current_lowest_cny > 0)
            else None
        ),
    }


def record_run_atomic(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    task_key: str,
    is_manual: bool,
    run_utc: str,
    beijing_time: str,
    days_remaining: int | None,
    conditions_key: str,
    price_basis: str,
    rank_mode: str,
    ranked: list[dict[str, Any]],
    evaluated: list[dict[str, Any]],
    coverage_records: list[dict[str, Any]],
    extra_unranked_flights: list[dict[str, Any]],
    analytics: dict[str, Any],
    notes: str = "",
    l1_sources: set[str] | None = None,
    anchor_date: str | None = None,
    reminders_to_record: list[dict[str, Any]] | None = None,
    specialty_rankings: dict[str, list[dict[str, Any]]] | None = None,
    search_archive_records: list[dict[str, Any]] | None = None,
    fx_snap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically and idempotently persist a full run (and any due reminders) into SQLite."""
    from ranking_engine import describe_itinerary_structure, effective_basis_cny_display, flight_uid

    norm_run_utc = _normalize_utc_iso(run_utc)
    existing = conn.execute("SELECT attempt_id FROM run_summary WHERE run_id = ?", (run_id,)).fetchone()
    attempt_id = int(existing["attempt_id"]) + 1 if existing else 1

    # Collect all prior flight_uids strictly earlier than this run for accurate is_new tagging
    prior_uids = {
        str(r["flight_uid"])
        for r in conn.execute(
            """
            SELECT DISTINCT fr.flight_uid
            FROM flight_records fr
            LEFT JOIN run_summary rs ON rs.run_id = fr.run_id
            WHERE fr.run_id != ? AND (rs.run_utc IS NULL OR rs.run_utc < ?)
            """,
            (run_id, norm_run_utc),
        ).fetchall()
    }

    def _quote_key_for(item: dict[str, Any]) -> str:
        tks = item.get("tickets") or []
        fc = " + ".join(str(t.get("fare_class") or "STD") for t in tks)
        return f"{item['itinerary_id']}|{item['seller_summary']}|{fc}"

    ranked_quote_keys = {_quote_key_for(r) for r in ranked}
    ranked_flight_uids: set[str] = set()
    for r in ranked:
        for leg in r.get("legs") or []:
            for seg in leg.get("segments") or []:
                ranked_flight_uids.add(flight_uid(seg))

    # Build unique flight records for this run (all non-visa-excluded itineraries + extra unranked flights)
    from time_gate import airport_tz, parse_dt_to_utc

    flights_map: dict[str, dict[str, Any]] = {}
    for ev in evaluated:
        if ev.get("excluded_by_visa_alt"):
            continue
        src = ev["seller_summary"]
        for leg in ev.get("legs") or []:
            for seg in leg.get("segments") or []:
                dep_iata = str(seg.get("dep_iata") or "").strip().upper()
                arr_iata = str(seg.get("arr_iata") or "").strip().upper()
                d_tz = seg.get("dep_tz") or (airport_tz(dep_iata) if dep_iata else None) or ""
                a_tz = seg.get("arr_tz") or (airport_tz(arr_iata) if arr_iata else None) or ""
                try:
                    d_utc = parse_dt_to_utc(str(seg["dep_local"]), d_tz or None).isoformat(timespec="seconds")
                    a_utc = parse_dt_to_utc(str(seg["arr_local"]), a_tz or None).isoformat(timespec="seconds")
                except Exception:
                    continue  # Skip segments with unparseable timestamps/unknown TZ
                uid = flight_uid(seg)
                flights_map[uid] = {
                    "flight_uid": uid,
                    "operating_flight_no": str(seg.get("operating_flight_no") or seg.get("flight_no") or "").upper(),
                    "dep_iata": dep_iata,
                    "arr_iata": arr_iata,
                    "dep_local": seg["dep_local"],
                    "arr_local": seg["arr_local"],
                    "dep_utc": d_utc,
                    "arr_utc": a_utc,
                    "dep_tz": d_tz,
                    "arr_tz": a_tz,
                    "source": str(seg.get("source") or src),
                    "is_new": 0 if uid in prior_uids else 1,
                    "in_ranked_top": 1 if uid in ranked_flight_uids else 0,
                }
    for seg in extra_unranked_flights:
        dep_iata = str(seg.get("dep_iata") or "").strip().upper()
        arr_iata = str(seg.get("arr_iata") or "").strip().upper()
        d_tz = seg.get("dep_tz") or (airport_tz(dep_iata) if dep_iata else None) or ""
        a_tz = seg.get("arr_tz") or (airport_tz(arr_iata) if arr_iata else None) or ""
        try:
            d_utc = parse_dt_to_utc(str(seg["dep_local"]), d_tz or None).isoformat(timespec="seconds")
            a_utc = parse_dt_to_utc(str(seg["arr_local"]), a_tz or None).isoformat(timespec="seconds")
        except Exception:
            continue
        uid = flight_uid(seg)
        if uid not in flights_map:
            flights_map[uid] = {
                "flight_uid": uid,
                "operating_flight_no": str(seg.get("operating_flight_no") or seg.get("flight_no") or "").upper(),
                "dep_iata": dep_iata,
                "arr_iata": arr_iata,
                "dep_local": seg["dep_local"],
                "arr_local": seg["arr_local"],
                "dep_utc": d_utc,
                "arr_utc": a_utc,
                "dep_tz": d_tz,
                "arr_tz": a_tz,
                "source": str(seg.get("source") or "DISCOVERY"),
                "is_new": 0 if uid in prior_uids else 1,
                "in_ranked_top": 0,
            }

    lowest_cny = effective_basis_cny_display(ranked[0], price_basis) if ranked else None

    def _norm_l1_src(val: str) -> str:
        return str(val or "").strip().replace("_", " ").replace("-", " ").lower()

    l1_filter = {_norm_l1_src(s) for s in l1_sources if str(s or "").strip()} if l1_sources else None

    with conn:
        # 1. Upsert coverage records FIRST so retries merge cleanly before computing coverage metrics
        for c in coverage_records:
            unit_key = str(
                c.get("unit_key")
                or f"{c.get('source','')}|{c.get('purchase_structure','')}|{c.get('dep_iata','')}|{c.get('dest_scope','')}|{c.get('date_cond','')}"
            )
            conn.execute(
                """
                INSERT INTO coverage_anomalies
                (run_id, unit_key, source, purchase_structure, dep_iata, dest_scope, date_cond,
                 planned, attempted, status, queried_at_utc, evidence, cycle_id, error_detail, remediation)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, unit_key) DO UPDATE SET
                    planned = MAX(coverage_anomalies.planned, excluded.planned),
                    attempted = MAX(coverage_anomalies.attempted, excluded.attempted),
                    status = excluded.status,
                    queried_at_utc = excluded.queried_at_utc,
                    evidence = excluded.evidence,
                    cycle_id = CASE WHEN excluded.cycle_id != '' THEN excluded.cycle_id ELSE coverage_anomalies.cycle_id END,
                    error_detail = excluded.error_detail,
                    remediation = excluded.remediation
                """,
                (
                    run_id,
                    unit_key,
                    str(c.get("source") or ""),
                    str(c.get("purchase_structure") or ""),
                    str(c.get("dep_iata") or ""),
                    str(c.get("dest_scope") or ""),
                    str(c.get("date_cond") or ""),
                    int(c.get("planned", 1)),
                    int(c.get("attempted", 1)),
                    str(c.get("status") or "UNQUERIED").upper(),
                    str(c.get("queried_at_utc") or norm_run_utc),
                    str(c.get("evidence") or ""),
                    str(c.get("cycle_id") or ""),
                    str(c.get("error_detail") or ""),
                    str(c.get("remediation") or ""),
                ),
            )

        # Compute accurate run coverage & status strictly from planned persisted coverage rows
        merged_cov = conn.execute(
            "SELECT source, purchase_structure, dep_iata, dest_scope, date_cond, status FROM coverage_anomalies WHERE run_id = ? AND planned = 1",
            (run_id,),
        ).fetchall()
        cov_planned = len(merged_cov)
        cov_completed = sum(1 for c in merged_cov if str(c["status"] or "").upper() in ("PRICED", "NO_FARE", "OK"))
        cov_failed_or_blocked = sum(
            1 for c in merged_cov if str(c["status"] or "").upper() in ("FAILED", "BLOCKED_BY_CAPTCHA", "BLOCKED_BY_WAF", "UNQUERIED", "DATE_PARTIAL")
        )
        by_scope: dict[str, set[str]] = {}
        for c in merged_cov:
            src_name = str(c["source"] or "")
            if l1_filter is not None and _norm_l1_src(src_name) not in l1_filter:
                continue
            if str(c["status"] or "").upper() in ("PRICED", "NO_FARE", "OK"):
                scope_k = f"{c['purchase_structure'] or ''}|{c['dep_iata'] or ''}|{c['dest_scope'] or ''}|{c['date_cond'] or ''}"
                by_scope.setdefault(scope_k, set()).add(_norm_l1_src(src_name))
        dual_intersection = sum(1 for srcs in by_scope.values() if len(srcs) >= 2)

        if ranked:
            fare_status = "FOUND"
        elif cov_planned > 0 and cov_completed == cov_planned and cov_failed_or_blocked == 0:
            fare_status = "NO_FARE"
        else:
            fare_status = "UNKNOWN"

        if (cov_planned > 0 and cov_completed == 0 and not ranked) or (cov_planned == 0 and not ranked):
            exec_status = "FAILED"
        elif cov_failed_or_blocked > 0 or (cov_planned > 0 and cov_completed < cov_planned):
            exec_status = "PARTIAL"
        else:
            exec_status = "SUCCESS"

        # 2. Reset prior in_ranked_top flags for this run_id on retry so demoted rows don't stay stale
        conn.execute("UPDATE flight_records SET in_ranked_top = 0 WHERE run_id = ?", (run_id,))
        conn.execute("UPDATE candidate_quotes SET in_ranked_top = 0 WHERE run_id = ?", (run_id,))

        # 3. Upsert flight records (idempotent on same run_id retry)
        for f in flights_map.values():
            conn.execute(
                """
                INSERT INTO flight_records
                (run_id, flight_uid, operating_flight_no, dep_iata, arr_iata, dep_local, arr_local,
                 dep_utc, arr_utc, dep_tz, arr_tz, source, is_new, in_ranked_top)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, flight_uid) DO UPDATE SET
                    in_ranked_top = excluded.in_ranked_top,
                    source = excluded.source
                """,
                (
                    run_id,
                    f["flight_uid"],
                    f["operating_flight_no"],
                    f["dep_iata"],
                    f["arr_iata"],
                    f["dep_local"],
                    f["arr_local"],
                    f["dep_utc"],
                    f["arr_utc"],
                    f["dep_tz"],
                    f["arr_tz"],
                    f["source"],
                    f["is_new"],
                    f["in_ranked_top"],
                ),
            )

        # 4. Upsert candidate quotes (updating ALL quote attributes on retry to prevent stale orig_price)
        for ev in evaluated:
            tks = ev.get("tickets") or []
            fare_class = " + ".join(str(t.get("fare_class") or "STD") for t in tks)
            quote_key = _quote_key_for(ev)
            primary_ccy = str(tks[0].get("currency") or "") if len(tks) == 1 else "MULTI"
            primary_orig = str(tks[0].get("orig_sum") or tks[0].get("price_orig") or "") if len(tks) == 1 else ""
            ev_path = "; ".join(str(t.get("evidence_path") or "") for t in tks if t.get("evidence_path"))
            conn.execute(
                """
                INSERT INTO candidate_quotes
                (run_id, quote_key, itinerary_id, flight_set_key, first_dep_iata, coverage_unit,
                 seller_summary, seller_type_summary, fare_class, primary_currency, primary_orig_price,
                 ticket_total_cny, executable_known_cny, effective_tier, eligible, in_ranked_top,
                 elimination_reason, alt_tag, visa_note, quoted_at_utc, evidence_path, raw_itinerary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, quote_key) DO UPDATE SET
                    coverage_unit = CASE WHEN excluded.coverage_unit != '' THEN excluded.coverage_unit ELSE candidate_quotes.coverage_unit END,
                    seller_type_summary = excluded.seller_type_summary,
                    primary_currency = excluded.primary_currency,
                    primary_orig_price = excluded.primary_orig_price,
                    ticket_total_cny = excluded.ticket_total_cny,
                    executable_known_cny = excluded.executable_known_cny,
                    effective_tier = excluded.effective_tier,
                    eligible = excluded.eligible,
                    in_ranked_top = excluded.in_ranked_top,
                    elimination_reason = excluded.elimination_reason,
                    alt_tag = excluded.alt_tag,
                    visa_note = excluded.visa_note,
                    quoted_at_utc = excluded.quoted_at_utc,
                    evidence_path = excluded.evidence_path,
                    raw_itinerary_json = CASE WHEN excluded.raw_itinerary_json != '' THEN excluded.raw_itinerary_json ELSE candidate_quotes.raw_itinerary_json END
                """,
                (
                    run_id,
                    quote_key,
                    ev["itinerary_id"],
                    ev["flight_set_key"],
                    ev["first_dep_iata"],
                    str((ev.get("raw") or {}).get("coverage_unit") or ""),
                    ev["seller_summary"],
                    ev["seller_type_summary"],
                    fare_class,
                    primary_ccy,
                    primary_orig,
                    ev["ticket_total_cny"],
                    ev.get("executable_known_cny") or "",
                    ev["effective_tier"],
                    1 if ev["eligible"] else 0,
                    1 if quote_key in ranked_quote_keys else 0,
                    "; ".join(ev["elimination_reasons"]),
                    str(ev.get("visa_alt_tag") or ""),
                    str(ev.get("visa_note") or ""),
                    str((ev.get("raw") or {}).get("quoted_at_utc") or norm_run_utc),
                    ev_path,
                    _compact_json(ev.get("raw") or {}, default=str),
                ),
            )

        # Compute booking_checked_lowest across ALL persisted eligible BOOKING_CHECKED quotes for this run
        bc_rows = conn.execute(
            """
            SELECT ticket_total_cny, executable_known_cny FROM candidate_quotes
            WHERE run_id = ? AND eligible = 1 AND effective_tier = 'BOOKING_CHECKED'
              AND ticket_total_cny IS NOT NULL AND ticket_total_cny != ''
            """,
            (run_id,),
        ).fetchall()
        is_exec_basis_run = str(price_basis).upper() == "EXECUTABLE_TOTAL"
        booking_checked_lowest = (
            str(
                min(
                    Decimal(str(r["executable_known_cny"])) if (is_exec_basis_run and r["executable_known_cny"]) else Decimal(str(r["ticket_total_cny"]))
                    for r in bc_rows
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            )
            if bc_rows
            else None
        )

        # 5. Replace top_history and split_ticket_details for this run_id (deterministic snapshot of ranked + specialty + L3 output)
        conn.execute("DELETE FROM top_history WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM split_ticket_details WHERE run_id = ?", (run_id,))

        per_changes = analytics.get("per_ranked_changes") or {}

        def _insert_top_row(target_mode: str, r_item: dict[str, Any], chg_obj: dict[str, Any]) -> None:
            conn.execute(
                """
                INSERT INTO top_history
                (run_id, rank_mode, rank_num, itinerary_id, flight_set_key, first_dep_iata,
                 purchase_structure, total_cny, executable_known_cny, unknown_extras_json,
                 transit_minutes, risk_score, effective_tier, seller_summary, seller_type_summary,
                 direct_airline_note, visa_note, is_optional_stopover, playable_minutes,
                 same_itinerary_change_json, legs_json, tickets_json, raw_itinerary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    target_mode,
                    int(r_item["rank"]),
                    r_item["itinerary_id"],
                    r_item["flight_set_key"],
                    r_item["first_dep_iata"],
                    r_item["purchase_structure"],
                    r_item["ticket_total_cny"],
                    r_item["executable_known_cny"],
                    _compact_json(r_item["unknown_extras"]),
                    int(r_item["transit_minutes"]),
                    int(r_item["risk_score"]),
                    r_item["effective_tier"],
                    r_item["seller_summary"],
                    r_item["seller_type_summary"],
                    r_item.get("direct_airline_note") or "",
                    r_item.get("visa_note") or "",
                    1 if r_item["is_optional_stopover"] else 0,
                    r_item.get("playable_minutes"),
                    _compact_json(chg_obj),
                    _compact_json(r_item["legs"]),
                    _compact_json(r_item["tickets"]),
                    _compact_json(r_item.get("raw") or {}, default=str),
                ),
            )

        for r in ranked:
            _insert_top_row(rank_mode, r, per_changes.get(r["itinerary_id"]) or {})

        for sp_mode, sp_list in (specialty_rankings or {}).items():
            for sp_item in sp_list:
                _insert_top_row(str(sp_mode).upper(), sp_item, per_changes.get(sp_item["itinerary_id"]) or {})

        # Persist enriched split_ticket_details for all main ranked + specialty TOP5 + BOOKING_CHECKED eligible itineraries
        split_targets: list[dict[str, Any]] = []
        seen_split_ids: set[str] = set()
        for r in ranked:
            iid = str(r["itinerary_id"])
            if iid not in seen_split_ids:
                seen_split_ids.add(iid)
                split_targets.append(r)
        for sp_list in (specialty_rankings or {}).values():
            for sp_item in sp_list:
                iid = str(sp_item["itinerary_id"])
                if iid not in seen_split_ids:
                    seen_split_ids.add(iid)
                    split_targets.append(sp_item)
        for ev in evaluated:
            if ev.get("eligible") and ev.get("effective_tier") == "BOOKING_CHECKED":
                iid = str(ev["itinerary_id"])
                if iid not in seen_split_ids:
                    seen_split_ids.add(iid)
                    split_targets.append(ev)

        for r in split_targets:
            desc = describe_itinerary_structure(
                r.get("legs") or [],
                r.get("tickets") or [],
                purchase_structure=str(r.get("purchase_structure") or ""),
            )
            seq_by_ticket: dict[int, int] = {}
            for seg_e in desc["segments_enriched"]:
                t_no = int(seg_e["ticket_no"])
                s_seq = seq_by_ticket.get(t_no, 0) + 1
                seq_by_ticket[t_no] = s_seq
                conn.execute(
                    """
                    INSERT INTO split_ticket_details
                    (run_id, itinerary_id, ticket_no, segment_seq, flight_uid,
                     leg_direction, ticket_structure_label, operating_flight_no,
                     dep_iata, arr_iata, dep_local, arr_local,
                     flight_duration_text, layover_wait_text,
                     fare_class, baggage_summary, currency, price_orig, total_cny,
                     effective_tier, seller, seller_type, evidence_path, booking_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        r["itinerary_id"],
                        t_no,
                        s_seq,
                        seg_e["flight_uid"],
                        seg_e["leg_direction"],
                        seg_e["ticket_structure_label"],
                        seg_e["operating_flight_no"],
                        seg_e["dep_iata"],
                        seg_e["arr_iata"],
                        seg_e["dep_local"],
                        seg_e["arr_local"],
                        seg_e["flight_duration_text"],
                        seg_e["layover_wait_text"],
                        seg_e["fare_class"],
                        seg_e["baggage_summary"],
                        seg_e["currency"],
                        seg_e["price_orig"],
                        seg_e["total_cny"],
                        seg_e["effective_tier"],
                        seg_e["seller"],
                        seg_e["seller_type"],
                        seg_e["evidence_path"],
                        seg_e["booking_url"],
                    ),
                )

        # 5b. Persist full searchable archive (raw_search_records + every evaluated itinerary from keyless & browser)
        eff_mode_arch = str((analytics or {}).get("search_mode") or "hybrid")
        fx_rates_arch: dict[str, Decimal] = {"CNY": Decimal("1")}
        for fk, fv in (fx_snap or {}).items():
            try:
                rv = fv.rate_to_cny if hasattr(fv, "rate_to_cny") else fv
                fx_rates_arch[str(fk).strip().upper()] = Decimal(str(rv))
            except (InvalidOperation, ValueError, TypeError):
                continue

        def _upsert_archive_row(row_d: dict[str, Any]) -> None:
            rkey = str(row_d.get("record_key") or "").strip()
            if not rkey:
                return
            ccy_a = str(row_d.get("currency") or "").strip().upper()
            p_orig_a = str(row_d.get("price_orig") or "").strip()
            tot_cny_a = str(row_d.get("total_cny") or row_d.get("approx_cny") or "").strip()
            if p_orig_a and ccy_a in fx_rates_arch:
                try:
                    tot_cny_a = str((Decimal(p_orig_a) * fx_rates_arch[ccy_a]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                except (InvalidOperation, ValueError):
                    pass
            conn.execute(
                """
                INSERT INTO search_archive
                (run_id, record_key, record_type, search_mode, direction, origin_iata, dest_iata,
                 route_overview, airlines, flight_nos, stops, dep_local, arr_local, schedule_detail,
                 total_duration_text, layover_summary, currency, price_orig, total_cny, seller,
                 source, verification_tier, status_note, baggage_summary, visa_note, booking_url, coverage_unit)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, record_key) DO UPDATE SET
                    record_type = excluded.record_type,
                    direction = CASE WHEN excluded.direction != '' THEN excluded.direction ELSE search_archive.direction END,
                    route_overview = CASE WHEN excluded.route_overview != '' THEN excluded.route_overview ELSE search_archive.route_overview END,
                    airlines = CASE WHEN excluded.airlines != '' THEN excluded.airlines ELSE search_archive.airlines END,
                    flight_nos = CASE WHEN excluded.flight_nos != '' THEN excluded.flight_nos ELSE search_archive.flight_nos END,
                    stops = excluded.stops,
                    dep_local = CASE WHEN excluded.dep_local != '' THEN excluded.dep_local ELSE search_archive.dep_local END,
                    arr_local = CASE WHEN excluded.arr_local != '' THEN excluded.arr_local ELSE search_archive.arr_local END,
                    schedule_detail = CASE WHEN excluded.schedule_detail != '' THEN excluded.schedule_detail ELSE search_archive.schedule_detail END,
                    total_duration_text = CASE WHEN excluded.total_duration_text != '' THEN excluded.total_duration_text ELSE search_archive.total_duration_text END,
                    layover_summary = CASE WHEN excluded.layover_summary != '' THEN excluded.layover_summary ELSE search_archive.layover_summary END,
                    currency = CASE WHEN excluded.currency != '' THEN excluded.currency ELSE search_archive.currency END,
                    price_orig = CASE WHEN excluded.price_orig != '' THEN excluded.price_orig ELSE search_archive.price_orig END,
                    total_cny = CASE WHEN excluded.total_cny != '' THEN excluded.total_cny ELSE search_archive.total_cny END,
                    seller = CASE WHEN excluded.seller != '' THEN excluded.seller ELSE search_archive.seller END,
                    source = CASE WHEN excluded.source != '' THEN excluded.source ELSE search_archive.source END,
                    verification_tier = excluded.verification_tier,
                    status_note = excluded.status_note,
                    baggage_summary = CASE WHEN excluded.baggage_summary != '' THEN excluded.baggage_summary ELSE search_archive.baggage_summary END,
                    visa_note = CASE WHEN excluded.visa_note != '' THEN excluded.visa_note ELSE search_archive.visa_note END,
                    booking_url = CASE WHEN excluded.booking_url != '' THEN excluded.booking_url ELSE search_archive.booking_url END
                """,
                (
                    run_id,
                    rkey,
                    str(row_d.get("record_type") or "SEARCH_RECORD"),
                    str(row_d.get("search_mode") or eff_mode_arch),
                    str(row_d.get("direction") or ""),
                    str(row_d.get("origin_iata") or ""),
                    str(row_d.get("dest_iata") or ""),
                    str(row_d.get("route_overview") or ""),
                    str(row_d.get("airlines") or ""),
                    str(row_d.get("flight_nos") or ""),
                    int(row_d.get("stops") or 0),
                    str(row_d.get("dep_local") or ""),
                    str(row_d.get("arr_local") or ""),
                    str(row_d.get("schedule_detail") or ""),
                    str(row_d.get("total_duration_text") or ""),
                    str(row_d.get("layover_summary") or ""),
                    ccy_a,
                    p_orig_a,
                    tot_cny_a,
                    str(row_d.get("seller") or ""),
                    str(row_d.get("source") or ""),
                    str(row_d.get("verification_tier") or "DISCOVERED"),
                    str(row_d.get("status_note") or ""),
                    str(row_d.get("baggage_summary") or ""),
                    str(row_d.get("visa_note") or ""),
                    str(row_d.get("booking_url") or ""),
                    str(row_d.get("coverage_unit") or ""),
                ),
            )

        for raw_rec in search_archive_records or []:
            if isinstance(raw_rec, dict):
                _upsert_archive_row(raw_rec)

        # Always archive EVERY evaluated itinerary (keyless composed + Google Flights / Trip.com / Airline Direct / L3)
        # Clear any stale RANKED_TOP# labels from prior retries of this run_id before writing fresh ranks
        conn.execute(
            "UPDATE search_archive SET status_note = 'ELIGIBLE' WHERE run_id = ? AND record_key LIKE 'EVAL|%' AND status_note LIKE 'RANKED_TOP%'",
            (run_id,),
        )
        rank_by_qk = {_quote_key_for(r): int(r["rank"]) for r in ranked}
        for ev in evaluated:
            q_k = _quote_key_for(ev)
            ev_legs = ev.get("legs") or []
            ev_tks = ev.get("tickets") or []
            if not ev_legs or not ev_tks:
                continue
            desc_ev = describe_itinerary_structure(
                ev_legs, ev_tks, purchase_structure=str(ev.get("purchase_structure") or "")
            )
            l0_segs = ev_legs[0].get("segments") or []
            l_last_segs = ev_legs[-1].get("segments") or []
            orig_ev = str(l0_segs[0].get("dep_iata") or "").strip().upper() if l0_segs else ""
            dest_ev = str(l0_segs[-1].get("arr_iata") or "").strip().upper() if l0_segs else ""
            l2_dep_ev = str((ev_legs[1].get("segments") or [{}])[0].get("dep_iata") or "").strip().upper() if len(ev_legs) >= 2 else ""
            l_last_arr_ev = str(l_last_segs[-1].get("arr_iata") or "").strip().upper() if l_last_segs else ""
            is_true_open_jaw_ev = len(ev_legs) >= 2 and (dest_ev != l2_dep_ev or orig_ev != l_last_arr_ev)
            dep_ev = str(l0_segs[0].get("dep_local") or "") if l0_segs else ""
            arr_ev = str(l_last_segs[-1].get("arr_local") or "") if l_last_segs else ""
            fnos_ev: list[str] = []
            airlines_ev: list[str] = []
            total_stops_ev = 0
            for lg_e in ev_legs:
                lse = lg_e.get("segments") or []
                total_stops_ev += max(0, len(lse) - 1)
                for s_e in lse:
                    fn = str(s_e.get("operating_flight_no") or s_e.get("flight_no") or "").strip().upper()
                    if fn:
                        fnos_ev.append(fn)
                        al2 = "".join(ch for ch in fn if ch.isalnum())[:2]
                        if al2 and al2 not in airlines_ev:
                            airlines_ev.append(al2)
            sched_parts_ev: list[str] = []
            if desc_ev.get("outbound_detail_text"):
                sched_parts_ev.append("[L1] " + desc_ev["outbound_detail_text"].replace("\n", " | "))
            inb_txt_ev = desc_ev.get("inbound_detail_text") or desc_ev.get("return_detail_text") or ""
            if inb_txt_ev:
                sched_parts_ev.append("[L2] " + inb_txt_ev.replace("\n", " | "))
            if desc_ev.get("other_legs_detail_text"):
                sched_parts_ev.append("[L3+] " + desc_ev["other_legs_detail_text"].replace("\n", " | "))
            layover_items_ev = [
                str(s_en.get("layover_wait_text") or "").strip()
                for s_en in (desc_ev.get("segments_enriched") or [])
                if str(s_en.get("layover_wait_text") or "").strip()
                and "—" not in str(s_en.get("layover_wait_text") or "")
                and str(s_en.get("layover_wait_text") or "").strip() not in ("终点落地", "Final arrival")
            ]
            layover_ev = "; ".join(layover_items_ev) or "Direct"
            ccys_ev = [str(t.get("currency") or "CNY").strip().upper() for t in ev_tks]
            same_ccy_ev = len(set(ccys_ev)) == 1
            orig_p_ev = ""
            if same_ccy_ev:
                try:
                    orig_p_ev = str(
                        sum(Decimal(str(t.get("orig_sum") or t.get("price_orig") or "0")) for t in ev_tks).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                    )
                except (InvalidOperation, ValueError):
                    orig_p_ev = ""
            b_urls_ev = [str(t.get("booking_url") or t.get("url") or "").strip() for t in ev_tks if str(t.get("booking_url") or t.get("url") or "").strip()]
            tier_ev = str(ev.get("effective_tier") or "DISCOVERED").upper()
            p_struct_ev = str(ev.get("purchase_structure") or "SINGLE").upper()
            if q_k in rank_by_qk:
                st_note_ev = f"RANKED_TOP#{rank_by_qk[q_k]}"
            elif ev.get("eligible"):
                st_note_ev = "ELIGIBLE"
            elif ev.get("visa_alt_tag"):
                st_note_ev = f"VISA_ALT:{ev['visa_alt_tag']}"
            else:
                st_note_ev = f"ELIMINATED:{'; '.join(ev.get('elimination_reasons') or [])}"
            if tier_ev == "BOOKING_CHECKED":
                rec_type_ev = "L3_BOOKING_CHECKED"
            elif p_struct_ev == "DIY3":
                rec_type_ev = "SMART_DIY3"
            elif p_struct_ev == "DIY2":
                rec_type_ev = "OPEN_JAW" if is_true_open_jaw_ev else "SPLIT_RT"
            elif len(ev_legs) >= 2:
                rec_type_ev = "ROUND_TRIP"
            else:
                rec_type_ev = "ONE_WAY"
            dir_ev = "OPEN_JAW" if is_true_open_jaw_ev else ("ROUND_TRIP" if len(ev_legs) >= 2 else "OUTBOUND")
            tr_mins = int(ev.get("transit_minutes") or 0)
            dur_txt_ev = f"{tr_mins // 60}h{tr_mins % 60:02d}m" if tr_mins > 0 else ""
            raw_ev = ev.get("raw") or {}
            _upsert_archive_row(
                {
                    "record_key": f"EVAL|{q_k}",
                    "record_type": rec_type_ev,
                    "search_mode": eff_mode_arch,
                    "direction": dir_ev,
                    "origin_iata": orig_ev,
                    "dest_iata": dest_ev,
                    "route_overview": desc_ev.get("route_overview") or f"{orig_ev}->{dest_ev}",
                    "airlines": ",".join(airlines_ev),
                    "flight_nos": "+".join(fnos_ev),
                    "stops": total_stops_ev,
                    "dep_local": dep_ev,
                    "arr_local": arr_ev,
                    "schedule_detail": " // ".join(sched_parts_ev),
                    "total_duration_text": dur_txt_ev,
                    "layover_summary": layover_ev,
                    "currency": ccys_ev[0] if same_ccy_ev else "+".join(dict.fromkeys(ccys_ev)),
                    "price_orig": orig_p_ev,
                    "total_cny": str(ev.get("ticket_total_cny") or ""),
                    "seller": str(ev.get("seller_summary") or ""),
                    "source": str(raw_ev.get("provider") or ev.get("seller_summary") or ""),
                    "verification_tier": tier_ev,
                    "status_note": st_note_ev,
                    "baggage_summary": desc_ev.get("baggage_combined_text") or "",
                    "visa_note": str(ev.get("visa_note") or ""),
                    "booking_url": b_urls_ev[0] if b_urls_ev else "",
                    "coverage_unit": str(raw_ev.get("coverage_unit") or ""),
                }
            )
        for r_qk, r_rk in rank_by_qk.items():
            conn.execute(
                "UPDATE search_archive SET status_note = ? WHERE run_id = ? AND record_key = ?",
                (f"RANKED_TOP#{r_rk}", run_id, f"EVAL|{r_qk}"),
            )

        # 6. Persist due/skipped reminders inside the SAME ACID transaction (never lost if ingest fails!)
        for rem in reminders_to_record or []:
            status_r = str(rem["status"])
            conn.execute(
                """
                INSERT INTO reminders
                (task_key, anchor_date, threshold, reason, planned_utc, sent_utc, status, channel, delivery_ref, retry_state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_key, anchor_date, threshold) DO UPDATE SET
                    sent_utc = COALESCE(excluded.sent_utc, reminders.sent_utc),
                    status = CASE
                        WHEN reminders.status = 'SENT' THEN reminders.status
                        ELSE excluded.status
                    END,
                    delivery_ref = CASE
                        WHEN excluded.delivery_ref != '' THEN excluded.delivery_ref
                        ELSE reminders.delivery_ref
                    END
                """,
                (
                    task_key,
                    str(rem["anchor_date"]),
                    int(rem["threshold"]),
                    str(rem["reason"]),
                    str(rem.get("planned_utc") or norm_run_utc),
                    rem.get("sent_utc"),
                    status_r,
                    str(rem.get("channel") or "BRIEFING"),
                    str(rem.get("delivery_ref") or ""),
                    "NONE" if status_r in ("SENT", "SKIPPED_BY_LATER_THRESHOLD") else "PENDING_RETRY",
                ),
            )

        # 7. Count persisted flights & valid-scope quotes (excluding HARD_FILTER visa-only alt rows from quote count)
        persisted_new_flights = int(
            conn.execute("SELECT COUNT(*) FROM flight_records WHERE run_id = ? AND is_new = 1", (run_id,)).fetchone()[0]
        )
        persisted_quotes = int(
            conn.execute(
                "SELECT COUNT(*) FROM candidate_quotes WHERE run_id = ? AND NOT (eligible = 0 AND COALESCE(alt_tag, '') != '')",
                (run_id,),
            ).fetchone()[0]
        )
        excluded_visa_alt_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM candidate_quotes WHERE run_id = ? AND eligible = 0 AND COALESCE(alt_tag, '') != ''",
                (run_id,),
            ).fetchone()[0]
        )

        conn.execute(
            """
            INSERT INTO run_summary
            (run_id, attempt_id, task_key, is_manual, run_utc, beijing_time, days_remaining,
             conditions_key, price_basis, rank_mode, exec_status, fare_status, lowest_cny,
             booking_checked_lowest_cny, coverage_planned, coverage_completed, dual_intersection,
             new_flights_count, added_quotes_count, analytics_json, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                attempt_id = excluded.attempt_id,
                exec_status = excluded.exec_status,
                fare_status = excluded.fare_status,
                lowest_cny = excluded.lowest_cny,
                booking_checked_lowest_cny = excluded.booking_checked_lowest_cny,
                coverage_planned = excluded.coverage_planned,
                coverage_completed = excluded.coverage_completed,
                dual_intersection = excluded.dual_intersection,
                new_flights_count = excluded.new_flights_count,
                added_quotes_count = excluded.added_quotes_count,
                excel_filename = NULL,
                excel_verified = 0,
                analytics_json = excluded.analytics_json,
                notes = excluded.notes
            """,
            (
                run_id,
                attempt_id,
                task_key,
                1 if is_manual else 0,
                norm_run_utc,
                beijing_time,
                days_remaining,
                conditions_key,
                price_basis,
                rank_mode,
                exec_status,
                fare_status,
                lowest_cny,
                booking_checked_lowest,
                cov_planned,
                cov_completed,
                dual_intersection,
                persisted_new_flights,
                persisted_quotes,
                _compact_json(analytics),
                notes,
            ),
        )

        # 8. Refresh overview row (only overwrite latest pointer if this run is chronological latest)
        if anchor_date:
            rem_rows = conn.execute(
                "SELECT threshold, status FROM reminders WHERE task_key = ? AND anchor_date = ? ORDER BY threshold DESC",
                (task_key, anchor_date),
            ).fetchall()
        else:
            rem_rows = conn.execute(
                "SELECT threshold, status FROM reminders WHERE task_key = ? ORDER BY threshold DESC", (task_key,)
            ).fetchall()
        rem_summary = ", ".join(f"D≤{r['threshold']}:{r['status']}" for r in rem_rows) or "NONE"
        prev_ov = conn.execute("SELECT * FROM overview WHERE task_key = ?", (task_key,)).fetchone()
        is_latest_run = (prev_ov is None) or (not prev_ov["last_run_utc"]) or (norm_run_utc >= str(prev_ov["last_run_utc"]))
        last_success_utc = (
            norm_run_utc
            if (exec_status == "SUCCESS" and (prev_ov is None or not prev_ov["last_success_utc"] or norm_run_utc >= str(prev_ov["last_success_utc"])))
            else (prev_ov["last_success_utc"] if prev_ov else None)
        )

        if is_latest_run:
            conn.execute(
                """
                INSERT INTO overview
                (task_key, last_run_id, last_run_utc, last_success_utc, last_exec_status, last_fare_status,
                 latest_lowest_cny, latest_booking_checked_cny, latest_coverage_summary, reminders_summary,
                 latest_excel_path, latest_excel_verified_at, latest_cloud_sync_status, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_key) DO UPDATE SET
                    last_run_id = excluded.last_run_id,
                    last_run_utc = excluded.last_run_utc,
                    last_success_utc = excluded.last_success_utc,
                    last_exec_status = excluded.last_exec_status,
                    last_fare_status = excluded.last_fare_status,
                    latest_lowest_cny = excluded.latest_lowest_cny,
                    latest_booking_checked_cny = excluded.latest_booking_checked_cny,
                    latest_coverage_summary = excluded.latest_coverage_summary,
                    reminders_summary = excluded.reminders_summary,
                    latest_excel_path = NULL,
                    latest_excel_verified_at = NULL,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    task_key,
                    run_id,
                    norm_run_utc,
                    last_success_utc,
                    exec_status,
                    fare_status,
                    lowest_cny,
                    booking_checked_lowest,
                    f"{cov_completed}/{cov_planned} (双源交集 {dual_intersection})",
                    rem_summary,
                    None,
                    None,
                    prev_ov["latest_cloud_sync_status"] if prev_ov else "DISABLED",
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
        else:
            conn.execute(
                "UPDATE overview SET last_success_utc = ?, reminders_summary = ?, updated_at_utc = ? WHERE task_key = ?",
                (last_success_utc, rem_summary, datetime.now(timezone.utc).isoformat(timespec="seconds"), task_key),
            )

    return {
        "run_id": run_id,
        "attempt_id": attempt_id,
        "exec_status": exec_status,
        "fare_status": fare_status,
        "lowest_cny": lowest_cny,
        "booking_checked_lowest_cny": booking_checked_lowest,
        "new_flights_count": persisted_new_flights,
        "added_quotes_count": persisted_quotes,
        "excluded_visa_alt_count": excluded_visa_alt_count,
        "coverage_completed": cov_completed,
        "coverage_planned": cov_planned,
        "dual_intersection": dual_intersection,
    }
