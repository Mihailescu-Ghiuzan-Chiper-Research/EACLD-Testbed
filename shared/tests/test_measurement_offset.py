import unittest
from eacld_contracts.measurement_offset import MeasurementOffset


class OffsetTests(unittest.TestCase):
    def test_reversible_numeric_offset(self):
        offset = MeasurementOffset()
        self.assertEqual(offset.apply(22000), 22000)
        self.assertEqual(offset.configure(-800)["revision"], 1)
        self.assertEqual(offset.apply(22000), 21200)
        self.assertEqual(offset.configure(0)["revision"], 2)
        self.assertEqual(offset.apply(22000), 22000)
        with self.assertRaises(ValueError):
            offset.configure(True)


if __name__ == "__main__":
    unittest.main()
