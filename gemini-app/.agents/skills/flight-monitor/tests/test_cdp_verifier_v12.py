"""Comprehensive offline unit & replay regression suite for cdp_verifier.py (v1.2).

Covers ALL 12 P0 fixes (P0-1 through P0-12), ALL 9 core-flow P1 fixes (13-21),
and bonus CDP P1 fixes (#14 public suffixes, #21 CARD_PARSE_FAILED/504,
#22 RT unknown return time in Stage 2, #25 max_l3 retry budget).
Zero network calls; zero live Chrome launches.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cdp_verifier as cv
import ranking_engine as re_eng
import search_engine as se


FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1600


class _BaseFakeWS:
    """Minimal offline fake CDPWebSocket with configurable Trip.com DOM eval & PNG screenshot."""

    def __init__(self, *args, trip_eval_payload=None, **kwargs):
        self.trip_eval_payload = trip_eval_payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def call(self, method: str = "", params: dict | None = None, **kwargs):
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(FAKE_PNG_BYTES).decode("ascii")}
        if method == "Runtime.evaluate" and params and "remaining" in str(params.get("expression") or ""):
            payload = self.trip_eval_payload
            if callable(payload):
                payload = payload()
            if payload is None:
                payload = {
                    "heads": [],
                    "sortTabs": ["Cheapest"],
                    "cheapestActive": True,
                    "hasCaptchaDom": False,
                    "remaining": [],
                    "bodyText": "Trip.com flights",
                    "url": "https://www.trip.com/flights/showfarefirst",
                    "title": "Trip.com",
                }
            return {"result": {"value": json.dumps(payload)}}
        return {}


def _patch_cdp_env(nav_side_effect, *, ws_cls=_BaseFakeWS):
    """Context helper returning a list of patches for fully offline CDP execution."""
    return [
        patch.object(cv, "probe_cdp", return_value={"ok": True, "browser": "Chrome/135", "cdp_url": "http://127.0.0.1:9222"}),
        patch.object(cv, "_create_isolated_tab", return_value=("tab-v12", "ws://127.0.0.1:9222/devtools/page/tab-v12")),
        patch.object(cv, "_close_isolated_tab"),
        patch.object(cv, "CDPWebSocket", ws_cls),
        patch.object(cv.time, "sleep"),
        patch.object(cv, "_navigate_and_inspect", side_effect=nav_side_effect),
    ]


class TestCDPVerifierV12(unittest.TestCase):
    """Exhaustive regression verification for all 12 P0 and 9+ core P1 fixes in cdp_verifier.py."""

    # ------------------------------------------------------------------
    # P0-1: Propagate search-stage captcha_blocked_sources & coverage CAPTCHA blocks
    # ------------------------------------------------------------------
    def test_p0_01_propagate_search_stage_captcha_blocks(self) -> None:
        nav_urls: list[str] = []

        def _nav(ws, url, **kw):
            nav_urls.append(url)
            return {
                "title": "Flights",
                "url": url,
                "text": "Flights PVG MAD CN¥2,800 " + "x" * 100,
                "raw_cards": [],
                "ready_complete": True,
            }

        raw_search = {
            "search_mode": "hybrid",
            "query": {"origins": ["PVG"], "destinations": ["MAD"], "departure_date": "2027-02-05"},
            "captcha_blocked_sources": ["GOOGLE_FLIGHTS"],
            "coverage": [
                {"provider": "Kiwi", "status": "BLOCKED_BY_CAPTCHA"},
                {"provider": "Trip.com", "status": "BLOCKED_BY_ACCESS_DENIED"},  # plain 403 must NOT trip CAPTCHA!
            ],
            "itineraries": [
                {
                    "itinerary_id": "kw-blocked-1",
                    "purchase_structure": "SINGLE",
                    "legs": [{"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                    "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2100", "booking_url": "https://www.kiwi.com/deep?t=1"}],
                }
            ],
            "browser_verification_plan": {
                "google_flights_batches": [
                    {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=gf-blocked"},
                ],
                "trip_com_interleaved_schedule": [
                    {"hub": "MAD", "route": "PVG->MAD", "best_date": "2027-02-05", "trip_com_url": "https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad&ddate=2027-02-05"},
                ],
            },
        }
        with tempfile.TemporaryDirectory() as td:
            plan_p = Path(td) / "search.json"
            plan_p.write_text(json.dumps(raw_search), encoding="utf-8")
            patches = _patch_cdp_env(_nav)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                res = cv.verify_from_plan(plan_path=str(plan_p), max_targets=20, delay_min=0.0, delay_max=0.0, verify_l3=True, max_l3=4)

        self.assertFalse(any("google.com" in u for u in nav_urls), f"GF was CAPTCHA-blocked in search and must NEVER be hit: {nav_urls}")
        self.assertFalse(any("kiwi.com" in u for u in nav_urls), f"Kiwi was CAPTCHA-blocked in coverage and must NEVER be hit in L3: {nav_urls}")
        self.assertTrue(any("trip.com" in u for u in nav_urls), "Trip.com only had plain 403 and must remain allowed!")
        self.assertIn("Google Flights", res["blocked_sources"])
        self.assertIn("Kiwi", res["blocked_sources"])
        self.assertNotIn("Trip.com", res["blocked_sources"])
        self.assertTrue(any(c["source"] == "Google Flights" and c["status"] == "SKIPPED_SOURCE_BLOCKED" for c in res["checks"]))
        self.assertTrue(any(c["status"] == "SKIPPED_SOURCE_BLOCKED" and "kiwi.com" in c["booking_url"] for c in res["l3_checks"]))
        self.assertEqual(res["status"], "PARTIAL")

    # ------------------------------------------------------------------
    # P0-2: /captcha challenge URL with empty body & ready_complete=False halts immediately (zero retry)
    # ------------------------------------------------------------------
    def test_p0_02_captcha_url_empty_body_ready_false_zero_retry(self) -> None:
        st, _ = cv.detect_page_status("", "", "https://www.google.com/captcha")
        self.assertEqual(st, "BLOCKED_BY_CAPTCHA")

        nav_calls: list[str] = []

        def _nav(ws, url, **kw):
            nav_calls.append(url)
            return {
                "title": "",
                "url": "https://www.google.com/captcha",
                "text": "",
                "raw_cards": [],
                "ready_complete": False,
            }

        plan_5d = {
            "google_flights_batches": [
                {
                    "batch_no": 1,
                    "origins": ["PVG"],
                    "destinations": ["MAD"],
                    "gf_origin_tokens": ["PVG"],
                    "gf_dest_tokens": ["MAD"],
                    "dates": ["2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09"],
                    "google_flights_url": "https://www.google.com/travel/flights?tfs=day1",
                }
            ]
        }
        patches = _patch_cdp_env(_nav)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification(plan_5d, scope="all", max_items=10, delay_min=0.0, delay_max=0.0)

        self.assertEqual(len(nav_calls), 1, f"Must halt on first /captcha hit with 0 retries across 5-day window; got {len(nav_calls)}")
        self.assertEqual(res["checks"][0]["status"], "BLOCKED_BY_CAPTCHA")
        self.assertTrue(all(c["status"] == "SKIPPED_SOURCE_BLOCKED" for c in res["checks"][1:]))
        self.assertEqual(res["status"], "PARTIAL")

    # ------------------------------------------------------------------
    # P0-3 + #14: Landed URL domain priority over fallback + multi-label public suffixes + Trip post-click & GF starvation blocking
    # ------------------------------------------------------------------
    def test_p0_03_and_p1_14_source_key_redirect_blocking_and_public_suffixes(self) -> None:
        # Landed URL MUST win over fallback label!
        self.assertEqual(cv._source_key_for_url("https://www.kiwi.com/captcha", "Google Flights"), "Kiwi")
        self.assertEqual(cv._source_key_for_url("https://www.trip.com/captcha", "Google Flights"), "Trip.com")
        # Multi-label public suffixes (.com.cn / .co.uk) must NOT collapse to com.cn!
        self.assertEqual(cv._source_key_for_url("https://www.airchina.com.cn/book"), "airchina.com.cn")
        self.assertEqual(cv._source_key_for_url("https://www.ceair.com.cn/book"), "ceair.com.cn")
        self.assertNotEqual(
            cv._source_key_for_url("https://www.airchina.com.cn/book"),
            cv._source_key_for_url("https://www.ceair.com.cn/book"),
        )
        self.assertEqual(cv._source_key_for_url("https://www.ba.co.uk/book"), "ba.co.uk")

        # Main GF redirects to kiwi.com/captcha -> MUST block BOTH Google Flights AND Kiwi (so Kiwi L3 is skipped!)
        nav_hits: list[str] = []

        def _nav_redir(ws, url, **kw):
            nav_hits.append(url)
            if "google.com" in url:
                return {"title": "Verify", "url": "https://www.kiwi.com/captcha", "text": "", "raw_cards": [], "ready_complete": False}
            return {"title": "Checkout", "url": url, "text": "Total Price CNY 2000 " + "x" * 100, "ready_complete": True}

        plan_r = {
            "google_flights_batches": [
                {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=r1"},
            ]
        }
        base_kw = [
            {
                "itinerary_id": "kw-l3-1",
                "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2100", "booking_url": "https://www.kiwi.com/deep?t=abc"}],
            }
        ]
        patches = _patch_cdp_env(_nav_redir)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res_r = cv.run_cdp_verification(plan_r, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_kw, verify_l3=True, max_l3=3)
        self.assertIn("Google Flights", res_r["blocked_sources"])
        self.assertIn("Kiwi", res_r["blocked_sources"])
        self.assertFalse(any("kiwi.com/deep" in u for u in nav_hits))
        self.assertEqual(res_r["l3_checks"][0]["status"], "SKIPPED_SOURCE_BLOCKED")

        # Trip.com post-click redirect to kiwi.com/captcha -> MUST block BOTH Trip.com AND Kiwi!
        class _WSTripPostClick(_BaseFakeWS):
            def __init__(self, *a, **kw):
                super().__init__(*a, trip_eval_payload={
                    "heads": [],
                    "sortTabs": [],
                    "cheapestActive": False,
                    "hasCaptchaDom": False,
                    "remaining": [],
                    "bodyText": "",
                    "url": "https://www.kiwi.com/captcha",
                    "title": "Security Check",
                }, **kw)

        nav_hits_tr: list[str] = []

        def _nav_tr(ws, url, **kw):
            nav_hits_tr.append(url)
            return {"title": "Trip.com", "url": url, "text": "Trip.com flights " + "x" * 100, "raw_cards": [], "ready_complete": True}

        plan_tr = {
            "trip_com_interleaved_schedule": [
                {"hub": "MAD", "route": "PVG->MAD", "best_date": "2027-02-05", "trip_com_url": "https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad&ddate=2027-02-05"},
            ]
        }
        patches_tr = _patch_cdp_env(_nav_tr, ws_cls=_WSTripPostClick)
        with patches_tr[0], patches_tr[1], patches_tr[2], patches_tr[3], patches_tr[4], patches_tr[5]:
            res_tr = cv.run_cdp_verification(plan_tr, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_kw, verify_l3=True, max_l3=3)
        self.assertIn("Trip.com", res_tr["blocked_sources"])
        self.assertIn("Kiwi", res_tr["blocked_sources"])
        self.assertFalse(any("kiwi.com/deep" in u for u in nav_hits_tr))

        # GF starvation requery landing on kiwi.com/captcha -> blocks BOTH GF AND Kiwi!
        nav_hits_sf: list[str] = []

        def _nav_sf(ws, url, **kw):
            nav_hits_sf.append(url)
            if "tfs=starve300" in url:
                cards = ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,500"] * 300
                return {"title": "Google Flights", "url": url, "text": "PVG MAD " + "x" * 100, "raw_cards": cards, "page_currency": "CNY", "ready_complete": True}
            return {"title": "Check", "url": "https://www.kiwi.com/captcha", "text": "", "raw_cards": [], "ready_complete": False}

        plan_sf = {
            "google_flights_batches": [
                {"batch_no": 1, "direction_side": "destinations", "origins": ["PVG"], "gf_origin_tokens": ["PVG"], "destinations": ["MAD", "BCN"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=starve300"},
            ]
        }
        patches_sf = _patch_cdp_env(_nav_sf)
        with patches_sf[0], patches_sf[1], patches_sf[2], patches_sf[3], patches_sf[4], patches_sf[5]:
            res_sf = cv.run_cdp_verification(plan_sf, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_kw, verify_l3=True, max_l3=3)
        self.assertIn("Google Flights", res_sf["blocked_sources"])
        self.assertIn("Kiwi", res_sf["blocked_sources"])
        self.assertFalse(any("kiwi.com/deep" in u for u in nav_hits_sf))

    # ------------------------------------------------------------------
    # P0-4: Preserve full dep..ret date pairs on RT cross_verify_targets
    # ------------------------------------------------------------------
    def test_p0_04_preserve_rt_date_pairs_on_cross_verify_targets(self) -> None:
        plan_rt_tgt = {
            "cross_verify_targets": [
                {
                    "itinerary_id": "rt-tgt-1",
                    "flights": ["MU709", "MU710"],
                    "exact_date_urls": [
                        {
                            "route": "PVG<->MAD",
                            "date": "2027-02-05..2027-02-20",
                            "google_flights_url": "https://www.google.com/travel/flights?tfs=rt-pair",
                            "trip_com_url": "https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad&ddate=2027-02-05&triptype=rt&rdate=2027-02-20",
                        }
                    ],
                }
            ]
        }
        tasks = cv.collect_plan_tasks(plan_rt_tgt, scope="targets", max_items=10)
        self.assertEqual(len(tasks), 2)
        for t in tasks:
            self.assertEqual(t["dep_date"], "2027-02-05")
            self.assertEqual(t["ret_date"], "2027-02-20")
            self.assertEqual(t["trip_type"], "ROUND_TRIP")
            self.assertEqual(t["date"], "2027-02-05..2027-02-20")
            self.assertEqual(cv._resolve_task_dates(t, t["url"]), ("2027-02-05", "2027-02-20"))

        # Even if a manually-constructed task has dep_date set & ret_date empty, _resolve_task_dates recovers ret_date from date or URL!
        self.assertEqual(
            cv._resolve_task_dates(
                {"dep_date": "2027-02-05", "ret_date": "", "date": "2027-02-05..2027-02-20"},
                "https://www.google.com/travel/flights?tfs=x",
            ),
            ("2027-02-05", "2027-02-20"),
        )
        self.assertEqual(
            cv._resolve_task_dates(
                {"dep_date": "2027-02-05", "ret_date": "", "date": "2027-02-05"},
                "https://www.trip.com/flights/showfarefirst?ddate=2027-02-05&rdate=2027-02-20",
            ),
            ("2027-02-05", "2027-02-20"),
        )

    # ------------------------------------------------------------------
    # P0-5: Dynamic multi-day GF tasks get date-matched fallbacks (never day-1) & no non-timeout OOPS retry on currency-free URL
    # ------------------------------------------------------------------
    def test_p0_05_dynamic_gf_fallback_date_matched_and_no_cross_date_oops_retry(self) -> None:
        # Case A: Currency-free base URL (gf_currency=auto) -> NO url_fallback inherited onto day 2..5 & OOPS_ERROR does NOT retry!
        bvp_auto = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"],
            departure_date="2027-02-05", departure_date_end="2027-02-09",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY", gf_currency="auto",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        tasks_auto = cv.collect_plan_tasks(bvp_auto, scope="batches", max_items=20, sources=["google_flights"])
        self.assertEqual(len(tasks_auto), 5)
        self.assertTrue(all(t["url_fallback"] is None for t in tasks_auto), tasks_auto)

        visited_auto: list[str] = []

        def _nav_oops_day2(ws, url, **kw):
            visited_auto.append(url)
            if url == tasks_auto[1]["url"]:
                return {"title": "Google Flights", "url": url, "text": "Oops, something went wrong. Reload", "raw_cards": [], "ready_complete": True}
            return {
                "title": "Google Flights", "url": url,
                "text": "PVG MAD CN¥2,500 " + "x" * 100,
                "raw_cards": ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,500"],
                "page_currency": "CNY", "ready_complete": True,
            }

        patches = _patch_cdp_env(_nav_oops_day2)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res_auto = cv.run_cdp_verification(bvp_auto, scope="batches", max_items=10, sources=["google_flights"], delay_min=0.0, delay_max=0.0)
        # Day 2 hit OOPS on a currency-free URL -> MUST NOT re-navigate day 1 or retry!
        self.assertEqual(len(visited_auto), 5)
        self.assertEqual(len(set(visited_auto)), 5)
        day2_chk = next(c for c in res_auto["checks"] if c["dep_date"] == "2027-02-06")
        self.assertEqual(day2_chk["status"], "OOPS_ERROR")
        self.assertFalse(day2_chk["fallback_used"])
        self.assertFalse(any(it["dep_date"] == "2027-02-06" for it in res_auto["extra_payload"]["itineraries"]))

        # Case B: Explicit currency=CNY base URL -> every dynamic day gets its OWN date-matched currency-free fallback!
        bvp_cny = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"],
            departure_date="2027-02-05", departure_date_end="2027-02-09",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY", gf_currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        tasks_cny = cv.collect_plan_tasks(bvp_cny, scope="batches", max_items=20, sources=["google_flights"])
        self.assertEqual(len(tasks_cny), 5)
        fb_urls = [t["url_fallback"] for t in tasks_cny]
        self.assertTrue(all(fb is not None and "&curr=" not in fb for fb in fb_urls))
        self.assertEqual(len(set(fb_urls)), 5, "Each day MUST have its own distinct date-matched fallback URL (never day-1 reused)!")
        # Verify day-2 OOPS on curr=CNY switches to day-2's OWN fallback URL (NOT day-1's URL!)
        visited_cny: list[str] = []

        def _nav_oops_cny(ws, url, **kw):
            visited_cny.append(url)
            if url == tasks_cny[1]["url"]:
                return {"title": "Google Flights", "url": url, "text": "Oops, something went wrong. Reload", "raw_cards": [], "ready_complete": True}
            return {
                "title": "Google Flights", "url": url,
                "text": "PVG MAD CN¥2,500 " + "x" * 100,
                "raw_cards": ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,500"],
                "page_currency": "CNY", "ready_complete": True,
            }

        patches_c = _patch_cdp_env(_nav_oops_cny)
        with patches_c[0], patches_c[1], patches_c[2], patches_c[3], patches_c[4], patches_c[5]:
            res_cny = cv.run_cdp_verification(bvp_cny, scope="batches", max_items=10, sources=["google_flights"], delay_min=0.0, delay_max=0.0)
        self.assertIn(tasks_cny[1]["url_fallback"], visited_cny)
        self.assertEqual(visited_cny.count(tasks_cny[0]["url"]), 1)
        self.assertEqual(visited_cny.count(tasks_cny[0]["url_fallback"]), 0)
        d2_cny = next(c for c in res_cny["checks"] if c["dep_date"] == "2027-02-06")
        self.assertTrue(d2_cny["fallback_used"])
        self.assertEqual(d2_cny["status"], "OK")

    # ------------------------------------------------------------------
    # P0-6: Small-pool & browser_only multi-day / RT window expansion
    # ------------------------------------------------------------------
    def test_p0_06_small_pool_and_browser_only_full_multiday_and_rt_expansion(self) -> None:
        # 1. Hybrid small-pool 5-day OW (PVG->MAD): MUST produce 5 GF AND 5 Trip.com tasks!
        bvp_5d = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"],
            departure_date="2027-02-05", departure_date_end="2027-02-09",
            return_date=None, cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        t_5d_gf = cv.collect_plan_tasks(bvp_5d, scope="all", max_items=100, sources=["google_flights"])
        t_5d_tr = cv.collect_plan_tasks(bvp_5d, scope="all", max_items=100, sources=["trip_com"])
        self.assertEqual(len(t_5d_gf), 5)
        self.assertEqual(len(t_5d_tr), 5)
        self.assertEqual({t["dep_date"] for t in t_5d_tr}, {"2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09"})

        # 2. Hybrid small-pool 4x4 RT (PVG->MAD): MUST produce 16 GF AND 16 Trip.com tasks!
        bvp_4x4 = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"],
            departure_date="2027-02-05", departure_date_end="2027-02-08",
            return_date="2027-02-12", return_date_end="2027-02-15",
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        t_rt_gf = cv.collect_plan_tasks(bvp_4x4, scope="all", max_items=100, sources=["google_flights"])
        t_rt_tr = cv.collect_plan_tasks(bvp_4x4, scope="all", max_items=100, sources=["trip_com"])
        self.assertEqual(len(t_rt_gf), 16)
        self.assertEqual(len(t_rt_tr), 16)
        self.assertEqual(len({(t["dep_date"], t["ret_date"]) for t in t_rt_tr}), 16)

        # 3. Rule A browser_only 5-day OW & 4x4 RT: MUST expand all dates (not just center day)!
        bo_5d = se.build_browser_only_plan(
            origins="PVG", destinations="MAD",
            departure_date="2027-02-05", departure_date_end="2027-02-09",
            currency="CNY", gf_currency="auto",
        )
        bo_5d_gf = cv.collect_plan_tasks(bo_5d, scope="all", max_items=100, sources=["google_flights"])
        bo_5d_tr = cv.collect_plan_tasks(bo_5d, scope="all", max_items=100, sources=["trip_com"])
        self.assertEqual(len(bo_5d_gf), 5)
        self.assertEqual(len(bo_5d_tr), 5)

        bo_4x4_no_oj = se.build_browser_only_plan(
            origins="PVG", destinations="MAD",
            departure_date="2027-02-05", departure_date_end="2027-02-08",
            return_date="2027-02-12", return_date_end="2027-02-15",
            open_jaw=False, currency="CNY", gf_currency="auto",
        )
        bo_rt_gf = cv.collect_plan_tasks(bo_4x4_no_oj, scope="all", max_items=100, sources=["google_flights"])
        bo_rt_tr = cv.collect_plan_tasks(bo_4x4_no_oj, scope="all", max_items=100, sources=["trip_com"])
        self.assertEqual(len(bo_rt_gf), 16)
        self.assertEqual(len(bo_rt_tr), 16)

        bo_4x4_oj = se.build_browser_only_plan(
            origins="PVG", destinations="MAD",
            departure_date="2027-02-05", departure_date_end="2027-02-08",
            return_date="2027-02-12", return_date_end="2027-02-15",
            open_jaw=True, currency="CNY", gf_currency="auto",
        )
        bo_oj_gf = cv.collect_plan_tasks(bo_4x4_oj, scope="all", max_items=100, sources=["google_flights"])
        bo_oj_tr = cv.collect_plan_tasks(bo_4x4_oj, scope="all", max_items=100, sources=["trip_com"])
        # 16 ROUND_TRIP + 4 OUTBOUND_ONE_WAY + 4 INBOUND_ONE_WAY = 24
        self.assertEqual(len(bo_oj_gf), 24)
        self.assertEqual(len(bo_oj_tr), 24)

        # 4. Large 10x10 RT window exceeding Trip.com 70-view cap MUST disclose PARTIAL + unexecuted tasks!
        bvp_10x10 = se.build_browser_verification_plan(
            origins=["PVG"], destinations=["MAD"],
            departure_date="2027-02-01", departure_date_end="2027-02-10",
            return_date="2027-02-15", return_date_end="2027-02-24",
            cabin="ECONOMY", adults=1, currency="CNY",
            top_itineraries=[], outbound_oneways=[], inbound_oneways=[],
        )
        patches_big = _patch_cdp_env(lambda ws, u, **kw: {"title": "Trip", "url": u, "text": "Trip flights " + "x" * 90, "raw_cards": [], "ready_complete": True})
        with patches_big[0], patches_big[1], patches_big[2], patches_big[3], patches_big[4], patches_big[5]:
            res_big = cv.run_cdp_verification(bvp_10x10, scope="trip", max_items=120, sources=["trip_com"], delay_min=0.0, delay_max=0.0)
        self.assertEqual(res_big["trip_queries_run"], 70)
        self.assertEqual(res_big["status"], "PARTIAL")
        self.assertTrue(res_big["coverage_incomplete"])
        self.assertEqual(res_big["unexecuted_tasks_count"], 30)

    # ------------------------------------------------------------------
    # P0-7: NEVER pass search-list active_url as booking_url or upgrade search-list page to BOOKING_CHECKED
    # ------------------------------------------------------------------
    def test_p0_07_search_list_url_never_enters_l3_or_fakes_booking_checked(self) -> None:
        self.assertTrue(cv._is_search_list_url("https://www.google.com/travel/flights?tfs=abc"))
        self.assertTrue(cv._is_search_list_url("https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad"))
        self.assertFalse(cv._is_search_list_url("https://www.kiwi.com/deep?token=xyz"))
        self.assertFalse(cv._is_search_list_url("https://global.ceair.com/en-ww/book?id=1"))

        nav_counts: dict[str, int] = {}

        def _nav(ws, url, **kw):
            nav_counts[url] = nav_counts.get(url, 0) + 1
            return {
                "title": "Google Flights",
                "url": url,
                # Even if search list body contains deceptive "Total Price CNY 888" text!
                "text": "Best flights PVG MAD CNY 1200\nTotal Price CNY 888\n" + "x" * 100,
                "raw_cards": ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1200"],
                "page_currency": "CNY",
                "ready_complete": True,
            }

        plan = {
            "google_flights_batches": [
                {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=list1200"},
            ]
        }
        # Also test a base itinerary whose booking_url mistakenly points to a search-list URL
        base_bad_u = [
            {
                "itinerary_id": "bad-list-url",
                "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T11:00:00", "arr_local": "2027-02-05T19:00:00"}]}],
                "tickets": [{"seller": "Google Flights", "seller_type": "METASEARCH", "currency": "CNY", "price_orig": "1200", "booking_url": "https://www.google.com/travel/flights?tfs=list1200"}],
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            patches = _patch_cdp_env(_nav)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                res = cv.run_cdp_verification(
                    plan, scope="all", evidence_dir=Path(td), delay_min=0.0, delay_max=0.0,
                    base_itineraries=base_bad_u, verify_l3=True, max_l3=4,
                )

        # Search list URL was visited ONLY ONCE (in L1/L2), NEVER re-visited by L3!
        self.assertEqual(nav_counts["https://www.google.com/travel/flights?tfs=list1200"], 1)
        new_its = [it for it in res["extra_payload"]["itineraries"] if it["itinerary_id"].startswith("br-new-")]
        self.assertEqual(len(new_its), 1)
        self.assertEqual(new_its[0]["tickets"][0]["booking_url"], "")
        self.assertEqual(new_its[0]["tickets"][0]["search_url"], "https://www.google.com/travel/flights?tfs=list1200")
        self.assertEqual(new_its[0]["tickets"][0]["verification_tier"], "REFRESHED")
        self.assertFalse(
            any(tk.get("verification_tier") == "BOOKING_CHECKED" for it in res["extra_payload"]["itineraries"] for tk in it.get("tickets", [])),
            "Search list page must NEVER produce BOOKING_CHECKED!",
        )
        self.assertTrue(any(c["status"] == "REJECTED_SEARCH_LIST_PAGE" for c in res["l3_checks"]))

    # ------------------------------------------------------------------
    # P0-8: Reject multi-line restricted adult-excluded fares
    # ------------------------------------------------------------------
    def test_p0_08_reject_multiline_restricted_fares_in_l3(self) -> None:
        r1 = cv.inspect_l3_checkout_text("55+ senior fare\nTotal price CNY 199\nAdult fare CNY 1200")
        self.assertTrue(r1["restricted_fare_excluded"])
        self.assertEqual((r1["l3_currency"], r1["l3_price_orig"], r1["l3_price_cny"]), ("CNY", 1200.0, 1200.0))

        r2 = cv.inspect_l3_checkout_text("Student only\nGrand Total USD 30")
        self.assertTrue(r2["restricted_fare_excluded"])
        self.assertIsNone(r2["l3_price_orig"])

        r3 = cv.inspect_l3_checkout_text("Youth special\nTaxes included\nTotal due EUR 45\nStandard Adult Economy\nGrand Total EUR 420")
        self.assertTrue(r3["restricted_fare_excluded"])
        self.assertEqual((r3["l3_currency"], r3["l3_price_orig"]), ("EUR", 420.0))

    # ------------------------------------------------------------------
    # P0-9: Require flight taxes-included total (reject bare Base fare + Taxes & non-flight Hotel deals)
    # ------------------------------------------------------------------
    def test_p0_09_require_taxes_included_flight_total_in_l3(self) -> None:
        r_base = cv.inspect_l3_checkout_text("Base fare CNY 321\nTaxes CNY 279")
        self.assertIsNone(r_base["l3_price_orig"], "Bare Base fare + separate Taxes must NEVER be accepted as L3 total!")

        r_adult_split = cv.inspect_l3_checkout_text("Adult fare CNY 321\nTaxes & fees CNY 279")
        self.assertIsNone(r_adult_split["l3_price_orig"], "Adult fare with unbundled Taxes & fees and no grand total must be rejected!")

        r_hotel = cv.inspect_l3_checkout_text("Hotel deals Total price USD 129")
        self.assertIsNone(r_hotel["l3_price_orig"], "Non-flight Hotel deals Total price must NEVER be accepted!")

        r_hotel_ml = cv.inspect_l3_checkout_text("Hotel deals\nTotal price USD 129")
        self.assertIsNone(r_hotel_ml["l3_price_orig"])

        # Genuine tax-inclusive total alongside Base fare + Taxes MUST pick the grand total (600)
        r_full = cv.inspect_l3_checkout_text("Base fare CNY 321\nTaxes CNY 279\nFlight Total (incl. taxes) CNY 600")
        self.assertEqual((r_full["l3_currency"], r_full["l3_price_orig"]), ("CNY", 600.0))

        # Real-world checkout pages with top nav ("Hotels") / add-ons ("Travel insurance", "Airport transfer", "Add a hotel")
        # and inline restricted fare above Order summary MUST still extract flight grand total & checked baggage!
        rw1 = cv.inspect_l3_checkout_text(
            "Flights\nHotels\nTrains\nCars\nPVG -> MAD\nMU709\nTotal price: CNY 2,850\nChecked baggage: 1x23kg"
        )
        self.assertEqual((rw1["l3_currency"], rw1["l3_price_orig"], rw1["l3_checked_bag_explicit"]), ("CNY", 2850.0, True))

        rw2 = cv.inspect_l3_checkout_text(
            "Your Flight PVG - MAD\nAdd a hotel to save 15%\nTotal to pay: EUR 420\nChecked: 1x23kg"
        )
        self.assertEqual((rw2["l3_currency"], rw2["l3_price_orig"], rw2["l3_checked_bag_explicit"]), ("EUR", 420.0, True))

        rw3 = cv.inspect_l3_checkout_text(
            "Flight PVG - MAD\nTravel insurance CNY 80\nOrder summary\nGrand Total: CNY 2,950\nChecked baggage: 1x23kg"
        )
        self.assertEqual((rw3["l3_currency"], rw3["l3_price_orig"], rw3["l3_checked_bag_explicit"]), ("CNY", 2950.0, True))

        rw4 = cv.inspect_l3_checkout_text(
            "Flight PVG - MAD\nAirport transfer USD 35\nTaxes included\nTotal due: USD 480"
        )
        self.assertEqual((rw4["l3_currency"], rw4["l3_price_orig"]), ("USD", 480.0))

        rw5 = cv.inspect_l3_checkout_text(
            "Student fare CNY 199\nOrder summary\nGrand Total: CNY 2,500\nChecked: 1x23kg"
        )
        self.assertTrue(rw5["restricted_fare_excluded"])
        self.assertEqual((rw5["l3_currency"], rw5["l3_price_orig"], rw5["l3_checked_bag_explicit"]), ("CNY", 2500.0, True))

        rw6 = cv.inspect_l3_checkout_text(
            "Hotel deals\nTotal price USD 129\nOrder summary\nGrand Total: USD 520\nChecked: 1x23kg"
        )
        self.assertEqual((rw6["l3_currency"], rw6["l3_price_orig"], rw6["l3_checked_bag_explicit"]), ("USD", 520.0, True))

    # ------------------------------------------------------------------
    # P0-10: Primary ticket fare extraction on GF & Trip.com (exclude bag fees, preserve true low fares)
    # ------------------------------------------------------------------
    def test_p0_10_primary_fare_extraction_excludes_bag_fees(self) -> None:
        gf_cards = cv.parse_google_flights_cards(
            [
                "10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1200\nChecked bag +€29",
                "10:00 AM – 12:00 PM\nRyanair\n2 hr 00 min\nMAD–BCN\nNonstop\n€29",
            ],
            "2027-02-05",
            "CNY",
        )
        self.assertEqual(len(gf_cards), 2)
        self.assertEqual((gf_cards[0]["currency"], gf_cards[0]["price_orig"]), ("CNY", 1200.0))
        self.assertEqual((gf_cards[1]["currency"], gf_cards[1]["price_orig"]), ("EUR", 29.0))

        tr_cards = cv.parse_trip_com_cards(
            [
                "HK Express\n10:00\nPVG T2\n2h 30m\nDirect\n12:30\nHKG T1\nChecked bag fee HK$50\nHK$500",
                "HK Express\n11:00\nPVG T2\n2h 30m\nDirect\n13:30\nHKG T1\nChecked baggage +HK$50\nHK$480",
            ],
            "2027-02-05",
            page_currency="HKD",
        )
        self.assertEqual(len(tr_cards), 2)
        self.assertEqual((tr_cards[0]["currency"], tr_cards[0]["price_orig"]), ("HKD", 500.0))
        self.assertEqual((tr_cards[1]["currency"], tr_cards[1]["price_orig"]), ("HKD", 480.0))

    # ------------------------------------------------------------------
    # P0-11: GF stops/via parsing (1 stop (DOH), standalone 1 stop + CNY 1200, unknown stops != 0)
    # ------------------------------------------------------------------
    def test_p0_11_gf_stops_and_via_parsing_no_currency_or_fake_nonstop(self) -> None:
        cards = cv.parse_google_flights_cards(
            [
                "10:00 AM – 8:00 PM\nQatar Airways\n16 hr 00 min\nPVG–MAD\n1 stop (DOH)\nCNY 2400",
                "11:00 AM – 9:00 PM\nAir China\n16 hr 00 min\nPVG–MAD\n1 stop\nCNY 1200",
                "12:00 PM – 10:00 PM\nUnknown Layout\n16 hr 00 min\nPVG–MAD\nTransfer via hub\nCNY 1900",
            ],
            "2027-02-05",
            "CNY",
        )
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[0]["stops"], 1)
        self.assertEqual(cards[0]["via_iatas"], ["DOH"])
        self.assertEqual(cards[1]["stops"], 1)
        self.assertEqual(cards[1]["via_iatas"], [], "Currency code CNY must NEVER be parsed as a via airport!")
        self.assertIsNone(cards[2]["stops"], "Unrecognized stop string must NEVER default to stops=0!")
        self.assertTrue(cards[2]["stops_unconfirmed"])

        # Unrecognized stop card MUST go to unverified_browser_leads, NOT fake nonstop REFRESHED!
        def _nav(ws, url, **kw):
            return {
                "title": "Google Flights", "url": url, "text": "PVG MAD CNY 1900 " + "x" * 100,
                "raw_cards": ["12:00 PM – 10:00 PM\nUnknown Layout\n16 hr 00 min\nPVG–MAD\nTransfer via hub\nCNY 1900"],
                "page_currency": "CNY", "ready_complete": True,
            }

        plan = {"google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=unkstop"}]}
        patches = _patch_cdp_env(_nav)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification(plan, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(res["extra_payload"]["itineraries"], [])
        self.assertEqual(len(res["extra_payload"]["unverified_browser_leads"]), 1)

    # ------------------------------------------------------------------
    # P0-12: Separate tickets / self-transfer preservation against SINGLE base template
    # ------------------------------------------------------------------
    def test_p0_12_separate_tickets_never_erased_by_single_base_template(self) -> None:
        base_single = [
            {
                "itinerary_id": "base-single-1",
                "purchase_structure": "SINGLE",
                "legs": [{"segments": [
                    {"dep_iata": "PVG", "arr_iata": "DOH", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T15:00:00", "airline": "QR"},
                    {"dep_iata": "DOH", "arr_iata": "MAD", "dep_local": "2027-02-05T17:00:00", "arr_local": "2027-02-05T22:00:00", "airline": "QR"},
                ]}],
                "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "3500"}],
            }
        ]
        b_idx = cv.index_base_itineraries(base_single)
        sep_card = {
            "source": "Google Flights",
            "dep_iata": "PVG", "arr_iata": "MAD",
            "dep_date": "2027-02-05", "dep_hm": "10:00",
            "arr_date": "2027-02-05", "arr_hm": "22:00",
            "stops": 1, "via_iatas": ["DOH"], "carrier_code": "QR",
            "self_transfer": True, "currency": "CNY", "price_orig": 2600.0,
        }
        self.assertIsNone(cv.match_card_to_base(sep_card, b_idx), "Separate-tickets card must NOT match a SINGLE base template!")

        def _nav(ws, url, **kw):
            return {
                "title": "Google Flights", "url": url, "text": "PVG MAD CNY 2600 " + "x" * 100,
                "raw_cards": ["10:00 AM – 10:00 PM\nQatar Airways\n18 hr 00 min\nPVG–MAD\n1 stop (DOH)\nSeparate tickets\nCNY 2600"],
                "page_currency": "CNY", "ready_complete": True,
            }

        plan = {"google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=sep1"}]}
        patches = _patch_cdp_env(_nav)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification(plan, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_single)

        # Must NOT emit a SINGLE itinerary erasing self_transfer!
        self.assertFalse(any(it.get("purchase_structure") == "SINGLE" for it in res["extra_payload"]["itineraries"]))
        leads = res["extra_payload"]["unverified_browser_leads"]
        self.assertEqual(len(leads), 1)
        self.assertTrue(leads[0]["self_transfer"])
        self.assertEqual(leads[0]["purchase_structure"], "DIY2")

    # ------------------------------------------------------------------
    # P1-A1 (13): CAPTCHA negation & CDN parity with flight_cli.py + hidden DOM container
    # ------------------------------------------------------------------
    def test_p1_13_captcha_negation_cdn_parity_and_hidden_dom(self) -> None:
        self.assertEqual(cv.detect_page_status("Auth", "LOGIN_WALL (not a CAPTCHA)", "https://example.com/login")[0], "LOGIN_WALL")
        self.assertEqual(cv.detect_page_status("Flights", "No reCAPTCHA required for guest checkout. " + "x" * 90, "https://example.com/book")[0], "OK")
        self.assertEqual(cv.detect_page_status("Flights", "Assets served via Cloudflare CDN network. " + "x" * 90, "https://example.com/flights")[0], "OK")
        self.assertEqual(cv.detect_page_status("Email", "Please verify that your email address is valid. " + "x" * 90, "https://example.com")[0], "OK")
        # Genuine Cloudflare challenge MUST still be caught!
        self.assertEqual(cv.detect_page_status("Security", "Cloudflare Turnstile human verification challenge", "https://example.com")[0], "BLOCKED_BY_CAPTCHA")
        # Verify JS source checks visibility/active state instead of naive querySelector('[id*="captcha" i]')
        src_txt = (SCRIPTS_DIR / "cdp_verifier.py").read_text(encoding="utf-8")
        self.assertIn("_isVisibleActive", src_txt)
        self.assertIn("aria-hidden", src_txt)

    # ------------------------------------------------------------------
    # P1-POS (14): Login wall isolation by POS/path prefix on the same host
    # ------------------------------------------------------------------
    def test_p1_14_login_wall_pos_path_prefix_isolation(self) -> None:
        self.assertEqual(cv._login_pos_key_for_url("https://www.xiamenair.com/zh-CN/book"), ("www.xiamenair.com|zh-cn", True))
        self.assertEqual(cv._login_pos_key_for_url("https://www.xiamenair.com/en-US/book"), ("www.xiamenair.com|en-us", True))
        self.assertEqual(cv._login_pos_key_for_url("https://www.xiamenair.com/en-ww/book"), ("www.xiamenair.com|en-ww", True))

        nav_hits: list[str] = []

        def _nav(ws, url, **kw):
            nav_hits.append(url)
            if "/zh-CN/" in url:
                return {"title": "Member Login", "url": "https://www.xiamenair.com/login", "text": "请先登录后查看票价", "ready_complete": True}
            return {"title": "Checkout", "url": url, "text": "Standard Adult Economy Total Price: USD 420 " + "x" * 90, "ready_complete": True}

        base_pos = [
            {
                "itinerary_id": "mf-cn-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MF811", "dep_iata": "PVG", "arr_iata": "AMS", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T17:00:00"}]}],
                "tickets": [{"seller": "XiamenAir CN", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "2800", "booking_url": "https://www.xiamenair.com/zh-CN/book?id=1"}],
            },
            {
                "itinerary_id": "mf-cn-2", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MF813", "dep_iata": "PVG", "arr_iata": "AMS", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T19:00:00"}]}],
                "tickets": [{"seller": "XiamenAir CN", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "2850", "booking_url": "https://www.xiamenair.com/zh-CN/book?id=2"}],
            },
            {
                "itinerary_id": "mf-en-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MF815", "dep_iata": "PVG", "arr_iata": "AMS", "dep_local": "2027-02-05T14:00:00", "arr_local": "2027-02-05T21:00:00"}]}],
                "tickets": [{"seller": "XiamenAir Global", "seller_type": "DIRECT_AIRLINE", "currency": "USD", "price_orig": "410", "booking_url": "https://www.xiamenair.com/en-US/book?id=3"}],
            },
        ]
        patches = _patch_cdp_env(_nav)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_pos, verify_l3=True, max_l3=5)

        self.assertIn("https://www.xiamenair.com/zh-CN/book?id=1", nav_hits)
        self.assertNotIn("https://www.xiamenair.com/zh-CN/book?id=2", nav_hits, "Same /zh-CN POS must be skipped after login wall!")
        self.assertIn("https://www.xiamenair.com/en-US/book?id=3", nav_hits, "Guest /en-US POS on same host MUST NOT be blocked by /zh-CN login wall!")
        st_by_id = {c["itinerary_id"]: c["status"] for c in res["l3_checks"]}
        self.assertEqual(st_by_id["mf-cn-1"], "LOGIN_WALL")
        self.assertEqual(st_by_id["mf-cn-2"], "SKIPPED_HOST_LOGIN_WALL")
        self.assertEqual(st_by_id["mf-en-1"], "OK")

    # ------------------------------------------------------------------
    # P1-Trip (15): Trip.com Cheapest active-tab regex & positive cheapestActive requirement
    # ------------------------------------------------------------------
    def test_p1_15_trip_cheapest_tab_regex_and_positive_confirmation(self) -> None:
        self.assertFalse(cv._is_trip_cheapest_tab_class_active("sort-type inactive"))
        self.assertFalse(cv._is_trip_cheapest_tab_class_active("sort-type unselected"))
        self.assertFalse(cv._is_trip_cheapest_tab_class_active("sort-type flex-container"))
        self.assertFalse(cv._is_trip_cheapest_tab_class_active("sort-type currency-btn"))
        self.assertFalse(cv._is_trip_cheapest_tab_class_active("sort-type active", aria_selected="false"))
        self.assertTrue(cv._is_trip_cheapest_tab_class_active("sort-type active"))
        self.assertTrue(cv._is_trip_cheapest_tab_class_active("sort-type is-selected"))
        self.assertTrue(cv._is_trip_cheapest_tab_class_active("sort-type flex-container", aria_selected="true"))

        # Missing cheapestActive or cheapestActive=False MUST fail reset_confirmed!
        ws_missing = _BaseFakeWS(trip_eval_payload={"heads": ["card"], "sortTabs": ["Cheapest"], "remaining": [], "bodyText": "ok"})
        res_missing = cv._prepare_trip_com_cheapest_view(ws_missing, settle_seconds=0.0)
        self.assertFalse(res_missing["reset_confirmed"])

        ws_false = _BaseFakeWS(trip_eval_payload={"heads": ["card"], "sortTabs": ["Cheapest"], "cheapestActive": False, "remaining": [], "bodyText": "ok"})
        res_false = cv._prepare_trip_com_cheapest_view(ws_false, settle_seconds=0.0)
        self.assertFalse(res_false["reset_confirmed"])

        ws_true = _BaseFakeWS(trip_eval_payload={"heads": ["card"], "sortTabs": ["Cheapest"], "cheapestActive": True, "remaining": [], "bodyText": "ok"})
        res_true = cv._prepare_trip_com_cheapest_view(ws_true, settle_seconds=0.0)
        self.assertTrue(res_true["reset_confirmed"])

    # ------------------------------------------------------------------
    # P1-DualCompare (16): verify_from_plan executes BOTH Rule B and Rule A
    # ------------------------------------------------------------------
    def test_p1_16_dual_compare_executes_both_rule_b_and_rule_a(self) -> None:
        nav_urls: list[str] = []

        def _nav(ws, url, **kw):
            nav_urls.append(url)
            return {"title": "Flights", "url": url, "text": "Flights PVG MAD CN¥2,400 " + "x" * 100, "raw_cards": [], "ready_complete": True}

        dual_json = {
            "search_mode": "dual_compare",
            "query": {"origins": ["PVG"], "destinations": ["MAD"], "departure_date": "2027-02-05"},
            "browser_verification_plan": {
                "google_flights_batches": [
                    {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=ruleB"},
                ],
                "trip_com_interleaved_schedule": [
                    {"hub": "MAD", "route": "PVG->MAD", "best_date": "2027-02-05", "trip_com_url": "https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad&ddate=2027-02-05&src=ruleB"},
                ],
            },
            "browser_only_plan": {
                "stage1_explore_radar": {"urls": [{"route": "PVG->Europe", "url": "https://www.google.com/travel/explore?tfs=ruleA-exp"}]},
                "stage2_deep_dive": {
                    "google_flights_browser_urls": [
                        {"hub": "BCN", "direction_side": "destinations", "anchor_iatas": ["PVG"], "route": "PVG->BCN", "date": "2027-02-05", "url": "https://www.google.com/travel/flights?tfs=ruleA"},
                    ],
                    "trip_com_browser_urls": [
                        {"hub": "BCN", "direction_side": "destinations", "anchor_iatas": ["PVG"], "route": "PVG->BCN", "date": "2027-02-05", "url": "https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=bcn&ddate=2027-02-05&src=ruleA"},
                    ],
                },
            },
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "dual.json"
            p.write_text(json.dumps(dual_json), encoding="utf-8")
            patches = _patch_cdp_env(_nav)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                res = cv.verify_from_plan(plan_path=str(p), max_targets=20, delay_min=0.0, delay_max=0.0)

        self.assertIn("https://www.google.com/travel/flights?tfs=ruleB", nav_urls)
        self.assertIn("https://www.google.com/travel/flights?tfs=ruleA", nav_urls)
        self.assertIn("https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=mad&ddate=2027-02-05&src=ruleB", nav_urls)
        self.assertIn("https://www.trip.com/flights/showfarefirst?dcity=pvg&acity=bcn&ddate=2027-02-05&src=ruleA", nav_urls)
        self.assertEqual(len(res["unexecuted_explore_urls"]), 1)
        self.assertEqual(res["dual_compare_rules"], ["RULE_B_HYBRID", "RULE_A_BROWSER_ONLY"])

    # ------------------------------------------------------------------
    # P1-Dedup (17): Preserve distinct airlines (MU vs CA) at identical time & price
    # ------------------------------------------------------------------
    def test_p1_17_card_dedup_preserves_distinct_airlines_and_baggage(self) -> None:
        def _nav(ws, url, **kw):
            return {
                "title": "Google Flights", "url": url, "text": "PVG MAD CN¥2,400 " + "x" * 100,
                "raw_cards": [
                    "10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,400",
                    "10:00 AM – 6:00 PM\nAir China\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,400",
                    "10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nChecked baggage included\nCN¥2,400",
                ],
                "page_currency": "CNY", "ready_complete": True,
            }

        plan = {"google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=dedup1"}]}
        patches = _patch_cdp_env(_nav)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification(plan, scope="all", delay_min=0.0, delay_max=0.0)

        its = res["extra_payload"]["itineraries"]
        self.assertEqual(len(its), 3, f"MU, CA, and MU+checked-bag must ALL be preserved: {its}")
        sellers = {it["tickets"][0]["seller"] for it in its}
        self.assertIn("Google Flights (China Eastern)", sellers)
        self.assertIn("Google Flights (Air China)", sellers)

    # ------------------------------------------------------------------
    # P1-Baggage (18): GF Checked baggage included, L3 Checked: 1x23kg, sync requested_baggage_included
    # ------------------------------------------------------------------
    def test_p1_18_baggage_gf_l3_and_requested_baggage_included_sync(self) -> None:
        gf_cards = cv.parse_google_flights_cards(
            [
                "10:00 AM – 6:00 PM\nAir China\n14 hr 00 min\nPVG–MAD\nNonstop\nChecked baggage included\nCN¥3,200",
                "11:00 AM – 7:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥3,100",
            ],
            "2027-02-05",
            "CNY",
        )
        self.assertIs(gf_cards[0]["checked_bag"], True)
        self.assertIsNone(gf_cards[1]["checked_bag"], "No baggage badge on GF card should remain unknown (None), not hardcoded False!")

        l3_bag = cv.inspect_l3_checkout_text("Standard Adult Economy Total Price: CN¥3,200\nChecked: 1x23kg\nCarry-on: 1x7kg")
        self.assertIs(l3_bag["l3_checked_bag_explicit"], True)
        self.assertEqual(l3_bag["l3_checked_bag_pieces"], 1)

        def _nav(ws, url, **kw):
            return {
                "title": "Checkout", "url": url,
                "text": "Standard Adult Economy Total Price: CN¥3,200\nChecked: 1x23kg\n" + "x" * 100,
                "ready_complete": True,
            }

        base_bag = [
            {
                "itinerary_id": "bag-sync-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "CA907", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{
                    "seller": "Air China", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "3200",
                    "requested_baggage_included": False, "requested_baggage_fee_orig": "600",
                    "booking_url": "https://www.airchina.com.cn/en-us/book?id=1",
                }],
            }
        ]
        plan_q = {"query": {"origins": ["PVG"], "destinations": ["MAD"], "departure_date": "2027-02-05", "checked_bags": 1}}
        with tempfile.TemporaryDirectory() as td:
            patches = _patch_cdp_env(_nav)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                res = cv.run_cdp_verification(plan_q, scope="all", evidence_dir=Path(td), delay_min=0.0, delay_max=0.0, base_itineraries=base_bag, verify_l3=True, max_l3=2)

        l3_it = next(it for it in res["extra_payload"]["itineraries"] if it["itinerary_id"].startswith("l3-verified-"))
        tk = l3_it["tickets"][0]
        self.assertIs(tk["checked_bag_included"], True)
        self.assertIs(tk["checked_baggage_included"], True)
        self.assertIs(tk["requested_baggage_included"], True, "Stale requested_baggage_included=False MUST be updated to True when L3 confirms 1x23kg!")
        self.assertNotIn("requested_baggage_fee_orig", tk)

    # ------------------------------------------------------------------
    # P1-Coverage (19): Terminal failures in main task or L3 MUST set coverage_incomplete=True / PARTIAL
    # ------------------------------------------------------------------
    def test_p1_19_coverage_incomplete_includes_main_and_l3_terminal_failures(self) -> None:
        single_plan = {
            "google_flights_batches": [
                {"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=single1"},
            ]
        }
        for label, nav_fn in (
            ("CAPTCHA", lambda ws, u, **kw: {"title": "Verify", "url": "https://www.google.com/captcha", "text": "", "raw_cards": [], "ready_complete": False}),
            ("LOGIN_WALL", lambda ws, u, **kw: {"title": "Login", "url": u, "text": "Sign in to continue", "raw_cards": [], "ready_complete": True}),
            ("TIMEOUT", lambda ws, u, **kw: (_ for _ in ()).throw(TimeoutError("timed out"))),
        ):
            patches = _patch_cdp_env(nav_fn)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                res = cv.run_cdp_verification(single_plan, scope="all", delay_min=0.0, delay_max=0.0)
            self.assertEqual(res["status"], "PARTIAL", f"Single-task {label} must NEVER report COMPLETED!")
            self.assertTrue(res["coverage_incomplete"], f"Single-task {label} must set coverage_incomplete=True!")
            self.assertGreaterEqual(res["failed_checks_count"], 1)

        # Single L3 terminal failure must also mark PARTIAL!
        base_l3 = [{
            "itinerary_id": "l3-fail-1", "purchase_structure": "SINGLE",
            "legs": [{"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{"seller": "CEAir", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "2500", "booking_url": "https://global.ceair.com/book?x=1"}],
        }]
        patches_l3 = _patch_cdp_env(lambda ws, u, **kw: (_ for _ in ()).throw(TimeoutError("l3 timeout")))
        with patches_l3[0], patches_l3[1], patches_l3[2], patches_l3[3], patches_l3[4], patches_l3[5]:
            res_l3 = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_l3, verify_l3=True, max_l3=2)
        self.assertEqual(res_l3["status"], "PARTIAL")
        self.assertTrue(res_l3["coverage_incomplete"])
        self.assertEqual(res_l3["failed_l3_checks_count"], 1)

    # ------------------------------------------------------------------
    # P1-HiddenCity (20): Negated phrases + per-ticket scoping without mutating unrelated sibling tickets
    # ------------------------------------------------------------------
    def test_p1_20_hidden_city_negation_and_ticket_scoped_propagation(self) -> None:
        neg_diag = cv.inspect_l3_checkout_text("No hidden-city ticket. No self-transfer. Total Price: CN¥2,400")
        self.assertFalse(neg_diag["hidden_city"])
        self.assertFalse(neg_diag["self_transfer_recheck"])

        diy_it = {
            "itinerary_id": "diy-2tk-hc",
            "purchase_structure": "DIY2",
            "legs": [{"leg_id": "out", "segments": [
                {"operating_flight_no": "MU101", "dep_iata": "PVG", "arr_iata": "LHR", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T16:00:00"},
                {"operating_flight_no": "BA444", "dep_iata": "LHR", "arr_iata": "MAD", "dep_local": "2027-02-05T20:00:00", "arr_local": "2027-02-05T23:00:00", "self_transfer": True},
            ]}],
            "tickets": [
                {"ticket_no": 1, "seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2000", "segment_indices": [0], "booking_url": "https://www.kiwi.com/book1", "checked_bag_included": True},
                {"ticket_no": 2, "seller": "British Airways", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "900", "segment_indices": [1], "booking_url": "https://www.ba.com/book2", "checked_bag_included": True, "checked_baggage_included": True, "baggage_summary": "1x23kg checked included"},
            ],
        }
        # Direct clone=True propagation: MUST NOT mutate original diy_it OR taint BA444 ticket!
        props = cv.propagate_hidden_city_to_siblings([diy_it], {("MU101", "2027-02-05")}, final_dest_by_flight={("MU101", "2027-02-05"): "DUB"}, clone=True)
        self.assertEqual(len(props), 1)
        self.assertIsNot(props[0], diy_it)
        self.assertNotIn("hidden_city", diy_it)
        self.assertTrue(props[0]["tickets"][0]["hidden_city"])
        self.assertFalse(props[0]["tickets"][0]["checked_bag_included"])
        # BA444 ticket MUST remain clean with checked_bag_included=True!
        self.assertFalse(props[0]["tickets"][1].get("hidden_city", False))
        self.assertTrue(props[0]["tickets"][1]["checked_bag_included"])
        self.assertEqual(props[0]["tickets"][1]["baggage_summary"], "1x23kg checked included")

        # Full L3 E2E: already-L3-verified itinerary must NOT be appended a second time as contradictory sibling!
        def _nav_hc(ws, url, **kw):
            if "kiwi.com" in url:
                return {"title": "Kiwi", "url": url, "text": "Hidden-city ticket finishes in Dublin, get off at layover. Total Price CN¥2,050 " + "x" * 80, "ready_complete": True}
            return {"title": "BA", "url": url, "text": "Standard Adult Economy Total Price CN¥910\nChecked: 1x23kg " + "x" * 80, "ready_complete": True}

        patches = _patch_cdp_env(_nav_hc)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=[diy_it], verify_l3=True, max_l3=4)
        # Original base object untouched, and NO duplicate original-ID itinerary emitted!
        self.assertNotIn("hidden_city", diy_it)
        out_ids = [it["itinerary_id"] for it in res["extra_payload"]["itineraries"]]
        self.assertEqual(len(out_ids), 1)
        self.assertTrue(out_ids[0].startswith("l3-verified-"))
        self.assertTrue(res["extra_payload"]["itineraries"][0]["tickets"][0]["hidden_city"])
        self.assertFalse(res["extra_payload"]["itineraries"][0]["tickets"][1]["hidden_city"])
        self.assertTrue(res["extra_payload"]["itineraries"][0]["tickets"][1]["checked_bag_included"])

    # ------------------------------------------------------------------
    # P1-Direction/Endpoints (21): PVG,SHA->MAD not flipped, RT outbound indexing, GF endpoint check
    # ------------------------------------------------------------------
    def test_p1_21_direction_inference_rt_base_indexing_and_gf_endpoint_guard(self) -> None:
        # 1. PVG,SHA -> MAD with is_reverse_region=False (and even omitted!) MUST stay forward ("destinations"), hub="MAD"!
        hub_f, dir_f, anc_f = cv._infer_route_hub_and_dir(
            "PVG->MAD",
            {"origins": ["PVG", "SHA"], "destinations": ["MAD"], "is_reverse_region": False},
        )
        self.assertEqual((hub_f, dir_f), ("MAD", "destinations"))
        self.assertEqual(sorted(anc_f), ["PVG", "SHA"])

        hub_f2, dir_f2, anc_f2 = cv._infer_route_hub_and_dir(
            "PVG->MAD",
            {"origins": ["PVG", "SHA"], "destinations": ["MAD"]},
        )
        self.assertEqual((hub_f2, dir_f2), ("MAD", "destinations"))
        self.assertEqual(sorted(anc_f2), ["PVG", "SHA"])

        # 2. RT base itinerary PVG->MAD + MAD->PVG indexed by outbound leg (PVG->MAD) AND checks return date!
        rt_base = [{
            "itinerary_id": "rt-base-1",
            "purchase_structure": "SINGLE",
            "legs": [
                {"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00", "airline": "MU"}]},
                {"leg_id": "in", "segments": [{"dep_iata": "MAD", "arr_iata": "PVG", "dep_local": "2027-02-20T12:00:00", "arr_local": "2027-02-21T06:00:00", "airline": "MU"}]},
            ],
            "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "4200"}],
        }]
        b_idx = cv.index_base_itineraries(rt_base)
        self.assertIn(("PVG", "MAD", "2027-02-05", "10:00", "2027-02-05", "18:00"), b_idx["by_exact"])
        card_rt_ok = {"dep_iata": "PVG", "arr_iata": "MAD", "dep_date": "2027-02-05", "ret_date": "2027-02-20", "dep_hm": "10:00", "arr_date": "2027-02-05", "arr_hm": "18:00", "stops": 0, "carrier_code": "MU"}
        card_rt_wrong_ret = {**card_rt_ok, "ret_date": "2027-02-18"}
        self.assertIsNotNone(cv.match_card_to_base(card_rt_ok, b_idx))
        self.assertIsNone(cv.match_card_to_base(card_rt_wrong_ret, b_idx), "Mismatched return date must NEVER match RT base!")

        # 3. GF card endpoint guard: PVG->BCN task returning PVG->MAD card must NOT mark BCN PRICED or emit REFRESHED MAD!
        def _nav_wrong_arr(ws, url, **kw):
            return {
                "title": "Google Flights", "url": url, "text": "PVG MAD CN¥2,100 " + "x" * 100,
                "raw_cards": ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCN¥2,100"],
                "page_currency": "CNY", "ready_complete": True,
            }

        plan_bcn = {"google_flights_batches": [{"batch_no": 1, "direction_side": "destinations", "origins": ["PVG"], "destinations": ["BCN"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=bcn1"}]}
        patches = _patch_cdp_env(_nav_wrong_arr)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res_bcn = cv.run_cdp_verification(plan_bcn, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(res_bcn["extra_payload"]["itineraries"], [])
        self.assertEqual(res_bcn["checks"][0]["cards_parsed"], 0)
        self.assertEqual(res_bcn["checks"][0]["out_of_scope_cards"], 1)
        self.assertNotEqual(res_bcn["extra_payload"]["coverage"][0]["status"], "PRICED")
        self.assertEqual(len(res_bcn["extra_payload"]["unverified_browser_leads"]), 1)
        self.assertEqual(res_bcn["extra_payload"]["unverified_browser_leads"][0]["status"], "OUT_OF_SCOPE_EXPANSION_LEAD")

    # ------------------------------------------------------------------
    # Bonus CDP P1s (#21 CARD_PARSE_FAILED & 504, #22 RT unknown return time, #25 max_l3 retry cap)
    # ------------------------------------------------------------------
    def test_bonus_p1_parse_failed_504_rt_unknown_time_and_max_l3_budget(self) -> None:
        # #21a: HTTP 504 Gateway Timeout -> 1x backoff retry -> TIMEOUT_RETRY_EXHAUSTED (NOT OK/NO_FARE!)
        self.assertEqual(cv.detect_page_status("504 Gateway Timeout", "HTTP Error 504 Gateway Timeout " + "x" * 120)[0], "TRANSIENT_HTTP_ERROR")
        hits_504 = {"n": 0}

        def _nav_504(ws, url, **kw):
            hits_504["n"] += 1
            return {"title": "504", "url": url, "text": "HTTP ERROR 504 Gateway Timeout " + "x" * 120, "raw_cards": [], "ready_complete": True}

        plan_1 = {"google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=g504"}]}
        patches = _patch_cdp_env(_nav_504)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            r504 = cv.run_cdp_verification(plan_1, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(hits_504["n"], 2)
        self.assertEqual(r504["checks"][0]["status"], "TIMEOUT_RETRY_EXHAUSTED")
        self.assertEqual(r504["status"], "PARTIAL")

        # #21b: Raw DOM cards present with drifted time format -> CARD_PARSE_FAILED + PARTIAL (NOT NO_FARE!)
        def _nav_drift(ws, url, **kw):
            return {
                "title": "Google Flights", "url": url, "text": "PVG MAD CNY 999 " + "x" * 100,
                "raw_cards": ["Morning dep -> Evening arr\nAirline\nPVG–MAD\nNonstop\nCNY 999"],
                "page_currency": "CNY", "ready_complete": True,
            }

        patches_d = _patch_cdp_env(_nav_drift)
        with patches_d[0], patches_d[1], patches_d[2], patches_d[3], patches_d[4], patches_d[5]:
            r_drift = cv.run_cdp_verification(plan_1, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(r_drift["checks"][0]["status"], "CARD_PARSE_FAILED")
        self.assertEqual(r_drift["extra_payload"]["coverage"][0]["status"], "CARD_PARSE_FAILED")
        self.assertEqual(r_drift["status"], "PARTIAL")

        # #22: Regional RT dynamic shortlist MUST NOT fabricate 22:00 return arrival that excludes OTP ¥888 at arrive_before=22:00!
        def _nav_rt_otp(ws, url, **kw):
            if "google.com" in url:
                return {
                    "title": "Google Flights", "url": url, "text": "PVG OTP CN¥888 " + "x" * 100,
                    "raw_cards": ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–OTP\nNonstop\nCN¥888"],
                    "page_currency": "CNY", "ready_complete": True,
                }
            return {"title": "Trip.com", "url": url, "text": "Trip.com " + "x" * 100, "raw_cards": [], "ready_complete": True}

        plan_reg_rt = {
            "query": {
                "origins": ["PVG"],
                "destinations": list(se.REGION_PRESETS["EUROPE"]),
                "departure_date": "2027-02-05",
                "return_date": "2027-02-12",
                "arrive_before_local": "2027-02-12T22:00:00",
                "arrive_before_tz": "Asia/Shanghai",
            },
            "google_flights_batches": [
                {"batch_no": 1, "direction_side": "destinations", "origins": ["PVG"], "gf_origin_tokens": ["PVG"], "destinations": ["OTP"], "dates": ["2027-02-05"], "return_dates": ["2027-02-12"], "google_flights_url": "https://www.google.com/travel/flights?tfs=otp-rt"},
            ],
        }
        patches_rt = _patch_cdp_env(_nav_rt_otp)
        with patches_rt[0], patches_rt[1], patches_rt[2], patches_rt[3], patches_rt[4], patches_rt[5]:
            r_otp = cv.run_cdp_verification(plan_reg_rt, scope="all", max_items=30, delay_min=0.0, delay_max=0.0)
        trip_hubs_selected = {c.get("hub") for c in r_otp["checks"] if c.get("source") == "Trip.com"}
        self.assertIn("OTP", trip_hubs_selected, f"OTP ¥888 must NOT be excluded by fabricated 22:00 return arrival: {trip_hubs_selected}")

        # #25: max_l3=1 with pure timeout MUST execute strictly <=1 navigation (NEVER 2)!
        l3_nav_cnt = {"n": 0}

        def _nav_l3_to(ws, url, **kw):
            l3_nav_cnt["n"] += 1
            raise TimeoutError("l3 timeout")

        base_2 = [
            {
                "itinerary_id": "kw-to-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU1", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2100", "booking_url": "https://www.kiwi.com/book-to1"}],
            },
            {
                "itinerary_id": "kw-to-2", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU2", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T12:00:00", "arr_local": "2027-02-05T20:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2200", "booking_url": "https://www.kiwi.com/book-to2"}],
            },
        ]
        patches_cap = _patch_cdp_env(_nav_l3_to)
        with patches_cap[0], patches_cap[1], patches_cap[2], patches_cap[3], patches_cap[4], patches_cap[5]:
            r_cap = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_2, verify_l3=True, max_l3=1)
        self.assertEqual(l3_nav_cnt["n"], 1, f"max_l3=1 must NEVER execute 2 navigations on retry; got {l3_nav_cnt['n']}")
        self.assertEqual(len(r_cap["unexecuted_l3_tasks"]), 1)
        self.assertEqual(r_cap["status"], "PARTIAL")

    # ------------------------------------------------------------------
    # Astra R3 P0-1: _is_search_list_url catches Ryanair/Wizz Air/Kiwi search-selection URLs
    # ------------------------------------------------------------------
    def test_astra_p0_1_is_search_list_url_ryanair_wizzair_kiwi(self) -> None:
        for list_url in (
            "https://www.ryanair.com/ie/en/trip/flights/select?adults=1&dateOut=2027-02-05&originIata=STN&destinationIata=MAD",
            "https://wizzair.com/en-gb/booking/select-flight/BUD/LTN/2027-02-05/null/1/0/0/null",
            "https://wizzair.com/#/booking/select-flight/BUD/LTN/2027-02-05/null/1/0/0/null",
            "https://www.kiwi.com/en/search/results/shanghai-china/madrid-spain/2027-02-05/no-return",
            "https://www.kiwi.com/en/search/tiles/shanghai-china/madrid-spain/2027-02-05",
        ):
            self.assertTrue(cv._is_search_list_url(list_url), f"Search/selection URL must be rejected for L3: {list_url}")

        for book_url in (
            "https://www.kiwi.com/deep?token=abc123&affilid=test",
            "https://www.ryanair.com/ie/en/trip/flights/booking?flightKey=FR123",
            "https://wizzair.com/en-gb/booking/passengers",
            "https://wizzair.com/en-gb/booking/checkout",
            "https://www.trip.com/flights/book?token=xyz",
        ):
            self.assertFalse(cv._is_search_list_url(book_url), f"Genuine checkout/booking deeplink must remain allowed: {book_url}")

        # E2E: Base itineraries with Ryanair/Wizz/Kiwi flight-select URLs MUST NOT be verified as BOOKING_CHECKED
        nav_hits: list[str] = []

        def _nav_l3(ws, url, **kw):
            nav_hits.append(url)
            return {"title": "Checkout", "url": url, "text": "Grand Total EUR 49 " + "x" * 100, "ready_complete": True}

        base_select = [
            {
                "itinerary_id": "fr-sel-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "FR101", "dep_iata": "STN", "arr_iata": "MAD", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T11:30:00"}]}],
                "tickets": [{"seller": "Ryanair", "seller_type": "DIRECT_AIRLINE", "currency": "EUR", "price_orig": "49", "booking_url": "https://www.ryanair.com/ie/en/trip/flights/select?originIata=STN&destinationIata=MAD"}],
            },
            {
                "itinerary_id": "w6-sel-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "W62201", "dep_iata": "BUD", "arr_iata": "LTN", "dep_local": "2027-02-05T08:00:00", "arr_local": "2027-02-05T10:00:00"}]}],
                "tickets": [{"seller": "Wizz Air", "seller_type": "DIRECT_AIRLINE", "currency": "EUR", "price_orig": "39", "booking_url": "https://wizzair.com/en-gb/booking/select-flight/BUD/LTN/2027-02-05/null/1/0/0/null"}],
            },
            {
                "itinerary_id": "kw-sel-1", "purchase_structure": "SINGLE",
                "legs": [{"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
                "tickets": [{"seller": "Kiwi.com", "seller_type": "OTA", "currency": "CNY", "price_orig": "2100", "booking_url": "https://www.kiwi.com/en/search/results/shanghai-china/madrid-spain/2027-02-05"}],
            },
        ]
        patches = _patch_cdp_env(_nav_l3)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_select, verify_l3=True, max_l3=5)
        self.assertEqual(nav_hits, [], f"Search-list URLs must NEVER be navigated for L3: {nav_hits}")
        self.assertEqual(len(res["l3_checks"]), 3)
        self.assertTrue(all(c["status"] == "REJECTED_SEARCH_LIST_PAGE" for c in res["l3_checks"]))
        self.assertEqual(res["extra_payload"]["itineraries"], [])

    # ------------------------------------------------------------------
    # Astra R3 P0-2: Adjacent currency codes (CNY1200/EUR420) & included-baggage fare lines
    # ------------------------------------------------------------------
    def test_astra_p0_2_adjacent_currency_and_included_baggage_fare_lines(self) -> None:
        gf_cards = cv.parse_google_flights_cards(
            [
                "10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY1200",
                "10:30 AM – 6:30 PM\nIberia\n14 hr 00 min\nPVG–MAD\nNonstop\nEUR420",
                "11:00 AM – 7:00 PM\nAir China\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1200 incl. checked baggage",
                "11:30 AM – 7:30 PM\nAir China\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1250 checked baggage included",
                "12:00 PM – 8:00 PM\nChina Southern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1300 含托运行李",
                "12:30 PM – 8:30 PM\nRyanair\n2 hr 30 min\nSTN–MAD\nNonstop\n€49\nChecked bag +€29",
            ],
            "2027-02-05",
            "CNY",
        )
        self.assertEqual(len(gf_cards), 6)
        self.assertEqual((gf_cards[0]["currency"], gf_cards[0]["price_orig"]), ("CNY", 1200.0))
        self.assertEqual((gf_cards[1]["currency"], gf_cards[1]["price_orig"]), ("EUR", 420.0))
        self.assertEqual((gf_cards[2]["currency"], gf_cards[2]["price_orig"]), ("CNY", 1200.0))
        self.assertIs(gf_cards[2]["checked_bag"], True)
        self.assertEqual((gf_cards[3]["currency"], gf_cards[3]["price_orig"]), ("CNY", 1250.0))
        self.assertIs(gf_cards[3]["checked_bag"], True)
        self.assertEqual((gf_cards[4]["currency"], gf_cards[4]["price_orig"]), ("CNY", 1300.0))
        self.assertIs(gf_cards[4]["checked_bag"], True)
        self.assertEqual((gf_cards[5]["currency"], gf_cards[5]["price_orig"]), ("EUR", 49.0))

        # Explicit extra-bag fee on a line mentioning included baggage must still be skipped
        p_mixed = cv._extract_primary_card_price(["CNY 1200", "Checked baggage included · Extra bag fee CNY 199"], page_currency="CNY")
        self.assertEqual(p_mixed, ("CNY", 1200.0))

        # L3 checkout also parses adjacent currency codes
        l3_adj = cv.inspect_l3_checkout_text("Grand total CNY1200")
        self.assertEqual((l3_adj["l3_currency"], l3_adj["l3_price_orig"]), ("CNY", 1200.0))
        l3_lock_adj = cv.inspect_l3_checkout_text("Locked price of EUR420")
        self.assertEqual((l3_lock_adj["l3_currency"], l3_lock_adj["l3_price_orig"]), ("EUR", 420.0))

    # ------------------------------------------------------------------
    # Astra R3 P0-3: Multi-line add-on fee label + amount on adjacent lines
    # ------------------------------------------------------------------
    def test_astra_p0_3_multiline_addon_fee_label_and_amount(self) -> None:
        gf_cards = cv.parse_google_flights_cards(
            ["10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1200\nChecked bag fee\nCNY 129"],
            "2027-02-05",
            "CNY",
        )
        self.assertEqual(len(gf_cards), 1)
        self.assertEqual((gf_cards[0]["currency"], gf_cards[0]["price_orig"]), ("CNY", 1200.0))

        trip_cards = cv.parse_trip_com_cards(
            [
                "Air China\n10:00\nPVG\n18:00\nMAD\nNonstop\nChecked bag fee\nHK$50\nHK$500",
                "Air China\n11:00\nPVG\n19:00\nMAD\nNonstop\nChecked baggage not included\nHK$500",
            ],
            "2027-02-05",
            expected_dep_iata="PVG",
            allowed_arr_iatas={"MAD"},
            page_currency="HKD",
        )
        self.assertEqual(len(trip_cards), 2)
        self.assertEqual((trip_cards[0]["currency"], trip_cards[0]["price_orig"]), ("HKD", 500.0))
        self.assertEqual((trip_cards[1]["currency"], trip_cards[1]["price_orig"]), ("HKD", 500.0))
        self.assertIs(trip_cards[1]["checked_bag"], False)

    # ------------------------------------------------------------------
    # Astra R3 P0-4: Explicit excl. taxes beats "total price", and multi-line separate taxes detected
    # ------------------------------------------------------------------
    def test_astra_p0_4_l3_excl_taxes_and_multiline_separate_taxes(self) -> None:
        r_excl = cv.inspect_l3_checkout_text("Total price (excl. taxes) CNY 321\nTaxes & fees CNY 279")
        self.assertIsNone(r_excl["l3_price_orig"])
        self.assertIsNone(r_excl["l3_currency"])

        r_lock_excl = cv.inspect_l3_checkout_text("Locked price of CNY 321 (excl. taxes)\nTaxes & fees CNY 279")
        self.assertIsNone(r_lock_excl["l3_price_orig"])

        r_ml_tax = cv.inspect_l3_checkout_text("Adult fare CNY 321\nTaxes & fees\nCNY 279")
        self.assertIsNone(r_ml_tax["l3_price_orig"])
        self.assertIsNone(r_ml_tax["l3_currency"])

        # Once a genuine taxes-included total is present, accept ONLY that total (600)
        r_with_incl = cv.inspect_l3_checkout_text(
            "Total price (excl. taxes) CNY 321\nTaxes & fees\nCNY 279\nFlight Total (incl. taxes) CNY 600"
        )
        self.assertEqual((r_with_incl["l3_currency"], r_with_incl["l3_price_orig"]), ("CNY", 600.0))

    # ------------------------------------------------------------------
    # Astra R3 P0-5: Passenger-count / passenger-details headings MUST NOT exit restricted group
    # ------------------------------------------------------------------
    def test_astra_p0_5_l3_restricted_group_not_reset_by_passenger_labels(self) -> None:
        r_55 = cv.inspect_l3_checkout_text("55+ only\n1 adult passenger\nTotal price CNY 199")
        self.assertTrue(r_55["restricted_fare_excluded"])
        self.assertIsNone(r_55["l3_price_orig"])

        r_stu = cv.inspect_l3_checkout_text("Student only\nAdult passenger details\nTotal price CNY 199")
        self.assertTrue(r_stu["restricted_fare_excluded"])
        self.assertIsNone(r_stu["l3_price_orig"])

        # Explicit unrestricted Adult fare family heading DOES exit restricted group cleanly
        r_std = cv.inspect_l3_checkout_text("55+ only\n1 adult passenger\nTotal price CNY 199\nStandard Adult\nTotal price CNY 1200")
        self.assertTrue(r_std["restricted_fare_excluded"])
        self.assertEqual((r_std["l3_currency"], r_std["l3_price_orig"]), ("CNY", 1200.0))

        r_eco = cv.inspect_l3_checkout_text("Student only\nAdult passenger details\nTotal price CNY 199\nEconomy Classic\nTotal price CNY 1350")
        self.assertTrue(r_eco["restricted_fare_excluded"])
        self.assertEqual((r_eco["l3_currency"], r_eco["l3_price_orig"]), ("CNY", 1350.0))

    # ------------------------------------------------------------------
    # Astra R3 P0-6: Chinese non-flight promos + Hotel deals Locked price + top-nav preservation (#13)
    # ------------------------------------------------------------------
    def test_astra_p0_6_l3_chinese_promos_and_locked_price_under_hotel_deals(self) -> None:
        for label, txt in (
            ("cn_hotel_standalone", "Flight total CNY 1200\n酒店\n总价 CNY 1699"),
            ("cn_hotel_pkg", "Flight total CNY 1200\n酒店套餐\n总价 CNY 1699"),
            ("cn_car_rental", "Flight total CNY 1200\n租车\n总价 CNY 399"),
            ("cn_transfer", "Flight total CNY 1200\n接送机\n总价 CNY 199"),
            ("cn_insurance", "Flight total CNY 1200\n旅行保险\n总价 CNY 80"),
            ("hotel_deals_locked", "Flight total CNY 1200\nHotel deals\nLocked price of CNY 199"),
        ):
            res = cv.inspect_l3_checkout_text(txt)
            self.assertEqual(
                (res["l3_currency"], res["l3_price_orig"]),
                ("CNY", 1200.0),
                f"{label} must keep flight total 1200 and ignore non-flight promo price: {res}",
            )

        # Preserve #13 top-nav checks (both Chinese & English nav bars) + standalone Kiwi Locked price
        for label, txt, exp_val in (
            ("cn_nav_route", "机票\n酒店\n火车票\n租车\nPVG -> MAD\n总价 CNY 2,850", 2850.0),
            ("cn_nav_order", "机票\n酒店\n火车票\n租车\n订单明细\n总价 CNY 2,850", 2850.0),
            ("en_nav_route", "Flights\nHotels\nTrains\nCars\nPVG -> MAD\nTotal price: CNY 2,850", 2850.0),
            ("kiwi_locked_standalone", "Travel hack: Hidden-city ticket. Locked price of ¥2,158", 2158.0),
        ):
            res = cv.inspect_l3_checkout_text(txt)
            self.assertEqual(res["l3_price_orig"], exp_val, f"{label} regression: {res}")

    # ------------------------------------------------------------------
    # Astra R3 P1-1: Rule A open-jaw INBOUND_ONE_WAY direction_side & Trip.com card parsing
    # ------------------------------------------------------------------
    def test_astra_p1_1_rule_a_open_jaw_inbound_one_way_direction_side(self) -> None:
        bo_plan = se.build_browser_only_plan(
            origins=["PVG"], destinations=["MAD"], departure_date="2027-02-05", return_date="2027-02-12", open_jaw=True
        )
        bo_plan["query"] = {"origins": ["PVG"], "destinations": ["MAD"], "departure_date": "2027-02-05", "return_date": "2027-02-12"}
        tasks = cv.collect_plan_tasks(bo_plan, scope="all", max_items=20)
        trip_in = [t for t in tasks if t["source"] == "Trip.com" and t.get("leg") == "INBOUND_ONE_WAY"]
        self.assertEqual(len(trip_in), 1)
        self.assertEqual(trip_in[0]["route"], "MAD->PVG")
        self.assertEqual(trip_in[0]["direction_side"], "origins", "Inbound MAD->PVG must use direction_side='origins', not outbound 'destinations'!")

        gf_in = [t for t in tasks if t["source"] == "Google Flights" and t.get("route") == "MAD->PVG"]
        self.assertEqual(len(gf_in), 1)
        self.assertEqual(gf_in[0]["direction_side"], "origins")
        self.assertEqual(gf_in[0]["origins"], ["MAD"])
        self.assertEqual(gf_in[0]["destinations"], ["PVG"])

        # E2E: Simulated Trip.com MAD->PVG inbound card parses cleanly instead of CARD_PARSE_FAILED!
        trip_only_plan = {
            "query": bo_plan["query"],
            "stage2_deep_dive": {"trip_com_browser_urls": [u for u in bo_plan["stage2_deep_dive"]["trip_com_browser_urls"] if u["kind"] == "INBOUND_ONE_WAY"]},
        }
        inbound_card = "China Eastern\n12:00\nMAD\n12h 30m\nNonstop\n07:30\n+1\nPVG\nCN¥2,150"

        def _nav_tr(ws, url, **kw):
            return {"title": "Trip.com", "url": url, "text": "Trip.com MAD PVG CN¥2,150 " + "x" * 100, "raw_cards": [inbound_card], "page_currency": "CNY", "ready_complete": True}

        class _InboundTripWS(_BaseFakeWS):
            def __init__(self, *args, **kwargs):
                super().__init__(
                    *args,
                    trip_eval_payload={
                        "heads": [inbound_card],
                        "sortTabs": ["Cheapest"],
                        "cheapestActive": True,
                        "hasCaptchaDom": False,
                        "remaining": [],
                        "bodyText": "Trip.com MAD PVG CN¥2,150 " + "x" * 100,
                        "url": "https://www.trip.com/flights/showfarefirst?dcity=mad&acity=pvg&ddate=2027-02-12",
                        "title": "Trip.com",
                    },
                    **kwargs,
                )

        patches = _patch_cdp_env(_nav_tr, ws_cls=_InboundTripWS)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            res = cv.run_cdp_verification(trip_only_plan, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(res["checks"][0]["status"], "OK")
        self.assertEqual(res["checks"][0]["cards_parsed"], 1)
        its = res["extra_payload"]["itineraries"]
        self.assertEqual(len(its), 1)
        seg = its[0]["legs"][0]["segments"][0]
        self.assertEqual((seg["dep_iata"], seg["arr_iata"]), ("MAD", "PVG"))

    # ------------------------------------------------------------------
    # Astra R3 P1-2: RT match_card_to_base verifies return-leg endpoints (rejects BCN->PVG for PVG<->MAD)
    # ------------------------------------------------------------------
    def test_astra_p1_2_rt_match_card_to_base_verifies_return_leg_endpoints(self) -> None:
        base_open_jaw = [{
            "itinerary_id": "rt-oj-bcn", "purchase_structure": "SINGLE",
            "legs": [
                {"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00", "airline": "MU"}]},
                {"leg_id": "in", "segments": [{"dep_iata": "BCN", "arr_iata": "PVG", "dep_local": "2027-02-20T12:00:00", "arr_local": "2027-02-21T06:00:00", "airline": "MU"}]},
            ],
            "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "4100"}],
        }]
        base_metro_ok = [{
            "itinerary_id": "rt-mad-sha", "purchase_structure": "SINGLE",
            "legs": [
                {"leg_id": "out", "segments": [{"dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00", "airline": "MU"}]},
                {"leg_id": "in", "segments": [{"dep_iata": "MAD", "arr_iata": "SHA", "dep_local": "2027-02-20T12:00:00", "arr_local": "2027-02-21T06:00:00", "airline": "MU"}]},
            ],
            "tickets": [{"seller": "Kiwi.com", "currency": "CNY", "price_orig": "4200"}],
        }]
        rt_card = {
            "dep_iata": "PVG", "arr_iata": "MAD", "dep_date": "2027-02-05", "ret_date": "2027-02-20",
            "dep_hm": "10:00", "arr_date": "2027-02-05", "arr_hm": "18:00", "stops": 0, "carrier_code": "MU",
        }
        self.assertIsNone(
            cv.match_card_to_base(rt_card, cv.index_base_itineraries(base_open_jaw)),
            "PVG<->MAD RT card must NEVER match an open-jaw base whose return leg departs BCN!",
        )
        matched = cv.match_card_to_base(rt_card, cv.index_base_itineraries(base_metro_ok))
        self.assertIsNotNone(matched, "Same-metro SHA return leg for PVG<->MAD RT card should still match")
        self.assertEqual(matched["itinerary_id"], "rt-mad-sha")

    # ------------------------------------------------------------------
    # Astra R3 P1-3: PARSE_UNCONFIRMED & L3 PRICE_NOT_CONFIRMED propagate into PARTIAL / coverage_incomplete
    # ------------------------------------------------------------------
    def test_astra_p1_3_parse_unconfirmed_and_l3_price_not_confirmed_mark_partial(self) -> None:
        # 1. Main GF task with empty raw_cards and price text in body -> PARSE_UNCONFIRMED -> PARTIAL!
        def _nav_unconf(ws, url, **kw):
            return {"title": "Google Flights", "url": url, "text": "Flights PVG MAD CNY 1200 " + "x" * 100, "raw_cards": [], "ready_complete": True}

        gf_plan = {"google_flights_batches": [{"batch_no": 1, "origins": ["PVG"], "destinations": ["MAD"], "dates": ["2027-02-05"], "google_flights_url": "https://www.google.com/travel/flights?tfs=unconf1"}]}
        patches_u = _patch_cdp_env(_nav_unconf)
        with patches_u[0], patches_u[1], patches_u[2], patches_u[3], patches_u[4], patches_u[5]:
            res_u = cv.run_cdp_verification(gf_plan, scope="all", delay_min=0.0, delay_max=0.0)
        self.assertEqual(res_u["checks"][0]["coverage_status"], "PARSE_UNCONFIRMED")
        self.assertEqual(res_u["extra_payload"]["coverage"][0]["status"], "PARSE_UNCONFIRMED")
        self.assertEqual(res_u["failed_checks_count"], 1)
        self.assertTrue(res_u["coverage_incomplete"])
        self.assertEqual(res_u["status"], "PARTIAL")

        # 2. L3 checkout page showing only tax-excluded base fare + separate taxes -> PRICE_NOT_CONFIRMED -> PARTIAL & mandatory_fee preserved!
        def _nav_l3_unconf(ws, url, **kw):
            return {
                "title": "Checkout", "url": url,
                "text": "Total price (excl. taxes) CNY 321\nTaxes & fees CNY 279\n" + "x" * 100,
                "ready_complete": True,
            }

        base_fee = [{
            "itinerary_id": "fee-keep-1", "purchase_structure": "SINGLE",
            "legs": [{"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T10:00:00", "arr_local": "2027-02-05T18:00:00"}]}],
            "tickets": [{
                "seller": "CEAir", "seller_type": "DIRECT_AIRLINE", "currency": "CNY", "price_orig": "321",
                "mandatory_fee_orig": "279", "booking_url": "https://global.ceair.com/en-us/book?id=fee1",
            }],
        }]
        patches_l = _patch_cdp_env(_nav_l3_unconf)
        with patches_l[0], patches_l[1], patches_l[2], patches_l[3], patches_l[4], patches_l[5]:
            res_l = cv.run_cdp_verification({}, scope="all", delay_min=0.0, delay_max=0.0, base_itineraries=base_fee, verify_l3=True, max_l3=2)
        self.assertEqual(len(res_l["l3_checks"]), 1)
        self.assertEqual(res_l["l3_checks"][0]["status"], "PRICE_NOT_CONFIRMED")
        self.assertEqual(res_l["failed_l3_checks_count"], 1)
        self.assertEqual(len(res_l["unexecuted_l3_tasks"]), 1)
        self.assertTrue(res_l["coverage_incomplete"])
        self.assertEqual(res_l["status"], "PARTIAL")
        self.assertEqual(res_l["extra_payload"]["itineraries"], [], "Unconfirmed L3 fare must NEVER emit a BOOKING_CHECKED itinerary!")
        self.assertEqual(base_fee[0]["tickets"][0]["mandatory_fee_orig"], "279", "Original mandatory_fee_orig must NEVER be cleared!")

    # ------------------------------------------------------------------
    # Astra R2-P0-1: _extract_primary_card_price heading-only plural fees, free/policy exclusion & primary ticket override
    # ------------------------------------------------------------------
    def test_astra_r2_p0_1_card_pending_addon_fee_policy_free_and_plural(self) -> None:
        self.assertEqual(
            cv._extract_primary_card_price(["Free seat selection", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Checked bag fee applies", "Total price CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Checked bag fees may apply", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        # Even after a real heading label, an explicit main ticket total keyword must NOT be discarded
        self.assertEqual(
            cv._extract_primary_card_price(["Checked bag fee", "Total price CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        # Plural "Checked bag fees" followed by standalone fee amount MUST still discard 129 and keep 1200
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200", "Checked bag fees", "CNY 129"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        gf_cards = cv.parse_google_flights_cards(
            [
                "10:00 AM – 6:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nFree seat selection\nCNY 1200",
                "10:30 AM – 6:30 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nChecked bag fee applies\nTotal price CNY 1200",
                "11:00 AM – 7:00 PM\nChina Eastern\n14 hr 00 min\nPVG–MAD\nNonstop\nCNY 1200\nChecked bag fees\nCNY 129",
            ],
            "2027-02-05",
            "CNY",
        )
        self.assertEqual(len(gf_cards), 3)
        self.assertEqual([c["price_orig"] for c in gf_cards], [1200.0, 1200.0, 1200.0])

    # ------------------------------------------------------------------
    # Astra R2-P0-2: Priced restricted line stays in restricted group across trailing Taxes & Grand Total
    # ------------------------------------------------------------------
    def test_astra_r2_p0_2_priced_restricted_line_excludes_trailing_tax_and_total(self) -> None:
        r_stu = cv.inspect_l3_checkout_text("Student only CNY 199\nTaxes & fees CNY 50\nGrand Total: CNY 249")
        self.assertTrue(r_stu["restricted_fare_excluded"])
        self.assertIsNone(r_stu["l3_price_orig"], "Trailing Grand Total inside Student only block must be rejected!")

        r_sen = cv.inspect_l3_checkout_text("55+ only CNY 199\nTaxes & fees CNY 50\nGrand Total: CNY 249")
        self.assertTrue(r_sen["restricted_fare_excluded"])
        self.assertIsNone(r_sen["l3_price_orig"], "Trailing Grand Total inside 55+ only block must be rejected!")

        # Blank line, explicit unrestricted Adult heading, or standalone Order summary heading cleanly exits restricted state
        r_order = cv.inspect_l3_checkout_text("Student fare CNY 199\nOrder summary\nGrand Total: CNY 2,500\nChecked: 1x23kg")
        self.assertTrue(r_order["restricted_fare_excluded"])
        self.assertEqual((r_order["l3_currency"], r_order["l3_price_orig"], r_order["l3_checked_bag_explicit"]), ("CNY", 2500.0, True))

        r_blank = cv.inspect_l3_checkout_text("Student only CNY 199\nTaxes & fees CNY 50\nGrand Total: CNY 249\n\nGrand Total: CNY 2,500")
        self.assertTrue(r_blank["restricted_fare_excluded"])
        self.assertEqual((r_blank["l3_currency"], r_blank["l3_price_orig"]), ("CNY", 2500.0))

        r_adult = cv.inspect_l3_checkout_text("55+ only CNY 199\nTaxes & fees CNY 50\nGrand Total: CNY 249\nStandard Adult\nGrand Total: CNY 2,600")
        self.assertTrue(r_adult["restricted_fare_excluded"])
        self.assertEqual((r_adult["l3_currency"], r_adult["l3_price_orig"]), ("CNY", 2600.0))

    # ------------------------------------------------------------------
    # Astra R2-P0-3: Non-flight hotel block does NOT exit on incl. taxes or first price
    # ------------------------------------------------------------------
    def test_astra_r2_p0_3_non_flight_hotel_block_stays_closed_across_incl_taxes_and_multi_price(self) -> None:
        r_incl = cv.inspect_l3_checkout_text("Flight total CNY 1200\nHotel deals\nLocked price of CNY 199 (incl. taxes)")
        self.assertEqual((r_incl["l3_currency"], r_incl["l3_price_orig"]), ("CNY", 1200.0))

        r_multi = cv.inspect_l3_checkout_text("Flight total CNY 1200\nHotel deals\nCNY 1000 per night\nGrand total CNY 2000")
        self.assertEqual((r_multi["l3_currency"], r_multi["l3_price_orig"]), ("CNY", 1200.0))

        r_cn_multi = cv.inspect_l3_checkout_text("Flight total CNY 1200\n酒店\n每晚 CNY 1000\n总价 CNY 2000")
        self.assertEqual((r_cn_multi["l3_currency"], r_cn_multi["l3_price_orig"]), ("CNY", 1200.0))

        # Blank line or Order summary still exits cleanly after multi-price hotel block
        r_after_blank = cv.inspect_l3_checkout_text("Hotel deals\nCNY 1000 per night\nGrand total CNY 2000\n\nGrand total CNY 1,450")
        self.assertEqual((r_after_blank["l3_currency"], r_after_blank["l3_price_orig"]), ("CNY", 1450.0))

        r_after_order = cv.inspect_l3_checkout_text("Hotel deals\nCNY 1000 per night\nGrand total CNY 2000\nOrder summary\nGrand total CNY 1,450\nChecked: 1x23kg")
        self.assertEqual((r_after_order["l3_currency"], r_after_order["l3_price_orig"], r_after_order["l3_checked_bag_explicit"]), ("CNY", 1450.0, True))

    # ------------------------------------------------------------------
    # Astra R2-P0-4: Next-line standalone (excl. taxes) retroactively revokes prior-line candidate
    # ------------------------------------------------------------------
    def test_astra_r2_p0_4_next_line_excl_taxes_revokes_previous_candidate(self) -> None:
        r_rev = cv.inspect_l3_checkout_text("Total price CNY 321\n(excl. taxes)\nTaxes & fees CNY 279")
        self.assertIsNone(r_rev["l3_price_orig"], "Standalone next-line (excl. taxes) must retroactively revoke CNY 321!")
        self.assertIsNone(r_rev["l3_currency"])

        r_rev_lock = cv.inspect_l3_checkout_text("Locked price of CNY 321\n(excl. taxes)\nTaxes & fees CNY 279")
        self.assertIsNone(r_rev_lock["l3_price_orig"], "Standalone next-line (excl. taxes) must retroactively revoke Locked price CNY 321!")

        r_rev_zh = cv.inspect_l3_checkout_text("总价 CNY 321\n（未含税）\n税费 CNY 279")
        self.assertIsNone(r_rev_zh["l3_price_orig"])

        # A subsequent independent taxes-included grand total is still accepted cleanly!
        r_later_incl = cv.inspect_l3_checkout_text(
            "Total price CNY 321\n(excl. taxes)\nTaxes & fees CNY 279\nFlight Total (incl. taxes) CNY 600"
        )
        self.assertEqual((r_later_incl["l3_currency"], r_later_incl["l3_price_orig"]), ("CNY", 600.0))

    # ------------------------------------------------------------------
    # Astra R3-P0-1: Keep included-taxes/surcharges & "(fees apply)" main fare lines
    # ------------------------------------------------------------------
    def test_astra_r3_p0_1_keep_included_taxes_surcharges_and_fees_apply_lines(self) -> None:
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200 including taxes and surcharges"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (fees apply)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        # Explicit add-on surcharge/bag fee lines remain excluded
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200 including taxes and surcharges", "Checked bag +€29"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (fees apply)", "Checked bag fee CNY 129"], page_currency="CNY"),
            ("CNY", 1200.0),
        )

    # ------------------------------------------------------------------
    # Astra R3-P0-2: Remove bare one way/round trip override & restore standalone Seat selection heading
    # ------------------------------------------------------------------
    def test_astra_r3_p0_2_no_direction_override_and_seat_selection_heading(self) -> None:
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Checked bag fee", "CNY 129 one way"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Checked bag fee", "HK$50 one way", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        # Standalone Seat selection heading skips immediate fee amount, while Free/policy hints still keep fare
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200", "Seat selection", "CNY 120"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Free seat selection", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection fee applies", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )

    # ------------------------------------------------------------------
    # Astra R3-P0-3: Cross-line "Locked price of\nCNY 600" binding & next-line revocation
    # ------------------------------------------------------------------
    def test_astra_r3_p0_3_cross_line_locked_price_binding(self) -> None:
        r_cross = cv.inspect_l3_checkout_text("Adult fare CNY 321\nLocked price of\nCNY 600\n(taxes included)")
        self.assertEqual((r_cross["l3_currency"], r_cross["l3_price_orig"]), ("CNY", 600.0))

        r_only = cv.inspect_l3_checkout_text("Locked price of\nCNY 600")
        self.assertEqual((r_only["l3_currency"], r_only["l3_price_orig"]), ("CNY", 600.0))

        # Cross-line locked price still respects next-line (excl. taxes) revocation AND Hotel deals exclusion
        r_rev = cv.inspect_l3_checkout_text("Locked price of\nCNY 600\n(excl. taxes)\nTaxes & fees CNY 279")
        self.assertIsNone(r_rev["l3_price_orig"])

        r_hotel = cv.inspect_l3_checkout_text("Flight total CNY 1200\nHotel deals\nLocked price of\nCNY 199")
        self.assertEqual((r_hotel["l3_currency"], r_hotel["l3_price_orig"]), ("CNY", 1200.0))

    # ------------------------------------------------------------------
    # Astra R3-P0-4: Blank lines only reset priced blocks & never clear pending_separate_tax
    # ------------------------------------------------------------------
    def test_astra_r3_p0_4_blank_line_guards_for_unpriced_blocks_and_pending_tax(self) -> None:
        r_tax = cv.inspect_l3_checkout_text("Adult fare CNY 321\nTaxes & fees\n\nCNY 279")
        self.assertIsNone(r_tax["l3_price_orig"], "Blank line between Taxes & fees and CNY 279 must NOT drop separate-tax detection!")

        r_restr = cv.inspect_l3_checkout_text("55+ only\n\n1 adult passenger\nTotal price CNY 199")
        self.assertTrue(r_restr["restricted_fare_excluded"])
        self.assertIsNone(r_restr["l3_price_orig"], "Blank line before restricted price must NOT exit restricted group!")

        r_hotel = cv.inspect_l3_checkout_text("Flight total CNY 1200\nHotel deals\n\nLocked price of CNY 199")
        self.assertEqual((r_hotel["l3_currency"], r_hotel["l3_price_orig"]), ("CNY", 1200.0))

        # Completed priced blocks separated by a blank line STILL reset cleanly
        r_restr_done = cv.inspect_l3_checkout_text("55+ only\nTotal price CNY 199\n\nGrand Total CNY 2,400")
        self.assertTrue(r_restr_done["restricted_fare_excluded"])
        self.assertEqual((r_restr_done["l3_currency"], r_restr_done["l3_price_orig"]), ("CNY", 2400.0))

        r_hotel_done = cv.inspect_l3_checkout_text("Hotel deals\nTotal price USD 129\n\nGrand Total USD 520")
        self.assertEqual((r_hotel_done["l3_currency"], r_hotel_done["l3_price_orig"]), ("USD", 520.0))

    # ------------------------------------------------------------------
    # Astra R4-P0-1: Anchor standalone "Seat selection" heading (never eat fare after "No seat selection" / "Seat selection unavailable")
    # ------------------------------------------------------------------
    def test_astra_r4_p0_1_anchored_seat_selection_heading(self) -> None:
        self.assertEqual(
            cv._extract_primary_card_price(["No seat selection", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection unavailable", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200", "Seat selection", "CNY 120"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200", "Seat selection:", "CNY 120"], page_currency="CNY"),
            ("CNY", 1200.0),
        )

    # ------------------------------------------------------------------
    # Astra R4-P0-2: Only strip parenthetical "(fees apply)", NEVER strip "<amount> fee applies"
    # ------------------------------------------------------------------
    def test_astra_r4_p0_2_parenthetical_fees_apply_vs_amount_fee_applies(self) -> None:
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (fees apply)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "CNY 149 fee applies per person"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["HK$50 fee applies per person", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Checked bag fee applies", "Total price CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )

    # ------------------------------------------------------------------
    # Astra R4-P0-3: Anchor pending_locked_price heading & require standalone amount line
    # ------------------------------------------------------------------
    def test_astra_r4_p0_3_anchored_locked_price_heading_and_standalone_amount(self) -> None:
        r_timer_adult = cv.inspect_l3_checkout_text(
            "Price locked for 10 minutes\nAdult fare CNY 321\nTaxes & fees CNY 279\nGrand Total CNY 600"
        )
        self.assertEqual((r_timer_adult["l3_currency"], r_timer_adult["l3_price_orig"]), ("CNY", 600.0))

        r_timer_bag = cv.inspect_l3_checkout_text(
            "Price locked for 10 minutes\nChecked bag fee CNY 50\nGrand Total CNY 600"
        )
        self.assertEqual((r_timer_bag["l3_currency"], r_timer_bag["l3_price_orig"]), ("CNY", 600.0))

        r_heading_addon = cv.inspect_l3_checkout_text(
            "Locked price of\nChecked bag fee CNY 50\nGrand Total CNY 600"
        )
        self.assertEqual((r_heading_addon["l3_currency"], r_heading_addon["l3_price_orig"]), ("CNY", 600.0))

        r_cross_ok = cv.inspect_l3_checkout_text(
            "Adult fare CNY 321\nLocked price of\nCNY 600\n(taxes included)"
        )
        self.assertEqual((r_cross_ok["l3_currency"], r_cross_ok["l3_price_orig"]), ("CNY", 600.0))

    # ------------------------------------------------------------------
    # Astra R5: Pre-extraction cleaning, optional Seat selection parens, Explicit Primary Total priority & Locked price (taxes included)
    # ------------------------------------------------------------------
    def test_astra_r5_pre_extraction_cleaning_primary_priority_and_locked_tax_paren(self) -> None:
        # 1. Parenthetical priced fee-policy notes stripped BEFORE price token extraction
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (CNY 149 bag fee applies)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price HK$500 (HK$50 bag fee applies)"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        # 2. Trailing unpriced fee-policy notice stripped without breaking "<amount> fee applies" rejection
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 - additional fees may apply"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "CNY 149 fee applies per person"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["HK$50 fee applies per person", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        # 3. Seat selection (optional) skipped on both GF & Trip, while explicit primary total always beats stray unlabeled amounts
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Seat selection (optional)", "CNY 120"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (optional)", "HK$50", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["CNY 1200", "Seat selection (optional)", "CNY 120"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (free)", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        # Explicit Primary Total priority over unlabeled amounts regardless of position
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "CNY 149"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["HK$50", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        # 4. L3 "Locked price (taxes included)\nCNY 600" binds 600 cleanly while "Price locked for 10 minutes" stays rejected
        r_lk_tax = cv.inspect_l3_checkout_text("Adult fare CNY 321\nLocked price (taxes included)\nCNY 600")
        self.assertEqual((r_lk_tax["l3_currency"], r_lk_tax["l3_price_orig"]), ("CNY", 600.0))

        r_lk_tax_zh = cv.inspect_l3_checkout_text("Locked price (含税):\nCNY 600")
        self.assertEqual((r_lk_tax_zh["l3_currency"], r_lk_tax_zh["l3_price_orig"]), ("CNY", 600.0))

        r_lk_timer = cv.inspect_l3_checkout_text("Price locked for 10 minutes\nAdult fare CNY 321\nTaxes & fees CNY 279\nGrand Total CNY 600")
        self.assertEqual((r_lk_timer["l3_currency"], r_lk_timer["l3_price_orig"]), ("CNY", 600.0))

    # ------------------------------------------------------------------
    # Astra R6: Raw heading/policy check & tax-included beats tax-excluded in BOTH orders
    # ------------------------------------------------------------------
    def test_astra_r6_raw_heading_policy_and_tax_included_priority(self) -> None:
        # 1. Raw-line policy check: "Seat selection (fees apply)" & "Seat selection (CNY 120 fee applies)" must NOT drop next line's fare
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (fees apply)", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (CNY 120 fee applies)", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (optional)", "CNY 120", "CNY 1200"], page_currency="CNY", prefer_last=False),
            ("CNY", 1200.0),
        )
        # 2. Tax-included ALWAYS beats tax-excluded in BOTH orders on BOTH GF (prefer_last=True) and Trip.com (prefer_last=False)
        for pref_last in (True, False):
            self.assertEqual(
                cv._extract_primary_card_price(
                    ["Ticket price CNY 321 (excl. taxes)", "Taxes & fees CNY 279", "CNY 600 (taxes included)"],
                    page_currency="CNY",
                    prefer_last=pref_last,
                ),
                ("CNY", 600.0),
            )
            self.assertEqual(
                cv._extract_primary_card_price(
                    ["CNY 600 (taxes included)", "Ticket price CNY 321 (excl. taxes)", "Taxes & fees CNY 279"],
                    page_currency="CNY",
                    prefer_last=pref_last,
                ),
                ("CNY", 600.0),
            )

    # ------------------------------------------------------------------
    # Astra R7: 5-tier priority ladder (booking/service fee exclusion, tax breakdown exclusion, after_policy_cands)
    # ------------------------------------------------------------------
    def test_astra_r7_five_tier_priority_ladder_fees_taxes_and_after_policy(self) -> None:
        # 1. Reject booking/service/payment/admin fees BEFORE tax-included promotion
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Booking fee CNY 50 (taxes included)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Booking fee HK$50 (taxes included)", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Service fee CNY 35 (taxes included)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Service fee HK$35 (taxes included)", "Total price HK$500"], page_currency="HKD", prefer_last=False),
            ("HKD", 500.0),
        )
        # 2. Exclude standalone Taxes & fees breakdown lines (same-line & next-line)
        self.assertEqual(
            cv._extract_primary_card_price(["Ticket price CNY 321 (excl. taxes)", "Taxes & fees CNY 279"], page_currency="CNY"),
            ("CNY", 321.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Ticket price CNY 321 (excl. taxes)", "Taxes & fees", "CNY 279"], page_currency="CNY"),
            ("CNY", 321.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(
                ["Ticket price CNY 321 (excl. taxes)", "Taxes & fees CNY 279", "CNY 600 (taxes included)"],
                page_currency="CNY",
            ),
            ("CNY", 600.0),
        )
        # 3. after_policy_cands sits below inline_cands and above excl_tax_cands
        self.assertEqual(
            cv._extract_primary_card_price(["Seat selection (fees apply)", "CNY 1200"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(
                ["CNY 1200 one way", "Seat selection (fees apply)", "From CNY 120 per person"],
                page_currency="CNY",
            ),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(
                ["Seat selection (fees apply)", "From HK$50 per person", "HK$500 one way"],
                page_currency="HKD",
                prefer_last=False,
            ),
            ("HKD", 500.0),
        )

    # ------------------------------------------------------------------
    # Astra R8: Included/free fee parens, strict fullmatch pending_tax_breakdown, & change/cancellation fees
    # ------------------------------------------------------------------
    def test_astra_r8_included_free_fee_parens_fullmatch_tax_heading_and_change_cancel_fees(self) -> None:
        # 1. Strip included/waived/free fee parentheticals while keeping real Booking/Service fee lines excluded
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (booking fee included)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200 (no booking fees)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["总价 CNY 1200 (已含服务费)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["总价 CNY 1200（已含服务费）"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Booking fee CNY 50 (taxes included)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Total price CNY 1200", "Service fee CNY 50 (taxes included)"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        # 2. Strict fullmatch on pending_tax_breakdown heading
        self.assertEqual(
            cv._extract_primary_card_price(["Taxes and fees are included", "CNY 1200 one way"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Taxes & fees may apply", "CNY 1200 one way"], page_currency="CNY"),
            ("CNY", 1200.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Ticket price CNY 321 (excl. taxes)", "Taxes & fees", "CNY 279"], page_currency="CNY"),
            ("CNY", 321.0),
        )
        self.assertEqual(
            cv._extract_primary_card_price(["Ticket price CNY 321 (excl. taxes)", "Taxes & fees CNY 279"], page_currency="CNY"),
            ("CNY", 321.0),
        )
        # 3. Change / cancellation / refund / ancillary fees excluded on both GF and Trip.com
        for pref_last in (True, False):
            self.assertEqual(
                cv._extract_primary_card_price(
                    ["Seat selection (fees apply)", "CNY 1200", "Change fee CNY 350"],
                    page_currency="CNY",
                    prefer_last=pref_last,
                ),
                ("CNY", 1200.0),
            )
            self.assertEqual(
                cv._extract_primary_card_price(
                    ["Seat selection (fees apply)", "CNY 1200", "Cancellation fee CNY 200"],
                    page_currency="CNY",
                    prefer_last=pref_last,
                ),
                ("CNY", 1200.0),
            )


if __name__ == "__main__":
    unittest.main()
