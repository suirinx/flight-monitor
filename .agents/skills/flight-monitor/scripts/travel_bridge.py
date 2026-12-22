"""One-way sanitized exporter bridging purchased flights into sibling travel trip.json schema."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any

_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]")
_FLIGHT_SPLIT_RE = re.compile(r"^([A-Z0-9]{2})(\d+[A-Z]?)$")
_SENSITIVE_PATTERNS = re.compile(
    r"(pnr|ticket[_-]?no|passport|id[_-]?card|token|email|order[_-]?id|booking[_-]?ref|"
    r"[\w.+-]+@[\w-]+\.[\w.-]+|\b\d{3}-?\d{10}\b|"
    r"护照|身份证|证件号|订单号|票号|确认码|银行卡|手机号)",
    re.I,
)


def _split_carrier_and_num(flight_no: str) -> tuple[str, str]:
    clean = _NON_ALNUM_RE.sub("", flight_no or "").upper()
    if not clean:
        return "XX", "UNKNOWN"
    m = _FLIGHT_SPLIT_RE.match(clean)
    if m:
        return m.group(1), clean
    return clean[:2], clean


_LOCAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s,;\"'()<>]+|/(?:Users|home|root|var|tmp|mnt|Volumes)/[^\s,;\"'()<>]+)"
)
_INLINE_SECRET_RE = re.compile(
    r"(?:[\w.+-]+@[\w-]+\.[\w.-]+|\b\d{3}-?\d{10}\b|"
    r"(?:pnr|ticket[_-]?no|passport|id[_-]?card|token|order[_-]?id|booking[_-]?ref|"
    r"护照号?|身份证号?|证件号|订单号|票号|确认码|银行卡号?|手机号)\s*"
    r"(?:[:=：]\s*[A-Za-z0-9_.*-]{3,}|\s+(?=[A-Za-z0-9_.*-]*\d)[A-Za-z0-9_.*-]{4,}))",
    re.I,
)


def _sanitize_text(text: str) -> str:
    if not text:
        return ""
    if _SENSITIVE_PATTERNS.search(text):
        return ""
    return text.strip()


def sanitize_text(text: str) -> str:
    """Redact local file paths, emails, ticket numbers, and credential/PII tokens from outbound alert text."""
    if not text:
        return ""
    cleaned = _LOCAL_PATH_RE.sub("[REDACTED_PATH]", str(text))
    cleaned = _INLINE_SECRET_RE.sub("[REDACTED]", cleaned)
    return cleaned.strip()


def export_itinerary_for_travel(
    conn: sqlite3.Connection,
    *,
    itinerary_id: str,
    run_id: str | None = None,
    status: str = "booked",
) -> dict[str, Any]:
    """Export sanitized flights[] matching travel/templates/trip.schema.json (zero PNR/secrets)."""
    if run_id:
        row = conn.execute(
            """
            SELECT * FROM top_history
            WHERE run_id = ? AND itinerary_id = ?
            ORDER BY CASE WHEN rank_mode NOT IN ('ZERO_TRANSIT_TOP5', 'CHECKED_BAG_TOP5', 'CITY_BEST_TOP10') THEN 0 ELSE 1 END ASC,
                     rank_num ASC
            LIMIT 1
            """,
            (run_id, itinerary_id),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT th.* FROM top_history th
            LEFT JOIN run_summary rs ON rs.run_id = th.run_id
            WHERE th.itinerary_id = ?
            ORDER BY COALESCE(rs.run_utc, th.run_id) DESC,
                     CASE WHEN th.rank_mode NOT IN ('ZERO_TRANSIT_TOP5', 'CHECKED_BAG_TOP5', 'CITY_BEST_TOP10') THEN 0 ELSE 1 END ASC,
                     th.rank_num ASC
            LIMIT 1
            """,
            (itinerary_id,),
        ).fetchone()

    source_table = "top_history"
    if row is not None:
        legs = json.loads(row["legs_json"])
        tickets = json.loads(row["tickets_json"])
        src_run_id = str(row["run_id"])
        src_itinerary_id = str(row["itinerary_id"])
        verified_total_cny = row["total_cny"]
        effective_tier = row["effective_tier"]
    else:
        # Fallback to candidate_quotes for non-TOP5 / alternate-seller eligible purchases
        if run_id:
            cq_row = conn.execute(
                """
                SELECT * FROM candidate_quotes
                WHERE run_id = ? AND itinerary_id = ? AND COALESCE(raw_itinerary_json, '') != ''
                ORDER BY eligible DESC, CAST(COALESCE(ticket_total_cny, '9999999') AS REAL) ASC
                LIMIT 1
                """,
                (run_id, itinerary_id),
            ).fetchone()
        else:
            cq_row = conn.execute(
                """
                SELECT cq.* FROM candidate_quotes cq
                LEFT JOIN run_summary rs ON rs.run_id = cq.run_id
                WHERE cq.itinerary_id = ? AND COALESCE(cq.raw_itinerary_json, '') != ''
                ORDER BY COALESCE(rs.run_utc, cq.run_id) DESC, cq.eligible DESC,
                         CAST(COALESCE(cq.ticket_total_cny, '9999999') AS REAL) ASC
                LIMIT 1
                """,
                (itinerary_id,),
            ).fetchone()
        if cq_row is None:
            raise ValueError(f"Itinerary {itinerary_id!r} not found in top_history or candidate_quotes")
        raw_it = json.loads(cq_row["raw_itinerary_json"])
        legs = raw_it.get("legs") or []
        tickets = raw_it.get("tickets") or []
        src_run_id = str(cq_row["run_id"])
        src_itinerary_id = str(cq_row["itinerary_id"])
        verified_total_cny = cq_row["ticket_total_cny"]
        effective_tier = cq_row["effective_tier"]
        source_table = "candidate_quotes"

    from ranking_engine import assign_segments_to_tickets
    from time_gate import airport_tz

    # Map each flat segment index to its owning ticket deterministically (preserves per-ticket baggage on DIY2/DIY3)
    seg_to_ticket: dict[int, dict[str, Any]] = {}
    for tk, seg_idxs in zip(tickets, assign_segments_to_tickets(legs, tickets)):
        for si in seg_idxs:
            seg_to_ticket[si] = tk

    flights_out: list[dict[str, Any]] = []
    seq = 0
    for leg_idx, leg in enumerate(legs, start=1):
        for seg in leg.get("segments") or []:
            flat_idx = seq
            seq += 1
            tk = seg_to_ticket.get(flat_idx) or (tickets[0] if tickets else {})
            seg_bag = _sanitize_text(str(tk.get("baggage_summary") or ""))
            cabin_kg = tk.get("cabin_kg")

            raw_fno = str(seg.get("operating_flight_no") or seg.get("flight_no") or "")
            carrier, norm_fno = _split_carrier_and_num(raw_fno)
            dep_iata = str(seg["dep_iata"]).strip().upper()
            arr_iata = str(seg["arr_iata"]).strip().upper()
            dep_tz = seg.get("dep_tz") or airport_tz(dep_iata) or ""
            arr_tz = seg.get("arr_tz") or airport_tz(arr_iata) or ""

            item: dict[str, Any] = {
                "flight_id": f"fl-leg{leg_idx}-{seq}-{norm_fno.lower()}",
                "carrier": carrier,
                "flight_no": norm_fno,
                "dep_iata": dep_iata,
                "arr_iata": arr_iata,
                "dep_local": str(seg["dep_local"]),
                "dep_tz": dep_tz,
                "arr_local": str(seg["arr_local"]),
                "arr_tz": arr_tz,
                "status": status if status in ("planned", "booked", "changed", "cancelled") else "booked",
                "linked_quote_id": f"{src_run_id}:{src_itinerary_id}",
            }
            if seg.get("dep_terminal"):
                term = _sanitize_text(str(seg["dep_terminal"]))
                if term:
                    item["dep_terminal"] = term
            if seg.get("arr_terminal"):
                term = _sanitize_text(str(seg["arr_terminal"]))
                if term:
                    item["arr_terminal"] = term
            if seg_bag:
                item["baggage_summary"] = seg_bag
            if (
                isinstance(cabin_kg, (int, float))
                and not isinstance(cabin_kg, bool)
                and math.isfinite(float(cabin_kg))
                and cabin_kg > 0
            ):
                item["baggage"] = {"cabin_kg": float(cabin_kg)}
            flights_out.append(item)

    return {
        "schema_target": "../travel/templates/trip.schema.json#properties.flights",
        "source_table": source_table,
        "source_run_id": src_run_id,
        "source_itinerary_id": src_itinerary_id,
        "verified_total_cny": verified_total_cny,
        "effective_tier": effective_tier,
        "flights": flights_out,
    }
