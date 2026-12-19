"""Persistent sequential queue for the existing subtitle and remux entry points.

The queue owns scheduling only. Requests, checkpoints and technical reports stay
owned by their existing backends. Credentials never enter queue state.
"""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from .process_tree import launch_request

ROOT = Path(__file__).resolve().parents[2]
MODULES = {
    "translation": ("translation_flow.cli", ".translation-flow", "job.result.json"),
    "srt_translation": ("translation_flow.srt_desktop", ".srt-translation", "job.result.json"),
    "media_repackage": ("media_planning.cli", ".media-repackage", "technical-validation.report.json"),
    "translation_picture_final": ("full_workflow.cli", ".full-workflow", "workflow.result.json"),
    "picture_only": ("full_workflow.picture_cli", ".picture-workflow", "job.result.json"),
    "super_resolution": ("video_enhancement.cli", ".super-resolution", "job.result.json"),
    "translation_super_resolution": ("full_workflow.cli", ".full-workflow", "workflow.result.json"),
}
ACTIVE = {"starting", "running", "stopping"}
# Only explicit shared failures may defer other jobs. Never classify a movie
# by matching text from a tool log or provider response.
BLOCKERS = {
    "CodexLoginRequired": ("service", "等待重新登录 ChatGPT"),
    "ProviderAuthenticationError": ("service", "等待更新翻译服务密钥"),
    "CodexQuotaExceeded": ("service", "等待 Codex 额度恢复"),
    "ProviderQuotaExceeded": ("service", "等待翻译服务额度恢复"),
    "JasnaSetupError": ("jasna", "等待修复 Jasna 程序或配套引擎"),
    "GpuMemoryError": ("picture_gpu", "等待释放画面处理所需的显存"),
    "DISK_FULL": ("disk", "等待清理目标盘空间"),
}


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class FileLease:
    """OS lease: prevent two reopened windows/workers from launching one job twice."""
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a+b")
        try:
            self.handle.seek(0, 2)
            if self.handle.tell() == 0:
                self.handle.write(b"0")
                self.handle.flush()
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            self.handle.close()
            raise

    def close(self):
        self.handle.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def process_stamp(pid: int) -> str | None:
    """Creation identity, so an unrelated process reusing a PID is never adopted."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            values = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
                raise OSError("无法核对后台任务进程身份")
            return str((values[0].dwHighDateTime << 32) | values[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def request_info(path: str | Path) -> dict:
    path = Path(path).resolve()
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("任务请求必须是 JSON 对象")
    mode = raw.get("workflow_mode", "translation")
    if mode not in MODULES:
        raise ValueError("不支持的任务类型")
    public = {"schema_version", "workflow_mode", "job_id", "output_dir"}
    public |= ({"source_media", "output_target"} if mode == "media_repackage" else
               {"input_video", "output_target", "gates"} if mode == "picture_only" else
               {"input_video", "output_target", "super_resolution", "preview_start_seconds"} if mode == "super_resolution" else
               {"input_srt" if mode == "srt_translation" else "input_video", "profile_id", "prompt", "provider", "consent", "delivery"})
    if mode in {"translation_picture_final", "translation_super_resolution"}:
        public.add("gates")
    if mode == "translation_super_resolution":
        public.add("super_resolution")
    if mode in {"translation", "translation_picture_final", "translation_super_resolution"}:
        public.update({"asr_a_model", "asr_mode"})
    if set(raw) - public:
        raise ValueError("任务请求含未知字段；密钥只能通过本次进程传递")
    if mode == "super_resolution":
        from video_enhancement.jobs import SRRequest
        request = SRRequest.from_mapping(raw)
        source, provider = request.input_video, ""
    elif mode == "picture_only":
        from full_workflow.picture import PictureRequest
        request = PictureRequest.from_mapping(raw)
        source, provider = request.input_video, ""
    elif mode == "media_repackage":
        from media_planning.contracts import MediaRepackageRequest
        request = MediaRepackageRequest.from_mapping(raw)
        source = request.source_media
        provider = ""
    else:
        for key, allowed in {
            "provider": {"id", "host", "model", "endpoint_profile", "max_output_tokens"},
            "consent": {"current_run", "subtitle_text_only", "audio_video_local", "provider"},
            "delivery": {"additional_mp4"},
        }.items():
            value = raw.get(key, {})
            if not isinstance(value, dict) or set(value) - allowed:
                raise ValueError("任务配置含未知字段；请使用正式请求")
        if mode == "srt_translation":
            from .srt_desktop import load_request
            request = load_request(path)
        elif mode in {"translation_picture_final", "translation_super_resolution"}:
            from full_workflow.contracts import FullWorkflowRequest
            gate = raw.get("gates", {})
            if not isinstance(gate, dict) or set(gate) - {"picture_and_mux_30m_human_accepted"}:
                raise ValueError("无效的路线验收配置")
            request = FullWorkflowRequest.from_mapping(raw).translation
        else:
            from .contracts import JobRequest
            request = JobRequest.from_mapping(raw)
        source = request.input_video
        provider = request.provider.id
    module, directory, result = MODULES[mode]
    job_root = request.output_dir / directory / request.job_id
    if path != job_root / "request.json":
        raise ValueError("请使用输出目录下的正式 request.json")
    fingerprint = hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    queue_id = hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()[:24]
    return dict(id=queue_id, job_id=request.job_id, mode=mode, module=module,
                request_path=str(path), request_digest=fingerprint, source=str(source),
                provider=provider, result_path=str(job_root / result))


class TaskQueue:
    def __init__(self, state_dir: Path, *, launcher=None, notifier=None):
        self.state_dir = Path(state_dir).resolve()
        self.path = self.state_dir / "queue.json"
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.closed = False
        self.credentials: dict[str, str] = {}
        # Scope tuples may contain credentials. Keep them out of snapshots and disk.
        self._holds: dict[tuple, str] = {}
        self.processes: dict[str, Any] = {}
        self.launcher = launcher or self._launch
        from .notifications import notify_terminal
        self.notifier = notifier or (notify_terminal if launcher is None else lambda status: False)
        self.state = {"schema_version": 1, "paused": False, "items": []}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state.get("schema_version") != 1 or not isinstance(self.state.get("items"), list):
                raise ValueError("队列记录无法识别，请保留现场")
            # A fresh worker has no previous in-memory credentials or consent.
            self.state["paused"] = True
            for row in self.state["items"]:
                if row["status"] in ACTIVE:
                    stamp = process_stamp(row.get("child_pid", 0))
                    if not stamp or stamp != row.get("child_stamp"):
                        self._finish(row, None)
                elif row["status"] == "queued":
                    row.update(status="paused", message="后台已重启；确认原设置后继续")
        self._save()

    def _save(self):
        write_json(self.path, self.state)

    def snapshot(self):
        with self.lock:
            result = {**copy.deepcopy(self.state), "worker_pid": os.getpid(), "state_dir": str(self.state_dir),
                      "project_root": str(ROOT), "python_path": sys.executable}
            for row in result["items"]:
                if row.get("first_failure") or row["status"] in {"failed", "interrupted", "blocked"}:
                    seq = row.get("first_failure_seq") or row.get("last_seq") or 0
                    row["failure_id"] = f"{row['id'][:8]}-{seq}"
                row["has_session_key"] = bool(self.credentials.get(row["id"])) and (
                    "ProviderAuthenticationError" not in row.get("blocked_by", ()))
            return result

    def _public_text(self, value):
        text = str(value)
        for key in self.credentials.values():
            if key:
                text = text.replace(key, "[已隐藏]")
        return text[:1600]

    def _row(self, queue_id):
        for row in self.state["items"]:
            if row["id"] == queue_id:
                return row
        raise ValueError("没有找到所选队列任务")

    def _scope(self, row, kind):
        if kind == "disk":
            return (kind, Path(row["result_path"]).anchor.casefold())
        if kind == "service" and row["provider"]:
            key = self.credentials.get(row["id"], "")
            if row["provider"] == "codex" or key:
                return (kind, row["provider"], key)
        if row["mode"] in {"picture_only", "translation_picture_final"}:
            if kind == "picture_gpu":
                return (kind,)
            if kind == "jasna":
                from .runtime import jasna_path, tool_root
                path = jasna_path(row.get("jasna_path"), tools=tool_root(row.get("tool_root")))
                return (kind, os.path.normcase(str(path)))
        return None

    @staticmethod
    def _block(row, codes):
        labels = [BLOCKERS[code][1] for code in codes]
        if "DISK_FULL" in codes:
            labels.append(Path(row["result_path"]).anchor)
        row.update(status="blocked", blocked_by=codes, message=" · ".join(labels),
                   recovery_hint="修正后选择此项继续，原流程会复核已有成果。")
        if not row.get("error_code"):
            row["error_code"] = codes[0]

    def _check_holds(self, row):
        if row["status"] != "queued" or not self._holds:
            return
        codes = []
        for kind in {scope[0] for scope in self._holds}:
            code = self._holds.get(self._scope(row, kind))
            if not code:
                continue
            if kind == "service" and row["mode"] == "translation_picture_final":
                # The formal runner either verifies this report or fails closed.
                # A local remux must not wait for a fresh translation call.
                result = Path(row["request_path"]).parents[2] / ".translation-flow" / row["job_id"] / "job.result.json"
                if result.is_file():
                    continue
            codes.append(code)
        if codes:
            self._block(row, sorted(codes))

    def _record_blockers(self, row):
        codes = list(dict.fromkeys(code for code in (
            *row.get("branch_errors", []), row.get("error_code")) if code in BLOCKERS))
        if not codes:
            return
        self._block(row, codes)
        for code in codes:
            scope = self._scope(row, BLOCKERS[code][0])
            if scope is not None:
                self._holds[scope] = code
        for pending in self.state["items"]:
            self._check_holds(pending)

    def command(self, payload: dict):
        with self.lock:
            action = payload.get("action", "status")
            if action == "enqueue":
                items = payload.get("items")
                if not isinstance(items, list) or not items:
                    raise ValueError("请至少选择一个任务")
                prepared = []
                skipped = []
                seen = set()
                for item in items:
                    try:
                        info = request_info(item["request_path"])
                    except (OSError, ValueError) as exc:
                        skipped.append({"request_path": str(item["request_path"]),
                                        "message": self._public_text(exc)})
                        continue
                    if info["id"] in seen:
                        continue
                    seen.add(info["id"])
                    if info["provider"] and payload.get("authorized") is not True:
                        raise ValueError("请确认本批任务的字幕外发范围与翻译服务")
                    key = item.get("api_key", "")
                    if not isinstance(key, str):
                        raise ValueError("API Key 必须是文本")
                    tool_root = item.get("tool_root", "")
                    if not isinstance(tool_root, str):
                        raise ValueError("工具目录必须是文本")
                    existing = next((r for r in self.state["items"] if r["id"] == info["id"]), None)
                    if existing and existing["request_digest"] != info["request_digest"]:
                        raise ValueError("原请求已改变；请另建正式任务，不要覆盖恢复设置")
                    for name in ("python_path", "jasna_path"):
                        if name in item:
                            if not isinstance(item[name], str):
                                raise ValueError("运行工具路径必须是文本")
                            info[name] = item[name]
                    prepared.append((info, key, tool_root, existing))
                self.state["submission"] = {
                    "added": [info["id"] for info, _, _, existing in prepared if not existing],
                    "existing": [info["id"] for info, _, _, existing in prepared if existing],
                    "skipped": skipped,
                    "message": f"已加入 {sum(not existing for _, _, _, existing in prepared)} 个任务；{len(skipped)} 个输入需要重新选择",
                }
                if not prepared:
                    self._save()
                    raise ValueError(skipped[0]["message"])
                for info, key, tool_root, existing in prepared:
                    if existing:
                        continue  # Repeated clicks never restart a task.
                    paused = self.state["paused"]
                    info.update(status="paused" if paused else "queued",
                                message="队列已暂停；确认后继续" if paused else "等待处理", tool_root=tool_root,
                                progress=0, stage="", event_offset=0, last_seq=0)
                    self.state["items"].append(info)
                    self.credentials[info["id"]] = key if info["provider"] not in {"", "codex"} else ""
                    self._check_holds(info)
            elif action == "resume":
                ids = payload.get("ids", [])
                if not isinstance(ids, list) or not ids:
                    raise ValueError("请选择需要继续的任务")
                selected = [self._row(qid) for qid in dict.fromkeys(ids)]
                for row in selected:
                    if row["status"] in ACTIVE or row["status"] == "completed":
                        raise ValueError("运行中或已完成的任务无需重新启动")
                    if row["provider"] and payload.get("authorized") is not True:
                        raise ValueError("请重新确认所选任务的字幕外发范围")
                    if request_info(row["request_path"])["request_digest"] != row["request_digest"]:
                        raise ValueError("原请求已改变，不能继续使用原任务身份")
                keys = payload.get("credentials", {})
                if not isinstance(keys, dict) or any(not isinstance(v, str) for v in keys.values()):
                    raise ValueError("本次密钥配置无效")
                if any("ProviderAuthenticationError" in row.get("blocked_by", ()) and
                       not keys.get(row["id"], "").strip() for row in selected):
                    raise ValueError("原 API Key 已被服务拒绝，请重新填写后继续。")
                runtime = payload.get("runtime", {})
                if (not isinstance(runtime, dict)
                        or set(runtime) - {"python_path", "tool_root", "jasna_path"}
                        or any(not isinstance(value, str) for value in runtime.values())):
                    raise ValueError("运行工具配置无效；只接受 Python、工具目录和 Jasna 路径")
                if self.state["paused"]:
                    # Older workers could leave globally paused rows as queued.
                    # Resuming selected tasks must not release any other rows.
                    for row in self.state["items"]:
                        if row["status"] == "queued":
                            row.update(status="paused", message="队列已暂停；确认后继续")
                for row in selected:
                    old_scopes = {self._scope(row, BLOCKERS[code][0]): code
                                  for code in row.pop("blocked_by", []) if code in BLOCKERS}
                    if row["provider"] not in {"", "codex"}:
                        self.credentials[row["id"]] = keys.get(row["id"]) or self.credentials.get(row["id"], "")
                    # Runtime locations are not media/cache identity. Apply the
                    # corrected settings only after the whole resume is valid.
                    row.update(runtime)
                    # Explicit confirmation releases only the selected jobs. A
                    # new key or tool path does not unblock an old one.
                    for scope, code in old_scopes.items():
                        if scope is not None and scope == self._scope(row, BLOCKERS[code][0]):
                            self._holds.pop(scope, None)
                    row.update(status="queued", message="等待从检查点继续", auto_restarts=0, restart_reason="")
                    self._check_holds(row)
                self.state["paused"] = False
            elif action in {"stop", "pause"}:
                queue_id = payload.get("id")
                selected = [self._row(queue_id)] if queue_id else self.state["items"]
                if not queue_id:
                    self.state["paused"] = True
                for row in selected:
                    if row["status"] == "queued":
                        row.update(status="paused", message="已保留待执行任务")
                    elif action == "stop" and row["status"] in ACTIVE:
                        row.update(status="stopping", message="正在安全停止；已完成部分会保留")
                        self._signal_stop(row)
            elif action != "status":
                raise ValueError("不支持的队列操作")
            if action != "status":
                self._save()
                self.wake.set()
            return self.snapshot()

    def _signal_stop(self, row):
        (Path(row["request_path"]).parent / "cancel.requested").write_text("stop", encoding="utf-8")

    def _launch(self, row, key):
        env = dict(os.environ)
        env.pop("SUBTITLE_API_KEY", None)
        if key:
            env["SUBTITLE_API_KEY"] = key
        env["PYTHONIOENCODING"] = "utf-8"
        if "jasna_path" in row:
            env.pop("TRANSLATION_FLOW_JASNA", None)
            if row["jasna_path"]:
                env["TRANSLATION_FLOW_JASNA"] = row["jasna_path"]
        args = [row.get("python_path") or sys.executable, "-m", "translation_flow.queue_cli", "--run-request", row["request_path"],
                "--request-digest", row["request_digest"]]
        if row["tool_root"]:
            args += ["--tool-root", row["tool_root"]]
        return launch_request(args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _update_stage(self, row, item):
        kind, stage = item["event"], item.get("stage")
        if not isinstance(stage, str):
            return
        work = row.setdefault("work_progress", {})
        row["stage"] = stage
        at = item.get("timestamp_utc", "")
        lane = None
        if stage in {"picture_workflow", "super_resolution"}:
            lane = work.setdefault(stage, {"phase": "preparing"})
            frames = item.get("processed_frames")
            if stage == "super_resolution" and type(frames) is int:
                lane.update(processed_frames=frames, phase="frames")
        elif stage in {"translation_flow", "asr_a", "asr_c", "fusion", "asr_fusion", "source_review",
                       "context", "translate_initial", "translation", "polish", "kana_repair",
                       "subtitle_validation", "packaging", "mkv_packaging", "technical_validation"}:
            lane = work.get("translation_flow")
            # A terminal branch error should not erase its last saved batch.
            if not lane or (stage != lane.get("stage") and kind != "stage_failed"):
                lane = work["translation_flow"] = {"stage": stage, "phase": "running"}

        done, total = item.get("completed_units"), item.get("total_units")
        if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
            unit = item.get("unit")
            if unit == "segments":
                counter = work.setdefault(stage, {})
                counter.update(completed_units=done, total_units=total, unit=unit,
                               phase=item.get("phase", "segments"), last_progress_utc=at)
                counter.pop("processed_frames", None)
                frames = item.get("processed_frames")
                if stage == "picture_workflow" and done < total and type(frames) is int and frames > 0:
                    counter["processed_frames"] = frames
            elif ((unit == "cues" and stage in {"translate_initial", "polish"})
                  or (unit == "seconds" and stage == "asr_c")):
                lane.update(completed_units=done, total_units=total, unit=unit)
        if lane is not None:
            if kind == "stage_failed":
                lane["phase"] = "failed"
                reason = item.get("detail") or item.get("message") or item.get("error_code")
                lane.setdefault("failure", self._public_text(reason or "未收到具体原因，请查看任务记录"))
            else:
                lane["last_progress_utc"] = at
            if kind == "stage_failed" or (kind == "stage_completed" and stage in {
                    "translation_flow", "picture_workflow", "super_resolution"}):
                picture = stage in {"picture_workflow", "super_resolution"}
                row["retry_waits"] = {
                    k: v for k, v in row.get("retry_waits", {}).items()
                    if (v.get("stage") in {"picture_workflow", "super_resolution"}) != picture
                }
        if kind in {"stage_completed", "stage_failed"} and stage in work:
            work[stage]["phase"] = kind.removeprefix("stage_")

    def _update_wait(self, row, item):
        ident = str(item.get("retry_id", ""))
        waits = row.setdefault("retry_waits", {})
        if item.get("state") != "waiting":
            waits.pop(ident, None)
            return
        wait = waits[ident] = {k: item[k] for k in (
            "stage", "reason", "attempt", "max_attempts", "delay_seconds", "timestamp_utc") if k in item}
        if item.get("step"):
            wait["step"] = self._public_text(item["step"])
        if item.get("stage") == "picture_workflow":
            row.get("work_progress", {}).get("picture_workflow", {}).pop("processed_frames", None)

    def _read_events(self, row):
        path = Path(row["request_path"]).parent / "events.jsonl"
        if not path.exists():
            return False
        changed = False
        with path.open("rb") as handle:
            handle.seek(row.get("event_offset", 0))
            for _ in range(1000):
                line = handle.readline(1024 * 1024)
                if not line or not line.endswith(b"\n"):
                    break
                row["event_offset"] = handle.tell()
                try:
                    item = json.loads(line)
                    if item.get("job_id") != row["job_id"] or not isinstance(item.get("seq"), int):
                        continue
                    if item["seq"] <= row.get("last_seq", 0):
                        continue
                    row["last_seq"] = item["seq"]
                    row["last_event"] = item.get("event", "")
                    kind = item.get("event")
                    if kind == "job_started":
                        row.update(job_started=True, work_progress={}, retry_waits={})
                    if kind == "stage_failed":
                        if item.get("error_code") in BLOCKERS:
                            row.setdefault("branch_errors", []).append(item["error_code"])
                        if not row.get("first_failure"):
                            row["first_failure_seq"] = item["seq"]
                            row["first_failure"] = self._public_text(
                                item.get("detail") or item.get("message") or item.get("error_code") or "分支未完成")
                    # Picture updates cannot prove that a simultaneous remote request has returned.
                    if kind in {"stage_started", "stage_progress", "provider_retry"} and item.get("stage") in {
                            "preflight", "source_review", "translation", "context", "translate_initial",
                            "polish", "kana_repair"}:
                        row["remote_pending"] = True
                    if ((kind == "stage_completed" and item.get("stage") in {"preflight", "translation_flow", "translation"})
                            or (kind == "artifact_ready" and item.get("kind") == "zh_srt")):
                        row["remote_pending"] = False
                    if kind in {"provider_retry", "resource_retry"}:
                        self._update_wait(row, item)
                        changed = True
                        continue
                    if kind in {"job_started", "stage_started", "stage_progress", "stage_completed"}:
                        row["last_progress_utc"] = item.get("timestamp_utc", "")
                    if kind in {"stage_started", "stage_progress", "stage_completed", "stage_failed"}:
                        self._update_stage(row, item)
                    if isinstance(item.get("overall_percent"), (int, float)):
                        # Match the open window even when the first segment reports 0 completed.
                        # Each new attempt resets progress in tick().
                        row["progress"] = min(100, max(row.get("progress", 0), item["overall_percent"]))
                    if item.get("event") in {"job_completed", "job_failed", "job_cancelled"}:
                        row["terminal_event"] = item["event"]
                        row["retry_waits"] = {}
                        if item["event"] != "job_completed":
                            detail = self._public_text(item.get("message", ""))
                            if kind == "job_failed":
                                for lane in row.get("work_progress", {}).values():
                                    failure = lane.get("failure")
                                    if failure and failure not in detail:
                                        detail = f"{failure}\n{detail}".strip()
                            row["detail"] = detail
                            row["error_code"] = self._public_text(item.get("error_code", ""))
                            row["recovery_hint"] = self._public_text(item.get("recovery_hint", ""))
                    elif item.get("event") == "warning":
                        row["warning_count"] = row.get("warning_count", 0) + 1
                        row["last_warning"] = self._public_text(item.get("message", ""))
                    changed = True
                except (ValueError, TypeError, AttributeError):
                    continue
        return changed

    def _success_outputs(self, row):
        report = json.loads(Path(row["result_path"]).read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError("完成报告格式不完整，已保留文件")
        if row["mode"] == "media_repackage":
            if report.get("status") != "technical_checks_passed":
                raise ValueError("封装报告尚未通过")
            outputs = {"final_media": report["output"]["path"], "technical_report": row["result_path"]}
        else:
            technical = report.get("technical_validation")
            if not isinstance(technical, dict) or technical.get("status") != "passed":
                raise ValueError("技术检查尚未通过")
            outputs = report.get("outputs")
        if not isinstance(outputs, dict) or not outputs:
            raise ValueError("完成报告缺少实际产物")
        for value in outputs.values():
            if not isinstance(value, str) or not Path(value).is_file() or not Path(value).stat().st_size:
                raise ValueError("完成报告中的产物缺失或为空")
        return outputs

    @staticmethod
    def _retry_locked_task(row):
        # Only task-local files may be skipped. The queue itself must remain writable.
        row["locked_polls"] = row.get("locked_polls", 0) + 1
        if row["locked_polls"] <= 5:
            row["message"] = "任务文件暂时被占用，正在自动重试"
            return True
        row.pop("locked_polls")
        row.update(status="failed", error_code="PermissionError", message="无法读取任务记录",
                   detail=f"文件被占用或无权读取，请检查 {Path(row['request_path']).parent}",
                   recovery_hint="解除文件占用或修复目录权限后，继续原任务。其他任务会继续。")
        return False

    def _recover_exit(self, row, code):
        """Only replay a crashed local step in the live, authorized worker."""
        root = Path(row["request_path"]).parent
        if row["status"] == "stopping" or (root / "cancel.requested").exists():
            row.update(status="stopped", message="已停止并保留进度，可继续原任务")
            return
        recognition = row.get("error_code") == "AsrProcessError"
        if recognition:
            reason = row.get("detail") or "识别程序异常退出"
        else:
            reason = f"后台进程异常退出（退出码 {code}）" if code is not None else "后台进程异常退出（退出码未知）"
        hint = "请查看最后的任务记录，确认后可继续原任务。"
        repeated = row.get("auto_restarts", 0)
        if repeated:
            reason += "，已自动重启 1 次仍未完成"
        if row.get("first_failure") and row["first_failure"] not in reason and not recognition:
            reason += "。" + row["first_failure"]
        if row.get("remote_pending"):
            reason += "。翻译请求可能已计费，未自动重发"
            hint = "请核对服务用量后继续，未保存的批次可能需要重新发送。"
        elif (not repeated and (not row.get("first_failure") or recognition)
              and code and row.get("job_started") and not self.state["paused"]):
            process = self.processes.get(row["id"])
            if getattr(process, "tree_exited", False):
                row.update(status="queued", auto_restarts=1, restart_reason=reason,
                           message="后台已退出，正在从检查点自动重启")
                self.processes.pop(row["id"])
                return
            reason += "。未能确认原任务的辅助进程均已退出"
            hint = "请确认原任务已停止写入，再继续原任务。"
        row.update(status="interrupted" if code is None else "failed",
                   message="任务未完成，已保留进度", detail=reason + "。",
                   error_code="AsrProcessError" if recognition else "BACKEND_EXIT",
                   recovery_hint=hint)

    def _finish(self, row, code):
        try:
            # The child has exited. Drain its remaining events before checking the report.
            while self._read_events(row):
                pass
            terminal = row.get("terminal_event")
            if terminal == "job_completed" and code in {0, None}:
                row["outputs"] = self._success_outputs(row)
                row.update(status="completed", progress=100, message="处理完成；请检查实际产物")
                if row.get("warning_count"):
                    row["message"] = "处理完成，有提示可查看；成品已保留"
            elif terminal == "job_cancelled" and code in {2, None}:
                row.update(status="stopped", message="已停止并保留进度，可继续原任务")
            elif code == errno.ENOSPC:
                row.update(status="failed", error_code="DISK_FULL", message="磁盘空间不足",
                           detail=f"磁盘空间不足，请检查任务目录 {Path(row['request_path']).parent}")
            elif terminal is None or (terminal == "job_failed" and row.get("error_code") == "AsrProcessError"):
                self._recover_exit(row, code)
                if row["status"] == "queued":
                    return
            else:
                row.update(status="interrupted" if code is None else "failed",
                           message="任务未完成，现场已保留，可查看正式记录后重试")
        except PermissionError:
            if self._retry_locked_task(row):
                if code is None:  # Restart reconciliation can defer to the next worker tick.
                    return
                raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row.update(status="failed", message="完成报告或产物不完整；请查看任务记录")
            row.update(detail=self._public_text(exc), error_code=type(exc).__name__,
                       recovery_hint="确认输出文件仍在原位置，再点击重试；已有检查点会由原流程核对后复用")
        row.pop("locked_polls", None)
        row["finished_at"] = time.time()
        row["retry_waits"] = {}
        row["exit_code"] = code
        if row["status"] == "completed":
            self.credentials.pop(row["id"], None)
        elif row["status"] in {"failed", "interrupted"}:
            self._record_blockers(row)
        self.processes.pop(row["id"], None)
        # Only a real transition, not historical list refresh. Best-effort and keyless.
        try:
            self.notifier("failed" if row["status"] == "blocked" else row["status"])
        except Exception:
            pass

    def tick(self):
        with self.lock:
            active = [r for r in self.state["items"] if r["status"] in ACTIVE]
            changed = bool(self.state.get("error"))
            for row in active:
                if row["status"] == "stopping":
                    # Backends clear the previous run's marker during startup.
                    self._signal_stop(row)
                process = self.processes.get(row["id"])
                if process is not None:
                    code = process.poll()
                    alive = code is None
                else:
                    stamp = process_stamp(row.get("child_pid", 0))
                    alive = bool(stamp and stamp == row.get("child_stamp"))
                    code = None
                if alive:
                    changed |= self._read_events(row)
                else:
                    self._finish(row, code)
                    changed = True
            if not any(r["status"] in ACTIVE for r in self.state["items"]) and not self.state["paused"]:
                row = next((r for r in self.state["items"] if r["status"] == "queued"), None)
                if row:
                    launching = False
                    try:
                        if request_info(row["request_path"])["request_digest"] != row["request_digest"]:
                            raise ValueError("排队后的任务设置已改变，请重新选择文件和设置再加入")
                        path = Path(row["request_path"]).parent / "events.jsonl"
                        now = time.time()
                        first_start = row.get("first_started_at") or row.get("started_at") or now
                        row.pop("finished_at", None)
                        row.pop("exit_code", None)
                        row.update(status="starting", message="正在启动", started_at=now,
                                   first_started_at=first_start,
                                   attempt_after_seq=max(row.get("attempt_after_seq", 0), row.get("last_seq", 0)),
                                   event_offset=path.stat().st_size if path.exists() else 0,
                                   last_seq=0, terminal_event=None, outputs={}, child_pid=0, child_stamp=None,
                                   first_failure="", first_failure_seq=0, remote_pending=False, job_started=False,
                                   detail="", error_code="", branch_errors=[], recovery_hint="", warning_count=0, last_warning="",
                                   work_progress={}, retry_waits={}, last_progress_utc="", stage="", progress=0)
                        row.pop("locked_polls", None)
                        self._save()
                        launching = True
                        process = self.launcher(row, self.credentials.get(row["id"], ""))
                        self.processes[row["id"]] = process
                        label = "后台已自动重启 1 次，正在核对原进度" if row.get("auto_restarts") else "正在处理"
                        row.update(status="running", child_pid=process.pid, message=label)
                        try:
                            row["child_stamp"] = process_stamp(process.pid)
                        except OSError:
                            pass  # This worker still owns and polls the Popen handle.
                    except Exception as exc:
                        if isinstance(exc, OSError) and not launching and row["status"] == "starting":
                            # ENOSPC on queue.json must not consume a pending job.
                            row.update(status="queued", message="队列记录暂时写入失败，等待恢复")
                            raise
                        if isinstance(exc, PermissionError) and not launching:
                            if self._retry_locked_task(row):
                                raise
                        else:
                            row.update(status="failed", message="无法启动；请核对原请求、工具路径和任务记录")
                            row.update(detail=self._public_text(exc), error_code=type(exc).__name__,
                                       recovery_hint="确认文件仍在原位置、工具路径可用，再点击重试；其他任务会继续")
                    changed = True
            if changed:
                self.state.pop("error", None)
                self._save()

    def run(self):
        while not self.closed:
            interval = 0.25
            try:
                self.tick()
            except OSError:
                # Transient sharing/disk errors must not change the user's pause
                # choice. Continue the same operation once storage is available.
                with self.lock:
                    self.state["error"] = "暂时无法读写任务记录，正在自动重试；若持续出现，请检查磁盘空间和目录权限"
                interval = 1.0
            except Exception:
                # Do not launch further work after a persistence/control failure.
                with self.lock:
                    self.state["paused"] = True
                    self.state["error"] = "后台记录暂时无法更新；当前任务保留，请检查磁盘和任务记录"
            self.wake.wait(interval)
            self.wake.clear()
