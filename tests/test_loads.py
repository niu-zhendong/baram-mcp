"""Small synthetic BARAM monitor fixtures with known signed projections."""
import json
from pathlib import Path
import tempfile
import unittest

from baram_mcp.loads import crosscheck_loads

CONTROL = """functions {
  wing_forces { type forces; patches (wing); pRef 0; CofR (0 0 0); }
  wing {
    type forceCoeffs; patches (wing); pRef 0; CofR (0 0 0);
    dragDir (1 0 0); liftDir (0 1 0); Aref 2; lRef 4; rhoInf 1; magUInf 2;
    coefficients (Cd Cl CmPitch);
  }
}"""
LOG = """Create mesh for time = 5
forces wing_forces:
    Reference pressure (pRef) set to 0
forceCoeffs wing:
    Reference pressure (pRef) set to 0
    Aref : 2
    lRef : 4
    rhoInf : 1
    magUInf : 2
Time = 6
End
"""
COEFF = """# Force and moment coefficients
# dragDir : (1 0 0)
# liftDir : (0 1 0)
# pitchAxis : (0 0 -1)
# Aref : 2
# lRef : 4
# magUInf : 2
# CofR : (0 0 0)
# Time Cd Cl CmPitch
6 0.25 0.5 -0.125
"""
DATA = """# CofR : (0 0 0)
# Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y viscous_z
6 1 2 2 0.5 1 1 0.5 1 1
"""


class TestLoads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        post = self.root / "postProcessing"
        self.control = self.root / "system/controlDict"
        self.log = self.root / "stdout.log"
        self.coeff = post / "wing/5/coefficient.dat"
        self.force = post / "wing_forces/5/force.dat"
        self.moment = self.force.with_name("moment.dat")
        thermo = self.root / "constant/thermophysicalProperties"
        density = "thermoType {equationOfState rhoConst;} mixture {equationOfState {rho 1;}}"
        for path, data in [(self.log, LOG), (self.control, CONTROL), (thermo, density),
                           (self.coeff, COEFF), (self.force, "# Force\n"+DATA),
                           (self.moment, "# Moment\n"+DATA)]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8")

    def check(self, matched):
        result = crosscheck_loads(self.root)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["matched"], matched, result)
        return result

    def test_projections_and_rounding(self):
        self.coeff.write_text(COEFF.replace("0.25 ", "0.2500001 "), encoding="utf-8")
        result = self.check(True)
        self.assertEqual(result["recomputed"], {"Cd": 0.25, "Cl": 0.5, "CmPitch": -0.125})
        self.assertEqual(result["time"], 6)
        self.assertEqual(result["dynamic_pressure_Pa"], 2)

    def test_mismatch(self):
        for path, old, new in (
                (self.log, "Time = 6", "Time = 6\nTime = 7"),
                (self.log, "rhoInf : 1", "rhoInf : 2"),
                (self.control, "Aref 2", "Aref 3"),
                (self.control, "patches (wing)", "patches (tail)"),
                (self.moment, "(0 0 0)", "(0 0 1)"),
                (self.coeff, "0 0 -1", "0 0 1"),
                (self.coeff, "0.25 ", "0.251 "),
                (self.coeff, "Cd Cl", "Cl Cd"),
                (self.force, "6 1 2", "5 1 2"),
                (self.force, "total_x", "pressure_x"),
                (self.force, "6 1 2", "6 nan 2")):
            with self.subTest(old=old):
                text = path.read_text(encoding="utf-8")
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1), encoding="utf-8")
                self.check(False)
                path.write_text(text, encoding="utf-8")

    def test_truncated_missing_or_stale(self):
        for path in (self.force, self.coeff, self.moment):
            text = path.read_text(encoding="utf-8")
            path.write_text(text.rstrip(), encoding="utf-8")
            self.check(False)
            path.write_text(text, encoding="utf-8")
        (self.force.parent.parent / "6").mkdir()
        self.check(False)
        (self.force.parent.parent / "6").rmdir()
        self.moment.unlink()
        self.check(False)


if __name__ == "__main__":
    unittest.main()
