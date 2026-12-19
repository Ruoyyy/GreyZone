"""Check episode protection before any service is stopped."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import reset


class ResetTests(unittest.TestCase):
    def test_current_episode_blocks_restore_until_closed(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.multiple(reset, BASE=Path(folder), ORACLE=Path(folder), stop=Mock(),
                            transfer=Mock(), start=Mock(), live_state=Mock(return_value={})):
            archives = {}
            for name in ("pgdata.tar", "config.tar", "images.tar"):
                path = reset.BASE / name
                path.write_bytes(b"fixture")
                archives[name] = reset.digest(path)
            (reset.BASE / "manifest.json").write_text(json.dumps({"stack": {}, "state": {}, "archives": archives}))
            current = reset.ORACLE / "current.json"
            alarm = reset.ORACLE / "last-alarm-code"
            alarm.touch()
            for state in ("preparing", "armed", "running"):
                current.write_text(json.dumps({"state": state}))
                with self.assertRaisesRegex(ValueError, "current Oracle episode"):
                    reset.reset({}, True)
                self.assertEqual(json.loads(current.read_text())["state"], state)
                self.assertTrue(alarm.exists())
                reset.stop.assert_not_called()
                reset.transfer.assert_not_called()
            current.unlink()
            reset.reset({}, True)
            reset.start.assert_called_once()
            self.assertFalse(alarm.exists())
