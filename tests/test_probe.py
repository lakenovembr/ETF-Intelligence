"""Filesystem contract of the scheduled diagnostic. Each invocation uses a fresh process."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/etf-intelligence/scripts/persistence_probe.py"


class PersistenceProbeTest(unittest.TestCase):
    def test_reader_requires_writer_and_retry_preserves_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, ETF_STATE_DIR=folder, ETF_STATE_REPO="")
            env.pop("TELEGRAM_BOT_TOKEN", None)
            env.pop("TELEGRAM_CHAT_ID", None)

            def invoke(phase):
                return subprocess.run([sys.executable, SCRIPT, phase, "fixture"], env=env,
                                      capture_output=True, text=True)

            missing = invoke("read")
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("writer record missing", missing.stderr)
            self.assertFalse((Path(folder) / "memory").exists())
            writer = json.loads(invoke("write").stdout)
            for phase in ("write", "read"):
                result = json.loads(invoke(phase).stdout)
                self.assertEqual(result["sha256"], writer["sha256"])
                self.assertEqual(result["written_at"], writer["written_at"])
                self.assertFalse(any(result["bindings_present"].values()))
