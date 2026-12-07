"""Tests for the refactored harbor departure order (出航单) interface.

Covers the six acceptance requirements:
1. Every issued line is marked with vessel-specific under-keel clearance (富余水深).
2. Cert/UKC-failing segments are hard-excluded BEFORE sector quota allocation.
3. A single qualifying sector makes the system decide how many slots stay vacant.
4. Crew below the vessel-type quota refuses the order.
5. Ranking and quota of one order stay pinned to one policy version under rollback.
6. The vacancy planner keeps the legacy force-fill mixer behavior intact.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from sail_regatta_rank import SailRegattaOrchestrator
from sail_regatta_rank.departure_order import (
    CREW_QUOTA_INSUFFICIENT,
    CERT_QUALIFICATION_INSUFFICIENT,
    UNDERKEEL_CLEARANCE_INSUFFICIENT,
)
from sail_regatta_rank.leg_safety_ranker import (
    LegCandidateInput,
    LegSafetyRankerService,
    RankerCalibrationConfig,
)
from sail_regatta_rank.regatta_policy_vault import PolicyRollbackRequest
from sail_regatta_rank.sector_div_mixer import (
    SectorDivMixerService,
    SectorMixInput,
    SectorQuotaSpec,
)
from sail_regatta_rank.skipper_ctx_prep import SkipperRequestError
from sail_regatta_rank.http_api import create_http_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def leg(
    leg_id: str,
    sector: str = "INNER_BAY",
    *,
    min_cert_rank: int = 1,
    min_depth_m: float = 3.0,
    base_logit: float = 3.2,
    gust_knots: float = 13.0,
    swell_height_m: float = 0.6,
) -> dict:
    return {
        "leg_id": leg_id,
        "name": f"{leg_id} Name",
        "sector": sector,
        "min_cert_rank": min_cert_rank,
        "min_depth_m": min_depth_m,
        "swell_height_m": swell_height_m,
        "gust_knots": gust_knots,
        "distance_nm": 4.0,
        "tidal_drift_knots": 0.4,
        "depth_margin_m": round(min_depth_m - 1.45, 2),
        "buoy_visibility": 0.95,
        "base_safety_logit": base_logit,
        "forecast_updated_at": "2026-12-06T07:30:00Z",
    }


def j70_request(**overrides) -> dict:
    payload = {
        "request_id": "DO-TEST",
        "skipper_id": "SKP-DO",
        "cert_level": "RYA_DAY_SKIPPER",
        "vessel_class": "J70_KEELBOAT",
        "crew_count": 3,
        "slot_start": "2026-12-06T10:00:00Z",
        "slot_end": "2026-12-06T12:00:00Z",
    }
    payload.update(overrides)
    return payload


class DepartureOrderTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "departure_test.db"
        self.orch = SailRegattaOrchestrator(
            db_path=self.db_path, config_dir=PROJECT_ROOT / "configs"
        )

    def tearDown(self) -> None:
        self.orch.close()
        self._tmpdir.cleanup()

    def rank(self, payload=None, legs=None, **kwargs):
        return self.orch.rank_regatta_routes(
            raw_request=payload or j70_request(),
            candidate_legs=legs,
            persist_ledger=kwargs.pop("persist_ledger", False),
            **kwargs,
        )


class TestUKCAnnotationAndHardEligibility(DepartureOrderTestBase):
    def test_every_line_marks_under_keel_clearance(self) -> None:
        legs = [
            leg("IB-GOOD-1", "INNER_BAY", min_depth_m=3.0),
            leg("OC-GOOD", sector="OUTER_CHANNEL", min_depth_m=4.0),
            leg("HP-GOOD", sector="HEADLAND_PASS", min_cert_rank=1, min_depth_m=5.0),
        ]
        res = self.rank(j70_request(request_id="UKC-01"), legs, top_k=3)
        order = res["departure_order"]
        self.assertEqual(order["status"], "ISSUED")
        self.assertEqual(order["filled_count"], 3)
        by_id = {line["leg_id"]: line for line in order["lines"]}
        # J70 draft is 1.45m; UKC = charted min depth - draft.
        self.assertAlmostEqual(by_id["IB-GOOD-1"]["under_keel_clearance_m"], 1.55, places=2)
        self.assertAlmostEqual(by_id["OC-GOOD"]["under_keel_clearance_m"], 2.55, places=2)
        self.assertAlmostEqual(by_id["HP-GOOD"]["under_keel_clearance_m"], 3.55, places=2)
        for line in order["lines"]:
            self.assertIn("ukc_m", line)
            self.assertIn("depth_margin_m", line)
            self.assertTrue(line["clearance_ok"])
            self.assertTrue(line["cert_ok"])
            self.assertGreaterEqual(line["under_keel_clearance_m"], line["required_clearance_m"])
        # The legacy shortlist projection is the enriched order lines.
        self.assertEqual({item["leg_id"] for item in res["final_shortlist"]}, set(by_id))

    def test_cert_and_ukc_failures_are_excluded_before_quota(self) -> None:
        legs = [
            leg("OK-IB", "INNER_BAY", min_depth_m=3.2, base_logit=3.4),
            leg("CERT-HP", "HEADLAND_PASS", min_cert_rank=4, min_depth_m=6.0, base_logit=3.2),
            leg("SHALLOW-OC", "OUTER_CHANNEL", min_depth_m=1.6, base_logit=3.1),
            leg("OK-RC", "REEF_CORRIDOR", min_depth_m=3.4, base_logit=2.9),
        ]
        res = self.rank(j70_request(request_id="GATE-01"), legs, top_k=5)
        order = res["departure_order"]
        selected = {line["leg_id"] for line in order["lines"]}
        self.assertEqual(selected, {"OK-IB", "OK-RC"})

        ineligible = {rec["leg_id"]: rec for rec in order["eligibility"]["ineligible"]}
        self.assertIn("CERT-HP", ineligible)
        self.assertIn(CERT_QUALIFICATION_INSUFFICIENT, ineligible["CERT-HP"]["reasons"])
        self.assertIn("SHALLOW-OC", ineligible)
        self.assertIn(UNDERKEEL_CLEARANCE_INSUFFICIENT, ineligible["SHALLOW-OC"]["reasons"])
        self.assertLess(ineligible["SHALLOW-OC"]["under_keel_clearance_m"], 0.5)

        # Quota was allocated over the ELIGIBLE pool only: the sectors that only
        # had rejected segments must hold zero quota and zero actual count.
        quota = res["sector_mix"]["quota_report"]["allocated_by_sector"]
        self.assertEqual(quota["HEADLAND_PASS"], 0)
        self.assertEqual(quota["OUTER_CHANNEL"], 0)
        self.assertEqual(res["sector_mix"]["actual_counts"].get("HEADLAND_PASS"), None)
        self.assertEqual(
            sum(res["sector_mix"]["actual_counts"].values()), order["filled_count"]
        )
        # Nothing rejected may leak into the order payload anywhere.
        serialized = json.dumps(res, ensure_ascii=False)
        for bad in ("CERT-HP", "SHALLOW-OC"):
            # The ids may appear in the audit/eligibility block, but never as a line.
            self.assertNotIn(bad, selected)
            self.assertIn(bad, serialized)  # audit trail retains the rejection

    def test_request_ukc_standard_override_tightens_gate(self) -> None:
        legs = [leg("MARGINAL", "INNER_BAY", min_depth_m=2.0)]  # UKC = 0.55 vs J70
        # Default standard 0.5m passes (0.55 >= 0.5).
        ok = self.rank(j70_request(request_id="UKC-OK"), legs, top_k=3)
        self.assertEqual(ok["departure_order"]["filled_count"], 1)
        # Tightened request standard excludes it.
        strict = self.rank(
            j70_request(request_id="UKC-STRICT", min_under_keel_clearance_m=0.8),
            legs,
            top_k=3,
        )
        self.assertEqual(strict["order_status"], "REJECTED")
        self.assertEqual(strict["rejection_code"], "NO_ELIGIBLE_LEGS")
        codes = {r for rec in strict["departure_order"]["eligibility"]["ineligible"] for r in rec["reasons"]}
        self.assertIn(UNDERKEEL_CLEARANCE_INSUFFICIENT, codes)

    def test_unknown_cert_rank_zero_fails_leg_cert_requirement(self) -> None:
        # Strong, deep, mild legs keep the free-energy OOD guard quiet so the
        # certification gate is the first rejection encountered.
        legs = [
            leg(
                f"CUSTOM-{i}",
                sector,
                min_cert_rank=2,
                min_depth_m=5.0 + 0.5 * i,
                base_logit=4.6 - 0.1 * i,
            )
            for i, sector in enumerate(("INNER_BAY", "OUTER_CHANNEL", "HEADLAND_PASS"))
        ]
        res = self.rank(
            j70_request(request_id="CERT-UNKNOWN", cert_level="CUSTOM_LOCAL_PERMIT"),
            legs,
            top_k=3,
        )
        self.assertEqual(res["order_status"], "REJECTED")
        self.assertEqual(res["rejection_code"], "NO_ELIGIBLE_LEGS")
        self.assertEqual(len(res["departure_order"]["eligibility"]["ineligible"]), 3)
        rec = res["departure_order"]["eligibility"]["ineligible"][0]
        self.assertIn(CERT_QUALIFICATION_INSUFFICIENT, rec["reasons"])
        self.assertEqual(rec["cert_rank"], 0)


class TestVacancyDecision(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SectorDivMixerService(window_size=3, max_in_window=1)

    def test_single_sector_orchestrator_leaves_system_decided_vacancies(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        orch = SailRegattaOrchestrator(
            db_path=Path(tmp.name) / "v.db", config_dir=PROJECT_ROOT / "configs"
        )
        self.addCleanup(orch.close)
        legs = [leg(f"IB-S{i}", "INNER_BAY", min_depth_m=3.0 + 0.1 * i, base_logit=3.2 - 0.1 * i)
                for i in range(5)]
        res = orch.rank_regatta_routes(
            j70_request(request_id="VAC-01"), legs, top_k=5, persist_ledger=False
        )
        order = res["departure_order"]
        self.assertEqual(order["status"], "ISSUED")
        # Spacing rule (W=3, M=1) places the lone sector at sheet positions 1,4;
        # positions 2,3,5 are the system-decided vacancies.
        self.assertEqual(order["filled_count"], 2)
        self.assertEqual(order["vacant_count"], 3)
        self.assertEqual([line["slot_index"] for line in order["lines"]], [1, 4])
        self.assertEqual([slot["slot_index"] for slot in order["vacant_slots"]], [2, 3, 5])
        self.assertTrue(
            all(slot["reason_code"] == "WINDOW_CLUSTER_RISK" for slot in order["vacant_slots"])
        )
        self.assertEqual(res["sector_mix"]["consecutive_violations"], 0)
        self.assertIn("DIVERSITY_VACANCY_DECIDED", res["sector_mix"]["diagnostics"])
        self.assertEqual(order["vacancy_decision"]["mode"], "spacing")
        # The two alternatives still carry their UKC markings.
        self.assertTrue(all(line["under_keel_clearance_m"] > 0 for line in order["lines"]))

    def test_spacing_mixer_unit_positions(self) -> None:
        cands = [SectorMixInput(f"IB-{i}", "INNER_BAY", 0.9 - 0.01 * i) for i in range(5)]
        specs = [SectorQuotaSpec.from_raw("INNER_BAY", "1.0")]
        res = self.svc.mix_routes_with_vacancies(cands, specs, top_k=5)
        self.assertEqual([item.slot_index for item in res.items], [1, 4])
        self.assertEqual([slot.slot_index for slot in res.vacant_slots], [2, 3, 5])
        self.assertEqual(res.consecutive_violations, 0)
        self.assertTrue(res.quota_report.conservation_ok)

    def test_stop_mode_marks_every_later_slot_vacant(self) -> None:
        cands = [SectorMixInput(f"IB-{i}", "INNER_BAY", 0.9 - 0.01 * i) for i in range(4)]
        specs = [SectorQuotaSpec.from_raw("INNER_BAY", "1.0")]
        res = self.svc.mix_routes_with_vacancies(cands, specs, top_k=5, stop_on_vacancy=True)
        self.assertEqual(len(res.items), 1)
        self.assertEqual([slot.slot_index for slot in res.vacant_slots], [2, 3, 4, 5])

    def test_balanced_pool_fills_all_slots_without_vacancies(self) -> None:
        cands = [
            SectorMixInput("IB-1", "INNER_BAY", 0.99),
            SectorMixInput("OC-1", "OUTER_CHANNEL", 0.90),
            SectorMixInput("HP-1", "HEADLAND_PASS", 0.80),
            SectorMixInput("RC-1", "REEF_CORRIDOR", 0.70),
            SectorMixInput("OS-1", "OPEN_SOUND", 0.60),
        ]
        specs = [
            SectorQuotaSpec.from_raw("INNER_BAY", "0.30"),
            SectorQuotaSpec.from_raw("OUTER_CHANNEL", "0.25"),
            SectorQuotaSpec.from_raw("HEADLAND_PASS", "0.20"),
            SectorQuotaSpec.from_raw("REEF_CORRIDOR", "0.15"),
            SectorQuotaSpec.from_raw("OPEN_SOUND", "0.10"),
        ]
        res = self.svc.mix_routes_with_vacancies(cands, specs, top_k=5)
        self.assertEqual(len(res.items), 5)
        self.assertEqual(res.vacant_slots, ())
        self.assertEqual(res.consecutive_violations, 0)

    def test_legacy_force_fill_mixer_behavior_unchanged(self) -> None:
        # The original mix_routes contract must keep force-filling and relaxing.
        cands = [
            SectorMixInput("IB-1", "INNER_BAY", 0.92),
            SectorMixInput("IB-2", "INNER_BAY", 0.87),
            SectorMixInput("IB-3", "INNER_BAY", 0.81),
        ]
        specs = [SectorQuotaSpec.from_raw("INNER_BAY", "1.0")]
        res = self.svc.mix_routes(cands, specs, top_k=3)
        self.assertEqual(len(res.items), 3)
        self.assertIn("DIVERSITY_RELAXED", res.diagnostics)
        self.assertEqual(res.consecutive_violations, 2)


class TestCrewQuotaRejection(DepartureOrderTestBase):
    def test_crew_below_vessel_quota_refuses_order_and_audits_ledger(self) -> None:
        res = self.rank(
            j70_request(request_id="CREW-BAD", crew_count=2),
            legs=[leg("IB-1")],
            top_k=3,
            persist_ledger=True,
        )
        self.assertEqual(res["order_status"], "REJECTED")
        self.assertEqual(res["rejection_code"], CREW_QUOTA_INSUFFICIENT)
        order = res["departure_order"]
        self.assertEqual(order["status"], "REJECTED")
        self.assertFalse(order["issued"])
        self.assertEqual(order["crew"]["crew_count"], 2)
        self.assertEqual(order["crew"]["required_crew"], 3)
        self.assertFalse(order["crew"]["quota_met"])
        self.assertEqual(order["lines"], [])
        self.assertEqual(res["final_shortlist"], [])
        self.assertIsNotNone(res["ledger_entry"])

        latest = self.orch.ledger.list_entries(limit=1)[0]
        self.assertEqual(latest.request_id, "CREW-BAD")
        self.assertEqual(latest.selected_leg_ids, ())
        self.assertTrue(
            any(item.get("reason_code") == CREW_QUOTA_INSUFFICIENT for item in latest.excluded_legs)
        )
        self.assertTrue(self.orch.ledger.verify_hash_chain().valid)

    def test_prep_layer_raises_crew_quota_validation_error(self) -> None:
        with self.assertRaises(SkipperRequestError) as cm:
            self.orch.skipper_prep.prepare(j70_request(request_id="PREP-CREW", crew_count=1))
        self.assertEqual(cm.exception.code, CREW_QUOTA_INSUFFICIENT)
        # The resolved context is attached so order layers can render a sheet.
        self.assertIsNotNone(cm.exception.prepared_context)
        self.assertEqual(cm.exception.prepared_context.crew_count, 1)
        self.assertEqual(cm.exception.prepared_context.vessel_class, "J70_KEELBOAT")

    def test_crew_at_quota_is_accepted(self) -> None:
        res = self.rank(
            j70_request(request_id="CREW-OK", crew_count=3),
            legs=[leg("IB-1", min_depth_m=3.0), leg("IB-2", min_depth_m=2.9, base_logit=3.0)],
            top_k=2,
        )
        self.assertEqual(res["order_status"], "ISSUED")
        self.assertTrue(res["departure_order"]["crew"]["quota_met"])

    def test_unknown_vessel_is_ood_rejected_not_crew_gated(self) -> None:
        # Unregistered vessel has no registered crew quota; the safety OOD guard
        # owns that rejection path.
        res = self.rank(
            j70_request(request_id="CREW-UNKNOWN-VESSEL", vessel_class="HYDROFOIL_PROTOTYPE_X", crew_count=1),
            legs=[leg("L1", min_depth_m=3.0)],
            top_k=3,
        )
        self.assertTrue(res["ood_rejected"])
        self.assertEqual(res["departure_order"]["status"], "OOD_REJECTED")
        self.assertIn("OOD_UNKNOWN_VESSEL", res["safety_ranking"]["ood"]["reasons"])


class TestVersionPinningUnderConcurrency(DepartureOrderTestBase):
    def test_pinned_rank_config_immune_to_broadcast_rotation(self) -> None:
        ranker = LegSafetyRankerService()
        pinned = RankerCalibrationConfig(
            config_hash="order-pinned-hash", policy_version=7, temperature=1.15
        )
        first = ranker.score_request(
            "R", [LegCandidateInput("L1", "INNER_BAY", 3.0)], config=pinned
        )
        self.assertEqual(first.config_hash, "order-pinned-hash")
        self.assertEqual(first.policy_version, 7)

        # A concurrent publish/rollback broadcasts a new shared config.
        ranker.update_config(
            RankerCalibrationConfig(config_hash="rotated-hash", policy_version=8, temperature=1.4)
        )
        pinned_again = ranker.score_request(
            "R", [LegCandidateInput("L1", "INNER_BAY", 3.0)], config=pinned
        )
        self.assertEqual(pinned_again.config_hash, "order-pinned-hash")
        self.assertEqual(pinned_again.policy_version, 7)
        default_call = ranker.score_request("R", [LegCandidateInput("L1", "INNER_BAY", 3.0)])
        self.assertEqual(default_call.config_hash, "rotated-hash")
        self.assertEqual(default_call.policy_version, 8)

    def test_deterministic_rollback_mid_rank_keeps_one_version(self) -> None:
        active = self.orch.policy_vault.get_active_policy()
        enter = threading.Event()
        proceed = threading.Event()
        original_score = self.orch.safety_ranker.score_request

        def slow_score(request_id, candidates, use_cache=True, config=None):
            enter.set()
            self.assertTrue(proceed.wait(timeout=5))
            return original_score(request_id, candidates, use_cache=use_cache, config=config)

        self.orch.safety_ranker.score_request = slow_score  # type: ignore[method-assign]
        holder: dict = {}

        def run_order() -> None:
            holder["res"] = self.orch.rank_regatta_routes(
                j70_request(request_id="RACE-DET"),
                candidate_legs=[leg("IB-1"), leg("OC-1", sector="OUTER_CHANNEL", min_depth_m=4.0)],
                top_k=4,
                persist_ledger=False,
            )

        worker = threading.Thread(target=run_order)
        worker.start()
        self.assertTrue(enter.wait(timeout=5))
        # Concurrent rollback issued directly against the vault (broadcast path),
        # swapping the shared ranker/gust config while the order is in flight.
        receipt = self.orch.policy_vault.rollback_to(
            PolicyRollbackRequest(expected_version=active.version, target_version=1)
        )
        self.assertNotEqual(receipt.snapshot.version, active.version)
        proceed.set()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())

        res = holder["res"]
        order = res["departure_order"]
        self.assertEqual(res["policy_version"], active.version)
        self.assertEqual(res["config_hash"], active.config_hash)
        self.assertEqual(res["safety_ranking"]["policy_version"], active.version)
        self.assertEqual(res["safety_ranking"]["config_hash"], active.config_hash)
        self.assertEqual(res["gust_rerank"]["policy_version"], active.version)
        self.assertEqual(order["policy_version"], active.version)
        self.assertEqual(order["config_hash"], active.config_hash)
        self.assertTrue(order["version_consistent"])
        # Quota weights used by the mixer are exactly the pinned snapshot's.
        self.assertEqual(order["sector_weights"], dict(active.sector_weights))

    def test_threaded_ranks_and_rollbacks_never_mix_versions(self) -> None:
        errors: list[str] = []
        observed: list[int] = []

        def rank_worker(idx: int) -> None:
            try:
                for j in range(6):
                    res = self.orch.rank_regatta_routes(
                        j70_request(request_id=f"RACE-TH-{idx}-{j}"),
                        candidate_legs=[
                            leg(f"IB-{idx}-{j}", "INNER_BAY", base_logit=3.2),
                            leg(f"OC-{idx}-{j}", sector="OUTER_CHANNEL", min_depth_m=4.0, base_logit=3.0),
                        ],
                        top_k=3,
                        persist_ledger=False,
                    )
                    order = res["departure_order"]
                    observed.append(res["policy_version"])
                    versions = {s.version: s for s in self.orch.policy_vault.list_versions()}
                    if not (
                        res["policy_version"]
                        == res["safety_ranking"]["policy_version"]
                        == res["gust_rerank"]["policy_version"]
                        == order["policy_version"]
                    ):
                        errors.append(f"version mismatch worker={idx} j={j}")
                    if res["config_hash"] != order["config_hash"] or not order["version_consistent"]:
                        errors.append(f"hash mismatch worker={idx} j={j}")
                    pinned_snap = versions.get(order["policy_version"])
                    if pinned_snap is not None and order["sector_weights"] != dict(pinned_snap.sector_weights):
                        errors.append(f"quota weights mismatch worker={idx} j={j}")
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(f"worker {idx} raised {type(exc).__name__}: {exc}")

        def mutation_worker() -> None:
            for _ in range(8):
                active = self.orch.policy_vault.get_active_policy()
                try:
                    self.orch.publish_policy(
                        {
                            "expected_version": active.version,
                            "sector_weights": {
                                "INNER_BAY": "0.40",
                                "OUTER_CHANNEL": "0.25",
                                "HEADLAND_PASS": "0.15",
                                "REEF_CORRIDOR": "0.10",
                                "OPEN_SOUND": "0.10",
                            },
                            "temperature": 1.15,
                            "ood_energy_threshold": -1.25,
                            "max_safe_gust_knots": 30.0,
                            "note": "concurrency test",
                        }
                    )
                except Exception as exc:
                    if type(exc).__name__ != "StalePolicyVersionError":
                        errors.append(f"mutation raised {type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=rank_worker, args=(i,)) for i in range(3)]
        mut = threading.Thread(target=mutation_worker)
        for thread in threads:
            thread.start()
        mut.start()
        mut.join(timeout=30)
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertGreater(len(observed), 0)


class TestDepartureOrderHttpRoute(DepartureOrderTestBase):
    def test_departure_route_returns_marked_order(self) -> None:
        server, _ = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = json.dumps(
                {
                    "request": j70_request(request_id="HTTP-DO-01"),
                    "candidates": [leg("IB-1"), leg("OC-1", "OUTER_CHANNEL", min_depth_m=4.0)],
                    "top_k": 3,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/departure-orders",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["departure_order"]["status"], "ISSUED")
            self.assertTrue(
                all("under_keel_clearance_m" in line for line in body["departure_order"]["lines"])
            )
        finally:
            server.shutdown()
            server.server_close()

    def test_skipper_prepare_endpoint_rejects_short_crew_with_400(self) -> None:
        server, _ = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = json.dumps(j70_request(request_id="HTTP-CREW-PREP", crew_count=1)).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/skipper/prepare",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 400)
            body = json.loads(cm.exception.read().decode("utf-8"))
            self.assertEqual(body["error"], CREW_QUOTA_INSUFFICIENT)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
