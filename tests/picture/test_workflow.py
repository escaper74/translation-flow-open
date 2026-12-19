from __future__ import annotations

import errno
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from jasna_picture.runner import ExperimentError, GpuMemoryError, _run_streamed, _write_json
from translation_flow.cancellation import TranslationCancelled
from jasna_picture.workflow import (
    ACCEPTANCE_DURATION_SECONDS,
    BASICVSR_ENGINE_NAMES,
    DEFAULT_SEGMENT_SECONDS,
    PictureWorkflowConfig,
    YOLO_ENGINE_NAME,
    _load_or_create_manifest,
    _require_gate,
    _require_decoder,
    _prepare_segments,
    _prepared_segment_record,
    _process_segment,
    _process_with_recovery,
    JasnaSetupError,
    _source_video_origin,
    _validate_final,
    _validate_prepared_segments,
    _validate_processed_pair,
    build_prepare_command,
    preflight_workflow,
    required_engine_paths,
    run_picture_workflow,
    workflow_plan,
)


def _video_probe(path: str, *, codec: str = "h264", duration: float = 60.0) -> dict:
    return {
        "path": path,
        "format": {"duration": str(duration)},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": codec,
                "width": 1920,
                "height": 1080,
                "pix_fmt": "yuv420p",
                "avg_frame_rate": "30000/1001",
                "r_frame_rate": "30000/1001",
            }
        ],
    }


class WorkflowTests(unittest.TestCase):
    def test_only_one_input_probe_per_segment_per_run_and_output_rechecked_on_resume(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw), scope="full")
            config.source.write_bytes(b"source")
            inputs = [config.inputs_dir / f"segment_{i:04d}.mkv" for i in range(2)]
            probes = []
            processed = []
            frame_samples = []

            def probe(_tool, path):
                probes.append(path)
                return _video_probe(str(path), codec="h264" if path in inputs else "hevc",
                                    duration=10 if path in inputs or path.parent == config.restored_dir else 20)

            def run(command, log_path, **kwargs):
                if log_path.stem == "prepare":
                    for path in inputs:
                        path.write_bytes(b"input")
                elif "--output" in command:
                    kwargs["timing"]["first_progress_seconds"] = 0.25
                    kwargs["on_frame"](48)
                    processed.append(Path(command[command.index("--input") + 1]))
                    Path(command[command.index("--output") + 1]).write_bytes(b"processed")
                    log_path.write_text("Using VALI NVDEC decoder\n", encoding="utf-8")
                else:
                    Path(command[-1]).write_bytes(b"stitched")
                return 1.0

            with (
                patch("jasna_picture.workflow.preflight_workflow", return_value={"source_duration_seconds": 20}),
                patch("jasna_picture.workflow._gpu_utilization_percent", return_value=None),
                patch("jasna_picture.workflow._source_video_origin", return_value={"source_origin_seconds": 0}),
                patch("jasna_picture.workflow._run_streamed", side_effect=run),
                patch("jasna_picture.workflow._probe", side_effect=probe),
                patch("jasna_picture.workflow._decode_spots", return_value=[]),
            ):
                for resume in (False, True):
                    probes.clear()
                    frame_samples.clear()
                    report = run_picture_workflow(config, confirm_gpu_ready=True,
                                                  on_frame_progress=lambda *sample: frame_samples.append(sample))
                    self.assertEqual([] if resume else [(0, 2, 48), (1, 2, 48)], frame_samples)
                    self.assertEqual(probes[:2], inputs)
                    self.assertEqual([probes.count(p) for p in inputs], [1, 1])
                    self.assertEqual(2, sum(p.parent == config.restored_dir for p in probes))
                    self.assertEqual(5, len(probes))  # inputs, outputs and assembled video
                    self.assertEqual(processed, inputs)
                    self.assertEqual([s["reused"] for s in report["segments"]], [resume, resume])
                    timings = json.loads(config.final_report_path.read_text(encoding="utf-8"))["run_timing"]
                    self.assertEqual(0 if resume else 2, timings["processed_segments"])
                    self.assertEqual(2 if resume else 0, timings["reused_segments"])
                    self.assertEqual(0 if resume else 2, timings["jasna_seconds"])
                    self.assertEqual(0 if resume else .5, timings["jasna_first_progress_seconds"])
                    self.assertEqual(0 if resume else 1, timings["concat_seconds"])
                    self.assertEqual(0 if resume else 1, timings["extract_seconds"])

    def test_reaped_process_restarts_only_failed_segment_and_reuses_it_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"source")
            config.inputs_dir.mkdir(parents=True)
            source = config.inputs_dir / "segment_0000.mkv"
            source.write_bytes(b"unchanged")
            def probe(tool, path):
                return _video_probe(str(path), codec="h264" if path == source else "hevc")

            def launch(tool, path, working):
                # A real process writes a partial file, exits, then succeeds.
                script = (
                    "from pathlib import Path; import sys; out = Path(sys.argv[1]); "
                    "log = out.parent/'calls'; first = not log.exists(); "
                    "log.write_text('1' if first else log.read_text()+'1'); "
                    "out.write_bytes(b'partial' if first else b'whole'); "
                    "print('Using VALI NVDEC decoder'); sys.exit(7 if first else 0)"
                )
                return [sys.executable, "-c", script, str(working)]

            with (patch("jasna_picture.workflow._probe", side_effect=probe),
                  patch("jasna_picture.workflow.build_jasna_command", side_effect=launch),
                  patch("jasna_picture.workflow.time.sleep")):
                first = _process_with_recovery(config, source, cancelled=lambda: False, mirror_output=False)
                resume = _process_with_recovery(config, source, cancelled=lambda: False, mirror_output=False)
            self.assertEqual((config.restored_dir / "calls").read_text(), "11")
            self.assertEqual(Path(first["preserved_interrupted_file"]).read_bytes(), b"partial")
            self.assertEqual(Path(first["output"]).read_bytes(), b"whole")
            self.assertTrue(resume["reused"])
            self.assertEqual(source.read_bytes(), b"unchanged")

    def test_truncated_completed_segment_is_preserved_and_only_that_segment_is_reprocessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(Path(tmp), scope="full")
            config.inputs_dir.mkdir(parents=True)
            sources = [config.inputs_dir / f"segment_{i:04d}.mkv" for i in range(2)]
            for path in sources:
                path.write_bytes(b"source")
            calls = []
            def process(cmd, log, **kwargs):
                calls.append(Path(cmd[0]))
                Path(cmd[1]).write_bytes(b"whole")
                log.write_text("Using VALI NVDEC decoder\n", encoding="utf-8")
                return 1.0
            def probe(tool, path):
                if path.read_bytes() == b"wh":
                    raise ExperimentError("truncated stream")
                return _video_probe(str(path), codec="h264" if path in sources else "hevc")
            with (patch("jasna_picture.workflow._probe", side_effect=probe),
                  patch("jasna_picture.workflow.build_jasna_command", side_effect=lambda exe, src, dst: [src, dst]),
                  patch("jasna_picture.workflow._run_streamed", side_effect=process)):
                first, second = [_process_segment(config, path) for path in sources]
                Path(second["output"]).write_bytes(b"wh")
                reused, repaired = [_process_segment(config, path) for path in sources]
            self.assertEqual(sources + [sources[1]], calls)
            self.assertTrue(reused["reused"])
            self.assertFalse(repaired["reused"])
            self.assertEqual(Path(repaired["preserved_interrupted_file"]).read_bytes(), b"wh")
            self.assertEqual(Path(first["output"]).read_bytes(), b"whole")
            self.assertEqual(Path(repaired["output"]).read_bytes(), b"whole")

    def test_failed_latest_attempt_cannot_promote_its_partial_with_an_older_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = self._config(root, scope="full")
            source = config.inputs_dir / "segment_0000.mkv"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"input")
            config.restored_dir.mkdir()
            working = config.restored_dir / "segment_0000.restored.working.mkv"
            working.write_bytes(b"looks playable")
            config.logs_dir.mkdir()
            old = config.logs_dir / "process-segment_0000.log"
            old.write_text("Using VALI NVDEC decoder\nreturn_code=0\nelapsed_seconds=12\n", encoding="utf-8")
            import os
            os.utime(old, (10, 10))
            (config.logs_dir / "process-segment_0000.attempt02.log").write_text(
                "Using VALI NVDEC decoder\nreturn_code=3\nelapsed_seconds=1\n", encoding="utf-8")
            def reprocess(command, log, **kwargs):
                working.write_bytes(b"fresh")
                log.write_text("Using VALI NVDEC decoder\n", encoding="utf-8")
                return 3.0
            with (patch("jasna_picture.workflow._probe", return_value=_video_probe("x", codec="hevc")),
                  patch("jasna_picture.workflow._run_streamed", side_effect=reprocess)):
                result = _process_segment(config, source, mirror_output=False)
            self.assertEqual(Path(result["output"]).read_bytes(), b"fresh")
            self.assertEqual(Path(result["preserved_interrupted_file"]).read_bytes(), b"looks playable")

    def test_cuda_memory_retry_is_once_after_exit_and_does_not_change_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "cuda.log"
            with self.assertRaises(GpuMemoryError):
                _run_streamed([sys.executable, "-c", "print('CUDA out of memory'); exit(1)"], log,
                              mirror_output=False, progress_stall_seconds=10)
            self.assertIn("return_code=1", log.read_text(encoding="utf-8"))
        for error, expected in [(GpuMemoryError("oom"), 2), (ExperimentError("timeout"), 1)]:
            waits = []
            with patch("jasna_picture.workflow._process_segment", side_effect=error) as process, \
                 patch("jasna_picture.workflow.time.sleep") as sleep, self.assertRaises(type(error)):
                _process_with_recovery(None, "segment", cancelled=lambda: False,
                                           on_wait=waits.append, prepared={"id": 2})
            self.assertEqual(expected, process.call_count)
            self.assertEqual(process.call_args_list[0], process.call_args_list[-1])
            self.assertEqual([15, 0] if expected == 2 else [], waits)
            self.assertEqual(15 if expected == 2 else 0, sleep.call_count)

    def test_unavailable_disk_is_not_a_process_retry(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(OSError) as caught:
            _run_streamed([sys.executable, "-c", "print('No space left on device'); exit(1)"],
                          Path(tmp) / "disk.log", mirror_output=False)
        self.assertEqual(errno.ENOSPC, caught.exception.errno)

    def test_process_recovery_is_bounded_and_the_error_mentions_the_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            def failed(*args, **kwargs):
                return _run_streamed([sys.executable, "-c", "exit(9)"],
                                     Path(tmp) / "crash.log", mirror_output=False)
            with (patch("jasna_picture.workflow._process_segment", side_effect=failed) as called,
                  patch("jasna_picture.workflow.time.sleep"),
                  self.assertRaisesRegex(ExperimentError, "第 7 段.*1 次.*退出码 9")):
                _process_with_recovery(None, "segment_0006.mkv", cancelled=lambda: False)
            self.assertEqual(called.call_count, 2)

    def test_gpu_wait_stop_and_success(self):
        waits = []
        with patch("jasna_picture.workflow._process_segment", side_effect=GpuMemoryError("oom")) as process, \
             patch("jasna_picture.workflow.time.sleep"), self.assertRaises(TranslationCancelled):
            _process_with_recovery(None, "segment", cancelled=lambda: bool(waits), on_wait=waits.append)
        self.assertEqual([15, 0], waits)
        process.assert_called_once()
        with patch("jasna_picture.workflow._process_segment", side_effect=[GpuMemoryError("oom"), "passed"]), \
             patch("jasna_picture.workflow.time.sleep"):
            self.assertEqual("passed", _process_with_recovery(None, "segment", cancelled=lambda: False))

    def test_prepare_and_concat_retry_independently_without_reprocessing_segments(self):
        with tempfile.TemporaryDirectory() as raw:
            from jasna_picture.runner import PictureProcessError
            root = Path(raw)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"source")
            records = [{"path": f"segment_{i:04d}.mkv"} for i in range(2)]
            retries = []
            progress = []
            steps = []
            def process(_cfg, path, **options):
                steps.append(path.name)
                if len(steps) == 2:
                    raise PictureProcessError("process stopped")
                return {"reused": True}
            with (patch("jasna_picture.workflow.preflight_workflow", return_value={"source_duration_seconds": 60}),
                  patch("jasna_picture.workflow._gpu_utilization_percent", return_value=None),
                  patch("jasna_picture.workflow.time.sleep"),
                  patch("jasna_picture.workflow._prepare_segments",
                        side_effect=[PictureProcessError("extract stopped"), (records, {})]),
                  patch("jasna_picture.workflow._process_segment", side_effect=process),
                  patch("jasna_picture.workflow._concat_and_verify",
                        side_effect=[PictureProcessError("concat stopped"), {"reused": True}])):
                result = run_picture_workflow(config, confirm_gpu_ready=True,
                    on_progress=lambda done, total: progress.append((done, total)),
                    on_retry=lambda *args: retries.append(args))
            self.assertEqual(2, result["run_timing"]["reused_segments"])
            self.assertEqual(["segment_0000.mkv", "segment_0001.mkv", "segment_0001.mkv"], steps)
            self.assertEqual([(0, 2), (1, 2), (2, 2)], progress)
            self.assertEqual(["切段", "第 2 段", "拼接"], [step for step, reason, delay in retries if delay])
            self.assertEqual([2, 0] * 3, [delay for step, reason, delay in retries])

    def test_recover_locked_segment_once_but_not_disk_full_or_no_permission(self):
        locked = PermissionError("shared file")
        locked.winerror = 32
        for error, retry in [(locked, True), (OSError(errno.ENOSPC, "full"), False),
                             (PermissionError("no access"), False)]:
            with (self.subTest(error=error), patch("jasna_picture.workflow.time.sleep"),
                  patch("jasna_picture.workflow._process_segment", side_effect=[error, "ok"])):
                if retry:
                    self.assertEqual("ok", _process_with_recovery(None, "x", cancelled=lambda: False))
                else:
                    with self.assertRaises(type(error)):
                        _process_with_recovery(None, "x", cancelled=lambda: False)

    def test_counts_only_advance_after_verified_segments_and_precede_concat(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"neutral fixture")
            progress = []
            processed = []
            records = [{"path": str(root / f"segment_{i}.mkv")} for i in range(2)]
            def segment(*args, **kwargs):
                self.assertEqual((len(processed), 2), progress[-1])
                processed.append(True)
                return {"reused": True}
            def concat(*args, **kwargs):
                self.assertEqual([(0, 2), (1, 2), (2, 2)], progress)
                raise ExperimentError("synthetic concat failure")
            with (
                patch("jasna_picture.workflow.preflight_workflow", return_value={"source_duration_seconds": 60}),
                patch("jasna_picture.workflow._gpu_utilization_percent", return_value=None),
                patch("jasna_picture.workflow._prepare_segments", return_value=(records, {})),
                patch("jasna_picture.workflow._process_segment", side_effect=segment),
                patch("jasna_picture.workflow._concat_and_verify", side_effect=concat),
            ):
                with self.assertRaisesRegex(ExperimentError, "concat failure"):
                    run_picture_workflow(config, confirm_gpu_ready=True,
                                         on_progress=lambda done, total: progress.append((done, total)))
            self.assertFalse(config.final_report_path.exists())

    def _config(
        self,
        root: Path,
        *,
        scope: str = "acceptance",
        output_name: str = "final.mkv",
    ) -> PictureWorkflowConfig:
        return PictureWorkflowConfig(
            scope=scope,
            source=root / "source.mp4",
            work_dir=root / "work",
            output=root / output_name,
            jasna=root / "Jasna" / "0.10.0" / "jasna.exe",
            ffmpeg=root / "tools" / "ffmpeg.exe",
            ffprobe=root / "tools" / "ffprobe.exe",
            gate_report=root / "gate.json",
            start="01:30:00" if scope == "acceptance" else None,
            segment_seconds=DEFAULT_SEGMENT_SECONDS,
        )

    def test_acceptance_plan_is_two_15_minute_video_only_segments(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            command = build_prepare_command(config)
            self.assertEqual(command[command.index("-ss") + 1], "01:30:00")
            self.assertEqual(
                command[command.index("-t") + 1], str(ACCEPTANCE_DURATION_SECONDS)
            )
            self.assertEqual(
                command[command.index("-segment_time") + 1],
                str(DEFAULT_SEGMENT_SECONDS),
            )
            self.assertIn("0:v:0", command)
            self.assertIn("-an", command)
            self.assertIn("-sn", command)
            self.assertIn("-dn", command)
            self.assertIn("copy", command)
            self.assertNotIn("ffv1", [item.casefold() for item in command])

            payload = workflow_plan(config)
            jasna = payload["jasna_segment_command_template"]
            self.assertEqual(jasna[jasna.index("--detection-model") + 1], "lada-yolo-v4")
            self.assertEqual(jasna[jasna.index("--codec") + 1], "hevc")

    def test_full_prepare_has_no_range_cut(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir), scope="full")
            command = build_prepare_command(config)
            self.assertNotIn("-ss", command)
            self.assertNotIn("-t", command)

    def test_full_origin_skips_discard_preroll_packet(self) -> None:
        completed = subprocess.CompletedProcess(
            ["ffprobe"],
            0,
            stdout=json.dumps(
                {
                    "packets": [
                        {"pts_time": "-0.033367", "flags": "KD_"},
                        {"pts_time": "0.000000", "flags": "___"},
                    ]
                }
            ),
            stderr="",
        )
        with patch("jasna_picture.workflow.subprocess.run", return_value=completed) as run:
            origin = _source_video_origin(Path("ffprobe.exe"), Path("source.mkv"))
        self.assertEqual(origin["source_origin_seconds"], 0.0)
        self.assertEqual(origin["first_packet_pts_seconds"], -0.033367)
        self.assertEqual(origin["first_packet_flags"], "KD_")
        self.assertEqual(origin["discarded_preroll_packets"], 1)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-select_streams") + 1], "v:0")
        self.assertEqual(command[command.index("-read_intervals") + 1], "%+#64")
        self.assertEqual(command[command.index("-show_entries") + 1], "packet=pts_time,flags")

    def test_full_origin_clamps_small_negative_presentable_packet(self) -> None:
        completed = subprocess.CompletedProcess(
            ["ffprobe"],
            0,
            stdout=json.dumps(
                {"packets": [{"pts_time": "-0.033367", "flags": "K__"}]}
            ),
            stderr="",
        )
        with patch("jasna_picture.workflow.subprocess.run", return_value=completed):
            origin = _source_video_origin(Path("ffprobe.exe"), Path("source.mkv"))

        self.assertEqual(0.0, origin["source_origin_seconds"])
        self.assertEqual(-0.033367, origin["first_presentable_packet_pts_seconds"])
        self.assertEqual(
            "NEGATIVE_PRESENTABLE_ORIGIN_CLAMPED",
            origin["informational_warnings"][0]["code"],
        )

    def test_full_origin_rejects_invalid_or_missing_packet_timeline(self) -> None:
        cases = (
            (
                {"packets": [{"pts_time": "not-a-number", "flags": "K__"}]},
                "PTS 不是数值",
            ),
            (
                {"packets": [{"pts_time": "-0.033367", "flags": "KD_"}]},
                "没有可用的非 discard",
            ),
        )
        for payload, message in cases:
            with self.subTest(message=message):
                completed = subprocess.CompletedProcess(
                    ["ffprobe"], 0, stdout=json.dumps(payload), stderr=""
                )
                with (
                    patch(
                        "jasna_picture.workflow.subprocess.run",
                        return_value=completed,
                    ),
                    self.assertRaisesRegex(ExperimentError, message),
                ):
                    _source_video_origin(Path("ffprobe.exe"), Path("source.mkv"))

    def test_full_prepare_recovers_verified_unreported_segments(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root, scope="full")
            config.inputs_dir.mkdir(parents=True)
            for index in range(2):
                (config.inputs_dir / f"segment_{index:04d}.mkv").write_bytes(b"segment")
            config.logs_dir.mkdir(parents=True)
            prepare_log = config.logs_dir / "prepare.log"
            prepare_log.write_text(
                "return_code=0\nelapsed_seconds=1.250\n", encoding="utf-8"
            )
            probes = [
                _video_probe("segment-0", duration=10.0),
                _video_probe("segment-1", duration=10.0),
            ]
            origin = {
                "source_origin_seconds": 0.0,
                "first_packet_pts_seconds": -0.033367,
                "first_packet_flags": "KD_",
                "discarded_preroll_packets": 1,
            }
            with (
                patch("jasna_picture.workflow._probe", side_effect=probes),
                patch("jasna_picture.workflow._source_video_origin", return_value=origin),
                patch("jasna_picture.workflow._run_streamed") as run_streamed,
            ):
                records, report = _prepare_segments(config, 20.0)
            run_streamed.assert_not_called()
            self.assertEqual(len(records), 2)
            self.assertTrue(report["reused"])
            self.assertTrue(report["recovered_unreported_segments"])
            self.assertEqual(report["source_origin_seconds"], 0.0)
            self.assertEqual(report["source_origin_evidence"], origin)
            self.assertEqual(report["log"], str(prepare_log))
            persisted = json.loads(config.prepare_report_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted, report)

    def test_unreported_failed_or_incomplete_prepare_is_preserved_then_rebuilt(self):
        for failure in ("failed_log", "gap", "corrupt", "short", "newer_failed_log"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as raw:
                config = self._config(Path(raw), scope="full")
                config.inputs_dir.mkdir(parents=True)
                names = ["segment_0000.mkv", "segment_0002.mkv" if failure == "gap" else "segment_0001.mkv"]
                for name in names:
                    (config.inputs_dir / name).write_bytes(b"old")
                config.logs_dir.mkdir(parents=True)
                log = config.logs_dir / "prepare.log"
                log.write_text("return_code=" + ("1" if failure == "failed_log" else "0") + "\nelapsed_seconds=1\n")
                if failure == "newer_failed_log":
                    import os
                    os.utime(log, (100, 100))
                    (config.logs_dir / "prepare.attempt02.log").write_text("return_code=1\nelapsed_seconds=1\n")
                def probe(_, path):
                    old = path.read_bytes() == b"old"
                    if old and failure == "corrupt":
                        raise ExperimentError("broken container")
                    return _video_probe(str(path), duration=2 if old and failure == "short" else 10)
                def extract(command, log_path, **kwargs):
                    self.assertEqual([], list(config.inputs_dir.iterdir()))
                    for index in range(2):
                        (config.inputs_dir / f"segment_{index:04d}.mkv").write_bytes(b"new")
                    log_path.write_text("return_code=0\nelapsed_seconds=2\n")
                    return 2.0
                with patch("jasna_picture.workflow._probe", side_effect=probe), patch(
                    "jasna_picture.workflow._source_video_origin", return_value={"source_origin_seconds": 0}
                ), patch("jasna_picture.workflow._run_streamed", side_effect=extract) as run:
                    records, report = _prepare_segments(config, 20)
                    _, reused = _prepare_segments(config, 20)
                self.assertEqual(1, run.call_count)
                self.assertTrue(reused["reused"])
                self.assertFalse(report["reused"])
                self.assertEqual(2, len(records))
                preserved = Path(report["preserved_interrupted_inputs"])
                self.assertEqual(sorted(names), sorted(p.name for p in preserved.iterdir()))
                self.assertTrue(all(p.read_bytes() == b"old" for p in preserved.iterdir()))
                self.assertTrue(report["recovery_reason"])

    def test_prepare_failure_then_retry_completes_without_manual_cleanup(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw), scope="full")
            attempts = []
            def extract(command, log_path, **kwargs):
                attempts.append(log_path)
                (config.inputs_dir / "segment_0000.mkv").write_bytes(b"partial" if len(attempts) == 1 else b"complete")
                log_path.write_text("return_code=" + ("1" if len(attempts) == 1 else "0") + "\nelapsed_seconds=1\n")
                if len(attempts) == 1:
                    raise ExperimentError("simulated disk full")
                return 1.0
            def probe(_, path):
                return _video_probe(str(path), duration=10 if path.read_bytes() == b"partial" else 30)
            with patch("jasna_picture.workflow._probe", side_effect=probe), patch(
                "jasna_picture.workflow._source_video_origin", return_value={"source_origin_seconds": 0}
            ), patch("jasna_picture.workflow._run_streamed", side_effect=extract):
                with self.assertRaisesRegex(ExperimentError, "disk full"):
                    _prepare_segments(config, 30)
                self.assertFalse(config.prepare_report_path.exists())
                _, report = _prepare_segments(config, 30)
                _, reused = _prepare_segments(config, 30)
            self.assertEqual(2, len(attempts))
            self.assertNotEqual(attempts[0], attempts[1])
            self.assertTrue(reused["reused"])
            self.assertEqual(b"partial", (Path(report["preserved_interrupted_inputs"]) / "segment_0000.mkv").read_bytes())

    def test_invalid_prepare_never_replaces_existing_downstream_work(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw), scope="full")
            config.inputs_dir.mkdir(parents=True)
            segment = config.inputs_dir / "segment_0001.mkv"
            segment.write_bytes(b"partial")
            config.restored_dir.mkdir()
            restored = config.restored_dir / "segment_0000.mkv"
            restored.write_bytes(b"completed picture fixture")
            with patch("jasna_picture.workflow._run_streamed") as run:
                with self.assertRaisesRegex(ExperimentError, "已有画面产物"):
                    _prepare_segments(config, 20)
            run.assert_not_called()
            self.assertEqual(b"partial", segment.read_bytes())
            self.assertEqual(b"completed picture fixture", restored.read_bytes())


    def test_full_workflow_without_history_publishes_only_technical_candidate(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"source fixture")
            with (
                patch("jasna_picture.workflow.preflight_workflow", return_value={"source_duration_seconds": 60}),
                patch("jasna_picture.workflow._gpu_utilization_percent", return_value=None),
                patch("jasna_picture.workflow._prepare_segments", return_value=([], {})),
                patch("jasna_picture.workflow._concat_and_verify", return_value={"status": "technical_checks_passed"}),
            ):
                result = run_picture_workflow(config, confirm_gpu_ready=True)
            self.assertIsNone(result["gate_status"])
            report = json.loads(config.final_report_path.read_text(encoding="utf-8"))
            self.assertEqual("candidate_for_human_review", report["release_status"])
            self.assertEqual("pending", report["human_review_status"])
            self.assertFalse(report["current_source_30m_human_reviewed"])
            self.assertNotIn("route_gate", report)

    def test_full_final_report_records_real_mapping_and_seams(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"source")
            segment_reports = [
                {
                    "input": str(root / "input-0.mkv"),
                    "output": str(root / "output-0.mkv"),
                    "input_duration_seconds": 10.0,
                    "output_duration_seconds": 10.0,
                    "output_stream": _video_probe("output-0", codec="hevc")["streams"][0],
                },
                {
                    "input": str(root / "input-1.mkv"),
                    "output": str(root / "output-1.mkv"),
                    "input_duration_seconds": 20.0,
                    "output_duration_seconds": 20.0,
                    "output_stream": _video_probe("output-1", codec="hevc")["streams"][0],
                },
            ]
            with (
                patch(
                    "jasna_picture.workflow._probe",
                    return_value=_video_probe("final", codec="hevc", duration=30.0),
                ),
                patch("jasna_picture.workflow._decode_spots", return_value=[]),
            ):
                report = _validate_final(
                    config,
                    root / "final.mkv",
                    segment_reports,
                    30.0,
                    root / "verify.log",
                    0.0,
                )
            self.assertEqual(report["source_origin_seconds"], 0.0)
            self.assertEqual(report["output_seam_positions_seconds"], [10.0])
            self.assertEqual(
                report["segment_mappings"][1]["source_start_seconds"], 10.0
            )
            self.assertEqual(
                report["segment_mappings"][1]["output_start_seconds"], 10.0
            )

    def test_required_engine_list_is_exact(self) -> None:
        jasna = Path(r"C:\Jasna\0.10.0\jasna.exe")
        paths = required_engine_paths(jasna)
        self.assertEqual(len(paths), 7)
        self.assertEqual({path.name for path in paths[:-1]}, set(BASICVSR_ENGINE_NAMES))
        self.assertEqual(paths[-1].name, YOLO_ENGINE_NAME)

    def test_gate_stops_before_touching_missing_tools(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            root.joinpath("gate.json").write_text(
                json.dumps({"status": "technical_checks_passed"}), encoding="utf-8"
            )
            with self.assertRaisesRegex(ExperimentError, "--confirm-gpu-ready"):
                run_picture_workflow(config)

    def test_full_does_not_read_missing_or_stale_gate(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw), scope="full")
            with patch("jasna_picture.workflow._load_json", side_effect=AssertionError("ordinary work has no history gate")):
                self.assertEqual({}, _require_gate(config, confirm_gpu_ready=True, confirm_gate_viewed=False))

    def test_acceptance_requires_short_report_and_actual_viewing_confirmation(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw))
            config.gate_report.write_text('{"status":"failed"}', encoding="utf-8")
            with self.assertRaisesRegex(ExperimentError, "短样技术检查没有通过"):
                _require_gate(config, confirm_gpu_ready=True, confirm_gate_viewed=True)
            config.gate_report.write_text('{"status":"technical_checks_passed"}', encoding="utf-8")
            with self.assertRaisesRegex(ExperimentError, "--confirm-gate-viewed"):
                _require_gate(config, confirm_gpu_ready=True, confirm_gate_viewed=False)
            self.assertEqual("technical_checks_passed", _require_gate(config, confirm_gpu_ready=True, confirm_gate_viewed=True)["status"])

    def test_moved_jasna_keeps_manifest_and_completed_segments(self):
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            config = self._config(root, scope="full")
            config.source.write_bytes(b"source")
            first = _load_or_create_manifest(config)
            config.restored_dir.mkdir()
            completed = config.restored_dir / "segment_0000.mkv"
            completed.write_bytes(b"completed segment")
            before = config.manifest_path.read_bytes()
            moved = replace(config, jasna=root / "new-install/jasna.exe")
            self.assertEqual(first, _load_or_create_manifest(moved))
            self.assertEqual(before, config.manifest_path.read_bytes())
            self.assertEqual(b"completed segment", completed.read_bytes())
            with self.assertRaisesRegex(ExperimentError, "拒绝混用"):
                _load_or_create_manifest(replace(moved, segment_seconds=10))

    def test_manifest_refuses_mixed_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            root.joinpath("source.mp4").write_bytes(b"source")
            config = self._config(root)
            first = _load_or_create_manifest(config)
            self.assertEqual(first["output"], str(config.output.resolve()))
            changed = self._config(root, output_name="different.mkv")
            with self.assertRaisesRegex(ExperimentError, "拒绝混用"):
                _load_or_create_manifest(changed)

    def test_jasna_version_cold_start_retries_only_the_probe_and_still_checks_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(Path(tmp), scope="full")
            for path in (config.source, config.jasna, config.ffmpeg, config.ffprobe,
                         *required_engine_paths(config.jasna)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
            probe = [str(config.jasna), "--version"]
            timeout = subprocess.TimeoutExpired(probe, 90)

            def result(text):
                return subprocess.CompletedProcess(probe, 0, stdout=text, stderr="")

            with patch("jasna_picture.workflow.subprocess.run", side_effect=[
                timeout, result("0.10.0"), result("ffmpeg"), result("ffprobe")
            ]) as run, patch("jasna_picture.workflow._probe", return_value=_video_probe("synthetic")):
                self.assertEqual("preflight_passed", preflight_workflow(config)["status"])
            self.assertEqual([probe, probe], [call.args[0] for call in run.call_args_list[:2]])
            self.assertEqual([90, 30, 20, 20], [call.kwargs["timeout"] for call in run.call_args_list])
            with patch("jasna_picture.workflow.subprocess.run", side_effect=timeout) as run:
                with self.assertRaisesRegex(JasnaSetupError, "Jasna.*版本检查超时"):
                    preflight_workflow(config)
                self.assertEqual(2, run.call_count)
            with patch("jasna_picture.workflow.subprocess.run", return_value=result("0.9.0")) as run:
                with self.assertRaisesRegex(JasnaSetupError, "固定为 Jasna"):
                    preflight_workflow(config)
                self.assertEqual(1, run.call_count)

    def test_preflight_requires_real_nonempty_engines(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root, scope="full")
            for path in (
                config.source,
                config.jasna,
                config.ffmpeg,
                config.ffprobe,
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
            for engine in required_engine_paths(config.jasna):
                engine.parent.mkdir(parents=True, exist_ok=True)
                engine.write_bytes(b"engine")

            with (
                patch(
                    "jasna_picture.workflow._first_output_line",
                    side_effect=[
                        "jasna 0.10.0",
                        "ffmpeg version 8.1.1",
                        "ffprobe version 8.1.1",
                    ],
                ),
                patch(
                    "jasna_picture.workflow._probe",
                    return_value=_video_probe(str(config.source), duration=7200.0),
                ),
            ):
                result = preflight_workflow(config)
            self.assertEqual(result["status"], "preflight_passed")
            self.assertEqual(len(result["engines"]), 7)


    def test_decoder_evidence_includes_software_upload_without_mislabeling_it(self) -> None:
        fallback = "Using FFmpeg software decoding and uploading frames to CUDA"
        cases = (
            ("Using VALI NVDEC decoder", "vali-nvdec"),
            ("Using PyAV CUDA decoder", "pyav-cuda"),
            (fallback.upper(), "ffmpeg-software-cuda"),
            ("Using VALI NVDEC decoder\n" + fallback, "ffmpeg-software-cuda"),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            log = Path(temp_dir) / "decoder.log"
            for text, expected in cases:
                with self.subTest(expected=expected, text=text):
                    log.write_text(text, encoding="utf-8")
                    self.assertEqual(_require_decoder(log), expected)
            log.write_text("Processing finished without decoder evidence", encoding="utf-8")
            with self.assertRaisesRegex(ExperimentError, "解码方式"):
                _require_decoder(log)

    def test_software_decode_segment_completes_and_reuses_without_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root, scope="full")
            input_path = config.inputs_dir / "segment_0000.mkv"
            input_path.parent.mkdir(parents=True)
            input_path.write_bytes(b"source")
            working = config.restored_dir / "segment_0000.restored.working.mkv"
            output = config.restored_dir / "segment_0000.restored.mkv"
            old_log = config.logs_dir / "process-segment_0000.log"
            old_log.parent.mkdir(parents=True)
            old_log.write_text("old failed attempt\nreturn_code=1\n", encoding="utf-8")
            script = (
                "from pathlib import Path\n"
                "import time\n"
                "print('Using FFmpeg software decoding and uploading frames to CUDA', flush=True)\n"
                "time.sleep(0.2)\n"
                f"Path({str(working)!r}).write_bytes(b'processed')\n"
                "print('Processing video: Processed: 00:10 (300f)', flush=True)\n"
            )

            def probe(_tool, path):
                return _video_probe(str(path), codec="wmv2" if path == input_path else "hevc", duration=10.0)

            with (
                patch("jasna_picture.workflow._probe", side_effect=probe),
                patch("jasna_picture.workflow.build_jasna_command", return_value=[sys.executable, "-c", script]),
            ):
                report = _process_segment(config, input_path, mirror_output=False)
                with patch("jasna_picture.workflow._run_streamed") as rerun:
                    reused = _process_segment(config, input_path, mirror_output=False)
                rerun.assert_not_called()

            self.assertEqual(report["status"], "technical_checks_passed")
            self.assertEqual(report["decoder_backend"], "ffmpeg-software-cuda")
            self.assertGreater(report["first_progress_seconds"], 0)
            self.assertLessEqual(report["first_progress_seconds"], report["elapsed_seconds"])
            self.assertEqual(reused["decoder_backend"], "ffmpeg-software-cuda")
            self.assertTrue(reused["reused"])
            self.assertEqual(output.read_bytes(), b"processed")
            self.assertEqual(input_path.read_bytes(), b"source")
            self.assertEqual(old_log.read_text(encoding="utf-8"), "old failed attempt\nreturn_code=1\n")
            self.assertNotEqual(Path(report["log"]), old_log)

    def test_completed_software_decode_media_can_recover_missing_report(self) -> None:
        for working_file in (True, False):
            with self.subTest(working_file=working_file), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                config = self._config(root, scope="full")
                input_path = config.inputs_dir / "segment_0000.mkv"
                input_path.parent.mkdir(parents=True)
                input_path.write_bytes(b"source")
                output = config.restored_dir / "segment_0000.restored.mkv"
                media = output.with_name("segment_0000.restored.working.mkv") if working_file else output
                media.parent.mkdir(parents=True)
                media.write_bytes(b"complete")
                log = config.logs_dir / "process-segment_0000.log"
                log.parent.mkdir(parents=True)
                log.write_text(
                    "Using FFmpeg software decoding and uploading frames to CUDA\n"
                    "return_code=0\nelapsed_seconds=1.5\n",
                    encoding="utf-8",
                )
                def probe(_tool, path):
                    return _video_probe(str(path), codec="wmv2" if path == input_path else "hevc", duration=10.0)
                with (
                    patch("jasna_picture.workflow._probe", side_effect=probe),
                    patch("jasna_picture.workflow._run_streamed") as rerun,
                ):
                    report = _process_segment(config, input_path, mirror_output=False)
                rerun.assert_not_called()
                self.assertTrue(report["recovered_working_file"])
                self.assertTrue(report["reused"])
                self.assertEqual(report["decoder_backend"], "ffmpeg-software-cuda")
                self.assertEqual(output.read_bytes(), b"complete")

    def test_software_decode_message_does_not_hide_process_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            script = (
                "import sys; "
                "print('Using FFmpeg software decoding and uploading frames to CUDA', flush=True); "
                "sys.exit(7)"
            )
            with self.assertRaisesRegex(ExperimentError, "退出码 7"):
                _run_streamed(
                    [sys.executable, "-c", script],
                    Path(temp_dir) / "failed.log",
                    mirror_output=False,
                    timeout_seconds=5,
                )

    def _validate_rate_pair(self, output_pts, *, rate="26733/892", time_base="1/1000",
                            width=1920, input_duration=0.133, duration=0.133, last_duration=33):
        config = self._config(Path("work"))
        prepared = {
            "path": "segment.mkv", "duration_seconds": input_duration,
            "stream_signature": ["h264", 1920, 1080, "yuv420p", "27722/925"],
        }
        output = _video_probe("output.mkv", codec="hevc", duration=duration)
        output["streams"][0].update(avg_frame_rate=rate, width=width)

        def probe_packets(command, **kwargs):
            source = command[-1] == "segment.mkv"
            payload = {
                "streams": [{"time_base": "1/1000" if source else time_base}],
                "packets": [
                    {"pts": pts, "duration": 33 if source or pts != 100 else last_duration}
                    for pts in ([0, 33, 66, 100] if source else output_pts)
                ],
            }
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

        with (
            patch("jasna_picture.workflow._probe", return_value=output),
            patch("jasna_picture.workflow.subprocess.run", side_effect=probe_packets),
        ):
            return _validate_processed_pair(config, prepared, Path("output.mkv"))

    def test_rounded_mkv_rates_accept_identical_presentation_times_in_different_decode_order(self):
        report = self._validate_rate_pair([0, 100, 33, 66])
        self.assertEqual(report["frame_rate_evidence"]["packet_count"], 4)
        self.assertEqual(report["frame_rate_evidence"]["time_base"], "1/1000")
        self.assertEqual(report["output_stream"]["avg_frame_rate"], "26733/892")

    def test_mkv_duration_tag_rounding_accepts_matching_packet_durations(self):
        report = self._validate_rate_pair([0, 33, 66, 100], input_duration=0.134)
        self.assertEqual(report["input_duration_seconds"], 0.134)
        self.assertEqual(report["output_duration_seconds"], 0.133)
        self.assertEqual(report["frame_rate_evidence"]["packet_count"], 4)

    def test_equal_pts_do_not_mask_a_changed_or_missing_packet_duration(self):
        for ticks in (34, None, 0):
            with self.subTest(ticks=ticks), self.assertRaises(ExperimentError):
                self._validate_rate_pair([0, 33, 66, 100], last_duration=ticks)

    def test_rounded_mkv_rates_do_not_hide_changed_or_incomplete_timing(self):
        for pts in ([0, 33, 67, 100], [0, 33, 100], [0, 33, 33, 100], [0, 33, None, 100], []):
            with self.subTest(pts=pts), self.assertRaises(ExperimentError):
                self._validate_rate_pair(pts)
        for change in (dict(time_base="1/90000"), dict(duration=0.2), dict(width=1280),
                       dict(rate="24/1"), dict(rate="0/0")):
            with self.subTest(change=change), self.assertRaises(ExperimentError):
                self._validate_rate_pair([0, 33, 66, 100], **change)

    def test_stream_copy_checks_accept_rounded_rates_but_not_changed_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(Path(tmp), scope="full")
            config.source.write_bytes(b"source")
            config.inputs_dir.mkdir(parents=True)
            paths = [config.inputs_dir / f"segment_{i:04d}.mkv" for i in range(2)]
            for path in paths:
                path.write_bytes(b"input")
            for changed, allowed in [
                ({"avg_frame_rate": "26733/892"}, True),
                ({"avg_frame_rate": "55444/1850"}, True),
                ({"avg_frame_rate": "24/1"}, False),
                ({"width": 1280}, False), ({"pix_fmt": "yuv444p"}, False),
            ]:
                with self.subTest(changed=changed):
                    probes = [_video_probe(str(p), codec="hevc", duration=900) for p in paths]
                    probes[0]["streams"][0]["avg_frame_rate"] = "27722/925"
                    probes[1]["streams"][0].update(avg_frame_rate="27722/925")
                    probes[1]["streams"][0].update(changed)
                    with patch("jasna_picture.workflow._probe", side_effect=probes):
                        if allowed:
                            self.assertEqual(len(_validate_prepared_segments(config, paths, 1800)), 2)
                        else:
                            with self.assertRaises(ExperimentError):
                                _validate_prepared_segments(config, paths, 1800)
                    reports = [dict(input=str(path), output=str(path), output_stream=p["streams"][0],
                                    input_duration_seconds=900, output_duration_seconds=900)
                               for p, path in zip(probes, paths)]
                    final = _video_probe("final", codec="hevc", duration=1800)
                    final["streams"][0]["avg_frame_rate"] = "26733/892"
                    with (patch("jasna_picture.workflow._probe", return_value=final),
                          patch("jasna_picture.workflow._decode_spots", return_value=[])):
                        if allowed:
                            verified = _validate_final(config, config.output, reports, 1800, Path("verify"), 0)
                            self.assertEqual([900], verified["output_seam_positions_seconds"])
                        else:
                            with self.assertRaises(ExperimentError):
                                _validate_final(config, config.output, reports, 1800, Path("verify"), 0)

    def test_packet_evidence_wins_over_rounding_to_different_counts(self):
        # 29.96973 fps * 0.150 and * 0.151 straddle the 4.5 packet boundary.
        result = self._validate_rate_pair([0, 33, 66, 100], input_duration=.150, duration=.151)
        self.assertEqual(result["frame_rate_evidence"]["packet_count"], 4)

    def test_processed_pair_must_be_hevc(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            input_path = config.inputs_dir / "segment_0000.mkv"
            input_path.parent.mkdir(parents=True)
            input_path.write_bytes(b"source")
            with patch(
                "jasna_picture.workflow._probe",
                side_effect=[
                    _video_probe("input.mkv", codec="h264"),
                    _video_probe("output.mkv", codec="h264"),
                ],
            ):
                with self.assertRaisesRegex(ExperimentError, "不是 hevc"):
                    _validate_processed_pair(
                        config,
                        _prepared_segment_record(config, input_path),
                        root / "output.mkv",
                    )

    def test_input_change_while_waiting_does_not_reuse_stale_probe(self):
        with tempfile.TemporaryDirectory() as raw:
            config = self._config(Path(raw), scope="full")
            path = config.inputs_dir / "segment_0000.mkv"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"source")
            with patch("jasna_picture.workflow._probe", return_value=_video_probe(str(path))):
                record = _prepared_segment_record(config, path)
            path.write_bytes(b"truncated input")
            with patch("jasna_picture.workflow._run_streamed") as run:
                with self.assertRaisesRegex(ExperimentError, "输入段已改变"):
                    _process_segment(config, path, prepared=record)
            run.assert_not_called()

    def test_completed_working_segment_is_verified_and_auto_promoted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            input_path = config.inputs_dir / "segment_0000.mkv"
            working = config.restored_dir / "segment_0000.restored.working.mkv"
            input_path.parent.mkdir(parents=True, exist_ok=True)
            input_path.write_bytes(b"input")
            working.parent.mkdir(parents=True, exist_ok=True)
            working.write_bytes(b"complete")
            log = config.logs_dir / "process-segment_0000.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(
                "Using VALI NVDEC decoder\nreturn_code=0\nelapsed_seconds=12.5\n",
                encoding="utf-8",
            )
            validation = {
                "input": str(input_path),
                "output": str(working),
                "input_duration_seconds": 10.0,
                "output_duration_seconds": 10.0,
                "output_stream": _video_probe("working", codec="hevc")["streams"][0],
            }
            with (
                patch("jasna_picture.workflow._probe", return_value=_video_probe(str(input_path), duration=10)),
                patch("jasna_picture.workflow._validate_processed_pair", return_value=validation),
            ):
                report = _process_segment(config, input_path)

            output = config.restored_dir / "segment_0000.restored.mkv"
            self.assertTrue(output.is_file())
            self.assertFalse(working.exists())
            self.assertTrue(report["recovered_working_file"])
            self.assertTrue(report["reused"])

    def test_unproven_working_segment_is_preserved_before_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            input_path = config.inputs_dir / "segment_0000.mkv"
            working = config.restored_dir / "segment_0000.restored.working.mkv"
            input_path.parent.mkdir(parents=True, exist_ok=True)
            input_path.write_bytes(b"input")
            working.parent.mkdir(parents=True, exist_ok=True)
            working.write_bytes(b"interrupted")

            fresh_validation = {
                "input": str(input_path),
                "output": str(working),
                "input_duration_seconds": 10.0,
                "output_duration_seconds": 10.0,
                "output_stream": _video_probe("working", codec="hevc")["streams"][0],
            }

            def write_fresh_output(*_args, **_kwargs) -> float:
                working.write_bytes(b"fresh")
                return 8.0

            with (
                patch("jasna_picture.workflow._successful_streamed_log", return_value=None),
                patch(
                    "jasna_picture.workflow._probe",
                    return_value=_video_probe(str(input_path), duration=10.0),
                ),
                patch("jasna_picture.workflow._run_streamed", side_effect=write_fresh_output),
                patch(
                    "jasna_picture.workflow._require_decoder",
                    return_value="vali-nvdec",
                ),
                patch(
                    "jasna_picture.workflow._validate_processed_pair",
                    return_value=fresh_validation,
                ),
            ):
                report = _process_segment(config, input_path)

            preserved = Path(report["preserved_interrupted_file"])
            output = config.restored_dir / "segment_0000.restored.mkv"
            self.assertTrue(preserved.is_file())
            self.assertEqual(preserved.read_bytes(), b"interrupted")
            self.assertEqual(output.read_bytes(), b"fresh")
            self.assertFalse(report["reused"])
            self.assertFalse(report["recovered_working_file"])

    def test_interrupted_report_write_does_not_corrupt_or_publish_a_checkpoint(self):
        with tempfile.TemporaryDirectory() as raw:
            report = Path(raw) / "checkpoint.json"
            def disk_full(path, *_args, **_kwargs):
                path.write_bytes(b'{"partial":')
                raise OSError(errno.ENOSPC, "disk full", str(path))
            for old_data in (None, b'{"old":true}'):
                if old_data:
                    report.write_bytes(old_data)
                with patch.object(Path, "write_text", disk_full), self.assertRaises(OSError):
                    _write_json(report, {"new": True})
                self.assertEqual(report.read_bytes() if report.exists() else None, old_data)
                self.assertEqual(list(report.parent.iterdir()), [report] if old_data else [])

    def test_completed_final_working_file_is_verified_and_auto_promoted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root, scope="full")
            restored = config.restored_dir / "segment_0000.restored.mkv"
            restored.parent.mkdir(parents=True, exist_ok=True)
            restored.write_bytes(b"segment")
            working = config.output.with_name(
                f"{config.output.stem}.working{config.output.suffix}"
            )
            working.write_bytes(b"complete-final")
            segment = {"output": str(restored), "reused": True}
            validation = {
                "status": "technical_checks_passed",
                "output": str(working),
                "final_duration_seconds": 10.0,
            }

            with (
                patch("jasna_picture.workflow.preflight_workflow", return_value={"source_duration_seconds": 10}),
                patch("jasna_picture.workflow._gpu_utilization_percent", return_value=None),
                patch("jasna_picture.workflow._load_or_create_manifest", return_value={}),
                patch("jasna_picture.workflow._prepare_segments", return_value=([{"path": "segment"}], {})),
                patch("jasna_picture.workflow._process_segment", return_value=segment),
                patch("jasna_picture.workflow._validate_final", return_value=validation),
                patch("jasna_picture.workflow._write_json", wraps=_write_json) as save,
            ):
                report = run_picture_workflow(config, confirm_gpu_ready=True)
            save.assert_called_once()

            self.assertEqual(config.output.read_bytes(), b"complete-final")
            self.assertFalse(working.exists())
            self.assertTrue(report["reused"])
            self.assertTrue(report["recovered_working_file"])
            self.assertTrue(config.final_report_path.is_file())

    def test_idle_gpu_during_startup_allows_first_processed_frame(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "startup.log"
            script = (
                "import time; time.sleep(0.8); "
                "print('Processed: 00:00 (0f)', flush=True); time.sleep(0.8); "
                "print('Processed: 00:01 (24f)', flush=True); "
                "print('Processed: 00:02 (48f)', flush=True)"
            )
            with patch("jasna_picture.runner._gpu_utilization_percent", return_value=0):
                timing = {}
                frames = []
                _run_streamed(
                    [sys.executable, "-c", script], log_path,
                    mirror_output=False, timeout_seconds=5.0, progress_stall_seconds=0.1,
                    timing=timing, on_frame=frames.append,
                )
            self.assertEqual([24], frames)
            log = log_path.read_text(encoding="utf-8")
            self.assertIn("Processed: 00:01 (24f)\n", log)
            self.assertIn("return_code=0", log)
            self.assertGreaterEqual(timing["first_progress_seconds"], 1.5)

    def test_silent_progressing_writer_survives_a_low_gpu_sample_and_long_wall_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.working.mkv"
            script = (
                "from pathlib import Path\nimport sys,time\n"
                "print('Processing video: Processed: 00:01 (24f)', flush=True)\n"
                "with Path(sys.argv[1]).open('wb') as stream:\n"
                "    for _ in range(16):\n"
                "        stream.write(b'x');stream.flush();time.sleep(.1)\n"
            )
            with patch("jasna_picture.runner._gpu_utilization_percent", return_value=0) as gpu:
                _run_streamed([sys.executable, "-c", script, str(path)], Path(tmp) / "active.log",
                              output_progress=lambda: path.stat().st_size, mirror_output=False,
                              progress_stall_seconds=.2, timeout_seconds=1)
            gpu.assert_not_called()
            self.assertEqual(b"x" * 16, path.read_bytes())

    def test_exited_parent_with_a_live_writer_neither_hangs_nor_restarts(self):
        # The helper inherits the pipe. Waiting for EOF or synchronously closing
        # a TextIOWrapper being read from another thread would hang the job.
        script = (
            "import os,sys,subprocess; "
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(5)'],"
            "stdout=sys.stdout,stderr=sys.stderr); os._exit(11)"
        )
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            with self.assertRaisesRegex(ExperimentError, "辅助程序") as caught:
                _run_streamed([sys._base_executable, "-c", script], Path(tmp) / "parent.log",
                              mirror_output=False, timeout_seconds=.6)
            self.assertIs(type(caught.exception), ExperimentError)
            self.assertLess(time.monotonic() - started, 4)

    def test_non_advancing_output_times_out_even_when_gpu_usage_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (patch("jasna_picture.runner._gpu_utilization_percent", return_value=None),
                  self.assertRaisesRegex(ExperimentError, "没有新进展")):
                _run_streamed([sys.executable, "-c", "import time; time.sleep(8)"],
                              Path(tmp) / "inactive.log", mirror_output=False,
                              output_progress=lambda: 0, timeout_seconds=.6, progress_stall_seconds=.2)

    def test_progress_stall_stops_only_after_low_gpu_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            started = time.perf_counter()
            script = (
                "import time; "
                "print('Processing video: Processed: 00:00 (1f)', flush=True); "
                "time.sleep(5)"
            )
            with (
                patch("jasna_picture.runner._gpu_utilization_percent", return_value=0),
                self.assertRaisesRegex(ExperimentError, "没有帧进展"),
            ):
                _run_streamed(
                    [sys.executable, "-c", script],
                    Path(temp_dir) / "stall.log",
                    timeout_seconds=3.0,
                    progress_stall_seconds=0.1,
                )
            self.assertLess(time.perf_counter() - started, 3.0)

    def test_streamed_command_can_log_without_mirroring_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "quiet.log"
            mirrored = io.StringIO()
            with patch("jasna_picture.runner.sys.stdout", mirrored):
                _run_streamed(
                    [sys.executable, "-c", "print('persisted-only')"],
                    log_path,
                    mirror_output=False,
                    timeout_seconds=3.0,
                )

            self.assertEqual("", mirrored.getvalue())
            self.assertIn("persisted-only", log_path.read_text(encoding="utf-8"))

    def test_log_write_failure_stops_the_active_command(self):
        class FullLog(io.StringIO):
            def write(self, text):
                if text.startswith("progress"):
                    raise OSError(errno.ENOSPC, "disk full")
                return super().write(text)

        with (
            tempfile.TemporaryDirectory() as raw,
            patch.object(Path, "open", return_value=FullLog()),
            patch("jasna_picture.runner.subprocess.Popen") as spawn,
            patch("jasna_picture.runner._terminate_process_tree") as stop,
        ):
            process = spawn.return_value
            process.__enter__.return_value = process
            process.stdout = io.StringIO("progress\n")
            with self.assertRaisesRegex(OSError, "disk full"):
                _run_streamed(["neutral-command"], Path(raw) / "progress.log", mirror_output=False)
            stop.assert_called_once_with(process)


if __name__ == "__main__":
    unittest.main()
