"""Run with python -B -m unittest test_settings. No fixture or project writes."""
from pathlib import Path
import unittest
from unittest.mock import patch

from baram_mcp import settings


class SettingsTest(unittest.TestCase):
    def simulated(self, files):
        root = Path("dummy_case")
        paths = {root / name: text for name, text in files.items()}
        with patch.object(settings, "regular", side_effect=paths.__contains__), \
                patch.object(settings, "read", side_effect=lambda path, limit: paths[path]):
            return settings.case_settings(root)

    def test_scopes_and_comments(self):
        out = self.simulated({
            "system/controlDict": """// application wrong;
              application simpleFoam; /* #include "ignore" */
              functions {
                loads { type forceCoeffs; patches (wing fin); pitchAxis (0 0 -1); }
                other { type forces; patches (different); }
              }""",
            "system/fvSolution": """
              PIMPLE { residualControl { U 1; } }
              SIMPLE { residualControl { "(k|omega)" 1e-4; U { tolerance 0.01; relTol 0; } } }
              """,
            "system/fvSchemes": "ddtSchemes { default steadyState; }",
            "0/U": "boundaryField { inlet { type fixedValue; value uniform (15 0 0); } }",
        })
        self.assertEqual(out["application"], "simpleFoam")
        self.assertEqual(out["simple_residual_control"],
                         {"(k|omega)": 1e-4, "U": {"tolerance": .01, "relTol": 0}})
        self.assertEqual(out["force_coeffs"],
                         {"loads": {"patches": ["wing", "fin"], "pitchAxis": [0, 0, -1]}})
        self.assertEqual(out["initial_boundaries"]["U"]["inlet"]["value"], [15, 0, 0])
        self.assertEqual(out["warnings"], [])

    def test_fail_closed(self):
        for unsafe in ('#include "../outside"', '#codeStream { code #{ x #}; }',
                       'application $name;', 'application a; application b;', 'x {', '/*', '\x00'):
            with self.subTest(unsafe=unsafe):
                out = self.simulated({"system/controlDict": unsafe})
                self.assertIsNone(out["application"])
                self.assertNotIn("system/controlDict", out["sources"])
                self.assertTrue(any("system/controlDict" in line for line in out["warnings"]))

if __name__ == "__main__":
    unittest.main()
