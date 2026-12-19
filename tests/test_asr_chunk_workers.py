"""Chunk scheduling must not change checkpoint order or the output timeline."""
from collections import Counter
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from scripts import transcribe_whisper_chunked as chunks


class ChunkWorkerTests(unittest.TestCase):
    def test_limits_parallelism_to_available_resources_and_known_model(self):
        turbo = Path("ggml-large-v3-turbo.bin")
        with patch.object(chunks, "system_worker_limit", return_value=3) as system, \
             patch.object(chunks.os, "cpu_count", return_value=16), \
             patch.dict(chunks.os.environ, {"TRANSLATION_FLOW_ASR_A_WORKERS": "3"}), \
             patch.object(chunks.subprocess, "check_output") as query:
            self.assertEqual(1, chunks.worker_count(Path("ggml-large-v3.bin"), 9))
            self.assertEqual(1, chunks.worker_count(turbo, 1))
            query.assert_not_called()
            for free, expected in [(6000, 1), (8500, 2), (12000, 3)]:
                query.return_value = f"NVIDIA GeForce RTX 4080 SUPER, {free}\n"
                self.assertEqual(expected, chunks.worker_count(turbo, 8))
            self.assertEqual(2, chunks.worker_count(turbo, 2))
            system.return_value = 1
            self.assertEqual(1, chunks.worker_count(turbo, 8))
            system.return_value = 3
            query.return_value *= 2
            self.assertEqual(1, chunks.worker_count(turbo, 4))
            query.side_effect = FileNotFoundError
            self.assertEqual(1, chunks.worker_count(turbo, 4))
            query.reset_mock()
            chunks.os.environ["TRANSLATION_FLOW_ASR_A_WORKERS"] = "1"
            self.assertEqual(1, chunks.worker_count(turbo, 4))
            query.assert_not_called()

    def test_out_of_order_finishes_assemble_in_input_order_with_monotone_progress(self):
        unblock = Event()

        def run(index):
            if index == 0:
                self.assertTrue(unblock.wait(5))
            if index == 2:
                unblock.set()
            return {"index": index}

        with patch.object(chunks, "write_progress") as emit:
            records, retried = chunks.run_chunks(5, 2, run, None)
        self.assertFalse(retried)
        self.assertEqual(list(range(5)), [r["index"] for r in records])
        self.assertEqual(list(range(6)), [call.args[1] for call in emit.call_args_list])
        self.assertEqual("assembling", emit.call_args.args[-1])

    def test_retries_only_incomplete_work_after_memory_failure(self):
        calls = Counter()
        active_done = Event()

        def run(index):
            calls[index] += 1
            if index == 0:
                if calls[index] == 1:
                    raise chunks.WhisperMemoryError()
                self.assertTrue(active_done.is_set())
            if index == 1:
                active_done.set()
            return {"index": index}

        records, retried = chunks.run_chunks(6, 2, run, None)
        self.assertTrue(retried)
        self.assertEqual(list(range(6)), [r["index"] for r in records])
        self.assertEqual([2, 1, 1, 1, 1, 1], [calls[i] for i in range(6)])

    def test_does_not_retry_other_failures_or_loop_on_persistent_oom(self):
        for error, attempts in ((RuntimeError, 1), (chunks.WhisperMemoryError, 2)):
            calls = Counter()

            def run(index):
                calls[index] += 1
                if index == 0:
                    raise error("failure")
                return {}

            with self.assertRaisesRegex(error, "failure") as caught:
                chunks.run_chunks(6, 2, run, None)
            self.assertEqual(attempts, calls[0])
            if attempts == 2:
                self.assertIs(type(caught.exception), chunks.WhisperFallbackExhausted)
