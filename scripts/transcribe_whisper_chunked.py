#!/usr/bin/env python3
"""
Transcribe a long video in short Whisper chunks, then merge SRT timecodes.
"""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Block:
    start: float
    end: float
    lines: list[str]


class WhisperMemoryError(RuntimeError):
    pass


class WhisperFallbackExhausted(WhisperMemoryError):
    """The normal retry budget was already spent with all other workers gone."""


def run_command(args: list[str]) -> None:
    print("+ " + " ".join(str(arg) for arg in args), flush=True)
    completed = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, errors="replace")
    if completed.returncode != 0:
        if completed.stdout:
            print(completed.stdout, file=sys.stderr)
        if completed.stderr:
            print(completed.stderr, file=sys.stderr)
        errors = completed.stderr.lower()
        if any(marker in errors for marker in ("out of memory", "cudamalloc failed", "failed to allocate")):
            raise WhisperMemoryError("Whisper A allocation failed")
        raise RuntimeError(f"command failed with exit code {completed.returncode}: {args[0]}")


def capture_command(args: list[str]) -> str:
    completed = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"command failed: {args[0]}")
    return completed.stdout.strip()


def hardlink_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def parse_timestamp(value: str) -> float:
    match = re.fullmatch(r"(\d+):(\d+):(\d+),(\d+)", value.strip())
    if not match:
        raise ValueError(f"invalid SRT timestamp: {value}")
    hours, minutes, seconds, millis = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def format_timestamp(seconds: float) -> str:
    millis_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(millis_total, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_srt(path: Path, offset: float) -> list[Block]:
    if not path.exists():
        return []
    raw = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[Block] = []
    for part in [chunk.strip() for chunk in re.split(r"\n{2,}", raw) if chunk.strip()]:
        lines = part.split("\n")
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        start_text, end_text = [value.strip() for value in lines[1].split("-->", 1)]
        text_lines = [line.strip() for line in lines[2:] if line.strip()]
        if not text_lines:
            continue
        blocks.append(
            Block(
                start=parse_timestamp(start_text) + offset,
                end=parse_timestamp(end_text) + offset,
                lines=text_lines,
            )
        )
    return blocks


def write_srt(path: Path, blocks: list[Block]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    parts: list[str] = []
    for index, block in enumerate(blocks, start=1):
        text = "\n".join(block.lines)
        parts.append(
            f"{index}\n{format_timestamp(block.start)} --> {format_timestamp(block.end)}\n{text}\n"
        )
    path.write_text("\n".join(parts), encoding="utf-8")


def ffprobe_duration(ffprobe: Path, input_video: Path) -> float:
    output = capture_command(
        [
            str(ffprobe),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(input_video),
        ]
    )
    return float(output)


def write_progress(path: Path | None, completed: int, total: int, phase: str) -> None:
    """Small, text-free snapshot for the parent process; not an ASR checkpoint."""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps({
        "completed_units": completed, "total_units": total,
        "unit": "segments", "phase": phase,
    }), encoding="utf-8")
    os.replace(temporary, path)


def chunk_stem(index: int, seconds: int) -> str:
    return f"chunk_{index + 1:04d}_{index * seconds:06d}s"


def chunk_complete(base: Path) -> bool:
    return not base.with_suffix(".incomplete").exists() and all(
        path.is_file() and path.stat().st_size > 0
        for path in (base.with_suffix(".srt"), base.with_suffix(".txt"))
    )


def prepare_chunk_audio(args, duration: float, count: int) -> set[int]:
    """Decode the first audio stream once. Only this invocation may reuse these WAVs."""
    if not args.first_audio or count < 2:
        return set()
    missing = {
        i for i in range(count)
        if not chunk_complete(args.work_dir / chunk_stem(i, args.chunk_seconds))
    }
    if len(missing) < 2:
        return set()

    write_progress(args.progress_file, 0, count, "extracting")
    # Keep the original timeline correction before resampling. One-second PCM
    # packets let the segment muxer cut exactly at integral chunk boundaries.
    with tempfile.TemporaryDirectory(dir=args.work_dir) as scratch:
        directory = Path(scratch)
        try:
            run_command([
                str(args.ffmpeg), "-nostdin", "-v", "error", "-n",
                "-i", str(args.input_video), "-map", "0:a:0", "-vn",
                "-af", "aresample=async=1:first_pts=0,"
                "aformat=sample_fmts=s16:sample_rates=16000:channel_layouts=mono,"
                f"atrim=duration={duration:.3f},asetnsamples=n=16000:p=0",
                "-c:a", "pcm_s16le", "-f", "segment",
                "-segment_time", str(args.chunk_seconds), "-reset_timestamps", "1",
                str(directory / "%04d.wav"),
            ])
            for i in range(count):
                with wave.open(str(directory / f"{i:04d}.wav"), "rb") as wav:
                    frames = wav.getnframes()
                    limit = args.chunk_seconds * 16000
                    if frames != limit and not (i == count - 1 and 0 < frames <= limit):
                        return set()
        except (RuntimeError, FileNotFoundError, wave.Error, EOFError):
            # Older FFmpeg, unusual timestamps, or audio ending before video:
            # use the proven individual trims and report any errors there.
            return set()
        for i in missing:
            target = args.work_dir / (chunk_stem(i, args.chunk_seconds) + ".wav")
            (directory / f"{i:04d}.wav").replace(target)
    return missing


def windows_memory_gib() -> tuple[float, float]:
    """Available resident memory and Windows commit headroom."""
    if os.name != "nt":
        return 0, 0
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
            ("total_phys", ctypes.c_uint64), ("free_phys", ctypes.c_uint64),
            ("total_commit", ctypes.c_uint64), ("free_commit", ctypes.c_uint64),
            ("total_virtual", ctypes.c_uint64), ("free_virtual", ctypes.c_uint64),
            ("extended_virtual", ctypes.c_uint64),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 0, 0
    return status.free_phys / (1024 ** 3), status.free_commit / (1024 ** 3)


def system_worker_limit() -> int:
    physical, commit = windows_memory_gib()
    if physical >= 6 and commit >= 14:
        return 3
    if physical >= 5 and commit >= 10:
        return 2
    return 1


def worker_count(model: Path, ready: int) -> int:
    """Only enable measured parallelism for independent turbo chunks on one GPU."""
    cap = os.environ.get("TRANSLATION_FLOW_ASR_A_WORKERS", "3")
    if (ready < 2 or model.name.lower() != "ggml-large-v3-turbo.bin"
            or cap not in ("2", "3") or (os.cpu_count() or 1) < 12):
        return 1
    try:
        data = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.free", "--format=csv,noheader,nounits"],
            text=True, errors="replace", timeout=4, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        name, free = data.strip().split(",")
        if not re.search(r"GeForce RTX [345]0\d\d", name):
            return 1
        # Measured turbo peak ~2.3 GiB/child. Leave room for desktop apps,
        # driver allocations and changes since this single snapshot.
        limit = 3 if int(free) >= 11264 else 2 if int(free) >= 8192 else 1
        return min(int(cap), ready, limit, system_worker_limit())
    except (ValueError, OSError, subprocess.SubprocessError):
        return 1


def run_chunks(count: int, workers: int, run: Callable[[int], dict],
               progress_file: Path | None) -> tuple[list[dict], bool]:
    """One progress writer. Stop submitting after a failure and reap active workers."""
    records = {}
    retry_serial = False

    def record(index: int, result: dict) -> None:
        records[index] = result
        write_progress(progress_file, len(records), count,
                       "assembling" if len(records) == count else "recognizing")

    if workers > 1:
        write_progress(progress_file, 0, count, "recognizing")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}
            next_index = 0
            while pending or (not retry_serial and next_index < count):
                while not retry_serial and next_index < count and len(pending) < workers:
                    pending[pool.submit(run, next_index)] = next_index
                    next_index += 1
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    index = pending.pop(future)
                    try:
                        result = future.result()
                    except WhisperMemoryError:
                        retry_serial = True
                    else:
                        record(index, result)

    # Serial by default on small cards. On memory pressure retry only the
    # failed/unstarted chunks once, after every concurrent process has exited.
    for index in range(count):
        if index not in records:
            try:
                record(index, run(index))
            except WhisperMemoryError as exc:
                if retry_serial:
                    raise WhisperFallbackExhausted(str(exc)) from exc
                raise
    return [records[i] for i in range(count)], retry_serial


def main() -> int:
    run_started = time.perf_counter()
    parser = argparse.ArgumentParser(description="Chunked whisper.cpp transcription.")
    parser.add_argument("--input-video", required=True, type=Path)
    parser.add_argument("--first-audio", action="store_true", help="Use audio ordinal zero, matching Whisper C; omit only for legacy checkpoints.")
    parser.add_argument("--output-srt", required=True, type=Path)
    parser.add_argument("--raw-output-srt", required=True, type=Path)
    parser.add_argument("--output-txt", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--ffmpeg", required=True, type=Path)
    parser.add_argument("--ffprobe", required=True, type=Path)
    parser.add_argument("--whisper", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--chunk-seconds", type=int, default=600)
    parser.add_argument("--duration-seconds", type=int, default=0)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--progress-file", type=Path)
    args = parser.parse_args()

    if args.chunk_seconds <= 0:
        raise ValueError("--chunk-seconds must be positive")

    total_duration = ffprobe_duration(args.ffprobe, args.input_video)
    if args.duration_seconds > 0:
        total_duration = min(total_duration, float(args.duration_seconds))

    chunk_count = int(math.ceil(total_duration / args.chunk_seconds))
    write_progress(args.progress_file, 0, chunk_count, "preparing")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    ascii_model = args.work_dir / args.model.name
    hardlink_or_copy(args.model, ascii_model)

    extract_started = time.perf_counter()
    prepared = prepare_chunk_audio(args, total_duration, chunk_count)
    prepare_seconds = time.perf_counter() - extract_started

    workers = worker_count(args.model, len(prepared))

    def process_chunk(chunk_index: int) -> dict:
        chunk_started = time.perf_counter()
        extract_seconds = 0.0
        transcribe_seconds = 0.0
        start = chunk_index * args.chunk_seconds
        length = min(args.chunk_seconds, total_duration - start)
        stem = chunk_stem(chunk_index, args.chunk_seconds)
        wav_path = args.work_dir / f"{stem}.wav"
        out_base = args.work_dir / stem
        srt_path = args.work_dir / f"{stem}.srt"
        txt_path = args.work_dir / f"{stem}.txt"
        incomplete_path = args.work_dir / f"{stem}.incomplete"
        complete = chunk_complete(out_base)
        if complete:
            print(f"[resume] using completed {stem}", flush=True)
        else:
            # A stop may leave nonempty SRT/TXT files. Only a successful Whisper
            # return clears this marker, so resume never accepts a partial pair.
            incomplete_path.write_text("transcription in progress\n", encoding="utf-8")
            for old_path in (srt_path, txt_path):
                if old_path.exists():
                    old_path.unlink()

            if chunk_index not in prepared:
                wav_path.unlink(missing_ok=True)
                extract_started = time.perf_counter()
                write_progress(args.progress_file, chunk_index, chunk_count, "extracting")
                run_command(
                    [
                        str(args.ffmpeg),
                        "-y",
                        # Decode before trimming: ASF/WMV input seeks can land
                        # several seconds late. WAV drops that starting timestamp,
                        # which would make the nominal chunk offset incorrect.
                        "-i",
                        str(args.input_video),
                        "-ss",
                        f"{start:.3f}",
                        "-t",
                        f"{length:.3f}",
                        *(["-map", "0:a:0"] if args.first_audio else []),
                        "-vn",
                        # Keep a delayed audio track on the container timeline.
                        "-af",
                        "aresample=async=1:first_pts=0",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-c:a",
                        "pcm_s16le",
                        str(wav_path),
                    ]
                )
                extract_seconds = time.perf_counter() - extract_started
            transcribe_started = time.perf_counter()
            if workers == 1:
                write_progress(args.progress_file, chunk_index, chunk_count, "recognizing")
            run_command(
                [
                    str(args.whisper),
                    "-m",
                    str(ascii_model),
                    "-f",
                    str(wav_path),
                    "-l",
                    "ja",
                    "-osrt",
                    "-otxt",
                    "-of",
                    str(out_base),
                    "-t",
                    str(min(4, args.threads) if workers > 1 else args.threads),
                    "-bo",
                    "5",
                    "-bs",
                    "5",
                    "-mc",
                    "0",
                    "-np",
                    "--prompt",
                    "Japanese spoken dialogue. Keep proper nouns and short utterances accurate.",
                ]
            )

            transcribe_seconds = time.perf_counter() - transcribe_started
            if workers > 1 and (not srt_path.is_file() or not txt_path.is_file()):
                raise RuntimeError(f"Whisper A did not produce both files for {stem}")
            incomplete_path.unlink()

        return {
            "chunk": chunk_index + 1,
            "start": start,
            "duration": length,
            "srt": str(srt_path),
            "reused": complete,
            "audio_extract_seconds": extract_seconds,
            "transcribe_seconds": transcribe_seconds,
            "current_attempt_wall_seconds": time.perf_counter() - chunk_started,
        }

    recognition_started = time.perf_counter()
    chunks_report, retry_serial = run_chunks(chunk_count, workers, process_chunk, args.progress_file)
    chunk_wall_seconds = time.perf_counter() - recognition_started
    merged_blocks: list[Block] = []
    txt_parts: list[str] = []
    for chunk in chunks_report:
        srt_path = Path(chunk["srt"])
        blocks = parse_srt(srt_path, chunk["start"])
        chunk["blocks"] = len(blocks)
        merged_blocks.extend(blocks)
        txt_path = srt_path.with_suffix(".txt")
        if txt_path.exists():
            txt_parts.append(f"\n\n===== {srt_path.stem} start={chunk['start']:.3f}s =====\n")
            txt_parts.append(txt_path.read_text(encoding="utf-8-sig", errors="replace"))

    merged_blocks.sort(key=lambda block: (block.start, block.end))
    write_srt(args.raw_output_srt, merged_blocks)
    write_srt(args.output_srt, merged_blocks)
    args.output_txt.parent.mkdir(parents=True, exist_ok=True)
    args.output_txt.write_text("".join(txt_parts).strip() + "\n", encoding="utf-8")

    report = {
        "input_video": str(args.input_video),
        "output_srt": str(args.output_srt),
        "raw_output_srt": str(args.raw_output_srt),
        "duration": total_duration,
        "chunk_seconds": args.chunk_seconds,
        "chunks": chunks_report,
        "blocks": len(merged_blocks),
        "model": str(args.model.resolve()),
        "whisper": str(args.whisper.resolve()),
        "current_attempt_wall_seconds": time.perf_counter() - run_started,
        "workers": workers,
        "memory_retry_serial": retry_serial,
        "chunk_wall_seconds": chunk_wall_seconds,
        "single_pass_chunks": len(prepared),
        "audio_prepare_seconds": prepare_seconds,
        "audio_extract_seconds": prepare_seconds + sum(chunk["audio_extract_seconds"] for chunk in chunks_report),
        "transcribe_seconds": sum(chunk["transcribe_seconds"] for chunk in chunks_report),
        "reused_chunks": sum(chunk["reused"] for chunk in chunks_report),
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except WhisperFallbackExhausted as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(errno.ENOMEM)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
