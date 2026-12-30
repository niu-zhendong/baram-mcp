"""Generated steady logs, with optional pressure corrections and restart gaps."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from baram_mcp.progress import run_progress
from baram_mcp.reader import decode_log
from baram_mcp.windows import iteration_windows


class WindowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "模型 sample.bf"
        self.case = self.project / "case"
        self.ctl = self.case / "system/controlDict"
        self.ctl.parent.mkdir(parents=True)
        self.ctl.write_text("application customFoam;\nendTime 100;\n", encoding="ascii")
        self.log = self.case / "log.customFoam"
        self.header = (f"Build : demo\nCase : {self.case.as_posix()}\nnProcs : 1\n"
                       "Create mesh for time = 0\n")
        self.write_log(range(1, 5))
        self.coeff = self.case / "postProcessing/fin/0/coefficient.dat"
        self.coeff.parent.mkdir(parents=True)
        self.rows = "# Time Cd Cl CmPitch\n1 2 4 -2\n2 2 2 2\n3 1 4 0\n4 3 6 -2\n"
        self.coeff.write_text(self.rows, encoding="ascii")

    def write_log(self, steps, footer="End\n"):
        blocks = [self.header]
        for i in steps:
            blocks.append(f"Time = {i}\n"
                          f"GAMG: Solving for p, Initial residual = {i}e-2, "
                          "Final residual = 1e-4, No Iterations 3\n"
                          "GAMG: Solving for p, Initial residual = 1e-4, "
                          "Final residual = 1e-6, No Iterations 2\n"
                          "ExecutionTime = 1 s  ClockTime = 2 s\n")
        self.log.write_bytes(("".join(blocks) + footer).encode("utf-8-sig"))

    def report(self, window=2):
        data = iteration_windows(self.project, window)
        json.dumps(data, allow_nan=False)
        return data

    def test_independent_windows(self):
        progress = run_progress(self.case)
        self.assertEqual(progress["status"], "finished")
        self.assertEqual(progress["log_file"], "log.customFoam")
        self.assertEqual(progress["residuals"]["p"]["initial"], 1e-4)
        data = self.report()
        item, = data["results"]
        self.assertTrue(item["same_end_step"])
        self.assertEqual(item["coefficients"]["Cl"], dict(
            previous_mean=3, mean=5, delta=2, absolute_drift=2, peak_to_peak=2))
        self.assertEqual(item["coefficients"]["CmPitch"]["delta"], -1)
        self.assertEqual(item["coefficients"]["Cd"]["absolute_drift"], 0)
        self.assertEqual(data["residuals"]["fields"]["p"]["p90"], 0.04)
        self.assertFalse(iteration_windows(self.project, monitor="other")["results"])

    def test_partial_step_and_rank(self):
        self.write_log(range(1, 11), "Time = 11\nGAMG: Solving for p, Initial residual = 7")
        residuals = self.report(10)["residuals"]
        self.assertEqual(residuals["log_status"], "incomplete")
        self.assertEqual(residuals["last_step"], 10)
        self.assertEqual(residuals["fields"]["p"], dict(p90=.09, maximum=.1))
        self.assertFalse(self.report()["results"][0]["same_end_step"])

    def test_gaps_and_overflow(self):
        self.write_log([1, 2, 4])
        self.coeff.write_text(self.rows.replace("4 3 6", "6 3 6"), encoding="ascii")
        self.assertEqual(self.report()["residuals"]["status"], "insufficient")
        self.assertEqual(self.report()["results"][0]["status"], "insufficient")
        self.coeff.write_text("# Time Cd Cl\n1 -1e308 1\n2 -1e308 2\n3 1e308 3\n4 1e308 4\n",
                              encoding="ascii")
        self.assertIsNone(self.report()["results"][0]["coefficients"]["Cd"]["delta"])

    def test_multiple_candidates(self):
        (self.case / "stdout.log").touch()
        log = run_progress(self.case)
        self.assertEqual(log["status"], "ambiguous")
        self.assertIsNone(log["latest_complete_step"])
        self.assertEqual(self.report()["residuals"]["fields"], {})

    def test_unsupported_application(self):
        for value in ("../customFoam", "evil/path", "$foo", "customFoam.exe", "eval()"):
            self.ctl.write_text(f"application {value};", encoding="ascii")
            self.assertEqual(run_progress(self.case)["status"], "not_started")
        with self.assertRaises(ValueError):
            iteration_windows(self.case, window=True)
        with self.assertRaises(ValueError):
            iteration_windows(self.case, window=101)

    def test_foreign_or_failed(self):
        self.header = self.header.replace("sample.bf", "archive.bf")
        self.write_log(range(1, 5))
        self.assertEqual(self.report()["residuals"]["log_status"], "history")
        self.assertIsNone(self.report()["results"][0]["same_end_step"])
        self.header = self.header.replace("archive.bf", "sample.bf")
        self.write_log(range(1, 5), "FOAM FATAL ERROR")
        self.assertEqual(self.report()["residuals"]["status"], "unavailable")

    @unittest.skipUnless(sys.platform == "win32", "Windows console encoding")
    def test_windows_ansi(self):
        text = "工程 café"
        raw = text.encode("mbcs", "replace")
        self.assertEqual(decode_log(raw), raw.decode("mbcs", "replace"))
