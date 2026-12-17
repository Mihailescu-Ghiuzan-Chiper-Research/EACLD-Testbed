from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

EXPERIMENTS = Path(__file__).resolve().parents[1] / "experiments"
sys.path.insert(0,str(EXPERIMENTS))
from round1_plan import make_plan, digest, CAUSES, POLICIES, LIVE
from round1_campaign import Campaign, ProtocolError, write, read, verify_profile


class Round1PlanTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((EXPERIMENTS/"round1_plan.json").read_text())

    def test_inventory(self):
        for phase, counts, n, k in (
            ("pilot",[28,36,32,3,8],107,701),
            ("full",[560,400,128,36,80],1204,7948)):
            p = make_plan(self.cfg,phase)
            self.assertEqual(p["totals"]["units"],n)
            self.assertEqual(p["totals"]["evaluations"],k)
            self.assertEqual([p["totals"]["by_test"][f"T{i}"]["units"] for i in range(1,6)],counts)
            self.assertEqual(digest(p),digest(make_plan(self.cfg,phase)))

    def test_full_matching_and_profiles(self):
        groups = make_plan(self.cfg,"full")["groups"]
        t1 = [u for g in groups for u in g["units"] if u["test"]=="T1"]
        for mode in ("nominal","degraded"):
            rows = [u for u in t1 if u["mode"]==mode and u["config"]=="T1.2"]
            self.assertEqual(Counter(u["profile"]["amplitude_mC"] for u in rows),
                             {3000:20,3500:20})
        t2 = [u for g in groups for u in g["units"] if u["test"]=="T2" and u["cause"]=="H1"]
        for config,field in (("C2","integrity"),("C3","freshness")):
            self.assertEqual(Counter(u["profile"]["security"][field] for u in t2 if u["config"]==config),
                             {"original":10,"flip":5,"unavailable":5})
        for u in t2:
            if u["config"]=="C5":
                self.assertEqual(u["profile"]["security"]["integrity"],u["profile"]["security"]["freshness"])
        t3 = [g for g in groups if g["test"]=="T3"]
        self.assertEqual(sum(bool(u["truth"]) for g in t3 for u in g["units"]),48)
        self.assertTrue(all(len(g["units"])==8 for g in t3))
        t5 = [g for g in groups if g["test"]=="T5"]
        self.assertEqual(Counter(g["units"][0]["policy"] for g in t5),{LIVE[0]:20,LIVE[1]:20})
        self.assertTrue(all(g["units"][0]["profile"]==g["units"][1]["profile"] for g in t5))
        self.assertTrue(all(not g["units"][0]["profile"]["probes"]["reference"]["unavailable"]
                            for g in groups if g["test"]=="T4"))

    def test_cli_no_network_and_full_gate(self):
        args=[sys.executable,str(EXPERIMENTS/"round1_campaign.py"),"--plan",
              str(EXPERIMENTS/"round1_plan.json"),"--phase","full","--output-root"]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"untouched"
            dry=subprocess.run([*args,str(root),"--plan-only"],check=True,capture_output=True,text=True)
            self.assertEqual(json.loads(dry.stdout)["totals"]["units"],1204)
            self.assertFalse(root.exists())
            closed=subprocess.run([*args,str(root)],capture_output=True,text=True)
            self.assertNotEqual(closed.returncode,0)
            self.assertIn("approved after the pilot",closed.stderr)
            self.assertFalse(root.exists())

    def test_invalid_profiles_are_rejected(self):
        with self.assertRaises(ProtocolError):
            verify_profile({"revision":2,"unavailable":0,"latency_ms":0},
                           {"unavailable":False,"latency_ms":0})


class CampaignRestorationTests(unittest.TestCase):
    def test_failure_retains_attempt_without_complete_manifest(self):
        cfg=json.loads((EXPERIMENTS/"round1_plan.json").read_text())
        g=make_plan(cfg,"pilot")["groups"][0]
        class Failing(Campaign):
            restored=False
            def snapshot(self):
                return {"plant":{"temperature_mC":22000,"humidity_mPct":50000}}
            def assert_nominal(self,state):
                pass
            def prepare(self,u):
                raise ProtocolError("controlled failure")
            def restore(self,initial):
                self.restored=True
                return {"ok":True,"state":initial,"errors":[]}
        c=Failing(cfg)
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/"attempt-001"
            with self.assertRaises(ProtocolError):
                c.run_group(g,out,"plan","commit",1)
            self.assertTrue(c.restored)
            self.assertTrue((out/"failure.json").is_file())
            self.assertFalse((out/"manifest.json").exists())
            self.assertTrue(read(out/"failure.json")["restoration"]["ok"])


if __name__=="__main__":
    unittest.main()
