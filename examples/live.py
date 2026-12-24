#!/usr/bin/env python3
"""Live text from a clip or a PCM stream, with an engine that only transcribes finished clips.

    python examples/live.py --demo      # Synthetic tone and a stand-in engine: no model, no microphone.
    python examples/live.py clip.wav    # Your best local engine, at the speed of the recording.
    recorder | python examples/live.py -    # Mono 16 kHz signed 16-bit PCM on standard input.

It prints transcript text, so treat the output like the recording. Nothing is stored or sent.
"""
from __future__ import annotations

import argparse
from array import array
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
import math
from pathlib import Path
import queue
import sys
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
if (REPO_ROOT / "local_voice_runtime").is_dir():
    sys.path.insert(0, str(REPO_ROOT))

from local_voice import InvalidAudioError  # noqa: E402
from local_voice_runtime import (  # noqa: E402
    SAMPLE_RATE, Commit, End, EngineError, EngineHost, EngineInfo, EnergyVad, Event, LiveSession, Partial, Problem,
    Recognition, RecognitionRequest, select_engine,
)

CHUNK = SAMPLE_RATE // 50  # 20 ms, the size a capture callback usually delivers.
SENTENCES = (("go", "forward", "ten", "meters"), ("then", "stop"))


class DemoEngine:
    """Stands in for a model. It says one more word for each 250 ms, so partials grow like real ones."""

    info = EngineInfo("demo")

    def __init__(self) -> None:
        self._starts: list[int] = []

    def run(self, request: RecognitionRequest) -> Recognition:
        heard = len(request.pcm) // 2 // (SAMPLE_RATE // 4)
        if not any(request.pcm):
            return Recognition("")  # The warm-up request is silence.
        if request.start_sample not in self._starts:
            self._starts.append(request.start_sample)
        words = SENTENCES[self._starts.index(request.start_sample) % len(SENTENCES)]
        return Recognition(" ".join(words[:max(1, heard)]))

    def close(self) -> None:
        pass


def demo_audio() -> Iterator[bytes]:
    """Two tones of the length of a short sentence, with pauses."""
    track = [(0.4, 0), (1.4, 9000), (0.8, 0), (0.9, 9000), (0.7, 0)]
    pcm = array("h", (
        round(peak * math.sin(2 * math.pi * 220 * n / SAMPLE_RATE))
        for seconds, peak in track for n in range(round(seconds * SAMPLE_RATE))
    ))
    if sys.byteorder == "big":
        pcm.byteswap()
    data = pcm.tobytes()
    for at in range(0, len(data), 2 * CHUNK):
        yield data[at:at + 2 * CHUNK]


def show(event: Event) -> None:
    if isinstance(event, Partial):
        print(f"  ... {event.stable}[{event.pending}]", flush=True)
    elif isinstance(event, Commit):
        seconds = f"{event.start_sample / SAMPLE_RATE:7.2f}-{event.end_sample / SAMPLE_RATE:.2f} s"
        if event.kind == "speech":
            print(f"{seconds}  {event.text}", flush=True)
        elif event.kind == "gap":
            print(f"{seconds}  (missing audio: {event.reason})", flush=True)
    elif isinstance(event, Problem):
        print(f"{event.code}: {event.hint}", file=sys.stderr, flush=True)
    elif isinstance(event, End):
        print(f"{event.state}: {event.end_sample / SAMPLE_RATE:.2f} s, {event.gaps} gaps", flush=True)


def paced(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Deliver audio at the speed of a microphone."""
    start, sent = time.monotonic(), 0
    for pcm in chunks:
        yield pcm
        sent += len(pcm) // 2
        time.sleep(max(0, start + sent / SAMPLE_RATE - time.monotonic()))


def load(host: EngineHost) -> EngineInfo | EngineError:
    """Wait for the model. A session also accepts audio while it loads, but the first text then comes late."""
    answer: queue.SimpleQueue[EngineInfo | EngineError] = queue.SimpleQueue()
    host.start(answer.put)
    return answer.get()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("audio", nargs="?", help="WAV file, or - for PCM on standard input")
    source.add_argument("--demo", action="store_true", help="synthetic audio and a stand-in engine")
    parser.add_argument("--engine", default="auto", help="engine name from `local-voice-live doctor`")
    args = parser.parse_args()

    with ExitStack() as cleanup:  # Closes the file and the engine on every way out.
        if args.demo:
            engine, vad, chunks = DemoEngine, EnergyVad(), paced(demo_audio())
        else:
            try:
                engine, vad = select_engine(args.engine), None
            except EngineError as error:
                print(f"{error.detail}. {error.hint}", file=sys.stderr)
                return 2
            if args.audio == "-":
                # Waits for a whole chunk. The last one can be shorter: feed() can carry half a sample.
                chunks = iter(lambda: sys.stdin.buffer.read(2 * CHUNK), b"")
            else:
                from local_voice_runtime import open_audio
                try:
                    audio = cleanup.enter_context(open_audio(args.audio))
                except InvalidAudioError as error:
                    print(f"This file cannot be read as WAV audio: {error}", file=sys.stderr)
                    return 2
                except OSError as error:
                    print(f"The file did not open: {error.strerror}", file=sys.stderr)
                    return 2
                chunks = paced(audio.read(chunk_samples=CHUNK))

        host = EngineHost(engine)  # Many sessions can share one host, and so one loaded model.
        cleanup.callback(host.close)
        loaded = load(host)
        if isinstance(loaded, EngineError):
            print(f"{loaded.detail}. {loaded.hint}", file=sys.stderr)
            return 2
        print(f"Engine: {loaded.name}", file=sys.stderr)
        session = LiveSession(host, vad=vad, on_event=show)
        try:
            try:
                for pcm in chunks:
                    # A file can wait for room. A microphone cannot: use timeout=0 and overflow="gap" there.
                    if not session.feed(pcm, timeout=None):
                        break
            except KeyboardInterrupt:
                pass  # Ctrl+C ends the recording. What was heard still becomes text.
            report = session.finish()
        finally:
            session.cancel()  # Changes nothing after a complete finish.
        return 0 if report.state == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
