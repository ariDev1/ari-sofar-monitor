"""Synthetic interval tests. No production data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compare_grid_intervals import compare, load, timestamp


class TestGridIntervals(unittest.TestCase):
    def test_alignment(self):
        a, b, c, d = [timestamp(f"2026-12-22T14:00:0{i}Z") for i in (0, 1, 2, 4)]
        self.assertEqual(a, timestamp("2026-12-22T15:00:00+01:00"))
        series = {"sofar_raw_w": [(a, c, -160), (c, d, -130)],
                  "meter_import_w": [(b, d, 100)]}
        pair = compare(series, a, d)
        self.assertEqual(pair["covered_s"], 3)
        self.assertEqual(pair["sofar_minus_meter_w"], 40)
        self.assertIsNone(pair["sofar_minus_chint_w"])
        series.update(chint_import_w=[(a, d, 110)], dc_charge_w=[(a, c, None), (c, d, 90)])
        split = compare(series, a, d)
        self.assertEqual(split["excluded_s"], 2)
        self.assertEqual(split["sofar_minus_chint_w"], 20)
        self.assertEqual(split["chint_minus_meter_w"], 10)
        self.assertEqual(split["net_wh"]["dc_charge"], 0.05)
        with self.assertRaises(ValueError):
            compare(series, a, b)

    def test_invalid(self):
        with self.assertRaises(ValueError):
            timestamp("2026-12-22T15:00:00")
        with TemporaryDirectory() as location:
            path = Path(location) / "samples.csv"
            header = "start,end,sofar_raw_w\n"
            line = "2026-12-22T12:00:00Z,2026-12-22T12:00:10Z,100\n"
            path.write_text(header + line)
            self.assertIsNone(load(path, "sofar_raw_w", 5)[0][2])
            for bad in (line + line, line.replace(",100", ",nan")):
                path.write_text(header + bad)
                with self.assertRaises(ValueError):
                    load(path, "sofar_raw_w", 10)


if __name__ == "__main__":
    unittest.main()
