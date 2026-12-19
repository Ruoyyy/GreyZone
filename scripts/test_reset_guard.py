"""Storage isolation checks without a Docker daemon."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import reset_guard


class MountTests(unittest.TestCase):
    def check(self, containers, directories=None):
        rows = [f"{name} {json.dumps(mounts)}" for name, mounts in containers.items()]
        with patch.object(reset_guard.subprocess, "check_output",
                          side_effect=["\n".join(containers), "\n".join(rows)]) as docker:
            reset_guard.check_mounts({"data": {"db", "init"}}, directories)
            self.assertIn("-aq", docker.call_args_list[0].args[0])

    def test_only_known_volume_consumers_are_allowed(self):
        data = [{"Name": "data", "Type": "volume"}]
        self.check({"db": data, "init": data})
        with self.assertRaisesRegex(ValueError, "Another container"):
            self.check({"db": data, "other": data})
        with self.assertRaisesRegex(ValueError, "no longer mounted"):
            self.check({"db": []})

    def test_overlapping_bind_mounts(self):
        containers = {"db": [{"Name": "data", "Type": "volume"}]}
        directories = {Path("/sim/images"): {"camera"}}
        for source in ("/sim", "/sim/images", "/sim/images/sub"):
            bind = [{"Type": "bind", "Source": source}]
            self.check({**containers, "camera": bind}, directories)
            with self.assertRaisesRegex(ValueError, "overlapping"):
                self.check({**containers, "other": bind}, directories)
        self.check({**containers, "other": [{"Type": "bind", "Source": "/sim/images2"}]}, directories)
