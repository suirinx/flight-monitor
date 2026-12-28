from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
REPO_ROOT = SKILL_DIR.parents[2]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ranking_engine as rke  # noqa: E402
import search_engine as se  # noqa: E402


def _make_base_payload(dep_date: str = "2027-02-06") -> dict:
    return {
        "run_utc": "2026-12-29T00:00:00Z",
        "search_mode": "hybrid",
        "query": {
            "origins": ["PVG", "SHA"],
            "destinations": ["LHR", "MAD", "BCN", "VCE", "BEG", "OSL", "TSF"],
            "departure_date": "2027-02-04",
            "departure_date_end": "2027-02-07",
            "return_date": None,
            "cabin": "ECONOMY",
            "adults": 1,
            "currency": "CNY",
        },
        "itineraries": [],
        "coverage": [],
        "raw_search_records": [],
    }


class TestV122SpeedupAndCompat(unittest.TestCase):
    def test_01_nested_segment_aliases_and_self_transfer_aliases(self) -> None:
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_p.write_text(json.dumps(_make_base_payload(), ensure_ascii=False), encoding="utf-8")

            wave_p = root / "wave_01_trip.json"
            wave_p.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_trip",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:BCN:2027-02-06", "trip:MAD:2027-02-07"],
                            "checked_units": ["trip:BCN:2027-02-06", "trip:MAD:2027-02-07"],
                            "blocked_or_failed_units": [],
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "trip-bcn-diy2-alias",
                                "purchase_structure": "OTA_SELF_TRANSFER",
                                "self_transfer_after_segment_indices": [1],
                                "legs": [
                                    {
                                        "segments": [
                                            {
                                                "flight_number": "HU 7842",
                                                "dep_airport": "PVG",
                                                "arr_airport": "XIY",
                                                "departure_local": "2027-02-06T18:55",
                                                "arrival_local": "2027-02-06T21:50",
                                            },
                                            {
                                                "flight_number": "GS 7987",
                                                "origin": "XIY",
                                                "destination": "LHR",
                                                "dep_time": "2027-02-07T16:05",
                                                "arr_time": "2027-02-07T19:40",
                                            },
                                            {
                                                "flight_number": "W9 5361",
                                                "origin_iata": "LTN",
                                                "dest_iata": "BCN",
                                                "dep_local": "2027-02-08T06:00",
                                                "arr_local": "2027-02-08T09:05",
                                            },
                                        ]
                                    }
                                ],
                                "tickets": [
                                    {
                                        "seller": "Trip.com",
                                        "seller_type": "OTA",
                                        "verification_tier": "DISCOVERED",
                                        "currency": "CNY",
                                        "price_orig": 2372,
                                        "checked_baggage_included": False,
                                        "booking_url": "https://www.trip.com/flights/showfarefirst?dcity=sha&acity=bcn&ddate=2027-02-06",
                                    }
                                ],
                            },
                            {
                                "itinerary_id": "trip-mad-self-transfer-alias",
                                "purchase_structure": "SELF_TRANSFER",
                                "legs": [
                                    {
                                        "segments": [
                                            {
                                                "operating_flight_no": "CX327",
                                                "dep_iata": "SHA",
                                                "arr_iata": "HKG",
                                                "dep_local": "2027-02-07T22:30",
                                                "arr_local": "2027-02-08T01:10",
                                            },
                                            {
                                                "operating_flight_no": "CX297",
                                                "dep_iata": "HKG",
                                                "arr_iata": "MAD",
                                                "dep_local": "2027-02-08T12:40",
                                                "arr_local": "2027-02-08T20:30",
                                            },
                                        ]
                                    }
                                ],
                                "tickets": [
                                    {
                                        "seller": "Trip.com",
                                        "seller_type": "OTA",
                                        "verification_tier": "DISCOVERED",
                                        "currency": "CNY",
                                        "price_orig": 2322,
                                        "checked_baggage_included": True,
                                        "booking_url": "https://www.trip.com/flights/showfarefirst?dcity=sha&acity=mad&ddate=2027-02-07",
                                    }
                                ],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            out_p = root / "merged.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    str(cli_path),
                    "merge-quotes",
                    "--base",
                    str(base_p),
                    "--extra",
                    str(wave_p),
                    "--require-wave-audit",
                    "--strict-wave-gate",
                    "--output",
                    str(out_p),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertGreaterEqual(summary["aliases_normalized"], 5)
            self.assertNotIn("AMBIGUOUS_SELF_TRANSFER_BOUNDARY", "\n".join(summary["schema_warnings"]))

            merged = json.loads(out_p.read_text(encoding="utf-8"))
            by_id = {it["itinerary_id"]: it for it in merged["itineraries"]}
            bcn_it = by_id["trip-bcn-diy2-alias"]
            self.assertEqual(bcn_it["purchase_structure"], "DIY2")
            self.assertTrue(bcn_it["self_transfer"])
            segs = bcn_it["legs"][0]["segments"]
            self.assertEqual([s["operating_flight_no"] for s in segs], ["HU7842", "GS7987", "W95361"])
            self.assertEqual([(s["dep_iata"], s["arr_iata"]) for s in segs], [("PVG", "XIY"), ("XIY", "LHR"), ("LTN", "BCN")])
            self.assertEqual(segs[0]["dep_local"], "2027-02-06T18:55:00")
            self.assertEqual(segs[1]["dep_local"], "2027-02-07T16:05:00")
            # XIY (seg 1) MUST stay single-ticket transfer; ONLY LHR->LTN (seg 2) is self_transfer=True!
            self.assertIsNot(segs[1].get("self_transfer"), True)
            self.assertIs(segs[2].get("self_transfer"), True)

            mad_it = by_id["trip-mad-self-transfer-alias"]
            self.assertEqual(mad_it["purchase_structure"], "DIY2")
            self.assertTrue(mad_it["self_transfer"])

    def test_02_l3_multi_seller_and_gf_solo_followup_capacity_hygiene(self) -> None:
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_img = root / "proof.png"
            ev_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            base_p = root / "base.json"
            base_p.write_text(json.dumps(_make_base_payload(), ensure_ascii=False), encoding="utf-8")

            # Wave 1: L3 wave with 2 physical itineraries, EACH verified across 2 competing sellers (4 BOOKING_CHECKED tickets after auto-split -> MUST NOT trigger L3_WAVE_CAPACITY_EXCEEDED!)
            w_l3_ok = root / "wave_01_l3.json"
            w_l3_ok.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_01_l3",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:PVG-MAD:2027-02-07:EY", "l3:SHA-MAD:2027-02-07:CX"],
                            "checked_units": ["l3:PVG-MAD:2027-02-07:EY", "l3:SHA-MAD:2027-02-07:CX"],
                            "blocked_or_failed_units": [],
                            "l3_evidence_verified": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "purchase_structure": "SINGLE",
                                "self_transfer": False,
                                "legs": [
                                    {
                                        "segments": [
                                            {"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-07T18:15", "arr_local": "2027-02-08T00:30"},
                                            {"operating_flight_no": "EY103", "dep_iata": "AUH", "arr_iata": "MAD", "dep_local": "2027-02-08T14:05", "arr_local": "2027-02-08T19:05"},
                                        ]
                                    }
                                ],
                                "tickets": [
                                    {"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2442, "evidence_path": str(ev_img), "booking_url": "https://kiwi.com/u/1"},
                                    {"seller": "Etihad Airways", "seller_type": "AIRLINE_DIRECT", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 4572, "evidence_path": str(ev_img), "booking_url": "https://www.etihad.com/"},
                                ],
                            },
                            {
                                "purchase_structure": "SINGLE",
                                "self_transfer": False,
                                "legs": [
                                    {
                                        "segments": [
                                            {"operating_flight_no": "CX327", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T22:30", "arr_local": "2027-02-08T01:10"},
                                            {"operating_flight_no": "CX297", "dep_iata": "HKG", "arr_iata": "MAD", "dep_local": "2027-02-08T12:40", "arr_local": "2027-02-08T20:30"},
                                        ]
                                    }
                                ],
                                "tickets": [
                                    {"seller": "Cathay Pacific", "seller_type": "AIRLINE_DIRECT", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2277, "evidence_path": str(ev_img), "booking_url": "https://www.cathaypacific.com/"},
                                    {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2322, "evidence_path": str(ev_img), "booking_url": "https://www.trip.com/"},
                                ],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Wave 2: GF_FOLLOWUP with 4 solo 1-hub pages -> MUST NOT emit false WAVE_CAPACITY_EXCEEDED!
            w_gf_solo = root / "wave_09b_gf.json"
            w_gf_solo.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_09b_gf",
                            "phase": "GF_FOLLOWUP",
                            "planned_units": [
                                "gf:solo_vce:2027-02-05",
                                "gf:solo_beg:2027-02-04",
                                "gf:solo_osl:2027-02-06",
                                "gf:solo_tsf:2027-02-04",
                            ],
                            "checked_units": [
                                "gf:solo_vce:2027-02-05",
                                "gf:solo_beg:2027-02-04",
                                "gf:solo_osl:2027-02-06",
                                "gf:solo_tsf:2027-02-04",
                            ],
                            "blocked_or_failed_units": [],
                            "gf_batch_card_counts": [
                                {"batch_id": "solo_vce", "batch_hubs": ["VCE"], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 230, "card_counts_by_hub": {"VCE": 230}},
                                {"batch_id": "solo_beg", "batch_hubs": ["BEG"], "date": "2027-02-04", "direction": "OUTBOUND", "total_cards": 269, "card_counts_by_hub": {"BEG": 269}},
                                {"batch_id": "solo_osl", "batch_hubs": ["OSL"], "date": "2027-02-06", "direction": "OUTBOUND", "total_cards": 300, "card_counts_by_hub": {"OSL": 300}},
                                {"batch_id": "solo_tsf", "batch_hubs": ["TSF"], "date": "2027-02-04", "direction": "OUTBOUND", "total_cards": 0, "card_counts_by_hub": {"TSF": 0}, "no_flights_confirmed": True},
                            ],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            out_ok = root / "merged_ok.json"
            p_ok = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_p), "--extra", str(w_l3_ok), "--extra", str(w_gf_solo),
                    "--require-wave-audit", "--strict-wave-gate", "--output", str(out_ok),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            was_ok = json.loads(p_ok.stdout)["wave_audit_summary"]
            self.assertEqual(was_ok["gate_status"], "PASS")
            self.assertEqual(was_ok["hygiene_warnings"], [])

            # Negative guard: 7 solo follow-up pages MUST still trigger WAVE_CAPACITY_EXCEEDED(>6)
            w_gf_solo7 = root / "wave_solo7.json"
            solo7_hubs = ["VCE", "BEG", "OSL", "TSF", "SOF", "ORY", "CRL"]
            w_gf_solo7.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_solo7",
                            "phase": "GF_FOLLOWUP",
                            "planned_units": [f"gf:solo_{h.lower()}:2027-02-05" for h in solo7_hubs],
                            "checked_units": [f"gf:solo_{h.lower()}:2027-02-05" for h in solo7_hubs],
                            "blocked_or_failed_units": [],
                            "gf_batch_card_counts": [
                                {"batch_id": f"solo_{h.lower()}", "batch_hubs": [h], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 50, "card_counts_by_hub": {h: 50}}
                                for h in solo7_hubs
                            ],
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            p_s7 = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes",
                    "--base", str(base_p), "--extra", str(w_gf_solo7),
                    "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "merged_s7.json"),
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p_s7.returncode, 0, p_s7.stdout + p_s7.stderr)
            self.assertIn("WAVE_CAPACITY_EXCEEDED(wave_solo7:gf_batches=7>6)", json.loads(p_s7.stdout)["wave_audit_summary"]["hygiene_warnings"])

    def test_03_v122_protocol_and_docs_parity(self) -> None:
        proto = se._build_short_wave_session_protocol(is_multi_day=True)
        self.assertEqual(proto.get("subagent_model_policy"), "STRICT_INHERIT_MAIN_MODEL")
        self.assertEqual(proto.get("compact_return_body_max_kb"), 22)
        self.assertTrue(proto.get("stage2_0_dom_selector_probe_once_per_task"))
        self.assertEqual(proto.get("dom_recipe_artifact"), "dom_recipe.json")
        self.assertEqual(proto.get("gf_card_expansion_policy"), "FULL_300_CARD_COUNT_PLUS_4_MANDATORY_CLASSES")
        self.assertEqual(len(proto.get("gf_four_mandatory_expansion_classes") or []), 4)

        bvp = se.build_browser_verification_plan(
            origins=["PVG", "SHA"], destinations=["MAD", "LHR"],
            departure_date="2027-02-05", return_date=None,
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        rules = bvp["browser_execution_rules"]
        self.assertEqual(rules.get("primary_browser_driver"), "external_chrome_devtools")
        self.assertTrue(rules.get("forbid_webview_browser_fallback"))
        self.assertTrue(rules.get("pause_on_chrome_devtools_unavailable"))
        self.assertIn("HARD PAUSE", bvp["preflight_gate"])
        self.assertIn("dom_recipe.json", bvp["preflight_gate"])

        for rel, tokens in [
            ("AGENTS.md", ("v1.2.2", "chrome_devtools", "dom_recipe.json", 'Model: "inherit"', "<22 KB")),
            (".agents/skills/flight-monitor/SKILL.md", ("v1.2.2", "chrome_devtools", "dom_recipe.json", 'Model: "inherit"', "四类必展开")),
            (".agents/skills/flight-monitor/references/workflow-reference.md", ("v1.2.2", "dom_recipe.json", "li.pIav2d", 'Model: "inherit"', "self_transfer_after_segment_indices")),
            ("docs/机票比价监控规则_Antigravity版_v1.0.md", ("chrome_devtools", "dom_recipe.json", 'Model: "inherit"', "EXTERNAL_CHROME_DEVTOOLS")),
            ("docs/workflow-spec.en.md", ("v1.2.2", "chrome_devtools", "dom_recipe.json", "HARD PAUSE", "4 mandatory classes")),
        ]:
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for tok in tokens:
                self.assertIn(tok, txt, f"Missing {tok!r} in {rel}")

        # P1-03 & P2-01 guards: pure union of 4 mandatory classes (no artificial 5-6 cap or conditional restriction on class 4) + concrete DOM baselines + doctor output
        c4_joined = "\n".join(proto.get("gf_four_mandatory_expansion_classes") or [])
        self.assertNotIn("top 5-6", c4_joined.lower())
        self.assertNotIn("all three above carry", c4_joined.lower())
        self.assertIn("no artificial carrier cap", c4_joined.lower())
        self.assertIn("unconditional union with classes 1-3", c4_joined.lower())
        baselines = proto.get("dom_selector_baselines") or {}
        self.assertIn("li.pIav2d", json.dumps(baselines.get("google_flights") or {}))
        self.assertIn(".result-item.J_FlightItem", json.dumps(baselines.get("trip_com") or {}))

        # normalize_segment_aliases handles all 6 new v1.2.2 aliases
        norm_seg = se.normalize_segment_aliases(
            {
                "flight_number": "HU 7842",
                "origin_iata": "PVG",
                "destination_iata": "XIY",
                "departure_local": "2027-02-06T18:55",
                "arrival_local": "2027-02-06T21:50",
            }
        )
        self.assertEqual(norm_seg["operating_flight_no"], "HU7842")
        self.assertEqual(norm_seg["dep_iata"], "PVG")
        self.assertEqual(norm_seg["arr_iata"], "XIY")
        self.assertEqual(norm_seg["dep_local"], "2027-02-06T18:55")
        self.assertEqual(norm_seg["arr_local"], "2027-02-06T21:50")

        # cmd_doctor reflects external Chrome policy (no stale BUILTIN_BROWSER)
        p_doc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "flight_cli.py"), "doctor"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p_doc.returncode, 0, p_doc.stdout + p_doc.stderr)
        doc_out = json.loads(p_doc.stdout)
        self.assertEqual(doc_out.get("browser_policy"), "EXTERNAL_CHROME_DEVTOOLS_ONLY_FLIGHT_MONITOR")
        self.assertEqual(doc_out.get("recommended_browser_driver"), "EXTERNAL_CHROME_DEVTOOLS")

    def test_04_p1_01_rt_self_transfer_isolation_and_invalid_indices(self) -> None:
        """P1-01: RT leg0:[1] + leg1:[] + baggage_recheck_required must NEVER smear HKG on leg1; multi-leg top-level index, conflict promotion & invalid index warnings."""
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_p = root / "base.json"
            base_payload = _make_base_payload()
            base_payload["query"]["return_date"] = "2027-02-14"
            base_p.write_text(json.dumps(base_payload, ensure_ascii=False), encoding="utf-8")

            wave_p = root / "wave_rt.json"
            wave_p.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_rt",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:MAD:2027-02-06"],
                            "checked_units": ["trip:MAD:2027-02-06"],
                            "blocked_or_failed_units": [],
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "rt-leg0-lhr-only",
                                "purchase_structure": "OTA_SELF_TRANSFER",
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "self_transfer_after_segment_indices": [1],
                                        "segments": [
                                            {"operating_flight_no": "HU7842", "dep_iata": "PVG", "arr_iata": "XIY", "dep_local": "2027-02-06T18:55", "arr_local": "2027-02-06T21:50"},
                                            {"operating_flight_no": "GS7987", "dep_iata": "XIY", "arr_iata": "LHR", "dep_local": "2027-02-07T02:00", "arr_local": "2027-02-07T05:30"},
                                            {"operating_flight_no": "BA458", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T10:30", "arr_local": "2027-02-07T14:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "ret",
                                        "self_transfer_after_segment_indices": [],
                                        "segments": [
                                            {"operating_flight_no": "CX320", "dep_iata": "MAD", "arr_iata": "HKG", "dep_local": "2027-02-14T11:00", "arr_local": "2027-02-15T06:30"},
                                            {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T08:00", "arr_local": "2027-02-15T10:30"},
                                        ],
                                    },
                                ],
                                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3200, "booking_url": "https://www.trip.com/1"}],
                            },
                            {
                                "itinerary_id": "rt-top-level-global-idx",
                                "purchase_structure": "DIY2",
                                "self_transfer": False,
                                "self_transfer_after_segment_indices": [1, 99, True],
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [
                                            {"operating_flight_no": "HU7842", "dep_iata": "PVG", "arr_iata": "XIY", "dep_local": "2027-02-06T18:55", "arr_local": "2027-02-06T21:50"},
                                            {"operating_flight_no": "GS7987", "dep_iata": "XIY", "arr_iata": "LHR", "dep_local": "2027-02-07T02:00", "arr_local": "2027-02-07T05:30"},
                                            {"operating_flight_no": "BA458", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T10:30", "arr_local": "2027-02-07T14:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "ret",
                                        "segments": [
                                            {"operating_flight_no": "CX320", "dep_iata": "MAD", "arr_iata": "HKG", "dep_local": "2027-02-14T11:00", "arr_local": "2027-02-15T06:30"},
                                            {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T08:00", "arr_local": "2027-02-15T10:30"},
                                        ],
                                    },
                                ],
                                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3300, "booking_url": "https://www.trip.com/2"}],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            out_p = root / "merged_rt.json"
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(wave_p), "--require-wave-audit", "--strict-wave-gate", "--output", str(out_p)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            summary = json.loads(proc.stdout)
            sw_joined = "\n".join(summary["schema_warnings"])
            self.assertIn("rt-top-level-global-idx:INVALID_SELF_TRANSFER_INDEX(99)", sw_joined)
            self.assertIn("rt-top-level-global-idx:INVALID_SELF_TRANSFER_INDEX(True)", sw_joined)
            self.assertIn("rt-top-level-global-idx:SELF_TRANSFER_FLAG_CONFLICT_PROMOTED_TRUE", sw_joined)

            by_id = {it["itinerary_id"]: it for it in json.loads(out_p.read_text(encoding="utf-8"))["itineraries"]}
            rt1 = by_id["rt-leg0-lhr-only"]
            self.assertTrue(rt1["self_transfer"])
            out1, ret1 = rt1["legs"][0]["segments"], rt1["legs"][1]["segments"]
            self.assertIsNot(out1[1].get("self_transfer"), True)
            self.assertIs(out1[2].get("self_transfer"), True)
            self.assertIs(out1[1].get("baggage_recheck_required"), True)
            self.assertIsNot(out1[0].get("baggage_recheck_required"), True)
            self.assertIsNot(ret1[1].get("self_transfer"), True)
            self.assertIsNot(ret1[0].get("baggage_recheck_required"), True)
            # Downstream ranking_engine window/transfer check: 90m HKG on leg1 MUST remain eligible!
            ok_rt1, reasons_rt1 = rke.validate_itinerary_windows(
                [out1, ret1],
                [
                    {"origins": ["PVG", "SHA"], "destinations": ["MAD"], "dep_start_local": "2027-02-04T00:00:00", "dep_end_local": "2027-02-07T23:59:59", "dep_tz": "Asia/Shanghai"},
                    {"origins": ["MAD"], "destinations": ["PVG", "SHA"], "dep_start_local": "2027-02-14T00:00:00", "dep_end_local": "2027-02-14T23:59:59", "dep_tz": "Europe/Madrid"},
                ],
            )
            self.assertTrue(ok_rt1, f"RT leg0:[1]/leg1:[] wrongly eliminated: {reasons_rt1}")

            rt2 = by_id["rt-top-level-global-idx"]
            self.assertTrue(rt2["self_transfer"])
            self.assertIs(rt2["legs"][0]["segments"][2].get("self_transfer"), True)
            self.assertIsNot(rt2["legs"][1]["segments"][1].get("self_transfer"), True)

    def test_05_p1_02_base_schedule_alignment_strips_base_self_transfer(self) -> None:
        """P1-02: Aligning a compact Trip.com quote with self_transfer_after_segment_indices:[1] against a Kiwi base that marked XIY self_transfer MUST strip XIY and keep ONLY LHR."""
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_payload = _make_base_payload()
            base_payload["itineraries"] = [
                {
                    "itinerary_id": "kiwi-bcn-base",
                    "purchase_structure": "DIY2",
                    "self_transfer": True,
                    "legs": [
                        {
                            "leg_id": "out",
                            "segments": [
                                {"operating_flight_no": "HU7842", "dep_iata": "PVG", "arr_iata": "XIY", "dep_local": "2027-02-06T18:55:00", "arr_local": "2027-02-06T21:50:00"},
                                {"operating_flight_no": "GS7987", "dep_iata": "XIY", "arr_iata": "LHR", "dep_local": "2027-02-06T23:20:00", "arr_local": "2027-02-07T03:00:00", "self_transfer": True},
                                {"operating_flight_no": "W95361", "dep_iata": "LTN", "arr_iata": "BCN", "dep_local": "2027-02-07T10:00:00", "arr_local": "2027-02-07T13:05:00", "self_transfer": True},
                            ],
                        }
                    ],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 2600, "booking_url": "https://kiwi.com/1"}],
                }
            ]
            base_p = root / "base.json"
            base_p.write_text(json.dumps(base_payload, ensure_ascii=False), encoding="utf-8")

            wave_p = root / "wave_compact_align.json"
            wave_p.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_compact_align",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:BCN:2027-02-06"],
                            "checked_units": ["trip:BCN:2027-02-06"],
                            "blocked_or_failed_units": [],
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "trip-bcn-compact",
                                "purchase_structure": "OTA_SELF_TRANSFER",
                                "self_transfer_after_segment_indices": [1],
                                "baggage_recheck_required": True,
                                "flights": ["HU7842", "GS7987", "W95361"],
                                "dep_date": "2027-02-06",
                                "origin": "PVG",
                                "destination": "BCN",
                                "seller": "Trip.com",
                                "currency": "CNY",
                                "price_orig": 2372,
                                "booking_url": "https://www.trip.com/bcn",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_p = root / "merged_align.json"
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(wave_p), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(out_p)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            by_id = {it["itinerary_id"]: it for it in json.loads(out_p.read_text(encoding="utf-8"))["itineraries"]}
            trip_it = by_id["trip-bcn-compact"]
            segs = trip_it["legs"][0]["segments"]
            self.assertEqual(len(segs), 3)
            # XIY (90m transfer) MUST NOT inherit Kiwi's self_transfer or baggage_recheck_required!
            self.assertIsNot(segs[1].get("self_transfer"), True)
            self.assertIsNot(segs[0].get("baggage_recheck_required"), True)
            # ONLY LHR->LTN (after seg 1) is self_transfer + baggage_recheck_required!
            self.assertIs(segs[2].get("self_transfer"), True)
            self.assertIs(segs[1].get("baggage_recheck_required"), True)
            # Downstream ranking_engine window/transfer check: 90m XIY single-ticket transfer MUST remain eligible!
            ok_bcn, reasons_bcn = rke.validate_itinerary_windows(
                [segs],
                [{"origins": ["PVG", "SHA"], "destinations": ["BCN"], "dep_start_local": "2027-02-04T00:00:00", "dep_end_local": "2027-02-07T23:59:59", "dep_tz": "Asia/Shanghai"}],
            )
            self.assertTrue(ok_bcn, f"Compact aligned BCN quote wrongly eliminated: {reasons_bcn}")

    def test_06_p2_02_gf_followup_page_cap_regular_gf_l1_and_l3_per_channel_units(self) -> None:
        """P2-02: GF_FOLLOWUP 4 hubs x 2 dates (=8 pages) warns; GF_L1 with 4 solo_* batches warns; L3 2 physical itineraries with 4 per-channel checked_units & EY0867==EY867 passes."""
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ev_img = root / "proof.png"
            ev_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            base_p = root / "base.json"
            base_p.write_text(json.dumps(_make_base_payload(), ensure_ascii=False), encoding="utf-8")

            # 1) GF_FOLLOWUP 4 hubs x 2 dates = 8 pages -> MUST warn (>6)
            w_f8 = root / "wave_f8.json"
            f8_recs = []
            f8_units = []
            for h in ("VCE", "BEG", "OSL", "TSF"):
                for d in ("2027-02-05", "2027-02-06"):
                    f8_units.append(f"gf:solo_{h.lower()}:{d}")
                    f8_recs.append({"batch_id": f"solo_{h.lower()}_{d}", "batch_hubs": [h], "date": d, "direction": "OUTBOUND", "total_cards": 40, "card_counts_by_hub": {h: 40}})
            w_f8.write_text(json.dumps({"wave_audit": {"wave_id": "wave_f8", "phase": "GF_FOLLOWUP", "planned_units": f8_units, "checked_units": f8_units, "blocked_or_failed_units": [], "gf_batch_card_counts": f8_recs, "multi_day_window_complete": True, "dynamic_leads": []}, "itineraries": []}, ensure_ascii=False), encoding="utf-8")

            # 2) Regular GF_L1 with 4 solo_* batches -> MUST warn (>3)
            w_l1_4 = root / "wave_l1_4.json"
            l1_recs = [{"batch_id": f"solo_{h.lower()}", "batch_hubs": [h], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 40, "card_counts_by_hub": {h: 40}} for h in ("VCE", "BEG", "OSL", "TSF")]
            l1_units = [f"gf:solo_{h.lower()}:2027-02-05" for h in ("VCE", "BEG", "OSL", "TSF")]
            w_l1_4.write_text(json.dumps({"wave_audit": {"wave_id": "wave_l1_4", "phase": "GF_L1", "planned_units": l1_units, "checked_units": l1_units, "blocked_or_failed_units": [], "gf_batch_card_counts": l1_recs, "multi_day_window_complete": True, "dynamic_leads": []}, "itineraries": []}, ensure_ascii=False), encoding="utf-8")

            # 3) L3 with 2 physical itineraries (EY0867 vs EY867 leading-zero dedup) and 4 per-channel checked_units -> MUST NOT warn!
            w_l3_4ch = root / "wave_l3_4ch.json"
            w_l3_4ch.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_l3_4ch",
                            "phase": "L3_CHECKOUT",
                            "planned_units": ["l3:EY:kiwi", "l3:EY:direct", "l3:CX:direct", "l3:CX:trip"],
                            "checked_units": ["l3:EY:kiwi", "l3:EY:direct", "l3:CX:direct", "l3:CX:trip"],
                            "blocked_or_failed_units": [],
                            "l3_evidence_verified": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {"itinerary_id": "ey-kiwi", "purchase_structure": "SINGLE", "legs": [{"segments": [{"operating_flight_no": "EY0867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-07T18:15", "arr_local": "2027-02-08T00:30"}]}], "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2442, "evidence_path": str(ev_img), "booking_url": "https://kiwi.com/1"}]},
                            {"itinerary_id": "ey-direct", "purchase_structure": "SINGLE", "legs": [{"segments": [{"operating_flight_no": "EY867", "dep_iata": "PVG", "arr_iata": "AUH", "dep_local": "2027-02-07T18:15", "arr_local": "2027-02-08T00:30"}]}], "tickets": [{"seller": "Etihad Airways", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 4572, "evidence_path": str(ev_img), "booking_url": "https://etihad.com/1"}]},
                            {"itinerary_id": "cx-direct", "purchase_structure": "SINGLE", "legs": [{"segments": [{"operating_flight_no": "CX327", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T22:30", "arr_local": "2027-02-08T01:10"}]}], "tickets": [{"seller": "Cathay Pacific", "seller_type": "DIRECT_AIRLINE", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2277, "evidence_path": str(ev_img), "booking_url": "https://cathaypacific.com/1"}]},
                            {"itinerary_id": "cx-trip", "purchase_structure": "SINGLE", "legs": [{"segments": [{"operating_flight_no": "CX0327", "dep_iata": "SHA", "arr_iata": "HKG", "dep_local": "2027-02-07T22:30", "arr_local": "2027-02-08T01:10"}]}], "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "BOOKING_CHECKED", "currency": "CNY", "price_orig": 2322, "evidence_path": str(ev_img), "booking_url": "https://trip.com/1"}]},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(w_f8), "--extra", str(w_l1_4), "--extra", str(w_l3_4ch), "--require-wave-audit", "--strict-wave-gate", "--output", str(root / "merged_p2.json")],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            hyg = json.loads(proc.stdout)["wave_audit_summary"]["hygiene_warnings"]
            self.assertIn("WAVE_CAPACITY_EXCEEDED(wave_f8:gf_batches=8>6)", hyg)
            self.assertIn("WAVE_CAPACITY_EXCEEDED(wave_l1_4:gf_batches=4>3)", hyg)
            self.assertFalse(any("wave_l3_4ch" in w for w in hyg), f"Unexpected L3 warning: {hyg}")

    def test_07_r2_astra_p1_deferred_global_index_alignment_and_remerge_idempotency(self) -> None:
        """Astra R2 P1: (1) defer top-level global self_transfer_after_segment_indices while an earlier leg awaits schedule alignment so HKG 90m is never smeared; (2) re-merging leg0:[1]+leg1-omitted output as --base remains 100% idempotent; verify with real evaluate_itinerary + rank_itineraries."""
        from decimal import Decimal
        cli_path = SCRIPTS_DIR / "flight_cli.py"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Case 1: Outbound PVG->MAD (MU709) empty segments aligned from Kiwi base; Return MAD->LHR(180m self-transfer)->HKG(90m through)->PVG; top-level global index [1] + baggage_recheck_required=True
            base_payload = _make_base_payload()
            base_payload["query"]["return_date"] = "2027-02-14"
            base_payload["itineraries"] = [
                {
                    "itinerary_id": "kiwi-rt-4500",
                    "purchase_structure": "DIY2",
                    "self_transfer": True,
                    "legs": [
                        {
                            "leg_id": "out",
                            "segments": [
                                {"airline": "MU", "operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-06T00:30:00", "arr_local": "2027-02-06T08:00:00"},
                            ],
                        },
                        {
                            "leg_id": "ret",
                            "segments": [
                                {"operating_flight_no": "BA459", "dep_iata": "MAD", "arr_iata": "LHR", "dep_local": "2027-02-14T10:00:00", "arr_local": "2027-02-14T11:30:00"},
                                {"operating_flight_no": "CX252", "dep_iata": "LHR", "arr_iata": "HKG", "dep_local": "2027-02-14T14:30:00", "arr_local": "2027-02-15T09:30:00", "self_transfer": True},
                                {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T11:00:00", "arr_local": "2027-02-15T13:30:00"},
                            ],
                        },
                    ],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 4500, "booking_url": "https://kiwi.com/rt"}],
                }
            ]
            base_p = root / "base_rt.json"
            base_p.write_text(json.dumps(base_payload, ensure_ascii=False), encoding="utf-8")

            wave_p = root / "wave_rt_align.json"
            wave_p.write_text(
                json.dumps(
                    {
                        "wave_audit": {
                            "wave_id": "wave_rt_align",
                            "phase": "TRIP_L1",
                            "planned_units": ["trip:MAD:2027-02-06"],
                            "checked_units": ["trip:MAD:2027-02-06"],
                            "blocked_or_failed_units": [],
                            "trip_filter_reset_confirmed": True,
                            "trip_standard_adult_confirmed": True,
                            "multi_day_window_complete": True,
                            "dynamic_leads": [],
                        },
                        "itineraries": [
                            {
                                "itinerary_id": "trip-rt-3200-compact-out",
                                "purchase_structure": "OTA_SELF_TRANSFER",
                                "self_transfer_after_segment_indices": [1],
                                "baggage_recheck_required": True,
                                "airline": "MU",
                                "origin": "PVG",
                                "destination": "MAD",
                                "dep_date": "2027-02-06",
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "segments": [],
                                    },
                                    {
                                        "leg_id": "ret",
                                        "segments": [
                                            {"operating_flight_no": "BA459", "dep_iata": "MAD", "arr_iata": "LHR", "dep_local": "2027-02-14T10:00:00", "arr_local": "2027-02-14T11:30:00"},
                                            {"operating_flight_no": "CX252", "dep_iata": "LHR", "arr_iata": "HKG", "dep_local": "2027-02-14T14:30:00", "arr_local": "2027-02-15T09:30:00"},
                                            {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T11:00:00", "arr_local": "2027-02-15T13:30:00"},
                                        ],
                                    },
                                ],
                                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3200, "booking_url": "https://trip.com/rt"}],
                            },
                            # Case 2: leg0 explicit [1], leg1 omits self_transfer_after_segment_indices (HKG 90m) -> must survive re-merge as --base!
                            {
                                "itinerary_id": "trip-rt-remerge-idempotent",
                                "purchase_structure": "OTA_SELF_TRANSFER",
                                "baggage_recheck_required": True,
                                "legs": [
                                    {
                                        "leg_id": "out",
                                        "self_transfer_after_segment_indices": [1],
                                        "segments": [
                                            {"operating_flight_no": "HU7842", "dep_iata": "PVG", "arr_iata": "XIY", "dep_local": "2027-02-06T18:55:00", "arr_local": "2027-02-06T21:50:00"},
                                            {"operating_flight_no": "GS7987", "dep_iata": "XIY", "arr_iata": "LHR", "dep_local": "2027-02-07T02:00:00", "arr_local": "2027-02-07T05:30:00"},
                                            {"operating_flight_no": "BA458", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-07T10:30:00", "arr_local": "2027-02-07T14:00:00"},
                                        ],
                                    },
                                    {
                                        "leg_id": "ret",
                                        "segments": [
                                            {"operating_flight_no": "CX320", "dep_iata": "MAD", "arr_iata": "HKG", "dep_local": "2027-02-14T11:00:00", "arr_local": "2027-02-15T06:30:00"},
                                            {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T08:00:00", "arr_local": "2027-02-15T10:30:00"},
                                        ],
                                    },
                                ],
                                "tickets": [{"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 3400, "booking_url": "https://trip.com/rt2"}],
                            },
                            # Case 3 (Astra R3): compact empty outbound leg + leg-level ret [0] + 2 split tickets ([0,1] & [2,3]) + CHECKED_1 -> MUST defer global ticket-segment recheck attribution until outbound leg is aligned!
                            {
                                "itinerary_id": "trip-rt-3200-two-ticket-leg-idx",
                                "purchase_structure": "DIY2",
                                "baggage_recheck_required": True,
                                "airline": "MU",
                                "origin": "PVG",
                                "destination": "MAD",
                                "dep_date": "2027-02-06",
                                "legs": [
                                    {"leg_id": "out", "segments": []},
                                    {
                                        "leg_id": "ret",
                                        "self_transfer_after_segment_indices": [0],
                                        "segments": [
                                            {"operating_flight_no": "BA459", "dep_iata": "MAD", "arr_iata": "LHR", "dep_local": "2027-02-14T10:00:00", "arr_local": "2027-02-14T11:30:00"},
                                            {"operating_flight_no": "CX252", "dep_iata": "LHR", "arr_iata": "HKG", "dep_local": "2027-02-14T14:30:00", "arr_local": "2027-02-15T09:30:00"},
                                            {"operating_flight_no": "CX368", "dep_iata": "HKG", "arr_iata": "PVG", "dep_local": "2027-02-15T11:00:00", "arr_local": "2027-02-15T13:30:00"},
                                        ],
                                    },
                                ],
                                "tickets": [
                                    {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 1600, "checked_baggage_included": True, "requested_baggage_included": True, "segment_indices": [0, 1], "booking_url": "https://trip.com/rt3a"},
                                    {"seller": "Trip.com", "seller_type": "OTA", "verification_tier": "DISCOVERED", "currency": "CNY", "price_orig": 1600, "checked_baggage_included": True, "requested_baggage_included": True, "segment_indices": [2, 3], "booking_url": "https://trip.com/rt3b"},
                                ],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            merged1_p = root / "merged1.json"
            p1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(base_p), "--extra", str(wave_p), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(merged1_p)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            self.assertEqual(json.loads(p1.stdout)["aligned_count"], 2)

            # Re-merge merged1.json verbatim as --base (proves Case 2 idempotency!)
            empty_w = root / "wave_noop.json"
            empty_w.write_text(json.dumps({"wave_audit": {"wave_id": "wave_noop", "phase": "GF_EXPLORE", "planned_units": ["explore:eu"], "checked_units": ["explore:eu"], "blocked_or_failed_units": []}, "itineraries": []}, ensure_ascii=False), encoding="utf-8")
            merged2_p = root / "merged2.json"
            p2 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(cli_path), "merge-quotes", "--base", str(merged1_p), "--extra", str(empty_w), "--align-schedule-from-base", "--require-wave-audit", "--strict-wave-gate", "--output", str(merged2_p)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)

            m2_its = json.loads(merged2_p.read_text(encoding="utf-8"))["itineraries"]
            by_id = {it["itinerary_id"]: it for it in m2_its}
            # Verify Case 1 flags: LHR ONLY (index 1 of ret = seg[1]); HKG (seg[2]) MUST NOT be self_transfer or recheck!
            c1_ret = by_id["trip-rt-3200-compact-out"]["legs"][1]["segments"]
            self.assertIs(c1_ret[1].get("self_transfer"), True)
            self.assertIsNot(c1_ret[2].get("self_transfer"), True)
            self.assertIs(c1_ret[0].get("baggage_recheck_required"), True)
            self.assertIsNot(c1_ret[1].get("baggage_recheck_required"), True)
            # Verify Case 2 flags after re-merge: HKG on ret MUST stay clean!
            c2_ret = by_id["trip-rt-remerge-idempotent"]["legs"][1]["segments"]
            self.assertIsNot(c2_ret[1].get("self_transfer"), True)
            self.assertIsNot(c2_ret[0].get("baggage_recheck_required"), True)
            # Verify Case 3 flags (2-ticket + leg-level [0] + compact empty outbound leg): ONLY LHR recheck, HKG MUST stay clean!
            c3_ret = by_id["trip-rt-3200-two-ticket-leg-idx"]["legs"][1]["segments"]
            self.assertIs(c3_ret[1].get("self_transfer"), True)
            self.assertIsNot(c3_ret[2].get("self_transfer"), True)
            self.assertIs(c3_ret[0].get("baggage_recheck_required"), True)
            self.assertIsNot(c3_ret[1].get("baggage_recheck_required"), True)

            # End-to-end real evaluate_itinerary + rank_itineraries proof (covers 120m self-transfer & CHECKED_1 recheck elimination!)
            cfg = {
                "route_type": "ROUND_TRIP",
                "adults": 1,
                "cabin": "ECONOMY",
                "baggage": "NONE",
                "visa_policy": "ANNOTATE_ONLY",
                "user_visas": {"passport": "CN", "held": ["SCHENGEN"]},
                "legs": [
                    {"leg_id": "out", "origins": ["PVG", "SHA"], "destinations": ["MAD"], "dep_start_local": "2027-02-04T00:00:00", "dep_end_local": "2027-02-07T23:59:59", "dep_tz": "Asia/Shanghai"},
                    {"leg_id": "ret", "origins": ["MAD"], "destinations": ["PVG", "SHA"], "dep_start_local": "2027-02-14T00:00:00", "dep_end_local": "2027-02-14T23:59:59", "dep_tz": "Europe/Madrid"},
                ],
            }
            fx = {
                "CNY": rke.FxRate(
                    currency="CNY",
                    rate_to_cny=Decimal("1"),
                    source_name="CNY",
                    source_url="",
                    quote_unit=1,
                    quote_direction="CNY_PER_FOREIGN",
                    data_date="2026-12-29",
                    published_at="2026-12-29",
                    fetched_at_utc="2026-12-29T00:00:00Z",
                    conversion_path="CNY",
                    raw_value="1",
                )
            }
            evals = [rke.evaluate_itinerary(it, cfg, fx, require_booking_evidence=False) for it in m2_its]
            eval_by_id = {ev["itinerary_id"]: ev for ev in evals}
            self.assertTrue(eval_by_id["trip-rt-3200-compact-out"]["eligible"], eval_by_id["trip-rt-3200-compact-out"].get("elimination_reasons"))
            self.assertTrue(eval_by_id["trip-rt-remerge-idempotent"]["eligible"], eval_by_id["trip-rt-remerge-idempotent"].get("elimination_reasons"))
            ranked, _ = rke.rank_itineraries(evals, cfg)
            self.assertEqual(float(ranked[0]["ticket_total_cny"]), 3200.0)
            # Case 3 under baggage=CHECKED_1 MUST remain eligible and beat Kiwi ¥4,500!
            cfg_bag = dict(cfg, baggage="CHECKED_1")
            ev_c3 = rke.evaluate_itinerary(by_id["trip-rt-3200-two-ticket-leg-idx"], cfg_bag, fx, require_booking_evidence=False)
            self.assertTrue(ev_c3["eligible"], ev_c3.get("elimination_reasons"))
            self.assertEqual(float(ev_c3["ticket_total_cny"]), 3200.0)


if __name__ == "__main__":
    unittest.main()
