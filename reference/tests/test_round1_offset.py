import unittest
from fastapi.testclient import TestClient
from src.reference import ReferenceAcquisition,PublicPlantReading,create_probe_app,create_control_app


class Round1ReferenceTests(unittest.TestCase):
    def test_offset_reversible_and_control_only(self):
        class Plant:
            def read(self):
                return PublicPlantReading(22000,50000,0)
        acquisition=ReferenceAcquisition(Plant())
        ctl=TestClient(create_control_app(acquisition=acquisition),client=("10.60.30.10",12345))
        probe=TestClient(create_probe_app(acquisition))
        path="/v1/round1/offset"
        self.assertEqual(ctl.post(path,json={"offset_mC":6912}).status_code,200)
        self.assertEqual(probe.post("/v1/reference/read").json()["temperature_mC"],28912)
        self.assertEqual(ctl.post(path,json={"offset_mC":0}).json()["revision"],2)
        self.assertEqual(probe.post("/v1/reference/read").json()["temperature_mC"],22000)
        self.assertEqual(probe.get(path).status_code,404)
        self.assertEqual(TestClient(create_control_app(acquisition=acquisition)).get(path).status_code,403)
        self.assertEqual(ctl.post(path,json={"offset_mC":"1"}).status_code,422)


if __name__=="__main__":
    unittest.main()
