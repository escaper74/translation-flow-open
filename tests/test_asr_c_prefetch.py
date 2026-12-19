from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.prepare_whisper_c import has_headroom
from translation_flow.asr import _prefetch_speech
from translation_flow.translation.codex_provider import TranslationCancelled


class PrepareSpeechTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "prepare_whisper_c.py").touch()
        self.tools = SimpleNamespace(
            transcribe_a=self.root / "transcribe_whisper_chunked.py",
            faster_python=Path("fake-python"),
        )

    def start(self, stack):
        return _prefetch_speech(self.tools, self.root / "input", self.root, 9000, stack)

    def test_longer_audio_needs_more_memory_under_a_load(self):
        self.assertTrue(has_headroom(9000, 5, 6))
        self.assertFalse(has_headroom(9000, 4.9, 10))
        self.assertFalse(has_headroom(9000, 8, 5.9))
        self.assertTrue(has_headroom(10858, 6.3, 6.3))
        self.assertFalse(has_headroom(14400, 6.3, 6.3))
        self.assertFalse(has_headroom(14400, 6, 9))
        self.assertTrue(has_headroom(14400, 8, 9))

    def test_stop_cancels_only_the_owned_cpu_child_and_discards_partial_audio(self):
        started = Event()
        exited = Event()
        targets = []

        def prepare(command, *, cancelled, env):
            target = Path(command[-1])
            self.assertEqual("9000", command[command.index("--duration") + 1])
            targets.append(target)
            target.write_bytes(b"partial")
            self.assertEqual("-1", env["CUDA_VISIBLE_DEVICES"])
            started.set()
            deadline = time.monotonic() + 5
            while not cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            if cancelled():
                exited.set()
                raise TranslationCancelled()

        with patch("translation_flow.asr.run_asr_process", side_effect=prepare), ExitStack() as stack:
            fetch = self.start(stack)
            self.assertIsNotNone(fetch)
            self.assertTrue(started.wait(3))
        self.assertTrue(exited.is_set())
        self.assertFalse(targets[0].exists())

    def test_no_wait_for_unavailable_or_failed_prefetch(self):
        with patch("translation_flow.asr.run_asr_process", side_effect=FileNotFoundError), ExitStack() as stack:
            self.assertIsNone(self.start(stack)())
        (self.root / "prepare_whisper_c.py").unlink()
        with ExitStack() as stack:
            self.assertIsNone(self.start(stack))

    def test_unfinished_preparation_is_cancelled_when_c_is_ready(self):
        started = Event()
        exited = Event()

        def prepare(command, *, cancelled, env):
            started.set()
            deadline = time.monotonic() + 3
            while not cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            if cancelled():
                exited.set()

        with patch("translation_flow.asr.run_asr_process", side_effect=prepare), ExitStack() as stack:
            fetch = self.start(stack)
            self.assertTrue(started.wait(2))
            self.assertIsNone(fetch())
            self.assertTrue(exited.wait(2))

    def test_only_current_successful_run_can_supply_a_file(self):
        class Pool:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def submit(self, fn, command, **kwargs):
                Path(command[-1]).write_bytes(b"temporary")
                return SimpleNamespace(done=lambda: True,
                                       result=lambda: subprocess.CompletedProcess(command, rc))

        for rc in (0, 1):
            with patch("translation_flow.asr.ThreadPoolExecutor", return_value=Pool()), ExitStack() as stack:
                path = self.start(stack)()
                if rc == 0:
                    self.assertEqual(b"temporary", path.read_bytes())
                else:
                    self.assertIsNone(path)
            self.assertFalse(list(self.root.glob("speech-*")))
