"""Synthetic checkMesh logs only. No solver or native library required."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from baram_mcp.mesh_quality import mesh_quality
from baram_mcp.reader import inspect


class MeshQualityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "试验 sample.bf"
        self.case = self.project / "case"
        self.mesh = self.case / "constant/polyMesh"
        self.mesh.mkdir(parents=True)
        for name in ("points", "faces", "owner", "neighbour", "boundary"):
            (self.mesh / name).write_bytes(b"placeholder\n")
        self.log = self.case / "log.checkMesh"
        self.text = ("Build : example\nExec : checkMesh -meshQuality\n"
                     f"Case : {self.case.as_posix()}\nnProcs : 1\n"
                     "trapFpe: Floating point exception trapping enabled\n"
                     "Create mesh for time = constant\nTime = constant\nMesh stats \n"
                     " points: 36\n faces: 52\n internal faces: 20\n cells: 12\n"
                     " boundary patches: 3\nNumber of regions: 1 (OK).\n"
                     " Max aspect ratio = 2.5 OK.\n"
                     " Mesh non-orthogonality Max: 34.5 average: 6.2\n"
                     " Max skewness = 9e-1 OK.\nMesh OK.\n\nEnd\n")

    def check(self, text, status):
        self.log.write_bytes(text.replace("\n", "\r\n").encode("utf-8-sig"))
        result = mesh_quality(self.project)
        self.assertEqual(result["status"], status, result)
        self.assertNotIn(self.project.name, json.dumps(result, ensure_ascii=False, allow_nan=False))
        return result

    def test_finished(self):
        r = self.check(self.text, "finished")
        self.assertEqual(r, mesh_quality(self.case))
        self.assertTrue(r["mesh_ok_seen"] and r["end_marker_seen"] and r["belongs_to_case"])
        self.assertEqual(r["metrics"], dict(
            points=36, faces=52, internal_faces=20, cells=12, boundary_patches=3, regions=1,
            max_aspect_ratio=2.5, max_skewness=0.9, max_non_orthogonality_deg=34.5,
            mean_non_orthogonality_deg=6.2))
        self.check(self.text.replace("constant", "0").replace("checkMesh", "bin/checkMesh.exe"), "finished")
        self.log.rename(self.case / "checkMesh.log")
        self.assertEqual(mesh_quality(self.case)["status"], "finished")

    def test_missing_truncated_and_unrelated(self):
        (self.case / "stdout.log").write_bytes(self.text.encode())
        self.assertEqual(mesh_quality(self.project)["status"], "missing")
        for text in ("", self.text.rstrip(), self.text.split("End")[0], self.text + "more\n"):
            self.check(text, "incomplete")
        self.check(self.text.replace("Mesh OK.", ""), "unverified")
        self.check(self.text.replace("Case :", "Other :"), "unverified")
        self.check(self.text.replace("checkMesh", "otherTool"), "unverified")

    def test_explicit_failures(self):
        r = self.check(self.text.replace("Mesh OK.", "Failed 2 mesh checks."), "failed")
        self.assertEqual(r["failed_checks"], 2)
        self.assertFalse(r["mesh_ok_seen"])
        self.assertTrue(self.check(self.text + "FOAM FATAL ERROR", "failed")["fatal"])
        self.check(self.text.replace("9e-1", "1e999"), "failed")
        self.check(self.text.replace("34.5", "nan"), "failed")

    def test_multiple(self):
        for suffix in (self.text, "Build : another\n", "Time = 1\n", "Mesh stats\n", "cells: 42\n"):
            self.assertEqual(self.check(self.text + suffix, "multiple")["metrics"], {})
        (self.case / "checkMesh.log").touch()
        self.check(self.text, "multiple")

    def test_history_and_stale(self):
        r = self.check(self.text.replace("sample.bf", "previous.bf"), "history")
        self.assertFalse(r["belongs_to_case"])
        self.assertEqual(r["metrics"]["cells"], 12)
        self.check(self.text, "finished")
        newer = self.log.stat().st_mtime + 10
        os.utime(self.mesh / "points", (newer, newer))
        self.assertEqual(mesh_quality(self.case)["status"], "stale")

    def test_scope(self):
        self.check(self.text.replace("regions: 1", "regions: 2"), "unverified")
        self.check(self.text.replace("-meshQuality", "-region solid"), "unverified")
        self.check(self.text.replace("nProcs : 1", "nProcs : 2"), "unverified")
        (self.mesh / "faces").unlink()
        self.check(self.text, "unverified")

    def test_unsafe_and_oversized(self):
        self.check(self.text + "\x00", "unreadable")
        self.log.write_bytes(b"x" * ((2 << 20) + 1))
        self.assertEqual(mesh_quality(self.case)["status"], "unreadable")
        self.log.unlink()
        self.log.mkdir()
        self.assertEqual(mesh_quality(self.case)["status"], "unreadable")

    def test_changed_while_reading(self):
        self.check(self.text, "finished")
        before = inspect(self.log)
        with self.log.open("ab") as stream:
            stream.write(b"extra\n")
        with patch("baram_mcp.mesh_quality.inspect", side_effect=[before, inspect(self.log)]):
            self.assertEqual(mesh_quality(self.case)["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
