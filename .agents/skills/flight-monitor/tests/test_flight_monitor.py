"""Comprehensive unit and end-to-end verification tests for Flight Monitor v1.0."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from openpyxl import load_workbook
import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from excel_exporter import CORE_SHEETS, export_and_verify_excel
from fx_engine import (
    FxRate,
    cny_identity_rate,
    convert_to_cny,
    decompose_price_and_fx_change,
    parse_boc_html,
    parse_cfets_json,
    parse_ecb_xml,
)
from ledger_db import (
    compute_history_analytics,
    connect_db,
    get_sent_reminder_thresholds,
    record_config_version,
    record_reminder,
    record_run_atomic,
    save_fx_snapshot,
)
from ranking_engine import evaluate_itinerary, plan_coverage_units, rank_itineraries
from time_gate import (
    compute_conditions_key,
    evaluate_schedule_gate,
    parse_dt_to_utc,
    validate_itinerary_windows,
)
from travel_bridge import export_itinerary_for_travel


def _sample_config() -> dict:
    return {
        "rules_version": "1.0-antigravity",
        "revision_date": "2026-12-20",
        "task_key": "sha-tyo-202705",
        "route_label": "上海⇄东京",
        "task_state": "ACTIVE",
        "mode": "MONITOR",
        "trip_type": "ROUND_TRIP",
        "legs": [
            {
                "origin": "SHA/PVG",
                "destination": "TYO",
                "departure_windows": [
                    {
                        "start": "2027-04-30T22:00:00",
                        "end": "2027-04-30T23:59:59",
                        "tz": "Asia/Shanghai",
                        "include_start": False,
                        "include_end": True,
                    },
                    {
                        "start": "2027-05-01T00:00:00",
                        "end": "2027-05-01T23:59:59",
                        "tz": "Asia/Shanghai",
                        "include_start": True,
                        "include_end": True,
                    },
                ],
                "arrival_window": None,
            },
            {
                "origin": "TYO",
                "destination": "SHA/PVG",
                "departure_windows": [
                    {
                        "start": "2027-05-04T18:00:00",
                        "end": "2027-05-05T06:00:00",
                        "tz": "Asia/Tokyo",
                        "include_start": False,
                        "include_end": True,
                    }
                ],
                "arrival_window": {
                    "start": None,
                    "end": "2027-05-05T09:00:00",
                    "tz": "Asia/Shanghai",
                    "include_start": True,
                    "include_end": False,
                },
            },
        ],
        "passengers": {"adults": 1, "children": 0, "infants": 0},
        "cabin": "ECONOMY",
        "baggage": "UNKNOWN",
        "visa_policy": "ANNOTATE_ONLY",
        "price_basis": "TICKET_TOTAL",
        "currency": "CNY",
        "rank_mode": "ITINERARY_TOP5",
        "coverage_mode": "SMART",
        "direct_airline_preference": {"highlight_if_diff_lte_cny": 100, "highlight_if_diff_lte_pct": 2.0},
        "airport_pool": {"airports": ["PVG", "SHA"], "mandatory": ["PVG"]},
        "schedule": {
            "tz": "Asia/Shanghai",
            "anchor_date": "2027-04-30",
            "anchor_tz": "Asia/Shanghai",
            "far": {"days_gt": 90, "active_slots": ["08:00"]},
            "near": {"days_lte": 90, "active_slots": ["00:00", "08:00", "16:00"]},
        },
        "alerts": {"days": [45, 30, 25], "once_per_threshold": True, "late": "MOST_URGENT_ONLY"},
    }


def _make_roundtrip_itinerary(
    itinerary_id: str,
    *,
    out_fno: str = "MU523",
    ret_fno: str = "MU524",
    dep_local_out: str = "2027-05-01T00:30:00",
    arr_local_out: str = "2027-05-01T04:30:00",
    dep_local_ret: str = "2027-05-04T19:00:00",
    arr_local_ret: str = "2027-05-04T21:30:00",
    seller: str = "Trip.com",
    seller_type: str = "OTA",
    price_orig: str | None = "2400",
    currency: str = "CNY",
    tier: str = "REFRESHED",
    evidence_path: str = "",
    coverage_unit: str = "Google_Flights|BASE|PVG|TYO|2027-05-01",
    dep_iata: str = "PVG",
    extra_ticket_missing: bool = False,
) -> dict:
    tickets = [
        {
            "seller": seller,
            "seller_type": seller_type,
            "fare_class": "ECONOMY_LIGHT",
            "currency": currency,
            "price_orig": price_orig,
            "mandatory_fee_orig": 0,
            "baggage_summary": "含 1 件 7kg 手提，不含托运",
            "cabin_kg": 7,
            "verification_tier": tier,
            "evidence_path": evidence_path,
            "booking_url": f"https://example.com/book/{itinerary_id}",
        }
    ]
    if extra_ticket_missing:
        tickets.append(
            {
                "seller": "Kiwi",
                "seller_type": "OTA",
                "currency": "CNY",
                "price_orig": None,
                "verification_tier": "DISCOVERED",
            }
        )
    return {
        "itinerary_id": itinerary_id,
        "coverage_unit": coverage_unit,
        "legs": [
            {
                "segments": [
                    {
                        "operating_flight_no": out_fno,
                        "dep_iata": dep_iata,
                        "arr_iata": "NRT",
                        "dep_local": dep_local_out,
                        "arr_local": arr_local_out,
                        "dep_tz": "Asia/Shanghai",
                        "arr_tz": "Asia/Tokyo",
                        "dep_terminal": "T1",
                        "arr_terminal": "T2",
                    }
                ]
            },
            {
                "segments": [
                    {
                        "operating_flight_no": ret_fno,
                        "dep_iata": "NRT",
                        "arr_iata": dep_iata,
                        "dep_local": dep_local_ret,
                        "arr_local": arr_local_ret,
                        "dep_tz": "Asia/Tokyo",
                        "arr_tz": "Asia/Shanghai",
                        "dep_terminal": "T2",
                        "arr_terminal": "T1",
                    }
                ]
            },
        ],
        "tickets": tickets,
    }


class TestTimeGateAndAlerts(unittest.TestCase):
    def test_strict_boundaries_and_multi_window(self) -> None:
        cfg = _sample_config()
        # Exact 22:00 on 04-30 MUST FAIL because "22:00 后" has include_start=False (strict >)
        it_exact_22 = _make_roundtrip_itinerary("it-22", dep_local_out="2027-04-30T22:00:00", arr_local_out="2027-05-01T02:00:00")
        ok, errs = validate_itinerary_windows([l["segments"] for l in it_exact_22["legs"]], cfg["legs"])
        self.assertFalse(ok)
        self.assertIn("DEP_WINDOW_OUT_OF_BOUNDS_LEG0", errs)

        # 22:01 on 04-30 passes
        it_2201 = _make_roundtrip_itinerary("it-2201", dep_local_out="2027-04-30T22:01:00", arr_local_out="2027-05-01T02:00:00")
        ok2, _ = validate_itinerary_windows([l["segments"] for l in it_2201["legs"]], cfg["legs"])
        self.assertTrue(ok2)

        # 00:30 early morning on 05-01 passes via second window
        it_sat_am = _make_roundtrip_itinerary("it-sat", dep_local_out="2027-05-01T00:30:00", arr_local_out="2027-05-01T04:30:00")
        ok3, _ = validate_itinerary_windows([l["segments"] for l in it_sat_am["legs"]], cfg["legs"])
        self.assertTrue(ok3)

        # Exact 09:00 arrival on 05-05 MUST FAIL because "09:00 前" has include_end=False (strict <)
        it_exact_09 = _make_roundtrip_itinerary("it-09", dep_local_ret="2027-05-05T05:30:00", arr_local_ret="2027-05-05T09:00:00")
        ok4, errs4 = validate_itinerary_windows([l["segments"] for l in it_exact_09["legs"]], cfg["legs"])
        self.assertFalse(ok4)
        self.assertIn("ARR_WINDOW_OUT_OF_BOUNDS_LEG1", errs4)

    def test_90_day_switch_and_45_30_25_alerts(self) -> None:
        cfg = _sample_config()  # anchor_date = 2027-04-30 Asia/Shanghai

        # D = 91 -> 2027-01-29 (Beijing 00:00 & 16:00 skipped; 08:00 runs)
        g_91_00 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-01-29T00:00:00", "Asia/Shanghai"))
        g_91_08 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-01-29T08:00:00", "Asia/Shanghai"))
        g_91_16 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-01-29T16:00:00", "Asia/Shanghai"))
        self.assertEqual(g_91_00["days_remaining"], 91)
        self.assertEqual(g_91_00["decision"], "SKIP_FAR_SLOT")
        self.assertEqual(g_91_08["decision"], "RUN")
        self.assertEqual(g_91_08["active_cadence"], "24H")
        self.assertEqual(g_91_16["decision"], "SKIP_FAR_SLOT")

        # D = 90 -> 2027-01-30 (all three 00/08/16 run!)
        for hr in ("00:00:00", "08:00:00", "16:00:00"):
            g_90 = evaluate_schedule_gate(cfg, parse_dt_to_utc(f"2027-01-30T{hr}", "Asia/Shanghai"))
            self.assertEqual(g_90["days_remaining"], 90)
            self.assertEqual(g_90["decision"], "RUN")
            self.assertEqual(g_90["active_cadence"], "8H")

        # D = 7 and D = 1 still 8H
        g_7 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-04-23T16:00:00", "Asia/Shanghai"))
        g_1 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-04-29T00:00:00", "Asia/Shanghai"))
        self.assertEqual(g_7["active_cadence"], "8H")
        self.assertEqual(g_1["active_cadence"], "8H")

        # D = 45, 30, 25 alert once and dedup on retry
        g_45 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-03-16T08:00:00", "Asia/Shanghai"), sent_thresholds=set())
        self.assertEqual(g_45["days_remaining"], 45)
        self.assertEqual(g_45["due_threshold"], 45)
        g_45_retry = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-03-16T16:00:00", "Asia/Shanghai"), sent_thresholds={45})
        self.assertIsNone(g_45_retry["due_threshold"])

        # First run at D = 24 -> ONLY sends 25, marks [45, 30] skipped!
        g_24 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-04-06T08:00:00", "Asia/Shanghai"), sent_thresholds=set())
        self.assertEqual(g_24["days_remaining"], 24)
        self.assertEqual(g_24["due_threshold"], 25)
        self.assertEqual(g_24["skipped_thresholds"], [45, 30])

        # Expired after 2027-05-02 -> STOPPED
        g_exp = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-05-02T00:00:00", "Asia/Shanghai"))
        self.assertEqual(g_exp["decision"], "STOPPED")
        self.assertEqual(g_exp["reason"], "ALL_OUTBOUND_WINDOWS_EXPIRED")


class TestFxAndPricing(unittest.TestCase):
    def test_ecb_cross_rate_pdf_example(self) -> None:
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
            <Cube><Cube time="2026-12-20">
                <Cube currency="CNY" rate="8.0"/>
                <Cube currency="HKD" rate="10.0"/>
                <Cube currency="USD" rate="1.1"/>
            </Cube></Cube>
        </gesmes:Envelope>"""
        rates = parse_ecb_xml(xml, {"HKD", "EUR", "USD"})
        rates["CNY"] = cny_identity_rate()
        cny_3000_hkd = convert_to_cny(Decimal("3000"), "HKD", rates)
        self.assertEqual(cny_3000_hkd, Decimal("2400"))
        self.assertLess(cny_3000_hkd, Decimal("2450"))

    def test_cfets_and_boc_per_100_parsing(self) -> None:
        cfets_raw = json.dumps(
            {
                "data": {"lastDate": "2026-12-20 09:15"},
                "records": [
                    {"vrtEName": "USD/CNY", "price": "7.2000"},
                    {"vrtEName": "100JPY/CNY", "price": "4.8000"},
                    {"vrtEName": "CNY/MYR", "price": "0.6250"},
                ],
            }
        ).encode("utf-8")
        res = parse_cfets_json(cfets_raw, {"USD", "JPY", "MYR"})
        self.assertEqual(res["USD"].rate_decimal(), Decimal("7.2"))
        self.assertEqual(res["JPY"].rate_decimal(), Decimal("0.048"))
        self.assertEqual(res["MYR"].rate_decimal(), Decimal("1.6"))

        boc_html = "<table><tr><td>港币</td><td>91.0</td><td>90.0</td><td>92.0</td><td>92.0</td><td>91.50</td><td>2026.12.20 10:00:00</td></tr></table>"
        boc_res = parse_boc_html(boc_html, {"HKD"})
        self.assertEqual(boc_res["HKD"].rate_decimal(), Decimal("0.915"))

    def test_price_and_fx_decomposition_identity(self) -> None:
        d = decompose_price_and_fx_change("3000", "0.80", "2900", "0.85")
        self.assertEqual(d["price_effect_cny"], Decimal("-80.00"))
        self.assertEqual(d["fx_effect_cny"], Decimal("145.00"))
        self.assertEqual(d["total_delta_cny"], Decimal("65.00"))

    def test_dedup_missing_fx_incomplete_diy_and_evidence_guard(self) -> None:
        cfg = _sample_config()
        fx = {
            "CNY": cny_identity_rate(),
            "HKD": FxRate("HKD", "0.8", "ECB", "https://ecb", "1", "EUR/CNY/HKD", "2026-12-20", "2026-12-20", "2026-12-20T00:00:00Z", "8/10", "8/10"),
        }
        with tempfile.TemporaryDirectory() as td:
            shot = Path(td) / "checkout.png"
            shot.write_bytes(b"fake-png")
            # Same flight MU523/MU524 from two sellers: OTA 3000 HKD (=2400 CNY) vs Direct Airline 2460 CNY
            it_ota = _make_roundtrip_itinerary("it-ota", seller="Trip.com", seller_type="OTA", price_orig="3000", currency="HKD", tier="BOOKING_CHECKED", evidence_path=str(shot))
            it_dir = _make_roundtrip_itinerary("it-dir", seller="东方航空官网", seller_type="DIRECT_AIRLINE", price_orig="2460", currency="CNY", tier="BOOKING_CHECKED", evidence_path="")  # missing screenshot -> downgraded!
            # Missing FX currency JPY -> must NOT enter ranking
            it_jpy = _make_roundtrip_itinerary("it-jpy", out_fno="JL876", ret_fno="JL875", price_orig="50000", currency="JPY")
            # Incomplete DIY2 -> must NOT enter ranking
            it_diy_bad = _make_roundtrip_itinerary("it-diy-bad", out_fno="NH920", ret_fno="NH919", price_orig="1000", currency="CNY", extra_ticket_missing=True)

            ev = [evaluate_itinerary(x, cfg, fx, require_booking_evidence=True) for x in (it_ota, it_dir, it_jpy, it_diy_bad)]
            ranked, all_ev = rank_itineraries(ev, cfg)

            # Same flight takes ONLY 1 slot!
            self.assertEqual(len(ranked), 1)
            self.assertEqual(ranked[0]["itinerary_id"], "it-ota")
            self.assertEqual(ranked[0]["ticket_total_cny"], "2400.00")
            self.assertEqual(ranked[0]["effective_tier"], "BOOKING_CHECKED")
            self.assertIn("官网直出", ranked[0]["direct_airline_note"])

            by_id = {x["itinerary_id"]: x for x in all_ev}
            self.assertEqual(by_id["it-dir"]["effective_tier"], "REFRESHED")
            self.assertFalse(by_id["it-jpy"]["eligible"])
            self.assertIn("MISSING_RELIABLE_FX_JPY", by_id["it-jpy"]["elimination_reasons"])
            self.assertFalse(by_id["it-diy-bad"]["eligible"])
            self.assertIn("INCOMPLETE_TICKET_PRICE_2", by_id["it-diy-bad"]["elimination_reasons"])

    def test_smart_coverage_ceil_rule(self) -> None:
        all_units = [f"U{i}" for i in range(1, 26)]  # 25 total
        completed = {"U1", "U2"}  # 23 remaining gaps
        plan = plan_coverage_units(all_units, completed, {"U1"}, remaining_runs_including_current=2, coverage_mode="SMART")
        self.assertEqual(plan["remaining_gaps_before_run"], 23)
        self.assertEqual(plan["min_gap_quota"], 12)  # ceil(23 / 2) = 12
        self.assertGreaterEqual(plan["gaps_scheduled"], 12)


class TestLedgerHistoryExcelAndTravelBridge(unittest.TestCase):
    def test_archive_idempotency_history_percentile_excel_and_bridge(self) -> None:
        cfg = _sample_config()
        ckey = compute_conditions_key(cfg)
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "ledger.sqlite"
            conn = connect_db(db_path)
            try:
                record_config_version(conn, task_key=cfg["task_key"], conditions_key=ckey, config=cfg, reason="INIT")

                # Seed 5 prior scheduled runs to test percentile & 7d/30d/all lows
                # Prior lows: 2300, 2400, 2500, 2600, 2500 (immediately preceding = 2500)
                prior_prices = ["2300", "2400", "2500", "2600", "2500"]
                for idx, pr in enumerate(prior_prices, start=1):
                    rid = f"sha-tyo-202705_202612{10 + idx:02d}T0000Z"
                    r_utc = f"2026-12-{10 + idx:02d}T00:00:00+00:00"
                    save_fx_snapshot(conn, rid, fx)
                    it_a = _make_roundtrip_itinerary(f"it-a-{idx}", price_orig=pr)
                    ev = [evaluate_itinerary(it_a, cfg, fx, require_booking_evidence=False)]
                    rk, ev = rank_itineraries(ev, cfg)
                    cov = [{"unit_key": "Google_Flights|BASE|PVG|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}]
                    an = compute_history_analytics(
                        conn,
                        run_id=rid,
                        run_utc=r_utc,
                        conditions_key=ckey,
                        price_basis="TICKET_TOTAL",
                        is_manual=False,
                        current_lowest_cny=Decimal(pr),
                        current_completed_units={"Google_Flights|BASE|PVG|TYO|2027-05-01"},
                        current_ranked=rk,
                        current_evaluated=ev,
                        current_fx=fx,
                    )
                    if idx < 5:
                        self.assertIsNone(an["percentile"])  # < 5 prior runs -> N/A
                    record_run_atomic(
                        conn,
                        run_id=rid,
                        task_key=cfg["task_key"],
                        is_manual=False,
                        run_utc=r_utc,
                        beijing_time=f"2026-12-{10 + idx:02d} 08:00",
                        days_remaining=140 - idx,
                        conditions_key=ckey,
                        price_basis="TICKET_TOTAL",
                        rank_mode="ITINERARY_TOP5",
                        ranked=rk,
                        evaluated=ev,
                        coverage_records=cov,
                        extra_unranked_flights=[],
                        analytics=an,
                    )

                # Now Round 6: price drops from 2500 -> 2400 (-100, -4.00%), dist from 2300 = +4.35%,
                # prior 5 runs = [2300, 2400, 2500, 2600, 2500] -> lower=1 (2300), equal=1 (2400) -> (1+0.5)/5*100 = 30.00%
                rid6 = "sha-tyo-202705_20261216T0000Z"
                r6_utc = "2026-12-16T00:00:00+00:00"
                save_fx_snapshot(conn, rid6, fx)
                it_a6 = _make_roundtrip_itinerary("it-a-6", price_orig="2400")
                ev6 = [evaluate_itinerary(it_a6, cfg, fx, require_booking_evidence=False)]
                rk6, ev6 = rank_itineraries(ev6, cfg)
                unranked_b = [
                    {
                        "operating_flight_no": "9C8987",
                        "dep_iata": "PVG",
                        "arr_iata": "NRT",
                        "dep_local": "2027-05-01T08:00:00",
                        "arr_local": "2027-05-01T12:00:00",
                        "dep_tz": "Asia/Shanghai",
                        "arr_tz": "Asia/Tokyo",
                        "source": "SpringAirlines",
                    }
                ]
                cov6 = [{"unit_key": "Google_Flights|BASE|PVG|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}]
                an6 = compute_history_analytics(
                    conn,
                    run_id=rid6,
                    run_utc=r6_utc,
                    conditions_key=ckey,
                    price_basis="TICKET_TOTAL",
                    is_manual=False,
                    current_lowest_cny=Decimal("2400"),
                    current_completed_units={"Google_Flights|BASE|PVG|TYO|2027-05-01"},
                    current_ranked=rk6,
                    current_evaluated=ev6,
                    current_fx=fx,
                )
                self.assertTrue(an6["mom_scope"]["comparable"])
                self.assertEqual(an6["mom_scope"]["delta_cny"], "-100.00")
                self.assertEqual(an6["mom_scope"]["delta_pct"], "-4.00")
                self.assertEqual(an6["dist_from_all_low_pct"], "4.35")
                self.assertEqual(an6["percentile"], "30.00")

                record_run_atomic(
                    conn,
                    run_id=rid6,
                    task_key=cfg["task_key"],
                    is_manual=False,
                    run_utc=r6_utc,
                    beijing_time="2026-12-16 08:00",
                    days_remaining=134,
                    conditions_key=ckey,
                    price_basis="TICKET_TOTAL",
                    rank_mode="ITINERARY_TOP5",
                    ranked=rk6,
                    evaluated=ev6,
                    coverage_records=cov6,
                    extra_unranked_flights=unranked_b,
                    analytics=an6,
                )
                count_before_retry = conn.execute("SELECT COUNT(*) FROM flight_records").fetchone()[0]
                # Retry same run_id -> attempt_id increments to 2, row count MUST stay identical!
                res_retry = record_run_atomic(
                    conn,
                    run_id=rid6,
                    task_key=cfg["task_key"],
                    is_manual=False,
                    run_utc=r6_utc,
                    beijing_time="2026-12-16 08:00",
                    days_remaining=134,
                    conditions_key=ckey,
                    price_basis="TICKET_TOTAL",
                    rank_mode="ITINERARY_TOP5",
                    ranked=rk6,
                    evaluated=ev6,
                    coverage_records=cov6,
                    extra_unranked_flights=unranked_b,
                    analytics=an6,
                )
                self.assertEqual(res_retry["attempt_id"], 2)
                count_after_retry = conn.execute("SELECT COUNT(*) FROM flight_records").fetchone()[0]
                self.assertEqual(count_before_retry, count_after_retry)
                # Confirm unranked flight B marked is_new=1 while flight A in rid6 marked is_new=0
                r6_flights = {
                    r["operating_flight_no"]: r["is_new"]
                    for r in conn.execute("SELECT operating_flight_no, is_new FROM flight_records WHERE run_id = ?", (rid6,)).fetchall()
                }
                self.assertEqual(r6_flights["MU523"], 0)
                self.assertEqual(r6_flights["9C8987"], 1)

                # Export and verify 11-sheet core Excel
                ex = export_and_verify_excel(
                    conn,
                    task_key=cfg["task_key"],
                    route_label="上海⇄东京",
                    exports_dir=root / "exports",
                    run_id=rid6,
                )
                self.assertTrue(ex["verified"], ex["verify_errors"])
                wb = load_workbook(ex["excel_path"])
                for sname in CORE_SHEETS:
                    self.assertIn(sname, wb.sheetnames)
                self.assertEqual(wb["航班记录"].max_row - 1, count_after_retry)
                wb.close()

                # Export for travel bridge
                bridge = export_itinerary_for_travel(conn, itinerary_id="it-a-6", run_id=rid6)
                self.assertEqual(len(bridge["flights"]), 2)
                self.assertEqual(bridge["flights"][0]["carrier"], "MU")
                self.assertEqual(bridge["flights"][0]["flight_no"], "MU523")
                self.assertEqual(bridge["flights"][0]["dep_tz"], "Asia/Shanghai")
                self.assertEqual(bridge["flights"][0]["baggage"]["cabin_kg"], 7.0)

                # Reminder atomic dedup
                record_reminder(conn, task_key=cfg["task_key"], anchor_date="2027-04-30", threshold=45, reason="D<=45", status="SENT", planned_utc=r6_utc, sent_utc=r6_utc)
                record_reminder(conn, task_key=cfg["task_key"], anchor_date="2027-04-30", threshold=45, reason="DUP", status="SENT", planned_utc=r6_utc, sent_utc=r6_utc)
                self.assertEqual(get_sent_reminder_thresholds(conn, cfg["task_key"], "2027-04-30"), {45})
                rem_rows = conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]
                self.assertEqual(rem_rows, 1)
            finally:
                conn.close()

    def test_section11_exact_two_round_three_row_check(self) -> None:
        """Exact Section 11 test: R1 flight A, R2 flight A unchanged + unranked B -> 3 rows, retry still 3 rows."""
        cfg = _sample_config()
        cfg["trip_type"] = "ONE_WAY"
        cfg["legs"] = [cfg["legs"][0]]
        ckey = compute_conditions_key(cfg)
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}

        def _oneway(iid: str, fno: str, price: str) -> dict:
            return {
                "itinerary_id": iid,
                "legs": [
                    {
                        "segments": [
                            {
                                "operating_flight_no": fno,
                                "dep_iata": "PVG",
                                "arr_iata": "NRT",
                                "dep_local": "2027-05-01T08:00:00",
                                "arr_local": "2027-05-01T12:00:00",
                                "dep_tz": "Asia/Shanghai",
                                "arr_tz": "Asia/Tokyo",
                            }
                        ]
                    }
                ],
                "tickets": [
                    {
                        "seller": "Google Flights",
                        "seller_type": "DIRECT_AIRLINE",
                        "currency": "CNY",
                        "price_orig": price,
                        "verification_tier": "DISCOVERED",
                    }
                ],
            }

        with tempfile.TemporaryDirectory() as td:
            conn = connect_db(Path(td) / "ledger.sqlite")
            try:
                it_a = _oneway("a1", "MU523", "1200")
                ev1 = [evaluate_itinerary(it_a, cfg, fx, require_booking_evidence=False)]
                rk1, ev1 = rank_itineraries(ev1, cfg)
                record_run_atomic(
                    conn, run_id="R1", task_key="t1", is_manual=False, run_utc="2026-12-19T00:00:00+00:00",
                    beijing_time="2026-12-19 08:00", days_remaining=132, conditions_key=ckey,
                    price_basis="TICKET_TOTAL", rank_mode="ITINERARY_TOP5", ranked=rk1, evaluated=ev1,
                    coverage_records=[], extra_unranked_flights=[], analytics={},
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM flight_records").fetchone()[0], 1)

                unranked_b = [
                    {
                        "operating_flight_no": "9C8987",
                        "dep_iata": "PVG",
                        "arr_iata": "NRT",
                        "dep_local": "2027-05-01T14:00:00",
                        "arr_local": "2027-05-01T18:00:00",
                        "dep_tz": "Asia/Shanghai",
                        "arr_tz": "Asia/Tokyo",
                    }
                ]
                for _attempt in range(2):
                    record_run_atomic(
                        conn, run_id="R2", task_key="t1", is_manual=False, run_utc="2026-12-20T00:00:00+00:00",
                        beijing_time="2026-12-20 08:00", days_remaining=131, conditions_key=ckey,
                        price_basis="TICKET_TOTAL", rank_mode="ITINERARY_TOP5", ranked=rk1, evaluated=ev1,
                        coverage_records=[], extra_unranked_flights=unranked_b, analytics={},
                    )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM flight_records").fetchone()[0], 3)
            finally:
                conn.close()


class TestCLISmoke(unittest.TestCase):
    def test_cli_doctor(self) -> None:
        cli = SCRIPTS_DIR / "flight_cli.py"
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(cli), "doctor"], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        self.assertEqual(out["status"], "OK")
        self.assertGreater(out["airports_loaded"], 300)

    def test_cli_full_pipeline_and_airport_top10_intersection(self) -> None:
        import os

        cli = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ)
            env["FLIGHT_MONITOR_DATA_DIR"] = str(root / "monitors")

            def _run(*args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), *args],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=True,
                )

            cfg = _sample_config()
            cfg["rank_mode"] = "AIRPORT_TOP10"
            cfg_file = root / "init_cfg.yaml"
            cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

            # 1. init
            r_init = json.loads(_run("init", "demo-route", "--config", str(cfg_file)).stdout)
            self.assertEqual(r_init["task_key"], "demo-route")

            # 2. gate
            r_gate = json.loads(_run("gate", "demo-route", "--now", "2027-02-01T00:00:00Z").stdout)
            self.assertEqual(r_gate["decision"], "RUN")
            rid1 = r_gate["run_id"]

            # 3. fx (offline json)
            fx_json = root / "fx.json"
            fx_json.write_text(
                json.dumps(
                    {
                        "HKD": {
                            "currency": "HKD",
                            "rate_to_cny": "0.9",
                            "source_name": "CFETS_CNY",
                            "source_url": "https://www.chinamoney.com.cn/chinese/bkccpr/",
                            "quote_unit": "1",
                            "quote_direction": "HKD/CNY",
                            "data_date": "2027-02-01",
                            "published_at": "2027-02-01 09:15",
                            "fetched_at_utc": "2027-02-01T00:00:00+00:00",
                            "conversion_path": "0.9",
                            "raw_value": "0.9",
                            "fallback_reason": "",
                        }
                    }
                ),
                encoding="utf-8",
            )
            _run("fx", "demo-route", "--run-id", rid1, "--offline-json", str(fx_json))

            # 4. plan-coverage
            r_cov = json.loads(_run("plan-coverage", "demo-route", "--remaining-runs", "2").stdout)
            self.assertGreaterEqual(len(r_cov["planned_units"]), 2)

            # 5. ingest Round 1 (two PVG flights + one SHA flight -> AIRPORT_TOP10 picks only 1 PVG + 1 SHA = 2!)
            p1 = root / "r1.json"
            p1.write_text(
                json.dumps(
                    {
                        "run_utc": "2027-02-01T00:00:00+00:00",
                        "itineraries": [
                            _make_roundtrip_itinerary("pvg-cheap", out_fno="MU523", ret_fno="MU524", dep_iata="PVG", price_orig="2000", coverage_unit="Google_Flights|BASE|PVG|TYO|2027-05-01"),
                            _make_roundtrip_itinerary("pvg-pricy", out_fno="JL876", ret_fno="JL875", dep_iata="PVG", price_orig="2500", coverage_unit="Google_Flights|BASE|PVG|TYO|2027-05-01"),
                            _make_roundtrip_itinerary("sha-only", out_fno="NH970", ret_fno="NH969", dep_iata="SHA", price_orig="2200", coverage_unit="Google_Flights|BASE|SHA|TYO|2027-05-01"),
                        ],
                        "coverage": [
                            {"unit_key": "Google_Flights|BASE|PVG|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"},
                            {"unit_key": "Google_Flights|BASE|SHA|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "SHA", "status": "PRICED"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            r_ing1 = json.loads(_run("ingest", "demo-route", "--run-id", rid1, "--input", str(p1)).stdout)
            self.assertEqual(r_ing1["ranked_count"], 2)

            # Round 2 with SHA blocked by CAPTCHA -> scope differs (MoM N/A) but intersection (PVG) comparable!
            rid2 = "demo-route_20270201T0800Z"
            _run("fx", "demo-route", "--run-id", rid2, "--offline-json", str(fx_json))
            p2 = root / "r2.json"
            p2.write_text(
                json.dumps(
                    {
                        "run_utc": "2027-02-01T08:00:00+00:00",
                        "itineraries": [
                            _make_roundtrip_itinerary("pvg-r2", out_fno="MU523", ret_fno="MU524", dep_iata="PVG", price_orig="1900", coverage_unit="Google_Flights|BASE|PVG|TYO|2027-05-01"),
                        ],
                        "coverage": [
                            {"unit_key": "Google_Flights|BASE|PVG|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"},
                            {"unit_key": "Google_Flights|BASE|SHA|TYO|2027-05-01", "source": "Google_Flights", "dep_iata": "SHA", "status": "BLOCKED_BY_CAPTCHA", "error_detail": "Turnstile challenge"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            r_ing2 = json.loads(_run("ingest", "demo-route", "--run-id", rid2, "--input", str(p2)).stdout)
            self.assertEqual(r_ing2["summary"]["exec_status"], "PARTIAL")
            self.assertFalse(r_ing2["analytics"]["mom_scope"]["comparable"])
            self.assertEqual(r_ing2["analytics"]["mom_scope"]["reason"], "COVERAGE_SCOPE_DIFFERS")
            self.assertTrue(r_ing2["analytics"]["mom_intersection"]["comparable"])
            self.assertEqual(r_ing2["analytics"]["mom_intersection"]["intersection_size"], 1)
            self.assertEqual(r_ing2["analytics"]["mom_intersection"]["delta_cny"], "-100.00")

            # 6. export-excel (verifies 机场TOP10历史 sheet too!)
            r_ex = json.loads(_run("export-excel", "demo-route", "--run-id", rid2).stdout)
            self.assertTrue(r_ex["verified"], r_ex["verify_errors"])
            self.assertIn("机场TOP10历史", r_ex["sheet_names"])

            # 7. render-brief
            brief = _run("render-brief", "demo-route", "--run-id", rid2).stdout
            self.assertIn("航班比价", brief)
            self.assertIn("File Preview", brief)

            # 8. export-for-travel
            tr = json.loads(_run("export-for-travel", "demo-route", "--itinerary-id", "pvg-r2", "--run-id", rid2).stdout)
            self.assertEqual(len(tr["flights"]), 2)
            self.assertEqual(tr["flights"][0]["dep_iata"], "PVG")

            # 9. sidecar-template
            sc = json.loads(_run("sidecar-template", "demo-route").stdout)
            self.assertEqual(sc["builtin"], "schedule")
            self.assertTrue(sc["args"][0].startswith("CRON_TZ=Asia/Shanghai"))
            self.assertIn("DISABLED", sc["_note_for_agent"])

    def test_v1_rev2_realworld_regression_fixes(self) -> None:
        """Regression suite for real-world E2E bugs found in Shanghai<->Europe Rounds 1-2."""
        cfg = _sample_config()
        cfg["visa_policy"] = "HARD_FILTER"
        cfg["excluded_transit_countries"] = ["US"]
        cfg["legs"][1]["departure_windows"] = [
            {
                "start": "2027-02-11T00:00:00",
                "end": "2027-02-14T00:00:00",
                "tz": "LOCAL",
                "include_start": True,
                "include_end": False,
            }
        ]
        cfg["legs"][0]["departure_windows"] = [
            {
                "start": "2027-02-05T00:00:00",
                "end": "2027-02-08T00:00:00",
                "tz": "Asia/Shanghai",
                "include_start": True,
                "include_end": False,
            }
        ]
        cfg["legs"][1]["arrival_window"] = {
            "start": None,
            "end": "2027-02-14T09:00:00",
            "tz": "Asia/Shanghai",
            "include_start": True,
            "include_end": False,
        }
        cfg["schedule"]["anchor_date"] = "2027-02-05"
        cfg["schedule"]["slot_granularity_minutes"] = 10

        # 1. Sub-hourly slot granularity prevents same-hour run_id collision
        g1 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2026-12-20T16:10:00", "Asia/Shanghai"))
        g2 = evaluate_schedule_gate(cfg, parse_dt_to_utc("2026-12-20T16:20:00", "Asia/Shanghai"))
        self.assertNotEqual(g1["run_id"], g2["run_id"])
        self.assertTrue(g1["run_id"].endswith("T0810Z"))
        self.assertTrue(g2["run_id"].endswith("T0820Z"))

        # 2. tz='LOCAL' allows IST (UTC+3) 00:30 local on Feb 11 (which is Feb 10 22:30 CET!)
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}
        it_ist = {
            "itinerary_id": "ist-local-ok",
            "visa_status": "OK",
            "legs": [
                {"segments": [{"operating_flight_no": "DV808", "dep_iata": "PVG", "arr_iata": "CIT", "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T11:00:00"},
                              {"operating_flight_no": "DV487", "dep_iata": "CIT", "arr_iata": "IST", "dep_local": "2027-02-05T15:10:00", "arr_local": "2027-02-05T18:40:00"}]},
                {"segments": [{"operating_flight_no": "TK26", "dep_iata": "IST", "arr_iata": "PVG", "dep_local": "2027-02-11T00:30:00", "arr_local": "2027-02-11T15:45:00"}]},
            ],
            "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "currency": "CNY", "price_orig": 7000, "verification_tier": "REFRESHED"}],
        }
        ev_ist = evaluate_itinerary(it_ist, cfg, fx, require_booking_evidence=False)
        self.assertTrue(ev_ist["eligible"], ev_ist["elimination_reasons"])
        self.assertEqual(ev_ist["seller_type_summary"], "OTA")  # NOT 'MIXED'!

        # 3. Auto excluded-country transit detection -> excluded from TOP5 & counts, keeps CNY + '如果有签证可备选'
        it_us_transit = {
            "itinerary_id": "us-transit-auto-excl",
            "visa_status": "OK",  # even if caller forgot to set VISA_REQUIRED, country=US triggers auto exclusion!
            "legs": [
                {"segments": [{"operating_flight_no": "MU587", "dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-05T11:30:00", "arr_local": "2027-02-05T13:30:00"},
                              {"operating_flight_no": "DL202", "dep_iata": "JFK", "arr_iata": "ATH", "dep_local": "2027-02-05T17:30:00", "arr_local": "2027-02-06T09:30:00"}]},
                {"segments": [{"operating_flight_no": "FM870", "dep_iata": "ATH", "arr_iata": "PVG", "dep_local": "2027-02-13T11:30:00", "arr_local": "2027-02-14T05:25:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 5993, "verification_tier": "DISCOVERED"}],
        }
        ev_us_excl = evaluate_itinerary(it_us_transit, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_us_excl["eligible"])
        self.assertTrue(ev_us_excl["excluded_by_visa_alt"])
        self.assertEqual(ev_us_excl["visa_alt_tag"], "如果有签证可备选")
        self.assertEqual(ev_us_excl["ticket_total_cny"], "5993.00")

        # 4. Automated impossible self-transfer guard (80m URC self-transfer rejected)
        it_tight = {
            "itinerary_id": "tight-self-xfer",
            "visa_status": "OK",
            "legs": [
                {"segments": [{"operating_flight_no": "FM9223", "dep_iata": "PVG", "arr_iata": "URC", "dep_local": "2027-02-06T19:00:00", "arr_local": "2027-02-07T00:40:00"},
                              {"operating_flight_no": "FS7962", "dep_iata": "URC", "arr_iata": "NQZ", "dep_local": "2027-02-07T02:00:00", "arr_local": "2027-02-07T01:50:00", "self_transfer": True}]},
                {"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13T11:30:00", "arr_local": "2027-02-14T05:25:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 5811, "verification_tier": "REFRESHED"}],
        }
        ev_tight = evaluate_itinerary(it_tight, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_tight["eligible"])
        self.assertTrue(any("TRANSFER_IMPOSSIBLE_SELF" in r for r in ev_tight["elimination_reasons"]))

        # 5. Non-TOP5 BOOKING_CHECKED still populates booking_checked_lowest_cny, and visa-excluded doesn't inflate counts
        with tempfile.TemporaryDirectory() as td:
            shot = Path(td) / "l3.png"
            shot.write_bytes(b"png")
            cands = [ev_us_excl]
            for i in range(6):
                it_ok = {
                    "itinerary_id": f"ok-{i}",
                    "visa_status": "OK",
                    "legs": [
                        {"segments": [{"operating_flight_no": f"MU10{i}", "dep_iata": "PVG", "arr_iata": "BCN", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                        {"segments": [{"operating_flight_no": f"MU20{i}", "dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-13T05:00:00"}]},
                    ],
                    "tickets": [{
                        "seller": "Trip.com",
                        "seller_type": "OTA",
                        "currency": "CNY",
                        "price_orig": 6000 + i * 200,
                        "verification_tier": "BOOKING_CHECKED" if i == 5 else "REFRESHED",
                        "evidence_path": str(shot) if i == 5 else "",
                    }],
                }
                cands.append(evaluate_itinerary(it_ok, cfg, fx, require_booking_evidence=True))
            rk, all_ev = rank_itineraries(cands, cfg)
            self.assertEqual(len(rk), 5)
            conn = connect_db(Path(td) / "ledger.sqlite")
            try:
                summ = record_run_atomic(
                    conn, run_id="R-REG", task_key="reg", is_manual=False,
                    run_utc="2026-12-20T08:00:00+00:00", beijing_time="2026-12-20 16:00",
                    days_remaining=47, conditions_key="abc", price_basis="TICKET_TOTAL",
                    rank_mode="ITINERARY_TOP5", ranked=rk, evaluated=all_ev,
                    coverage_records=[], extra_unranked_flights=[], analytics={},
                )
                self.assertEqual(summ["booking_checked_lowest_cny"], "7000.00")
                self.assertEqual(summ["added_quotes_count"], 6)  # Visa-excluded alt NOT counted!
                self.assertEqual(summ["excluded_visa_alt_count"], 1)
                self.assertEqual(summ["new_flights_count"], 12)  # Only 6 valid RT = 12 flights, visa-excluded alt not counted!
            finally:
                conn.close()

    def test_v1_rev3_tiered_visa_annotation_and_pricing_guards(self) -> None:
        """Verify ANNOTATE_ONLY default visa tags, SCHENGEN override, MCT 30s/whitespace/DIY guards & pricing safety."""
        cfg = _sample_config()
        cfg["visa_policy"] = "ANNOTATE_ONLY"
        cfg["user_visas"] = {"held": ["SCHENGEN"], "unsupported": ["US", "FR"]}
        cfg["legs"][0]["departure_windows"] = [
            {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ]
        cfg["legs"][1]["departure_windows"] = [
            {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
        ]
        cfg["legs"][1]["arrival_window"] = {
            "start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False
        }
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}

        # 1. Held SCHENGEN overrides unsupported FR -> PVG->CDG gets zero FR warning
        it_cdg = {
            "itinerary_id": "cdg-schengen-ok",
            "legs": [
                {"segments": [{"operating_flight_no": "MU553", "dep_iata": "PVG", "arr_iata": "CDG", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:30:00"}]},
                {"segments": [{"operating_flight_no": "MU554", "dep_iata": "CDG", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T06:00:00"}]},
            ],
            "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "currency": "CNY", "price_orig": 4800, "verification_tier": "REFRESHED"}],
        }
        ev_cdg = evaluate_itinerary(it_cdg, cfg, fx, require_booking_evidence=False)
        self.assertTrue(ev_cdg["eligible"], ev_cdg["elimination_reasons"])
        self.assertEqual(ev_cdg["visa_note"], "")

        # 2. ANNOTATE_ONLY keeps ultra-low transit-visa fare ranked + concise tag (and NO visa_alt_tag misclass)
        it_us_low = {
            "itinerary_id": "us-transit-ultra-low",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU-587", "dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-05T11:30:00", "arr_local": "2027-02-05T13:30:00"},
                    {"operating_flight_no": "AA66", "dep_iata": "JFK", "arr_iata": "BCN", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-06T08:00:00"},
                ]},
                {"segments": [{"operating_flight_no": "CA846", "dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-12T11:00:00", "arr_local": "2027-02-13T06:00:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 3200, "verification_tier": "REFRESHED"}],
        }
        ev_us = evaluate_itinerary(it_us_low, cfg, fx, require_booking_evidence=False)
        self.assertTrue(ev_us["eligible"])
        self.assertIn("⚠需美国签(JFK)", ev_us["visa_note"])
        self.assertEqual(ev_us["visa_alt_tag"], "")

        # 3. Automated transit visa checkpoints: London cross-airport, TPE, IST self, HAN self, ALG
        def _two_seg_out(s1_arr: str, s2_dep: str, self_xfer: bool = False) -> dict:
            return {
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "XX101", "dep_iata": "PVG", "arr_iata": s1_arr, "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "XX102", "dep_iata": s2_dep, "arr_iata": "BUD", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-05T22:00:00", "self_transfer": self_xfer},
                    ]},
                    {"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T05:30:00"}]},
                ],
                "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4500, "verification_tier": "REFRESHED"}],
            }

        self.assertIn("⚠伦敦跨机场需英签(LHR→STN)", evaluate_itinerary(_two_seg_out("LHR", "STN"), cfg, fx, require_booking_evidence=False)["visa_note"])
        self.assertIn("⚠核实经台转机规定(TPE)", evaluate_itinerary(_two_seg_out("TPE", "TPE"), cfg, fx, require_booking_evidence=False)["visa_note"])
        # Effective 2026-01-02 Turkey is 90-day visa-free for PRC ordinary passports -> IST self-transfer has ZERO visa warning!
        self.assertEqual(evaluate_itinerary(_two_seg_out("IST", "IST", True), cfg, fx, require_booking_evidence=False)["visa_note"], "")
        self.assertIn("⚠自转入境需越签(HAN)", evaluate_itinerary(_two_seg_out("HAN", "HAN", True), cfg, fx, require_booking_evidence=False)["visa_note"])
        self.assertIn("⚠核实阿尔及尔过境规定(ALG)", evaluate_itinerary(_two_seg_out("ALG", "ALG"), cfg, fx, require_booking_evidence=False)["visa_note"])

        # 4. SCHENGEN in unsupported flags Schengen airports cleanly
        cfg_nosch = dict(cfg)
        cfg_nosch["user_visas"] = {"held": [], "unsupported": ["SCHENGEN"]}
        ev_nosch = evaluate_itinerary(it_cdg, cfg_nosch, fx, require_booking_evidence=False)
        self.assertTrue(ev_nosch["eligible"])
        self.assertIn("⚠需申根签(CDG)", ev_nosch["visa_note"])

        # 5. Non-visa failure + excluded transit hit MUST NOT be tagged as visa-excluded alt (both ANNOTATE_ONLY and HARD_FILTER)
        it_bad_date_us = dict(it_us_low, itinerary_id="us-bad-date")
        it_bad_date_us["legs"] = [
            {"segments": [
                {"operating_flight_no": "MU587", "dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-01T11:30:00", "arr_local": "2027-02-01T13:30:00"},
                {"operating_flight_no": "AA66", "dep_iata": "JFK", "arr_iata": "BCN", "dep_local": "2027-02-01T18:00:00", "arr_local": "2027-02-02T08:00:00"},
            ]},
            it_us_low["legs"][1],
        ]
        ev_bad_ann = evaluate_itinerary(it_bad_date_us, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_bad_ann["eligible"])
        self.assertEqual(ev_bad_ann["visa_alt_tag"], "")
        cfg_hf = dict(cfg, visa_policy="HARD_FILTER", excluded_transit_countries=["US"])
        ev_bad_hf = evaluate_itinerary(it_bad_date_us, cfg_hf, fx, require_booking_evidence=False)
        self.assertFalse(ev_bad_hf["eligible"])
        self.assertFalse(ev_bad_hf["excluded_by_visa_alt"])
        self.assertEqual(ev_bad_hf["visa_alt_tag"], "")

        # 6. 30-second self-transfer & whitespace-padded IATA & implicit DIY ticket-boundary self-transfer
        it_30s = {
            "itinerary_id": "30s-self",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": " URC ", "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T10:00:00"},
                    {"operating_flight_no": "MU2", "dep_iata": " URC ", "arr_iata": "IST", "dep_local": "2027-02-05T10:00:30", "arr_local": "2027-02-05T15:00:00", "self_transfer": True},
                ]},
                it_cdg["legs"][1],
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4000, "verification_tier": "REFRESHED"}],
        }
        ev_30s = evaluate_itinerary(it_30s, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_30s["eligible"])
        self.assertTrue(any("TRANSFER_IMPOSSIBLE_SELF" in r for r in ev_30s["elimination_reasons"]))
        self.assertGreater(ev_30s["transit_minutes"], 0)

        # Implicit DIY ticket-boundary self-transfer (80m gap across Ticket 1 & Ticket 2, no self_transfer flag!)
        it_diy_80m = {
            "itinerary_id": "diy-80m",
            "risk_score": 0,
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "URC", "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T10:00:00"},
                    {"operating_flight_no": "TK2", "dep_iata": "URC", "arr_iata": "IST", "dep_local": "2027-02-05T11:20:00", "arr_local": "2027-02-05T16:00:00"},
                ]},
                it_cdg["legs"][1],
            ],
            "tickets": [
                {"seller": "Trip.com", "seller_type": "OTA", "currency": "CNY", "price_orig": 2000, "verification_tier": "REFRESHED", "segment_indices": [0]},
                {"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 2500, "verification_tier": "REFRESHED", "segment_indices": [1, 2]},
            ],
        }
        ev_diy_80m = evaluate_itinerary(it_diy_80m, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_diy_80m["eligible"])
        self.assertEqual(ev_diy_80m["risk_score"], 0)  # explicit risk_score=0 preserved!
        self.assertTrue(any("TRANSFER_IMPOSSIBLE_SELF" in r for r in ev_diy_80m["elimination_reasons"]))

        # 7. Negative/zero/Infinity price rejection, no baggage double-charge, relative evidence & directory guard, omitted itinerary_id hash uniqueness
        with tempfile.TemporaryDirectory() as td:
            cfg_ws = dict(cfg, workspace_dir=td)
            ev_dir = Path(td) / "evidence" / "R1"
            ev_dir.mkdir(parents=True)
            shot = ev_dir / "shot.png"
            shot.write_bytes(b"PNGDATA")

            it_bad_px = dict(it_cdg, itinerary_id="bad-px", tickets=[{"seller": "X", "seller_type": "OTA", "currency": "CNY", "price_orig": "-50", "verification_tier": "REFRESHED"}])
            self.assertFalse(evaluate_itinerary(it_bad_px, cfg_ws, fx)["eligible"])

            # Relative evidence_path works; directory path rejected!
            it_rel_ev = dict(it_cdg, itinerary_id="rel-ev", tickets=[{
                "seller": "Trip.com", "seller_type": "OTA", "currency": "CNY", "price_orig": 4800,
                "requested_baggage_fee_orig": 500, "requested_baggage_included": True,
                "verification_tier": "BOOKING_CHECKED", "evidence_path": "evidence/R1/shot.png",
            }])
            ev_rel = evaluate_itinerary(it_rel_ev, cfg_ws, fx, require_booking_evidence=True)
            self.assertEqual(ev_rel["effective_tier"], "BOOKING_CHECKED")
            self.assertEqual(ev_rel["ticket_total_cny"], "4800.00")  # NOT double-charged 5300!

            it_dir_ev = dict(it_cdg, itinerary_id="dir-ev", tickets=[{
                "seller": "Trip.com", "seller_type": "OTA", "currency": "CNY", "price_orig": 4800,
                "verification_tier": "BOOKING_CHECKED", "evidence_path": "evidence/R1",
            }])
            self.assertEqual(evaluate_itinerary(it_dir_ev, cfg_ws, fx, require_booking_evidence=True)["effective_tier"], "REFRESHED")

            # Missing extra currency -> unknown_extras (not assumed CNY)
            it_extra_noccy = dict(it_cdg, itinerary_id="no-ccy-extra", required_extras=[{"label": "AirportBus", "amount_orig": 50}])
            ev_noccy = evaluate_itinerary(it_extra_noccy, cfg_ws, fx, require_booking_evidence=False)
            self.assertFalse(ev_noccy["executable_complete"])
            self.assertTrue(any("MISSING_CURRENCY" in x for x in ev_noccy["unknown_extras"]))

            # Omitted itinerary_id for same flight at two times produces distinct IDs
            it_no_id_1 = dict(it_cdg)
            it_no_id_1.pop("itinerary_id")
            it_no_id_2 = json.loads(json.dumps(it_no_id_1))
            it_no_id_2["legs"][0]["segments"][0]["dep_local"] = "2027-02-05T14:00:00"
            it_no_id_2["legs"][0]["segments"][0]["arr_local"] = "2027-02-05T20:30:00"
            id1 = evaluate_itinerary(it_no_id_1, cfg_ws, fx, require_booking_evidence=False)["itinerary_id"]
            id2 = evaluate_itinerary(it_no_id_2, cfg_ws, fx, require_booking_evidence=False)["itinerary_id"]
            self.assertNotEqual(id1, id2)

        # 8. EXECUTABLE_TOTAL ranking basis
        cfg_exec = dict(cfg, price_basis="EXECUTABLE_TOTAL")
        it_cheap_high_extra = dict(it_cdg, itinerary_id="cheap-tkt", required_extras=[{"label": "Hotel", "amount_orig": 1000, "currency": "CNY"}])
        it_pricier_no_extra = dict(it_cdg, itinerary_id="pricy-tkt", legs=[
            {"segments": [{"operating_flight_no": "AF111", "dep_iata": "PVG", "arr_iata": "CDG", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:30:00"}]},
            it_cdg["legs"][1],
        ], tickets=[{"seller": "AF", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 5200, "verification_tier": "REFRESHED"}])
        rk_ex, _ = rank_itineraries([
            evaluate_itinerary(it_cheap_high_extra, cfg_exec, fx, require_booking_evidence=False),
            evaluate_itinerary(it_pricier_no_extra, cfg_exec, fx, require_booking_evidence=False),
        ], cfg_exec)
        self.assertEqual(rk_ex[0]["itinerary_id"], "pricy-tkt")  # 5200 < 5800 executable total!

    def test_v1_rev3_time_gate_cooldown_local_multi_tz_and_fx_safety(self) -> None:
        """Verify multi-TZ LOCAL anchor/expiry, PLANNED/PAUSED/COOLDOWN_SKIP, conditions_key parity & FX safety."""
        from fx_engine import _quantize_rate
        from time_gate import all_outbound_windows_expired, resolve_anchor

        # 1. Multi-TZ LOCAL resolve_anchor picks earliest UTC TZ (IST UTC+3 over LIS UTC+0)
        cfg_eu = _sample_config()
        cfg_eu["schedule"].pop("anchor_date", None)
        cfg_eu["schedule"].pop("anchor_tz", None)
        cfg_eu["airport_pool"] = {"airports": ["LIS", "FRA", "IST"], "mandatory": ["IST"]}
        cfg_eu["legs"][0]["origin"] = "EUROPE"
        cfg_eu["legs"][0]["departure_windows"] = [
            {"start": "2027-10-06T00:00:00", "end": "2027-10-06T23:59:59", "tz": "LOCAL", "include_start": True, "include_end": True}
        ]
        ad, atz = resolve_anchor(cfg_eu)
        self.assertEqual(ad.isoformat(), "2027-10-06")
        self.assertEqual(atz, "Europe/Istanbul")

        # Expiry uses westernmost origin TZ (at 2027-10-06T22:00Z, IST is already Oct 7 01:00, but LIS is still Oct 6 23:00 WEST -> NOT expired!)
        self.assertFalse(all_outbound_windows_expired(cfg_eu, parse_dt_to_utc("2027-10-06T22:00:00Z")))
        self.assertTrue(all_outbound_windows_expired(cfg_eu, parse_dt_to_utc("2027-10-07T00:00:01Z")))

        # 2. PLANNED / PAUSED / COOLDOWN_SKIP / alerts.days=[]
        cfg = _sample_config()
        cfg["task_state"] = "PLANNED"
        self.assertEqual(evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-02-01T00:00:00Z"))["decision"], "NOT_ACTIVE")
        cfg["task_state"] = "PAUSED"
        self.assertEqual(evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-02-01T00:00:00Z"))["decision"], "PAUSED")
        cfg["task_state"] = "ACTIVE"
        cfg["schedule"]["min_cooldown_minutes"] = 30
        last_run = parse_dt_to_utc("2027-02-01T00:00:00Z")
        g_cool = evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-02-01T00:15:00Z"), last_run_utc=last_run)
        self.assertEqual(g_cool["decision"], "COOLDOWN_SKIP")
        # Manual bypasses cooldown; >=30m passes cooldown
        self.assertEqual(evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-02-01T00:15:00Z"), manual=True, last_run_utc=last_run)["decision"], "RUN")
        self.assertEqual(evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-02-01T00:35:00Z"), last_run_utc=last_run)["decision"], "RUN")

        cfg["alerts"] = {"days": []}
        self.assertIsNone(evaluate_schedule_gate(cfg, parse_dt_to_utc("2027-04-06T08:00:00", "Asia/Shanghai"))["due_threshold"])

        # 3. conditions_key parity with user_visas.held under HARD_FILTER vs ANNOTATE_ONLY
        c_hf_no = dict(cfg, visa_policy="HARD_FILTER", excluded_transit_countries=["US"], user_visas={"held": [], "unsupported": ["US"]})
        c_hf_held = dict(cfg, visa_policy="HARD_FILTER", excluded_transit_countries=["US"], user_visas={"held": ["US"], "unsupported": ["US"]})
        self.assertNotEqual(compute_conditions_key(c_hf_no), compute_conditions_key(c_hf_held))
        c_ann_1 = dict(cfg, visa_policy="ANNOTATE_ONLY", excluded_transit_countries=[])
        c_ann_2 = dict(cfg, visa_policy="ANNOTATE_ONLY", excluded_transit_countries=["US"])
        self.assertEqual(compute_conditions_key(c_ann_1), compute_conditions_key(c_ann_2))

        # 4. FX safety: Infinity/0-unit rejected, no scientific notation, high-precision decomposition no AssertionError
        bad_cfets = json.dumps({
            "data": {"lastDate": "2026-12-20"},
            "records": [
                {"vrtEName": "USD/CNY", "price": "Infinity"},
                {"vrtEName": "0EUR/CNY", "price": "8.0"},
                {"vrtEName": "HKD/CNY", "price": "0.9000"},
            ],
        }).encode("utf-8")
        parsed_c = parse_cfets_json(bad_cfets, {"USD", "EUR", "HKD"})
        self.assertEqual(set(parsed_c.keys()), {"HKD"})
        self.assertEqual(_quantize_rate(Decimal("10")), "10")
        self.assertEqual(_quantize_rate(Decimal("0.0000001")), "0.0000001")
        decomp = decompose_price_and_fx_change("1234.567890123456789", "7.1234567890123456789", "1199.987654321098765", "7.2345678901234567891")
        self.assertIsNotNone(decomp["total_delta_cny"])

    def test_v1_rev3_lifecycle_cli_retry_brief_and_multi_ticket_bridge(self) -> None:
        """End-to-end CLI test for update/pause/resume/stop, partial retry, brief time-travel/refs, and DIY2 bridge."""
        import os

        cli = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ)
            env["FLIGHT_MONITOR_DATA_DIR"] = str(root / "monitors")

            def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), *args],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=check,
                )

            cfg = _sample_config()
            cfg["task_state"] = "PLANNED"
            cfg["cycle"] = {"id": "2027-02-01"}
            cfg_file = root / "cfg.yaml"
            cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

            # 1. init transitions PLANNED -> ACTIVE, populates switch_at, blocks duplicate without --force
            r_init = json.loads(_run("init", "life-test", "--config", str(cfg_file)).stdout)
            self.assertTrue(r_init["switch_at"])
            self.assertNotEqual(_run("init", "life-test", "--config", str(cfg_file), check=False).returncode, 0)

            # 2. update: ISO timestamp, list index, 16:00, Norway 'NO' stay exact strings; protected key rejected!
            r_upd = json.loads(
                _run(
                    "update", "life-test",
                    "--set", "schedule.stop_at=2027-05-02T00:00:00+08:00",
                    "--set", "legs.0.origin=PVG",
                    "--set", 'schedule.far.active_slots=["08:00","16:00"]',
                    "--set", 'user_visas.unsupported=["NO","CA"]',
                    "--reason", "TEST_SAFE_UPDATE",
                ).stdout
            )
            self.assertTrue(r_upd["conditions_changed"])
            saved_cfg = yaml.safe_load((root / "monitors/life-test/config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(saved_cfg["schedule"]["stop_at"], "2027-05-02T00:00:00+08:00")
            self.assertEqual(saved_cfg["legs"][0]["origin"], "PVG")
            self.assertEqual(saved_cfg["schedule"]["far"]["active_slots"], ["08:00", "16:00"])
            self.assertEqual(saved_cfg["user_visas"]["unsupported"], ["NO", "CA"])
            # Protected identity field must fail cleanly
            self.assertNotEqual(_run("update", "life-test", "--set", "task_key=hacked", check=False).returncode, 0)

            # 3. pause -> gate PAUSED -> resume -> gate RUN
            _run("pause", "life-test")
            self.assertEqual(json.loads(_run("gate", "life-test", "--now", "2027-02-01T00:00:00Z").stdout)["decision"], "PAUSED")
            _run("resume", "life-test")
            g_r1 = json.loads(_run("gate", "life-test", "--now", "2027-03-16T00:00:00Z").stdout)  # D=45 -> triggers 45d alert!
            self.assertEqual(g_r1["decision"], "RUN")
            self.assertEqual(g_r1["due_threshold"], 45)
            rid1 = g_r1["run_id"]

            # 4. Round 1 with DIY2 (2 legs x 2 segs, 2 tickets, NO segment_indices) + Airline_Direct quote + Excel sanitization
            fx_json = root / "fx.json"
            fx_json.write_text(json.dumps({
                "USD": {
                    "currency": "USD", "rate_to_cny": "7.0", "source_name": "CFETS_CNY",
                    "source_url": "https://cfets", "quote_unit": "1", "quote_direction": "USD/CNY",
                    "data_date": "2027-03-16", "published_at": "2027-03-16", "fetched_at_utc": "2027-03-16T00:00:00Z",
                    "conversion_path": "7.0", "raw_value": "7.0", "fallback_reason": "",
                }
            }), encoding="utf-8")
            _run("fx", "life-test", "--run-id", rid1, "--offline-json", str(fx_json))

            diy2_it = {
                "itinerary_id": "diy2-4seg",
                "coverage_unit": "Google_Flights|BASE|PVG|TYO|2027-05-01",
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "MU523", "dep_iata": "PVG", "arr_iata": "KIX", "dep_local": "2027-05-01T00:30:00", "arr_local": "2027-05-01T03:30:00", "dep_tz": "Asia/Shanghai", "arr_tz": "Asia/Tokyo"},
                        {"operating_flight_no": "NH99", "dep_iata": "KIX", "arr_iata": "NRT", "dep_local": "2027-05-01T06:30:00", "arr_local": "2027-05-01T08:00:00", "dep_tz": "Asia/Tokyo", "arr_tz": "Asia/Tokyo"},
                    ]},
                    {"segments": [
                        {"operating_flight_no": "JL10", "dep_iata": "NRT", "arr_iata": "ICN", "dep_local": "2027-05-04T19:00:00", "arr_local": "2027-05-04T21:30:00", "dep_tz": "Asia/Tokyo", "arr_tz": "Asia/Seoul"},
                        {"operating_flight_no": "OZ361", "dep_iata": "ICN", "arr_iata": "PVG", "dep_local": "2027-05-05T02:00:00", "arr_local": "2027-05-05T03:00:00", "dep_tz": "Asia/Seoul", "arr_tz": "Asia/Shanghai"},
                    ]},
                ],
                "tickets": [
                    {"seller": "ANA Direct", "seller_type": "DIRECT_AIRLINE", "currency": "USD", "price_orig": 200, "baggage_summary": "去程含23kg托运", "cabin_kg": 7, "verification_tier": "REFRESHED", "fare_class": "=CMD_FORMULA\x07"},
                    {"seller": "JAL Direct", "seller_type": "DIRECT_AIRLINE", "currency": "USD", "price_orig": 220, "baggage_summary": "返程含20kg托运", "cabin_kg": 10, "verification_tier": "REFRESHED", "fare_class": "护照号123456"},
                ],
            }
            p1 = root / "p1.json"
            p1.write_text(json.dumps({
                "run_utc": "2027-03-16T00:00:00+00:00",
                "itineraries": [diy2_it],
                "coverage": [
                    {"unit_key": "Google_Flights|BASE|PVG|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED", "cycle_id": "2027-02-01"},
                    {"unit_key": "Trip.com|BASE|PVG|TYO|2027-04-30", "source": "Trip.com", "dep_iata": "PVG", "status": "FAILED", "cycle_id": "2027-02-01", "error_detail": "timeout"},
                ],
            }), encoding="utf-8")
            _run("ingest", "life-test", "--run-id", rid1, "--input", str(p1))
            r_ex1 = json.loads(_run("export-excel", "life-test", "--run-id", rid1).stdout)
            self.assertTrue(r_ex1["verified"], r_ex1["verify_errors"])
            self.assertEqual(r_ex1["row_counts"]["分票明细"], 4)  # ALL 4 segments mapped across 2 tickets!

            # Verify travel_bridge per-ticket baggage & Chinese PII redaction
            br_out = json.loads(_run("export-for-travel", "life-test", "--itinerary-id", "diy2-4seg", "--run-id", rid1).stdout)
            self.assertEqual(len(br_out["flights"]), 4)
            self.assertEqual(br_out["flights"][0]["baggage_summary"], "去程含23kg托运")
            self.assertEqual(br_out["flights"][1]["baggage_summary"], "去程含23kg托运")
            self.assertEqual(br_out["flights"][2]["baggage_summary"], "返程含20kg托运")
            self.assertEqual(br_out["flights"][3]["baggage_summary"], "返程含20kg托运")

            # Partial retry on same rid1 adding Trip.com keeps diy2-4seg (¥2940) while adding Trip.com (¥3500)!
            p1_retry = root / "p1_retry.json"
            p1_retry.write_text(json.dumps({
                "run_utc": "2027-03-16T00:05:00+00:00",
                "itineraries": [
                    _make_roundtrip_itinerary("trip-r1-retry", out_fno="CA929", ret_fno="CA930", price_orig="3500", seller="Trip.com", coverage_unit="Trip.com|BASE|PVG|TYO|2027-04-30"),
                ],
                "coverage": [
                    {"unit_key": "Trip.com|BASE|PVG|TYO|2027-04-30", "source": "Trip.com", "dep_iata": "PVG", "status": "PRICED", "cycle_id": "2027-02-01"},
                ],
            }), encoding="utf-8")
            r_ing_retry = json.loads(_run("ingest", "life-test", "--run-id", rid1, "--input", str(p1_retry), "--partial-retry").stdout)
            self.assertEqual(r_ing_retry["summary"]["exec_status"], "SUCCESS")
            self.assertEqual(r_ing_retry["summary"]["lowest_cny"], "2940.00")  # Attempt 1 winner preserved!
            r_ex1_retry = json.loads(_run("export-excel", "life-test", "--run-id", rid1).stdout)
            self.assertTrue(r_ex1_retry["verified"])

            # 5. Round 2 (8h later, still D=45): Airline_Direct WAF blocked -> prior-round reference appears, reminder NOT repeated!
            rid2 = "life-test_20270316T0800Z"
            _run("fx", "life-test", "--run-id", rid2, "--offline-json", str(fx_json))
            p2 = root / "p2.json"
            p2.write_text(json.dumps({
                "run_utc": "2027-03-16T08:00:00+00:00",
                "itineraries": [
                    _make_roundtrip_itinerary("trip-r2", out_fno="CA929", ret_fno="CA930", price_orig="3400", seller="Trip.com", coverage_unit="Trip.com|BASE|PVG|TYO|2027-04-30"),
                ],
                "coverage": [
                    {"unit_key": "Trip.com|BASE|PVG|TYO|2027-04-30", "source": "Trip.com", "dep_iata": "PVG", "status": "PRICED", "cycle_id": "2027-02-01"},
                    {"unit_key": "Google_Flights|BASE|SHA|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "SHA", "status": "PRICED", "cycle_id": "2027-02-01"},
                    {"unit_key": "Airline_Direct|BASE|PVG|TYO|2027-04-30", "source": "Airline_Direct", "dep_iata": "PVG", "status": "BLOCKED_BY_WAF", "cycle_id": "2027-02-01", "error_detail": "HTTP 503"},
                ],
            }), encoding="utf-8")
            _run("ingest", "life-test", "--run-id", rid2, "--input", str(p2))
            r_ex2 = json.loads(_run("export-excel", "life-test", "--run-id", rid2).stdout)
            self.assertTrue(r_ex2["verified"])

            brief1 = _run("render-brief", "life-test", "--run-id", rid1).stdout
            brief2 = _run("render-brief", "life-test", "--run-id", rid2).stdout
            # Reminder fires ONLY on rid1, NOT duplicated on rid2!
            self.assertIn("【购票节点提醒】", brief1)
            self.assertNotIn("【购票节点提醒】", brief2)
            # Time-travel isolation: rid1 completed 2 units, rid2 completed 3 distinct units (SHA added)
            self.assertIn("24h累计 2/4", brief1)
            self.assertIn("24h累计 3/", brief2)
            # Round 1 attaches rid1's Excel, NOT rid2's Excel!
            self.assertIn(r_ex1_retry["filename"], brief1)
            self.assertIn(r_ex2["filename"], brief2)
            # Round 2 shows Airline_Direct prior-round read-only reference without polluting TOP1 (¥3400)!
            self.assertIn("受阻源前轮参考（不入本轮榜）", brief2)
            self.assertIn("Airline_Direct", brief2)
            self.assertIn("¥2940.00", brief2)
            self.assertIn("本轮已查最低 ¥3400.00", brief2)

            # 6. Auto-stop locking on expiry + first_stop_notice once + terminal state guard
            g_exp1 = json.loads(_run("gate", "life-test", "--now", "2027-05-03T00:00:00Z").stdout)
            self.assertEqual(g_exp1["decision"], "STOPPED")
            self.assertTrue(g_exp1["first_stop_notice"])
            g_exp2 = json.loads(_run("gate", "life-test", "--now", "2027-05-03T08:00:00Z").stdout)
            self.assertEqual(g_exp2["decision"], "STOPPED")
            self.assertFalse(g_exp2["first_stop_notice"])
            # Cannot resume from STOPPED without --force
            self.assertNotEqual(_run("resume", "life-test", check=False).returncode, 0)
            self.assertEqual(_run("resume", "life-test", "--force").returncode, 0)
            _run("stop", "life-test", "--reason", "DONE_ARCHIVE")

    def test_v1_rev4_round2_audit_regression_fixes(self) -> None:
        """Regression suite verifying all 10 Round 2 audit findings remain permanently fixed."""
        import os
        from ledger_db import get_prior_source_reference
        from time_gate import all_outbound_windows_expired, resolve_anchor

        # 1. tz=None in all_outbound_windows_expired & anchor_tz='LOCAL' in resolve_anchor & custom far.days_gt
        cfg_tz = _sample_config()
        cfg_tz["airport_pool"] = {"airports": ["LIS", "LHR"], "mandatory": ["LHR"]}
        cfg_tz["legs"][0]["origin"] = "EUROPE"
        cfg_tz["legs"][0]["departure_windows"] = [
            {"start": "2027-10-06T00:00:00", "end": "2027-10-06T23:59:59", "tz": None, "include_start": True, "include_end": True}
        ]
        # 2027-10-06T17:00Z = 18:00 London/Lisbon (6h left!) -> MUST NOT be expired!
        self.assertFalse(all_outbound_windows_expired(cfg_tz, parse_dt_to_utc("2027-10-06T17:00:00Z")))

        cfg_anc = dict(cfg_tz)
        cfg_anc["airport_pool"] = {"airports": ["LIS", "IST"], "mandatory": ["IST"]}
        cfg_anc["schedule"] = {
            "tz": "Asia/Shanghai",
            "anchor_date": "2027-05-01",
            "anchor_tz": "LOCAL",
            "far": {"days_gt": 60, "active_slots": ["08:00"]},
            "near": {"days_lte": 60, "active_slots": ["00:00", "08:00", "16:00"]},
        }
        _, resolved_tz = resolve_anchor(cfg_anc)
        self.assertEqual(resolved_tz, "Europe/Istanbul")
        g_60 = evaluate_schedule_gate(cfg_anc, parse_dt_to_utc("2027-02-15T00:00:00Z"))
        self.assertTrue(g_60["switch_at_local"].startswith("2027-03-02"), g_60["switch_at_local"])

        # 2. Full CLI check: partial-retry lossless raw_itinerary, stale Excel prevention, PowerShell unquoted list,
        #    selective anchor preservation, leading-space ' =' Excel sanitization, EXECUTABLE_TOTAL lowest_cny, Kiwi prefix match
        cli = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ)
            env["FLIGHT_MONITOR_DATA_DIR"] = str(root / "monitors")

            def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), *args],
                    capture_output=True, text=True, env=env, check=check,
                )

            cfg = _sample_config()
            cfg["price_basis"] = "EXECUTABLE_TOTAL"
            cfg["user_visas"] = {"held": [], "unsupported": ["CA"]}
            cfg["schedule"]["anchor_date"] = "2027-05-05"  # explicit custom anchor
            cfg_file = root / "cfg.yaml"
            cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
            _run("init", "r2-audit", "--config", str(cfg_file))

            # PowerShell unquoted list [SCHENGEN,JP] parses into a real list; bare str on list rejected; legs.0.origin keeps custom anchor!
            _run("update", "r2-audit", "--set", "user_visas.held=[SCHENGEN,JP]", "--set", "legs.0.origin=PVG", "--reason", "PS_LIST_AND_ANCHOR")
            saved_cfg = yaml.safe_load((root / "monitors/r2-audit/config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(saved_cfg["user_visas"]["held"], ["SCHENGEN", "JP"])
            self.assertEqual(saved_cfg["schedule"]["anchor_date"], "2027-05-05")
            self.assertNotEqual(_run("update", "r2-audit", "--set", "user_visas.held=NOT_A_LIST", check=False).returncode, 0)

            # Ingest R1 with required_extras + unknown_extras + visa_note + leading-space ' =' formula + Kiwi.com(...) seller
            rid1 = "r2-audit_20270201T0000Z"
            p1 = root / "p1.json"
            p1.write_text(json.dumps({
                "run_utc": "2027-02-01T00:00:00+00:00",
                "itineraries": [
                    {
                        "itinerary_id": "it-exec-1",
                        "coverage_unit": "Google_Flights|BASE|PVG|TYO|2027-04-30",
                        "required_extras": [
                            {"label": "Bus", "amount_orig": 200, "currency": "CNY"},
                            {"label": "Hotel", "amount_orig": None},
                        ],
                        "legs": [
                            {"segments": [
                                {"operating_flight_no": "AC26", "dep_iata": "PVG", "arr_iata": "YVR", "dep_local": "2027-05-01T10:00:00", "arr_local": "2027-05-01T05:30:00"},
                                {"operating_flight_no": "AC3", "dep_iata": "YVR", "arr_iata": "NRT", "dep_local": "2027-05-01T13:00:00", "arr_local": "2027-05-02T15:00:00"},
                            ]},
                            {"segments": [
                                {"operating_flight_no": "MU524", "dep_iata": "NRT", "arr_iata": "PVG", "dep_local": "2027-05-04T19:00:00", "arr_local": "2027-05-04T21:30:00"},
                            ]},
                        ],
                        "tickets": [{
                            "seller": "Kiwi.com(DIY2:AC+MU)", "seller_type": "OTA", "currency": "CNY",
                            "price_orig": 3000, "fare_class": " =approx 100", "verification_tier": "REFRESHED",
                        }],
                    },
                ],
                "coverage": [
                    {"unit_key": "Google_Flights|BASE|PVG|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"},
                    {"unit_key": "Trip.com|BASE|PVG|TYO|2027-04-30", "source": "Trip.com", "dep_iata": "PVG", "status": "FAILED"},
                ],
            }), encoding="utf-8")
            ing1 = json.loads(_run("ingest", "r2-audit", "--run-id", rid1, "--input", str(p1)).stdout)
            # EXECUTABLE_TOTAL uses 3000 + 200 = 3200.00!
            self.assertEqual(ing1["summary"]["lowest_cny"], "3200.00")

            # Export R1 Excel -> leading-space ' =' sanitized and passes verification!
            ex1 = json.loads(_run("export-excel", "r2-audit", "--run-id", rid1).stdout)
            self.assertTrue(ex1["verified"], ex1["verify_errors"])

            # Partial retry on rid1 -> MUST preserve coverage_unit, required_extras (3200.00), unknown_extras (['Hotel']),
            # NOT double visa_note, AND reset excel_verified so stale Attempt 1 Excel is NOT attached!
            p1_retry = root / "p1_retry.json"
            p1_retry.write_text(json.dumps({
                "run_utc": "2027-02-01T00:05:00+00:00",
                "itineraries": [
                    _make_roundtrip_itinerary("it-trip-high", out_fno="CA929", ret_fno="CA930", price_orig="4500", seller="Trip.com", coverage_unit="Trip.com|BASE|PVG|TYO|2027-04-30"),
                ],
                "coverage": [
                    {"unit_key": "Trip.com|BASE|PVG|TYO|2027-04-30", "source": "Trip.com", "dep_iata": "PVG", "status": "PRICED"},
                ],
            }), encoding="utf-8")
            _run("ingest", "r2-audit", "--run-id", rid1, "--input", str(p1_retry), "--partial-retry")
            conn = connect_db(root / "monitors/r2-audit/ledger.sqlite")
            try:
                th = conn.execute("SELECT * FROM top_history WHERE run_id = ? AND itinerary_id = 'it-exec-1'", (rid1,)).fetchone()
                cq = conn.execute("SELECT * FROM candidate_quotes WHERE run_id = ? AND itinerary_id = 'it-exec-1'", (rid1,)).fetchone()
                self.assertEqual(cq["coverage_unit"], "Google_Flights|BASE|PVG|TYO|2027-04-30")
                self.assertEqual(th["executable_known_cny"], "3200.00")
                self.assertEqual(json.loads(th["unknown_extras_json"]), ["Hotel"])
                self.assertEqual(th["visa_note"].count("⚠需加拿大签(YVR)"), 1)

                # Verify Kiwi prefix-anchored prior reference matches Kiwi.com(DIY2:...) even with empty coverage_unit!
                conn.execute("UPDATE candidate_quotes SET coverage_unit = '' WHERE run_id = ? AND itinerary_id = 'it-exec-1'", (rid1,))
                conn.commit()
                ckey_cur = compute_conditions_key(saved_cfg)
                refs = get_prior_source_reference(
                    conn, current_run_id="r2-audit_20270201T0800Z", current_run_utc="2027-02-01T08:00:00+00:00",
                    conditions_key=ckey_cur, price_basis="EXECUTABLE_TOTAL", blocked_sources=["Kiwi"],
                )
                self.assertEqual(len(refs), 1)
                self.assertEqual(refs[0]["lowest_cny"], "3200.00")
            finally:
                conn.close()

            # Before re-running export-excel after retry, render-brief MUST NOT attach stale Attempt 1 Excel!
            brief_stale = _run("render-brief", "r2-audit", "--run-id", rid1).stdout
            self.assertIn("尚未生成已核验 Excel", brief_stale)
            ex1_new = json.loads(_run("export-excel", "r2-audit", "--run-id", rid1).stdout)
            self.assertTrue(ex1_new["verified"])

            # Ingest R2 (before R2 export-excel) -> MUST NOT attach R1's Excel!
            rid2 = "r2-audit_20270201T0800Z"
            p2 = root / "p2.json"
            p2.write_text(json.dumps({
                "run_utc": "2027-02-01T08:00:00+00:00",
                "itineraries": [_make_roundtrip_itinerary("it-r2", price_orig="3800", coverage_unit="Google_Flights|BASE|PVG|TYO|2027-04-30")],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }), encoding="utf-8")
            _run("ingest", "r2-audit", "--run-id", rid2, "--input", str(p2))
            brief_r2_no_ex = _run("render-brief", "r2-audit", "--run-id", rid2).stdout
            self.assertIn("尚未生成已核验 Excel", brief_r2_no_ex)
            self.assertNotIn(ex1_new["filename"], brief_r2_no_ex)

    def test_v1_rev5_holistic_audit_fixes_and_p1_upgrades(self) -> None:
        """Verify all P0 anomalies and P1 upgrades from holistic release audit."""
        import os

        # 1. Asymmetric 5-seg 3-ticket DIY3 without segment_indices preserves 90m Cathay through-connection!
        cfg = _sample_config()
        cfg["legs"][0]["departure_windows"] = [
            {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ]
        cfg["legs"][1]["departure_windows"] = [
            {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
        ]
        cfg["legs"][1]["arrival_window"] = {
            "start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False
        }
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}
        it_diy3 = {
            "itinerary_id": "diy3-asym",
            "risk_score": "",  # empty string must NOT crash int('')!
            "legs": [
                {"segments": [
                    {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-07T17:30:00", "arr_local": "2027-02-07T20:30:00"},
                    {"operating_flight_no": "CX383", "dep_iata": "HKG", "arr_iata": "ZRH", "dep_local": "2027-02-07T22:00:00", "arr_local": "2027-02-08T06:00:00"},
                    {"operating_flight_no": "VY1229", "dep_iata": "ZRH", "arr_iata": "BCN", "dep_local": "2027-02-08T10:00:00", "arr_local": "2027-02-08T12:00:00", "self_transfer": True},
                ]},
                {"segments": [
                    {"operating_flight_no": "AH2015", "dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12T19:05:00", "arr_local": "2027-02-12T20:25:00"},
                    {"operating_flight_no": "AH3082", "dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13T08:00:00", "arr_local": "2027-02-14T04:00:00"},
                ]},
            ],
            "tickets": [
                {"seller": "Cathay", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 3000, "verification_tier": "REFRESHED"},
                {"seller": "Vueling", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 400, "verification_tier": "REFRESHED"},
                {"seller": "AirAlgerie", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 2800, "verification_tier": "REFRESHED"},
            ],
        }
        ev_diy3 = evaluate_itinerary(it_diy3, cfg, fx, require_booking_evidence=False)
        self.assertTrue(ev_diy3["eligible"], ev_diy3["elimination_reasons"])
        self.assertEqual(ev_diy3["risk_score"], 2)

        # Origin airport outside pool (NKG not in [PVG, SHA]) is rejected
        it_nkg = json.loads(json.dumps(it_diy3))
        it_nkg["legs"][0]["segments"][0]["dep_iata"] = "NKG"
        ev_nkg = evaluate_itinerary(it_nkg, cfg, fx, require_booking_evidence=False)
        self.assertFalse(ev_nkg["eligible"])
        self.assertIn("ORIGIN_OUTSIDE_AIRPORT_POOL:NKG", ev_nkg["elimination_reasons"])

        # 2. HARD_FILTER + SCHENGEN hash differentiation when held=['FR'] vs held=[]
        c_sch_none = dict(cfg, visa_policy="HARD_FILTER", user_visas={"held": [], "unsupported": ["SCHENGEN"]})
        c_sch_fr = dict(cfg, visa_policy="HARD_FILTER", user_visas={"held": ["FR"], "unsupported": ["SCHENGEN"]})
        self.assertNotEqual(compute_conditions_key(c_sch_none), compute_conditions_key(c_sch_fr))

        # 3. CLI tests: stateless `query`, `status`, `gate --dry-run`, `record-sync`, `price_triggers`,
        #    invalid `--run-id` rejection, cycle_id auto-rotation, numeric Excel cells + updated 附件名, non-TOP5 export-for-travel
        cli = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ)
            env["FLIGHT_MONITOR_DATA_DIR"] = str(root / "monitors")

            def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), *args],
                    capture_output=True, text=True, env=env, check=check,
                )

            # Stateless `query` creates ZERO monitors/ files!
            q_cfg = _sample_config()
            q_cfg_path = root / "q_cfg.yaml"
            q_cfg_path.write_text(yaml.safe_dump(q_cfg, allow_unicode=True), encoding="utf-8")
            q_in_path = root / "q_in.json"
            q_in_path.write_text(json.dumps({
                "run_utc": "2027-02-01T00:00:00+00:00",
                "itineraries": [_make_roundtrip_itinerary("q-1", price_orig="2100")],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }), encoding="utf-8")
            fx_json = root / "fx.json"
            fx_json.write_text(json.dumps({}), encoding="utf-8")
            q_out = _run("query", "--config", str(q_cfg_path), "--input", str(q_in_path), "--offline-fx", str(fx_json)).stdout
            self.assertIn("本次为单次查询，未建立定时任务与长期账本", q_out)
            self.assertFalse((root / "monitors").exists())

            # Init monitor with price_triggers and expired cycle deadline
            m_cfg = _sample_config()
            m_cfg["cycle"] = {"id": "2027-02-01", "deadline": "2027-02-02T00:00:00+08:00"}
            m_cfg["notification"] = {"price_triggers": [{"label": "超值目标价", "max_cny": 2500}]}
            m_cfg_path = root / "m_cfg.yaml"
            m_cfg_path.write_text(yaml.safe_dump(m_cfg, allow_unicode=True), encoding="utf-8")
            _run("init", "audit-mon", "--config", str(m_cfg_path))

            # Invalid --run-id with colon rejected cleanly
            self.assertNotEqual(_run("fx", "audit-mon", "--run-id", "bad:colon:id", "--offline-json", str(fx_json), check=False).returncode, 0)

            # gate --dry-run on expired date does NOT mutate config.yaml to STOPPED
            g_dry = json.loads(_run("gate", "audit-mon", "--now", "2027-05-05T00:00:00Z", "--dry-run").stdout)
            self.assertEqual(g_dry["decision"], "STOPPED")
            self.assertTrue(g_dry["dry_run"])
            self.assertEqual(yaml.safe_load((root / "monitors/audit-mon/config.yaml").read_text(encoding="utf-8"))["task_state"], "ACTIVE")

            # Ingest 6 itineraries (so #6 is outside TOP5) + check price_triggers + non-TOP5 export-for-travel!
            rid1 = "audit-mon_20270201T0000Z"
            its_6 = [
                _make_roundtrip_itinerary(f"it-rank-{i}", out_fno=f"MU50{i}", ret_fno=f"MU60{i}", price_orig=str(2000 + i * 200), coverage_unit="Google_Flights|BASE|PVG|TYO|2027-04-30")
                for i in range(1, 7)
            ]
            p1 = root / "p1.json"
            p1.write_text(json.dumps({
                "run_utc": "2027-02-01T00:00:00+00:00",
                "itineraries": its_6,
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|TYO|2027-04-30", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED", "cycle_id": "2027-02-01"}],
            }), encoding="utf-8")
            ing1 = json.loads(_run("ingest", "audit-mon", "--run-id", rid1, "--input", str(p1)).stdout)
            self.assertEqual(len(ing1["price_trigger_hits"]), 1)

            # plan-coverage on Day 2 (past cycle.deadline) auto-rotates to 2027-02-02 -> Day 1 unit NOT falsely marked done!
            cov_d2 = json.loads(_run("plan-coverage", "audit-mon", "--now", "2027-02-02T01:00:00Z", "--remaining-runs", "1").stdout)
            self.assertEqual(cov_d2["cycle_id"], "2027-02-02")
            self.assertEqual(cov_d2["remaining_gaps_before_run"], 4)

            # Non-TOP5 itinerary (#6) exports cleanly via export-for-travel!
            tr6 = json.loads(_run("export-for-travel", "audit-mon", "--itinerary-id", "it-rank-6", "--run-id", rid1).stdout)
            self.assertEqual(tr6["source_table"], "candidate_quotes")
            self.assertEqual(len(tr6["flights"]), 2)

            # record-sync + export-excel twice -> second workbook embeds NEW filename, numeric cells, relative path, 综合成本 column
            _run("record-sync", "audit-mon", "--run-id", rid1, "--status", "SYNCED")
            ex_a = json.loads(_run("export-excel", "audit-mon", "--run-id", rid1).stdout)
            ex_b = json.loads(_run("export-excel", "audit-mon", "--run-id", rid1, "--keep-latest", "1").stdout)
            self.assertTrue(ex_b["verified"], ex_b["verify_errors"])
            self.assertEqual(len(list((root / "monitors/audit-mon/exports").glob("*.xlsx"))), 1)
            wb = load_workbook(ex_b["excel_path"])
            try:
                self.assertEqual(wb["轮次汇总"]["S2"].value, ex_b["filename"])  # NEW filename, NOT ex_a!
                self.assertIsInstance(wb["TOP5历史"]["F2"].value, (int, float))  # Numeric cell!
                self.assertTrue(str(wb["总览"]["K2"].value).startswith("exports/"))  # Relative path!
                cq_headers = [c.value for c in wb["候选报价"][1]]
                self.assertIn("综合成本已知(CNY)", cq_headers)
            finally:
                wb.close()

            # status + render-brief checks (price_trigger banner, SYNCED, no ¥N/A)
            st = json.loads(_run("status", "audit-mon").stdout)
            self.assertEqual(st["total_runs"], 1)
            brief = _run("render-brief", "audit-mon", "--run-id", rid1).stdout
            self.assertIn("【目标价触发】", brief)
            self.assertIn("Sheets同步 SYNCED", brief)
            self.assertNotIn("¥N/A", brief)
            self.assertNotIn("¥暂无", brief)

    def test_v1_rev6_top10_specialty_boards_openjaw_and_readable_excel(self):
        """Verify ITINERARY_TOP10 default, ZERO_TRANSIT_TOP5 & CHECKED_BAG_TOP5, visa dedup/GB/KG, open-jaw composer & readable Excel."""
        from ranking_engine import (
            compose_open_jaw_itineraries,
            describe_itinerary_structure,
            has_checked_baggage_included,
            has_pending_transit_visa,
            rank_specialty_lists,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_png = root / "l3_sample.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\nfake-l3-png")
            usd_rate = FxRate("USD", "7.0", "TEST", "https://example.test", "1", "DIRECT", "2026-12-20", "2026-12-20", "2026-12-20T13:00:00Z", "DIRECT", "7.0")
            fx_snap = {"CNY": cny_identity_rate(), "USD": usd_rate}

            cfg = {
                "rules_version": "1.0-antigravity",
                "revision_date": "2026-12-20",
                "task_key": "eu-rev6-q",
                "route_label": "上海⇄欧洲测试",
                "mode": "QUERY",
                "legs": [
                    {
                        "origin": "PVG/SHA",
                        "destination": "EUROPE",
                        "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}],
                        "arrival_window": None,
                    },
                    {
                        "origin": "EUROPE",
                        "destination": "PVG/SHA",
                        "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "LOCAL", "include_start": True, "include_end": True}],
                        "arrival_window": {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                    },
                ],
                "passengers": {"adults": 1, "children": 0, "infants": 0},
                "cabin": "ECONOMY",
                "baggage": "UNKNOWN",
                "visa_policy": "HARD_FILTER",
                "user_visas": {"held": [], "unsupported": ["CA"]},
                "excluded_transit_countries": ["CA"],
                "price_basis": "TICKET_TOTAL",
                "currency": "CNY",
                # Omit rank_mode to verify default ITINERARY_TOP10
                "airport_pool": {"airports": ["PVG", "SHA"], "mandatory": ["PVG"]},
            }

            # 1. Verify compose_open_jaw_itineraries builds valid chronological pairs with explicit segment_indices
            out_ows = [
                {
                    "id": "cx-mad",
                    "segments": [
                        {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-07 17:30", "arr_local": "2027-02-07 20:35"},
                        {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08 12:40", "arr_local": "2027-02-08 20:30"},
                    ],
                    "ticket": {
                        "seller": "Cathay Pacific Direct", "seller_type": "DIRECT_AIRLINE",
                        "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2280",
                        "baggage_summary": "1×7kg手提 + 1×23kg免费托运", "evidence_path": str(ev_png),
                        "booking_url": "https://book.cathaypacific.com/test",
                    },
                },
                {
                    "id": "mf-lhr",
                    "segments": [
                        {"operating_flight_no": "MF8546", "dep_iata": "SHA", "arr_iata": "XMN", "dep_local": "2027-02-06 21:45", "arr_local": "2027-02-06 23:45"},
                        {"operating_flight_no": "MF821", "dep_iata": "XMN", "arr_iata": "LHR", "dep_local": "2027-02-07 09:30", "arr_local": "2027-02-07 14:10"},
                    ],
                    "ticket": {
                        "seller": "Booking.com", "seller_type": "OTA",
                        "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2268",
                        "baggage_summary": "1件免费手提，托运付费",
                        "booking_url": "https://www.google.com/travel/flights/test-lhr",
                    },
                },
            ]
            in_ows = [
                {
                    "id": "ah-bcn-trip",
                    "visa_note": "⚠核实阿尔及尔过境规定(ALG，Trip.com提示需提行李重挂)",
                    "segments": [
                        {"operating_flight_no": "AH2015", "dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12 19:05", "arr_local": "2027-02-12 20:25"},
                        {"operating_flight_no": "AH3082", "dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13 08:00", "arr_local": "2027-02-14 04:00"},
                    ],
                    "ticket": {
                        "seller": "Trip.com", "seller_type": "OTA",
                        "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2672",
                        "baggage_summary": "1×10kg手提 + 2×23kg免费托运", "evidence_path": str(ev_png),
                        "booking_url": "https://www.trip.com/flights/test-ah",
                    },
                },
                {
                    "id": "demu-prg",
                    "segments": [
                        {"operating_flight_no": "DE4481", "dep_iata": "PRG", "arr_iata": "FRA", "dep_local": "2027-02-11 08:00", "arr_local": "2027-02-11 09:05"},
                        {"operating_flight_no": "MU220", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11 13:35", "arr_local": "2027-02-12 07:25"},
                    ],
                    "ticket": {
                        "seller": "Kiwi.com", "seller_type": "OTA",
                        "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "3122.02",
                        "baggage_summary": "1×6kg手提(+¥794加20kg托运)", "evidence_path": str(ev_png),
                        "booking_url": "https://www.kiwi.com/test-prg",
                    },
                },
            ]
            composed = compose_open_jaw_itineraries(out_ows, in_ows)
            self.assertEqual(len(composed), 4)
            self.assertEqual(composed[0]["tickets"][0]["segment_indices"], [0, 1])
            self.assertEqual(composed[0]["tickets"][1]["segment_indices"], [2, 3])

            # Add bare-fare cheaper OTA on SAME flight set as cx-mad__ah-bcn-trip (¥4811 vs ¥4952 w/ checked bags!)
            bare_same_flight = {
                "itinerary_id": "bare-mad-bcn-ota",
                "purchase_structure": "DIY2",
                "visa_status": "OK",
                "legs": composed[0]["legs"],
                "tickets": [
                    {"seller": "BudgetAir", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2244", "baggage_summary": "仅手提，托运付费", "booking_url": "https://budget.example/1", "segment_indices": [0, 1]},
                    {"seller": "SmartFares", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2567", "baggage_summary": "托运需核实OTA口径", "booking_url": "https://smart.example/2", "segment_indices": [2, 3]},
                ],
            }
            # Add a KG (BSZ) self-transfer itinerary, plus 8 clean itineraries to exceed TOP10, plus 1 Canada-transit alt
            kg_self = {
                "itinerary_id": "kg-bsz-self",
                "purchase_structure": "DIY2",
                "visa_status": "OK",
                "legs": [
                    {"segments": [{"operating_flight_no": "CA935", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05 11:05", "arr_local": "2027-02-05 16:35"}]},
                    {"segments": [
                        {"operating_flight_no": "VF279", "dep_iata": "FRA", "arr_iata": "BSZ", "dep_local": "2027-02-11 20:50", "arr_local": "2027-02-12 05:05"},
                        {"operating_flight_no": "CZ6006", "dep_iata": "BSZ", "arr_iata": "PVG", "dep_local": "2027-02-12 09:50", "arr_local": "2027-02-12 20:15", "self_transfer": True},
                    ]},
                ],
                "tickets": [
                    {"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "5700", "baggage_summary": "仅随身小包", "booking_url": "https://kiwi.example/kg", "segment_indices": [0, 1, 2]},
                ],
            }
            clean_extras = [
                {
                    "itinerary_id": f"clean-single-{i}",
                    "purchase_structure": "SINGLE",
                    "visa_status": "OK",
                    "legs": [
                        {"segments": [{"operating_flight_no": f"CZ60{i:02d}", "dep_iata": "SHA", "arr_iata": "FRA", "dep_local": f"2027-02-05 0{i % 9 + 1}:00", "arr_local": f"2027-02-05 1{i % 9 + 1}:30"}]},
                        {"segments": [{"operating_flight_no": f"CZ61{i:02d}", "dep_iata": "AMS", "arr_iata": "SHA", "dep_local": "2027-02-11 20:00", "arr_local": "2027-02-12 13:00"}]},
                    ],
                    "tickets": [
                        {"seller": "China Southern Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": str(5800 + i * 100), "baggage_summary": "全程含1×23kg免费托运", "evidence_path": str(ev_png), "booking_url": f"https://csair.example/{i}", "segment_indices": [0, 1]},
                    ],
                }
                for i in range(1, 9)
            ]
            ca_alt = {
                "itinerary_id": "ca-yvr-alt",
                "purchase_structure": "SINGLE",
                "visa_status": "VISA_REQUIRED",
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "AC26", "dep_iata": "PVG", "arr_iata": "YVR", "dep_local": "2027-02-05 16:00", "arr_local": "2027-02-05 10:30"},
                        {"operating_flight_no": "AC844", "dep_iata": "YVR", "arr_iata": "FRA", "dep_local": "2027-02-05 16:00", "arr_local": "2027-02-06 10:30"},
                    ]},
                    {"segments": [
                        {"operating_flight_no": "AC845", "dep_iata": "FRA", "arr_iata": "YVR", "dep_local": "2027-02-12 10:00", "arr_local": "2027-02-12 11:30"},
                        {"operating_flight_no": "AC25", "dep_iata": "YVR", "arr_iata": "PVG", "dep_local": "2027-02-12 14:30", "arr_local": "2027-02-13 18:30"},
                    ]},
                ],
                "tickets": [
                    {"seller": "Trip.com (Air Canada)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "6578", "baggage_summary": "1×23kg免费托运", "booking_url": "https://trip.example/ac", "segment_indices": [0, 1, 2, 3]},
                ],
            }

            all_raw = composed + [bare_same_flight, kg_self, ca_alt] + clean_extras
            ev_all = [evaluate_itinerary(it, cfg, fx_snap) for it in all_raw]
            by_id = {e["itinerary_id"]: e for e in ev_all}

            # Verify smart ALG dedup (only 1 ALG warning, not duplicated!)
            alg_it = by_id["oj-cx-mad__ah-bcn-trip"]
            self.assertEqual(sum(1 for w in alg_it["visa_warnings"] if "ALG" in w), 1)
            self.assertIn("Trip.com提示需提行李重挂", alg_it["visa_note"])
            self.assertTrue(has_pending_transit_visa(alg_it))
            self.assertTrue(has_checked_baggage_included(alg_it))

            # Verify UK destination auto-warning & KG (BSZ) self-transfer auto-warning
            lhr_it = by_id["oj-mf-lhr__demu-prg"]
            self.assertIn("⚠需英国签证(LHR入境)", lhr_it["visa_note"])
            self.assertTrue(has_pending_transit_visa(lhr_it))
            self.assertIn("⚠自转入境需吉尔吉斯斯坦签(BSZ)", by_id["kg-bsz-self"]["visa_note"])
            self.assertTrue(has_pending_transit_visa(by_id["kg-bsz-self"]))
            self.assertFalse(has_checked_baggage_included(by_id["oj-cx-mad__demu-prg"]))  # PRG leg only has paid add-on hint!

            # Verify ITINERARY_TOP10 default + L3 same-flight highlight + specialty TOP5 boards!
            ranked, _ = rank_itineraries(ev_all, cfg)
            self.assertEqual(len(ranked), 10)  # Default TOP10!
            self.assertEqual(ranked[0]["itinerary_id"], "bare-mad-bcn-ota")  # ¥4811
            self.assertIn("同程L3已核 ¥4952.00", ranked[0]["direct_airline_note"])

            spec = rank_specialty_lists(ev_all, cfg, top_n=5)
            self.assertEqual(len(spec["ZERO_TRANSIT_TOP5"]), 5)
            self.assertTrue(all(not has_pending_transit_visa(x) for x in spec["ZERO_TRANSIT_TOP5"]))
            self.assertEqual(spec["ZERO_TRANSIT_TOP5"][0]["itinerary_id"], "oj-cx-mad__demu-prg")  # ¥5402.02!
            self.assertEqual(len(spec["CHECKED_BAG_TOP5"]), 5)
            self.assertTrue(all(has_checked_baggage_included(x) for x in spec["CHECKED_BAG_TOP5"]))
            # Checked-bag #1 MUST surface ¥4952 even though ¥4811 won main board on the same flight_set_key!
            self.assertEqual(spec["CHECKED_BAG_TOP5"][0]["itinerary_id"], "oj-cx-mad__ah-bcn-trip")

            # Verify human-readable structure formatter
            desc = describe_itinerary_structure(alg_it["legs"], alg_it["tickets"], purchase_structure="DIY2")
            self.assertIn("开口程", desc["route_overview"])
            self.assertIn("2张单独出票", desc["ticket_structure_summary"])
            self.assertIn("航程3h05m", desc["outbound_detail_text"])
            self.assertIn("HKG同票中转等待 16h05m", desc["outbound_detail_text"])

            # End-to-end CLI `query` test with --export-excel-dir verifying 精选方案速览, 任务配置(1 row!), hyperlinks & brief
            cfg_p = root / "q_cfg.yaml"
            in_p = root / "q_in.json"
            fx_p = root / "q_fx.json"
            ex_dir = root / "exports"
            cfg_p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps({"USD": usd_rate.to_dict()}), encoding="utf-8")
            in_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-20T13:30:00Z",
                        "outbound_oneways": out_ows,
                        "inbound_oneways": in_ows,
                        "itineraries": [bare_same_flight, kg_self, ca_alt] + clean_extras,
                        "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            cli_path = SCRIPTS_DIR / "flight_cli.py"
            res = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(in_p), "--offline-fx", str(fx_p), "--export-excel-dir", str(ex_dir)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertIn("TOP10", res.stdout)
            self.assertIn("【专题 · 零待核过境签最优 TOP5】", res.stdout)
            self.assertIn("【专题 · 含托运行李最优 TOP5】", res.stdout)
            xlsx_files = list(ex_dir.glob("*.xlsx"))
            self.assertEqual(len(xlsx_files), 1)
            wb = load_workbook(xlsx_files[0])
            try:
                self.assertEqual(wb.sheetnames[0], "精选方案速览")
                self.assertIn("TOP10历史", wb.sheetnames)
                self.assertIn("专题TOP5历史", wb.sheetnames)
                self.assertEqual(wb["任务配置"].max_row - 1, 1)  # One-shot QUERY now records config!
                # Verify clickable hyperlink in 分票明细 col W (23)
                self.assertIsNotNone(wb["分票明细"]["W2"].hyperlink)
                self.assertIn("航程", str(wb["精选方案速览"]["H2"].value))
                # Verify 精选方案速览 contains all 5 sections (incl. zero-omission 分机场最优速览TOP10)
                groups = {wb["精选方案速览"].cell(r, 1).value for r in range(2, wb["精选方案速览"].max_row + 1)}
                self.assertEqual(groups, {"主榜TOP10", "零待核过境签最优TOP5", "含托运行李最优TOP5", "分机场最优速览TOP10", "签证剔除备选(有签可备选)"})
            finally:
                wb.close()

    def test_v1_rev7_global_199_visa_engine_and_workflow_audit_fixes(self) -> None:
        """Verify 199-country PRC passport visa DB, default-closed fallback, baggage regex, Kiwi non-through label, partial-retry specialty preservation, and rank-ordered 分票明细."""
        from ranking_engine import (
            country_visa_policy,
            describe_itinerary_structure,
            has_pending_transit_visa,
            is_visa_free_for_airport,
            load_visa_policy,
            ticket_has_checked_baggage,
        )
        from time_gate import load_airports

        # 1. Verify 199-country visa DB completeness & 100% airports.min.json country coverage
        vdb = load_visa_policy()
        countries = vdb["countries"]
        self.assertGreaterEqual(len(countries), 199)
        self.assertEqual(sum(1 for v in countries.values() if v.get("schengen")), 29)
        apt_ccs = {v["country"] for v in load_airports().values() if v.get("country")}
        self.assertEqual(apt_ccs - set(countries.keys()), set())

        # Port-limited visa-free checks (PH MNL/CEB yes, CRK/DVO no; KR CJU yes, ICN no)
        self.assertTrue(is_visa_free_for_airport("PH", "MNL"))
        self.assertTrue(is_visa_free_for_airport("PH", "CEB"))
        self.assertFalse(is_visa_free_for_airport("PH", "CRK"))
        self.assertFalse(is_visa_free_for_airport("PH", "DVO"))
        self.assertTrue(is_visa_free_for_airport("KR", "CJU"))
        self.assertFalse(is_visa_free_for_airport("KR", "ICN"))
        # 2026 verified visa-free hubs
        for cc, iata in [("TR", "IST"), ("TR", "SAW"), ("RU", "SVO"), ("BR", "GRU"), ("AE", "DXB"), ("QA", "DOH"), ("SG", "SIN"), ("KZ", "ALA"), ("RS", "BEG")]:
            self.assertTrue(is_visa_free_for_airport(cc, iata), f"{cc}/{iata} should be visa-free")
        # Default-closed for unlisted foreign territories (e.g. BM Bermuda)
        self.assertEqual(country_visa_policy("BM")["entry"], "VISA_REQUIRED")
        self.assertFalse(is_visa_free_for_airport("BM", "BDA"))

        # 2. Verify every transit & destination visa category on real itinerary evaluation
        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}
        cfg_eu = _sample_config()
        cfg_eu["route_label"] = "上海⇄欧洲"
        cfg_eu["visa_policy"] = "ANNOTATE_ONLY"
        cfg_eu["user_visas"] = {"held": [], "unsupported": []}
        cfg_eu["legs"] = [
            {"origin": "PVG/SHA", "destination": "EUROPE", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}], "arrival_window": None},
            {"origin": "EUROPE", "destination": "PVG/SHA", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "LOCAL", "include_start": True, "include_end": True}], "arrival_window": {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}},
        ]

        def _make_trip(out_segs: list[dict], in_segs: list[dict]) -> dict:
            return {
                "legs": [{"segments": out_segs}, {"segments": in_segs}],
                "tickets": [{"seller": "TestOTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5000, "verification_tier": "REFRESHED"}],
            }

        ret_clean = [{"operating_flight_no": "MU554", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T06:00:00"}]

        # (a) Visa-free hubs (SAW/AUH/SVO/HKG) -> ZERO ⚠ transit warning, only clean non-⚠ destination Schengen label!
        for hub in ("SAW", "AUH", "SVO", "HKG", "ALA"):
            ev_vf = evaluate_itinerary(
                _make_trip(
                    [
                        {"operating_flight_no": "XX1", "dep_iata": "PVG", "arr_iata": hub, "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "XX2", "dep_iata": hub, "arr_iata": "MAD", "dep_local": "2027-02-05T15:00:00", "arr_local": "2027-02-05T20:00:00"},
                    ],
                    ret_clean,
                ),
                cfg_eu, fx, require_booking_evidence=False,
            )
            self.assertFalse(has_pending_transit_visa(ev_vf), f"{hub} wrongly flagged: {ev_vf['visa_note']}")
            self.assertIn("目的地需申根签(MAD)", ev_vf["visa_note"])

        # (b) Non-visa-free airside-OK hubs (CAI Egypt, ADD Ethiopia, HAN Vietnam) -> MUST flag ⚠过境核实!
        for hub, zh in [("CAI", "埃及"), ("ADD", "埃塞俄比亚"), ("HAN", "越南")]:
            ev_ok = evaluate_itinerary(
                _make_trip(
                    [
                        {"operating_flight_no": "XX1", "dep_iata": "PVG", "arr_iata": hub, "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"operating_flight_no": "XX2", "dep_iata": hub, "arr_iata": "MAD", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-05T21:00:00"},
                    ],
                    ret_clean,
                ),
                cfg_eu, fx, require_booking_evidence=False,
            )
            self.assertTrue(has_pending_transit_visa(ev_ok))
            self.assertIn(f"⚠过境核实({zh}·{hub}", ev_ok["visa_note"])

        # (c) Airside REQUIRED (US JFK, CA YVR, NZ AKL) + AU SYD + CHECK (JP NRT, KR ICN, SA RUH, PH CRK)
        for hub, expect_sub in [
            ("JFK", "⚠过境需美国签(JFK)"),
            ("YVR", "⚠过境需加拿大签(YVR)"),
            ("AKL", "⚠过境需新西兰签(AKL)"),
            ("SYD", "⚠过境需澳大利亚签(SYD)"),
            ("NRT", "⚠核实日本过境规定(NRT)"),
            ("ICN", "⚠核实韩国过境规定(ICN)"),
            ("RUH", "⚠核实沙特阿拉伯过境规定(RUH)"),
            ("CRK", "⚠核实菲律宾过境规定(CRK)"),
        ]:
            ev_t = evaluate_itinerary(
                _make_trip(
                    [
                        {"operating_flight_no": "XX1", "dep_iata": "PVG", "arr_iata": hub, "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"operating_flight_no": "XX2", "dep_iata": hub, "arr_iata": "MAD", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-05T22:00:00"},
                    ],
                    ret_clean,
                ),
                cfg_eu, fx, require_booking_evidence=False,
            )
            self.assertIn(expect_sub, ev_t["visa_note"], f"Hub {hub}: {ev_t['visa_note']}")

        # (d) Double-Schengen transit on non-Schengen trip (PVG -> FRA -> AMS -> LHR) -> MUST flag ⚠双申根中转需申根签!
        ev_dsch = evaluate_itinerary(
            _make_trip(
                [
                    {"operating_flight_no": "LH729", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"},
                    {"operating_flight_no": "LH996", "dep_iata": "FRA", "arr_iata": "AMS", "dep_local": "2027-02-05T20:00:00", "arr_local": "2027-02-05T21:15:00"},
                    {"operating_flight_no": "KL1001", "dep_iata": "AMS", "arr_iata": "LHR", "dep_local": "2027-02-06T07:00:00", "arr_local": "2027-02-06T07:30:00"},
                ],
                [{"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}],
            ),
            cfg_eu, fx, require_booking_evidence=False,
        )
        self.assertIn("⚠双申根中转需申根签(FRA→AMS)", ev_dsch["visa_note"])
        self.assertIn("⚠需英国签证(LHR入境)", ev_dsch["visa_note"])

        # (d2) Foreign domestic hop inside a non-visa-free country (PVG -> HND -> KIX -> MAD) -> MUST require Japan entry visa!
        ev_jp_dom = evaluate_itinerary(
            _make_trip(
                [
                    {"operating_flight_no": "JL872", "dep_iata": "PVG", "arr_iata": "HND", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T13:00:00"},
                    {"operating_flight_no": "JL225", "dep_iata": "HND", "arr_iata": "KIX", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-05T17:15:00"},
                    {"operating_flight_no": "IB282", "dep_iata": "KIX", "arr_iata": "MAD", "dep_local": "2027-02-05T20:00:00", "arr_local": "2027-02-06T06:00:00"},
                ],
                ret_clean,
            ),
            cfg_eu, fx, require_booking_evidence=False,
        )
        self.assertIn("⚠境内中转入境需日本签(HND→KIX)", ev_jp_dom["visa_note"])

        # (e) Pure SHA<->LON trip (destination LON, NOT broad Europe) -> non-⚠ destination label so ZERO_TRANSIT_TOP5 stays usable!
        cfg_lon = dict(cfg_eu, route_label="上海⇄伦敦")
        cfg_lon["legs"] = [dict(cfg_eu["legs"][0], destination="LON"), dict(cfg_eu["legs"][1], origin="LON")]
        ev_lon = evaluate_itinerary(
            _make_trip(
                [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T17:30:00"}],
                [{"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}],
            ),
            cfg_lon, fx, require_booking_evidence=False,
        )
        self.assertIn("目的地需英国签证(LHR)", ev_lon["visa_note"])
        self.assertFalse(has_pending_transit_visa(ev_lon))

        # (f) Unlisted foreign territory (BM) and unknown airport code (ZZZ) -> default-closed ⚠!
        ev_unk = evaluate_itinerary(
            _make_trip(
                [
                    {"operating_flight_no": "XX1", "dep_iata": "PVG", "arr_iata": "BDA", "arr_country": "BM", "dep_local": "2027-02-05T06:00:00", "arr_local": "2027-02-05T12:00:00", "arr_tz": "Atlantic/Bermuda"},
                    {"operating_flight_no": "XX2", "dep_iata": "BDA", "dep_country": "BM", "arr_iata": "MAD", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-06T04:00:00", "dep_tz": "Atlantic/Bermuda"},
                ],
                ret_clean,
            ),
            cfg_eu, fx, require_booking_evidence=False,
        )
        self.assertIn("⚠核实BM过境规定(BDA)", ev_unk["visa_note"])

        # 3. Verify checked-baggage regex handles false-positive traps ('不含免费托运' -> False!) and varied positive wording
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "不含免费托运，仅随身7kg"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "无免费托运行李"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Hand baggage only (+€55 checked)"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "1×7kg手提(+¥794加20kg托运)"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "1×7kg手提 + 含23kg托运"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "托运行李23kg"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "1pc 23kg checked"}))

        # 4. Verify single-ticket Kiwi self-transfer is NEVER mislabeled as '单一联程'
        kiwi_desc = describe_itinerary_structure(
            [
                {"segments": [
                    {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-05 10:00", "arr_local": "2027-02-05 13:00"},
                    {"operating_flight_no": "FR101", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-05 18:00", "arr_local": "2027-02-06 02:00", "self_transfer": True},
                ]},
                {"segments": ret_clean},
            ],
            [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "4900", "booking_url": "https://kiwi.example/k1"}],
            purchase_structure="DIY2",
        )
        self.assertNotIn("单一联程", kiwi_desc["per_ticket_labels"][0])
        self.assertIn("非联程打包", kiwi_desc["per_ticket_labels"][0])

        # 5. Verify CLI doctor reports 199-country visa DB, partial-retry preserves #12 CHECKED_BAG_TOP5 leader,
        #    and 分票明细 is exported in rank order (TOP1 first!) with candidate_quotes.visa_note preserved!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            cli_path = SCRIPTS_DIR / "flight_cli.py"

            doc_out = json.loads(subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(cli_path), "doctor"], env=env, text=True, encoding="utf-8"))
            self.assertEqual(doc_out["status"], "OK")
            self.assertGreaterEqual(doc_out["visa_policy_countries_loaded"], 199)
            self.assertEqual(doc_out["visa_policy_schengen_count"], 29)

            tk = "audit-rev7-e2e"
            cfg_m = dict(cfg_eu, task_key=tk, mode="MONITOR", visa_policy="HARD_FILTER", excluded_transit_countries=["US"], user_visas={"held": [], "unsupported": ["US"]})
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg_m, allow_unicode=True), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "init", tk, "--config", str(cfg_p)], env=env, stdout=subprocess.DEVNULL)

            rid = f"{tk}_20261220T0000Z"
            # Attempt 1: 11 cheap bare-fare itineraries (z-01..z-11) + 1 pricier (#12!) checked-bag leader (a-bag-leader) + 1 US+UK alt
            its_a1 = [
                {
                    "itinerary_id": f"z-bare-{i:02d}",
                    "purchase_structure": "SINGLE",
                    "visa_status": "OK",
                    "legs": [
                        {"segments": [{"operating_flight_no": f"MU7{i:02d}", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": f"2027-02-05 {10 + i % 10:02d}:00", "arr_local": f"2027-02-05 {21 + i % 2:02d}:30"}]},
                        {"segments": [{"operating_flight_no": f"MU8{i:02d}", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12 11:00", "arr_local": "2027-02-13 05:30"}]},
                    ],
                    "tickets": [{"seller": "BareOTA", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": str(4000 + i * 50), "baggage_summary": "不含免费托运", "booking_url": f"https://bare.example/{i}"}],
                }
                for i in range(1, 12)
            ]
            its_a1.append(
                {
                    "itinerary_id": "a-bag-leader-12",
                    "purchase_structure": "SINGLE",
                    "visa_status": "OK",
                    "legs": [
                        {"segments": [{"operating_flight_no": "CA845", "dep_iata": "PVG", "arr_iata": "BCN", "dep_local": "2027-02-05 00:30", "arr_local": "2027-02-05 08:00"}]},
                        {"segments": [{"operating_flight_no": "CA846", "dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-12 12:00", "arr_local": "2027-02-13 06:30"}]},
                    ],
                    "tickets": [{"seller": "AirChina Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "6200", "baggage_summary": "含1×23kg免费托运", "booking_url": "https://airchina.example/bag"}],
                }
            )
            its_a1.append(
                {
                    "itinerary_id": "us-uk-alt",
                    "purchase_structure": "SINGLE",
                    "visa_status": "VISA_REQUIRED",
                    "legs": [
                        {"segments": [
                            {"operating_flight_no": "MU587", "dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-05 11:30", "arr_local": "2027-02-05 13:30"},
                            {"operating_flight_no": "BA178", "dep_iata": "JFK", "arr_iata": "LHR", "dep_local": "2027-02-05 18:00", "arr_local": "2027-02-06 06:00"},
                        ]},
                        {"segments": [
                            {"operating_flight_no": "BA117", "dep_iata": "LHR", "arr_iata": "JFK", "dep_local": "2027-02-12 08:30", "arr_local": "2027-02-12 11:30"},
                            {"operating_flight_no": "MU588", "dep_iata": "JFK", "arr_iata": "PVG", "dep_local": "2027-02-12 15:00", "arr_local": "2027-02-13 19:00"},
                        ]},
                    ],
                    "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3900", "baggage_summary": "含1×23kg免费托运", "booking_url": "https://trip.example/usuk"}],
                }
            )
            in1 = root / "in1.json"
            in1.write_text(json.dumps({"run_utc": "2026-12-20T00:00:00Z", "itineraries": its_a1, "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}]}, ensure_ascii=False), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(in1)], env=env, stdout=subprocess.DEVNULL)

            # Attempt 2 partial-retry with only 1 new bare-fare itinerary -> MUST preserve #12 checked-bag leader a-bag-leader-12!
            in2 = root / "in2.json"
            in2.write_text(json.dumps({"run_utc": "2026-12-20T00:05:00Z", "itineraries": [
                {
                    "itinerary_id": "z-retry-new",
                    "purchase_structure": "SINGLE",
                    "visa_status": "OK",
                    "legs": [
                        {"segments": [{"operating_flight_no": "MU799", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-06 10:00", "arr_local": "2027-02-06 21:00"}]},
                        {"segments": [{"operating_flight_no": "MU899", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12 13:00", "arr_local": "2027-02-13 07:30"}]},
                    ],
                    "tickets": [{"seller": "RetryOTA", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3950", "baggage_summary": "无免费托运", "booking_url": "https://retry.example/1"}],
                }
            ], "coverage": [{"unit_key": "Trip.com|BASE|PVG|EUROPE|2027-02-05", "source": "Trip.com", "dep_iata": "PVG", "status": "PRICED"}]}, ensure_ascii=False), encoding="utf-8")
            ing2_out = json.loads(subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(in2), "--partial-retry"], env=env, text=True, encoding="utf-8"))
            self.assertEqual(ing2_out["specialty_counts"]["CHECKED_BAG_TOP5"], 1)

            ex_out = json.loads(subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(cli_path), "export-excel", tk, "--run-id", rid], env=env, text=True, encoding="utf-8"))
            self.assertTrue(ex_out["verified"], ex_out["verify_errors"])
            wb = load_workbook(ex_out["excel_path"])
            try:
                # 分票明细 MUST start with TOP1 (z-retry-new ¥3950), NOT alphabetical a-bag-leader-12!
                self.assertEqual(wb["分票明细"]["B2"].value, "z-retry-new")
                # 精选方案速览 visa-alt row MUST expose BOTH US AND UK visa warnings via candidate_quotes.visa_note!
                alt_rows = [
                    wb["精选方案速览"].cell(r, 12).value
                    for r in range(2, wb["精选方案速览"].max_row + 1)
                    if wb["精选方案速览"].cell(r, 1).value == "签证剔除备选(有签可备选)"
                ]
                self.assertEqual(len(alt_rows), 1)
                self.assertIn("⚠需美国签(JFK)", str(alt_rows[0]))
                self.assertIn("⚠需英国签证(LHR入境)", str(alt_rows[0]))
                # 候选报价 MUST contain 签证提示 header
                cq_hdrs = [wb["候选报价"].cell(1, c).value for c in range(1, wb["候选报价"].max_column + 1)]
                self.assertIn("签证提示", cq_hdrs)
            finally:
                wb.close()

    def test_v1_rev8_audit_pass3_regression_fixes(self) -> None:
        """Regression tests for all 10 code/data bugs uncovered in Audit Pass 3."""
        from ranking_engine import (
            _extract_paren_iatas,
            compose_open_jaw_itineraries,
            describe_itinerary_structure,
            has_pending_transit_visa,
            is_visa_free_for_airport,
            ticket_has_checked_baggage,
        )

        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}

        # 1. Non-Schengen 1-stop domestic connection (PVG->HND->KIX to destination KIX) -> ZERO ⚠ transit warnings!
        cfg_kix = _sample_config()
        cfg_kix["route_label"] = "上海⇄大阪"
        cfg_kix["visa_policy"] = "ANNOTATE_ONLY"
        cfg_kix["user_visas"] = {"held": [], "unsupported": []}
        cfg_kix["legs"] = [
            {"origin": "PVG", "destination": "KIX", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}], "arrival_window": None},
            {"origin": "KIX", "destination": "PVG", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "Asia/Tokyo", "include_start": True, "include_end": True}], "arrival_window": None},
        ]
        it_kix = {
            "legs": [
                {"segments": [
                    {"operating_flight_no": "JL872", "dep_iata": "PVG", "arr_iata": "HND", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T13:00:00"},
                    {"operating_flight_no": "JL225", "dep_iata": "HND", "arr_iata": "KIX", "dep_local": "2027-02-05T15:30:00", "arr_local": "2027-02-05T16:45:00"},
                ]},
                {"segments": [
                    {"operating_flight_no": "JL224", "dep_iata": "KIX", "arr_iata": "HND", "dep_local": "2027-02-12T08:00:00", "arr_local": "2027-02-12T09:15:00"},
                    {"operating_flight_no": "JL873", "dep_iata": "HND", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-12T14:30:00"},
                ]},
            ],
            "tickets": [{"seller": "JAL Direct", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 3500, "verification_tier": "REFRESHED"}],
        }
        ev_kix = evaluate_itinerary(it_kix, cfg_kix, fx, require_booking_evidence=False)
        self.assertFalse(has_pending_transit_visa(ev_kix), ev_kix["visa_note"])
        self.assertIn("目的地需日本签证(KIX)", ev_kix["visa_note"])

        # 1b. Port-limited visa-free destination CJU via non-visa-free ICN MUST STILL flag ⚠境内中转入境需韩国签(ICN→CJU)!
        cfg_cju = dict(cfg_kix, route_label="上海⇄济州")
        cfg_cju["legs"] = [
            {"origin": "PVG", "destination": "CJU", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}], "arrival_window": None},
            {"origin": "CJU", "destination": "PVG", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "Asia/Seoul", "include_start": True, "include_end": True}], "arrival_window": None},
        ]
        ev_cju = evaluate_itinerary(
            {
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "KE898", "dep_iata": "PVG", "arr_iata": "ICN", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"operating_flight_no": "KE1205", "dep_iata": "ICN", "arr_iata": "CJU", "dep_local": "2027-02-05T14:30:00", "arr_local": "2027-02-05T15:40:00"},
                    ]},
                    {"segments": [{"operating_flight_no": "9C8570", "dep_iata": "CJU", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-12T10:30:00"}]},
                ],
                "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 2100, "verification_tier": "REFRESHED"}],
            },
            cfg_cju, fx, require_booking_evidence=False,
        )
        self.assertIn("⚠境内中转入境需韩国签(ICN→CJU)", ev_cju["visa_note"])

        # 1c. Third-country domestic hop PVG->HND->KIX->MAD emits ONLY ⚠境内中转入境需日本签(HND→KIX), NOT contradictory ⚠核实日本过境规定(KIX)
        cfg_eu = dict(cfg_kix, route_label="上海⇄欧洲")
        cfg_eu["legs"] = [
            {"origin": "PVG", "destination": "EUROPE", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}], "arrival_window": None},
            {"origin": "EUROPE", "destination": "PVG", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "LOCAL", "include_start": True, "include_end": True}], "arrival_window": None},
        ]
        ev_jp_3rd = evaluate_itinerary(
            {
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "JL872", "dep_iata": "PVG", "arr_iata": "HND", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T13:00:00"},
                        {"operating_flight_no": "JL225", "dep_iata": "HND", "arr_iata": "KIX", "dep_local": "2027-02-05T15:30:00", "arr_local": "2027-02-05T16:45:00"},
                        {"operating_flight_no": "IB282", "dep_iata": "KIX", "arr_iata": "MAD", "dep_local": "2027-02-05T20:00:00", "arr_local": "2027-02-06T06:00:00"},
                    ]},
                    {"segments": [{"operating_flight_no": "MU554", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T06:00:00"}]},
                ],
                "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5500, "verification_tier": "REFRESHED"}],
            },
            cfg_eu, fx, require_booking_evidence=False,
        )
        self.assertIn("⚠境内中转入境需日本签(HND→KIX)", ev_jp_3rd["visa_note"])
        self.assertNotIn("⚠核实日本过境规定(KIX)", ev_jp_3rd["visa_note"])

        # 2. VN PQC Phu Quoc direct visa-free
        self.assertTrue(is_visa_free_for_airport("VN", "PQC"))
        self.assertFalse(is_visa_free_for_airport("VN", "HAN"))

        # 3. _extract_paren_iatas keeps real airports HKD & MCT while rejecting ANA/ETA/KLM
        self.assertEqual(_extract_paren_iatas("⚠核实函馆过境规定(HKD，ANA提示过夜需日签)"), {"HKD"})
        self.assertEqual(_extract_paren_iatas("⚠过境核实(MCT，ETA不适用)"), {"MCT"})
        ev_hkd = evaluate_itinerary(
            {
                "visa_note": "⚠核实函馆过境规定(HKD，ANA提示过夜关场需日签)",
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "NH1", "dep_iata": "PVG", "arr_iata": "HKD", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"operating_flight_no": "NH2", "dep_iata": "HKD", "arr_iata": "MAD", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-06T03:00:00"},
                    ]},
                    {"segments": [{"operating_flight_no": "MU554", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T06:00:00"}]},
                ],
                "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5200, "verification_tier": "REFRESHED"}],
            },
            cfg_eu, fx, require_booking_evidence=False,
        )
        self.assertEqual(sum(1 for w in ev_hkd["visa_warnings"] if "HKD" in w), 1)

        # 4. ticket_has_checked_baggage false-positive & false-negative hardening (Pass 3 + Pass 4)
        for neg_s in [
            "仅含7kg手提，不含托运",
            "含7kg行李（随身）",
            "0×23kg托运",
            "0件23kg托运",
            "23kg托运需付费",
            "1×7kg手提(+€55 20kg checked)",
            "20kg checked (paid)",
            "Checked baggage: 23kg (paid)",
            "托运行李23kg(付费)",
            "23kg托运(另付费)",
            "含7kg手提，加购20kg托运¥300",
        ]:
            self.assertFalse(ticket_has_checked_baggage({"requested_baggage_included": True, "baggage_summary": neg_s}), f"False positive: {neg_s}")
        for pos_s in [
            "托运行李：23kg",
            "Checked baggage: 23kg",
            "Checked bag: 1pc 23kg",
            "1pc checked bag",
            "2 pieces checked baggage",
            "1×23kg hold bag",
            "托运1件23kg",
            "托运: 1x23kg",
            "100kg托运",
            "1 checked bag (23kg)",
            "2 checked bags",
        ]:
            self.assertTrue(ticket_has_checked_baggage({"baggage_summary": pos_s}), f"False negative: {pos_s}")

        # 5. compose_open_jaw_itineraries with >=2 tickets on outbound without explicit segment_indices + required_extras
        comp_multi = compose_open_jaw_itineraries(
            [{
                "id": "ob2",
                "required_extras": [{"label": "shuttle", "amount_orig": "50", "currency": "CNY"}],
                "segments": [
                    {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-05 08:00", "arr_local": "2027-02-05 11:00"},
                    {"operating_flight_no": "CX2", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-05 16:00", "arr_local": "2027-02-06 00:00", "self_transfer": True},
                ],
                "tickets": [
                    {"seller": "S1", "currency": "CNY", "price_orig": "900"},
                    {"seller": "S2", "currency": "CNY", "price_orig": "1900"},
                ],
            }],
            [{
                "id": "ib1",
                "segments": [{"operating_flight_no": "MU3", "dep_iata": "PRG", "arr_iata": "PVG", "dep_local": "2027-02-12 12:00", "arr_local": "2027-02-13 06:00"}],
                "tickets": [{"seller": "S3", "currency": "CNY", "price_orig": "2500"}],
            }],
        )
        self.assertEqual([t["segment_indices"] for t in comp_multi[0]["tickets"]], [[0], [1], [2]])
        self.assertEqual(len(comp_multi[0]["required_extras"]), 1)

        # 6. route_overview origin open-jaw vs same-city diff-airport
        d_same_city = describe_itinerary_structure(
            [
                {"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05 10:00", "arr_local": "2027-02-05 19:00"}]},
                {"segments": [{"operating_flight_no": "MU2", "dep_iata": "MAD", "arr_iata": "SHA", "dep_local": "2027-02-12 12:00", "arr_local": "2027-02-13 06:00"}]},
            ],
            [{"seller": "MU", "currency": "CNY", "price_orig": "5000"}],
        )
        self.assertIn("同城异场往返", d_same_city["route_overview"])
        d_diff_city = describe_itinerary_structure(
            [
                {"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05 10:00", "arr_local": "2027-02-05 19:00"}]},
                {"segments": [{"operating_flight_no": "MU2", "dep_iata": "MAD", "arr_iata": "PEK", "dep_local": "2027-02-12 12:00", "arr_local": "2027-02-13 06:00"}]},
            ],
            [{"seller": "MU", "currency": "CNY", "price_orig": "5000"}],
        )
        self.assertIn("异地回程开口", d_diff_city["route_overview"])

        # 7. E2E CLI checks: legacy empty raw_itinerary_json export (no KeyError!), 3-leg multi-city Leg 3 preservation,
        #    omitted itinerary_id seller separation, --partial-retry preserving non-top L3 direct_airline_note,
        #    and relative --export-excel-dir absolute file:/// URI!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            cli_path = SCRIPTS_DIR / "flight_cli.py"
            ev_png = root / "l3.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\nAUDITPASS3")

            # (7a) Legacy ledger with empty raw_itinerary_json exports cleanly without KeyError
            legacy_db = root / "legacy.sqlite"
            conn = connect_db(legacy_db)
            try:
                conn.execute(
                    "INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, seller_summary, effective_tier, eligible, alt_tag, raw_itinerary_json) VALUES ('r0','qk0','it0','fk0','OTA','DISCOVERED',0,'如果有签证可备选','')"
                )
                conn.execute(
                    "INSERT INTO run_summary (run_id, task_key, run_utc, beijing_time, conditions_key, price_basis, rank_mode, exec_status, fare_status) VALUES ('r0','legacy-tk','2026-12-20T00:00:00+00:00','2026-12-20 08:00','ck','TICKET_TOTAL','ITINERARY_TOP10','SUCCESS','FOUND')"
                )
                conn.commit()
                leg_ex = export_and_verify_excel(conn, task_key="legacy-tk", route_label="legacy", exports_dir=root / "leg_ex", run_id="r0")
                self.assertTrue(leg_ex["verified"], leg_ex["verify_errors"])
            finally:
                conn.close()

            # (7b) 3-leg multi-city + relative --export-excel-dir produces absolute file:/// URI & preserves Leg 3!
            cfg_mc = dict(cfg_eu, task_key="mc-3leg", route_label="上海多城")
            cfg_mc["legs"] = [
                {"origin": "PVG", "destination": "MAD", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}], "arrival_window": None},
                {"origin": "MAD", "destination": "CDG", "departure_windows": [{"start": "2027-02-09T00:00:00", "end": "2027-02-10T23:59:59", "tz": "Europe/Madrid", "include_start": True, "include_end": True}], "arrival_window": None},
                {"origin": "CDG", "destination": "PVG", "departure_windows": [{"start": "2027-02-12T00:00:00", "end": "2027-02-13T23:59:59", "tz": "Europe/Paris", "include_start": True, "include_end": True}], "arrival_window": None},
            ]
            cfg_mc_p = root / "mc.yaml"
            cfg_mc_p.write_text(yaml.safe_dump(cfg_mc, allow_unicode=True), encoding="utf-8")
            in_mc_p = root / "mc_in.json"
            in_mc_p.write_text(json.dumps({
                "run_utc": "2026-12-20T01:00:00Z",
                "itineraries": [{
                    "itinerary_id": "mc-1",
                    "legs": [
                        {"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05 10:00", "arr_local": "2027-02-05 19:00"}]},
                        {"segments": [{"operating_flight_no": "AF2", "dep_iata": "MAD", "arr_iata": "CDG", "dep_local": "2027-02-09 10:00", "arr_local": "2027-02-09 12:15"}]},
                        {"segments": [{"operating_flight_no": "MU3", "dep_iata": "CDG", "arr_iata": "PVG", "dep_local": "2027-02-12 13:00", "arr_local": "2027-02-13 07:30"}]},
                    ],
                    "tickets": [{"seller": "AirFrance", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "6100", "baggage_summary": "含1×23kg免费托运", "booking_url": "https://af.example/mc"}],
                }],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|MAD|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            fx_p = root / "fx.json"
            fx_p.write_text("{}", encoding="utf-8")
            q_out = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_mc_p), "--input", str(in_mc_p), "--offline-fx", str(fx_p), "--export-excel-dir", "rel_exports"],
                cwd=str(root), env=env, text=True, encoding="utf-8",
            )
            self.assertNotIn("file:///rel_exports/", q_out)
            self.assertIn("file:///", q_out)
            mc_xlsx = list((root / "rel_exports").glob("*.xlsx"))[0]
            wb_mc = load_workbook(mc_xlsx)
            try:
                cell_ret = str(wb_mc["精选方案速览"]["I2"].value)
                self.assertIn("AF2", cell_ret)
                self.assertIn("[第3段]", cell_ret)
                self.assertIn("MU3", cell_ret)
            finally:
                wb_mc.close()

            # (7c) Omitted itinerary_id seller separation + --partial-retry preserves non-top L3 direct_airline_note!
            tk = "retry-l3-preserve"
            cfg_r = dict(cfg_eu, task_key=tk, mode="MONITOR", rank_mode="ITINERARY_TOP10")
            cfg_r_p = root / "r.yaml"
            cfg_r_p.write_text(yaml.safe_dump(cfg_r, allow_unicode=True), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "init", tk, "--config", str(cfg_r_p)], env=env, stdout=subprocess.DEVNULL)
            rid = f"{tk}_20261220T0000Z"
            shared_legs = [
                {"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05 11:00", "arr_local": "2027-02-05 19:30"}]},
                {"segments": [{"operating_flight_no": "MU710", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12 12:00", "arr_local": "2027-02-13 06:30"}]},
            ]
            # Attempt 1: 2 quotes on SAME flight WITHOUT itinerary_id: Bare OTA ¥4800 (DISCOVERED) + Direct L3 ¥4880 (BOOKING_CHECKED, w/ checked bag)
            a1_p = root / "a1.json"
            a1_p.write_text(json.dumps({
                "run_utc": "2026-12-20T00:00:00Z",
                "itineraries": [
                    {"legs": shared_legs, "tickets": [{"seller": "BareOTA", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4800", "baggage_summary": "不含免费托运", "booking_url": "https://bare.example/1"}]},
                    {"legs": shared_legs, "tickets": [{"seller": "MU Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "4880", "baggage_summary": "含1×23kg免费托运", "evidence_path": str(ev_png), "booking_url": "https://ceair.example/1"}]},
                ],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(a1_p)], env=env, stdout=subprocess.DEVNULL)

            # Attempt 2 --partial-retry adds unrelated flight -> MUST preserve direct_airline_note on TOP1 AND both split_ticket_details!
            a2_p = root / "a2.json"
            a2_p.write_text(json.dumps({
                "run_utc": "2026-12-20T00:05:00Z",
                "itineraries": [{
                    "itinerary_id": "other-flight",
                    "legs": [
                        {"segments": [{"operating_flight_no": "CA845", "dep_iata": "PVG", "arr_iata": "BCN", "dep_local": "2027-02-06 01:00", "arr_local": "2027-02-06 08:30"}]},
                        {"segments": [{"operating_flight_no": "CA846", "dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-12 13:00", "arr_local": "2027-02-13 07:30"}]},
                    ],
                    "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "5500", "baggage_summary": "不含托运", "booking_url": "https://trip.example/2"}],
                }],
                "coverage": [{"unit_key": "Trip.com|BASE|PVG|EUROPE|2027-02-05", "source": "Trip.com", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(a2_p), "--partial-retry"], env=env, stdout=subprocess.DEVNULL)

            conn2 = connect_db(root / "monitors" / tk / "ledger.sqlite")
            try:
                top1_r = conn2.execute("SELECT direct_airline_note, itinerary_id FROM top_history WHERE run_id = ? AND rank_mode = 'ITINERARY_TOP10' AND rank_num = 1", (rid,)).fetchone()
                bag1_r = conn2.execute("SELECT itinerary_id FROM top_history WHERE run_id = ? AND rank_mode = 'CHECKED_BAG_TOP5' AND rank_num = 1", (rid,)).fetchone()
                self.assertIn("官网直出 ¥4880.00", str(top1_r["direct_airline_note"]))
                self.assertNotEqual(top1_r["itinerary_id"], bag1_r["itinerary_id"])
                sp_ids = {r["itinerary_id"] for r in conn2.execute("SELECT DISTINCT itinerary_id FROM split_ticket_details WHERE run_id = ?", (rid,)).fetchall()}
                self.assertIn(top1_r["itinerary_id"], sp_ids)
                self.assertIn(bag1_r["itinerary_id"], sp_ids)
            finally:
                conn2.close()

            # (7d) Pass 4+5: omitted-ID --partial-retry MUST NOT resurrect stale ¥4800 when refreshed to ¥5100,
            #      AND MUST preserve same-seller bare vs checked-bag variants when fare_class is omitted!
            a3_p = root / "a3.json"
            a3_p.write_text(json.dumps({
                "run_utc": "2026-12-20T00:10:00Z",
                "itineraries": [
                    {"legs": shared_legs, "tickets": [{"seller": "BareOTA", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "5100", "baggage_summary": "不含免费托运", "booking_url": "https://bare.example/1"}]},
                    {"itinerary_id": "trip-bare-same", "legs": shared_legs, "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "4950", "baggage_summary": "不含托运", "booking_url": "https://trip.example/bare"}]},
                    {"itinerary_id": "trip-bag-same", "legs": shared_legs, "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "5300", "baggage_summary": "1 checked bag (23kg)", "booking_url": "https://trip.example/bag"}]},
                ],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            ing3 = json.loads(subprocess.check_output([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(a3_p), "--partial-retry"], env=env, text=True, encoding="utf-8"))
            # MU Direct ¥4880 now beats refreshed BareOTA ¥5100 (stale ¥4800 MUST NOT resurrect!)
            self.assertEqual(ing3["summary"]["lowest_cny"], "4880.00")

            # Attempt 4 --partial-retry with an unrelated quote MUST preserve BOTH trip-bare-same AND trip-bag-same!
            a4_p = root / "a4.json"
            a4_p.write_text(json.dumps({
                "run_utc": "2026-12-20T00:15:00Z",
                "itineraries": [
                    {"itinerary_id": "other-flight-2", "legs": [
                        {"segments": [{"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-06 10:00", "arr_local": "2027-02-06 16:00"}]},
                        {"segments": [{"operating_flight_no": "CA848", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-12 14:00", "arr_local": "2027-02-13 07:30"}]},
                    ], "tickets": [{"seller": "GoogleOTA", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "5900", "baggage_summary": "不含托运", "booking_url": "https://gf.example/4"}]},
                ],
                "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-06", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            subprocess.check_call([sys.executable, "-B", "-X", "utf8", str(cli_path), "ingest", tk, "--run-id", rid, "--input", str(a4_p), "--partial-retry"], env=env, stdout=subprocess.DEVNULL)
            conn3 = connect_db(root / "monitors" / tk / "ledger.sqlite")
            try:
                cq_ids = {r["itinerary_id"] for r in conn3.execute("SELECT itinerary_id FROM candidate_quotes WHERE run_id = ?", (rid,)).fetchall()}
                self.assertIn("trip-bare-same", cq_ids)
                self.assertIn("trip-bag-same", cq_ids)
            finally:
                conn3.close()

            # (7e) Pass 4: get_prior_source_reference matches 'Trip.com (Air Canada)' with space before paren!
            from ledger_db import get_prior_source_reference
            db_ref = root / "ref_space.sqlite"
            c_ref = connect_db(db_ref)
            try:
                c_ref.execute("INSERT INTO run_summary (run_id, task_key, run_utc, beijing_time, conditions_key, price_basis, rank_mode, exec_status, fare_status) VALUES ('r1','tk','2026-12-19T00:00:00+00:00','2026-12-19 08:00','ck1','TICKET_TOTAL','ITINERARY_TOP10','SUCCESS','FOUND')")
                c_ref.execute("INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, coverage_unit, seller_summary, ticket_total_cny, effective_tier, eligible) VALUES ('r1','qk1','it1','fk1','','Trip.com (Air Canada)','5200.00','REFRESHED',1)")
                c_ref.commit()
                refs = get_prior_source_reference(c_ref, current_run_id="r2", current_run_utc="2026-12-20T00:00:00+00:00", conditions_key="ck1", price_basis="TICKET_TOTAL", blocked_sources=["Trip.com"])
                self.assertEqual(len(refs), 1)
                self.assertEqual(refs[0]["lowest_cny"], "5200.00")
            finally:
                c_ref.close()

    def test_v1_rev9_perf_slimming_pipeline_and_compression(self) -> None:
        """Regression & verification suite for lazy imports, single-process ingest, compress-evidence, minified assets, streaming Excel verify, and fcli.ps1."""
        import struct
        import time
        import zlib
        from openpyxl import Workbook
        from openpyxl.worksheet.hyperlink import Hyperlink
        from excel_exporter import verify_excel_workbook
        from ledger_db import compact_ledger

        cli_path = SCRIPTS_DIR / "flight_cli.py"
        assets_dir = SCRIPTS_DIR.parent / "assets"
        project_root = SCRIPTS_DIR.parents[3]

        # 1. Lazy imports: --help and doctor MUST NOT import openpyxl (or yaml/excel_exporter)
        for label, argv_expr in [
            ("help", "['--help']"),
            ("doctor", "['doctor']"),
        ]:
            probe = (
                f"import json, sys\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                f"import flight_cli\n"
                f"rc = 0\n"
                f"try:\n"
                f"    rc = flight_cli.main({argv_expr})\n"
                f"except SystemExit as e:\n"
                f"    rc = int(e.code or 0)\n"
                f"assert 'openpyxl' not in sys.modules, 'openpyxl eagerly imported!'\n"
                f"assert 'excel_exporter' not in sys.modules, 'excel_exporter eagerly imported!'\n"
                f"assert 'yaml' not in sys.modules, 'yaml eagerly imported!'\n"
                f"print('__LAZY_OK__' + json.dumps({{'rc': rc, 'openpyxl': 'openpyxl' in sys.modules}}))\n"
            )
            p = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", probe],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            marker_line = [ln for ln in p.stdout.splitlines() if "__LAZY_OK__" in ln][-1]
            meta = json.loads(marker_line.split("__LAZY_OK__", 1)[1])
            self.assertEqual(meta["rc"], 0, f"{label} failed")
            self.assertFalse(meta["openpyxl"], f"{label} imported openpyxl!")
            if label == "doctor":
                json_part = p.stdout.split("__LAZY_OK__", 1)[0].strip()
                doc_out = json.loads(json_part)
                self.assertEqual(doc_out["status"], "OK")
                self.assertEqual(doc_out["airports_loaded"], 405)
                self.assertEqual(doc_out["visa_policy_countries_loaded"], 199)
                self.assertEqual(doc_out["visa_policy_schengen_count"], 29)

        # 2. Minified JSON static assets integrity (405 airports; 199 countries, 29 Schengen)
        airports_raw = (assets_dir / "airports.min.json").read_text(encoding="utf-8")
        visa_raw = (assets_dir / "cn_passport_visa_policy.json").read_text(encoding="utf-8")
        self.assertNotIn("\n  ", airports_raw)
        self.assertNotIn("\n  ", visa_raw)
        airports_obj = json.loads(airports_raw)
        visa_obj = json.loads(visa_raw)
        self.assertEqual(sum(1 for k in airports_obj if k != "_meta"), 405)
        self.assertEqual(airports_obj["PVG"]["tz"], "Asia/Shanghai")
        self.assertEqual(airports_obj["LHR"]["country"], "GB")
        v_countries = visa_obj["countries"]
        self.assertEqual(len(v_countries), 199)
        self.assertEqual(sum(1 for v in v_countries.values() if isinstance(v, dict) and v.get("schengen")), 29)
        self.assertIn("CJU", v_countries["KR"]["visa_free_airports"])
        self.assertIn("PQC", v_countries["VN"]["visa_free_airports"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))

            def _run_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), *args],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    check=check,
                )

            # 3. Single-process ingest --export-excel --keep-latest 2 --render-brief + exit code 2 on verify failure
            tk = "rev9-pipe"
            cfg = _sample_config()
            cfg["task_key"] = tk
            cfg["rank_mode"] = "ITINERARY_TOP10"
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
            _run_cli("init", tk, "--config", str(cfg_p))

            # Verify SQLite PRAGMA auto_vacuum = INCREMENTAL (2) & secondary indexes on fresh ledger
            fresh_db = root / "monitors" / tk / "ledger.sqlite"
            c_fresh = connect_db(fresh_db)
            try:
                self.assertEqual(int(c_fresh.execute("PRAGMA auto_vacuum").fetchone()[0]), 2)
                idx_names = {
                    r[0]
                    for r in c_fresh.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                }
                for req_idx in (
                    "idx_rs_task_utc",
                    "idx_th_run_mode",
                    "idx_cq_run_elig",
                    "idx_cq_run_fkey",
                    "idx_ca_run_plan",
                    "idx_fl_run_uid",
                ):
                    self.assertIn(req_idx, idx_names)
                compact_ledger(c_fresh)
            finally:
                c_fresh.close()

            # Pre-seed 2 older route-prefixed .xlsx files + 1 unrelated route file in exports/ (N14 route-scoped retention)
            exp_dir = root / "monitors" / tk / "exports"
            safe_r = "".join(ch if ch.isalnum() or ch in ("-", "_", "→", "⇄") else "_" for ch in str(cfg.get("route_label") or tk)).strip("_")[:40]
            old1 = exp_dir / f"{safe_r}_机票比价_20260101_0001.xlsx"
            old2 = exp_dir / f"{safe_r}_机票比价_20260101_0002.xlsx"
            other_route = exp_dir / "Other_Route_机票比价_20260101_0000.xlsx"
            old1.write_bytes(b"old1")
            old2.write_bytes(b"old2")
            other_route.write_bytes(b"other_route_must_survive")
            t_now = time.time()
            os.utime(old1, (t_now - 200, t_now - 200))
            os.utime(old2, (t_now - 100, t_now - 100))
            os.utime(other_route, (t_now - 300, t_now - 300))

            rid = f"{tk}_20270201T0000Z"
            in_p = root / "in.json"
            in_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2027-02-01T00:00:00+00:00",
                        "itineraries": [_make_roundtrip_itinerary("rev9-1", price_orig="2300")],
                        "coverage": [
                            {
                                "unit_key": "Google_Flights|BASE|PVG|TYO|2027-05-01",
                                "source": "Google_Flights",
                                "dep_iata": "PVG",
                                "status": "PRICED",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            p_comb = _run_cli(
                "ingest", tk, "--run-id", rid, "--input", str(in_p),
                "--export-excel", "--keep-latest", "2", "--render-brief",
            )
            comb_out = json.loads(p_comb.stdout)
            self.assertIn("summary", comb_out)
            self.assertIn("excel", comb_out)
            self.assertIn("brief", comb_out)
            self.assertTrue(comb_out["excel"]["verified"], comb_out["excel"]["verify_errors"])
            self.assertEqual(comb_out["excel"]["pruned_old_exports"], [old1.name])
            self.assertFalse(old1.exists())
            self.assertTrue(old2.exists())
            self.assertTrue(other_route.exists(), "Route-scoped --keep-latest must NEVER delete unrelated route exports!")
            standalone_brief = _run_cli("render-brief", tk, "--run-id", rid).stdout.rstrip("\r\n")
            self.assertEqual(comb_out["brief"].rstrip("\r\n"), standalone_brief)

            # Verify exit code 2 if Excel verification fails inside combined ingest
            fail_probe = (
                f"import sys\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                f"import excel_exporter, flight_cli\n"
                f"excel_exporter.verify_excel_workbook = lambda p, c: ['INJECTED_VERIFY_FAIL']\n"
                f"rc = flight_cli.main(['ingest', {tk!r}, '--run-id', {rid!r}, '--input', {str(in_p)!r}, '--export-excel'])\n"
                f"sys.exit(rc)\n"
            )
            p_fail = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", fail_probe],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
            )
            self.assertEqual(p_fail.returncode, 2)
            fail_out = json.loads(p_fail.stdout)
            self.assertFalse(fail_out["excel"]["verified"])
            self.assertIn("INJECTED_VERIFY_FAIL", fail_out["excel"]["verify_errors"])

            # 4. compress-evidence on synthetic PNG, corrupt PNG safety, --keep-latest, & ranking_engine sibling fallback
            def _make_synthetic_png(path: Path, width: int = 640, height: int = 480) -> None:
                def _chunk(tag: bytes, data: bytes) -> bytes:
                    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

                rows = bytearray()
                for y in range(height):
                    rows.append(0)
                    for x in range(width):
                        rows.extend(((x * 3 + y) & 255, (x + y * 5) & 255, ((x ^ y) * 7) & 255))
                ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
                idat = zlib.compress(bytes(rows), level=1)
                path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b""))

            ev_root = root / "ev_test"
            ev_root.mkdir()
            png_a = ev_root / "shot_a.png"
            _make_synthetic_png(png_a)
            orig_png_size = png_a.stat().st_size
            self.assertGreater(orig_png_size, 10000)

            p_comp = _run_cli("compress-evidence", str(png_a), "--in-place")
            comp_res = json.loads(p_comp.stdout)
            self.assertIn(comp_res["status"], ("OK", "SKIPPED_NO_ENCODER"))
            if comp_res["backend"] != "none":
                self.assertEqual(comp_res["files_compressed"], 1)
                out_img = Path(comp_res["items"][0]["output"])
                self.assertTrue(out_img.is_file())
                self.assertGreater(out_img.stat().st_size, 0)
                self.assertLess(out_img.stat().st_size, orig_png_size)
                self.assertFalse(png_a.exists())
                # ranking_engine MUST accept both direct .webp/.jpg path AND stale .png sibling fallback!
                fx = {"CNY": cny_identity_rate("2027-02-01T00:00:00+00:00")}
                ev_direct = evaluate_itinerary(
                    _make_roundtrip_itinerary("ev-direct", tier="BOOKING_CHECKED", evidence_path=str(out_img)),
                    cfg, fx, require_booking_evidence=True,
                )
                ev_sibling = evaluate_itinerary(
                    _make_roundtrip_itinerary("ev-sib", tier="BOOKING_CHECKED", evidence_path=str(png_a)),
                    cfg, fx, require_booking_evidence=True,
                )
                self.assertEqual(ev_direct["effective_tier"], "BOOKING_CHECKED")
                self.assertEqual(ev_sibling["effective_tier"], "BOOKING_CHECKED")
            else:
                self.assertTrue(png_a.is_file())

            # Corrupt PNG must NOT crash or delete the original file
            bad_png = ev_root / "corrupt.png"
            bad_png.write_bytes(b"NOT_A_REAL_PNG_FILE_BYTES")
            p_bad = _run_cli("compress-evidence", str(bad_png), "--in-place")
            bad_res = json.loads(p_bad.stdout)
            self.assertTrue(bad_png.is_file())
            self.assertEqual(bad_png.read_bytes(), b"NOT_A_REAL_PNG_FILE_BYTES")
            if bad_res["backend"] != "none":
                self.assertEqual(bad_res["files_failed"], 1)

            # --keep-latest 2 prunes oldest run subdirs safely
            runs_dir = root / "ev_runs"
            runs_dir.mkdir()
            for idx in range(1, 5):
                rd = runs_dir / f"run_0{idx}"
                rd.mkdir()
                (rd / "meta.txt").write_text(f"r{idx}", encoding="utf-8")
                ts = t_now - (5 - idx) * 100
                os.utime(rd, (ts, ts))
            p_keep = _run_cli("compress-evidence", str(runs_dir), "--keep-latest", "2")
            keep_res = json.loads(p_keep.stdout)
            self.assertEqual(keep_res["pruned_count"], 2)
            remaining_dirs = sorted(p.name for p in runs_dir.iterdir() if p.is_dir())
            self.assertEqual(remaining_dirs, ["run_03", "run_04"])

            # 5. Streaming read_only=True + zip-rels verifier catches formula, external & internal bad hyperlinks, and missing header!
            bad_xlsx = root / "injected_bad.xlsx"
            wb_bad = Workbook()
            wb_bad.remove(wb_bad.active)
            for sn in CORE_SHEETS:
                ws = wb_bad.create_sheet(sn)
                ws.append(["H1", "H2"])
                ws.append(["ok", "val"])
            wb_bad["精选方案速览"]["A2"] = "=SUM(1,2)"
            wb_bad["精选方案速览"]["B2"].hyperlink = "javascript:alert(1)"
            wb_bad["分票明细"]["A2"] = "#REF!"
            wb_bad["总览"]["A2"].hyperlink = Hyperlink(ref="A2", location="javascript:alert(1)")
            wb_bad.save(bad_xlsx)
            wb_bad.close()
            errs = verify_excel_workbook(bad_xlsx, {sn: 1 for sn in CORE_SHEETS})
            self.assertTrue(any("=SUM(1,2)" in e for e in errs), errs)
            self.assertTrue(any("#REF!" in e for e in errs), errs)
            self.assertTrue(any("INVALID_HYPERLINK:精选方案速览" in e and "javascript:alert(1)" in e for e in errs), errs)
            self.assertTrue(any("INVALID_HYPERLINK:总览" in e and "javascript:alert(1)" in e for e in errs), errs)

            empty_hdr_xlsx = root / "missing_hdr.xlsx"
            wb_eh = Workbook()
            wb_eh.remove(wb_eh.active)
            for sn in CORE_SHEETS:
                ws = wb_eh.create_sheet(sn)
                if sn != "提醒记录":
                    ws.append(["H1"])
            wb_eh.save(empty_hdr_xlsx)
            wb_eh.close()
            errs_eh = verify_excel_workbook(empty_hdr_xlsx, {sn: 0 for sn in CORE_SHEETS})
            self.assertTrue(any("提醒记录" in e for e in errs_eh), errs_eh)

            # Export a read-only temp copy of any local monitor ledger.sqlite if present (skipped cleanly in clean CI checkouts)
            local_monitors_dir = project_root / "monitors"
            local_ledgers = sorted(local_monitors_dir.glob("*/ledger.sqlite")) if local_monitors_dir.is_dir() else []
            if local_ledgers:
                legacy_src = local_ledgers[0]
                legacy_tk = legacy_src.parent.name
                leg_copy = root / "legacy_prod_copy.sqlite"
                shutil.copy2(legacy_src, leg_copy)
                c_leg = connect_db(leg_copy)
                try:
                    last_r = c_leg.execute("SELECT run_id FROM run_summary ORDER BY run_utc DESC LIMIT 1").fetchone()
                    ex_leg = export_and_verify_excel(
                        c_leg,
                        task_key=legacy_tk,
                        route_label=legacy_tk,
                        exports_dir=root / "leg_exports",
                        run_id=str(last_r["run_id"]) if last_r else None,
                    )
                    self.assertTrue(ex_leg["verified"], ex_leg["verify_errors"])
                    self.assertGreaterEqual(len(ex_leg["sheet_names"]), len(CORE_SHEETS))
                finally:
                    c_leg.close()

            # Verify sidecar-template includes fcli.ps1 grant
            sc_tpl = json.loads(_run_cli("sidecar-template", tk).stdout)
            self.assertIn("command(./fcli.ps1)", sc_tpl["agent_permissions"]["access_grants"])

        # 6. Verify .\fcli.ps1 doctor returns exit code 0 and valid JSON on Windows
        fcli_ps1 = project_root / "fcli.ps1"
        self.assertTrue(fcli_ps1.is_file())
        if os.name == "nt":
            ps_bin = shutil.which("powershell.exe") or shutil.which("powershell")
            self.assertIsNotNone(ps_bin)
            p_ps = subprocess.run(
                [str(ps_bin), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(fcli_ps1), "doctor"],
                cwd=str(project_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(p_ps.returncode, 0, p_ps.stderr)
            ps_doc = json.loads(p_ps.stdout)
            self.assertEqual(ps_doc["status"], "OK")
            self.assertEqual(ps_doc["airports_loaded"], 405)

    def test_v1_rev10_multi_passport_and_intake_support(self) -> None:
        """Verify multi-passport visa logic (CN/US/DE/dual + aliases), conditions_key stability, and brief passport header."""
        import copy
        from ranking_engine import has_pending_transit_visa, rank_specialty_lists
        from time_gate import normalize_country_code

        # 1. Alias normalization & backwards-compatible conditions_key for default CN
        self.assertEqual(normalize_country_code("prc"), "CN")
        self.assertEqual(normalize_country_code("UK"), "GB")
        self.assertEqual(normalize_country_code("USA"), "US")
        cfg_default = _sample_config()
        cfg_cn_expl = copy.deepcopy(cfg_default)
        cfg_cn_expl["user_visas"] = {"passport": "PRC", "held": [], "unsupported": []}
        self.assertEqual(compute_conditions_key(cfg_default), compute_conditions_key(cfg_cn_expl))

        cfg_us = copy.deepcopy(cfg_default)
        cfg_us["legs"][0]["departure_windows"] = [
            {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ]
        cfg_us["legs"][1]["departure_windows"] = [
            {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
        ]
        cfg_us["legs"][1]["arrival_window"] = {
            "start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False
        }
        cfg_us["user_visas"] = {"passport": "USA", "held": [], "unsupported": []}
        cfg_us2 = copy.deepcopy(cfg_us)
        cfg_us2["user_visas"] = {"passport": "US", "held": [], "unsupported": []}
        self.assertEqual(compute_conditions_key(cfg_us), compute_conditions_key(cfg_us2))
        self.assertNotEqual(compute_conditions_key(cfg_us), compute_conditions_key(cfg_default))

        fx = {"CNY": cny_identity_rate("2026-12-20T00:00:00+00:00")}

        # 2. US passport transiting JFK -> MAD: ZERO US transit warning, accurate ETIAS authorization note!
        it_us_jfk = {
            "itinerary_id": "us-jfk-mad",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU587", "dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-05T11:30:00", "arr_local": "2027-02-05T13:30:00"},
                    {"operating_flight_no": "IB6250", "dep_iata": "JFK", "arr_iata": "MAD", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-06T07:30:00"},
                ]},
                {"segments": [
                    {"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"},
                ]},
            ],
            "tickets": [{"seller": "Iberia Direct", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 5100, "verification_tier": "REFRESHED"}],
        }
        ev_us_jfk = evaluate_itinerary(it_us_jfk, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_us_jfk["eligible"], ev_us_jfk["elimination_reasons"])
        self.assertNotIn("JFK", ev_us_jfk["visa_note"])
        self.assertIn("目的地电子授权(ETIAS", ev_us_jfk["visa_note"])
        self.assertFalse(has_pending_transit_visa(ev_us_jfk))

        # 3. US passport (40+ passport global ETA matrix): visa-free in JP (HND->KIX), ETIAS on double-Schengen (FRA->AMS),
        #    UK ETA on London airport swap (LHR->STN), and cross-border LHR->CDG; unlisted passport (BR) stays default-closed!
        it_us_jp_dom = {
            "itinerary_id": "us-jp-dom",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "JL82", "dep_iata": "PVG", "arr_iata": "HND", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T12:30:00"},
                    {"operating_flight_no": "JL225", "dep_iata": "HND", "arr_iata": "KIX", "dep_local": "2027-02-05T14:30:00", "arr_local": "2027-02-05T15:45:00"},
                    {"operating_flight_no": "LH741", "dep_iata": "KIX", "arr_iata": "MAD", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-06T01:00:00"},
                ]},
                {"segments": [
                    {"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"},
                ]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5200, "verification_tier": "REFRESHED"}],
        }
        ev_jp_dom = evaluate_itinerary(it_us_jp_dom, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_jp_dom["eligible"], ev_jp_dom["elimination_reasons"])
        self.assertNotIn("HND", ev_jp_dom["visa_note"])  # US passport enters Japan visa-free!
        # Unlisted passport (BR) MUST fall back conservatively (default-closed) on HND->KIX!
        cfg_br = copy.deepcopy(cfg_us)
        cfg_br["user_visas"] = {"passport": "BR", "held": [], "unsupported": []}
        ev_br_jp = evaluate_itinerary(it_us_jp_dom, cfg_br, fx, require_booking_evidence=False)
        self.assertIn("⚠境内中转入境核签(巴西护照·HND→KIX)", ev_br_jp["visa_note"])
        self.assertEqual(ev_br_jp["visa_note"].count("KIX"), 1)

        it_us_dbl_sch = {
            "itinerary_id": "us-dbl-sch",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "LH729", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05T13:00:00", "arr_local": "2027-02-05T19:00:00"},
                    {"operating_flight_no": "LH998", "dep_iata": "FRA", "arr_iata": "AMS", "dep_local": "2027-02-05T21:00:00", "arr_local": "2027-02-05T22:10:00"},
                    {"operating_flight_no": "BA443", "dep_iata": "AMS", "arr_iata": "LHR", "dep_local": "2027-02-06T07:00:00", "arr_local": "2027-02-06T07:20:00"},
                ]},
                {"segments": [
                    {"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T21:00:00", "arr_local": "2027-02-13T16:30:00"},
                ]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5300, "verification_tier": "REFRESHED"}],
        }
        ev_dbl_sch = evaluate_itinerary(it_us_dbl_sch, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_dbl_sch["eligible"], ev_dbl_sch["elimination_reasons"])
        self.assertIn("⚠双申根中转需电子授权(ETIAS", ev_dbl_sch["visa_note"])
        self.assertIn("FRA→AMS", ev_dbl_sch["visa_note"])
        self.assertIn("目的地电子授权(UK ETA·LHR)", ev_dbl_sch["visa_note"])

        it_us_lhr_stn = {
            "itinerary_id": "us-lhr-stn",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T17:30:00"},
                    {"operating_flight_no": "FR201", "dep_iata": "STN", "arr_iata": "MAD", "dep_local": "2027-02-06T08:00:00", "arr_local": "2027-02-06T11:30:00"},
                ]},
                {"segments": [{"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4700, "verification_tier": "REFRESHED"}],
        }
        ev_lhr_stn = evaluate_itinerary(it_us_lhr_stn, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_lhr_stn["eligible"], ev_lhr_stn["elimination_reasons"])
        self.assertIn("⚠跨机场换场需电子授权(UK ETA·LHR→STN)", ev_lhr_stn["visa_note"])

        # Cross-border airport swap (LHR -> CDG) emits ONLY ONE unified cross-border warning (no duplicate!)
        it_us_lhr_cdg = {
            "itinerary_id": "us-lhr-cdg",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T17:30:00"},
                    {"operating_flight_no": "AF1300", "dep_iata": "CDG", "arr_iata": "MAD", "dep_local": "2027-02-06T10:00:00", "arr_local": "2027-02-06T12:15:00"},
                ]},
                {"segments": [{"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4650, "verification_tier": "REFRESHED"}],
        }
        ev_lhr_cdg = evaluate_itinerary(it_us_lhr_cdg, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_lhr_cdg["eligible"], ev_lhr_cdg["elimination_reasons"])
        self.assertEqual(len([w for w in ev_lhr_cdg["visa_warnings"] if "LHR" in w or "CDG" in w]), 1)
        self.assertIn("⚠跨国换场核签(美国护照·英国LHR→法国CDG)", ev_lhr_cdg["visa_note"])

        # Domestic origin feeder self-transfer (PVG -> PEK [self] -> MAD) for US passport has ZERO PEK warning!
        it_us_dom_feeder = {
            "itinerary_id": "us-pvg-pek-mad",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "CA1502", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T10:20:00"},
                    {"operating_flight_no": "CA907", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T15:00:00", "arr_local": "2027-02-05T20:00:00", "self_transfer": True},
                ]},
                {"segments": [{"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4400, "verification_tier": "REFRESHED"}],
        }
        ev_dom_feeder = evaluate_itinerary(it_us_dom_feeder, cfg_us, fx, require_booking_evidence=False)
        self.assertTrue(ev_dom_feeder["eligible"], ev_dom_feeder["elimination_reasons"])
        self.assertNotIn("PEK", ev_dom_feeder["visa_note"])
        self.assertFalse(has_pending_transit_visa(ev_dom_feeder))

        # HK passport: JFK third-country transit requires US visa and is excluded from ZERO_TRANSIT_TOP5; HKG->MAD direct enters ZERO_TRANSIT_TOP5!
        cfg_hk = copy.deepcopy(cfg_us)
        cfg_hk["airport_pool"] = {"airports": ["PVG", "HKG"], "mandatory": ["HKG"]}
        cfg_hk["user_visas"] = {"passport": "HKSAR", "held": [], "unsupported": []}
        ev_hk_jfk = evaluate_itinerary(it_us_jfk, cfg_hk, fx, require_booking_evidence=False)
        self.assertTrue(ev_hk_jfk["eligible"])
        self.assertIn("⚠过境需美国签(JFK)", ev_hk_jfk["visa_note"])
        self.assertTrue(has_pending_transit_visa(ev_hk_jfk))
        it_hk_direct = {
            "itinerary_id": "hk-direct-mad",
            "legs": [
                {"segments": [{"operating_flight_no": "CX315", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-05T00:45:00", "arr_local": "2027-02-05T08:10:00"}]},
                {"segments": [{"operating_flight_no": "CX320", "dep_iata": "MAD", "arr_iata": "HKG", "dep_local": "2027-02-12T11:15:00", "arr_local": "2027-02-13T06:50:00"}]},
            ],
            "tickets": [{"seller": "Cathay Direct", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 5600, "verification_tier": "REFRESHED"}],
        }
        ev_hk_dir = evaluate_itinerary(it_hk_direct, cfg_hk, fx, require_booking_evidence=False)
        self.assertTrue(ev_hk_dir["eligible"], ev_hk_dir["elimination_reasons"])
        self.assertFalse(has_pending_transit_visa(ev_hk_dir))
        spec_hk = rank_specialty_lists([ev_hk_jfk, ev_hk_dir], cfg_hk, top_n=5)
        self.assertEqual([x["itinerary_id"] for x in spec_hk["ZERO_TRANSIT_TOP5"]], ["hk-direct-mad"])

        # CN passport with held US visa covers Puerto Rico (PR) SJU transit; segment arr_country alias 'UK' normalizes to GB!
        cfg_cn_usvisa = copy.deepcopy(cfg_us)
        cfg_cn_usvisa["user_visas"] = {"passport": "CN", "held": ["US"], "unsupported": []}
        it_sju = {
            "itinerary_id": "cn-usvisa-sju",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "MU587", "dep_iata": "PVG", "arr_iata": "SJU", "arr_country": "PR", "dep_local": "2027-02-05T11:30:00", "arr_local": "2027-02-05T16:30:00"},
                    {"operating_flight_no": "IB6300", "dep_iata": "SJU", "dep_country": "PR", "arr_iata": "MAD", "dep_local": "2027-02-05T20:00:00", "arr_local": "2027-02-06T09:00:00"},
                ]},
                {"segments": [{"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5500, "verification_tier": "REFRESHED"}],
        }
        ev_sju = evaluate_itinerary(it_sju, cfg_cn_usvisa, fx, require_booking_evidence=False)
        self.assertNotIn("SJU", ev_sju["visa_note"])

        cfg_uk_alias = copy.deepcopy(cfg_us)
        cfg_uk_alias["user_visas"] = {"passport": "CN", "held": [], "unsupported": ["GB"]}
        it_seg_uk = {
            "itinerary_id": "seg-uk-alias",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "XX1", "dep_iata": "PVG", "arr_iata": "ZZZ", "arr_country": "UK", "arr_tz": "Europe/London", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:00:00"},
                    {"operating_flight_no": "XX2", "dep_iata": "ZZZ", "dep_country": "UK", "dep_tz": "Europe/London", "arr_iata": "MAD", "dep_local": "2027-02-05T19:00:00", "arr_local": "2027-02-05T22:30:00"},
                ]},
                {"segments": [{"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 5100, "verification_tier": "REFRESHED"}],
        }
        ev_seg_uk = evaluate_itinerary(it_seg_uk, cfg_uk_alias, fx, require_booking_evidence=False)
        self.assertIn("⚠需英国签(ZZZ)", ev_seg_uk["visa_note"])

        # YAML 1.1 boolean safety (passport: False, held: True) never crashes!
        cfg_bool_safe = copy.deepcopy(cfg_us)
        cfg_bool_safe["user_visas"] = {"passport": False, "held": True, "unsupported": 123}
        self.assertTrue(len(compute_conditions_key(cfg_bool_safe)) == 16)
        self.assertTrue(evaluate_itinerary(it_us_jfk, cfg_bool_safe, fx, require_booking_evidence=False)["eligible"])

        cfg_us_hf_ca = copy.deepcopy(cfg_us)
        cfg_us_hf_ca["visa_policy"] = "HARD_FILTER"
        cfg_us_hf_ca["user_visas"] = {"passport": "US", "held": [], "unsupported": ["CA"]}
        it_us_yvr = {
            "itinerary_id": "us-yvr-excl",
            "visa_status": "OK",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "AC26", "dep_iata": "PVG", "arr_iata": "YVR", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-05T10:30:00"},
                    {"operating_flight_no": "AC844", "dep_iata": "YVR", "arr_iata": "FRA", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-06T10:30:00"},
                ]},
                {"segments": [{"operating_flight_no": "CA936", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-12T14:00:00", "arr_local": "2027-02-13T07:30:00"}]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 4900, "verification_tier": "REFRESHED"}],
        }
        ev_us_yvr = evaluate_itinerary(it_us_yvr, cfg_us_hf_ca, fx, require_booking_evidence=False)
        self.assertFalse(ev_us_yvr["eligible"])
        self.assertTrue(ev_us_yvr["excluded_by_visa_alt"])
        self.assertIn("⚠需加拿大签(YVR)", ev_us_yvr["visa_note"])

        # 4. Schengen passport (DE) flying PVG -> MAD // PRG -> PVG gets ZERO Schengen visa warning!
        cfg_de = copy.deepcopy(cfg_us)
        cfg_de["user_visas"] = {"passport": "DE", "held": [], "unsupported": []}
        it_de_oj = {
            "itinerary_id": "de-eu-oj",
            "legs": [
                {"segments": [{"operating_flight_no": "IB6888", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T18:30:00"}]},
                {"segments": [{"operating_flight_no": "HU7938", "dep_iata": "PRG", "arr_iata": "PVG", "dep_local": "2027-02-12T13:00:00", "arr_local": "2027-02-13T07:00:00"}]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 4900, "verification_tier": "REFRESHED"}],
        }
        ev_de = evaluate_itinerary(it_de_oj, cfg_de, fx, require_booking_evidence=False)
        self.assertTrue(ev_de["eligible"])
        self.assertEqual(ev_de["visa_note"], "")

        # 5. Dual passport [CN, UK] (UK->GB alias): AUH (CN visa-free) + LHR (GB home) -> ZERO warning; BSZ self-transfer flagged!
        cfg_dual = copy.deepcopy(cfg_us)
        cfg_dual["user_visas"] = {"passport": ["CN", "UK"], "held": [], "unsupported": []}
        it_dual_clean = {
            "itinerary_id": "dual-auh-lhr",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-05T01:00:00", "arr_local": "2027-02-05T07:00:00"},
                    {"operating_flight_no": "EY11", "dep_iata": "AUH", "arr_iata": "LHR", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T14:30:00"},
                ]},
                {"segments": [{"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T21:00:00", "arr_local": "2027-02-13T16:30:00"}]},
            ],
            "tickets": [{"seller": "Etihad Direct", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": 5400, "verification_tier": "REFRESHED"}],
        }
        ev_dual_clean = evaluate_itinerary(it_dual_clean, cfg_dual, fx, require_booking_evidence=False)
        self.assertTrue(ev_dual_clean["eligible"])
        self.assertEqual(ev_dual_clean["visa_note"], "")

        it_dual_bsz = {
            "itinerary_id": "dual-bsz-self",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "CZ6005", "dep_iata": "PVG", "arr_iata": "BSZ", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T13:00:00"},
                    {"operating_flight_no": "VF278", "dep_iata": "BSZ", "arr_iata": "LHR", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-05T21:30:00", "self_transfer": True},
                ]},
                {"segments": [{"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T21:00:00", "arr_local": "2027-02-13T16:30:00"}]},
            ],
            "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "currency": "CNY", "price_orig": 4800, "verification_tier": "REFRESHED"}],
        }
        # Dual [CN, GB]: BSZ is visa-free via GB passport, while ICN->CJU domestic entry flags K-ETA (not visa-free at ICN)!
        ev_dual_bsz = evaluate_itinerary(it_dual_bsz, cfg_dual, fx, require_booking_evidence=False)
        self.assertTrue(ev_dual_bsz["eligible"], ev_dual_bsz["elimination_reasons"])
        self.assertNotIn("BSZ", ev_dual_bsz["visa_note"])  # GB passport enters Kyrgyzstan visa-free!
        # Unlisted dual [CN, BR] stays conservative on BSZ!
        cfg_dual_br = copy.deepcopy(cfg_dual)
        cfg_dual_br["user_visas"] = {"passport": ["CN", "BR"], "held": [], "unsupported": []}
        ev_dual_br_bsz = evaluate_itinerary(it_dual_bsz, cfg_dual_br, fx, require_booking_evidence=False)
        self.assertIn("BSZ", ev_dual_br_bsz["visa_note"])

        # Dual [CN, GB] flying PVG -> ICN -> CJU MUST flag ICN->CJU domestic entry (port-limited CJU waiver does NOT cover ICN; GB needs K-ETA!)
        it_dual_cju = {
            "itinerary_id": "dual-icn-cju",
            "legs": [
                {"segments": [
                    {"operating_flight_no": "OZ362", "dep_iata": "PVG", "arr_iata": "ICN", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T15:00:00"},
                    {"operating_flight_no": "OZ8901", "dep_iata": "ICN", "arr_iata": "CJU", "dep_local": "2027-02-05T17:30:00", "arr_local": "2027-02-05T18:40:00"},
                ]},
                {"segments": [{"operating_flight_no": "9C8568", "dep_iata": "CJU", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-12T12:30:00"}]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 2100, "verification_tier": "REFRESHED"}],
        }
        ev_dual_cju = evaluate_itinerary(it_dual_cju, cfg_dual, fx, require_booking_evidence=False)
        self.assertTrue(ev_dual_cju["eligible"], ev_dual_cju["elimination_reasons"])
        self.assertIn("⚠境内中转需电子授权(K-ETA·ICN→CJU)", ev_dual_cju["visa_note"])

        # Port-limited return exit (PVG->CJU // CJU->ICN->PVG) MUST still flag ICN for BOTH CN-only and dual [CN, GB]!
        it_cju_ret_icn = {
            "itinerary_id": "cju-ret-icn",
            "legs": [
                {"segments": [{"operating_flight_no": "9C8567", "dep_iata": "PVG", "arr_iata": "CJU", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T12:30:00"}]},
                {"segments": [
                    {"operating_flight_no": "OZ8902", "dep_iata": "CJU", "arr_iata": "ICN", "dep_local": "2027-02-12T08:00:00", "arr_local": "2027-02-12T09:10:00"},
                    {"operating_flight_no": "OZ361", "dep_iata": "ICN", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-12T13:10:00"},
                ]},
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "currency": "CNY", "price_orig": 2200, "verification_tier": "REFRESHED"}],
        }
        cfg_cn_clean = copy.deepcopy(cfg_us)
        cfg_cn_clean["user_visas"] = {"passport": "CN", "held": [], "unsupported": []}
        ev_cn_cju_ret = evaluate_itinerary(it_cju_ret_icn, cfg_cn_clean, fx, require_booking_evidence=False)
        self.assertTrue(ev_cn_cju_ret["eligible"], ev_cn_cju_ret["elimination_reasons"])
        self.assertIn("ICN", ev_cn_cju_ret["visa_note"])
        self.assertTrue(has_pending_transit_visa(ev_cn_cju_ret))
        ev_dual_cju_ret = evaluate_itinerary(it_cju_ret_icn, cfg_dual, fx, require_booking_evidence=False)
        self.assertTrue(ev_dual_cju_ret["eligible"], ev_dual_cju_ret["elimination_reasons"])
        self.assertIn("ICN", ev_dual_cju_ret["visa_note"])
        self.assertTrue(has_pending_transit_visa(ev_dual_cju_ret))

        # 6. End-to-end CLI `query` (effective unsupported subtracts home/held!) AND `update` passport toggle/validation
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            cfg_q = copy.deepcopy(cfg_us)
            cfg_q["user_visas"] = {"passport": "US", "held": ["SCHENGEN"], "unsupported": ["US", "FR", "CA"]}
            cfg_p = root / "us_cfg.yaml"
            in_p = root / "us_in.json"
            cfg_p.write_text(yaml.safe_dump(cfg_q, allow_unicode=True), encoding="utf-8")
            in_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-20T13:30:00Z",
                        "itineraries": [it_us_jfk],
                        "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            res = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "query", "--config", str(cfg_p), "--input", str(in_p)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            # US (home passport) & FR (covered by SCHENGEN) MUST be subtracted -> only 加拿大 shown!
            self.assertIn("证件口径：美国护照｜已有签证：申根｜未持/避开：加拿大｜策略：ANNOTATE_ONLY", res.stdout)

            # Verify cmd_update toggles user_visas.passport between list [CN,US], padded scalar " US ", null, and rejects int/bool!
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "init", "pp-toggle", "--config", str(cfg_p)],
                env=env, capture_output=True, text=True, encoding="utf-8", check=True,
            )
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", "user_visas.passport=[CN,US]", "--reason", "DUAL"],
                env=env, capture_output=True, text=True, encoding="utf-8", check=True,
            )
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", " user_visas.passport = US ", "--reason", "SINGLE"],
                env=env, capture_output=True, text=True, encoding="utf-8", check=True,
            )
            saved_pp = yaml.safe_load((root / "monitors/pp-toggle/config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(saved_pp["user_visas"]["passport"], "US")
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", "user_visas.passport=[CN,US]", "--reason", "DUAL2"],
                env=env, capture_output=True, text=True, encoding="utf-8", check=True,
            )
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", "user_visas.passport=null", "--reason", "RESET"],
                env=env, capture_output=True, text=True, encoding="utf-8", check=True,
            )
            saved_null = yaml.safe_load((root / "monitors/pp-toggle/config.yaml").read_text(encoding="utf-8"))
            self.assertIsNone(saved_null["user_visas"]["passport"])
            p_bad_int = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", "user_visas.passport=123", "--reason", "BAD"],
                env=env, capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(p_bad_int.returncode, 0)
            self.assertIn("expects a country-code string", p_bad_int.stderr)
            p_bad_bool = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "update", "pp-toggle", "--set", "user_visas.passport=true", "--reason", "BAD"],
                env=env, capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(p_bad_bool.returncode, 0)
            self.assertIn("expects a country-code string", p_bad_bool.stderr)

    def test_v1_rev11_fast_search_bilingual_mcp_and_advisor(self) -> None:
        """Verify zero-API-key fast search (Google/Kiwi/Ryanair/Wizz), advisor, bilingual Excel+chart, notify, MCP stdio, and showcase assets."""
        import copy
        import re
        from unittest import mock
        import zipfile

        import search_engine as se
        from excel_exporter import CORE_SHEETS_EN, verify_excel_workbook
        from ranking_engine import localize_structure_text, localize_visa_note
        from travel_bridge import sanitize_text

        project_root = SCRIPTS_DIR.parents[3]
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        mcp_path = SCRIPTS_DIR / "mcp_server.py"

        # 1. Google Flights Protobuf `tfs` encoder & URL builder (one-way, round-trip, open-jaw=MULTI_CITY, unpadded)
        import base64

        tfs_ow = se.encode_google_tfs(
            [{"origin": "PVG", "destination": "MAD", "date": "2027-02-05", "max_stops": 1, "airlines": ["MU", "IB"]}],
            cabin="ECONOMY", adults=1,
        )
        self.assertTrue(tfs_ow and "=" not in tfs_ow)
        tfs_oj = se.encode_google_tfs(
            [
                {"origin": "PVG", "destination": "MAD", "date": "2027-02-05"},
                {"origin": "PRG", "destination": "PVG", "date": "2027-02-12"},
            ],
            cabin="BUSINESS", adults=2,
        )
        self.assertNotIn("=", tfs_oj)
        oj_raw = base64.urlsafe_b64decode(tfs_oj + "=" * (-len(tfs_oj) % 4))
        # Field 19 (tag 0x98 0x01) MUST encode trip_val=3 (MULTI_CITY) for open-jaw!
        self.assertIn(b"\x98\x01\x03", oj_raw)
        gf_url = se.build_google_flights_url(
            [
                {"origin": "PVG", "destination": "MAD", "date": "2027-02-05"},
                {"origin": "PRG", "destination": "PVG", "date": "2027-02-12"},
            ],
            cabin="BUSINESS", adults=2, currency="EUR",
        )
        self.assertIn("https://www.google.com/travel/flights/search?tfs=", gf_url)
        self.assertIn("curr=EUR", gf_url)

        # 2. Google Flights RPC batchexecute + HTML ds:1 + CAPTCHA circuit-breaker + Price Insights + Calendar
        sample_gf_payload = [
            None,
            None,
            [
                [
                    [
                        [
                            "MU",
                            ["China Eastern"],
                            [
                                [None, None, None, "PVG", None, None, "MAD", None, [11, 30], None, [19, 15], 885, None, None, None, None, None, "A350", None, None, [2027, 2, 5], [2027, 2, 5], ["MU", "709", None, "China Eastern"]],
                            ],
                            None, None, None, None, None, None, None, 885,
                        ],
                        [[None, 4280], "token-abc"],
                    ]
                ]
            ],
            None, None,
            [4280, "low", [4900, 6200]],
        ]
        rpc_envelope = ')]}\'\n123\n' + json.dumps([["wrb.fr", "GetShoppingResults", json.dumps(sample_gf_payload), None, None, None, "generic"]])
        parsed_rpc = se.parse_google_batchexecute(rpc_envelope)
        self.assertEqual(len(parsed_rpc), 1)
        gf_its, gf_ins = se.decode_google_payload(parsed_rpc[0], currency="CNY", booking_url=gf_url)
        self.assertEqual(len(gf_its), 1)
        self.assertEqual(gf_its[0]["legs"][0]["segments"][0]["operating_flight_no"], "MU709")
        self.assertEqual(gf_its[0]["tickets"][0]["price_orig"], "4280.0")
        self.assertIsNotNone(gf_ins)
        self.assertEqual(gf_ins["level"], "low")
        self.assertEqual(gf_ins["typical_low"], 4900.0)
        self.assertEqual(gf_ins["typical_high"], 6200.0)

        # HTML ds:1 happy path AND strict CAPTCHA circuit-breaker
        html_ok = f"<html><script>AF_initDataCallback({{key:'ds:1', hash:'1', data:{json.dumps(sample_gf_payload)}, sideChannel:{{}}}});</script></html>"
        ds1 = se.parse_google_html_ds1(html_ok)
        self.assertEqual(len(se.decode_google_payload(ds1, currency="CNY")[0]), 1)
        with self.assertRaises(se.ProviderChallengeError) as cm_cap:
            se.parse_google_html_ds1("<html><head><title>Verifying...</title></head><body>captcha</body></html>")
        self.assertEqual(cm_cap.exception.status, "BLOCKED_BY_CAPTCHA")

        with self.assertRaises(se.ProviderChallengeError) as cm_err:
            se.parse_google_batchexecute(')]}\'\n[["er",null,null,null,null,400,null,null,null,13]]')
        self.assertEqual(cm_err.exception.status, "UPSTREAM_CHALLENGE")

        cal_pts = se.parse_google_calendar_payload([None, [["2027-02-05", "2027-02-12", [[None, 4390]]], ["2027-02-06", "2027-02-13", [[None, 4120]]]]], currency="CNY")
        self.assertEqual(len(cal_pts), 2)
        self.assertEqual(cal_pts[1]["price"], 4120.0)

        # 3. Kiwi virtual interline + Ryanair one-way/round-trip + Wizz Air one-way/round-trip safety
        kiwi_raw = {
            "currency": "CNY",
            "itineraries": [
                {
                    "price": 3890,
                    "bookingUrl": "https://www.kiwi.com/deep/1",
                    "outbound": {
                        "segments": [
                            {"from": "PVG", "to": "STN", "departureTime": "2027-02-05T10:00:00", "arrivalTime": "2027-02-05T16:30:00", "carrier": "MU", "flightNumber": "551", "durationSeconds": 45000},
                            {"from": "STN", "to": "MAD", "departureTime": "2027-02-05T20:00:00", "arrivalTime": "2027-02-05T23:25:00", "carrier": "FR", "flightNumber": "5996", "durationSeconds": 8700},
                        ]
                    },
                }
            ],
        }
        k_its = se.parse_kiwi_response(kiwi_raw)
        self.assertEqual(len(k_its), 1)
        self.assertEqual(k_its[0]["purchase_structure"], "DIY2")
        self.assertTrue(k_its[0]["legs"][0]["segments"][1].get("self_transfer"))
        self.assertEqual(se.parse_kiwi_response(kiwi_raw, max_stops=0), [])
        self.assertEqual(len(se.parse_kiwi_response(kiwi_raw, airlines=["FR"])), 1)
        self.assertEqual(se.parse_kiwi_response(kiwi_raw, airlines=["CA"]), [])

        ry_raw = {
            "fares": [
                {
                    "outbound": {
                        "departureAirport": {"iataCode": "STN"},
                        "arrivalAirport": {"iataCode": "BCN"},
                        "departureDate": "2027-02-05T07:15:00",
                        "arrivalDate": "2027-02-05T10:25:00",
                        "flightNumber": "FR 9014",
                        "price": {"value": 16.99, "currencyCode": "EUR"},
                    },
                    "inbound": {
                        "departureAirport": {"iataCode": "BCN"},
                        "arrivalAirport": {"iataCode": "STN"},
                        "departureDate": "2027-02-12T18:00:00",
                        "arrivalDate": "2027-02-12T19:15:00",
                        "flightNumber": "FR 9015",
                        "price": {"value": 19.99, "currencyCode": "EUR"},
                    },
                    "summary": {"price": {"value": 36.98, "currencyCode": "EUR"}},
                }
            ]
        }
        ry_its, ry_cal = se.parse_ryanair_fares(ry_raw, is_roundtrip=True)
        self.assertEqual(len(ry_its), 1)
        self.assertEqual(len(ry_its[0]["legs"]), 2)
        self.assertEqual(ry_its[0]["tickets"][0]["price_orig"], "36.98")
        self.assertEqual(ry_cal[0]["return_date"], "2027-02-12")

        wizz_raw = {
            "outboundFlights": [
                {"departureStation": "BUD", "arrivalStation": "LTN", "departureDates": ["2027-02-05T06:10:00"], "price": {"amount": 24.99, "currencyCode": "EUR"}}
            ],
            "returnFlights": [
                {"departureStation": "LTN", "arrivalStation": "BUD", "departureDates": ["2027-02-12T20:10:00"], "price": {"amount": 29.99, "currencyCode": "EUR"}}
            ],
        }
        w_rt_its, w_cal = se.parse_wizzair_timetable(wizz_raw, target_date="2027-02-05", target_return_date="2027-02-12")
        self.assertEqual(len(w_rt_its), 1)
        self.assertEqual(len(w_rt_its[0]["legs"]), 2)
        self.assertEqual(w_rt_its[0]["tickets"][0]["price_orig"], "54.98")
        self.assertEqual(len(w_cal), 1)
        # Round-trip search with missing returnFlights MUST NOT leak a 1-way Wizz Air fare!
        w_no_ret, _ = se.parse_wizzair_timetable({"outboundFlights": wizz_raw["outboundFlights"], "returnFlights": []}, target_date="2027-02-05", target_return_date="2027-02-12")
        self.assertEqual(w_no_ret, [])

        # 4. Concurrent orchestrator partial degradation + strict single-shot CAPTCHA circuit-breaker + curr param!
        gf_calls: list[str] = []

        def _fake_http(url: str, *, method: str = "GET", headers=None, data=None, timeout: float = 15.0, want_response_headers: bool = False, follow_redirects: bool = True):
            if "google.com" in url:
                gf_calls.append(url)
                return (429, b"Too Many Requests", {})
            if "mcp.kiwi.com" in url:
                body_txt = (data or b"").decode("utf-8", errors="replace")
                if '"initialize"' in body_txt:
                    return (200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {"mcp-session-id": "sid-1"})
                rpc = {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps(kiwi_raw)}]}}
                return (200, json.dumps(rpc).encode("utf-8"), {})
            if "ryanair.com" in url:
                return (200, json.dumps(ry_raw).encode("utf-8"), {})
            if "wizzair.com" in url:
                return (200, json.dumps(wizz_raw).encode("utf-8"), {})
            return (404, b"", {})

        with mock.patch.object(se, "_http_request", side_effect=_fake_http):
            conc = se.search_flights_concurrent("STN", "BCN", "2027-02-05", providers="all", currency="THB")
            # Google 429 MUST circuit-break immediately on Path A (ONLY 1 Google call, ZERO Path B fall-through!) and include curr=THB
            self.assertEqual(len(gf_calls), 1, f"Expected strict 1-shot circuit break, got: {gf_calls}")
            self.assertIn("curr=THB", gf_calls[0])
            st_map = {p["provider"]: p["status"] for p in conc["provider_statuses"]}
            self.assertEqual(st_map["Google_Flights"], "RATE_LIMITED")
            self.assertEqual(st_map["Kiwi"], "PRICED")
            self.assertEqual(st_map["Ryanair"], "PRICED")
            self.assertEqual(st_map["WizzAir"], "PRICED")
            self.assertGreaterEqual(conc["itineraries_count"], 3)

            # Airline filter MU skips Ryanair & Wizz Air without querying them
            conc_mu = se.search_flights_concurrent("PVG", "MAD", "2027-02-05", providers="ryanair,wizzair", airlines=["MU"])
            self.assertEqual(conc_mu["itineraries_count"], 0)
            self.assertTrue(all(p["method"] == "FILTERED_BY_AIRLINES" for p in conc_mu["provider_statuses"]))

            cal_conc = se.search_price_calendar("STN", "BCN", "2027-02-05", "2027-02-12", providers="google,ryanair,wizzair", currency="EUR")
            self.assertGreaterEqual(cal_conc["calendar_days_count"], 2)
            # Round-trip calendar pairs Wizz Air (outbound+return) and NEVER mixes 1-way points when returnFlights absent
            cal_rt = se.search_price_calendar("BUD", "LTN", "2027-02-05", "2027-02-05", return_trip_days=7, providers="wizzair", currency="EUR")
            self.assertEqual(cal_rt["calendar_days_count"], 1)
            self.assertEqual(cal_rt["calendar"][0]["return_date"], "2027-02-12")
            self.assertEqual(cal_rt["calendar"][0]["price"], 54.98)

        # 5. Deterministic Booking-Timing Advisor
        self.assertEqual(se.compute_buy_recommendation(current_lowest_cny=None, days_remaining=60)["action"], "INSUFFICIENT_DATA")
        self.assertEqual(se.compute_buy_recommendation(current_lowest_cny="4200", days_remaining=20)["action"], "BOOK_SOON")
        self.assertEqual(
            se.compute_buy_recommendation(current_lowest_cny="4200", days_remaining=60, price_insights={"level": "low"})["action"],
            "BUY_NOW",
        )
        self.assertEqual(
            se.compute_buy_recommendation(
                current_lowest_cny="4800", days_remaining=40,
                history_stats={"percentile": 50.0, "sample_count": 4},
                recent_prices_cny=["4300", "4500", "4800"],
            )["action"],
            "BOOK_SOON",
        )
        self.assertEqual(
            se.compute_buy_recommendation(
                current_lowest_cny="5900", days_remaining=75,
                history_stats={"percentile": 85.0, "sample_count": 6},
                price_insights={"level": "high"},
            )["action"],
            "WATCH_WAIT",
        )

        # 6. Visa / structure English localization (all non-CN/unknown/multi-regime cases) & sanitize_text PII/path redaction
        self.assertIn("UK visa required for London airport swap (LHR→STN)", localize_visa_note("⚠伦敦跨机场需英签(LHR→STN)", "en"))
        self.assertIn("US transit visa required (JFK)", localize_visa_note("⚠过境需美国签(JFK)", "en"))
        for zh_alert in (
            "⚠跨机场换场核签(美国护照·LHR→STN)",
            "⚠自转入境核签(美国护照·BSZ)",
            "⚠需爱尔兰签证(DUB入境)",
            "⚠需土耳其电子签(IST入境)",
            "⚠多签区需英国签证(LHR入境)",
            "⚠多签区需泰国落地签(BKK入境)",
            "⚠未知机场国籍核签(ZZZ)",
            "目的地需港澳通行证(HKG)",
        ):
            en_alert = localize_visa_note(zh_alert, "en")
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_alert)), f"Leaked CJK in {zh_alert!r} -> {en_alert!r}")
        self.assertIn("Separate tickets", localize_structure_text("分票拼接（2张独立票）", "en"))
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", localize_structure_text("平台分票打包(1笔下单·往返分票·2段)", "en"))))
        redacted = sanitize_text(r"Path C:\demo\workspace\secret.db email user@example.com passport:E12345678 passport holder fare ¥4180")
        self.assertNotIn(r"C:\demo", redacted)
        self.assertNotIn("user@example.com", redacted)
        self.assertNotIn("E12345678", redacted)
        self.assertIn("passport holder", redacted)
        self.assertIn("¥4180", redacted)

        # 7. Bilingual Excel (--lang en & zh) + embedded LineChart + buy-advice + notify --dry-run + MCP stdio server
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            tk = "rev11-bilingual"
            cfg = copy.deepcopy(_sample_config())
            cfg["task_key"] = tk
            cfg["route_label"] = "PVG <-> Europe"
            cfg["rank_mode"] = "ITINERARY_TOP10"
            cfg["legs"][0]["departure_windows"] = [
                {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
            ]
            cfg["legs"][1]["departure_windows"] = [
                {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
            ]
            cfg["legs"][1]["arrival_window"] = {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
            cfg["schedule"]["anchor_date"] = "2027-02-05"
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

            def _run_cli(*cli_args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), *cli_args],
                    capture_output=True, text=True, encoding="utf-8", env=env, check=True,
                )

            _run_cli("init", tk, "--config", str(cfg_p))

            it_lhr_stn = {
                "itinerary_id": "rev11-lhr-stn",
                "legs": [
                    {"segments": [
                        {"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T17:30:00"},
                        {"operating_flight_no": "FR201", "dep_iata": "STN", "arr_iata": "MAD", "dep_local": "2027-02-06T08:00:00", "arr_local": "2027-02-06T11:30:00"},
                    ]},
                    {"segments": [
                        {"operating_flight_no": "IB6889", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"},
                    ]},
                ],
                "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "4700", "baggage_summary": "仅随身小包", "booking_url": "https://www.kiwi.com/1"}],
            }
            it_bag = {
                "itinerary_id": "rev11-bag",
                "legs": [
                    {"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T19:00:00"}]},
                    {"segments": [{"operating_flight_no": "MU710", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
                ],
                "tickets": [{"seller": "China Eastern", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "5100", "baggage_summary": "含1×23kg免费托运", "booking_url": "https://www.ceair.com/1"}],
            }

            # Ingest 2 runs so embedded LineChart is generated on Run Summary!
            for idx, (rid, r_utc, p_low) in enumerate([
                (f"{tk}_20261219T0000Z", "2026-12-19T00:00:00+00:00", "4700"),
                (f"{tk}_20261220T0000Z", "2026-12-20T00:00:00+00:00", "4180"),
            ]):
                it_a = copy.deepcopy(it_lhr_stn)
                it_a["tickets"][0]["price_orig"] = p_low
                in_p = root / f"in_{idx}.json"
                in_p.write_text(json.dumps({
                    "run_utc": r_utc,
                    "price_insights": {"level": "low", "typical_range": [4800, 6200]},
                    "itineraries": [it_a, it_bag],
                    "coverage": [{"unit_key": "Google_Flights|BASE|PVG|EUROPE|2027-02-05", "source": "Google_Flights", "dep_iata": "PVG", "status": "PRICED"}],
                }, ensure_ascii=False), encoding="utf-8")
                res_ing = json.loads(_run_cli(
                    "ingest", tk, "--run-id", rid, "--input", str(in_p),
                    "--export-excel", "--render-brief", "--lang", "en",
                ).stdout)
                self.assertTrue(res_ing["excel"]["verified"], res_ing["excel"]["verify_errors"])
                self.assertEqual(res_ing["excel"]["lang"], "en")
                if idx == 1:
                    self.assertTrue(res_ing["excel"]["has_trend_chart"])
                    xlsx_en = Path(res_ing["excel"]["excel_path"])
                    with zipfile.ZipFile(xlsx_en, "r") as zf:
                        self.assertTrue(any(n.startswith("xl/charts/chart") for n in zf.namelist()), zf.namelist())
                    self.assertIn("Flight Deals", res_ing["brief"])
                    self.assertIn("Booking Advice: [BUY_NOW", res_ing["brief"])
                    self.assertIn("UK visa required for London airport swap (LHR→STN)", res_ing["brief"])

            # Standalone buy-advice & notify --dry-run across all 5 webhook providers
            ba_out = json.loads(_run_cli("buy-advice", tk, "--lang", "en").stdout)
            self.assertEqual(ba_out["recommendation"]["action"], "BUY_NOW")
            self.assertEqual(ba_out["lang"], "en")
            for prov in ("generic", "telegram", "feishu", "discord", "bark"):
                nf_args = ["notify", tk, "--provider", prov, "--lang", "en", "--dry-run"]
                if prov == "telegram":
                    nf_args.extend(["--chat-id", "12345"])
                nf_out = json.loads(_run_cli(*nf_args).stdout)
                self.assertTrue(nf_out["dry_run"])
                self.assertEqual(nf_out["provider"], prov)

            # SSRF & cleartext HTTP guard on cmd_notify (incl. loopback, link-local, and multicast!)
            for bad_hook in ("http://example.com/hook", "https://127.0.0.1/hook", "https://localhost/hook", "https://169.254.169.254/latest", "https://224.0.0.1/hook"):
                p_ssrf = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), "notify", tk, "--webhook-url", bad_hook],
                    capture_output=True, text=True, encoding="utf-8", env=env,
                )
                self.assertNotEqual(p_ssrf.returncode, 0, f"SSRF hook should have been rejected: {bad_hook}")

            # 8. Real stdio MCP server subprocess test (newline-delimited + Content-Type/Content-Length framed + bad flag safety)
            mcp_out_dir = root / "mcp_exports"
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {
                        "name": "rank_and_export_excel",
                        "arguments": {
                            "config": cfg,
                            "itineraries": [it_lhr_stn, it_bag],
                            "price_insights": {"level": "low"},
                            "lang": "en",
                            "export_excel_dir": str(mcp_out_dir),
                        },
                    },
                },
                {
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "manage_flight_monitor", "arguments": {"action": "buy_advice", "task_key": tk, "lang": "en"}},
                },
                {
                    "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                    "params": {"name": "manage_flight_monitor", "arguments": {"action": "status", "task_key": "--help"}},
                },
            ]
            # Mix newline-delimited (first 3) and Content-Type + Content-Length framed (last 4)
            raw_in = bytearray()
            for i, m in enumerate(msgs):
                b = json.dumps(m, ensure_ascii=False).encode("utf-8")
                if i < 3:
                    raw_in.extend(b + b"\n")
                else:
                    raw_in.extend(f"Content-Type: application/json\r\nContent-Length: {len(b)}\r\n\r\n".encode("ascii") + b)
            p_mcp = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(mcp_path)],
                input=bytes(raw_in), capture_output=True, env=env, check=True,
            )
            # Parse mixed responses back out
            out_b = p_mcp.stdout
            pos = 0
            responses: dict[int, dict[str, Any]] = {}
            while pos < len(out_b):
                while pos < len(out_b) and out_b[pos:pos + 1] in (b"\r", b"\n", b" "):
                    pos += 1
                if pos >= len(out_b):
                    break
                if out_b[pos:pos + 15].lower() == b"content-length:":
                    hdr_end = out_b.index(b"\r\n\r\n", pos)
                    cl = int(out_b[pos:hdr_end].decode("ascii").split(":", 1)[1].strip())
                    body_start = hdr_end + 4
                    obj = json.loads(out_b[body_start:body_start + cl].decode("utf-8"))
                    pos = body_start + cl
                else:
                    nl = out_b.find(b"\n", pos)
                    chunk = out_b[pos:] if nl == -1 else out_b[pos:nl]
                    obj = json.loads(chunk.decode("utf-8"))
                    pos = len(out_b) if nl == -1 else nl + 1
                if "id" in obj:
                    responses[int(obj["id"])] = obj
            self.assertEqual(sorted(responses.keys()), [1, 2, 3, 4, 5, 6])
            self.assertEqual(responses[1]["result"]["serverInfo"]["name"], "flight-monitor")
            self.assertEqual(len(responses[3]["result"]["tools"]), 4)
            r4_payload = json.loads(responses[4]["result"]["content"][0]["text"])
            self.assertFalse(responses[4]["result"]["isError"])
            self.assertTrue(r4_payload["excel"]["verified"], r4_payload["excel"])
            self.assertIn("Flight Deals", r4_payload["brief"])
            r5_payload = json.loads(responses[5]["result"]["content"][0]["text"])
            self.assertEqual(r5_payload["recommendation"]["action"], "BUY_NOW")
            self.assertTrue(responses[6]["result"]["isError"])

        # 9. Lazy import guard still excludes search_engine on --help / doctor + cross-platform/showcase assets exist & verify
        lazy_probe = (
            f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); import flight_cli\n"
            "rc = flight_cli.main(['doctor'])\n"
            "for mod in ('search_engine', 'openpyxl', 'excel_exporter', 'yaml'):\n"
            "    assert mod not in sys.modules, f'{mod} eagerly imported!'\n"
            "assert rc == 0\n"
        )
        subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", lazy_probe], capture_output=True, text=True, check=True)

        self.assertTrue((project_root / "fcli.sh").is_file())
        self.assertTrue((project_root / "LICENSE").is_file())
        self.assertTrue((project_root / ".github" / "workflows" / "ci.yml").is_file())
        self.assertTrue((project_root / ".github" / "workflows" / "canary.yml").is_file())
        # Strictly separated EN & ZH showcase visuals (zero mixed-language root WebPs!)
        for lang_sub in ("en", "zh"):
            for img_name in ("hero-workflow.webp", "html-dashboard.webp", "excel-top-picks.webp"):
                img_p = project_root / "docs" / "images" / lang_sub / img_name
                self.assertTrue(img_p.is_file() and 10_000 < img_p.stat().st_size < 500_000, f"Invalid showcase image: {img_p}")
        for lang_code, sample_name, html_name in [
            ("en", "sample-flight-deals-en.xlsx", "sample-flight-deals-en.html"),
            ("zh", "sample-flight-deals-zh.xlsx", "sample-flight-deals-zh.html"),
        ]:
            sp = project_root / "docs" / "examples" / sample_name
            hp = project_root / "docs" / "examples" / html_name
            self.assertTrue(sp.is_file(), f"Missing sample workbook: {sp}")
            self.assertTrue(hp.is_file() and hp.stat().st_size > 10_000, f"Missing sample HTML dashboard: {hp}")
            htxt = hp.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?<![a-z])[a-z]:[/\\]", htxt.lower()), f"Host drive leak in {html_name}")
            if lang_code == "en":
                self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", htxt)), f"CJK leaked in {html_name}")
            # Verify sample workbook integrity (every core sheet exists, zero formula errors, valid hyperlinks)
            from openpyxl import load_workbook as _lw
            wb_s = _lw(sp, read_only=True)
            try:
                counts = {sn: max(0, (wb_s[sn].max_row or 1) - 1) for sn in wb_s.sheetnames}
            finally:
                wb_s.close()
            v_errs = verify_excel_workbook(sp, counts, lang=lang_code)
            self.assertEqual(v_errs, [], f"{sample_name} failed verification: {v_errs}")
            if lang_code == "en":
                for cs in CORE_SHEETS_EN:
                    self.assertIn(cs, counts)
            with zipfile.ZipFile(sp, "r") as zf:
                self.assertTrue(any(n.startswith("xl/charts/chart") for n in zf.namelist()), f"{sample_name} missing trend chart")
                # Hard privacy assertion: zero personal usernames or host paths inside shipped sample .xlsx XML
                for member in zf.namelist():
                    if member.endswith(".xml"):
                        xml_txt = zf.read(member).decode("utf-8", errors="ignore").lower()
                        for forbidden in ("/users/", "appdata", "local\\temp"):
                            self.assertNotIn(forbidden, xml_txt, f"Privacy leak {forbidden!r} in {sample_name}:{member}")
                        self.assertIsNone(
                            re.search(r"(?<![a-z])[a-z]:[/\\]", xml_txt),
                            f"Absolute Windows drive path leaked in {sample_name}:{member}",
                        )

    def test_v1_rev12_multi_airport_baggage_multipassport_html_and_packaging(self) -> None:
        """Verify all 5 v1.0 final upgrades: multi-airport open-jaw sweep & concurrency caps, 54-carrier baggage estimator, 40+ multi-passport ETA matrix, offline HTML dashboard, flex-date advisor & uvx/wheel packaging."""
        import copy
        import re
        from unittest import mock

        import search_engine as se
        from excel_exporter import verify_excel_workbook
        from html_exporter import export_interactive_html
        from ranking_engine import (
            estimate_checked_bag_addon,
            load_baggage_fees,
            load_multi_passport_visa_policy,
            localize_visa_note,
            multi_passport_airside_ok,
            multi_passport_country_status,
        )

        project_root = SCRIPTS_DIR.parents[3]
        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. Region presets (every documented preset exists & all IATAs valid in airports.min.json; MED never shadows Medina!)
        from time_gate import load_airports
        ap_db = load_airports()
        self.assertEqual(se.DEFAULT_MAX_CONCURRENCY, 6)
        self.assertEqual(se.PROVIDER_HARD_CEILING["kiwi"], 8)
        self.assertEqual(se.PROVIDER_HARD_CEILING["google"], 2)
        self.assertEqual(set(se.REGION_PRESETS) & set(ap_db), set(), "No REGION_PRESETS key may shadow a real airport IATA!")
        self.assertEqual(se.expand_airport_spec("MED"), ["MED"])
        self.assertEqual(se.expand_airport_spec("SEA"), ["SEA"])
        for req_preset in ("EUROPE", "JP", "UK", "SE_ASIA", "US_WEST", "US_EAST", "AU_NZ", "MEDITERRANEAN", "NORDIC", "GULF"):
            self.assertIn(req_preset, se.REGION_PRESETS, f"Missing documented preset: {req_preset}")
            for iata_c in se.REGION_PRESETS[req_preset]:
                self.assertIn(iata_c, ap_db, f"Preset {req_preset} contains unknown airport {iata_c}")
        # Idempotency check across EVERY preset (double expansion must NEVER corrupt Seattle or any airport!)
        for pk in se.REGION_PRESETS:
            once = se.expand_airport_spec(pk)
            twice = se.expand_airport_spec(once)
            self.assertEqual(twice, once, f"Preset {pk} failed idempotent expansion: {once} -> {twice}")
        self.assertGreaterEqual(len(se.expand_airport_spec("EUROPE")), 16)
        self.assertEqual(se.expand_airport_spec("pvg,sha,PVG"), ["PVG", "SHA"])

        g_calls = 0

        def _fake_multi_http(url: str, *, method: str = "GET", headers=None, data=None, timeout: float = 15.0, want_response_headers: bool = False, follow_redirects: bool = True):
            nonlocal g_calls
            if "google.com" in url:
                g_calls += 1
                return (429, b"Too Many Requests", {})
            if "mcp.kiwi.com" in url:
                body_txt = (data or b"").decode("utf-8", errors="replace")
                if '"initialize"' in body_txt:
                    return (200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {"mcp-session-id": "sid-multi"})
                req_obj = json.loads(body_txt)
                a = req_obj["params"]["arguments"]
                orig, dest = a["flyFrom"], a["flyTo"]
                is_in = orig in ("MAD", "BCN")
                # Return one timely flight & one late-arriving inbound flight (to test --arrive-before pruning!)
                if is_in:
                    its_k = [
                        {
                            "price": 320, "currency": "EUR", "bookingUrl": f"https://kiwi.com/u/{orig.lower()}",
                            "baggage": {"personalItem": 1, "cabinBag": 1, "checkedBag": 0},
                            "outbound": {"segments": [{"from": orig, "to": dest, "departureTime": "2027-02-12T10:00:00", "arrivalTime": "2027-02-13T05:00:00", "carrier": "MU", "flightNumber": "710", "durationSeconds": 43200}]},
                        },
                        {
                            "price": 210, "currency": "EUR", "bookingUrl": f"https://kiwi.com/u/{orig.lower()}late",
                            "baggage": {"personalItem": 1, "cabinBag": 0, "checkedBag": 0},
                            "outbound": {"segments": [{"from": orig, "to": dest, "departureTime": "2027-02-13T20:00:00", "arrivalTime": "2027-02-14T15:00:00", "carrier": "MU", "flightNumber": "712", "durationSeconds": 43200}]},
                        },
                    ]
                else:
                    its_k = [
                        {
                            "price": 340, "currency": "EUR", "bookingUrl": f"https://kiwi.com/u/{dest.lower()}",
                            "baggage": {"personalItem": 1, "cabinBag": 1, "checkedBag": 1},
                            "outbound": {"segments": [{"from": orig, "to": dest, "departureTime": "2027-02-06T09:00:00", "arrivalTime": "2027-02-06T18:00:00", "carrier": "CX", "flightNumber": "297", "durationSeconds": 54000}]},
                        }
                    ]
                rpc = {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps({"currency": "EUR", "itineraries": its_k})}]}}
                return (200, json.dumps(rpc).encode("utf-8"), {})
            return (404, b"", {})

        with mock.patch.object(se, "_http_request", side_effect=_fake_multi_http):
            ms = se.search_multi_airport(
                ["PVG", "SHA"], ["MAD", "BCN"], "2027-02-06", return_date="2027-02-12",
                open_jaw=True, arrive_before_local="2027-02-14T09:00:00", arrive_before_tz="Asia/Shanghai",
                providers="kiwi,google", max_concurrency=6,
            )
            # Shared Google circuit breaker caps total Google calls <= 2 even across 8 directional pairs!
            self.assertLessEqual(g_calls, 2, f"Google circuit breaker leaked calls: {g_calls}")
            self.assertEqual(ms["provider_summary"]["Kiwi"]["priced"], 8)
            self.assertEqual(ms["provider_summary"]["Kiwi"]["failed"], 0)
            self.assertGreater(ms["itineraries_count"], 0)
            # Late 2027-02-14T15:00 inbound MUST be pruned by --arrive-before 09:00!
            for it in ms["itineraries"]:
                arr_t = it["legs"][1]["segments"][-1]["arr_local"]
                self.assertLess(arr_t, "2027-02-14T09:00:00")
            # Kiwi checkedBag=1 on outbound & checkedBag=0 on inbound MUST parse accurately!
            self.assertIn("免费托运", ms["itineraries"][0]["tickets"][0]["baggage_summary"])
            self.assertIn("无免费托运", ms["itineraries"][0]["tickets"][1]["baggage_summary"])

            # Verify --arrive-before ALSO prunes non-open-jaw (open_jaw=False) direct itineraries!
            ms_dir = se.search_multi_airport(
                ["MAD"], ["PVG"], "2027-02-12", open_jaw=False,
                arrive_before_local="2027-02-14T09:00:00", arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=2, check_flex=True,
            )
            self.assertEqual(ms_dir["itineraries_count"], 1)
            self.assertLess(ms_dir["itineraries"][0]["legs"][-1]["segments"][-1]["arr_local"], "2027-02-14T09:00:00")
            # check_flex=True with providers="kiwi" MUST NOT call google/ryanair/wizzair!
            self.assertEqual(ms_dir["calendar_points"], [])

            # check_flex=True with ryanair MUST forward cabin, adults, max_stops, airlines & return_trip_days!
            with mock.patch.object(se, "search_price_calendar", return_value={"calendar": []}) as mock_cal:
                se.search_multi_airport(
                    ["STN"], ["BCN"], "2027-02-06", return_date="2027-02-12",
                    cabin="BUSINESS", adults=2, max_stops=0, airlines=["FR"],
                    providers="ryanair", max_concurrency=2, check_flex=True,
                )
                self.assertEqual(mock_cal.call_count, 1)
                ckw = mock_cal.call_args.kwargs
                self.assertEqual(ckw["return_trip_days"], 6)
                self.assertEqual(ckw["cabin"], "BUSINESS")
                self.assertEqual(ckw["adults"], 2)
                self.assertEqual(ckw["max_stops"], 0)
                self.assertEqual(ckw["airlines"], ["FR"])

        # 2. Flex-date ±3d savings advisor (and require_return=True guard against comparing OW vs RT!)
        flex_res = se.compute_flex_date_savings(
            target_dates=["2027-02-06"],
            current_lowest_cny="4286",
            calendar_points=[
                {"date": "2027-02-04", "return_date": "2027-02-10", "price": 3719, "currency": "CNY"},
                {"date": "2027-02-08", "return_date": "2027-02-14", "price": 4500, "currency": "CNY"},
            ],
            fx_to_cny={"CNY": 1.0},
            require_return=True,
        )
        self.assertIsNotNone(flex_res)
        self.assertEqual(flex_res["best_alt_date"], "2027-02-04")
        self.assertEqual(flex_res["shift_days"], -2)
        self.assertGreater(float(flex_res["savings_cny"]), 500.0)
        self.assertIsNone(
            se.compute_flex_date_savings(
                target_dates=["2027-02-06"],
                current_lowest_cny="4286",
                calendar_points=[{"date": "2027-02-04", "price": 1900, "currency": "CNY"}],  # one-way only!
                fx_to_cny={"CNY": 1.0},
                require_return=True,
            )
        )

        # 3. 54-carrier checked-baggage estimator: UTC long-haul (PVG->DXB 9h same continent!) & virtual-interline (MU+FR)
        bag_db = load_baggage_fees()
        self.assertGreaterEqual(len(bag_db.get("carriers") or {}), 50)
        fx_map = {"CNY": cny_identity_rate(), "EUR": FxRate("EUR", "7.80", "TEST", "https://example.test", "1", "DIRECT", "2026-12-21", "2026-12-21", "2026-12-21T00:00:00Z", "DIRECT", "7.80")}
        est_vi = estimate_checked_bag_addon(
            [{"segments": [
                {"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-06T12:20:00", "arr_local": "2027-02-06T17:45:00"},
                {"operating_flight_no": "FR5995", "dep_iata": "STN", "arr_iata": "MAD", "dep_local": "2027-02-07T06:40:00", "arr_local": "2027-02-07T10:10:00", "self_transfer": True},
            ]}],
            [{"seller": "Kiwi", "baggage_summary": "仅随身小包"}],
            fx_map,
            ticket_total_cny=Decimal("4155.00"),
            already_checked_bag=False,
        )
        self.assertIn("MU", est_vi["bag_fee_note_en"])
        self.assertIn("FR", est_vi["bag_fee_note_en"])
        # Same-continent long-haul (PVG->DXB 9h without duration_min) MUST use long_haul rate!
        est_dxb = estimate_checked_bag_addon(
            [{"segments": [{"operating_flight_no": "MU245", "dep_iata": "PVG", "arr_iata": "DXB", "dep_local": "2027-02-06T00:05:00", "arr_local": "2027-02-06T05:55:00"}]}],
            [{"seller": "OTA", "baggage_summary": "仅随身小包"}],
            fx_map,
            ticket_total_cny=Decimal("2500.00"),
            already_checked_bag=False,
        )
        self.assertEqual(est_dxb["estimated_bag_addon_cny"], "650.00")
        est_fr = estimate_checked_bag_addon(
            [{"segments": [{"operating_flight_no": "FR100", "dep_iata": "STN", "arr_iata": "BCN", "duration_min": 130}]}],
            [{"seller": "Ryanair", "baggage_summary": "仅随身小包"}],
            fx_map,
            ticket_total_cny=Decimal("500.00"),
            already_checked_bag=False,
        )
        self.assertEqual(est_fr["bag_fee_status"], "ESTIMATED")
        self.assertGreater(Decimal(est_fr["estimated_bag_addon_cny"]), Decimal("0"))
        self.assertGreater(Decimal(est_fr["estimated_with_bag_cny"]), Decimal("500.00"))
        self.assertIn("FR", est_fr["bag_fee_note_en"])

        est_incl = estimate_checked_bag_addon(
            [{"segments": [{"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD"}]}],
            [{"seller": "Cathay", "baggage_summary": "全程含1×23kg免费托运"}],
            fx_map,
            ticket_total_cny=Decimal("4286.00"),
            already_checked_bag=True,
        )
        self.assertEqual(est_incl["bag_fee_status"], "INCLUDED")
        self.assertEqual(est_incl["estimated_bag_addon_cny"], "0.00")

        # 4. 40+ global multi-passport ETA matrix & English localization zero-CJK assertion
        mp_db = load_multi_passport_visa_policy()
        self.assertGreaterEqual(len(mp_db.get("passports") or {}), 11)
        self.assertEqual(multi_passport_country_status(["US"], "JP", "HND"), ("VISA_FREE", ""))
        self.assertEqual(multi_passport_country_status(["US"], "GB", "LHR"), ("ETA", "UK ETA"))
        self.assertEqual(multi_passport_country_status(["GB"], "US", "JFK"), ("ETA", "US ESTA"))
        self.assertEqual(multi_passport_country_status(["SG"], "CN", "PVG"), ("VISA_FREE", ""))
        self.assertEqual(multi_passport_country_status(["HK"], "US", "JFK"), ("VISA_REQUIRED", ""))
        self.assertEqual(multi_passport_country_status(["DE"], "ES", "MAD"), ("VISA_FREE", ""))
        self.assertEqual(multi_passport_country_status(["BR"], "JP", "HND"), ("UNKNOWN", ""))  # Default-closed!
        self.assertTrue(multi_passport_airside_ok(["US"], "AE"))
        for eta_zh in (
            "⚠跨机场换场需电子授权(UK ETA·LHR→STN)",
            "⚠自转入境需电子授权(US ESTA·JFK)",
            "⚠双申根中转需电子授权(ETIAS (check effective date)·FRA→AMS)",
            "⚠境内中转需电子授权(K-ETA·ICN→CJU)",
            "⚠过境需电子授权(eTA·YVR)",
            "目的地电子授权(ETIAS (check effective date)·MAD)",
            "⚠境内中转入境需英签(LHR→MAN)",
            "⚠过境按白俄罗斯护照核签(刚果(金)·FIH)",
            "⚠需刚果(金)签(FIH)",
            "⚠需刚果(布)电子签(BZV入境)",
            "⚠过境按巴布亚新几内亚护照核签(赤道几内亚·SSG)",
            "⚠过境按南苏丹护照核签(索马里·MGQ)",
            "⚠过境按几内亚比绍护照核签(白俄罗斯·MSQ)",
            "⚠多签区需港澳通行证(HKG入境)",
            "⚠需港澳通行证(MFM入境)",
        ):
            eta_en = localize_visa_note(eta_zh, "en")
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", eta_en)), f"CJK leaked in visa translation: {eta_zh!r} -> {eta_en!r}")
        from ranking_engine import localize_structure_text
        for zh_st in (
            "PVG→MAD // MAD→BCN // BCN→PVG (多城)",
            "单一联程多城(1张票·含3段)",
            "单一联程单程(1张票·含2段)",
            "单一单程直飞(1张票·含1段)",
        ):
            en_st = localize_structure_text(zh_st, "en")
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_st)), f"CJK leaked in structure: {zh_st!r} -> {en_st!r}")
        # Excel formula-injection guard (_sanitize_cell)
        from excel_exporter import _sanitize_cell
        for bad_cell in ("=1+1", "@SUM(A1)", "+cmd|' /C calc'!A0", "-2+3"):
            self.assertTrue(str(_sanitize_cell(bad_cell)).startswith("'"), f"Formula not neutralized: {bad_cell!r}")
        self.assertEqual(_sanitize_cell("-10.5%"), "-10.5%")
        self.assertEqual(_sanitize_cell("+¥450"), "+¥450")

        # 5. End-to-end bilingual Excel cols O-P + offline single-file HTML dashboard (EN/ZH + XSS escape) + wheel shim lazy guard
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            tk = "rev12-e2e"
            cfg = copy.deepcopy(_sample_config())
            cfg["task_key"] = tk
            cfg["route_label"] = "PVG-EU</script><img onerror=alert(1)>"  # XSS escape test!
            cfg["baggage"] = "CARRY_ON_ONLY"  # Backpacker default: no checked bag required!
            cfg["legs"][0]["departure_windows"] = [
                {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
            ]
            cfg["legs"][1]["departure_windows"] = [
                {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
            ]
            cfg["legs"][1]["arrival_window"] = {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
            cfg["schedule"]["anchor_date"] = "2027-02-05"
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

            def _run_cli(*cli_args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), *cli_args],
                    capture_output=True, text=True, encoding="utf-8", env=env, check=True,
                )

            _run_cli("init", tk, "--config", str(cfg_p))
            in_p = root / "in.json"
            in_p.write_text(json.dumps({
                "run_utc": "2026-12-21T00:00:00Z",
                "calendar_points": [{"date": "2027-02-03", "return_date": "2027-02-10", "price": 3700, "currency": "CNY"}],
                "itineraries": [
                    {
                        "itinerary_id": "bp-bare",
                        "legs": [
                            {"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T19:00:00"}]},
                            {"segments": [{"operating_flight_no": "MU710", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]},
                        ],
                        "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4150", "baggage_summary": "仅随身小包", "booking_url": "https://kiwi.com/1"}],
                    }
                ],
                "coverage": [{"unit_key": "Kiwi|BASE|PVG|MAD|2027-02-05", "source": "Kiwi", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")

            ing = json.loads(_run_cli(
                "ingest", tk, "--run-id", f"{tk}_20261221T0000Z", "--input", str(in_p),
                "--export-excel", "--export-html", "--render-brief", "--lang", "en",
            ).stdout)
            self.assertTrue(ing["excel"]["verified"], ing["excel"]["verify_errors"])
            self.assertTrue(Path(ing["html"]["html_path"]).is_file())
            self.assertIn("Flex-date savings:", ing["brief"])
            self.assertIn("Interactive HTML", ing["brief"])
            # Verify Excel cols O & P (Est. With 20kg Bag) exist!
            wb = load_workbook(ing["excel"]["excel_path"], read_only=True)
            try:
                hdrs = [c.value for c in next(wb["Top Picks Overview"].iter_rows(min_row=1, max_row=1))]
                self.assertIn("Est. With 20kg Bag (CNY)", hdrs)
                self.assertIn("Checked-Bag Fee Estimate", hdrs)
            finally:
                wb.close()
            # Verify HTML escapes < and > inside inline JSON safely, adapts board label to ITINERARY_TOP5, and has ZERO CJK!
            ht_en = Path(ing["html"]["html_path"]).read_text(encoding="utf-8")
            self.assertNotIn("PVG-EU</script>", ht_en)
            self.assertIn("\\u003c/script\\u003e", ht_en)
            self.assertIn("Main TOP5", ht_en)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", ht_en)), "CJK leaked in English HTML dashboard")
            # MCP stdio non-object JSON array [] returns JSON-RPC -32600 without crashing!
            p_mcp_arr = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "mcp_server.py")],
                input=b"[]\n", capture_output=True, env=env, check=True,
            )
            arr_resp = json.loads(p_mcp_arr.stdout.decode("utf-8").strip())
            self.assertEqual(arr_resp["error"]["code"], -32600)
            # Standalone export-html in zh also works
            ht_zh_res = json.loads(_run_cli("export-html", tk, "--lang", "zh").stdout)
            self.assertTrue(Path(ht_zh_res["html_path"]).is_file())
            self.assertIn("机票比价交互看板", Path(ht_zh_res["html_path"]).read_text(encoding="utf-8"))

        # 6. Pure-English README.md separation check (ZERO CJK outside top '简体中文' language switch!) + wheel shim & lazy guard
        readme_en = (project_root / "README.md").read_text(encoding="utf-8")
        readme_en_no_switch = readme_en.replace("简体中文", "")
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", readme_en_no_switch)), "Chinese text leaked into pure-English README.md!")
        self.assertTrue((project_root / "flight_monitor" / "cli.py").is_file())
        self.assertTrue((project_root / "flight_monitor" / "mcp.py").is_file())

        shim_probe = (
            f"import json, sys; sys.path.insert(0, {str(project_root)!r})\n"
            "import flight_monitor.cli as fc\n"
            "rc = fc.main(['doctor'])\n"
            "for mod in ('search_engine', 'html_exporter', 'ics_exporter', 'openpyxl', 'excel_exporter', 'yaml'):\n"
            "    assert mod not in sys.modules, f'{mod} eagerly imported via flight_monitor.cli!'\n"
            "assert rc == 0\n"
        )
        p_shim = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", shim_probe], capture_output=True, text=True, check=True)
        doc_json = json.loads(p_shim.stdout)
        self.assertGreaterEqual(doc_json["multi_passport_profiles_loaded"], 11)
        self.assertGreaterEqual(doc_json["baggage_carriers_loaded"], 50)
        self.assertEqual(doc_json["status"], "OK")

    def test_v1_rev13_kiwi_schema_rt_diy3_currency_ics_and_upstream_watcher(self) -> None:
        """Verify Kiwi MCP fixed schema params, CN_HUBS/EUROPE_GATEWAYS, Smart DIY3, --display-currency, .ics export, and read-only upstream drift watcher."""
        import copy
        import re
        from unittest import mock
        from openpyxl import load_workbook

        import mcp_server
        import search_engine as se
        from fx_engine import FxRate, cny_identity_rate
        from ics_exporter import render_itinerary_ics
        from ranking_engine import compose_smart_diy3, evaluate_itinerary

        project_root = Path(__file__).resolve().parents[4]
        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. Kiwi MCP fixed native schema params (no legacy drifted keys!) + CN_HUBS / EUROPE_GATEWAYS + bogus price_insights guard
        captured_kiwi_args: list[dict[str, Any]] = []

        def _fake_kiwi_http(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, data: bytes | None = None, timeout: float = 15.0):
            body_obj = json.loads((data or b"{}").decode("utf-8"))
            if body_obj.get("method") == "tools/call":
                captured_kiwi_args.append(body_obj["params"]["arguments"])
            resp = {"jsonrpc": "2.0", "id": body_obj.get("id", 2), "result": {"content": [{"type": "text", "text": "[]"}]}}
            return 200, json.dumps(resp).encode("utf-8"), {}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sess-1")), \
             mock.patch.object(se, "_http_request", side_effect=_fake_kiwi_http):
            se.search_kiwi_direct(
                "PVG", "MAD", "2027-02-06",
                return_date="2027-02-12",
                adults=2,
                checked_bags=0,
                currency="CNY",
                max_stops=1,
                airlines=["CX", "MU"],
                departure_flex_days=1,
                return_flex_days=1,
            )
        self.assertEqual(len(captured_kiwi_args), 1)
        ka = captured_kiwi_args[0]
        self.assertEqual(ka.get("departureDateFlexDays"), 1)
        self.assertEqual(ka.get("returnDateFlexDays"), 1)
        self.assertEqual(ka.get("currency"), "CNY")
        self.assertEqual(ka.get("adults"), 2)
        self.assertEqual(ka.get("adults_hold_bags"), [0, 0])
        self.assertEqual(ka.get("max_sector_stopovers"), 1)
        self.assertEqual(ka.get("select_airlines"), "CX,MU")
        for bad_legacy_key in ("departureDateFlexRange", "returnDateFlexRange", "curr", "passengers"):
            self.assertNotIn(bad_legacy_key, ka, f"Legacy drifted Kiwi param leaked: {bad_legacy_key}")

        # New presets expand cleanly & never shadow 3-letter IATA codes
        self.assertIn("CN_HUBS", se.REGION_PRESETS)
        self.assertIn("EUROPE_GATEWAYS", se.REGION_PRESETS)
        self.assertIn("PVG", se.expand_airport_spec("CN_HUBS"))
        self.assertIn("MAD", se.expand_airport_spec("EUROPE_GATEWAYS"))

        # Bogus single-digit enum price_insights [5, None, [None, 2705]] must be rejected, valid insight preserved
        self.assertIsNone(se.extract_google_price_insights([None, None, None, None, None, [5, None, [None, 2705]]], currency="CNY"))
        valid_pi = se.extract_google_price_insights([None, None, None, None, None, [[None, 3120], 1, [[None, 3800], [None, 5400]]]], currency="CNY")
        self.assertIsNotNone(valid_pi)
        self.assertEqual(valid_pi["level"], "low")
        self.assertEqual(valid_pi["lowest_price"], 3120.0)

        # 1b. Browser-first multi-airport default (providers=None -> fast = kiwi,ryanair,wizzair; zero Google urllib hits!) + browser_verification_plan
        #     Also verify P1-5 (SE_ASIA -> Asia, NOT Europe!), P1-6 (single-pair MCP fast + browser_verification_plan), P1-8 (smart_diy3 without open_jaw)
        self.assertEqual(se.normalize_providers("fast"), ["kiwi", "ryanair", "wizzair"])
        self.assertEqual(se.normalize_providers(None, default_fast=True), ["kiwi", "ryanair", "wizzair"])
        gf_probe_hits = 0

        def _fake_fast_only_http(url: str, *, method: str = "GET", headers=None, data=None, timeout: float = 15.0, want_response_headers: bool = False, follow_redirects: bool = True):
            nonlocal gf_probe_hits
            if "google.com" in url:
                gf_probe_hits += 1
                raise AssertionError("Google Flights urllib MUST NOT be called when providers is default/fast!")
            if "mcp.kiwi.com" in url:
                body_txt = (data or b"").decode("utf-8", errors="replace")
                if '"initialize"' in body_txt:
                    return (200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {"mcp-session-id": "sid-fast"})
                rpc = {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps({"currency": "CNY", "itineraries": []})}]}}
                return (200, json.dumps(rpc).encode("utf-8"), {})
            return (404, b"", {})

        with mock.patch.object(se, "_http_request", side_effect=_fake_fast_only_http):
            ms_fast = se.search_multi_airport(
                ["PVG"], ["MAD", "BCN"], "2027-02-06", return_date="2027-02-12", smart_diy3=True, max_concurrency=2,
            )
            ms_sea = se.search_multi_airport(
                ["PVG"], "SE_ASIA", "2027-02-06", return_date="2027-02-12", max_concurrency=2,
            )
            sp_mcp = mcp_server.dispatch_tool_call(
                "search_cheap_flights",
                {"origin": "PVG", "destination": "MAD", "depart_date": "2027-02-06", "providers": None},
            )
        self.assertEqual(gf_probe_hits, 0)
        self.assertTrue(ms_fast["query"]["open_jaw"], "smart_diy3+return_date MUST auto-enable open_jaw!")
        self.assertNotIn("google", ms_fast["query"]["providers"])
        self.assertNotIn("google", sp_mcp["query"]["providers"])
        self.assertIn("browser_verification_plan", sp_mcp)
        sea_explore = (ms_sea.get("browser_verification_plan") or {}).get("google_explore_radar") or [{}]
        self.assertEqual(sea_explore[0].get("destination_hint"), "Asia", "SE_ASIA Explore hint must NOT hardcode Europe!")
        self.assertIn("Asia", sea_explore[0].get("query_fallback_url", ""), "SE_ASIA Explore fallback URL must reference Asia!")
        self.assertNotIn("Europe", sea_explore[0].get("query_fallback_url", ""))
        self.assertIn("tfs=", sea_explore[0].get("url", ""), "SE_ASIA Explore URL must use verified tfs= encoding!")
        bplan = ms_fast.get("browser_verification_plan") or {}
        self.assertIn("Allow", bplan.get("preflight_gate") or "")
        self.assertEqual((bplan.get("google_explore_radar") or [{}])[0].get("role"), "EXPANSION_RADAR_ONLY_NEVER_NARROW_POOL")
        self.assertTrue(any("tfs=" in u.get("url", "") for u in (bplan.get("google_flights_browser_urls") or [])))
        self.assertTrue(any("trip.com" in u.get("url", "") for u in (bplan.get("trip_com_browser_urls") or [])))

        # 1c. Dual-source cross-verification engine: single-source vs 2-ticket non-overlapping vs T-vs-space timestamp vs itinerary-level cross_verified_sources!
        from ranking_engine import rank_itineraries, localize_structure_text
        cfg_ds = copy.deepcopy(_sample_config())
        cfg_ds["legs"][0]["departure_windows"] = [
            {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ]
        cfg_ds["legs"][1]["departure_windows"] = [
            {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
        ]
        cfg_ds["legs"][1]["arrival_window"] = {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        fx_ds = {"CNY": cny_identity_rate("2026-12-21T00:00:00+00:00")}
        legs_ab = [
            {"segments": [{"operating_flight_no": "CX297", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-06T11:00:00", "arr_local": "2027-02-06T19:00:00"}]},
            {"segments": [{"operating_flight_no": "MU868", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12T11:30:00", "arr_local": "2027-02-13T05:25:00"}]},
        ]
        legs_ab_space = [
            {"segments": [{"operating_flight_no": "CX297", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-06 11:00", "arr_local": "2027-02-06 19:00"}]},
            {"segments": [{"operating_flight_no": "MU868", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12 11:30", "arr_local": "2027-02-13 05:25"}]},
        ]
        # Case A: 2-ticket open-jaw where Leg 0 is ONLY Kiwi & Leg 1 is ONLY Trip.com -> MUST NOT falsely claim DUAL_VERIFIED!
        it_oj_unverified = {
            "itinerary_id": "ds-oj-single",
            "purchase_structure": "DIY2",
            "legs": legs_ab,
            "tickets": [
                {"seller": "Kiwi.com (CX)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2465", "segment_indices": [0]},
                {"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2500", "segment_indices": [1]},
            ],
        }
        r_single, _ = rank_itineraries([evaluate_itinerary(it_oj_unverified, cfg_ds, fx_ds, require_booking_evidence=False)], cfg_ds)
        self.assertEqual(r_single[0]["source_verification_status"], "SINGLE_SOURCE_WARN")
        self.assertIn("⚠仅单源", r_single[0]["direct_airline_note"])
        en_single_note = localize_structure_text(r_single[0]["direct_airline_note"], "en")
        self.assertIn("Single-Source Only", en_single_note)
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_single_note)), f"CJK leaked: {en_single_note}")

        # Case B: Cross quote using SPACE timestamps ('2027-02-06 11:00') MUST match 'T' timestamps and yield DUAL_VERIFIED!
        it_oj_cross = {
            "itinerary_id": "ds-oj-cross",
            "purchase_structure": "DIY2",
            "legs": legs_ab_space,
            "tickets": [
                {"seller": "Cathay Pacific Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "2280", "segment_indices": [0]},
                {"seller": "Kiwi.com (MU)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2876", "segment_indices": [1]},
            ],
        }
        r_dual, _ = rank_itineraries(
            [
                evaluate_itinerary(it_oj_unverified, cfg_ds, fx_ds, require_booking_evidence=False),
                evaluate_itinerary(it_oj_cross, cfg_ds, fx_ds, require_booking_evidence=False),
            ],
            cfg_ds,
        )
        self.assertEqual(r_dual[0]["source_verification_status"], "DUAL_VERIFIED")
        self.assertIn("✓双源认证", r_dual[0]["direct_airline_note"])
        en_dual_note = localize_structure_text(r_dual[0]["direct_airline_note"], "en")
        self.assertIn("Dual-Source Verified", en_dual_note)
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_dual_note)), f"CJK leaked: {en_dual_note}")

        # Case C: Explicit itinerary-level cross_verified_sources MUST be honored!
        it_expl = copy.deepcopy(it_oj_unverified)
        it_expl["itinerary_id"] = "ds-expl"
        it_expl["cross_verified_sources"] = ["Kiwi", "Google Flights"]
        r_expl, _ = rank_itineraries([evaluate_itinerary(it_expl, cfg_ds, fx_ds, require_booking_evidence=False)], cfg_ds)
        self.assertEqual(r_expl[0]["source_verification_status"], "DUAL_VERIFIED")

        # 2. Smart DIY3 3-ticket stitcher (Type A cross-airport London LHR->STN & Type B same-airport feeder MAD->BUD->PVG)
        out_lhr = {
            "itinerary_id": "ou-pvg-lhr",
            "legs": [{"segments": [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-06T12:00:00", "arr_local": "2027-02-06T17:30:00"}]}],
            "tickets": [{"seller": "Kiwi (MU)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2100", "baggage_summary": "仅随身小包"}],
        }
        out_mad = {
            "itinerary_id": "ou-pvg-mad",
            "legs": [{"segments": [{"operating_flight_no": "CX297", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-06T11:00:00", "arr_local": "2027-02-06T19:00:00"}]}],
            "tickets": [{"seller": "Kiwi (CX)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2300", "baggage_summary": "含1件托运"}],
        }
        in_bcn = {
            "itinerary_id": "in-bcn-pvg",
            "legs": [{"segments": [{"operating_flight_no": "CA840", "dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"}]}],
            "tickets": [{"seller": "Kiwi (CA)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2200", "baggage_summary": "含1件托运"}],
        }
        in_bud = {
            "itinerary_id": "in-bud-pvg",
            "legs": [{"segments": [{"operating_flight_no": "MU868", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12T11:30:00", "arr_local": "2027-02-13T05:25:00"}]}],
            "tickets": [{"seller": "Kiwi (MU)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2250", "baggage_summary": "仅随身小包"}],
        }
        hop_stn_bcn_ok = {
            "itinerary_id": "ry-stn-bcn-ok",
            "legs": [{"segments": [{"operating_flight_no": "FR5995", "dep_iata": "STN", "arr_iata": "BCN", "dep_local": "2027-02-06T22:30:00", "arr_local": "2027-02-07T01:40:00"}]}],
            "tickets": [{"seller": "Ryanair Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "EUR", "price_orig": "25.00", "baggage_summary": "仅随身小包"}],
        }
        hop_stn_bcn_too_tight = {
            "itinerary_id": "ry-stn-bcn-tight",
            "legs": [{"segments": [{"operating_flight_no": "FR5991", "dep_iata": "STN", "arr_iata": "BCN", "dep_local": "2027-02-06T19:30:00", "arr_local": "2027-02-06T22:40:00"}]}],
            "tickets": [{"seller": "Ryanair Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "EUR", "price_orig": "19.99", "baggage_summary": "仅随身小包"}],
        }
        hop_bcn_bud_ok = {
            "itinerary_id": "w6-bcn-bud-ok",
            "legs": [{"segments": [{"operating_flight_no": "W62376", "dep_iata": "BCN", "arr_iata": "BUD", "dep_local": "2027-02-11T21:00:00", "arr_local": "2027-02-11T23:40:00"}]}],
            "tickets": [{"seller": "Wizz Air Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "EUR", "price_orig": "29.99", "baggage_summary": "仅随身小包"}],
        }
        fx_test = {
            "CNY": cny_identity_rate("2026-12-21T00:00:00+00:00"),
            "EUR": FxRate("EUR", "7.80", "TEST", "https://example.test", "1", "DIRECT", "2026-12-21", "2026-12-21", "2026-12-21T00:00:00Z", "DIRECT", "7.80"),
            "USD": FxRate("USD", "7.20", "TEST", "https://example.test", "1", "DIRECT", "2026-12-21", "2026-12-21", "2026-12-21T00:00:00Z", "DIRECT", "7.20"),
        }
        diy3_list = compose_smart_diy3(
            [out_lhr, out_mad],
            [in_bcn, in_bud],
            [hop_stn_bcn_ok, hop_stn_bcn_too_tight, hop_bcn_bud_ok],
            approx_fx={"CNY": 1.0, "EUR": 7.80},
            max_total_cny=5000.0,
        )
        diy3_ids = [x["itinerary_id"] for x in diy3_list]
        self.assertTrue(any("ou-pvg-lhr" in i and "ry-stn-bcn-ok" in i for i in diy3_ids), f"Missing Type A DIY3: {diy3_ids}")
        self.assertFalse(any("ry-stn-bcn-tight" in i for i in diy3_ids), "Cross-airport <240m hop must be rejected!")
        self.assertTrue(any("w6-bcn-bud-ok" in i and "in-bud-pvg" in i for i in diy3_ids), f"Missing Type B DIY3: {diy3_ids}")
        first_diy3 = next(x for x in diy3_list if "ry-stn-bcn-ok" in x["itinerary_id"])
        self.assertEqual(first_diy3["purchase_structure"], "DIY3")
        self.assertEqual(len(first_diy3["tickets"]), 3)
        self.assertEqual([t["segment_indices"] for t in first_diy3["tickets"]], [[0], [1], [2]])
        # Pass 2 regression #1: compose_smart_diy3 MUST preserve VISA_REQUIRED (not downgrade to PENDING!)
        out_vr = copy.deepcopy(out_lhr)
        out_vr["visa_status"] = "VISA_REQUIRED"
        diy3_vr = compose_smart_diy3([out_vr], [in_bcn], [hop_stn_bcn_ok], approx_fx={"CNY": 1.0, "EUR": 7.80}, max_total_cny=5000.0)
        self.assertEqual(diy3_vr[0]["visa_status"], "VISA_REQUIRED")

        cfg_diy3 = copy.deepcopy(_sample_config())
        cfg_diy3["legs"][0]["departure_windows"] = [
            {"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ]
        cfg_diy3["legs"][1]["departure_windows"] = [
            {"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}
        ]
        cfg_diy3["legs"][1]["arrival_window"] = {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}
        ev_diy3 = evaluate_itinerary(first_diy3, cfg_diy3, fx_test, require_booking_evidence=False)
        self.assertTrue(ev_diy3["eligible"], ev_diy3["elimination_reasons"])
        self.assertIn("LHR→STN", ev_diy3["visa_note"])

        # 3. Multi-currency (--display-currency USD) across Excel, HTML, Brief + RFC 5545 .ics export + MCP
        ics_raw = render_itinerary_ics(
            itinerary_id="test-ics-01",
            legs=first_diy3["legs"],
            tickets=[
                {
                    "seller": "Airline Direct",
                    "currency": "CNY",
                    "price_orig": "4495",
                    "booking_url": "https://example.test/book\r\nX-INJECTED:evil",
                    "note": "PNR: ABC123 / 电子客票号 781-1234567890",
                }
            ],
            visa_note="⚠伦敦跨机场需英签(LHR→STN)",
            lang="en",
            route_label="Shanghai <-> Europe",
        )
        self.assertIn("BEGIN:VCALENDAR\r\n", ics_raw)
        self.assertIn("BEGIN:VEVENT\r\n", ics_raw)
        self.assertIn("DTSTART:20270206T040000Z\r\n", ics_raw)  # PVG 12:00 UTC+8 -> 04:00Z!
        self.assertIn("TRIGGER:-PT24H\r\n", ics_raw)
        self.assertIn("TRIGGER:-PT3H\r\n", ics_raw)
        self.assertNotIn("\r\nX-INJECTED:", ics_raw, "ICS CRLF injection MUST be neutralized!")
        self.assertNotIn("ABC123", ics_raw)
        self.assertNotIn("781-1234567890", ics_raw)
        # Pass 2 regression #2: Unlisted airport with explicit dep_tz/arr_tz MUST convert to exact UTC (not fall back to UTC!)
        ics_custom_tz = render_itinerary_ics(
            itinerary_id="test-ics-tz",
            legs=[{"segments": [{"operating_flight_no": "NH1", "dep_iata": "ZZQ", "arr_iata": "ZZR", "dep_tz": "Asia/Tokyo", "arr_tz": "Asia/Tokyo", "dep_local": "2027-02-06T12:00:00", "arr_local": "2027-02-06T14:00:00"}]}],
            tickets=[{"seller": "ANA Direct", "currency": "CNY", "price_orig": "1500"}],
            lang="en",
        )
        self.assertIn("DTSTART:20270206T030000Z\r\n", ics_custom_tz)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(root / "monitors"))
            tk = "rev13-usd-ics"
            cfg_m = copy.deepcopy(cfg_diy3)
            cfg_m["task_key"] = tk
            cfg_m["route_label"] = "PVG <-> Europe"
            cfg_m["schedule"]["anchor_date"] = "2027-02-05"
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg_m, allow_unicode=True), encoding="utf-8")

            def _run_cli(*cli_args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), *cli_args],
                    capture_output=True, text=True, encoding="utf-8", env=env, check=True,
                )

            _run_cli("init", tk, "--config", str(cfg_p))
            rid = f"{tk}_20261221T0000Z"
            fx_p = root / "fx.json"
            fx_p.write_text(json.dumps({
                "USD": {"currency": "USD", "rate_to_cny": "7.20", "source_name": "TEST", "source_url": "https://example.test",
                        "quote_unit": "1", "quote_direction": "DIRECT", "data_date": "2026-12-21", "published_at": "2026-12-21",
                        "fetched_at_utc": "2026-12-21T00:00:00Z", "conversion_path": "DIRECT", "raw_value": "7.20"},
                "EUR": {"currency": "EUR", "rate_to_cny": "7.80", "source_name": "TEST", "source_url": "https://example.test",
                        "quote_unit": "1", "quote_direction": "DIRECT", "data_date": "2026-12-21", "published_at": "2026-12-21",
                        "fetched_at_utc": "2026-12-21T00:00:00Z", "conversion_path": "DIRECT", "raw_value": "7.80"},
            }, ensure_ascii=False), encoding="utf-8")
            _run_cli("fx", tk, "--run-id", rid, "--offline-json", str(fx_p))
            in_p = root / "in.json"
            in_p.write_text(json.dumps({
                "run_utc": "2026-12-21T00:00:00Z",
                "itineraries": [first_diy3],
                "coverage": [{"unit_key": "Kiwi|BASE|PVG|LHR|2027-02-06", "source": "Kiwi", "dep_iata": "PVG", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")

            ing = json.loads(_run_cli(
                "ingest", tk, "--run-id", rid, "--input", str(in_p),
                "--export-excel", "--export-html", "--export-ics", "--render-brief",
                "--lang", "en", "--display-currency", "USD",
            ).stdout)
            self.assertEqual(ing["display_currency"], "USD")
            self.assertTrue(ing["excel"]["verified"], ing["excel"]["verify_errors"])
            self.assertEqual(ing["excel"]["display_currency"], "USD")
            self.assertEqual(ing["html"]["display_currency"], "USD")
            self.assertTrue(Path(ing["ics"]["ics_path"]).is_file())
            self.assertEqual(ing["ics"]["events_count"], 3)
            self.assertIn("USD", ing["brief"])
            # 2100 + 25*7.80 (195) + 2200 = 4495 CNY -> 4495 / 7.20 = 624.31 USD
            wb = load_workbook(ing["excel"]["excel_path"], read_only=True)
            try:
                ws_top = wb["Top Picks Overview"]
                hdr_top = [c.value for c in next(ws_top.iter_rows(min_row=1, max_row=1))]
                row1_top = [c.value for c in next(ws_top.iter_rows(min_row=2, max_row=2))]
                self.assertIn("Total Price (USD)", hdr_top)
                self.assertIn("Est. With 20kg Bag (USD)", hdr_top)
                self.assertAlmostEqual(float(row1_top[4]), 624.31, places=2)
                ws_sp = wb["Ticket & Segment Details"]
                hdr_sp = [c.value for c in next(ws_sp.iter_rows(min_row=1, max_row=1))]
                self.assertIn("Ticket Price (USD)", hdr_sp)
            finally:
                wb.close()
            html_usd = Path(ing["html"]["html_path"]).read_text(encoding="utf-8")
            self.assertIn("USD", html_usd)
            self.assertIn("624.31", html_usd)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", html_usd)), "CJK leaked in English USD HTML!")
            # Standalone export-ics & MCP rank_and_export_excel USD + ICS
            ics_cli = json.loads(_run_cli("export-ics", tk, "--lang", "zh").stdout)
            self.assertTrue(Path(ics_cli["ics_path"]).is_file())
            self.assertEqual(ics_cli["events_count"], 3)
            self.assertEqual(len(mcp_server.TOOLS_SPEC), 4)
            mcp_res = mcp_server.dispatch_tool_call(
                "rank_and_export_excel",
                {
                    "config": cfg_m,
                    "itineraries": [first_diy3],
                    "fx_rates": {"USD": "7.20", "EUR": "7.80"},
                    "lang": "en",
                    "display_currency": "USD",
                    "export_ics_dir": str(root / "mcp_ics"),
                },
            )
            self.assertEqual(mcp_res["display_currency"], "USD")
            self.assertTrue(Path(mcp_res["ics"]["ics_path"]).is_file())
            # P1-7: Unknown display_currency missing FX MUST resolve back to CNY in top-level MCP JSON!
            mcp_fb = mcp_server.dispatch_tool_call(
                "rank_and_export_excel",
                {"config": cfg_m, "itineraries": [first_diy3], "fx_rates": {"EUR": "7.80"}, "lang": "en", "display_currency": "ZZZ"},
            )
            self.assertEqual(mcp_fb["display_currency"], "CNY")

            # 4. Read-only Upstream Interface Drift Watcher + DISABLED sidecar template
            base_file = project_root / ".agents" / "skills" / "flight-monitor" / "assets" / "upstream_baseline.json"
            self.assertTrue(base_file.is_file(), "Missing assets/upstream_baseline.json!")
            base_obj = json.loads(base_file.read_text(encoding="utf-8"))
            self.assertTrue(base_obj.get("kiwi", {}).get("schema_sha256"))
            self.assertIn("fast-flights", base_obj.get("ecosystem", {}))

            def _fake_watch_http(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, data: bytes | None = None, timeout: float = 10.0):
                if "mcp.kiwi.com" in url:
                    # Simulate Kiwi dropping adults_hold_bags!
                    props = {k: {"type": "string"} for k in se.KIWI_EXPECTED_PARAMS if k != "adults_hold_bags"}
                    body = {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "search-flight", "inputSchema": {"properties": props}}]}}
                    return 200, json.dumps(body).encode("utf-8"), {}
                if "wizzair.com" in url:
                    return 404, b"{}", {}
                if "api.github.com/repos/" in url:
                    return 200, json.dumps([{"sha": "deadbeef12345678", "commit": {"committer": {"date": "2026-12-21T00:00:00Z"}, "message": "feat: update proto"}}]).encode("utf-8"), {}
                return 200, b"{}", {}

            with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "s1")), \
                 mock.patch.object(se, "_http_request", side_effect=_fake_watch_http), \
                 mock.patch.object(se, "_heal_wizz_version", return_value="29.99.0"), \
                 mock.patch.object(se, "search_ryanair_direct", return_value={"status": "PRICED", "itineraries": [{}]}), \
                 mock.patch.object(se, "search_google_flights", return_value={"status": "BLOCKED_BY_CAPTCHA", "method": "CIRCUIT_BROKEN", "itineraries": []}):
                # P0-1 regression: calling watch_upstream_interfaces() with default baseline_path=None MUST NOT raise NameError!
                w_rep = se.watch_upstream_interfaces(baseline_path=None, check_github=True)
            self.assertTrue(w_rep["upstream_changed"])
            self.assertTrue(w_rep["requires_user_confirmation"])
            comps = {d["component"]: d["severity"] for d in w_rep["drifts"]}
            self.assertEqual(comps.get("Kiwi MCP"), "HIGH")
            self.assertEqual(comps.get("Wizz Air"), "MEDIUM")
            self.assertIn("OSS:fast-flights", comps)

            up_sc = json.loads(_run_cli("upstream-sidecar-template").stdout)
            self.assertEqual(up_sc["state"], "DISABLED")
            self.assertIn("watch-upstream", " ".join(up_sc["args"]))
            # Also test MCP manage_flight_monitor action=export_ics
            import flight_cli as _fc_mod
            mcp_ics_out = root / "mcp_mgr.ics"
            with mock.patch.object(_fc_mod, "MONITORS_DIR", root / "monitors"):
                mgr_ics = mcp_server.dispatch_tool_call(
                    "manage_flight_monitor",
                    {"action": "export_ics", "task_key": tk, "out_path": str(mcp_ics_out), "lang": "en"},
                )
            self.assertTrue(mcp_ics_out.is_file())
            self.assertEqual(mgr_ics["events_count"], 3)

        # 5. GitHub Pages live demo + .gitignore tracking check + PyPI packaging metadata checks
        pages_html = (project_root / "docs" / "pages" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script src=\"http", pages_html)
        self.assertNotIn("rel=\"stylesheet\" href=\"http", pages_html)
        gitignore_txt = (project_root / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("!docs/pages/*.html", gitignore_txt, "docs/pages/index.html MUST be unignored in .gitignore!")
        self.assertTrue((project_root / ".github" / "workflows" / "pages.yml").is_file())
        self.assertTrue((project_root / ".github" / "workflows" / "publish-pypi.yml").is_file())
        pyproj = (project_root / "pyproject.toml").read_text(encoding="utf-8")
        for req_tok in ("keywords =", "classifiers =", "[project.urls]", "suirinx.github.io/flight-monitor"):
            self.assertIn(req_tok, pyproj)

        # Pass 3 regression: export_itinerary_ics_from_ledger fallback on candidate_quotes (unranked itinerary_id) MUST NOT crash!
        from ics_exporter import export_itinerary_ics_from_ledger
        import sqlite3
        from ledger_db import SCHEMA_SQL
        c_mem = sqlite3.connect(":memory:")
        c_mem.row_factory = sqlite3.Row
        c_mem.executescript(SCHEMA_SQL)
        try:
            c_mem.execute(
                "INSERT INTO run_summary (run_id, task_key, run_utc, beijing_time, conditions_key, price_basis, rank_mode, exec_status, fare_status) "
                "VALUES ('r-fb', 'tk-fb', '2026-12-21T00:00:00Z', '2026-12-21 08:00', 'ck1', 'TICKET_TOTAL', 'ITINERARY_TOP5', 'SUCCESS', 'FOUND')"
            )
            c_mem.execute(
                "INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, seller_summary, effective_tier, eligible, raw_itinerary_json) "
                "VALUES (?, ?, ?, 'fsk1', 'Kiwi', 'DISCOVERED', 1, ?)",
                ("r-fb", "qk-1", "cand-only-6", json.dumps(first_diy3)),
            )
            with tempfile.TemporaryDirectory() as td_fb:
                res_fb = export_itinerary_ics_from_ledger(
                    c_mem, task_key="tk-fb", route_label="FB", output_path=Path(td_fb) / "fb.ics", itinerary_id="cand-only-6", run_id="r-fb", lang="en"
                )
                self.assertEqual(res_fb["events_count"], 3)
            # Pass 4 regression: NULLIF('', '') sort on candidate_quotes under EXECUTABLE_TOTAL must NOT sort '' as 0.0 ahead of real prices!
            from excel_exporter import export_and_verify_excel
            import flight_cli as _fc_mod2
            c_mem.execute("INSERT INTO overview (task_key, last_run_id, last_exec_status, last_fare_status, updated_at_utc) VALUES ('tk-ex', 'r-ex', 'SUCCESS', 'FOUND', '2026-12-21T00:00:00Z')")
            c_mem.execute(
                "INSERT INTO run_summary (run_id, task_key, run_utc, beijing_time, conditions_key, price_basis, rank_mode, exec_status, fare_status) "
                "VALUES ('r-ex', 'tk-ex', '2026-12-21T00:00:00Z', '2026-12-21 08:00', 'ck2', 'EXECUTABLE_TOTAL', 'ITINERARY_TOP10', 'SUCCESS', 'FOUND')"
            )
            c_mem.execute("INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, seller_summary, effective_tier, eligible, alt_tag, ticket_total_cny, executable_known_cny) VALUES ('r-ex','q1','expensive-8000','f1','OTA','DISCOVERED',0,'如果有签证可备选','8000.00','')")
            c_mem.execute("INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, seller_summary, effective_tier, eligible, alt_tag, ticket_total_cny, executable_known_cny) VALUES ('r-ex','q2','unpriced-null','f2','OTA','DISCOVERED',0,'如果有签证可备选',NULL,'')")
            c_mem.execute("INSERT INTO candidate_quotes (run_id, quote_key, itinerary_id, flight_set_key, seller_summary, effective_tier, eligible, alt_tag, ticket_total_cny, executable_known_cny) VALUES ('r-ex','q3','cheap-4500','f3','OTA','DISCOVERED',0,'如果有签证可备选','4200.00','4500.00')")
            with tempfile.TemporaryDirectory() as td_ex:
                ex_sort = export_and_verify_excel(c_mem, task_key="tk-ex", route_label="EX", exports_dir=Path(td_ex), run_id="r-ex", lang="en")
                self.assertTrue(ex_sort["verified"], ex_sort["verify_errors"])
                wb_ex = load_workbook(ex_sort["excel_path"], read_only=True)
                try:
                    ex_rows = list(wb_ex["Top Picks Overview"].iter_rows(min_row=2, values_only=True))
                finally:
                    wb_ex.close()
                self.assertEqual([r[13] for r in ex_rows], ["cheap-4500", "expensive-8000", "unpriced-null"])
                self.assertEqual([r[4] for r in ex_rows], [4500, 8000, None])
                br_ex = _fc_mod2._render_brief_from_conn(c_mem, cfg={"task_key": "tk-ex", "route_label": "EX"}, task_key="tk-ex", run_id="r-ex", exports_dir=None, lang="en")
                self.assertIn("¥4500.00", br_ex)
        finally:
            c_mem.close()

    def test_v1_rev14_three_search_modes_phantom_guard_lcc_pruning_and_baggage_recheck(self) -> None:
        """Verify 3 search modes (hybrid/browser_only/dual_compare), Rule B LCC pruning, codeshare phantom-fare guard, exact-date browser plan, L3 baggage_recheck visa escalation, and opt-in origin gateways."""
        import re
        from unittest import mock

        import mcp_server
        import search_engine as se
        from excel_exporter import verify_excel_workbook
        from fx_engine import FxRate, cny_identity_rate
        from ranking_engine import (
            evaluate_itinerary,
            localize_cny_text_to_currency,
            localize_structure_text,
            localize_visa_note,
            rank_itineraries,
            rank_specialty_lists,
        )
        from time_gate import compute_conditions_key, normalize_search_mode

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. search_mode normalization & backward-compatible conditions_key
        self.assertEqual(normalize_search_mode(None), "hybrid")
        self.assertEqual(normalize_search_mode("rule_a"), "browser_only")
        self.assertEqual(normalize_search_mode("A+B"), "dual_compare")
        base_cfg: dict[str, object] = {
            "task_key": "rev14-mode-test",
            "route_label": "Shanghai<->Europe",
            "trip_type": "OPEN_JAW",
            "baggage": "NONE",
            "visa_policy": "ANNOTATE_ONLY",
            "currency": "CNY",
            "legs": [
                {"leg_id": "out", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}]},
                {"leg_id": "ret", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}]},
            ],
        }
        ck_unset = compute_conditions_key(base_cfg)
        ck_hybrid = compute_conditions_key({**base_cfg, "search_mode": "hybrid"})
        ck_browser = compute_conditions_key({**base_cfg, "search_mode": "browser_only"})
        ck_dual = compute_conditions_key({**base_cfg, "search_mode": "dual_compare"})
        self.assertEqual(ck_unset, ck_hybrid, "hybrid search_mode MUST preserve existing conditions_key!")
        self.assertNotEqual(ck_hybrid, ck_browser)
        self.assertNotEqual(ck_hybrid, ck_dual)
        self.assertNotEqual(ck_browser, ck_dual)

        # 2. Rule A zero-network browser_only plan (Explore RT+OW 15-25 city radar + Top 8-10 hubs) via CLI & MCP
        with mock.patch.object(se, "_http_request", side_effect=AssertionError("browser_only MUST make 0 HTTP calls!")):
            plan_a = se.build_browser_only_plan(
                origins="PVG,SHA", destinations="EUROPE", departure_date="2027-02-06", return_date="2027-02-12", currency="CNY"
            )
            self.assertEqual(plan_a["search_mode"], "browser_only")
            self.assertEqual(plan_a["stage2_deep_dive"]["target_hub_count"], 10)
            self.assertEqual(len(plan_a["stage2_deep_dive"]["trip_com_focus_hubs"]), 8)
            exp_kinds = {e["kind"] for e in plan_a["stage1_explore_radar"]["urls"]}
            self.assertEqual(exp_kinds, {"ROUND_TRIP", "OUTBOUND_ONE_WAY"})
            self.assertTrue(any("tfs=" in e["url"] and "one%20way" in e.get("query_fallback_url", "") for e in plan_a["stage1_explore_radar"]["urls"]))
            mcp_a = mcp_server.dispatch_tool_call(
                "search_cheap_flights",
                {"origin": "PVG,SHA", "destination": "EUROPE", "depart_date": "2027-02-06", "return_date": "2027-02-12", "search_mode": "browser_only"},
            )
            self.assertEqual(mcp_a["search_mode"], "browser_only")
            self.assertEqual(mcp_a["stage2_deep_dive"]["target_hub_count"], 10)

        p_cli_a = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(cli_path), "search", "--from", "PVG,SHA", "--to", "EUROPE", "--depart", "2027-02-06", "--return", "2027-02-12", "--search-mode", "browser_only"],
            capture_output=True, text=True, check=True,
        )
        cli_a_obj = json.loads(p_cli_a.stdout)
        self.assertEqual(cli_a_obj["search_mode"], "browser_only")
        self.assertEqual(cli_a_obj["stage2_deep_dive"]["target_hub_count"], 10)

        # 3. Rule B #1: Intercontinental LCC pruning (PVG->MAD skips Ryanair/WizzAir; STN->BCN keeps them!)
        self.assertFalse(se._is_eu_lcc_reachable("PVG"))
        self.assertTrue(se._is_eu_lcc_reachable("MAD"))
        self.assertTrue(se._is_eu_lcc_reachable("STN"))
        self.assertTrue(se._is_eu_lcc_reachable("DXB"))
        lcc_calls: list[str] = []

        def _spy_kiwi(orig, dest, dep_d, **kwargs):
            return {
                "provider": "Kiwi",
                "status": "PRICED",
                "itineraries": [
                    {
                        "itinerary_id": f"ki-{orig}-{dest}",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "CX297", "dep_iata": orig, "arr_iata": dest, "dep_local": "2027-02-07T17:30:00" if orig in ("PVG", "SHA", "HKG") else "2027-02-12T19:05:00", "arr_local": "2027-02-08T20:30:00" if orig in ("PVG", "SHA", "HKG") else "2027-02-14T04:00:00", "airline": "CX"}]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2465"}],
                    }
                ],
            }

        def _spy_lcc(*args, **kwargs):
            lcc_calls.append(f"{args[0]}->{args[1]}")
            return {"provider": "Ryanair", "status": "NO_FARE", "itineraries": []}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-test")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_spy_kiwi), \
             mock.patch.object(se, "search_ryanair_direct", side_effect=_spy_lcc), \
             mock.patch.object(se, "search_wizzair_direct", side_effect=_spy_lcc):
            res_prune = se.search_multi_airport(
                "PVG", "MAD,BCN", "2027-02-06", return_date="2027-02-12", open_jaw=True, include_roundtrip=True,
                providers="fast", search_mode="dual_compare",
            )
            self.assertEqual(lcc_calls, [], "Ryanair/WizzAir MUST NOT be called on PVG<->MAD/BCN!")
            self.assertGreater(res_prune["concurrency"]["pruned_out_of_network_jobs"], 0)
            self.assertEqual(res_prune["search_mode"], "dual_compare")
            self.assertIn("browser_only_plan", res_prune)
            self.assertFalse(res_prune["query"]["origin_gateways_expanded"])
            self.assertEqual(res_prune["query"]["origin_gateways_added"], [])

            # Rule B #3: Exact cheapest-date tfs= URLs (2027-02-07 instead of 2027-02-06!) + dual RT/OW Explore radar
            bvp = res_prune["browser_verification_plan"]
            self.assertEqual({e["kind"] for e in bvp["google_explore_radar"]}, {"ROUND_TRIP", "OUTBOUND_ONE_WAY"})
            self.assertTrue(bvp["cross_verify_targets"])
            exact_urls = bvp["cross_verify_targets"][0]["exact_date_urls"]
            self.assertEqual(exact_urls[0]["date"], "2027-02-07")
            self.assertIn("ddate=2027-02-07", exact_urls[0]["trip_com_url"])

            # Rule B #5 / Rev 24 #5: Opt-in expand_origin_gateways adds HKG/ICN/XMN/CAN + PEK/PKX/HGH/NKG when explicitly enabled
            res_gw = se.search_multi_airport(
                "PVG,SHA", "MAD", "2027-02-06", return_date="2027-02-12", open_jaw=True,
                expand_origin_gateways_opt=True, providers="fast",
            )
            self.assertTrue(res_gw["query"]["origin_gateways_expanded"])
            self.assertEqual(res_gw["query"]["origin_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
            self.assertIn("HKG", res_gw["query"]["origins"])

            # Verify intra-Europe pair STILL queries Ryanair/WizzAir!
            se.search_flights_concurrent("STN", "BCN", "2027-02-06", providers="ryanair,wizzair")
            self.assertEqual(len(lcc_calls), 2)

        # 4. Rule B #2 (Codeshare physical alignment FM870 == MU8640 + Phantom-Fare Outlier Detector) & #4 (L3 baggage_recheck_required)
        now_utc_s = "2026-12-21T10:00:00+00:00"
        fx_snap = {
            "CNY": cny_identity_rate(now_utc_s),
            "USD": FxRate("USD", "6.7083", "CFETS_CNY", "https://example.invalid", "1", "USD/CNY", "2026-12-21", now_utc_s, now_utc_s, "6.7083", "6.7083"),
        }
        eval_cfg = {
            "task_key": "rev14-phantom",
            "route_label": "Shanghai<->Europe",
            "rank_mode": "ITINERARY_TOP10",
            "price_basis": "TICKET_TOTAL",
            "baggage": "NONE",
            "visa_policy": "ANNOTATE_ONLY",
            "user_visas": {"passport": "CN", "held": [], "unsupported": ["IN"]},
            "legs": [
                {"leg_id": "out", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}]},
                {"leg_id": "ret", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}], "arrival_window": {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}},
            ],
        }
        out_seg = [
            {"dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07 22:30", "arr_local": "2027-02-08 01:10", "airline": "CX", "operating_flight_no": "CX327"},
            {"dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08 12:40", "arr_local": "2027-02-08 20:30", "airline": "CX", "operating_flight_no": "CX297"},
        ]
        # Candidate A: MU8640 Kiwi ¥2,641 (codeshare of FM870!) vs Candidate B: FM870 Trip.com ¥7,426 -> SAME physical aircraft!
        cand_phantom = {
            "itinerary_id": "it-mu8640-kiwi-phantom",
            "purchase_structure": "DIY2",
            "legs": [
                {"segments": out_seg},
                {"segments": [{"dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13 11:30", "arr_local": "2027-02-14 05:25", "airline": "MU", "operating_flight_no": "MU8640"}]},
            ],
            "tickets": [
                {"seller": "Cathay Pacific", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2280", "segment_indices": [0, 1], "checked_bag_included": True, "baggage_summary": "1x23kg"},
                {"seller": "Kiwi.com (MU)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2641", "segment_indices": [2], "checked_bag_included": False, "baggage_summary": "Carry-on"},
            ],
        }
        cand_real_fm = {
            "itinerary_id": "it-fm870-trip-real",
            "purchase_structure": "DIY2",
            "legs": [
                {"segments": out_seg},
                {"segments": [{"dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13 11:30", "arr_local": "2027-02-14 05:25", "airline": "FM", "operating_flight_no": "FM870"}]},
            ],
            "tickets": [
                {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2334", "segment_indices": [0, 1], "checked_bag_included": True, "baggage_summary": "1x23kg"},
                {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "7426", "segment_indices": [2], "checked_bag_included": False, "baggage_summary": "Carry-on"},
            ],
        }
        # Candidate C: Same-ticket AH2015+AH3082 via ALG with explicit L3 baggage_recheck_required=True!
        cand_recheck = {
            "itinerary_id": "it-ah-alg-recheck",
            "purchase_structure": "DIY2",
            "legs": [
                {"segments": out_seg},
                {
                    "segments": [
                        {"dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12 19:05", "arr_local": "2027-02-12 20:25", "airline": "AH", "operating_flight_no": "AH2015", "baggage_recheck_required": True},
                        {"dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13 08:00", "arr_local": "2027-02-14 04:00", "airline": "AH", "operating_flight_no": "AH3082"},
                    ]
                },
            ],
            "tickets": [
                {"seller": "Cathay Pacific", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2280", "segment_indices": [0, 1], "checked_bag_included": True},
                {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2692", "segment_indices": [2, 3], "checked_bag_included": True},
            ],
        }
        evs = [evaluate_itinerary(c, eval_cfg, fx_snap, require_booking_evidence=False) for c in (cand_phantom, cand_real_fm, cand_recheck)]
        ranked, evs = rank_itineraries(evs, eval_cfg)
        specs = rank_specialty_lists(evs, eval_cfg, top_n=5)
        r_ph = next(x for x in ranked if x["itinerary_id"] == "it-mu8640-kiwi-phantom")
        self.assertEqual(r_ph["source_verification_status"], "DUAL_VERIFIED", "Codeshare MU8640 & FM870 must physically cross-align!")
        self.assertTrue(r_ph["phantom_fare_suspected"])
        self.assertIn("⚠疑似幽灵缓存价", r_ph["direct_airline_note"])
        en_ph_note = localize_cny_text_to_currency(localize_structure_text(r_ph["direct_airline_note"], "en"), "USD", fx_snap)
        self.assertIn("Suspected Phantom Cache Fare", en_ph_note)
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_ph_note)), f"CJK leaked in EN phantom alert: {en_ph_note}")

        r_rc = next(x for x in ranked if x["itinerary_id"] == "it-ah-alg-recheck")
        self.assertIn("⚠中转行李非直挂·若托运需核实过境/入境签(ALG)", r_rc["visa_note"])
        en_rc_visa = localize_visa_note(r_rc["visa_note"], "en")
        self.assertIn("Transit baggage re-check required (ALG)", en_rc_visa)
        self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_rc_visa)), f"CJK leaked in EN recheck visa: {en_rc_visa}")
        self.assertNotIn("it-ah-alg-recheck", [x["itinerary_id"] for x in specs["ZERO_TRANSIT_TOP5"]])

        # 5. End-to-end dual_compare CLI query (ZH CNY & EN USD) + mode_comparison across Brief, Excel, and HTML!
        with tempfile.TemporaryDirectory() as td_mc:
            tdp = Path(td_mc)
            cfg_p = tdp / "cfg.yaml"
            in_p = tdp / "in.json"
            fx_p = tdp / "fx.json"
            import dataclasses, yaml
            cfg_p.write_text(yaml.safe_dump(eval_cfg, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps({k: dataclasses.asdict(v) for k, v in fx_snap.items()}, ensure_ascii=False), encoding="utf-8")
            in_p.write_text(
                json.dumps(
                    {
                        "run_utc": now_utc_s,
                        "search_mode": "dual_compare",
                        "mode_comparison": {
                            "rule_a_lowest_cny": "4838",
                            "rule_b_lowest_cny": "4820",
                            "rule_b_l3_lowest_cny": "4972",
                            "rule_a_hubs": 8,
                            "rule_b_hubs": 16,
                            "phantom_busted_count": 1,
                            "dual_verified_top5": "5/5",
                            "verdict_zh": "规则B覆盖2倍枢纽并击穿FM870幽灵价",
                            "verdict_en": "Rule B covered 2x hubs and busted FM870 phantom cache fare",
                        },
                        "itineraries": [cand_phantom, cand_real_fm, cand_recheck],
                        "coverage": [{"source": "Trip.com", "dep_iata": "SHA", "dest_scope": "EUROPE", "date_cond": "2027-02", "planned": 1, "status": "PRICED"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_zh = subprocess.check_output(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "query",
                    "--config", str(cfg_p), "--input", str(in_p), "--offline-fx", str(fx_p),
                    "--allow-missing-evidence", "--search-mode", "dual_compare",
                    "--export-excel-dir", str(tdp / "zh"), "--export-html-dir", str(tdp / "zh"), "--lang", "zh",
                ],
                text=True, encoding="utf-8",
            )
            self.assertIn("双模式对照(规则A+B)", out_zh)
            self.assertIn("双模式对照(A vs B)", out_zh)
            self.assertIn("幽灵价预警", out_zh)
            zh_html = next((tdp / "zh").glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("规则 A vs 规则 B 双模式交叉验真对照", zh_html)

            out_en = subprocess.check_output(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "query",
                    "--config", str(cfg_p), "--input", str(in_p), "--offline-fx", str(fx_p),
                    "--allow-missing-evidence", "--search-mode", "dual_compare",
                    "--export-excel-dir", str(tdp / "en"), "--export-html-dir", str(tdp / "en"),
                    "--lang", "en", "--display-currency", "USD",
                ],
                text=True, encoding="utf-8",
            )
            self.assertIn("Dual-Compare (Rule A + B)", out_en)
            self.assertIn("Mode A vs B Check", out_en)
            self.assertIn("Phantom-Fare Alert", out_en)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", out_en)), f"CJK leaked in EN dual_compare brief: {out_en}")
            en_html = next((tdp / "en").glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("Mode A vs Mode B Cross-Check", en_html)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_html)), "CJK leaked in EN dual_compare HTML!")
            en_xlsx = next((tdp / "en").glob("*.xlsx"))
            wb_en = load_workbook(en_xlsx, read_only=True)
            try:
                counts_en = {sn: max(0, (wb_en[sn].max_row or 1) - 1) for sn in wb_en.sheetnames}
                rs_notes = [r[20] for r in wb_en["Run Summary"].iter_rows(min_row=2, values_only=True)]
            finally:
                wb_en.close()
            self.assertEqual(verify_excel_workbook(en_xlsx, counts_en, lang="en"), [])
            self.assertTrue(any("Dual-Compare" in str(n) and "A vs B:" in str(n) for n in rs_notes), rs_notes)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", str(rs_notes))), f"CJK leaked in EN Excel Run Summary Notes: {rs_notes}")

        # 6. Audit regressions:
        # 6a. baggage_recheck_required must NEVER suppress unconditional US/double-Schengen/TW transit visas, must be directional on 3-seg legs, and enforce MCT!
        jfk_cand = {
            "itinerary_id": "it-jfk-recheck",
            "purchase_structure": "SINGLE",
            "legs": [
                {
                    "segments": [
                        {"dep_iata": "PVG", "arr_iata": "JFK", "dep_local": "2027-02-06 12:00", "arr_local": "2027-02-06 14:00", "airline": "MU", "operating_flight_no": "MU587", "baggage_recheck_required": True},
                        {"dep_iata": "JFK", "arr_iata": "MAD", "dep_local": "2027-02-06 14:55", "arr_local": "2027-02-07 04:00", "airline": "IB", "operating_flight_no": "IB6250"},
                    ]
                }
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4500", "checked_bag_included": True}],
        }
        jfk_cfg_none = {**eval_cfg, "baggage": "NONE", "legs": [eval_cfg["legs"][0]]}
        ev_jfk_none = evaluate_itinerary(jfk_cand, jfk_cfg_none, fx_snap, require_booking_evidence=False)
        self.assertIn("⚠过境需美国签(JFK)", ev_jfk_none["visa_note"])
        self.assertIn("⚠中转行李非直挂·若托运需核实过境/入境签(JFK)", ev_jfk_none["visa_note"])
        self.assertIn("TIGHT_BAGGAGE_RECHECK:JFK:55m", ev_jfk_none["notes"])
        ev_jfk_bag = evaluate_itinerary(jfk_cand, {**jfk_cfg_none, "baggage": "CHECKED_1PC"}, fx_snap, require_booking_evidence=False)
        self.assertFalse(ev_jfk_bag["eligible"])
        self.assertTrue(any("TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG0:JFK:55m" in r for r in ev_jfk_bag["elimination_reasons"]))

        # Directional check on 3-segment leg (PVG->FRA->MUC->LHR): flagging s1 (MUC) must NOT flag s0 (FRA) AND must preserve double-Schengen!
        three_seg = {
            "itinerary_id": "it-3seg-dir",
            "purchase_structure": "SINGLE",
            "legs": [
                {
                    "segments": [
                        {"dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-06 10:00", "arr_local": "2027-02-06 16:00", "airline": "LH", "operating_flight_no": "LH729"},
                        {"dep_iata": "FRA", "arr_iata": "MUC", "dep_local": "2027-02-06 19:00", "arr_local": "2027-02-06 20:00", "airline": "LH", "operating_flight_no": "LH116", "baggage_recheck_required": True},
                        {"dep_iata": "MUC", "arr_iata": "LHR", "dep_local": "2027-02-06 23:00", "arr_local": "2027-02-07 00:05", "airline": "LH", "operating_flight_no": "LH924"},
                    ]
                }
            ],
            "tickets": [{"seller": "OTA", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4000"}],
        }
        ev_3seg = evaluate_itinerary(three_seg, jfk_cfg_none, fx_snap, require_booking_evidence=False)
        self.assertIn("⚠双申根中转需申根签(FRA→MUC)", ev_3seg["visa_note"])
        self.assertIn("⚠中转行李非直挂·若托运需核实过境/入境签(MUC)", ev_3seg["visa_note"])
        self.assertNotIn("非直挂·若托运需核实过境/入境签(FRA)", ev_3seg["visa_note"])

        # 6b. browser_only respects expand_origin_gateways, open_jaw=False, and explicit >10 named cities; DOH in LCC network; non-inverted RT URLs
        self.assertTrue(se._is_eu_lcc_reachable("DOH"))
        plan_a_exp = se.build_browser_only_plan(
            origins="PVG", destinations="MAD,BCN,LHR,CDG,FRA,AMS,FCO,MXP,PRG,VIE,BUD",
            departure_date="2027-02-06", return_date="2027-02-12", open_jaw=False, expand_origin_gateways_opt=True,
        )
        self.assertTrue(plan_a_exp["query"]["origin_gateways_expanded"])
        self.assertIn("HKG", plan_a_exp["query"]["origins"])
        self.assertFalse(plan_a_exp["query"]["open_jaw"])
        self.assertEqual(plan_a_exp["stage2_deep_dive"]["target_hub_count"], 11, "Explicitly named 11 cities must NOT be truncated!")
        plan_a_preexp = se.build_browser_only_plan(
            origins=["PVG", "SHA"], destinations=se.expand_airport_spec("EUROPE"),
            departure_date="2027-02-06", return_date="2027-02-12", open_jaw=True,
        )
        self.assertEqual(plan_a_preexp["stage2_deep_dive"]["target_hub_count"], 10)
        self.assertEqual(len(plan_a_preexp["stage2_deep_dive"]["trip_com_focus_hubs"]), 8)
        bvp_inv = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"], departure_date="2027-02-06", return_date="2027-02-08",
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[],
            outbound_oneways=[{"segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-09T10:00:00"}]}],
            inbound_oneways=[],
        )
        rt_u = next(u for u in bvp_inv["trip_com_browser_urls"] if u["kind"] == "ROUND_TRIP")
        self.assertIn("ddate=2027-02-06", rt_u["url"])
        self.assertIn("rdate=2027-02-08", rt_u["url"])

        # 6c. Passive live-search upstream drift detection (zero extra HTTP calls) + proactive brief notice (ZH & zero-CJK EN)
        def _fake_drift_http(url: str, *, method: str = "GET", headers=None, data=None, timeout: float = 15.0, want_response_headers: bool = False, follow_redirects: bool = True):
            if "mcp.kiwi.com" in url:
                body_str = (data or b"").decode("utf-8", errors="ignore")
                if '"initialize"' in body_str:
                    return (200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {"mcp-session-id": "sid-d"})
                return (200, b'{"jsonrpc":"2.0","id":2,"result":{"isError":true,"content":[{"type":"text","text":"Unknown parameter adults_hold_bags"}]}}', {})
            if "ryanair.com" in url:
                return (200, b'{"unexpected_v5_items": []}', {})
            if "wizzair.com" in url:
                if f"/{se.WIZZAIR_DEFAULT_VERSION}/" in url:
                    return (404, b"", {})
                return (200, b'{"outboundFlights": []}', {})
            return (404, b"", {})

        prev_wizz_v = se._WIZZ_ACTIVE_VERSION
        try:
            se._WIZZ_ACTIVE_VERSION = None
            with mock.patch.object(se, "_http_request", side_effect=_fake_drift_http):
                conc_d = se.search_flights_concurrent("STN", "BUD", "2027-02-06", providers="kiwi,ryanair,wizzair")
            drift_provs = {a["provider"]: a["kind"] for a in conc_d.get("upstream_drift_alerts") or []}
            self.assertEqual(drift_provs.get("Kiwi"), "SCHEMA_OR_PARAM_ERROR")
            self.assertEqual(drift_provs.get("Ryanair"), "RESPONSE_SCHEMA_CHANGED")
            self.assertEqual(drift_provs.get("WizzAir"), "API_VERSION_BUMP")
            self.assertIn("upstream_drift_notice_zh", conc_d)
            self.assertIn("upstream_drift_notice_en", conc_d)
            # Verify brief surfaces proactive notice in both ZH and zero-CJK EN
            with tempfile.TemporaryDirectory() as td_dr:
                tdrp = Path(td_dr)
                import dataclasses, yaml
                (tdrp / "cfg.yaml").write_text(yaml.safe_dump(eval_cfg, allow_unicode=True), encoding="utf-8")
                (tdrp / "fx.json").write_text(json.dumps({k: dataclasses.asdict(v) for k, v in fx_snap.items()}, ensure_ascii=False), encoding="utf-8")
                (tdrp / "in.json").write_text(
                    json.dumps(
                        {
                            "run_utc": now_utc_s,
                            "upstream_drift_alerts": conc_d["upstream_drift_alerts"],
                            "itineraries": [cand_recheck],
                            "coverage": [{"source": "Trip.com", "dep_iata": "SHA", "dest_scope": "EUROPE", "date_cond": "2027-02", "planned": 1, "status": "PRICED"}],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                br_dr_zh = subprocess.check_output(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(tdrp / "cfg.yaml"), "--input", str(tdrp / "in.json"), "--offline-fx", str(tdrp / "fx.json"), "--allow-missing-evidence", "--lang", "zh"],
                    text=True, encoding="utf-8",
                )
                self.assertIn("上游接口变动提醒", br_dr_zh)
                self.assertIn("请确认是否需要为您核查并更新适配", br_dr_zh)
                br_dr_en = subprocess.check_output(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(tdrp / "cfg.yaml"), "--input", str(tdrp / "in.json"), "--offline-fx", str(tdrp / "fx.json"), "--allow-missing-evidence", "--lang", "en"],
                    text=True, encoding="utf-8",
                )
                self.assertIn("Upstream API Notice", br_dr_en)
                self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", br_dr_en)), f"CJK leaked in EN upstream drift brief: {br_dr_en}")
        finally:
            se._WIZZ_ACTIVE_VERSION = prev_wizz_v

    def test_v1_rev15_39hub_radar_metro_merge_dynamic_topk_date_window_and_full_archive(self) -> None:
        """Verify 39-city EUROPE preset, 3-call Region Wide-Radar, outbound-separate/inbound-merged metro handling,
        dynamic Top-K RT pairing, exact multi-day date windows + --per-day, and Full Search Archive SQLite/Excel (ZH & EN)."""
        from unittest import mock
        from openpyxl import load_workbook
        import copy
        import dataclasses
        import re
        import yaml

        import search_engine as se
        from excel_exporter import CORE_SHEETS, CORE_SHEETS_EN
        from fx_engine import FxRate, cny_identity_rate
        from time_gate import load_airports

        # 1. 39-city EUROPE preset + 16-city EUROPE_CORE alias (all in airports.min.json, zero dupes)
        ap_db = load_airports()
        eu39 = se.REGION_PRESETS["EUROPE"]
        self.assertEqual(len(eu39), 39)
        self.assertEqual(len(set(eu39)), 39)
        for req_code in ("MAD", "ORY", "GVA", "LTN", "HEL", "BRU", "BEG", "OTP", "SAW", "STN", "BGY", "EDI"):
            self.assertIn(req_code, eu39)
        for c in eu39:
            self.assertIn(c, ap_db, f"EUROPE airport {c} missing from airports.min.json!")
        self.assertEqual(len(se.REGION_PRESETS["EUROPE_CORE"]), 16)

        # 2. Exact multi-day date window resolver: per_day=True DEFAULT (every day queried individually with flex=0),
        #    plus explicit per_day=False opt-out merged mode with strict spillover filtering!
        w2_default = se._resolve_date_window("2027-02-05", "2027-02-06")
        self.assertEqual(w2_default["query_slices"], [("2027-02-05", 0), ("2027-02-06", 0)])
        self.assertEqual(w2_default["allowed_dates"], {"2027-02-05", "2027-02-06"})
        self.assertTrue(w2_default["strict_filter"])
        w3_default = se._resolve_date_window("2027-02-05", "2027-02-07")
        self.assertEqual(w3_default["query_slices"], [("2027-02-05", 0), ("2027-02-06", 0), ("2027-02-07", 0)])
        self.assertEqual(w3_default["allowed_dates"], {"2027-02-05", "2027-02-06", "2027-02-07"})
        w2_merged = se._resolve_date_window("2027-02-05", "2027-02-06", per_day=False)
        self.assertEqual(w2_merged["query_slices"], [("2027-02-05", 1)])
        self.assertTrue(w2_merged["strict_filter"])
        w3_merged = se._resolve_date_window("2027-02-05", "2027-02-07", per_day=False)
        self.assertEqual(w3_merged["query_slices"], [("2027-02-06", 1)])

        # 3. Mocked 39-city sweep: verify unmerged outbound PVG/SHA, smart-merged inbound Shanghai,
        #    3-call Region Wide-Radar dark-horse discovery (KRK), dynamic Top-K picking ORY (#37) + KRK,
        #    spillover-date pruning (2027-02-04 dropped) + cutoff-missed return preserved in raw_search_records!
        kiwi_calls: list[tuple[str, str, str, str | None, int, int]] = []

        def _mk_it(fno: str, d_ap: str, a_ap: str, d_loc: str, a_loc: str, price: str, ret_seg: dict | None = None) -> dict:
            legs = [{"leg_id": "out", "segments": [{"operating_flight_no": fno, "dep_iata": d_ap, "arr_iata": a_ap, "dep_local": d_loc, "arr_local": a_loc}]}]
            if ret_seg:
                legs.append({"leg_id": "ret", "segments": [ret_seg]})
            return {
                "itinerary_id": f"mk-{fno.lower()}",
                "provider": "Kiwi",
                "purchase_structure": "SINGLE",
                "legs": legs,
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price, "booking_url": f"https://www.kiwi.com/test/{fno}"}],
            }

        def _fake_kiwi(origin, destination, departure_date, *, return_date=None, departure_flex_days=0, return_flex_days=0, **kw):
            kiwi_calls.append((origin, destination, departure_date, return_date, departure_flex_days, return_flex_days))
            its: list[dict] = []
            if origin == "Shanghai" and destination == "Europe" and not return_date:
                # Radar outbound finds dark-horse KRK + one non-Shanghai HGH leak (must be filtered!) + one spillover 02-04 (must be filtered!)
                its = [
                    _mk_it("LO901", "PVG", "KRK", "2027-02-05T10:00:00", "2027-02-05T18:00:00", "2100"),
                    _mk_it("CA999", "HGH", "MAD", "2027-02-05T10:00:00", "2027-02-05T18:00:00", "1500"),
                    _mk_it("MU404", "PVG", "MAD", "2027-02-04T10:00:00", "2027-02-04T18:00:00", "1200"),
                ]
            elif origin == "Europe" and destination == "Shanghai" and not return_date:
                its = [_mk_it("LO902", "KRK", "PVG", "2027-02-12T10:00:00", "2027-02-13T06:30:00", "2200")]
            elif origin == "Shanghai" and destination == "Europe" and return_date:
                its = [
                    _mk_it(
                        "AF111", "PVG", "ORY", "2027-02-05T11:00:00", "2027-02-05T18:00:00", "4300",
                        ret_seg={"operating_flight_no": "AF112", "dep_iata": "ORY", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"},
                    )
                ]
            elif origin == "SHA" and destination == "MAD" and not return_date:
                # Hongqiao-only bargain (must survive because outbound NEVER merges PVG+SHA!)
                its = [_mk_it("CX327", "SHA", "MAD", "2027-02-06T09:00:00", "2027-02-06T22:00:00", "2472")]
            elif origin == "PVG" and destination == "ORY" and not return_date:
                # Position #37 in EUROPE list — super cheap so Dynamic Top-K MUST select ORY!
                its = [_mk_it("MU553", "PVG", "ORY", "2027-02-05T12:00:00", "2027-02-05T19:00:00", "2050")]
            elif origin == "ORY" and destination == "Shanghai" and not return_date:
                its = [
                    _mk_it("MU554", "ORY", "SHA", "2027-02-12T11:00:00", "2027-02-13T07:00:00", "2150"),
                    # Late return landing 02-14 11:00 (> 09:00 cutoff): pruned from candidates, KEPT in raw_search_records!
                    _mk_it("MU556", "ORY", "PVG", "2027-02-12T22:00:00", "2027-02-14T11:00:00", "1900"),
                ]
            elif return_date and destination in ("ORY", "KRK"):
                rt_o = "PVG" if origin == "Shanghai" else origin
                its = [
                    _mk_it(
                        f"RT{destination}", rt_o, destination, "2027-02-05T13:00:00", "2027-02-05T20:00:00", "4250",
                        ret_seg={"operating_flight_no": f"RB{destination}", "dep_iata": destination, "arr_iata": rt_o, "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-13T06:00:00"},
                    )
                ]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://www.kiwi.com/test"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-39")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi):
            res39 = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05",
                departure_date_end="2027-02-06",
                return_date="2027-02-11",
                return_date_end="2027-02-12",
                open_jaw=True, include_roundtrip=True, max_roundtrip_hubs=2,
                arrive_before_local="2027-02-14T09:00:00", arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )

        # Verify per_day=True DEFAULT: every expected date in dep (05,06) & ret (11,12) was queried individually with flex=0!
        self.assertTrue(res39["query"]["per_day"], "per_day must default to True!")
        out_dep_dates_queried = {(c[2], c[4]) for c in kiwi_calls if c[3] is None and c[1] in eu39}
        self.assertEqual(out_dep_dates_queried, {("2027-02-05", 0), ("2027-02-06", 0)})
        in_ret_dates_queried = {(c[2], c[4]) for c in kiwi_calls if c[3] is None and c[0] in eu39}
        self.assertEqual(in_ret_dates_queried, {("2027-02-11", 0), ("2027-02-12", 0)})
        # Verify outbound kept PVG & SHA separate, inbound merged to Shanghai!
        out_origs = {c[0] for c in kiwi_calls if c[3] is None and c[1] in eu39}
        self.assertEqual(out_origs, {"PVG", "SHA"}, "Outbound MUST keep PVG and SHA separate!")
        in_dests = {c[1] for c in kiwi_calls if c[3] is None and c[0] in eu39}
        self.assertEqual(in_dests, {"Shanghai"}, "Inbound >=15 hubs MUST merge PVG+SHA to Shanghai!")
        self.assertTrue(res39["query"]["merge_city_inbound_applied"])
        self.assertTrue(res39["query"]["region_radar_enabled"])
        # Radar caught dark-horse KRK; Dynamic Top-2 picked ORY (#37) & KRK (NOT static MAD/BCN)!
        self.assertIn("KRK", res39["query"]["radar_dark_horse_hubs"])
        self.assertEqual(set(res39["query"]["dynamic_roundtrip_hubs"]), {"ORY", "KRK"})
        # Hongqiao-only CX327 survived; HGH leak & 2027-02-04 spillover were pruned!
        arch = res39["raw_search_records"]
        arch_fnos = {r["flight_nos"] for r in arch}
        self.assertIn("CX327", arch_fnos)
        self.assertIn("LO901", arch_fnos)
        self.assertNotIn("CA999", arch_fnos, "Non-PVG/SHA HGH radar leak must be filtered!")
        self.assertNotIn("MU404", arch_fnos, "Out-of-window spillover 2027-02-04 must be filtered!")
        # Cutoff-missed MU556 preserved in raw_search_records with CUTOFF_PRUNED status, excluded from inbound_oneways!
        mu556 = next((r for r in arch if r["flight_nos"] == "MU556"), None)
        self.assertIsNotNone(mu556)
        self.assertIn("CUTOFF_PRUNED", mu556["status_note"])
        self.assertFalse(any(s.get("operating_flight_no") == "MU556" for iw in res39["inbound_oneways"] for s in iw["segments"]))
        # Browser plan carries multi-day window, Date Grid & Branch-and-Bound Valid-vs-Valid fallback rule!
        bvp = res39["browser_verification_plan"]
        self.assertEqual(bvp["departure_window"], "2027-02-05..2027-02-06")
        self.assertEqual(bvp["return_window"], "2027-02-11..2027-02-12")
        self.assertIn("Date Grid", bvp["multi_day_strategy"])
        self.assertIn("H(other) < V_best", bvp["multi_day_strategy"])
        fb_b = bvp["multi_day_fallback_rule"]
        self.assertEqual(fb_b["rule"], "BRANCH_AND_BOUND_VALID_VS_VALID")
        self.assertTrue(fb_b["per_day_keyless_active"])
        self.assertEqual(fb_b["departure_dates"], ["2027-02-05", "2027-02-06"])
        self.assertEqual(fb_b["return_dates"], ["2027-02-11", "2027-02-12"])
        # Verify zero duplicate coverage unit_keys even when Phase 2 runs winning exact RT + merged RT fallback!
        cov_keys_39 = [c["unit_key"] for c in res39["coverage"]]
        self.assertEqual(len(cov_keys_39), len(set(cov_keys_39)), "Duplicate coverage unit_keys in 39-hub multi-day sweep!")
        plan_a_md = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="EUROPE",
            departure_date="2027-02-05", departure_date_end="2027-02-07",
            return_date="2027-02-11", return_date_end="2027-02-13",
        )
        self.assertEqual(plan_a_md["query"]["departure_window"], "2027-02-05..2027-02-07")
        self.assertIn("Date Grid", plan_a_md["multi_day_strategy"])
        self.assertEqual(plan_a_md["multi_day_fallback_rule"]["rule"], "BRANCH_AND_BOUND_VALID_VS_VALID")
        self.assertNotIn("per_day_keyless_default", plan_a_md["multi_day_fallback_rule"])
        self.assertEqual(plan_a_md["multi_day_fallback_rule"]["departure_dates"], ["2027-02-05", "2027-02-06", "2027-02-07"])
        self.assertEqual(plan_a_md["multi_day_fallback_rule"]["return_dates"], ["2027-02-11", "2027-02-12", "2027-02-13"])
        # Verify --flex-days also emits multi_day_fallback_rule on Rule A browser_only plan!
        plan_a_fl = se.build_browser_only_plan(
            origins="PVG", destinations="MAD", departure_date="2027-02-06", departure_flex_days=1,
        )
        self.assertEqual(plan_a_fl["multi_day_fallback_rule"]["departure_dates"], ["2027-02-05", "2027-02-06", "2027-02-07"])

        # 3b. Kiwi shared 429 circuit-breaker stops hammering immediately after 3 consecutive blocks!
        cb_calls = {"n": 0}
        def _fake_kiwi_429(*a, **kw):
            cb_calls["n"] += 1
            return {"provider": "Kiwi", "status": "BLOCKED_BY_CAPTCHA", "itineraries": [], "manual_url": "https://www.kiwi.com/test", "error": "Kiwi MCP HTTP 429"}
        with mock.patch.object(se, "_init_kiwi_session", return_value=(429, "")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_429):
            res_cb = se.search_multi_airport("PVG", "EUROPE", "2027-02-06", providers="kiwi", max_concurrency=2)
        self.assertTrue(res_cb["concurrency"]["kiwi_circuit_broken"])
        self.assertLessEqual(cb_calls["n"], 5, f"Kiwi 429 circuit breaker leaked calls: {cb_calls['n']}")

        # 4. End-to-end query -> SQLite search_archive -> bilingual Excel (ZH & EN) Full Search Archive verification!
        self.assertIn("全量检索底表", CORE_SHEETS)
        self.assertIn("Full Search Archive", CORE_SHEETS_EN)
        with tempfile.TemporaryDirectory() as td_arch:
            root = Path(td_arch)
            cli_path = SCRIPTS_DIR / "flight_cli.py"
            cfg_arch = copy.deepcopy(_sample_config())
            cfg_arch["task_key"] = "rev15-archive-test"
            cfg_arch["route_label"] = "PVG_Europe"
            cfg_arch["legs"] = [
                {
                    "leg_id": "out", "origin": "PVG/SHA", "destination": "EUROPE",
                    "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-07T23:59:59", "tz": "Asia/Shanghai", "include_start": True, "include_end": True}],
                    "arrival_window": None,
                },
                {
                    "leg_id": "ret", "origin": "EUROPE", "destination": "PVG/SHA",
                    "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-13T23:59:59", "tz": "LOCAL", "include_start": True, "include_end": True}],
                    "arrival_window": {"start": None, "end": "2027-02-14T09:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                },
            ]
            (root / "cfg.yaml").write_text(yaml.safe_dump(cfg_arch, allow_unicode=True), encoding="utf-8")
            fx_arch = {
                "EUR": dataclasses.asdict(FxRate("EUR", "7.80", "TEST", "https://example.test", "1", "DIRECT", "2026-12-22", "2026-12-22", "2026-12-22T00:00:00Z", "DIRECT", "7.80")),
            }
            (root / "fx.json").write_text(json.dumps(fx_arch, ensure_ascii=False), encoding="utf-8")
            (root / "in.json").write_text(json.dumps(res39, ensure_ascii=False), encoding="utf-8")
            ex_zh_dir = root / "ex_zh"
            ex_en_dir = root / "ex_en"
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(root / "cfg.yaml"), "--input", str(root / "in.json"), "--offline-fx", str(root / "fx.json"), "--allow-missing-evidence", "--export-excel-dir", str(ex_zh_dir), "--lang", "zh"],
                check=True, capture_output=True, text=True, encoding="utf-8",
            )
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(root / "cfg.yaml"), "--input", str(root / "in.json"), "--offline-fx", str(root / "fx.json"), "--allow-missing-evidence", "--export-excel-dir", str(ex_en_dir), "--lang", "en"],
                check=True, capture_output=True, text=True, encoding="utf-8",
            )
            zh_xlsx = next(ex_zh_dir.glob("*.xlsx"))
            en_xlsx = next(ex_en_dir.glob("*.xlsx"))
            wb_z = load_workbook(zh_xlsx, read_only=True)
            try:
                self.assertEqual(wb_z.sheetnames[0], "精选方案速览")
                self.assertEqual(wb_z.sheetnames[2], "全量检索底表")
                ws_z = wb_z["全量检索底表"]
                z_rows = list(ws_z.iter_rows(values_only=True))
                self.assertGreaterEqual(len(z_rows), 7, "Full Search Archive must retain all raw one-ways, radar, cutoff-pruned & composed rows!")
                all_z_text = "\n".join(str(c) for r in z_rows for c in r if c is not None)
                self.assertIn("CX327", all_z_text)
                self.assertIn("MU556", all_z_text)
                self.assertIn("超最晚抵达截止", all_z_text)
                # Audit regression #1 & #3: 2-leg evaluated rows MUST contain [返程] return leg (ZH) and NEVER leak '终点落地' in layovers (col 13)!
                eval_z_rows = [r for r in z_rows[1:] if r[21] and str(r[21]).startswith("入榜")]
                self.assertTrue(eval_z_rows, "Expected ranked evaluated rows in Full Search Archive")
                self.assertTrue(any("[返程]" in str(r[14] or "") for r in eval_z_rows), f"Missing [返程] return leg in schedule_detail: {[r[14] for r in eval_z_rows[:2]]}")
                for r in z_rows[1:]:
                    self.assertNotIn("终点落地", str(r[13] or ""), f"Layover leaked 终点落地: {r[13]}")
            finally:
                wb_z.close()
            wb_e = load_workbook(en_xlsx, read_only=True)
            try:
                self.assertEqual(wb_e.sheetnames[2], "Full Search Archive")
                ws_e = wb_e["Full Search Archive"]
                e_rows = list(ws_e.iter_rows(values_only=True))
                self.assertEqual(len(e_rows), len(z_rows))
                all_e_text = "\n".join(str(c) for r in e_rows for c in r if c is not None)
                self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", all_e_text)), f"CJK leaked into EN Full Search Archive: {all_e_text[:300]}")
                eval_e_rows = [r for r in e_rows[1:] if r[21] and str(r[21]).startswith("RANKED_TOP")]
                self.assertTrue(any("[L2]" in str(r[14] or "") for r in eval_e_rows), f"Missing [L2] return leg in EN schedule_detail: {[r[14] for r in eval_e_rows[:2]]}")
                for r in e_rows[1:]:
                    self.assertNotIn("Final arrival", str(r[13] or ""), f"Layover leaked Final arrival: {r[13]}")
            finally:
                wb_e.close()

        # 5. Rev15 audit regression guards:
        # (a) Non-open-jaw RT must NOT enqueue 1-way RADAR_OUTBOUND; (b) SCHENGEN radar filters non-Schengen LHR/IST;
        # (c) --per-day emits unique coverage unit_keys; (d) Wizz Air multi-day window & Ryanair clamped window;
        # (e) localize_structure_text leaves zero CJK on baggage strings!
        from ranking_engine import localize_structure_text
        for zh_bag in ("不含免费托运(仅手提)", "含1件23kg免费托运", "单独票1/2(去程联程·2段): 含1件23kg免费托运"):
            en_bag = localize_structure_text(zh_bag, "en")
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_bag)), f"CJK leak in localize_structure_text({zh_bag!r}) -> {en_bag!r}")

        rt_calls: list[tuple] = []
        def _fake_kiwi_rt_scope(origin, destination, departure_date, *, return_date=None, **kw):
            rt_calls.append((origin, destination, departure_date, return_date))
            if origin in ("PVG", "Shanghai") and destination == "Europe" and return_date:
                return {
                    "provider": "Kiwi", "status": "PRICED", "manual_url": "https://www.kiwi.com/test",
                    "itineraries": [
                        _mk_it("BA99", "PVG", "LHR", "2027-02-05T10:00:00", "2027-02-05T16:00:00", "3200",
                               ret_seg={"operating_flight_no": "BA98", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-13T06:00:00"}),
                        _mk_it("IB99", "PVG", "MAD", "2027-02-05T10:00:00", "2027-02-05T16:00:00", "4100",
                               ret_seg={"operating_flight_no": "IB98", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-13T06:00:00"}),
                    ],
                }
            return {"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://www.kiwi.com/test"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rt")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_rt_scope):
            res_rt_sch = se.search_multi_airport(
                "PVG", "MAD,BCN,MXP,FCO,CDG,AMS,FRA,PRG", "2027-02-05",
                departure_date_end="2027-02-06", return_date="2027-02-12", per_day=True,
                open_jaw=False, providers="kiwi", max_concurrency=4,
            )
        self.assertFalse(any(c[1] == "Europe" and c[3] is None for c in rt_calls), "Non-open-jaw RT must NOT enqueue 1-way RADAR_OUTBOUND!")
        rt_dests_found = {it["legs"][0]["segments"][-1]["arr_iata"] for it in res_rt_sch["itineraries"]}
        self.assertNotIn("LHR", rt_dests_found, "Named/Schengen radar must filter out-of-scope LHR!")
        self.assertIn("MAD", rt_dests_found)
        cov_keys = [c["unit_key"] for c in res_rt_sch["coverage"]]
        self.assertEqual(len(cov_keys), len(set(cov_keys)), f"Duplicate coverage unit_keys under --per-day: {cov_keys}")

        wz_its, _ = se.parse_wizzair_timetable(
            {
                "outboundFlights": [
                    {"departureStation": "BUD", "arrivalStation": "LTN", "departureDates": ["2027-02-05T07:00:00"], "price": {"amount": 35, "currencyCode": "EUR"}},
                    {"departureStation": "BUD", "arrivalStation": "LTN", "departureDates": ["2027-02-06T07:00:00"], "price": {"amount": 29, "currencyCode": "EUR"}},
                    {"departureStation": "BUD", "arrivalStation": "LTN", "departureDates": ["2027-02-04T07:00:00"], "price": {"amount": 19, "currencyCode": "EUR"}},
                ],
                "returnFlights": [],
            },
            allowed_dates={"2027-02-05", "2027-02-06"},
        )
        self.assertEqual([it["legs"][0]["segments"][0]["dep_local"][:10] for it in wz_its], ["2027-02-06", "2027-02-05"])

    def test_v1_rev16_reverse_region_codeshare_dedup_exclude_only_and_merge_quotes(self) -> None:
        """Verify P0-P2 upgrades: reverse-region radar/metro-merge/dest-gateways, cross-carrier codeshare physical dedup + L3 linking,
        EXCLUDE_ONLY visa policy & fcli rerank, comprehensive interleaved browser plan (<=4 GF batches, no /travel/clk/f, L1/L2 light),
        two-tier L3-verified outlier label (ZH/EN), and fcli merge-quotes with FRU->BSZ alias normalization."""
        import copy
        import dataclasses
        import re
        from unittest import mock
        import yaml

        import search_engine as se
        from fx_engine import FxRate, cny_identity_rate
        from ranking_engine import (
            evaluate_itinerary,
            localize_cny_text_to_currency,
            localize_structure_text,
            rank_itineraries,
            rank_specialty_lists,
        )

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. P0.1: Reverse regional sweep (EUROPE -> PVG,SHA) + bidirectional --expand-dest-gateways + P1 comprehensive interleaved browser plan
        rev_calls: list[tuple[str, str, str, str | None]] = []

        def _mk_ow(fno: str, d_ap: str, a_ap: str, d_loc: str, a_loc: str, price: str) -> dict:
            return {
                "itinerary_id": f"ow-{fno.lower()}-{d_ap.lower()}-{a_ap.lower()}",
                "provider": "Kiwi",
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": fno, "dep_iata": d_ap, "arr_iata": a_ap, "dep_local": d_loc, "arr_local": a_loc}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price, "booking_url": f"https://kiwi.com/u/{fno.lower()}"}],
            }

        def _fake_kiwi_rev(origin, destination, departure_date, *, return_date=None, **kw):
            rev_calls.append((origin, destination, departure_date, return_date))
            its: list[dict] = []
            if origin == "Europe" and destination == "Shanghai":
                its = [_mk_ow("LO808", "KRK", "SHA", f"{departure_date}T09:00:00", "2027-02-13T08:00:00", "2650")]
            elif origin == "BCN" and destination == "Shanghai":
                its = [_mk_ow("AH2015", "BCN", "PVG", f"{departure_date}T10:00:00", "2027-02-14T04:00:00", "2817")]
            elif origin == "BUD" and destination == "Shanghai":
                its = [_mk_ow("MU8640", "BUD", "PVG", f"{departure_date}T11:30:00", "2027-02-14T05:25:00", "3023")]
            elif origin == "Europe" and destination in ("HKG", "ICN", "XMN", "CAN"):
                its = [
                    _mk_ow(f"GW{destination}", "ATH", destination, f"{departure_date}T14:00:00", "2027-02-13T04:00:00", "2413"),
                    _mk_ow(f"LATE{destination}", "ATH", destination, f"{departure_date}T23:00:00", "2027-02-14T18:00:00", "1800"),
                ]
            elif origin in ("HKG", "ICN", "XMN", "CAN") and destination == "Shanghai":
                its = [_mk_ow(f"FD{origin}", origin, "PVG", "2027-02-13T08:00:00", "2027-02-13T10:15:00", "1153")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://www.kiwi.com/test"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rev16")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_rev):
            res_rev = se.search_multi_airport(
                "EUROPE", "PVG,SHA", "2027-02-11",
                departure_date_end="2027-02-12",
                expand_dest_gateways_opt=True,
                arrive_before_local="2027-02-14T10:00:00",
                arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )

        self.assertTrue(res_rev["query"]["region_radar_enabled"], "Reverse EUROPE->SHANGHAI must enable Region Wide-Radar!")
        self.assertTrue(res_rev["query"]["merge_city_dest_applied"], "Reverse >=15 origins -> PVG,SHA must collapse destination to Shanghai!")
        self.assertIn("KRK", res_rev["query"]["radar_dark_horse_hubs"], "Reverse radar must catch dark-horse origin KRK!")
        # Verify PVG & SHA were merged into Shanghai (not separate PVG + SHA calls for all 39 origins!)
        eu39_dests = {c[1] for c in rev_calls if c[0] in se.REGION_PRESETS["EUROPE"]}
        self.assertEqual(eu39_dests, {"Shanghai"})
        # Verify destination nearby gateways (HKG/ICN/XMN/CAN + PEK/PKX/HGH/NKG) + feeders ran and archived cleanly
        self.assertTrue(res_rev["query"]["dest_gateways_expanded"])
        self.assertEqual(res_rev["query"]["dest_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        arch_notes = {r.get("status_note") for r in res_rev["raw_search_records"]}
        self.assertIn("NEARBY_GATEWAY_REF", arch_notes)
        self.assertIn("GATEWAY_FEEDER_REF", arch_notes)
        self.assertTrue(any("GATEWAY_DEST_CUTOFF_PRUNED" in str(n) for n in arch_notes), f"Late GATEWAY_DEST must be pruned: {arch_notes}")
        self.assertTrue(res_rev.get("nearby_gateway_summary"))
        # Late ¥1800 gateway flight landing after cutoff must NOT hijack gateway_dest_best!
        self.assertEqual(res_rev["nearby_gateway_summary"][0]["long_haul_best"]["approx_cny"], 2413.0)

        # Verify P1 browser verification plan honors user's broad coverage & anti-risk rhythm + reverse-region gf_urls/trip_urls!
        bvp = res_rev["browser_verification_plan"]
        self.assertTrue(any(u["route"].startswith(("KRK->", "BCN->", "BUD->")) for u in bvp["google_flights_browser_urls"]), bvp["google_flights_browser_urls"])
        self.assertTrue(any(u["route"].endswith("->SHA") for u in bvp["trip_com_browser_urls"]), bvp["trip_com_browser_urls"])
        bo_rev = se.build_browser_only_plan(
            origins="EUROPE", destinations="PVG,SHA", departure_date="2027-02-11", departure_date_end="2027-02-13", expand_dest_gateways_opt=True
        )
        self.assertTrue(bo_rev["query"]["dest_gateways_expanded"])
        self.assertEqual(bo_rev["query"]["dest_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        self.assertTrue(all(u["route"].endswith("->PVG") for u in bo_rev["stage2_deep_dive"]["google_flights_browser_urls"]))
        gf_batches = bvp.get("google_flights_batches") or []
        self.assertGreaterEqual(len(gf_batches), 5, "Must keep broad multi-batch Google Flights coverage for EUROPE!")
        for b in gf_batches:
            self.assertLessEqual(len(b["origins"]), 4, "Every Google Flights multi-origin batch must have <=4 origins!")
            self.assertNotIn(",", b["destination_query"], "Destination query must use city entity, not comma pair!")
        trip_sched = bvp.get("trip_com_interleaved_schedule") or []
        self.assertGreaterEqual(len(trip_sched), 16, "Trip.com coverage must stay comprehensive (>=16 hubs), never shrunk!")
        rules_b = bvp.get("browser_execution_rules") or {}
        self.assertTrue(rules_b.get("forbid_google_clk_redirect"))
        self.assertTrue(rules_b.get("post_gf_targeted_trip_com"))
        self.assertEqual(rules_b.get("trip_com_execution_stage"), "POST_GF_TARGETED")
        self.assertFalse(rules_b.get("interleave_gf_and_trip"))
        self.assertTrue(rules_b.get("l1_l2_price_only_skip_checkout"))

        # 2. P0.2 + P2.1: Cross-carrier codeshare physical dedup (FM870 == MU8640) + auto L3 linking + two-tier outlier label (ZH & zero-CJK EN)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_webp = root / "l3_bud_mu8640.webp"
            ev_webp.write_bytes(b"RIFF\x10\x00\x00\x00WEBPVP8 fake")
            now_u = "2026-12-22T06:00:00+00:00"
            fx_snap = {
                "CNY": cny_identity_rate(now_u),
                "USD": FxRate("USD", "7.0", "CFETS_CNY", "https://example.test", "1", "DIRECT", "2026-12-22", now_u, now_u, "7.0", "7.0"),
            }
            cfg_ow = {
                "task_key": "rev16-ow",
                "route_label": "Europe->Shanghai",
                "mode": "QUERY",
                "trip_type": "ONE_WAY",
                "baggage": "NONE",
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passport": "CN", "held": ["SCHENGEN"], "unsupported": []},
                "currency": "CNY",
                "legs": [
                    {
                        "origin": "EUROPE", "destination": "PVG,SHA",
                        "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                        "arrival_window": {"start": None, "end": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                    }
                ],
            }
            it_fm_gf = {
                "itinerary_id": "gf-fm870", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13T11:30:00", "arr_local": "2027-02-14T05:25:00", "airline": "FM"}]}],
                "tickets": [{"seller": "Google Flights / Kiwi (FM)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2776"}],
            }
            it_mu_l3 = {
                "itinerary_id": "l3-mu8640", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU8640", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13T11:30:00", "arr_local": "2027-02-14T05:25:00", "airline": "MU"}]}],
                "tickets": [{"seller": "Kiwi.com (MU)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_webp), "currency": "CNY", "price_orig": "3023.02"}],
            }
            it_fm_trip = {
                "itinerary_id": "trip-fm870", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-13T11:30:00", "arr_local": "2027-02-14T05:25:00", "airline": "FM"}]}],
                "tickets": [{"seller": "Trip.com (FM)", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "7481"}],
            }
            # Same-carrier distinct flight numbers sharing a synthetic timestamp MUST NOT collapse!
            it_mu_a = {
                "itinerary_id": "mu-a", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU220", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T13:35:00", "arr_local": "2027-02-12T07:25:00", "airline": "MU"}]}],
                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4100"}],
            }
            it_mu_b = {
                "itinerary_id": "mu-b", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU258", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T13:35:00", "arr_local": "2027-02-12T07:25:00", "airline": "MU"}]}],
                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4200"}],
            }
            evs = [evaluate_itinerary(x, cfg_ow, fx_snap, require_booking_evidence=True) for x in (it_fm_gf, it_mu_l3, it_fm_trip, it_mu_a, it_mu_b)]
            ranked, evs = rank_itineraries(evs, cfg_ow)
            specs = rank_specialty_lists(evs, cfg_ow, top_n=5)
            # FM870 + MU8640 + Trip FM870 must collapse into 1 slot; MU220 & MU258 stay 2 distinct slots -> total 3!
            self.assertEqual(len(ranked), 3, f"Expected 3 deduped flights (codeshare merged, same-carrier kept), got {[x['itinerary_id'] for x in ranked]}")
            self.assertEqual(len(specs["ZERO_TRANSIT_TOP5"]), 3)
            w_bud = ranked[0]
            self.assertEqual(w_bud["itinerary_id"], "gf-fm870")
            self.assertIn("MU8640", w_bud.get("codeshare_aliases") or [])
            self.assertIn("同程L3已核 ¥3023.02", w_bud.get("l3_checked_note") or "")
            # P2.1: Because L3 ALREADY held steady on same physical flight, warning MUST upgrade from 疑似幽灵缓存价 to 极端跨源低价!
            self.assertIn("⚠极端跨源低价(L3未跳价", w_bud["direct_airline_note"])
            self.assertNotIn("禁直接采信·优先L3验真", w_bud["direct_airline_note"])
            en_l3_note = localize_cny_text_to_currency(localize_structure_text(w_bud["direct_airline_note"], "en"), "USD", fx_snap)
            self.assertIn("Extreme Cross-Source Low Fare", en_l3_note)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_l3_note)), f"CJK leaked in EN L3 outlier note: {en_l3_note}")

            # 3. P0.3: EXCLUDE_ONLY visa policy + excluded_transit_airports + fcli rerank + P2.2 fcli merge-quotes (FRU->BSZ alias)
            it_alg = {
                "itinerary_id": "ah-alg", "purchase_structure": "SINGLE",
                "legs": [{"segments": [
                    {"operating_flight_no": "AH2015", "dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12T19:05:00", "arr_local": "2027-02-12T20:25:00", "airline": "AH"},
                    {"operating_flight_no": "AH3082", "dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13T08:00:00", "arr_local": "2027-02-14T04:00:00", "airline": "AH"},
                ]}],
                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2731"}],
            }
            it_fru = {
                "itinerary_id": "trip-fru", "purchase_structure": "DIY2",
                "legs": [{"segments": [
                    {"operating_flight_no": "VF279", "dep_iata": "SAW", "arr_iata": "FRU", "dep_local": "2027-02-11T20:50:00", "arr_local": "2027-02-12T05:05:00", "airline": "VF"},
                    {"operating_flight_no": "CZ6006", "dep_iata": "FRU", "arr_iata": "PVG", "dep_local": "2027-02-12T09:50:00", "arr_local": "2027-02-12T20:15:00", "airline": "CZ", "self_transfer": True},
                ]}],
                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2883"}],
            }
            # Merge base + extra via CLI `merge-quotes` (also checks FRU->BSZ alias & evidence_dir resolution!)
            base_p = root / "base.json"
            extra_p = root / "extra.json"
            merged_p = root / "merged.json"
            it_mu_rel = copy.deepcopy(it_mu_l3)
            # Test stale .png path resolving automatically to existing compressed .webp sibling via --evidence-dir!
            it_mu_rel["tickets"][0]["evidence_path"] = "l3_bud_mu8640.png"
            base_p.write_text(json.dumps({
                "run_utc": now_u,
                "itineraries": [it_alg, it_fm_gf],
                "coverage": [{"source": "Kiwi", "dep_iata": "BCN", "status": "PRICED"}],
                "raw_search_records": [],
                "nearby_gateway_summary": [{"gateway": "HKG", "combined_flight_est_cny": 3566.0}],
            }), encoding="utf-8")
            extra_p.write_text(json.dumps({
                "itineraries": [it_fru, it_mu_rel, it_fm_trip],
                "coverage": [{"source": "Trip.com", "dep_iata": "SAW", "status": "PRICED"}],
                "raw_search_records": [{"record_key": "raw-fru-1", "origin": "SAW", "destination": "PVG", "route": "SAW→FRU→PVG"}],
            }), encoding="utf-8")
            mq_res = json.loads(
                subprocess.check_output(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(extra_p), "--evidence-dir", str(root), "--output", str(merged_p)],
                    text=True, encoding="utf-8",
                )
            )
            self.assertEqual(mq_res["itineraries_count"], 5)
            self.assertGreaterEqual(mq_res["aliases_normalized"], 3)
            self.assertEqual(mq_res["missing_evidence_count"], 0)
            merged_obj = json.loads(merged_p.read_text(encoding="utf-8"))
            self.assertTrue(merged_obj.get("nearby_gateway_summary"))
            mu_merged = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "l3-mu8640")
            self.assertTrue(str(mu_merged["tickets"][0]["evidence_path"]).endswith(".webp"))
            raw_fru = next(r for r in merged_obj["raw_search_records"] if r.get("record_key") == "raw-fru-1")
            self.assertEqual(raw_fru["route"], "SAW→BSZ→PVG")
            fru_merged = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "trip-fru")
            self.assertEqual(fru_merged["legs"][0]["segments"][0]["arr_iata"], "BSZ", "FRU alias must normalize to BSZ!")
            self.assertGreaterEqual(len(merged_obj["raw_search_records"]), 5, "Browser quotes must auto-archive into raw_search_records!")
            # Verify ranking_engine normalizes legacy FRU in excluded_transit_airports against BSZ!
            cfg_excl_fru = copy.deepcopy(cfg_ow)
            cfg_excl_fru["visa_policy"] = "EXCLUDE_ONLY"
            cfg_excl_fru["excluded_transit_airports"] = ["FRU"]
            ev_excl_fru = evaluate_itinerary(fru_merged, cfg_excl_fru, fx_snap, require_booking_evidence=False)
            self.assertFalse(ev_excl_fru["eligible"])
            self.assertIn("EXCLUDED_TRANSIT_AIRPORT:BSZ", ev_excl_fru["elimination_reasons"])

            # Now test `fcli rerank --exclude-countries DZ --exclude-airports ALG` (EXCLUDE_ONLY: excludes ALG, KEEPS BSZ with visa annotation without needing visa_status=OK!)
            cfg_p = root / "cfg.yaml"
            fx_p = root / "fx.json"
            cfg_p.write_text(yaml.safe_dump(cfg_ow, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps({k: dataclasses.asdict(v) for k, v in fx_snap.items()}, ensure_ascii=False), encoding="utf-8")
            rr_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "rerank", "--config", str(cfg_p), "--input", str(merged_p), "--offline-fx", str(fx_p), "--exclude-countries", "DZ", "--exclude-airports", "ALG", "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("EXCLUDE_ONLY", rr_zh)
            self.assertIn("TOP1  ¥2776.00", rr_zh)
            self.assertIn("⚠自转入境需吉尔吉斯斯坦签(BSZ)", rr_zh)
            self.assertIn("签证剔除备选", rr_zh)
            self.assertIn("2731.00", rr_zh)
            rr_en = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "rerank", "--config", str(cfg_p), "--input", str(merged_p), "--offline-fx", str(fx_p), "--exclude-countries", "DZ", "--exclude-airports", "ALG", "--lang", "en", "--display-currency", "USD"],
                text=True, encoding="utf-8",
            )
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", rr_en)), f"CJK leaked in EN rerank output: {rr_en}")

    def test_v1_rev17_merge_schema_dark_horses_align_and_brief_display(self) -> None:
        """Verify Rev 17 (#2-#5): baggage_note tolerance & checked-bag regex + schema_warnings,
        all-scope dark-horse hubs (WMI/CRL) + details, merge-quotes --align-schedule-from-base
        with strict ambiguity guard, and codeshare aliases + nearby_gateway_summary in brief & Excel (ZH/EN)."""
        import dataclasses
        import re
        from unittest import mock
        from openpyxl import load_workbook
        import yaml

        import search_engine as se
        from fx_engine import FxRate, cny_identity_rate
        from ranking_engine import ticket_has_checked_baggage

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. #2 Checked-baggage regex enhancement (positive variants + negative precedence!)
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "含托运行李+手提行李"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "托运行李已含"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "Checked baggage included"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "含免费托运行李"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "不含免费托运(仅手提)"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "无托运行李"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Checked bag not included"}))

        # 2. #3 All-scope dark-horse airport tracking (even when returned from MAIN city jobs like WAW->WMI, BRU->CRL!)
        def _mk_ow(fno: str, d_ap: str, a_ap: str, d_loc: str, a_loc: str, price: str) -> dict:
            return {
                "itinerary_id": f"dh-{fno.lower()}-{d_ap.lower()}-{a_ap.lower()}",
                "provider": "Kiwi",
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": fno, "dep_iata": d_ap, "arr_iata": a_ap, "dep_local": d_loc, "arr_local": a_loc}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price, "booking_url": f"https://kiwi.com/u/{fno.lower()}"}],
            }

        def _fake_kiwi_dh(origin, destination, departure_date, *, return_date=None, **kw):
            its: list[dict] = []
            if origin == "WAW" and destination == "Shanghai":
                its = [_mk_ow("W61411", "WMI", "PVG", f"{departure_date}T11:30:00", "2027-02-13T04:00:00", "3051")]
            elif origin == "BRU" and destination == "Shanghai":
                its = [_mk_ow("FR4496", "CRL", "PVG", f"{departure_date}T07:45:00", "2027-02-13T04:00:00", "3158")]
            elif origin == "Europe" and destination == "HKG":
                its = [_mk_ow("GW100", "ATH", "HKG", f"{departure_date}T14:00:00", "2027-02-13T04:00:00", "2712")]
            elif origin == "HKG" and destination == "Shanghai":
                its = [_mk_ow("FD100", "HKG", "PVG", "2027-02-13T08:00:00", "2027-02-13T10:15:00", "1556")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://www.kiwi.com/test"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rev17")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_dh):
            res_dh = se.search_multi_airport(
                "EUROPE", "PVG,SHA", "2027-02-12",
                expand_dest_gateways_opt=True,
                arrive_before_local="2027-02-14T10:00:00",
                arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )

        dh_hubs = res_dh["query"].get("radar_dark_horse_hubs") or []
        self.assertIn("WMI", dh_hubs, f"WMI returned by MAIN WAW job must be captured in radar_dark_horse_hubs: {dh_hubs}")
        self.assertIn("CRL", dh_hubs, f"CRL returned by MAIN BRU job must be captured in radar_dark_horse_hubs: {dh_hubs}")
        self.assertNotIn("HKG", dh_hubs, "Gateway reference hubs must NOT pollute radar_dark_horse_hubs!")
        dh_details = {d["iata"]: d for d in (res_dh["query"].get("radar_dark_horse_details") or [])}
        self.assertEqual(dh_details["WMI"]["metro_hint"], "WAW")
        self.assertEqual(dh_details["CRL"]["metro_hint"], "BRU")

        # 3. #2 + #4 + #5 End-to-end merge-quotes (--align-schedule-from-base, baggage_note fallback, schema_warnings,
        #    ambiguity refusal) + query/Excel ZH & EN (codeshare alias + nearby_gateway_summary!)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_u = "2026-12-22T08:00:00+00:00"
            base_its = [
                {
                    "itinerary_id": "base-prg-258", "provider": "Kiwi", "purchase_structure": "DIY2",
                    "legs": [{"segments": [
                        {"operating_flight_no": "DE4483", "dep_iata": "PRG", "arr_iata": "FRA", "dep_local": "2027-02-11T11:45:00", "arr_local": "2027-02-11T12:55:00", "airline": "DE"},
                        {"operating_flight_no": "MU258", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T19:10:00", "arr_local": "2027-02-12T13:10:00", "airline": "MU", "self_transfer": True},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3033", "booking_url": "https://kiwi.com/u/prg258"}],
                },
                {
                    "itinerary_id": "base-bru-vf66", "provider": "Kiwi", "purchase_structure": "DIY2",
                    "legs": [{"segments": [
                        {"operating_flight_no": "VF66", "dep_iata": "BRU", "arr_iata": "SAW", "dep_local": "2027-02-11T13:50:00", "arr_local": "2027-02-11T19:20:00", "airline": "VF"},
                        {"operating_flight_no": "CZ6997", "dep_iata": "SAW", "arr_iata": "SHA", "dep_local": "2027-02-11T21:50:00", "arr_local": "2027-02-12T20:15:00", "airline": "CZ", "self_transfer": True},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3242"}],
                },
                {
                    "itinerary_id": "base-vce-786", "provider": "Kiwi", "purchase_structure": "SINGLE",
                    "legs": [{"segments": [
                        {"operating_flight_no": "MU786", "dep_iata": "VCE", "arr_iata": "PVG", "dep_local": "2027-02-11T10:30:00", "arr_local": "2027-02-12T05:00:00", "airline": "MU"},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3998", "booking_url": "https://kiwi.com/u/vce786"}],
                },
                {
                    "itinerary_id": "base-bud-mu8640", "provider": "Kiwi", "purchase_structure": "SINGLE",
                    "legs": [{"segments": [
                        {"operating_flight_no": "MU8640", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00", "airline": "MU"},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3349", "booking_url": "https://kiwi.com/u/bud8640"}],
                },
                # Ambiguity pair on FRA->PVG 2027-02-11 (2 distinct MU flights -> alignment by carrier-only MUST refuse to guess!)
                {
                    "itinerary_id": "base-fra-220", "provider": "Kiwi", "purchase_structure": "SINGLE",
                    "legs": [{"segments": [
                        {"operating_flight_no": "MU220", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T13:35:00", "arr_local": "2027-02-12T07:25:00", "airline": "MU"},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4100"}],
                },
                {
                    "itinerary_id": "base-fra-258", "provider": "Kiwi", "purchase_structure": "SINGLE",
                    "legs": [{"segments": [
                        {"operating_flight_no": "MU258", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T19:10:00", "arr_local": "2027-02-12T13:10:00", "airline": "MU"},
                    ]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4019"}],
                },
            ]
            base_payload = {
                "run_utc": now_u,
                "itineraries": base_its,
                "coverage": [{"unit_key": "k1", "source": "Kiwi", "status": "PRICED"}],
                "raw_search_records": [],
                "nearby_gateway_summary": [
                    {
                        "gateway": "CAN",
                        "long_haul_best": {"gateway": "CAN", "origin": "ATH", "approx_cny": 2412.0, "flights": "6E1902+6E1701"},
                        "feeder_best": {"gateway": "CAN", "dest": "SHA", "approx_cny": 1064.0, "flights": "9C8930"},
                        "combined_flight_est_cny": 3476.0,
                    },
                    {
                        "gateway": "ICN",
                        "long_haul_best": {"gateway": "ICN", "origin": "MAD", "approx_cny": 3027.0, "flights": "EY102+EY822"},
                        "feeder_best": {"gateway": "ICN", "dest": "PVG", "approx_cny": 1087.0, "flights": "MU5012"},
                        "combined_flight_est_cny": 4114.0,
                    },
                ],
            }
            extra_payload = {
                "itineraries": [
                    # Minimal browser JSON #1: exact flight numbers only (no timestamps!) + baggage_note alias -> aligns cleanly!
                    {
                        "itinerary_id": "gf-prg-min", "purchase_structure": "SINGLE",
                        "dep_date": "2027-02-11", "flights": ["DE4483", "MU258"],
                        "tickets": [{"seller": "Trip.com (DE+MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3676", "baggage_note": "含免费托运行李+手提行李"}],
                    },
                    # Minimal browser JSON #2: unique (dep, arr, dep_date, carrier) match -> aligns to MU786!
                    {
                        "itinerary_id": "trip-vce-min", "purchase_structure": "SINGLE",
                        "dep_iata": "VCE", "arr_iata": "PVG", "dep_date": "2027-02-11", "airline": "MU",
                        "tickets": [{"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3912", "baggage_note": "含托运行李"}],
                    },
                    # Leading-zero flight number VF066 aligns cleanly to base VF66 and preserves DIY2 self_transfer!
                    {
                        "itinerary_id": "trip-bru-vf066", "purchase_structure": "DIY2",
                        "dep_date": "2027-02-11", "flights": ["VF066", "CZ6997"],
                        "tickets": [{"seller": "Trip.com (VF+CZ)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3096", "baggage_summary": "不含免费托运(含手提)"}],
                    },
                    # stops=1 shorthand on VCE->PVG MU MUST NOT falsely match nonstop MU786!
                    {
                        "itinerary_id": "trip-vce-1stop-guard", "purchase_structure": "SINGLE",
                        "dep_iata": "VCE", "arr_iata": "PVG", "dep_date": "2027-02-11", "airline": "MU", "stops": 1,
                        "tickets": [{"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "4111"}],
                    },
                    # Minimal browser JSON #3: ambiguous FRA->PVG MU (2 candidates in base!) -> MUST NOT GUESS, emit alignment_warning!
                    {
                        "itinerary_id": "ambig-fra-mu", "purchase_structure": "SINGLE",
                        "dep_iata": "FRA", "arr_iata": "PVG", "dep_date": "2027-02-11", "airline": "MU",
                        "tickets": [{"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3999"}],
                    },
                    # Codeshare FM870 full quote (merges MU8640 and surfaces 同机代码共享: MU8640!)
                    {
                        "itinerary_id": "gf-bud-fm870", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00", "airline": "FM"}]}],
                        "tickets": [{"seller": "Google Flights (FM)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3089", "baggage_summary": "不含免费托运(含手提)"}],
                    },
                ],
                "coverage": [{"unit_key": "b1", "source": "Trip.com", "status": "PRICED"}],
            }
            base_p = root / "base.json"
            extra_p = root / "extra.json"
            merged_p = root / "merged.json"
            base_p.write_text(json.dumps(base_payload, ensure_ascii=False), encoding="utf-8")
            extra_p.write_text(json.dumps(extra_payload, ensure_ascii=False), encoding="utf-8")

            mq_res = json.loads(
                subprocess.check_output(
                    [
                        sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                        "--base", str(base_p), "--extra", str(extra_p),
                        "--align-schedule-from-base", "--output", str(merged_p),
                    ],
                    text=True, encoding="utf-8",
                )
            )
            self.assertEqual(mq_res["aligned_count"], 3, mq_res)
            self.assertGreaterEqual(mq_res["baggage_aliases_backfilled"], 2, mq_res)
            self.assertTrue(any("ambig-fra-mu" in w for w in (mq_res.get("alignment_warnings") or [])), mq_res)
            self.assertTrue(any("trip-vce-1stop-guard" in w for w in (mq_res.get("alignment_warnings") or [])), mq_res)
            self.assertTrue(any("ambig-fra-mu" in w for w in (mq_res.get("schema_warnings") or [])), mq_res)

            merged_obj = json.loads(merged_p.read_text(encoding="utf-8"))
            prg_m = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "gf-prg-min")
            self.assertEqual(prg_m["legs"][0]["segments"][0]["dep_local"], "2027-02-11T11:45:00")
            self.assertFalse(prg_m["legs"][0]["segments"][1].get("self_transfer"), "SINGLE aligned quote must clear base DIY self_transfer!")
            self.assertEqual(prg_m["tickets"][0]["baggage_summary"], "含免费托运行李+手提行李")
            vf_m = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "trip-bru-vf066")
            self.assertEqual(vf_m["legs"][0]["segments"][0]["dep_local"], "2027-02-11T13:50:00")
            self.assertTrue(vf_m["legs"][0]["segments"][1].get("self_transfer"), "DIY2 aligned quote must preserve self_transfer!")
            vce_m = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "trip-vce-min")
            self.assertEqual(vce_m["legs"][0]["segments"][0]["operating_flight_no"], "MU786")
            self.assertEqual(vce_m["legs"][0]["segments"][0]["arr_local"], "2027-02-12T05:00:00")
            # Ambiguous item must NOT have guessed MU220 or MU258!
            amb_m = next(x for x in merged_obj["itineraries"] if x["itinerary_id"] == "ambig-fra-mu")
            self.assertFalse(amb_m.get("legs") and (amb_m["legs"][0].get("segments") or [{}])[0].get("dep_local"))

            # Run ZH & EN query with Excel export -> check codeshare alias + nearby_gateway_summary + checked-bag TOP5!
            cfg_17 = {
                "task_key": "rev17-test",
                "route_label": "EU-SHA-Rev17",
                "mode": "QUERY",
                "trip_type": "ONE_WAY",
                "baggage": "NONE",
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passport": "CN", "held": ["SCHENGEN"], "unsupported": []},
                "currency": "CNY",
                "legs": [{
                    "origin": "EUROPE", "destination": "PVG,SHA",
                    "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                    "arrival_window": {"start": None, "end": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                }],
            }
            fx_17 = {
                "CNY": dataclasses.asdict(cny_identity_rate(now_u)),
                "USD": dataclasses.asdict(FxRate("USD", "7.0", "CFETS_CNY", "https://example.test", "1", "DIRECT", "2026-12-22", now_u, now_u, "7.0", "7.0")),
            }
            cfg_p = root / "cfg17.yaml"
            fx_p = root / "fx17.json"
            cfg_p.write_text(yaml.safe_dump(cfg_17, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps(fx_17, ensure_ascii=False), encoding="utf-8")
            ex_zh = root / "ex_zh"
            ex_en = root / "ex_en"

            q_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(merged_p), "--offline-fx", str(fx_p), "--allow-missing-evidence", "--export-excel-dir", str(ex_zh), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("同机代码共享: MU8640", q_zh)
            self.assertIn("周边门户参考", q_zh)
            self.assertIn("CAN", q_zh)
            self.assertIn("3476", q_zh)
            self.assertIn("含托运行李最优 TOP5", q_zh)
            self.assertIn("3676.00", q_zh)

            q_en = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(merged_p), "--offline-fx", str(fx_p), "--allow-missing-evidence", "--export-excel-dir", str(ex_en), "--lang", "en", "--display-currency", "USD"],
                text=True, encoding="utf-8",
            )
            self.assertIn("Codeshare same aircraft: MU8640", q_en)
            self.assertIn("Nearby Gateways Ref", q_en)
            self.assertIn("CAN", q_en)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", q_en)), f"CJK leaked into EN brief: {q_en}")

            wb_z = load_workbook(next(ex_zh.glob("*.xlsx")), read_only=True)
            try:
                ov_z = "\n".join(str(c) for r in wb_z["总览"].iter_rows(values_only=True) for c in r if c is not None)
                self.assertIn("CAN", ov_z)
                self.assertIn("3,476", ov_z)
                top_z = "\n".join(str(c) for r in wb_z["精选方案速览"].iter_rows(values_only=True) for c in r if c is not None)
                self.assertIn("同机代码共享: MU8640", top_z)
            finally:
                wb_z.close()

            wb_e = load_workbook(next(ex_en.glob("*.xlsx")), read_only=True)
            try:
                ov_e = "\n".join(str(c) for r in wb_e["Overview"].iter_rows(values_only=True) for c in r if c is not None)
                self.assertIn("CAN", ov_e)
                self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", ov_e)), f"CJK leaked in EN Overview: {ov_e}")
                top_e = "\n".join(str(c) for r in wb_e["Top Picks Overview"].iter_rows(values_only=True) for c in r if c is not None)
                self.assertIn("Codeshare same aircraft: MU8640", top_e)
                self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", top_e)), f"CJK leaked in EN Top Deals: {top_e}")
            finally:
                wb_e.close()

    def test_v1_rev18_merge_compat_layer_and_zero_omission_guards(self) -> None:
        """Verify Rev 18 zero-omission Trip.com View/pinned guard, staggered 30s browser guards, and merge-quotes safe compat layer."""
        import dataclasses
        import re
        import search_engine as se
        from fx_engine import FxRate, cny_identity_rate

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. Fix 1 & Fix 2: Hybrid browser_verification_plan & Rule A browser_only_plan guards
        plan_hyb = se.build_browser_verification_plan(
            origins=["BCN", "MXP", "BGY", "PRG", "BUD", "ARN", "IST", "AMS"],
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            gf_currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rules_h = plan_hyb.get("browser_execution_rules") or {}
        self.assertFalse(rules_h.get("stagger_dual_worker_domains"))
        self.assertTrue(rules_h.get("forbid_screenshot_on_busy_or_error_page"))
        self.assertEqual(rules_h.get("page_load_timeout_seconds"), 30)
        self.assertIn("30", str(rules_h.get("note") or ""))
        self.assertIn("busy", str(rules_h.get("note") or "").lower())

        mdb_h = plan_hyb.get("multi_day_fallback_rule") or {}
        self.assertTrue(mdb_h.get("trip_com_zero_omission_guard"))
        self.assertIn("View", str(mdb_h.get("procedure") or ""))
        self.assertIn("pinned", str(mdb_h.get("procedure") or "").lower())
        self.assertIn("View", str(plan_hyb.get("multi_day_strategy") or ""))

        # Verify independent airports are NEVER merged in Trip.com schedule (zero-omission principle)
        trip_hubs = [x["hub"] for x in (plan_hyb.get("trip_com_interleaved_schedule") or [])]
        self.assertIn("MXP", trip_hubs)
        self.assertIn("BGY", trip_hubs)

        plan_r_a = se.build_browser_only_plan(
            origins=["BCN", "MXP", "BGY", "PRG", "BUD", "ARN", "IST", "AMS"],
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            currency="CNY",
        )
        mdb_a = plan_r_a.get("multi_day_fallback_rule") or {}
        self.assertTrue(mdb_a.get("trip_com_zero_omission_guard"))
        self.assertIn("View", str(mdb_a.get("procedure") or ""))
        self.assertIn("pinned", str(mdb_a.get("procedure") or "").lower())
        s2_a = plan_r_a.get("stage2_deep_dive") or {}
        self.assertFalse(s2_a.get("stagger_dual_worker_domains"))
        self.assertTrue(s2_a.get("forbid_screenshot_on_busy_or_error_page"))
        self.assertEqual(s2_a.get("page_load_timeout_seconds"), 30)

        # 2. Fix 3: merge-quotes safe normalization & schema_warnings compatibility layer
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now_u = "2026-12-22T09:00:00+00:00"
            ev_dir = root / "ev"
            ev_dir.mkdir(parents=True, exist_ok=True)
            (ev_dir / "l3_bcn_alg.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPfake")

            base_payload = {
                "run_utc": now_u,
                "itineraries": [
                    {
                        "itinerary_id": "base-prg-258", "provider": "Kiwi", "purchase_structure": "DIY2",
                        "legs": [{"segments": [
                            {"operating_flight_no": "DE4483", "dep_iata": "PRG", "arr_iata": "FRA", "dep_local": "2027-02-11T11:45:00", "arr_local": "2027-02-11T12:55:00", "airline": "DE"},
                            {"operating_flight_no": "MU258", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T19:10:00", "arr_local": "2027-02-12T13:10:00", "airline": "MU", "self_transfer": True},
                        ]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3033"}],
                    },
                ],
                "coverage": [{"unit_key": "k-rev18", "source": "Kiwi", "status": "PRICED"}],
                "raw_search_records": [],
            }
            extra_payload = {
                "itineraries": [
                    # 3A-1 + 3B: Flat 2-segment legs with space-separated HH:MM + CHECKOUT_SCREENSHOT + .png->.webp evidence
                    {
                        "itinerary_id": "flat-bcn-l3",
                        "purchase_structure": "SINGLE",
                        "legs": [
                            {"flight": "AH2015", "origin": "BCN", "dest": "ALG", "dep": "2027-02-12 19:05", "arr": "2027-02-12 20:25"},
                            {"flight": "AH3082", "origin": "ALG", "dest": "PVG", "dep": "2027-02-13 00:05", "arr": "2027-02-13 19:45"},
                        ],
                        "tickets": [{
                            "seller": "Kiwi.com (AH)", "seller_type": "OTA",
                            "verification_tier": "CHECKOUT_SCREENSHOT",
                            "currency": "CNY", "price_orig": "2782.02",
                            "baggage_note": "不含免费托运(含手提)",
                            "evidence_path": "l3_bcn_alg.png",
                            "booking_url": "https://kiwi.com/u/bcn-alg",
                        }],
                    },
                    # 3A-2: Flat 1-segment leg with from/to + T-separated HH:MM (no :00) + legacy FRU alias + lowercase checkout_screenshot with missing evidence
                    {
                        "itinerary_id": "flat-fru-alias",
                        "purchase_structure": "SINGLE",
                        "legs": [
                            {"flight_no": "PC702", "from": "SAW", "to": "FRU", "dep_local": "2027-02-11T22:10", "arr_local": "2027-02-12T06:20"},
                        ],
                        "tickets": [{
                            "seller": "Trip.com (PC)", "seller_type": "OTA",
                            "verification_tier": "checkout_screenshot",
                            "currency": "CNY", "price_orig": "1999",
                            "evidence_path": "missing_file.png",
                        }],
                    },
                    # 3A-3: Flat legs WITHOUT timestamps -> normalized first, then aligned from base!
                    {
                        "itinerary_id": "flat-prg-align",
                        "purchase_structure": "SINGLE",
                        "dep_date": "2027-02-11",
                        "legs": [
                            {"flight": "DE4483", "origin": "PRG", "dest": "FRA"},
                            {"flight": "MU258", "origin": "FRA", "dest": "PVG"},
                        ],
                        "tickets": [{"seller": "Google Flights (DE+MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "2902"}],
                    },
                    # 3A-4: Flat round-trip legs with explicit direction markers + dep_airport/arr_airport + 1-digit hour + full airline name -> preserves 2 legs!
                    {
                        "itinerary_id": "flat-rt-explicit",
                        "purchase_structure": "SINGLE",
                        "legs": [
                            {"direction": "outbound", "flight": "MU709", "dep_airport": "PVG", "arr_airport": "MAD", "dep": "2027-02-05 9:30", "arr": "2027-02-05 19:15", "airline": "China Eastern"},
                            {"direction": "return", "flight": "MU710", "dep_airport": "MAD", "arr_airport": "PVG", "dep": "2027-02-12 12:00", "arr": "2027-02-13 7:00", "airline": "China Eastern"},
                        ],
                        "tickets": [{"seller": "China Eastern", "seller_type": "DIRECT_AIRLINE", "verification_tier": "CHECKOUT_SCREENSHOT", "currency": "CNY", "price_orig": "4999"}],
                    },
                    # 3C-1: purchase_structure == "SINGLE" with 2 competing tickets -> MUST emit schema_warning WITHOUT deleting tickets!
                    {
                        "itinerary_id": "bad-single-2tks",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU786", "dep_iata": "VCE", "arr_iata": "PVG", "dep_local": "2027-02-11T10:30:00", "arr_local": "2027-02-12T05:00:00"}]}],
                        "tickets": [
                            {"seller": "Google Flights (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3640"},
                            {"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3838"},
                        ],
                    },
                    # 3C-2: purchase_structure == "DIY2" with 2 tickets -> MUST NOT emit SINGLE_STRUCTURE_MULTIPLE_TICKETS!
                    {
                        "itinerary_id": "ok-diy2-2tks",
                        "purchase_structure": "DIY2",
                        "legs": [{"segments": [
                            {"operating_flight_no": "VF66", "dep_iata": "BRU", "arr_iata": "SAW", "dep_local": "2027-02-11T13:50:00", "arr_local": "2027-02-11T19:20:00"},
                            {"operating_flight_no": "CZ6997", "dep_iata": "SAW", "arr_iata": "SHA", "dep_local": "2027-02-11T21:50:00", "arr_local": "2027-02-12T20:15:00", "self_transfer": True},
                        ]}],
                        "tickets": [
                            {"seller": "AJet", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "800", "segment_indices": [0]},
                            {"seller": "China Southern", "seller_type": "DIRECT_AIRLINE", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "2200", "segment_indices": [1]},
                        ],
                    },
                ],
                "coverage": [{"unit_key": "b-rev18", "source": "Trip.com", "status": "PRICED"}],
            }
            base_p = root / "base18.json"
            extra_p = root / "extra18.json"
            merged_p = root / "merged18.json"
            base_p.write_text(json.dumps(base_payload, ensure_ascii=False), encoding="utf-8")
            extra_p.write_text(json.dumps(extra_payload, ensure_ascii=False), encoding="utf-8")

            mq_res = json.loads(
                subprocess.check_output(
                    [
                        sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                        "--base", str(base_p), "--extra", str(extra_p),
                        "--evidence-dir", str(ev_dir), "--align-schedule-from-base",
                        "--output", str(merged_p),
                    ],
                    text=True, encoding="utf-8",
                )
            )
            self.assertEqual(mq_res["flat_legs_normalized"], 4, mq_res)
            self.assertEqual(mq_res["tier_aliases_normalized"], 3, mq_res)
            self.assertEqual(mq_res["aligned_count"], 1, mq_res)
            self.assertEqual(mq_res["aliases_normalized"], 1, mq_res)
            self.assertEqual(mq_res["missing_evidence_count"], 1, mq_res)
            self.assertTrue(any("flat-fru-alias" in m for m in mq_res["missing_evidence"]), mq_res)
            # Schema warning MUST fire for bad-single-2tks (auto-split) and missing evidence_path on BOOKING_CHECKED, and MUST NOT fire for ok-diy2-2tks or flat-bcn-l3
            sw = mq_res.get("schema_warnings") or []
            self.assertIn("bad-single-2tks:SINGLE_MULTI_SELLER_AUTO_SPLIT(2)", sw, sw)
            self.assertIn("flat-rt-explicit:BOOKING_CHECKED_MISSING_EVIDENCE_PATH", sw, sw)
            self.assertFalse(any("ok-diy2-2tks" in w for w in sw), sw)
            self.assertFalse(any("flat-bcn-l3" in w for w in sw), sw)
            self.assertFalse(any("flat-prg-align" in w for w in sw), sw)

            m_obj = json.loads(merged_p.read_text(encoding="utf-8"))
            by_id = {x["itinerary_id"]: x for x in m_obj["itineraries"]}

            # Verify flat-bcn-l3 converted cleanly to standard legs[].segments[] + BOOKING_CHECKED + resolved .webp
            bcn_it = by_id["flat-bcn-l3"]
            self.assertEqual(len(bcn_it["legs"]), 1)
            self.assertEqual(len(bcn_it["legs"][0]["segments"]), 2)
            s0, s1 = bcn_it["legs"][0]["segments"]
            self.assertEqual(s0["operating_flight_no"], "AH2015")
            self.assertEqual(s0["dep_iata"], "BCN")
            self.assertEqual(s0["arr_iata"], "ALG")
            self.assertEqual(s0["dep_local"], "2027-02-12T19:05:00")
            self.assertEqual(s0["arr_local"], "2027-02-12T20:25:00")
            self.assertEqual(s1["operating_flight_no"], "AH3082")
            self.assertEqual(s1["arr_local"], "2027-02-13T19:45:00")
            self.assertEqual(bcn_it["tickets"][0]["verification_tier"], "BOOKING_CHECKED")
            self.assertTrue(bcn_it["tickets"][0]["evidence_path"].endswith("l3_bcn_alg.webp"))
            # Raw search record type also upgraded to MERGED_BOOKING_CHECKED!
            self.assertTrue(any(r.get("record_type") == "MERGED_BOOKING_CHECKED" and r.get("verification_tier") == "BOOKING_CHECKED" and "BCN" in str(r.get("route_overview") or "") for r in m_obj["raw_search_records"]))

            # Verify FRU -> BSZ + HH:MM -> HH:MM:00 + lowercase checkout_screenshot -> BOOKING_CHECKED
            fru_it = by_id["flat-fru-alias"]
            self.assertEqual(fru_it["legs"][0]["segments"][0]["arr_iata"], "BSZ")
            self.assertEqual(fru_it["legs"][0]["segments"][0]["dep_local"], "2027-02-11T22:10:00")
            self.assertEqual(fru_it["tickets"][0]["verification_tier"], "BOOKING_CHECKED")

            # Verify flat-prg-align normalized + aligned from base + cleared base DIY self_transfer for SINGLE!
            prg_it = by_id["flat-prg-align"]
            self.assertEqual(prg_it["legs"][0]["segments"][0]["dep_local"], "2027-02-11T11:45:00")
            self.assertFalse(prg_it["legs"][0]["segments"][1].get("self_transfer"))

            # Verify explicit flat round-trip preserved 2 legs, 1-digit hour padding & full airline name!
            rt_it = by_id["flat-rt-explicit"]
            self.assertEqual(len(rt_it["legs"]), 2)
            self.assertEqual(rt_it["legs"][0]["segments"][0]["operating_flight_no"], "MU709")
            self.assertEqual(rt_it["legs"][0]["segments"][0]["dep_local"], "2027-02-05T09:30:00")
            self.assertEqual(rt_it["legs"][0]["segments"][0]["airline"], "China Eastern")
            self.assertEqual(rt_it["legs"][1]["segments"][0]["operating_flight_no"], "MU710")
            self.assertEqual(rt_it["legs"][1]["segments"][0]["arr_local"], "2027-02-13T07:00:00")

            # Verify bad-single-2tks auto-split into separate SINGLE seller candidates without dropping either ticket!
            self.assertIn("bad-single-2tks-seller1", by_id)
            self.assertIn("bad-single-2tks-seller2", by_id)
            self.assertEqual(by_id["bad-single-2tks-seller1"]["tickets"][0]["price_orig"], "3640")
            self.assertEqual(by_id["bad-single-2tks-seller2"]["tickets"][0]["price_orig"], "3838")

            # End-to-end query verification: flat-bcn-l3 & flat-prg-align rank cleanly as BOOKING_CHECKED / REFRESHED!
            cfg_18 = {
                "task_key": "rev18-test", "route_label": "EU-SHA-Rev18", "mode": "QUERY", "trip_type": "ONE_WAY",
                "baggage": "NONE", "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passport": "CN", "held": ["SCHENGEN"], "unsupported": []},
                "currency": "CNY",
                "legs": [{
                    "origin": "EUROPE", "destination": "PVG,SHA",
                    "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                    "arrival_window": {"start": None, "end": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                }],
            }
            fx_18 = {"CNY": dataclasses.asdict(cny_identity_rate(now_u))}
            cfg_p = root / "cfg18.yaml"
            fx_p = root / "fx18.json"
            cfg_p.write_text(yaml.safe_dump(cfg_18, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps(fx_18, ensure_ascii=False), encoding="utf-8")
            q_out = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(merged_p), "--offline-fx", str(fx_p), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("2782.02", q_out)
            self.assertIn("BOOKING_CHECKED", q_out)
            self.assertIn("2902.00", q_out)

    def test_v1_rev19_cert_str_bug_direct_tfs_l3_recheck_and_polish(self) -> None:
        """Verify Rev 19: P0 _is_cert_verify_error URLError(str) fix, P1 direct tfs= batch URLs, P1 L3 non-visa baggage recheck propagation, and P2 tie-breaker/raw-alias/carrier-code indexing."""
        import re
        import ssl
        import urllib.error
        from unittest import mock

        import search_engine as se
        from fx_engine import cny_identity_rate
        from ranking_engine import evaluate_itinerary, localize_structure_text, rank_itineraries

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. P0: _is_cert_verify_error MUST NOT crash on URLError(str) and MUST detect real/chained SSL cert errors
        self.assertFalse(se._is_cert_verify_error(urllib.error.URLError("timed out")))
        self.assertFalse(se._is_cert_verify_error(urllib.error.URLError("EOF occurred in violation of protocol")))
        self.assertTrue(se._is_cert_verify_error(urllib.error.URLError("CERTIFICATE_VERIFY_FAILED: self-signed")))
        ssl_err = ssl.SSLCertVerificationError(1, "cert verify failed")
        self.assertTrue(se._is_cert_verify_error(urllib.error.URLError(ssl_err)))
        chained = urllib.error.URLError("wrapper text")
        chained.__cause__ = ssl_err
        self.assertTrue(se._is_cert_verify_error(chained))
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
            with self.assertRaises(urllib.error.URLError):
                se._http_request("https://example.invalid/test", timeout=1.0)

        # 2. P1: google_flights_batches pre-encoded direct tfs= URLs (reverse-region OW & forward-region RT)
        plan_rev = se.build_browser_verification_plan(
            origins=["BCN", "MXP", "BGY", "PRG", "BUD", "ARN", "IST", "AMS"],
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            gf_currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        self.assertTrue((plan_rev.get("browser_execution_rules") or {}).get("prefer_direct_tfs_entry_url"))
        for b in plan_rev.get("google_flights_batches") or []:
            u = str(b.get("google_flights_url") or "")
            self.assertTrue(u.startswith("https://www.google.com/travel/flights/search?tfs="), f"Missing direct tfs URL in rev batch: {b}")
            self.assertIn("curr=CNY", u)

        plan_fwd = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=["MAD", "BCN", "FCO", "MXP", "PRG", "BUD"],
            departure_date="2027-02-05",
            return_date="2027-02-12",
            cabin="ECONOMY",
            adults=1,
            currency="USD",
            gf_currency="USD",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        for b in plan_fwd.get("google_flights_batches") or []:
            u = str(b.get("google_flights_url") or "")
            self.assertTrue(u.startswith("https://www.google.com/travel/flights/search?tfs="), f"Missing direct tfs URL in fwd batch: {b}")
            self.assertIn("curr=USD", u)

        # 3. P1 (L3 non-visa transit baggage_recheck_required propagation) & P2 #4a (same-price tier tie-breaker)
        now_u = "2026-12-22T11:00:00+00:00"
        cfg_19 = {
            "task_key": "rev19-test", "route_label": "EU-SHA-Rev19", "mode": "QUERY", "trip_type": "ONE_WAY",
            "baggage": "NONE", "visa_policy": "ANNOTATE_ONLY",
            "user_visas": {"passport": "CN", "held": ["SCHENGEN"], "unsupported": []},
            "currency": "CNY",
            "legs": [{
                "origin": "EUROPE", "destination": "PVG,SHA",
                "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                "arrival_window": {"start": None, "end": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
            }],
        }
        fx_19 = {"CNY": cny_identity_rate(now_u)}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_img = root / "l3_ok.webp"
            ev_img.write_bytes(b"RIFF\x00\x00\x00\x00WEBPfake")

            # IST -> CIT -> PVG (KZ is 30d visa-free for CN): GF wins at 2860, Trip.com L3 at 3068 has baggage_recheck_required=True!
            it_cit_gf = {
                "itinerary_id": "gf-ist-cit", "purchase_structure": "SINGLE",
                "legs": [{"segments": [
                    {"operating_flight_no": "DV486", "dep_iata": "IST", "arr_iata": "CIT", "dep_local": "2027-02-11T11:00:00", "arr_local": "2027-02-11T17:35:00"},
                    {"operating_flight_no": "DV807", "dep_iata": "CIT", "arr_iata": "PVG", "dep_local": "2027-02-11T19:30:00", "arr_local": "2027-02-12T05:00:00"},
                ]}],
                "tickets": [{"seller": "Google Flights (DV)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "2860"}],
            }
            it_cit_l3 = {
                "itinerary_id": "l3-ist-cit", "purchase_structure": "SINGLE",
                "legs": [{"segments": [
                    {"operating_flight_no": "DV486", "dep_iata": "IST", "arr_iata": "CIT", "dep_local": "2027-02-11T11:00:00", "arr_local": "2027-02-11T17:35:00"},
                    {"operating_flight_no": "DV807", "dep_iata": "CIT", "arr_iata": "PVG", "dep_local": "2027-02-11T19:30:00", "arr_local": "2027-02-12T05:00:00"},
                ]}],
                "tickets": [{
                    "seller": "Trip.com (DV L3)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED",
                    "currency": "CNY", "price_orig": "3068", "baggage_recheck_required": True, "evidence_path": str(ev_img),
                }],
            }
            # Same-price tie: BUD -> PVG MU8640 3016 DISCOVERED vs 3016 BOOKING_CHECKED -> BOOKING_CHECKED must win!
            it_tie_disc = {
                "itinerary_id": "tie-disc", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU8640", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12T11:30:00", "arr_local": "2027-02-13T05:25:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3016"}],
            }
            it_tie_l3 = {
                "itinerary_id": "tie-l3", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU8640", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-12T11:30:00", "arr_local": "2027-02-13T05:25:00"}]}],
                "tickets": [{"seller": "Kiwi.com (L3)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "3016", "evidence_path": str(ev_img)}],
            }
            # ARN -> SAW -> BSZ -> URC -> SHA: ONLY BSZ is self_transfer=True (already warned in visa_note) -> must NOT falsely claim SAW/URC need recheck!
            it_bsz_l3 = {
                "itinerary_id": "l3-arn-bsz", "purchase_structure": "DIY2",
                "legs": [{"segments": [
                    {"operating_flight_no": "VF266", "dep_iata": "ARN", "arr_iata": "SAW", "dep_local": "2027-02-11T13:45:00", "arr_local": "2027-02-11T19:35:00"},
                    {"operating_flight_no": "VF279", "dep_iata": "SAW", "arr_iata": "BSZ", "dep_local": "2027-02-11T20:50:00", "arr_local": "2027-02-12T05:05:00"},
                    {"operating_flight_no": "CZ6006", "dep_iata": "BSZ", "arr_iata": "URC", "dep_local": "2027-02-12T09:50:00", "arr_local": "2027-02-12T14:00:00", "self_transfer": True},
                    {"operating_flight_no": "CZ6997", "dep_iata": "URC", "arr_iata": "SHA", "dep_local": "2027-02-12T15:30:00", "arr_local": "2027-02-12T20:15:00"},
                ]}],
                "tickets": [{
                    "seller": "Kiwi.com (L3)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED",
                    "currency": "CNY", "price_orig": "2986", "baggage_recheck_required": True, "evidence_path": str(ev_img),
                }],
            }

            ev_list = [evaluate_itinerary(x, cfg_19, fx_19, require_booking_evidence=True) for x in (it_cit_gf, it_cit_l3, it_tie_disc, it_tie_l3, it_bsz_l3)]
            ranked_board, _ = rank_itineraries(ev_list, cfg_19)
            by_f = {r["first_dep_iata"]: r for r in ranked_board}

            cit_win = by_f["IST"]
            self.assertEqual(cit_win["visa_note"], "")
            self.assertEqual(cit_win.get("l3_baggage_recheck_airports"), ["CIT"])
            self.assertIn("⚠L3实核中转需重托/二次值机(CIT)", cit_win["direct_airline_note"])
            en_note = localize_structure_text(cit_win["direct_airline_note"], "en")
            self.assertIn("CIT", en_note)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", en_note)), f"CJK leaked in EN L3 recheck note: {en_note}")

            # Also verify when L3 itself wins directly on visa-free CIT!
            ev_solo_l3 = [evaluate_itinerary(it_cit_l3, cfg_19, fx_19, require_booking_evidence=True)]
            r_solo = rank_itineraries(ev_solo_l3, cfg_19)[0][0]
            self.assertIn("⚠L3实核中转需重托/二次值机(CIT)", r_solo["direct_airline_note"])

            # Verify 3-segment leg (ATH->IST->CIT->PVG) with segment-level baggage_recheck_required ONLY on IST->CIT flags ONLY CIT (not IST!)
            it_3seg_l3 = {
                "itinerary_id": "l3-3seg-cit-only", "purchase_structure": "SINGLE",
                "legs": [{"segments": [
                    {"operating_flight_no": "TK1846", "dep_iata": "ATH", "arr_iata": "IST", "dep_local": "2027-02-11T07:00:00", "arr_local": "2027-02-11T09:30:00"},
                    {"operating_flight_no": "DV486", "dep_iata": "IST", "arr_iata": "CIT", "dep_local": "2027-02-11T11:00:00", "arr_local": "2027-02-11T17:35:00", "baggage_recheck_required": True},
                    {"operating_flight_no": "DV807", "dep_iata": "CIT", "arr_iata": "PVG", "dep_local": "2027-02-11T19:30:00", "arr_local": "2027-02-12T05:00:00"},
                ]}],
                "tickets": [{"seller": "Trip.com (L3)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "3200", "evidence_path": str(ev_img)}],
            }
            r_3seg = rank_itineraries([evaluate_itinerary(it_3seg_l3, cfg_19, fx_19, require_booking_evidence=True)], cfg_19)[0][0]
            self.assertEqual(r_3seg.get("l3_baggage_recheck_airports"), ["CIT"])
            self.assertIn("⚠L3实核中转需重托/二次值机(CIT)", r_3seg["direct_airline_note"])
            self.assertNotIn("IST", r_3seg["direct_airline_note"])

            # Verify ARN->SAW->BSZ->URC->SHA does NOT falsely flag SAW or URC!
            arn_win = by_f["ARN"]
            self.assertNotIn("SAW", arn_win.get("direct_airline_note") or "")
            self.assertNotIn("URC", arn_win.get("direct_airline_note") or "")

            # Verify same-price tie-breaker picked BOOKING_CHECKED over DISCOVERED!
            bud_win = by_f["BUD"]
            self.assertEqual(bud_win["itinerary_id"], "tie-l3")
            self.assertEqual(bud_win["effective_tier"], "BOOKING_CHECKED")

            # 4. P2 #4b (raw_search_records origin_iata/dest_iata/route_overview/schedule_detail FRU->BSZ)
            #    & P2 #4c (_index_base_item carrier-code lookup when base airline is full name like "China Eastern Airlines")
            base_p = root / "base19.json"
            extra_p = root / "extra19.json"
            merged_p = root / "merged19.json"
            base_p.write_text(json.dumps({
                "run_utc": now_u,
                "itineraries": [
                    {
                        "itinerary_id": "kiwi-vce-fullname", "provider": "Kiwi", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "MU786", "dep_iata": "VCE", "arr_iata": "PVG", "dep_local": "2027-02-11T10:30:00", "arr_local": "2027-02-12T05:00:00", "airline": "China Eastern Airlines"},
                        ]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3990"}],
                    },
                    {
                        "itinerary_id": "kiwi-fra-220-full", "provider": "Kiwi", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "MU220", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T13:35:00", "arr_local": "2027-02-12T07:25:00", "airline": "China Eastern Airlines"},
                        ]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "5021"}],
                    },
                    {
                        "itinerary_id": "kiwi-fra-258-full", "provider": "Kiwi", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "MU258", "dep_iata": "FRA", "arr_iata": "PVG", "dep_local": "2027-02-11T19:10:00", "arr_local": "2027-02-12T13:10:00", "airline": "China Eastern Airlines"},
                        ]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "4024"}],
                    },
                ],
                "coverage": [{"unit_key": "k19", "source": "Kiwi", "status": "PRICED"}],
                "raw_search_records": [
                    {
                        "record_key": "raw-se-fru-1",
                        "origin_iata": "FRU",
                        "dest_iata": "TSE",
                        "route_overview": "SAW->FRU->TSE->PVG",
                        "schedule_detail": "VF279 SAW 02-11 20:50 -> FRU 02-12 05:05 | KC101 FRU -> TSE",
                    }
                ],
            }, ensure_ascii=False), encoding="utf-8")
            extra_p.write_text(json.dumps({
                "itineraries": [
                    # Matches unique VCE->PVG MU786 by 2-letter code "MU" even though base has "China Eastern Airlines"!
                    {
                        "itinerary_id": "trip-vce-mu-short", "purchase_structure": "SINGLE",
                        "dep_iata": "VCE", "arr_iata": "PVG", "dep_date": "2027-02-11", "airline": "MU",
                        "tickets": [{"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3838"}],
                    },
                    # Ambiguous FRA->PVG MU (2 China Eastern Airlines flights in base) -> MUST still refuse to guess!
                    {
                        "itinerary_id": "trip-fra-mu-ambig", "purchase_structure": "SINGLE",
                        "dep_iata": "FRA", "arr_iata": "PVG", "dep_date": "2027-02-11", "airline": "MU",
                        "tickets": [{"seller": "Trip.com (MU)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "4892"}],
                    },
                ],
                "coverage": [{"unit_key": "t19", "source": "Trip.com", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")

            mq = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(extra_p), "--align-schedule-from-base", "--output", str(merged_p)],
                text=True, encoding="utf-8",
            ))
            self.assertEqual(mq["aligned_count"], 1, mq)
            self.assertTrue(any("trip-fra-mu-ambig:AMBIGUOUS_BASE_CANDIDATES(2)" in w for w in mq["alignment_warnings"]), mq)
            m_obj = json.loads(merged_p.read_text(encoding="utf-8"))
            vce_aligned = next(x for x in m_obj["itineraries"] if x["itinerary_id"] == "trip-vce-mu-short")
            self.assertEqual(vce_aligned["legs"][0]["segments"][0]["operating_flight_no"], "MU786")
            raw_r = next(r for r in m_obj["raw_search_records"] if r.get("record_key") == "raw-se-fru-1")
            self.assertEqual(raw_r["origin_iata"], "BSZ")
            self.assertEqual(raw_r["dest_iata"], "NQZ")
            self.assertEqual(raw_r["route_overview"], "SAW->BSZ->NQZ->PVG")
            self.assertIn("BSZ", raw_r["schedule_detail"])
            self.assertIn("NQZ", raw_r["schedule_detail"])
            self.assertNotIn("FRU", raw_r["schedule_detail"])
            self.assertNotIn("TSE", raw_r["schedule_detail"])

    def test_v1_rev20_forward_reverse_gateway_symmetry_city_best_and_merge_diag(self) -> None:
        """Verify Rev 20: forward regional --expand-gateways symmetry (no 705-call blowup) & bidirectional rendering,
        zero-omission CITY_BEST_TOP10 (forward/reverse/single-pair), and merge-quotes readable labels + evidence alias backfill."""
        import dataclasses
        import re
        import search_engine as se
        from ranking_engine import rank_specialty_lists
        from unittest import mock
        from openpyxl import load_workbook

        now_u = "2026-12-22T12:30:00+00:00"
        cli_path = SCRIPTS_DIR / "flight_cli.py"

        def _mk_ow(fno: str, o: str, d: str, dep: str, arr: str, price: str) -> dict[str, Any]:
            return {
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [
                    {"operating_flight_no": fno, "dep_iata": o, "arr_iata": d, "dep_local": dep, "arr_local": arr, "airline": fno[:2]},
                ]}],
                "tickets": [{"seller": f"Kiwi.com ({fno[:2]})", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price, "booking_url": "https://kiwi.com/u/test"}],
            }

        # 1. P0: Forward regional one-way PVG,SHA -> EUROPE --expand-origin-gateways MUST NOT explode to 705 calls!
        fwd_calls: list[tuple[str, str, str]] = []

        def _fake_kiwi_fwd(origin: str, destination: str, departure_date: str, **kwargs: Any) -> dict[str, Any]:
            fwd_calls.append((origin, destination, departure_date))
            its: list[dict[str, Any]] = []
            if origin == "Shanghai" and destination == "Europe":
                its = [_mk_ow("CX297", "SHA", "MAD", f"{departure_date}T22:30:00", "2027-02-08T20:30:00", "2460")]
            elif origin in ("HKG", "ICN", "XMN", "CAN") and destination == "Europe":
                prices = {"HKG": "2570", "ICN": "2284", "XMN": "2711", "CAN": "2423"}
                dest_m = {"HKG": "FRA", "ICN": "FRA", "XMN": "FRA", "CAN": "ATH"}
                its = [_mk_ow(f"LH{origin[:2]}", origin, dest_m[origin], f"{departure_date}T14:00:00", f"{departure_date}T23:00:00", prices[origin])]
            elif origin == "Shanghai" and destination in ("HKG", "ICN", "XMN", "CAN"):
                prices_f = {"HKG": "860", "ICN": "973", "XMN": "659", "CAN": "848"}
                o_ap = "PVG" if destination == "HKG" else "SHA"
                its = [
                    # Valid feeder 1 day BEFORE dep_win start (2027-02-04) MUST be accepted!
                    _mk_ow(f"FD{destination[:2]}", o_ap, destination, "2027-02-04T21:00:00", "2027-02-04T23:30:00", prices_f[destination]),
                    # Too-late feeder AFTER dep_win end (2027-02-08) MUST be pruned!
                    _mk_ow(f"LATE{destination[:2]}", o_ap, destination, "2027-02-08T21:00:00", "2027-02-08T23:30:00", "199"),
                ]
            elif origin in ("PVG", "SHA") and destination in ("MAD", "AMS", "FRA", "LHR"):
                its = [_mk_ow(f"MU{origin[0]}", origin, destination, f"{departure_date}T10:00:00", f"{departure_date}T19:00:00", "3200")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://www.kiwi.com/test"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rev20")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_fwd):
            res_fwd = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05",
                departure_date_end="2027-02-07",
                expand_origin_gateways_opt=True,
                providers="kiwi", max_concurrency=4,
            )

        # 2 origins x 39 EU hubs x 3 days = 234 + 3 radar + 8x3 gateway origin + 6x4 per-day air feeders (HGH/NKG skip air feeders via HSR) = 285 calls (NOT 705+!)
        self.assertEqual(len(fwd_calls), 285, f"Expected 285 calls (with per-day feeders & HSR-only skip, no 705 Cartesian blowup), got {len(fwd_calls)}")
        self.assertEqual(res_fwd["query"]["origins"], ["PVG", "SHA"])
        self.assertTrue(res_fwd["query"]["origin_gateways_expanded"])
        self.assertEqual(res_fwd["query"]["origin_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        # Verify BOTH PVG and SHA independently covered all 39 Europe hubs (zero omission!)
        pvg_dests = {c[1] for c in fwd_calls if c[0] == "PVG" and c[1] in se.REGION_PRESETS["EUROPE"]}
        sha_dests = {c[1] for c in fwd_calls if c[0] == "SHA" and c[1] in se.REGION_PRESETS["EUROPE"]}
        self.assertEqual(len(pvg_dests), len(se.REGION_PRESETS["EUROPE"]))
        self.assertEqual(len(sha_dests), len(se.REGION_PRESETS["EUROPE"]))
        # Verify nearby_gateway_summary populated with direction="ORIGIN", exact origin/dest, and late 02-08 ¥199 feeder pruned!
        gw_s = {g["gateway"]: g for g in res_fwd["nearby_gateway_summary"]}
        self.assertEqual(set(gw_s.keys()), {"HKG", "ICN", "XMN", "CAN"})
        self.assertEqual(gw_s["ICN"]["direction"], "ORIGIN")
        self.assertEqual(gw_s["ICN"]["long_haul_best"]["origin"], "ICN")
        self.assertEqual(gw_s["ICN"]["long_haul_best"]["dest"], "FRA")
        self.assertEqual(gw_s["ICN"]["feeder_best"]["origin"], "SHA")
        self.assertEqual(gw_s["ICN"]["feeder_best"]["dest"], "ICN")
        self.assertEqual(gw_s["ICN"]["combined_flight_est_cny"], 3257.0)
        self.assertEqual(gw_s["HKG"]["combined_flight_est_cny"], 3430.0)

        # 2. P1 Option A: CITY_BEST_TOP10 auto-symmetric (forward dest diversity, reverse origin diversity, single-pair omitted)
        fx_20 = {
            "CNY": cny_identity_rate(now_u),
            "USD": FxRate("USD", "7.0", "CFETS_CNY", "https://example.test", "1", "DIRECT", "2026-12-22", now_u, now_u, "7.0", "7.0"),
        }
        cfg_fwd = {
            "task_key": "rev20-fwd", "route_label": "Shanghai-Europe-Rev20", "mode": "QUERY",
            "trip_type": "ONE_WAY", "rank_mode": "ITINERARY_TOP5", "baggage": "NONE",
            "visa_policy": "ANNOTATE_ONLY", "user_visas": {"passport": "CN", "held": ["SCHENGEN"], "unsupported": []},
            "currency": "CNY",
            "legs": [{"origin": "PVG,SHA", "destination": "EUROPE",
                      "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False}],
                      "arrival_window": None}],
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_ok = root / "l3_ok.webp"
            ev_ok.write_bytes(b"RIFF\x10\x00\x00\x00WEBPVP8 ")
            # 5 MAD variants (same CX297 long-haul, different Shanghai feeders!) + LHR + AMS + FRA
            fwd_its = [
                {"itinerary_id": "f-lhr", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "PN6438", "dep_iata": "PVG", "arr_iata": "CKG", "dep_local": "2027-02-05T22:30:00", "arr_local": "2027-02-06T01:25:00"},
                                        {"operating_flight_no": "GS7965", "dep_iata": "CKG", "arr_iata": "LHR", "dep_local": "2027-02-06T15:00:00", "arr_local": "2027-02-06T19:00:00"}]}],
                 "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2171", "baggage_included": True, "baggage_summary": "含23kg托运", "evidence_path": str(ev_ok)}]},
            ]
            for idx_m, (fn1, o_a, dep_h, pr_m) in enumerate([
                ("CX327", "SHA", "22:30", "2254"),
                ("CX369", "PVG", "17:30", "2254"),
                ("CX377", "PVG", "14:45", "2460"),
                ("CX367", "PVG", "13:45", "2460"),
                ("CX349", "SHA", "13:35", "2460"),
            ]):
                fwd_its.append({
                    "itinerary_id": f"f-mad-{idx_m}", "purchase_structure": "SINGLE",
                    "legs": [{"segments": [{"operating_flight_no": fn1, "dep_iata": o_a, "arr_iata": "HKG", "dep_local": f"2027-02-07T{dep_h}:00", "arr_local": "2027-02-08T01:10:00"},
                                           {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00"}]}],
                    "tickets": [{"seller": "Google Flights (CX)", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": pr_m, "baggage_included": True, "baggage_summary": "含23kg托运"}],
                })
            fwd_its.extend([
                {"itinerary_id": "f-ams", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "MF8518", "dep_iata": "SHA", "arr_iata": "XMN", "dep_local": "2027-02-07T07:10:00", "arr_local": "2027-02-07T09:15:00"},
                                        {"operating_flight_no": "MF811", "dep_iata": "XMN", "arr_iata": "AMS", "dep_local": "2027-02-07T12:10:00", "arr_local": "2027-02-07T17:30:00"}]}],
                 "tickets": [{"seller": "Trip.com (MF)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2643", "baggage_included": True, "baggage_summary": "含23kg托运", "evidence_path": str(ev_ok)}]},
                {"itinerary_id": "f-fra", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "CZ6998", "dep_iata": "SHA", "arr_iata": "URC", "dep_local": "2027-02-05T08:40:00", "arr_local": "2027-02-05T14:20:00"},
                                        {"operating_flight_no": "CZ6041", "dep_iata": "URC", "arr_iata": "FRA", "dep_local": "2027-02-05T16:30:00", "arr_local": "2027-02-05T17:40:00"}]}],
                 "tickets": [{"seller": "Trip.com (CZ)", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2717", "baggage_included": True, "baggage_summary": "含23kg托运", "evidence_path": str(ev_ok)}]},
            ])
            evs_fwd = [evaluate_itinerary(x, cfg_fwd, fx_20, require_booking_evidence=True) for x in fwd_its]
            specs_fwd = rank_specialty_lists(evs_fwd, cfg_fwd, top_n=5)
            # Zero-omission: ZERO_TRANSIT_TOP5 still keeps all 5 MAD feeder times; CITY_BEST_TOP10 surfaces LHR/MAD/AMS/FRA!
            self.assertEqual(len(specs_fwd["ZERO_TRANSIT_TOP5"]), 5)
            self.assertEqual([x["legs"][0]["segments"][-1]["arr_iata"] for x in specs_fwd["CITY_BEST_TOP10"]], ["LHR", "MAD", "AMS", "FRA"])

            # Single-pair route (only PVG->MAD) must omit CITY_BEST_TOP10 (no noisy 1-row duplicate)
            evs_single = [evaluate_itinerary(fwd_its[2], cfg_fwd, fx_20, require_booking_evidence=True)]
            specs_single = rank_specialty_lists(evs_single, cfg_fwd, top_n=5)
            self.assertNotIn("CITY_BEST_TOP10", specs_single)

            # Reverse regional route (BUD/ATH/IST -> PVG,SHA) must diversify by ORIGIN airport!
            cfg_rev = dict(cfg_fwd)
            cfg_rev["legs"] = [{"origin": "EUROPE", "destination": "PVG,SHA",
                                "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                                "arrival_window": None}]
            rev_its = [
                {"itinerary_id": "r-bud-1", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00"}]}],
                 "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3089"}]},
                {"itinerary_id": "r-bud-2", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "CA720", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T15:30:00", "arr_local": "2027-02-12T09:25:00"}]}],
                 "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3190"}]},
                {"itinerary_id": "r-ath-1", "purchase_structure": "SINGLE",
                 "legs": [{"segments": [{"operating_flight_no": "HO1658", "dep_iata": "ATH", "arr_iata": "PVG", "dep_local": "2027-02-11T14:00:00", "arr_local": "2027-02-12T06:00:00"}]}],
                 "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "3350"}]},
            ]
            evs_rev = [evaluate_itinerary(x, cfg_rev, fx_20, require_booking_evidence=True) for x in rev_its]
            specs_rev = rank_specialty_lists(evs_rev, cfg_rev, top_n=5)
            self.assertEqual([x["legs"][0]["segments"][0]["dep_iata"] for x in specs_rev["CITY_BEST_TOP10"]], ["BUD", "ATH"])

            # 3. End-to-end ZH/EN query + Excel + HTML verifying forward ORIGIN gateway rendering (NO HKG->HKG/ICN->ICN!) & CITY_BEST_TOP10
            cfg_p = root / "cfg20.yaml"
            fx_p = root / "fx20.json"
            in_p = root / "in20.json"
            cfg_p.write_text(yaml.safe_dump(cfg_fwd, allow_unicode=True), encoding="utf-8")
            fx_p.write_text(json.dumps({k: dataclasses.asdict(v) for k, v in fx_20.items()}, ensure_ascii=False), encoding="utf-8")
            in_p.write_text(json.dumps({
                "run_utc": now_u,
                "itineraries": fwd_its,
                "coverage": [{"unit_key": "k20", "source": "Trip.com", "status": "PRICED"}],
                "nearby_gateway_summary": res_fwd["nearby_gateway_summary"],
            }, ensure_ascii=False), encoding="utf-8")
            ex_zh, ex_en = root / "ex20_zh", root / "ex20_en"
            ht_zh, ht_en = root / "ht20_zh", root / "ht20_en"

            out_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(in_p),
                 "--offline-fx", str(fx_p), "--export-excel-dir", str(ex_zh), "--export-html-dir", str(ht_zh), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("分机场最优速览 TOP10", out_zh)
            self.assertIn("SHA→ICN", out_zh)
            self.assertIn("ICN→FRA", out_zh)
            self.assertNotIn("ICN→ICN", out_zh)
            self.assertNotIn("HKG→HKG", out_zh)
            self.assertNotIn("XMN→XMN", out_zh)
            self.assertNotIn("CAN→CAN", out_zh)

            out_en = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(in_p),
                 "--offline-fx", str(fx_p), "--export-excel-dir", str(ex_en), "--export-html-dir", str(ht_en), "--lang", "en", "--display-currency", "USD"],
                text=True, encoding="utf-8",
            )
            self.assertIn("Best by Airport TOP10", out_en)
            self.assertIn("SHA->ICN", out_en)
            self.assertIn("ICN->FRA", out_en)
            self.assertNotIn("ICN->ICN", out_en)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", out_en)), f"CJK leaked into EN brief: {out_en}")

            wb20 = load_workbook(next(ex_zh.glob("*.xlsx")), read_only=True)
            try:
                ov_txt = "\n".join(str(c) for r in wb20["总览"].iter_rows(values_only=True) for c in r if c is not None)
                self.assertIn("SHA→ICN", ov_txt)
                self.assertIn("ICN→FRA", ov_txt)
                self.assertNotIn("ICN→ICN", ov_txt)
                cur_groups = {r[0] for r in list(wb20["精选方案速览"].iter_rows(values_only=True))[1:] if r and r[0]}
                self.assertIn("分机场最优速览TOP10", cur_groups)
            finally:
                wb20.close()

            ht_zh_txt = next(ht_zh.glob("*.html")).read_text(encoding="utf-8")
            self.assertIn('data-board="city_best"', ht_zh_txt)
            self.assertIn("周边洲际门户参考", ht_zh_txt)
            self.assertIn("SHA→ICN", ht_zh_txt)
            self.assertNotIn("ICN→ICN", ht_zh_txt)

            ht_en_txt = next(ht_en.glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("Best by Airport TOP10", ht_en_txt)
            self.assertIn("Nearby Gateways Ref", ht_en_txt)
            self.assertIn("SHA-&gt;ICN", ht_en_txt)
            self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", ht_en_txt)), "CJK leaked into EN HTML!")

            # 3b. Reverse regional DEST gateway rendering (explicit direction="DEST") in Brief + HTML -> ATH->CAN + CAN->SHA
            cfg_rev_p = root / "cfg20_rev.yaml"
            in_rev_p = root / "in20_rev.json"
            ht_rev_d = root / "ht20_rev"
            cfg_rev_p.write_text(yaml.safe_dump(cfg_rev, allow_unicode=True), encoding="utf-8")
            in_rev_p.write_text(json.dumps({
                "run_utc": now_u,
                "itineraries": rev_its,
                "coverage": [{"unit_key": "kr20", "source": "Trip.com", "status": "PRICED"}],
                "nearby_gateway_summary": [{
                    "gateway": "CAN", "direction": "DEST",
                    "long_haul_best": {"gateway": "CAN", "origin": "ATH", "dest": "CAN", "approx_cny": 2412.0},
                    "feeder_best": {"gateway": "CAN", "origin": "CAN", "dest": "SHA", "approx_cny": 1064.0},
                    "combined_flight_est_cny": 3476.0,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            out_rev_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_rev_p), "--input", str(in_rev_p),
                 "--offline-fx", str(fx_p), "--export-html-dir", str(ht_rev_d), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("ATH→CAN", out_rev_zh)
            self.assertIn("CAN→SHA", out_rev_zh)
            self.assertNotIn("CAN→CAN", out_rev_zh)
            self.assertIn("分机场最优速览 TOP10", out_rev_zh)
            ht_rev_txt = next(ht_rev_d.glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("ATH→CAN", ht_rev_txt)
            self.assertIn("CAN→SHA", ht_rev_txt)

            # 4. P1: merge-quotes readable diagnostic label (no "?:") + read-only evidence/screenshot_path alias backfill (strict file check kept!)
            base20 = root / "base20.json"
            extra20 = root / "extra20.json"
            merged20 = root / "merged20.json"
            base20.write_text(json.dumps({"run_utc": now_u, "itineraries": [], "coverage": []}, ensure_ascii=False), encoding="utf-8")
            extra20.write_text(json.dumps({
                "itineraries": [
                    # Alias `evidence` pointing to real file -> normalized cleanly, 0 warnings!
                    {
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "CX327", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T22:30:00", "arr_local": "2027-02-08T01:10:00"},
                                               {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00"}]}],
                        "tickets": [{"seller": "Trip.com (CX)", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2308", "evidence": "l3_ok.webp"}],
                    },
                    # Alias `screenshot_path` pointing to MISSING file + NO itinerary_id -> still caught by missing_evidence with readable label!
                    {
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "CZ6998", "dep_iata": "SHA", "arr_iata": "URC", "dep_local": "2027-02-05T08:40:00", "arr_local": "2027-02-05T14:20:00"},
                                               {"operating_flight_no": "CZ6041", "dep_iata": "URC", "arr_iata": "FRA", "dep_local": "2027-02-05T16:30:00", "arr_local": "2027-02-05T17:40:00"}]}],
                        "tickets": [{"seller": "Trip.com (CZ)", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2717", "screenshot_path": "nonexistent_l3.webp"}],
                    },
                    # Missing evidence entirely + NO itinerary_id -> schema_warnings shows route(flights) instead of "?"!
                    {
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "CA935", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05T11:05:00", "arr_local": "2027-02-05T16:35:00"}]}],
                        "tickets": [{"seller": "Trip.com (CA)", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "3390"}],
                    },
                ],
                "coverage": [{"unit_key": "t20", "source": "Trip.com", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            mq20 = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                 "--base", str(base20), "--extra", str(extra20), "--evidence-dir", str(root), "--output", str(merged20)],
                text=True, encoding="utf-8",
            ))
            self.assertEqual(mq20["evidence_aliases_normalized"], 2, mq20)
            self.assertEqual(mq20["missing_evidence_count"], 1, mq20)
            self.assertTrue(any(m.startswith("SHA->FRA(CZ6998+CZ6041):") for m in mq20["missing_evidence"]), mq20)
            self.assertTrue(any(w == "PVG->FRA(CA935):BOOKING_CHECKED_MISSING_EVIDENCE_PATH" for w in mq20["schema_warnings"]), mq20)
            self.assertFalse(any(w.startswith("?:") for w in mq20["schema_warnings"]), mq20)
            m20_obj = json.loads(merged20.read_text(encoding="utf-8"))
            self.assertTrue(m20_obj["itineraries"][0]["tickets"][0]["evidence_path"].endswith("l3_ok.webp"))

    def test_v1_rev21_bvp_metro_perday_feeders_explore_tfs_and_503_retry(self) -> None:
        """Verify Rev 21 (#1-#4): Trip.com multi-airport metro codes (dcity=sha/bjs, never collapsing EU hubs) +
        Chrome-verified Explore & multi-hub GF tfs= encoding, per-day full-window forward & reverse gateway feeders,
        truthful merge_city_inbound_applied, diversified cross_verify_targets, and 1x retry on Kiwi 502/503/504 ONLY."""
        import base64
        import urllib.parse
        from unittest import mock
        import search_engine as se

        def _decode_tfs_from_url(url: str) -> bytes:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            tfs = q["tfs"][0]
            return base64.urlsafe_b64decode(tfs + "=" * (-len(tfs) % 4))

        # 1. #3: Chrome-verified Explore tfs= protobuf matches Google's exact live wire string byte-for-byte!
        exp_tfs_pvg = se.encode_google_explore_tfs(
            "PVG", destination_hint="Europe", depart_date="2027-02-06", one_way=True, cabin="ECONOMY", adults=1
        )
        self.assertEqual(
            exp_tfs_pvg,
            "CBwQAxoVEgoyMDI3LTAyLTA2agcIARIDUFZHQAFIAXABggELCP___________wGYAQKyAQoSCC9tLzAyajl6",
            f"Explore tfs must match live Chrome wire string byte-for-byte, got {exp_tfs_pvg}",
        )
        exp_url_sha = se.build_google_explore_url(
            "Shanghai", destination_hint="Europe", depart_date="2027-02-06", one_way=True, currency="CNY"
        )
        self.assertIn("/travel/explore?tfs=", exp_url_sha)
        self.assertIn("tfu=GgA", exp_url_sha)
        raw_exp_sha = _decode_tfs_from_url(exp_url_sha)
        self.assertIn(b"/m/06wjf", raw_exp_sha)
        self.assertIn(b"/m/02j9z", raw_exp_sha)
        self.assertIn(b"2027-02-06", raw_exp_sha)
        # Verify multi-destination GF search tfs= matches Chrome's exact live wire format (Shanghai -> IST,LIS,WAW,MUC)!
        gf_batch_tfs = se.encode_google_tfs(
            [{"origin": "/m/06wjf", "destination": ["IST", "LIS", "WAW", "MUC"], "date": "2027-02-05"}],
            cabin="ECONOMY", adults=1,
        )
        self.assertEqual(
            gf_batch_tfs,
            "CBwQAho-EgoyMDI3LTAyLTA1agwIAhIIL20vMDZ3amZyBwgBEgNJU1RyBwgBEgNMSVNyBwgBEgNXQVdyBwgBEgNNVUNAAUgBcAGCAQsI____________AZgBAg",
        )

        # 2. #1 + #4b: BVP multi-airport metro codes (forward & reverse) + Rule A + diversified cross_verify_targets + Trip.com filter guard
        def _mk_it(iid: str, fnos: list[str], o: str, d: str, dt: str, pr: str) -> dict[str, Any]:
            segs = [{"operating_flight_no": fnos[0], "dep_iata": o, "arr_iata": d, "dep_local": f"{dt}T10:00:00", "arr_local": f"{dt}T20:00:00"}]
            if len(fnos) == 2:
                segs = [
                    {"operating_flight_no": fnos[0], "dep_iata": o, "arr_iata": "HKG", "dep_local": f"{dt}T10:00:00", "arr_local": f"{dt}T13:00:00"},
                    {"operating_flight_no": fnos[1], "dep_iata": "HKG", "arr_iata": d, "dep_local": f"{dt}T15:00:00", "arr_local": f"{dt}T22:00:00"},
                ]
            return {
                "itinerary_id": iid,
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": segs}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": pr}],
            }

        top_fwd = [
            _mk_it(f"mad-{i}", [f"CX32{i}", "CX297"], "SHA" if i % 2 == 0 else "PVG", "MAD", "2027-02-07", str(2250 + i * 20))
            for i in range(5)
        ] + [
            _mk_it("lhr-1", ["PN6438", "GS7965"], "PVG", "LHR", "2027-02-05", "2400"),
            _mk_it("ams-1", ["MF8518", "MF811"], "SHA", "AMS", "2027-02-07", "2474"),
            _mk_it("fra-1", ["CZ6998", "CZ6041"], "SHA", "FRA", "2027-02-05", "2601"),
        ]
        bvp_fwd = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05",
            departure_date_end="2027-02-07",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=top_fwd,
            outbound_oneways=[],
            inbound_oneways=[],
        )
        # Forward Trip.com URLs MUST use dcity=sha (not dcity=pvg!) while keeping every European airport strictly exact!
        self.assertTrue(bvp_fwd["browser_execution_rules"]["trip_com_reset_checked_bag_filter_between_navigations"])
        for row in bvp_fwd["trip_com_interleaved_schedule"]:
            self.assertIn("dcity=sha&", row["trip_com_url"], f"Forward PVG,SHA must use dcity=sha: {row}")
            self.assertIn(f"acity={row['hub'].lower()}&", row["trip_com_url"], f"EU hub must stay exact: {row}")
        for row in bvp_fwd["trip_com_browser_urls"]:
            self.assertIn("dcity=sha&", row["url"])
        # Forward Google Flights batches MUST pre-encode /m/06wjf + ALL <=4 chunk airports!
        b0 = bvp_fwd["google_flights_batches"][0]
        self.assertEqual(b0["origin_query"], "Shanghai")
        b0_raw = _decode_tfs_from_url(b0["google_flights_url"])
        self.assertIn(b"/m/06wjf", b0_raw)
        for dest_code in b0["destinations"]:
            self.assertIn(dest_code.encode("ascii"), b0_raw)
        # Diversified cross_verify_targets: keeps TOP 1-2 MAD + fills slots 3-5 with LHR, AMS, FRA!
        cvt_hubs = [t["exact_date_urls"][0]["route"].split("->")[1] for t in bvp_fwd["cross_verify_targets"]]
        self.assertEqual(cvt_hubs, ["MAD", "MAD", "LHR", "AMS", "FRA"], f"cross_verify_targets must diversify hubs: {cvt_hubs}")
        for t_row in bvp_fwd["cross_verify_targets"]:
            self.assertIn("dcity=sha&", t_row["exact_date_urls"][0]["trip_com_url"])

        # Single-airport origin PVG MUST stay dcity=pvg (zero unwanted side effects); PEK,PKX -> dcity=bjs!
        bvp_pvg_only = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["LHR", "LGW", "MXP", "BGY"], departure_date="2027-02-05",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertTrue(all("dcity=pvg&" in r["trip_com_url"] for r in bvp_pvg_only["trip_com_interleaved_schedule"]))
        bvp_bjs = se.build_browser_verification_plan(
            origins=["PEK", "PKX"], destinations=["LHR", "MXP"], departure_date="2027-02-05",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertTrue(all("dcity=bjs&" in r["trip_com_url"] for r in bvp_bjs["trip_com_interleaved_schedule"]))
        # Rule A (browser_only) forward PVG,SHA -> EUROPE uses dcity=sha, and reverse search_multi_airport(browser_only) forwards expand_dest_gateways_opt!
        bo_fwd = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="EUROPE", departure_date="2027-02-05", departure_date_end="2027-02-07"
        )
        self.assertTrue(all("dcity=sha&" in u["url"] for u in bo_fwd["stage2_deep_dive"]["trip_com_browser_urls"]))
        bo_rev_via_sma = se.search_multi_airport(
            "EUROPE", "PVG,SHA", "2027-02-11", departure_date_end="2027-02-13",
            search_mode="browser_only", expand_dest_gateways_opt=True,
        )
        self.assertTrue(bo_rev_via_sma["query"]["dest_gateways_expanded"])
        self.assertEqual(bo_rev_via_sma["query"]["dest_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        # Reverse BVP: ALL 4 origins encoded in GF batch tfs= + /m/06wjf + acity=sha + diversified by ORIGIN!
        top_rev = [
            _mk_it(f"bud-{i}", [f"FM87{i}"], "BUD", "PVG", "2027-02-11", str(2800 + i * 10)) for i in range(4)
        ] + [
            _mk_it("bcn-1", ["AH2015"], "BCN", "PVG", "2027-02-12", "2900"),
            _mk_it("ist-1", ["TK26"], "IST", "SHA", "2027-02-13", "2950"),
            _mk_it("ath-1", ["CA864"], "ATH", "PVG", "2027-02-11", "3000"),
        ]
        bvp_rev = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]), destinations=["PVG", "SHA"],
            departure_date="2027-02-11", departure_date_end="2027-02-13", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=top_rev, outbound_oneways=[], inbound_oneways=[],
        )
        rb0 = bvp_rev["google_flights_batches"][0]
        rb0_raw = _decode_tfs_from_url(rb0["google_flights_url"])
        self.assertIn(b"/m/06wjf", rb0_raw)
        for orig_code in rb0["origins"]:
            self.assertIn(orig_code.encode("ascii"), rb0_raw)
        rev_cvt_origs = [t["exact_date_urls"][0]["route"].split("->")[0] for t in bvp_rev["cross_verify_targets"]]
        self.assertEqual(rev_cvt_origs, ["BUD", "BUD", "BCN", "IST", "ATH"], rev_cvt_origs)

        # 3. #2 + #4a: Per-day full-window gateway feeders (forward AND reverse) + truthful merge_city_inbound_applied!
        fwd_feeder_calls: list[tuple[str, str, str, int]] = []

        def _fake_kiwi_fwd21(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            flex = int(kw.get("departure_flex_days") or 0)
            if origin == "Shanghai" and destination in ("HKG", "ICN", "XMN", "CAN"):
                fwd_feeder_calls.append((origin, destination, departure_date, flex))
                its = []
                if departure_date == "2027-02-07" and destination == "HKG":
                    # Same-day last-window-day bargain (arrives 09:30 -> connects to 14:00 LH, 270m >= 180m!) MUST be discovered!
                    its.append({
                        "itinerary_id": "fd-07", "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU501", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T07:00:00", "arr_local": "2027-02-07T09:30:00"}]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "520"}],
                    })
                elif departure_date == "2027-02-04" and destination == "HKG":
                    its.append(_mk_it("fd-04", ["MU502"], "PVG", "HKG", "2027-02-04", "860"))
                    # Out-of-window too-early 02-03 & too-late 02-08 MUST be pruned!
                    its.append(_mk_it("fd-03", ["MU500"], "PVG", "HKG", "2027-02-03", "99"))
                    its.append(_mk_it("fd-08", ["MU509"], "PVG", "HKG", "2027-02-08", "99"))
                return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}
            if origin == "HKG" and destination == "Europe":
                return {"provider": "Kiwi", "status": "PRICED", "itineraries": [{
                    "itinerary_id": "gw-hkg", "purchase_structure": "SINGLE",
                    "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": f"{departure_date}T14:00:00", "arr_local": f"{departure_date}T23:00:00"}]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2300"}],
                }], "manual_url": "https://kiwi.com/t"}
            return {"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-21f")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_fwd21):
            res_f21 = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05", departure_date_end="2027-02-07",
                expand_origin_gateways_opt=True, providers="kiwi", max_concurrency=4,
            )
            # Single-day window test for unit_key uniqueness across 02-04 & 02-05 feeders!
            res_f21_1d = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05",
                expand_origin_gateways_opt=True, providers="kiwi", max_concurrency=4,
            )
        # #4a: Forward ONE-WAY MUST report merge_city_inbound_applied=False!
        self.assertFalse(res_f21["query"]["merge_city_inbound_applied"], "Forward ONE-WAY never merges inbound; must be False!")
        hkg_f_dates = sorted((d, fl) for (o, dst, d, fl) in fwd_feeder_calls if dst == "HKG" and d in ("2027-02-04", "2027-02-05", "2027-02-06", "2027-02-07"))
        # Expect all 4 exact days with flex=0 in 3-day run + 2 days (04,05) in 1-day run!
        self.assertEqual(
            {(d, fl) for (o, dst, d, fl) in fwd_feeder_calls[:16] if dst == "HKG"},
            {("2027-02-04", 0), ("2027-02-05", 0), ("2027-02-06", 0), ("2027-02-07", 0)},
        )
        gw_hkg = next(g for g in res_f21["nearby_gateway_summary"] if g["gateway"] == "HKG")
        self.assertEqual(gw_hkg["feeder_best"]["approx_cny"], 520.0, "2027-02-07 same-day ¥520 feeder must win; ¥99 out-of-window pruned!")
        # Unique coverage unit_keys even on single-day window!
        cov_keys_1d = [c["unit_key"] for c in res_f21_1d["coverage"]]
        self.assertEqual(len(cov_keys_1d), len(set(cov_keys_1d)), "Single-day per-day feeders must have 100% unique unit_keys!")

        # Reverse per-day feeders: 2027-02-11..13 + arrive_before 2027-02-14T10:00 -> covers ALL 4 dates 02-11..14!
        rev_feeder_calls: list[tuple[str, str, int]] = []

        def _fake_kiwi_rev21(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            flex = int(kw.get("departure_flex_days") or 0)
            if origin in ("HKG", "ICN", "XMN", "CAN") and destination == "Shanghai":
                rev_feeder_calls.append((origin, departure_date, flex))
                its = []
                if origin == "HKG" and departure_date == "2027-02-11":
                    its.append({
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU508", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-11T16:00:00", "arr_local": "2027-02-11T18:30:00"}]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "680"}],
                    })
                elif origin == "HKG" and departure_date == "2027-02-14":
                    # Early 07:00->09:15 arrives BEFORE 10:00 (valid!), 09:00->11:30 misses cutoff (pruned!)
                    its.append({
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU504", "dep_iata": "HKG", "arr_iata": "SHA", "dep_local": "2027-02-14T07:00:00", "arr_local": "2027-02-14T09:15:00"}]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "610"}],
                    })
                    its.append({
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU506", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-14T09:00:00", "arr_local": "2027-02-14T11:30:00"}]}],
                        "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "199"}],
                    })
                return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}
            if origin == "Europe" and destination == "HKG":
                return {"provider": "Kiwi", "status": "PRICED", "itineraries": [{
                    "purchase_structure": "SINGLE",
                    "legs": [{"segments": [{"operating_flight_no": "CX252", "dep_iata": "LHR", "arr_iata": "HKG", "dep_local": f"{departure_date}T12:00:00", "arr_local": "2027-02-14T05:00:00"}]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2400"}],
                }], "manual_url": "https://kiwi.com/t"}
            return {"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-21r")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_rev21):
            res_r21 = se.search_multi_airport(
                "EUROPE", "PVG,SHA", "2027-02-11", departure_date_end="2027-02-13",
                expand_dest_gateways_opt=True, arrive_before_local="2027-02-14T10:00:00", arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )
        self.assertFalse(res_r21["query"]["merge_city_inbound_applied"])
        self.assertTrue(res_r21["query"]["merge_city_dest_applied"])
        self.assertEqual(
            {(d, fl) for (gw, d, fl) in rev_feeder_calls if gw == "HKG"},
            {("2027-02-11", 0), ("2027-02-12", 0), ("2027-02-13", 0), ("2027-02-14", 0)},
        )
        gw_hkg_r = next(g for g in res_r21["nearby_gateway_summary"] if g["gateway"] == "HKG")
        self.assertEqual(gw_hkg_r["feeder_best"]["approx_cny"], 610.0, "02-14 07:00->09:15 ¥610 valid feeder must win; 09:00->11:30 ¥199 pruned!")

        # 4. #4c: Single backoff retry on Kiwi HTTP 502/503/504 ONLY (NEVER 403/429!)
        ok_rpc = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps({
            "currency": "CNY",
            "itineraries": [{
                "price": 2500, "deepLink": "https://kiwi.com/u/ok",
                "outbound": {"segments": [{
                    "from": "PVG", "to": "MAD", "departureTime": "2027-02-05T10:00:00",
                    "arrivalTime": "2027-02-05T20:00:00", "carrier": "MU", "flightNumber": "709",
                }]},
            }],
        })}]}}).encode("utf-8")

        # 4a) 504 gateway timeout -> 200 recovers cleanly in 2 calls (both search_kiwi_direct and _init_kiwi_session), with 15-30s backoff!
        seq_504_ok = iter([(504, b"Gateway Timeout", {}), (200, ok_rpc, {})])
        calls_504 = []
        def _http_504_ok(*a: Any, **kw: Any):
            calls_504.append(1)
            return next(seq_504_ok)
        with mock.patch.object(se, "_http_request", side_effect=_http_504_ok), \
             mock.patch.object(se.time, "sleep") as m_sleep:
            r_rec = se.search_kiwi_direct("PVG", "MAD", "2027-02-05", session_id="sid-test")
        self.assertEqual(r_rec["status"], "PRICED", r_rec)
        self.assertEqual(len(calls_504), 2)
        m_sleep.assert_called_once()
        self.assertGreaterEqual(m_sleep.call_args[0][0], 15.0)
        self.assertLessEqual(m_sleep.call_args[0][0], 30.0)

        seq_init_504 = iter([(504, b"Gateway Timeout", {}), (200, b"{}", {"mcp-session-id": "sid-recovered"})])
        with mock.patch.object(se, "_http_request", side_effect=lambda *a, **kw: next(seq_init_504)), \
             mock.patch.object(se.time, "sleep") as m_sleep_i:
            st_init, sid_init = se._init_kiwi_session(timeout=5.0)
        self.assertEqual((st_init, sid_init), (200, "sid-recovered"))
        m_sleep_i.assert_called_once()

        # 4b) 504 -> 504 stops after 1 retry (2 total calls, TIMEOUT_RETRY_EXHAUSTED); plain 503 does NOT retry (1 call, FAILED)
        calls_504_fail = []
        def _http_504_fail(*a: Any, **kw: Any):
            calls_504_fail.append(1)
            return (504, b"Gateway Timeout", {})
        with mock.patch.object(se, "_http_request", side_effect=_http_504_fail), \
             mock.patch.object(se.time, "sleep") as m_sleep2:
            r_fail = se.search_kiwi_direct("PVG", "MAD", "2027-02-05", session_id="sid-test")
        self.assertEqual(r_fail["status"], "TIMEOUT_RETRY_EXHAUSTED")
        self.assertEqual(len(calls_504_fail), 2)
        m_sleep2.assert_called_once()

        calls_503_once = []
        with mock.patch.object(se, "_http_request", side_effect=lambda *a, **kw: (calls_503_once.append(1) or (503, b"Service Unavailable", {}))), \
             mock.patch.object(se.time, "sleep") as m_sleep503:
            r_503 = se.search_kiwi_direct("PVG", "MAD", "2027-02-05", session_id="sid-test")
        self.assertEqual(r_503["status"], "FAILED")
        self.assertEqual(len(calls_503_once), 1)
        m_sleep503.assert_not_called()

        # 4c) Plain 403 -> BLOCKED_BY_ACCESS_DENIED, plain 429 -> RATE_LIMITED, challenge body -> BLOCKED_BY_CAPTCHA (ALL zero retry!)
        for blocked_code, expected_st, body_b in (
            (403, "BLOCKED_BY_ACCESS_DENIED", b"Forbidden"),
            (429, "RATE_LIMITED", b"Too Many Requests"),
            (403, "BLOCKED_BY_CAPTCHA", b"<html>Please complete the CAPTCHA</html>"),
        ):
            calls_blk = []
            def _http_blk(*a: Any, _c=blocked_code, _b=body_b, **kw: Any):
                calls_blk.append(1)
                return (_c, _b, {})
            with mock.patch.object(se, "_http_request", side_effect=_http_blk), \
                 mock.patch.object(se.time, "sleep") as m_sleep_b:
                r_blk = se.search_kiwi_direct("PVG", "MAD", "2027-02-05", session_id="sid-test")
            self.assertEqual(r_blk["status"], expected_st)
            self.assertEqual(len(calls_blk), 1, f"HTTP {blocked_code} MUST NEVER retry!")
            m_sleep_b.assert_not_called()

    def test_v1_rev22_gf_300cap_trip_full_reset_and_chronological_gateways(self) -> None:
        """Verify Rev 22 (#1-#3): GF 300-card starvation guard, Trip.com Nonstop+Checked-bag full filter reset &
        <=4d short-window all-day click guard, and chronological+MCT(>=180m) pairing for forward & reverse nearby_gateway_summary
        (including graceful unverified fallback warning in brief/Excel/HTML with zero CJK in EN)."""
        import re
        from unittest import mock
        from openpyxl import load_workbook
        import search_engine as se

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. #1 & #2: Browser execution rules & short-window (<=4d) vs long-window (>4d) Trip.com guard
        bvp_short = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        rules_s = bvp_short["browser_execution_rules"]
        self.assertTrue(rules_s["gf_300_card_starvation_requery_guard"])
        self.assertTrue(rules_s["trip_com_reset_all_filters_nonstop_and_baggage"])
        self.assertEqual(rules_s["trip_com_short_window_force_all_dates_max_days"], 4)
        self.assertIn("300", rules_s["note"])
        self.assertIn("Nonstop", rules_s["note"])
        self.assertTrue(bvp_short["multi_day_fallback_rule"]["trip_com_force_all_dates_short_window"])

        bvp_long = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]), destinations=["PVG", "SHA"],
            departure_date="2027-02-05", departure_date_end="2027-02-11", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertFalse(bvp_long["multi_day_fallback_rule"]["trip_com_force_all_dates_short_window"])

        def _mk(fno: str, o: str, d: str, dep: str, arr: str, price: str) -> dict[str, Any]:
            return {
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [
                    {"operating_flight_no": fno, "dep_iata": o, "arr_iata": d, "dep_local": dep, "arr_local": arr},
                ]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price}],
            }

        # 2. #3 Forward ORIGIN gateway chronological + 180m MCT pairing (and graceful fallback when infeasible!)
        def _fake_fwd22(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            its: list[dict[str, Any]] = []
            if origin == "HKG" and destination == "Europe" and departure_date == "2027-02-05":
                # Cheap 08:10 LH cannot connect from 02-05 21:15 feeder OR 02-05 06:00->07:00 (<180m)!
                # CAN connect from 02-04 18:00->20:30 (¥950) => 2113+950 = 3063 (feasible, 690m layover!)
                # Also 02-05 23:00 LH (¥2300) cannot connect from 02-05 21:15->00:15+1 (¥880), CAN connect from 02-05 16:00->18:30 (¥900) => 3200
                its = [
                    _mk("CZ3022", "HKG", "FRA", "2027-02-05T08:10:00", "2027-02-05T17:40:00", "2113"),
                    _mk("CX289", "HKG", "FRA", "2027-02-05T23:00:00", "2027-02-06T06:00:00", "2300"),
                ]
            elif origin == "Shanghai" and destination == "HKG":
                if departure_date == "2027-02-05":
                    its = [
                        _mk("MU725", "PVG", "HKG", "2027-02-05T21:15:00", "2027-02-06T00:15:00", "880"),  # Too late for 08:10 & 23:00!
                        _mk("MU721", "PVG", "HKG", "2027-02-05T04:00:00", "2027-02-05T06:30:00", "700"),  # 100m < 180m MCT for 08:10!
                        _mk("MU723", "PVG", "HKG", "2027-02-05T16:00:00", "2027-02-05T18:30:00", "900"),  # Feasible for 23:00 (3200)
                    ]
                elif departure_date == "2027-02-04":
                    its = [_mk("MU720", "PVG", "HKG", "2027-02-04T18:00:00", "2027-02-04T20:30:00", "950")]  # Feasible for 08:10 (3063!)
            elif origin == "CAN" and destination == "Europe" and departure_date == "2027-02-06":
                # Only 02-06 LH, while feeder ONLY exists on 02-07 -> infeasible fallback!
                its = [_mk("CZ347", "CAN", "ATH", "2027-02-06T12:00:00", "2027-02-06T22:00:00", "2434")]
            elif origin == "Shanghai" and destination == "CAN" and departure_date == "2027-02-07":
                its = [_mk("CZ3532", "SHA", "CAN", "2027-02-07T08:00:00", "2027-02-07T10:30:00", "916")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-22f")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_fwd22):
            res_f22 = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05", departure_date_end="2027-02-07",
                expand_origin_gateways_opt=True, providers="kiwi", max_concurrency=4,
            )
        gw_f = {g["gateway"]: g for g in res_f22["nearby_gateway_summary"]}
        # HKG MUST reject infeasible pairs: MU721(700)+CZ3022(2113)=2813 (100m < 180m MCT) AND MU725(880)+CZ3022(2113)=2993 (backwards),
        # and automatically find the true cheapest feasible pair MU721(06:30, ¥700) + CX289(23:00, ¥2300) = ¥3000 (990m >= 180m, beating 950+2113=3063)!
        self.assertTrue(gw_f["HKG"]["connection_feasible"])
        self.assertEqual(gw_f["HKG"]["combined_flight_est_cny"], 3000.0)
        self.assertEqual(gw_f["HKG"]["feeder_best"]["flights"], "MU721")
        self.assertEqual(gw_f["HKG"]["long_haul_best"]["flights"], "CX289")
        self.assertEqual(gw_f["HKG"]["layover_minutes"], 990)  # 06:30 -> 23:00 = 16h30m = 990m
        self.assertNotIn("_dep_utc", gw_f["HKG"]["feeder_best"])
        # CAN has only infeasible pair -> graceful fallback with connection_feasible=False + feasibility_note!
        self.assertFalse(gw_f["CAN"]["connection_feasible"])
        self.assertEqual(gw_f["CAN"]["combined_flight_est_cny"], 3350.0)
        self.assertIn("需核对衔接时间", gw_f["CAN"].get("feasibility_note", ""))

        # 3. #3 Reverse DEST gateway chronological + 180m MCT pairing (long_haul arrives BEFORE feeder departs + >=180m!)
        def _fake_rev22(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            its: list[dict[str, Any]] = []
            if origin == "Europe" and destination == "HKG" and departure_date == "2027-02-12":
                its = [_mk("CX252", "LHR", "HKG", "2027-02-12T11:00:00", "2027-02-13T07:00:00", "2400")]
            elif origin == "HKG" and destination == "Shanghai":
                if departure_date == "2027-02-12":
                    its = [_mk("MU500", "HKG", "PVG", "2027-02-12T20:00:00", "2027-02-12T22:30:00", "400")]  # Before LH lands!
                elif departure_date == "2027-02-13":
                    its = [
                        _mk("MU502", "HKG", "PVG", "2027-02-13T09:00:00", "2027-02-13T11:30:00", "500"),  # 120m < 180m MCT!
                        _mk("MU504", "HKG", "SHA", "2027-02-13T11:00:00", "2027-02-13T13:30:00", "750"),  # 240m >= 180m FEASIBLE!
                    ]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-22r")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_rev22):
            res_r22 = se.search_multi_airport(
                "EUROPE", "PVG,SHA", "2027-02-11", departure_date_end="2027-02-13",
                expand_dest_gateways_opt=True, arrive_before_local="2027-02-14T10:00:00", arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )
        gw_r = {g["gateway"]: g for g in res_r22["nearby_gateway_summary"]}
        self.assertTrue(gw_r["HKG"]["connection_feasible"])
        self.assertEqual(gw_r["HKG"]["combined_flight_est_cny"], 3150.0)
        self.assertEqual(gw_r["HKG"]["feeder_best"]["flights"], "MU504")
        self.assertEqual(gw_r["HKG"]["layover_minutes"], 240)

        # 4. Verify ZH & EN (zero CJK!) rendering of unverified connection warning across Brief, Excel, and HTML!
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_p = root / "cfg22.yaml"
            cfg_p.write_text(
                "task_key: rev22-test\nroute_label: Shanghai-Europe-Rev22\nmode: QUERY\ntrip_type: ONE_WAY\n"
                "rank_mode: ITINERARY_TOP5\nbaggage: NONE\nvisa_policy: ANNOTATE_ONLY\n"
                "user_visas:\n  passport: CN\n  held: [SCHENGEN]\n  unsupported: []\ncurrency: CNY\n"
                "legs:\n  - origin: PVG,SHA\n    destination: EUROPE\n"
                "    departure_windows:\n      - start: '2027-02-05T00:00:00'\n        end: '2027-02-08T00:00:00'\n        tz: Asia/Shanghai\n",
                encoding="utf-8",
            )
            pay_p = root / "pay22.json"
            pay_p.write_text(json.dumps({
                "run_utc": "2026-12-22T16:00:00+00:00",
                "nearby_gateway_summary": res_f22["nearby_gateway_summary"],
                "itineraries": [_mk("CX297", "SHA", "MAD", "2027-02-07T10:00:00", "2027-02-07T22:00:00", "2300")],
                "coverage": [{"unit_key": "k22", "source": "Kiwi", "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            out_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(pay_p),
                 "--export-excel-dir", str(root / "zh"), "--export-html-dir", str(root / "zh"), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("独立最低·需核对衔接时间", out_zh)
            self.assertNotIn("HKG 联程+短驳估约 ¥3,063 (PVG→HKG ¥950 + HKG→FRA ¥2,113) [⚠", out_zh)
            zh_html = next((root / "zh").glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("独立最低·需核对衔接时间", zh_html)

            out_en = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_p), "--input", str(pay_p),
                 "--export-excel-dir", str(root / "en"), "--export-html-dir", str(root / "en"), "--lang", "en"],
                text=True, encoding="utf-8",
            )
            self.assertIn("[unverified connection timing]", out_en)
            en_html = next((root / "en").glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("[unverified connection timing]", en_html)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", en_html), "EN HTML with unverified gateway warning must have 0 CJK!")
            en_wb = load_workbook(next((root / "en").glob("*.xlsx")), read_only=True, data_only=True)
            ov_text = " ".join(str(c) for r in en_wb["Overview"].iter_rows(values_only=True) for c in r if c is not None)
            en_wb.close()
            self.assertIn("[unverified connection timing]", ov_text)

    def test_v1_rev23_gf_near_starvation_tfu_cheapest_and_trip_adult_only_guard(self) -> None:
        """Verify Rev 23 (#1-#3): GF 300-card <=10 near-starvation threshold, direct &tfu=EgoIABABGAAgAigB
        pre-expanded Cheapest URL on BOTH forward & reverse google_flights_batches (with default tfu=None preserved
        for single-pair callers), and Trip.com Standard Adult fare-only guard."""
        import urllib.parse
        import search_engine as se

        # 1. Default build_google_flights_url keeps tfu omitted unless explicitly passed; tfu= attaches cleanly
        u_default = se.build_google_flights_url(
            [{"origin": "PVG", "destination": "MAD", "date": "2027-02-07"}], currency="CNY"
        )
        self.assertNotIn("tfu=", u_default)
        u_exp = se.build_google_flights_url(
            [{"origin": "/m/06wjf", "destination": ["MAD", "BCN"], "date": "2027-02-07"}],
            currency="CNY", tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
        )
        qs_exp = urllib.parse.parse_qs(urllib.parse.urlparse(u_exp).query)
        self.assertEqual(qs_exp.get("tfu"), ["EgoIABABGAAgAigB"])

        # 2. Both forward (PVG,SHA -> EUROPE) AND reverse (EUROPE -> PVG,SHA) google_flights_batches include tfu & Rev 23 rules!
        bvp_fwd = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        bvp_rev = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]), destinations=["PVG", "SHA"],
            departure_date="2027-02-11", departure_date_end="2027-02-13", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        for label, bvp in (("forward", bvp_fwd), ("reverse", bvp_rev)):
            rules = bvp["browser_execution_rules"]
            self.assertEqual(rules["gf_300_card_starvation_threshold"], 10, label)
            self.assertEqual(rules["gf_cheapest_expanded_tfu"], "EgoIABABGAAgAigB", label)
            self.assertTrue(rules["trip_com_standard_adult_fare_only"], label)
            self.assertIn("<=10", rules["note"], label)
            self.assertIn("Student/Youth", rules["note"], label)
            batches = bvp["google_flights_batches"]
            self.assertGreaterEqual(len(batches), 5, label)
            for b in batches:
                u = b["google_flights_url"]
                self.assertIn("tfu=EgoIABABGAAgAigB", u, f"{label} batch missing Cheapest-expanded tfu: {u}")
                self.assertIn("tfs=", u)

    def test_v1_rev24_core_hub_floor_gateway_hsr_multiday_urls_and_driver_sync(self) -> None:
        """Verify Rev 24 (items 1, 4, 5, 6, 7):
        1. Trip.com schedule guaranteed EUROPE_CORE floor + single-trunk non-core feeder cap (forward & reverse);
        4. Trip.com L1/L2 vs L3 session decoupling & L3 priority order guard;
        5. PVG/SHA extended domestic intercontinental & 1h-HSR gateways (PEK/PKX/HGH/NKG, skipping useless air feeders on HSR-only hubs, ZH/EN zero-CJK) + merge-quotes gateway dedup merge;
        6. Short-window (2-4d) pre-encoded google_flights_urls_by_date + merge-quotes NON_UNIT_PLANNED warning + run_utc refresh;
        7. Browser driver alignment (built-in webview_browser + BROWSER_HOST_FACTS alongside external Chrome DevTools Allow fallback)."""
        import base64
        from datetime import datetime, timedelta, timezone
        import re
        import urllib.parse
        from unittest import mock
        from openpyxl import load_workbook
        import search_engine as se

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        def _mk_seg_it(it_id: str, segs: list[dict[str, Any]], price: str, ps: str = "DIY2") -> dict[str, Any]:
            return {
                "itinerary_id": it_id,
                "purchase_structure": ps,
                "legs": [{"leg_id": "out", "segments": segs}],
                "tickets": [{
                    "seller": "Kiwi.com",
                    "seller_type": "OTA",
                    "verification_tier": "DISCOVERED",
                    "currency": "CNY",
                    "price_orig": price,
                    "booking_url": "https://kiwi.com/u/rev24",
                }],
            }

        # --- Item 1: Single-trunk ALG feeder flood MUST NOT crowd out EUROPE_CORE hubs in Trip.com schedule ---
        non_core_alg_hubs = [
            "OPO", "BGY", "NAP", "WMI", "CRL", "SOF", "OTP", "STN", "LTN", "EDI",
            "TRF", "HHN", "TSF", "MAN", "DUB", "OSL", "BEG", "SAW", "GVA", "ORY", "VCE", "BRU",
        ]
        flooded_rev_its = [
            _mk_seg_it(
                "bcn-alg",
                [
                    {"operating_flight_no": "AH2015", "dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12T19:05:00", "arr_local": "2027-02-12T20:25:00"},
                    {"operating_flight_no": "AH3082", "dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13T08:00:00", "arr_local": "2027-02-14T04:00:00"},
                ],
                "2811",
                ps="SINGLE",
            ),
        ]
        for idx_h, orig_h in enumerate(non_core_alg_hubs):
            flooded_rev_its.append(
                _mk_seg_it(
                    f"alg-feed-{orig_h}",
                    [
                        {"operating_flight_no": f"FR{100+idx_h}", "dep_iata": orig_h, "arr_iata": "BCN", "dep_local": "2027-02-12T08:00:00", "arr_local": "2027-02-12T10:30:00"},
                        {"operating_flight_no": "AH2015", "dep_iata": "BCN", "arr_iata": "ALG", "dep_local": "2027-02-12T19:05:00", "arr_local": "2027-02-12T20:25:00"},
                        {"operating_flight_no": "AH3082", "dep_iata": "ALG", "arr_iata": "PVG", "dep_local": "2027-02-13T08:00:00", "arr_local": "2027-02-14T04:00:00"},
                    ],
                    str(2900 + idx_h * 10),
                )
            )
        # Also include 5 diverse-trunk NON-CORE hubs ranked BELOW all 22 AH3082 feeders!
        # With 16 EUROPE_CORE + <=3 AH3082 non-core feeders, ALL 5 diverse-trunk non-core hubs MUST win the remaining 5 slots!
        diverse_noncore_hubs = [
            ("ARN", "CZ6997"), ("CPH", "SK997"), ("HEL", "AY087"), ("BER", "HU490"), ("ZAG", "TK026"),
        ]
        for idx_d, (d_hub, d_trunk) in enumerate(diverse_noncore_hubs):
            flooded_rev_its.append(
                _mk_seg_it(
                    f"div-{d_hub}",
                    [
                        {"operating_flight_no": f"LH{300+idx_d}", "dep_iata": d_hub, "arr_iata": "IST", "dep_local": "2027-02-11T13:45:00", "arr_local": "2027-02-11T19:35:00"},
                        {"operating_flight_no": d_trunk, "dep_iata": "IST", "arr_iata": "SHA", "dep_local": "2027-02-12T15:30:00", "arr_local": "2027-02-13T05:15:00"},
                    ],
                    str(3400 + idx_d * 10),
                )
            )
        bvp_rev = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]),
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=flooded_rev_its,
            outbound_oneways=[],
            inbound_oneways=[],
        )
        trip_hubs_rev = [x["hub"] for x in bvp_rev["trip_com_interleaved_schedule"]]
        self.assertEqual(len(trip_hubs_rev), 20)
        self.assertEqual(len(set(trip_hubs_rev)), 20, "Trip.com hubs must be deduplicated")
        eu_core_set = set(se.REGION_PRESETS["EUROPE_CORE"])
        missing_core_rev = eu_core_set - set(trip_hubs_rev)
        self.assertEqual(missing_core_rev, set(), f"EUROPE_CORE hubs MUST NOT be crowded out: missing {missing_core_rev}")
        # Under R1 <=20-hub cap: 16 EUROPE_CORE + <=3 AH3082 feeders + 1 diverse non-core winner (ARN beats 4th+ AH3082 feeder!)
        self.assertIn("ARN", trip_hubs_rev, "Top diverse-trunk non-core hub ARN must beat 4th+ AH3082 feeder!")
        noncore_alg_in = [h for h in trip_hubs_rev if h in set(non_core_alg_hubs)]
        self.assertEqual(len(noncore_alg_in), 3, f"Non-core AH3082 feeders must be capped at exactly 3 (got {noncore_alg_in})!")
        rules_rev = bvp_rev["browser_execution_rules"]
        self.assertTrue(rules_rev.get("trip_com_guaranteed_core_hubs_floor"))
        self.assertEqual(rules_rev.get("trip_com_max_noncore_feeders_per_trunk"), 3)
        # Forward region symmetry: 20 non-core destinations sharing 1 trunk must still preserve all 16 EUROPE_CORE!
        flooded_fwd_its = [
            _mk_seg_it(
                f"fwd-{d}",
                [
                    {"operating_flight_no": "MU219", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05T00:05:00", "arr_local": "2027-02-05T06:00:00"},
                    {"operating_flight_no": f"FR{200+i}", "dep_iata": "FRA", "arr_iata": d, "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T12:00:00"},
                ],
                str(2400 + i * 10),
            )
            for i, d in enumerate(non_core_alg_hubs[:18])
        ]
        bvp_fwd = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05",
            departure_date_end="2027-02-07",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=flooded_fwd_its,
            outbound_oneways=[],
            inbound_oneways=[],
        )
        trip_hubs_fwd = [x["hub"] for x in bvp_fwd["trip_com_interleaved_schedule"]]
        self.assertEqual(eu_core_set - set(trip_hubs_fwd), set(), "Forward EUROPE_CORE hubs must never be crowded out!")

        # --- Item 4: Trip.com L1/L2 vs L3 session decoupling & L3 priority order ---
        self.assertTrue(rules_rev.get("trip_com_decouple_l1_l2_from_l3_session"))
        self.assertEqual(rules_rev.get("trip_com_l1_l2_max_continuous_queries_before_l3"), 24)
        self.assertEqual(
            rules_rev.get("l3_priority_order"),
            ["Airline_Direct", "Kiwi_Native_Shortlink", "Trip_Com_Fresh_Or_Cooled_Session"],
        )
        self.assertIn("decouple", rules_rev["note"].lower())
        bo_rev24 = se.build_browser_only_plan(
            origins="EUROPE", destinations="PVG,SHA", departure_date="2027-02-11", departure_date_end="2027-02-13", expand_dest_gateways_opt=True
        )
        self.assertTrue(bo_rev24["stage3_l3_verification"].get("decouple_trip_com_l1_l2_from_l3"))
        self.assertEqual(bo_rev24["stage3_l3_verification"].get("trip_com_l1_l2_max_continuous_queries_before_l3"), 24)
        self.assertEqual(
            bo_rev24["stage3_l3_verification"].get("l3_priority_order"),
            ["Airline_Direct", "Kiwi_Native_Shortlink", "Trip_Com_Fresh_Or_Cooled_Session"],
        )
        self.assertIn("chrome_devtools", bo_rev24["verification_note"])
        self.assertIn("dom_recipe.json", bo_rev24["verification_note"])
        self.assertIn("decoupling", bo_rev24["verification_note"].lower())

        # Critical Regression Guard: Expanding PVG,SHA to 8 gateways (10 origins >= 8) MUST NOT misclassify forward
        # <8-dest searches or Rule A EUROPE sweeps as reverse regional one-way sweeps!
        bo_fwd_south = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="SOUTH_EUROPE",
            departure_date="2027-02-05", return_date="2027-02-12",
            expand_origin_gateways_opt=True,
        )
        self.assertTrue(bo_fwd_south["stage1_explore_radar"]["urls"], "Forward SOUTH_EUROPE RT must keep Explore radar!")
        self.assertEqual(
            {u["kind"] for u in bo_fwd_south["stage1_explore_radar"]["urls"]},
            {"ROUND_TRIP", "OUTBOUND_ONE_WAY"},
        )
        self.assertIn("BCN", bo_fwd_south["query"]["deep_dive_hubs"], "Destinations after MAD must NOT be dropped!")
        self.assertTrue(any(u["kind"] == "ROUND_TRIP" for u in bo_fwd_south["stage2_deep_dive"]["google_flights_browser_urls"]))
        self.assertTrue(all("dcity=sha&" in u["url"] for u in bo_fwd_south["stage2_deep_dive"]["trip_com_browser_urls"] if u["kind"] in ("ROUND_TRIP", "OUTBOUND_ONE_WAY")))
        bo_fwd_eu = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="EUROPE",
            departure_date="2027-02-05", return_date="2027-02-12",
            expand_origin_gateways_opt=True,
        )
        self.assertIn("HKG", bo_fwd_eu["query"]["origins"])
        self.assertEqual(bo_fwd_eu["query"]["origin_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        self.assertTrue(all("dcity=sha&" in u["url"] for u in bo_fwd_eu["stage2_deep_dive"]["trip_com_browser_urls"] if u["kind"] in ("ROUND_TRIP", "OUTBOUND_ONE_WAY")))
        # Also verify /m/06wjf (Shanghai metro Freebase MID) stayed intact on Google Flights URLs despite 10 expanded origins!
        gf_eu0_tfs = urllib.parse.parse_qs(urllib.parse.urlparse(bo_fwd_eu["stage2_deep_dive"]["google_flights_browser_urls"][0]["url"]).query)["tfs"][0]
        gf_eu0_raw = base64.urlsafe_b64decode(gf_eu0_tfs + "=" * (-len(gf_eu0_tfs) % 4))
        self.assertIn(b"/m/06wjf", gf_eu0_raw)
        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-fwd-rt")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}):
            res_fwd_rt2 = se.search_multi_airport(
                "PVG,SHA", "MAD,BCN", "2027-02-05", return_date="2027-02-12",
                open_jaw=True, expand_origin_gateways_opt=True, providers="kiwi",
            )
        bvp_fwd_rt2 = res_fwd_rt2["browser_verification_plan"]
        self.assertEqual({e["kind"] for e in bvp_fwd_rt2["google_explore_radar"]}, {"ROUND_TRIP", "OUTBOUND_ONE_WAY"})
        self.assertTrue(any("BCN" in u["route"] for u in bvp_fwd_rt2["google_flights_browser_urls"]), "BCN must not be dropped!")
        self.assertTrue(any(u["kind"] == "ROUND_TRIP" for u in bvp_fwd_rt2["google_flights_browser_urls"]))
        self.assertTrue(all("dcity=sha&" in r["trip_com_url"] for r in bvp_fwd_rt2["trip_com_interleaved_schedule"]))

        # --- Item 6a: Short-window (2-4d) pre-encoded google_flights_urls_by_date ---
        self.assertEqual(rules_rev.get("gf_short_window_preencoded_all_dates_max_days"), 4)
        for batch in bvp_rev["google_flights_batches"]:
            by_dt = batch.get("google_flights_urls_by_date")
            self.assertIsInstance(by_dt, dict, "3-day window batch MUST include google_flights_urls_by_date")
            self.assertEqual(sorted(by_dt.keys()), ["2027-02-11", "2027-02-12", "2027-02-13"])
            for d_k, u_v in by_dt.items():
                self.assertIn("tfs=", u_v)
                self.assertIn("tfu=EgoIABABGAAgAigB", u_v)
                # Ensure each date URL actually differs (distinct encoded date in tfs=)
            self.assertEqual(len(set(by_dt.values())), 3, "Each date in google_flights_urls_by_date must encode its own date!")
        for batch_f in bvp_fwd["google_flights_batches"]:
            by_dt_f = batch_f.get("google_flights_urls_by_date")
            self.assertEqual(sorted((by_dt_f or {}).keys()), ["2027-02-05", "2027-02-06", "2027-02-07"])
        # Single-day and long (>4d) windows must NOT bloat batches with google_flights_urls_by_date
        bvp_1d = se.build_browser_verification_plan(
            origins=["BCN", "MAD"], destinations=["PVG", "SHA"], departure_date="2027-02-12", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertNotIn("google_flights_urls_by_date", bvp_1d["google_flights_batches"][0])
        bvp_7d = se.build_browser_verification_plan(
            origins=["BCN", "MAD"], destinations=["PVG", "SHA"], departure_date="2027-02-11", departure_date_end="2027-02-17", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertNotIn("google_flights_urls_by_date", bvp_7d["google_flights_batches"][0])
        # Round-trip short windows: 2 dep x 2 ret -> 4 keys; 1 dep x 3 ret -> 3 keys; 3 dep x 1 ret -> 3 keys
        bvp_rt22 = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=["MAD", "BCN"],
            departure_date="2027-02-05", departure_date_end="2027-02-06",
            return_date="2027-02-12", return_date_end="2027-02-13",
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertEqual(
            sorted((bvp_rt22["google_flights_batches"][0].get("google_flights_urls_by_date") or {}).keys()),
            ["2027-02-05..2027-02-12", "2027-02-05..2027-02-13", "2027-02-06..2027-02-12", "2027-02-06..2027-02-13"],
        )
        bvp_rt13 = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=["MAD", "BCN"],
            departure_date="2027-02-05", return_date="2027-02-11", return_date_end="2027-02-13",
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertEqual(
            sorted((bvp_rt13["google_flights_batches"][0].get("google_flights_urls_by_date") or {}).keys()),
            ["2027-02-05..2027-02-11", "2027-02-05..2027-02-12", "2027-02-05..2027-02-13"],
        )
        bvp_rt31 = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=["MAD", "BCN"],
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date="2027-02-13",
            cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertEqual(
            sorted((bvp_rt31["google_flights_batches"][0].get("google_flights_urls_by_date") or {}).keys()),
            ["2027-02-05", "2027-02-06", "2027-02-07"],
        )

        # --- Item 7 (v1.2.2): External real Chrome ONLY (chrome_devtools MCP + list_pages + Allow + dom_recipe.json, NO webview_browser fallback) ---
        for pg_txt in (bvp_rev["preflight_gate"], bo_rev24["preflight_gate"]):
            self.assertIn("Chrome DevTools MCP", pg_txt)
            self.assertIn("dom_recipe.json", pg_txt)
            self.assertIn("Allow", pg_txt)
            self.assertIn("list_pages", pg_txt)
            self.assertIn("HARD PAUSE", pg_txt)
        drv_modes = rules_rev.get("browser_driver_modes") or {}
        self.assertIn("external_chrome_devtools", drv_modes)
        self.assertEqual(rules_rev.get("primary_browser_driver"), "external_chrome_devtools")
        self.assertTrue(rules_rev.get("forbid_webview_browser_fallback"))
        self.assertTrue(rules_rev.get("pause_on_chrome_devtools_unavailable"))

        # --- Item 5a: PVG/SHA extended gateways (HKG/ICN/XMN/CAN + PEK/PKX/HGH/NKG) + HSR-only feeder skip ---
        _, added_pvg = se.expand_origin_gateways(["PVG", "SHA"])
        self.assertEqual(added_pvg, ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        rev_gw_calls: list[tuple[str, str, str]] = []

        def _fake_kiwi_rev24(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            rev_gw_calls.append((origin, destination, departure_date))
            its: list[dict[str, Any]] = []
            if origin == "Europe" and destination == "PEK" and departure_date == "2027-02-12":
                its = [_mk_seg_it("t5-pek", [{"operating_flight_no": "T5607", "dep_iata": "IST", "arr_iata": "PEK", "dep_local": "2027-02-12T07:20:00", "arr_local": "2027-02-13T05:05:00"}], "2236", ps="SINGLE")]
            elif origin == "Europe" and destination == "HGH" and departure_date == "2027-02-11":
                its = [_mk_seg_it("jd-hgh", [{"operating_flight_no": "JD430", "dep_iata": "MAD", "arr_iata": "HGH", "dep_local": "2027-02-11T12:00:00", "arr_local": "2027-02-12T06:00:00"}], "2600", ps="SINGLE")]
            elif origin == "Europe" and destination == "NKG" and departure_date == "2027-02-13":
                # Lands at 08:30 on Feb 14 -> only 90m before 10:00 cutoff, cannot make 60m HSR + 180m buffer -> infeasible!
                its = [_mk_seg_it("no-nkg-late", [{"operating_flight_no": "NO976", "dep_iata": "MXP", "arr_iata": "NKG", "dep_local": "2027-02-13T12:00:00", "arr_local": "2027-02-14T08:30:00"}], "2500", ps="SINGLE")]
            elif origin == "Europe" and destination == "HKG" and departure_date == "2027-02-11":
                its = [_mk_seg_it("cx-hkg", [{"operating_flight_no": "CX252", "dep_iata": "LHR", "arr_iata": "HKG", "dep_local": "2027-02-11T12:00:00", "arr_local": "2027-02-12T08:00:00"}], "2700", ps="SINGLE")]
            elif origin == "HKG" and destination == "Shanghai" and departure_date == "2027-02-12":
                its = [_mk_seg_it("mu-hkg-sha", [{"operating_flight_no": "MU726", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-12T15:00:00", "arr_local": "2027-02-12T17:30:00"}], "900", ps="SINGLE")]
            elif origin == "PEK" and destination == "Shanghai" and departure_date == "2027-02-13":
                # Air feeder ¥980 vs Beijing-Shanghai HSR ¥553 -> HSR ¥553 should win!
                its = [_mk_seg_it("ca-pek-sha", [{"operating_flight_no": "CA1527", "dep_iata": "PEK", "arr_iata": "SHA", "dep_local": "2027-02-13T10:00:00", "arr_local": "2027-02-13T12:15:00"}], "980", ps="SINGLE")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rev24")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_rev24):
            res_r24 = se.search_multi_airport(
                "EUROPE", "PVG,SHA", "2027-02-11",
                departure_date_end="2027-02-13",
                expand_dest_gateways_opt=True,
                arrive_before_local="2027-02-14T10:00:00",
                arrive_before_tz="Asia/Shanghai",
                providers="kiwi", max_concurrency=4,
            )
        self.assertEqual(res_r24["query"]["dest_gateways_added"], ["HKG", "ICN", "XMN", "CAN", "PEK", "PKX", "HGH", "NKG"])
        # HSR-only hubs HGH & NKG MUST NOT waste Kiwi air-feeder calls to Shanghai!
        hsr_air_feeder_calls = [c for c in rev_gw_calls if c[0] in ("HGH", "NKG") and c[1] == "Shanghai"]
        self.assertEqual(hsr_air_feeder_calls, [], f"HGH/NKG must NOT run air GATEWAY_FEEDER calls: {hsr_air_feeder_calls}")
        gw_r24 = {g["gateway"]: g for g in res_r24["nearby_gateway_summary"]}
        self.assertTrue(gw_r24["HGH"]["connection_feasible"])
        self.assertEqual(gw_r24["HGH"]["combined_flight_est_cny"], 2673.0)  # 2600 + 73 HSR
        self.assertEqual(gw_r24["HGH"]["feeder_best"].get("mode"), "HSR")
        self.assertFalse(gw_r24["NKG"]["connection_feasible"], "NKG landing 08:30 cannot reach Shanghai by 10:00 via HSR+buffer!")
        self.assertTrue(gw_r24["PEK"]["connection_feasible"])
        self.assertEqual(gw_r24["PEK"]["combined_flight_est_cny"], 2789.0)  # 2236 + 553 HSR beats 2236 + 980 air!
        self.assertEqual(gw_r24["PEK"]["feeder_best"].get("mode"), "HSR")
        # Cheapest feasible gateway (HGH ¥2673) must be sorted first, infeasible NKG sorted last!
        self.assertEqual(res_r24["nearby_gateway_summary"][0]["gateway"], "HGH")
        self.assertEqual(res_r24["nearby_gateway_summary"][-1]["gateway"], "NKG")

        # Forward symmetry: PVG,SHA -> EUROPE --expand-origin-gateways skips HGH/NKG air feeders and uses HSR!
        fwd_gw_calls24: list[tuple[str, str, str]] = []

        def _fake_kiwi_fwd24(origin: str, destination: str, departure_date: str, **kw: Any) -> dict[str, Any]:
            fwd_gw_calls24.append((origin, destination, departure_date))
            if origin == "HGH" and destination == "Europe" and departure_date == "2027-02-05":
                return {"provider": "Kiwi", "status": "PRICED", "itineraries": [_mk_seg_it("jd-fwd-hgh", [{"operating_flight_no": "JD429", "dep_iata": "HGH", "arr_iata": "MAD", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T20:00:00"}], "2500", ps="SINGLE")], "manual_url": "https://kiwi.com/f"}
            return {"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/f"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-rev24f")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_fwd24):
            res_f24 = se.search_multi_airport(
                "PVG,SHA", "EUROPE", "2027-02-05", departure_date_end="2027-02-06",
                expand_origin_gateways_opt=True, providers="kiwi", max_concurrency=4,
            )
        self.assertEqual([c for c in fwd_gw_calls24 if c[0] == "Shanghai" and c[1] in ("HGH", "NKG")], [])
        gw_f24 = {g["gateway"]: g for g in res_f24["nearby_gateway_summary"]}
        self.assertEqual(gw_f24["HGH"]["direction"], "ORIGIN")
        self.assertTrue(gw_f24["HGH"]["connection_feasible"])
        self.assertEqual(gw_f24["HGH"]["feeder_best"].get("mode"), "HSR")
        self.assertEqual(gw_f24["HGH"]["combined_flight_est_cny"], 2573.0)

        # --- Items 5b + 6b + 6c: merge-quotes gateway dedup merge, NON_UNIT_PLANNED warning, and run_utc refresh ---
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base24 = root / "base24.json"
            extra24 = root / "extra24.json"
            merged24 = root / "merged24.json"
            merged24_keep = root / "merged24_keep.json"
            old_dt = datetime.now(timezone.utc) - timedelta(hours=5)
            old_ts = old_dt.isoformat(timespec="seconds")
            old_ts_p8 = old_dt.astimezone(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
            base24.write_text(json.dumps({
                "run_utc": old_ts,
                "itineraries": [
                    _mk_seg_it("b-1", [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00"}], "3425", ps="SINGLE")
                ],
                "coverage": [{"unit_key": "k-bud", "source": "Kiwi", "planned": 1, "attempted": 1, "status": "PRICED"}],
                "nearby_gateway_summary": [
                    # Duplicate HKG in base + directionless ICN + complete infeasible NKG (must NOT be clobbered by comb=None!)
                    {"gateway": "HKG", "direction": "DEST", "combined_flight_est_cny": 3600.0, "connection_feasible": True, "long_haul_best": {"origin": "LHR", "dest": "HKG", "approx_cny": 2700.0}, "feeder_best": {"origin": "HKG", "dest": "PVG", "approx_cny": 900.0}},
                    {"gateway": "HKG", "direction": "DEST", "combined_flight_est_cny": 3999.0, "connection_feasible": True, "long_haul_best": {"origin": "LHR", "dest": "HKG", "approx_cny": 2999.0}, "feeder_best": {"origin": "HKG", "dest": "PVG", "approx_cny": 1000.0}},
                    {"gateway": "CAN", "direction": "DEST", "combined_flight_est_cny": 3490.0, "connection_feasible": True, "long_haul_best": {"origin": "ATH", "dest": "CAN", "approx_cny": 2426.0}, "feeder_best": {"origin": "CAN", "dest": "SHA", "approx_cny": 1064.0}},
                    {"gateway": "NKG", "direction": "DEST", "combined_flight_est_cny": 2635.0, "connection_feasible": False, "long_haul_best": {"origin": "MXP", "dest": "NKG", "approx_cny": 2500.0}, "feeder_best": {"origin": "NKG", "dest": "SHA", "approx_cny": 135.0, "mode": "HSR"}},
                    {"gateway": "ICN", "combined_flight_est_cny": 3800.0, "connection_feasible": True, "long_haul_best": {"origin": "FRA", "dest": "ICN", "approx_cny": 2900.0}, "feeder_best": {"origin": "ICN", "dest": "PVG", "approx_cny": 900.0}},
                    {"gateway": "XMN", "direction": "DEST", "combined_flight_est_cny": None, "connection_feasible": None, "long_haul_best": {"origin": "AMS", "dest": "XMN", "approx_cny": 2900.0}, "feeder_best": None},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            extra24.write_text(json.dumps({
                "itineraries": [],
                "coverage": [
                    {"unit_key": "trip-agg-bad", "source": "Trip.com", "planned": 72, "attempted": 72, "status": "PRICED"},
                    {"unit_key": "gf-ok-1", "source": "Google_Flights", "planned": 1, "attempted": 1, "status": "PRICED"},
                    {"unit_key": "gf-ok-float", "source": "Google_Flights", "planned": 1.0, "attempted": 1, "status": "PRICED"},
                ],
                "nearby_gateway_summary": [
                    # Better CAN -> should replace base CAN (3490 -> 3100)
                    {"gateway": "CAN", "direction": "DEST", "combined_flight_est_cny": 3100.0, "connection_feasible": True, "long_haul_best": {"origin": "MXP", "dest": "CAN", "approx_cny": 2200.0}, "feeder_best": {"origin": "CAN", "dest": "SHA", "approx_cny": 900.0}},
                    # Worse HKG -> must NOT clobber base HKG (3600)
                    {"gateway": "HKG", "direction": "DEST", "combined_flight_est_cny": 4100.0, "connection_feasible": True, "long_haul_best": {"origin": "ATH", "dest": "HKG", "approx_cny": 2700.0}, "feeder_best": {"origin": "HKG", "dest": "PVG", "approx_cny": 1400.0}},
                    # Incomplete NKG (comb=None) MUST NOT clobber complete infeasible NKG (2635.0)!
                    {"gateway": "NKG", "direction": "DEST", "combined_flight_est_cny": None, "connection_feasible": None, "long_haul_best": None, "feeder_best": {"origin": "NKG", "dest": "SHA", "approx_cny": 135.0}},
                    # Directionless ICN upgraded to ORIGIN + separate DEST ICN must BOTH survive without clobbering!
                    {"gateway": "ICN", "direction": "ORIGIN", "combined_flight_est_cny": 3300.0, "connection_feasible": True, "long_haul_best": {"origin": "ICN", "dest": "FRA", "approx_cny": 2400.0}, "feeder_best": {"origin": "PVG", "dest": "ICN", "approx_cny": 900.0}},
                    {"gateway": "ICN", "direction": "DEST", "combined_flight_est_cny": 3500.0, "connection_feasible": True, "long_haul_best": {"origin": "FRA", "dest": "ICN", "approx_cny": 2600.0}, "feeder_best": {"origin": "ICN", "dest": "PVG", "approx_cny": 900.0}},
                    # Cheaper long_haul_best-only XMN (2400) MUST replace pricier long_haul_best-only XMN (2900)!
                    {"gateway": "XMN", "direction": "DEST", "combined_flight_est_cny": None, "connection_feasible": None, "long_haul_best": {"origin": "AMS", "dest": "XMN", "approx_cny": 2400.0}, "feeder_best": None},
                    # Brand-new PEK & HGH -> MUST be appended (not dropped!)
                    {"gateway": "PEK", "direction": "DEST", "combined_flight_est_cny": 2789.0, "connection_feasible": True, "long_haul_best": {"origin": "IST", "dest": "PEK", "approx_cny": 2236.0}, "feeder_best": {"origin": "PEK", "dest": "SHA", "approx_cny": 553.0, "mode": "HSR"}},
                    {"gateway": "HGH", "direction": "DEST", "combined_flight_est_cny": 2673.0, "connection_feasible": True, "long_haul_best": {"origin": "MAD", "dest": "HGH", "approx_cny": 2600.0}, "feeder_best": {"origin": "HGH", "dest": "SHA", "approx_cny": 73.0, "mode": "HSR"}},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            mq24 = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                 "--base", str(base24), "--extra", str(extra24), "--output", str(merged24)],
                text=True, encoding="utf-8",
            ))
            # 6b: NON_UNIT_PLANNED warning emitted for planned=72, NOT for planned=1 or 1.0
            self.assertTrue(any("NON_UNIT_PLANNED(72)" in w for w in (mq24.get("schema_warnings") or [])), mq24)
            self.assertFalse(any("gf-ok-1" in w or "gf-ok-float" in w for w in (mq24.get("schema_warnings") or [])), mq24)
            m24_obj = json.loads(merged24.read_text(encoding="utf-8"))
            # 6c: run_utc auto-refreshed when --extra is merged
            self.assertGreater(m24_obj["run_utc"], old_ts, "merge-quotes with --extra must refresh stale base run_utc!")
            # 5b: Deduped & merged cleanly (HGH cheapest first, NKG not clobbered, ICN ORIGIN & DEST both kept, XMN updated to 2400)
            gw_m24_pairs = {(g["gateway"], g.get("direction", "")): g for g in m24_obj["nearby_gateway_summary"]}
            self.assertEqual(len(m24_obj["nearby_gateway_summary"]), 8, m24_obj["nearby_gateway_summary"])
            self.assertEqual(m24_obj["nearby_gateway_summary"][0]["gateway"], "HGH")
            self.assertEqual(gw_m24_pairs[("CAN", "DEST")]["combined_flight_est_cny"], 3100.0)
            self.assertEqual(gw_m24_pairs[("HKG", "DEST")]["combined_flight_est_cny"], 3600.0)
            self.assertEqual(gw_m24_pairs[("PEK", "DEST")]["combined_flight_est_cny"], 2789.0)
            self.assertEqual(gw_m24_pairs[("HGH", "DEST")]["combined_flight_est_cny"], 2673.0)
            self.assertEqual(gw_m24_pairs[("NKG", "DEST")]["combined_flight_est_cny"], 2635.0)
            self.assertEqual(gw_m24_pairs[("ICN", "ORIGIN")]["combined_flight_est_cny"], 3300.0)
            self.assertEqual(gw_m24_pairs[("ICN", "DEST")]["combined_flight_est_cny"], 3500.0)
            self.assertEqual(gw_m24_pairs[("XMN", "DEST")]["long_haul_best"]["approx_cny"], 2400.0)

            # Verify --keep-base-timestamp preserves base run_utc when requested, AND +08:00 older base is still refreshed!
            subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                 "--base", str(base24), "--extra", str(extra24), "--keep-base-timestamp", "--output", str(merged24_keep)],
                text=True, encoding="utf-8",
            )
            self.assertEqual(json.loads(merged24_keep.read_text(encoding="utf-8"))["run_utc"], old_ts)
            base24_tz = root / "base24_tz.json"
            merged24_tz = root / "merged24_tz.json"
            base24_tz.write_text(json.dumps({"run_utc": old_ts_p8, "itineraries": [], "coverage": []}), encoding="utf-8")
            subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                 "--base", str(base24_tz), "--extra", str(extra24), "--output", str(merged24_tz)],
                text=True, encoding="utf-8",
            )
            self.assertNotEqual(json.loads(merged24_tz.read_text(encoding="utf-8"))["run_utc"], old_ts_p8)

            # Verify sidecar-template prompt reflects Item 4 & Item 7 (webview_browser + BROWSER_HOST_FACTS + L1/L2 vs L3 decoupling)
            ws_sc = root / "ws_sc"
            cfg_sc = root / "cfg_sc.yaml"
            cfg_sc.write_text(
                "task_key: rev24-sc\nroute_label: Europe-Shanghai-SC\nmode: MONITOR\ntrip_type: ONE_WAY\n"
                "rank_mode: ITINERARY_TOP5\nbaggage: NONE\nvisa_policy: ANNOTATE_ONLY\ncurrency: CNY\n"
                "legs:\n  - origin: EUROPE\n    destination: PVG,SHA\n"
                "    departure_windows:\n      - start: '2027-02-11T00:00:00'\n        end: '2027-02-14T00:00:00'\n        tz: LOCAL\n",
                encoding="utf-8",
            )
            env_sc = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(ws_sc))
            subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "init", "rev24-sc", "--config", str(cfg_sc)],
                text=True, encoding="utf-8", env=env_sc,
            )
            sc_out = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "sidecar-template", "rev24-sc"],
                text=True, encoding="utf-8", env=env_sc,
            ))
            sc_prompt = str((sc_out.get("args") or [""])[-1])
            self.assertIn("chrome_devtools", sc_prompt)
            self.assertIn("dom_recipe.json", sc_prompt)
            self.assertIn("Allow", sc_prompt)
            self.assertIn("解耦", sc_prompt)

            # Verify ZH & EN (zero CJK!) query + Excel + HTML render all 8 gateways + HSR tag cleanly!
            cfg24 = root / "cfg24.yaml"
            cfg24.write_text(
                "task_key: rev24-test\nroute_label: Europe-Shanghai-Rev24\nmode: QUERY\ntrip_type: ONE_WAY\n"
                "rank_mode: ITINERARY_TOP5\nbaggage: NONE\nvisa_policy: ANNOTATE_ONLY\n"
                "user_visas:\n  passport: CN\n  held: [SCHENGEN]\n  unsupported: []\ncurrency: CNY\n"
                "legs:\n  - origin: EUROPE\n    destination: PVG,SHA\n"
                "    departure_windows:\n      - start: '2027-02-11T00:00:00'\n        end: '2027-02-14T00:00:00'\n        tz: LOCAL\n",
                encoding="utf-8",
            )
            pay24 = root / "pay24.json"
            pay24.write_text(json.dumps({
                "run_utc": "2026-12-23T06:00:00+00:00",
                "nearby_gateway_summary": [
                    {"gateway": g, "direction": "DEST", "combined_flight_est_cny": 2600.0 + i * 100, "connection_feasible": True,
                     "long_haul_best": {"origin": "IST", "dest": g, "approx_cny": 2500.0 + i * 50},
                     "feeder_best": {"origin": g, "dest": "SHA", "approx_cny": 100.0 + i * 50, "mode": "HSR" if g in ("HGH", "NKG", "PEK") else "FLIGHT"}}
                    for i, g in enumerate(["HGH", "PEK", "NKG", "CAN", "HKG", "ICN", "XMN", "PKX"])
                ],
                "itineraries": [_mk_seg_it("b-1", [{"operating_flight_no": "FM870", "dep_iata": "BUD", "arr_iata": "PVG", "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00"}], "3425", ps="SINGLE")],
                "coverage": [{"unit_key": "k24", "source": "Kiwi", "planned": 1, "attempted": 1, "status": "PRICED"}],
            }, ensure_ascii=False), encoding="utf-8")
            fx24 = root / "fx24.json"
            fx24.write_text(json.dumps({"CNY": cny_identity_rate("2026-12-23T06:00:00+00:00").to_dict()}, ensure_ascii=False), encoding="utf-8")
            out24_zh = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg24), "--input", str(pay24),
                 "--offline-fx", str(fx24), "--export-excel-dir", str(root / "zh"), "--export-html-dir", str(root / "zh"), "--lang", "zh"],
                text=True, encoding="utf-8",
            )
            self.assertIn("PKX", out24_zh, "All 8 gateways must appear in ZH brief (not truncated at 6)!")
            self.assertIn("高铁", out24_zh)
            out24_en = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg24), "--input", str(pay24),
                 "--offline-fx", str(fx24), "--export-excel-dir", str(root / "en"), "--export-html-dir", str(root / "en"), "--lang", "en"],
                text=True, encoding="utf-8",
            )
            self.assertIn("PKX", out24_en, "All 8 gateways must appear in EN brief!")
            self.assertIn("HSR", out24_en)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", out24_en), f"EN brief leaked CJK: {out24_en}")
            en_html24 = next((root / "en").glob("*.html")).read_text(encoding="utf-8")
            self.assertIn("PKX", en_html24)
            self.assertIn("HSR", en_html24)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", en_html24), "EN HTML leaked CJK!")
            en_wb24 = load_workbook(next((root / "en").glob("*.xlsx")), read_only=True, data_only=True)
            ov24_en = " ".join(str(c) for r in en_wb24["Overview"].iter_rows(values_only=True) for c in r if c is not None)
            en_wb24.close()
            self.assertIn("PKX", ov24_en)
            self.assertIn("HSR", ov24_en)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", ov24_en), "EN Excel leaked CJK!")

    def test_v1_rev25_kiwi_stateless_transport_retry_longest_trunk_and_l3_waf_guards(self) -> None:
        """Verify Rev 25 (P0-1, P0-3, P1-6):
        - P0-1a: Kiwi stateless MCP session skips repeated per-call initialize (with 400/404 fallback) & reports kiwi_session_mode;
        - P0-1b: Kiwi retries at most once on pure transport-layer transient errors (SSLEOFError / WinError 10054 / TimeoutError / URLError), NEVER on 403/429/CAPTCHA;
        - P0-3: _extract_hub_trunk_map identifies the longest/intercontinental trunk segment (e.g. CX297 890m instead of short CX369/CX327 160m feeders) symmetrically;
        - P1-6: Airline Direct L3 anti-WAF interleaving/cooldown (>=10s) & CN login-wall -> Global POS fallback across BVP, Rule A, and sidecar-template."""
        import http.client
        import ssl
        import urllib.error
        from unittest import mock
        import search_engine as se

        cli_path = SCRIPTS_DIR / "flight_cli.py"
        sample_kiwi_body = json.dumps({
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "content": [{
                    "type": "text",
                    "text": json.dumps({
                        "currency": "CNY",
                        "itineraries": [{
                            "price": 2478,
                            "bookingUrl": "https://kiwi.com/u/rev25",
                            "outbound": {
                                "segments": [
                                    {"from": "PVG", "to": "HKG", "carrier": "CX", "flightNumber": "369",
                                     "departureTime": "2027-02-07T17:30:00", "arrivalTime": "2027-02-07T20:35:00", "durationSeconds": 11100},
                                    {"from": "HKG", "to": "MAD", "carrier": "CX", "flightNumber": "297",
                                     "departureTime": "2027-02-08T12:40:00", "arrivalTime": "2027-02-08T20:30:00", "durationSeconds": 53400},
                                ],
                            },
                        }],
                    }),
                }],
            },
        }).encode("utf-8")

        # --- P0-1a: Stateless Kiwi MCP sweep calls initialize ONCE (not 5x!) and reports kiwi_session_mode='stateless' ---
        http_methods: list[tuple[str, str]] = []

        def _fake_stateless_http(url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
                                 data: bytes | None = None, timeout: float = 15.0,
                                 want_response_headers: bool = False, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            rpc = json.loads((data or b"{}").decode("utf-8"))
            m_name = str(rpc.get("method") or "")
            sid_hdr = str((headers or {}).get("Mcp-Session-Id") or "")
            http_methods.append((m_name, sid_hdr))
            if m_name == "initialize":
                return 200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {}  # HTTP 200 with NO mcp-session-id!
            return 200, sample_kiwi_body, {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_stateless_http):
            res_sl = se.search_multi_airport("PVG,SHA", "MAD,BCN", "2027-02-07", providers="kiwi", max_concurrency=2)
        init_calls = [m for m in http_methods if m[0] == "initialize"]
        tool_calls = [m for m in http_methods if m[0] == "tools/call"]
        self.assertEqual(len(init_calls), 1, f"Stateless Kiwi sweep MUST call initialize only ONCE, got {len(init_calls)}!")
        self.assertEqual(len(tool_calls), 4)
        self.assertTrue(all(sid == "" for _, sid in tool_calls))
        self.assertEqual(res_sl["concurrency"].get("kiwi_session_mode"), "stateless")
        self.assertFalse(res_sl["concurrency"].get("shared_kiwi_session"))

        # Verify shared & per_call session modes too
        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-shared-25")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}):
            res_sh = se.search_multi_airport("PVG", "MAD", "2027-02-07", providers="kiwi")
        self.assertEqual(res_sh["concurrency"].get("kiwi_session_mode"), "shared")
        self.assertTrue(res_sh["concurrency"].get("shared_kiwi_session"))

        with mock.patch.object(se, "_init_kiwi_session", side_effect=RuntimeError("init down")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}):
            res_pc = se.search_multi_airport("PVG", "MAD", "2027-02-07", providers="kiwi")
        self.assertEqual(res_pc["concurrency"].get("kiwi_session_mode"), "per_call")
        self.assertFalse(res_pc["concurrency"].get("shared_kiwi_session"))

        # Stateless fallback when tools/call unexpectedly returns 400 (missing session) -> re-init & retry once with new sid!
        fb_seq: list[tuple[str, str]] = []

        def _fake_fb_recover(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            rpc = json.loads((data or b"{}").decode("utf-8"))
            m_name = str(rpc.get("method") or "")
            sid_hdr = str((headers or {}).get("Mcp-Session-Id") or "")
            fb_seq.append((m_name, sid_hdr))
            if m_name == "tools/call" and not sid_hdr:
                return 400, b'{"error":"missing session"}', {}
            if m_name == "initialize":
                return 200, b"{}", {"mcp-session-id": "sid-fallback-25"}
            return 200, sample_kiwi_body, {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_fb_recover):
            r_fb = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
        self.assertEqual(r_fb["status"], "PRICED")
        self.assertEqual(fb_seq, [("tools/call", ""), ("initialize", ""), ("tools/call", "sid-fallback-25")])

        # Stateless 400 when fallback initialize STILL returns no sid (genuine schema error) -> NO duplicate tools/call, emit drift!
        fb_schema_seq: list[str] = []

        def _fake_fb_schema(url: str, *, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            m_name = str(json.loads((data or b"{}").decode("utf-8")).get("method") or "")
            fb_schema_seq.append(m_name)
            if m_name == "initialize":
                return 200, b"{}", {}
            return 400, b'{"error":"bad arg"}', {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_fb_schema):
            r_fbs = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
        self.assertEqual(r_fbs["status"], "FAILED")
        self.assertIn("upstream_drift_signal", r_fbs)
        self.assertEqual(fb_schema_seq, ["tools/call", "initialize"])

        # Fallback re-init returning 429 immediately returns BLOCKED_BY_CAPTCHA without retrying tools/call
        fb_429_seq: list[str] = []

        def _fake_fb_429(url: str, *, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            m_name = str(json.loads((data or b"{}").decode("utf-8")).get("method") or "")
            fb_429_seq.append(m_name)
            if m_name == "initialize":
                return 429, b"rate limited", {}
            return 400, b'{"error":"missing session"}', {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_fb_429):
            r_fb429 = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
        self.assertEqual(r_fb429["status"], "RATE_LIMITED")
        self.assertEqual(fb_429_seq, ["tools/call", "initialize"])

        # Shared expired session returning 404 -> re-init -> retry ONCE with refreshed session id
        exp_seq: list[tuple[str, str]] = []

        def _fake_shared_404(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            m_name = str(json.loads((data or b"{}").decode("utf-8")).get("method") or "")
            sid_h = str((headers or {}).get("Mcp-Session-Id") or "")
            exp_seq.append((m_name, sid_h))
            if m_name == "tools/call" and sid_h == "sid-expired":
                return 404, b'{"error":"session expired"}', {}
            if m_name == "initialize":
                return 200, b"{}", {"mcp-session-id": "sid-refreshed"}
            return 200, sample_kiwi_body, {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_shared_404):
            r_exp = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", session_id="sid-expired")
        self.assertEqual(r_exp["status"], "PRICED")
        self.assertEqual(exp_seq, [("tools/call", "sid-expired"), ("initialize", ""), ("tools/call", "sid-refreshed")])

        # Whitespace-only mcp-session-id header MUST strip cleanly to stateless (only 1 initialize, never sends blank header!)
        ws_seq: list[tuple[str, str]] = []

        def _fake_ws_sid_http(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            m_name = str(json.loads((data or b"{}").decode("utf-8")).get("method") or "")
            sid_h = str((headers or {}).get("Mcp-Session-Id") or "")
            ws_seq.append((m_name, sid_h))
            if m_name == "initialize":
                return 200, b"{}", {"mcp-session-id": "   "}
            return 200, sample_kiwi_body, {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_ws_sid_http):
            res_ws = se.search_multi_airport("PVG", "MAD,BCN", "2027-02-07", providers="kiwi", max_concurrency=2)
        self.assertEqual(res_ws["concurrency"].get("kiwi_session_mode"), "stateless")
        self.assertFalse(res_ws["concurrency"].get("shared_kiwi_session"))
        self.assertEqual([m for m, _ in ws_seq if m == "initialize"], ["initialize"])
        self.assertTrue(all(s == "" for m, s in ws_seq if m == "tools/call"))

        # Stateful -> stateless mid-sweep transition: used_pre_sid + 404 + fallback init(200, "") drops stale header & recovers!
        s2sl_seq: list[tuple[str, bool]] = []

        def _fake_s2sl(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            m_name = str(json.loads((data or b"{}").decode("utf-8")).get("method") or "")
            has_sid = "Mcp-Session-Id" in (headers or {})
            s2sl_seq.append((m_name, has_sid))
            if m_name == "tools/call" and has_sid:
                return 404, b'{"error":"session gone"}', {}
            if m_name == "initialize":
                return 200, b"{}", {}
            return 200, sample_kiwi_body, {}

        with mock.patch.object(se, "_http_request", side_effect=_fake_s2sl):
            r_s2sl = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", session_id="sid-old-stateful")
        self.assertEqual(r_s2sl["status"], "PRICED")
        self.assertEqual(s2sl_seq, [("tools/call", True), ("initialize", False), ("tools/call", False)])

        # Probe HTTP 429 seeds circuit breaker (consec_blocked=1) so 2 subsequent blocked calls trip immediately!
        cb_p25 = {"n": 0}

        def _fake_k429_p25(*a: Any, **kw: Any) -> dict[str, Any]:
            cb_p25["n"] += 1
            return {"provider": "Kiwi", "status": "RATE_LIMITED", "itineraries": [], "manual_url": "https://kiwi.com/t", "error": "HTTP 429"}

        with mock.patch.object(se, "_init_kiwi_session", return_value=(429, "")), \
             mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_k429_p25):
            res_cb25 = se.search_multi_airport("PVG", "MAD,BCN,MXP,FCO,CDG", "2027-02-07", providers="kiwi", max_concurrency=1)
        self.assertTrue(res_cb25["concurrency"]["kiwi_circuit_broken"])
        self.assertEqual(cb_p25["n"], 2, f"Probe 429 seeded consec_blocked=1 -> should trip after 2 calls, got {cb_p25['n']}")

        # Non-Kiwi provider sweep reports kiwi_session_mode=None
        with mock.patch.object(se, "search_ryanair_direct", return_value={"provider": "Ryanair", "status": "NO_FARE", "itineraries": [], "calendar": []}):
            res_nokw = se.search_multi_airport("STN", "MAD", "2027-02-07", providers="ryanair")
        self.assertIsNone(res_nokw["concurrency"].get("kiwi_session_mode"))

        # --- P0-1b: Single backoff retry on pure transport-layer transient errors, ZERO retry on 403/429 ---
        for exc_label, exc_obj in [
            ("SSLEOFError", ssl.SSLEOFError(8, "EOF occurred in violation of protocol")),
            ("SSLEOFError(_ssl.c:2403)", ssl.SSLEOFError(8, "EOF occurred in violation of protocol (_ssl.c:2403)")),
            ("SSLEOFError(_ssl.c:403)", ssl.SSLEOFError(8, "EOF occurred in violation of protocol (_ssl.c:403)")),
            ("ConnectionResetError", ConnectionResetError(10054, "WinError 10054")),
            ("ConnectionResetError(:40301)", ConnectionResetError(10054, "Connection reset by peer on :40301")),
            ("ConnectionAbortedError", ConnectionAbortedError(10053, "WinError 10053")),
            ("BrokenPipeError", BrokenPipeError(32, "Broken pipe")),
            ("TimeoutError", TimeoutError("The read operation timed out")),
            ("RemoteDisconnected", http.client.RemoteDisconnected("Remote end closed connection without response")),
            ("IncompleteRead(403B)", http.client.IncompleteRead(b"x", 403)),
            ("URLError(IncompleteRead(403B))", urllib.error.URLError(http.client.IncompleteRead(b"x", 403))),
            ("URLError(SSLEOF)", urllib.error.URLError(ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING"))),
            ("ZH-Win-SSLError(10054)", ssl.SSLError(10054, "远程主机强迫关闭了一个现有的连接")),
            ("URLError(ZH-Win-SSLError(10054))", urllib.error.URLError(ssl.SSLError(10054, "远程主机强迫关闭了一个现有的连接"))),
        ]:
            att = {"n": 0}

            def _flaky_once(url: str, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
                att["n"] += 1
                if att["n"] == 1:
                    raise exc_obj
                return 200, sample_kiwi_body, {}

            with mock.patch.object(se, "_http_request", side_effect=_flaky_once), \
                 mock.patch.object(se.time, "sleep") as m_slp:
                r_ok = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
            self.assertEqual(r_ok["status"], "PRICED", f"{exc_label} must recover on single retry!")
            self.assertEqual(att["n"], 2, f"{exc_label} should attempt exactly 2 times")
            m_slp.assert_called_once()

        # Init also retries once on SSLEOFError
        init_att = {"n": 0}

        def _flaky_init(url: str, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            init_att["n"] += 1
            if init_att["n"] == 1:
                raise ssl.SSLEOFError(8, "EOF")
            return 200, b"{}", {}

        with mock.patch.object(se, "_http_request", side_effect=_flaky_init), \
             mock.patch.object(se.time, "sleep") as m_slp_i:
            st_i25, sid_i25 = se._init_kiwi_session(timeout=5.0)
        self.assertEqual((st_i25, sid_i25), (200, ""))
        self.assertEqual(init_att["n"], 2)
        m_slp_i.assert_called_once()

        # Persistent TimeoutError stops after 1 retry (total 2 attempts, never loops!)
        pers_att = {"n": 0}

        def _always_timeout(url: str, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            pers_att["n"] += 1
            raise TimeoutError("timed out")

        with mock.patch.object(se, "_http_request", side_effect=_always_timeout), \
             mock.patch.object(se.time, "sleep") as m_slp_p:
            r_to = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
        self.assertEqual(r_to["status"], "TIMEOUT_RETRY_EXHAUSTED")
        self.assertEqual(pers_att["n"], 2)
        m_slp_p.assert_called_once()

        # NEVER retry HTTP 403/429, SSL cert verification errors, or CAPTCHA URLError!
        for blk_exc, expect_status in (
            (urllib.error.HTTPError("https://mcp.kiwi.com", 429, "Too Many Requests", {}, None), "RATE_LIMITED"),
            (urllib.error.HTTPError("https://mcp.kiwi.com", 403, "Forbidden", {}, None), "BLOCKED_BY_ACCESS_DENIED"),
            (urllib.error.URLError("HTTP 429 Too Many Requests"), "FAILED"),
            (urllib.error.URLError("HTTP 403"), "FAILED"),
            (urllib.error.URLError("Cloudflare Turnstile CAPTCHA"), "FAILED"),
            (ssl.SSLCertVerificationError(1, "certificate verify failed"), "FAILED"),
            (ssl.SSLError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "FAILED"),
            (urllib.error.URLError(ssl.SSLError(1, "[SSL: CERTIFICATE_VERIFY_FAILED]")), "FAILED"),
        ):
            blk_att = {"n": 0}

            def _raise_blk(url: str, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
                blk_att["n"] += 1
                raise blk_exc

            with mock.patch.object(se, "_http_request", side_effect=_raise_blk), \
                 mock.patch.object(se.time, "sleep") as m_slp_b:
                r_blk = se.search_kiwi_direct("PVG", "MAD", "2027-02-07", skip_init=True)
            self.assertEqual(blk_att["n"], 1, f"{blk_exc!r} MUST NEVER retry!")
            self.assertEqual(r_blk["status"], expect_status, f"Unexpected status for {blk_exc!r}: {r_blk}")
            m_slp_b.assert_not_called()

        # --- P0-3: Longest/intercontinental segment trunk detection (CX369+CX297 and CX327+CX297 share ONE trunk CX297!) ---
        def _mk_seg25(it_id: str, segs: list[dict[str, Any]], price: str) -> dict[str, Any]:
            return {
                "itinerary_id": it_id,
                "purchase_structure": "DIY2",
                "legs": [{"leg_id": "out", "segments": segs}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": price}],
            }

        cx369_dests = ["STN", "EDI", "MAN", "DUB", "OPO"]
        cx327_dests = ["LTN", "OSL", "OTP", "SOF", "VCE"]
        fwd_cx_flood: list[dict[str, Any]] = []
        for idx_c, d_c in enumerate(cx369_dests):
            fwd_cx_flood.append(_mk_seg25(f"cx369-{d_c}", [
                {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-07T17:30:00", "arr_local": "2027-02-07T20:35:00", "duration_min": 185},
                {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00", "duration_min": 890},
                {"operating_flight_no": f"FR{400+idx_c}", "dep_iata": "MAD", "arr_iata": d_c, "dep_local": "2027-02-09T06:25:00", "arr_local": "2027-02-09T08:00:00", "duration_min": 155},
            ], str(2600 + idx_c * 10)))
        for idx_c, d_c in enumerate(cx327_dests):
            # Omit duration_min on CX327 group to also verify exact timestamp+IANA fallback duration calculation!
            fwd_cx_flood.append(_mk_seg25(f"cx327-{d_c}", [
                {"operating_flight_no": "CX327", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T22:30:00", "arr_local": "2027-02-08T01:10:00"},
                {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00"},
                {"operating_flight_no": f"W9{500+idx_c}", "dep_iata": "MAD", "arr_iata": d_c, "dep_local": "2027-02-09T12:40:00", "arr_local": "2027-02-09T14:20:00"},
            ], str(2605 + idx_c * 10)))
        # 5 diverse-trunk non-core hubs ranked BELOW all 10 CX297 feeders -> ALL 5 MUST beat the 4th+ CX297 feeder!
        div5 = [
            ("BER", "HU490", "PEK"), ("ZRH", "CX383", "HKG"), ("BRU", "CX291", "HKG"),
            ("CPH", "SK997", "PEK"), ("HEL", "AY087", "PVG"),
        ]
        for idx_d, (d_h, trk_f, via_h) in enumerate(div5):
            fwd_cx_flood.append(_mk_seg25(f"div-{d_h}", [
                {"operating_flight_no": f"CA{1500+idx_d}", "dep_iata": "SHA", "arr_iata": via_h, "dep_local": "2027-02-07T10:00:00", "arr_local": "2027-02-07T12:30:00", "duration_min": 150},
                {"operating_flight_no": trk_f, "dep_iata": via_h, "arr_iata": d_h, "dep_local": "2027-02-07T15:00:00", "arr_local": "2027-02-07T21:00:00", "duration_min": 660},
            ], str(2950 + idx_d * 10)))

        bvp_p03 = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=fwd_cx_flood, outbound_oneways=[], inbound_oneways=[],
        )
        trip_p03 = [x["hub"] for x in bvp_p03["trip_com_interleaved_schedule"]]
        self.assertEqual(len(trip_p03), 20)
        self.assertEqual(set(se.REGION_PRESETS["EUROPE_CORE"]) - set(trip_p03), set())
        cx297_all_noncore = set(cx369_dests + cx327_dests)
        cx297_picked = [h for h in trip_p03 if h in cx297_all_noncore]
        self.assertEqual(
            len(cx297_picked), 3,
            f"CX369+CX297 and CX327+CX297 share ONE intercontinental trunk CX297 -> combined cap MUST be 3, got {cx297_picked}!",
        )
        self.assertIn("BER", trip_p03, "Top diverse non-core hub BER must win remaining slot over 4th+ CX297 feeder!")

        # Reverse-direction symmetric P0-3 check: EUROPE->PVG/SHA 3-leg (hub->MAD->HKG[CX296 780m]->PVG/SHA[CX368/CX360 160m])
        rev_cx_flood: list[dict[str, Any]] = []
        for idx_r, o_r in enumerate(cx369_dests):
            rev_cx_flood.append(_mk_seg25(f"rev-cx368-{o_r}", [
                {"operating_flight_no": f"FR{600+idx_r}", "dep_iata": o_r, "arr_iata": "MAD", "duration_min": 155},
                {"operating_flight_no": "CX296", "dep_iata": "MAD", "arr_iata": "HKG", "duration_min": 780},
                {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "duration_min": 165},
            ], str(2550 + idx_r * 10)))
        for idx_r, o_r in enumerate(cx327_dests):
            rev_cx_flood.append(_mk_seg25(f"rev-cx360-{o_r}", [
                {"operating_flight_no": f"W9{700+idx_r}", "dep_iata": o_r, "arr_iata": "MAD", "duration_min": 150},
                {"operating_flight_no": "CX296", "dep_iata": "MAD", "arr_iata": "HKG", "duration_min": 780},
                {"operating_flight_no": "CX360", "dep_iata": "HKG", "arr_iata": "SHA", "duration_min": 160},
            ], str(2555 + idx_r * 10)))
        for idx_d, (o_h, trk_f, via_h) in enumerate(div5):
            rev_cx_flood.append(_mk_seg25(f"rev-div-{o_h}", [
                {"operating_flight_no": trk_f, "dep_iata": o_h, "arr_iata": via_h, "duration_min": 650},
                {"operating_flight_no": f"CA{1600+idx_d}", "dep_iata": via_h, "arr_iata": "PVG", "duration_min": 150},
            ], str(2950 + idx_d * 10)))
        bvp_rev_p03 = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]), destinations=["PVG", "SHA"],
            departure_date="2027-02-11", departure_date_end="2027-02-13", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=rev_cx_flood, outbound_oneways=[], inbound_oneways=[],
        )
        trip_rev_p03 = [x["hub"] for x in bvp_rev_p03["trip_com_interleaved_schedule"]]
        rev_cx296_picked = [h for h in trip_rev_p03 if h in cx297_all_noncore]
        self.assertEqual(
            len(rev_cx296_picked), 3,
            f"Reverse CX296+CX368 and CX296+CX360 share ONE trunk CX296 -> combined cap MUST be 3, got {rev_cx296_picked}!",
        )
        self.assertIn("BER", trip_rev_p03, "Reverse top diverse hub BER must win slot over 4th+ CX296 feeder!")

        # P0-3 edge cases (verified separately under R1 <=20-hub cap: 16 core + 3 capped trunk + 1 diverse = 20):
        # (a) bool duration_min=True MUST NOT score as 1.0 min
        bool_dests = ["EDI", "MAN", "DUB", "HEL", "OSL"]
        edge_bool_p03: list[dict[str, Any]] = [
            _mk_seg25(f"bool-dur-{d_e}", [
                {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "duration_min": 185},
                {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "duration_min": True,
                 "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00"},
                {"operating_flight_no": f"FR{800+idx_e}", "dep_iata": "MAD", "arr_iata": d_e, "duration_min": 155},
            ], str(2500 + idx_e * 10))
            for idx_e, d_e in enumerate(bool_dests)
        ]
        edge_bool_p03.append(_mk_seg25("edge-ber", [
            {"operating_flight_no": "HU490", "dep_iata": "PEK", "arr_iata": "BER", "duration_min": 640},
        ], "2950"))
        bvp_edge_bool = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=edge_bool_p03, outbound_oneways=[], inbound_oneways=[],
        )
        trip_edge_bool = [x["hub"] for x in bvp_edge_bool["trip_com_interleaved_schedule"]]
        self.assertEqual(len([h for h in trip_edge_bool if h in set(bool_dests)]), 3)
        self.assertIn("BER", trip_edge_bool, "BER must win remaining slot once bool-duration trunk is capped at 3!")

        # (b) Partial short-feeder-only duration MUST fall back safely to segs_x[0] (CA907)
        partial_dests = ["SOF", "VCE", "NAP", "OPO", "OTP"]
        edge_part_p03: list[dict[str, Any]] = [
            _mk_seg25(f"part-dur-{d_p}", [
                {"operating_flight_no": "CA907", "dep_iata": "PVG", "arr_iata": "MAD"},
                {"operating_flight_no": f"FR{900+idx_p}", "dep_iata": "MAD", "arr_iata": d_p, "duration_min": 155},
            ], str(2700 + idx_p * 10))
            for idx_p, d_p in enumerate(partial_dests)
        ]
        edge_part_p03.append(_mk_seg25("edge-zrh", [
            {"operating_flight_no": "LX189", "dep_iata": "PVG", "arr_iata": "ZRH", "duration_min": 760},
        ], "2960"))
        bvp_edge_part = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05", departure_date_end="2027-02-07", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=edge_part_p03, outbound_oneways=[], inbound_oneways=[],
        )
        trip_edge_part = [x["hub"] for x in bvp_edge_part["trip_com_interleaved_schedule"]]
        self.assertEqual(len([h for h in trip_edge_part if h in set(partial_dests)]), 3)
        self.assertIn("ZRH", trip_edge_part, "ZRH must win remaining slot once partial-duration trunk is capped at 3!")

        # P0-1c: Lightweight stderr progress emits on >=20-job batches when elapsed >=2.0s (never pollutes stdout!)
        import io
        mono_ticks = iter([100.0] + [105.5] * 60)
        buf_err = io.StringIO()
        buf_out = io.StringIO()
        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}), \
             mock.patch.object(se.time, "monotonic", side_effect=lambda: next(mono_ticks, 106.0)), \
             mock.patch.object(sys, "stderr", buf_err), \
             mock.patch.object(sys, "stdout", buf_out):
            se.search_multi_airport("PVG", ",".join(list(se.REGION_PRESETS["EUROPE"])[:26]), "2027-02-07", providers="kiwi", max_concurrency=2, region_radar=False)
        self.assertEqual(buf_out.getvalue(), "", "Sweep progress MUST NEVER write to stdout!")
        err_txt = buf_err.getvalue()
        self.assertIn("[flight-monitor] sweep progress 25/26", err_txt)
        self.assertIn("[flight-monitor] sweep progress 26/26", err_txt)
        self.assertIn("kiwi_mode=stateless", err_txt)
        self.assertIn("blocked=0", err_txt)

        # --- P1-6: Airline Direct L3 anti-WAF interleaving/cooldown + CN login-wall -> Global POS fallback ---
        rules_25 = bvp_p03["browser_execution_rules"]
        self.assertEqual(rules_25.get("l3_airline_same_domain_cooldown_seconds"), 10)
        self.assertTrue(rules_25.get("l3_interleave_different_airlines"))
        self.assertTrue(rules_25.get("l3_cn_login_wall_fallback_global_pos"))
        self.assertIn("akamai", rules_25["note"].lower())
        self.assertIn("global", rules_25["note"].lower())
        bo_25 = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="EUROPE", departure_date="2027-02-05", departure_date_end="2027-02-07",
        )
        s3_25 = bo_25["stage3_l3_verification"]
        self.assertEqual(s3_25.get("l3_airline_same_domain_cooldown_seconds"), 10)
        self.assertTrue(s3_25.get("l3_interleave_different_airlines"))
        self.assertTrue(s3_25.get("l3_cn_login_wall_fallback_global_pos"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws25 = root / "ws25"
            cfg25 = root / "cfg25.yaml"
            cfg25.write_text(
                "task_key: rev25-sc\nroute_label: Shanghai-Europe-25\nmode: MONITOR\ntrip_type: ONE_WAY\n"
                "rank_mode: ITINERARY_TOP5\nbaggage: NONE\nvisa_policy: ANNOTATE_ONLY\ncurrency: CNY\n"
                "legs:\n  - origin: PVG,SHA\n    destination: EUROPE\n"
                "    departure_windows:\n      - start: '2027-02-05T00:00:00'\n        end: '2027-02-08T00:00:00'\n        tz: Asia/Shanghai\n",
                encoding="utf-8",
            )
            env25 = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(ws25))
            subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "init", "rev25-sc", "--config", str(cfg25)],
                text=True, encoding="utf-8", env=env25,
            )
            sc25 = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "sidecar-template", "rev25-sc"],
                text=True, encoding="utf-8", env=env25,
            ))
            sc25_prompt = str((sc25.get("args") or [""])[-1])
            self.assertIn("Akamai", sc25_prompt)
            self.assertIn("国际站", sc25_prompt)

    def test_v1_rev26_split_pane_html_workbench(self) -> None:
        """Verify Rev 26 Master-Detail Split-Pane HTML Workbench:
        - Strict offline CSP & zero external CDN;
        - Hero arrival cutoff, dynamic departure-date strip, multi-board tabs incl. All Searched (search_archive);
        - Exact cutoff buffer minutes, cross-month day offset (+1 across Jan 31 -> Feb 1), round-trip/open-jaw 2-leg timeline;
        - Deep-teal boarding pass + flight/layover meter + 3-way compare + filter/trend/mobile dialogs;
        - Strict EN zero-CJK purity & ZH localization + XSS JSON escaping."""
        import re
        import yaml
        from html_exporter import _day_offset, _parse_archive_schedule

        cli_path = SCRIPTS_DIR / "flight_cli.py"
        # Cross-month & cross-year day offset must NEVER go negative (Jan 31 -> Feb 1 = +1, Dec 31 -> Jan 2 = +2)
        self.assertEqual(_day_offset("2027-01-31 22:15", "2027-02-01 09:30"), 1)
        self.assertEqual(_day_offset("2026-12-31 23:00", "2027-01-02 06:10"), 2)
        # Archive schedule parser handles BOTH raw search format AND real EVAL|* format (【...】, →, 航程, ↳, [L3+], Oct->Jan rollover)
        parsed_segs = _parse_archive_schedule(
            "EY188 ATH 12-31 22:00 -> AUH 01-01 04:25 (4h25m) | [Layover AUH 2h15m] | EY866 AUH 01-01 06:40 -> PVG 01-01 18:40 (8h00m)",
            "2026-12-31T22:00:00", "2027-01-01T18:40:00", is_en=True,
        )
        self.assertEqual(len(parsed_segs), 2)
        self.assertEqual(parsed_segs[0]["dep_local"], "2026-12-31 22:00")
        self.assertEqual(parsed_segs[0]["arr_local"], "2027-01-01 04:25")
        self.assertEqual(parsed_segs[0]["dur_min"], 265)
        self.assertEqual(parsed_segs[0]["layover_min"], 135)
        self.assertEqual(parsed_segs[1]["arr_local"], "2027-01-01 18:40")

        eval_segs_en = _parse_archive_schedule(
            "[L1] 【单一联程票(1张票·含2段)】EY188 ATH 10-25 06:40 → AUH 10-25 13:05 (航程5h25m) |   ↳ AUH同票中转等待 8h10m | 【单一联程票(1张票·含2段)】EY866 AUH 10-25 21:15 → PVG 10-26 09:15 (航程8h00m) // [L2] 【单一联程票】MU553 PVG 01-05 00:35 → CDG 01-05 06:25 (航程12h50m)",
            "2026-10-25T06:40:00", "2027-01-05T06:25:00", is_en=True,
        )
        self.assertEqual(len(eval_segs_en), 3)
        self.assertEqual(eval_segs_en[0]["dur_min"], 325)
        self.assertEqual(eval_segs_en[0]["layover_min"], 490)
        self.assertEqual(eval_segs_en[2]["leg_idx"], 1)
        self.assertEqual(eval_segs_en[2]["dep_local"], "2027-01-05 00:35")
        self.assertFalse(bool(re.search(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]", json.dumps(eval_segs_en, ensure_ascii=False))))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "monitors"
            env = dict(os.environ, FLIGHT_MONITOR_DATA_DIR=str(ws))
            tk = "rev26-split-ui"
            cfg = {
                "task_key": tk,
                "route_label": "Europe -> Shanghai",
                "mode": "MONITOR",
                "trip_type": "ONE_WAY",
                "rank_mode": "ITINERARY_TOP10",
                "baggage": "NONE",
                "visa_policy": "ANNOTATE_ONLY",
                "currency": "CNY",
                "user_visas": {"passport": "CN", "held": ["SCHENGEN"]},
                "exclude_airports": ["ALG"],
                "exclude_countries": ["RU"],
                "legs": [{
                    "origin": "EUROPE",
                    "destination": "PVG,SHA",
                    "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-14T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                    "arrival_window": {"start": None, "end": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "include_start": True, "include_end": False},
                }],
                "schedule": {"anchor_date": "2027-02-11", "tz": "Asia/Shanghai"},
            }
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

            def _cli(*a: str) -> str:
                return subprocess.check_output(
                    [sys.executable, "-B", "-X", "utf8", str(cli_path), *a],
                    text=True, encoding="utf-8", env=env,
                )

            _cli("init", tk, "--config", str(cfg_p))

            # Ingest 2 runs so has_trend_chart == True and trend modal button renders!
            for r_idx, (rid_ts, p1, p2) in enumerate([("20261222T0000Z", "2890", "2950"), ("20261223T0000Z", "2650", "2725")]):
                in_p = root / f"in_{r_idx}.json"
                in_p.write_text(json.dumps({
                    "run_utc": f"2026-12-2{2+r_idx}T00:00:00Z",
                    "search_mode": "hybrid",
                    "itineraries": [
                        {
                            "itinerary_id": "ath-ey-11", "purchase_structure": "SINGLE",
                            "legs": [{"segments": [
                                {"operating_flight_no": "EY188", "dep_iata": "ATH", "arr_iata": "AUH", "dep_local": "2027-02-11T06:40:00", "arr_local": "2027-02-11T13:05:00"},
                                {"operating_flight_no": "EY866", "dep_iata": "AUH", "arr_iata": "PVG", "dep_local": "2027-02-11T21:15:00", "arr_local": "2027-02-12T09:15:00"},
                            ]}],
                            "tickets": [{"seller": "Etihad Direct", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": p1, "baggage_summary": "1x23kg checked bag", "booking_url": "https://www.etihad.com/"}],
                        },
                        {
                            "itinerary_id": "ath-ey-13-tight", "purchase_structure": "SINGLE",
                            "legs": [{"segments": [
                                {"operating_flight_no": "EY188", "dep_iata": "ATH", "arr_iata": "AUH", "dep_local": "2027-02-13T06:40:00", "arr_local": "2027-02-13T13:05:00"},
                                {"operating_flight_no": "EY866", "dep_iata": "AUH", "arr_iata": "PVG", "dep_local": "2027-02-13T21:15:00", "arr_local": "2027-02-14T09:15:00"},
                            ]}],
                            "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": p2, "baggage_summary": "Carry-on only", "booking_url": "https://www.trip.com/"}],
                        },
                    ],
                    "raw_search_records": [
                        {
                            "record_key": f"arch-bud-{r_idx}", "record_type": "OUTBOUND", "search_mode": "hybrid", "direction": "OUTBOUND",
                            "origin_iata": "BUD", "dest_iata": "PVG", "route_overview": "BUD->PVG", "airlines": "FM",
                            "flight_nos": "FM870", "stops": 0, "dep_local": "2027-02-12T12:30:00", "arr_local": "2027-02-13T05:50:00",
                            "schedule_detail": "FM870 BUD 02-12 12:30 -> PVG 02-13 05:50 (10h20m)",
                            "total_duration_text": "10h20m", "layover_summary": "Direct", "currency": "CNY", "price_orig": "3334", "approx_cny": "3334",
                            "seller": "China Eastern", "source": "Airline_Direct", "verification_tier": "DISCOVERED", "status_note": "DIRECT",
                            "baggage_summary": "2x23kg checked bag", "visa_note": "", "booking_url": "https://www.ceair.com/",
                        },
                        {
                            "record_key": f"arch-late-{r_idx}", "record_type": "OUTBOUND", "search_mode": "hybrid", "direction": "OUTBOUND",
                            "origin_iata": "MAD", "dest_iata": "PVG", "route_overview": "MAD->PVG", "airlines": "MU",
                            "flight_nos": "MU710", "stops": 0, "dep_local": "2027-02-13T16:00:00", "arr_local": "2027-02-14T11:30:00",
                            "schedule_detail": "MU710 MAD 02-13 16:00 -> PVG 02-14 11:30 (12h30m)",
                            "total_duration_text": "12h30m", "layover_summary": "Direct", "currency": "CNY", "price_orig": "3100", "approx_cny": "3100",
                            "seller": "Evil<script>", "source": "OTA", "verification_tier": "DISCOVERED", "status_note": "CUTOFF_PRUNED",
                            "baggage_summary": "Carry-on only", "visa_note": "", "booking_url": "javascript:alert(1)",
                        },
                    ],
                    "coverage": [{"unit_key": "Kiwi|MULTI|ATH|PVG|2027-02-11", "source": "Kiwi", "dep_iata": "ATH", "status": "PRICED"}],
                }), encoding="utf-8")
                ing = json.loads(_cli(
                    "ingest", tk, "--run-id", f"{tk}_{rid_ts}", "--input", str(in_p),
                    "--export-html", "--lang", "zh",
                ))

            # Verify ZH split-pane HTML workbench
            zh_meta = ing["html"]
            self.assertTrue(zh_meta["has_trend_chart"])
            self.assertGreaterEqual(zh_meta["archive_count"], 4)
            zh_txt = Path(zh_meta["html_path"]).read_text(encoding="utf-8")
            self.assertIn("Content-Security-Policy", zh_txt)
            self.assertIn("default-src 'none'", zh_txt)
            self.assertIn('id="dates"', zh_txt)
            self.assertIn('class="deck"', zh_txt)
            self.assertIn('class="panel inspector"', zh_txt)
            self.assertIn('data-board="archive"', zh_txt)
            self.assertIn('data-go="trend"', zh_txt)
            self.assertIn('id="compare"', zh_txt)
            self.assertIn('id="tools"', zh_txt)
            self.assertIn('id="mobile"', zh_txt)
            self.assertIn("02 月 14 日 10:00", zh_txt)
            self.assertIn("中国护照 · 申根签", zh_txt)
            self.assertIn("已排除 ALG, RU", zh_txt)
            self.assertIn("阿提哈德航空", zh_txt)
            self.assertIn("雅典", zh_txt)
            self.assertNotIn('<script src="http', zh_txt)
            self.assertNotIn("javascript:alert(1)", zh_txt)

            # Parse embedded airdata JSON and verify exact buffer minutes + EVAL|* archive parsing + negative buffer
            m_json = re.search(r'<script type="application/json" id="airdata">(.*?)</script>', zh_txt, re.S)
            self.assertIsNotNone(m_json)
            airdata = json.loads(m_json.group(1))
            main_by_id = {it["itinerary_id"]: it for it in airdata["items"] if it["board"] == "main"}
            self.assertEqual(main_by_id["ath-ey-13-tight"]["buff_min"], 45)
            self.assertEqual(main_by_id["ath-ey-11"]["buff_min"], 2925)
            self.assertEqual(main_by_id["ath-ey-11"]["fly_min"], 745)
            self.assertEqual(main_by_id["ath-ey-11"]["wait_min"], 490)
            self.assertEqual(airdata["i18n"]["focusCol"], "start")
            # EVAL|* rows in archive MUST parse segments, via, fly_min, and wait_min cleanly (never blank/undefined)
            eval_arch = [a for a in airdata["archive"] if a["start"] == "ATH" and a["end"] == "PVG"]
            self.assertGreaterEqual(len(eval_arch), 2)
            self.assertEqual(len(eval_arch[0]["segments"]), 2)
            self.assertEqual(eval_arch[0]["via"], ["AUH"])
            self.assertEqual(eval_arch[0]["fly_min"], 745)
            self.assertEqual(eval_arch[0]["wait_min"], 490)
            # source='Airline_Direct' recognized as direct; CUTOFF_PRUNED has exact negative buff_min (-90) & stripped JS URL
            bud_arch = next(a for a in airdata["archive"] if a["start"] == "BUD")
            self.assertTrue(bud_arch["is_direct"])
            late_arch = next(a for a in airdata["archive"] if a["start"] == "MAD")
            self.assertEqual(late_arch["buff_min"], -90)
            self.assertEqual(late_arch["ticket_links"], [])

            # Verify EN export has ZERO CJK / fullwidth / U+3000 characters and renders English cutoff, pills & archive cleanly
            en_meta = json.loads(_cli("export-html", tk, "--lang", "en"))
            en_txt = Path(en_meta["html_path"]).read_text(encoding="utf-8")
            self.assertFalse(
                bool(re.search(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]", en_txt)),
                "CJK/fullwidth/U+3000 leaked into Rev 26 EN split-pane HTML!",
            )
            self.assertIn("Feb 14 10:00", en_txt)
            self.assertIn("CN Passport · Schengen", en_txt)
            self.assertIn("Excl. ALG, RU", en_txt)
            self.assertIn("All Searched", en_txt)
            self.assertIn('data-go="trend"', en_txt)
            self.assertIn("Side-by-Side Compare", en_txt)
            self.assertNotIn("Flex-Date Savings</b><span>None</span>", en_txt)

            # Verify 2-leg Open-Jaw Round-Trip: Leg-0-only cutoff binds to Leg 0 (not Leg 1), stops_max_leg/stops_total reflect return stops, USD display has zero CJK
            tk_oj = "rev26-openjaw-usd"
            cfg_oj = {
                "task_key": tk_oj,
                "route_label": "Shanghai <-> Europe",
                "mode": "ONE_SHOT",
                "trip_type": "OPEN_JAW",
                "rank_mode": "ITINERARY_TOP10",
                "baggage": "NONE",
                "visa_policy": "ANNOTATE_ONLY",
                "currency": "CNY",
                "legs": [
                    {
                        "origin": "PVG,SHA",
                        "destination": "MAD,BCN",
                        "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-08T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                        "arrival_window": {"start": None, "end": "2027-02-06T12:00:00", "tz": "Europe/Madrid", "include_start": True, "include_end": False},
                    },
                    {
                        "origin": "BCN,MAD",
                        "destination": "PVG,SHA",
                        "departure_windows": [{"start": "2027-02-15T00:00:00", "end": "2027-02-18T00:00:00", "tz": "LOCAL", "include_start": True, "include_end": False}],
                    },
                ],
                "schedule": {"anchor_date": "2027-02-05", "tz": "Asia/Shanghai"},
            }
            cfg_oj_p = root / "cfg_oj.yaml"
            cfg_oj_p.write_text(yaml.safe_dump(cfg_oj, allow_unicode=True), encoding="utf-8")
            fx_p = root / "fx.json"
            fx_p.write_text(json.dumps({
                "USD": {"currency": "USD", "rate_to_cny": "7.20", "source_name": "CFETS", "source_url": "https://example.test",
                        "quote_unit": "1", "quote_direction": "DIRECT", "data_date": "2026-12-23", "published_at": "2026-12-23",
                        "fetched_at_utc": "2026-12-23T01:00:00Z", "conversion_path": "DIRECT", "raw_value": "7.20"},
            }), encoding="utf-8")
            rid_oj = f"{tk_oj}_20261223T0100Z"
            _cli("init", tk_oj, "--config", str(cfg_oj_p))
            _cli("fx", tk_oj, "--run-id", rid_oj, "--offline-json", str(fx_p))
            in_oj = root / "in_oj.json"
            in_oj.write_text(json.dumps({
                "run_utc": "2026-12-23T01:00:00Z",
                "search_mode": "hybrid",
                "itineraries": [{
                    "itinerary_id": "oj-pvg-mad-bcn-sha", "purchase_structure": "OPEN_JAW",
                    "legs": [
                        {"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T12:30:00", "arr_local": "2027-02-05T20:00:00"}]},
                        {"segments": [
                            {"operating_flight_no": "EY78", "dep_iata": "BCN", "arr_iata": "AUH", "dep_local": "2027-02-16T09:30:00", "arr_local": "2027-02-16T18:55:00"},
                            {"operating_flight_no": "EY866", "dep_iata": "AUH", "arr_iata": "SHA", "dep_local": "2027-02-16T21:15:00", "arr_local": "2027-02-17T09:15:00"},
                        ]},
                    ],
                    "tickets": [{"seller": "Multi-Airline", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "5040", "baggage_summary": "1x23kg checked bag", "booking_url": "https://www.trip.com/"}],
                }],
                "coverage": [{"unit_key": "Kiwi|OJ|PVG|MAD|2027-02-05", "source": "Kiwi", "dep_iata": "PVG", "status": "PRICED"}],
            }), encoding="utf-8")
            ing_oj = json.loads(_cli(
                "ingest", tk_oj, "--run-id", rid_oj, "--input", str(in_oj),
                "--export-html", "--lang", "en", "--display-currency", "USD",
            ))
            oj_txt = Path(ing_oj["html"]["html_path"]).read_text(encoding="utf-8")
            self.assertFalse(bool(re.search(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]", oj_txt)))
            m_oj = re.search(r'<script type="application/json" id="airdata">(.*?)</script>', oj_txt, re.S)
            self.assertIsNotNone(m_oj)
            oj_data = json.loads(m_oj.group(1))
            oj_it = next(x for x in oj_data["items"] if x["board"] == "main")
            self.assertTrue(oj_it["is_rt"])
            self.assertEqual(oj_it["stops"], 0)
            self.assertEqual(oj_it["stops_max_leg"], 1)
            self.assertEqual(oj_it["stops_total"], 1)
            self.assertEqual(oj_it["ret_start"], "BCN")
            self.assertEqual(oj_it["ret_end"], "SHA")
            # Leg-0 arrival 20:00 vs Leg-0 cutoff next day 12:00 = +960m (NEVER compared against Feb 17 Leg-1 arrival!)
            self.assertEqual(oj_it["buff_min"], 960)
            self.assertEqual(oj_data["i18n"]["ccy"], "USD")
            self.assertEqual(oj_data["i18n"]["sym"], "$")

    def test_v1_1_depart_after_gf_currency_and_unified_html_workbench(self) -> None:
        """TDD v1.1: Verify (1) --depart-after/--depart-tz 3-layer earliest-departure pruning & cutoff_audit,
        (2) --gf-currency auto + currency-free fallback URLs across hybrid/browser_only/CLI/MCP,
        (3) Unified v1.1 Offline HTML Workbench combining Antigravity 5 boards + cutoff + trend
            AND Gemini App multi-seller quotes[], Held tab, Verify Links modal (No-Curr) & Hidden-City filter."""
        import contextlib
        import re
        import shutil
        import sqlite3
        from datetime import datetime, timezone
        from unittest import mock
        import flight_cli
        import html_exporter as he
        import ledger_db as ldb
        import mcp_server
        import search_engine as se

        # --- Part 1: --gf-currency auto + currency-free fallback URLs ---
        self.assertEqual(se._normalize_gf_currency(None, "CNY"), "CNY")
        self.assertIsNone(se._normalize_gf_currency("auto", "CNY"))
        self.assertIsNone(se._normalize_gf_currency("none", "CNY"))
        self.assertEqual(se._normalize_gf_currency("usd", "CNY"), "USD")

        u_auto = se.build_google_flights_url(
            [{"origin": "PVG", "destination": "MAD", "date": "2027-02-05"}],
            currency="auto",
        )
        self.assertNotIn("curr=", u_auto)
        u_none = se.build_google_flights_url(
            [{"origin": "PVG", "destination": "MAD", "date": "2027-02-05"}],
            currency=None,
        )
        self.assertNotIn("curr=", u_none)
        u_exp_auto = se.build_google_explore_url(
            "PVG", destination_hint="Europe", depart_date="2027-02-05", one_way=True, currency="auto"
        )
        self.assertNotIn("curr=", u_exp_auto)

        bvp_auto = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=["MAD", "BCN", "FCO", "BUD"],
            departure_date="2027-02-05",
            departure_date_end="2027-02-07",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            gf_currency="auto",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        self.assertEqual(bvp_auto["browser_execution_rules"].get("gf_currency"), "AUTO")
        self.assertTrue(bvp_auto["browser_execution_rules"].get("gf_currency_fallback_on_oops"))
        for b in bvp_auto.get("google_flights_batches") or []:
            self.assertNotIn("curr=", str(b.get("google_flights_url") or ""))
            fb = str(b.get("google_flights_url_fallback") or "")
            self.assertTrue(fb.startswith("https://www.google.com/travel/flights/search?tfs="))
            self.assertNotIn("curr=", fb)
            self.assertIn("google_flights_urls_by_date_fallback", b)
        bvp_cny = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=["MAD", "BCN"],
            departure_date="2027-02-05",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            gf_currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        self.assertEqual(bvp_cny["browser_execution_rules"].get("gf_currency"), "CNY")
        self.assertIn("curr=CNY", str(bvp_cny["google_flights_batches"][0]["google_flights_url"]))
        self.assertNotIn("curr=", str(bvp_cny["google_flights_batches"][0]["google_flights_url_fallback"]))

        bo_auto = se.build_browser_only_plan(
            origins="PVG,SHA", destinations="MAD,BCN", departure_date="2027-02-05", currency="CNY", gf_currency="auto",
            depart_after_local="2027-02-05T19:00:00", depart_after_tz="Asia/Shanghai",
        )
        self.assertEqual(bo_auto["query"].get("gf_currency"), "AUTO")
        self.assertEqual(bo_auto["query"].get("depart_after_local"), "2027-02-05T19:00:00")
        s2_gf_urls = (bo_auto.get("stage2_deep_dive") or {}).get("google_flights_browser_urls") or []
        self.assertGreater(len(s2_gf_urls), 0)
        for u_rec in s2_gf_urls:
            self.assertNotIn("curr=", str(u_rec.get("url") or ""))
            self.assertTrue(str(u_rec.get("url_fallback") or "").startswith("https://www.google.com/travel/flights/"))
        s1_exp_urls = (bo_auto.get("stage1_explore_radar") or {}).get("urls") or []
        self.assertGreater(len(s1_exp_urls), 0)
        for exp_rec in s1_exp_urls:
            self.assertNotIn("curr=", str(exp_rec.get("url") or ""))
            self.assertTrue(str(exp_rec.get("url_fallback") or "").startswith("https://www.google.com/travel/explore"))

        # Explicit JSON null gf_currency in MCP dispatch MUST resolve to AUTO (never re-enable &curr=CNY!)
        bo_mcp_null = mcp_server.dispatch_tool_call("search_cheap_flights", {
            "origin": "PVG", "destination": "MAD", "depart_date": "2027-02-05",
            "search_mode": "browser_only", "currency": "CNY", "gf_currency": None,
        })
        self.assertEqual(bo_mcp_null["query"].get("gf_currency"), "AUTO")
        for u_rec in (bo_mcp_null.get("stage2_deep_dive") or {}).get("google_flights_browser_urls") or []:
            self.assertNotIn("curr=", str(u_rec.get("url") or ""))

        # --- Part 2: --depart-after / --depart-tz 3-layer earliest-departure pruning & cutoff_audit ---
        early_it = {
            "itinerary_id": "kw-early",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": [{
                "operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD",
                "dep_local": "2027-02-05T10:30:00", "arr_local": "2027-02-05T18:00:00",
                "dep_tz": "Asia/Shanghai", "arr_tz": "Europe/Madrid",
            }]}],
            "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                         "currency": "CNY", "price_orig": "2100", "booking_url": "https://www.kiwi.com/u/early"}],
        }
        late_ok_it = {
            "itinerary_id": "kw-late-ok",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": [{
                "operating_flight_no": "MU711", "dep_iata": "PVG", "arr_iata": "MAD",
                "dep_local": "2027-02-05T21:45:00", "arr_local": "2027-02-06T05:15:00",
                "dep_tz": "Asia/Shanghai", "arr_tz": "Europe/Madrid",
            }]}],
            "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                         "currency": "CNY", "price_orig": "2480", "booking_url": "https://www.kiwi.com/u/late"}],
        }
        exact_boundary_it = {
            "itinerary_id": "kw-exact-1900",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": [{
                "operating_flight_no": "MU710", "dep_iata": "PVG", "arr_iata": "MAD",
                "dep_local": "2027-02-05T19:00:00", "arr_local": "2027-02-06T02:30:00",
                "dep_tz": "Asia/Shanghai", "arr_tz": "Europe/Madrid",
            }]}],
            "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                         "currency": "CNY", "price_orig": "2420", "booking_url": "https://www.kiwi.com/u/exact"}],
        }
        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={
                 "provider": "Kiwi", "status": "PRICED", "itineraries": [early_it, exact_boundary_it, late_ok_it], "manual_url": "https://kiwi.com"
             }):
            res_s = se.search_multi_airport(
                "PVG", "MAD", "2027-02-05",
                providers="kiwi", region_radar=False, max_concurrency=1,
                depart_after_local="2027-02-05T19:00:00", depart_after_tz="Asia/Shanghai",
                gf_currency="auto",
            )
        kept_fnos = {it["legs"][0]["segments"][0]["operating_flight_no"] for it in res_s["itineraries"]}
        self.assertEqual(kept_fnos, {"MU710", "MU711"})  # exact boundary == 19:00 kept, < 19:00 pruned
        self.assertEqual(res_s["cutoff_audit"]["depart_after_local"], "2027-02-05T19:00:00")
        self.assertEqual(res_s["cutoff_audit"]["before_depart_cutoff_pruned_count"], 1)
        self.assertEqual(res_s["query"]["depart_after_local"], "2027-02-05T19:00:00")
        self.assertEqual(res_s["query"]["gf_currency"], "AUTO")
        pruned_arch = [r for r in res_s["raw_search_records"] if "DEP_CUTOFF_PRUNED" in str(r.get("status_note") or "")]
        self.assertEqual(len(pruned_arch), 1)

        # Reverse-region GATEWAY_DEST long-haul flights departing before depart_after_local MUST also be pruned
        gw_early_eu = {
            "itinerary_id": "kw-gw-early", "purchase_structure": "SINGLE",
            "legs": [{"segments": [{
                "operating_flight_no": "CX292", "dep_iata": "MAD", "arr_iata": "HKG",
                "dep_local": "2027-02-11T10:00:00", "arr_local": "2027-02-12T06:00:00",
                "dep_tz": "Europe/Madrid", "arr_tz": "Asia/Hong_Kong",
            }]}],
            "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                         "currency": "CNY", "price_orig": "2100", "booking_url": "https://kiwi.com/u/gw"}],
        }
        with mock.patch.object(se, "_init_kiwi_session", return_value=(200, "")), \
             mock.patch.object(se, "search_kiwi_direct", return_value={
                 "provider": "Kiwi", "status": "PRICED", "itineraries": [gw_early_eu], "manual_url": "https://kiwi.com"
             }):
            res_rev_gw = se.search_multi_airport(
                "MAD,BCN,FCO,MXP,PRG,BUD,VIE,AMS", "PVG,SHA", "2027-02-11",
                providers="kiwi", region_radar=False, max_concurrency=2,
                expand_dest_gateways_opt=True,
                depart_after_local="2027-02-11T18:00:00", depart_after_tz="Europe/Madrid",
            )
        gw_dep_pruned = [r for r in res_rev_gw["raw_search_records"] if "GATEWAY_DEST_DEP_CUTOFF_PRUNED" in str(r.get("status_note") or "")]
        self.assertGreaterEqual(len(gw_dep_pruned), 1)

        # CLI parser checks for --depart-after, --depart-tz, --gf-currency, --plan-json
        parser = flight_cli.build_parser()
        ns_def = parser.parse_args(["search", "--from", "PVG", "--to", "MAD", "--depart", "2027-02-05"])
        self.assertEqual(ns_def.gf_currency, "auto")
        self.assertIsNone(ns_def.depart_after)
        self.assertEqual(ns_def.depart_tz, "Asia/Shanghai")
        ns_da = parser.parse_args([
            "search", "--from", "PVG", "--to", "MAD", "--depart", "2027-02-05",
            "--depart-after", "2027-02-05T19:00:00", "--depart-tz", "Asia/Shanghai", "--gf-currency", "CNY",
        ])
        self.assertEqual(ns_da.depart_after, "2027-02-05T19:00:00")
        self.assertEqual(ns_da.gf_currency, "CNY")
        ns_ht = parser.parse_args(["export-html", "t1", "--plan-json", "p.json"])
        self.assertEqual(ns_ht.plan_json, "p.json")

        # MCP server schema exposes depart_after_local, depart_after_tz, gf_currency, browser_verification_plan
        search_spec = next(t for t in mcp_server.TOOLS_SPEC if t["name"] == "search_cheap_flights")
        s_props = search_spec["inputSchema"]["properties"]
        self.assertIn("depart_after_local", s_props)
        self.assertIn("depart_after_tz", s_props)
        self.assertIn("gf_currency", s_props)
        ingest_spec = next(t for t in mcp_server.TOOLS_SPEC if t["name"] == "rank_and_export_excel")
        self.assertIn("browser_verification_plan", ingest_spec["inputSchema"]["properties"])

        # merge-quotes defense-in-depth pruning updates cutoff_audit & preserves bvp
        with tempfile.TemporaryDirectory() as td_m:
            tdp_m = Path(td_m)
            base_p = tdp_m / "base.json"
            extra_p = tdp_m / "extra.json"
            out_m = tdp_m / "merged.json"
            base_p.write_text(json.dumps(res_s, ensure_ascii=False), encoding="utf-8")
            extra_p.write_text(json.dumps({"itineraries": [early_it]}, ensure_ascii=False), encoding="utf-8")
            rc_m = flight_cli.main(["merge-quotes", "--base", str(base_p), "--extra", str(extra_p), "--output", str(out_m)])
            self.assertEqual(rc_m, 0)
            merged_obj = json.loads(out_m.read_text(encoding="utf-8"))
            self.assertEqual(len(merged_obj["itineraries"]), 2)
            self.assertEqual(merged_obj["cutoff_audit"]["before_depart_cutoff_pruned_count"], 2)
            self.assertEqual(merged_obj["cutoff_audit"]["total_itineraries"], 2)
            self.assertIn("browser_verification_plan", merged_obj)

            # cmd_query synthesized legs MUST preserve Europe evening flights (LOCAL tz) & westbound arrivals without false rejection
            cfg_nolegs = tdp_m / "cfg_nolegs.yaml"
            cfg_nolegs.write_text(json.dumps({
                "task_key": "synth-tz-test", "route_label": "Europe <-> Shanghai",
                "trip_type": "ROUND_TRIP", "baggage": "NONE", "visa_policy": "ANNOTATE_ONLY",
                "currency": "CNY",
            }), encoding="utf-8")
            q_in = tdp_m / "q_rt.json"
            q_in.write_text(json.dumps({
                "run_utc": "2026-12-25T06:00:00Z",
                "query": {
                    "origins": ["PVG", "SHA"], "destinations": ["LHR", "MAD"],
                    "departure_date": "2027-02-05", "departure_date_end": "2027-02-05",
                    "return_date": "2027-02-12", "return_date_end": "2027-02-12",
                    "depart_after_local": "2027-02-05T00:30:00", "depart_after_tz": "Asia/Shanghai",
                    "arrive_before_local": "2027-02-14T10:00:00", "arrive_before_tz": "Asia/Shanghai",
                },
                "itineraries": [{
                    "itinerary_id": "rt-westbound-eu-evening", "purchase_structure": "SINGLE",
                    "legs": [
                        {"segments": [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR",
                                       "dep_local": "2027-02-05T01:00:00", "arr_local": "2027-02-05T06:00:00"}]},
                        # Evening London departure on return_date_end (21:00 GMT = 05:00 CST next day!) MUST NOT be pruned by Asia/Shanghai TZ!
                        {"segments": [{"operating_flight_no": "MU552", "dep_iata": "LHR", "arr_iata": "PVG",
                                       "dep_local": "2027-02-12T21:00:00", "arr_local": "2027-02-13T15:30:00"}]},
                    ],
                    "tickets": [{"seller": "China Eastern", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED",
                                 "currency": "CNY", "price_orig": "4800", "booking_url": "https://www.ceair.com/"}],
                }],
            }), encoding="utf-8")
            fx_m = tdp_m / "fx_m.json"
            fx_m.write_text(json.dumps({}), encoding="utf-8")
            out_h_dir = tdp_m / "q_html"
            rc_q = flight_cli.main([
                "query", "--config", str(cfg_nolegs), "--input", str(q_in),
                "--offline-fx", str(fx_m), "--export-html-dir", str(out_h_dir), "--lang", "en",
            ])
            self.assertEqual(rc_q, 0)
            q_html_files = list(out_h_dir.glob("*.html"))
            self.assertEqual(len(q_html_files), 1)
            q_ad = json.loads(re.search(r'<script type="application/json" id="airdata">(.*?)</script>', q_html_files[0].read_text(encoding="utf-8"), re.S).group(1))
            self.assertNotIn("rows", q_ad)
            self.assertEqual(len([x for x in q_ad["items"] if x["board"] == "main"]), 1)

        # --- Part 3: Unified v1.1 Offline HTML Workbench (Best of BOTH Antigravity & Gemini App) ---
        with tempfile.TemporaryDirectory() as td, contextlib.closing(ldb.connect_db(Path(td) / "unified.db")) as conn:
            tdp = Path(td)
            now_u = "2026-12-25T06:00:00+00:00"
            rid = "run-unified-v11"
            for r_i, (r_id_x, r_utc_x, bj_x, lo_x, l3_x) in enumerate([
                ("run-unified-prev", "2026-12-24T06:00:00+00:00", "2026-12-24 14:00", "3120", "3250"),
                (rid, now_u, "2026-12-25 14:00", "2690", "3050"),
            ]):
                conn.execute(
                    """INSERT INTO run_summary (
                        run_id, task_key, run_utc, beijing_time, conditions_key, exec_status, fare_status,
                        rank_mode, price_basis, lowest_cny, booking_checked_lowest_cny,
                        days_remaining, excel_filename, analytics_json
                    ) VALUES (?, ?, ?, ?, 'cond-u11', 'COMPLETE', 'OK', 'ITINERARY_TOP10', 'TICKET_TOTAL', ?, ?, 48, 'u.xlsx', ?)""",
                    (r_id_x, "unified-eu-sha", r_utc_x, bj_x, lo_x, l3_x, json.dumps({"search_mode": "hybrid"})),
                )
            conn.execute(
                "INSERT INTO fx_snapshots (run_id, currency, rate_to_cny, source_name, fetched_at_utc, data_date) VALUES (?, 'CNY', '1.0', 'identity', ?, '2026-12-25')",
                (rid, now_u),
            )
            conn.execute(
                "INSERT INTO fx_snapshots (run_id, currency, rate_to_cny, source_name, fetched_at_utc, data_date) VALUES (?, 'EUR', '7.8', 'ecb', ?, '2026-12-25')",
                (rid, now_u),
            )
            seg_ok = [{
                "dep_iata": "BUD", "arr_iata": "PVG",
                "dep_local": "2027-02-11T11:30:00", "arr_local": "2027-02-12T05:25:00",
                "dep_tz": "Europe/Budapest", "arr_tz": "Asia/Shanghai",
                "operating_airline": "FM", "operating_flight_no": "FM870",
            }]
            seg_hc = [{
                "dep_iata": "HEL", "arr_iata": "PVG",
                "dep_local": "2027-02-12T14:20:00", "arr_local": "2027-02-13T06:10:00",
                "dep_tz": "Europe/Helsinki", "arr_tz": "Asia/Shanghai",
                "operating_airline": "HO", "operating_flight_no": "HO1608",
            }]
            seg_late = [{
                "dep_iata": "FCO", "arr_iata": "PVG",
                "dep_local": "2027-02-13T18:00:00", "arr_local": "2027-02-14T13:30:00",
                "dep_tz": "Europe/Rome", "arr_tz": "Asia/Shanghai",
                "operating_airline": "MU", "operating_flight_no": "MU788",
            }]
            # 2 sellers for the SAME physical flight FM870 -> MUST group into quotes[] len=2!
            for idx_q, (iid, seller, stype, tier, price, url) in enumerate([
                ("it-fm-kiwi", "Kiwi.com", "OTA", "DISCOVERED", "2890", "https://kiwi.com/u/fm"),
                ("it-fm-direct", "China Eastern Direct", "DIRECT_AIRLINE", "BOOKING_CHECKED", "3050", "https://ceair.com/u/fm"),
            ]):
                raw_it = {
                    "itinerary_id": iid, "purchase_structure": "SINGLE",
                    "legs": [{"segments": seg_ok}],
                    "tickets": [{
                        "seller": seller, "seller_type": stype, "verification_tier": tier,
                        "currency": "CNY", "price_orig": price,
                        "checked_baggage_included": idx_q == 1,
                        "baggage_summary": "1x23kg checked bag" if idx_q == 1 else "Carry-on only",
                        "booking_url": url,
                    }],
                }
                conn.execute(
                    """INSERT INTO candidate_quotes (
                        run_id, quote_key, itinerary_id, flight_set_key, eligible, elimination_reason,
                        ticket_total_cny, executable_known_cny, primary_currency, primary_orig_price,
                        seller_summary, seller_type_summary, effective_tier, visa_note,
                        quoted_at_utc, raw_itinerary_json
                    ) VALUES (?, ?, ?, 'FM870|2027-02-11T11:30|BUD-PVG', 1, '', ?, ?, 'CNY', ?, ?, ?, ?, '', ?, ?)""",
                    (rid, f"qk-{iid}", iid, price, price, price, seller, stype, tier, now_u, json.dumps(raw_it)),
                )
            # 1 Hidden-City ticket
            raw_hc = {
                "itinerary_id": "it-hc-hel", "purchase_structure": "SINGLE", "hidden_city": True,
                "legs": [{"segments": seg_hc}],
                "tickets": [{
                    "seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                    "currency": "CNY", "price_orig": "2690", "hidden_city": True,
                    "baggage_summary": "⚠甩尾弃程票(Hidden-City·严禁托运行李/仅限随身个人小包)",
                    "booking_url": "https://kiwi.com/u/hc",
                }],
            }
            conn.execute(
                """INSERT INTO candidate_quotes (
                    run_id, quote_key, itinerary_id, flight_set_key, eligible, elimination_reason,
                    ticket_total_cny, executable_known_cny, primary_currency, primary_orig_price,
                    seller_summary, seller_type_summary, effective_tier, visa_note,
                    quoted_at_utc, raw_itinerary_json
                ) VALUES (?, 'qk-hc', 'it-hc-hel', 'HO1608|2027-02-12T14:20|HEL-PVG', 1, '', '2690', '2690', 'CNY', '2690',
                    'Kiwi.com', 'OTA', 'DISCOVERED', '', ?, ?)""",
                (rid, now_u, json.dumps(raw_hc)),
            )
            # 1 Held / Past-cutoff row + 1 Held row with missing price (must render TBD / price=None, NEVER ¥0!)
            raw_late = {
                "itinerary_id": "it-late", "purchase_structure": "SINGLE",
                "legs": [{"segments": seg_late}],
                "tickets": [{
                    "seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                    "currency": "CNY", "price_orig": "2750", "booking_url": "https://trip.com/u/late",
                }],
            }
            conn.execute(
                """INSERT INTO candidate_quotes (
                    run_id, quote_key, itinerary_id, flight_set_key, eligible, elimination_reason,
                    ticket_total_cny, executable_known_cny, primary_currency, primary_orig_price,
                    seller_summary, seller_type_summary, effective_tier, visa_note,
                    quoted_at_utc, raw_itinerary_json
                ) VALUES (?, 'qk-late', 'it-late', 'MU788|2027-02-13T18:00|FCO-PVG', 0, 'Arrival after deadline',
                    '2750', '2750', 'CNY', '2750', 'Trip.com', 'OTA', 'DISCOVERED', '', ?, ?)""",
                (rid, now_u, json.dumps(raw_late)),
            )
            raw_nofx = {
                "itinerary_id": "it-nofx", "purchase_structure": "SINGLE",
                "legs": [{"segments": seg_late}],
                "tickets": [{"seller": "OTA", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                             "currency": "ZZZ", "price_orig": "100", "booking_url": "https://example.test/nofx"}],
            }
            conn.execute(
                """INSERT INTO candidate_quotes (
                    run_id, quote_key, itinerary_id, flight_set_key, eligible, elimination_reason,
                    ticket_total_cny, executable_known_cny, primary_currency, primary_orig_price,
                    seller_summary, seller_type_summary, effective_tier, visa_note,
                    quoted_at_utc, raw_itinerary_json
                ) VALUES (?, 'qk-nofx', 'it-nofx', 'MU788|NOFX|FCO-PVG', 0, 'MISSING_FX_RATE',
                    '', '', 'ZZZ', '100', 'OTA', 'OTA', 'DISCOVERED', '', ?, ?)""",
                (rid, now_u, json.dumps(raw_nofx)),
            )
            # Also populate top_history (production join path + checked_bag hidden-city exclusion!)
            conn.execute(
                """INSERT INTO top_history (
                    run_id, rank_mode, rank_num, itinerary_id, flight_set_key, first_dep_iata, purchase_structure,
                    total_cny, executable_known_cny, seller_summary, seller_type_summary, effective_tier,
                    transit_minutes, risk_score, visa_note, direct_airline_note, legs_json, tickets_json
                ) VALUES (?, 'ITINERARY_TOP10', 1, 'it-hc-hel', 'HO1608|2027-02-12T14:20|HEL-PVG', 'HEL', 'SINGLE',
                    '2690', '2690', 'Kiwi.com', 'OTA', 'DISCOVERED', 590, 0, '', '', ?, ?)""",
                (rid, json.dumps([{"segments": seg_hc}]), json.dumps(raw_hc["tickets"])),
            )
            conn.execute(
                """INSERT INTO top_history (
                    run_id, rank_mode, rank_num, itinerary_id, flight_set_key, first_dep_iata, purchase_structure,
                    total_cny, executable_known_cny, seller_summary, seller_type_summary, effective_tier,
                    transit_minutes, risk_score, visa_note, direct_airline_note, legs_json, tickets_json
                ) VALUES (?, 'ITINERARY_TOP10', 2, 'it-fm-kiwi', 'FM870|2027-02-11T11:30|BUD-PVG', 'BUD', 'SINGLE',
                    '2890', '2890', 'Kiwi.com', 'OTA', 'DISCOVERED', 655, 0, '', '', ?, ?)""",
                (rid, json.dumps([{"segments": seg_ok}]), json.dumps([{
                    "seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED",
                    "currency": "CNY", "price_orig": "2890", "baggage_summary": "Carry-on only",
                    "booking_url": "https://kiwi.com/u/fm",
                }])),
            )
            conn.execute(
                """INSERT INTO top_history (
                    run_id, rank_mode, rank_num, itinerary_id, flight_set_key, first_dep_iata, purchase_structure,
                    total_cny, executable_known_cny, seller_summary, seller_type_summary, effective_tier,
                    transit_minutes, risk_score, visa_note, direct_airline_note, legs_json, tickets_json
                ) VALUES (?, 'CHECKED_BAG_TOP5', 1, 'it-hc-hel', 'HO1608|2027-02-12T14:20|HEL-PVG', 'HEL', 'SINGLE',
                    '2690', '2690', 'Kiwi.com', 'OTA', 'DISCOVERED', 590, 0, '', '', ?, ?)""",
                (rid, json.dumps([{"segments": seg_hc}]), json.dumps(raw_hc["tickets"])),
            )
            # 1 Archive row with Chinese VISA_ALT status_note (MUST NOT leak CJK into EN HTML!)
            conn.execute(
                """INSERT INTO search_archive (
                    run_id, record_key, record_type, search_mode, direction, origin_iata, dest_iata,
                    route_overview, airlines, flight_nos, stops, dep_local, arr_local, schedule_detail,
                    total_duration_text, layover_summary, currency, price_orig, total_cny, seller, source,
                    verification_tier, status_note, baggage_summary, visa_note, booking_url
                ) VALUES (?, 'arch-u11', 'OUTBOUND', 'hybrid', 'OUTBOUND', 'BUD', 'PVG', 'BUD->PVG', 'FM', 'FM870',
                    0, '2027-02-11T11:30:00', '2027-02-12T05:25:00',
                    'FM870 BUD 02-11 11:30 -> PVG 02-12 05:25 (10h55m)', '10h55m', 'Direct',
                    'CNY', '2890', '2890', 'Kiwi.com', 'Kiwi', 'DISCOVERED', 'VISA_ALT:⚠需核实申根签(BUD)',
                    'Carry-on only', '', 'https://kiwi.com/u/fm')""",
                (rid,),
            )
            conn.commit()

            cfg_u = {
                "trip_type": "ONE_WAY",
                "departure_windows": [{"start": "2027-02-11", "end": "2027-02-13"}],
                "arrival_window": {"latest_local": "2027-02-14T10:00:00", "tz": "Asia/Shanghai", "inclusive": False},
            }
            for lang_c in ("zh", "en"):
                res_u = he.export_interactive_html(
                    conn,
                    task_key="unified-eu-sha",
                    route_label="Europe -> Shanghai" if lang_c == "en" else "欧洲→上海",
                    exports_dir=tdp / lang_c,
                    run_id=rid,
                    now_utc=datetime(2026, 12, 25, 6, 0, tzinfo=timezone.utc),
                    lang=lang_c,
                    display_currency="EUR" if lang_c == "en" else "CNY",
                    browser_verification_plan=bvp_cny,
                    config=cfg_u,
                )
                self.assertEqual(res_u["viewer_version"], "unified-workbench-v1.1")
                self.assertTrue(res_u["has_trend_chart"])
                self.assertTrue(res_u["verification_links_included"])
                self.assertGreaterEqual(res_u["archive_count"], 1)
                self.assertEqual(res_u["eligible_count"], 2)
                self.assertEqual(res_u["held_count"], 2)
                self.assertEqual(res_u["quotes_count"], 5)

                htxt = Path(res_u["html_path"]).read_text(encoding="utf-8")
                self.assertIn('name="generator" content="flight-monitor-workbench-v1.1"', htxt)
                self.assertIn("default-src 'none'", htxt)
                self.assertIn('data-board="archive"', htxt)
                self.assertIn('data-board="held"', htxt)
                self.assertIn('data-go="trend"', htxt)
                self.assertIn('data-go="verlinks"', htxt)
                self.assertIn('id="verlinks"', htxt)
                # Forward-sweep GF batch subtitle MUST include destination hubs (MAD, BCN), not just repeated origin!
                self.assertIn("MAD, BCN", htxt)
                self.assertIn("hc-badge", htxt)
                self.assertIn("fNoHc", htxt)
                if lang_c == "zh":
                    self.assertIn("浏览器双源待核直链面板", htxt)
                    self.assertIn("无币种兜底", htxt)
                else:
                    self.assertIn("Browser Cross-Check Direct Links", htxt)
                    self.assertIn("GF (No-Curr)", htxt)
                    self.assertFalse(bool(re.search(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]", htxt)))

                m_ad = re.search(r'<script type="application/json" id="airdata">(.*?)</script>', htxt, re.S)
                self.assertIsNotNone(m_ad)
                ad = json.loads(m_ad.group(1))
                # Verification Honesty: lead Kiwi OTA card MUST stay is_l3=False, is_direct=False, seller_type='OTA', while has_l3_quote=True!
                fm_item = next(x for x in ad["items"] if x["board"] == "main" and x["itinerary_id"] == "it-fm-kiwi")
                self.assertFalse(fm_item["is_l3"])
                self.assertFalse(fm_item["is_direct"])
                self.assertEqual(fm_item["seller_type"], "OTA")
                self.assertTrue(fm_item["has_l3_quote"])
                self.assertTrue(fm_item["has_direct_quote"])
                self.assertEqual(len(fm_item["quotes"]), 2)
                # Hidden-City row MUST be excluded from checked_bag board even if present in top_history!
                self.assertEqual([x for x in ad["items"] if x["board"] == "checked_bag"], [])
                # Held row with missing price MUST have price=None (NEVER 0.0!)
                nofx_item = next(x for x in ad["items"] if x["board"] == "held" and x["itinerary_id"] == "it-nofx")
                self.assertIsNone(nofx_item["price"])
                # Slimmed #airdata MUST NOT duplicate dead "rows" array while preserving all item invariants
                self.assertNotIn("rows", ad)
                self.assertGreater(fm_item["buff_min"], 0)
                held_item = next(x for x in ad["items"] if x["board"] == "held" and x["itinerary_id"] == "it-late")
                self.assertLess(held_item["buff_min"], 0)
                hc_item = next(x for x in ad["items"] if x["board"] == "main" and x["hidden_city"])
                self.assertFalse(hc_item["has_bag"])
                self.assertEqual(hc_item["bag_fee_status"], "FORBIDDEN_HIDDEN_CITY")

                # Audit inline JS DOM IDs, T.key i18n keys, icons, and optional node --check syntax
                scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", htxt, re.S)
                self.assertEqual(len(scripts), 1)
                js_code = scripts[0]
                dom_ids = set(re.findall(r'id="([^"]+)"', htxt))
                js_ids = set(re.findall(r"\$\('([^']+)'\)", js_code)) - {"more"}
                js_ids = {i for i in js_ids if not i.startswith("f-")}
                self.assertEqual(js_ids - dom_ids, set(), f"Missing DOM ids ({lang_c}): {js_ids - dom_ids}")
                i18n_keys = set(ad["i18n"].keys())
                js_tkeys = set(re.findall(r"\bT\.([A-Za-z0-9_]+)\b", js_code))
                self.assertEqual(js_tkeys - i18n_keys, set(), f"Missing i18n keys ({lang_c}): {js_tkeys - i18n_keys}")
                node_bin = shutil.which("node")
                if node_bin:
                    js_f = tdp / f"u11_{lang_c}.js"
                    js_f.write_text(js_code, encoding="utf-8")
                    cp = subprocess.run([node_bin, "--check", str(js_f)], capture_output=True, text=True)
                    self.assertEqual(cp.returncode, 0, f"JS syntax error ({lang_c}): {cp.stderr}")

            # Verify Rule A (browser_only stage2_deep_dive) links + UTF-8 BOM --plan-json CLI support
            res_bo_h = he.export_interactive_html(
                conn, task_key="unified-eu-sha", route_label="Europe -> Shanghai",
                exports_dir=tdp / "bo_html", run_id=rid,
                now_utc=datetime(2026, 12, 25, 6, 0, tzinfo=timezone.utc),
                lang="en", display_currency="CNY", browser_verification_plan=bo_auto, config=cfg_u,
            )
            self.assertTrue(res_bo_h["verification_links_included"])
            bo_htxt = Path(res_bo_h["html_path"]).read_text(encoding="utf-8")
            self.assertIn("GF (No-Curr)", bo_htxt)
            self.assertFalse(bool(re.search(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]", bo_htxt)))

            bom_plan_p = tdp / "plan_bom.json"
            bom_plan_p.write_text(json.dumps({"browser_verification_plan": bvp_cny}, ensure_ascii=False), encoding="utf-8-sig")
            # Verify BOM plan file parses cleanly through _load_json_bom-equivalent path in cmd_export_html
            self.assertEqual(
                json.loads(bom_plan_p.read_text(encoding="utf-8-sig"))["browser_verification_plan"]["browser_execution_rules"]["gf_currency"],
                "CNY",
            )

    def test_99_wave1_wave2_security_and_bug_regressions(self) -> None:
        """Pure bug fixes, zero-omission compatibility, lossless size reductions, and basic safety regressions."""
        import contextlib
        import io
        import re
        import struct
        import time
        import zlib
        from unittest import mock

        import excel_exporter
        import flight_cli
        import fx_engine
        import html_exporter
        import ics_exporter
        import ledger_db
        import mcp_server
        import search_engine
        import time_gate

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. compress-evidence --keep-latest preserves unmarked dir workflow while protecting .git / pyproject.toml roots
        with tempfile.TemporaryDirectory() as td:
            ev_root = Path(td) / "evidence"
            ev_root.mkdir()
            t_now = time.time()
            for idx, nm in enumerate(("custom_old", "manual-backup", "run_latest"), 1):
                d = ev_root / nm
                d.mkdir()
                (d / "shot.txt").write_text("x", encoding="utf-8")
                os.utime(d, (t_now - (4 - idx) * 100, t_now - (4 - idx) * 100))

            def _mk_png(p: Path) -> None:
                def _ch(tag: bytes, data: bytes) -> bytes:
                    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
                raw_rows = b"".join(b"\x00" + b"\x80\x40\x20" * 64 for _ in range(64))
                p.write_bytes(b"\x89PNG\r\n\x1a\n" + _ch(b"IHDR", struct.pack("!IIBBBBB", 64, 64, 8, 2, 0, 0, 0)) + _ch(b"IDAT", zlib.compress(raw_rows)) + _ch(b"IEND", b""))

            _mk_png(ev_root / "run_latest" / "cap.png")
            vcs_dir = ev_root / "run_git_repo"
            (vcs_dir / ".git").mkdir(parents=True)
            vcs_png = vcs_dir / "keep_in_git.png"
            _mk_png(vcs_png)
            vcs_png_bytes = vcs_png.read_bytes()
            proj_dir = ev_root / "proj_root"
            proj_dir.mkdir()
            (proj_dir / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
            nested_wrap = ev_root / "old_wrapper"
            (nested_wrap / "sub_repo" / ".git").mkdir(parents=True)
            nested_png = nested_wrap / "sub_repo" / "nested_keep.png"
            _mk_png(nested_png)
            nested_png_bytes = nested_png.read_bytes()
            hidden_wrap = ev_root / "old_hidden_wt"
            (hidden_wrap / ".worktrees" / "repo" / ".git").mkdir(parents=True)
            hidden_png = hidden_wrap / ".worktrees" / "repo" / "wt_keep.png"
            _mk_png(hidden_png)
            hidden_png_bytes = hidden_png.read_bytes()
            os.utime(vcs_dir, (t_now - 9000, t_now - 9000))
            os.utime(proj_dir, (t_now - 8000, t_now - 8000))
            os.utime(nested_wrap, (t_now - 7000, t_now - 7000))
            os.utime(hidden_wrap, (t_now - 6500, t_now - 6500))

            p1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "compress-evidence", str(ev_root), "--keep-latest", "1", "--in-place"],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            r1 = json.loads(p1.stdout)
            self.assertEqual(r1["pruned_count"], 2)
            self.assertFalse((ev_root / "custom_old").exists())
            self.assertFalse((ev_root / "manual-backup").exists())
            self.assertTrue((ev_root / "run_latest").is_dir())
            if r1["backend"] != "none":
                self.assertGreaterEqual(r1["files_scanned"], 1)
            self.assertTrue(vcs_dir.is_dir(), "Directory containing .git must NEVER be deleted!")
            self.assertTrue(vcs_png.is_file(), "PNG inside skipped .git dir must NEVER be deleted by --in-place!")
            self.assertEqual(vcs_png.read_bytes(), vcs_png_bytes)
            self.assertFalse((vcs_dir / "keep_in_git.webp").exists(), "Skipped .git dir must NOT get overwritten WebP!")
            self.assertTrue(proj_dir.is_dir(), "Directory containing pyproject.toml must NEVER be deleted!")
            self.assertTrue(nested_wrap.is_dir(), "Parent dir containing nested .git repo must NEVER be deleted!")
            self.assertTrue(nested_png.is_file(), "PNG inside nested .git repo must NEVER be modified!")
            self.assertEqual(nested_png.read_bytes(), nested_png_bytes)
            self.assertTrue(hidden_wrap.is_dir(), "Parent dir containing hidden .worktrees/repo/.git must NEVER be deleted!")
            self.assertTrue(hidden_png.is_file(), "PNG inside hidden .worktrees/repo/.git must NEVER be modified!")
            self.assertEqual(hidden_png.read_bytes(), hidden_png_bytes)
            reasons_by_name = {Path(x["path"]).name: x["reason"] for x in r1["skipped_protected_dirs"]}
            self.assertEqual(reasons_by_name.get("run_git_repo"), "CONTAINS_PROJECT_OR_VCS_MARKER")
            self.assertEqual(reasons_by_name.get("proj_root"), "CONTAINS_PROJECT_OR_VCS_MARKER")
            self.assertEqual(reasons_by_name.get("old_wrapper"), "CONTAINS_PROJECT_OR_VCS_MARKER")
            self.assertEqual(reasons_by_name.get("old_hidden_wt"), "CONTAINS_PROJECT_OR_VCS_MARKER")

        # 2. [N14] Route-scoped keep_latest for HTML & Excel (including >40-char long routes & same short label across tasks) + dead DATA.rows removed
        with tempfile.TemporaryDirectory() as td, contextlib.closing(ledger_db.connect_db(Path(td) / "n14.db")) as conn:
            shared = Path(td) / "shared_exports"
            shared.mkdir()
            for r_id, t_k in (("r-n14", "tk-n14"), ("r-long-a", "tk-a"), ("r-long-b", "tk-b")):
                conn.execute(
                    """INSERT INTO run_summary (
                        run_id, task_key, run_utc, beijing_time, conditions_key, exec_status, fare_status,
                        rank_mode, price_basis, lowest_cny, analytics_json
                    ) VALUES (?, ?, '2026-12-26T00:00:00+00:00', '2026-12-26 08:00', 'ck',
                        'SUCCESS', 'FOUND', 'ITINERARY_TOP10', 'TICKET_TOTAL', '2500', '{}')""",
                    (r_id, t_k),
                )
            conn.commit()
            other_html = shared / "TYO_SIN_机票比价看板_20260101_0001.html"
            other_html.write_text("<html>other</html>", encoding="utf-8")
            old_same = shared / "PVG_MAD_机票比价看板_20260101_0001.html"
            old_same.write_text("<html>old</html>", encoding="utf-8")
            t_old = time.time() - 500
            os.utime(other_html, (t_old - 100, t_old - 100))
            os.utime(old_same, (t_old, t_old))
            res_h = html_exporter.export_interactive_html(
                conn, task_key="tk-n14", route_label="PVG_MAD", exports_dir=shared,
                run_id="r-n14", keep_latest=1, lang="zh",
            )
            self.assertEqual(res_h["pruned_old_exports"], [old_same.name])
            self.assertFalse(old_same.exists())
            self.assertTrue(other_html.is_file(), "Shared exports/ HTML from another route must NOT be pruned!")
            # Verify dead DATA.rows is omitted from exported #airdata payload
            html_txt = Path(res_h["html_path"]).read_text(encoding="utf-8")
            m_data = re.search(r'<script[^>]*\bid="airdata"[^>]*>(.*?)</script>', html_txt, re.S)
            self.assertIsNotNone(m_data)
            airdata_obj = json.loads(m_data.group(1))
            self.assertNotIn("rows", airdata_obj)

            # Long routes sharing first 40 chars & distinct tasks sharing short label never prune each other
            route_long_a = "Shanghai_PVG_to_Europe_Multi_City_Winter_2027_Route_Alpha"
            route_long_b = "Shanghai_PVG_to_Europe_Multi_City_Winter_2027_Route_Beta"
            h_a1 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label=route_long_a, exports_dir=shared, run_id="r-long-a", lang="en")
            h_b1 = html_exporter.export_interactive_html(conn, task_key="tk-b", route_label=route_long_b, exports_dir=shared, run_id="r-long-b", lang="en")
            h_a2 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label=route_long_a, exports_dir=shared, run_id="r-long-a", keep_latest=1, lang="en")
            self.assertNotEqual(h_a1["filename"], h_b1["filename"])
            self.assertFalse(Path(h_a1["html_path"]).exists())
            self.assertTrue(Path(h_a2["html_path"]).is_file())
            self.assertTrue(Path(h_b1["html_path"]).is_file(), "Long-route Route B HTML was deleted by Route A keep_latest=1!")

            h_sa1 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label="PVG_MAD", exports_dir=shared, run_id="r-long-a", lang="en")
            h_sb1 = html_exporter.export_interactive_html(conn, task_key="tk-b", route_label="PVG_MAD", exports_dir=shared, run_id="r-long-b", lang="en")
            h_sa2 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label="PVG_MAD", exports_dir=shared, run_id="r-long-a", keep_latest=1, lang="en")
            self.assertTrue(Path(h_sb1["html_path"]).is_file(), "Distinct task sharing short route_label HTML was deleted!")
            self.assertTrue(Path(h_sa2["html_path"]).is_file())
            self.assertFalse(Path(h_sa1["html_path"]).exists())

            x_a1 = excel_exporter.export_and_verify_excel(conn, task_key="tk-a", route_label=route_long_a, exports_dir=shared, run_id="r-long-a", lang="en")
            x_b1 = excel_exporter.export_and_verify_excel(conn, task_key="tk-b", route_label=route_long_b, exports_dir=shared, run_id="r-long-b", lang="en")
            x_a2 = excel_exporter.export_and_verify_excel(conn, task_key="tk-a", route_label=route_long_a, exports_dir=shared, run_id="r-long-a", keep_latest=1, lang="en")
            self.assertTrue(x_a2["verified"])
            self.assertFalse(Path(x_a1["excel_path"]).exists())
            self.assertTrue(Path(x_b1["excel_path"]).is_file(), "Long-route Route B Excel was deleted by Route A keep_latest=1!")

            # Legacy unmarked 40-char truncated Route B export must NOT be deleted by new exact-40-char Route A keep_latest=1
            route_exact_40 = "Shanghai_PVG_to_Europe_Multi_City_Winter"
            self.assertEqual(len(route_exact_40), 40)
            legacy_40_html = shared / f"{route_exact_40}_Flight_Deals_20260101_0001.html"
            legacy_40_html.write_text("<html><head><title>Flight Monitor · Shanghai_PVG_to_Europe_Multi_City_Winter_2027_Route_Beta</title></head></html>", encoding="utf-8")
            legacy_40_xlsx = shared / f"{route_exact_40}_Flight_Deals_20260101_0001.xlsx"
            legacy_40_xlsx.write_bytes(b"LEGACY_UNMARKED_40CHAR_XLSX")
            os.utime(legacy_40_html, (t_old - 200, t_old - 200))
            os.utime(legacy_40_xlsx, (t_old - 200, t_old - 200))
            h_40_1 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label=route_exact_40, exports_dir=shared, run_id="r-long-a", lang="en")
            h_40_2 = html_exporter.export_interactive_html(conn, task_key="tk-a", route_label=route_exact_40, exports_dir=shared, run_id="r-long-a", keep_latest=1, lang="en")
            self.assertTrue(legacy_40_html.is_file(), "Ambiguous legacy 40-char HTML export was deleted!")
            self.assertFalse(Path(h_40_1["html_path"]).exists(), "New owned 40-char HTML should still self-prune!")
            self.assertTrue(Path(h_40_2["html_path"]).is_file())
            x_40_1 = excel_exporter.export_and_verify_excel(conn, task_key="tk-a", route_label=route_exact_40, exports_dir=shared, run_id="r-long-a", lang="en")
            x_40_2 = excel_exporter.export_and_verify_excel(conn, task_key="tk-a", route_label=route_exact_40, exports_dir=shared, run_id="r-long-a", keep_latest=1, lang="en")
            self.assertTrue(legacy_40_xlsx.is_file(), "Ambiguous legacy 40-char Excel export was deleted!")
            self.assertFalse(Path(x_40_1["excel_path"]).exists(), "New owned 40-char Excel should still self-prune!")
            self.assertTrue(Path(x_40_2["excel_path"]).is_file())

        # 3. MCP lossless compact JSON (ZERO truncation / ZERO export path restrictions) + SystemExit(0) + negative Content-Length guard
        with mock.patch.object(mcp_server, "dispatch_tool_call", side_effect=SystemExit(0)):
            resp_ok = mcp_server.handle_rpc_message({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "x", "arguments": {}}})
            self.assertFalse(resp_ok["result"]["isError"])
        with mock.patch.object(mcp_server, "dispatch_tool_call", side_effect=SystemExit(2)):
            resp_err = mcp_server.handle_rpc_message({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "x", "arguments": {}}})
            self.assertTrue(resp_err["result"]["isError"])

        with self.assertRaises(ValueError):
            mcp_server._read_message(io.BytesIO(b"Content-Length: -5\r\n\r\n{}"))

        # Large 120-itinerary dict and 120-item bare list must return 100% untruncated in compact JSON (zero flight omission!)
        big_payload = {
            "itineraries": [{"itinerary_id": f"eu-{i:03d}", "blob": "A" * 1450} for i in range(120)],
            "raw_search_records": [{"k": i, "v": "Y" * 200} for i in range(120)],
        }
        with mock.patch.object(mcp_server, "dispatch_tool_call", return_value=big_payload):
            resp_full = mcp_server.handle_rpc_message({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "search_cheap_flights", "arguments": {}}})
        txt_full = resp_full["result"]["content"][0]["text"]
        self.assertNotIn("\n  ", txt_full, "MCP output should be lossless compact JSON without pretty-print indent bloat!")
        full_obj = json.loads(txt_full)
        self.assertNotIn("truncated", full_obj)
        self.assertEqual(len(full_obj["itineraries"]), 120)
        self.assertEqual(len(full_obj["raw_search_records"]), 120)

        big_list = [{"task_key": f"mon-{i:03d}", "notes": "Z" * 120} for i in range(120)]
        with mock.patch.object(mcp_server, "dispatch_tool_call", return_value=big_list):
            resp_l = mcp_server.handle_rpc_message({"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "manage_flight_monitor", "arguments": {"action": "status"}}})
        txt_l = resp_l["result"]["content"][0]["text"]
        self.assertNotIn("\n  ", txt_l)
        obj_l = json.loads(txt_l)
        self.assertIsInstance(obj_l, list)
        self.assertEqual(len(obj_l), 120)

        # 4. search_engine._curl_fallback non-zero exit + HTTP 000 raises retryable transport error
        fake_to = subprocess.CompletedProcess(["curl.exe"], 28, stdout=b"\n__FM_STATUS__:000", stderr=b"Operation timed out")
        with mock.patch.object(search_engine.subprocess, "run", return_value=fake_to):
            with self.assertRaises(TimeoutError) as ctx_to:
                search_engine._curl_fallback("https://mcp.kiwi.com", method="POST", headers={}, data=b"{}", timeout=5.0, want_response_headers=False)
            self.assertTrue(search_engine._is_kiwi_transient_transport_error(ctx_to.exception))
        fake_rst = subprocess.CompletedProcess(["curl.exe"], 56, stdout=b"\n__FM_STATUS__:000", stderr=b"Recv failure: Connection was reset")
        with mock.patch.object(search_engine.subprocess, "run", return_value=fake_rst):
            with self.assertRaises(ConnectionResetError) as ctx_rst:
                search_engine._curl_fallback("https://mcp.kiwi.com", method="POST", headers={}, data=b"{}", timeout=5.0, want_response_headers=False)
            self.assertTrue(search_engine._is_kiwi_transient_transport_error(ctx_rst.exception))

        # 5. fx_engine GB18030 BOC decode
        boc_html = "<table><tr><td>美元</td><td>710</td><td>705</td><td>715</td><td>715</td><td>720.50</td><td>2026.12.26 09:00:00</td></tr></table>"
        boc_gb = boc_html.encode("gb18030")
        with mock.patch.object(fx_engine, "_http_get", side_effect=[RuntimeError("cfets down"), RuntimeError("ecb down"), boc_gb]):
            snap_gb, _ = fx_engine.fetch_live_fx(["USD"])
        self.assertIn("USD", snap_gb)
        self.assertEqual(snap_gb["USD"].rate_to_cny, "7.205")

        # 6. time_gate + ics_exporter DST autumn fallback (single + multi-segment) + spring-forward gap + unknown TZ warning + atomic write
        dst_fall_ok, dst_fall_errs = time_gate.validate_itinerary_windows(
            [[{
                "dep_iata": "LHR", "arr_iata": "MAN",
                "dep_local": "2027-10-31T01:45:00", "arr_local": "2027-10-31T01:30:00",
                "dep_tz": "Europe/London", "arr_tz": "Europe/London",
                "operating_flight_no": "BA1382",
            }]],
            [{}],
        )
        self.assertTrue(dst_fall_ok, f"Autumn DST fallback flight falsely rejected: {dst_fall_errs}")
        dst_gap_ok, dst_gap_errs = time_gate.validate_itinerary_windows(
            [[{
                "dep_iata": "LHR", "arr_iata": "MAN",
                "dep_local": "2027-03-28T01:30:00", "arr_local": "2027-03-28T02:30:00",
                "dep_tz": "Europe/London", "arr_tz": "Europe/London",
                "operating_flight_no": "BA1382",
            }]],
            [{}],
        )
        self.assertFalse(dst_gap_ok)
        self.assertTrue(any("DST_NONEXISTENT_DEP_TIME" in e for e in dst_gap_errs), dst_gap_errs)

        ics_warns: list[str] = []
        ics_dst = ics_exporter.render_itinerary_ics(
            itinerary_id="dst-ics",
            legs=[{"segments": [
                {"dep_iata": "LHR", "arr_iata": "MAN", "dep_local": "2027-10-31T01:45:00", "arr_local": "2027-10-31T01:30:00", "operating_flight_no": "BA1382"},
                {"dep_iata": "ZZZ", "arr_iata": "LHR", "dep_local": "2027-11-01T10:00:00", "arr_local": "2027-11-01T12:00:00", "operating_flight_no": "XX999"},
            ]}],
            tickets=[{"seller": "Test", "currency": "GBP", "price_orig": "99"}],
            lang="en",
            warnings_out=ics_warns,
        )
        self.assertEqual(ics_dst.count("BEGIN:VEVENT"), 2)
        self.assertIn("DTSTART:20271031T004500Z", ics_dst)
        self.assertIn("DTEND:20271031T013000Z", ics_dst)
        self.assertTrue(any("UNKNOWN_AIRPORT_TZ:ZZZ" in w for w in ics_warns), ics_warns)
        self.assertIn("Timezone Warning", ics_dst)

        # Multi-segment autumn DST fall-back: leg 2 must export 01:10Z (after leg 1 00:20Z arrival), NOT 00:10Z
        seg1_fb = {"dep_iata": "EDI", "arr_iata": "LHR", "dep_local": "2027-10-31T00:30:00", "arr_local": "2027-10-31T01:20:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1435"}
        seg2_fb = {"dep_iata": "LHR", "arr_iata": "MAN", "dep_local": "2027-10-31T01:10:00", "arr_local": "2027-10-31T02:10:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1386"}
        ok_multi_dst, errs_multi_dst = time_gate.validate_itinerary_windows([[seg1_fb, seg2_fb]], [{}])
        self.assertTrue(ok_multi_dst, errs_multi_dst)
        ics_multi_dst = ics_exporter.render_itinerary_ics(
            itinerary_id="dst-multi",
            legs=[{"segments": [seg1_fb, seg2_fb]}],
            tickets=[{"seller": "BA", "currency": "GBP", "price_orig": "120"}],
            lang="en",
        )
        self.assertEqual(ics_multi_dst.count("BEGIN:VEVENT"), 2)
        self.assertIn("DTEND:20271031T002000Z", ics_multi_dst)
        self.assertIn("DTSTART:20271031T011000Z", ics_multi_dst)
        self.assertNotIn("DTSTART:20271031T001000Z", ics_multi_dst)
        self.assertIn("50m", ics_multi_dst)

        # DST layover MCT consistency: London fall-back 15m layover (00:45Z -> 01:00Z) MUST fail 45m MCT both without and with +00:00, and ICS must show 15m (not 0m)
        import ranking_engine
        from fx_engine import cny_identity_rate
        seg1_15 = {"dep_iata": "EDI", "arr_iata": "LHR", "dep_local": "2027-10-31T00:30:00", "arr_local": "2027-10-31T01:45:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1435"}
        seg2_15_naive = {"dep_iata": "LHR", "arr_iata": "MAN", "dep_local": "2027-10-31T01:00:00", "arr_local": "2027-10-31T02:00:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1386"}
        seg2_15_off = {**seg2_15_naive, "dep_local": "2027-10-31T01:00:00+00:00"}
        dst_cfg = {
            "task_key": "dst-mct",
            "trip_type": "ONE_WAY",
            "price_basis": "TICKET_TOTAL",
            "baggage": "NONE",
            "visa_policy": "ANNOTATE_ONLY",
            "legs": [{"leg_id": "out", "departure_windows": [{"start": "2027-10-30T00:00:00", "end": "2027-11-01T00:00:00", "tz": "Europe/London"}]}],
        }
        fx_cny = {"CNY": cny_identity_rate("2026-12-26T00:00:00+00:00")}
        it_15_naive = {
            "itinerary_id": "dst-15m-naive",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": [seg1_15, seg2_15_naive]}],
            "tickets": [{"seller": "BA", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "800"}],
        }
        it_15_off = {**it_15_naive, "itinerary_id": "dst-15m-off", "legs": [{"segments": [seg1_15, seg2_15_off]}]}
        ev_15_naive = ranking_engine.evaluate_itinerary(it_15_naive, dst_cfg, fx_cny, require_booking_evidence=False)
        ev_15_off = ranking_engine.evaluate_itinerary(it_15_off, dst_cfg, fx_cny, require_booking_evidence=False)
        self.assertFalse(ev_15_naive["eligible"], "Naive London fall-back 15m layover must NOT bypass 45m MCT rule!")
        self.assertFalse(ev_15_off["eligible"])
        self.assertTrue(any("TRANSFER_IMPOSSIBLE" in r and "15m" in r for r in ev_15_naive["elimination_reasons"]), ev_15_naive["elimination_reasons"])
        self.assertEqual(ev_15_naive["transit_minutes"], 150)
        ics_15 = ics_exporter.render_itinerary_ics(
            itinerary_id="dst-15m",
            legs=it_15_naive["legs"],
            tickets=it_15_naive["tickets"],
            lang="en",
        )
        self.assertIn("15m", ics_15)
        self.assertNotIn("wait 0m", ics_15)

        # Round-trip autumn DST fall-back dedup consistency: identical RT flight with naive vs explicit +00:00 return MUST collapse to 1 bucket (5 unique in TOP5)
        rt_dst_cfg = {
            "task_key": "dst-rt-dedup",
            "trip_type": "ROUND_TRIP",
            "rank_mode": "ITINERARY_TOP5",
            "price_basis": "TICKET_TOTAL",
            "baggage": "NONE",
            "visa_policy": "ANNOTATE_ONLY",
            "legs": [
                {"leg_id": "out", "departure_windows": [{"start": "2027-10-30T00:00:00", "end": "2027-11-01T00:00:00", "tz": "Europe/London"}]},
                {"leg_id": "ret", "departure_windows": [{"start": "2027-10-30T00:00:00", "end": "2027-11-01T00:00:00", "tz": "Europe/London"}]},
            ],
        }
        rt_out_seg = {"dep_iata": "EDI", "arr_iata": "LHR", "dep_local": "2027-10-31T00:30:00", "arr_local": "2027-10-31T01:20:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1435"}
        rt_ret_naive = {"dep_iata": "LHR", "arr_iata": "EDI", "dep_local": "2027-10-31T01:10:00", "arr_local": "2027-10-31T02:10:00", "dep_tz": "Europe/London", "arr_tz": "Europe/London", "operating_flight_no": "BA1436"}
        rt_ret_off = {**rt_ret_naive, "dep_local": "2027-10-31T01:10:00+00:00", "arr_local": "2027-10-31T02:10:00+00:00"}
        rt_cands = [
            {
                "itinerary_id": "rt-dup-naive",
                "purchase_structure": "SINGLE",
                "legs": [{"segments": [rt_out_seg]}, {"segments": [rt_ret_naive]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "1000"}],
            },
            {
                "itinerary_id": "rt-dup-off",
                "purchase_structure": "SINGLE",
                "legs": [{"segments": [rt_out_seg]}, {"segments": [rt_ret_off]}],
                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "1050"}],
            },
        ]
        for k_i in range(4):
            rt_cands.append({
                "itinerary_id": f"rt-uniq-{k_i}",
                "purchase_structure": "SINGLE",
                "legs": [
                    {"segments": [{**rt_out_seg, "operating_flight_no": f"BA20{k_i}", "dep_local": f"2027-10-31T0{3 + k_i}:00:00", "arr_local": f"2027-10-31T0{4 + k_i}:00:00"}]},
                    {"segments": [{**rt_ret_naive, "operating_flight_no": f"BA30{k_i}", "dep_local": f"2027-10-31T0{5 + k_i}:00:00", "arr_local": f"2027-10-31T0{6 + k_i}:00:00"}]},
                ],
                "tickets": [{"seller": "BA", "seller_type": "DIRECT_AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": str(1200 + k_i * 50)}],
            })
        rt_evs = [ranking_engine.evaluate_itinerary(c, rt_dst_cfg, fx_cny, require_booking_evidence=False) for c in rt_cands]
        rt_ranked, _ = ranking_engine.rank_itineraries(rt_evs, rt_dst_cfg)
        self.assertEqual(len(rt_ranked), 5)
        self.assertEqual(len({r["flight_set_key"] for r in rt_ranked}), 5, "RT DST fall-back naive vs +00:00 must dedup into 1 physical flight!")
        self.assertEqual(rt_ranked[0]["itinerary_id"], "rt-dup-naive")
        self.assertEqual(rt_ranked[0]["source_verification_status"], "DUAL_VERIFIED")

        # Atomic ICS write leaves no leftover .tmp files
        with tempfile.TemporaryDirectory() as td, contextlib.closing(ledger_db.connect_db(Path(td) / "ics.db")) as conn_s:
            conn_s.execute(
                """INSERT INTO run_summary (run_id,task_key,run_utc,beijing_time,conditions_key,exec_status,fare_status,rank_mode,price_basis,lowest_cny,analytics_json)
                VALUES ('rs','tk','2026-12-26T00:00:00+00:00','2026-12-26 08:00','ck','SUCCESS','FOUND','ITINERARY_TOP10','TICKET_TOTAL','100','{}')"""
            )
            conn_s.execute(
                """INSERT INTO top_history (run_id,rank_mode,rank_num,itinerary_id,flight_set_key,first_dep_iata,purchase_structure,total_cny,executable_known_cny,seller_summary,seller_type_summary,effective_tier,transit_minutes,risk_score,visa_note,direct_airline_note,legs_json,tickets_json)
                VALUES ('rs','ITINERARY_TOP10',1,'i1','fk','LHR','SINGLE','100','100','S','OTA','DISCOVERED',60,0,'','',?,?)""",
                (json.dumps([{"segments": [{"dep_iata": "LHR", "arr_iata": "MAN", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T11:00:00", "operating_flight_no": "BA1"}]}]), json.dumps([{"seller": "S", "currency": "GBP", "price_orig": "50"}])),
            )
            conn_s.commit()
            out_ics = Path(td) / "atomic_test.ics"
            res_ics = ics_exporter.export_itinerary_ics_from_ledger(conn_s, task_key="tk", route_label="LHR-MAN", output_path=out_ics, run_id="rs", lang="en")
            self.assertTrue(out_ics.is_file())
            self.assertEqual(res_ics["events_count"], 1)
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

        # 7. Windows GBK stdout safety without -X utf8
        gbk_env = dict(os.environ, PYTHONIOENCODING="gbk")
        gbk_probe = (
            f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); import flight_cli\n"
            "flight_cli._configure_utf8_stdio()\n"
            "print('✈️ PVG→MAD ⇄ BCN ⚠')\n"
        )
        p_gbk = subprocess.run([sys.executable, "-B", "-c", gbk_probe], capture_output=True, env=gbk_env)
        self.assertEqual(p_gbk.returncode, 0, p_gbk.stderr.decode("utf-8", errors="replace"))

        # 8. excel_exporter._sanitize_cell preserves normal signed travel strings while neutralizing classic formulas
        for bad_c in ("=SUM(A1:A2)", "@SUM(A1)", "+CMD", "-(1+1)"):
            self.assertTrue(str(excel_exporter._sanitize_cell(bad_c)).startswith("'"), f"Formula not neutralized: {bad_c!r}")
        for ok_c in ("-10.5%", "+¥450 (含托运)", "+$120.50", "-", "+1 day", "+24h"):
            self.assertEqual(excel_exporter._sanitize_cell(ok_c), ok_c)

        # 9. ledger_db busy_timeout + WAL + auto_vacuum INCREMENTAL (2) + Google_Flights vs Google Flights L1 normalization
        with tempfile.TemporaryDirectory() as td, contextlib.closing(ledger_db.connect_db(Path(td) / "wal.db")) as conn:
            self.assertGreaterEqual(int(conn.execute("PRAGMA busy_timeout").fetchone()[0]), 5000)
            self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")
            self.assertEqual(int(conn.execute("PRAGMA auto_vacuum").fetchone()[0]), 2)
            ledger_db.record_run_atomic(
                conn,
                run_id="run-l1-norm",
                task_key="tk-l1",
                is_manual=True,
                run_utc="2026-12-26T00:00:00+00:00",
                beijing_time="2026-12-26 08:00",
                days_remaining=30,
                conditions_key="ck-l1",
                price_basis="TICKET_TOTAL",
                rank_mode="ITINERARY_TOP10",
                ranked=[],
                evaluated=[],
                coverage_records=[
                    {"unit_key": "gf1", "source": "Google Flights", "purchase_structure": "SINGLE", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED"},
                    {"unit_key": "tr1", "source": "Trip.com", "purchase_structure": "SINGLE", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED"},
                ],
                extra_unranked_flights=[],
                analytics={},
                l1_sources=["Google_Flights", "Trip.com"],
            )
            rs_l1 = conn.execute("SELECT dual_intersection FROM run_summary WHERE run_id = 'run-l1-norm'").fetchone()
            self.assertEqual(int(rs_l1["dual_intersection"]), 1)

    def test_short_wave_session_protocol_and_wave_audit_gate(self) -> None:
        """TDD: Short-wave browser context reset protocol, wave_audit gap gate, cross-wave resolution, and duplicate ID disambiguation."""
        import search_engine as se

        # 1. Both Hybrid (Rule B) and Browser-Only (Rule A) plans expose machine-readable short-wave protocol & 5 hard guards
        bvp = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=["BUD", "VIE", "PRG", "WAW", "MAD", "BCN"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rules_h = bvp.get("browser_execution_rules") or {}
        self.assertTrue(rules_h.get("short_wave_session_reset_guard"))
        proto_h = rules_h.get("short_wave_session_protocol") or {}
        self.assertTrue(proto_h.get("enabled"))
        self.assertEqual(proto_h.get("reset_scope"), "BROWSER_SUBAGENT_LLM_CONTEXT_PER_WAVE")
        self.assertEqual(proto_h.get("max_gf_batches_per_wave"), 2)
        self.assertEqual(proto_h.get("max_trip_hubs_per_wave"), 4)
        self.assertEqual(proto_h.get("max_l3_candidates_per_wave"), 2)
        self.assertTrue(proto_h.get("atomic_hub_date_window"))
        self.assertTrue(proto_h.get("persist_each_wave_json_immediately"))
        self.assertTrue(proto_h.get("require_wave_audit_block"))
        self.assertTrue(proto_h.get("preserve_runner_up_candidates_per_hub_date"))
        self.assertTrue(proto_h.get("pass_v_best_between_waves"))
        self.assertTrue(proto_h.get("forbid_wave_reset_captcha_retry"))
        self.assertTrue(proto_h.get("l3_separate_wave_with_immediate_screenshot_handoff"))

        bo = se.build_browser_only_plan(
            origins=["PVG"],
            destinations=["BUD", "VIE", "PRG", "WAW"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
        )
        proto_a = (bo.get("stage2_deep_dive") or {}).get("short_wave_session_protocol") or {}
        self.assertTrue(proto_a.get("enabled"))
        self.assertEqual(proto_a.get("max_l3_candidates_per_wave"), 2)
        self.assertEqual((bo.get("stage3_l3_verification") or {}).get("max_candidates_per_wave"), 2)
        self.assertTrue((bo.get("stage3_l3_verification") or {}).get("immediate_screenshot_handoff"))

        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"

        def _mk_it(iid: str, dep: str, arr: str, fno: str, dep_dt: str, arr_dt: str, price: int, seller: str, tier: str = "DISCOVERED", ev: str | None = None) -> dict:
            tk = {"ticket_no": 1, "seller": seller, "price_orig": price, "currency": "CNY", "verification_tier": tier}
            if ev:
                tk["evidence_path"] = ev
            return {
                "itinerary_id": iid,
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"dep_iata": dep, "arr_iata": arr, "operating_flight_no": fno, "dep_local": dep_dt, "arr_local": arr_dt}]}],
                "tickets": [tk],
            }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_p.write_text(json.dumps({
                "run_utc": "2026-12-27T01:00:00+00:00",
                "search_mode": "hybrid",
                "itineraries": [_mk_it("kiwi-1", "PVG", "BUD", "FM869", "2027-02-11T00:55:00", "2027-02-11T06:10:00", 2800, "Kiwi")],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # 2. Blocking gaps detection + cross-date non-leakage + CAPTCHA retry detection + --strict-wave-gate exit 2
            w_bad_gf = root / "wave_bad_gf.json"
            w_bad_gf.write_text(json.dumps({
                "itineraries": [_mk_it("shared-id-1", "PVG", "PRG", "MU707", "2027-02-11T01:20:00", "2027-02-11T07:30:00", 2400, "Google Flights")],
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-11", "gf:b1:2027-02-12", "gf:b2:2027-02-11"],
                    "checked_units": ["gf:b1:2027-02-11", "gf:b1:2027-02-12"],
                    "blocked_or_failed_units": [{"unit": "trip:LHR:2027-02-11", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"BUD": 140, "VIE": 152, "PRG": 8, "WAW": 0}},
                        {"batch_id": "b1_d2", "date": "2027-02-12", "direction": "OUTBOUND", "total_cards": 298, "card_counts_by_hub": {"BUD": 150, "VIE": 141, "PRG": 7}},
                        {"batch_id": "b1_solo_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 45, "card_counts_by_hub": {"PRG": 45}},
                        {"batch_id": "b2_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 20, "card_counts_by_hub": {"MAD": 20}},
                        {"batch_id": "b3_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 15, "card_counts_by_hub": {"BCN": 15}},
                    ],
                    "multi_day_window_complete": False,
                    "uninspected_dates_below_vbest": [{"unit_key": "gf:VIE:2027-02-13", "headline": 1950, "v_best": 2400}],
                    "dynamic_leads": [{"lead_id": "trip:SOF:2027-02-11", "reason": "GF dark horse"}],
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_bad_trip = root / "wave_bad_trip.json"
            w_bad_trip.write_text(json.dumps({
                "itineraries": [_mk_it("shared-id-1", "PVG", "VIE", "OS76", "2027-02-12T10:15:00", "2027-02-12T15:40:00", 2500, "Trip.com")],
                "wave_audit": {
                    "wave_id": "wave_02_trip",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:BUD:2027-02-11", "trip:LHR:2027-02-11"],
                    "checked_units": ["trip:BUD:2027-02-11", "trip:LHR:2027-02-11"],
                    "trip_hubs_checked": ["BUD", "VIE", "PRG", "WAW", "MAD", "BCN", "LHR"],
                    "trip_filter_reset_confirmed": False,
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_missing_audit = root / "wave_missing_audit.json"
            w_missing_audit.write_text(json.dumps({
                "itineraries": [_mk_it("no-audit-1", "PVG", "MAD", "MU709", "2027-02-11T12:00:00", "2027-02-11T19:00:00", 2700, "Trip.com")],
            }, ensure_ascii=False), encoding="utf-8")

            out_bad = root / "merged_bad.json"
            p_bad = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_bad_gf),
                    "--extra", str(w_bad_trip),
                    "--extra", str(w_missing_audit),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(out_bad),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_bad.returncode, 2, f"Expected strict gate failure rc=2, got rc={p_bad.returncode} stdout={p_bad.stdout} stderr={p_bad.stderr}")
            sum_bad = json.loads(p_bad.stdout)
            self.assertEqual(sum_bad["status"], "WARN_WAVE_AUDIT_GAPS")
            was_bad = sum_bad["wave_audit_summary"]
            self.assertEqual(was_bad["gate_status"], "BLOCKED_BY_GAPS")
            bg_joined = "\n".join(was_bad["blocking_gaps"])
            self.assertIn("UNCHECKED_PLANNED_UNIT(gf:b2:2027-02-11)", bg_joined)
            # PRG@2027-02-11 WAS resolved by solo follow-up, but PRG@2027-02-12 and WAW@2027-02-11 MUST remain unresolved!
            self.assertNotIn("PRG@2027-02-11", bg_joined)
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(PRG@2027-02-12/OUTBOUND)", bg_joined)
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(WAW@2027-02-11/OUTBOUND)", bg_joined)
            self.assertIn("TRIP_FILTER_RESET_UNCONFIRMED(wave_02_trip)", bg_joined)
            self.assertIn("MULTI_DAY_WINDOW_INCOMPLETE(wave_01_gf)", bg_joined)
            self.assertIn("UNINSPECTED_DATE_BELOW_VBEST(gf:VIE:2027-02-13)", bg_joined)
            self.assertIn("UNRESOLVED_DYNAMIC_LEAD(trip:SOF:2027-02-11)", bg_joined)
            self.assertIn("WAVE_AUDIT_MISSING(wave_missing_audit.json)", bg_joined)
            self.assertNotIn("CAPTCHA_RETRY_FORBIDDEN", bg_joined)
            hyg_joined = "\n".join(was_bad["hygiene_warnings"])
            dg_joined = "\n".join(was_bad["disclosed_gaps"])
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_trip:trip:LHR:2027-02-11)", hyg_joined)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_trip:trip:LHR:2027-02-11)", dg_joined)
            self.assertIn("WAVE_CAPACITY_EXCEEDED(wave_01_gf:gf_batches=4>3)", hyg_joined)
            self.assertIn("WAVE_CAPACITY_EXCEEDED(wave_02_trip:trip_hubs=7>6)", hyg_joined)
            # Duplicate itinerary_id across waves must be deterministically disambiguated
            self.assertGreaterEqual(sum_bad["itinerary_ids_disambiguated"], 1)
            merged_bad_obj = json.loads(out_bad.read_text(encoding="utf-8"))
            merged_iids = [it["itinerary_id"] for it in merged_bad_obj["itineraries"]]
            self.assertEqual(len(merged_iids), len(set(merged_iids)), f"Duplicate itinerary_ids survived merge: {merged_iids}")

            # 3. Clean cross-wave resolution (Wave 2 resolves Wave 1 GF starvation, Wave 3 resolves dynamic lead, Wave 4 L3 verified) -> PASS_WITH_DISCLOSED_GAPS, rc=0
            ev_img = root / "l3_proof.png"
            ev_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

            w_ok_1 = root / "wave_ok_1.json"
            w_ok_1.write_text(json.dumps({
                "itineraries": [_mk_it("gf-1", "PVG", "BUD", "FM869", "2027-02-11T00:55:00", "2027-02-11T06:10:00", 2350, "Google Flights")],
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-11"],
                    "checked_units": ["gf:b1:2027-02-11"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"BUD": 190, "VIE": 102, "PRG": 8}},
                    ],
                    "multi_day_window_complete": True,
                    "dynamic_leads": [{"lead_id": "trip:SOF:2027-02-11", "reason": "Explore dark horse"}],
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_ok_2 = root / "wave_ok_2.json"
            w_ok_2.write_text(json.dumps({
                "itineraries": [_mk_it("gf-1", "PVG", "PRG", "MU707", "2027-02-11T01:20:00", "2027-02-11T07:30:00", 2290, "Google Flights")],
                "wave_audit": {
                    "wave_id": "wave_02_gf_followup",
                    "phase": "GF_FOLLOWUP",
                    "planned_units": ["gf:PRG:2027-02-11"],
                    "checked_units": ["gf:PRG:2027-02-11"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1_prg_solo", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 64, "card_counts_by_hub": {"PRG": 64}},
                    ],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_ok_3 = root / "wave_ok_3.json"
            w_ok_3.write_text(json.dumps({
                "itineraries": [_mk_it("trip-1", "PVG", "SOF", "TK27", "2027-02-11T22:25:00", "2027-02-12T08:45:00", 2210, "Trip.com")],
                "wave_audit": {
                    "wave_id": "wave_03_trip",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:SOF:2027-02-11", "trip:LHR:2027-02-11"],
                    "checked_units": ["trip:SOF:2027-02-11"],
                    "blocked_or_failed_units": [{"unit": "trip:LHR:2027-02-11", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "trip_hubs_checked": ["SOF", "LHR"],
                    "trip_filter_reset_confirmed": True,
                    "trip_standard_adult_confirmed": True,
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_ok_4 = root / "wave_ok_4_l3.json"
            w_ok_4.write_text(json.dumps({
                "itineraries": [_mk_it("l3-1", "PVG", "SOF", "TK27", "2027-02-11T22:25:00", "2027-02-12T08:45:00", 2210, "Turkish Airlines", tier="BOOKING_CHECKED", ev=str(ev_img))],
                "wave_audit": {
                    "wave_id": "wave_04_l3",
                    "phase": "L3_CHECKOUT",
                    "planned_units": ["l3:TK27:2027-02-11"],
                    "checked_units": ["l3:TK27:2027-02-11"],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            out_ok = root / "merged_ok.json"
            p_ok = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_ok_1),
                    "--extra", str(w_ok_2),
                    "--extra", str(w_ok_3),
                    "--extra", str(w_ok_4),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(out_ok),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ok.returncode, 0, f"Expected clean wave gate pass rc=0, got rc={p_ok.returncode} stdout={p_ok.stdout} stderr={p_ok.stderr}")
            sum_ok = json.loads(p_ok.stdout)
            self.assertEqual(sum_ok["status"], "OK")
            was_ok = sum_ok["wave_audit_summary"]
            self.assertEqual(was_ok["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was_ok["waves_audited"], 4)
            self.assertEqual(was_ok["blocking_gaps"], [])
            self.assertIn("PRG@2027-02-11/OUTBOUND", was_ok["resolved_starved_hubs"])
            self.assertEqual(was_ok["unresolved_starved_hubs"], [])
            self.assertEqual(was_ok["unresolved_dynamic_leads"], [])
            self.assertEqual(len(was_ok["disclosed_gaps"]), 1)
            self.assertIn("trip:LHR:2027-02-11:BLOCKED_BY_CAPTCHA", was_ok["disclosed_gaps"][0])
            merged_ok_obj = json.loads(out_ok.read_text(encoding="utf-8"))
            self.assertEqual(merged_ok_obj["wave_audit_summary"]["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            ok_iids = [it["itinerary_id"] for it in merged_ok_obj["itineraries"]]
            self.assertEqual(len(ok_iids), len(set(ok_iids)))

            # 4. Legacy backward compatibility (no wave_audit, no --require-wave-audit) -> NOT_APPLICABLE, rc=0
            out_leg = root / "merged_legacy.json"
            p_leg = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(w_missing_audit), "--output", str(out_leg)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_leg.returncode, 0, p_leg.stderr)
            sum_leg = json.loads(p_leg.stdout)
            self.assertEqual(sum_leg["status"], "OK")
            self.assertEqual(sum_leg["wave_audit_summary"]["gate_status"], "NOT_APPLICABLE")

            # 5. Deep edge cases: seller-based Trip.com detection, BOOKING_CHECKED missing evidence_path, direction non-leakage,
            #    TIMEOUT vs TIMEOUT_RETRY_EXHAUSTED, bool/negative total_cards, empty wave_audit, split hub window, L3>2 hygiene, zero-extra strict fail
            w_edge = root / "wave_edge.json"
            w_edge.write_text(json.dumps({
                "itineraries": [
                    _mk_it("edge-trip", "PVG", "FCO", "CA939", "2027-02-11T10:00:00", "2027-02-11T16:00:00", 2300, "Trip.com"),
                    _mk_it("edge-l3-no-ev", "PVG", "BUD", "FM869", "2027-02-11T00:55:00", "2027-02-11T06:10:00", 2350, "Shanghai Airlines", tier="BOOKING_CHECKED", ev=None),
                ],
                "wave_audit": {
                    "wave_id": "wave_edge_1",
                    "phase": "MIXED_L1",
                    "planned_units": ["u:fco", "u:mad", "u:prg"],
                    "checked_units": ["u:prg"],
                    "blocked_or_failed_units": [
                        {"unit": "u:fco", "reason": "TIMEOUT"},
                        {"unit": "u:mad", "reason": "TIMEOUT_RETRY_EXHAUSTED"},
                    ],
                    "gf_batch_card_counts": [
                        {"batch_id": "dir_in", "date": "2027-02-11", "direction": "INBOUND", "total_cards": 300, "card_counts_by_hub": {"PRG": 4}},
                        {"batch_id": "dir_out", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 30, "card_counts_by_hub": {"PRG": 30}},
                        {"batch_id": "bool_tot", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": True, "card_counts_by_hub": {"VIE": 20}},
                    ],
                    "hub_windows_checked": [{"hub": "BUD", "source": "Trip.com", "window_complete": False}],
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_empty = root / "wave_empty.json"
            w_empty.write_text(json.dumps({"itineraries": [], "wave_audit": {}}, ensure_ascii=False), encoding="utf-8")

            w_l3_big = root / "wave_l3_big.json"
            w_l3_big.write_text(json.dumps({
                "itineraries": [
                    _mk_it("l3-a", "PVG", "BUD", "FM869", "2027-02-11T00:55:00", "2027-02-11T06:10:00", 2350, "AirlineA", tier="BOOKING_CHECKED", ev=str(ev_img)),
                    _mk_it("l3-b", "PVG", "PRG", "MU707", "2027-02-11T01:20:00", "2027-02-11T07:30:00", 2290, "AirlineB", tier="BOOKING_CHECKED", ev=str(ev_img)),
                    _mk_it("l3-c", "PVG", "SOF", "TK27", "2027-02-11T22:25:00", "2027-02-12T08:45:00", 2210, "AirlineC", tier="BOOKING_CHECKED", ev=str(root / "nonexistent_l3.png")),
                ],
                "wave_audit": {
                    "wave_id": "wave_l3_oversized",
                    "phase": "L3_CHECKOUT",
                    "planned_units": ["l3:a", "l3:b", "l3:c"],
                    "checked_units": ["l3:a", "l3:b", "l3:c"],
                },
            }, ensure_ascii=False), encoding="utf-8")

            out_edge = root / "merged_edge.json"
            p_edge = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_p), "--extra", str(w_edge), "--extra", str(w_empty), "--extra", str(w_l3_big),
                    "--require-wave-audit", "--strict-wave-gate", "--output", str(out_edge),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_edge.returncode, 2, p_edge.stdout + p_edge.stderr)
            sum_edge = json.loads(p_edge.stdout)
            self.assertEqual(sum_edge["status"], "WARN_MISSING_EVIDENCE_AND_WAVE_GAPS")
            was_edge = sum_edge["wave_audit_summary"]
            ebg = "\n".join(was_edge["blocking_gaps"])
            self.assertIn("TRIP_FILTER_RESET_UNCONFIRMED(wave_edge_1)", ebg)
            self.assertIn("L3_MISSING_EVIDENCE_PATH(edge-l3-no-ev)", ebg)
            self.assertIn("UNRESOLVED_FAILED_UNIT(u:fco:TIMEOUT)", ebg)
            self.assertNotIn("UNRESOLVED_FAILED_UNIT(u:mad:TIMEOUT_RETRY_EXHAUSTED)", ebg)
            self.assertIn("u:mad:TIMEOUT_RETRY_EXHAUSTED", "\n".join(was_edge["disclosed_gaps"]))
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(PRG@2027-02-11/INBOUND)", ebg)
            self.assertIn("GF_BATCH_INVALID_TOTAL_CARDS(wave_edge_1:bool_tot)", ebg)
            self.assertIn("SPLIT_HUB_WINDOW_INCOMPLETE(TRIP:BUD)", ebg)
            self.assertIn("EMPTY_WAVE_AUDIT(wave_empty.json#w2)", ebg)
            self.assertIn("L3_WAVE_CAPACITY_EXCEEDED(wave_l3_oversized:l3_items=3>2)", "\n".join(was_edge["hygiene_warnings"]))

            # Zero --extra with --require-wave-audit --strict-wave-gate MUST fail cleanly
            p_zero = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "merged_zero.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_zero.returncode, 2, p_zero.stdout + p_zero.stderr)
            self.assertIn("WAVE_AUDIT_MISSING(no_extra_wave_files)", json.loads(p_zero.stdout)["wave_audit_summary"]["blocking_gaps"])

            # 6. End-to-end downstream consumption: merged_ok.json (with wave_audit_summary & disambiguated IDs) passes through fcli query + SQLite cleanly
            cfg_q = root / "cfg_q.yaml"
            cfg_q.write_text(
                "route_label: PVG -> EUROPE\n"
                "trip_type: ONE_WAY\n"
                "legs:\n"
                "  - leg_id: out\n"
                "    origins: [PVG, SHA]\n"
                "    destinations: [BUD, PRG, SOF]\n"
                "    departure_windows:\n"
                "      - start: '2027-02-11T00:00:00'\n"
                "        end: '2027-02-12T23:59:59'\n"
                "        tz: Asia/Shanghai\n"
                "fx_rates:\n"
                "  CNY: 1\n",
                encoding="utf-8",
            )
            p_q = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_q), "--input", str(out_ok)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_q.returncode, 0, p_q.stderr + p_q.stdout)
            for hub_code in ("SOF", "PRG", "BUD"):
                self.assertIn(hub_code, p_q.stdout, f"Disambiguated wave itinerary for {hub_code} missing from query brief!")

    def test_short_wave_audit_adversarial_regressions(self) -> None:
        """TDD: Regression suite for all P0/P1/P2 findings from independent adversarial review."""
        import search_engine as se

        # P2-4: Rule A browser_only_plan multi_day_fallback_rule parity (<=4d Trip.com force all dates)
        bo_short = se.build_browser_only_plan(
            origins=["PVG"], destinations=["BUD", "VIE"], departure_date="2027-02-11", departure_date_end="2027-02-13",
        )
        mfr_a = bo_short.get("multi_day_fallback_rule") or {}
        self.assertTrue(mfr_a.get("trip_com_force_all_dates_short_window"))
        self.assertIn("<=4 days", mfr_a.get("procedure") or "")

        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"

        def _mk_it(iid: str, dep: str, arr: str, fno: str, dep_dt: str, arr_dt: str, price: int, seller: str, tier: str = "DISCOVERED", ev: str | None = None) -> dict:
            tk = {"ticket_no": 1, "seller": seller, "price_orig": price, "currency": "CNY", "verification_tier": tier}
            if ev is not None:
                tk["evidence_path"] = ev
            return {
                "itinerary_id": iid,
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"dep_iata": dep, "arr_iata": arr, "operating_flight_no": fno, "dep_local": dep_dt, "arr_local": arr_dt}]}],
                "tickets": [tk],
            }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_md = root / "base_md.json"
            base_md.write_text(json.dumps({
                "run_utc": "2026-12-27T01:00:00+00:00",
                "search_mode": "hybrid",
                "query": {
                    "origins": ["PVG"],
                    "destinations": ["BUD", "VIE", "PRG", "WAW"],
                    "departure_date": "2027-02-11",
                    "departure_date_end": "2027-02-13",
                    "return_date": None,
                    "depart_after_local": "2027-02-11T08:00:00",
                    "depart_after_tz": "Asia/Shanghai",
                },
                "browser_verification_plan": {
                    "google_flights_batches": [
                        {"batch_no": 1, "batch_id": "b1", "origins": ["PVG"], "destinations": ["BUD", "VIE", "PRG", "WAW"]},
                    ],
                },
                "cutoff_audit": {"total_itineraries": 1, "before_depart_cutoff_pruned_count": 0},
                "itineraries": [
                    _mk_it("survive-id", "PVG", "BUD", "FM869", "2027-02-11T00:55:00", "2027-02-11T06:10:00", 2800, "Kiwi"),  # pruned by depart_after
                ],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # P0-1 + P0-2 + P1-1 + P1-3: Zero-card omitted hub in batch_hubs, missing/malformed gf_batch_card_counts,
            #   total_cards==0 false resolution, string-typed list field, omitted multi_day_window_complete on multi-day query
            w_p01 = root / "w_p01.json"
            w_p01.write_text(json.dumps({
                "itineraries": [_mk_it("it1", "PVG", "BUD", "MU707", "2027-02-11T10:00:00", "2027-02-11T16:00:00", 2400, "Google Flights")],
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-11"],
                    "checked_units": ["gf:b1:2027-02-11"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1", "batch_hubs": ["BUD", "VIE", "PRG", "WAW"], "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"BUD": 140, "VIE": 100, "PRG": 60}},
                        {"batch_id": "b1_blank_zero", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 0, "card_counts_by_hub": {"WAW": 0}},
                        {"batch_id": "b1_nodate", "total_cards": 300, "card_counts_by_hub": {"BUD": 295, "VIE": 5}},
                    ],
                    # multi_day_window_complete omitted on multi-day query -> MULTI_DAY_WINDOW_UNCONFIRMED
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_p02 = root / "w_p02.json"
            w_p02.write_text(json.dumps({
                "itineraries": [_mk_it("it2", "PVG", "PRG", "MU707", "2027-02-12T10:00:00", "2027-02-12T16:00:00", 2450, "Google Flights")],
                "wave_audit": {
                    "wave_id": "wave_02_gf_no_counts",
                    "phase": "GF_L1",
                    "planned_units": "gf:b2:2027-02-12",  # P1-3 string-typed list field!
                    "checked_units": ["gf:b2:2027-02-12"],
                    "gf_batch_card_counts": ["b2:300"],  # P0-2 malformed non-dict entry!
                    "multi_day_window_complete": "false",  # P0-5 string "false"
                },
            }, ensure_ascii=False), encoding="utf-8")

            p1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_md), "--extra", str(w_p01), "--extra", str(w_p02), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m1.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p1.returncode, 2, p1.stdout + p1.stderr)
            bg1 = "\n".join(json.loads(p1.stdout)["wave_audit_summary"]["blocking_gaps"])
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(WAW@2027-02-11/OUTBOUND)", bg1)  # P0-1 + P1-1 (total_cards=0 didn't resolve!)
            self.assertIn("GF_BATCH_MISSING_DATE_ON_MULTIDAY(wave_01_gf:b1_nodate)", bg1)  # P1-1
            self.assertIn("MULTI_DAY_WINDOW_UNCONFIRMED(wave_01_gf)", bg1)  # P0-5
            self.assertIn("WAVE_AUDIT_INVALID_FIELD(wave_02_gf_no_counts:planned_units)", bg1)  # P1-3
            self.assertIn("GF_BATCH_CARD_COUNTS_INVALID(wave_02_gf_no_counts)", bg1)  # P0-2
            self.assertIn("GF_BATCH_CARD_COUNTS_MISSING(wave_02_gf_no_counts)", bg1)  # P0-2
            self.assertIn("MULTI_DAY_WINDOW_INCOMPLETE(wave_02_gf_no_counts)", bg1)  # P0-5 string "false"

            # P0-3 + P2-1 + P2-3 + P0-5 workflow closure (no deadlock!):
            #   GF round_trip unit + trip_filter_reset_confirmed=None + trip_standard_adult_confirmed=None
            #   + 1 logical GF batch across 4 dates (no false WAVE_CAPACITY_EXCEEDED!)
            #   + Wave 1 multi_day_window_complete=False with uninspected_dates_below_vbest closed by Wave 2 (no deadlock!)
            #   + Wave 2 omits direction on ONE_WAY (defaults to OUTBOUND) + uses timestamped date -> resolves Wave 1 starvation!
            #   + Base pruned itinerary with same id "survive-id" doesn't rename surviving extra itinerary!
            w_clean1 = root / "w_clean1.json"
            w_clean1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_ROUND_TRIP_L1",
                    "planned_units": ["gf:round_trip:BUD:2027-02-11"],
                    "checked_units": ["gf:round_trip:BUD:2027-02-11"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"BUD": 170, "VIE": 105, "PRG": 5, "WAW": 20}},
                        {"batch_id": "b1", "date": "2027-02-12", "direction": "OUTBOUND", "total_cards": 120, "card_counts_by_hub": {"BUD": 60, "VIE": 40, "PRG": 20}},
                        {"batch_id": "b1", "date": "2027-02-13", "direction": "OUTBOUND", "total_cards": 110, "card_counts_by_hub": {"BUD": 50, "VIE": 40, "PRG": 20}},
                        {"batch_id": "b1", "date": "2027-02-14", "direction": "OUTBOUND", "total_cards": 100, "card_counts_by_hub": {"BUD": 50, "VIE": 30, "PRG": 20}},
                    ],
                    "trip_filter_reset_confirmed": None,
                    "trip_standard_adult_confirmed": None,
                    "multi_day_window_complete": False,
                    "uninspected_dates_below_vbest": ["gf:round_trip:VIE:2027-02-13"],
                    "hub_windows_checked": [{"hub": "BUD", "direction": "OUTBOUND", "window_complete": False}],
                },
                "itineraries": [_mk_it("survive-id", "PVG", "BUD", "MU707", "2027-02-11T10:00:00", "2027-02-11T16:00:00", 2300, "Google Flights")],
            }, ensure_ascii=False), encoding="utf-8")

            w_clean2 = root / "w_clean2.json"
            w_clean2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_gf_followup",
                    "phase": "GF_FOLLOWUP",
                    "planned_units": ["GF:ROUND_TRIP:VIE:2027-02-13"],  # case-insensitive match!
                    "checked_units": ["GF:ROUND_TRIP:VIE:2027-02-13"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1_prg_solo", "date": "2027-02-11T00:00:00", "total_cards": 35, "card_counts_by_hub": {"PRG": 35}},
                    ],
                    "multi_day_window_complete": True,
                    "hub_windows_checked": [{"hub": "BUD", "direction": "OUT", "window_complete": True}],
                },
                "itineraries": [_mk_it("gf-2", "PVG", "PRG", "MU707", "2027-02-11T11:00:00", "2027-02-11T17:00:00", 2250, "Google Flights")],
            }, ensure_ascii=False), encoding="utf-8")

            out_c = root / "m_clean.json"
            p_c = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_md), "--extra", str(w_clean1), "--extra", str(w_clean2), "--require-wave-audit", "--strict-wave-gate", "--output", str(out_c)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_c.returncode, 0, p_c.stdout + p_c.stderr)
            sc = json.loads(p_c.stdout)
            self.assertEqual(sc["status"], "OK")
            self.assertEqual(sc["wave_audit_summary"]["gate_status"], "PASS")
            self.assertEqual(sc["wave_audit_summary"]["hygiene_warnings"], [])  # P2-1: 1 logical batch across 4 dates!
            self.assertEqual(sc["itinerary_ids_disambiguated"], 0)  # P2-3: pruned base item didn't rename survivor!
            self.assertEqual(sc["depart_after_pruned_count"], 1)

            # P0-4 (all 5 CAPTCHA loopholes: case variance, string entries, Turnstile/status key, reverse CLI order, dynamic_leads CAPTCHA)
            # + P0-5 same-wave hub_windows_checked AND + P1-2 multi-audit file seller Trip check
            w_cap1 = root / "w_cap1.json"
            w_cap1.write_text(json.dumps({
                "itineraries": [_mk_it("t-multi", "PVG", "MAD", "CA907", "2027-02-11T12:00:00", "2027-02-11T19:00:00", 2600, "Trip.com")],
                "wave_audits": [
                    {
                        "wave_id": "wave_01_cap",
                        "phase": "GF_L1",
                        "planned_units": ["trip:LHR:2027-02-11", "trip:CDG:2027-02-11"],
                        "checked_units": [],
                        "blocked_or_failed_units": [
                            "trip:LHR:2027-02-11:BLOCKED_BY_CAPTCHA",
                            {"unit": "trip:CDG:2027-02-11", "status": "CLOUDFLARE_TURNSTILE"},
                        ],
                        "dynamic_leads": [{"lead_id": "trip:AMS:2027-02-11", "status": "BLOCKED_BY_CAPTCHA"}],
                        "hub_windows_checked": [
                            {"hub": "BUD", "source": "GF", "direction": "OUTBOUND", "window_complete": True},
                            {"hub": "BUD", "source": "GF", "direction": "OUTBOUND", "window_complete": False},
                        ],
                        "multi_day_window_complete": True,
                    },
                    {
                        "wave_id": "wave_01b_other",
                        "phase": "GF_L1",
                        "planned_units": ["gf:b9:2027-02-11"],
                        "checked_units": ["gf:b9:2027-02-11"],
                        "gf_batch_card_counts": [{"batch_id": "b9", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 10, "card_counts_by_hub": {"MAD": 10}}],
                        "multi_day_window_complete": True,
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")

            w_cap2 = root / "w_cap2.json"
            w_cap2.write_text(json.dumps({
                "itineraries": [],
                "wave_audit": {
                    "wave_id": "wave_02_retry",
                    "phase": "TRIP_L1",
                    "planned_units": ["TRIP:LHR:2027-02-11", "trip:cdg:2027-02-11", "trip:ams:2027-02-11"],
                    "checked_units": ["TRIP:LHR:2027-02-11", "trip:cdg:2027-02-11", "trip:ams:2027-02-11"],
                    "trip_filter_reset_confirmed": True,
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            # Pass w_cap2 BEFORE w_cap1 intentionally to verify order independence!
            p_cap = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_md), "--extra", str(w_cap2), "--extra", str(w_cap1), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_cap.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_cap.returncode, 2, p_cap.stdout + p_cap.stderr)
            was_cap = json.loads(p_cap.stdout)["wave_audit_summary"]
            bg_cap = "\n".join(was_cap["blocking_gaps"])
            hyg_cap = "\n".join(was_cap["hygiene_warnings"])
            dg_cap = "\n".join(was_cap["disclosed_gaps"])
            self.assertNotIn("CAPTCHA_RETRY_FORBIDDEN", bg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:TRIP:LHR:2027-02-11)", hyg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:trip:cdg:2027-02-11)", hyg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:trip:ams:2027-02-11)", hyg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:TRIP:LHR:2027-02-11)", dg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:trip:cdg:2027-02-11)", dg_cap)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_retry:trip:ams:2027-02-11)", dg_cap)
            self.assertIn("SPLIT_HUB_WINDOW_INCOMPLETE(GF:BUD/OUTBOUND)", bg_cap)
            self.assertIn("TRIP_FILTER_RESET_UNCONFIRMED(w_cap1.json)", bg_cap)  # P1-2 multi-audit seller Trip check!
            self.assertTrue(any("trip:AMS:2027-02-11" in dg for dg in was_cap["disclosed_gaps"]))

            # P0-6 + P1-4: --strict-wave-gate WITHOUT --require-wave-audit MUST still fail on fatal schema errors & 0-byte/missing L3 screenshots,
            #   AND wave_audit_summary.gate_status MUST be BLOCKED_BY_GAPS (never "PASS")!
            zero_img = root / "empty_l3.png"
            zero_img.write_bytes(b"")
            w_fatal = root / "w_fatal.json"
            w_fatal.write_text(json.dumps({
                "itineraries": [
                    {
                        "itinerary_id": "bad-ts",
                        "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD"}]}],
                        "tickets": [{"ticket_no": 1, "seller": "Google Flights", "price_orig": 2100, "currency": "CNY", "verification_tier": "DISCOVERED"}],
                    },
                    _mk_it("zero-ev-l3", "PVG", "BUD", "FM869", "2027-02-11T10:00:00", "2027-02-11T16:00:00", 2300, "Shanghai Airlines", tier="BOOKING_CHECKED", ev=str(zero_img)),
                ],
                "wave_audit": {
                    "wave_id": "wave_l3_zero",
                    "phase": "L3_CHECKOUT",
                    "planned_units": ["l3:FM869"],
                    "checked_units": ["l3:FM869"],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            out_f = root / "m_fatal.json"
            p_f = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_md), "--extra", str(w_fatal), "--strict-wave-gate", "--output", str(out_f)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_f.returncode, 2, p_f.stdout + p_f.stderr)
            sf = json.loads(p_f.stdout)
            self.assertTrue(any("MISSING_SEGMENT_TIMESTAMPS" in x for x in sf.get("fatal_schema_errors") or []))
            self.assertEqual(sf["wave_audit_summary"]["gate_status"], "BLOCKED_BY_GAPS")
            self.assertEqual(json.loads(out_f.read_text(encoding="utf-8"))["wave_audit_summary"]["gate_status"], "BLOCKED_BY_GAPS")

            # Also verify --strict-wave-gate WITHOUT --require-wave-audit on a non-wave file with BOOKING_CHECKED missing evidence_path -> rc=2!
            w_no_wa_l3 = root / "w_no_wa_l3.json"
            w_no_wa_l3.write_text(json.dumps({
                "itineraries": [
                    _mk_it("no-ev-no-wa", "PVG", "BUD", "FM869", "2027-02-11T10:00:00", "2027-02-11T16:00:00", 2300, "Shanghai Airlines", tier="BOOKING_CHECKED", ev=None),
                ],
            }, ensure_ascii=False), encoding="utf-8")
            p_f2 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_md), "--extra", str(w_no_wa_l3), "--strict-wave-gate", "--output", str(root / "m_f2.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_f2.returncode, 2, p_f2.stdout + p_f2.stderr)
            self.assertTrue(any("BOOKING_CHECKED_MISSING_EVIDENCE_PATH" in x for x in json.loads(p_f2.stdout).get("fatal_schema_errors") or []))

            # Round-2 Adversarial Regressions (R2-P0-1, R2-P0-2, R2-P1-1..4, R2-P2-1..2)
            base_r2 = root / "base_r2.json"
            base_r2.write_text(json.dumps({
                "run_utc": "2026-12-27T01:00:00+00:00",
                "search_mode": "hybrid",
                "query": {"origins": ["PVG", "SHA", "HGH"], "destinations": ["BUD", "VIE", "PRG", "WAW", "MAD", "FCO", "MXP"], "departure_date": "2027-02-11", "return_date": None},
                "browser_verification_plan": {
                    "google_flights_batches": [
                        {"batch_no": 1, "origins": ["PVG", "SHA", "HGH"], "destinations": ["BUD", "VIE", "PRG", "WAW"]},
                        {"batch_no": 2, "origins": ["PVG", "SHA"], "destinations": ["MAD"]},
                        {"batch_no": 3, "origins": ["PVG", "SHA", "HGH"], "destinations": ["FCO", "MXP"]},
                    ],
                },
                "itineraries": [],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # R2-P0-1 (forward remainder batch 2 must NOT flag PVG/SHA) + R2-P1-1 (100% CAPTCHA-blocked TRIP_L1 passes cleanly)
            # + R2-P2-1 (Gulf Air GF-124 in Trip.com unit must NOT trigger GF_BATCH_CARD_COUNTS_MISSING)
            # + R2-P2-2 (date-suffixed single logical batch b2_d1..b2_d4 must NOT trigger WAVE_CAPACITY_EXCEEDED)
            w_r2_ok1 = root / "w_r2_ok1.json"
            w_r2_ok1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b2:2027-02-11"],
                    "checked_units": ["gf:b2:2027-02-11"],
                    "gf_batch_card_counts": [
                        {"batch_id": "b2_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"MAD": 300}},
                        {"batch_id": "b2_d2", "date": "2027-02-12", "direction": "OUTBOUND", "total_cards": 120, "card_counts_by_hub": {"MAD": 120}},
                        {"batch_id": "b2_d3", "date": "2027-02-13", "direction": "OUTBOUND", "total_cards": 110, "card_counts_by_hub": {"MAD": 110}},
                        {"batch_id": "b2_d4", "date": "2027-02-14", "direction": "OUTBOUND", "total_cards": 100, "card_counts_by_hub": {"MAD": 100}},
                    ],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            w_r2_ok2 = root / "w_r2_ok2.json"
            w_r2_ok2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_trip_gulfair",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:GF-124:2027-02-11"],
                    "checked_units": ["trip:GF-124:2027-02-11"],
                    "trip_filter_reset_confirmed": True,
                    "trip_standard_adult_confirmed": True,
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            w_r2_ok3 = root / "w_r2_ok3.json"
            w_r2_ok3.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_03_trip_blocked",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:LHR:2027-02-11"],
                    "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "trip:LHR:2027-02-11", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "trip_filter_reset_confirmed": False,
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            p_r2_ok = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_r2), "--extra", str(w_r2_ok1), "--extra", str(w_r2_ok2), "--extra", str(w_r2_ok3), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_r2_ok.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_r2_ok.returncode, 0, p_r2_ok.stdout + p_r2_ok.stderr)
            s_r2_ok = json.loads(p_r2_ok.stdout)
            self.assertEqual(s_r2_ok["wave_audit_summary"]["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(s_r2_ok["wave_audit_summary"]["hygiene_warnings"], [])

            # R2-P0-1b (3-origin 2-dest batch 3 MUST catch 0-card starved MXP) + R2-P0-2 (b1_d1 date-suffixed lookup + b_rec.destinations fallback)
            # + R2-P1-2 (fatal_schema_errors alone flips gate_status to BLOCKED_BY_GAPS)
            # + R2-P1-3 (same wave number wave_01_a vs wave_01b_retry Rule-B CAPTCHA retry)
            # + R2-P1-4 (non-boolean multi_day_window_complete="maybe" on single-day query)
            w_r2_bad1 = root / "w_r2_bad1.json"
            w_r2_bad1.write_text(json.dumps({
                "itineraries": [
                    {
                        "itinerary_id": "only-fatal-ts",
                        "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD"}]}],
                        "tickets": [{"ticket_no": 1, "seller": "Google Flights", "price_orig": 2100, "currency": "CNY", "verification_tier": "DISCOVERED"}],
                    },
                ],
                "wave_audit": {
                    "wave_id": "wave_01_a",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-11", "trip:CDG:2027-02-11"],
                    "checked_units": ["gf:b1:2027-02-11"],
                    "blocked_or_failed_units": [{"unit": "trip:CDG:2027-02-11", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "gf_batch_card_counts": [
                        {"batch_id": "b1_d1", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"BUD": 140, "VIE": 100, "PRG": 60}},
                        {"batch_id": "b3", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"FCO": 300}},
                        {"batch_id": "custom_b", "origins": ["PVG", "SHA"], "destinations": ["ZRH", "GVA"], "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"ZRH": 300}},
                    ],
                    "multi_day_window_complete": "maybe",
                },
            }, ensure_ascii=False), encoding="utf-8")

            w_r2_bad2 = root / "w_r2_bad2.json"
            w_r2_bad2.write_text(json.dumps({
                "itineraries": [],
                "wave_audit": {
                    "wave_id": "wave_01b_retry",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:CDG:2027-02-11"],
                    "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "trip:CDG:2027-02-11", "reason": "TIMEOUT_RETRY_EXHAUSTED"}],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            out_r2_b = root / "m_r2_bad.json"
            p_r2_b = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_r2), "--extra", str(w_r2_bad1), "--extra", str(w_r2_bad2), "--require-wave-audit", "--strict-wave-gate", "--output", str(out_r2_b)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_r2_b.returncode, 2, p_r2_b.stdout + p_r2_b.stderr)
            was_r2 = json.loads(p_r2_b.stdout)["wave_audit_summary"]
            bg_r2 = "\n".join(was_r2["blocking_gaps"])
            hyg_r2 = "\n".join(was_r2["hygiene_warnings"])
            dg_r2 = "\n".join(was_r2["disclosed_gaps"])
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(WAW@2027-02-11/OUTBOUND)", bg_r2)
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(MXP@2027-02-11/OUTBOUND)", bg_r2)
            self.assertNotIn("PVG@2027-02-11", bg_r2)
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(GVA@2027-02-11/OUTBOUND)", bg_r2)
            self.assertNotIn("CAPTCHA_RETRY_FORBIDDEN", bg_r2)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_01b_retry:trip:CDG:2027-02-11)", hyg_r2)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_01b_retry:trip:CDG:2027-02-11)", dg_r2)
            self.assertIn("WAVE_AUDIT_INVALID_FIELD(wave_01_a:multi_day_window_complete)", bg_r2)

            # R2-P1-2 isolated check: fatal_schema_errors ALONE (with 100% clean wave_audit and 0 missing_evidence) flips gate_status to BLOCKED_BY_GAPS
            w_r2_fatal_only = root / "w_r2_fatal_only.json"
            w_r2_fatal_only.write_text(json.dumps({
                "itineraries": [
                    {
                        "itinerary_id": "fatal-only-1",
                        "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD"}]}],
                        "tickets": [{"ticket_no": 1, "seller": "Google Flights", "price_orig": 2100, "currency": "CNY", "verification_tier": "DISCOVERED"}],
                    },
                ],
                "wave_audit": {
                    "wave_id": "wave_fatal_clean_wa",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b2:2027-02-11"],
                    "checked_units": ["gf:b2:2027-02-11"],
                    "gf_batch_card_counts": [{"batch_id": "b2", "date": "2027-02-11", "direction": "OUTBOUND", "total_cards": 25, "card_counts_by_hub": {"MAD": 25}}],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")
            out_r2_fo = root / "m_r2_fo.json"
            p_r2_fo = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_r2), "--extra", str(w_r2_fatal_only), "--require-wave-audit", "--strict-wave-gate", "--output", str(out_r2_fo)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_r2_fo.returncode, 2, p_r2_fo.stdout + p_r2_fo.stderr)
            self.assertEqual(json.loads(out_r2_fo.read_text(encoding="utf-8"))["wave_audit_summary"]["gate_status"], "BLOCKED_BY_GAPS")
            self.assertTrue(any("FATAL_SCHEMA_ERROR" in g for g in json.loads(p_r2_fo.stdout)["wave_audit_summary"]["blocking_gaps"]))

    def test_42_rev29_post_gf_trip_tiered_gf_wave_audit_relaxations_and_cross_wave_align(self) -> None:
        """Verify R1-R9 + A1-A3: Post-GF Trip.com (<=20 hubs / <=70 views, LCC exclusion, plan-trip-shortlist),
        GF 3-tier batching, full-CAPTCHA/Explore/LOGIN_WALL/prose wave_audit relaxations, Checked:1x23kg baggage fix,
        Explore city->IATA/fallback encoding, cross-wave schedule alignment, compact aliases, and AIRLINE seller_type."""
        import base64
        import subprocess
        import urllib.parse
        import search_engine as se
        from ranking_engine import ticket_has_checked_baggage

        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"

        # --- R1 + R3 + R8: Post-GF Trip.com (<=20 hubs / <=70 views, secondary LCC auto-exclusion), GF 3-tier batching, protocol ---
        bvp_4d = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-04",
            departure_date_end="2027-02-07",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rules_4d = bvp_4d["browser_execution_rules"]
        self.assertEqual(rules_4d.get("trip_com_execution_stage"), "POST_GF_TARGETED")
        self.assertTrue(rules_4d.get("post_gf_targeted_trip_com"))
        self.assertFalse(rules_4d.get("interleave_gf_and_trip"))
        self.assertEqual(rules_4d.get("trip_com_max_hubs"), 20)
        self.assertEqual(rules_4d.get("trip_com_max_total_views"), 70)
        self.assertEqual(rules_4d.get("trip_com_effective_hub_cap"), 17)  # floor(70 / 4) = 17 -> 68 views <= 70
        self.assertTrue(rules_4d.get("airline_direct_standard_adult_fare_only"))
        self.assertTrue(rules_4d.get("non_captcha_timeout_backoff_retry_once"))
        self.assertTrue(rules_4d.get("gf_tiered_batching"))

        trip_4d = bvp_4d["trip_com_interleaved_schedule"]
        trip_4d_hubs = [x["hub"] for x in trip_4d]
        self.assertLessEqual(len(trip_4d_hubs), 17)
        self.assertLessEqual(len(trip_4d_hubs) * 4, 70)
        for lcc_ex in ("HHN", "BGY", "LTN", "STN", "TRF", "WMI", "TSF", "CRL"):
            self.assertNotIn(lcc_ex, trip_4d_hubs, f"Secondary pure-LCC {lcc_ex} must be excluded on EUROPE Trip.com!")
        # All 16 EUROPE_CORE hubs preserved on 4-day window (17 cap >= 16 core)!
        self.assertEqual(set(se.REGION_PRESETS["EUROPE_CORE"]) - set(trip_4d_hubs), set())
        # Pre-encoded per-day Trip.com URLs for 4d short window
        self.assertIn("trip_com_urls_by_date", trip_4d[0])
        self.assertEqual(sorted(trip_4d[0]["trip_com_urls_by_date"].keys()), ["2027-02-04", "2027-02-05", "2027-02-06", "2027-02-07"])

        # 3-day window -> min(20, 70//3=23) = 20 hubs (60 views <= 70)
        bvp_3d = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05",
            departure_date_end="2027-02-07",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        self.assertEqual(len(bvp_3d["trip_com_interleaved_schedule"]), 20)
        self.assertEqual(bvp_3d["browser_execution_rules"]["trip_com_effective_hub_cap"], 20)

        # Explicit small pool (<=12 hubs) MUST keep user-requested BGY/STN!
        bvp_explicit = se.build_browser_verification_plan(
            origins=["PVG"],
            destinations=["MXP", "BGY", "STN", "MAD"],
            departure_date="2027-02-05",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        exp_hubs = [x["hub"] for x in bvp_explicit["trip_com_interleaved_schedule"]]
        self.assertIn("BGY", exp_hubs)
        self.assertIn("STN", exp_hubs)

        # R8 protocol: multi-day recommends 2 GF batches/wave, single-day allows 3, wave_audit_first_key_required=True
        proto_md = rules_4d["short_wave_session_protocol"]
        self.assertEqual(proto_md["max_gf_batches_per_wave"], 2)
        self.assertTrue(proto_md["wave_audit_first_key_required"])
        self.assertTrue(proto_md["dynamic_leads_machine_keys_only"])
        self.assertEqual(proto_md["non_captcha_transient_timeout_max_retries"], 1)
        proto_1d = bvp_explicit["browser_execution_rules"]["short_wave_session_protocol"]
        self.assertEqual(proto_1d["max_gf_batches_per_wave"], 3)

        # R3 GF 3-Tier Batching: Mega <=2/batch, Core/Major <=3/batch, Secondary/LCC <=3/batch strictly isolated, 0 hubs lost!
        gf_batches_4d = bvp_4d["google_flights_batches"]
        covered_hubs: list[str] = []
        for b in gf_batches_4d:
            tier = b.get("tier")
            dests_b = list(b.get("destinations") or [])
            covered_hubs.extend(dests_b)
            self.assertIn(tier, ("TIER1_MEGA", "TIER2_MAJOR", "TIER3_SECONDARY_LCC"), b)
            if tier == "TIER1_MEGA":
                self.assertLessEqual(len(dests_b), 2, f"Tier 1 mega-hub batch exceeded 2 hubs: {dests_b}")
                self.assertTrue(all(h in se.GF_TIER1_MEGA_HUBS for h in dests_b))
            elif tier == "TIER3_SECONDARY_LCC":
                self.assertLessEqual(len(dests_b), 3, f"Tier 3 secondary/LCC batch exceeded 3 hubs: {dests_b}")
                self.assertTrue(all(h in se.GF_TIER3_SECONDARY_LCC_HUBS for h in dests_b))
                self.assertFalse(any(h in se.GF_TIER1_MEGA_HUBS for h in dests_b))
            else:
                self.assertLessEqual(len(dests_b), 3, f"Tier 2 major batch exceeded 3 hubs: {dests_b}")
                self.assertFalse(any(h in se.GF_TIER1_MEGA_HUBS or h in se.GF_TIER3_SECONDARY_LCC_HUBS for h in dests_b))
        self.assertEqual(set(covered_hubs), set(se.REGION_PRESETS["EUROPE"]), "Tiered GF batching must preserve all 39 EUROPE hubs!")

        # Reverse-region symmetry check for R3 tiered batching
        bvp_rev_tier = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]),
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            departure_date_end="2027-02-13",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rev_covered: list[str] = []
        for rb in bvp_rev_tier["google_flights_batches"]:
            origs_b = list(rb.get("origins") or [])
            rev_covered.extend(origs_b)
            if rb.get("tier") == "TIER1_MEGA":
                self.assertLessEqual(len(origs_b), 2)
            else:
                self.assertLessEqual(len(origs_b), 3)
        self.assertEqual(set(rev_covered), set(se.REGION_PRESETS["EUROPE"]))

        # --- R5: Checked baggage regex fix (Bug #13: Economy Light | Carry-on: 7kg | Checked: 1x23kg) ---
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "Economy Light | Carry-on: 7kg | Checked: 1x23kg"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "Economy Light | Checked: 23kg"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "Carry-on 7kg; Checked: 1pc"}))
        self.assertTrue(ticket_has_checked_baggage({"baggage_summary": "Hold: 20kg + Carry-on 8kg"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Carry-on 7kg | +€55 20kg checked"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Personal item only; 可加购20kg托运"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "No checked bag (+¥794加20kg托运)"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Economy Light | Checked: 0"}))
        self.assertFalse(ticket_has_checked_baggage({"baggage_summary": "Economy Light (No free checked bag)"}))
        self.assertTrue(ticket_has_checked_baggage({"checked_baggage_included": True, "baggage_summary": "Economy Light"}))
        self.assertFalse(ticket_has_checked_baggage({"checked_baggage_included": False, "baggage_summary": "Checked: 1x23kg"}))

        # --- R6: build_google_explore_url city->IATA & safe query fallback (Bug #8) ---
        u_hgh = se.build_google_explore_url("Hangzhou", destination_hint="Europe", depart_date="2027-02-05", one_way=True, currency=None)
        self.assertIn("tfs=", u_hgh)
        tfs_hgh = urllib.parse.parse_qs(urllib.parse.urlparse(u_hgh).query)["tfs"][0]
        raw_hgh = base64.urlsafe_b64decode(tfs_hgh + "=" * (-len(tfs_hgh) % 4))
        self.assertIn(b"HGH", raw_hgh)
        self.assertNotIn(b"HANGZHOU", raw_hgh)

        u_hkg = se.build_google_explore_url("Hong Kong", destination_hint="Europe", depart_date="2027-02-05", one_way=True, currency=None)
        tfs_hkg = urllib.parse.parse_qs(urllib.parse.urlparse(u_hkg).query)["tfs"][0]
        self.assertIn(b"HKG", base64.urlsafe_b64decode(tfs_hkg + "=" * (-len(tfs_hkg) % 4)))

        u_bjs = se.build_google_explore_url("Beijing", destination_hint="Europe", depart_date="2027-02-05", one_way=True, currency=None)
        self.assertNotIn("tfs=", u_bjs, "Unverified multi-airport city must fall back to ?q=... instead of invalid type=1 IATA!")
        self.assertIn("q=Flights%20from%20Beijing", u_bjs)

        with self.assertRaises(ValueError):
            se._pb_gf_location("SomeUnknownCity")

        # --- R9 (Bug #14): seller_type="AIRLINE" normalizes to DIRECT_AIRLINE (never DISCOVERED(OTA)) ---
        now_u = "2026-12-27T12:00:00+00:00"
        fx_snap = {"CNY": cny_identity_rate(now_u)}
        cfg_r9 = {"task_key": "r9-test", "route_label": "PVG->AMS", "user_visas": {"passport": "CN", "held": ["SCHENGEN"]}}
        it_air = {
            "itinerary_id": "air-disc-1",
            "purchase_structure": "SINGLE",
            "legs": [{"segments": [{"operating_flight_no": "MU771", "dep_iata": "PVG", "arr_iata": "AMS", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{"seller": "China Eastern", "seller_type": "AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3100"}],
        }
        ev_air = evaluate_itinerary(it_air, cfg_r9, fx_snap)
        self.assertEqual(ev_air["seller_type_summary"], "DIRECT_AIRLINE")

        # --- CLI integration: R1 plan-trip-shortlist + R4/A1/A2/A3 wave_audit + R7 cross-wave schedule align & compact aliases ---
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_29 = root / "base29.json"
            base_29.write_text(json.dumps({
                "run_utc": now_u,
                "search_mode": "hybrid",
                "query": {
                    "origins": ["PVG", "SHA"],
                    "destinations": list(se.REGION_PRESETS["EUROPE"]),
                    "departure_date": "2027-02-04",
                    "departure_date_end": "2027-02-07",
                    "currency": "CNY",
                },
                "itineraries": [
                    {
                        "itinerary_id": "kiwi-bgy-cheap",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU101", "dep_iata": "PVG", "arr_iata": "BGY", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                        "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "1900"}],
                    },
                    {
                        "itinerary_id": "kiwi-mad-1",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T19:00:00"}]}],
                        "tickets": [{"seller": "Kiwi", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2500"}],
                    },
                ],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 1: GF L1 with rough/synthetic intermediate layover timestamps on MU563+VN19 + Explore dark horse OTP + prose in dynamic_leads + compact alias ticket
            w_gf = root / "w_gf.json"
            w_gf.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf",
                    "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-05"],
                    "checked_units": ["gf:b1:2027-02-05"],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 45, "card_counts_by_hub": {"OTP": 25, "FRA": 20}}],
                    "multi_day_window_complete": True,
                    "dynamic_leads": ["Wizz Air BUD/WAW low fares already captured via Kiwi"],
                },
                "itineraries": [
                    {
                        "itinerary_id": "gf-otp-darkhorse",
                        "purchase_structure": "SINGLE",
                        "legs": [{"dep_iata": "PVG", "arr_iata": "OTP", "flight_no": "QR871", "dep_local": "2027-02-05T23:50:00", "arr_local": "2027-02-06T12:15:00"}],
                        "price": 1750,
                        "currency": "CNY",
                        "seller": "Google Flights",
                        "url": "https://www.google.com/travel/flights",
                        "baggage": "Economy Light | Carry-on: 7kg | Checked: 1x23kg",
                    },
                    {
                        "itinerary_id": "gf-fra-rough-layover",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "MU563", "dep_iata": "PVG", "arr_iata": "SGN", "dep_local": "2027-02-05T15:10:00", "arr_local": "2027-02-05T19:00:00"},
                            {"operating_flight_no": "VN19", "dep_iata": "SGN", "arr_iata": "FRA", "dep_local": "2027-02-05T21:00:00", "arr_local": "2027-02-06T06:20:00"},
                        ]}],
                        "tickets": [{"seller": "Google Flights", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "2526"}],
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 2: Pure EXPLORE wave on multi-day query omitting multi_day_window_complete (A2)
            w_exp = root / "w_exp.json"
            w_exp.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_explore",
                    "phase": "EXPLORE",
                    "planned_units": ["explore:SHA:Europe"],
                    "checked_units": ["explore:SHA:Europe"],
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 3: Full-CAPTCHA Trip wave with checked_units=[] and multi_day_window_complete=False (R4 / A2 -> NO deadlock!)
            w_cap_empty = root / "w_cap_empty.json"
            w_cap_empty.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_03_trip_captcha",
                    "phase": "TRIP_L1",
                    "planned_units": ["trip:FCO:2027-02-05", "trip:VIE:2027-02-05"],
                    "checked_units": [],
                    "blocked_or_failed_units": [
                        {"unit": "trip:FCO:2027-02-05", "reason": "BLOCKED_BY_CAPTCHA"},
                        {"unit": "trip:VIE:2027-02-05", "reason": "BLOCKED_BY_CAPTCHA"},
                    ],
                    "multi_day_window_complete": False,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 4 + Wave 5: Mainland CN LOGIN_WALL on wave 4 -> Global POS fallback checking SAME unit_key on wave 5 (A1 -> ALLOWED!)
            #   AND Wave 5 carries authoritative Trip/L3 exact intermediate schedule for MU563+VN19 (R7 cross-wave real schedule alignment!)
            ev_l3 = root / "l3_vn19.png"
            ev_l3.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            w_login = root / "w_login_cn.json"
            w_login.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_04_l3_cn",
                    "phase": "L3_CHECKOUT",
                    "planned_units": ["l3:MF811:2027-02-05"],
                    "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "l3:MF811:2027-02-05", "reason": "BLOCKED_BY_LOGIN_WALL"}],
                    "multi_day_window_complete": False,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")

            w_global = root / "w_l3_global.json"
            w_global.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_05_l3_global",
                    "phase": "L3_CHECKOUT",
                    "planned_units": ["l3:MF811:2027-02-05", "l3:MU563+VN19:2027-02-05"],
                    "checked_units": ["l3:MF811:2027-02-05", "l3:MU563+VN19:2027-02-05"],
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    {
                        "itinerary_id": "l3-fra-real-layover",
                        "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "MU563", "dep_iata": "PVG", "arr_iata": "SGN", "dep_local": "2027-02-05T15:10:00", "arr_local": "2027-02-05T18:45:00"},
                            {"operating_flight_no": "VN19", "dep_iata": "SGN", "arr_iata": "FRA", "dep_local": "2027-02-05T22:35:00", "arr_local": "2027-02-06T06:20:00"},
                        ]}],
                        "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": "2526", "evidence_path": str(ev_l3)}],
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")

            # 1) Test R1 CLI `plan-trip-shortlist`
            trip_plan_out = root / "trip_shortlist.json"
            p_ts = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "plan-trip-shortlist", "--base", str(base_29), "--extra", str(w_gf), "--output", str(trip_plan_out)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ts.returncode, 0, p_ts.stdout + p_ts.stderr)
            ts_obj = json.loads(trip_plan_out.read_text(encoding="utf-8"))
            ts_hubs = [x["hub"] for x in ts_obj["trip_com_schedule"]]
            self.assertLessEqual(len(ts_hubs), 17)
            self.assertLessEqual(ts_obj["total_planned_views"], 70)
            self.assertIn("OTP", ts_hubs, "GF dark horse OTP (1750 CNY) must make post-GF Trip.com shortlist!")
            self.assertNotIn("BGY", ts_hubs, "Secondary LCC BGY must be excluded even if Kiwi priced it cheap!")
            self.assertIn("BGY", ts_obj["excluded_secondary_lcc_hubs"])

            # 2) Test merge-quotes with A1 + A2 + A3 + R4 + R7 all together!
            out_m29 = root / "merged29.json"
            p_m29 = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_29),
                    "--extra", str(w_gf),
                    "--extra", str(w_exp),
                    "--extra", str(w_cap_empty),
                    "--extra", str(w_login),
                    "--extra", str(w_global),
                    "--align-schedule-from-base",
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(out_m29),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_m29.returncode, 0, p_m29.stdout + p_m29.stderr)
            sm29 = json.loads(p_m29.stdout)
            was29 = sm29["wave_audit_summary"]
            self.assertEqual(was29["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was29["blocking_gaps"], [])
            self.assertTrue(any("DYNAMIC_LEAD_PROSE_NOTE" in h for h in was29["hygiene_warnings"]), was29["hygiene_warnings"])
            self.assertGreaterEqual(sm29["aligned_count"], 1, sm29)

            m29_data = json.loads(out_m29.read_text(encoding="utf-8"))
            gf_aligned = next(x for x in m29_data["itineraries"] if x["itinerary_id"] == "gf-fra-rough-layover")
            # Cross-wave alignment MUST have replaced GF's rough SGN 19:00/21:00 with real L3 SGN 18:45/22:35!
            self.assertEqual(gf_aligned["legs"][0]["segments"][0]["arr_local"], "2027-02-05T18:45:00")
            self.assertEqual(gf_aligned["legs"][0]["segments"][1]["dep_local"], "2027-02-05T22:35:00")
            # Compact alias ticket normalized properly
            otp_it = next(x for x in m29_data["itineraries"] if x["itinerary_id"] == "gf-otp-darkhorse")
            self.assertEqual(otp_it["tickets"][0]["price_orig"], 1750)
            self.assertTrue(ticket_has_checked_baggage(otp_it["tickets"][0]))

    def test_43_r1_joint_review_comprehensive_regressions(self) -> None:
        """Comprehensive regression suite covering every Round 1 P0, P1, and P2 fix from Neon + Astra."""
        from decimal import Decimal
        from unittest.mock import patch
        import urllib.error
        import io
        import search_engine as se
        from ranking_engine import evaluate_itinerary, ticket_has_checked_baggage, _dedup_and_annotate_group

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # 1. HTTP CAPTCHA circuit-breaker: zero retry on Kiwi 503 challenge, Kiwi session challenge, & GF RPC /sorry/
        kiwi_calls = 0

        def _fake_kiwi_503(*a, **kw):
            nonlocal kiwi_calls
            kiwi_calls += 1
            raise urllib.error.HTTPError("https://api.skypicker.com/umbrella/v2/graphql", 503, "Service Unavailable", {}, io.BytesIO(b"<html>g-recaptcha challenge</html>"))

        with patch.object(se.urllib.request, "urlopen", side_effect=_fake_kiwi_503):
            st_k, body_k, _ = se._kiwi_http_post_with_retry(headers={}, data=b"{}", timeout=5.0)
        self.assertEqual(kiwi_calls, 1, "Kiwi must NEVER retry a CAPTCHA 503 challenge!")
        self.assertEqual(st_k, 503)
        self.assertIn(b"g-recaptcha", body_k)
        self.assertTrue(se._body_has_captcha_challenge(body_k))

        sess_calls = 0

        def _fake_sess_turnstile(*a, **kw):
            nonlocal sess_calls
            sess_calls += 1
            raise urllib.error.HTTPError("https://www.kiwi.com/en/", 403, "Forbidden", {}, io.BytesIO(b"<html>cf-turnstile verify you are human</html>"))

        with patch.object(se.urllib.request, "urlopen", side_effect=_fake_sess_turnstile):
            st_s, sid_s = se._init_kiwi_session()
        self.assertEqual(sess_calls, 1)
        self.assertEqual((st_s, sid_s), (403, "__CAPTCHA__"))

        gf_calls = 0

        class _FakeResp200:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"<html>https://www.google.com/sorry/index unusual traffic</html>"

        def _fake_gf_sorry(*a, **kw):
            nonlocal gf_calls
            gf_calls += 1
            return _FakeResp200()

        with patch.object(se.urllib.request, "urlopen", side_effect=_fake_gf_sorry):
            gf_res = se.search_google_flights("PVG", "MAD", "2027-02-05")
        self.assertEqual(gf_calls, 1, "Google Flights direct must NOT fallback to HTML GET after RPC /sorry/ challenge!")
        self.assertEqual(gf_res["status"], "BLOCKED_BY_CAPTCHA")

        # 2. compute_trip_com_hub_cap hard clamp & 71-day window overflow + build_post_gf_trip_shortlist
        self.assertEqual(se.compute_trip_com_hub_cap(40, 1, max_hubs=40, max_views=200), 20)
        self.assertEqual(se.compute_trip_com_hub_cap(20, 71), 0)

        overflow_res = se.build_post_gf_trip_shortlist(
            {"query": {"origins": ["PVG"], "destinations": list(se.REGION_PRESETS["EUROPE"]), "departure_date": "2027-02-01", "departure_date_end": "2027-04-20"}},
            [],
        )
        self.assertEqual(overflow_res["selected_hubs_count"], 0)
        self.assertEqual(overflow_res["total_planned_views"], 0)
        self.assertTrue(any("BUDGET_OVERFLOW_VIEWS_PER_HUB" in d for d in (overflow_res.get("diagnostics") or [])))

        # 5-day window (cap=14): priced non-core dark horse OTP ¥888 must NOT be evicted by 16 unpriced EUROPE_CORE hubs!
        # Plus: reject wrong fixed-end CAN->OTP, reject INDICATIVE, reject >max_stops, include mandatory_fee_orig + FX, disclose unknown currency
        base_5d = {
            "query": {
                "origins": ["PVG", "SHA"], "destinations": list(se.REGION_PRESETS["EUROPE"]),
                "departure_date": "2027-02-05", "departure_date_end": "2027-02-09",
                "depart_after_local": "2027-02-05T08:00:00", "depart_after_tz": "Asia/Shanghai",
                "arrive_before_local": "2027-02-10T10:00:00", "arrive_before_tz": "Europe/Bucharest",
                "max_stops": 1, "currency": "CNY",
            },
            "fx_snapshot": {"CNY": {"rate_to_cny": "1.0"}, "EUR": {"rate_to_cny": "7.80"}},
            "itineraries": [
                # Valid dark horse OTP €100 + €14 fee = ¥889.20 -> MUST survive!
                {
                    "legs": [{"segments": [{"dep_iata": "PVG", "arr_iata": "OTP", "dep_time": "2027-02-05T09:00:00", "arr_time": "2027-02-05T20:00:00"}]}],
                    "tickets": [{"seller": "Google Flights", "currency": "EUR", "price_orig": "100", "mandatory_fee_orig": "14", "verification_tier": "DISCOVERED"}],
                },
                # Wrong fixed-end gateway CAN->SOF -> MUST be ignored!
                {
                    "legs": [{"segments": [{"dep_iata": "CAN", "arr_iata": "SOF", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T22:00:00"}]}],
                    "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "500"}],
                },
                # INDICATIVE tier BEG -> MUST be ignored!
                {
                    "legs": [{"segments": [{"dep_iata": "PVG", "arr_iata": "BEG", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T22:00:00"}]}],
                    "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "400", "verification_tier": "INDICATIVE"}],
                },
                # 2 stops (> max_stops=1) ZAG -> MUST be ignored!
                {
                    "legs": [{"segments": [
                        {"dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"dep_iata": "PEK", "arr_iata": "IST", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T20:00:00"},
                        {"dep_iata": "IST", "arr_iata": "ZAG", "dep_local": "2027-02-05T22:00:00", "arr_local": "2027-02-05T23:30:00"},
                    ]}],
                    "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "450"}],
                },
                # arrive_before exclusive boundary (== 2027-02-10T10:00:00) KBP -> MUST be excluded!
                {
                    "legs": [{"segments": [{"dep_iata": "PVG", "arr_iata": "SPU", "dep_local": "2027-02-09T10:00:00", "arr_local": "2027-02-10T10:00:00"}]}],
                    "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "300"}],
                },
                # Unknown currency XYZ on OPO -> disclosed in unpriced_unknown_currency_hubs!
                {
                    "legs": [{"segments": [{"dep_iata": "PVG", "arr_iata": "OPO", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T22:00:00"}]}],
                    "tickets": [{"seller": "Kiwi", "currency": "XYZ", "price_orig": "100"}],
                },
            ],
        }
        sl_5d = se.build_post_gf_trip_shortlist(base_5d, [], explicit_include_hubs=["HHN"])
        sl_5d_hubs = [r["hub"] for r in sl_5d["trip_com_schedule"]]
        self.assertEqual(len(sl_5d_hubs), 14)
        self.assertLessEqual(sl_5d["total_planned_views"], 70)
        self.assertIn("OTP", sl_5d_hubs, "Priced dark horse OTP must survive tight 5-day budget!")
        self.assertIn("HHN", sl_5d_hubs, "Explicit --include-hubs HHN outside EUROPE must be preserved!")
        self.assertNotIn("SOF", sl_5d_hubs)
        self.assertNotIn("BEG", sl_5d_hubs)
        self.assertNotIn("ZAG", sl_5d_hubs)
        self.assertNotIn("SPU", sl_5d_hubs)
        self.assertIn("OPO(XYZ)", sl_5d.get("unpriced_unknown_currency_hubs") or [])

        # Single-airport route HKG->FRA: ZERO "PVG" hardcoding!
        sl_hkg = se.build_post_gf_trip_shortlist(
            {"query": {"origin": "HKG", "destination": "FRA", "departure_date": "2027-02-05"}}, [],
        )
        self.assertEqual(sl_hkg["selected_hubs_count"], 1)
        self.assertIn("dcity=hkg", sl_hkg["trip_com_schedule"][0]["trip_com_url"].lower())
        self.assertIn("acity=fra", sl_hkg["trip_com_schedule"][0]["trip_com_url"].lower())
        self.assertNotIn("pvg", sl_hkg["trip_com_schedule"][0]["trip_com_url"].lower())

        # Reverse 7-hub NORTH_AMERICA -> PVG & Reverse RT EUROPE -> SHANGHAI
        na_plan = se.build_browser_verification_plan(
            origins=["LAX", "SFO", "JFK", "EWR", "ORD", "SEA", "YVR"],
            destinations=["PVG", "SHA"],
            departure_date="2027-02-05",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        self.assertEqual(na_plan["google_flights_batches"][0]["direction_side"], "origins")
        rt_sl = se.build_post_gf_trip_shortlist(
            {"query": {
                "origins": list(se.REGION_PRESETS["EUROPE"]), "destinations": ["PVG", "SHA"],
                "departure_date": "2027-02-05", "departure_date_end": "2027-02-06",
                "return_date": "2027-02-12", "return_date_end": "2027-02-13",
            }},
            [],
        )
        self.assertEqual(rt_sl["trip_com_schedule"][0]["direction_side"], "origins")
        self.assertEqual(len(rt_sl["trip_com_schedule"][0]["trip_com_urls_by_date"]), 4)
        self.assertEqual(rt_sl["total_planned_views"], rt_sl["selected_hubs_count"] * 4)
        self.assertLessEqual(rt_sl["total_planned_views"], 70)

        # Multi-airport metros TOKYO->EUROPE & EUROPE->BEIJING encode BOTH airports (not collapsed to NRT/PEK alone!)
        tok_plan = se.build_browser_verification_plan(origins=["NRT", "HND"], destinations=["MAD", "BCN", "FCO", "MXP"], departure_date="2027-02-05", return_date=None, cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[])
        self.assertEqual(tok_plan["google_flights_batches"][0]["gf_origin_tokens"], ["NRT", "HND"])
        pek_plan = se.build_browser_verification_plan(origins=["MAD", "BCN", "FCO", "MXP"], destinations=["PEK", "PKX"], departure_date="2027-02-05", return_date=None, cabin="ECONOMY", adults=1, currency="CNY", top_itineraries=[], outbound_oneways=[], inbound_oneways=[])
        self.assertEqual(pek_plan["google_flights_batches"][0]["gf_dest_tokens"], ["PEK", "PKX"])

        # Removed 6 multi-airport cities from _GOOGLE_SINGLE_AIRPORT_CITY_ALIASES + Chengdu expansion & safe GF URL fallback
        for multi_c in ("osaka", "dubai", "frankfurt", "warsaw", "bucharest", "venice"):
            self.assertNotIn(multi_c, se._GOOGLE_SINGLE_AIRPORT_CITY_ALIASES)
        self.assertEqual(se.expand_airport_spec("Chengdu"), ["TFU", "CTU"])
        u_cd = se.build_google_flights_url([{"origin": "Chengdu", "destination": "MAD", "date": "2027-02-05"}])
        self.assertIn("?q=Flights+from+Chengdu+to+MAD+on+2027-02-05", u_cd)

        # build_browser_only_plan caps Trip.com <=20 hubs while preserving GF deep_hubs!
        bo21 = se.build_browser_only_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"])[:22],
            departure_date="2027-02-05",
            departure_date_end="2027-02-08",
        )
        self.assertLessEqual(len(bo21["query"]["trip_com_hubs"]), 17)
        self.assertLessEqual(len(bo21["stage2_deep_dive"]["trip_com_browser_urls"]), 70)
        self.assertGreaterEqual(len(bo21["query"]["deep_dive_hubs"]), 22)
        self.assertTrue(bo21["stage2_deep_dive"]["trip_com_budget_overflow_hubs"])

        # 3. ranking_engine: clause-aware checked baggage + persisted normalized seller_type
        for neg_bag in (
            "Checked: 1x23kg (paid €55)", "Checked: 23kg for a fee", "托运: 1x23kg（需另付费）",
            "Checked: 0x23kg", "0x23kg hold", "Carry-on only (add 20kg checked +€55)",
        ):
            self.assertFalse(ticket_has_checked_baggage({"baggage_summary": neg_bag}), f"Should be False: {neg_bag}")
        for pos_bag in (
            "Checked: 1x23kg | Second checked bag: paid", "Checked: 1x23kg; extra checked bag paid",
            "1x23kg checked | +€55 extra checked bag", "含1件23kg托运，加购23kg托运¥600", "1件23kg免费托运",
        ):
            self.assertTrue(ticket_has_checked_baggage({"baggage_summary": pos_bag}), f"Should be True: {pos_bag}")

        now_u = "2026-12-27T12:00:00+00:00"
        fx_snap = {"CNY": cny_identity_rate(now_u)}
        ev_al = evaluate_itinerary(
            {
                "itinerary_id": "al-norm-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{"seller": "China Eastern", "seller_type": "AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3200"}],
            },
            {"task_key": "r1-al", "route_label": "PVG->LHR", "user_visas": {"passport": "CN", "held": ["SCHENGEN"]}},
            fx_snap,
        )
        self.assertEqual(ev_al["tickets"][0]["seller_type"], "DIRECT_AIRLINE")
        ev_ota = evaluate_itinerary(
            {
                "itinerary_id": "ota-w", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "3150"}],
            },
            {"task_key": "r1-al", "route_label": "PVG->LHR", "user_visas": {"passport": "CN", "held": ["SCHENGEN"]}},
            fx_snap,
        )
        ev_mix = evaluate_itinerary(
            {
                "itinerary_id": "mix-a", "purchase_structure": "DIY2",
                "legs": [{"segments": [{"operating_flight_no": "MU551", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [
                    {"seller": "China Eastern", "seller_type": "AIRLINE", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "2000"},
                    {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "1200"},
                ],
            },
            {"task_key": "r1-al", "route_label": "PVG->LHR", "user_visas": {"passport": "CN", "held": ["SCHENGEN"]}},
            fx_snap,
        )
        # Simulate raw un-normalized ticket alias on MIXED peer as well
        ev_mix["tickets"] = [{"seller": "China Eastern", "seller_type": "AIRLINE"}, {"seller": "Trip.com", "seller_type": "OTA"}]
        dedup_w = _dedup_and_annotate_group([ev_ota, ev_mix], "TICKET_TOTAL", Decimal("150"), Decimal("5.0"))
        self.assertIn("含官网直出分票", dedup_w.get("direct_airline_note") or dedup_w.get("cross_source_note") or str(dedup_w))

        # 4. flight_cli: _audit_browser_waves + R7 alignment + glob --extra + shorthand honesty
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_f = root / "base.json"
            base_f.write_text(json.dumps({
                "run_utc": now_u, "search_mode": "hybrid",
                "query": {"origins": ["PVG"], "destinations": ["MAD", "FRA", "PEK"], "departure_date": "2027-02-05", "departure_date_end": "2027-02-06"},
                "browser_verification_plan": {
                    "google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD", "FRA"]}],
                },
                "itineraries": [
                    # Distinct route MU666 PVG->PEK vs PVG->MAD
                    {
                        "itinerary_id": "base-pek", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [{"operating_flight_no": "MU666", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T10:30:00"}]}],
                        "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "900", "verification_tier": "DISCOVERED"}],
                    },
                    # Two distinct physical flights for CA101+CA102 (morning rank 2 vs evening rank 2)
                    {
                        "itinerary_id": "base-am", "purchase_structure": "DIY2",
                        "legs": [{"segments": [
                            {"operating_flight_no": "CA101", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T07:00:00", "arr_local": "2027-02-05T09:15:00"},
                            {"operating_flight_no": "CA102", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T11:30:00", "arr_local": "2027-02-05T17:00:00", "self_transfer": True},
                        ]}],
                        "tickets": [{"seller": "Trip.com", "currency": "CNY", "price_orig": "2500", "verification_tier": "REFRESHED"}],
                    },
                    {
                        "itinerary_id": "base-pm", "purchase_structure": "SINGLE",
                        "legs": [{"segments": [
                            {"operating_flight_no": "CA101", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T19:00:00", "arr_local": "2027-02-05T21:15:00"},
                            {"operating_flight_no": "CA102", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T23:30:00", "arr_local": "2027-02-06T05:00:00"},
                        ]}],
                        "tickets": [{"seller": "China Eastern", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "2600", "verification_tier": "REFRESHED"}],
                    },
                    # Cross-midnight real schedule (23:59 -> 05:00) + RT return leg template
                    {
                        "itinerary_id": "base-rt-mid", "purchase_structure": "SINGLE",
                        "legs": [
                            {"leg_id": "out", "segments": [
                                {"operating_flight_no": "HU701", "dep_iata": "PVG", "arr_iata": "CKG", "dep_local": "2027-02-05T23:59:00", "arr_local": "2027-02-06T02:45:00"},
                                {"operating_flight_no": "HU702", "dep_iata": "CKG", "arr_iata": "MAD", "dep_local": "2027-02-06T05:10:00", "arr_local": "2027-02-06T12:00:00"},
                            ]},
                            {"leg_id": "ret", "segments": [
                                {"operating_flight_no": "HU703", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T14:00:00", "arr_local": "2027-02-13T08:00:00"},
                            ]},
                        ],
                        "tickets": [{"seller": "Hainan Airlines", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "3400", "verification_tier": "REFRESHED"}],
                    },
                    # Separate flight pair for 359s (>300s) wall-clock boundary test
                    {
                        "itinerary_id": "base-drift", "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "HU801", "dep_iata": "PVG", "arr_iata": "CKG", "dep_local": "2027-02-05T23:59:00", "arr_local": "2027-02-06T02:45:00"},
                            {"operating_flight_no": "HU802", "dep_iata": "CKG", "arr_iata": "MAD", "dep_local": "2027-02-06T05:10:00", "arr_local": "2027-02-06T12:00:00"},
                        ]}],
                        "tickets": [{"seller": "Hainan Airlines", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "3450", "verification_tier": "REFRESHED"}],
                    },
                ],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 1: valid audit with mid-wave CAPTCHA + hub_windows_checked False + RT alignment + cross-midnight + 359s reject + shorthand mandatory_fee_orig
            w_01 = root / "wave_01.json"
            w_01.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf", "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-05", "trip:MAD:2027-02-05", "air:MU:2027-02-05", "l3:CA001"],
                    "checked_units": ["gf:b1:2027-02-05"],
                    "blocked_or_failed_units": [
                        {"unit": "trip:MAD:2027-02-05", "reason": "403", "status": "BLOCKED_BY_CAPTCHA"},
                        {"unit": "air:MU:2027-02-05", "reason": "LOGIN_WALL (no CAPTCHA)"},
                        "l3:CA001:NETWORK_RESET",
                    ],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 120, "card_counts_by_hub": {"MAD": 70, "FRA": 50}}],
                    "hub_windows_checked": [{"hub": "MAD", "source": "Trip.com", "direction": "OUTBOUND", "window_complete": False}],
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    # RT itinerary with approximate outbound intermediate times + intact return leg + self_transfer_after preserved!
                    {
                        "itinerary_id": "rt-align-1", "purchase_structure": "SINGLE", "approximate_intermediate_times": True,
                        "legs": [
                            {"leg_id": "out", "segments": [
                                {"operating_flight_no": "HU701", "dep_iata": "PVG", "arr_iata": "CKG", "dep_local": "2027-02-06T00:01:00", "arr_local": "2027-02-06T03:30:00", "self_transfer_after": True},
                                {"operating_flight_no": "HU702", "dep_iata": "CKG", "arr_iata": "MAD", "dep_local": "2027-02-06T04:30:00", "arr_local": "2027-02-06T12:00:00"},
                            ]},
                            {"leg_id": "ret", "segments": [
                                {"operating_flight_no": "HU703", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T14:00:00", "arr_local": "2027-02-13T08:00:00"},
                            ]},
                        ],
                        "price": 3100, "currency": "CNY", "mandatory_fee_orig": 120, "seller": "Google Flights",
                    },
                    # 359s (>300s) drift without approximate_intermediate_times -> must NOT overwrite!
                    {
                        "itinerary_id": "drift-359s", "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "HU801", "dep_iata": "PVG", "arr_iata": "CKG", "dep_local": "2027-02-06T00:04:59", "arr_local": "2027-02-06T03:00:00"},
                            {"operating_flight_no": "HU802", "dep_iata": "CKG", "arr_iata": "MAD", "dep_local": "2027-02-06T05:00:00", "arr_local": "2027-02-06T12:00:00"},
                        ]}],
                        "price": 3150, "currency": "CNY", "seller": "Google Flights",
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")

            # Wave 2: Retry LOGIN_WALL (no CAPTCHA) + resolve NETWORK_RESET -> allowed! Also itineraries before wave_audit -> hygiene warning!
            w_02 = root / "wave_02.json"
            w_02.write_text(json.dumps({
                "itineraries": [],
                "wave_audit": {
                    "wave_id": "wave_02_global", "phase": "L3_CHECKOUT",
                    "planned_units": ["air:MU:2027-02-05", "l3:CA001"], "checked_units": ["air:MU:2027-02-05", "l3:CA001"],
                    "multi_day_window_complete": True,
                },
            }, ensure_ascii=False), encoding="utf-8")

            # Test wildcard glob expansion on BOTH merge-quotes AND plan-trip-shortlist (--max-hubs 0 explicit!)
            glob_pat = str(root / "wave_*.json")
            p_pts0 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "plan-trip-shortlist", "--base", str(base_f), "--extra", glob_pat, "--max-hubs", "0"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_pts0.returncode, 0, p_pts0.stdout + p_pts0.stderr)
            self.assertEqual(json.loads(p_pts0.stdout)["selected_hubs_count"], 0)

            out_m43 = root / "m43.json"
            p_m43 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_f), "--extra", glob_pat, "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(out_m43)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_m43.returncode, 0, p_m43.stdout + p_m43.stderr)
            s43 = json.loads(p_m43.stdout)
            self.assertEqual(s43["wave_audit_summary"]["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertIn("WAVE_AUDIT_NOT_FIRST_KEY(wave_02.json)", s43["wave_audit_summary"]["hygiene_warnings"])

            m43 = json.loads(out_m43.read_text(encoding="utf-8"))
            rt_it = next(x for x in m43["itineraries"] if x["itinerary_id"] == "rt-align-1")
            self.assertEqual(len(rt_it["legs"]), 2, "RT alignment must NEVER drop return leg!")
            self.assertEqual(rt_it["legs"][0]["segments"][0]["arr_local"], "2027-02-06T02:45:00")
            self.assertTrue(rt_it["legs"][0]["segments"][0].get("self_transfer_after"), "self_transfer_after must be preserved in place!")
            self.assertEqual(rt_it["tickets"][0]["mandatory_fee_orig"], 120)
            self.assertEqual(rt_it["tickets"][0]["verification_tier"], "DISCOVERED")
            dr_it = next(x for x in m43["itineraries"] if x["itinerary_id"] == "drift-359s")
            self.assertEqual(dr_it["legs"][0]["segments"][0]["arr_local"], "2027-02-06T03:00:00", "359s (>300s) drift must NOT be overwritten!")

            # Adversarial negative waves:
            # 1) w_bad (GF_L1): CAPTCHA retry (reason=403 + status=BLOCKED_BY_CAPTCHA),
            #    starved FRA omitted from batch_hubs, structured >64-char dynamic lead,
            #    ambiguous 2-flight alignment, cross-route reject, missing currency shorthand, and compact Trip.com without filter reset!
            # 2) w_bad_exp (EXPLORE_GF_FOLLOWUP): non-pure explore phase with gf: unit and missing gf_batch_card_counts!
            w_bad = root / "bad_wave.json"
            long_lead = "trip:bud:2027-02-05:structured_lead_exceeding_sixty_four_chars_for_regression_guard"
            w_bad.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_03_bad", "phase": "GF_L1",
                    "planned_units": ["trip:MAD:2027-02-05", "gf:b1:2027-02-06", "l3:CA002"],
                    "checked_units": ["trip:MAD:2027-02-05", "gf:b1:2027-02-06"],
                    "blocked_or_failed_units": ["l3:CA002:NETWORK_RESET"],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-06", "direction": "OUTBOUND", "total_cards": 300, "batch_hubs": ["MAD"], "card_counts_by_hub": {"MAD": 300}}],
                    "dynamic_leads": ["GF:OTP: 2027-02-05", long_lead],
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    {
                        "itinerary_id": "sh-trip-1", "purchase_structure": "SINGLE",
                        "legs": [{"dep_iata": "PVG", "arr_iata": "MAD", "flight_no": "MU709", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}],
                        "price": 2700, "currency": "CNY", "seller": "Trip.com",
                    },
                    {
                        "itinerary_id": "ambig-ca", "purchase_structure": "SINGLE",
                        "flights": ["CA101", "CA102"], "dep_date": "2027-02-05", "dep_iata": "PVG", "arr_iata": "MAD",
                        "price": 2400, "currency": "CNY", "seller": "Google Flights",
                    },
                    {
                        "itinerary_id": "xroute-mu", "purchase_structure": "SINGLE",
                        "flights": ["MU666"], "dep_date": "2027-02-05", "dep_iata": "PVG", "arr_iata": "MAD",
                        "price": 2200, "currency": "CNY", "seller": "Google Flights",
                    },
                    {
                        "itinerary_id": "no-ccy-sh", "purchase_structure": "SINGLE",
                        "legs": [{"dep_iata": "PVG", "arr_iata": "MAD", "flight_no": "IB6888", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T18:00:00"}],
                        "price": 2900, "seller": "Google Flights",
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")
            w_bad_exp = root / "bad_exp.json"
            w_bad_exp.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_04_bad_exp", "phase": "EXPLORE_GF_FOLLOWUP",
                    "planned_units": ["gf:b1:2027-02-06"], "checked_units": ["gf:b1:2027-02-06"],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")
            p_bad = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_f), "--extra", str(w_01), "--extra", str(w_bad), "--extra", str(w_bad_exp), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "mbad.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_bad.returncode, 2)
            sbad = json.loads(p_bad.stdout)
            self.assertTrue(any("ambig-ca:AMBIGUOUS_BASE_CANDIDATES" in w for w in sbad["alignment_warnings"]), sbad["alignment_warnings"])
            self.assertTrue(any("xroute-mu:NO_BASE_MATCH" in w for w in sbad["alignment_warnings"]), sbad["alignment_warnings"])
            self.assertTrue(any("no-ccy-sh:MISSING_TICKET_PRICE_OR_CURRENCY" in w for w in sbad["schema_warnings"]), sbad["schema_warnings"])
            bg_b = sbad["wave_audit_summary"]["blocking_gaps"]
            hyg_b = sbad["wave_audit_summary"]["hygiene_warnings"]
            dg_b = sbad["wave_audit_summary"]["disclosed_gaps"]
            self.assertFalse(any("CAPTCHA_RETRY_FORBIDDEN" in g for g in bg_b), bg_b)
            self.assertTrue(any("CAPTCHA_RETRY_FORBIDDEN" in g for g in hyg_b), hyg_b)
            self.assertTrue(any("CAPTCHA_RETRY_FORBIDDEN" in g for g in dg_b), dg_b)
            self.assertTrue(any("UNRESOLVED_GF_STARVED_HUB(FRA" in g for g in bg_b), bg_b)
            self.assertTrue(any("GF_BATCH_CARD_COUNTS_MISSING(wave_04_bad_exp)" in g for g in bg_b), bg_b)
            self.assertTrue(any("UNRESOLVED_DYNAMIC_LEAD(GF:OTP: 2027-02-05)" in g for g in bg_b), bg_b)
            self.assertTrue(any(f"UNRESOLVED_DYNAMIC_LEAD({long_lead})" in g for g in bg_b), bg_b)
            self.assertTrue(any("TRIP_FILTER_RESET_UNCONFIRMED" in g for g in bg_b), bg_b)
            self.assertTrue(any("UNRESOLVED_FAILED_UNIT(l3:CA002:NETWORK_RESET)" in g for g in bg_b), bg_b)

    def test_44_r2_joint_review_adversarial_regressions(self) -> None:
        """Exhaustive Round 2 adversarial regression suite covering every Neon R2 & Astra R2 P0/P1/P2 finding."""
        import io
        import sqlite3
        import urllib.error
        from unittest.mock import patch
        import flight_cli as fcli
        import ledger_db as ldb
        import ranking_engine as re_eng
        import search_engine as se

        cli_path = SCRIPTS_DIR / "flight_cli.py"

        # --- 1. ranking_engine.ticket_has_checked_baggage bilingual edge cases ---
        for txt_t in (
            "Carry-on 7kg | + 1x23kg free checked bag",
            "手提7kg；+1件23kg免费托运",
            "Carry-on 7kg, + 23kg checked included",
            "7kg carry-on (+1x23kg free checked)",
            "Checked: 1x23kg (no extra fee)",
            "含1件23kg托运（第2件另付费）",
            "Carry-on baggage included, Checked baggage included",
        ):
            self.assertTrue(re_eng.ticket_has_checked_baggage({"baggage_summary": txt_t}), f"Expected True for {txt_t!r}")
        for txt_f in (
            "Checked: 20kg (¥350)",
            "1x23kg checked (€55)",
            "Checked: 1x23kg (not included)",
            "Checked: 23kg, additional fee applies",
            "0 free hold",
        ):
            self.assertFalse(re_eng.ticket_has_checked_baggage({"baggage_summary": txt_f}), f"Expected False for {txt_f!r}")

        # --- 2. search_engine immediate 1-strike CAPTCHA circuit-breaker & strict HTTP taxonomy ---
        # 2a. Kiwi init 503+g-recaptcha halts IMMEDIATELY in 1 HTTP call across PVG -> MAD,BCN,LHR!
        k_calls = 0
        def _kiwi_init_cap(*a, **kw):
            nonlocal k_calls
            k_calls += 1
            raise urllib.error.HTTPError("https://mcp.kiwi.com/", 503, "Service Unavailable", {}, io.BytesIO(b"<html>g-recaptcha</html>"))
        with patch.object(se.urllib.request, "urlopen", side_effect=_kiwi_init_cap):
            ms_cap = se.search_multi_airport("PVG", "MAD,BCN,LHR", "2027-02-05", providers="kiwi", max_concurrency=1)
        self.assertEqual(k_calls, 1, f"Kiwi CAPTCHA must halt in 1 call, got {k_calls}")
        self.assertEqual(ms_cap["itineraries_count"], 0)

        # 2b. Google RT return-leg token RPC returns 200+g-recaptcha -> BLOCKED_BY_CAPTCHA, ZERO half-paired RT itineraries!
        g_rpc_seq = [
            (200, b')]}\'\n[[["wrb.fr","GetShoppingResults","[]"]]]', {}),
            (200, b"<html>g-recaptcha verify you are human</html>", {}),
        ]
        with patch.object(se, "_http_request", side_effect=g_rpc_seq), \
             patch.object(se, "parse_google_batchexecute", return_value=[[]]), \
             patch.object(se, "decode_google_payload", return_value=([{"itinerary_id": "g-out-1", "legs": [{"segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00", "operating_flight_no": "MU709"}]}], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "2400"}], "_gf_return_token": "tok_ret_1"}], None)):
            g_rt_res = se.search_google_flights("PVG", "MAD", "2027-02-05", return_date="2027-02-12")
        self.assertEqual(g_rt_res["status"], "BLOCKED_BY_CAPTCHA")
        self.assertEqual(g_rt_res["itineraries"], [])
        self.assertEqual(len(g_rt_res.get("outbound_leads") or []), 1)

        # 2c. Wizz Air 404+cf-turnstile -> 1 HTTP call ONLY, BLOCKED_BY_CAPTCHA (NO 7-call version probe!)
        w_calls = 0
        def _wizz_cap(*a, **kw):
            nonlocal w_calls
            w_calls += 1
            return (404, b"<html>cf-turnstile challenge</html>", {})
        with patch.object(se, "_http_request", side_effect=_wizz_cap):
            w_res = se.search_wizzair_direct("BUD", "LTN", "2027-02-05")
        self.assertEqual(w_calls, 1)
        self.assertEqual(w_res["status"], "BLOCKED_BY_CAPTCHA")

        # 2d. Google Calendar 200+cf-turnstile -> BLOCKED_BY_CAPTCHA
        with patch.object(se, "_http_request", return_value=(200, b"<html>cf-turnstile</html>", {})):
            gc_res = se.search_google_calendar("PVG", "MAD", "2027-02-05", "2027-02-10")
        self.assertEqual(gc_res["status"], "BLOCKED_BY_CAPTCHA")

        # 2e. Google RPC & Kiwi TimeoutError -> 1x 15-30s backoff retry, NO HTML GET fallback, TIMEOUT_RETRY_EXHAUSTED!
        g_to_urls: list[str] = []
        def _g_to(url, **kw):
            g_to_urls.append(url)
            raise TimeoutError("timed out")
        with patch.object(se, "_http_request", side_effect=_g_to), patch.object(se.time, "sleep") as m_gs:
            g_to_res = se.search_google_flights("PVG", "MAD", "2027-02-05")
        self.assertEqual(g_to_res["status"], "TIMEOUT_RETRY_EXHAUSTED")
        self.assertEqual(len(g_to_urls), 2)
        self.assertTrue(all("FlightsFrontendService" in u for u in g_to_urls), g_to_urls)
        m_gs.assert_called_once()
        self.assertGreaterEqual(m_gs.call_args[0][0], 15.0)
        self.assertLessEqual(m_gs.call_args[0][0], 30.0)

        with patch.object(se, "_http_request", side_effect=TimeoutError("read timeout")), patch.object(se.time, "sleep") as m_ks:
            k_to_res = se.search_kiwi_direct("PVG", "MAD", "2027-02-05", session_id="sid-1")
        self.assertEqual(k_to_res["status"], "TIMEOUT_RETRY_EXHAUSTED")
        m_ks.assert_called_once()

        # --- 3. Regional/Metro/Shortlist/Budget/Reverse-Radar fixes ---
        # 3a. 4-hub NORDIC -> PVG reverse detection & mixed metro ["PVG","SHA","NKG"] preservation
        self.assertTrue(se._is_reverse_regional_pool(["CPH", "ARN", "OSL", "HEL"], ["PVG"]))
        self.assertEqual(se._google_metro_target(["PVG", "SHA", "NKG"]), ["/m/06wjf", "NKG"])

        # 3b. 22 explicit reverse hubs in browser_only_plan -> all 22 preserved in GF, Trip.com capped & overflow disclosed
        rev22 = ["MAD", "BCN", "LHR", "CDG", "FRA", "AMS", "FCO", "MXP", "PRG", "VIE", "BUD", "ATH", "IST", "LIS", "WAW", "MUC", "HEL", "ZRH", "BER", "ARN", "CPH", "OSL"]
        bo22 = se.build_browser_only_plan(origins=rev22, destinations=["PVG", "SHA"], departure_date="2027-02-05")
        self.assertEqual(len(bo22["query"]["deep_dive_hubs"]), 22)
        self.assertLessEqual(len(bo22["query"]["trip_com_hubs"]), 20)
        self.assertTrue(bo22["stage2_deep_dive"].get("trip_com_budget_overflow_hubs"))

        # 3c. open_jaw budget accounts for RT + dep OW + ret OW union (total views <= 70)
        bo_oj = se.build_browser_only_plan(
            origins=["PVG", "SHA"], destinations="EUROPE",
            departure_date="2027-02-05", departure_date_end="2027-02-08", return_date="2027-02-15", open_jaw=True,
        )
        self.assertLessEqual(len(bo_oj["stage2_deep_dive"]["trip_com_browser_urls"]), 70)

        # 3d. Tight 5-day budget (cap=14): ALL 7 priced independent non-core dark horses survive (no fixed <=4 cap!)
        dh7 = ["OTP", "OPO", "MAN", "SOF", "ZRH", "ARN", "BER"]
        dh7_its = [{
            "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": f"TK{100+i}", "dep_iata": "PVG", "arr_iata": h, "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T20:00:00"}]}],
            "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": str(2100 + i * 50)}],
        } for i, h in enumerate(dh7)]
        sl_5d = se.build_post_gf_trip_shortlist(
            {"query": {"origins": ["PVG", "SHA"], "destinations": list(se.REGION_PRESETS["EUROPE"]), "departure_date": "2027-02-05", "departure_date_end": "2027-02-09"}, "itineraries": []},
            [{"itineraries": dh7_its}],
        )
        sl_5d_hubs = [r["hub"] for r in sl_5d["trip_com_schedule"]]
        self.assertEqual(len(sl_5d_hubs), 14)
        for h in dh7:
            self.assertIn(h, sl_5d_hubs, f"Independent dark horse {h} must NOT be evicted by arbitrary <=4 cap!")
        self.assertEqual(sl_5d["generated_url_count"], sum(len(r.get("trip_com_urls_by_date") or {}) for r in sl_5d["trip_com_schedule"]))
        self.assertEqual(sl_5d["generated_url_count"], 70)

        # 3e. build_post_gf_trip_shortlist: multi-batch BVP recovery, flat-leg RT, missing-currency rejection, OW/gateway separation
        sl_edge = se.build_post_gf_trip_shortlist(
            {
                "query": {"origins": ["PVG", "SHA"], "destinations": ["MAD", "BCN", "OTP"], "departure_date": "2027-02-05", "return_date": "2027-02-12", "max_stops": 0, "origin_gateways_added": ["HKG"]},
                "browser_verification_plan": {"google_flights_batches": [
                    {"batch_no": 1, "direction_side": "destinations", "origins": ["PVG"], "destinations": ["MAD", "BCN"]},
                    {"batch_no": 2, "direction_side": "destinations", "origins": ["PVG"], "destinations": ["OTP"]},
                ]},
                "itineraries": [
                    # Flat-leg RT PVG->OTP->PVG (0 stops each way!)
                    {"legs": [
                        {"direction": "out", "dep_iata": "PVG", "arr_iata": "OTP", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"},
                        {"direction": "return", "dep_iata": "OTP", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-12T22:00:00"},
                    ], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "3500"}]},
                    # Missing currency price=100 MUST NOT beat CNY 3500!
                    {"legs": [
                        {"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                        {"leg_id": "in", "segments": [{"dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-12T22:00:00"}]},
                    ], "tickets": [{"seller": "Google Flights", "price_orig": "100"}]},
                    # Expanded gateway HKG->OTP->HKG MUST go to gateway_trip_com_leads (NOT PVG->OTP!)
                    {"legs": [
                        {"leg_id": "out", "segments": [{"dep_iata": "HKG", "arr_iata": "OTP", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                        {"leg_id": "in", "segments": [{"dep_iata": "OTP", "arr_iata": "HKG", "dep_local": "2027-02-12T10:00:00", "arr_local": "2027-02-12T22:00:00"}]},
                    ], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "500"}]},
                    # One-way only PVG->BCN on RT query MUST go to oneway_only_leads!
                    {"legs": [{"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "BCN", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "300"}]},
                ],
            },
            [],
            max_hubs=1,
        )
        self.assertEqual([r["hub"] for r in sl_edge["trip_com_schedule"]], ["OTP"])
        self.assertIn("MAD", sl_edge.get("unpriced_missing_currency_hubs") or [])
        self.assertTrue(any("dcity=hkg&acity=otp" in g["trip_com_url"] for g in (sl_edge.get("gateway_trip_com_leads") or [])))
        self.assertTrue(any(o["hub"] == "BCN" for o in (sl_edge.get("oneway_only_leads") or [])))

        # 3f. search_flights_concurrent persists flex date window metadata in query
        with patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "NO_FARE", "itineraries": [], "manual_url": "https://kiwi.com/t"}):
            c_flex = se.search_flights_concurrent("PVG", "MAD", "2027-02-06", departure_flex_days=1, providers="kiwi")
        self.assertEqual(c_flex["query"]["departure_date"], "2027-02-05")
        self.assertEqual(c_flex["query"]["departure_date_end"], "2027-02-07")

        # --- 4. flight_cli: _expand_extra_paths, brief/ledger gap statuses, wave_audit & merge-quotes P0/P1 fixes ---
        with self.assertRaises(FileNotFoundError):
            fcli._expand_extra_paths(["nonexistent_wave_*.json"])

        # 4a. _render_brief_from_conn & ledger_db count TIMEOUT_RETRY_EXHAUSTED / LOGIN_WALL / BLOCKED_BY_ACCESS_DENIED / FILTER_RESET_FAILED as gaps!
        with tempfile.TemporaryDirectory() as td_g:
            cfg_g_p = Path(td_g) / "cfg_gap.yaml"
            cfg_g_p.write_text(json.dumps({
                "task_key": "t-gap", "route_label": "PVG->MAD", "trip_type": "ONE_WAY", "cabin": "ECONOMY",
                "pax": {"adults": 1}, "baggage": "NONE", "rank_mode": "ITINERARY_TOP10", "price_basis": "TICKET_TOTAL",
                "legs": [{"leg_id": "out", "origin": "PVG", "destination": "MAD", "depart_date": "2027-02-05"}],
                "airport_pool": {"origin_airports": ["PVG"], "destination_airports": ["MAD"]},
                "sources": {"l1_primary": ["Google_Flights", "Trip.com"]},
                "schedule": {"tz": "Asia/Shanghai"},
            }), encoding="utf-8")
            inp_g_p = Path(td_g) / "inp_gap.json"
            inp_g_p.write_text(json.dumps({
                "run_utc": "2026-12-27T01:00:00+00:00", "search_mode": "hybrid", "itineraries": [],
                "coverage": [
                    {"unit_key": f"Trip.com|CDP|PVG->MAD|d{i}", "source": "Trip.com", "purchase_structure": "ONE_WAY", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": f"2027-02-0{i}", "planned": 1, "attempted": 1, "status": st, "queried_at_utc": "2026-12-27T01:00:00+00:00", "error_detail": st}
                    for i, st in enumerate(("TIMEOUT_RETRY_EXHAUSTED", "LOGIN_WALL", "BLOCKED_BY_ACCESS_DENIED", "FILTER_RESET_FAILED"), 1)
                ],
            }), encoding="utf-8")
            p_gap = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "query", "--config", str(cfg_g_p), "--input", str(inp_g_p), "--lang", "en"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_gap.returncode, 0, p_gap.stderr)
            brief_gap = p_gap.stdout
            self.assertNotIn("Gaps None", brief_gap)
            for st_k in ("TIMEOUT_RETRY_EXHAUSTED", "LOGIN_WALL", "BLOCKED_BY_ACCESS_DENIED", "FILTER_RESET_FAILED"):
                self.assertIn(st_k, brief_gap)

        # 4b. merge-quotes & wave_audit adversarial suite
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_ok = root / "ev_ok.png"
            ev_ok.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)
            base_f = root / "base.json"
            base_f.write_text(json.dumps({
                "run_utc": "2026-12-27T12:00:00+00:00", "search_mode": "hybrid",
                "query": {"origins": ["LAX", "SFO"], "destinations": ["PVG", "SHA"], "departure_date": "2027-02-05", "departure_date_end": "2027-02-06"},
                "browser_verification_plan": {"google_flights_batches": [
                    {"batch_no": 1, "direction_side": "origins", "origins": ["LAX", "SFO"], "destinations": ["PVG", "SHA"]},
                ]},
                "itineraries": [
                    # Template on 02-05 for MU101
                    {"itinerary_id": "b-05", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU101", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "3000", "verification_tier": "DISCOVERED"}]},
                    # INDICATIVE Kiwi template (rank 0 - MUST NOT overwrite real schedule!)
                    {"itinerary_id": "b-ind", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "CA101", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "CA102", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T12:15:00", "arr_local": "2027-02-05T19:00:00"},
                    ]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "2500", "verification_tier": "INDICATIVE"}]},
                    # Trip.com REFRESHED (rank 2) template with PEK arrival 11:00 (MUST NOT overwrite BOOKING_CHECKED seg 0!)
                    {"itinerary_id": "b-tr2", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU201", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "MU202", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T13:15:00", "arr_local": "2027-02-05T20:00:00"},
                    ]}], "tickets": [{"seller": "Trip.com", "currency": "CNY", "price_orig": "2800", "verification_tier": "REFRESHED"}]},
                ],
                "coverage": [],
            }, ensure_ascii=False), encoding="utf-8")

            # Cross-folder same basename wave_01.json (dir1=GF reverse LAX/SFO, dir2=Trip) -> ZERO collision & ZERO false PVG/SHA starvation!
            d1, d2 = root / "dir1", root / "dir2"
            d1.mkdir(); d2.mkdir()
            w_gf = d1 / "wave_01.json"
            w_gf.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf", "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-05", "air:mu_cn"],
                    "checked_units": ["gf:b1:2027-02-05"],
                    "blocked_or_failed_units": [{"unit": "air:mu_cn", "reason": "LOGIN_WALL (not a CAPTCHA)"}],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"LAX": 150, "SFO": 150}}],
                    "dynamic_leads": ["search more tomorrow"],
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    # Nested segment aliases + multi-leg RT top-level self_transfer + baggage_recheck_required
                    {"itinerary_id": "rt-diy2", "purchase_structure": "DIY2", "self_transfer": True, "baggage_recheck_required": True, "legs": [
                        {"leg_id": "out", "segments": [
                            {"flight_no": "CA501", "origin": "PVG", "dest": "IST", "dep_time": "2027-02-05T10:00:00", "arr_time": "2027-02-05T16:00:00"},
                            {"flight_no": "TK502", "origin": "IST", "dest": "MAD", "dep_time": "2027-02-05T17:15:00", "arr_time": "2027-02-05T20:30:00"},
                        ]},
                        {"leg_id": "in", "segments": [{"flight_no": "MU503", "origin": "MAD", "dest": "PVG", "dep_time": "2027-02-12T10:00:00", "arr_time": "2027-02-13T05:00:00"}]},
                    ], "tickets": [
                        {"ticket_no": 1, "seller": "Air China", "currency": "CNY", "price_orig": "2100", "segment_indices": [0]},
                        {"ticket_no": 2, "seller": "Turkish", "currency": "CNY", "price_orig": "900", "segment_indices": [1, 2]},
                    ]},
                    # Real 11:50 layover MUST NOT be overwritten by INDICATIVE template's 11:00!
                    {"itinerary_id": "keep-real-1150", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "CA101", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:50:00"},
                        {"operating_flight_no": "CA102", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T12:15:00", "arr_local": "2027-02-05T19:00:00"},
                    ]}], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "2600", "verification_tier": "DISCOVERED"}]},
                    # DIY2 Ticket 1 BOOKING_CHECKED (PEK arr 12:00) MUST NOT be overwritten by Trip.com REFRESHED (11:00)!
                    {"itinerary_id": "protect-l3-seg0", "purchase_structure": "DIY2", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU201", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T12:00:00"},
                        {"operating_flight_no": "MU202", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T13:15:00", "arr_local": "2027-02-05T20:00:00", "self_transfer": True},
                    ]}], "tickets": [
                        {"ticket_no": 1, "seller": "China Eastern", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "1500", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_ok), "segment_indices": [0]},
                        {"ticket_no": 2, "seller": "China Eastern", "currency": "CNY", "price_orig": "1400", "verification_tier": "DISCOVERED", "segment_indices": [1]},
                    ]},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            w_tr = d2 / "wave_01.json"
            w_tr.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_trip", "phase": "TRIP_L1",
                    "planned_units": ["trip:MAD:2027-02-05", "air:mu_global"],
                    "checked_units": ["trip:MAD:2027-02-05", "air:mu_global"],
                    "trip_filter_reset_confirmed": True, "trip_standard_adult_confirmed": True,
                    "multi_day_window_complete": True,
                },
                "itineraries": [{"itinerary_id": "tr-ok", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "IB1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}], "tickets": [{"seller": "Trip.com", "currency": "CNY", "price_orig": "3100"}]}],
            }, ensure_ascii=False), encoding="utf-8")

            out_ok = root / "m_ok.json"
            p_ok = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_f), "--extra", str(w_gf), "--extra", str(w_tr), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(out_ok)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            s_ok = json.loads(p_ok.stdout)
            self.assertTrue(any("DYNAMIC_LEAD_PROSE_NOTE" in h for h in s_ok["wave_audit_summary"]["hygiene_warnings"]))
            self.assertTrue(any("ALIGNMENT_CONFLICT_PROTECTED_SEGMENT" in w for w in s_ok["alignment_warnings"]), s_ok["alignment_warnings"])
            m_ok = json.loads(out_ok.read_text(encoding="utf-8"))
            by_id = {x["itinerary_id"]: x for x in m_ok["itineraries"]}
            self.assertTrue(by_id["rt-diy2"]["legs"][0]["segments"][1].get("self_transfer"))
            self.assertTrue(by_id["rt-diy2"]["legs"][0]["segments"][0].get("baggage_recheck_required"))
            self.assertEqual(by_id["keep-real-1150"]["legs"][0]["segments"][0]["arr_local"], "2027-02-05T11:50:00")
            self.assertEqual(by_id["protect-l3-seg0"]["legs"][0]["segments"][0]["arr_local"], "2027-02-05T12:00:00")

            # Now test ALL blocking violations in one adversarial merge!
            w_v1 = root / "v1.json"
            w_v1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_v", "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-05", "trip:MAD", "trip:LHR", "l3:u1"],
                    "checked_units": ["gf:b1:2027-02-05", "trip:MAD"],
                    "blocked_or_failed_units": [
                        {"unit": "gf:b1:2027-02-05", "reason": "403 - 人机验证"},
                        {"unit": "trip:LHR", "reason": "LOGIN_WALL"},
                        {"unit": "l3:u1", "reason": "TIMEOUT_RETRY_EXHAUSTED"},
                    ],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "total_cards": 100, "card_counts_by_hub": {"LAX": 100}}],
                    "trip_filter_reset_confirmed": True,
                    "dynamic_leads": ["GF : OTP : 2027-02-05", {"lead_id": "gf:b3", "status": "BLOCKED", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "multi_day_window_complete": False,
                },
                "itineraries": [
                    # Date-only shorthand 02-06 MUST NOT align to 02-05 MU101!
                    {"itinerary_id": "sh-06", "flights": ["MU101"], "dep_date": "2027-02-06", "price": 2000, "currency": "CNY", "seller": "Google Flights"},
                    # Empty return leg segments=[] -> EMPTY_LEG_SEGMENTS fatal error!
                    {"itinerary_id": "empty-ret", "legs": [
                        {"leg_id": "out", "segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                        {"leg_id": "in", "segments": []},
                    ], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "2500"}]},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            w_v2 = root / "v2.json"
            w_v2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_v", "phase": "GF_L1",
                    "planned_units": ["gf:b2:2027-02-05", "l3:u1"],
                    "checked_units": ["gf:b2:2027-02-05", "l3:u1"],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "total_cards": 10, "card_counts_by_hub": {"LAX": 10}}],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }, ensure_ascii=False), encoding="utf-8")
            p_v = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_f), "--extra", str(w_v1), "--extra", str(w_v2), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_v.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_v.returncode, 2)
            sv = json.loads(p_v.stdout)
            bg_v = "\n".join(sv["wave_audit_summary"]["blocking_gaps"])
            hyg_v = "\n".join(sv["wave_audit_summary"]["hygiene_warnings"])
            dg_v = "\n".join(sv["wave_audit_summary"]["disclosed_gaps"])
            for tok in (
                "CAPTCHA_SAME_WAVE_CONTRADICTION",
                "MULTI_DAY_WINDOW_INCOMPLETE(wave_01_v)",
                "UNRESOLVED_DYNAMIC_LEAD(GF : OTP : 2027-02-05)",
                "TRIP_STANDARD_ADULT_UNCONFIRMED(wave_01_v)",
                "GF_BATCH_CARD_COUNTS_INCOMPLETE(wave_02_v:b2)",
                "EMPTY_LEG_SEGMENTS",
            ):
                self.assertIn(tok, bg_v, f"Missing {tok} in blocking_gaps:\n{bg_v}")
            self.assertNotIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES", bg_v)
            self.assertNotIn("TIMEOUT_RETRY_LIMIT_EXCEEDED", bg_v)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES", hyg_v)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES", dg_v)
            self.assertIn("TIMEOUT_RETRY_LIMIT_EXCEEDED", hyg_v)
            self.assertTrue(any("sh-06:NO_BASE_MATCH" in w for w in sv["alignment_warnings"]), sv["alignment_warnings"])

    def test_45_r3_p0_and_severe_p1_regressions(self) -> None:
        """Round 3 P0 & severe P1 regression suite across ranking_engine, search_engine, and flight_cli."""
        from unittest.mock import patch
        import ranking_engine as re_eng
        import search_engine as se

        # 1. ranking_engine: paid primary checked bags rejected; free primary + 2nd-bag fee preserved
        for paid_txt in (
            "Checked: 20kg (+¥350)",
            "Checked: 20kg (JPY 3500)",
            "Checked: 20kg ¥350",
            "Checked: 23kg | additional fee applies",
        ):
            self.assertFalse(re_eng.ticket_has_checked_baggage({"baggage_summary": paid_txt}), f"Expected False for {paid_txt!r}")
        for free_txt in (
            "含1件23kg托运（第2件另付费）",
            "1pc 23kg free checked (2nd bag +€50)",
            "23kg checked bag (no extra fee)",
        ):
            self.assertTrue(re_eng.ticket_has_checked_baggage({"baggage_summary": free_txt}), f"Expected True for {free_txt!r}")

        # 2. search_engine: full-body (>32KB) CAPTCHA detection, no false positive on email verify, Wizz 403/429 stops in 1 call
        big_captcha = ("x" * 34000) + "<div class='cf-turnstile'></div>"
        self.assertTrue(se._body_has_captcha_challenge(big_captcha))
        self.assertTrue(se._body_has_captcha_challenge("Please solve the CAPTCHA to continue"))
        self.assertFalse(se._body_has_captcha_challenge("Please verify that your email is correct"))

        wizz_hits = {"n": 0}
        def _fake_wizz_403(*a: Any, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            wizz_hits["n"] += 1
            return 403, b"Forbidden", {}
        with patch.object(se, "_http_request", side_effect=_fake_wizz_403):
            res_w403 = se._heal_wizz_version("27.4.0", timeout=5.0)
        self.assertEqual(res_w403, "__ACCESS_DENIED__")
        self.assertEqual(wizz_hits["n"], 1)

        # 3. search_engine: --check-flex Ryanair CAPTCHA stops at 1 request; Google 502 never becomes CAPTCHA; Kiwi unpaired RT -> outbound_leads
        fr_cal_hits = {"n": 0}
        def _fake_fr_cal(*a: Any, **kw: Any) -> dict[str, Any]:
            fr_cal_hits["n"] += 1
            return {"provider": "Ryanair", "status": "BLOCKED_BY_CAPTCHA", "points": [], "error": "cf-turnstile"}
        with patch.object(se, "search_ryanair_direct", return_value={"provider": "Ryanair", "status": "BLOCKED_BY_CAPTCHA", "itineraries": [], "calendar": [], "error": "cf-turnstile"}), \
             patch.object(se, "search_price_calendar", side_effect=_fake_fr_cal):
            res_flex_cap = se.search_multi_airport("MAD", "BCN", "2027-02-05", providers="ryanair", max_concurrency=1, check_flex=True)
        self.assertEqual(fr_cal_hits["n"], 0, "Tripped Ryanair CAPTCHA must skip calendar flex check!")
        self.assertIn("RYANAIR", res_flex_cap.get("captcha_blocked_sources") or [])

        def _fake_gf_502(*a: Any, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            return 502, b"<html>502 Bad Gateway</html>", {}
        with patch.object(se, "_http_request", side_effect=_fake_gf_502), patch.object(se.time, "sleep"):
            res_g502 = se.search_multi_airport("PVG", "MAD,BCN", "2027-02-05", providers="google", max_concurrency=1)
        self.assertFalse(any(c.get("status") == "BLOCKED_BY_CAPTCHA" for c in res_g502["coverage"]), res_g502["coverage"])

        ow_only_it = {
            "itinerary_id": "kw-ow-1", "purchase_structure": "SINGLE",
            "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "80", "verification_tier": "DISCOVERED"}],
        }
        with patch.object(se, "search_kiwi_direct", return_value={"provider": "Kiwi", "status": "PRICED", "itineraries": [ow_only_it], "manual_url": "https://kiwi.com/t"}):
            res_rt_ow = se.search_flights_concurrent("PVG", "MAD", "2027-02-05", return_date="2027-02-12", providers="kiwi")
        self.assertEqual(res_rt_ow["itineraries"], [], "Unpaired OW must NEVER enter RT itineraries!")
        self.assertEqual(len(res_rt_ow.get("outbound_leads") or []), 1)

        # 4. search_engine: 6-origin batching keeps YIW; browser_only explicit vs preset; non-EU shortlist; multi-anchor NKG
        bvp_6o = se.build_browser_verification_plan(
            origins=["PVG", "NKG", "HGH", "NGB", "WNZ", "YIW"], destinations=["MAD", "BCN"],
            departure_date="2027-02-05", return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        covered_origs = {o for b in bvp_6o["google_flights_batches"] for o in (b.get("origins") or [])}
        self.assertIn("YIW", covered_origs)

        plan_krk = se.build_browser_only_plan(origins="PVG", destinations="EUROPE,KRK", departure_date="2027-02-05", max_stops=0)
        self.assertIn("KRK", plan_krk["stage2_deep_dive"]["deep_dive_hubs"])
        self.assertEqual(plan_krk["stage2_deep_dive"]["target_hub_count"], 11)
        self.assertEqual(plan_krk["query"].get("max_stops"), 0)

        us_hubs = [f"U{i:02d}" for i in range(23)]
        sl_us = se.build_post_gf_trip_shortlist(
            {
                "query": {"origins": ["PVG"], "destinations": us_hubs, "departure_date": "2027-02-05"},
                "itineraries": [
                    {"legs": [{"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": h, "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "2000"}]}
                    for h in us_hubs[12:]
                ],
            },
            [],
            max_hubs=20,
        )
        sl_us_hubs = {r["hub"] for r in sl_us["trip_com_schedule"]}
        for h_priced in us_hubs[12:]:
            self.assertIn(h_priced, sl_us_hubs, f"Priced US hub {h_priced} must not be evicted by arbitrary 12-hub floor!")

        sl_nkg = se.build_post_gf_trip_shortlist(
            {
                "query": {"origins": ["PVG", "SHA", "NKG"], "destinations": ["OTP"], "departure_date": "2027-02-05"},
                "itineraries": [
                    {"legs": [{"leg_id": "out", "segments": [{"dep_iata": "NKG", "arr_iata": "OTP", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}], "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "500"}]},
                ],
            },
            [],
        )
        self.assertTrue(any("dcity=nkg&acity=otp" in str(r.get("trip_com_url") or "") for r in sl_nkg["trip_com_schedule"]))

        # 5. flight_cli: cross-stage CAPTCHA ordering, airchina.com.cn vs ceair.com.cn, dynamic_leads CHECKED, protected BOOKING_CHECKED segment, arrive_before, coverage gap synthesis & mixed CDP+manual merge
        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_png = root / "ev.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)
            base_p = root / "base.json"
            base_p.write_text(json.dumps({
                "run_utc": "2026-12-27T12:00:00+00:00", "search_mode": "hybrid",
                "query": {
                    "origins": ["PVG"], "destinations": ["MAD", "OTP"], "departure_date": "2027-02-05",
                    "arrive_before_local": "2027-02-05T18:00:00", "arrive_before_tz": "Europe/Madrid",
                },
                "itineraries": [
                    {"itinerary_id": "b-tpl", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T17:00:00"},
                    ]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "2500", "verification_tier": "REFRESHED"}]},
                ],
                "coverage": [{"unit_key": "Kiwi|OW|PVG->MAD|2027-02-05", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "NO_FARE", "queried_at_utc": "2026-12-27T12:00:00+00:00"}],
            }), encoding="utf-8")

            # 5a. Cross-stage wave_02_trip CAPTCHA (via "403 Please verify that you are human") blocks wave_01_l3 on source="Trip.com" AND dynamic_leads CHECKED
            w_t2 = root / "wave_02_trip.json"
            w_t2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_trip", "phase": "TRIP_L1", "source": "Trip.com",
                    "planned_units": ["trip:MAD:2027-02-05"], "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "trip:MAD:2027-02-05", "reason": "403 Please verify that you are human"}],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }), encoding="utf-8")
            w_l3 = root / "wave_01_l3.json"
            w_l3.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_l3", "phase": "L3_CHECKOUT", "source": "Trip.com",
                    "planned_units": ["l3:MU563+VN19:2027-02-05"], "checked_units": ["l3:MU563+VN19:2027-02-05"],
                    "dynamic_leads": [{"unit": "trip:OTP:2027-02-05", "status": "CHECKED"}],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }), encoding="utf-8")
            p_cs = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(w_t2), "--extra", str(w_l3), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_cs.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_cs.returncode, 0, p_cs.stdout + p_cs.stderr)
            was_cs = json.loads(p_cs.stdout)["wave_audit_summary"]
            self.assertEqual(was_cs["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was_cs["blocking_gaps"], [])
            hyg_cs = "\n".join(was_cs["hygiene_warnings"])
            dg_cs = "\n".join(was_cs["disclosed_gaps"])
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_01_l3:TRIP:l3:MU563+VN19:2027-02-05)", hyg_cs)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_01_l3:TRIP:trip:OTP:2027-02-05)", hyg_cs)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_01_l3:TRIP:l3:MU563+VN19:2027-02-05)", dg_cs)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_01_l3:TRIP:trip:OTP:2027-02-05)", dg_cs)

            # 5b. airchina.com.cn CAPTCHA must NOT block ceair.com.cn; protected BOOKING_CHECKED segment survives approximate_intermediate_times=True; arrive_before prunes 18:00; gaps enter coverage!
            w_ok = root / "wave_01_l3_ok.json"
            w_ok.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_l3", "phase": "L3_CHECKOUT",
                    "planned_units": ["https://www.airchina.com.cn/book"],
                    "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "https://www.airchina.com.cn/book", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "multi_day_window_complete": True,
                },
                "itineraries": [],
            }), encoding="utf-8")
            w_ok2 = root / "wave_02_l3_ok.json"
            w_ok2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_l3", "phase": "L3_CHECKOUT",
                    "planned_units": ["https://www.ceair.com.cn/book"],
                    "checked_units": ["https://www.ceair.com.cn/book"],
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    {
                        "itinerary_id": "diy-prot", "purchase_structure": "DIY2", "approximate_intermediate_times": True,
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T13:55:00"},
                            {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T17:00:00"},
                        ]}],
                        "tickets": [
                            {"seller": "CEAir", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_png), "currency": "CNY", "price_orig": "1200", "segment_indices": [0]},
                            {"seller": "Kiwi", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "1100", "segment_indices": [1]},
                        ],
                    },
                    {
                        "itinerary_id": "arr-cut-out", "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "IB9", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                        "tickets": [{"seller": "Iberia", "currency": "CNY", "price_orig": "1500", "verification_tier": "REFRESHED"}],
                    },
                ],
            }), encoding="utf-8")
            cdp_extra = root / "extra_cdp.json"
            cdp_extra.write_text(json.dumps({
                "run_utc": "2026-12-27T12:05:00+00:00", "itineraries": [], "coverage": [],
                "unverified_browser_leads": [{"route": "PVG->OTP", "price": 999}],
                "cdp_audit_summary": {"status": "PARTIAL", "coverage_incomplete": True, "tasks_available": 2, "tasks_planned": 1, "unexecuted_tasks_count": 1, "unexecuted_tasks": [{"source": "Trip.com", "hub": "OTP", "date": "2027-02-05", "reason": "BUDGET_CAP"}], "unexecuted_starved_followups": [], "unexecuted_explore_urls": [], "unexecuted_l3_tasks": [], "date_resolution_failed_count": 0, "blocked_sources": [], "blocked_login_hosts": []},
            }), encoding="utf-8")
            out_mix = root / "merged_mix.json"
            p_mix = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(cdp_extra), "--extra", str(w_ok), "--extra", str(w_ok2), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(out_mix)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_mix.returncode, 0, p_mix.stdout + p_mix.stderr)
            s_mix = json.loads(p_mix.stdout)
            self.assertEqual(s_mix["status"], "PARTIAL_WITH_DISCLOSED_GAPS")
            self.assertEqual(s_mix["arrive_before_pruned_count"], 1)
            m_mix = json.loads(out_mix.read_text(encoding="utf-8"))
            self.assertEqual(m_mix["cdp_audit_summary"]["status"], "PARTIAL")
            self.assertEqual(len(m_mix["unverified_browser_leads"]), 1)
            diy_m = next(x for x in m_mix["itineraries"] if x["itinerary_id"] == "diy-prot")
            self.assertEqual(diy_m["legs"][0]["segments"][0]["arr_local"], "2027-02-05T13:55:00", "Protected BOOKING_CHECKED segment MUST NOT be overwritten!")
            self.assertTrue(any(c.get("status") == "BLOCKED_BY_CAPTCHA" for c in m_mix["coverage"]), "Wave CAPTCHA gap must be synthesized into coverage!")

    def test_46_r4_joint_review_p0_p1_regressions(self) -> None:
        """Round 4 Joint Review regression suite covering all 8 P0 + 8 P1 findings."""
        import base64
        import urllib.parse
        from unittest.mock import patch
        import search_engine as se

        # 1. P0 #1: Wizz 404/403 "Please complete the reCAPTCHA to continue." + check_flex -> 1 req total, BLOCKED_BY_CAPTCHA
        for code_w in (404, 403):
            wz_cnt = {"n": 0}
            def _fake_wz_cap(*a: Any, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
                wz_cnt["n"] += 1
                return code_w, b'{"message":"Please complete the reCAPTCHA to continue."}', {}
            with patch.object(se, "_http_request", side_effect=_fake_wz_cap):
                res_w = se.search_multi_airport("MAD", "BCN", "2027-02-05", providers="wizzair", max_concurrency=1, check_flex=True)
            self.assertEqual(wz_cnt["n"], 1, f"Wizz HTTP {code_w} reCAPTCHA must stop after 1 request!")
            self.assertIn("WIZZAIR", res_w.get("captcha_blocked_sources") or [])

        # 2. P0 #2: watch_upstream_interfaces Wizz CAPTCHA -> 1 request, BLOCKED_BY_CAPTCHA, never __CAPTCHA__ live_version
        wu_cnt = {"n": 0}
        def _fake_wu_http(url: str, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            if "wizzair" in url:
                wu_cnt["n"] += 1
                return 403, b"Please solve the CAPTCHA to continue", {}
            return 200, b"{}", {}
        with patch.object(se, "_http_request", side_effect=_fake_wu_http):
            wu_res = se.watch_upstream_interfaces(check_github=False, timeout=3.0)
        self.assertEqual(wu_cnt["n"], 1)
        self.assertEqual(wu_res["checks"]["wizzair"]["status"], "BLOCKED_BY_CAPTCHA")
        self.assertNotEqual(wu_res["checks"]["wizzair"].get("live_version"), "__CAPTCHA__")
        self.assertFalse(any(d.get("component") == "Wizz Air" for d in wu_res["drifts"]))

        # 3. P0 #3 & P0 #8: Kiwi same-direction RT rejected; 6 OW + 7th valid RT with max_results=6 returns the 7th RT
        same_dir_rt = {
            "itinerary_id": "bad-same-dir", "purchase_structure": "SINGLE",
            "legs": [
                {"leg_id": "out", "segments": [{"operating_flight_no": "IB1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                {"leg_id": "ret", "segments": [{"operating_flight_no": "IB2", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-20T18:00:00"}]},
            ],
            "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "1988", "verification_tier": "DISCOVERED"}],
        }
        paired_sd, leads_sd = se._split_roundtrip_complete_and_leads([same_dir_rt], is_roundtrip=True, orig_pool=["PVG"], dest_pool=["MAD"])
        self.assertEqual(paired_sd, [])
        self.assertEqual(leads_sd[0]["gap_reason"], "INVALID_ROUND_TRIP_DIRECTION")

        kiwi_payload_7 = {
            "currency": "CNY",
            "itineraries": [
                {"price": 500 + i, "outbound": {"segments": [{"from": "PVG", "to": "MAD", "departureTime": "2027-02-05T10:00:00", "arrivalTime": "2027-02-05T18:00:00", "carrier": "MU", "flightNumber": str(10 + i)}]}}
                for i in range(6)
            ] + [
                {
                    "price": 3200,
                    "outbound": {"segments": [{"from": "PVG", "to": "MAD", "departureTime": "2027-02-05T10:00:00", "arrivalTime": "2027-02-05T18:00:00", "carrier": "MU", "flightNumber": "709"}]},
                    "inbound": {"segments": [{"from": "MAD", "to": "PVG", "departureTime": "2027-02-20T12:00:00", "arrivalTime": "2027-02-21T07:00:00", "carrier": "MU", "flightNumber": "710"}]},
                }
            ],
        }
        parsed_7 = se.parse_kiwi_response(kiwi_payload_7, max_results=6, is_roundtrip=True)
        paired_7, leads_7 = se._split_roundtrip_complete_and_leads(parsed_7, is_roundtrip=True, orig_pool=["PVG"], dest_pool=["MAD"])
        self.assertEqual(len(paired_7), 1)
        self.assertEqual(len(leads_7), 6)

        # 4. P1 #2: Kiwi shared init 503 -> 1 HTTP call total, UPSTREAM_CHALLENGE
        k503_cnt = {"n": 0}
        def _fake_k503(*a: Any, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            k503_cnt["n"] += 1
            return 503, b"Service Unavailable", {}
        with patch.object(se, "_http_request", side_effect=_fake_k503):
            res_k503 = se.search_multi_airport("PVG", "MAD,BCN,ATH,FRA", "2027-02-05", providers="kiwi", max_concurrency=1)
        self.assertEqual(k503_cnt["n"], 1, "Kiwi shared init 503 must stop without repeated init/call probing!")
        self.assertTrue(all(c["status"] == "UPSTREAM_CHALLENGE" for c in res_k503["coverage"]))

        # 5. P1 #3: GF return-leg RPC 503 -> UPSTREAM_CHALLENGE (NOT NO_FARE) with outbound_leads preserved
        gf_call = {"n": 0}
        def _fake_gf_ret503(*a: Any, **kw: Any) -> tuple[int, bytes, dict[str, str]]:
            gf_call["n"] += 1
            if gf_call["n"] == 1:
                return 200, b")]}'\n", {}
            return 503, b"503 Service Unavailable", {}
        fake_out_it = {
            "itinerary_id": "gf-1", "provider": "Google_Flights", "purchase_structure": "SINGLE",
            "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "IB1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "3500"}],
            "_gf_return_token": "tok-ret-1",
        }
        with patch.object(se, "_http_request", side_effect=_fake_gf_ret503), \
             patch.object(se, "parse_google_batchexecute", return_value=[{"dummy": 1}]), \
             patch.object(se, "decode_google_payload", return_value=([fake_out_it], None)):
            res_gfr = se.search_google_flights("PVG", "MAD", "2027-02-05", return_date="2027-02-20")
        self.assertEqual(res_gfr["status"], "UPSTREAM_CHALLENGE")
        self.assertEqual(len(res_gfr.get("outbound_leads") or []), 1)

        # 6. P1 #4: --check-flex calendar 403/503 logged in coverage AND provider_summary
        with patch.object(se, "search_ryanair_direct", return_value={"provider": "Ryanair", "status": "PRICED", "itineraries": [], "calendar": []}), \
             patch.object(se, "search_price_calendar", return_value={"calendar": [], "provider_statuses": [{"provider": "Ryanair", "status": "BLOCKED_BY_ACCESS_DENIED", "error": "HTTP 403"}]}):
            res_cal403 = se.search_multi_airport("MAD", "BCN", "2027-02-05", providers="ryanair", max_concurrency=1, check_flex=True)
        self.assertTrue(any(c.get("status") == "BLOCKED_BY_ACCESS_DENIED" for c in res_cal403["coverage"]))
        self.assertGreaterEqual(res_cal403["provider_summary"]["Ryanair"]["blocked"], 1)

        # 7. P1 #5: build_browser_only_plan 6 origins encodes YIW in decoded tfs=
        bo6 = se.build_browser_only_plan(origins="PVG,NKG,HGH,NGB,WNZ,YIW", destinations="EUROPE", departure_date="2027-02-05")
        decoded_blob = b""
        for u_rec in bo6["stage2_deep_dive"]["google_flights_browser_urls"]:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(u_rec["url"]).query)
            if "tfs" in qs:
                t = qs["tfs"][0]
                decoded_blob += base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
        self.assertIn(b"YIW", decoded_blob, "6th origin YIW must be encoded in browser_only GF tfs= URLs!")

        # 8. P1 #6, #7, #8: build_post_gf_trip_shortlist multi-anchor fairness, overnight flat RT split, gateway RT dedup
        hubs7 = ["MAD", "BCN", "LHR", "CDG", "FRA", "AMS", "FCO"]
        its_ma = []
        for anc in ("PVG", "NKG"):
            for i_h, h7 in enumerate(hubs7):
                its_ma.append({
                    "legs": [{"leg_id": "out", "segments": [{"dep_iata": anc, "arr_iata": h7, "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                    "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": str(2000 + i_h * 50)}],
                })
        sl_ma = se.build_post_gf_trip_shortlist(
            {"query": {"origins": ["PVG", "NKG"], "destinations": hubs7 + ["HHN"], "explicit_destinations": ["HHN"], "departure_date": "2027-02-05", "departure_date_end": "2027-02-09"}, "itineraries": its_ma},
            [], max_hubs=20, max_views=70,
        )
        sched_hubs_ma = [r["hub"] for r in sl_ma["trip_com_schedule"]]
        self.assertIn("HHN", sched_hubs_ma, "Explicit HHN must be scheduled in Pass 1 before 2nd anchors consume slots!")
        self.assertEqual(sl_ma["selected_hubs_count"], len(set(sched_hubs_ma)))

        # P1 #7: overnight outbound connection PVG->DXB +1d ->OTP ->PVG splits at OTP
        sl_flat = se.build_post_gf_trip_shortlist(
            {
                "query": {"origins": ["PVG"], "destinations": ["MAD", "OTP"], "departure_date": "2027-02-05", "return_date": "2027-02-20"},
                "itineraries": [{
                    "legs": [
                        {"dep_iata": "PVG", "arr_iata": "DXB", "dep_local": "2027-02-05T23:00:00", "arr_local": "2027-02-06T05:00:00"},
                        {"dep_iata": "DXB", "arr_iata": "OTP", "dep_local": "2027-02-06T09:00:00", "arr_local": "2027-02-06T13:00:00"},
                        {"dep_iata": "OTP", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-21T05:00:00"},
                    ],
                    "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "888"}],
                }],
            },
            [],
        )
        self.assertIn("OTP", [r["hub"] for r in sl_flat["trip_com_schedule"]])

        # P1 #8: gateway RT dedup includes return date & updates to lower price order-independently
        gw_it_hi = {
            "legs": [
                {"leg_id": "out", "segments": [{"dep_iata": "HKG", "arr_iata": "OTP", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                {"leg_id": "ret", "segments": [{"dep_iata": "OTP", "arr_iata": "HKG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-21T05:00:00"}]},
            ],
            "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "5555"}],
        }
        gw_it_lo = {
            "legs": [
                {"leg_id": "out", "segments": [{"dep_iata": "HKG", "arr_iata": "OTP", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
                {"leg_id": "ret", "segments": [{"dep_iata": "OTP", "arr_iata": "HKG", "dep_local": "2027-02-21T10:00:00", "arr_local": "2027-02-22T05:00:00"}]},
            ],
            "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "888"}],
        }
        sl_gw = se.build_post_gf_trip_shortlist(
            {"query": {"origins": ["PVG"], "origin_gateways_added": ["HKG"], "destinations": ["OTP"], "departure_date": "2027-02-05", "return_date": "2027-02-20", "return_date_end": "2027-02-21"}, "itineraries": [gw_it_hi, gw_it_lo]},
            [],
        )
        gw_prices = {g["best_return_date"]: g["est_cny"] for g in sl_gw.get("gateway_trip_com_leads") or []}
        self.assertEqual(gw_prices.get("2027-02-21"), 888.0)
        self.assertEqual(gw_prices.get("2027-02-20"), 5555.0)

        # 9. P0 #4, #5, #6, #7 + P1 #1: flight_cli merge-quotes adversarial suite
        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_png = root / "ev46.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)
            bvp_6 = se.build_browser_verification_plan(
                origins=["PVG", "NKG", "HGH", "NGB", "WNZ", "YIW"], destinations=["MAD", "BCN"],
                departure_date="2027-02-05", return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
                top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
                captcha_blocked_sources=["GOOGLE_FLIGHTS"],
            )
            self.assertTrue(all(b.get("status") == "SKIPPED_SOURCE_BLOCKED" for b in bvp_6["google_flights_batches"]))

            # Base without GF captcha for alignment + planned GF batch reconciliation
            bvp_6_ok = se.build_browser_verification_plan(
                origins=["PVG", "NKG", "HGH", "NGB", "WNZ", "YIW"], destinations=["MAD", "BCN"],
                departure_date="2027-02-05", return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
                top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
            )
            base_p = root / "base46.json"
            base_p.write_text(json.dumps({
                "run_utc": "2026-12-27T12:00:00+00:00", "search_mode": "hybrid",
                "query": {
                    "origins": ["PVG", "NKG", "HGH", "NGB", "WNZ", "YIW"], "destinations": ["MAD", "BCN"],
                    "departure_date": "2027-02-05", "arrive_before_local": "2027-02-05T18:00:00", "arrive_before_tz": "Europe/Madrid",
                },
                "browser_verification_plan": bvp_6_ok,
                "itineraries": [
                    {"itinerary_id": "tpl-2seg", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:00:00"},
                        {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T17:00:00"},
                    ]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "2500", "verification_tier": "REFRESHED"}]},
                    {"itinerary_id": "tpl-mu101", "purchase_structure": "SINGLE", "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU101", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:02:00"},
                    ]}], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "2400", "verification_tier": "REFRESHED"}]},
                ],
                "coverage": [],
            }), encoding="utf-8")

            # Wave covers ONLY batch 1 (PVG..WNZ), completely omitting batch 2 (YIW); tests P0 #4, #5, #6, #7!
            w_p = root / "wave_01_gf.json"
            w_p.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf", "phase": "GF_L1",
                    "planned_units": ["gf:b1:2027-02-05"], "checked_units": ["gf:b1:2027-02-05"],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 100, "card_counts_by_hub": {"MAD": 50, "BCN": 50}}],
                    "trip_filter_reset_confirmed": True, "trip_standard_adult_confirmed": True,
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    # P0 #4: DIY3 Ticket 0 BOOKING_CHECKED segment_indices=[0], Tickets 1-2 omit indices, approximate_intermediate_times=True
                    {
                        "itinerary_id": "diy3-partial-idx", "purchase_structure": "DIY3", "approximate_intermediate_times": True,
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T13:55:00"},
                            {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T17:00:00"},
                        ]}],
                        "tickets": [
                            {"seller": "CEAir", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_png), "currency": "CNY", "price_orig": "1000", "segment_indices": [0]},
                            {"seller": "Kiwi", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "800"},
                            {"seller": "Kiwi", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": "400"},
                        ],
                    },
                    # P0 #5: Empty-legs BOOKING_CHECKED shorthand 17:58 vs template 18:02 under 18:00 cutoff
                    {
                        "itinerary_id": "shorthand-1758", "purchase_structure": "SINGLE",
                        "flights": ["MU101"], "dep_iata": "PVG", "arr_iata": "MAD", "dep_date": "2027-02-05",
                        "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T17:58:00",
                        "tickets": [{"seller": "CEAir", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_png), "currency": "CNY", "price_orig": "500"}],
                    },
                    # P0 #6: Partial missing-ts CA2 on 02-06 MUST NOT shift to 02-05 template!
                    {
                        "itinerary_id": "partial-0206", "purchase_structure": "SINGLE",
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:00:00"},
                            {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-06T14:00:00", "arr_local": ""},
                        ]}],
                        "tickets": [{"seller": "Google Flights", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": "500"}],
                    },
                ],
            }), encoding="utf-8")
            out46 = root / "m46.json"
            p46 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(w_p), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(out46)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p46.returncode, 2, p46.stdout + p46.stderr)
            s46 = json.loads(p46.stdout)
            self.assertIn("partial-0206:leg0:NO_BASE_MATCH", s46["alignment_warnings"])
            self.assertIn("diy3-partial-idx:leg0:seg0:ALIGNMENT_CONFLICT_PROTECTED_SEGMENT", s46["alignment_warnings"])
            self.assertIn("shorthand-1758:leg0:seg0:ALIGNMENT_CONFLICT_PROTECTED_SEGMENT", s46["alignment_warnings"])
            # P0 #7: missing YIW batch MUST surface in uncovered_planned_gf_batches AND coverage!
            self.assertTrue(s46["wave_audit_summary"]["uncovered_planned_gf_batches"], s46["wave_audit_summary"])
            m46 = json.loads(out46.read_text(encoding="utf-8"))
            self.assertTrue(any(c.get("status") == "GF_PLANNED_BATCH_UNCOVERED" for c in m46["coverage"]))
            by46 = {x["itinerary_id"]: x for x in m46["itineraries"]}
            # P0 #4 verified
            self.assertEqual(by46["diy3-partial-idx"]["legs"][0]["segments"][0]["arr_local"], "2027-02-05T13:55:00")
            # P0 #5 verified: shorthand-1758 kept 17:58 and survived 18:00 cutoff!
            self.assertIn("shorthand-1758", by46)
            self.assertEqual(by46["shorthand-1758"]["legs"][0]["segments"][0]["arr_local"], "2027-02-05T17:58:00")
            # P0 #6 verified: partial-0206 NOT shifted onto 02-05!
            self.assertEqual(by46["partial-0206"]["legs"][0]["segments"][1]["dep_local"], "2027-02-06T14:00:00")
            self.assertEqual(by46["partial-0206"]["legs"][0]["segments"][1]["arr_local"], "")

            # P1 #1: Base captcha_blocked_sources=["GOOGLE_FLIGHTS"] blocks executed GF wave!
            base_cap = root / "base_cap46.json"
            base_cap.write_text(json.dumps({
                "run_utc": "2026-12-27T12:00:00+00:00", "captcha_blocked_sources": ["GOOGLE_FLIGHTS"],
                "itineraries": [], "coverage": [],
            }), encoding="utf-8")
            p_cap = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_cap), "--extra", str(w_p), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_cap46.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_cap.returncode, 2)
            was_cap46 = json.loads(p_cap.stdout)["wave_audit_summary"]
            self.assertFalse(any("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES" in g for g in was_cap46["blocking_gaps"]))
            self.assertTrue(any("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES" in g for g in was_cap46["hygiene_warnings"]))
            self.assertTrue(any("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES" in g for g in was_cap46["disclosed_gaps"]))

    def test_47_r5_closure_regressions(self) -> None:
        """Round 5 closure regressions covering all 5 P0 + 4 P1 findings."""
        from unittest.mock import patch
        import search_engine as se

        # 1. P1 #4: captcha_required=false must NOT false-trigger CAPTCHA; true / error code MUST trigger
        self.assertEqual(se._body_has_captcha_challenge('{"captcha_required": false, "itineraries": []}'), "")
        self.assertEqual(se._body_has_captcha_challenge("status=ok&captcha_required=false"), "")
        self.assertEqual(se._body_has_captcha_challenge(r'{"result":{"content":[{"text":"{\"captcha_required\":false}"}]}}'), "")
        self.assertTrue(se._body_has_captcha_challenge('{"captcha_required": true}'))
        self.assertTrue(se._body_has_captcha_challenge('{"code": "CAPTCHA_REQUIRED"}'))
        self.assertTrue(se._body_has_captcha_challenge(r'{"result":{"content":[{"text":"{\"captcha_required\":true}"}]}}'))
        self.assertTrue(se._body_has_captcha_challenge(r'{"result":{"content":[{"text":"{\"code\":\"CAPTCHA_REQUIRED\"}"}]}}'))

        # 2. P1 #2 & P0 #1: TYO/LON metro codes accepted; SYD->PVG & 02-25 return rejected on PVG<->MAD 02-05..02-20
        rt_tyo = {"legs": [
            {"segments": [{"dep_iata": "PVG", "arr_iata": "NRT", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T14:00:00"}]},
            {"segments": [{"dep_iata": "HND", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-20T13:00:00"}]},
        ], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "888"}]}
        rt_lon = {"legs": [
            {"segments": [{"dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:00:00"}]},
            {"segments": [{"dep_iata": "LGW", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-21T06:00:00"}]},
        ], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "999"}]}
        self.assertEqual(len(se._split_roundtrip_complete_and_leads([rt_tyo], is_roundtrip=True, orig_pool=["PVG"], dest_pool=["TYO"])[0]), 1)
        self.assertEqual(len(se._split_roundtrip_complete_and_leads([rt_lon], is_roundtrip=True, orig_pool=["PVG"], dest_pool=["LON"])[0]), 1)

        rt_syd_bad = {"legs": [
            {"segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
            {"segments": [{"dep_iata": "SYD", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-20T18:00:00"}]},
        ], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "999"}]}
        rt_date_bad = {"legs": [
            {"segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]},
            {"segments": [{"dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-25T10:00:00", "arr_local": "2027-02-26T06:00:00"}]},
        ], "tickets": [{"seller": "Kiwi", "currency": "CNY", "price_orig": "999"}]}
        p_bad, l_bad = se._split_roundtrip_complete_and_leads(
            [rt_syd_bad, rt_date_bad], is_roundtrip=True, orig_pool=["PVG"], dest_pool=["MAD"],
            allowed_dep_dates={"2027-02-05"}, allowed_ret_dates={"2027-02-20"},
        )
        self.assertEqual(p_bad, [])
        self.assertEqual([x["gap_reason"] for x in l_bad], ["RETURN_ORIGIN_MISMATCH", "RETURN_DATE_OUT_OF_WINDOW"])

        # Google return RPC skips wrong-origin SYD->PVG (999) and wrong-date 02-25 (999) and selects valid MAD->PVG 02-20 (1988)
        gf_out_cand = {
            "itinerary_id": "gf-o1", "provider": "Google_Flights", "purchase_structure": "SINGLE",
            "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "IB1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "3500"}],
            "_gf_return_token": "tok-1",
        }
        gf_ret_cands = [
            {"legs": [{"segments": [{"operating_flight_no": "QF1", "dep_iata": "SYD", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-20T18:00:00"}]}], "tickets": [{"price_orig": "999"}]},
            {"legs": [{"segments": [{"operating_flight_no": "IB2", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-25T10:00:00", "arr_local": "2027-02-26T06:00:00"}]}], "tickets": [{"price_orig": "999"}]},
            {"legs": [{"segments": [{"operating_flight_no": "IB3", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-20T12:00:00", "arr_local": "2027-02-21T07:00:00"}]}], "tickets": [{"price_orig": "1988"}]},
        ]
        dec_calls = {"n": 0}
        def _fake_dec(*a: Any, **kw: Any):
            dec_calls["n"] += 1
            return ([gf_out_cand], None) if dec_calls["n"] == 1 else (gf_ret_cands, None)
        with patch.object(se, "_http_request", return_value=(200, b")]}'\n", {})), \
             patch.object(se, "parse_google_batchexecute", return_value=[{"ok": 1}]), \
             patch.object(se, "decode_google_payload", side_effect=_fake_dec):
            gf_r = se.search_google_flights("PVG", "MAD", "2027-02-05", return_date="2027-02-20")
        self.assertEqual(gf_r["status"], "PRICED")
        self.assertEqual(gf_r["itineraries"][0]["tickets"][0]["price_orig"], "1988")

        # 3. P0 #2: 6 invalid same-direction 2-leg RT + 7th valid RT with max_results=6 returns the 7th valid RT
        kw_6bad = {
            "currency": "CNY",
            "itineraries": [
                {
                    "price": 500 + i,
                    "outbound": {"segments": [{"from": "PVG", "to": "MAD", "departureTime": "2027-02-05T10:00:00", "arrivalTime": "2027-02-05T18:00:00", "carrier": "IB", "flightNumber": str(10 + i)}]},
                    "inbound": {"segments": [{"from": "PVG", "to": "MAD", "departureTime": "2027-02-20T10:00:00", "arrivalTime": "2027-02-20T18:00:00", "carrier": "IB", "flightNumber": str(20 + i)}]},
                }
                for i in range(6)
            ] + [
                {
                    "price": 2999,
                    "outbound": {"segments": [{"from": "PVG", "to": "MAD", "departureTime": "2027-02-05T10:00:00", "arrivalTime": "2027-02-05T18:00:00", "carrier": "IB", "flightNumber": "709"}]},
                    "inbound": {"segments": [{"from": "MAD", "to": "PVG", "departureTime": "2027-02-20T12:00:00", "arrivalTime": "2027-02-21T07:00:00", "carrier": "IB", "flightNumber": "710"}]},
                }
            ],
        }
        parsed_6bad = se.parse_kiwi_response(kw_6bad, max_results=6, is_roundtrip=True)
        valid_6bad, leads_6bad = se._split_roundtrip_complete_and_leads(
            parsed_6bad, is_roundtrip=True, orig_pool=["PVG"], dest_pool=["MAD"],
            allowed_dep_dates={"2027-02-05"}, allowed_ret_dates={"2027-02-20"},
        )
        self.assertEqual(len(valid_6bad), 1)
        self.assertEqual(len(leads_6bad), 6)

        # 4. P1 #3: shortlist pool recovery with empty destinations + 3-seg flat overnight RT -> NO NameError!
        sl_empty_d = se.build_post_gf_trip_shortlist(
            {
                "query": {"origins": ["PVG"], "destinations": [], "departure_date": "2027-02-05", "return_date": "2027-02-20"},
                "itineraries": [{
                    "legs": [
                        {"dep_iata": "PVG", "arr_iata": "DXB", "dep_local": "2027-02-05T23:00:00", "arr_local": "2027-02-06T05:00:00"},
                        {"dep_iata": "DXB", "arr_iata": "OTP", "dep_local": "2027-02-06T09:00:00", "arr_local": "2027-02-06T13:00:00"},
                        {"dep_iata": "OTP", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-21T05:00:00"},
                    ],
                    "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "888"}],
                }],
            },
            [],
        )
        self.assertIn("OTP", [r["hub"] for r in sl_empty_d["trip_com_schedule"]])

        # 5. P0 #3, #4, #5 + P1 #1: flight_cli merge-quotes suite
        cli_path = Path(__file__).resolve().parents[1] / "scripts" / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_png = root / "ev47.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)
            base47 = root / "base47.json"
            base47.write_text(json.dumps({
                "run_utc": "2026-12-27T12:00:00+00:00",
                "query": {"origins": ["PVG", "YIW"], "destinations": ["MAD", "BCN", "ATH", "OTP"], "departure_date": "2027-02-05", "return_date": "2027-02-20"},
                "browser_verification_plan": {
                    "google_flights_batches": [
                        {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD", "BCN"]},
                        {"batch_no": 2, "origins": ["YIW"], "destinations": ["ATH"]},
                        {"batch_no": 3, "origins": ["YIW"], "destinations": ["MAD", "BCN"]},
                    ]
                },
                "itineraries": [{
                    "itinerary_id": "tpl-3seg-shift", "purchase_structure": "SINGLE",
                    "legs": [{"leg_id": "out", "segments": [
                        {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-05T21:00:00"},
                        {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "FRA", "dep_local": "2027-02-06T22:40:00", "arr_local": "2027-02-07T04:00:00"},
                        {"operating_flight_no": "LH3", "dep_iata": "FRA", "arr_iata": "MAD", "dep_local": "2027-02-07T07:00:00", "arr_local": "2027-02-07T09:30:00"},
                    ]}],
                    "tickets": [{"seller": "CEAir", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_png), "currency": "CNY", "price_orig": "1000"}],
                }],
                "coverage": [],
            }), encoding="utf-8")

            # Wave covers PVG->MAD,BCN and YIW->ATH, deliberately OMITTING b3 (YIW->MAD,BCN); includes flat 3-seg overnight RT & 3-seg DIY2
            w1 = root / "w47_1.json"
            w1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_gf", "phase": "GF_L1",
                    "planned_units": ["gf:PVG->MAD,BCN:2027-02-05", "gf:YIW->ATH:2027-02-05"],
                    "checked_units": ["gf:PVG->MAD,BCN:2027-02-05", "gf:YIW->ATH:2027-02-05"],
                    "gf_batch_card_counts": [{"batch_id": "b1", "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 100, "card_counts_by_hub": {"MAD": 50, "BCN": 50}}],
                    "trip_filter_reset_confirmed": True, "trip_standard_adult_confirmed": True,
                    "multi_day_window_complete": True,
                },
                "itineraries": [
                    {
                        "itinerary_id": "flat-rt-otp", "purchase_structure": "SINGLE",
                        "legs": [
                            {"flight_no": "EK1", "dep_iata": "PVG", "arr_iata": "DXB", "dep_local": "2027-02-05T23:00:00", "arr_local": "2027-02-06T05:00:00"},
                            {"flight_no": "EK2", "dep_iata": "DXB", "arr_iata": "OTP", "dep_local": "2027-02-06T09:00:00", "arr_local": "2027-02-06T13:00:00"},
                            {"flight_no": "EK3", "dep_iata": "OTP", "arr_iata": "PVG", "dep_local": "2027-02-20T10:00:00", "arr_local": "2027-02-21T05:00:00"},
                        ],
                        "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "888", "verification_tier": "REFRESHED"}],
                    },
                    {
                        "itinerary_id": "diy2-infeasible", "purchase_structure": "DIY2",
                        "legs": [{"leg_id": "out", "segments": [
                            {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T18:00:00", "arr_local": "2027-02-05T21:00:00"},
                            {"operating_flight_no": "CA2", "dep_iata": "PEK", "arr_iata": "FRA", "dep_local": "2027-02-05T22:40:00", "arr_local": "2027-02-06T04:00:00", "self_transfer": True},
                            {"operating_flight_no": "LH3", "dep_iata": "FRA", "arr_iata": "MAD", "dep_local": "2027-02-07T07:00:00", "arr_local": "2027-02-07T09:30:00"},
                        ]}],
                        "tickets": [{"seller": "Trip.com", "currency": "CNY", "price_orig": "500", "verification_tier": "REFRESHED"}],
                    },
                ],
            }), encoding="utf-8")
            m47 = root / "m47.json"
            p47 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base47), "--extra", str(w1), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(m47)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p47.returncode, 0, p47.stdout + p47.stderr)
            s47 = json.loads(p47.stdout)
            # P0 #4: b3 (YIW->MAD,BCN) MUST be flagged uncovered despite PVG->MAD,BCN + YIW->ATH!
            self.assertEqual(s47["wave_audit_summary"]["uncovered_planned_gf_batches"], ["b3"])
            m47_obj = json.loads(m47.read_text(encoding="utf-8"))
            by47 = {x["itinerary_id"]: x for x in m47_obj["itineraries"]}
            # P0 #5: flat-rt-otp split cleanly into 2 legs (out=[PVG->DXB, DXB->OTP], in=[OTP->PVG])!
            self.assertEqual(len(by47["flat-rt-otp"]["legs"]), 2)
            self.assertEqual(len(by47["flat-rt-otp"]["legs"][0]["segments"]), 2)
            self.assertEqual(by47["flat-rt-otp"]["legs"][1]["segments"][0]["dep_iata"], "OTP")
            # P0 #3: diy2-infeasible middle segment MUST stay on 02-05 22:40 (NOT shifted to 02-06!)
            self.assertEqual(by47["diy2-infeasible"]["legs"][0]["segments"][1]["dep_local"], "2027-02-05T22:40:00")

            # P1 #1: Incremental merge preserves DOMAIN:CEAIR.COM idempotently and blocks global.ceair.com!
            w_ce1 = root / "w_ce1.json"
            w_ce1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_l3", "phase": "L3_CHECKOUT",
                    "planned_units": ["https://www.ceair.com/book"], "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "https://www.ceair.com/book", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "multi_day_window_complete": True,
                }, "itineraries": [],
            }), encoding="utf-8")
            m_ce1 = root / "m_ce1.json"
            p_ce1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base47), "--extra", str(w_ce1), "--require-wave-audit", "--strict-wave-gate", "--output", str(m_ce1)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ce1.returncode, 0, p_ce1.stdout + p_ce1.stderr)
            self.assertIn("DOMAIN:CEAIR.COM", json.loads(m_ce1.read_text(encoding="utf-8")).get("captcha_blocked_sources") or [])
            w_ce2 = root / "w_ce2.json"
            w_ce2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_l3", "phase": "L3_CHECKOUT",
                    "planned_units": ["https://global.ceair.com/book"], "checked_units": ["https://global.ceair.com/book"],
                    "multi_day_window_complete": True,
                }, "itineraries": [],
            }), encoding="utf-8")
            p_ce2 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(m_ce1), "--extra", str(w_ce2), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_ce2.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ce2.returncode, 0, p_ce2.stdout + p_ce2.stderr)
            was_ce2 = json.loads(p_ce2.stdout)["wave_audit_summary"]
            self.assertEqual(was_ce2["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was_ce2["blocking_gaps"], [])
            self.assertTrue(any("DOMAIN:CEAIR.COM" in g for g in was_ce2["hygiene_warnings"]))
            self.assertTrue(any("DOMAIN:CEAIR.COM" in g for g in was_ce2["disclosed_gaps"]))

            # Round 6 additions: single-day RT wrong date rejected; RADAR_ROUNDTRIP SYD rejected; airline:MU101 blocks airline:MU102; PVG-MAD doesn't cover NKG->MAD
            bad_fr_it = {
                "itinerary_id": "fr-0225", "provider": "Ryanair", "purchase_structure": "SINGLE",
                "legs": [
                    {"leg_id": "out", "segments": [{"operating_flight_no": "FR1", "dep_iata": "MAD", "arr_iata": "BCN", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T11:15:00"}]},
                    {"leg_id": "ret", "segments": [{"operating_flight_no": "FR2", "dep_iata": "BCN", "arr_iata": "MAD", "dep_local": "2027-02-25T10:00:00", "arr_local": "2027-02-25T11:15:00"}]},
                ],
                "tickets": [{"seller": "Ryanair", "currency": "EUR", "price_orig": "39"}],
            }
            with patch.object(se, "search_ryanair_direct", return_value={"provider": "Ryanair", "status": "PRICED", "itineraries": [bad_fr_it], "calendar": []}):
                res_fr25 = se.search_multi_airport("MAD", "BCN", "2027-02-05", return_date="2027-02-20", open_jaw=False, providers="ryanair", max_concurrency=1)
            self.assertEqual(res_fr25["itineraries"], [])

            w_mu1 = root / "w_mu1.json"
            w_mu1.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_01_l3", "phase": "L3_CHECKOUT",
                    "planned_units": [{"unit": "airline:MU101", "url": "https://www.ceair.com/book"}], "checked_units": [],
                    "blocked_or_failed_units": [{"unit": "airline:MU101", "url": "https://www.ceair.com/book", "reason": "BLOCKED_BY_CAPTCHA"}],
                    "multi_day_window_complete": True,
                }, "itineraries": [],
            }), encoding="utf-8")
            w_mu2 = root / "w_mu2.json"
            w_mu2.write_text(json.dumps({
                "wave_audit": {
                    "wave_id": "wave_02_l3", "phase": "L3_CHECKOUT",
                    "planned_units": [{"unit": "airline:MU102", "url": "https://www.ceair.com/book"}],
                    "checked_units": [{"unit": "airline:MU102", "url": "https://www.ceair.com/book"}],
                    "multi_day_window_complete": True,
                }, "itineraries": [],
            }), encoding="utf-8")
            p_mu = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base47), "--extra", str(w_mu1), "--extra", str(w_mu2), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "m_mu.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_mu.returncode, 0, p_mu.stdout + p_mu.stderr)
            was_mu = json.loads(p_mu.stdout)["wave_audit_summary"]
            self.assertEqual(was_mu["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was_mu["blocking_gaps"], [])
            self.assertTrue(any("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES" in g for g in was_mu["hygiene_warnings"]))
            self.assertTrue(any("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES" in g for g in was_mu["disclosed_gaps"]))


if __name__ == "__main__":
    unittest.main()
