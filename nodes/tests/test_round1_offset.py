import unittest

from fastapi.testclient import TestClient
from eacld_contracts.frame import Frame, verify_frame
from src.nodes import NodesService, NodesConfiguration, NodeDefinition, create_control_app
from src.sensor import PlantObservation, SensorBias
from src.challenge import create_probe_app


class Round1OffsetTests(unittest.TestCase):
    def test_offset_before_authentication_and_only_active(self):
        class Plant:
            def read(self):
                return PlantObservation(22000,50000,0)
        service=NodesService(NodesConfiguration(1,1000,(
            NodeDefinition(1,1,1,b"A"*32,SensorBias(3000,0)),)),Plant())
        ctl=TestClient(create_control_app(service),client=("10.60.30.10",12345))
        probe=TestClient(create_probe_app(service))
        path="/v1/round1/offset"
        self.assertEqual(ctl.post(path,json={"offset_mC":-200}).status_code,200)
        frame=Frame.from_hex(probe.post("/v1/challenge",json={
            "node_id":1,"nonce_hex":"ab"*16}).json()["frame_hex"])
        self.assertTrue(verify_frame(frame,b"A"*32))
        self.assertEqual(frame.header.temperature_mC,24800)
        self.assertEqual(Frame.from_bytes(service.telemetry_batch()[0][1]).header.temperature_mC,25000)
        self.assertEqual(ctl.post(path,json={"offset_mC":0}).json()["revision"],2)
        self.assertEqual(service.challenge(1,b"a"*16).header.temperature_mC,25000)
        self.assertEqual(probe.get(path).status_code,404)
        self.assertEqual(TestClient(create_control_app(service)).get(path).status_code,403)
        self.assertEqual(ctl.post(path,json={"offset_mC":True}).status_code,422)


if __name__=="__main__":
    unittest.main()
