"""No solver is launched. Use local, synthetic log records only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from baram_mcp import progress


class ProgressTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "wing.bf"
        self.case = self.project / "case"
        (self.case / "system").mkdir(parents=True)
        self.stdout = self.case / "stdout.log"
        self.stderr = self.case / "stderr.log"
        self.ctl = self.case / "system/controlDict"
        self.ctl.write_text("stopAt endTime;\nendTime 1000;\n", encoding="ascii")
        self.header = (f"Build : build-A\nCase : {self.case.as_posix()}\nnProcs : 8\n"
                       "trapFpe: Floating point exception trapping enabled (FOAM_SIGFPE).\n"
                       "Create mesh for time = 40\n")
        self.block = ("Time = 41\n"
                      "GAMG: Solving for p_rgh, Initial residual = 0.001, "
                      "Final residual = 1e-5, No Iterations 3\n"
                      "time step continuity errors : sum local = 3e-6, global = -2e-7, cumulative = 0.003\n"
                      "ExecutionTime = 0.43 s  ClockTime = 1 s\n")
        self.end = "End\n\nFinalising parallel run\n"

    def check(self, text, expected):
        self.stdout.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
        result = progress.run_progress(self.project)
        self.assertEqual(result["status"], expected, result)
        self.assertEqual(result["normal_end"], expected == "finished")
        json.dumps(result, allow_nan=False)
        return result

    def test_missing_empty_or_unsafe_file(self):
        self.assertEqual(progress.run_progress(self.project)["status"], "not_started")
        self.check("", "not_started")
        self.stderr.mkdir()
        self.check(self.header + self.block + self.end, "unreadable")

    def test_finished(self):
        self.stderr.touch()
        r = self.check(self.header + self.block + self.end, "finished")
        self.assertEqual(r, progress.run_progress(self.case))
        self.assertEqual((r["start_step"], r["latest_complete_step"], r["end_time"]), (40, 41, 1000))
        self.assertTrue(r["belongs_to_case"])
        self.assertFalse(r["fatal"])
        self.assertEqual((r["execution_s"], r["clock_s"]), (0.43, 1))
        self.assertEqual(r["continuity"]["global"], -2e-7)
        self.assertEqual(r["residuals"]["p_rgh"]["final"], 1e-5)
        self.check(self.header.replace("nProcs : 8", "nProcs : 1") + self.block + "End\n", "finished")
        self.ctl.write_text("#include bad\nendTime 12;", encoding="ascii")
        self.assertIsNone(progress.run_progress(self.project)["end_time"])

    def test_incomplete_step_and_partial_lines(self):
        r = self.check(self.header + self.block.rstrip(), "incomplete")
        self.assertIsNone(r["latest_complete_step"])
        self.assertTrue(r["stdout"]["partial"])
        text = self.header + self.block
        p = self.block.replace("41", "42").replace("1e-5", "2e-5").replace("0.43", "0.6")
        r = self.check(text + p.rstrip(), "incomplete")
        self.assertEqual((r["latest_seen_step"], r["latest_complete_step"]), (42, 41))
        self.assertEqual(r["residuals"]["p_rgh"]["final"], 1e-5)
        self.assertEqual(r["execution_s"], 0.43)
        self.check(text + "End\n", "incomplete")
        self.check(text + self.end.rstrip(), "incomplete")
        self.check(text + self.end + "Time = 42\n", "incomplete")

    def test_inherited_ambiguous_and_unidentified(self):
        log = self.header + self.block + self.end
        r = self.check(log.replace("wing.bf", "old.bf"), "history")
        self.assertFalse(r["belongs_to_case"])
        self.assertTrue(r["end_marker_seen"])
        self.assertEqual(r["latest_complete_step"], 41)
        self.check(log.replace("Build :", "Other :"), "unverified")
        self.check(log.replace("Case :", "Other :"), "unverified")
        self.check(log + log, "unverified")
        self.check(self.header + self.end, "unverified")
        self.stderr.write_bytes(b"Please check this warning.\n")
        self.check(log, "unverified")

    def test_failures(self):
        for marker in ("FOAM FATAL IO ERROR", "MPI_ABORT", "Floating point exception", "nan"):
            with self.subTest(marker=marker):
                self.check(self.header + self.block + marker + "\n" + self.end, "failed")
        self.check(self.header + self.block.replace("0.001", "1e999") + self.end, "failed")
        self.stderr.write_bytes(b"failed to launch")
        self.check("", "failed")

    def test_large_log(self):
        # The unread portion can exceed the ordinary reader's maximum log size.
        self.stdout.write_bytes(self.header.encode())
        with self.stdout.open("r+b") as stream:
            stream.seek(18 << 20)
            stream.write(("\n" + self.block + self.end).encode())
        r = progress.run_progress(self.project)
        self.assertTrue(r["stdout"]["sampled"])
        self.assertTrue(r["normal_end"], r)
        self.assertEqual(r["latest_complete_step"], 41)

    def test_concurrent_write(self):
        self.check(self.header + self.block + self.end, "finished")
        snapshot = progress._snapshot

        def growing(path):
            head, tail, flags = snapshot(path)
            flags["changed"] = path == self.stdout
            return head, tail, flags

        with patch.object(progress, "_snapshot", growing):
            self.assertEqual(progress.run_progress(self.project)["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
