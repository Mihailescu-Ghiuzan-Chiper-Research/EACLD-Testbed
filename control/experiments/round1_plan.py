"""Deterministic, paired experiment plan for the Round 1 testbed campaign."""
from __future__ import annotations

import hashlib
import json
import math
import random

CAUSES = ("H1", "H2", "H3", "H4")
MODES = ("nominal", "degraded")
POLICIES = ("B0_passive_P0", "B1_passive_P1", "B2_exhaustive", "B3_random",
            "B4_entropy_greedy", "B5_naive_independence", "B6_EACLD")
LIVE = ("B2_exhaustive", "B6_EACLD")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate_config(cfg):
    ints = {
        "schema": (1, 1), "node_id": (1, 65535), "humidity_mPct": (0, 100000),
        "threshold_mC": (3000, 3000), "seed_start": (0, 2**31 - 1),
        "seeds": (10, 10), "timeout_seconds": (1, 3600),
        "blocks_per_mode": (10, 10), "t3_repetitions_per_mode": (2, 2),
        "t4_repetitions_per_mode": (1, 100), "t5_pairs_per_cause_mode": (1, 100),
    }
    for key, (lo, hi) in ints.items():
        if type(cfg.get(key)) is not int or not lo <= cfg[key] <= hi:
            raise ValueError(f"invalid plan field {key}")
    if type(cfg.get("poll_seconds")) not in (int, float) or not 0 < cfg["poll_seconds"] <= 10:
        raise ValueError("invalid polling interval")
    for key in ("model_sha256", "config_sha256"):
        v = cfg.get(key)
        if not isinstance(v, str) or len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
            raise ValueError(f"invalid {key}")
    if type(cfg.get("phase_full_enabled")) is not bool:
        raise ValueError("invalid phase gate")


def rng(cfg, phase, test, mode, index, stream):
    seed = cfg["seed_start"] + (index % cfg["seeds"])
    return random.Random(int(digest([seed, phase, test, mode, index, stream])[:16], 16))


def base_profile(cfg, phase, test, mode, i):
    baseline = 0x5500 + rng(cfg, phase, test, mode, i, "baseline").randrange(256)
    r = rng(cfg, phase, test, mode, i, "availability")
    down_r, down_n = r.random() < .08, r.random() < .105
    return {
        "baseline_mC": baseline, "seed": cfg["seed_start"] + i % cfg["seeds"],
        "probes": {
            "reference": {"unavailable": mode == "degraded" and down_r,
                          "latency_ms": 120 if mode == "degraded" else 0},
            "nodes": {"unavailable": mode == "degraded" and down_n,
                      "latency_ms": 120 if mode == "degraded" else 0},
        },
        "drift_mC": 0, "offsets_mC": {"reference": 0, "nodes": 0},
        "amplitude_mC": 6912,
        "security": {"integrity": "original", "freshness": "original",
                     "expose_integrity": True, "expose_freshness": True},
    }


def unit(cfg, phase, test, config, mode, i, cause, *, suffix="", truth=None,
         profile=None, policy=None, position=None):
    block = f"R1-{phase}-{test}-{mode}-B{i+1:02d}"
    ident = f"{block}-{config}-{cause}{suffix}"
    return {"id": ident, "block": block, "test": test, "config": config,
            "mode": mode, "cause": cause, "truth": [cause] if truth is None else truth,
            "profile": profile if profile is not None else base_profile(cfg, phase, test, mode, i),
            "policy": policy, "position": position}


def group(units, group_id=None):
    return {"id": group_id or units[0]["id"], "test": units[0]["test"], "units": units}


def make_plan(cfg, phase):
    validate_config(cfg)
    if phase not in ("pilot", "full"):
        raise ValueError("unknown phase")
    pilot = phase == "pilot"
    groups = []
    # T1: shared block seed, amplitudes, outage schedule and standard normals.
    for j in range(1, 8):
        pairs = [(MODES[(j - 1) % 2] if j < 7 else "degraded", 9 if j == 7 else 0)] if pilot else [
            (m, i) for m in MODES for i in range(10)]
        for mode, i in pairs:
            order = list(CAUSES)
            rng(cfg, phase, "T1", mode, i, "cause-order").shuffle(order)
            for cause in order:
                p = base_profile(cfg, phase, "T1", mode, i)
                p["amplitude_mC"] = 6912 if j == 1 else (3000 if i < 5 else 3500)
                sigma = 0 if j <= 2 else 300 if j == 3 else 800
                rho = .75 if j >= 5 else 0.
                z = rng(cfg, phase, "T1", mode, i, f"noise-{cause}")
                zc, zr, zn = [z.gauss(0, 1) for _ in range(3)]
                p["noise"] = {"sigma_mC": sigma, "rho": rho, "zc": zc, "zr": zr, "zn": zn}
                p["offsets_mC"] = {
                    "reference": round(sigma * (math.sqrt(rho)*zc + math.sqrt(1-rho)*zr)),
                    "nodes": round(sigma * (math.sqrt(rho)*zc + math.sqrt(1-rho)*zn)),
                }
                if pilot and j == 3 and cause == "H1":
                    p["offsets_mC"] = {"reference": -200, "nodes": 200}
                    p["noise"]["pilot_forced_boundary_check"] = True
                    p["probes"] = {k: {"unavailable": False, "latency_ms": 0}
                                   for k in ("reference", "nodes")}
                if j >= 6:
                    p["drift_mC"] = round(-800 + 1600*i/9)
                if j == 7 and mode == "degraded":
                    delay = rng(cfg, phase, "T1", mode, i, "variable-latency")
                    for k in ("reference", "nodes"):
                        p["probes"][k]["latency_ms"] = delay.randint(0, 240)
                groups.append(group([unit(cfg, phase, "T1", f"T1.{j}", mode, i, cause, profile=p)]))
    # T2: randomized independent I and F assignments with fixed margins.
    def profiles(mode, stream):
        n = 2 if mode == "nominal" else 3
        a = ["original"]*5 + ["unavailable"]*n + ["flip"]*(5-n)
        rng(cfg, phase, "T2", mode, 0, stream).shuffle(a)
        return a
    for j in range(1, 6):
        pairs = ([("nominal", 0)] if j == 1 else
                 [("nominal", 0), ("degraded", 1)]) if pilot else [
                     (m, i) for m in MODES for i in range(10)]
        for mode, i in pairs:
            I, F = profiles(mode, "integrity"), profiles(mode, "freshness")
            masks = [(False, False)]*4 + [(True, False)]*2 + [(False, True)]*2 + [(True, True)]*2
            rng(cfg, phase, "T2", mode, 0, "p1").shuffle(masks)
            a, b = I[i], F[i]
            expose_i, expose_f = masks[i]
            if pilot:
                a = "unavailable" if i == 0 else "flip"
                b = "flip" if i == 0 else "unavailable"
                expose_i, expose_f = False, False
            order = list(CAUSES)
            rng(cfg, phase, "T2", mode, i, "cause-order").shuffle(order)
            for cause in order:
                p = base_profile(cfg, phase, "T2", mode, i)
                p["security"] = {
                    "integrity": a if j in (2, 4, 5) else "original",
                    "freshness": (a if j == 5 else b) if j in (3, 4, 5) else "original",
                    "expose_integrity": expose_i, "expose_freshness": expose_f,
                }
                groups.append(group([unit(cfg, phase, "T2", f"C{j}", mode, i, cause, profile=p)]))
    # T3: eight selected observation positions, not all background MQTT frames.
    patterns = {25: [(2, 6), (3, 7)], 50: [(2, 4, 6, 8), (1, 3, 5, 7)]}
    for j, (attack, intensity) in enumerate(
            [("H3",25), ("H3",50), ("H4",25), ("H4",50)], 1):
        pairs = [(MODES[(j-1)%2], (j-1)%2)] if pilot else [
            (m, i) for m in MODES for i in range(cfg["t3_repetitions_per_mode"])]
        for mode, i in pairs:
            affected = patterns[intensity][i]
            p = base_profile(cfg, phase, "T3", mode, i)
            rows = []
            for pos in range(1, 9):
                applied = pos in affected
                rows.append(unit(cfg, phase, "T3", f"T3.{j}", mode, i, attack,
                    suffix=f"-P{pos:02d}", truth=[attack] if applied else [],
                    profile=p, position=pos))
            groups.append(group(rows, rows[0]["id"].rsplit("-P",1)[0]))
    # T4: simultaneous causes and reference-only abnormality.
    for j, (cause, truth) in enumerate([
            ("H1H2", ["H1","H2"]), ("H2H3", ["H2","H3"]), ("REF", [])], 1):
        pairs = [(MODES[(j-1)%2], 0)] if pilot else [
            (m, i) for m in MODES for i in range(cfg["t4_repetitions_per_mode"])]
        for mode, i in pairs:
            p = base_profile(cfg, phase, "T4", mode, i)
            # Keep the reference available in every matched T4 scenario:
            # a reference-only defect must be observable, not an outage.
            p["probes"]["reference"]["unavailable"] = False
            if cause == "REF":
                p["offsets_mC"]["reference"] = 6912
            groups.append(group([unit(cfg, phase, "T4", f"T4.{j}", mode, i,
                                       cause, truth=truth, profile=p)]))
    # T5: independent executions in balanced order with the same profile.
    for j, cause in enumerate(CAUSES):
        pairs = [(MODES[j%2], 0)] if pilot else [
            (m, i) for m in MODES for i in range(cfg["t5_pairs_per_cause_mode"])]
        for mode, i in pairs:
            p = base_profile(cfg, phase, "T5", mode, i)
            order = (LIVE if j < 2 else LIVE[::-1]) if pilot else (
                LIVE if (j + MODES.index(mode) + i) % 2 == 0 else LIVE[::-1])
            rows = [unit(cfg, phase, "T5", "live", mode, i, cause,
                         suffix="-"+policy[:2], profile=p, policy=policy) for policy in order]
            groups.append(group(rows, rows[0]["id"].rsplit("-",1)[0]))
    rows = [r for g in groups for r in g["units"]]
    if len({r["id"] for r in rows}) != len(rows) or len({g["id"] for g in groups}) != len(groups):
        raise ValueError("duplicate plan identifiers")
    return {"schema": 1, "phase": phase, "configuration": cfg, "groups": groups,
            "totals": totals(groups)}


def totals(groups):
    counts = {f"T{i}": {"units":0,"evaluations":0,"groups":0} for i in range(1,6)}
    for g in groups:
        c = counts[g["test"]]
        c["groups"] += 1
        for row in g["units"]:
            c["units"] += 1
            c["evaluations"] += 1 if row["policy"] else 7
    return {"by_test": counts, "units": sum(c["units"] for c in counts.values()),
            "evaluations": sum(c["evaluations"] for c in counts.values())}
