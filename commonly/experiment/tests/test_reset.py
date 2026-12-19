"""Offline tests for interrupted one-click restores."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import reset


class RestoreTests(unittest.TestCase):
    def test_retry_uses_original_volumes_and_replays_all_archives(self):
        volumes = {name: "commonly_" + name for name in reset.VOLUMES}
        inputs = {"volumes": volumes, "images": {"secrets": "image"}}
        start = Mock()
        with tempfile.TemporaryDirectory() as folder, \
             patch.multiple(reset, BASE=Path(folder), compose=Mock(), start=start,
                            output=Mock(return_value=""), quiet=Mock(return_value=True), wait_quiet=Mock()), \
             patch.object(reset.subprocess, "check_output", return_value="original") as inspect, \
             patch.object(reset.baseline, "archive_episode") as archive, \
             patch.object(reset.baseline, "transfer") as transfer:
            (reset.BASE / "manifest.json").write_text("{}")
            for name in volumes:
                (reset.BASE / f"{name}.tar").write_bytes(b"data")
            pending = reset.BASE / "restore-pending.json"
            transfer.side_effect = [None, OSError("interrupted")]
            with self.assertRaises(OSError):
                reset.restore(inputs)
            self.assertTrue(pending.exists())
            start.assert_not_called()
            archive.assert_not_called()
            inspect.return_value = "recreated"
            with self.assertRaisesRegex(ValueError, "volume set"):
                reset.restore(inputs)
            inspect.return_value = "original"
            transfer.reset_mock(side_effect=True)
            reset.restore(inputs)
            self.assertEqual([call.args[0] for call in transfer.call_args_list], list(volumes.values()))
            self.assertFalse(pending.exists())
            start.assert_called_once()
            archive.assert_called_once()

    def test_missing_containers_require_recovery_and_exclusive_volumes(self):
        with patch.multiple(reset, volumes=Mock(return_value={"data": "vol"}), images=Mock(),
                            output=Mock(return_value=""), digest=Mock()), \
             patch.object(reset.baseline, "check_volume_ownership"), \
             patch.object(reset.subprocess, "check_output", return_value="") as consumers:
            with self.assertRaisesRegex(ValueError, "Start"):
                reset.stack()
            reset.stack(recovering=True)
            consumers.return_value = "outsider"
            with self.assertRaisesRegex(ValueError, "Another container"):
                reset.stack(recovering=True)
