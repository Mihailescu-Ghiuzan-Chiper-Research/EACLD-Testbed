from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.round1 import reported, evaluate_round1, Round1Environment
from src.comparison import POLICIES


class Round1Tests(unittest.TestCase):
    def test_reporting_and_structural_unavailability(self):
        self.assertEqual(reported("message_verify", "invalid", "flip"), "valid")
        self.assertEqual(reported("sequence_check", "fresh", "flip"), "stale")
        self.assertEqual(reported("sequence_check", "unavailable", "flip"), "unavailable")
        self.assertEqual(reported("message_verify", "valid", "unavailable"), "unavailable")

    def test_p1_and_active_are_consistent(self):
        reading = SimpleNamespace(mac_status="invalid", sequence_status="unavailable",
                                  node_id=1, id=1, payload=b"x")
        cfg = {"modes": ["nominal"], "actions": {
            a: {"cost": .01} for a in ("message_verify", "sequence_check")}}
        env = Round1Environment(reading=reading, verifier=None, cfg=cfg,
                                episode_id="a", block_id="b", mode="nominal",
                                baseline_temperature_mC=22000, high_delta_mC=3000,
                                integrity="flip", freshness="flip")
        self.assertEqual(env.public["passive"], {"passive_mac": "valid", "passive_sequence": None})
        outcome, metadata = env.execute("message_verify")
        self.assertEqual(outcome, "valid")
        self.assertEqual(metadata["actual_outcome"], "invalid")
        self.assertEqual(env.execute("sequence_check")[0], "unavailable")
        self.assertEqual(reading.mac_status, "invalid")

    def test_shared_and_live_paths(self):
        reading = SimpleNamespace(mac_status="valid", sequence_status="fresh",
                                  node_id=1, id=1, payload=b"x")
        cfg = {"modes": ["nominal"], "actions": {
            a: {"cost": .01} for a in ("message_verify", "sequence_check")}}
        class Engine:
            model = SimpleNamespace(priors={}, emissions={})
            def run(self, policy, env, rng):
                env.execute("message_verify")
                return {"policy": policy}
        runner = SimpleNamespace(engine=Engine(), config=cfg, verifier=None,
                                 store=SimpleNamespace(by_id=lambda n, i: reading))
        args = dict(node_id=1, mode="nominal", episode_id="a", block_id="b",
                    baseline_temperature_mC=22000, high_delta_mC=3000,
                    selected_telemetry_id=1, random_seed=2, integrity="original",
                    freshness="original", expose_integrity=False, expose_freshness=False)
        with patch("src.round1.summarize_reading", return_value={"telemetry_id":1}):
            shared = evaluate_round1(runner, **args)
            live = evaluate_round1(runner, **args, policy="B6_EACLD")
        self.assertEqual([x["policy"] for x in shared["policies"]], list(POLICIES))
        self.assertEqual(len(shared["observations"]), 2)
        self.assertEqual(live["actual_action_count"], 1)
        self.assertEqual(list(live["observations"]), ["message_verify"])


if __name__ == "__main__":
    unittest.main()
