"""Real FFmpeg audio timing; Whisper is replaced by a tone detector."""
from contextlib import redirect_stdout
import array
import io
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from scripts import transcribe_whisper_chunked as chunks


class ChunkAudioTimingTests(unittest.TestCase):
    def test_one_pass_preserves_completed_audio_and_rejects_short_middle_piece(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            args = SimpleNamespace(first_audio=True, chunk_seconds=1, work_dir=root,
                                   input_video=root / "input", ffmpeg="ffmpeg", progress_file=None)
            first = root / "chunk_0001_000000s"
            for ext in (".srt", ".txt", ".wav"):
                first.with_suffix(ext).write_bytes(b"completed")
            second = root / "chunk_0002_000001s"
            for ext in (".srt", ".txt", ".incomplete"):
                second.with_suffix(ext).write_bytes(b"interrupted")

            def produce(command):
                for index, samples in enumerate((16000, middle, 8000)):
                    path = Path(command[-1]).parent / f"{index:04d}.wav"
                    with wave.open(str(path), "wb") as stream:
                        stream.setparams((1, 2, 16000, 0, "NONE", ""))
                        stream.writeframes(bytes(samples * 2))

            with patch.object(chunks, "run_command", side_effect=produce):
                middle = 15999
                self.assertEqual(set(), chunks.prepare_chunk_audio(args, 2.5, 3))
                self.assertFalse(second.with_suffix(".wav").exists())
                middle = 16000
                self.assertEqual({1, 2}, chunks.prepare_chunk_audio(args, 2.5, 3))
            self.assertEqual(b"completed", first.with_suffix(".wav").read_bytes())
            self.assertTrue(second.with_suffix(".incomplete").exists())
            self.assertTrue(second.with_suffix(".wav").is_file())
            self.assertTrue((root / "chunk_0003_000002s.wav").is_file())

    def test_delayed_audio_stays_on_media_timeline_across_chunks(self):
        tool_root = os.environ.get("ASR_TIMING_TOOL_ROOT")
        if not tool_root:
            self.skipTest("ASR_TIMING_TOOL_ROOT is not set")
        ffmpeg = Path(tool_root) / "ffmpeg.exe"
        ffprobe = ffmpeg.with_name("ffprobe.exe")
        if not ffmpeg.is_file() or not ffprobe.is_file():
            self.skipTest("FFmpeg and FFprobe are required")

        def execute(args):
            result = subprocess.run(args, capture_output=True, timeout=30)
            if result.returncode:
                self.fail(result.stderr.decode(errors="replace")[-2000:])

        for extension, video_codec, audio_codec in (
            ("wmv", "wmv2", "wmav2"),
            ("mp4", "mpeg4", "aac"),
        ):
            with self.subTest(container=extension), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                source = root / f"source.{extension}"
                # Tones at 2.25, 6.25 and 10.25 s on the *container* clock.
                # The audio stream itself starts 1.25 s after the video.
                execute([
                    str(ffmpeg), "-v", "error", "-nostdin", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=11",
                    "-itsoffset", "1.25", "-f", "lavfi", "-i",
                    r"aevalsrc=0.5*sin(2*PI*997*t)*between(mod(t\,4)\,1\,1.25):s=48000:d=9.75",
                    "-c:v", video_codec, "-c:a", audio_codec, str(source),
                ])
                model = root / "fake-model.bin"
                model.write_bytes(b"not a model")
                measured_durations = []
                ffmpeg_calls = []

                def command(args):
                    if args[0] == str(ffmpeg):
                        ffmpeg_calls.append(args)
                        execute(args)
                        return
                    self.assertEqual("fake-whisper", args[0])
                    wav_path = Path(args[args.index("-f") + 1])
                    with wave.open(str(wav_path), "rb") as wav:
                        self.assertEqual((1, 16000, 2),
                                         (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()))
                        samples = array.array("h", wav.readframes(wav.getnframes()))
                    measured_durations.append(len(samples) / 16000)
                    active = [i / 16000 for i in range(0, len(samples) - 159, 160)
                              if math.sqrt(sum(float(v) ** 2 for v in samples[i:i+160]) / 160) > 1000]
                    self.assertTrue(active, "the requested chunk must retain its tone")
                    prefix = Path(args[args.index("-of") + 1])
                    chunks.write_srt(prefix.with_suffix(".srt"), [
                        chunks.Block(active[0], active[-1] + .01, ["tone"]),
                    ])
                    prefix.with_suffix(".txt").write_text("tone", encoding="utf-8")

                report = root / "report.json"
                argv = ["transcribe", "--report", str(report), "--input-video", str(source), "--first-audio",
                        "--output-srt", str(root / "A.srt"),
                        "--raw-output-srt", str(root / "A.raw.srt"),
                        "--output-txt", str(root / "A.txt"),
                        "--work-dir", str(root / "work"),
                        "--ffmpeg", str(ffmpeg), "--ffprobe", str(ffprobe),
                        "--whisper", "fake-whisper", "--model", str(model),
                        "--chunk-seconds", "4", "--duration-seconds", "11"]
                with patch.object(sys, "argv", argv), \
                     patch.object(chunks, "run_command", side_effect=command), \
                     redirect_stdout(io.StringIO()):
                    self.assertEqual(0, chunks.main())

                self.assertEqual(1, len(ffmpeg_calls))
                self.assertEqual(3, json.loads(report.read_text(encoding="utf-8"))["single_pass_chunks"])
                self.assertEqual([4.0, 4.0, 3.0], measured_durations)
                # Compare every sample against the original output-seek trims.
                for i, length in enumerate((4, 4, 3)):
                    reference = root / f"reference-{i}.wav"
                    execute([
                        str(ffmpeg), "-v", "error", "-i", str(source),
                        "-ss", str(i * 4), "-t", str(length), "-map", "0:a:0",
                        "-vn", "-af", "aresample=async=1:first_pts=0",
                        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(reference),
                    ])
                    actual = root / "work" / f"chunk_{i + 1:04d}_{i * 4:06d}s.wav"
                    with wave.open(str(actual), "rb") as a, wave.open(str(reference), "rb") as r:
                        self.assertTrue(a.readframes(a.getnframes()) == r.readframes(r.getnframes()),
                                        f"chunk {i} PCM changed")
                cues = chunks.parse_srt(root / "A.srt", 0)
                self.assertEqual(3, len(cues))
                for cue, expected in zip(cues, (2.25, 6.25, 10.25)):
                    self.assertAlmostEqual(expected, cue.start, delta=.10)


if __name__ == "__main__":
    unittest.main()
