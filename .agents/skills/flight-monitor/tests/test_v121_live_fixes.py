"""v1.2.1 live-run regression tests for Antigravity root edition:
1. Same-airline multi-fare SINGLE auto-split (Basic + Value) while keeping unlabeled/subset split tickets flagged.
2. Subagent schema-drift tolerances (`batch`/`batch_name`/`unit` in gf_batch_card_counts; 1-segment nonstop shorthand + multi-segment alias alignment).
3. Real HSR effective layover_minutes for overnight & daytime gateway connections (ORIGIN + DEST + tie-breaking).
4. DIY2 baggage_recheck_required scoped strictly to self-transfer / cross-airport boundaries (no false HKG/LHR smear).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fx_engine as fx_eng  # noqa: E402
import ranking_engine as re_eng  # noqa: E402
import search_engine as se  # noqa: E402

CLI_PATH = SCRIPTS_DIR / "flight_cli.py"
CN_TZ = timezone(timedelta(hours=8))

# Minimal valid 1x1 PNG bytes for BOOKING_CHECKED evidence tests
_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
    b"\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _run_merge(base: Path, extras: list[Path], out: Path, extra_args: list[str] | None = None) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable,
        "-B",
        "-X",
        "utf8",
        str(CLI_PATH),
        "merge-quotes",
        "--base",
        str(base),
        "--output",
        str(out),
    ]
    for ex in extras:
        cmd.extend(["--extra", str(ex)])
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


def _mk_seg_it(iid: str, segs: list[dict], price: str) -> dict:
    return {
        "itinerary_id": iid,
        "purchase_structure": "SINGLE",
        "legs": [{"leg_id": "out", "segments": segs}],
        "tickets": [
            {
                "seller": "Kiwi.com",
                "seller_type": "OTA",
                "verification_tier": "DISCOVERED",
                "currency": "CNY",
                "price_orig": price,
                "booking_url": f"https://kiwi.com/{iid}",
            }
        ],
    }


class TestV121LiveRunFixes(unittest.TestCase):
    def test_01_same_airline_multi_fare_single_auto_split_and_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev1 = root / "ey_basic.png"
            ev2 = root / "ey_value.png"
            ev1.write_bytes(_PNG_1X1)
            ev2.write_bytes(_PNG_1X1)

            base_f = root / "base.json"
            base_f.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": ["BCN"],
                            "departure_date": "2027-02-07",
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )

            ey_segs = [
                {
                    "operating_flight_no": "EY867",
                    "dep_iata": "PVG",
                    "arr_iata": "AUH",
                    "dep_local": "2027-02-07T18:15:00",
                    "arr_local": "2027-02-08T00:30:00",
                },
                {
                    "operating_flight_no": "EY115",
                    "dep_iata": "AUH",
                    "arr_iata": "BCN",
                    "dep_local": "2027-02-08T02:20:00",
                    "arr_local": "2027-02-08T07:20:00",
                },
            ]

            w_l3 = root / "wave_l3.json"
            w_l3.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_l3_ey",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-BCN:EY867+EY115:2027-02-07"],
                            "checked_units": ["l3:PVG-BCN:EY867+EY115:2027-02-07"],
                            "blocked_or_failed_units": [],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            # 1) Same-airline 2 competing fare tiers (Basic vs Value) -> MUST auto-split!
                            {
                                "itinerary_id": "l3-bcn-ey-0207",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {
                                        "seller": "Etihad Airways",
                                        "seller_type": "DIRECT_AIRLINE",
                                        "verification_tier": "BOOKING_CHECKED",
                                        "currency": "CNY",
                                        "price_orig": 2612,
                                        "checked_baggage_included": False,
                                        "baggage_summary": "Economy Basic | Carry-on 7kg | Checked 0kg",
                                        "evidence_path": str(ev1),
                                    },
                                    {
                                        "seller": "Etihad Airways",
                                        "seller_type": "DIRECT_AIRLINE",
                                        "verification_tier": "BOOKING_CHECKED",
                                        "currency": "CNY",
                                        "price_orig": 2772,
                                        "checked_baggage_included": True,
                                        "baggage_summary": "Economy Value | Carry-on 7kg | Checked 25kg",
                                        "evidence_path": str(ev2),
                                    },
                                ],
                            },
                            # 2) Same-airline 3 competing fare tiers (Basic/Value/Flex) -> MUST auto-split!
                            {
                                "itinerary_id": "l3-bcn-ey-3tier",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {
                                        "seller": "Etihad Airways",
                                        "seller_type": "DIRECT_AIRLINE",
                                        "verification_tier": "REFRESHED",
                                        "currency": "CNY",
                                        "price_orig": 2612,
                                        "checked_baggage_included": False,
                                        "fare_class": "Economy Basic",
                                    },
                                    {
                                        "seller": "Etihad Airways",
                                        "seller_type": "DIRECT_AIRLINE",
                                        "verification_tier": "REFRESHED",
                                        "currency": "CNY",
                                        "price_orig": 2772,
                                        "checked_baggage_included": True,
                                        "fare_class": "Economy Value",
                                    },
                                    {
                                        "seller": "Etihad Airways",
                                        "seller_type": "DIRECT_AIRLINE",
                                        "verification_tier": "REFRESHED",
                                        "currency": "CNY",
                                        "price_orig": 3100,
                                        "checked_baggage_included": True,
                                        "fare_class": "Economy Flex",
                                    },
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            out_f = root / "merged.json"
            p = _run_merge(base_f, [w_l3], out_f, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            summary = json.loads(p.stdout)
            sw = summary["schema_warnings"]

            self.assertIn("l3-bcn-ey-0207:SINGLE_MULTI_FARE_AUTO_SPLIT(2)", sw, sw)
            self.assertNotIn("l3-bcn-ey-0207:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw, sw)
            self.assertIn("l3-bcn-ey-3tier:SINGLE_MULTI_FARE_AUTO_SPLIT(3)", sw, sw)

            merged = json.loads(out_f.read_text(encoding="utf-8"))
            by_id = {it["itinerary_id"]: it for it in merged["itineraries"]}
            self.assertIn("l3-bcn-ey-0207-fare1", by_id)
            self.assertIn("l3-bcn-ey-0207-fare2", by_id)
            self.assertEqual(len(by_id["l3-bcn-ey-0207-fare1"]["tickets"]), 1)
            self.assertEqual(by_id["l3-bcn-ey-0207-fare1"]["tickets"][0]["price_orig"], 2612)
            self.assertEqual(by_id["l3-bcn-ey-0207-fare2"]["tickets"][0]["price_orig"], 2772)
            self.assertIn("l3-bcn-ey-3tier-fare3", by_id)

            # Negative safety guards: unlabeled, half-labeled, and subset-partitioned same-seller SINGLE MUST remain fatal!
            w_bad = root / "wave_bad.json"
            w_bad.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_l3_bad",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-BCN:EY867+EY115:2027-02-07"],
                            "checked_units": ["l3:PVG-BCN:EY867+EY115:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "bad-unlabeled-same-seller",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {"seller": "Air China", "currency": "CNY", "price_orig": 1000},
                                    {"seller": "Air China", "currency": "CNY", "price_orig": 1200},
                                ],
                            },
                            {
                                "itinerary_id": "bad-half-labeled-same-seller",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {
                                        "seller": "Air China",
                                        "currency": "CNY",
                                        "price_orig": 1000,
                                        "checked_baggage_included": True,
                                    },
                                    {"seller": "Air China", "currency": "CNY", "price_orig": 1200},
                                ],
                            },
                            # Astra P1 #1: mixed verification_tier (DISCOVERED vs REFRESHED) MUST NOT split unlabeled tickets!
                            {
                                "itinerary_id": "bad-mixed-tier-same-seller",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {"seller": "Air China", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 1000},
                                    {"seller": "Air China", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": 1200},
                                ],
                            },
                            # Astra P1 #1: ordinary baggage prose ("max 7kg" / "standard personal item") MUST NOT split!
                            {
                                "itinerary_id": "bad-prose-max-standard-same-seller",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {"seller": "Air China", "currency": "CNY", "price_orig": 1000, "baggage_summary": "Carry-on max 7kg"},
                                    {"seller": "Air China", "currency": "CNY", "price_orig": 1200, "baggage_summary": "Standard carry-on bag included"},
                                ],
                            },
                            {
                                "itinerary_id": "bad-subset-same-seller",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": ey_segs}],
                                "tickets": [
                                    {
                                        "seller": "Etihad Airways",
                                        "currency": "CNY",
                                        "price_orig": 1200,
                                        "checked_baggage_included": False,
                                        "fare_class": "Economy Basic",
                                        "segment_indices": [0],
                                    },
                                    {
                                        "seller": "Etihad Airways",
                                        "currency": "CNY",
                                        "price_orig": 1400,
                                        "checked_baggage_included": True,
                                        "fare_class": "Economy Value",
                                        "segment_indices": [1],
                                    },
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_bad = _run_merge(base_f, [w_bad], root / "merged_bad.json", ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_bad.returncode, 2, p_bad.stdout + p_bad.stderr)
            sw_bad = json.loads(p_bad.stdout)["schema_warnings"]
            self.assertIn("bad-unlabeled-same-seller:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_bad, sw_bad)
            self.assertIn("bad-half-labeled-same-seller:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_bad, sw_bad)
            self.assertIn("bad-mixed-tier-same-seller:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_bad, sw_bad)
            self.assertIn("bad-prose-max-standard-same-seller:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_bad, sw_bad)
            self.assertIn("bad-subset-same-seller:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_bad, sw_bad)

    def test_02_gf_batch_card_counts_batch_and_unit_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_f = root / "base.json"
            base_f.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": ["DUB", "OPO", "VCE", "LGW", "ATH", "CPH", "LIS", "WAW"],
                            "departure_date": "2027-02-04",
                            "departure_date_end": "2027-02-07",
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "browser_verification_plan": {
                            "google_flights_batches": [
                                {"batch_id": "b7", "batch_no": 7, "destinations": ["DUB", "OPO", "VCE"]},
                                {"batch_id": "b8", "batch_no": 8, "destinations": ["LGW", "ATH", "CPH"]},
                                {"batch_id": "b9", "batch_no": 9, "destinations": ["LIS", "WAW"]},
                            ]
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )

            dates = ["2027-02-04", "2027-02-05", "2027-02-06", "2027-02-07"]
            # Wave 1 uses "batch": "b7" and "batch_name": "b8" across 4 dates (8 records, 2 logical batches <= 3)
            w1 = root / "wave_04_gf.json"
            w1.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_04_gf",
                            "phase": "GF_L1",
                            "planned_units": [f"gf:b7:{d}" for d in dates] + [f"gf:b8:{d}" for d in dates],
                            "checked_units": [f"gf:b7:{d}" for d in dates] + [f"gf:b8:{d}" for d in dates],
                            "blocked_or_failed_units": [],
                            "gf_batch_card_counts": [
                                {
                                    "unit": f"gf:b7:{d}",
                                    "batch": "b7",
                                    "date": d,
                                    "total_cards": 300,
                                    "card_counts_by_hub": {"DUB": 100, "OPO": 100, "VCE": 100},
                                }
                                for d in dates
                            ]
                            + [
                                {
                                    "unit": f"gf:b8:{d}",
                                    "batch_name": "b8",
                                    "date": d,
                                    "total_cards": 300,
                                    "card_counts_by_hub": {"LGW": 90, "ATH": 110, "CPH": 100},
                                }
                                for d in dates
                            ],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )

            # Wave 2 omits BOTH batch_id and batch, providing only "unit": "gf:b9:YYYY-MM-DD"
            w2 = root / "wave_05_gf.json"
            w2.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_05_gf",
                            "phase": "GF_L1",
                            "planned_units": [f"gf:b9:{d}" for d in dates],
                            "checked_units": [f"gf:b9:{d}" for d in dates],
                            "blocked_or_failed_units": [],
                            "gf_batch_card_counts": [
                                {
                                    "unit": f"gf:b9:{d}",
                                    "total_cards": 220,
                                    "card_counts_by_hub": {"LIS": 110, "WAW": 110},
                                }
                                for d in dates
                            ],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [],
                    }
                ),
                encoding="utf-8",
            )

            out_f = root / "merged.json"
            p = _run_merge(base_f, [w1, w2], out_f, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            s = json.loads(p.stdout)
            bg = s["wave_audit_summary"]["blocking_gaps"]
            self.assertEqual(bg, [], bg)

    def test_03_shorthand_nonstop_synthesis_and_multileg_alignment_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_f = root / "base.json"
            base_f.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": ["GVA", "BRU"],
                            "departure_date": "2027-02-06",
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "base-bru-ey",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {
                                                "operating_flight_no": "EY867",
                                                "dep_iata": "PVG",
                                                "arr_iata": "AUH",
                                                "dep_local": "2027-02-06T18:15:00",
                                                "arr_local": "2027-02-07T00:30:00",
                                            },
                                            {
                                                "operating_flight_no": "EY57",
                                                "dep_iata": "AUH",
                                                "arr_iata": "BRU",
                                                "dep_local": "2027-02-08T02:15:00",
                                                "arr_local": "2027-02-08T06:30:00",
                                            },
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {
                                        "seller": "Kiwi.com",
                                        "seller_type": "OTA",
                                        "verification_tier": "DISCOVERED",
                                        "currency": "CNY",
                                        "price_orig": 3100,
                                    }
                                ],
                            }
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )

            w_gf = root / "wave_gf.json"
            w_gf.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_05_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [
                                {
                                    "batch_id": "b10",
                                    "date": "2027-02-06",
                                    "total_cards": 120,
                                    "card_counts_by_hub": {"GVA": 60, "BRU": 60},
                                }
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            # A) 1-segment nonstop shorthand NOT in base -> MUST synthesize canonical 1-segment legs[]!
                            {
                                "id": "gf-gva-mu217",
                                "unit": "gf:b10:2027-02-06",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "stops": 0,
                                "layovers": "",
                                "flights": ["MU217"],
                                "currency_orig": "CNY",
                                "price_orig": 3782,
                                "purchase_structure": "SINGLE",
                                "baggage_notes": "GF card; verify bag at L3",
                            },
                            # B) Multi-segment shorthand with flight_numbers/origin/destination/departure_time/currency_orig/baggage_notes -> aligns from base!
                            {
                                "id": "gf-bru-ey",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure_time": "2027-02-06T18:15:00",
                                "arrival_time": "2027-02-08T06:30:00",
                                "flight_numbers": ["EY867", "EY57"],
                                "purchase_structure": "SINGLE",
                                "price_orig": 2762,
                                "currency_orig": "CNY",
                                "source": "google_flights",
                                "baggage_notes": "GF card; verify bag at L3",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            out_f = root / "merged.json"
            p = _run_merge(
                base_f,
                [w_gf],
                out_f,
                ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"],
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            s = json.loads(p.stdout)
            sw = s["schema_warnings"]
            self.assertFalse(any("gf-gva-mu217" in w for w in sw), sw)
            self.assertFalse(any("gf-bru-ey" in w for w in sw), sw)

            merged = json.loads(out_f.read_text(encoding="utf-8"))
            by_id = {it["itinerary_id"]: it for it in merged["itineraries"]}
            mu = by_id["gf-gva-mu217"]
            self.assertEqual(len(mu["legs"]), 1)
            self.assertEqual(len(mu["legs"][0]["segments"]), 1)
            seg0 = mu["legs"][0]["segments"][0]
            self.assertEqual(seg0["operating_flight_no"], "MU217")
            self.assertEqual(seg0["dep_iata"], "PVG")
            self.assertEqual(seg0["arr_iata"], "GVA")
            self.assertEqual(seg0["dep_local"], "2027-02-06T00:50:00")
            self.assertEqual(seg0["arr_local"], "2027-02-06T06:50:00")
            self.assertEqual(mu["tickets"][0]["currency"], "CNY")
            self.assertEqual(mu["tickets"][0]["seller"], "Google Flights")
            self.assertEqual(mu["tickets"][0]["baggage_summary"], "GF card; verify bag at L3")

            ey = by_id["gf-bru-ey"]
            self.assertEqual(len(ey["legs"][0]["segments"]), 2)
            self.assertEqual(ey["legs"][0]["segments"][0]["arr_iata"], "AUH")
            self.assertEqual(ey["tickets"][0]["currency"], "CNY")
            self.assertEqual(ey["tickets"][0]["seller"], "Google Flights")
            self.assertEqual(ey["tickets"][0]["baggage_summary"], "GF card; verify bag at L3")

            # C) Guard: 1-flight shorthand with stops=1 MUST NOT falsely synthesize a nonstop leg!
            w_bad_1stop = root / "wave_bad_1stop.json"
            w_bad_1stop.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_bad_1stop",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [
                                {"batch_id": "b10", "date": "2027-02-06", "total_cards": 100, "card_counts_by_hub": {"GVA": 100}}
                            ],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "gf-bad-1stop-single-fno",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T15:50:00",
                                "stops": 1,
                                "layovers": "PEK 3h",
                                "flights": ["CA999"],
                                "currency": "CNY",
                                "price_orig": 4100,
                                "purchase_structure": "SINGLE",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_b1 = _run_merge(
                base_f,
                [w_bad_1stop],
                root / "merged_b1.json",
                ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"],
            )
            self.assertEqual(p_b1.returncode, 2, p_b1.stdout + p_b1.stderr)
            sw_b1 = json.loads(p_b1.stdout)["schema_warnings"]
            self.assertTrue(any("gf-bad-1stop-single-fno:MISSING_SEGMENT_TIMESTAMPS" in w for w in sw_b1), sw_b1)

    def test_04_hsr_effective_layover_minutes_overnight_and_daytime(self) -> None:
        # Direct helper verification
        # 1) PEK 2027-02-06 07:00 -> latest_b = 2027-02-05 22:30 -> last train 19:30 -> extra 180m -> 240 + 180 = 420m
        ok, rej, lay = se._hsr_effective_layover_minutes(
            datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
            datetime(2027, 2, 5, 22, 30, tzinfo=CN_TZ),
            270,
            240,
            direction="ORIGIN",
        )
        self.assertTrue(ok)
        self.assertIsNone(rej)
        self.assertEqual(lay, 420)

        # 2) PEK 2027-02-06 12:00 -> latest_b = 2027-02-06 03:30 -> last train 2027-02-05 19:30 -> extra 480m -> 720m
        ok2, rej2, lay2 = se._hsr_effective_layover_minutes(
            datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
            datetime(2027, 2, 6, 3, 30, tzinfo=CN_TZ),
            270,
            240,
            direction="ORIGIN",
        )
        self.assertTrue(ok2)
        self.assertEqual(lay2, 720)

        # 3) PEK 2027-02-05 16:00 -> latest_b = 2027-02-05 07:30 (inside 06:30-19:30) -> 240m
        ok3, rej3, lay3 = se._hsr_effective_layover_minutes(
            datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
            datetime(2027, 2, 5, 7, 30, tzinfo=CN_TZ),
            270,
            240,
            direction="ORIGIN",
        )
        self.assertTrue(ok3)
        self.assertEqual(lay3, 240)

        # 4) DEST overnight: lands PEK 17:00 -> earliest_b 21:00 -> first train next day 06:30 -> extra 570m -> 810m
        ok4, rej4, lay4 = se._hsr_effective_layover_minutes(
            datetime(2027, 2, 13, 21, 0, tzinfo=CN_TZ),
            datetime(2027, 2, 14, 9, 30, tzinfo=CN_TZ),
            270,
            240,
            direction="DEST",
            strict_latest_exclusive=True,
        )
        self.assertTrue(ok4)
        self.assertEqual(lay4, 810)

        # End-to-end search_multi_airport checks (with & without depart_after/arrive_before + same-price tie-breaker)
        def _fake_kiwi_hsr_lay(origin: str, destination: str, departure_date: str, **kw):
            its: list[dict] = []
            if origin == "PEK" and destination == "Europe" and departure_date == "2027-02-06":
                its = [
                    _mk_seg_it(
                        "pek-0700",
                        [{"operating_flight_no": "CA907", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-06T07:00:00", "arr_local": "2027-02-06T14:00:00"}],
                        "2100",
                    )
                ]
            elif origin == "PKX" and destination == "Europe" and departure_date == "2027-02-06":
                # Same-price tie: 07:00 (420m) vs 16:00 (240m) -> MUST pick 16:00 (240m)!
                its = [
                    _mk_seg_it(
                        "pkx-0700",
                        [{"operating_flight_no": "MU101", "dep_iata": "PKX", "arr_iata": "MAD", "dep_local": "2027-02-06T07:00:00", "arr_local": "2027-02-06T14:00:00"}],
                        "2100",
                    ),
                    _mk_seg_it(
                        "pkx-1600",
                        [{"operating_flight_no": "MU102", "dep_iata": "PKX", "arr_iata": "MAD", "dep_local": "2027-02-06T16:00:00", "arr_local": "2027-02-06T23:00:00"}],
                        "2100",
                    ),
                ]
            elif origin == "Europe" and destination == "PEK" and departure_date == "2027-02-13":
                its = [
                    _mk_seg_it(
                        "rev-pek-1700",
                        [{"operating_flight_no": "CA908", "dep_iata": "MAD", "arr_iata": "PEK", "dep_local": "2027-02-13T01:00:00", "arr_local": "2027-02-13T17:00:00"}],
                        "2200",
                    )
                ]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with (
            mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-layover")),
            mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_hsr_lay),
        ):
            # ORIGIN with depart_after
            res_o = se.search_multi_airport(
                "PVG,SHA",
                "EUROPE",
                "2027-02-05",
                departure_date_end="2027-02-06",
                expand_origin_gateways_opt=True,
                depart_after_local="2027-02-04T21:00:00",
                depart_after_tz="Asia/Shanghai",
                providers="kiwi",
                max_concurrency=4,
            )
            # ORIGIN without depart_after (must STILL compute real overnight 420m!)
            res_o_no_cutoff = se.search_multi_airport(
                "PVG,SHA",
                "EUROPE",
                "2027-02-06",
                expand_origin_gateways_opt=True,
                providers="kiwi",
                max_concurrency=4,
            )
            # DEST without arrive_before (must STILL compute real overnight 810m!)
            res_d_no_cutoff = se.search_multi_airport(
                "EUROPE",
                "PVG,SHA",
                "2027-02-13",
                expand_dest_gateways_opt=True,
                providers="kiwi",
                max_concurrency=4,
            )

        gws_o = {g["gateway"]: g for g in res_o["nearby_gateway_summary"]}
        self.assertTrue(gws_o["PEK"]["connection_feasible"])
        self.assertEqual(gws_o["PEK"]["layover_minutes"], 420)
        self.assertTrue(gws_o["PKX"]["connection_feasible"])
        self.assertEqual(gws_o["PKX"]["layover_minutes"], 240)
        self.assertEqual(gws_o["PKX"]["long_haul_best"]["flights"], "MU102")

        gws_o_nc = {g["gateway"]: g for g in res_o_no_cutoff["nearby_gateway_summary"]}
        self.assertEqual(gws_o_nc["PEK"]["layover_minutes"], 420)

        gws_d_nc = {g["gateway"]: g for g in res_d_no_cutoff["nearby_gateway_summary"]}
        self.assertEqual(gws_d_nc["PEK"]["layover_minutes"], 810)

    def test_05_diy2_baggage_recheck_only_self_transfer_hub_not_same_airline_stop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "kiwi_stn.png"
            ev.write_bytes(_PNG_1X1)
            base_f = root / "base.json"
            base_f.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["STN"],
                            "departure_date": "2027-02-07",
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_l3 = root / "wave_l3.json"
            w_l3.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_14_l3_03",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-STN:CX369+CX297+FR498:2027-02-07"],
                            "checked_units": ["l3:PVG-STN:CX369+CX297+FR498:2027-02-07"],
                            "blocked_or_failed_units": [],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "l3-stn-cx369-cx297-fr498-0207",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "segments": [
                                            {
                                                "operating_flight_no": "CX369",
                                                "dep_iata": "PVG",
                                                "arr_iata": "HKG",
                                                "dep_local": "2027-02-07T17:30:00",
                                                "arr_local": "2027-02-07T20:35:00",
                                            },
                                            {
                                                "operating_flight_no": "CX297",
                                                "dep_iata": "HKG",
                                                "arr_iata": "MAD",
                                                "dep_local": "2027-02-08T12:40:00",
                                                "arr_local": "2027-02-08T20:30:00",
                                            },
                                            {
                                                "operating_flight_no": "FR498",
                                                "dep_iata": "MAD",
                                                "arr_iata": "STN",
                                                "dep_local": "2027-02-09T06:25:00",
                                                "arr_local": "2027-02-09T07:55:00",
                                            },
                                        ]
                                    }
                                ],
                                "tickets": [
                                    {
                                        "seller": "Kiwi.com",
                                        "seller_type": "OTA",
                                        "verification_tier": "BOOKING_CHECKED",
                                        "currency": "CNY",
                                        "price_orig": 2616.97,
                                        "checked_baggage_included": False,
                                        "baggage_recheck_required": True,
                                        "evidence_path": str(ev),
                                    }
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_f = root / "merged.json"
            p = _run_merge(base_f, [w_l3], out_f, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            merged = json.loads(out_f.read_text(encoding="utf-8"))
            it_out = merged["itineraries"][0]
            segs = it_out["legs"][0]["segments"]
            self.assertFalse(bool(segs[0].get("self_transfer")))
            self.assertFalse(bool(segs[1].get("self_transfer")))
            self.assertTrue(bool(segs[2].get("self_transfer")))
            # Fix 4B: ONLY CX297 (arr=MAD, preceding FR498 self_transfer) gets baggage_recheck_required, NOT CX369 (arr=HKG)!
            self.assertFalse(bool(segs[0].get("baggage_recheck_required")))
            self.assertTrue(bool(segs[1].get("baggage_recheck_required")))
            self.assertFalse(bool(segs[2].get("baggage_recheck_required")))

            # End-to-end ranking_engine check: l3_baggage_recheck_airports must be ["MAD"] ONLY (no HKG!)
            cfg = {
                "trip_type": "ONE_WAY",
                "baggage": "NONE",
                "legs": [
                    {
                        "leg_id": "out",
                        "origins": ["PVG"],
                        "destinations": ["STN"],
                        "depart_after_local": "2027-02-07T00:00",
                        "depart_before_local": "2027-02-07T23:59",
                        "depart_tz": "Asia/Shanghai",
                    }
                ],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {
                    "passports": ["CN"],
                    "held": ["SCHENGEN", "UK"],
                },
            }
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}
            eval_merged = [re_eng.evaluate_itinerary(it, cfg, fx_snap) for it in merged["itineraries"]]
            self.assertTrue(eval_merged[0]["eligible"], eval_merged[0]["elimination_reasons"])
            top_list, _ = re_eng.rank_itineraries(eval_merged, cfg)
            self.assertTrue(top_list)
            top1 = top_list[0]
            self.assertEqual(top1.get("l3_baggage_recheck_airports"), ["MAD"])
            self.assertNotIn("HKG", str(top1.get("direct_airline_note") or ""))
            self.assertIn("(MAD)", str(top1.get("direct_airline_note") or ""))

            # Direct ranking_engine.evaluate_itinerary guard (without merge-quotes):
            # 90m through connection at LHR (< 120m self-transfer MCT!) + self_transfer at MAD, with checked bag requested
            # and unscoped tk["baggage_recheck_required"]=True MUST NOT reject LHR with TRANSFER_IMPOSSIBLE_BAG_RECHECK!
            direct_it = {
                "itinerary_id": "direct-lhr-through-mad-self",
                "purchase_structure": "DIY2",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {
                                "operating_flight_no": "BA168",
                                "dep_iata": "PVG",
                                "arr_iata": "LHR",
                                "dep_local": "2027-02-07T11:00:00",
                                "arr_local": "2027-02-07T16:30:00",
                            },
                            {
                                "operating_flight_no": "BA464",
                                "dep_iata": "LHR",
                                "arr_iata": "MAD",
                                "dep_local": "2027-02-07T18:00:00",
                                "arr_local": "2027-02-07T21:30:00",
                            },
                            {
                                "operating_flight_no": "FR498",
                                "dep_iata": "MAD",
                                "arr_iata": "STN",
                                "dep_local": "2027-02-08T06:25:00",
                                "arr_local": "2027-02-08T07:55:00",
                                "self_transfer": True,
                            },
                        ],
                    }
                ],
                "tickets": [
                    {
                        "seller": "Kiwi.com",
                        "seller_type": "OTA",
                        "verification_tier": "BOOKING_CHECKED",
                        "currency": "CNY",
                        "price_orig": 2700,
                        "requested_baggage_included": True,
                        "baggage_recheck_required": True,
                        "evidence_path": str(ev),
                    }
                ],
            }
            cfg_bag = dict(
                cfg,
                baggage="CHECKED_1",
                visa_policy="ANNOTATE_ONLY",
                user_visas={"passports": ["CN"], "held": ["SCHENGEN"]},
            )
            ev_res = re_eng.evaluate_itinerary(direct_it, cfg_bag, fx_snap)
            self.assertTrue(ev_res["eligible"], ev_res["elimination_reasons"])
            self.assertNotIn("LHR", str(ev_res.get("visa_note") or ""))

            # Regression guard: SINGLE ticket with NO self-transfer (PVG->CIT->PRG) and tk["baggage_recheck_required"]=True MUST STILL flag CIT!
            scat_it = {
                "itinerary_id": "scat-cit-single",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {
                                "operating_flight_no": "DV482",
                                "dep_iata": "PVG",
                                "arr_iata": "CIT",
                                "dep_local": "2027-02-07T02:00:00",
                                "arr_local": "2027-02-07T06:00:00",
                            },
                            {
                                "operating_flight_no": "DV483",
                                "dep_iata": "CIT",
                                "arr_iata": "PRG",
                                "dep_local": "2027-02-07T11:00:00",
                                "arr_local": "2027-02-07T14:00:00",
                            },
                        ],
                    }
                ],
                "tickets": [
                    {
                        "seller": "Trip.com",
                        "seller_type": "OTA",
                        "verification_tier": "BOOKING_CHECKED",
                        "currency": "CNY",
                        "price_orig": 2900,
                        "baggage_recheck_required": True,
                        "evidence_path": str(ev),
                    }
                ],
            }
            cfg_prg = dict(
                cfg,
                legs=[dict(cfg["legs"][0], destinations=["PRG"])],
            )
            eval_scat = [re_eng.evaluate_itinerary(scat_it, cfg_prg, fx_snap)]
            self.assertTrue(eval_scat[0]["eligible"], eval_scat[0]["elimination_reasons"])
            top_scat, _ = re_eng.rank_itineraries(eval_scat, cfg_prg)
            self.assertEqual(top_scat[0].get("l3_baggage_recheck_airports"), ["CIT"])

    def test_06_joint_review_shortlist_shorthand_guards_and_cross_ticket_recheck(self) -> None:
        """Joint Review (Neon + Astra) regressions:
        - J2: plan-trip-shortlist includes top-level shorthand GF wave cards (nonstop + multi-segment).
        - J3/J4: packed list flight_numbers=["EY867+EY57"], RT hints, flight_no alias, ARR_DATE_MISMATCH never falsely synthesize 1-seg nonstop.
        - J5/J6: 2-ticket DIY2 cross-ticket recheck isolation (Astra P1 #5), explicit recheck_airports/segment_indices without self_transfer (Astra P2 #6),
                 2-leg RT DIY2 Leg 1 no-smear + self_transfer_after in rank_itineraries (Neon P2 #1).
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "ev_j.png"
            ev.write_bytes(_PNG_1X1)

            # --- J2: plan-trip-shortlist on shorthand GF wave ---
            base_sl = root / "base_sl.json"
            base_sl.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG", "SHA"],
                            "destinations": list(se.REGION_PRESETS["EUROPE"]),
                            "departure_date": "2027-02-06",
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "base-bru-ey",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-08T02:15:00", "arr_local": "2027-02-08T06:30:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3100}],
                            },
                            {
                                "itinerary_id": "base-gva-mu217",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5200}],
                            },
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            wave_sl = root / "wave_sl.json"
            wave_sl.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_sl_gf",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 120, "card_counts_by_hub": {"GVA": 40, "BRU": 40, "OSL": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "gf-gva-nonstop",
                                "unit": "gf:b10:2027-02-06",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "stops": 0,
                                "flights": ["MU217"],
                                "currency_orig": "CNY",
                                "price_orig": 3782,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "gf-bru-ey",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure_time": "2027-02-06T18:15:00",
                                "arrival_time": "2027-02-08T06:30:00",
                                "flight_numbers": ["EY867", "EY57"],
                                "purchase_structure": "SINGLE",
                                "price_orig": 2762,
                                "currency_orig": "CNY",
                                "source": "google_flights",
                            },
                            {
                                "id": "gf-osl-multileg-unmatched",
                                "origin": "PVG",
                                "destination": "OSL",
                                "departure": "2027-02-06T17:30:00",
                                "arrival": "2027-02-08T13:25:00",
                                "stops": 2,
                                "flights": ["CX369", "CX297", "FR498"],
                                "currency": "CNY",
                                "price_orig": 2637,
                                "purchase_structure": "DIY2",
                                "source": "google_flights",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_sl = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(base_sl), "--extra", str(wave_sl)],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(p_sl.returncode, 0, p_sl.stdout + p_sl.stderr)
            sl_plan = json.loads(p_sl.stdout)
            sched = sl_plan.get("trip_com_schedule") or []
            sel_hubs = {r["hub"] for r in sched if r.get("hub")}
            self.assertIn("GVA", sel_hubs, sl_plan)
            self.assertIn("BRU", sel_hubs, sl_plan)
            self.assertIn("OSL", sel_hubs, sl_plan)
            hub_prices = {r["hub"]: float(r["best_est_cny"]) for r in sched if r.get("best_est_cny") is not None}
            self.assertAlmostEqual(hub_prices.get("GVA", 0.0), 3782.0, places=1)
            self.assertAlmostEqual(hub_prices.get("BRU", 0.0), 2762.0, places=1)
            self.assertAlmostEqual(hub_prices.get("OSL", 0.0), 2637.0, places=1)

            # --- J3/J4: packed flights, RT hints, flight_no alias, ARR_DATE_MISMATCH ---
            # 1) Packed flight_numbers=["EY867+EY57"] MUST split into 2 fnos and align to 2-seg BRU (never fake 1-seg nonstop!)
            w_packed = root / "w_packed.json"
            w_packed.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_packed",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 50, "card_counts_by_hub": {"BRU": 50}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "packed-ey",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure": "2027-02-06T18:15:00",
                                "arrival": "2027-02-08T06:30:00",
                                "flight_numbers": ["EY867+EY57"],
                                "currency": "CNY",
                                "price_orig": 2762,
                                "purchase_structure": "SINGLE",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_pk = root / "m_pk.json"
            p_pk = _run_merge(base_sl, [w_packed], out_pk, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_pk.returncode, 0, p_pk.stdout + p_pk.stderr)
            pk_it = [x for x in json.loads(out_pk.read_text(encoding="utf-8"))["itineraries"] if x["itinerary_id"] == "packed-ey"][0]
            self.assertEqual(len(pk_it["legs"][0]["segments"]), 2)
            self.assertEqual(pk_it["legs"][0]["segments"][0]["arr_iata"], "AUH")

            # 2) Packed unmatched string "EY867-EY58", RT shorthand (even when outbound matches base!), ARR_DATE_MISMATCH, and flight_no="MU219"+airline="MU"
            w_guards = root / "w_guards.json"
            w_guards.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_guards",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 50, "card_counts_by_hub": {"GVA": 50}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "guard-packed-unmatched",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure": "2027-02-06T18:15:00",
                                "arrival": "2027-02-08T06:30:00",
                                "flights": "EY867-EY58",
                                "currency": "CNY",
                                "price_orig": 2800,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "guard-rt-with-base-hit",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "flight_numbers": ["MU217"],
                                "return_flights": ["MU218"],
                                "currency": "CNY",
                                "price_orig": 4500,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "guard-rt-trip-type",
                                "origin": "PVG",
                                "destination": "MAD",
                                "departure": "2027-02-06T01:00:00",
                                "arrival": "2027-02-06T11:00:00",
                                "trip_type": "ROUND_TRIP",
                                "return_date": "2027-02-20",
                                "flights": ["MU709"],
                                "currency": "CNY",
                                "price_orig": 4600,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "guard-arr-date-mismatch",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-07T06:50:00",
                                "flights": ["MU217"],
                                "currency": "CNY",
                                "price_orig": 3500,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "guard-flight-no-no-airline-hijack",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "flight_no": "MU219",
                                "airline": "MU",
                                "currency": "CNY",
                                "price_orig": 3600,
                                "purchase_structure": "SINGLE",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_gd = root / "m_gd.json"
            p_gd = _run_merge(base_sl, [w_guards], out_gd, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_gd.returncode, 2, p_gd.stdout + p_gd.stderr)
            s_gd = json.loads(p_gd.stdout)
            sw_gd = s_gd["schema_warnings"]
            self.assertIn("guard-packed-unmatched:MISSING_SEGMENT_TIMESTAMPS", sw_gd, sw_gd)
            self.assertIn("guard-rt-with-base-hit:MISSING_SEGMENT_TIMESTAMPS", sw_gd, sw_gd)
            self.assertIn("guard-rt-trip-type:MISSING_SEGMENT_TIMESTAMPS", sw_gd, sw_gd)
            self.assertIn("guard-arr-date-mismatch:MISSING_SEGMENT_TIMESTAMPS", sw_gd, sw_gd)
            self.assertTrue(any("guard-arr-date-mismatch:ARR_DATE_MISMATCH" in w for w in s_gd["alignment_warnings"]), s_gd["alignment_warnings"])
            # MU219 must NOT be hijacked onto MU217; it synthesizes honestly as MU219!
            gd_by_id = {x["itinerary_id"]: x for x in json.loads(out_gd.read_text(encoding="utf-8"))["itineraries"]}
            self.assertEqual(gd_by_id["guard-flight-no-no-airline-hijack"]["legs"][0]["segments"][0]["operating_flight_no"], "MU219")

            # --- J5 (Astra P1 #5): 2-ticket DIY2 where tk1 has segment recheck at STN MUST NOT silence tk0's recheck at LHR 90m! ---
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}
            it_2tk_cross = {
                "itinerary_id": "diy2-2tk-lhr90-stn-seg",
                "purchase_structure": "DIY2",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00", "baggage_recheck_required": True},
                            {"operating_flight_no": "FR202", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T12:00:00", "arr_local": "2027-02-08T13:20:00"},
                        ],
                    }
                ],
                "tickets": [
                    {"ticket_no": 1, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "baggage_recheck_required": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                    {"ticket_no": 2, "seller": "Ryanair", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                ],
            }
            cfg_dub_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            ev_2tk = re_eng.evaluate_itinerary(it_2tk_cross, cfg_dub_bag, fx_snap)
            self.assertFalse(ev_2tk["eligible"], ev_2tk)
            self.assertTrue(any("TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG0:LHR:90m" in r for r in ev_2tk["elimination_reasons"]), ev_2tk["elimination_reasons"])

            # --- J6 (Astra P2 #6 + Neon P2 #1): 2-ticket DIY2 with explicit segment_indices + recheck_airports=['MAD'] without top-level self_transfer, AND 2-leg RT DIY2 Leg 1 no-smear + self_transfer_after ---
            w_j6 = root / "w_j6.json"
            w_j6.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_j6",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-STN:2027-02-07"],
                            "checked_units": ["l3:PVG-STN:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "diy2-no-st-flag-recheck-mad",
                                "purchase_structure": "DIY2",
                                "baggage_recheck_required": True,
                                "baggage_recheck_airports": ["MAD"],
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00"},
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2100, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 350, "requested_baggage_included": True, "segment_indices": [2], "evidence_path": str(ev)},
                                ],
                            },
                            {
                                "itinerary_id": "rt-diy2-leg1-through-lhr",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-07T17:30:00", "arr_local": "2027-02-07T20:35:00"},
                                            {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00"},
                                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-09T06:25:00", "arr_local": "2027-02-09T07:55:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "in",
                                        "segments": [
                                            {"operating_flight_no": "BA465", "dep_iata": "STN", "arr_iata": "LHR", "dep_local": "2027-02-15T10:00:00", "arr_local": "2027-02-15T11:00:00"},
                                            {"operating_flight_no": "BA169", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-15T12:30:00", "arr_local": "2027-02-16T07:30:00"},
                                        ],
                                    },
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "Cathay Pacific", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2200, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 250, "requested_baggage_included": True, "segment_indices": [2], "evidence_path": str(ev)},
                                    {"ticket_no": 3, "seller": "British Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2300, "requested_baggage_included": True, "segment_indices": [3, 4], "evidence_path": str(ev)},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_j6 = root / "m_j6.json"
            base_j6 = root / "base_j6.json"
            base_j6.write_text(json.dumps({"query": {"origins": ["PVG"], "destinations": ["STN"], "departure_date": "2027-02-07"}, "itineraries": [], "coverage": []}), encoding="utf-8")
            p_j6 = _run_merge(base_j6, [w_j6], out_j6, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_j6.returncode, 0, p_j6.stdout + p_j6.stderr)
            j6_by_id = {x["itinerary_id"]: x for x in json.loads(out_j6.read_text(encoding="utf-8"))["itineraries"]}
            # Astra P2 #6: ONLY MAD stamped, LHR 90m stays eligible!
            no_st_it = j6_by_id["diy2-no-st-flag-recheck-mad"]
            self.assertFalse(bool(no_st_it["legs"][0]["segments"][0].get("baggage_recheck_required")))
            self.assertTrue(bool(no_st_it["legs"][0]["segments"][1].get("baggage_recheck_required")))
            cfg_stn_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["STN"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK"]},
            }
            ev_no_st = re_eng.evaluate_itinerary(no_st_it, cfg_stn_bag, fx_snap)
            self.assertTrue(ev_no_st["eligible"], ev_no_st["elimination_reasons"])

            # Neon P2 #1a: RT Leg 1 same-ticket through LHR (90m) MUST NOT be smeared!
            rt_it = j6_by_id["rt-diy2-leg1-through-lhr"]
            self.assertFalse(bool(rt_it["legs"][0]["segments"][0].get("baggage_recheck_required")))
            self.assertTrue(bool(rt_it["legs"][0]["segments"][1].get("baggage_recheck_required")))
            self.assertFalse(bool(rt_it["legs"][1]["segments"][0].get("baggage_recheck_required")))
            cfg_rt_bag = {
                "trip_type": "ROUND_TRIP",
                "baggage": "CHECKED_1",
                "legs": [
                    {"leg_id": "out", "origins": ["PVG"], "destinations": ["STN"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"},
                    {"leg_id": "in", "origins": ["STN"], "destinations": ["PVG"], "depart_after_local": "2027-02-15T00:00", "depart_before_local": "2027-02-15T23:59", "depart_tz": "Europe/London"},
                ],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK"]},
            }
            ev_rt = re_eng.evaluate_itinerary(rt_it, cfg_rt_bag, fx_snap)
            self.assertTrue(ev_rt["eligible"], ev_rt["elimination_reasons"])

            # Neon P2 #1b: self_transfer_after in rank_itineraries MUST NOT smear HKG!
            st_after_it = {
                "itinerary_id": "diy2-self-transfer-after",
                "purchase_structure": "DIY2",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "CX369", "dep_iata": "PVG", "arr_iata": "HKG", "dep_local": "2027-02-07T17:30:00", "arr_local": "2027-02-07T20:35:00"},
                            {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40:00", "arr_local": "2027-02-08T20:30:00", "self_transfer_after": True},
                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-09T06:25:00", "arr_local": "2027-02-09T07:55:00"},
                        ],
                    }
                ],
                "tickets": [
                    {"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2616.97, "requested_baggage_included": True, "baggage_recheck_required": True, "evidence_path": str(ev)}
                ],
            }
            top_sta, _ = re_eng.rank_itineraries([re_eng.evaluate_itinerary(st_after_it, cfg_stn_bag, fx_snap)], cfg_stn_bag)
            self.assertEqual(top_sta[0].get("l3_baggage_recheck_airports"), ["MAD"])

    def test_07_round2_astra_adversarial_regressions(self) -> None:
        """Round 2 Astra adversarial regressions (all 6 findings + nonstop 'layovers: None' guard):
        - R2-F1: spaced flight numbers (['EY 867', 'EY 57'], ['MU 217']) align in merge-quotes & plan-trip-shortlist.
        - R2-F2: plan-trip-shortlist base template matching is 100% order-independent under arrive_before_local.
        - R2-F3: via='PEK' never matches 0-stop base template or enters max_stops=0 shortlist; return_flight_numbers detected; layovers='None' stays nonstop.
        - R2-F4: same-seller SINGLE never splits on missing-vs-False requested_baggage_included or 'Cabin max 7kg' vs 'Hand baggage only, max 7kg'.
        - R2-F5: FR498 baggage_recheck_before=True on tk1 never silences tk0's independent LHR 90m recheck.
        - R2-F6: top-level baggage_recheck_airports=['MAD'] + pre-existing STN segment flag takes union (MAD+STN) and keeps LHR 90m eligible.
        """
        # Unit check on shared spaced/packed flight parser
        self.assertEqual(se.parse_shorthand_flight_numbers({"flights": ["EY 867", "EY 57"]}), ["EY867", "EY57"])
        self.assertEqual(se.parse_shorthand_flight_numbers({"flights": ["MU 217"]}), ["MU217"])
        self.assertEqual(se.parse_shorthand_flight_numbers({"flights": "EY 867 + EY 57"}), ["EY867", "EY57"])
        self.assertEqual(se.parse_shorthand_flight_numbers({"flights": ["6E 123", "U2 891"]}), ["6E123", "U2891"])
        self.assertEqual(se.shorthand_connecting_min_stops({"layovers": "None", "via": "直飞"}), 0)
        self.assertEqual(se.shorthand_connecting_min_stops({"via": "PEK"}), 1)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "ev_r2.png"
            ev.write_bytes(_PNG_1X1)

            ey_early = {
                "itinerary_id": "base-ey-early",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-07T02:15:00", "arr_local": "2027-02-07T06:30:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4800}],
            }
            ey_late = {
                "itinerary_id": "base-ey-late",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-08T02:15:00", "arr_local": "2027-02-08T06:30:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3100}],
            }
            lgw_base = {
                "itinerary_id": "base-lgw",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "LGW", "dep_local": "2027-02-06T01:30:00", "arr_local": "2027-02-06T07:00:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3900}],
            }
            mu_nonstop = {
                "itinerary_id": "base-mu217",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5200}],
            }

            # --- R2-F1 + R2-F2: Spaced flight numbers + order-independent plan-trip-shortlist under arrive_before_local ---
            w_spaced = root / "w_spaced.json"
            w_spaced.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r2_spaced",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 60, "card_counts_by_hub": {"BRU": 30, "GVA": 30}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "gf-bru-spaced",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure": "2027-02-06T18:15:00",
                                "arrival": "2027-02-07T06:30:00",
                                "flights": ["EY 867", "EY 57"],
                                "currency_orig": "CNY",
                                "price_orig": 2762,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "gf-gva-spaced-none-layover",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "stops": 0,
                                "layovers": "None",
                                "flights": ["MU 217"],
                                "currency_orig": "CNY",
                                "price_orig": 3782,
                                "purchase_structure": "SINGLE",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            for tag, ordered_its in [("late_first", [ey_late, ey_early, lgw_base, mu_nonstop]), ("early_first", [ey_early, ey_late, lgw_base, mu_nonstop])]:
                bf = root / f"base_{tag}.json"
                bf.write_text(
                    json.dumps(
                        {
                            "query": {
                                "origins": ["PVG"],
                                "destinations": ["BRU", "LGW", "GVA"],
                                "departure_date": "2027-02-06",
                                "arrive_before_local": "2027-02-07T12:00:00",
                                "arrive_before_tz": "Europe/Brussels",
                                "max_stops": 1,
                                "adults": 1,
                                "cabin": "ECONOMY",
                            },
                            "itineraries": ordered_its,
                            "coverage": [],
                        }
                    ),
                    encoding="utf-8",
                )
                # Strict merge succeeds with 2-seg BRU (arriving 02-07) and 1-seg GVA
                out_m = root / f"merged_{tag}.json"
                pm = _run_merge(bf, [w_spaced], out_m, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
                self.assertEqual(pm.returncode, 0, f"{tag}: {pm.stdout}\n{pm.stderr}")
                m_by_id = {x["itinerary_id"]: x for x in json.loads(out_m.read_text(encoding="utf-8"))["itineraries"]}
                self.assertEqual(len(m_by_id["gf-bru-spaced"]["legs"][0]["segments"]), 2)
                self.assertEqual(m_by_id["gf-bru-spaced"]["legs"][0]["segments"][1]["arr_local"], "2027-02-07T06:30:00")
                self.assertEqual(len(m_by_id["gf-gva-spaced-none-layover"]["legs"][0]["segments"]), 1)

                # plan-trip-shortlist with max_hubs=1 MUST select BRU (¥2,762) in BOTH base template orderings!
                psl = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf), "--extra", str(w_spaced), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl.returncode, 0, f"{tag}: {psl.stdout}\n{psl.stderr}")
                sl_res = json.loads(psl.stdout)
                sched_hubs = [r["hub"] for r in (sl_res.get("trip_com_schedule") or [])]
                self.assertEqual(sched_hubs, ["BRU"], f"{tag}: expected BRU, got {sl_res}")
                self.assertAlmostEqual(float(sl_res["trip_com_schedule"][0]["best_est_cny"]), 2762.0, places=1)

            # --- R2-F3: via='PEK' on base hit + max_stops=0 shortlist + return_flight_numbers ---
            bf_mu = root / "base_mu_only.json"
            bf_mu.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["GVA", "LGW"],
                            "departure_date": "2027-02-06",
                            "max_stops": 0,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [mu_nonstop, lgw_base],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_r2f3 = root / "w_r2f3.json"
            w_r2f3.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r2f3",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 40, "card_counts_by_hub": {"GVA": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "id": "via-pek-vs-0stop-base",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T12:50:00",
                                "via": "PEK",
                                "flights": ["MU217"],
                                "currency": "CNY",
                                "price_orig": 2100,
                                "purchase_structure": "SINGLE",
                            },
                            {
                                "id": "rt-return-flight-numbers",
                                "origin": "PVG",
                                "destination": "GVA",
                                "departure": "2027-02-06T00:50:00",
                                "arrival": "2027-02-06T06:50:00",
                                "flight_numbers": ["MU217"],
                                "return_flight_numbers": ["MU218"],
                                "currency": "CNY",
                                "price_orig": 2200,
                                "purchase_structure": "SINGLE",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_f3 = _run_merge(bf_mu, [w_r2f3], root / "m_r2f3.json", ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_f3.returncode, 2, p_f3.stdout + p_f3.stderr)
            s_f3 = json.loads(p_f3.stdout)
            self.assertIn("via-pek-vs-0stop-base:MISSING_SEGMENT_TIMESTAMPS", s_f3["schema_warnings"])
            self.assertIn("via-pek-vs-0stop-base:NO_BASE_MATCH", s_f3["alignment_warnings"])
            self.assertIn("rt-return-flight-numbers:MISSING_SEGMENT_TIMESTAMPS", s_f3["schema_warnings"])

            # Under max_stops=0, via='PEK' (¥2,100) and return_flight_numbers (¥2,200) MUST NOT beat LGW (¥3,900) in shortlist!
            psl_0 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_mu), "--extra", str(w_r2f3), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_0.returncode, 0, psl_0.stdout + psl_0.stderr)
            sl0 = json.loads(psl_0.stdout)
            self.assertEqual([r["hub"] for r in (sl0.get("trip_com_schedule") or [])], ["LGW"], sl0)

            # --- R2-F4: Same-seller SINGLE must NOT split on missing-vs-False requested_baggage_included or generic cabin/hand-baggage prose ---
            base_empty = root / "base_empty.json"
            base_empty.write_text(json.dumps({"query": {"origins": ["PVG"], "destinations": ["GVA"], "departure_date": "2027-02-06"}, "itineraries": [], "coverage": []}), encoding="utf-8")
            w_f4 = root / "w_r2f4.json"
            w_f4.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r2f4",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-GVA:2027-02-06"],
                            "checked_units": ["l3:PVG-GVA:2027-02-06"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "same-seller-missing-vs-false",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"}]}],
                                "tickets": [
                                    {"seller": "Etihad Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 1000, "fare_brand": "Economy Basic", "checked_baggage_included": False, "evidence_path": str(ev)},
                                    {"seller": "Etihad Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 1200, "fare_brand": "Economy Basic", "checked_baggage_included": False, "requested_baggage_included": False, "evidence_path": str(ev)},
                                ],
                            },
                            {
                                "itinerary_id": "same-seller-generic-cabin-prose",
                                "purchase_structure": "SINGLE",
                                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"}]}],
                                "tickets": [
                                    {"seller": "Etihad Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 1000, "baggage_summary": "Cabin max 7kg", "evidence_path": str(ev)},
                                    {"seller": "Etihad Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 1200, "baggage_summary": "Hand baggage only, max 7kg", "evidence_path": str(ev)},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            p_f4 = _run_merge(base_empty, [w_f4], root / "m_r2f4.json", ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_f4.returncode, 2, p_f4.stdout + p_f4.stderr)
            sw_f4 = json.loads(p_f4.stdout)["schema_warnings"]
            self.assertIn("same-seller-missing-vs-false:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_f4, sw_f4)
            self.assertIn("same-seller-generic-cabin-prose:SINGLE_STRUCTURE_MULTIPLE_TICKETS(2)", sw_f4, sw_f4)

            # --- R2-F5: FR498 baggage_recheck_before=True on tk1 MUST NOT silence tk0's LHR 90m recheck! ---
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}
            cfg_dub_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            it_r2f5 = {
                "itinerary_id": "diy2-r2f5-before-on-tk1",
                "purchase_structure": "DIY2",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00", "baggage_recheck_before": True},
                            {"operating_flight_no": "FR202", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T12:00:00", "arr_local": "2027-02-08T13:20:00"},
                        ],
                    }
                ],
                "tickets": [
                    {"ticket_no": 1, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "baggage_recheck_required": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                    {"ticket_no": 2, "seller": "Ryanair", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                ],
            }
            ev_f5 = re_eng.evaluate_itinerary(it_r2f5, cfg_dub_bag, fx_snap)
            self.assertFalse(ev_f5["eligible"], ev_f5)
            self.assertTrue(any("TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG0:LHR:90m" in r for r in ev_f5["elimination_reasons"]), ev_f5["elimination_reasons"])

            # --- R2-F6: Top-level baggage_recheck_airports=['MAD'] + pre-existing STN segment flag keeps union (MAD+STN) and keeps LHR 90m eligible! ---
            w_f6 = root / "w_r2f6.json"
            w_f6.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r2f6",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "diy2-r2f6-mad-and-stn-seg",
                                "purchase_structure": "DIY2",
                                "baggage_recheck_required": True,
                                "baggage_recheck_airports": ["MAD"],
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00", "baggage_recheck_required": True},
                                            {"operating_flight_no": "FR202", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T12:00:00", "arr_local": "2027-02-08T13:20:00"},
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2100, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 350, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_f6 = root / "m_r2f6.json"
            p_f6 = _run_merge(base_empty, [w_f6], out_f6, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_f6.returncode, 0, p_f6.stdout + p_f6.stderr)
            f6_it = json.loads(out_f6.read_text(encoding="utf-8"))["itineraries"][0]
            f6_segs = f6_it["legs"][0]["segments"]
            self.assertFalse(bool(f6_segs[0].get("baggage_recheck_required")))
            self.assertTrue(bool(f6_segs[1].get("baggage_recheck_required")))
            self.assertTrue(bool(f6_segs[2].get("baggage_recheck_required")))
            self.assertIsNone(f6_it["tickets"][0].get("baggage_recheck_required"))
            ev_f6 = re_eng.evaluate_itinerary(f6_it, cfg_dub_bag, fx_snap)
            self.assertTrue(ev_f6["eligible"], ev_f6["elimination_reasons"])
            top_f6, _ = re_eng.rank_itineraries([ev_f6], cfg_dub_bag)
            self.assertEqual(top_f6[0].get("l3_baggage_recheck_airports"), ["MAD", "STN"])

    def test_08_round3_astra_adversarial_regressions(self) -> None:
        """Round 3 Astra adversarial regressions (all 3 P1 + 3 P2 findings):
        - R3-P1-1: free-text layovers ('AUH, 1h45', 'Abu Dhabi, UAE (AUH)') count as min_stops=1 (never STOPS_MISMATCH 1<2).
        - R3-P1-2: R2-F5 with top-level baggage_recheck_required=True through full merge-quotes + evaluate_itinerary STILL rejects LHR 90m!
        - R3-P1-3: 4-seg 2-ticket DIY2 with top-level baggage_recheck_required=True (NO baggage_recheck_airports) scopes MAD cleanly and keeps rear ticket's LHR 90m eligible!
        - R3-P2-4: boolean transit=True / layover=True counts as min_stops=1 (blocked from 0-stop synthesis & max_stops=0 shortlist), while False stays 0.
        - R3-P2-5: cmd_plan_trip_shortlist preserves protected shorthand endpoint timestamps (±3m vs cutoff 06:30 / 06:31).
        - R3-P2-6: unmatched shorthand fallback combines split dep_date/arr_date + HH:MM departure_time/arrival_time cleanly for cutoff checks.
        """
        # Unit checks for R3-P1-1 and R3-P2-4
        self.assertEqual(se.shorthand_connecting_min_stops({"layovers": "AUH 1h45"}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"layovers": "AUH, 1h45"}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"layovers": "Abu Dhabi, UAE (AUH)"}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"via": "HKG, MAD"}), 2)
        self.assertEqual(se.shorthand_connecting_min_stops({"transit": True}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"layover": True}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"transit": False, "layover": False}), 0)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "ev_r3.png"
            ev.write_bytes(_PNG_1X1)
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}

            ey_gf_base = {
                "itinerary_id": "base-ey-gf",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-07T02:15:00", "arr_local": "2027-02-07T06:30:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4800}],
            }
            lgw_base = {
                "itinerary_id": "base-lgw",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "LGW", "dep_local": "2027-02-06T01:30:00", "arr_local": "2027-02-06T07:00:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3900}],
            }
            mu_base = {
                "itinerary_id": "base-mu217",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5200}],
            }

            # --- R3-P1-1: 'AUH, 1h45' and 'Abu Dhabi, UAE (AUH)' MUST succeed in strict merge & shortlist ---
            bf_r3p1 = root / "base_r3p1.json"
            bf_r3p1.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-06",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [ey_gf_base, lgw_base],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            for idx_d, lay_txt in enumerate(["AUH, 1h45", "Abu Dhabi, UAE (AUH)"]):
                wf = root / f"w_lay_{idx_d}.json"
                wf.write_text(
                    json.dumps(
                        {
                            "wave_audit": {
                                "wave_id": f"w_lay_{idx_d}",
                                "phase": "GF_L1",
                                "planned_units": ["gf:b10:2027-02-06"],
                                "checked_units": ["gf:b10:2027-02-06"],
                                "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 50, "card_counts_by_hub": {"BRU": 50}}],
                                "multi_day_window_complete": True,
                            },
                            "itineraries": [
                                {
                                    "id": f"gf-bru-lay-{idx_d}",
                                    "origin": "PVG",
                                    "destination": "BRU",
                                    "departure": "2027-02-06T18:15:00",
                                    "arrival": "2027-02-07T06:30:00",
                                    "stops": 1,
                                    "layovers": lay_txt,
                                    "flights": ["EY867", "EY57"],
                                    "currency": "CNY",
                                    "price_orig": 2762,
                                    "purchase_structure": "SINGLE",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                pm = _run_merge(bf_r3p1, [wf], root / f"m_lay_{idx_d}.json", ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
                self.assertEqual(pm.returncode, 0, f"{lay_txt}: {pm.stdout}\n{pm.stderr}")
                psl = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_r3p1), "--extra", str(wf), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl.returncode, 0, psl.stdout + psl.stderr)
                sl_d = json.loads(psl.stdout)
                self.assertEqual([r["hub"] for r in (sl_d.get("trip_com_schedule") or [])], ["BRU"], f"{lay_txt}: {sl_d}")

            # --- R3-P1-2 & R3-P1-3: Full merge -> evaluate -> rank chain for cross-ticket baggage recheck ---
            base_empty = root / "base_empty.json"
            base_empty.write_text(json.dumps({"query": {"origins": ["PVG"], "destinations": ["DUB"], "departure_date": "2027-02-07"}, "itineraries": [], "coverage": []}), encoding="utf-8")
            cfg_dub_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            w_rc = root / "w_r3_rc.json"
            w_rc.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r3_rc",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            # R3-P1-2: R2-F5 WITH top-level baggage_recheck_required=True -> MUST STILL fail LHR 90m after merge!
                            {
                                "itinerary_id": "r3-p1-2-top-rc-must-reject-lhr90",
                                "purchase_structure": "DIY2",
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00", "baggage_recheck_before": True},
                                            {"operating_flight_no": "FR202", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T12:00:00", "arr_local": "2027-02-08T13:20:00"},
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "baggage_recheck_required": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            },
                            # R3-P1-3: 4-seg 2-ticket DIY2 with ONLY top-level baggage_recheck_required=True (NO baggage_recheck_airports), rear ticket has 90m LHR -> MUST STAY ELIGIBLE!
                            {
                                "itinerary_id": "r3-p1-3-rear-tk-lhr90-must-pass",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "AF117", "dep_iata": "PVG", "arr_iata": "CDG", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "AF1300", "dep_iata": "CDG", "arr_iata": "MAD", "dep_local": "2027-02-07T20:00:00", "arr_local": "2027-02-07T22:00:00"},
                                            {"operating_flight_no": "BA465", "dep_iata": "MAD", "arr_iata": "LHR", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00"},
                                            {"operating_flight_no": "BA830", "dep_iata": "LHR", "arr_iata": "DUB", "dep_local": "2027-02-08T09:25:00", "arr_local": "2027-02-08T10:45:00"},
                                        ],
                                    }
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "Air France", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_rc = root / "m_r3_rc.json"
            p_rc = _run_merge(base_empty, [w_rc], out_rc, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_rc.returncode, 0, p_rc.stdout + p_rc.stderr)
            rc_by_id = {x["itinerary_id"]: x for x in json.loads(out_rc.read_text(encoding="utf-8"))["itineraries"]}

            # Verify R3-P1-2: LHR 90m STILL rejected!
            ev_p12 = re_eng.evaluate_itinerary(rc_by_id["r3-p1-2-top-rc-must-reject-lhr90"], cfg_dub_bag, fx_snap)
            self.assertFalse(ev_p12["eligible"], ev_p12)
            self.assertTrue(any("TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG0:LHR:90m" in r for r in ev_p12["elimination_reasons"]), ev_p12["elimination_reasons"])

            # Verify R3-P1-3: rear ticket's LHR 90m stays ELIGIBLE and only MAD is recheck!
            it_p13 = rc_by_id["r3-p1-3-rear-tk-lhr90-must-pass"]
            self.assertIsNone(it_p13["tickets"][1].get("baggage_recheck_required"))
            self.assertTrue(bool(it_p13["legs"][0]["segments"][1].get("baggage_recheck_required")))
            ev_p13 = re_eng.evaluate_itinerary(it_p13, cfg_dub_bag, fx_snap)
            self.assertTrue(ev_p13["eligible"], ev_p13["elimination_reasons"])
            top_p13, _ = re_eng.rank_itineraries([ev_p13], cfg_dub_bag)
            self.assertEqual(top_p13[0].get("l3_baggage_recheck_airports"), ["MAD"])

            # --- R3-P2-4: boolean transit=True / layover=True rejected on aligned, unaligned, and max_stops=0 shortlist ---
            bf_mu0 = root / "base_mu0.json"
            bf_mu0.write_text(
                json.dumps(
                    {
                        "query": {"origins": ["PVG"], "destinations": ["GVA", "LGW"], "departure_date": "2027-02-06", "max_stops": 0, "adults": 1, "cabin": "ECONOMY"},
                        "itineraries": [mu_base, lgw_base],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_bool = root / "w_r3_bool.json"
            w_bool.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r3_bool",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 40, "card_counts_by_hub": {"GVA": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {"id": "bool-transit-true", "origin": "PVG", "destination": "GVA", "departure": "2027-02-06T00:50:00", "arrival": "2027-02-06T12:50:00", "transit": True, "flights": ["MU217"], "currency": "CNY", "price_orig": 2000, "purchase_structure": "SINGLE"},
                            {"id": "bool-layover-true", "origin": "PVG", "destination": "GVA", "departure": "2027-02-06T00:50:00", "arrival": "2027-02-06T12:50:00", "layover": True, "flights": ["MU999"], "currency": "CNY", "price_orig": 2050, "purchase_structure": "SINGLE"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            for flgs in [["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"], ["--require-wave-audit", "--strict-wave-gate"]]:
                pb = _run_merge(bf_mu0, [w_bool], root / "m_bool.json", flgs)
                self.assertEqual(pb.returncode, 2, pb.stdout + pb.stderr)
                sw_b = json.loads(pb.stdout)["schema_warnings"]
                self.assertIn("bool-transit-true:MISSING_SEGMENT_TIMESTAMPS", sw_b)
                self.assertIn("bool-layover-true:MISSING_SEGMENT_TIMESTAMPS", sw_b)
            psl_b = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_mu0), "--extra", str(w_bool), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_b.returncode, 0, psl_b.stdout + psl_b.stderr)
            self.assertEqual([r["hub"] for r in (json.loads(psl_b.stdout).get("trip_com_schedule") or [])], ["LGW"])

            # --- R3-P2-5: cmd_plan_trip_shortlist ±3m protected endpoint timestamps against arrive_before_local ---
            for tag_t, sh_arr_t, cutoff_t, expected_hub in [
                ("early_0627_beats_0630", "2027-02-07T06:27:00", "2027-02-07T06:30:00", "BRU"),
                ("late_0633_misses_0631", "2027-02-07T06:33:00", "2027-02-07T06:31:00", "LGW"),
            ]:
                bf_t = root / f"base_{tag_t}.json"
                bf_t.write_text(
                    json.dumps(
                        {
                            "query": {
                                "origins": ["PVG"],
                                "destinations": ["BRU", "LGW"],
                                "departure_date": "2027-02-06",
                                "arrive_before_local": cutoff_t,
                                "arrive_before_tz": "Europe/Brussels",
                                "max_stops": 1,
                                "adults": 1,
                                "cabin": "ECONOMY",
                            },
                            "itineraries": [ey_gf_base, lgw_base],
                            "coverage": [],
                        }
                    ),
                    encoding="utf-8",
                )
                wf_t = root / f"w_{tag_t}.json"
                wf_t.write_text(
                    json.dumps(
                        {
                            "wave_audit": {
                                "wave_id": f"w_{tag_t}",
                                "phase": "GF_L1",
                                "planned_units": ["gf:b10:2027-02-06"],
                                "checked_units": ["gf:b10:2027-02-06"],
                                "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 40, "card_counts_by_hub": {"BRU": 40}}],
                                "multi_day_window_complete": True,
                            },
                            "itineraries": [
                                {
                                    "id": f"gf-bru-{tag_t}",
                                    "origin": "PVG",
                                    "destination": "BRU",
                                    "departure": "2027-02-06T18:15:00",
                                    "arrival": sh_arr_t,
                                    "flights": ["EY867", "EY57"],
                                    "currency": "CNY",
                                    "price_orig": 2762,
                                    "purchase_structure": "SINGLE",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                psl_t = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_t), "--extra", str(wf_t), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl_t.returncode, 0, f"{tag_t}: {psl_t.stdout}\n{psl_t.stderr}")
                sl_t = json.loads(psl_t.stdout)
                self.assertEqual([r["hub"] for r in (sl_t.get("trip_com_schedule") or [])], [expected_hub], f"{tag_t}: {sl_t}")

            # --- R3-P2-6: Unmatched shorthand split dep_date/arr_date + HH:MM departure_time/arrival_time ---
            bf_sp = root / "base_split_dt.json"
            bf_sp.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-06",
                            "arrive_before_local": "2027-02-07T12:00:00",
                            "arrive_before_tz": "Europe/Brussels",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [lgw_base],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            wf_sp_ok = root / "w_split_ok.json"
            wf_sp_ok.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            {
                                "id": "gf-bru-split-dt-ok",
                                "origin": "PVG",
                                "destination": "BRU",
                                "dep_date": "2027-02-06",
                                "arr_date": "2027-02-07",
                                "departure_time": "18:15",
                                "arrival_time": "06:15",
                                "flights": ["EY867", "EY57"],
                                "currency": "CNY",
                                "price_orig": 2762,
                                "purchase_structure": "SINGLE",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            psl_sp_ok = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_sp), "--extra", str(wf_sp_ok), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_sp_ok.returncode, 0, psl_sp_ok.stdout + psl_sp_ok.stderr)
            self.assertEqual([r["hub"] for r in (json.loads(psl_sp_ok.stdout).get("trip_com_schedule") or [])], ["BRU"])

            bf_sp_late = root / "base_split_late.json"
            bf_sp_late.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-06",
                            "arrive_before_local": "2027-02-06T12:00:00",
                            "arrive_before_tz": "Europe/Brussels",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [lgw_base],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            wf_sp_late = root / "w_split_late.json"
            wf_sp_late.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            {
                                "id": "gf-bru-split-hhmm-late",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure": "2027-02-06T08:00:00",
                                "arrival_time": "13:00",
                                "flights": ["EY867", "EY57"],
                                "currency": "CNY",
                                "price_orig": 2762,
                                "purchase_structure": "SINGLE",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            psl_sp_late = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_sp_late), "--extra", str(wf_sp_late), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_sp_late.returncode, 0, psl_sp_late.stdout + psl_sp_late.stderr)
            self.assertEqual([r["hub"] for r in (json.loads(psl_sp_late.stdout).get("trip_com_schedule") or [])], ["LGW"])

    def test_09_round4_astra_adversarial_regressions(self) -> None:
        """Round 4 Astra adversarial regressions (all 3 P1 + 2 P2 findings):
        - R4-P1-1: shorthand base-aligned DIY2 uses the exact same deferred recheck propagation as full-legs (both r3-p1-2 reject LHR90 & r3-p1-3 pass LHR90).
        - R4-P1-2: round-trip same-airport LHR (outbound cross-ticket, inbound same-ticket 90m) keeps inbound LHR 90m eligible (no ticket-level airport smear).
        - R4-P1-3: compose_shorthand_local_iso converts explicit Z / +08:00 timezone offsets to airport-local wall time across merge-quotes, shortlist, and cutoffs.
        - R4-P2-4: cmd_plan_trip_shortlist shares physical-flight clustering + highest-authority disambiguation (GF 06:29 + Kiwi 06:30 vs GF card 06:33, cutoff 06:31 -> selects BRU).
        - R4-P2-5: top-level self_transfer=True counts as min_stops=1 (blocked from 0-stop synthesis & max_stops=0 shortlist), while self_transfer=False stays 0.
        """
        # Unit checks for R4-P1-3 and R4-P2-5
        self.assertEqual(se.compose_shorthand_local_iso("2027-02-04T15:30:00Z", "", iata="PVG"), "2027-02-04T23:30:00")
        self.assertEqual(se.compose_shorthand_local_iso("2027-02-04T23:30:00+08:00", "", iata="PVG"), "2027-02-04T23:30:00")
        self.assertEqual(se.compose_shorthand_local_iso("2027-02-04T17:30:00Z", "", iata="PVG"), "2027-02-05T01:30:00")
        self.assertEqual(se.compose_shorthand_local_iso("2027-02-07T05:35:00Z", "", iata="BRU"), "2027-02-07T06:35:00")
        self.assertEqual(se.shorthand_connecting_min_stops({"self_transfer": True}), 1)
        self.assertEqual(se.shorthand_connecting_min_stops({"self_transfer": False}), 0)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "ev_r4.png"
            ev.write_bytes(_PNG_1X1)
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}

            # --- R4-P1-1: Shorthand base-aligned DIY2 matches full-legs identically ---
            base_diy_sh = root / "base_diy_sh.json"
            base_diy_sh.write_text(
                json.dumps(
                    {
                        "query": {"origins": ["PVG"], "destinations": ["DUB"], "departure_date": "2027-02-07"},
                        "itineraries": [
                            {
                                "itinerary_id": "base-ba-fr",
                                "purchase_structure": "DIY2",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "BA464", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00"},
                                            {"operating_flight_no": "FR498", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00"},
                                            {"operating_flight_no": "FR202", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T12:00:00", "arr_local": "2027-02-08T13:20:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5000}],
                            },
                            {
                                "itinerary_id": "base-af-ba",
                                "purchase_structure": "DIY2",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "AF117", "dep_iata": "PVG", "arr_iata": "CDG", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "AF1300", "dep_iata": "CDG", "arr_iata": "MAD", "dep_local": "2027-02-07T20:00:00", "arr_local": "2027-02-07T22:00:00"},
                                            {"operating_flight_no": "BA465", "dep_iata": "MAD", "arr_iata": "LHR", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00"},
                                            {"operating_flight_no": "BA830", "dep_iata": "LHR", "arr_iata": "DUB", "dep_local": "2027-02-08T09:25:00", "arr_local": "2027-02-08T10:45:00"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5000}],
                            },
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_diy_sh = root / "w_diy_sh.json"
            w_diy_sh.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_r4_diy_sh",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "sh-p1-2-must-reject-lhr90",
                                "purchase_structure": "DIY2",
                                "baggage_recheck_required": True,
                                "origin": "PVG",
                                "destination": "DUB",
                                "departure": "2027-02-07T11:00:00",
                                "arrival": "2027-02-08T13:20:00",
                                "flights": ["BA168", "BA464", "FR498", "FR202"],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "baggage_recheck_required": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            },
                            {
                                "itinerary_id": "sh-p1-3-must-pass-rear-lhr90",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "origin": "PVG",
                                "destination": "DUB",
                                "departure": "2027-02-07T11:00:00",
                                "arrival": "2027-02-08T10:45:00",
                                "flights": ["AF117", "AF1300", "BA465", "BA830"],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "Air France", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_diy_sh = root / "m_diy_sh.json"
            p_diy_sh = _run_merge(base_diy_sh, [w_diy_sh], out_diy_sh, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_diy_sh.returncode, 0, p_diy_sh.stdout + p_diy_sh.stderr)
            sh_by_id = {x["itinerary_id"]: x for x in json.loads(out_diy_sh.read_text(encoding="utf-8"))["itineraries"]}
            cfg_dub_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            ev_sh2 = re_eng.evaluate_itinerary(sh_by_id["sh-p1-2-must-reject-lhr90"], cfg_dub_bag, fx_snap)
            self.assertFalse(ev_sh2["eligible"], ev_sh2)
            self.assertTrue(any("TRANSFER_IMPOSSIBLE_BAG_RECHECK_LEG0:LHR:90m" in r for r in ev_sh2["elimination_reasons"]), ev_sh2["elimination_reasons"])

            ev_sh3 = re_eng.evaluate_itinerary(sh_by_id["sh-p1-3-must-pass-rear-lhr90"], cfg_dub_bag, fx_snap)
            self.assertTrue(ev_sh3["eligible"], ev_sh3["elimination_reasons"])
            top_sh3, _ = re_eng.rank_itineraries([ev_sh3], cfg_dub_bag)
            self.assertEqual(top_sh3[0].get("l3_baggage_recheck_airports"), ["MAD"])

            # --- R4-P1-2: Round-trip same-airport LHR outbound cross-ticket vs inbound same-ticket 90m ---
            base_rt = root / "base_rt.json"
            base_rt.write_text(json.dumps({"query": {"origins": ["PVG"], "destinations": ["DUB"], "departure_date": "2027-02-07", "return_date": "2027-02-15"}, "itineraries": [], "coverage": []}), encoding="utf-8")
            w_rt_lhr = root / "w_rt_lhr.json"
            w_rt_lhr.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_rt_lhr",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB-RT:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB-RT:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "rt-same-ap-lhr-out-cross-in-through",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "FR202", "dep_iata": "LHR", "arr_iata": "DUB", "dep_local": "2027-02-07T21:00:00", "arr_local": "2027-02-07T22:20:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "in",
                                        "segments": [
                                            {"operating_flight_no": "BA831", "dep_iata": "DUB", "arr_iata": "LHR", "dep_local": "2027-02-15T10:00:00", "arr_local": "2027-02-15T11:20:00"},
                                            {"operating_flight_no": "BA169", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-15T12:50:00", "arr_local": "2027-02-16T08:00:00"},
                                        ],
                                    },
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2200, "requested_baggage_included": True, "segment_indices": [0, 2, 3], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 300, "requested_baggage_included": True, "segment_indices": [1], "evidence_path": str(ev)},
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_rt_lhr = root / "m_rt_lhr.json"
            p_rt_lhr = _run_merge(base_rt, [w_rt_lhr], out_rt_lhr, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_rt_lhr.returncode, 0, p_rt_lhr.stdout + p_rt_lhr.stderr)
            rt_lhr_it = json.loads(out_rt_lhr.read_text(encoding="utf-8"))["itineraries"][0]
            self.assertTrue(bool(rt_lhr_it["legs"][0]["segments"][0].get("baggage_recheck_required")))
            self.assertFalse(bool(rt_lhr_it["legs"][1]["segments"][0].get("baggage_recheck_required")))
            self.assertIsNone(rt_lhr_it["tickets"][0].get("baggage_recheck_airports"))
            cfg_rt_dub = {
                "trip_type": "ROUND_TRIP",
                "baggage": "CHECKED_1",
                "legs": [
                    {"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"},
                    {"leg_id": "in", "origins": ["DUB"], "destinations": ["PVG"], "depart_after_local": "2027-02-15T00:00", "depart_before_local": "2027-02-15T23:59", "depart_tz": "Europe/Dublin"},
                ],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            ev_rt_lhr = re_eng.evaluate_itinerary(rt_lhr_it, cfg_rt_dub, fx_snap)
            self.assertTrue(ev_rt_lhr["eligible"], ev_rt_lhr["elimination_reasons"])
            top_rt_lhr, _ = re_eng.rank_itineraries([ev_rt_lhr], cfg_rt_dub)
            self.assertEqual(top_rt_lhr[0].get("l3_baggage_recheck_airports"), ["LHR"])

            # --- R4-P1-3: Timezone equivalence (23:30+08:00 vs 15:30Z) across merge-quotes & plan-trip-shortlist ---
            ey_2330 = {
                "itinerary_id": "base-ey-2330",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-04T23:30:00", "arr_local": "2027-02-05T05:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-05T07:15:00", "arr_local": "2027-02-05T11:30:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4800}],
            }
            lgw_0205 = {
                "itinerary_id": "base-lgw-0205",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "LGW", "dep_local": "2027-02-05T01:30:00", "arr_local": "2027-02-05T07:00:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3900}],
            }
            bf_tz = root / "base_tz.json"
            bf_tz.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-04",
                            "departure_date_end": "2027-02-05",
                            "depart_after_local": "2027-02-04T23:00:00",
                            "depart_after_tz": "Asia/Shanghai",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [ey_2330, lgw_0205],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            for tag_tz, dep_str, arr_str in [
                ("offset_0800", "2027-02-04T23:30:00+08:00", "2027-02-05T11:30:00+01:00"),
                ("utc_z", "2027-02-04T15:30:00Z", "2027-02-05T10:30:00Z"),
            ]:
                w_tz = root / f"w_tz_{tag_tz}.json"
                w_tz.write_text(
                    json.dumps(
                        {
                            "wave_audit": {
                                "wave_id": f"w_tz_{tag_tz}",
                                "phase": "GF_L1",
                                "planned_units": ["gf:b10:2027-02-04"],
                                "checked_units": ["gf:b10:2027-02-04"],
                                "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-04", "total_cards": 40, "card_counts_by_hub": {"BRU": 40}}],
                                "multi_day_window_complete": True,
                            },
                            "itineraries": [
                                {
                                    "id": f"gf-bru-{tag_tz}",
                                    "origin": "PVG",
                                    "destination": "BRU",
                                    "departure": dep_str,
                                    "arrival": arr_str,
                                    "flights": ["EY867", "EY57"],
                                    "currency": "CNY",
                                    "price_orig": 2762,
                                    "purchase_structure": "SINGLE",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                out_tz = root / f"m_tz_{tag_tz}.json"
                p_tz = _run_merge(bf_tz, [w_tz], out_tz, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
                self.assertEqual(p_tz.returncode, 0, f"{tag_tz}: {p_tz.stdout}\n{p_tz.stderr}")
                tz_ids = [x["itinerary_id"] for x in json.loads(out_tz.read_text(encoding="utf-8"))["itineraries"]]
                self.assertIn(f"gf-bru-{tag_tz}", tz_ids, f"{tag_tz}: pruned wrongly!")
                psl_tz = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_tz), "--extra", str(w_tz), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl_tz.returncode, 0, psl_tz.stdout + psl_tz.stderr)
                self.assertEqual([r["hub"] for r in (json.loads(psl_tz.stdout).get("trip_com_schedule") or [])], ["BRU"], tag_tz)

            # --- R4-P2-4: plan-trip-shortlist shares physical-flight clustering + top-authority disambiguation ---
            ey_gf_0629 = {
                "itinerary_id": "base-ey-gf-0629",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-07T02:15:00", "arr_local": "2027-02-07T06:29:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4800}],
            }
            ey_kiwi_0630 = {
                "itinerary_id": "base-ey-kiwi-0630",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-06T18:15:00", "arr_local": "2027-02-07T00:30:00"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-07T02:15:00", "arr_local": "2027-02-07T06:30:00"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4700}],
            }
            lgw_0206 = {
                "itinerary_id": "base-lgw-0206",
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "LGW", "dep_local": "2027-02-06T01:30:00", "arr_local": "2027-02-06T07:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3900}],
            }
            w_cl = root / "w_cluster.json"
            w_cl.write_text(
                json.dumps(
                    {
                        "itineraries": [
                            {
                                "id": "gf-bru-0633",
                                "origin": "PVG",
                                "destination": "BRU",
                                "departure": "2027-02-06T18:15:00",
                                "arrival": "2027-02-07T06:33:00",
                                "flights": ["EY867", "EY57"],
                                "currency": "CNY",
                                "price_orig": 2762,
                                "purchase_structure": "SINGLE",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            for tag_ord, b_list in [("gf_first", [ey_gf_0629, ey_kiwi_0630, lgw_0206]), ("kiwi_first", [ey_kiwi_0630, ey_gf_0629, lgw_0206])]:
                bf_cl = root / f"base_cl_{tag_ord}.json"
                bf_cl.write_text(
                    json.dumps(
                        {
                            "query": {
                                "origins": ["PVG"],
                                "destinations": ["BRU", "LGW"],
                                "departure_date": "2027-02-06",
                                "arrive_before_local": "2027-02-07T06:31:00",
                                "arrive_before_tz": "Europe/Brussels",
                                "max_stops": 1,
                                "adults": 1,
                                "cabin": "ECONOMY",
                            },
                            "itineraries": b_list,
                            "coverage": [],
                        }
                    ),
                    encoding="utf-8",
                )
                psl_cl = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_cl), "--extra", str(w_cl), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl_cl.returncode, 0, psl_cl.stdout + psl_cl.stderr)
                self.assertEqual([r["hub"] for r in (json.loads(psl_cl.stdout).get("trip_com_schedule") or [])], ["BRU"], tag_ord)

            # --- R4-P2-5: self_transfer=True single-flight shorthand rejected as nonstop & excluded from max_stops=0 ---
            mu_base = {
                "itinerary_id": "base-mu217",
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "MU217", "dep_iata": "PVG", "arr_iata": "GVA", "dep_local": "2027-02-06T00:50:00", "arr_local": "2027-02-06T06:50:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5200}],
            }
            bf_st0 = root / "base_st0.json"
            bf_st0.write_text(
                json.dumps(
                    {
                        "query": {"origins": ["PVG"], "destinations": ["GVA", "LGW"], "departure_date": "2027-02-06", "max_stops": 0, "adults": 1, "cabin": "ECONOMY"},
                        "itineraries": [mu_base, lgw_0206],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_st_bad = root / "w_st_bad.json"
            w_st_bad.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_st_bad",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-06"],
                            "checked_units": ["gf:b10:2027-02-06"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-06", "total_cards": 40, "card_counts_by_hub": {"GVA": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {"id": "st-true-base-hit", "origin": "PVG", "destination": "GVA", "departure": "2027-02-06T00:50:00", "arrival": "2027-02-06T06:50:00", "self_transfer": True, "flights": ["MU217"], "currency": "CNY", "price_orig": 2050, "purchase_structure": "DIY2"},
                            {"id": "st-true-no-base", "origin": "PVG", "destination": "GVA", "departure": "2027-02-06T00:50:00", "arrival": "2027-02-06T06:50:00", "self_transfer": True, "flights": ["MU999"], "currency": "CNY", "price_orig": 2050, "purchase_structure": "DIY2"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            for flgs in [["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"], ["--require-wave-audit", "--strict-wave-gate"]]:
                p_stb = _run_merge(bf_st0, [w_st_bad], root / "m_st_bad.json", flgs)
                self.assertEqual(p_stb.returncode, 2, p_stb.stdout + p_stb.stderr)
                sw_stb = json.loads(p_stb.stdout)["schema_warnings"]
                self.assertIn("st-true-base-hit:MISSING_SEGMENT_TIMESTAMPS", sw_stb)
                self.assertIn("st-true-no-base:MISSING_SEGMENT_TIMESTAMPS", sw_stb)
            psl_stb = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_st0), "--extra", str(w_st_bad), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_stb.returncode, 0, psl_stb.stdout + psl_stb.stderr)
            self.assertEqual([r["hub"] for r in (json.loads(psl_stb.stdout).get("trip_com_schedule") or [])], ["LGW"])

    def test_10_round5_astra_adversarial_regressions(self) -> None:
        """Round 5 Astra adversarial regressions (all 3 P1 findings):
        - R5-P1-1: UTC/offset base templates align seamlessly with UTC, +08:00 offset, and midnight-crossing local shorthands across merge-quotes & plan-trip-shortlist.
        - R5-P1-2: Template-inferred self_transfer on a same-ticket junction (LHR 90m) is cleared when target DIY2 has authoritative segment_indices ([0,1],[2,3]).
        - R5-P1-3: Per-ticket explicit baggage_recheck_airports=['LHR'] on outbound tk1 stays strictly scoped to junctions touching tk1 (never smears onto tk0's inbound LHR 90m).
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev = root / "ev_r5.png"
            ev.write_bytes(_PNG_1X1)
            fx_snap = {"CNY": fx_eng.cny_identity_rate()}

            # --- R5-P1-1: UTC base templates + UTC / +08:00 / midnight-crossing local shorthand ---
            ey_utc_tmpl = {
                "itinerary_id": "base-ey-utc",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-04T15:30:00Z", "arr_local": "2027-02-05T01:30:00Z"},
                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-05T03:15:00Z", "arr_local": "2027-02-05T10:30:00Z"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4800}],
            }
            ey_utc_midnight_tmpl = {
                "itinerary_id": "base-ey-utc-midnight",
                "purchase_structure": "SINGLE",
                "legs": [
                    {
                        "leg_id": "out",
                        "segments": [
                            {"operating_flight_no": "EY869", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-04T17:30:00Z", "arr_local": "2027-02-05T03:30:00Z"},
                            {"operating_flight_no": "EY59", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "2027-02-05T05:15:00Z", "arr_local": "2027-02-05T12:30:00Z"},
                        ],
                    }
                ],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4900}],
            }
            lgw_0205 = {
                "itinerary_id": "base-lgw-0205",
                "purchase_structure": "SINGLE",
                "legs": [{"leg_id": "out", "segments": [{"operating_flight_no": "CA847", "dep_iata": "PVG", "arr_iata": "LGW", "dep_local": "2027-02-05T01:30:00", "arr_local": "2027-02-05T07:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3900}],
            }
            bf_utc = root / "base_utc.json"
            bf_utc.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-04",
                            "departure_date_end": "2027-02-05",
                            "depart_after_local": "2027-02-04T23:00:00",
                            "depart_after_tz": "Asia/Shanghai",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [ey_utc_tmpl, ey_utc_midnight_tmpl, lgw_0205],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            for tag_u, fnos_u, dep_u, arr_u in [
                ("utc_vs_utc", ["EY867", "EY57"], "2027-02-04T15:30:00Z", "2027-02-05T10:30:00Z"),
                ("utc_vs_offset", ["EY867", "EY57"], "2027-02-04T23:30:00+08:00", "2027-02-05T11:30:00+01:00"),
                ("utc_midnight_vs_local", ["EY869", "EY59"], "2027-02-05T01:30:00", "2027-02-05T13:30:00"),
            ]:
                w_u = root / f"w_{tag_u}.json"
                w_u.write_text(
                    json.dumps(
                        {
                            "wave_audit": {
                                "wave_id": f"w_{tag_u}",
                                "phase": "GF_L1",
                                "planned_units": ["gf:b10:2027-02-04"],
                                "checked_units": ["gf:b10:2027-02-04"],
                                "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-04", "total_cards": 40, "card_counts_by_hub": {"BRU": 40}}],
                                "multi_day_window_complete": True,
                            },
                            "itineraries": [
                                {
                                    "id": f"gf-bru-{tag_u}",
                                    "origin": "PVG",
                                    "destination": "BRU",
                                    "departure": dep_u,
                                    "arrival": arr_u,
                                    "flights": fnos_u,
                                    "currency": "CNY",
                                    "price_orig": 2762,
                                    "purchase_structure": "SINGLE",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                out_u = root / f"m_{tag_u}.json"
                p_u = _run_merge(bf_utc, [w_u], out_u, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
                self.assertEqual(p_u.returncode, 0, f"{tag_u}: {p_u.stdout}\n{p_u.stderr}")
                su = json.loads(p_u.stdout)
                self.assertFalse(any("ALIGNMENT_CONFLICT_PROTECTED_SEGMENT" in w for w in su["alignment_warnings"]), su["alignment_warnings"])
                u_ids = [x["itinerary_id"] for x in json.loads(out_u.read_text(encoding="utf-8"))["itineraries"]]
                self.assertIn(f"gf-bru-{tag_u}", u_ids, tag_u)
                psl_u = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_utc), "--extra", str(w_u), "--max-hubs", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(psl_u.returncode, 0, psl_u.stdout + psl_u.stderr)
                sl_u_obj = json.loads(psl_u.stdout)
                sched_u = sl_u_obj.get("trip_com_schedule") or []
                self.assertEqual([r["hub"] for r in sched_u], ["BRU"], tag_u)
                if tag_u == "utc_midnight_vs_local":
                    # R6-P1-2: PVG 2027-02-04T17:30Z is Shanghai local 2027-02-05 01:30 -> best_date & Trip.com ddate MUST be 2027-02-05!
                    self.assertEqual(sched_u[0].get("best_date"), "2027-02-05", sched_u[0])
                    self.assertIn("ddate=2027-02-05", str(sched_u[0].get("trip_com_url") or ""), sched_u[0])

            # R6-P1-2 single-day 2027-02-05 window check on UTC midnight-crossing template (2027-02-04T17:30:00Z -> local 2027-02-05!)
            bf_utc_0205 = root / "base_utc_0205_only.json"
            bf_utc_0205.write_text(
                json.dumps(
                    {
                        "query": {
                            "origins": ["PVG"],
                            "destinations": ["BRU", "LGW"],
                            "departure_date": "2027-02-05",
                            "max_stops": 1,
                            "adults": 1,
                            "cabin": "ECONOMY",
                        },
                        "itineraries": [ey_utc_midnight_tmpl, lgw_0205],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            psl_0205 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(CLI_PATH), "plan-trip-shortlist", "--base", str(bf_utc_0205), "--extra", str(root / "w_utc_midnight_vs_local.json"), "--max-hubs", "1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(psl_0205.returncode, 0, psl_0205.stdout + psl_0205.stderr)
            sched_0205 = json.loads(psl_0205.stdout).get("trip_com_schedule") or []
            self.assertEqual([r["hub"] for r in sched_0205], ["BRU"], sched_0205)
            self.assertEqual(sched_0205[0].get("best_date"), "2027-02-05", sched_0205[0])
            self.assertIn("ddate=2027-02-05", str(sched_0205[0].get("trip_com_url") or ""), sched_0205[0])

            # R6-P1-1: Case 2 partial-segment UTC alignment (EY867+EY57 with AUH timestamps omitted aligns cleanly from UTC template!)
            w_part_utc = root / "w_part_utc.json"
            w_part_utc.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_part_utc",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-04"],
                            "checked_units": ["gf:b10:2027-02-04"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-04", "total_cards": 40, "card_counts_by_hub": {"BRU": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "gf-bru-partial-utc-segs",
                                "purchase_structure": "SINGLE",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-04T15:30:00Z", "arr_local": ""},
                                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "", "arr_local": "2027-02-05T10:30:00Z"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 2762}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_part_utc = root / "m_part_utc.json"
            p_part_utc = _run_merge(bf_utc, [w_part_utc], out_part_utc, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_part_utc.returncode, 0, p_part_utc.stdout + p_part_utc.stderr)
            sp_utc = json.loads(p_part_utc.stdout)
            self.assertFalse(any("ALIGNMENT_CONFLICT_PROTECTED_SEGMENT" in w for w in sp_utc["alignment_warnings"]), sp_utc["alignment_warnings"])
            pu_it = [x for x in json.loads(out_part_utc.read_text(encoding="utf-8"))["itineraries"] if x["itinerary_id"] == "gf-bru-partial-utc-segs"][0]
            self.assertEqual(pu_it["legs"][0]["segments"][0]["arr_local"], "2027-02-05T01:30:00Z")
            self.assertEqual(pu_it["legs"][0]["segments"][1]["dep_local"], "2027-02-05T03:15:00Z")

            # R7-P1-1: Mixed partial-segment UTC alignment where dep_iata/arr_iata live on top-level or intermediate AUH airport is omitted!
            w_part_mix = root / "w_part_utc_mix.json"
            w_part_mix.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_part_utc_mix",
                            "phase": "GF_L1",
                            "planned_units": ["gf:b10:2027-02-04"],
                            "checked_units": ["gf:b10:2027-02-04"],
                            "gf_batch_card_counts": [{"batch_id": "b10", "date": "2027-02-04", "total_cards": 40, "card_counts_by_hub": {"BRU": 40}}],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "gf-bru-part-top-dep",
                                "purchase_structure": "SINGLE",
                                "dep_iata": "PVG",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "EY867", "arr_iata": "AUH", "dep_local": "2027-02-04T15:30:00Z", "arr_local": ""},
                                            {"operating_flight_no": "EY57", "dep_iata": "AUH", "arr_iata": "BRU", "dep_local": "", "arr_local": "2027-02-05T10:30:00Z"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 2762}],
                            },
                            {
                                "itinerary_id": "gf-bru-part-top-arr-missing-auh",
                                "purchase_structure": "SINGLE",
                                "arr_iata": "BRU",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "dep_local": "2027-02-04T15:30:00Z", "arr_local": "2027-02-05T01:30:00Z"},
                                            {"operating_flight_no": "EY57", "dep_local": "", "arr_local": "2027-02-05T10:30:00Z"},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Google Flights", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 2762}],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_part_mix = root / "m_part_utc_mix.json"
            p_part_mix = _run_merge(bf_utc, [w_part_mix], out_part_mix, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_part_mix.returncode, 0, p_part_mix.stdout + p_part_mix.stderr)
            pm_by_id = {x["itinerary_id"]: x for x in json.loads(out_part_mix.read_text(encoding="utf-8"))["itineraries"]}
            self.assertEqual(pm_by_id["gf-bru-part-top-dep"]["legs"][0]["segments"][0]["dep_iata"], "PVG")
            self.assertEqual(pm_by_id["gf-bru-part-top-dep"]["legs"][0]["segments"][1]["dep_local"], "2027-02-05T03:15:00Z")
            self.assertEqual(pm_by_id["gf-bru-part-top-arr-missing-auh"]["legs"][0]["segments"][1]["dep_iata"], "AUH")
            self.assertEqual(pm_by_id["gf-bru-part-top-arr-missing-auh"]["legs"][0]["segments"][1]["arr_iata"], "BRU")
            self.assertEqual(pm_by_id["gf-bru-part-top-arr-missing-auh"]["legs"][0]["segments"][1]["dep_local"], "2027-02-05T03:15:00Z")

            # --- R5-P1-2: Template-inherited self_transfer on same-ticket LHR 90m cleared for authoritative DIY2 ---
            base_kiwi_st = root / "base_kiwi_st.json"
            base_kiwi_st.write_text(
                json.dumps(
                    {
                        "query": {"origins": ["PVG"], "destinations": ["DUB"], "departure_date": "2027-02-07"},
                        "itineraries": [
                            {
                                "itinerary_id": "kiwi-tmpl-carrier-change-lhr",
                                "purchase_structure": "DIY2",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "AF117", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "KL1300", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T18:00:00", "arr_local": "2027-02-07T21:30:00", "self_transfer": True},
                                            {"operating_flight_no": "BA465", "dep_iata": "MAD", "arr_iata": "STN", "dep_local": "2027-02-08T06:25:00", "arr_local": "2027-02-08T07:55:00", "self_transfer": True},
                                            {"operating_flight_no": "EI830", "dep_iata": "STN", "arr_iata": "DUB", "dep_local": "2027-02-08T09:25:00", "arr_local": "2027-02-08T10:45:00", "self_transfer": True},
                                        ],
                                    }
                                ],
                                "tickets": [{"seller": "Kiwi.com", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 5000}],
                            }
                        ],
                        "coverage": [],
                    }
                ),
                encoding="utf-8",
            )
            w_st_cl = root / "w_st_cl.json"
            w_st_cl.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_st_cl",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "diy2-sh-auth-clears-tmpl-st",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "origin": "PVG",
                                "destination": "DUB",
                                "departure": "2027-02-07T11:00:00",
                                "arrival": "2027-02-08T10:45:00",
                                "flights": ["AF117", "KL1300", "BA465", "EI830"],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "Air France", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2000, "requested_baggage_included": True, "segment_indices": [0, 1], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 500, "requested_baggage_included": True, "segment_indices": [2, 3], "evidence_path": str(ev)},
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_st_cl = root / "m_st_cl.json"
            p_st_cl = _run_merge(base_kiwi_st, [w_st_cl], out_st_cl, ["--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_st_cl.returncode, 0, p_st_cl.stdout + p_st_cl.stderr)
            st_cl_it = [x for x in json.loads(out_st_cl.read_text(encoding="utf-8"))["itineraries"] if x["itinerary_id"] == "diy2-sh-auth-clears-tmpl-st"][0]
            st_cl_segs = st_cl_it["legs"][0]["segments"]
            self.assertFalse(bool(st_cl_segs[1].get("self_transfer")))
            self.assertTrue(bool(st_cl_segs[2].get("self_transfer")))
            self.assertFalse(bool(st_cl_segs[3].get("self_transfer")))
            self.assertFalse(bool(st_cl_segs[0].get("baggage_recheck_required")))
            self.assertTrue(bool(st_cl_segs[1].get("baggage_recheck_required")))
            self.assertFalse(bool(st_cl_segs[2].get("baggage_recheck_required")))
            cfg_dub_bag = {
                "trip_type": "ONE_WAY",
                "baggage": "CHECKED_1",
                "legs": [{"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"}],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            ev_st_cl = re_eng.evaluate_itinerary(st_cl_it, cfg_dub_bag, fx_snap)
            self.assertTrue(ev_st_cl["eligible"], ev_st_cl["elimination_reasons"])
            top_st_cl, _ = re_eng.rank_itineraries([ev_st_cl], cfg_dub_bag)
            self.assertEqual(top_st_cl[0].get("l3_baggage_recheck_airports"), ["MAD"])

            # --- R5-P1-3: Per-ticket baggage_recheck_airports=['LHR'] on tk1 MUST NOT smear onto tk0's inbound LHR 90m ---
            base_rt = root / "base_rt_r5.json"
            base_rt.write_text(json.dumps({"query": {"origins": ["PVG"], "destinations": ["DUB"], "departure_date": "2027-02-07", "return_date": "2027-02-15"}, "itineraries": [], "coverage": []}), encoding="utf-8")
            w_rt_tkap = root / "w_rt_tkap.json"
            w_rt_tkap.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "w_rt_tkap",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-DUB-RT:2027-02-07"],
                            "checked_units": ["l3:PVG-DUB-RT:2027-02-07"],
                            "multi_day_window_complete": True,
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "rt-tk1-explicit-lhr-no-inbound-smear",
                                "purchase_structure": "DIY2",
                                "self_transfer": True,
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "BA168", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-07T11:00:00", "arr_local": "2027-02-07T16:30:00"},
                                            {"operating_flight_no": "FR202", "dep_iata": "LHR", "arr_iata": "DUB", "dep_local": "2027-02-07T21:00:00", "arr_local": "2027-02-07T22:20:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "in",
                                        "segments": [
                                            {"operating_flight_no": "BA831", "dep_iata": "DUB", "arr_iata": "LHR", "dep_local": "2027-02-15T10:00:00", "arr_local": "2027-02-15T11:20:00"},
                                            {"operating_flight_no": "BA169", "dep_iata": "LHR", "arr_iata": "PVG", "dep_local": "2027-02-15T12:50:00", "arr_local": "2027-02-16T08:00:00"},
                                        ],
                                    },
                                ],
                                "tickets": [
                                    {"ticket_no": 1, "seller": "British Airways", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2200, "requested_baggage_included": True, "segment_indices": [0, 2, 3], "evidence_path": str(ev)},
                                    {"ticket_no": 2, "seller": "Ryanair", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 300, "requested_baggage_included": True, "baggage_recheck_required": True, "baggage_recheck_airports": ["LHR"], "segment_indices": [1], "evidence_path": str(ev)},
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_rt_tkap = root / "m_rt_tkap.json"
            p_rt_tkap = _run_merge(base_rt, [w_rt_tkap], out_rt_tkap, ["--require-wave-audit", "--strict-wave-gate"])
            self.assertEqual(p_rt_tkap.returncode, 0, p_rt_tkap.stdout + p_rt_tkap.stderr)
            rt_tkap_it = json.loads(out_rt_tkap.read_text(encoding="utf-8"))["itineraries"][0]
            self.assertTrue(bool(rt_tkap_it["legs"][0]["segments"][0].get("baggage_recheck_required")))
            self.assertFalse(bool(rt_tkap_it["legs"][1]["segments"][0].get("baggage_recheck_required")))
            cfg_rt_dub = {
                "trip_type": "ROUND_TRIP",
                "baggage": "CHECKED_1",
                "legs": [
                    {"leg_id": "out", "origins": ["PVG"], "destinations": ["DUB"], "depart_after_local": "2027-02-07T00:00", "depart_before_local": "2027-02-07T23:59", "depart_tz": "Asia/Shanghai"},
                    {"leg_id": "in", "origins": ["DUB"], "destinations": ["PVG"], "depart_after_local": "2027-02-15T00:00", "depart_before_local": "2027-02-15T23:59", "depart_tz": "Europe/Dublin"},
                ],
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passports": ["CN"], "held": ["SCHENGEN", "UK", "IE"]},
            }
            ev_rt_tkap = re_eng.evaluate_itinerary(rt_tkap_it, cfg_rt_dub, fx_snap)
            self.assertTrue(ev_rt_tkap["eligible"], ev_rt_tkap["elimination_reasons"])
            top_rt_tkap, _ = re_eng.rank_itineraries([ev_rt_tkap], cfg_rt_dub)
            self.assertEqual(top_rt_tkap[0].get("l3_baggage_recheck_airports"), ["LHR"])


if __name__ == "__main__":
    unittest.main()
