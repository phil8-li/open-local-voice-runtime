#!/usr/bin/env python3
"""The runtime without a model: what a capture thread waits for, what a kill loses, what memory does. Standard library only.

    python bench_runtime.py                        # Time in feed, journal and 8 hours of audio, a few minutes
    python bench_runtime.py --only kills           # Kill a recording process 200 times
    python bench_runtime.py --only soak --minutes 60    # A session at real speed

The engine is a stand-in that hears one numbered word for each marked sample, so a lost, repeated or moved sample changes
the text. Only `feed` and `soak` run at real speed. Prints JSON, and exits with 1 when a sample or a word is wrong.
"""
from __future__ import annotations

import argparse
from array import array
import json
import math
import os
import platform
import random
import subprocess
import sys
import tempfile
import time

from local_voice_runtime import (
    SAMPLE_RATE as R, Commit, EngineHost, EngineInfo, Journal, LiveSession, Problem, Recognition, Spool,
)

LOUD = -1000  # Speech for the detector below. A word is a sample above 1.
WORDS = 30_000


class Listener:
    info = EngineInfo("stand-in")

    def __init__(self, seconds: float = 0) -> None:
        self.seconds = seconds

    def run(self, request):
        time.sleep(self.seconds)
        return Recognition(" ".join(str(value) for value in array("h", request.pcm) if value > 1))

    def close(self) -> None:
        pass


class SlowListener(Listener):
    def __init__(self) -> None:
        super().__init__(0.15)


class SoundDetector:
    frame_samples = 512

    def probability(self, frame: bytes) -> float:
        return 1.0 if any(frame) else 0.0

    def reset(self) -> None:
        pass


def recording(seed: int):
    """Endless seconds of audio: speech with one word a second, and pauses."""
    rng, word = random.Random(seed), 0
    while True:
        for _ in range(rng.randint(1, 25)):
            second = array("h", [LOUD]) * R
            second[rng.randrange(R)] = 2 + word % WORDS
            word += 1
            yield second.tobytes()
        for _ in range(rng.choice((1, 1, 1, 2, 5, 40))):
            yield bytes(2 * R)


class Ledger:
    """Compares the commits with the recording. Keeps none of them."""

    def __init__(self) -> None:
        self.next = self.index = self.words = self.gaps = 0
        self.missing = self.repeated = self.wrong_words = 0

    def add(self, event) -> None:
        if not isinstance(event, Commit):
            return
        self.repeated += event.index < self.index or event.start_sample < self.next
        self.missing += max(0, event.start_sample - self.next)
        self.index, self.next = event.index + 1, event.end_sample
        self.gaps += event.kind == "gap"
        for word in event.text.split():
            self.wrong_words += int(word) != 2 + self.words % WORDS
            self.words += 1

    def faults(self, samples: int, words: int) -> dict[str, int]:
        return {"missing_samples": self.missing + samples - self.next, "repeated_commits": self.repeated,
                "wrong_words": self.wrong_words + abs(words - self.words)}


def times(values: list[float]) -> dict[str, float]:
    values = sorted(values)
    result = {name: round(values[math.ceil(share * len(values)) - 1], 3) for name, share in (("p50", .5), ("p95", .95), ("p99", .99))}
    return {**result, "max": round(values[-1], 3), "n": len(values)}


def memory_mb() -> float | None:
    """What the process holds now, not its peak."""
    try:
        return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])) / 1024
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None


def paced(begin: float, position: float) -> None:
    time.sleep(max(0, begin + position - time.monotonic()))


def feed(_args) -> dict:
    """1,000 calls with 100 ms each, at real speed, while every request keeps the engine busy for 3 s."""
    waits, begin = [], time.monotonic()
    session = LiveSession(lambda: Listener(3), vad=SoundDetector())
    loud, quiet = array("h", [LOUD] * (R // 10)).tobytes(), bytes(R // 5)
    for n in range(1000):
        paced(begin, n / 10)
        start = time.perf_counter()
        taken = session.feed(loud if n % 50 < 40 else quiet)
        waits.append(1000 * (time.perf_counter() - start))
        if not taken:
            raise SystemExit(f"feed refused audio: {session.stats()}")
    session.cancel()
    return {"feed_ms": times(waits)}


def journal(_args) -> dict:
    """1,000 commits, each on disk before append returns."""
    waits = []
    with tempfile.TemporaryDirectory() as folder, Journal.open(folder, "r") as store:
        for n in range(1000):
            commit = Commit(n * R, (n + 1) * R, n, "speech", text="twelve words of text for each commit, as in a real recording " * 2)
            start = time.perf_counter()
            store.append(commit)
            waits.append(1000 * (time.perf_counter() - start))
    return {"journal_append_ms": times(waits)}


def memory(_args) -> dict:
    """Eight hours of audio as fast as the session takes them."""
    ledger, source, words, seen = Ledger(), recording(8), 0, []
    session = LiveSession(Listener, vad=SoundDetector(), on_event=ledger.add)
    start = time.monotonic()
    for second in range(8 * 3600):
        audio = next(source)
        words += any(audio)
        session.feed(audio, timeout=None)
        if second % 600 == 599:
            seen.append(memory_mb())
    session.finish()
    grown = None if None in seen else round(max(seen) - seen[0], 1)
    return {"audio_hours": 8, "times_real_speed": round(8 * 3600 / (time.monotonic() - start)),
            "memory_growth_mb": grown, "faults": ledger.faults(8 * 3600 * R, words)}


def note(seed: int) -> tuple[bytes, int]:
    source = recording(seed)
    seconds = [next(source) for _ in range(40)]
    return b"".join(seconds), sum(map(any, seconds))


def record(folder: str, seed: int) -> None:
    """The process that gets killed. It says how much audio each call to feed accepted."""
    audio, _ = note(seed)
    with Journal.open(folder, "r") as store, Spool(folder, "r") as spool:
        session = LiveSession(lambda: Listener(0.01), vad=SoundDetector(), store=store, spool=spool, recording_id="r")
        at = session.next_sample
        print(at, flush=True)
        while 2 * at < len(audio):
            session.feed(audio[2 * at:2 * at + 3200], start_sample=at, timeout=None)
            at = session.next_sample
            print(at, flush=True)
            time.sleep(0.0004)
        print(session.finish().state, flush=True)


def kills(args) -> dict:
    """SIGKILL at random moments. The next process continues from the journal and the audio on disk."""
    rng, done, recordings = random.Random(9), 0, 0
    total = {"lost_samples": 0, "missing_samples": 0, "repeated_commits": 0, "wrong_words": 0}
    while done < args.kills:
        recordings += 1
        audio, words = note(recordings)
        with tempfile.TemporaryDirectory() as folder:
            accepted, state = 0, ""
            while state != "completed":
                child = subprocess.Popen([sys.executable, __file__, "--record", folder, str(recordings)],
                                         stdout=subprocess.PIPE, text=True)
                total["lost_samples"] += max(0, accepted - int(child.stdout.readline()))
                last = rng.randint(1, 250)
                for n, line in enumerate(child.stdout):
                    if line.strip().isdigit():
                        accepted = int(line)
                    else:
                        state = line.strip()
                    if n == last:
                        child.kill()
                child.stdout.close()
                if child.wait() != 0:
                    done += 1
                elif state != "completed":
                    raise SystemExit(f"A recording ended as {state!r}")
            ledger = Ledger()
            with Journal.open(folder, "r") as store:
                for commit in store.commits():
                    ledger.add(commit)
            for name, value in ledger.faults(len(audio) // 2, words).items():
                total[name] += value
    return {"kills": done, "recordings": recordings, "faults": total}


def soak(args) -> dict:
    """Real speed, an engine process that dies every 5 minutes, and a capture that pauses every 7."""
    ledger, source, words, waits, seen, problems, dead, paused = Ledger(), recording(60), 0, [], [], [], 0, 0
    every = (300, 420) if args.minutes > 10 else (20, 28)
    # A host gives up after max_restarts in 10 minutes. This run ends the engine on purpose, so allow each of those.
    host = EngineHost(SlowListener, isolation="process", max_restarts=600 // every[0] + 1)

    def on_event(event) -> None:
        ledger.add(event)
        if isinstance(event, Problem):
            problems.append(event.code)
            session.resume()

    session = LiveSession(host, vad=SoundDetector(), on_event=on_event)
    begin, seconds = time.monotonic(), round(60 * args.minutes)
    for second in range(seconds):
        if second % every[0] == every[0] - 1 and host._worker is not None:
            host._worker.abort()
            dead += 1
        if second % every[1] == every[1] - 1:
            session.skip(R // 2, "sleep")
            paused += R // 2
        audio = next(source)
        words += any(audio)
        for part in range(10):
            paced(begin, second + part / 10)
            start = time.perf_counter()
            taken = session.feed(audio[3200 * part:3200 * (part + 1)])
            waits.append(1000 * (time.perf_counter() - start))
            if not taken:
                raise SystemExit(f"feed refused audio: {session.stats()}")
        if second % 60 == 59:
            seen.append(memory_mb())
            print(f"{(second + 1) // 60} min, {ledger.index} commits", file=sys.stderr, flush=True)
    report = session.finish()
    host.close()
    return {"minutes": round((time.monotonic() - begin) / 60, 1), "state": report.state, "commits": ledger.index, "words": ledger.words,
            "engine_kills": dead, "named_gaps": ledger.gaps, "problems": problems, "feed_ms": times(waits),
            "memory_mb": None if not seen or None in seen else {"first": round(seen[0], 1), "highest": round(max(seen), 1), "last": round(seen[-1], 1)},
            "faults": ledger.faults(seconds * R + paused, words)}


SUITES = {"feed": feed, "journal": journal, "memory": memory, "kills": kills, "soak": soak}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help=f"names with commas: {', '.join(SUITES)}. Default: feed,journal,memory")
    parser.add_argument("--kills", type=int, default=200)
    parser.add_argument("--minutes", type=float, default=60, help="length of the soak")
    parser.add_argument("--record", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.record:
        record(args.record[0], int(args.record[1]))
        return 0
    names = args.only.split(",") if args.only else ["feed", "journal", "memory"]
    unknown = set(names) - set(SUITES)
    if unknown or args.kills < 1 or not 0 < args.minutes < 24 * 60:
        parser.error(f"unknown suite {', '.join(sorted(unknown))}" if unknown else "expected a positive number")
    result = {"python": platform.python_version(), "machine": platform.platform()}
    if hasattr(os, "getloadavg"):
        result["load_average"] = [round(value, 1) for value in os.getloadavg()]
    failed = False
    for name in names:
        result[name] = SUITES[name](args)
        failed |= any(result[name].get("faults", {}).values())
    print(json.dumps(result, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
