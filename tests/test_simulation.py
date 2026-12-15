import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(__file__)


class Simulation(unittest.TestCase):
    def test_end_to_end(self):
        d = tempfile.mkdtemp()
        try:
            r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "simulate.py")],
                               env={**os.environ, "DATA_DIR": d}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(any(f.startswith("bericht_") for f in os.listdir(os.path.join(d, "reports"))))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
