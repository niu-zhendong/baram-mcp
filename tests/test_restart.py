"""Synthetic tests only. Never run a solver or change a real project."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from baram_mcp.restart import restart_audit


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.make_project(40)

    def make_project(self, initial):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "sample.bf"
        self.case = self.project / "case"
        self.case.mkdir(parents=True)
        self.cfg = self.project / "local.cfg"
        self.cfg.write_text(f"case_full_path: {self.project}\nnp: 2\n", encoding="utf-8")
        self.stdout = self.case / "stdout.log"
        self.stderr = self.case / "stderr.log"
        self.stderr.write_bytes(b"")
        self.log = (f"Build : test\nDate : Jan 01 2000\nTime : 12:00:00\nCase : {self.case.as_posix()}\n"
                    f"nProcs : 2\nCreate mesh for time = {initial}\nforceCoeffs wing:\n")
        for t in (initial + 1, initial + 2):
            self.log += (f"Time = {t}\nGAMG: Solving for p_rgh, Initial residual = 0.0009, "
                         "Final residual = 1e-5, No Iterations 3\n")
        self.log += f"SIMPLE solution converged in {initial + 2} iterations\nEnd\nFinalising parallel run\n"
        self.stdout.write_text(self.log, encoding="utf-8")
        for part in ("processor0", "processor1"):
            for t in (initial, initial + 2):
                step = self.case / part / str(t)
                (step / "uniform").mkdir(parents=True)
                (step / "uniform/time").write_text(f"value {t};\n", encoding="ascii")
                for field in ("U", "p", "p_rgh", "T", "nut", "k", "omega"):
                    (step / field).write_bytes(
                        f'FoamFile\n{{\nlocation "{t}";\nobject {field};\n}}\n'
                        'internalField uniform 1;\n// ***** //\n'.encode("ascii"))
        post = self.case / "postProcessing"
        segments = [(0, (initial - 1, initial))] if initial else []
        for start, times in segments + [(initial, (initial + 1, initial + 2))]:
            self.force = post / "wing" / str(start) / "coefficient.dat"
            self.solver = post / "solverInfo_0" / str(start) / "solverInfo.dat"
            self.force.parent.mkdir(parents=True)
            self.solver.parent.mkdir(parents=True)
            self.force.write_bytes(("# Time Cl Cd\n" + "".join(
                f"{t} 0.5 0.02\n" for t in times)).encode())
            self.solver.write_bytes(("# Time p_rgh_initial p_rgh_final U_converged\n" + "".join(
                f"{t} 9e-4 1e-5 false\n" for t in times)).encode())

    def test_valid_resume(self):
        result = restart_audit(self.project)
        self.assertTrue(result["run_verified"], result)
        self.assertTrue(result["restart_verified"], result)
        self.assertEqual(result["start_time"], 40)
        self.assertEqual(result["steps_tail"], [41, 42])
        self.assertEqual(result["latest_time"], 42)
        self.assertEqual(result["issues"], [])

    def test_initial_and_missing_start(self):
        self.make_project(0)
        result = restart_audit(self.project)
        self.assertTrue(result["run_verified"], result)
        self.assertFalse(result["restart_verified"])
        self.assertEqual(result["start_time"], 0)
        self.stdout.write_text(self.log.replace("Create mesh for time = 0\n", ""), encoding="utf-8")
        self.reject()

    def reject(self):
        result = restart_audit(self.project)
        self.assertFalse(result["run_verified"], result)
        self.assertFalse(result["restart_verified"], result)
        self.assertTrue(result["issues"])

    def test_log_errors(self):
        for bad in (self.log.replace("40", "0"), self.log.replace("41", "35"),
                    self.log.replace("sample.bf", "old.bf"), self.log.split("Finalising")[0],
                    self.log + "Time = 43\n", self.log.replace("GAMG", "FOAM FATAL"),
                    self.log.replace("0.0009", "nan"), self.log.replace("nProcs : 2", "nProcs : 3")):
            with self.subTest(log=bad):
                self.stdout.write_text(bad, encoding="utf-8")
                self.reject()

    def test_solver_failure(self):
        self.stderr.write_bytes(b"error reported: failed to launch\n")
        self.reject()

    def test_renumbered_partition(self):
        (self.case / "processor1").rename(self.case / "processor2")
        self.reject()

    def test_incomplete_snapshots(self):
        for name in ("processor1/42/U", "processor0/40/k", "processor1/42/uniform/time"):
            with self.subTest(file=name):
                target = self.case / name
                data = target.read_bytes()
                target.write_bytes(data[:4])
                self.reject()
                target.write_bytes(data)

    def test_cfg_mismatch(self):
        self.cfg.write_text(f"case_full_path: {self.project}\nnp: 8\n", encoding="utf-8")
        self.reject()

    def test_truncated_or_wrong_monitor(self):
        for target, bad in ((self.force, self.force.read_bytes()[:-1]),
                            (self.force, self.force.read_bytes().replace(b"0.02", b"inf")),
                            (self.solver, self.solver.read_bytes().replace(b"9e-4", b"1e-3", 1)),
                            (self.solver, self.solver.read_bytes().replace(b"1e-5", b"1e-6")),
                            (self.force, self.force.read_bytes().replace(b"42", b"43"))):
            with self.subTest(file=target, bad=bad):
                original = target.read_bytes()
                target.write_bytes(bad)
                self.reject()
                target.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
