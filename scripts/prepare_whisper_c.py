"""Optional CPU-only preparation for the pinned faster-whisper version."""
import argparse
from pathlib import Path


def has_headroom(duration: float, physical: float, commit: float) -> bool:
    # At 181 minutes the CPU helper used ~3.2 GiB at peak, about five
    # float32 audio buffers. Keep room for the desktop throughout the run.
    audio_gib = duration * 16000 * 4 / (1024 ** 3)
    peak = max(3.0, 5 * audio_gib)
    return physical >= peak + 2 and commit >= peak + 3


def main():
    from transcribe_whisper_chunked import windows_memory_gib

    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    # Measured after A is already running. Leave room for other desktop work.
    if not has_headroom(args.duration, *windows_memory_gib()):
        return

    import numpy as np
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    audio = decode_audio(str(args.source), sampling_rate=16000)
    options = dict(threshold=0.35, min_speech_duration_ms=100,
                   min_silence_duration_ms=500, speech_pad_ms=250)
    chunks = get_speech_timestamps(audio, VadOptions(**options))
    if not chunks:
        return
    intervals = [(item["start"], item["end"]) for item in chunks]
    # Equivalent to collect_chunks(max_duration=inf), with one allocation.
    samples = np.concatenate([audio[start:end] for start, end in intervals])
    np.savez(args.target, audio=samples, source_samples=audio.shape[0],
             intervals=np.asarray(intervals, dtype="int64"), **options)


if __name__ == "__main__":
    main()
