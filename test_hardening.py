"""Tests for audio and words that must not get lost, repeated or hidden. No model, no network, synthetic data only.

VOICE_SEAM_TRACKS and VOICE_PAUSE_SCHEDULES set how many random recordings the two models try (20000 and 10000 for a
full run). The build of 0.1.0 comes from the Git history; without it those comparisons are skipped, except in CI.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import bench_wer_cer
import local_voice as voice
from local_voice import DecodeSession, InvalidAudioError, LongAudioSession, SampleRange, TimedWord

ROOT = Path(__file__).resolve().parent
BASELINE = "63d456aac28a8795c0b2a7e34dbd5b881a942fc7"  # 0.1.0
SECOND = b"\x80\x11" * voice.SAMPLE_RATE
NODE = shutil.which("node")


def baseline() -> ModuleType:
    """The local_voice.py of 0.1.0."""
    try:
        source = subprocess.run(["git", "show", f"{BASELINE}:local_voice.py"], cwd=ROOT, check=True,
                                capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError):
        if os.environ.get("CI"):
            raise
        raise unittest.SkipTest("needs the full Git history") from None
    module = ModuleType("local_voice_0_1_0")
    sys.modules[module.__name__] = module
    exec(compile(source, "local_voice_0_1_0.py", "exec"), module.__dict__)
    return module


def node(script: str, *args: str):
    """Run a script against the built TypeScript package, as `api`, and return the JSON it prints."""
    if NODE is None:
        raise unittest.SkipTest("node is required")
    source = f"import * as api from {json.dumps((ROOT / 'dist' / 'index.js').as_uri())};\n{script}"
    done = subprocess.run([NODE, "--input-type=module", "-e", source, *args], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


# --- Word tracks with a known truth: two passes hear the same word at other times, or one of them does not hear it ---

RATE = 16000
LOUD, REST = b"\x80\x11", b"\x05\x00"
NAMES = [a + b for a in ("ka", "lo", "mi", "ne", "ru", "so", "ti", "va", "wo", "ze") for b in ("", "n", "ra", "st", "li", "po")]


@dataclass(frozen=True)
class Said:
    start: int
    end: int
    text: str
    # (start error, end error, heard) for the first and for every later pass.
    passes: tuple[tuple[int, int, bool], ...]


def track(rng: random.Random, seconds: float, *, jitter: int, missing: float) -> list[Said]:
    words, at, end = [], rng.randint(1000, 6000), int(seconds * RATE)
    repeat = 0
    text = ""
    while True:
        if repeat:
            repeat -= 1
        else:
            text = rng.choice(NAMES)
            repeat = rng.choice((1, 1, 2, 3)) if rng.random() < 0.12 else 0
        size = rng.randint(2400, 7200) if len(text) > 2 else rng.randint(1920, 4800)
        if at + size > end:
            return words
        lost = rng.randrange(2) if rng.random() < missing else -1
        words.append(Said(at, at + size, text, tuple(
            (rng.randint(-jitter, jitter), rng.randint(-jitter, jitter), lost != turn) for turn in range(2))))
        pause = rng.random()
        at += size + (0 if pause < .35 else rng.randint(160, 2400) if pause < .9 else rng.randint(4800, 9600))


def audio(words: list[Said], seconds: float) -> bytes:
    out, at = [], 0
    for word in words:
        out += [REST * (word.start - at), LOUD * (word.end - word.start)]
        at = word.end
    return b"".join(out) + REST * (int(seconds * RATE) - at)


def engine(module, words: list[Said], ids: bool):
    @dataclass(frozen=True)
    class Heard(module.TimedWord):
        number: int = -1
        whole: bool = True

    class Engine:
        session = None

        def __init__(self):
            self.seen = [0] * len(words)

        def recognize(self, pcm, *, initial_prompt):
            origin = self.session._confirmed - len(self.session._context) // 2
            stop = origin + len(pcm) // 2
            found = []
            for number, word in enumerate(words):
                a, b = max(origin, word.start), min(stop, word.end)
                if b - a < 640:
                    continue
                early, late, heard = word.passes[min(self.seen[number], 1)]
                self.seen[number] += 1
                if not heard:
                    continue
                whole = b - a >= .75 * (word.end - word.start)
                # The audio ends inside a word: the reading ends there too.
                a = a if a > word.start else a + early
                b = b if b < word.end else b + late
                found.append([a, max(a + 320, b), number, whole])
            # One pass gives words in order without overlap.
            for left, right in zip(found, found[1:]):
                if left[1] > right[0]:
                    middle = min(max((left[1] + right[0]) // 2, left[0] + 160), right[1] - 160)
                    left[1] = right[0] = middle
            for a, b, number, whole in found:
                a, b = max(0, a - origin), min(stop - origin, b - origin)
                if a >= b:
                    continue
                text = words[number].text
                yield Heard(a, b, " " + (text if whole else text[:1]),
                            f"w{number}" if ids else None, number, whole)
    return Engine()


def run(module, words, pcm, *, ids, segment, overlap):
    source = engine(module, words, ids)
    segments = []
    session = module.LongAudioSession(source, segment_seconds=segment, overlap_seconds=overlap,
                                      on_segment=segments.append, collect_text=False)
    source.session = session
    session.feed(pcm)
    state = session.finish()
    assert state.state == "completed" and state.confirmed_range.end_sample * 2 == len(pcm), state
    said = [word for part in segments for word in part.words]
    cuts = [part.end_sample for part in segments[:-1]]
    return said, cuts


def score(said, words):
    """Equal words in a row count as one group: a reader cannot tell which of them is missing."""
    group, groups = [], 0
    for before, word in zip([None, *words], words):
        groups += before is None or before.text != word.text
        group.append(groups - 1)
    balance = [0] * groups
    for number in group:
        balance[number] -= 1
    pieces = set()
    for word in said:
        if word.whole:
            balance[group[word.number]] += 1
        else:
            pieces.add(word.number)
    order = [group[word.number] for word in said]
    return {
        "lost": Counter({at: -n for at, n in enumerate(balance) if n < 0}),
        "repeated": sum(n for n in balance if n > 0),
        # The words of which no whole reading is there, as (group, number).
        "unheard": {(group[at], at) for at in range(len(words))} - {(group[w.number], w.number) for w in said if w.whole},
        "fragments": len(pieces & {word.number for word in said if word.whole}),
        "disorder": sum(a > b for a, b in zip(order, order[1:])),
    }


def newly_lost(now, before) -> int:
    """Words that `before` had and `now` has not. A repeat that hid a missing neighbour does not count as a word."""
    gone = Counter(group for group, _ in now["unheard"] - before["unheard"])
    return sum(min(n, gone[group]) for group, n in (now["lost"] - before["lost"]).items())


def case(seed: int, jitter_ms: int = 150, missing: float = .04):
    rng = random.Random(seed)
    seconds = rng.uniform(9, 16)
    words = track(rng, seconds, jitter=rng.choice((0, jitter_ms // 3, jitter_ms)) * 16, missing=missing)
    return words, audio(words, seconds), dict(ids=rng.random() < .25, segment=rng.choice((4, 5, 6)), overlap=rng.uniform(.5, 2))


class PausedHost:
    """One random host around LongAudioSession. It knows which bytes it captured, offered and delivered.

    A correct host keeps what was refused and offers it again, in any of the usual ways. A careless one drops a
    chunk that the session already refused.
    """

    def __init__(self, module, seed: int) -> None:
        self.rng = rng = random.Random(seed)
        self.careless = rng.random() < .5
        self.audio = rng.randbytes(2 * 60_000)
        self.captured = 0
        self.queue: list[tuple[int, int]] = []  # Captured, not consumed.
        self.offered: list[tuple[int, int]] = []
        self.taken: list[tuple[int, int]] = []
        self.dropped = False
        faults = random.Random(seed + 1)

        class Engine:
            def recognize(self, pcm, *, initial_prompt):
                if faults.random() < .15:
                    raise TimeoutError
                return ()

        self.session = module.LongAudioSession(Engine(), segment_seconds=.5, overlap_seconds=rng.choice((0, .1)))

    def offer(self, start: int, end: int) -> bool:
        """Offer [start, end). True when all of it was consumed."""
        used = self.session.feed(self.audio[start:end])
        self.offered.append((start, end))
        if used:
            self.taken.append((start, start + used))
            rest = [(max(a, start + used) if a < start + used <= b else a, b) for a, b in self.queue]
            self.queue = [(a, b) for a, b in rest if a < b and not (start <= a and b <= start + used)]
        return used == end - start

    def capture(self) -> tuple[int, int]:
        size = 2 * self.rng.randint(20, 3000) + (self.rng.random() < .1)
        chunk = self.captured, min(self.captured + size, len(self.audio) - 1)
        self.captured = chunk[1]
        return chunk

    def whole(self) -> bool:
        return all(before[1] == after[0] for before, after in zip(self.queue, self.queue[1:]))

    def drain(self) -> None:
        while self.queue and self.session.progress().state == "recording":
            start, end = self.queue[0]
            how = self.rng.random()
            if how < .3 and end - start > 40:  # A part of the first chunk.
                end = start + self.rng.randint(20, end - start)
            elif how < .5:  # Everything that waits, in one call.
                for a, b in self.queue[1:]:
                    if a == end:
                        end = b
            self.offer(start, end)

    def step(self) -> None:
        paused = self.session.progress().state == "recoverable"
        act = self.rng.random()
        if act < .1:
            self.session.interrupt("offline")
        elif act < .45 and self.captured < len(self.audio) - 6100:
            chunk = self.capture()
            if chunk[0] == chunk[1]:
                return
            if paused and self.careless and self.rng.random() < .3:
                self.offer(*chunk)  # Refused, and the host forgets it.
                self.dropped = True
            else:
                self.queue.append(chunk)
                if paused:
                    # In order: what follows audio that the session has seen, or all that waits.
                    seen = chunk[0] in {end for _, end in self.offered}
                    self.offer(chunk[0] if seen and self.rng.random() < .7 or not self.whole() else self.queue[0][0], chunk[1])
                else:
                    self.drain()
        elif paused and self.queue and act < .7:  # Again: the first, the last, or each one in turn.
            for chunk in self.rng.choice((self.queue[:1], self.queue[-1:], self.queue)):
                self.offer(*chunk)
        elif paused:
            self.session.resume()
            self.drain()

    def finish(self):
        for _ in range(60):
            self.drain()
            result = self.session.finish()
            if result.state != "recoverable" or (result.reason == "missing-input" and not self.queue):
                return result
            self.session.resume()
        raise AssertionError("the session never ended")

    def undelivered(self) -> int:
        """Bytes that were offered and never consumed."""
        seen = bytearray(self.captured)
        for start, end in self.offered:
            seen[start:end] = b"\1" * (end - start)
        for start, end in self.taken:
            seen[start:end] = bytes(end - start)
        return sum(seen)


# --- Tests ---


class Script:
    """An engine that returns prepared words, or raises prepared errors, call after call."""

    def __init__(self, *results) -> None:
        self.results = list(results)

    def recognize(self, pcm, *, initial_prompt):
        result = self.results.pop(0) if self.results else ()
        if isinstance(result, BaseException):
            raise result
        return result


def ms(start: float, end: float, text: str, event_id: str | None = None) -> TimedWord:
    return TimedWord(round(start * 16), round(end * 16), " " + text, event_id)


class SeamTests(unittest.TestCase):
    def heard(self, *results, seconds=8, **options):
        session = LongAudioSession(Script(*results), segment_seconds=5, **options)
        session.feed(SECOND * seconds)
        return session.finish().text

    def test_jitter_does_not_repeat_a_committed_word(self):
        # The second window starts at 4 s. "hello" ends at 4.95 s in the first pass and at 5.05 s in the second.
        self.assertEqual(self.heard([ms(4500, 4950, "hello")], [ms(500, 1050, "Hello,"), ms(1200, 1800, "world")]),
                         "hello world")

    def test_a_real_repeat_stays(self):
        first = [ms(4000, 4200, "no"), ms(4300, 4500, "no"), ms(4600, 4900, "no")]
        again = [ms(20, 180, "no"), ms(320, 520, "no"), ms(650, 1050, "no")]
        self.assertEqual(self.heard(first, [*again, ms(1100, 1300, "no")]), "no no no no")
        self.assertEqual(self.heard(first, again), "no no no")
        # The last "no" of the first pass is not heard again. The new one keeps its place.
        self.assertEqual(self.heard(first, [*again[:2], ms(1000, 1200, "no")]), "no no no no")
        # Same time, other text: another word.
        self.assertEqual(self.heard([ms(4500, 4950, "hello")], [ms(500, 1050, "yellow")]), "hello yellow")

    def test_ids_live_as_long_as_the_overlap(self):
        commits = []
        session = LongAudioSession(Script([ms(4600, 4950, "alpha", "w1")], [ms(400, 2600, "alpha", "w1")]),
                                   segment_seconds=5, overlap_seconds=2, on_segment=commits.append)
        session.feed(SECOND * 5)
        session._pending.extend(bytes(16000))
        session._commit(8000)  # A short silence between the two readings.
        session.feed(SECOND * 3)
        self.assertEqual(session.finish().text, "alpha")
        self.assertEqual([len(commit.words) for commit in commits], [1, 0, 0])
        # Two IDs are two words, also with equal text and time.
        self.assertEqual(self.heard([ms(4500, 4950, "no", "a")], [ms(500, 1050, "no", "b")]), "no no")

    def test_a_word_before_a_moved_cut_survives_when_the_next_window_misses_it(self):
        # The last word touches the forced cut, so the cut moves before it and the next window hears it again.
        first = [ms(3000, 3400, "one"), ms(4600, 5000, "two")]
        self.assertEqual(self.heard(first, [ms(1000, 1400, "two"), ms(2000, 2300, "three")]), "one two three")
        self.assertEqual(self.heard(first, [ms(2000, 2300, "three")]), "one two three")
        self.assertEqual(self.heard(first, (), overlap_seconds=0), "one two")
        # A neighbor that overlaps the last word a little stays in the first segment.
        self.assertEqual(self.heard([ms(4300, 4650, "one"), ms(4600, 5000, "two")], [ms(1000, 1400, "two")]), "one two")

    def test_random_tracks_against_the_truth_and_0_1_0(self):
        old = baseline()
        old._quiet = voice._quiet  # Same answers, 50 times faster.
        before, after = Counter(), Counter()
        for seed in range(int(os.environ.get("VOICE_SEAM_TRACKS", "600"))):
            words, pcm, options = case(seed)
            was = score(run(old, words, pcm, **options)[0], words)
            now = score(run(voice, words, pcm, **options)[0], words)
            with patch.object(voice, "_heard_again", lambda *_: set()):
                never = score(run(voice, words, pcm, **options)[0], words)
            self.assertEqual(newly_lost(now, never), 0, f"seed {seed}: a new word was taken for a repeat")
            for total, result in ((before, was), (after, now)):
                total["words"] += len(words)
                total["lost"] += sum(result["lost"].values())
                total["repeated"] += result["repeated"]
                total["pieces"] += result["fragments"]
                total["disorder"] += result["disorder"]
        self.assertGreater(before["repeated"], 100)
        self.assertLess(after["repeated"], .1 * before["repeated"], (before, after))
        self.assertLess(after["lost"], before["lost"])
        self.assertLess(after["pieces"], .2 * before["pieces"])
        self.assertEqual(after["disorder"], 0)

    def test_5000_random_inputs_give_the_commits_of_0_1_0_without_repeats(self):
        old = baseline()
        old._quiet = voice._quiet

        def drive(module, seed):
            rng = random.Random(seed)
            limit = rng.choice((8000, 16000, 24000))
            overlap = rng.choice((0, limit // 8, limit // 2))
            raw = []

            class Engine:
                calls = 0

                def recognize(self, pcm, *, initial_prompt):
                    self.calls += 1
                    dice, size = random.Random(seed * 1000 + self.calls), len(pcm) // 2
                    origin = session._confirmed - len(session._context) // 2
                    words, at = [], dice.randrange(1500)
                    while at < size - 400:  # Never within 20 ms of the end: there 0.2 moves the cut on purpose.
                        end = min(size - 321, at + dice.randint(50, 4000))
                        if end <= at:
                            break
                        words.append(module.TimedWord(at, end, dice.choice((" a", " b", "c")),
                                                      dice.choice((None, None, f"id{origin + at}"))))
                        at = end + dice.randrange(2500)
                    raw.append([(origin + word.start_sample, origin + word.end_sample, word.text) for word in words])
                    dice.shuffle(words)
                    return words

            commits = []
            session = module.LongAudioSession(Engine(), segment_seconds=limit / 16000, overlap_seconds=overlap / 16000,
                                              on_segment=commits.append)
            blocks = [struct.pack("<h", rng.choice((0, 40, 3000))) * 400 for _ in range(rng.randrange(5, 160))]
            pcm = b"".join(blocks) + b"\1" * rng.choice((0, 0, 0, 2))
            at = 0
            while at < len(pcm):
                at += session.feed(pcm[at:at + rng.randrange(1, 30000)])
            result = session.finish()
            return commits, result, raw, overlap

        repeats = 0
        for seed in range(5000):
            (was, end_was, raw_was, overlap), (now, end_now, raw_now, _) = drive(old, seed), drive(voice, seed)
            self.assertEqual(raw_was, raw_now, seed)  # The same windows, so the same cuts.
            self.assertEqual([(c.segment_index, c.start_sample, c.end_sample) for c in was],
                             [(c.segment_index, c.start_sample, c.end_sample) for c in now], seed)
            self.assertEqual((end_was.state, end_was.confirmed_range.end_sample),
                             (end_now.state, end_now.confirmed_range.end_sample), seed)
            earlier = []
            for before, after in zip(was, now):
                left = [replace(word) for word in map(plain, after.words)]
                for word in map(plain, before.words):
                    if left and left[0] == word:
                        left.pop(0)
                        continue
                    # Only a word that crosses the cut and shares time with an equal, committed word may go.
                    repeats += 1
                    self.assertEqual(word.start_sample, before.start_sample, seed)
                    self.assertTrue(any(
                        old_word.text == word.text and old_word.end_sample > before.start_sample - overlap
                        for old_word in earlier), seed)
                self.assertEqual(left, [], seed)
                self.assertEqual(after.text, "".join(word.text for word in after.words).strip())
                earlier += map(plain, before.words)
        self.assertGreater(repeats, 100)


def plain(word) -> TimedWord:
    return TimedWord(word.start_sample, word.end_sample, word.text, word.event_id)


class PausedFeedTests(unittest.TestCase):
    def paused(self, *results):
        session = LongAudioSession(Script(*results), segment_seconds=5)
        self.assertEqual(session.feed(noise(0, 5)), len(SECOND) * 5)
        session.interrupt("offline")
        return session

    def test_a_skipped_chunk_is_a_gap(self):
        session = self.paused()
        self.assertEqual(session.feed(noise(5, 6)), 0)
        self.assertEqual(session.feed(noise(6, 7)), 0)
        session.resume()
        session.feed(noise(6, 7))  # The host lost the chunk before it.
        result = session.finish()
        self.assertEqual((result.state, result.reason), ("recoverable", "missing-input"))
        self.assertEqual(result.gaps[0].end_sample, 7 * 16000)
        session.resume()
        session.feed(noise(5, 6))  # Found again: now all audio was heard.
        self.assertEqual(session.finish().state, "completed")

    def test_a_retry_is_not_new_audio(self):
        for offers in ([(5, 6), (5, 6)], [(5, 6), (5, 8)], [(5, 8), (5, 6)], [(5, 6), (6, 7), (5, 7)],
                       [(5, 6), (6, 7), (5, 6), (6, 7)], [(5, 7), (6, 7), (6, 8)]):
            with self.subTest(offers=offers):
                session = self.paused()
                for offer in offers:
                    self.assertEqual(session.feed(noise(*offer)), 0)
                end = max(end for _, end in offers)
                self.assertEqual(session.progress().input_range, SampleRange(0, end * 16000))
                session.resume()
                session.feed(noise(5, 9))
                result = session.finish()
                self.assertEqual((result.state, result.confirmed_range.end_sample), ("completed", 9 * 16000))

    def test_an_unconsumed_rest_counts_once(self):
        session = LongAudioSession(Script((), TimeoutError()), segment_seconds=5)
        used = session.feed(noise(0, 12))
        self.assertEqual(used, 9 * len(SECOND))
        self.assertEqual(session.feed(noise(9, 12)), 0)
        self.assertEqual(session.feed(noise(12, 13)), 0)
        session.resume()
        session.feed(noise(9, 12))
        self.assertEqual(session.finish().reason, "missing-input")
        session.resume()
        session.feed(noise(12, 13))
        self.assertEqual(session.finish().confirmed_range, SampleRange(0, 13 * 16000))

    def test_refused_audio_is_bounded_and_forgotten(self):
        session = self.paused()
        for second in range(5, 70):
            session.feed(noise(second, second + 1))
        self.assertEqual(len(session._refused), 60 * len(SECOND))
        self.assertEqual(session.progress().input_range.end_sample, 70 * 16000)
        session.resume()
        for second in range(5, 71):
            session.feed(noise(second, second + 1))
        self.assertEqual(session.finish().confirmed_range, SampleRange(0, 71 * 16000))
        session = self.paused()  # The same outage, and the host offers its whole backlog each time.
        for second in range(60, 72, 3):
            session.feed(noise(5, second))
        self.assertEqual(session.progress().input_range.end_sample, 69 * 16000)
        session.resume()
        self.assertEqual(session.feed(noise(5, 71)), 66 * len(SECOND))
        self.assertEqual(session.finish().state, "completed")
        session = self.paused()
        session.feed(noise(5, 6))
        session.cancel()
        self.assertFalse(session._refused)

    def test_start_sample_is_exact(self):
        session = self.paused()
        silence = bytes(len(SECOND))  # Equal chunks, which only their position tells apart.
        self.assertEqual(session.feed(silence, start_sample=5 * 16000), 0)
        self.assertEqual(session.feed(silence, start_sample=6 * 16000), 0)
        self.assertEqual(session.progress().input_range.end_sample, 7 * 16000)
        session.resume()
        self.assertEqual(session.feed(silence, start_sample=6 * 16000), 0)  # The second before it is missing.
        self.assertEqual(session.finish().reason, "missing-input")
        session.resume()
        self.assertEqual(session.feed(silence * 2, start_sample=5 * 16000), 2 * len(silence))
        self.assertEqual(session.feed(silence, start_sample=6 * 16000), len(silence))  # Known: consumed, not used.
        self.assertEqual(session.feed(silence * 2, start_sample=6 * 16000), 2 * len(silence))
        self.assertEqual(session.finish().confirmed_range, SampleRange(0, 8 * 16000))

    def test_bad_positions_change_nothing(self):
        session = self.paused()
        before = session.progress()
        for bad in (-1, 1.0, True, "0"):
            with self.assertRaises(ValueError):
                session.feed(SECOND, start_sample=bad)
            with self.assertRaises(ValueError):
                session.finish(end_sample=bad)
        self.assertEqual(session.progress(), before)

    def test_half_a_sample_before_a_known_position(self):
        session = LongAudioSession(Script(), segment_seconds=5)
        session.feed(noise(0, 1)[:-1])
        self.assertEqual(session.feed(noise(0, 2), start_sample=0), 2 * len(SECOND))
        self.assertEqual(bytes(session._pending), noise(0, 2))
        self.assertEqual(session.finish().state, "completed")

    def test_half_a_sample_at_the_next_position_is_replaced(self):
        whole = noise(0, 1)
        for first, again, start in ((b"\xaa", whole, 0), (whole[:-1], whole[-2:], 15999), (whole[:21], whole[20:200], 10)):
            heard = []
            with patch.object(voice, "_quiet", lambda data: heard.append(data) or True):
                session = LongAudioSession(Script(), segment_seconds=5)
                session.feed(first)
                self.assertEqual(session.feed(again, start_sample=start), len(again))
                self.assertEqual(session.finish().state, "completed")
            self.assertEqual(b"".join(heard), whole[:2 * start] + again)
        # The same after a pause, when the session compares what it consumes.
        session = LongAudioSession(Script(), segment_seconds=5)
        session.feed(whole[:21])
        session.interrupt("offline")
        session.feed(whole[21:])
        session.resume()
        session.feed(whole[21:41])
        self.assertEqual(session.feed(whole[40:], start_sample=20), len(whole) - 40)
        self.assertEqual(session.finish().state, "completed")

    def test_refused_audio_can_come_back_in_any_order_and_size(self):
        a, b, c = noise(5, 6), noise(6, 7), noise(7, 8)
        short = b[:10]
        for name, offers, backlog in (
            ("an older chunk, then a longer retry", (a, b, a, b + c), a + b + c),
            ("a chunk below 16 bytes again", (a, short, c, short), a + short + c),
            ("the end of one chunk again", (a, a[-600:] + b), a + b),
            ("the last chunk first", (b, a, a + b, c), a + b + c),
            ("pieces of other sizes", (a + b, b[100:] + c, a[7:9], c[-3:]), a + b + c),
        ):
            for size in (len(backlog), 6400, 37):
                with self.subTest(name, size=size):
                    session = self.paused()
                    for offer in offers:
                        self.assertEqual(session.feed(offer), 0)
                    session.resume()
                    for at in range(0, len(backlog), size):
                        session.feed(backlog[at:at + size])
                    result = session.finish()
                    end = 5 * 16000 + len(backlog) // 2
                    self.assertEqual((result.state, result.input_range), ("completed", SampleRange(0, end)))

    def test_silence_in_a_pause_is_no_false_alarm(self):
        silence = bytes(6400)
        for chunks in ([silence, silence, noise(5, 6)], [silence * 2, silence + noise(5, 6)],
                       [noise(5, 6) + silence, silence, silence[:100] + noise(6, 7)]):
            for whole in (True, False):
                session = self.paused()
                for chunk in chunks:
                    session.feed(chunk)
                session.resume()
                for chunk in [b"".join(chunks)] if whole else chunks:
                    self.assertEqual(session.feed(chunk), len(chunk))
                result = session.finish()
                self.assertEqual(result.state, "completed")
                self.assertEqual(result.input_range.end_sample, 80000 + sum(map(len, chunks)) // 2)

    def test_random_offers_against_the_truth(self):
        """Refused audio with silence and tones in it comes back in any order and size. Some hosts lose a part."""
        lost = correct = 0
        for seed in range(int(os.environ.get("VOICE_PAUSE_SCHEDULES", "2000"))):
            rng, faults = random.Random(seed), random.Random(seed + 1)
            stream = bytearray()
            while len(stream) < 60_000:
                size = rng.randint(1, 6000)
                stream += rng.choice((rng.randbytes(size), rng.randbytes(size), bytes(size), (b"\1\2\3\4" * size)[:size]))

            class Engine:
                def recognize(self, pcm, *, initial_prompt):
                    if faults.random() < .15:
                        raise TimeoutError
                    return ()

            session = LongAudioSession(Engine(), segment_seconds=.5, overlap_seconds=rng.choice((0, .1)))
            careless, largest = rng.random() < .4, rng.choice((8, 300, 3000))
            captured = consumed = 0
            gone = []
            for _ in range(rng.randint(10, 50)):
                paused = session.progress().state == "recoverable"
                act = rng.random()
                if act < .12:
                    session.interrupt("offline")
                elif act < .5 and captured < len(stream) - 2 * largest:
                    start, captured = captured, captured + 2 * rng.randint(1, largest)
                    if paused and rng.random() < .9:
                        chunk = bytes(stream[start:captured])
                        self.assertEqual(session.feed(chunk), 0)
                        if careless and rng.random() < .3:
                            gone.append(chunk)
                            del stream[start:captured]
                            captured = start
                elif paused and act < .8:
                    for _ in range(rng.randint(1, 3)):
                        start = rng.choice((consumed, rng.randint(consumed, captured)))
                        self.assertEqual(session.feed(stream[start:rng.choice((captured, rng.randint(start, captured)))]), 0)
                elif paused:
                    session.resume()
                while captured > consumed and session.progress().state == "recording":
                    end = rng.choice((captured, min(captured, consumed + rng.randint(1, 2 * largest))))
                    consumed += session.feed(stream[consumed:end])
            for _ in range(200):
                session.resume()
                while captured > consumed and session.progress().state == "recording":
                    consumed += session.feed(stream[consumed:captured])
                result = session.finish()
                if result.reason != "TimeoutError" and captured == consumed:
                    break
            if not captured:
                continue
            if any(chunk not in stream[:captured] for chunk in gone):
                lost += 1
                self.assertEqual((result.state, result.reason), ("recoverable", "missing-input"), seed)
                self.assertGreater(result.gaps[0].end_sample, result.confirmed_range.end_sample, seed)
            elif not gone:
                correct += 1
                self.assertEqual((result.state, result.input_range.end_sample), ("completed", captured // 2), seed)
        self.assertGreater(min(lost, correct), 100)

    def test_a_lost_chunk_does_not_keep_the_audio_after_it(self):
        with patch.object(voice, "_KEPT_BYTES", 2 * len(SECOND)):
            session = self.paused()
            session.feed(noise(5, 6))
            session.feed(noise(6, 7))
            session.resume()
            for second in range(6, 40):
                session.feed(noise(second, second + 1))
                self.assertLessEqual(len(session._heard), 4 * len(SECOND))
            self.assertEqual(session.finish().reason, "missing-input")
            session.resume()
            for at in range(0, len(SECOND), 6400):  # It comes back late, in pieces.
                session.feed(noise(5, 6)[at:at + 6400])
            self.assertEqual(session.finish().confirmed_range, SampleRange(0, 40 * 16000))

    def test_the_exact_end_replaces_the_count_after_one_minute(self):
        session = self.paused()
        for second in (*range(5, 70), 69, 66):  # The repeat of 69 is recognized. Later ones are only counted.
            session.feed(noise(second, second + 1))
        self.assertEqual(session.progress().input_range.end_sample, 71 * 16000)
        session.resume()
        session.feed(noise(5, 70))
        self.assertEqual(session.finish().reason, "missing-input")
        session.resume()
        self.assertEqual(session.finish(end_sample=70 * 16000).confirmed_range, SampleRange(0, 70 * 16000))
        # It does not hide a chunk of the first minute.
        session = self.paused()
        session.feed(noise(5, 6))
        session.resume()
        session.feed(noise(6, 7))
        self.assertEqual(session.finish(end_sample=6 * 16000).reason, "missing-input")

    def test_random_hosts(self):
        careless = 0
        for seed in range(int(os.environ.get("VOICE_PAUSE_SCHEDULES", "2000"))):
            host = PausedHost(voice, seed)
            for _ in range(host.rng.randint(5, 40)):
                host.step()
            result = host.finish()
            if result.state == "completed":
                self.assertEqual(host.undelivered(), 0, f"seed {seed}: lost audio in a completed recording")
            if host.dropped:
                careless += 1
            elif host.captured % 2:
                self.assertEqual((result.reason, result.trailing_bytes), ("incomplete-sample", 1), seed)
            elif host.captured:
                self.assertEqual((result.state, result.gaps), ("completed", ()), f"seed {seed}: false alarm")
        self.assertGreater(careless, 100)


def noise(start: int, end: int) -> bytes:
    """Seconds of audio in which no two chunks are equal."""
    return b"".join(random.Random(second).randbytes(len(SECOND)) for second in range(start, end))


class LongSessionTests(unittest.TestCase):
    def test_an_empty_recording_ends_like_in_typescript(self):
        session = LongAudioSession(Script())
        result = session.finish()
        self.assertEqual((result.state, result.reason, result.gaps), ("recoverable", "missing-input", ()))
        session.resume()
        done = session.finish(end_sample=0)
        self.assertEqual((done.state, done.text, done.confirmed_range), ("completed", "", SampleRange(0, 0)))
        states = node("""
            const open = () => api.createLongAudioSession({ recordingId: "r" })
            const ended = open()
            ended.push({ type: "end", recordingId: "r", state: "completed", endSample: 0 })
            console.log(JSON.stringify([open().finish().state, ended.state().state]))""")
        self.assertEqual(states, [result.state, done.state])

    def test_a_known_end_shows_a_missing_tail(self):
        session = LongAudioSession(Script(), segment_seconds=5)
        session.feed(SECOND * 5)
        result = session.finish(end_sample=6 * 16000)
        self.assertEqual((result.state, result.reason), ("recoverable", "missing-input"))
        self.assertEqual((result.gaps[0].start_sample, result.gaps[0].end_sample), (80000, 96000))
        session.resume()
        self.assertEqual(session.finish(end_sample=80000).state, "recoverable")
        session.resume()
        session.feed(SECOND)
        self.assertEqual(session.finish(end_sample=96000).state, "completed")

    def test_half_a_sample_never_completes_and_is_reported(self):
        for whole in (0, 3, 80000):
            session = LongAudioSession(Script(), segment_seconds=5)
            session.feed(SECOND[:2] * whole + b"\1")
            result = session.finish()
            self.assertEqual((result.state, result.reason, result.trailing_bytes), ("failed", "incomplete-sample", 1))
            self.assertEqual(result.gaps[0].end_sample, whole + 1)
            self.assertLess(result.confirmed_range.end_sample, result.input_range.end_sample)

    def test_every_buffer_that_decode_accepts(self):
        stereo = b"\1\2\3\4" * 4000
        samples = memoryview(struct.pack("8000h", *range(8000))).cast("h")
        for pcm in (memoryview(stereo)[::2], samples, samples[::-1], memoryview(bytes(samples)).cast("B", (100, 160)),
                    stereo, bytearray(stereo), b"", memoryview(b"")):
            heard = []
            with patch.object(voice, "_quiet", lambda data: heard.append(data) or True):
                session = LongAudioSession(Script(), segment_seconds=5)
                size = memoryview(pcm).nbytes
                self.assertEqual(session.feed(pcm), size)
                self.assertEqual(session.finish(end_sample=size // 2).state, "completed")
            self.assertEqual(b"".join(heard), memoryview(pcm).tobytes())

    def test_engine_errors_leave_no_audio_without_a_gap(self):
        for error, state in ((TimeoutError(), "recoverable"), (ConnectionError(), "recoverable"),
                             (RuntimeError(), "failed"), (ValueError(), "failed"), (MemoryError(), "failed")):
            with self.subTest(error=type(error).__name__):
                session = LongAudioSession(Script([ms(100, 900, "kept")], error, [ms(4000, 4500, "later")]),
                                           segment_seconds=5)
                used = session.feed(SECOND * 12)
                result = session.finish()
                self.assertEqual((result.state, result.reason, result.text), (state, type(error).__name__, "kept"))
                self.assertEqual((result.gaps[0].start_sample, result.gaps[0].end_sample), (80000, 12 * 16000))
                if state == "recoverable":
                    session.resume()
                    session.feed((SECOND * 12)[used:])
                    self.assertEqual(session.finish().state, "completed")

    def test_words_outside_the_window_are_an_engine_error(self):
        for bad in (TimedWord(0, 10**9, " x"), TimedWord(-1, 5, " x"), TimedWord(5, 5, " x"), ("x", 0, 1), None):
            session = LongAudioSession(Script([bad]), segment_seconds=5)
            session.feed(SECOND * 5)
            self.assertEqual((session.progress().state, session.progress().reason), ("failed", "invalid-engine-result"))
            self.assertEqual(session.progress().gaps[0].end_sample, 80000)

    def test_the_hint_of_a_file_is_one_that_its_caller_can_follow(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "clip.wav"
            write_wav(path, SECOND * 8)
            engine = Script([ms(100, 900, "a")], TimeoutError(), [ms(100, 900, "a")], [ms(1500, 1900, "b")])
            result = voice.transcribe_long_audio(path, engine, segment_seconds=5)
            self.assertEqual(result.state, "recoverable")
            self.assertIn("transcribe_long_audio again", result.gaps[0].retry_hint)
            self.assertNotIn("Resume", result.gaps[0].retry_hint)
            self.assertEqual(voice.transcribe_long_audio(path, engine, segment_seconds=5).text, "a b")

    def test_silence_check_is_exact(self):
        def simple(pcm):
            samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
            return all(-96 < sample < 96 for sample in samples)

        for value in range(-32768, 32768):
            self.assertEqual(voice._quiet(struct.pack("<h", value)), -96 < value < 96, value)
        rng = random.Random(3)
        quiet = 0
        for _ in range(10_000):
            level = rng.choice((0, 5, 94, 95, 95, 95, 96, 97, 300, 32767))
            size = rng.choice((0, 1, 320, 3199, 3200, 3201, rng.randrange(1000)))
            samples = rng.choices(range(-level, level + 1), k=size)
            if size and rng.random() < .3:
                samples[rng.randrange(size)] = rng.choice((-96, 96, -95, 95, 352, -161, 256))
            pcm = bytearray(struct.pack(f"<{size}h", *samples))
            self.assertEqual(voice._quiet(pcm), simple(pcm))
            quiet += simple(pcm)
        self.assertTrue(1000 < quiet < 9000, quiet)

    def test_progress_joins_only_new_text(self):
        joined = []
        real = voice._join_transcript

        def counted(parts):
            joined.append(len(parts))
            return real(parts)

        words = ["we", "明天", "再说", "", "ok", "。"]
        session = LongAudioSession(Script(*([ms(500, 900, words[i % 6])] for i in range(400))),
                                   segment_seconds=1, overlap_seconds=0)
        expected = []
        with patch.object(voice, "_join_transcript", counted):
            for i in range(400):
                session.feed(SECOND)
                expected.append(words[i % 6])
                self.assertEqual(session.progress().text, real(expected))
                self.assertIs(session.progress().text, session.progress().text)
        self.assertEqual(max(joined), 2)
        self.assertLessEqual(len(joined), 400)

    def test_a_failed_sink_takes_its_text_back_after_a_progress_call(self):
        def sink(segment):
            seen.append(session.progress().text)
            if segment.segment_index:
                raise RuntimeError("disk full")

        seen = []
        session = LongAudioSession(Script([ms(100, 900, "a")], [ms(1500, 1900, "b")]), segment_seconds=5, on_segment=sink)
        with self.assertRaises(RuntimeError):
            session.feed(SECOND * 9)
        self.assertEqual((seen, session.progress().text), (["a", "a b"], "a"))


def write_wav(path: Path, pcm: bytes, rate: int = 16000, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as output:
        output.setparams((channels, 2, rate, 0, "NONE", ""))
        output.writeframes(pcm)


class WavLimitTests(unittest.TestCase):
    def test_a_header_cannot_multiply_the_audio(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "clip.wav"
            for rate, channels, named in ((1, 1, "1 Hz"), (3999, 1, "3999 Hz"), (768_001, 1, "768001 Hz"),
                                          (2**31 - 1, 1, "Hz"), (16000, 33, "33")):
                write_wav(path, b"\1\0" * channels * 50, rate, channels)
                with self.assertRaises(InvalidAudioError) as refused:
                    next(iter(voice.iter_wav_pcm(path, resample=True)))
                self.assertIn(named, str(refused.exception))
                self.assertIn("32" if channels == 33 else "4000 to 768000", str(refused.exception))
            for rate, channels in ((4000, 1), (4001, 2), (8000, 32), (768_000, 1)):
                write_wav(path, b"\1\0" * channels * 1000, rate, channels)
                size = sum(map(len, voice.iter_wav_pcm(path, resample=True)))
                self.assertLessEqual(size // 2, 4 * 1000)


class ReleaseTests(unittest.TestCase):
    class Engine:
        def start_utt(self): pass
        def process_raw(self, data, no_search, full_utt): pass
        def end_utt(self): pass
        def hyp(self): return SimpleNamespace(hypstr="kept text")

    def session(self, **options):
        def release():
            raise RuntimeError("device gone")

        ends = []
        session = DecodeSession(self.Engine(), on_release=release, on_terminal=ends.append, **options)
        session.feed(b"\1\0" * 160)
        with self.assertRaisesRegex(RuntimeError, "device gone"):
            session.finish()
        self.assertEqual(ends, [session.outcome])
        self.assertEqual((session.outcome.text, session.finish()), ("kept text", "kept text"))
        self.assertIsInstance(session.outcome.error, RuntimeError)
        self.assertEqual(session.stats()["release_status"], "failed")
        return session.outcome

    def test_a_failed_release_keeps_the_final_and_ends_the_stream(self):
        events = []
        outcome = self.session(on_event=events.append, emit_interim=False)
        self.assertEqual((outcome.status, outcome.reason), ("completed", "device gone"))
        self.assertEqual([event["type"] for event in events], ["ready", "transcript", "end"])
        self.assertEqual(voice.replay_voice_stream_events(events)["confirmedText"], "kept text")

    def test_the_outcome_and_the_final_event_have_the_same_text(self):
        engine = self.Engine()
        engine.hyp = lambda: SimpleNamespace(hypstr="hi\ud800there")
        for sink in ([].append, None):
            session = DecodeSession(engine, on_event=sink, emit_interim=False)
            session.feed(b"\1\0" * 160)
            session.drain()
            self.assertEqual(session.partial(), "hi\ufffdthere")
            self.assertEqual((session.finish(), session.outcome.text), ("hi\ufffdthere",) * 2)
            if sink:
                self.assertEqual(sink.__self__[1]["text"], "hi\ufffdthere")
        self.assertEqual(voice.decode([b"\1\0"], engine), "hi\ufffdthere")
        commits = []
        long = LongAudioSession(Script([ms(100, 900, "a\udfff")]), segment_seconds=5, on_segment=commits.append)
        long.feed(SECOND)
        self.assertEqual((long.finish().text, commits[0].words[0].text), ("a\ufffd", " a\ufffd"))

    def test_without_events_the_text_stays_beside_the_old_status(self):
        self.assertEqual(self.session().status, "error")

    def test_a_failed_release_adds_nothing_to_a_cancelled_session(self):
        session = DecodeSession(self.Engine(), on_release=lambda: 1 / 0)
        with self.assertRaises(ZeroDivisionError):
            session.cancel()
        self.assertEqual((session.outcome.status, session.outcome.text), ("cancelled", ""))


def final(number: int, text: str, **extra) -> dict[str, object]:
    return {"type": "transcript", "segmentId": f"s{number}", "revision": 0, "text": text, "isFinal": True, **extra}


class ReplayTests(unittest.TestCase):
    def test_refused_finals_are_counted_or_raised_and_both_languages_agree(self):
        events = [*(final(i, f"w{i}") for i in range(5)), {**final(9, "draft"), "isFinal": False}, final(5, "w5"),
                  {"type": "end"}]
        result = voice.replay_voice_stream_events(events, max_segments=4)
        self.assertEqual((result["status"], result["droppedSegments"]), ("end", 2))
        self.assertEqual(result["confirmedText"], "w0 w1 w2 w3")
        self.assertNotIn("droppedSegments", voice.replay_voice_stream_events(events))
        with self.assertRaises(ValueError):
            voice.replay_voice_stream_events(events, max_segments=4, on_overflow="throw")
        for wrong in ({"on_overflow": "keep"}, {"join": "auto"}):
            with self.assertRaises(ValueError):
                voice.replay_voice_stream_events([], **wrong)
        self.assertEqual(node("console.log(JSON.stringify(api.replayVoiceStreamEvents(JSON.parse(process.argv[1]), "
                              "{ maxSegments: 4 })))", json.dumps(events)), result)

    def test_join_by_script(self):
        events = [final(0, "我们明天"), final(1, ""), final(2, "再讨论"), final(3, "open"), {"type": "end"}]
        self.assertEqual(voice.replay_voice_stream_events(events)["confirmedText"], "我们明天  再讨论 open")
        result = voice.replay_voice_stream_events(events, join="script")
        self.assertEqual(result["confirmedText"], "我们明天再讨论 open")
        self.assertEqual(node("console.log(JSON.stringify(api.replayVoiceStreamEvents(JSON.parse(process.argv[1]), "
                              "{ join: 'script' })))", json.dumps(events)), result)

    def test_lone_surrogates_become_the_replacement_character(self):
        half = "\ud800"
        wire = json.dumps(final(0, f"a{half}", recordingId=half, detectedLanguage=half, timestamps={
            "startMs": 0, "endMs": 1, "words": [{"word": half, "startMs": 0, "endMs": 1}]}))
        event = voice.parse_voice_stream_event(wire)
        self.assertEqual((event["text"], event["recordingId"], event["detectedLanguage"]), ("a\ufffd", "\ufffd", "\ufffd"))
        self.assertEqual(event["timestamps"]["words"][0]["word"], "\ufffd")
        json.dumps(event, ensure_ascii=False).encode()
        self.assertEqual(voice.VoiceStreamTranscriptReducer(half)(event)["text"], "a\ufffd")
        # A pair is one character, also when Python holds it as two halves.
        self.assertEqual(voice.validate_voice_stream_event(final(0, "\ud83d\ude00"))["text"], "\U0001f600")
        # The limit counts three bytes for a half, before and after.
        for extra, accepted in (("", True), ("a", False)):
            text = "a" * (voice.VOICE_STREAM_MAX_TEXT_BYTES - 3) + half + extra
            self.assertEqual(voice.parse_voice_stream_event(json.dumps(final(0, text))) is not None, accepted)
        # In every field. "s\ud800" and "s\udfff" are one segment, because both are stored as "s\ufffd".
        extra = {"recordingId": f"r{half}", "detectedLanguage": f"en{half}", "timestamps": {
            "startMs": 0, "endMs": 9, "words": [{"word": f"w{half}", "startMs": 0, "endMs": 9}]}}
        events = [{**final(0, f"x{half}", **extra), "isFinal": False}, final(1, f"{half}b", **extra),
                  {**final(2, "one", **extra), "segmentId": "s\ud800"}, {**final(2, "two", **extra), "segmentId": "s\udfff"},
                  {**final(3, "other"), "recordingId": "r\ufffd"}, {"type": "end", "recordingId": f"r{half}"}]
        result = voice.replay_voice_stream_events(events, recording_id=f"r{half}")
        self.assertEqual(result["confirmedText"], "\ufffdb one other")
        json.dumps(result, ensure_ascii=False).encode()
        self.assertEqual(node("console.log(JSON.stringify(api.replayVoiceStreamEvents(JSON.parse(process.argv[1]), "
                              "{ recordingId: JSON.parse(process.argv[2]) })))", json.dumps(events),
                              json.dumps(f"r{half}")), result)


class CapabilityParityTests(unittest.TestCase):
    def test_one_table_and_the_same_guards(self):
        yes, no = {"status": "available"}, {"status": "unavailable", "reason": "not here"}
        everything = {"languages": {"en": yes, "en-US": yes, "zh": yes, "zh-CN": yes, "zh-en": yes},
                      "hotwords": yes, "timestamps": yes}
        cases = [{"provider": name, **claims} for name in (
            "pocketsphinx", "PocketSphinx_en_US", " pocketsphinx-en-us ", "mine", "my-pocketsphinx")
            for claims in ({}, everything, {"languages": {"en": no}}, {"languages": {"zh": no, "en-US": yes}, "hotwords": no})]
        cases += [everything, {**everything, "name": "pocketsphinx"}, {"languages": {"en": {"status": "maybe"}}, "hotwords": 7}]

        def statuses(caps):
            return [caps["provider"] if caps["provider"].startswith("pocketsphinx") else "",
                    {key: value["status"] for key, value in caps["languages"].items()},
                    caps["hotwords"]["status"], caps["timestamps"]["status"]]

        python = [statuses(voice.probe_capabilities(None).to_dict())]
        for descriptor in cases:
            engine = SimpleNamespace(capabilities=lambda descriptor=descriptor: descriptor)
            python.append(statuses(voice.probe_capabilities(engine).to_dict()))
        typescript = node("""
            const probe = (value) => api.probeVoiceProviderCapabilities(value)
            console.log(JSON.stringify([probe(null), ...JSON.parse(process.argv[1]).map((d) => probe({ capabilities: () => d }))]))
            """, json.dumps(cases))
        for descriptor, ours, theirs in zip([None, *cases], python, map(statuses, typescript)):
            self.assertEqual(ours, theirs, descriptor)
        self.assertEqual(python[1], python[0])
        self.assertEqual(python[2], python[0])


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "private folder"
        self.folder.mkdir()
        self.wav = self.folder / "clip.wav"
        write_wav(self.wav, bytes(32000))

    def command(self, *args, **modules):
        """Return the exit code, the output and the error line."""
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, modules), redirect_stdout(out), redirect_stderr(err):
            try:
                voice.main([str(arg) for arg in args])
            except SystemExit as stop:
                return stop.code, out.getvalue(), err.getvalue()
        return 0, out.getvalue(), err.getvalue()

    def fails(self, *args, problem: str, fix: str, **modules):
        code, out, err = self.command(*args, **modules)
        self.assertEqual((code, out), (2, ""))
        self.assertIn(problem, err)
        self.assertIn(fix, err.partition("Fix: ")[2] or err)
        for secret in ("private folder", str(self.folder), "library words", "Traceback"):
            self.assertNotIn(secret, err)

    def test_every_advertised_language_works(self):
        class Decoder:
            def __init__(self, **options): pass
            def start_utt(self): pass
            def process_raw(self, data, no_search, full_utt): pass
            def end_utt(self): pass
            def seg(self): return []
            def hyp(self): return None

        languages = voice.default_pocketsphinx_capabilities().languages
        for name in (*languages, "en_US", "fr"):
            for flags in ((), ("--long",)):
                code, _, err = self.command(self.wav, "--language", name, *flags,
                                            pocketsphinx=SimpleNamespace(Decoder=Decoder))
                works = name == "en_US" or name in languages and languages[name].status == "available"
                self.assertEqual(code, 0 if works else 2, err)
                self.assertTrue(works or "faster-whisper" in err)

    def test_whisper_gets_the_language_without_the_region(self):
        with patch.object(voice, "FasterWhisperRecognizer", return_value=Script()) as engine:
            for given, wanted in (("en-US", "en"), ("zh_CN", "zh"), ("ZH", "zh")):
                self.assertEqual(self.command(self.wav, "--long", "--recognizer", "faster-whisper",
                                              "--language", given)[0], 0)
                self.assertEqual(engine.call_args.kwargs["language"], wanted)

    def test_error_lines_name_the_problem_and_the_fix(self):
        def broken(error):
            def build(*_, **__):
                raise error
            return SimpleNamespace(Decoder=build)

        missing = OSError(2, "No such file", str(self.folder / "x"))
        self.fails(self.folder / "missing.wav", problem="missing.wav: No such file", fix="path")
        self.fails(self.wav, problem="recognizer failed: cannot open hmm.bin", fix="model",
                   pocketsphinx=broken(RuntimeError(f"cannot open {self.folder}/hmm.bin")))
        for words, line in (
            ("decode/init failed on /home/me/private folder/hmm.bin", "decode/init failed on hmm.bin."),
            ("cannot open private folder/models/hmm.bin", "cannot open private hmm.bin."),
            ("cannot open 'private folder/models/hmm.bin'", "cannot open 'hmm.bin'."),
            ("cannot open secret_tenant/hmm.bin", "cannot open hmm.bin."),
            ("HTTP/1.1 error for path=C:\\home\\me\\hmm.bin", "HTTP/1.1 error for path=hmm.bin."),
            ("read/write: ../secret/hmm.bin or ~/secret/lm.bin", "read/write: hmm.bin or lm.bin."),
            ("I/O error", "I/O error."),
        ):
            self.fails(self.wav, problem=f"recognizer failed: {line}", fix="model", pocketsphinx=broken(RuntimeError(words)))
        self.fails(self.wav, problem="refused the audio", fix="--recognizer", pocketsphinx=broken(ValueError("library words")))
        self.fails(self.wav, problem="dependency unavailable", fix="pocketsphinx", pocketsphinx=None)
        self.fails(self.wav, "--long", "--segment-seconds", 0, problem="positive segment", fix="--segment-seconds")
        self.fails(self.wav, "--resample", problem="--long", fix="--long")
        whisper = ("--long", "--recognizer", "faster-whisper", "--model", self.folder / "tiny")
        self.fails(self.wav, *whisper, problem="dependency unavailable", fix="faster-whisper", faster_whisper=None)
        for error in (missing, ValueError("library words"), RuntimeError("library words")):
            with patch.object(voice, "FasterWhisperRecognizer", side_effect=error):
                self.fails(self.wav, *whisper, problem="model 'tiny'", fix="tokenizer.json")
        with patch.object(voice, "PocketSphinxRecognizer", return_value=Script(PermissionError("library words"))):
            write_wav(self.wav, SECOND)
            self.fails(self.wav, "--long", problem="PermissionError; retry at sample 0", fix="again")
        write_wav(self.wav, bytes(3200), 8000)
        self.fails(self.wav, problem="clip.wav: Expected mono 16 kHz", fix="--long --resample")
        write_wav(self.wav, bytes(32000 * 301))
        self.fails(self.wav, problem="five minutes", fix="--long")
        self.wav.write_bytes(b"RIFF")
        self.fails(self.wav, problem="Invalid RIFF", fix="PCM WAV")


class ManifestTests(unittest.TestCase):
    def test_accents_and_scripts_stay_whole(self):
        for text, words, characters in (
            ("Café naïve, e\u0301te\u0301!", ["café", "naïve", "été"], list("cafénaïveété")),
            ("Привет мир", ["привет", "мир"], list("приветмир")),
            ("नमस्ते", ["नमस्ते"], ["न", "म", "स्", "ते"]),
            ("１２３￥ 5℃", ["123", "5", "c"], list("1235c")),
            ("L’été d'Ａ", ["l'été", "d'a"], list("létéda")),
            ("東京タワー", list("東京タワー"), list("東京タワー")),
        ):
            self.assertEqual(bench_wer_cer.normalize_english_words(text), words)
            self.assertEqual(bench_wer_cer.normalize_mixed_tokens(text), words)
            self.assertEqual(bench_wer_cer.normalize_chinese_chars(text), characters)
        self.assertEqual(bench_wer_cer.entity_hits(["José", "3.50"], "jose José 3.50"), (2, 2))
        self.assertEqual(bench_wer_cer.word_error_rate("a café", "a caf").edits, 1)

    def test_one_recognizer_for_a_model_and_no_loading_in_the_real_time_factor(self):
        built, live = [], []
        clock = SimpleNamespace(now=0.0)

        class Engine:
            def __init__(self, language, model):
                clock.now += 100
                built.append((language, model))
                live.append(self)
                self.decoded = 0

            def start_utt(self): pass
            def end_utt(self): pass

            def process_raw(self, data, no_search, full_utt):
                self.decoded += 1
                clock.now += 10 if self.decoded == 1 else 1  # The first call of a model is slow.

            def hyp(self): return SimpleNamespace(hypstr="hello")

        with TemporaryDirectory() as folder:
            write_wav(Path(folder) / "a.wav", SECOND)
            manifest = Path(folder) / "m.json"
            row = {"wav": "a.wav", "reference": "hello", "language": "en", "device": "d", "noise": "q", "model": "m1"}
            rows = [row, {**row, "model": "m2"}, row, {**row, "noise": "loud"}, {**row, "model": "m2"}]
            manifest.write_text(json.dumps(rows), encoding="utf-8")
            with patch.object(bench_wer_cer.time, "perf_counter", lambda: clock.now):
                report = bench_wer_cer.run_manifest(manifest, Engine)
        self.assertEqual(built, [("en", "m1"), ("en", "m2")])
        self.assertEqual([(group["model"], group["noise"], group["clips"]) for group in report["groups"]],
                         [("m1", "q", 2), ("m2", "q", 2), ("m1", "loud", 1)])
        self.assertEqual([group["real_time_factor"] for group in report["groups"]], [1, 1, 1])
        self.assertEqual([(entry["load_seconds"], entry["warm_up_seconds"]) for entry in report["recognizers"]],
                         [(100, 10), (100, 10)])
        self.assertEqual(report["tokenizer_version"], 2)


if __name__ == "__main__":
    unittest.main()
