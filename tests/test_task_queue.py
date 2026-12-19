from __future__ import annotations

import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from tests import QUEUE_FIXTURE_PYTHON
from translation_flow.events import EventEmitter
from translation_flow.queue_cli import ROOT, rpc, run_request
from translation_flow.task_queue import FileLease, TaskQueue, process_stamp, request_info, write_json


def make_request(root, name="one", provider="codex"):
    source = root / f"{name}.ja.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nこんにちは。\n", encoding="utf-8")
    path = root / ".srt-translation" / name / "request.json"
    write_json(path, {"schema_version": 1, "workflow_mode": "srt_translation", "job_id": name,
                     "input_srt": str(source), "output_dir": str(root), "profile_id": "normal",
                     "provider": {"id": provider, "host": "chatgpt.com" if provider == "codex" else "api.deepseek.com",
                                  "model": "cli-default" if provider == "codex" else "deepseek-v4-pro"},
                     "consent": {"current_run": True, "subtitle_text_only": True,
                                 "audio_video_local": True, "provider": provider}})
    return path


def emit(path, event, **kwargs):
    EventEmitter(path.parent.name, path.parent / "events.jsonl", stdout=io.StringIO()).emit(event, **kwargs)


def complete(path):
    output = path.parent / "test.zh.srt"
    output.write_text("fixture", encoding="utf-8")
    write_json(path.parent / "job.result.json", {"technical_validation": {"status": "passed"},
                                                "outputs": {"chinese_srt": str(output)}})
    emit(path, "job_completed")


class Process:
    pid = os.getpid()
    code = None
    tree_exited = True

    def poll(self):
        return self.code


class TaskQueueTests(unittest.TestCase):
    def test_lanes_keep_independent_progress_and_first_failure_when_other_lane_advances(self):
        path = make_request(self.root, provider="deepseek")
        self.enqueue(path, key="private-credential")
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "stage_progress", stage="picture_workflow", completed_units=6,
             total_units=13, unit="segments", processed_frames=416)
        emit(path, "stage_progress", stage="polish", completed_units=20, total_units=39, unit="cues")
        emit(path, "stage_failed", stage="picture_workflow", error_code="PictureProcessError",
             detail="第 7 段退出码 9 private-credential")
        emit(path, "stage_progress", stage="polish", completed_units=21, total_units=39, unit="cues")
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("running", row["status"])
        picture = row["work_progress"]["picture_workflow"]
        self.assertEqual(("failed", 6), (picture["phase"], picture["completed_units"]))
        self.assertIn("第 7 段退出码 9", picture["failure"])
        error_id = row["failure_id"]
        self.assertEqual(row["id"][:8] + "-4", error_id)
        self.assertNotIn("private-credential", self.queue.path.read_text(encoding="utf-8"))
        self.assertLess(picture["last_progress_utc"], row["work_progress"]["translation_flow"]["last_progress_utc"])
        emit(path, "stage_failed", stage="translation_flow", error_code="Unexpected", detail="暂时离线")
        emit(path, "job_failed", message="处理结束", error_code="RuntimeError")
        self.launched[-1][2].code = 1
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertIn("第 7 段退出码 9", row["detail"])
        self.assertIn("暂时离线", row["detail"])
        self.assertEqual(error_id, row["failure_id"])
        self.assertEqual(21, row["work_progress"]["translation_flow"]["completed_units"])
        self.assertEqual("failed", row["work_progress"]["translation_flow"]["phase"])
        self.assertNotIn("private-credential", self.queue.path.read_text(encoding="utf-8"))

    def test_queue_percent_matches_the_progress_bar_after_preflight_and_on_reopen(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "stage_started", stage="picture_workflow", overall_percent=1)
        emit(path, "stage_progress", stage="picture_workflow", overall_percent=0.0,
             completed_units=0, total_units=1, unit="segments", processed_frames=4)
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual(1, row["progress"])
        self.assertEqual(4, row["work_progress"]["picture_workflow"]["processed_frames"])
        stored = json.loads(self.queue.path.read_text(encoding="utf-8"))
        self.assertEqual(1, stored["items"][0]["progress"])
        emit(path, "stage_completed", stage="picture_workflow", overall_percent=86)
        self.launched[-1][2].code = 7
        self.queue.tick()
        self.assertEqual(0, self.queue.snapshot()["items"][0]["progress"])

    def test_picture_restart_records_wait_and_discards_only_the_unverified_frame_counter(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "stage_progress", stage="picture_workflow", completed_units=1, total_units=4,
             unit="segments", processed_frames=101)
        emit(path, "resource_retry", stage="picture_workflow", step="第 2 段", retry_id="picture",
             state="waiting", delay_seconds=2, attempt=1, reason="picture_process")
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("第 2 段", row["retry_waits"]["picture"]["step"])
        self.assertEqual(1, row["work_progress"]["picture_workflow"]["completed_units"])
        self.assertNotIn("processed_frames", row["work_progress"]["picture_workflow"])
        emit(path, "resource_retry", stage="picture_workflow", retry_id="picture", state="finished")
        self.queue.tick()
        self.assertEqual({}, self.queue.snapshot()["items"][0]["retry_waits"])

    def test_unexpected_exit_restarts_only_the_same_authorized_task_once(self):
        one, two = make_request(self.root), make_request(self.root, "two")
        self.enqueue(one, two)
        self.queue.tick()
        start = self.queue.snapshot()["items"][0]["started_at"]
        emit(one, "job_started")
        self.launched[-1][2].code = 7
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual(["one", "one"], [x[0] for x in self.launched])
        self.assertEqual("running", row["status"])
        self.assertEqual(start, row["first_started_at"])
        self.assertIn("退出码 7", row["restart_reason"])
        self.assertEqual(1, row["auto_restarts"])
        emit(one, "job_started")
        self.launched[-1][2].code = 9
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual(["one", "one", "two"], [x[0] for x in self.launched])
        self.assertEqual("failed", row["status"])
        self.assertEqual("BACKEND_EXIT", row["error_code"])
        self.assertRegex(row["detail"], "退出码 9.*自动重启 1 次")
        self.assertIn("继续", row["recovery_hint"])

    def test_no_relaunch_on_an_unresolved_external_call_stop_or_untracked_process(self):
        for name in ("paid", "stop", "unguarded", "failed", "zero", "before-start", "no-space"):
            with self.subTest(name=name):
                self.setUp()
                path = make_request(self.root, name, "deepseek")
                row = self.enqueue(path, key="session.only")["items"][0]
                self.queue.tick()
                if name != "before-start":
                    emit(path, "job_started")
                if name == "paid":
                    emit(path, "stage_started", stage="translation")
                    emit(path, "stage_progress", stage="picture_workflow")
                elif name == "stop":
                    self.queue.command({"action":"stop", "id":row["id"]})
                elif name == "failed":
                    emit(path, "stage_failed", stage="picture_workflow", detail="第 7 段异常")
                child = self.launched[-1][2]
                child.tree_exited = name != "unguarded"
                child.code = {"zero":0, "no-space":errno.ENOSPC}.get(name, 7)
                self.queue.tick()
                item = self.queue.snapshot()["items"][0]
                self.assertEqual(1, len(self.launched))
                self.assertNotEqual("completed", item["status"])
                if name == "paid":
                    self.assertIn("计费", item["detail"])
                if name == "failed":
                    self.assertIn("第 7 段异常", item["detail"])
                if name == "stop":
                    self.assertEqual("stopped", item["status"])

    def test_torn_utf8_event_does_not_swallow_the_next_attempt(self):
        path = make_request(self.root)
        emit(path, "job_started")
        events = path.parent / "events.jsonl"
        torn = b'{"seq":2,"event":"diagnostic","message":"\xe4\xb8'
        with events.open("ab") as file:
            file.write(torn)
        emit(path, "job_started")
        emit(path, "job_cancelled")
        lines = events.read_bytes().splitlines()
        self.assertEqual(torn, lines[1])
        self.assertEqual(2, json.loads(lines[2])["seq"])
        self.assertEqual(3, json.loads(lines[3])["seq"])
        summary = json.loads((path.parent / "timing.summary.json").read_text(encoding="utf-8"))
        self.assertEqual(2, len(summary["attempts"]))

    def test_recognition_exit_after_codex_preflight_is_local_and_restarts_once(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        for attempt in range(2):
            emit(path, "job_started")
            emit(path, "stage_started", stage="preflight")
            emit(path, "stage_completed", stage="preflight")
            emit(path, "stage_started", stage="asr_c")
            emit(path, "stage_failed", stage="translation_flow", error_code="AsrProcessError",
                 detail="Whisper C 识别程序退出码 8")
            emit(path, "job_failed", error_code="AsrProcessError", message="Whisper C 识别程序退出码 8")
            self.launched[-1][2].code = 1
            self.queue.tick()
            row = self.queue.snapshot()["items"][0]
            self.assertEqual(2, len(self.launched))
            self.assertEqual("failed" if attempt else "running", row["status"])
        self.assertIn("Whisper C", row["detail"])
        self.assertIn("自动重启 1 次", row["detail"])
        self.assertNotIn("计费", row["detail"])
        self.assertEqual("AsrProcessError", row["error_code"])

    def test_crash_after_remote_work_is_saved_reuses_the_original_request(self):
        path = make_request(self.root, provider="deepseek")
        self.enqueue(path, key="private-session")
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "stage_started", stage="translation")
        emit(path, "stage_completed", stage="translation")
        self.launched[-1][2].code = 7
        self.queue.tick()
        self.assertEqual(["private-session"] * 2, [key for _, key, _ in self.launched])
        emit(path, "job_started")
        complete(path)
        self.launched[-1][2].code = 0
        self.queue.tick()
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["status"])
        self.assertNotIn("private-session", self.queue.path.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows process tree")
    def test_windows_crash_does_not_leave_a_helper_writing_into_the_next_attempt(self):
        from translation_flow.process_tree import launch_request
        stamp = self.root / "helper.pid"
        program = (
            "import os,sys,subprocess,pathlib;"
            "from translation_flow.process_tree import join_request_job;join_request_job();"
            "helper=subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)']);"
            "pathlib.Path(sys.argv[1]).write_text(str(helper.pid));os._exit(7)"
        )
        # The venv launcher may already have created the real interpreter by
        # the time Popen returns to the queue. Exercise that scheduling order.
        real = subprocess.Popen
        def after_interpreter_started(*args, **kwargs):
            process = real(*args, **kwargs)
            time.sleep(.3)
            return process
        with patch("subprocess.Popen", side_effect=after_interpreter_started):
            child = launch_request([sys.executable, "-c", program, str(stamp)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 8
        while child.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(7, child.poll())
        self.assertTrue(child.tree_exited)
        self.assertIsNone(process_stamp(int(stamp.read_text())))

    def test_attempt_clock_does_not_discard_the_original_start_or_replay_the_previous_failure(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "job_failed", error_code="First", message="old")
        self.launched[-1][2].code = 1
        self.queue.tick()
        first = self.queue.snapshot()["items"][0]
        self.queue.command({"action":"resume", "ids":[first["id"]], "authorized":True})
        self.queue.tick()
        emit(path, "job_started")
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual(first["started_at"], row["first_started_at"])
        self.assertEqual(first["last_seq"], row["attempt_after_seq"])
        self.assertGreater(row["started_at"], first["started_at"])
        self.assertNotIn("old", row["detail"])
        self.assertNotIn("finished_at", row)
        self.assertNotIn("exit_code", row)

    def test_end_to_end_time_includes_pause_and_does_not_add_parallel_work(self):
        from translation_flow.timing import summarize_events
        def event(minute, name, **kwargs):
            return dict(event=name, timestamp_utc=f"2026-12-13T12:{minute:02}:00+00:00", **kwargs)
        report = summarize_events([event(0, "job_started"), event(1, "stage_started", stage="translation_flow"),
                                   event(1, "stage_started", stage="picture_workflow"), event(10, "job_failed"),
                                   event(15, "job_started"), event(20, "job_completed")])
        self.assertEqual(1200, report["elapsed_seconds"])
        self.assertEqual(900, report["completed_attempt_wall_seconds"])
        self.assertIsNone(summarize_events([event(10, "job_completed")])["elapsed_seconds"])

    def test_asr_and_parallel_subtitle_status_survive_snapshot_without_new_events(self):
        payload = json.loads(make_request(self.root).read_text(encoding="utf-8"))
        payload.pop("input_srt")
        source = self.root / "neutral.mp4"
        source.write_bytes(b"synthetic media identity")
        payload.update(workflow_mode="translation_picture_final", input_video=str(source))
        path = self.root / ".full-workflow" / payload["job_id"] / "request.json"
        write_json(path, payload)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "stage_progress", stage="asr_a", completed_units=3,
             total_units=9, unit="segments", phase="recognizing")
        self.queue.tick()
        self.assertEqual(3, self.queue.snapshot()["items"][0]["work_progress"]["asr_a"]["completed_units"])
        emit(path, "stage_completed", stage="asr_a")
        emit(path, "stage_progress", stage="asr_c", completed_units=67, total_units=180, unit="seconds")
        self.queue.tick()
        timeline = self.queue.snapshot()["items"][0]["work_progress"]["translation_flow"]
        self.assertEqual(("asr_c", "seconds", 67), (timeline["stage"], timeline["unit"], timeline["completed_units"]))
        emit(path, "stage_completed", stage="asr_c")
        emit(path, "stage_progress", stage="picture_workflow", completed_units=0,
             total_units=8, unit="segments", phase="segments")
        emit(path, "stage_completed", stage="translation_flow")
        emit(path, "stage_progress", stage="picture_workflow", completed_units=1,
             total_units=8, unit="segments", phase="segments")
        self.queue.tick()
        work = self.queue.snapshot()["items"][0]["work_progress"]
        self.assertEqual("completed", work["translation_flow"]["phase"])
        self.assertEqual("completed", work["asr_a"]["phase"])
        self.assertEqual(1, work["picture_workflow"]["completed_units"])
        self.assertEqual(work, json.loads(self.queue.path.read_text(encoding="utf-8"))["items"][0]["work_progress"])
        emit(path, "job_started")
        self.queue.tick()
        self.assertEqual({}, self.queue.snapshot()["items"][0]["work_progress"])

    def test_picture_failure_before_first_segment_remains_visible_during_translation(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "stage_started", stage="picture_workflow")
        emit(path, "stage_failed", stage="picture_workflow", detail="Jasna 版本检查超时")
        emit(path, "stage_progress", stage="context")
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("running", row["status"])
        self.assertEqual("failed", row["work_progress"]["picture_workflow"]["phase"])
        self.assertEqual("context", row["work_progress"]["translation_flow"]["stage"])

    def test_segment_counts_persist_across_other_stage_events_and_reset_on_resume(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "job_started")
        emit(path, "stage_progress", stage="picture_workflow", completed_units=1,
             total_units=4, unit="segments", phase="segments", processed_frames=15016)
        emit(path, "stage_progress", stage="super_resolution", processed_frames=128)
        emit(path, "stage_progress", stage="polish", overall_percent=55)
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("polish", row["stage"])
        self.assertEqual(1, row["work_progress"]["picture_workflow"]["completed_units"])
        self.assertEqual(15016, row["work_progress"]["picture_workflow"]["processed_frames"])
        self.assertEqual(128, row["work_progress"]["super_resolution"]["processed_frames"])
        saved = json.loads(self.queue.path.read_text(encoding="utf-8"))
        self.assertEqual(row["work_progress"], saved["items"][0]["work_progress"])
        emit(path, "stage_progress", stage="picture_workflow", completed_units=4,
             total_units=4, unit="segments", phase="assembling")
        self.queue.tick()
        self.assertNotIn("processed_frames", self.queue.snapshot()["items"][0]["work_progress"]["picture_workflow"])
        self.assertEqual("running", self.queue.snapshot()["items"][0]["status"])
        emit(path, "stage_completed", stage="picture_workflow")
        emit(path, "stage_completed", stage="super_resolution")
        self.queue.tick()
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["work_progress"]["picture_workflow"]["phase"])
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["work_progress"]["super_resolution"]["phase"])
        emit(path, "job_started")
        self.queue.tick()
        self.assertEqual({}, self.queue.snapshot()["items"][0]["work_progress"])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.launched = []

        def launch(row, key):
            process = Process()
            self.launched.append((row["job_id"], key, process))
            return process

        self.queue = TaskQueue(self.root / "queue", launcher=launch)

    def enqueue(self, *paths, key=""):
        return self.queue.command({"action": "enqueue", "authorized": True,
                                   "items": [{"request_path": str(p), "api_key": key} for p in paths]})

    def test_shared_failure_follows_session_credential_not_provider_name(self):
        a, b, c, d = [make_request(self.root, n, "deepseek") for n in "abcd"]
        self.enqueue(a, b, key="secret-1")
        self.enqueue(c, key="secret-2")
        self.queue.tick()
        emit(a, "job_failed", error_code="ProviderAuthenticationError", message="expired secret-1")
        self.launched[-1][2].code = 1
        self.queue.tick()
        rows = self.enqueue(d, key="secret-1")["items"]
        self.assertEqual(["blocked", "blocked", "running", "blocked"], [r["status"] for r in rows])
        self.assertNotIn("secret-", self.queue.path.read_text(encoding="utf-8"))
        self.assertFalse(rows[1]["has_session_key"])
        with self.assertRaisesRegex(ValueError, "重新填写"):
            self.queue.command({"action": "resume", "authorized": True, "ids": [rows[1]["id"]]})
        self.assertNotIn("secret-", json.dumps(self.queue.snapshot()))
        self.queue.command({"action": "pause"})
        complete(c)
        self.launched[-1][2].code = 0
        self.queue.tick()
        self.assertEqual(["a", "c"], [r[0] for r in self.launched])
        self.queue.command({"action": "resume", "authorized": True, "ids": [rows[1]["id"]],
                            "credentials": {rows[1]["id"]: "corrected"}})
        self.queue.tick()
        self.assertEqual(("b", "corrected"), self.launched[-1][:2])
        self.assertEqual(["blocked", "running", "completed", "blocked"],
                         [r["status"] for r in self.queue.snapshot()["items"]])

    def test_tool_and_service_errors_on_parallel_branches_are_both_retained(self):
        def video(name, combined=False):
            source = self.root / (name + ".mp4")
            source.write_bytes(b"fixture")
            mode = "translation_picture_final" if combined else "picture_only"
            raw = dict(schema_version=1, workflow_mode=mode, job_id=name,
                       input_video=str(source), output_dir=str(self.root), gates={})
            if combined:
                config = json.loads(make_request(self.root, "config").read_text(encoding="utf8"))
                raw.update({k: config[k] for k in ("provider", "consent", "profile_id")})
            else:
                raw["output_target"] = "mkv"
            path = self.root / (".full-workflow" if combined else ".picture-workflow") / name / "request.json"
            write_json(path, raw)
            return path

        a, b, d = video("both", True), video("pic"), video("other")
        c = make_request(self.root, "sub")
        self.enqueue(a, b, c)
        self.queue.command({"action": "enqueue", "items": [{"request_path": str(d),
                            "jasna_path": str(self.root / "other" / "jasna.exe")}]})
        self.queue.tick()
        emit(a, "stage_failed", stage="translation_flow", error_code="CodexLoginRequired")
        emit(a, "stage_failed", stage="picture_workflow", error_code="JasnaSetupError")
        emit(a, "job_failed", error_code="RuntimeError", message="two failures")
        self.launched[-1][2].code = 1
        self.queue.tick()
        rows = self.queue.snapshot()["items"]
        self.assertEqual(["blocked", "blocked", "blocked", "running"], [r["status"] for r in rows])
        self.assertEqual(["JasnaSetupError"], rows[1]["blocked_by"])
        self.assertEqual(["CodexLoginRequired"], rows[2]["blocked_by"])
        self.assertEqual(["both", "other"], [r[0] for r in self.launched])

    def test_busy_queue_and_full_output_drive_are_different(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        self.enqueue(a, b)
        with patch.object(self.queue, "_save", side_effect=OSError(errno.ENOSPC, "queue full")):
            with self.assertRaises(OSError):
                self.queue.tick()
        self.assertFalse(self.launched)
        self.assertEqual(["queued", "queued"], [row["status"] for row in self.queue.snapshot()["items"]])
        self.queue.tick()
        self.launched[-1][2].code = errno.ENOSPC
        self.queue.tick()
        self.assertEqual(["blocked", "blocked"], [row["status"] for row in self.queue.snapshot()["items"]])
        if os.name == "nt":
            self.assertNotEqual(self.queue._scope({"result_path": r"C:\a"}, "disk"),
                                self.queue._scope({"result_path": r"D:\b"}, "disk"))
        self.assertEqual(["a"], [r[0] for r in self.launched])

    def test_unclassified_failure_does_not_infer_an_account_block_from_text(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        self.enqueue(a, b)
        self.queue.tick()
        emit(a, "job_failed", error_code="FatalProviderError", message="401 subtitle or 403")
        self.launched[-1][2].code = 1
        self.queue.tick()
        self.assertEqual(["failed", "running"], [r["status"] for r in self.queue.snapshot()["items"]])

    def test_failed_task_resumes_with_corrected_runtime_and_same_checkpoints(self):
        path = make_request(self.root)
        request_bytes = path.read_bytes()
        checkpoint = path.parent / "checkpoint.fixture"
        checkpoint.write_bytes(b"completed fixture work")
        row_id = self.queue.command({"action": "enqueue", "authorized": True, "items": [{
            "request_path": str(path), "python_path": "missing-python.exe",
            "tool_root": "old-tools", "jasna_path": "old-jasna.exe"}]})["items"][0]["id"]
        with patch.object(self.queue, "launcher", side_effect=FileNotFoundError("runtime moved")):
            self.queue.tick()
        self.assertEqual("failed", self.queue.snapshot()["items"][0]["status"])
        runtime = {"python_path": sys.executable, "tool_root": str(self.root / "new-tools"),
                   "jasna_path": str(self.root / "new-jasna.exe")}
        self.queue.command({"action": "resume", "ids": [row_id], "authorized": True, "runtime": runtime})
        persisted = json.loads(self.queue.path.read_text(encoding="utf-8"))["items"][0]
        for name, value in runtime.items():
            self.assertEqual(value, persisted[name])
        with patch("translation_flow.task_queue.subprocess.Popen", return_value=Process()) as launch:
            self.queue.launcher = self.queue._launch
            self.queue.tick()
        args, kwargs = launch.call_args
        self.assertEqual(sys.executable, args[0][0])
        self.assertEqual(runtime["tool_root"], args[0][-1])
        self.assertEqual(runtime["jasna_path"], kwargs["env"]["TRANSLATION_FLOW_JASNA"])
        complete(path)
        launch.return_value.code = 0
        self.queue.tick()
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["status"])
        self.assertEqual(1, len(self.queue.snapshot()["items"]))
        self.assertEqual(request_bytes, path.read_bytes())
        self.assertEqual(b"completed fixture work", checkpoint.read_bytes())

    def test_bad_resume_runtime_cannot_partially_change_queue_or_credentials(self):
        paths = [make_request(self.root, name, provider="deepseek") for name in ("a", "b")]
        rows = self.enqueue(*paths, key="original-session")["items"]
        self.queue.command({"action": "pause"})
        before = self.queue.snapshot()
        saved = self.queue.path.read_bytes()
        for runtime in ({"python_path": 3}, {"output_dir": "elsewhere"}, None):
            with self.subTest(runtime=runtime), self.assertRaisesRegex(ValueError, "运行工具配置"):
                self.queue.command({"action": "resume", "ids": [r["id"] for r in rows], "authorized": True,
                                    "runtime": runtime, "credentials": {rows[0]["id"]: "replacement"}})
            self.assertEqual(before, self.queue.snapshot())
            self.assertEqual(saved, self.queue.path.read_bytes())
            self.assertEqual("original-session", self.queue.credentials[rows[0]["id"]])

    def test_repeated_clicks_and_duplicate_batch_entries_launch_once(self):
        path = make_request(self.root)
        self.enqueue(path, path)
        self.enqueue(path)
        self.queue.tick()
        self.queue.tick()
        self.assertEqual(1, len(self.queue.snapshot()["items"]))
        self.assertEqual(1, len(self.launched))

    def test_batch_skips_unusable_input_but_requires_current_consent(self):
        path = make_request(self.root)
        with self.assertRaises(ValueError):
            self.queue.command({"action": "enqueue", "items": [{"request_path": str(path)}]})
        self.assertEqual([], self.queue.snapshot()["items"])
        result = self.enqueue(path, self.root / "missing.json")
        self.assertEqual(1, len(result["items"]))
        self.assertEqual(1, len(result["submission"]["skipped"]))
        self.queue.tick()
        self.assertEqual(["one"], [x[0] for x in self.launched])

    def test_paused_or_stopped_task_reuses_key_within_same_worker(self):
        for started in (False, True):
            with self.subTest(started=started):
                path = make_request(self.root, f"session-{started}", provider="deepseek")
                result = self.enqueue(path, key="session-key-fixture")
                row_id = result["items"][-1]["id"]
                if started:
                    self.queue.tick()
                self.queue.command({"action": "stop", "id": row_id})
                if started:
                    emit(path, "job_cancelled")
                    self.launched[-1][2].code = 2
                    self.queue.tick()
                self.assertTrue(self.queue.snapshot()["items"][-1]["has_session_key"])
                self.queue.command({"action": "resume", "ids": [row_id], "authorized": True,
                                    "credentials": {row_id: ""}})
                self.queue.tick()
                self.assertEqual("session-key-fixture", self.launched[-1][1])
                complete(path)
                self.launched[-1][2].code = 0
                self.queue.tick()
                self.assertFalse(self.queue.snapshot()["items"][-1]["has_session_key"])
        self.assertNotIn("session-key-fixture", self.queue.path.read_text(encoding="utf-8"))

    def test_resuming_can_replace_a_session_key_without_persisting_it(self):
        path = make_request(self.root, provider="deepseek")
        row_id = self.enqueue(path, key="old-key-fixture")["items"][0]["id"]
        self.queue.command({"action": "pause"})
        self.queue.command({"action": "resume", "ids": [row_id], "authorized": True,
                            "credentials": {row_id: "new-key-fixture"}})
        self.queue.tick()
        self.assertEqual("new-key-fixture", self.launched[0][1])
        self.assertNotIn("key-fixture", self.queue.path.read_text(encoding="utf-8"))

    def test_temporary_event_read_error_does_not_leave_queue_paused(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        waits = []

        def wait(interval):
            waits.append(interval)
            if len(waits) == 2:
                self.queue.closed = True

        with patch.object(self.queue, "_read_events", side_effect=[PermissionError("busy"), False]), \
             patch.object(self.queue.wake, "wait", side_effect=wait):
            self.queue.run()
        self.assertEqual([1.0, 0.25], waits)
        self.assertFalse(self.queue.snapshot()["paused"])
        self.assertNotIn("error", self.queue.snapshot())
        self.assertEqual(1, len(self.launched))

    def test_locked_completion_report_is_retried_without_rerunning_task(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        complete(path)
        self.launched[0][2].code = 0
        with patch.object(self.queue, "_success_outputs", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                self.queue.tick()
        self.assertEqual("running", self.queue.snapshot()["items"][0]["status"])
        self.queue.tick()
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["status"])
        self.assertEqual(1, len(self.launched))

    def test_persistently_locked_task_file_cannot_block_following_jobs(self):
        a, b, c = (make_request(self.root, name) for name in ("a", "b", "c"))
        self.enqueue(a, b, c)
        self.queue.tick()
        complete(a)
        self.launched[0][2].code = 0
        from translation_flow.task_queue import request_info

        def locked_request(path):
            if Path(path) == b:
                raise PermissionError("busy")
            return request_info(path)

        with patch.object(self.queue, "_success_outputs", side_effect=PermissionError("busy")), \
             patch("translation_flow.task_queue.request_info", side_effect=locked_request):
            for _ in range(16):
                try:
                    self.queue.tick()
                except PermissionError:
                    continue
                if len(self.launched) == 2:
                    break
        rows = self.queue.snapshot()["items"]
        self.assertEqual(["failed", "failed", "running"], [r["status"] for r in rows])
        self.assertEqual(["a", "c"], [x[0] for x in self.launched])
        for row in rows[:2]:
            self.assertIn("占用", row["recovery_hint"])

    def test_locked_queue_record_retries_but_denied_launch_does_not_block_next_job(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        self.enqueue(a, b)
        with patch.object(self.queue, "_save", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                self.queue.tick()
        self.assertEqual("queued", self.queue.snapshot()["items"][0]["status"])
        self.assertEqual([], self.launched)
        with patch.object(self.queue, "launcher", side_effect=PermissionError("execution denied")):
            self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("failed", row["status"])
        self.assertIn("execution denied", row["detail"])
        self.queue.tick()
        self.assertEqual(["b"], [x[0] for x in self.launched])

    def test_failure_reason_and_recovery_hint_reach_client_without_key(self):
        path = make_request(self.root, provider="deepseek")
        self.enqueue(path, key="private-key-fixture")
        self.queue.tick()
        emit(path, "job_failed", message="Connection lost private-key-fixture", error_code="ConnectionError",
             recovery_hint="稍后点击重试，成功批次会继续复用")
        self.launched[0][2].code = 1
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertIn("Connection lost", row["detail"])
        self.assertEqual("ConnectionError", row["error_code"])
        self.assertIn("点击重试", row["recovery_hint"])
        self.assertNotIn("private-key-fixture", json.dumps(row))
        self.assertNotIn("private-key-fixture", self.queue.path.read_text(encoding="utf-8"))

    def test_warning_does_not_pause_or_turn_valid_output_into_failure(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        emit(path, "warning", message="一条字幕较长，建议观看时检查")
        complete(path)
        self.launched[0][2].code = 0
        self.queue.tick()
        row = self.queue.snapshot()["items"][0]
        self.assertEqual("completed", row["status"])
        self.assertFalse(self.queue.snapshot()["paused"])
        self.assertEqual(1, row["warning_count"])
        self.assertIn("字幕较长", row["last_warning"])

    def test_queue_runs_sequentially_and_one_failure_does_not_stop_next_item(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        self.enqueue(a, b)
        self.queue.tick()
        self.assertEqual(["a"], [x[0] for x in self.launched])
        emit(a, "job_failed")
        self.launched[0][2].code = 1
        self.queue.tick()
        self.assertEqual(["a", "b"], [x[0] for x in self.launched])
        complete(b)
        self.launched[1][2].code = 0
        self.queue.tick()
        self.assertEqual(["failed", "completed"], [r["status"] for r in self.queue.snapshot()["items"]])

    def test_stop_all_preserves_pending_and_reasserts_signal_after_startup_clear(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        self.enqueue(a, b)
        self.queue.tick()
        self.queue.command({"action": "stop"})
        signal = a.parent / "cancel.requested"
        signal.unlink()
        self.queue.tick()
        self.assertTrue(signal.exists())
        emit(a, "job_cancelled")
        self.launched[0][2].code = 2
        self.queue.tick()
        self.assertEqual(["stopped", "paused"], [r["status"] for r in self.queue.snapshot()["items"]])
        self.assertEqual(1, len(self.launched))

    def test_restart_keeps_queue_but_never_persists_keys_or_reauthorizes(self):
        path = make_request(self.root, provider="deepseek")
        self.enqueue(path, key="secret-only-for-offline-test")
        self.assertNotIn("secret-only", self.queue.path.read_text(encoding="utf-8"))
        restored = TaskQueue(self.root / "queue", launcher=lambda *_: self.fail("must not launch"))
        restored.tick()
        row = restored.snapshot()["items"][0]
        self.assertEqual("paused", row["status"])
        self.assertEqual({}, restored.credentials)
        with self.assertRaises(ValueError):
            restored.command({"action": "resume", "ids": [row["id"]]})

    def test_enqueue_while_paused_is_actionable_and_resume_selects_only_new_batch(self):
        old, new = make_request(self.root, "old"), make_request(self.root, "new")
        self.queue.command({"action": "pause"})
        old_id = self.enqueue(old)["submission"]["added"][0]
        result = self.enqueue(new)
        self.assertTrue(result["paused"])
        self.assertEqual(["paused", "paused"], [row["status"] for row in result["items"]])
        self.queue.tick()
        self.assertEqual([], self.launched)
        # Exercise old on-disk records as well: a globally paused item used to
        # have status queued. Selecting the new item cannot release the old one.
        self.queue._row(old_id)["status"] = "queued"
        self.queue.command({"action": "resume", "ids": result["submission"]["added"], "authorized": True})
        self.queue.tick()
        self.assertEqual(["new"], [entry[0] for entry in self.launched])
        self.assertEqual("paused", self.queue._row(old_id)["status"])

    def test_request_change_after_enqueue_cannot_change_provider_silently(self):
        path = make_request(self.root)
        self.enqueue(path)
        raw = json.loads(path.read_text())
        raw["profile_id"] = "adult_direct"
        write_json(path, raw)
        self.queue.tick()
        self.assertEqual([], self.launched)
        self.assertEqual("failed", self.queue.snapshot()["items"][0]["status"])

    def test_old_success_or_zero_exit_without_new_valid_result_is_not_completion(self):
        path = make_request(self.root)
        complete(path)
        self.enqueue(path)
        self.queue.tick()
        self.launched[0][2].code = 0
        self.queue.tick()
        self.assertEqual("failed", self.queue.snapshot()["items"][0]["status"])

    def test_malformed_reports_and_empty_outputs_cannot_stall_the_next_job(self):
        paths = [make_request(self.root, f"job-{i}") for i in range(5)]
        self.enqueue(*paths)
        self.queue.tick()
        for i, path in enumerate(paths):
            complete(path)
            report = path.parent / "job.result.json"
            if i == 0:
                report.write_text("[]")
            elif i == 1:
                write_json(report, {"technical_validation": None})
            elif i == 2:
                write_json(report, {"technical_validation": {"status": "passed"}, "outputs": ["bad"]})
            elif i == 3:
                (path.parent / "test.zh.srt").write_bytes(b"")
            self.launched[-1][2].code = 0
            self.queue.tick()
        rows = self.queue.snapshot()["items"]
        self.assertEqual(["failed"] * 4 + ["completed"], [row["status"] for row in rows])
        self.assertTrue(all(row.get("failure_id") and row.get("detail") for row in rows[:4]))
        self.assertEqual(5, len(self.launched))

    def test_completion_requires_outputs_and_stop_after_completion_preserves_success(self):
        path = make_request(self.root)
        self.enqueue(path)
        self.queue.tick()
        complete(path)
        self.queue.command({"action": "stop"})
        self.launched[0][2].code = 0
        self.queue.tick()
        self.assertEqual("completed", self.queue.snapshot()["items"][0]["status"])
        (path.parent / "test.zh.srt").unlink()
        with self.assertRaises(ValueError):
            self.queue._success_outputs(self.queue.state["items"][0])

    def test_request_lease_blocks_a_duplicate_child_before_backend_entry(self):
        path = make_request(self.root)
        with FileLease(path.parent / "queue.run.lock"), patch("translation_flow.queue_cli.importlib.import_module") as module:
            self.assertEqual(1, run_request(path, request_info(path)["request_digest"], ""))
            module.assert_not_called()

    def test_queue_rejects_unknown_request_fields_and_modes(self):
        path = make_request(self.root)
        raw = json.loads(path.read_text())
        raw["api_key"] = "fixture"
        write_json(path, raw)
        with self.assertRaises(ValueError):
            self.enqueue(path)
        raw.pop("api_key")
        raw["workflow_mode"] = "unknown"
        write_json(path, raw)
        with self.assertRaises(ValueError):
            self.enqueue(path)


class BackgroundQueueIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "任务队列 with space"
        self.workers = []
        self.worker = self.start_worker()

    def start_worker(self):
        worker = subprocess.Popen([QUEUE_FIXTURE_PYTHON, str(ROOT / "tests/fixtures/queue_worker.py"), "serve", str(self.state)],
                                  cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.workers.append(worker)
        self.wait_for(lambda: rpc(self.state, {"action": "status"}), timeout=5)
        return worker

    def wait_for(self, callback, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                value = callback()
                if value:
                    return value
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.05)
        self.fail("offline background fixture timed out")

    def status(self):
        return rpc(self.state, {"action": "status"})["queue"]

    def tearDown(self):
        try:
            rpc(self.state, {"action": "stop"})
            self.wait_for(lambda: not any(r["status"] in {"starting", "running", "stopping"} for r in self.status()["items"]))
            rpc(self.state, {"action": "shutdown"})
        finally:
            for worker in self.workers:
                try:
                    worker.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    worker.kill()  # Only the fixture process created by this test.
                    worker.wait(timeout=4)
            self.temp.cleanup()

    @unittest.skipUnless(os.name == "nt", "Windows process tree")
    def test_local_crash_automatically_resumes_without_rewriting_the_checkpoint(self):
        path = make_request(self.root, "local-crash")
        rpc(self.state, {"action": "enqueue", "authorized": True,
                         "items": [{"request_path": str(path)}]})
        self.wait_for(lambda: self.status()["items"][0]["status"] in {"failed", "completed"})
        row = self.status()["items"][0]
        self.assertEqual("completed", row["status"], row.get("detail"))
        self.assertEqual(1, row["auto_restarts"])
        trace = (path.parent / "fixture.calls").read_text().splitlines()
        self.assertEqual(["start", "recognize", "start", "resume"], trace)
        self.assertEqual({"chinese_srt", "technical_report"}, set(row["outputs"]))

    def test_short_lived_client_exit_stop_resume_and_batch_failure(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "fail-once")
        payload = {"action": "enqueue", "authorized": True,
                   "items": [{"request_path": str(p)} for p in (a, b)]}
        client = subprocess.run([sys.executable, "-m", "translation_flow.queue_cli", "--state-dir", str(self.state)],
                                input=json.dumps(payload), cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", timeout=10)
        self.assertEqual(0, client.returncode, client.stdout + client.stderr)
        self.wait_for(lambda: self.status()["items"][0]["progress"] > 0)
        pid = self.status()["worker_pid"]
        self.assertEqual(self.worker.pid, pid)
        rpc(self.state, {"action": "stop"})
        self.wait_for(lambda: self.status()["items"][0]["status"] == "stopped")
        first_batch = a.parent / "batch-0.fixture"
        stamp = first_batch.stat().st_mtime_ns
        ids = [r["id"] for r in self.status()["items"]]
        self.assertTrue(rpc(self.state, {"action": "resume", "ids": ids, "authorized": True})["ok"])
        self.wait_for(lambda: [r["status"] for r in self.status()["items"]] == ["completed", "failed"])
        self.assertEqual(stamp, first_batch.stat().st_mtime_ns)
        rpc(self.state, {"action": "resume", "ids": [ids[1]], "authorized": True})
        self.wait_for(lambda: all(r["status"] == "completed" for r in self.status()["items"]))
        self.assertEqual(pid, self.status()["worker_pid"])

    def test_authentication_and_duplicate_worker_protection(self):
        endpoint = json.loads((self.state / "worker.json").read_text())
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                urllib.request.Request(f"http://127.0.0.1:{endpoint['port']}/rpc", data=b'{}'), timeout=2)
        self.assertEqual(403, error.exception.code)
        duplicate = subprocess.run([sys.executable, str(ROOT / "tests/fixtures/queue_worker.py"), "serve", str(self.state)],
                                   cwd=ROOT, capture_output=True, timeout=5)
        self.assertNotEqual(0, duplicate.returncode)
        self.assertEqual(self.worker.pid, self.status()["worker_pid"])

    def test_production_client_starts_empty_detached_worker_and_reconnects(self):
        state = self.root / "empty production worker"
        pid = None
        try:
            results = []
            for _ in range(2):
                result = subprocess.run([sys.executable, "-m", "translation_flow.queue_cli", "--state-dir", str(state)],
                                        input='{"action":"status"}', cwd=ROOT, capture_output=True,
                                        text=True, encoding="utf-8", timeout=10)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                reply = json.loads(result.stdout)
                self.assertTrue(reply["ok"])
                self.assertEqual([], reply["queue"]["items"])
                pid = reply["queue"]["worker_pid"]
                results.append(pid)
            self.assertEqual(results[0], results[1])
        finally:
            if pid:
                rpc(state, {"action": "shutdown"})
                self.wait_for(lambda: process_stamp(pid) is None)

    def test_production_worker_reuses_formal_srt_without_api_key(self):
        from tests import test_srt_desktop as desktop_fixture
        source_root = self.root / "cached subtitle"
        source_root.mkdir()
        helper = desktop_fixture.SrtDesktopTests()
        path, _ = helper.request(source_root, "deepseek")
        status, _, provider = helper.call(path)  # Fake provider only; no HTTP.
        self.assertEqual(0, status)
        state = self.root / "production cached queue"
        pid = None
        try:
            payload = {"action": "enqueue", "authorized": True, "items": [{"request_path": str(path)}]}
            client = subprocess.run([sys.executable, "-m", "translation_flow.queue_cli", "--state-dir", str(state)],
                                    input=json.dumps(payload), cwd=ROOT, capture_output=True, text=True,
                                    encoding="utf-8", timeout=10)
            self.assertEqual(0, client.returncode, client.stdout + client.stderr)
            pid = json.loads(client.stdout)["queue"]["worker_pid"]
            def finished():
                snapshot = rpc(state, {"action": "status"})["queue"]
                return snapshot if snapshot["items"][0]["status"] in {"completed", "failed"} else None
            snapshot = self.wait_for(finished)
            self.assertEqual("completed", snapshot["items"][0]["status"], snapshot)
            self.assertNotIn("SUBTITLE_API_KEY", (state / "queue.json").read_text(encoding="utf-8"))
            events = [json.loads(line) for line in (path.parent / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertTrue(events[-1]["reused"])
        finally:
            if pid:
                rpc(state, {"action": "stop"})
                self.wait_for(lambda: not any(r["status"] in {"starting", "running", "stopping"}
                                             for r in rpc(state, {"action": "status"})["queue"]["items"]))
                rpc(state, {"action": "shutdown"})
                self.wait_for(lambda: process_stamp(pid) is None)

    def test_worker_crash_reattaches_existing_child_without_launching_pending(self):
        a, b = make_request(self.root, "a"), make_request(self.root, "b")
        rpc(self.state, {"action": "enqueue", "authorized": True,
                         "items": [{"request_path": str(p)} for p in (a, b)]})
        self.wait_for(lambda: self.status()["items"][0]["progress"] > 0)
        original_pid = self.status()["items"][0]["child_pid"]
        self.worker.kill()
        self.worker.wait(timeout=4)
        self.worker = self.start_worker()
        self.assertEqual(original_pid, self.status()["items"][0]["child_pid"])
        self.wait_for(lambda: self.status()["items"][0]["status"] == "completed")
        self.assertEqual("paused", self.status()["items"][1]["status"])
        self.assertFalse((b.parent / "events.jsonl").exists())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell bridge")
    def test_powershell_bridge_can_reconnect_and_preserves_chinese_paths(self):
        self.check_powershell_bridge_status()

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell bridge")
    def test_powershell_bridge_accepts_utf8_console_input_preamble(self):
        # The formal .cmd uses chcp 65001. Framework's redirected stdin writer
        # then emits a BOM, even when the bridge writes through BaseStream.
        self.check_powershell_bridge_status(utf8_console=True)

    def check_powershell_bridge_status(self, *, utf8_console=False):
        script = self.root / "bridge-test.ps1"
        script.write_text(
            "$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)\n"
            + ("[Console]::InputEncoding=New-Object System.Text.UTF8Encoding($true)\n" if utf8_console else "")
            + f". '{ROOT / 'src/desktop/TranslationFlowQueueBridge.ps1'}'\n"
            f"try {{ $q=Invoke-TranslationFlowQueue -PythonPath '{sys.executable}' -WorkingDirectory '{ROOT}' "
            f"-StateDirectory '{self.state}' -Payload @{{action='status'}}\n"
            "} catch { [Console]::Error.WriteLine($_.ScriptStackTrace); throw }\n"
            "$q | ConvertTo-Json -Depth 10 -Compress", encoding="utf-8-sig")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                                env={key.upper(): value for key, value in os.environ.items()})
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(self.worker.pid, json.loads(result.stdout)["worker_pid"])


if __name__ == "__main__":
    unittest.main()
