"""Regression tests for v1.2 CLI merge gates, schema drift/DIY2 inference, GF coverage synthesis, and clean export filenames."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import excel_exporter  # noqa: E402
import html_exporter  # noqa: E402
import ledger_db  # noqa: E402
import ranking_engine  # noqa: E402
from fx_engine import FxRate, cny_identity_rate  # noqa: E402


def _run_cli(args: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    cli_path = SCRIPTS_DIR / "flight_cli.py"
    run_env = dict(os.environ)
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(cli_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd) if cwd else None,
        env=run_env,
    )


def _mk_simple_it(
    iid: str,
    dep: str,
    arr: str,
    fno: str,
    dep_dt: str,
    arr_dt: str,
    price: str | int,
    seller: str = "Google Flights",
    *,
    currency: str = "CNY",
    tier: str = "REFRESHED",
    ev: str = "",
) -> dict:
    tk = {
        "ticket_no": 1,
        "seller": seller,
        "seller_type": "OTA",
        "verification_tier": tier,
        "currency": currency,
        "price_orig": str(price),
    }
    if ev:
        tk["evidence_path"] = ev
    return {
        "itinerary_id": iid,
        "purchase_structure": "SINGLE",
        "legs": [
            {
                "leg_id": "out",
                "segments": [
                    {
                        "operating_flight_no": fno,
                        "dep_iata": dep,
                        "arr_iata": arr,
                        "dep_local": dep_dt,
                        "arr_local": arr_dt,
                    }
                ],
            }
        ],
        "tickets": [tk],
    }


class TestV12CliAndExporters(unittest.TestCase):
    def test_01_relax_three_gates_and_zero_cards_hint(self) -> None:
        """Deliverable 1: TRIP_BUDGET_EXCEEDED, TIMEOUT_RETRY_LIMIT_EXCEEDED, CAPTCHA cross-wave retries are non-blocking;
        genuine zero-omission checks stay blocking; solo 0-card GF batch emits GF_ZERO_CARDS_NEED_NO_FLIGHTS_CONFIRMED hint."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["MAD", "BCN", "WAW"],
                            "departure_date": "2027-02-05",
                            "departure_date_end": "2027-02-06",
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD", "BCN", "WAW"]},
                            ]
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )

            # 1a. Trip budget >20 hubs & >70 views -> non-blocking hygiene_warnings only!
            hubs_22 = [f"H{i:02d}" for i in range(22)]
            w_trip_budget = root / "w_trip_budget.json"
            w_trip_budget.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_trip",
                            "phase": "TRIP_L1",
                            "planned_units": [f"trip:{h}:2027-02-05" for h in hubs_22],
                            "checked_units": [f"trip:{h}:2027-02-05" for h in hubs_22],
                            "trip_hubs_checked": hubs_22,
                            "trip_views_executed": 75,
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            p_tb = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_trip_budget),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_tb.json"),
                ]
            )
            self.assertEqual(p_tb.returncode, 0, p_tb.stdout + p_tb.stderr)
            was_tb = json.loads(p_tb.stdout)["wave_audit_summary"]
            self.assertEqual(was_tb["blocking_gaps"], [])
            hyg_tb = "\n".join(was_tb["hygiene_warnings"])
            self.assertIn("TRIP_BUDGET_EXCEEDED(hubs=22>20)", hyg_tb)
            self.assertIn("TRIP_BUDGET_EXCEEDED(views=75>70)", hyg_tb)

            # 1b. Cross-wave TIMEOUT_RETRY_LIMIT_EXCEEDED + CAPTCHA_RETRY_FORBIDDEN + CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES -> non-blocking!
            w_cap_to_1 = root / "w_ct1.json"
            w_cap_to_1.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_trip",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:MAD:2027-02-05", "trip:BCN:2027-02-05"],
                            "checked_units": [],
                            "blocked_or_failed_units": [
                                {"unit": "trip:MAD:2027-02-05", "reason": "BLOCKED_BY_CAPTCHA"},
                                {"unit": "trip:BCN:2027-02-05", "reason": "TIMEOUT_RETRY_EXHAUSTED"},
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            w_cap_to_2 = root / "w_ct2.json"
            w_cap_to_2.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_02_trip",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:MAD:2027-02-05", "trip:BCN:2027-02-05", "trip:WAW:2027-02-05"],
                            "checked_units": ["trip:MAD:2027-02-05", "trip:BCN:2027-02-05", "trip:WAW:2027-02-05"],
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            p_ct = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_cap_to_1),
                    "--extra", str(w_cap_to_2),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_ct.json"),
                ]
            )
            self.assertEqual(p_ct.returncode, 0, p_ct.stdout + p_ct.stderr)
            was_ct = json.loads(p_ct.stdout)["wave_audit_summary"]
            self.assertEqual(was_ct["gate_status"], "PASS_WITH_DISCLOSED_GAPS")
            self.assertEqual(was_ct["blocking_gaps"], [])
            hyg_ct = "\n".join(was_ct["hygiene_warnings"])
            dg_ct = "\n".join(was_ct["disclosed_gaps"])
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_trip:trip:MAD:2027-02-05)", hyg_ct)
            self.assertIn("CAPTCHA_RETRY_FORBIDDEN(wave_02_trip:trip:MAD:2027-02-05)", dg_ct)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_02_trip:TRIP:trip:WAW:2027-02-05)", hyg_ct)
            self.assertIn("CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES(wave_02_trip:TRIP:trip:WAW:2027-02-05)", dg_ct)
            self.assertIn("TIMEOUT_RETRY_LIMIT_EXCEEDED(wave_02_trip:trip:BCN:2027-02-05)", hyg_ct)

            # 1c. Solo GF 0-card batch without no_flights_confirmed -> emits helpful hygiene_warnings hint AND keeps starved unresolved;
            #     with no_flights_confirmed=True -> clears hint and resolves cleanly!
            w_gf_starved = root / "w_gf_starved.json"
            w_gf_starved.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05"],
                            "checked_units": ["gf:b1:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "date": "2027-02-05", "total_cards": 300, "card_counts_by_hub": {"MAD": 180, "BCN": 120}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            w_gf_zero_unconf = root / "w_gf_zero_unconf.json"
            w_gf_zero_unconf.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_02_gf_solo",
                            "phase": "GF_FOLLOWUP",
                            "planned_units": ["gf:WAW:2027-02-05"],
                            "checked_units": ["gf:WAW:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "solo_waw", "batch_hubs": ["WAW"], "date": "2027-02-05", "total_cards": 0, "card_counts_by_hub": {"WAW": 0}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            p_z0 = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_gf_starved),
                    "--extra", str(w_gf_zero_unconf),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_z0.json"),
                ]
            )
            self.assertEqual(p_z0.returncode, 2)
            was_z0 = json.loads(p_z0.stdout)["wave_audit_summary"]
            self.assertTrue(any("UNRESOLVED_GF_STARVED_HUB(WAW@2027-02-05" in g for g in was_z0["blocking_gaps"]), was_z0)
            self.assertTrue(any("GF_ZERO_CARDS_NEED_NO_FLIGHTS_CONFIRMED(wave_02_gf_solo:solo_waw:WAW@2027-02-05" in h for h in was_z0["hygiene_warnings"]), was_z0)

            w_gf_zero_conf = root / "w_gf_zero_conf.json"
            w_gf_zero_conf.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_02_gf_solo",
                            "phase": "GF_FOLLOWUP",
                            "planned_units": ["gf:WAW:2027-02-05"],
                            "checked_units": ["gf:WAW:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "solo_waw", "batch_hubs": ["WAW"], "date": "2027-02-05", "total_cards": 0, "no_flights_confirmed": True, "card_counts_by_hub": {"WAW": 0}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            p_z1 = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_gf_starved),
                    "--extra", str(w_gf_zero_conf),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_z1.json"),
                ]
            )
            self.assertEqual(p_z1.returncode, 0, p_z1.stdout + p_z1.stderr)
            was_z1 = json.loads(p_z1.stdout)["wave_audit_summary"]
            self.assertEqual(was_z1["blocking_gaps"], [])
            self.assertFalse(any("GF_ZERO_CARDS_NEED_NO_FLIGHTS_CONFIRMED" in h for h in was_z1["hygiene_warnings"]))

            # 1d. Genuine zero-omission checks MUST remain blocking!
            w_genuine_block = root / "w_genuine_block.json"
            w_genuine_block.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_03_bad",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:MAD:2027-02-05", "trip:BCN:2027-02-05"],
                            "checked_units": ["trip:MAD:2027-02-05"],
                            "dynamic_leads": ["trip:OTP:2027-02-05"],
                            "multi_day_window_complete": False,
                        },
                        "itineraries": [
                            _mk_simple_it("l3-no-ev", "PVG", "MAD", "IB1", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 2500, "Iberia", tier="BOOKING_CHECKED"),
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_gb = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_genuine_block),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_gb.json"),
                ]
            )
            self.assertEqual(p_gb.returncode, 2)
            bg_gb = "\n".join(json.loads(p_gb.stdout)["wave_audit_summary"]["blocking_gaps"])
            for req_tok in (
                "UNCHECKED_PLANNED_UNIT(trip:BCN:2027-02-05)",
                "TRIP_FILTER_RESET_UNCONFIRMED(wave_03_bad)",
                "TRIP_STANDARD_ADULT_UNCONFIRMED(wave_03_bad)",
                "MULTI_DAY_WINDOW_INCOMPLETE(wave_03_bad)",
                "UNRESOLVED_DYNAMIC_LEAD(trip:OTP:2027-02-05)",
                "L3_MISSING_EVIDENCE_PATH(l3-no-ev)",
            ):
                self.assertIn(req_tok, bg_gb, bg_gb)

    def test_02_schema_drift_dict_gf_counts_aliases_whitespace_and_autosplit(self) -> None:
        """Deliverable 2: dict-format gf_batch_card_counts, id/ticket_structure/structure/SINGLE_TICKET/top-level segments,
        flight_no whitespace stripping, and auto-split multi-seller SINGLE (while preserving partitioned SINGLE error)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_png = root / "ev.png"
            ev_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)
            base_p = root / "base.json"
            base_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["MAD", "BCN", "FCO", "MXP"],
                            "departure_date": "2027-02-05",
                            "departure_date_end": "2027-02-06",
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD", "BCN"]},
                                {"batch_no": 2, "origins": ["PVG"], "destinations": ["FCO", "MXP"]},
                            ]
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_drift = root / "w_drift.json"
            w_drift.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05", "gf:b1:2027-02-06", "gf:b2:2027-02-06"],
                            "checked_units": ["gf:b1:2027-02-05", "gf:b1:2027-02-06", "gf:b2:2027-02-06"],
                            "gf_batch_card_counts": {
                                "b1_2027-02-05": {"total_cards": 180, "card_counts_by_hub": {"MAD": 100, "BCN": 80}},
                                "gf_b1_2027-02-06": {"total_cards": 150, "card_counts_by_hub": {"MAD": 80, "BCN": 70}},
                                "b2": {"date": "2027-02-06", "total_cards": 120, "card_counts_by_hub": {"FCO": 70, "MXP": 50}},
                            },
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            # Alias id + ticket_structure="SINGLE_TICKET" + top-level segments + spaces in flight_no
                            {
                                "id": "alias-cx-1",
                                "ticket_structure": "SINGLE_TICKET",
                                "segments": [
                                    {"operating_flight_no": "CX 365", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T12:45:00"},
                                    {"operating_flight_no": "CX  297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-05T15:00:00", "arr_local": "2027-02-05T22:00:00"},
                                ],
                                "tickets": [
                                    {"seller": "Google Flights (CX)", "currency": "CNY", "price_orig": "3100", "verification_tier": "REFRESHED"}
                                ],
                            },
                            # Alias structure="SINGLE_TICKET" + multi-seller competing quotes -> auto-split!
                            {
                                "id": "ey-multi-seller",
                                "structure": "SINGLE_TICKET",
                                "segments": [
                                    {"operating_flight_no": "EY 867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-05T23:30:00", "arr_local": "2027-02-06T05:30:00"},
                                    {"operating_flight_no": "EY 75", "dep_iata": "AUH", "arr_iata": "MAD", "dep_local": "2027-02-06T08:00:00", "arr_local": "2027-02-06T13:30:00"},
                                ],
                                "tickets": [
                                    {"seller": "Kiwi.com", "seller_type": "OTA", "currency": "USD", "price_orig": "365", "verification_tier": "DISCOVERED"},
                                    {"seller": "Etihad Airways", "seller_type": "DIRECT_AIRLINE", "currency": "USD", "price_orig": "390", "verification_tier": "BOOKING_CHECKED", "evidence_path": str(ev_png)},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_p = root / "m_drift.json"
            p_ok = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_drift),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(out_p),
                ]
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            s_ok = json.loads(p_ok.stdout)
            self.assertEqual(s_ok["wave_audit_summary"]["blocking_gaps"], [])
            self.assertIn("ey-multi-seller:SINGLE_MULTI_SELLER_AUTO_SPLIT(2)", s_ok["schema_warnings"])
            self.assertEqual(s_ok["fatal_schema_errors"], [])

            m_obj = json.loads(out_p.read_text(encoding="utf-8"))
            by_id = {x["itinerary_id"]: x for x in m_obj["itineraries"]}
            # Verify alias-cx-1 normalized cleanly
            self.assertIn("alias-cx-1", by_id)
            cx_it = by_id["alias-cx-1"]
            self.assertEqual(cx_it["purchase_structure"], "SINGLE")
            self.assertEqual(len(cx_it["legs"]), 1)
            self.assertEqual([s["operating_flight_no"] for s in cx_it["legs"][0]["segments"]], ["CX365", "CX297"])
            self.assertNotIn("segments", cx_it)

            # Verify ey-multi-seller auto-split into 2 separate SINGLE itineraries & ranking_engine NEVER sums $365+$390!
            self.assertNotIn("ey-multi-seller", by_id)
            self.assertIn("ey-multi-seller-seller1", by_id)
            self.assertIn("ey-multi-seller-seller2", by_id)
            s1 = by_id["ey-multi-seller-seller1"]
            s2 = by_id["ey-multi-seller-seller2"]
            self.assertEqual(s1["purchase_structure"], "SINGLE")
            self.assertEqual(len(s1["tickets"]), 1)
            self.assertEqual(s1["tickets"][0]["price_orig"], "365")
            self.assertEqual(len(s2["tickets"]), 1)
            self.assertEqual(s2["tickets"][0]["price_orig"], "390")
            self.assertEqual([s["operating_flight_no"] for s in s1["legs"][0]["segments"]], ["EY867", "EY75"])

            fx_snap = {
                "CNY": cny_identity_rate("2026-12-28T01:00:00+00:00"),
                "USD": FxRate(
                    currency="USD",
                    rate_to_cny="7.0000",
                    source_name="TEST",
                    source_url="",
                    quote_unit="1",
                    quote_direction="USD->CNY",
                    data_date="2026-12-28",
                    published_at="2026-12-28",
                    fetched_at_utc="2026-12-28T01:00:00+00:00",
                    conversion_path="DIRECT",
                    raw_value="7.0000",
                ),
            }
            cfg_eval = {"trip_type": "ONE_WAY", "baggage": "NONE", "visa_policy": "ANNOTATE_ONLY", "legs": []}
            ev1 = ranking_engine.evaluate_itinerary(s1, cfg_eval, fx_snap, require_booking_evidence=False)
            ev2 = ranking_engine.evaluate_itinerary(s2, cfg_eval, fx_snap, require_booking_evidence=False)
            self.assertEqual(ev1["ticket_total_cny"], "2555.00")  # 365 * 7 (NOT 755 * 7!)
            self.assertEqual(ev2["ticket_total_cny"], "2730.00")  # 390 * 7

            # Verify dict-format starvation detection & invalid dict value rejection & partitioned SINGLE still flagged!
            w_bad_part = root / "w_bad_part.json"
            w_bad_part.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_02_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b2:2027-02-06"],
                            "checked_units": ["gf:b2:2027-02-06"],
                            "gf_batch_card_counts": {
                                "b2:2027-02-06": {"total_cards": 300, "card_counts_by_hub": {"FCO": 295, "MXP": 5}},
                                "bad_entry": "not-a-dict",
                            },
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            # SINGLE with explicit partitioned segment_indices -> MUST remain flagged SINGLE_STRUCTURE_MULTIPLE_TICKETS!
                            {
                                "itinerary_id": "single-partitioned",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "FRA", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:00:00"},
                                            {"operating_flight_no": "LH2", "dep_iata": "FRA", "arr_iata": "MAD", "dep_local": "2027-02-05T19:00:00", "arr_local": "2027-02-05T21:30:00"},
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {"seller": "China Eastern", "currency": "CNY", "price_orig": "2000", "segment_indices": [0]},
                                    {"seller": "Lufthansa", "currency": "CNY", "price_orig": "800", "segment_indices": [1]},
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_bp = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_bad_part),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(root / "m_bp.json"),
                ]
            )
            self.assertEqual(p_bp.returncode, 2)
            s_bp = json.loads(p_bp.stdout)
            self.assertIn("single-partitioned:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", s_bp["schema_warnings"])
            bg_bp = "\n".join(s_bp["wave_audit_summary"]["blocking_gaps"])
            self.assertIn("UNRESOLVED_GF_STARVED_HUB(MXP@2027-02-06", bg_bp)
            self.assertIn("GF_BATCH_CARD_COUNTS_INVALID(wave_02_gf)", bg_bp)

    def test_03_smart_diy2_self_transfer_boundary_inference(self) -> None:
        """Deliverable 3: Smart DIY2 >=3-segment boundary inference via carrier/airport change avoids false self-transfer on same-carrier pairs."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "itineraries": [
                            # Case A: CX369->CX297 (same carrier CX, HKG==HKG) then FR498 (carrier change CX!=FR)
                            {
                                "itinerary_id": "diy2-cx-fr",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "CX 369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T10:45:00"},
                                            {"operating_flight_no": "CX 297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-05T13:00:00", "arr_local": "2027-02-05T20:00:00"},
                                            {"operating_flight_no": "FR 498", "dep_iata": "MAD", "arr_iata": "OPO", "dep_local": "2027-02-05T23:00:00", "arr_local": "2027-02-05T23:20:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2600"}],
                            },
                            # Case B: MF8546->MF821 then W46304 (alphanumeric carrier W4)
                            {
                                "itinerary_id": "diy2-mf-w4",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "MF8546", "dep_iata": "PVG", "arr_iata": "XMN", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T09:50:00"},
                                            {"operating_flight_no": "MF821", "dep_iata": "XMN", "arr_iata": "FCO", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:30:00"},
                                            {"operating_flight_no": "W46304", "dep_iata": "FCO", "arr_iata": "BUD", "dep_local": "2027-02-05T21:45:00", "arr_local": "2027-02-05T23:30:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2400"}],
                            },
                            # Case C: Same carrier BA across all 3 segments, airport change LHR->LGW at boundary 1 only!
                            {
                                "itinerary_id": "diy2-ba-lhr-lgw",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T16:30:00"},
                                            {"operating_flight_no": "BA456", "dep_iata": "LGW", "arr_iata": "MAD", "dep_local": "2027-02-05T21:30:00", "arr_local": "2027-02-06T00:50:00"},
                                            {"operating_flight_no": "BA457", "dep_iata": "MAD", "arr_iata": "LIS", "dep_local": "2027-02-06T07:00:00", "arr_local": "2027-02-06T07:30:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2800"}],
                            },
                            # Case D: Genuinely ambiguous (all same carrier MU, zero airport change) -> conservative all-boundaries + warning!
                            {
                                "itinerary_id": "diy2-mu-ambig",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "MU501", "dep_iata": "PVG", "arr_iata": "PEK", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T10:30:00"},
                                            {"operating_flight_no": "MU502", "dep_iata": "PEK", "arr_iata": "FRA", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T18:00:00"},
                                            {"operating_flight_no": "MU503", "dep_iata": "FRA", "arr_iata": "MAD", "dep_local": "2027-02-05T21:30:00", "arr_local": "2027-02-06T00:00:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2900"}],
                            },
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            out_p = root / "m_diy2.json"
            p_diy = _run_cli(["merge-quotes", "--base", str(base_p), "--output", str(out_p)])
            self.assertEqual(p_diy.returncode, 0, p_diy.stdout + p_diy.stderr)
            s_diy = json.loads(p_diy.stdout)
            sw = s_diy["schema_warnings"]

            self.assertFalse(any("diy2-cx-fr" in w for w in sw), sw)
            self.assertFalse(any("diy2-mf-w4" in w for w in sw), sw)
            self.assertFalse(any("diy2-ba-lhr-lgw" in w for w in sw), sw)
            self.assertIn("diy2-mu-ambig:leg0:AMBIGUOUS_SELF_TRANSFER_BOUNDARY", sw)

            by_id = {x["itinerary_id"]: x for x in json.loads(out_p.read_text(encoding="utf-8"))["itineraries"]}

            cx_s = by_id["diy2-cx-fr"]["legs"][0]["segments"]
            self.assertFalse(cx_s[0].get("self_transfer"))
            self.assertFalse(cx_s[1].get("self_transfer"))
            self.assertTrue(cx_s[2].get("self_transfer"))

            mf_s = by_id["diy2-mf-w4"]["legs"][0]["segments"]
            self.assertFalse(mf_s[1].get("self_transfer"))
            self.assertTrue(mf_s[2].get("self_transfer"))

            ba_s = by_id["diy2-ba-lhr-lgw"]["legs"][0]["segments"]
            self.assertTrue(ba_s[1].get("self_transfer"))
            self.assertFalse(ba_s[2].get("self_transfer"))

            mu_s = by_id["diy2-mu-ambig"]["legs"][0]["segments"]
            self.assertTrue(mu_s[1].get("self_transfer"))
            self.assertTrue(mu_s[2].get("self_transfer"))

    def test_04_gf_platform_coverage_synthesis_and_brief_dual_intersection(self) -> None:
        """Deliverable 4: GF coverage synthesized from wave_audit (PRICED, NO_FARE, BLOCKED_BY_CAPTCHA) without duplicates;
        query & ingest briefs display Google Flights(有效N,受阻M) and non-zero L1双源交集 when Kiwi & GF overlap."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_p.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": ["MAD", "BCN", "OTP", "FCO"],
                            "departure_date": "2027-02-05",
                            "return_date": None,
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_no": 1, "origins": ["PVG", "SHA"], "destinations": ["MAD", "BCN"]},
                                {"batch_no": 2, "origins": ["PVG", "SHA"], "destinations": ["OTP"]},
                                {"batch_no": 3, "origins": ["PVG", "SHA"], "destinations": ["FCO"]},
                            ]
                        },
                        "itineraries": [
                            _mk_simple_it("kw-mad", "PVG", "MAD", "MU709", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 2650, "Kiwi.com"),
                        ],
                        "coverage": [
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|PVG|MAD|2027-02-05", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED", "queried_at_utc": "2026-12-28T01:00:00+00:00"},
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|PVG|BCN|2027-02-05", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "PVG", "dest_scope": "BCN", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED", "queried_at_utc": "2026-12-28T01:00:00+00:00"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            w_gf1 = root / "wave_01_gf.json"
            w_gf1.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05", "gf:b2:2027-02-05"],
                            "checked_units": ["gf:b1:2027-02-05", "gf:b2:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "batch_hubs": ["MAD", "BCN"], "date": "2027-02-05", "total_cards": 140, "card_counts_by_hub": {"MAD": 90, "BCN": 50}},
                                {"batch_id": "b2", "batch_hubs": ["OTP"], "date": "2027-02-05", "total_cards": 0, "no_flights_confirmed": True, "card_counts_by_hub": {"OTP": 0}},
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            _mk_simple_it("gf-mad", "PVG", "MAD", "MU709", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 2590, "Google Flights"),
                        ],
                    }
                ),
                encoding="utf-8",
            )
            w_gf2 = root / "wave_02_gf.json"
            w_gf2.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_02_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b3:2027-02-05"],
                            "checked_units": [],
                            "blocked_or_failed_units": [{"unit": "gf:b3:2027-02-05", "reason": "BLOCKED_BY_CAPTCHA"}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )
            merged_p = root / "merged_gf.json"
            p_m = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_gf1),
                    "--extra", str(w_gf2),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(merged_p),
                ]
            )
            self.assertEqual(p_m.returncode, 0, p_m.stdout + p_m.stderr)
            m_obj = json.loads(merged_p.read_text(encoding="utf-8"))
            gf_covs = [c for c in m_obj["coverage"] if c.get("source") == "Google Flights"]
            self.assertEqual(len(gf_covs), 4, gf_covs)  # MAD PRICED, BCN PRICED, OTP NO_FARE, b3 BLOCKED_BY_CAPTCHA
            by_dest_gf = {c["dest_scope"]: c for c in gf_covs}
            self.assertEqual(by_dest_gf["MAD"]["provider"], "Google Flights")
            self.assertEqual(by_dest_gf["MAD"]["origin"], "PVG")
            self.assertEqual(by_dest_gf["MAD"]["destination"], "MAD")
            self.assertEqual(by_dest_gf["MAD"]["dep_date"], "2027-02-05")
            self.assertEqual(by_dest_gf["MAD"]["planned"], 1)
            self.assertEqual(by_dest_gf["MAD"]["status"], "PRICED")
            self.assertEqual(by_dest_gf["BCN"]["status"], "PRICED")
            self.assertEqual(by_dest_gf["OTP"]["status"], "NO_FARE")
            self.assertTrue(any(c["status"] == "BLOCKED_BY_CAPTCHA" for c in gf_covs), gf_covs)

            # Verify deduplication if an explicit Google Flights coverage row for MAD already existed!
            w_gf1_dup = root / "wave_01_gf_dup.json"
            w_gf1_dup_obj = json.loads(w_gf1.read_text(encoding="utf-8"))
            w_gf1_dup_obj["coverage"] = [
                {"unit_key": "GF|MANUAL|PVG|MAD|2027-02-05", "source": "Google Flights", "purchase_structure": "ONE_WAY", "dep_iata": "PVG", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED"}
            ]
            w_gf1_dup.write_text(json.dumps(w_gf1_dup_obj), encoding="utf-8")
            merged_dup = root / "merged_gf_dup.json"
            p_md = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_p),
                    "--extra", str(w_gf1_dup),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(merged_dup),
                ]
            )
            self.assertEqual(p_md.returncode, 0, p_md.stdout + p_md.stderr)
            gf_mad_rows = [
                c for c in json.loads(merged_dup.read_text(encoding="utf-8"))["coverage"]
                if c.get("source") == "Google Flights" and c.get("dest_scope") == "MAD"
            ]
            self.assertEqual(len(gf_mad_rows), 1, gf_mad_rows)

            # End-to-end query brief verification: Google Flights(有效3,受阻1) & L1双源交集 2!
            cfg_p = root / "cfg.yaml"
            cfg_p.write_text(
                yaml.safe_dump(
                    {
                        "task_key": "v12-gf-cov",
                        "route_label": "Shanghai -> Europe (2027-02-05)",
                        "mode": "QUERY",
                        "trip_type": "ONE_WAY",
                        "baggage": "NONE",
                        "visa_policy": "ANNOTATE_ONLY",
                        "currency": "CNY",
                        "legs": [
                            {
                                "origin": "PVG,SHA",
                                "destination": "MAD,BCN,OTP,FCO",
                                "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-05T23:59:59", "tz": "LOCAL"}],
                            }
                        ],
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            fx_p = root / "fx.json"
            fx_p.write_text(json.dumps({"CNY": dataclasses.asdict(cny_identity_rate("2026-12-28T01:00:00+00:00"))}), encoding="utf-8")
            p_q = _run_cli(
                [
                    "query",
                    "--config", str(cfg_p),
                    "--input", str(merged_p),
                    "--offline-fx", str(fx_p),
                    "--lang", "zh",
                ]
            )
            self.assertEqual(p_q.returncode, 0, p_q.stdout + p_q.stderr)
            self.assertIn("Google Flights(有效3,受阻1)", p_q.stdout)
            self.assertIn("Kiwi(有效2,受阻0)", p_q.stdout)
            self.assertIn("L1双源交集 2", p_q.stdout)

            # End-to-end ingest brief verification too (isolated via FLIGHT_MONITOR_DATA_DIR)!
            data_dir = root / "monitors_data"
            tdir = data_dir / "v12-gf-cov"
            tdir.mkdir(parents=True)
            cfg_mon = yaml.safe_load(cfg_p.read_text(encoding="utf-8"))
            cfg_mon["mode"] = "MONITOR"
            (tdir / "config.yaml").write_text(yaml.safe_dump(cfg_mon, allow_unicode=True), encoding="utf-8")
            with contextlib.closing(ledger_db.connect_db(tdir / "ledger.sqlite")) as conn_ing:
                ledger_db.save_fx_snapshot(conn_ing, "v12_test_run_01", {"CNY": cny_identity_rate("2026-12-28T01:00:00+00:00")})
            p_ing = _run_cli(
                [
                    "ingest",
                    "v12-gf-cov",
                    "--run-id", "v12_test_run_01",
                    "--input", str(merged_p),
                    "--lang", "zh",
                    "--render-brief",
                ],
                env={"FLIGHT_MONITOR_DATA_DIR": str(data_dir)},
            )
            self.assertEqual(p_ing.returncode, 0, p_ing.stdout + p_ing.stderr)
            ing_res = json.loads(p_ing.stdout)
            self.assertEqual(ing_res["summary"]["dual_intersection"], 2)
            self.assertIn("Google Flights(有效3,受阻1)", ing_res["brief"])
            self.assertIn("L1双源交集 2", ing_res["brief"])

    def test_05_clean_export_filename_underscore_folding_and_keep_latest(self) -> None:
        """Deliverable 5: Collapse consecutive underscores & '_-__' artifacts cleanly while keeping dates & --keep-latest isolation intact."""
        with tempfile.TemporaryDirectory() as td, contextlib.closing(ledger_db.connect_db(Path(td) / "fn.db")) as conn:
            for rid, tk in (("r-1", "tk-1"), ("r-2", "tk-2"), ("r-3", "tk-3")):
                conn.execute(
                    """INSERT INTO run_summary (
                        run_id, task_key, run_utc, beijing_time, conditions_key, exec_status, fare_status,
                        rank_mode, price_basis, lowest_cny, analytics_json
                    ) VALUES (?, ?, '2026-12-28T01:00:00+00:00', '2026-12-28 09:00', 'ck',
                        'SUCCESS', 'FOUND', 'ITINERARY_TOP10', 'TICKET_TOTAL', '2500', '{}')""",
                    (rid, tk),
                )
            conn.commit()
            exp_dir = Path(td) / "exports"

            # Messy route labels that previously generated Shanghai_-__Europe__2027-02-04__20f22a90_...
            messy_long_a = "Shanghai -> Europe (2027-02-04 ~ 2027-02-06, All 39 Hubs Alpha)"
            messy_long_b = "Shanghai -> Europe (2027-02-04 ~ 2027-02-06, All 39 Hubs Beta)"
            messy_short = "Shanghai -  Europe  (2027-02-04)"

            for tk, rid, lbl in (("tk-1", "r-1", messy_long_a), ("tk-2", "r-2", messy_long_b), ("tk-3", "r-3", messy_short)):
                ex = excel_exporter.export_and_verify_excel(conn, task_key=tk, route_label=lbl, exports_dir=exp_dir, run_id=rid, lang="en")
                ht = html_exporter.export_interactive_html(conn, task_key=tk, route_label=lbl, exports_dir=exp_dir, run_id=rid, lang="en")
                self.assertTrue(ex["verified"], ex.get("verify_errors"))
                for fname in (ex["filename"], ht["filename"]):
                    self.assertNotIn("__", fname, f"Double underscore leaked into {fname}")
                    self.assertNotIn("_-", fname, f"Underscore-hyphen artifact leaked into {fname}")
                    self.assertNotIn("-_", fname, f"Hyphen-underscore artifact leaked into {fname}")
                    self.assertTrue(fname.startswith("Shanghai_Europe_2027-02-04_"), f"Unexpected prefix in {fname}")

            # Verify --keep-latest=1 route-prefix isolation across long messy routes A and B!
            ex_a_files = sorted(exp_dir.glob("Shanghai_Europe_2027-02-04_*_Flight_Deals_*.xlsx"))
            self.assertEqual(len(ex_a_files), 2)  # long_a and long_b have distinct 8-char hashes
            ht_a_files = sorted(exp_dir.glob("Shanghai_Europe_2027-02-04_*_Flight_Deals_*.html"))
            self.assertEqual(len(ht_a_files), 2)

            # Re-export messy_long_a with keep_latest=1 -> prunes ONLY old messy_long_a, NEVER touches messy_long_b or messy_short!
            t_old = time.time() - 60
            for p_old in exp_dir.iterdir():
                os.utime(p_old, (t_old, t_old))
            ex_a2 = excel_exporter.export_and_verify_excel(conn, task_key="tk-1", route_label=messy_long_a, exports_dir=exp_dir, run_id="r-1", keep_latest=1, lang="en")
            ht_a2 = html_exporter.export_interactive_html(conn, task_key="tk-1", route_label=messy_long_a, exports_dir=exp_dir, run_id="r-1", keep_latest=1, lang="en")
            self.assertEqual(len(ex_a2["pruned_old_exports"]), 1)
            self.assertEqual(len(ht_a2["pruned_old_exports"]), 1)
            # Still 3 .xlsx and 3 .html files total (one each for tk-1, tk-2, tk-3)
            self.assertEqual(len(list(exp_dir.glob("*.xlsx"))), 3)
            self.assertEqual(len(list(exp_dir.glob("*.html"))), 3)

    def test_06_astra_p1_top_segments_rt_full_seg_idx_shortlist_and_metro_coverage(self) -> None:
        """Astra #17 P1-1..P1-4 regressions:
        P1-1: Directionless RT top-level `segments` splits into out+in legs;
        P1-2: Multi-seller SINGLE with identical full-itinerary `segment_indices` auto-splits while subset partitions remain flagged;
        P1-3: `plan-trip-shortlist` normalizes top-level `segments` & auto-splits multi-seller SINGLE in raw GF waves;
        P1-4: GF coverage synthesis preserves exact metro scope (`Shanghai`) on both forward & reverse queries for non-zero L1双源交集."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_rt = root / "base_rt.json"
            base_rt.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["MAD"],
                            "departure_date": "2027-02-05",
                            "return_date": "2027-02-12",
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_p12 = root / "w_p12.json"
            w_p12.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05..2027-02-12"],
                            "checked_units": ["gf:b1:2027-02-05..2027-02-12"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "batch_hubs": ["MAD"], "date": "2027-02-05..2027-02-12", "total_cards": 40, "card_counts_by_hub": {"MAD": 40}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            # P1-1: Directionless RT top-level `segments` (PVG->MAD 02-05 + MAD->PVG 02-12) -> splits into 2 legs!
                            {
                                "id": "rt-top-segs",
                                "ticket_structure": "SINGLE_TICKET",
                                "segments": [
                                    {"operating_flight_no": "MU 709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"},
                                    {"operating_flight_no": "MU 710", "dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-12T12:00:00", "arr_local": "2027-02-13T07:00:00"},
                                ],
                                "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "4200", "verification_tier": "REFRESHED"}],
                            },
                            # P1-2a: Single-segment SINGLE where BOTH competing sellers specify full-itinerary segment_indices=[0] -> auto-split!
                            {
                                "id": "full-idx-1seg",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "IB6888", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T18:30:00"}]}],
                                "tickets": [
                                    {"seller": "Google Flights", "currency": "CNY", "price_orig": "2600", "segment_indices": [0]},
                                    {"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2750", "segment_indices": [0]},
                                ],
                            },
                            # P1-2b: 2-segment SINGLE where BOTH competing sellers specify full-itinerary segment_indices=[0, 1] -> auto-split!
                            {
                                "id": "full-idx-2seg",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [
                                    {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-05T23:00:00", "arr_local": "2027-02-06T05:00:00"},
                                    {"operating_flight_no": "EY75", "dep_iata": "AUH", "arr_iata": "MAD", "dep_local": "2027-02-06T08:00:00", "arr_local": "2027-02-06T13:30:00"},
                                ]}],
                                "tickets": [
                                    {"seller": "Kiwi.com", "currency": "USD", "price_orig": "365", "segment_indices": [0, 1]},
                                    {"seller": "Etihad Airways", "currency": "USD", "price_orig": "390", "segment_indices": [0, 1]},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            m_p12 = root / "m_p12.json"
            p_p12 = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_rt),
                    "--extra", str(w_p12),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(m_p12),
                ]
            )
            self.assertEqual(p_p12.returncode, 0, p_p12.stdout + p_p12.stderr)
            s_p12 = json.loads(p_p12.stdout)
            self.assertEqual(s_p12["fatal_schema_errors"], [])
            self.assertIn("full-idx-1seg:SINGLE_MULTI_SELLER_AUTO_SPLIT(2)", s_p12["schema_warnings"])
            self.assertIn("full-idx-2seg:SINGLE_MULTI_SELLER_AUTO_SPLIT(2)", s_p12["schema_warnings"])
            by_p12 = {x["itinerary_id"]: x for x in json.loads(m_p12.read_text(encoding="utf-8"))["itineraries"]}
            # Verify P1-1: RT top-level segments split cleanly into 2 legs (out & in)
            self.assertEqual(len(by_p12["rt-top-segs"]["legs"]), 2)
            self.assertEqual(by_p12["rt-top-segs"]["legs"][0]["segments"][0]["operating_flight_no"], "MU709")
            self.assertEqual(by_p12["rt-top-segs"]["legs"][1]["segments"][0]["operating_flight_no"], "MU710")
            self.assertEqual(by_p12["rt-top-segs"]["legs"][1]["segments"][0]["dep_iata"], "MAD")
            # Verify P1-2: both full-index multi-seller SINGLE items split cleanly
            self.assertEqual(by_p12["full-idx-1seg-seller1"]["tickets"][0]["price_orig"], "2600")
            self.assertEqual(by_p12["full-idx-1seg-seller2"]["tickets"][0]["price_orig"], "2750")
            self.assertEqual(by_p12["full-idx-2seg-seller1"]["tickets"][0]["price_orig"], "365")
            self.assertEqual(by_p12["full-idx-2seg-seller2"]["tickets"][0]["price_orig"], "390")

            # P1-3: plan-trip-shortlist normalizes top-level `segments` & auto-splits multi-seller SINGLE in raw GF waves!
            other_hubs = [f"E{i:02d}" for i in range(22)]
            base_sl = root / "base_sl.json"
            base_sl.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["KRK", "SOF", *other_hubs],
                            "departure_date": "2027-02-05",
                        },
                        "itineraries": [
                            _mk_simple_it(f"kw-{h}", "PVG", h, f"LH{100 + i}", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 5000 + i * 50, "Kiwi.com")
                            for i, h in enumerate(other_hubs)
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_gf_sl = root / "w_gf_sl.json"
            w_gf_sl.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            # Top-level segments (no `legs`) at CNY 1900 -> MUST NOT be dropped; must rank #1!
                            {
                                "id": "gf-krk-segs",
                                "ticket_structure": "SINGLE_TICKET",
                                "segments": [
                                    {"operating_flight_no": "LO 94", "dep_iata": "PVG", "arr_iata": "KRK", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T17:00:00"}
                                ],
                                "tickets": [{"seller": "Google Flights", "currency": "CNY", "price_orig": "1900"}],
                            },
                            # Multi-seller SINGLE (2000 + 2100 + 2200 = 6300 if summed!) -> auto-split to 2000 so SOF beats 5000 hubs!
                            {
                                "id": "gf-sof-multi",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [
                                    {"operating_flight_no": "TK 27", "dep_iata": "PVG", "arr_iata": "SOF", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}
                                ]}],
                                "tickets": [
                                    {"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2000"},
                                    {"seller": "Trip.com", "currency": "CNY", "price_orig": "2100"},
                                    {"seller": "Turkish Airlines", "currency": "CNY", "price_orig": "2200"},
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p_sl = _run_cli(
                [
                    "plan-trip-shortlist",
                    "--base", str(base_sl),
                    "--extra", str(w_gf_sl),
                    "--max-hubs", "5",
                ]
            )
            self.assertEqual(p_sl.returncode, 0, p_sl.stdout + p_sl.stderr)
            sl_hubs = [r["hub"] for r in json.loads(p_sl.stdout)["trip_com_schedule"]]
            self.assertIn("KRK", sl_hubs[:3], sl_hubs)
            self.assertIn("SOF", sl_hubs[:3], sl_hubs)

            # P1-4: GF coverage synthesis preserves exact metro scope (`Shanghai`) on BOTH reverse & forward queries!
            fx_p = root / "fx.json"
            fx_p.write_text(json.dumps({"CNY": dataclasses.asdict(cny_identity_rate("2026-12-28T01:00:00+00:00"))}), encoding="utf-8")

            # P1-4a: Reverse metro query EUROPE -> PVG,SHA (Kiwi uses dest_scope="Shanghai")
            base_rev = root / "base_rev_metro.json"
            base_rev.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["MAD", "BCN", "FCO"],
                            "destinations": ["PVG", "SHA"],
                            "departure_date": "2027-02-11",
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_no": 1, "direction_side": "origins", "origins": ["MAD", "BCN"], "destinations": ["PVG", "SHA"], "destination_query": "Shanghai"},
                            ]
                        },
                        "itineraries": [_mk_simple_it("kw-rev-1", "MAD", "PVG", "MU710", "2027-02-11T12:00:00", "2027-02-12T07:00:00", 2900, "Kiwi.com")],
                        "coverage": [
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|MAD|Shanghai|2027-02-11", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "MAD", "dest_scope": "Shanghai", "date_cond": "2027-02-11", "planned": 1, "attempted": 1, "status": "PRICED"},
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|BCN|Shanghai|2027-02-11", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "BCN", "dest_scope": "Shanghai", "date_cond": "2027-02-11", "planned": 1, "attempted": 1, "status": "PRICED"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            w_rev = root / "w_rev_metro.json"
            w_rev.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-11"],
                            "checked_units": ["gf:b1:2027-02-11"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "date": "2027-02-11", "total_cards": 110, "card_counts_by_hub": {"MAD": 60, "BCN": 50}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [_mk_simple_it("gf-rev-1", "MAD", "PVG", "MU710", "2027-02-11T12:00:00", "2027-02-12T07:00:00", 2850, "Google Flights")],
                    }
                ),
                encoding="utf-8",
            )
            m_rev = root / "m_rev_metro.json"
            p_mr = _run_cli(["merge-quotes", "--base", str(base_rev), "--extra", str(w_rev), "--require-wave-audit", "--strict-wave-gate", "--output", str(m_rev)])
            self.assertEqual(p_mr.returncode, 0, p_mr.stdout + p_mr.stderr)
            gf_rev_cov = [c for c in json.loads(m_rev.read_text(encoding="utf-8"))["coverage"] if c.get("source") == "Google Flights"]
            self.assertEqual({(c["dep_iata"], c["dest_scope"]) for c in gf_rev_cov}, {("MAD", "Shanghai"), ("BCN", "Shanghai")})
            cfg_rev = root / "cfg_rev.yaml"
            cfg_rev.write_text(
                yaml.safe_dump(
                    {
                        "task_key": "v12-rev-metro",
                        "route_label": "Europe -> Shanghai",
                        "mode": "QUERY",
                        "trip_type": "ONE_WAY",
                        "baggage": "NONE",
                        "visa_policy": "ANNOTATE_ONLY",
                        "currency": "CNY",
                        "legs": [{"origin": "MAD,BCN", "destination": "PVG,SHA", "departure_windows": [{"start": "2027-02-11T00:00:00", "end": "2027-02-11T23:59:59", "tz": "LOCAL"}]}],
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            p_qr = _run_cli(["query", "--config", str(cfg_rev), "--input", str(m_rev), "--offline-fx", str(fx_p), "--lang", "zh"])
            self.assertEqual(p_qr.returncode, 0, p_qr.stdout + p_qr.stderr)
            self.assertIn("Google Flights(有效2,受阻0)", p_qr.stdout)
            self.assertIn("L1双源交集 2", p_qr.stdout)

            # P1-4b: Forward metro query PVG,SHA -> EUROPE (Kiwi uses dep_iata="Shanghai")
            base_fwd = root / "base_fwd_metro.json"
            base_fwd.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "search_mode": "hybrid",
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": ["MAD", "BCN", "FCO"],
                            "departure_date": "2027-02-05",
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_no": 1, "direction_side": "destinations", "origins": ["PVG", "SHA"], "origin_query": "Shanghai", "destinations": ["MAD", "BCN"]},
                            ]
                        },
                        "itineraries": [_mk_simple_it("kw-fwd-1", "PVG", "MAD", "MU709", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 2900, "Kiwi.com")],
                        "coverage": [
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|Shanghai|MAD|2027-02-05", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "Shanghai", "dest_scope": "MAD", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED"},
                            {"unit_key": "Kiwi|MULTI_OUTBOUND|Shanghai|BCN|2027-02-05", "source": "Kiwi", "purchase_structure": "ONE_WAY", "dep_iata": "Shanghai", "dest_scope": "BCN", "date_cond": "2027-02-05", "planned": 1, "attempted": 1, "status": "PRICED"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            w_fwd = root / "w_fwd_metro.json"
            w_fwd.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05"],
                            "checked_units": ["gf:b1:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "date": "2027-02-05", "total_cards": 120, "card_counts_by_hub": {"MAD": 70, "BCN": 50}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [_mk_simple_it("gf-fwd-1", "PVG", "MAD", "MU709", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 2850, "Google Flights")],
                    }
                ),
                encoding="utf-8",
            )
            m_fwd = root / "m_fwd_metro.json"
            p_mf = _run_cli(["merge-quotes", "--base", str(base_fwd), "--extra", str(w_fwd), "--require-wave-audit", "--strict-wave-gate", "--output", str(m_fwd)])
            self.assertEqual(p_mf.returncode, 0, p_mf.stdout + p_mf.stderr)
            gf_fwd_cov = [c for c in json.loads(m_fwd.read_text(encoding="utf-8"))["coverage"] if c.get("source") == "Google Flights"]
            self.assertEqual({(c["dep_iata"], c["dest_scope"]) for c in gf_fwd_cov}, {("Shanghai", "MAD"), ("Shanghai", "BCN")})
            cfg_fwd = root / "cfg_fwd.yaml"
            cfg_fwd.write_text(
                yaml.safe_dump(
                    {
                        "task_key": "v12-fwd-metro",
                        "route_label": "Shanghai -> Europe",
                        "mode": "QUERY",
                        "trip_type": "ONE_WAY",
                        "baggage": "NONE",
                        "visa_policy": "ANNOTATE_ONLY",
                        "currency": "CNY",
                        "legs": [{"origin": "PVG,SHA", "destination": "MAD,BCN", "departure_windows": [{"start": "2027-02-05T00:00:00", "end": "2027-02-05T23:59:59", "tz": "LOCAL"}]}],
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            p_qf = _run_cli(["query", "--config", str(cfg_fwd), "--input", str(m_fwd), "--offline-fx", str(fx_p), "--lang", "zh"])
            self.assertEqual(p_qf.returncode, 0, p_qf.stdout + p_qf.stderr)
            self.assertIn("Google Flights(有效2,受阻0)", p_qf.stdout)
            self.assertIn("L1双源交集 2", p_qf.stdout)

            # Astra R2 #24 P1-1: 1-leg OW competing multi-seller SINGLE with leg_id="out" / leg_index=0 / direction="OUTBOUND"
            # MUST auto-split in BOTH merge-quotes AND plan-trip-shortlist, while multi-leg subset leg_id stays flagged!
            w_r2_leg = root / "w_r2_leg.json"
            w_r2_leg.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b1:2027-02-05"],
                            "checked_units": ["gf:b1:2027-02-05"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b1", "batch_hubs": ["HEL"], "date": "2027-02-05", "total_cards": 20, "card_counts_by_hub": {"HEL": 20}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "ow-legid-out",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "HO1607", "dep_iata": "PVG", "arr_iata": "HEL", "dep_local": "2027-02-05T01:00:00", "arr_local": "2027-02-05T06:00:00"}]}],
                                "tickets": [
                                    {"seller": "Google Flights", "currency": "CNY", "price_orig": "2100", "segment_indices": [0], "leg_id": "out"},
                                    {"seller": "Kiwi.com", "currency": "CNY", "price_orig": "2250", "segment_indices": [0], "leg_id": "out"},
                                ],
                            },
                            {
                                "id": "ow-legidx-0",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "AY088", "dep_iata": "PVG", "arr_iata": "HEL", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T14:00:00"}]}],
                                "tickets": [
                                    {"seller": "Finnair", "currency": "CNY", "price_orig": "2300", "segment_indices": [0], "leg_index": 0},
                                    {"seller": "Expedia", "currency": "CNY", "price_orig": "2350", "segment_indices": [0], "leg_index": 0},
                                ],
                            },
                            {
                                "id": "ow-dir-out",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "HEL", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T17:00:00"}]}],
                                "tickets": [
                                    {"seller": "Google Flights", "currency": "CNY", "price_orig": "2400", "segment_indices": [0], "direction": "OUTBOUND"},
                                    {"seller": "Mytrip", "currency": "CNY", "price_orig": "2450", "segment_indices": [0], "direction": "OUTBOUND"},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            m_r2_leg = root / "m_r2_leg.json"
            p_r2_leg = _run_cli(
                [
                    "merge-quotes",
                    "--base", str(base_sl),
                    "--extra", str(w_r2_leg),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output", str(m_r2_leg),
                ]
            )
            self.assertEqual(p_r2_leg.returncode, 0, p_r2_leg.stdout + p_r2_leg.stderr)
            s_r2_leg = json.loads(p_r2_leg.stdout)
            self.assertEqual(s_r2_leg["fatal_schema_errors"], [])
            for split_id in ("ow-legid-out", "ow-legidx-0", "ow-dir-out"):
                self.assertIn(f"{split_id}:SINGLE_MULTI_SELLER_AUTO_SPLIT(2)", s_r2_leg["schema_warnings"])
            by_r2_leg = {x["itinerary_id"]: x for x in json.loads(m_r2_leg.read_text(encoding="utf-8"))["itineraries"]}
            self.assertEqual(by_r2_leg["ow-legid-out-seller1"]["tickets"][0]["price_orig"], "2100")
            self.assertEqual(by_r2_leg["ow-legidx-0-seller1"]["tickets"][0]["price_orig"], "2300")
            self.assertEqual(by_r2_leg["ow-dir-out-seller1"]["tickets"][0]["price_orig"], "2400")

            # Verify multi-leg RT with per-leg leg_id="out"/"in" still stays flagged as SINGLE_STRUCTURE_MULTIPLE_TICKETS!
            w_r2_rt_bad = root / "w_r2_rt_bad.json"
            w_r2_rt_bad.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            {
                                "id": "rt-split-legid",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {"leg_id": "out", "segments": [{"operating_flight_no": "HO1607", "dep_iata": "PVG", "arr_iata": "HEL", "dep_local": "2027-02-05T01:00:00", "arr_local": "2027-02-05T06:00:00"}]},
                                    {"leg_id": "in", "segments": [{"operating_flight_no": "HO1608", "dep_iata": "HEL", "arr_iata": "PVG", "dep_local": "2027-02-12T14:00:00", "arr_local": "2027-02-13T06:00:00"}]},
                                ],
                                "tickets": [
                                    {"seller": "Juneyao", "currency": "CNY", "price_orig": "2100", "leg_id": "out"},
                                    {"seller": "Finnair", "currency": "CNY", "price_orig": "2200", "leg_id": "in"},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p_r2_rt_bad = _run_cli(["merge-quotes", "--base", str(base_rt), "--extra", str(w_r2_rt_bad), "--strict-wave-gate", "--output", str(root / "m_r2_rt_bad.json")])
            self.assertEqual(p_r2_rt_bad.returncode, 2)
            self.assertIn("rt-split-legid:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", json.loads(p_r2_rt_bad.stdout)["schema_warnings"])

            # Verify plan-trip-shortlist ALSO auto-splits leg_id="out" / leg_index=0 / direction="OUTBOUND" (so prices aren't doubled above 5000)!
            base_sl_r2 = root / "base_sl_r2.json"
            base_sl_r2.write_text(
                json.dumps(
                    {
                        "run_utc": "2026-12-28T01:00:00+00:00",
                        "query": {"origins": ["PVG"], "destinations": ["HEL", "OSL", "ARN", *other_hubs], "departure_date": "2027-02-05"},
                        "itineraries": [
                            _mk_simple_it(f"kw-{h}", "PVG", h, f"LH{100 + i}", "2027-02-05T10:00:00", "2027-02-05T18:00:00", 5000 + i * 50, "Kiwi.com")
                            for i, h in enumerate(other_hubs)
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_sl_r2 = root / "w_sl_r2.json"
            w_sl_r2.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            {
                                "id": "sl-hel-legid",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "HO1607", "dep_iata": "PVG", "arr_iata": "HEL", "dep_local": "2027-02-05T01:00:00", "arr_local": "2027-02-05T06:00:00"}]}],
                                "tickets": [
                                    {"seller": "Google Flights", "currency": "CNY", "price_orig": "2100", "segment_indices": [0], "leg_id": "out"},
                                    {"seller": "Kiwi.com", "currency": "CNY", "price_orig": "3200", "segment_indices": [0], "leg_id": "out"},
                                ],
                            },
                            {
                                "id": "sl-osl-legidx",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "SK998", "dep_iata": "PVG", "arr_iata": "OSL", "dep_local": "2027-02-05T09:00:00", "arr_local": "2027-02-05T15:00:00"}]}],
                                "tickets": [
                                    {"seller": "SAS", "currency": "CNY", "price_orig": "2200", "segment_indices": [0], "leg_index": 0},
                                    {"seller": "Trip.com", "currency": "CNY", "price_orig": "3300", "segment_indices": [0], "leg_index": 0},
                                ],
                            },
                            {
                                "id": "sl-arn-dir",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "CA911", "dep_iata": "PVG", "arr_iata": "ARN", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                                "tickets": [
                                    {"seller": "Air China", "currency": "CNY", "price_orig": "2300", "segment_indices": [0], "direction": "OUTBOUND"},
                                    {"seller": "Kiwi.com", "currency": "CNY", "price_orig": "3400", "segment_indices": [0], "direction": "OUTBOUND"},
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p_sl_r2 = _run_cli(["plan-trip-shortlist", "--base", str(base_sl_r2), "--extra", str(w_sl_r2), "--max-hubs", "5"])
            self.assertEqual(p_sl_r2.returncode, 0, p_sl_r2.stdout + p_sl_r2.stderr)
            sl_r2_hubs = [r["hub"] for r in json.loads(p_sl_r2.stdout)["trip_com_schedule"]]
            self.assertEqual(set(sl_r2_hubs[:3]), {"HEL", "OSL", "ARN"}, sl_r2_hubs)


if __name__ == "__main__":
    unittest.main()
