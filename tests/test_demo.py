import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class DemoTest(unittest.TestCase):
    def test_demo_exits_zero_and_reports_both_stops(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "scanroll_demo"],
            cwd=ROOT, capture_output=True, text=True, timeout=45)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[before]", proc.stdout)
        self.assertIn("[after]", proc.stdout)
        self.assertEqual(proc.stdout.count("-> OK"), 2)


if __name__ == "__main__":
    unittest.main()
