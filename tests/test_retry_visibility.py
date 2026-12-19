"""Public progress must survive a reconnect without leaking subtitle text."""
from __future__ import annotations

import json
import errno
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

from tests.test_task_queue import Process, emit, make_request
from translation_flow.srt import SubtitleCue, write_srt
from translation_flow.task_queue import TaskQueue
from translation_flow.queue_cli import run_request
from translation_flow.translation.pipeline import run_translation
from translation_flow.translation import pipeline
from translation_flow.translation.provider import (
    DeepSeekProvider, FatalProviderError, RetryableProviderError,
)


class RetryVisibilityTests(unittest.TestCase):
    def test_resume_reads_each_cached_phase_once_even_for_many_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = write_srt(root / "ja.srt", [
                SubtitleCue(i, 1000*i, 1000*i+900, "こんにちは") for i in range(1, 25)])
            def translate(messages, **kwargs):
                text = messages[-1]["content"]
                items = json.loads(text[text.rindex('{"items"'):])["items"]
                return json.dumps({"items": [{"id": x["id"], "text": "你好"} for x in items]})
            provider = mock.Mock(spec=["provider_id", "cache_identity", "chat"])
            provider.provider_id, provider.cache_identity = "fake", "offline"
            provider.chat.side_effect = translate
            def run(label):
                run_translation(src, root / label, None, root / "cache", "normal", provider,
                                "test", batch_size=1, use_global_context=False)
            run("one.srt")
            provider.chat.reset_mock()
            with mock.patch.object(pipeline, "_load_cached_cover", wraps=pipeline._load_cached_cover) as reads:
                run("two.srt")
            provider.chat.assert_not_called()
            self.assertEqual((root / "one.srt").read_bytes(), (root / "two.srt").read_bytes())
            self.assertEqual(2, reads.call_count)

    def test_disconnect_on_batch_21_only_retries_the_interrupted_call(self):
        attempts = []
        def translate(messages, **kwargs):
            text = messages[-1]["content"]
            cue = json.loads(text[text.rindex('{"items"'):])["items"][0]
            attempts.append(cue["id"])
            if len(attempts) == 21:
                raise RetryableProviderError("connection interrupted")
            return json.dumps({"items": [{"id": cue["id"], "text": "你好"}]})
        provider = mock.Mock(spec=["provider_id", "cache_identity", "chat", "wait_retry"])
        provider.provider_id, provider.cache_identity = "fixture", "offline"
        provider.chat.side_effect = translate
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = write_srt(root / "ja.srt", [
                SubtitleCue(i, 1000*i, 1000*i+900, "こんにちは") for i in range(1, 23)])
            run_translation(src, root / "zh.srt", None, root / "cache", "normal",
                            provider, "m", concurrency=1, batch_size=1,
                            use_global_context=False, polish=False)
            self.assertEqual([*range(1, 22), 21, 22], attempts)
            self.assertEqual(1, provider.wait_retry.call_count)

    def test_limit_and_recovery_report_real_saved_cues(self):
        failure = RetryableProviderError("HTTP 429 secret text")
        failure.retry_after_seconds = 12
        provider = mock.Mock(spec=["provider_id", "cache_identity", "chat", "wait_retry"])
        provider.provider_id, provider.cache_identity = "fake", "test"
        provider.chat.side_effect = [
            failure, '{"items":[{"id":1,"text":"甲"},{"id":2,"text":"乙"}]}',
            '{"items":[{"id":3,"text":"丙"}]}',
        ]
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = write_srt(root / "ja.srt", [
                SubtitleCue(i, 1000*i, 1000*i+900, "こんにちは") for i in range(1, 4)])
            run_translation(src, root / "zh.srt", None, root / "cache", "normal",
                            provider, "m", events.append, concurrency=1,
                            batch_size=2, use_global_context=False, polish=False)
        provider.wait_retry.assert_called_once_with(12)
        retries = [e for e in events if e["event"] == "provider_retry"]
        self.assertEqual(["waiting", "resuming"], [e["state"] for e in retries])
        self.assertEqual("rate_limit", retries[0]["reason"])
        self.assertEqual("translate_initial", retries[0]["stage"])
        self.assertEqual(12, retries[0]["delay_seconds"])
        self.assertEqual(retries[0]["retry_id"], retries[1]["retry_id"])
        self.assertNotIn("secret", json.dumps(events))
        self.assertEqual([(2, 3), (3, 3)], [
            (e["completed_units"], e["total_units"]) for e in events
            if e["event"] == "translation_batch_completed"])

    def test_reconnect_keeps_both_lanes_and_discards_finished_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            queue = TaskQueue(root / "state", launcher=lambda *args: Process())
            path = make_request(root)
            queue.command({"action": "enqueue", "authorized": True,
                           "items": [{"request_path": str(path)}]})
            queue.tick()
            emit(path, "stage_progress", stage="polish", unit="cues", completed_units=8, total_units=20)
            for ident in ("a", "b"):
                emit(path, "provider_retry", stage="polish", retry_id=ident, reason="rate_limit",
                     state="waiting", delay_seconds=10, attempt=1, detail="secret")
            queue.tick()
            emit(path, "provider_retry", stage="polish", retry_id="a", state="resuming")
            queue.tick()
            row = queue.snapshot()["items"][0]
            self.assertEqual(["b"], list(row["retry_waits"]))
            self.assertNotIn("secret", json.dumps(row))
            self.assertEqual(8, row["work_progress"]["translation_flow"]["completed_units"])
            emit(path, "job_failed", message="stop")
            queue.tick()
            self.assertFalse(queue.snapshot()["items"][0]["retry_waits"])

    def test_disk_full_reaches_queue_even_when_events_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_request(root)
            process = Process()
            queue = TaskQueue(root / "state", launcher=lambda *args: process)
            queue.command({"action": "enqueue", "authorized": True,
                           "items": [{"request_path": str(path)}]})
            queue.tick()
            row = queue.snapshot()["items"][0]
            with mock.patch("translation_flow.srt_desktop.main", side_effect=OSError(errno.ENOSPC, "disk full")):
                process.code = run_request(path, row["request_digest"], "")
            queue.tick()
            result = queue.snapshot()["items"][0]
            self.assertEqual("blocked", result["status"])
            self.assertEqual(["DISK_FULL"], result["blocked_by"])
            self.assertEqual("DISK_FULL", result["error_code"])
            self.assertIn(str(path.parent), result["detail"])

    def test_deepseek_timeout_does_not_trigger_a_duplicate_charge_or_echo_the_error(self):
        for problem in (TimeoutError(), URLError(TimeoutError())):
            provider = DeepSeekProvider("mock", opener=mock.Mock(side_effect=problem))
            with self.assertRaisesRegex(FatalProviderError, "可能已计费"):
                provider.check_connection()
        import io
        failure = HTTPError("test", 402, "", {}, io.BytesIO(b"secret server response"))
        provider = DeepSeekProvider("mock", opener=mock.Mock(side_effect=failure))
        with self.assertRaisesRegex(FatalProviderError, "余额") as caught:
            provider.check_connection()
        self.assertNotIn("secret", str(caught.exception))
