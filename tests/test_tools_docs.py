"""Keep the published reference in sync with the CLI and tool schemas."""
from pathlib import Path
import subprocess
import sys
import unittest


class ToolReferenceTest(unittest.TestCase):
    def test_generated_reference_is_current(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "scripts/generate_tools.py", "--check"],
            cwd=root, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
