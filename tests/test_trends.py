"""Synthetic steady-state force history tests. No solver or BARAM is required."""
import json
from pathlib import Path
import tempfile
import unittest

from baram_mcp.trends import force_history

REF = """# dragDir : (1 0 0)
# liftDir : (0 1 0)
# pitchAxis : (0 0 -1)
# CofR : (0.28 0 0)
# Aref : 1
# lRef : 1
# magUInf : 15
# Time Cd Cl CmPitch
"""


class TestTrends(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "unittest.bf"
        self.write(0, "1 1 3 0\n2 2 4 -1\n")

    def write(self, start, rows, ref=REF, name="wing"):
        path = self.project / "case" / "postProcessing" / name / str(start)
        path.mkdir(exist_ok=True, parents=True)
        (path / "coefficient.dat").write_text(ref + rows, encoding="utf-8")

    def report(self, **opts):
        data = force_history(self.project, **opts)
        json.dumps(data, allow_nan=False)
        return data

    def test_two_restarts_window_and_signs(self):
        self.write(2, "3 1 5 -0.5\n4 2 6 0\n", REF.replace("15", "1.5e1"))
        self.write(4, "5 4 7 0\n")
        data = self.report(window=3)
        self.assertFalse(data["warnings"])
        item, = data["results"]
        self.assertEqual(item["samples"], 5)
        self.assertEqual([r["Time"] for r in item["tail"]], [3, 4, 5])
        self.assertEqual(item["restarts"][0]["delta_pct"], {"Cd": -50, "Cl": 25, "CmPitch": 50})
        self.assertIsNone(item["restarts"][1]["delta_pct"]["CmPitch"])
        self.assertEqual(item["tail_peak_to_peak_pct"]["Cd"], 75)
        self.assertIsNone(item["tail_peak_to_peak_pct"]["CmPitch"])

    def test_changed_or_missing_reference(self):
        for old, new in [("Aref : 1", "Aref : 2"), ("(0 0 -1)", "(0 0 1)"),
                         ("15", "17"), ("# lRef : 1", ""), ("Cd Cl", "Cl Cd"),
                         ("(0.28 0 0)", "(0 0 0)"), ("(1 0 0)", "(1 0 0")]:
            with self.subTest(old=old):
                self.write(2, "3 1 2 3\n", REF.replace(old, new))
                data = self.report()
                self.assertEqual(len(data["results"]), 2)
                self.assertTrue(data["warnings"])

    def test_partial_nonfinite_and_missing_rows(self):
        for rows in ("3 3 4 5\n4 5 6 7", "3 6 nan 7\n4 1 2 3\n", "3 1 2 3\n5 4 5 6\n",
                     "3 4 5 6\n3 4 5 6\n", "3 1 2 3\n2 1 2 3\n", "3 1 2\n4 1 2 3\n"):
            with self.subTest(rows=rows):
                self.write(2, rows)
                data = self.report()
                self.assertTrue(data["warnings"])
                self.assertEqual(data["results"][-1]["samples"], 1)
                self.assertIsNone(data["results"][-1]["tail_peak_to_peak"]["Cl"])
        self.write(2, "3 1 2 3\n" + REF + "4 1 2 3\n")
        self.assertEqual(len(self.report()["results"]), 1)

    def test_rollback_or_gap_yields_separate_runs(self):
        self.write(1, "2 1 2 3\n")
        self.write(5, "6 1 2 3\n")
        data = self.report()
        self.assertEqual(len(data["results"]), 3)
        self.assertEqual(len(data["warnings"]), 2)
        self.assertFalse(any(item["restarts"] for item in data["results"]))

    def test_monitor_filter_and_invalid_arguments(self):
        self.write(0, "1 1 1 1\n", name="tail")
        self.assertEqual(len(self.report()["results"]), 2)
        self.assertEqual(self.report(monitor="wing")["results"][0]["samples"], 2)
        self.assertFalse(self.report(monitor="none")["found_coefficients"])
        for opts in ({"monitor": ".."}, {"monitor": "../x"}, {"monitor": 1},
                     {"window": True}, {"window": 1}, {"window": 201}, {"window": 2.3}):
            with self.assertRaises(ValueError):
                self.report(**opts)


if __name__ == "__main__":
    unittest.main()
