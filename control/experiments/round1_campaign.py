"""Round 1 orchestrator for the existing isolated EACLD laboratory.

Run only on VM-CONTROL. All telemetry and active observations are acquired
through the deployed services. Experimental truth stays in this process.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import json
import math
import os
from pathlib import Path
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from h1_run import ApiError, ProtocolError, control_command, request_json, run_command
from round1_plan import CAUSES, POLICIES, LIVE, digest, make_plan

ROOT = Path(__file__).resolve().parents[2]
CONTROL = ROOT / "control"
NODES = "http://10.60.30.12:8300"
REFERENCE = "http://10.60.30.13:8300"
EDGE = "http://10.60.30.14:8300"
CORE = "http://10.60.30.15:8300"
AGENTS = {"nodes": NODES, "reference": REFERENCE}
ACTION = EDGE + "/v1/g2/intervention"
ZERO = {"unavailable": False, "latency_ms": 0}


def require(condition, message):
    if not condition:
        raise ProtocolError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def verify_profile(actual, requested):
    require(all(actual.get(k) == v and type(actual.get(k)) is type(v)
                for k, v in requested.items()), "profile readback mismatch")
    require(type(actual.get("revision")) is int, "profile revision missing")


def validate_evaluation(e, unit, selected, cfg, execution_id, temp, bias):
    require(e.get("episode_id") == execution_id and e.get("block_id") == unit["block"]
            and e.get("node_id") == cfg["node_id"] and e.get("mode") == unit["mode"]
            and e.get("telemetry_id") == selected["telemetry_id"], "evaluation identity mismatch")
    require(e.get("telemetry") == selected, "selected frame evidence changed")
    for key in ("model_sha256", "config_sha256"):
        require(e.get(key) == cfg[key], f"{key} mismatch")
    wanted = [unit["policy"]] if unit["policy"] else list(POLICIES)
    rows = e.get("policies", [])
    require([x.get("policy") for x in rows] == wanted, "missing or duplicate policy result")
    require(e.get("random_seed") == unit["profile"]["seed"], "seed mismatch")
    require(e.get("measurement_type") == ("independent_live" if unit["policy"] else
            "shared_acquisition"), "wrong acquisition path")
    obs = e.get("observations", {})
    sec = unit["profile"]["security"]
    security = e.get("security_reporting", {})
    for action, field, profile, expose, values in (
        ("message_verify","mac_status","integrity","expose_integrity",("valid","invalid")),
        ("sequence_check","sequence_status","freshness","expose_freshness",("fresh","stale")),
    ):
        original = selected[field]
        expected = ("unavailable" if original == "unavailable" or sec[profile] == "unavailable"
                    else values[1-values.index(original)] if sec[profile] == "flip" else original)
        record = security.get(action, {})
        require(record.get("original") == original and record.get("reported") == expected
                and record.get("profile") == sec[profile], "security reporting mismatch")
        passive = "passive_mac" if action == "message_verify" else "passive_sequence"
        require(e.get("passive_evidence", {}).get(passive) ==
                (expected if sec[expose] and expected != "unavailable" else None),
                "P1 exposure mismatch")
        if action in obs:
            require(obs[action]["outcome"] == expected, "active security reporting mismatch")
    if not unit["policy"]:
        require(set(obs) == {"reference_read","node_challenge","message_verify","sequence_check"},
                "shared evidence acquisition incomplete")
    for action, agent in (("reference_read","reference"),("node_challenge","nodes")):
        if action not in obs:
            continue
        result = obs[action]
        md = result["metadata"]
        value = md.get("temperature_mC")
        outcome = result["outcome"]
        p = unit["profile"]
        if p["probes"][agent]["unavailable"]:
            require(outcome == "unavailable" and value is None, "planned outage not realized")
        else:
            require(type(value) is int and outcome != "unavailable",
                    "unexpected unavailable or missing numeric observation")
            expected = temp + (bias if agent == "nodes" else 0) + p["offsets_mC"][agent]
            require(value == expected, "numeric intervention not realized")
            require(outcome == ("high" if value >= p["baseline_mC"] + cfg["threshold_mC"]
                    else "normal"), "numeric categorization mismatch")
        require(md["latency_ms"] >= 0, "invalid acquisition time")
    for row in rows:
        prob = row.get("probabilities_h")
        require(isinstance(prob, list) and len(prob) == 4 and all(
            isinstance(p, (int,float)) and math.isfinite(p) and 0 <= p <= 1 for p in prob)
            and abs(sum(prob)-1) < 1e-6, "invalid posterior")
        require(row.get("episode_id") == execution_id and row.get("block_id") == unit["block"]
                and row.get("mode") == unit["mode"], "policy result identity mismatch")
        actions = row.get("actions", [])
        require(len(actions) == len(set(actions)) == row["probe_count"] and
                all(a in obs for a in actions), "invalid action trace")
        require([t["action"] for t in row["trace"]] == actions and
                all(t["observation"] == obs[t["action"]]["outcome"] for t in row["trace"]),
                "trace/evidence mismatch")
        require(row["decision"] in (*CAUSES, "H1_or_H2", "H3_or_H4", "unresolved"),
                "unknown verdict")
    if unit["policy"]:
        require(set(obs) == set(rows[0]["actions"]) and e["actual_action_count"] == len(obs)
                and e["diagnosis_latency_ms"] >= 0 and e["http_payload_bytes_confirmed"] >= 0,
                "live execution evidence mismatch")


class Campaign:
    def __init__(self, cfg, *, request=request_json, control=control_command,
                 sleeper=time.sleep, clock=time.monotonic):
        self.cfg = cfg
        self.request, self.control = request, control
        self.sleeper, self.clock = sleeper, clock
        self.node = cfg["node_id"]
        self.bias_url = NODES + "/v1/nodes/bias"
        self.bias_query = self.bias_url + "?" + urlencode({"node_id":self.node})
        self.edge_status = ACTION + "/status?" + urlencode({"node_id":self.node})
        self.latest_url = CORE + "/v1/telemetry/latest?" + urlencode({"node_id":self.node})

    def call(self, operation):
        return self.control(operation, CONTROL)

    def wait(self, callback):
        deadline = self.clock() + self.cfg["timeout_seconds"]
        while self.clock() < deadline:
            try:
                value = callback()
            except ApiError as exc:
                if exc.status != 404:
                    raise
                value = None
            if value is not None and value is not False:
                return value
            self.sleeper(self.cfg["poll_seconds"])
        raise ProtocolError("timeout waiting for experimental evidence")

    def health(self):
        for name in ("nodes","reference","edge","core"):
            require(self.call(["agent-health",name]).get("status") == "ok",
                    f"{name} agent is unavailable")
        current = self.request("GET", CORE+"/v1/round1/status")
        require(current.get("status") == "ok", "Round 1 extension unavailable")
        for key in ("model_sha256","config_sha256"):
            require(current.get(key) == self.cfg[key], "frozen E0 identity mismatch")

    def snapshot(self):
        return {
            "plant": self.call(["state"]),
            "bias": self.request("GET", self.bias_query),
            "edge": self.request("GET", self.edge_status),
            "probes": {k:self.request("GET", url+"/v1/probe-condition")
                       for k,url in AGENTS.items()},
            "offsets": {k:self.request("GET", url+"/v1/round1/offset")
                        for k,url in AGENTS.items()},
        }

    def assert_nominal(self, state):
        require(state["bias"].get("bias_temperature_mC") == 0 and
                state["bias"].get("bias_humidity_mPct") == 0, "nonzero initial bias")
        require(state["edge"].get("status") == "ok" and
                state["edge"].get("pending_action") is None, "G2 not idle")
        for k in AGENTS:
            verify_profile(state["probes"][k], ZERO)
            verify_profile(state["offsets"][k], {"offset_mC":0})

    def configure(self, url, expected):
        before = self.request("GET",url)
        self.request("POST",url,expected)
        after = self.request("GET",url)
        verify_profile(after,expected)
        require(after["revision"] > before["revision"], "profile revision did not advance")
        return after

    def bias(self, value):
        before = self.request("GET", self.bias_query)
        expected = {"node_id":self.node, "bias_temperature_mC":value,"bias_humidity_mPct":0}
        self.request("POST", self.bias_url, expected)
        after = self.request("GET", self.bias_query)
        verify_profile(after, expected)
        require(after["revision"] > before["revision"],"bias revision did not advance")
        return after

    def reset_plant(self, temperature, humidity):
        state = self.call(["reset","--temperature-mC",str(temperature),
                           "--ambient-temperature-mC",str(temperature),
                           "--humidity-mPct",str(humidity),
                           "--ambient-humidity-mPct",str(humidity)])
        require(state.get("temperature_mC") == temperature and
                state.get("humidity_mPct") == humidity and state.get("step_id") == 0,
                "plant reset mismatch")
        return state

    def prepare(self, u):
        p = u["profile"]
        temp = p["baseline_mC"]+p["drift_mC"]
        bias = p["amplitude_mC"] if "H2" in u["truth"] else 0
        self.reset_plant(temp, self.cfg["humidity_mPct"])
        if "H1" in u["truth"]:
            self.call(["inject","--start-step","1","--end-step","2",
                       "--temperature-disturbance-mC",str(p["amplitude_mC"])])
            state = self.call(["step","--count","1"])
            temp += p["amplitude_mC"]
            require(state.get("temperature_mC") == temp and state.get("step_id") == 1,
                    "H1 process intervention mismatch")
            private = self.call(["private"])
            require(any(s.get("cause_labels") == "H1" for s in private.get("private_steps",[])),
                    "private H1 intervention not recorded")
        self.bias(bias)
        for k,url in AGENTS.items():
            self.configure(url+"/v1/probe-condition",p["probes"][k])
            self.configure(url+"/v1/round1/offset",{"offset_mC":p["offsets_mC"][k]})
        return temp,bias

    def confirm(self, u, temp, bias):
        state = self.snapshot()
        require(state["plant"]["temperature_mC"] == temp and
                state["plant"]["humidity_mPct"] == self.cfg["humidity_mPct"],
                "process changed during diagnostic acquisition")
        require(state["bias"]["bias_temperature_mC"] == bias and
                state["bias"]["bias_humidity_mPct"] == 0, "sensor bias changed")
        require(state["edge"]["pending_action"] is None, "unconsumed G2 intervention")
        for k in AGENTS:
            verify_profile(state["probes"][k], u["profile"]["probes"][k])
            verify_profile(state["offsets"][k], {"offset_mC":u["profile"]["offsets_mC"][k]})
        return state

    def restore(self, initial):
        errors = []
        operations = [
            ("G2",lambda:self.request("POST",ACTION,{"action":"clear","node_id":self.node})),
            ("node bias",lambda:self.bias(0)),
        ]
        for k,url in AGENTS.items():
            operations += [
                (k+" offset",lambda url=url:self.configure(url+"/v1/round1/offset",{"offset_mC":0})),
                (k+" probe",lambda url=url:self.configure(url+"/v1/probe-condition",ZERO)),
            ]
        operations.append(("plant",lambda:self.reset_plant(initial["plant"]["temperature_mC"],
                                                        initial["plant"]["humidity_mPct"])))
        for name, op in operations:
            try:
                op()
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
        final = None
        try:
            final = self.snapshot()
            self.assert_nominal(final)
            require(final["plant"]["temperature_mC"] == initial["plant"]["temperature_mC"] and
                    final["plant"]["humidity_mPct"] == initial["plant"]["humidity_mPct"],
                    "plant was not restored")
        except Exception as exc:
            errors.append(f"readback: {exc}")
        return {"ok":not errors,"errors":errors,"state":final}

    def last_id(self):
        try:
            value = self.request("GET",self.latest_url)["telemetry_id"]
        except ApiError as exc:
            if exc.status == 404:
                return 0
            raise
        require(type(value) is int and value > 0,"invalid latest telemetry ID")
        return value

    def fresh(self, after, temperature):
        def read_latest():
            x = self.request("GET",self.latest_url)
            if (x.get("telemetry_id",0) > after and x.get("node_id") == self.node and
                    x.get("mac_status") == "valid" and x.get("sequence_status") == "fresh" and
                    x.get("temperature_mC") == temperature and
                    x.get("humidity_mPct") == self.cfg["humidity_mPct"]):
                return x
        return self.wait(read_latest)

    def match(self, frame, after, mac, seq):
        url = CORE+"/v1/telemetry/match?"+urlencode(
            {"node_id":self.node,"after_id":after,"frame_hex":frame})
        def read_match():
            x = self.request("GET",url)
            require(x.get("node_id") == self.node and x.get("telemetry_id",0) > after and
                    x.get("frame_hex") == frame and x.get("mac_status") == mac and
                    x.get("sequence_status") == seq, "unexpected ingested frame evidence")
            return x
        return self.wait(read_match)

    def raw(self, frame):
        raw = bytes.fromhex(frame)
        require(len(raw) == 94 and raw[1] == 1 and
                int.from_bytes(raw[2:4],"big") == self.node, "invalid target telemetry frame")
        return raw

    def attack_frame(self, cause, fresh, temperature):
        status = self.request("GET",self.edge_status)
        require(status.get("pending_action") is None,"G2 already armed")
        event_field = "last_mutation" if cause == "H3" else "last_replay"
        old = (status.get(event_field) or {}).get("event_id",0)
        cmd = {"action":"mutate","node_id":self.node,"offset":40,"xor_mask":37} if cause == "H3" else {
            "action":"replay","node_id":self.node,"frame_hex":fresh["frame_hex"]}
        require(self.request("POST",ACTION,cmd).get("status") == "ok","G2 did not arm")
        def observe():
            state = self.request("GET",self.edge_status)
            event = state.get(event_field)
            if isinstance(event,dict) and event.get("event_id",0) > old:
                require(state.get("status") == "ok" and state.get("pending_action") is None,
                        "G2 action was not consumed")
                return event
        event = self.wait(observe)
        if cause == "H3":
            original = self.raw(event["original_frame_hex"])
            mutated = self.raw(event["mutated_frame_hex"])
            expected = bytearray(original)
            expected[40] ^= 37
            require(event.get("offset")==40 and event.get("xor_mask")==37 and
                    int.from_bytes(original[38:42],"big",signed=True)==temperature and
                    int.from_bytes(original[42:46],"big")==self.cfg["humidity_mPct"] and
                    bytes(expected)==mutated, "G2 mutation evidence mismatch")
            selected = self.match(event["mutated_frame_hex"],fresh["telemetry_id"],
                                  "invalid","unavailable")
            return selected,{"event":event,"baseline_frame":fresh}
        original = self.raw(fresh["frame_hex"])
        captured = self.raw(event["reference_frame_hex"])
        trigger = self.raw(event["trigger_frame_hex"])
        replay = self.raw(event["replayed_frame_hex"])
        require(original == captured == replay and trigger[6:22]==original[6:22] and
                int.from_bytes(trigger[22:30],"big") > int.from_bytes(original[22:30],"big") and
                int.from_bytes(trigger[38:42],"big",signed=True)==temperature and
                int.from_bytes(trigger[42:46],"big")==self.cfg["humidity_mPct"],
                "G2 replay evidence mismatch")
        trigger_record = self.match(event["trigger_frame_hex"],fresh["telemetry_id"],
                                    "valid","fresh")
        selected = self.match(event["replayed_frame_hex"],trigger_record["telemetry_id"],
                              "valid","stale")
        return selected,{"event":event,"source":fresh,"trigger":trigger_record}

    def evaluate(self, u, selected, execution_id):
        p = u["profile"]
        body = {"node_id":self.node,"mode":u["mode"],"episode_id":execution_id,"block_id":u["block"],
                "baseline_temperature_mC":p["baseline_mC"],"high_delta_mC":self.cfg["threshold_mC"],
                "selected_telemetry_id":selected["telemetry_id"],"random_seed":p["seed"],
                "policy":u["policy"],**p["security"]}
        return self.request("POST",CORE+"/v1/round1/evaluate",body)

    def measure(self, u, out, temp, bias, after, attempt):
        out.mkdir(parents=True,exist_ok=False)
        write(out/"parameters.json",u)
        start = self.clock()
        before = self.confirm(u,temp,bias)
        fresh = self.fresh(max(after,self.last_id()),temp+bias)
        if "H3" in u["truth"] or "H4" in u["truth"]:
            attack = "H3" if "H3" in u["truth"] else "H4"
            selected, edge = self.attack_frame(attack,fresh,temp+bias)
        else:
            selected, edge = fresh, None
        write(out/"selected_telemetry.json",selected)
        if edge:
            write(out/"edge_evidence.json",edge)
        execution_id = f"{u['id']}-A{attempt:03d}"
        evaluation = self.evaluate(u,selected,execution_id)
        write(out/"policy_evaluation.json",evaluation)
        validate_evaluation(evaluation,u,selected,self.cfg,execution_id,temp,bias)
        after_state = self.confirm(u,temp,bias)
        write(out/"private_ground_truth.json",{
            "causes":u["truth"],"scenario":u["cause"],"selected_telemetry_id":selected["telemetry_id"],
            "process_temperature_mC":temp,"node_bias_mC":bias,"plant_private":self.call(["private"]),
            "planned_position":u["position"],"reference_offset_mC":u["profile"]["offsets_mC"]["reference"]})
        write(out/"readback.json",{"before":before,"after":after_state})
        write(out/"observation_manifest.json",{
            "id":u["id"],"execution_id":execution_id,"telemetry_id":selected["telemetry_id"],
            "duration_seconds":self.clock()-start,"at_utc":now()})
        return selected["telemetry_id"]

    def run_group(self, g, out, plan_hash, commit, attempt):
        out.mkdir(parents=True,exist_ok=False)
        write(out/"group_plan.json",g)
        start = self.clock()
        rows = g["units"]
        previous = 0
        for batch in ([rows] if g["test"]=="T3" else [[u] for u in rows]):
            initial = self.snapshot()
            self.assert_nominal(initial)
            batch_ids = [u["id"] for u in batch]
            write(out/("initial-"+batch_ids[0]+".json"),initial)
            error = None
            try:
                temp,bias = self.prepare(batch[0])
                for u in batch:
                    previous = self.measure(u,out/u["id"],temp,bias,previous,attempt)
            except BaseException as exc:
                error = exc
            finally:
                restoration = self.restore(initial)
                write(out/("restoration-"+batch_ids[0]+".json"),restoration)
                for u in batch:
                    if (out/u["id"]).is_dir():
                        write(out/u["id"]/"restoration.json",restoration)
            if error is not None or not restoration["ok"]:
                write(out/"failure.json",{"error":str(error),"restoration":restoration,
                                               "at_utc":now()})
                if error is not None:
                    raise error
                raise ProtocolError("restoration failed; do not continue")
            for u in batch:
                m = read(out/u["id"]/"observation_manifest.json")
                write(out/u["id"]/"manifest.json",{
                    **m,"status":"recorded","plan_sha256":plan_hash,"git_commit":commit,
                    "restored":True})
        if g["test"]=="T5":
            first,second = [read(out/u["id"]/"policy_evaluation.json") for u in rows]
            require(first["telemetry_id"] != second["telemetry_id"] and
                    first["passive_evidence"] == second["passive_evidence"] and
                    first["security_reporting"] == second["security_reporting"],
                    "live pair public conditions not equivalent")
        write(out/"manifest.json",{
            "status":"recorded","group_id":g["id"],"plan_sha256":plan_hash,"git_commit":commit,
            "unit_ids":[u["id"] for u in rows],"restored":True,
            "duration_seconds":self.clock()-start,"at_utc":now()})


def completed(g, directory, plan_hash, commit, cfg):
    m = read(directory/"manifest.json")
    require(m["status"]=="recorded" and m["group_id"]==g["id"] and
            m["plan_sha256"]==plan_hash and m["git_commit"]==commit and m["restored"] is True,
            "incomplete or incompatible group")
    require(m["unit_ids"]==[u["id"] for u in g["units"]],"group unit list mismatch")
    require(read(directory/"group_plan.json")==g,"group plan mismatch")
    ids = []
    for u in g["units"]:
        d = directory/u["id"]
        m = read(d/"manifest.json")
        e = read(d/"policy_evaluation.json")
        selected = read(d/"selected_telemetry.json")
        require(read(d/"parameters.json")==u and read(d/"restoration.json")["ok"] is True
                and m["status"]=="recorded" and m["restored"] is True and
                m["plan_sha256"]==plan_hash and m["git_commit"]==commit and
                m["telemetry_id"]==selected["telemetry_id"],"unit evidence incomplete")
        truth = read(d/"private_ground_truth.json")
        require(truth["causes"]==u["truth"] and truth["selected_telemetry_id"]==selected["telemetry_id"],
                "private truth mismatch")
        validate_evaluation(e,u,selected,cfg,m["execution_id"],
                            truth["process_temperature_mC"],truth["node_bias_mC"])
        require((d/"readback.json").is_file(),"missing intervention readback")
        if set(u["truth"]) & {"H3","H4"}:
            require((d/"edge_evidence.json").is_file(),"attack evidence missing")
        ids.append(selected["telemetry_id"])
    require(len(ids)==len(set(ids)),"duplicate telemetry IDs in group")
    return ids


def summarize(plan, accepted, root):
    rows = []
    groups = []
    for g, directory in accepted:
        m = read(directory/"manifest.json")
        groups.append({"group_id":g["id"],"test":g["test"],"units":len(g["units"]),
                       "duration_seconds":m["duration_seconds"],"path":str(directory.relative_to(root))})
        for u in g["units"]:
            d = directory/u["id"]
            e = read(d/"policy_evaluation.json")
            for r in e["policies"]:
                rows.append({
                    "test":u["test"],"config":u["config"],"mode":u["mode"],"block_id":u["block"],
                    "group_id":g["id"],"unit_id":u["id"],"execution_id":r["episode_id"],
                    "position":u["position"],"truth":json.dumps(u["truth"]),"policy":r["policy"],
                    "decision":r["decision"],"posterior_h":json.dumps(r["probabilities_h"]),
                    "posterior_unhealthy":r["probability_bad_verifier"],
                    "cost_observed":r["cost_observed"],"probe_count":r["probe_count"],
                    "latency_attributed_ms":r["latency_ms"],"bytes_attributed":r["bytes"],
                    "measurement_type":e["measurement_type"],
                    "diagnosis_latency_ms":e.get("diagnosis_latency_ms"),
                    "http_payload_bytes_confirmed":e.get("http_payload_bytes_confirmed"),
                    "http_requests_unconfirmed":e.get("http_requests_unconfirmed"),
                    "telemetry_id":e["telemetry_id"],"evidence_path":str(d.relative_to(root)),
                })
    require(len(rows)==plan["totals"]["evaluations"],"evaluation inventory mismatch")
    tmp = root/"policy_results.csv.tmp"
    with tmp.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(root/"policy_results.csv")
    write(root/"group_durations.json",groups)
    result = {"status":"recorded","plan_sha256":digest(plan),"phase":plan["phase"],
              "totals":plan["totals"],"elapsed_group_seconds":sum(g["duration_seconds"] for g in groups),
              "accepted_groups":groups,"completed_at_utc":now()}
    write(root/"manifest.json",result)
    return result


def execute(plan, root):
    cfg = plan["configuration"]
    commit = run_command(["git","rev-parse","HEAD"],ROOT)
    require(not run_command(["git","status","--short","--untracked-files=no"],ROOT),
            "tracked checkout is not clean")
    root.mkdir(parents=True,exist_ok=True)
    with (root/".campaign.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        plan_hash = digest(plan)
        path = root/"plan.json"
        if path.exists():
            require(read(path)==plan and read(root/"revision.json")=={"git_commit":commit,
                    "plan_sha256":plan_hash},"plan or revision changed; use a different output root")
        else:
            require(not any(p.name!=".campaign.lock" for p in root.iterdir()),
                    "output root contains unrelated files")
            write(path,plan)
            write(root/"revision.json",{"git_commit":commit,"plan_sha256":plan_hash})
        campaign=Campaign(cfg)
        campaign.health()
        campaign.assert_nominal(campaign.snapshot())
        accepted=[]
        seen=set()
        for g in plan["groups"]:
            base=root/"groups"/g["id"]
            base.mkdir(parents=True,exist_ok=True)
            attempts=sorted(base.glob("attempt-*"))
            good=[p for p in attempts if (p/"manifest.json").is_file()]
            require(len(good)<=1,"multiple accepted attempts for the same group")
            if good:
                out=good[0]
            else:
                # A previous interrupted group stays in its own directory.
                # A new attempt starts only after the nominal-state check.
                campaign.assert_nominal(campaign.snapshot())
                attempt=max([int(p.name.split("-")[-1]) for p in attempts],default=0)+1
                out=base/f"attempt-{attempt:03d}"
                campaign.run_group(g,out,plan_hash,commit,attempt)
            ids=completed(g,out,plan_hash,commit,cfg)
            require(not seen.intersection(ids),"telemetry identity reused across groups")
            seen.update(ids)
            accepted.append((g,out))
            print(json.dumps({"group":g["id"],"accepted":len(accepted),"total":len(plan["groups"])}),flush=True)
        return summarize(plan,accepted,root)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan",type=Path,required=True)
    p.add_argument("--phase",choices=("pilot","full"),required=True)
    p.add_argument("--output-root",type=Path,required=True)
    p.add_argument("--plan-only",action="store_true")
    args=p.parse_args(argv)
    try:
        plan=make_plan(read(args.plan),args.phase)
        if args.plan_only:
            print(json.dumps({"phase":args.phase,"plan_sha256":digest(plan),"totals":plan["totals"]},
                             sort_keys=True))
            return 0
        require(args.phase!="full" or plan["configuration"]["phase_full_enabled"],
                "principal campaign must be approved after the pilot")
        result=execute(plan,args.output_root.expanduser().resolve())
        print(json.dumps({"status":result["status"],"totals":result["totals"]},sort_keys=True))
        return 0
    except (OSError,ValueError,TypeError,KeyError,ProtocolError) as exc:
        print(f"Round 1 campaign stopped: {exc}",file=__import__("sys").stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
