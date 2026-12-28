"""v1.2 regression tests for search_engine (GF 3-tier re-classification, root GitHub 403/429 soft-degradation,
Chinese HSR operating hours in nearby_gateway_summary, and short_wave_session_protocol + docs parity)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[2]
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import search_engine as se  # noqa: E402


CN_TZ = timezone(timedelta(hours=8))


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


class TestV12EngineAndDocs(unittest.TestCase):
    """Verify all 4 core-engine v1.2 deliverables on the Antigravity root edition."""

    def test_01_gf_three_tier_reclassification(self) -> None:
        promoted_to_t2 = ("EDI", "OTP", "OPO", "NAP", "BEG", "SAW")
        ultra_lcc_t3 = ("LTN", "STN", "BGY", "HHN", "WMI", "TRF", "TSF", "CRL", "ORY", "SOF")

        self.assertIn("ORY", se.GF_TIER3_SECONDARY_LCC_HUBS)
        self.assertIn("SOF", se.GF_TIER3_SECONDARY_LCC_HUBS)
        for hub in promoted_to_t2:
            self.assertNotIn(hub, se.GF_TIER3_SECONDARY_LCC_HUBS, f"{hub} must leave Tier 3")
            self.assertNotIn(hub, se.GF_TIER1_MEGA_HUBS, f"{hub} must stay in Tier 2, not Tier 1")
        for hub in ultra_lcc_t3:
            self.assertIn(hub, se.GF_TIER3_SECONDARY_LCC_HUBS, f"{hub} must remain in Tier 3")

        batches = se._partition_gf_tiered_batches(list(se.REGION_PRESETS["EUROPE"]))
        hub_to_tier: dict[str, str] = {}
        for tier_name, max_sz, members in batches:
            self.assertLessEqual(len(members), max_sz)
            for h in members:
                hub_to_tier[h] = tier_name

        self.assertEqual(set(hub_to_tier.keys()), set(se.REGION_PRESETS["EUROPE"]))
        for hub in promoted_to_t2:
            self.assertEqual(hub_to_tier[hub], "TIER2_MAJOR", f"{hub} should be TIER2_MAJOR")
        for hub in ("ORY", "SOF", "STN", "LTN", "BGY"):
            self.assertEqual(hub_to_tier[hub], "TIER3_SECONDARY_LCC", f"{hub} should be TIER3_SECONDARY_LCC")

        # Forward & reverse browser_verification_plan parity
        bvp_fwd = se.build_browser_verification_plan(
            origins=["PVG", "SHA"],
            destinations=list(se.REGION_PRESETS["EUROPE"]),
            departure_date="2027-02-05",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        fwd_map = {h: b["tier"] for b in bvp_fwd["google_flights_batches"] for h in b.get("destinations") or []}
        self.assertEqual(fwd_map["ORY"], "TIER3_SECONDARY_LCC")
        self.assertEqual(fwd_map["SOF"], "TIER3_SECONDARY_LCC")
        for hub in promoted_to_t2:
            self.assertEqual(fwd_map[hub], "TIER2_MAJOR")

        bvp_rev = se.build_browser_verification_plan(
            origins=list(se.REGION_PRESETS["EUROPE"]),
            destinations=["PVG", "SHA"],
            departure_date="2027-02-11",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rev_map = {h: b["tier"] for b in bvp_rev["google_flights_batches"] for h in b.get("origins") or []}
        self.assertEqual(rev_map["ORY"], "TIER3_SECONDARY_LCC")
        self.assertEqual(rev_map["SOF"], "TIER3_SECONDARY_LCC")
        for hub in promoted_to_t2:
            self.assertEqual(rev_map[hub], "TIER2_MAJOR")

    def test_02_watch_upstream_github_403_429_soft_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bl_file = Path(td) / "baseline.json"
            bl_file.write_text(
                json.dumps(
                    {"ecosystem": {r["name"]: {"latest_sha": "abc123456789"} for r in se.UPSTREAM_ECOSYSTEM_REPOS}}
                ),
                encoding="utf-8",
            )

            def _fake_http_403(url: str, **kwargs):
                if "api.github.com" in url:
                    return 403, b'{"message":"API rate limit exceeded"}', {}
                return 200, b"{}", {}

            # 1) Unauthenticated HTTP 403 -> RATE_LIMITED_UNAUTHENTICATED + soft_degraded + token hint
            with (
                mock.patch.object(se, "_init_kiwi_session", return_value=(503, "")),
                mock.patch.object(se, "_http_request", side_effect=_fake_http_403),
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}, clear=False),
            ):
                res_403 = se.watch_upstream_interfaces(baseline_path=bl_file, check_github=True, timeout=2.0)

            self.assertFalse(res_403["upstream_changed"])
            self.assertEqual(res_403["drift_count"], 0)
            eco_403 = res_403["checks"]["ecosystem"]
            self.assertEqual(len(eco_403), len(se.UPSTREAM_ECOSYSTEM_REPOS))
            for r_info in eco_403.values():
                self.assertTrue(r_info.get("soft_degraded"))
                self.assertEqual(r_info.get("status"), "RATE_LIMITED_UNAUTHENTICATED")
                self.assertEqual(r_info.get("http_status"), 403)
                self.assertEqual(r_info.get("baseline_sha"), "abc123456789")
                self.assertEqual(r_info.get("latest_sha"), "abc123456789")
                self.assertIn("GITHUB_TOKEN", r_info.get("hint", ""))
                self.assertIn("GH_TOKEN", r_info.get("hint", ""))

            # 2) Authenticated HTTP 429 -> RATE_LIMITED + soft_degraded
            def _fake_http_429(url: str, **kwargs):
                if "api.github.com" in url:
                    return 429, b'{"message":"secondary rate limit"}', {}
                return 200, b"{}", {}

            with (
                mock.patch.object(se, "_init_kiwi_session", return_value=(503, "")),
                mock.patch.object(se, "_http_request", side_effect=_fake_http_429),
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_test_token", "GH_TOKEN": ""}, clear=False),
            ):
                res_429 = se.watch_upstream_interfaces(baseline_path=bl_file, check_github=True, timeout=2.0)

            self.assertFalse(res_429["upstream_changed"])
            for r_info in res_429["checks"]["ecosystem"].values():
                self.assertTrue(r_info.get("soft_degraded"))
                self.assertEqual(r_info.get("status"), "RATE_LIMITED")
                self.assertEqual(r_info.get("http_status"), 429)

            # 3) Raised HTTPError(403/429) also soft-degrades cleanly
            def _fake_http_exc(url: str, **kwargs):
                if "api.github.com" in url:
                    raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
                return 200, b"{}", {}

            with (
                mock.patch.object(se, "_init_kiwi_session", return_value=(503, "")),
                mock.patch.object(se, "_http_request", side_effect=_fake_http_exc),
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}, clear=False),
            ):
                res_exc = se.watch_upstream_interfaces(baseline_path=bl_file, check_github=True, timeout=2.0)

            for r_info in res_exc["checks"]["ecosystem"].values():
                self.assertTrue(r_info.get("soft_degraded"))
                self.assertEqual(r_info.get("status"), "RATE_LIMITED_UNAUTHENTICATED")
                self.assertEqual(r_info.get("http_status"), 429)

    def test_03_hsr_operating_window_helper_boundaries(self) -> None:
        # Long-haul >=180m: 06:30-19:30 Asia/Shanghai
        self.assertEqual(se._hsr_operating_hours_for_rail_minutes(270), ((6, 30), (19, 30)))
        self.assertEqual(se._hsr_operating_hours_for_rail_minutes(180), ((6, 30), (19, 30)))
        # Short-haul <180m: 06:00-22:30 Asia/Shanghai
        self.assertEqual(se._hsr_operating_hours_for_rail_minutes(60), ((6, 0), (22, 30)))
        self.assertEqual(se._hsr_operating_hours_for_rail_minutes(45), ((6, 0), (22, 30)))

        # Prompt example: depart_after 2027-02-04 21:00, PEK flight 2027-02-05 07:00 -> latest_board 2027-02-04 22:30
        ok, reason = se._hsr_boarding_window_overlaps_operating_hours(
            datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
            datetime(2027, 2, 4, 22, 30, tzinfo=CN_TZ),
            270,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "RAIL_OUTSIDE_OPERATING_HOURS")

        # Exact boundary at 19:30 close is feasible; 19:31 is outside operating hours
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 19, 30, tzinfo=CN_TZ),
                datetime(2027, 2, 4, 22, 30, tzinfo=CN_TZ),
                270,
            ),
            (True, None),
        )
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 19, 31, tzinfo=CN_TZ),
                datetime(2027, 2, 4, 22, 30, tzinfo=CN_TZ),
                270,
            ),
            (False, "RAIL_OUTSIDE_OPERATING_HOURS"),
        )

        # Overnight crossing midnight: ends at 06:29 -> infeasible; ends at 06:30 -> feasible
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
                datetime(2027, 2, 5, 6, 29, tzinfo=CN_TZ),
                270,
            ),
            (False, "RAIL_OUTSIDE_OPERATING_HOURS"),
        )
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
                datetime(2027, 2, 5, 6, 30, tzinfo=CN_TZ),
                270,
            ),
            (True, None),
        )

        # Short-haul <180m: 21:00..22:15 overlaps 06:00-22:30 -> feasible; 22:45..03:15 -> infeasible
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 21, 0, tzinfo=CN_TZ),
                datetime(2027, 2, 4, 22, 15, tzinfo=CN_TZ),
                45,
            ),
            (True, None),
        )
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 22, 45, tzinfo=CN_TZ),
                datetime(2027, 2, 5, 3, 15, tzinfo=CN_TZ),
                45,
            ),
            (False, "RAIL_OUTSIDE_OPERATING_HOURS"),
        )

        # Pure time budget insufficiency does NOT misreport RAIL_OUTSIDE_OPERATING_HOURS
        self.assertEqual(
            se._hsr_boarding_window_overlaps_operating_hours(
                datetime(2027, 2, 4, 23, 0, tzinfo=CN_TZ),
                datetime(2027, 2, 4, 22, 30, tzinfo=CN_TZ),
                270,
            ),
            (False, "TIME_BUDGET_INSUFFICIENT"),
        )

    def test_04_gateway_hsr_nighttime_infeasible_and_air_fallback_end_to_end(self) -> None:
        # Scenario A: depart_after 2027-02-04T21:00 (Asia/Shanghai)
        # - PKX flight at 2027-02-05T07:00 (no air feeder) -> HSR infeasible with RAIL_OUTSIDE_OPERATING_HOURS
        # - PEK flight at 2027-02-05T07:00 WITH feasible 21:30-23:55 air feeder (¥980) -> falls back to air feeder (feasible!)
        # - HGH flight at 2027-02-05T02:00 (rail 45m + buf 180m -> latest_board 22:15, inside 06:00-22:30) -> HSR feasible!
        def _fake_kiwi_night(origin: str, destination: str, departure_date: str, **kw):
            its: list[dict] = []
            if origin == "PKX" and destination == "Europe" and departure_date == "2027-02-05":
                its = [_mk_seg_it("pkx-early", [{"operating_flight_no": "MU101", "dep_iata": "PKX", "arr_iata": "MAD", "dep_local": "2027-02-05T07:00:00", "arr_local": "2027-02-05T14:00:00"}], "2200")]
            elif origin == "PEK" and destination == "Europe" and departure_date == "2027-02-05":
                its = [_mk_seg_it("pek-early", [{"operating_flight_no": "CA907", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T07:00:00", "arr_local": "2027-02-05T14:00:00"}], "2100")]
            elif origin == "Shanghai" and destination == "PEK" and departure_date == "2027-02-04":
                its = [_mk_seg_it("sha-pek-air", [{"operating_flight_no": "CA1528", "dep_iata": "SHA", "arr_iata": "PEK", "dep_local": "2027-02-04T21:30:00", "arr_local": "2027-02-04T23:55:00"}], "980")]
            elif origin == "HGH" and destination == "Europe" and departure_date == "2027-02-05":
                its = [_mk_seg_it("hgh-0200", [{"operating_flight_no": "JD429", "dep_iata": "HGH", "arr_iata": "MAD", "dep_local": "2027-02-05T02:00:00", "arr_local": "2027-02-05T10:00:00"}], "2500")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with (
            mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-hsr-night")),
            mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_night),
        ):
            res_night = se.search_multi_airport(
                "PVG,SHA",
                "EUROPE",
                "2027-02-04",
                departure_date_end="2027-02-05",
                expand_origin_gateways_opt=True,
                depart_after_local="2027-02-04T21:00:00",
                depart_after_tz="Asia/Shanghai",
                providers="kiwi",
                max_concurrency=4,
            )

        gws = {g["gateway"]: g for g in res_night["nearby_gateway_summary"]}
        # PKX: no air alternative -> infeasible with RAIL_OUTSIDE_OPERATING_HOURS
        self.assertIn("PKX", gws)
        self.assertFalse(gws["PKX"]["connection_feasible"])
        self.assertEqual(gws["PKX"].get("infeasible_reason"), "RAIL_OUTSIDE_OPERATING_HOURS")
        self.assertIn("RAIL_OUTSIDE_OPERATING_HOURS", gws["PKX"].get("feasibility_note", ""))

        # PEK: HSR rejected by nighttime operating hours, cleanly falls back to feasible CA1528 air feeder!
        self.assertIn("PEK", gws)
        self.assertTrue(gws["PEK"]["connection_feasible"])
        self.assertEqual(gws["PEK"]["feeder_best"]["flights"], "CA1528")
        self.assertNotEqual(gws["PEK"]["feeder_best"].get("mode"), "HSR")
        self.assertEqual(gws["PEK"]["combined_flight_est_cny"], 3080.0)
        self.assertEqual(gws["PEK"].get("hsr_excluded_reason"), "RAIL_OUTSIDE_OPERATING_HOURS")

        # HGH: short-haul HSR 06:00-22:30 overlaps [21:00, 22:15] -> feasible via HSR!
        self.assertIn("HGH", gws)
        self.assertTrue(gws["HGH"]["connection_feasible"])
        self.assertEqual(gws["HGH"]["feeder_best"].get("mode"), "HSR")
        self.assertEqual(gws["HGH"]["combined_flight_est_cny"], 2573.0)

        # Scenario B: Daytime feasible PEK HSR (2027-02-05T16:00 -> latest_board 07:30, overlaps 06:30-19:30)
        # + Reverse DEST nighttime PEK HSR (lands 17:00 -> earliest_board 21:00, cutoff next day 10:00 -> latest_board 05:30 -> infeasible!)
        def _fake_kiwi_day_and_rev(origin: str, destination: str, departure_date: str, **kw):
            its: list[dict] = []
            if origin == "PEK" and destination == "Europe" and departure_date == "2027-02-05":
                its = [_mk_seg_it("pek-day", [{"operating_flight_no": "CA909", "dep_iata": "PEK", "arr_iata": "MAD", "dep_local": "2027-02-05T16:00:00", "arr_local": "2027-02-05T23:00:00"}], "2300")]
            elif origin == "Europe" and destination == "PEK" and departure_date == "2027-02-13":
                its = [_mk_seg_it("rev-pek-eve", [{"operating_flight_no": "CA908", "dep_iata": "MAD", "arr_iata": "PEK", "dep_local": "2027-02-13T01:00:00", "arr_local": "2027-02-13T17:00:00"}], "2200")]
            return {"provider": "Kiwi", "status": "PRICED" if its else "NO_FARE", "itineraries": its, "manual_url": "https://kiwi.com/t"}

        with (
            mock.patch.object(se, "_init_kiwi_session", return_value=(200, "sid-hsr-day")),
            mock.patch.object(se, "search_kiwi_direct", side_effect=_fake_kiwi_day_and_rev),
        ):
            res_day = se.search_multi_airport(
                "PVG,SHA",
                "EUROPE",
                "2027-02-04",
                departure_date_end="2027-02-05",
                expand_origin_gateways_opt=True,
                depart_after_local="2027-02-04T21:00:00",
                depart_after_tz="Asia/Shanghai",
                providers="kiwi",
                max_concurrency=4,
            )
            res_rev_night = se.search_multi_airport(
                "EUROPE",
                "PVG,SHA",
                "2027-02-13",
                expand_dest_gateways_opt=True,
                arrive_before_local="2027-02-14T10:00:00",
                arrive_before_tz="Asia/Shanghai",
                providers="kiwi",
                max_concurrency=4,
            )

        gws_day = {g["gateway"]: g for g in res_day["nearby_gateway_summary"]}
        self.assertTrue(gws_day["PEK"]["connection_feasible"])
        self.assertEqual(gws_day["PEK"]["feeder_best"].get("mode"), "HSR")
        self.assertEqual(gws_day["PEK"]["combined_flight_est_cny"], 2853.0)

        gws_rev = {g["gateway"]: g for g in res_rev_night["nearby_gateway_summary"]}
        self.assertFalse(gws_rev["PEK"]["connection_feasible"])
        self.assertEqual(gws_rev["PEK"].get("infeasible_reason"), "RAIL_OUTSIDE_OPERATING_HOURS")
        self.assertIn("RAIL_OUTSIDE_OPERATING_HOURS", gws_rev["PEK"].get("feasibility_note", ""))

    def test_05_short_wave_protocol_and_docs_parity(self) -> None:
        proto = se._build_short_wave_session_protocol(is_multi_day=True)
        self.assertEqual(proto.get("captcha_policy"), "IMMEDIATE_CIRCUIT_BREAK_ZERO_BYPASS")
        self.assertTrue(proto.get("forbid_wave_reset_captcha_retry"))
        self.assertTrue(proto.get("trip_com_homepage_warmup_recommended"))
        self.assertEqual(proto.get("trip_com_homepage_warmup_url"), "https://www.trip.com/flights/")

        nb_codes = set(proto.get("non_blocking_hygiene_warning_codes") or [])
        for code in (
            "TRIP_BUDGET_EXCEEDED",
            "TIMEOUT_RETRY_LIMIT_EXCEEDED",
            "CAPTCHA_RETRY_FORBIDDEN",
            "CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES",
        ):
            self.assertIn(code, nb_codes)

        gf_fields_txt = " ".join(proto["phase_conditional_wave_audit_fields"]["GF_L1_AND_FOLLOWUP"])
        self.assertIn("no_flights_confirmed", gf_fields_txt)

        tier_meta = proto.get("gf_tier_reclassification") or {}
        self.assertEqual(
            set(tier_meta.get("tier2_major_hubs_promoted") or []),
            {"EDI", "OTP", "OPO", "NAP", "BEG", "SAW"},
        )
        self.assertIn("ORY", tier_meta.get("tier3_secondary_lcc_hubs_sample") or [])
        self.assertIn("SOF", tier_meta.get("tier3_secondary_lcc_hubs_sample") or [])

        bvp = se.build_browser_verification_plan(
            origins=["PVG"],
            destinations=["MAD", "ORY"],
            departure_date="2027-02-05",
            return_date=None,
            cabin="ECONOMY",
            adults=1,
            currency="CNY",
            top_itineraries=[],
            outbound_oneways=[],
            inbound_oneways=[],
        )
        rules = bvp["browser_execution_rules"]
        self.assertTrue(rules.get("trip_com_homepage_warmup_recommended"))
        self.assertEqual(rules.get("trip_com_homepage_warmup_url"), "https://www.trip.com/flights/")
        self.assertIn("no_flights_confirmed", rules["note"])
        self.assertIn("trip.com/flights", rules["note"])

        # Documentation parity across workflow-reference.md, SKILL.md, AGENTS.md, EN & ZH specs
        wf_ref = (SKILL_DIR / "references" / "workflow-reference.md").read_text(encoding="utf-8")
        for token in (
            '"no_flights_confirmed": true',
            "TRIP_BUDGET_EXCEEDED",
            "TIMEOUT_RETRY_LIMIT_EXCEEDED",
            "hygiene_warnings",
            "EDI/OTP/OPO/NAP/BEG/SAW",
            "ORY",
            "SOF",
            "https://www.trip.com/flights/",
            "RAIL_OUTSIDE_OPERATING_HOURS",
        ):
            self.assertIn(token, wf_ref, f"Missing {token!r} in workflow-reference.md")

        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn('"no_flights_confirmed": true', skill_md)
        self.assertIn("trip.com/flights", skill_md)
        self.assertIn("TRIP_BUDGET_EXCEEDED", skill_md)

        agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("EDI/OTP/OPO/NAP/BEG/SAW", agents_md)
        self.assertIn("SOF", agents_md)
        self.assertIn("trip.com/flights", agents_md)

        en_spec = (REPO_ROOT / "docs" / "workflow-spec.en.md").read_text(encoding="utf-8")
        for token in ("no_flights_confirmed", "TRIP_BUDGET_EXCEEDED", "TIMEOUT_RETRY_LIMIT_EXCEEDED", "trip.com/flights", "RAIL_OUTSIDE_OPERATING_HOURS"):
            self.assertIn(token, en_spec, f"Missing {token!r} in docs/workflow-spec.en.md")

        zh_spec = (REPO_ROOT / "docs" / "机票比价监控规则_Antigravity版_v1.0.md").read_text(encoding="utf-8")
        for token in ("no_flights_confirmed", "TRIP_BUDGET_EXCEEDED", "TIMEOUT_RETRY_LIMIT_EXCEEDED", "trip.com/flights", "RAIL_OUTSIDE_OPERATING_HOURS"):
            self.assertIn(token, zh_spec, f"Missing {token!r} in ZH spec")


if __name__ == "__main__":
    unittest.main()
