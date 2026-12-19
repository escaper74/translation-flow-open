import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from jasna_picture.plan import build_jasna_command
from jasna_picture.runner import _jasna_environment


class JasnaEnvironmentTests(unittest.TestCase):
    cmd = build_jasna_command(Path("Jasna.exe"), Path("input"), Path("output"))
    gpu = "NVIDIA GeForce RTX 4080 SUPER"

    def test_scoped_to_jasna_child_on_measured_system(self):
        with patch.dict(os.environ, {"KEEP": "value"}, clear=True), patch(
            "jasna_picture.runner.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, self.gpu + "\n"),
        ) as query:
            self.assertIsNone(_jasna_environment(["ffmpeg.exe", "cuda:0"]))
            self.assertIsNone(_jasna_environment(["jasna.exe", "--version"]))
            query.assert_not_called()
            env = _jasna_environment(self.cmd)
            self.assertEqual("1", env["CUDA_DEVICE_MAX_CONNECTIONS"])
            self.assertEqual("value", env["KEEP"])
            self.assertNotIn("CUDA_DEVICE_MAX_CONNECTIONS", os.environ)

    def test_explicit_settings_take_priority(self):
        for config in ({"CUDA_DEVICE_MAX_CONNECTIONS": "8"}, {"TRANSLATION_FLOW_JASNA_TUNING": "0"}):
            with patch.dict(os.environ, config, clear=True), patch("jasna_picture.runner.subprocess.run") as query:
                self.assertIsNone(_jasna_environment(self.cmd))
                query.assert_not_called()

    def test_unknown_device_or_failed_probe_keeps_defaults(self):
        with patch.dict(os.environ, clear=True), patch("jasna_picture.runner.subprocess.run") as query:
            for name in ("", "NVIDIA GeForce RTX 4090", self.gpu + "\n" + self.gpu):
                query.return_value = subprocess.CompletedProcess([], 0, name)
                self.assertIsNone(_jasna_environment(self.cmd))
            query.return_value = subprocess.CompletedProcess([], 1, self.gpu)
            self.assertIsNone(_jasna_environment(self.cmd))
            for exc in (OSError(), subprocess.TimeoutExpired("nvidia-smi", 3)):
                query.side_effect = exc
                self.assertIsNone(_jasna_environment(self.cmd))
