"""Round 1 observation adapter; actual ingest/registry and E0 are untouched."""
from __future__ import annotations

import copy
import hashlib
import json
import time
import urllib.error
import urllib.request

import numpy as np

from .comparison import POLICIES, RecordedEnvironment
from .experiment_api import summarize_reading
from .live_env import LiveEnvironment

SECURITY = {"message_verify": ("valid", "invalid"),
            "sequence_check": ("fresh", "stale")}
LIVE_POLICIES = ("B2_exhaustive", "B6_EACLD")
PROFILES = ("original", "unavailable", "flip")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def identity(runner):
    return {
        "model_sha256": digest({"priors": runner.engine.model.priors,
                                "emissions": runner.engine.model.emissions}),
        "config_sha256": digest(runner.config),
    }


def reported(action, actual, profile):
    """Preserve structural unavailability; change only reported observation."""
    if action not in SECURITY or profile not in PROFILES:
        raise ValueError("unknown verifier/profile")
    options = SECURITY[action]
    if actual not in (*options, "unavailable"):
        raise ValueError("unknown actual security observation")
    if actual == "unavailable" or profile == "unavailable":
        return "unavailable"
    if profile == "flip":
        return options[1 - options.index(actual)]
    return actual


class Round1Environment(LiveEnvironment):
    def __init__(self, *, integrity="original", freshness="original",
                 expose_integrity=True, expose_freshness=True, **kwargs):
        super().__init__(**kwargs)
        if integrity not in PROFILES or freshness not in PROFILES:
            raise ValueError("invalid diagnostic reporting profile")
        if type(expose_integrity) is not bool or type(expose_freshness) is not bool:
            raise ValueError("invalid P1 mask")
        self.profiles = {"message_verify": integrity, "sequence_check": freshness}
        self.actual = {"message_verify": self.reading.mac_status,
                       "sequence_check": self.reading.sequence_status}
        self.reported = {a: reported(a, v, self.profiles[a])
                         for a, v in self.actual.items()}
        self.public["passive"] = {
            "passive_mac": self.reported["message_verify"] if expose_integrity
                and self.reported["message_verify"] != "unavailable" else None,
            "passive_sequence": self.reported["sequence_check"] if expose_freshness
                and self.reported["sequence_check"] != "unavailable" else None,
        }
        self.records = {}
        self._numeric = None
        self._http = None

    def _classify_temperature(self, value):
        self._numeric = value if type(value) is int else None
        return super()._classify_temperature(value)

    def _post(self, url, body):
        # HTTP application-body sizes are not wire-byte measurements. A reply
        # confirms the request reached the peer; connection failures are marked
        # separately rather than converted into a fabricated byte count.
        self._http = {"request_body_bytes": len(body), "response_body_bytes": 0,
                      "request_confirmed": False, "error": None}
        request = urllib.request.Request(url, data=body,
                    headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                self._http["request_confirmed"] = True
                self._http["status"] = response.status
                data = response.read(4097)
                self._http["response_body_bytes"] = len(data)
                if response.status != 200 or len(data) > 4096:
                    raise ValueError("unexpected probe response")
        except urllib.error.HTTPError as exc:
            self._http["request_confirmed"] = True
            self._http["status"] = exc.code
            self._http["error"] = "HTTPError"
            try:
                self._http["response_body_bytes"] = len(exc.read(4097))
            finally:
                exc.close()
            raise
        except (OSError, ValueError) as exc:
            self._http["error"] = type(exc).__name__
            raise
        answer = json.loads(data)
        if not isinstance(answer, dict):
            raise ValueError("invalid probe response")
        return answer, len(body) + len(data)

    def execute(self, action):
        self._numeric = None
        self._http = None
        start = time.monotonic_ns()
        outcome, metadata = super().execute(action)
        metadata = dict(metadata)
        if action in SECURITY:
            metadata.update({"actual_outcome": outcome,
                             "reporting_profile": self.profiles[action],
                             "structural_unavailability": outcome == "unavailable"})
            outcome = self.reported[action]
            metadata["http_payload_bytes_confirmed"] = 0
        else:
            metadata["temperature_mC"] = self._numeric
            metadata["http"] = self._http
            if self._http:
                metadata["http_payload_bytes_confirmed"] = (
                    self._http["response_body_bytes"] +
                    (self._http["request_body_bytes"] if self._http["request_confirmed"] else 0))
            else:
                metadata["http_payload_bytes_confirmed"] = 0
            if outcome == "unavailable" and not self._http:
                metadata["unavailable_reason"] = "probe_not_completed"
        metadata["latency_ms"] = (time.monotonic_ns() - start) / 1_000_000
        metadata["reported_outcome"] = outcome
        self.records[action] = {"outcome": outcome, "metadata": metadata}
        return outcome, metadata


def evaluate_round1(runner, *, node_id, mode, episode_id, block_id,
                    baseline_temperature_mC, high_delta_mC,
                    selected_telemetry_id, random_seed, integrity,
                    freshness, expose_integrity, expose_freshness, policy=None):
    if type(random_seed) is not int or not 0 <= random_seed < 1 << 63:
        raise ValueError("invalid seed")
    if policy is not None and policy not in LIVE_POLICIES:
        raise ValueError("invalid live policy")
    reading = runner.store.by_id(node_id, selected_telemetry_id)
    if reading is None:
        raise LookupError("selected telemetry not found")
    env = Round1Environment(
        reading=reading, verifier=runner.verifier, cfg=runner.config,
        episode_id=episode_id, block_id=block_id, mode=mode,
        baseline_temperature_mC=baseline_temperature_mC,
        high_delta_mC=high_delta_mC, integrity=integrity, freshness=freshness,
        expose_integrity=expose_integrity, expose_freshness=expose_freshness)
    passive = copy.deepcopy(env.public["passive"])
    start = time.monotonic_ns()
    if policy is None:
        for action in runner.config["actions"]:
            env.execute(action)
        elapsed = (time.monotonic_ns() - start) / 1_000_000
        evaluated = []
        for p in POLICIES:
            seed = (random_seed + int.from_bytes(hashlib.sha256(
                f"{episode_id}|{p}".encode()).digest()[:8], "little")) % (1 << 63)
            evaluated.append(runner.engine.run(
                p, RecordedEnvironment(copy.deepcopy(env.public), env.records),
                np.random.default_rng(seed)))
        timing = {"evidence_acquisition_latency_ms": elapsed,
                  "measurement_type": "shared_acquisition"}
    else:
        evaluated = [runner.engine.run(policy, env, np.random.default_rng(random_seed))]
        timing = {
            "diagnosis_latency_ms": (time.monotonic_ns() - start) / 1_000_000,
            "actual_action_count": len(env.records),
            "http_payload_bytes_confirmed": sum(
                x["metadata"]["http_payload_bytes_confirmed"] for x in env.records.values()),
            "http_requests_unconfirmed": sum(
                bool(x["metadata"].get("http")) and
                not x["metadata"]["http"]["request_confirmed"] for x in env.records.values()),
            "measurement_type": "independent_live",
        }
    return {
        **identity(runner), **timing, "episode_id": episode_id, "block_id": block_id,
        "node_id": node_id, "mode": mode, "telemetry_id": reading.id,
        "telemetry": summarize_reading(reading), "random_seed": random_seed,
        "passive_evidence": passive, "observations": env.records,
        "security_reporting": {a: {"original": env.actual[a], "reported": env.reported[a],
                              "profile": env.profiles[a],
                              "structural_unavailability": env.actual[a] == "unavailable"}
                               for a in SECURITY},
        "policies": evaluated,
    }
