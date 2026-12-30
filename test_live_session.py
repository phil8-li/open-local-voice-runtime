"""LiveSession end to end with fake engines, detectors, stores and spools. No model, no real audio."""
from __future__ import annotations

from array import array
import errno
from functools import partial
import json
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from local_voice import DecodeSession, InvalidAudioError, replay_voice_stream_events
from local_voice_runtime import (
    Commit, End, EngineError, EngineHost, EngineInfo, Journal, LiveOptions, LiveSession, Partial, Problem,
    Recognition, RecognitionRequest, Spool, StoredRecording, TimedWord, WireEncoder, commit_from_wire, join_transcript,
    to_wire,
)
from local_voice_runtime.live import _Ring

WAIT = 20
FRAME = 512
FAST = LiveOptions(partials=False, max_utterance_s=1, max_buffered_s=6)


class Markers:
    """An engine that hears one word for each marked sample. Decoding a sample twice or never shows in the text."""

    info = EngineInfo("markers")

    def __init__(self, vocabulary=None, gate=None, log=None):
        self.vocabulary, self.gate, self.log = vocabulary, gate, log if log is not None else []

    def run(self, request):
        self.log.append(request)
        if self.gate is not None:
            self.gate.acquire()
        words = [str(v) if self.vocabulary is None else self.vocabulary[v - 2] for v in array("h", request.pcm) if v > 1]
        return Recognition(join_transcript(words))

    def close(self):
        pass


class SoundVad:
    frame_samples = FRAME

    def __init__(self):
        self.resets = 0

    def probability(self, frame):
        return 1.0 if any(frame) else 0.0

    def reset(self):
        self.resets += 1


class MemoryStore:
    """Keeps what a real store would find after a crash."""

    def __init__(self, recording_id="recording"):
        self.records, self.end, self.failures, self.recording_id = [], None, 0, recording_id

    @property
    def stored(self):
        last = self.records[-1].end_sample if self.records else 0
        return StoredRecording(self.recording_id, last, len(self.records), self.end is not None)

    def _write(self):
        if self.failures:
            self.failures -= 1
            raise OSError(errno.ENOSPC, "No space left on device", "/private/path")

    def append(self, commit):
        self._write()
        self.records.append(commit)

    def commits(self):
        return list(self.records)

    def finish(self, end):
        self._write()
        self.end = end

    def close(self):
        pass


class MemorySpool:
    def __init__(self):
        self.parts, self.failing = [], False

    def write(self, start_sample, pcm):
        if self.failing:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.parts.append((start_sample, pcm))

    def pending(self):
        return list(self.parts)

    def discard_before(self, sample):
        self.parts = [(start, pcm) for start, pcm in self.parts if start + len(pcm) // 2 > sample]

    def close(self):
        pass


def tone(samples, *marks):
    """Speech for the fake detector, with (position, value) marks for the fake engine."""
    audio = array("h", [1]) * samples
    for position, value in marks:
        audio[position] = value
    return audio.tobytes()


def silence(samples):
    return bytes(2 * samples)


def until(condition, seconds=WAIT):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timeout")
        time.sleep(0.001)


class SessionCase(unittest.TestCase):
    def session(self, engine=Markers, **options):
        self.events = events = options.setdefault("on_event", [].append).__self__
        options.setdefault("vad", SoundVad())
        options.setdefault("options", FAST)
        session = LiveSession(engine, **options)
        self.addCleanup(session.cancel)
        return session, events

    def gated(self, **options):
        gate, log = threading.Semaphore(0), []
        self.addCleanup(gate.release, 1000)
        host = EngineHost(partial(Markers, None, gate, log), warmup=False, **options)
        self.addCleanup(host.close)
        return host, gate, log

    def assert_tiles(self, commits, end):
        cursor = 0
        for index, commit in enumerate(commits):
            self.assertEqual((commit.index, commit.start_sample), (index, cursor))
            self.assertLess(cursor, commit.end_sample)
            cursor = commit.end_sample
        self.assertEqual(cursor, end)


class FeedTests(SessionCase):
    def test_feed_returns_while_the_engine_is_blocked_and_nothing_is_lost(self):
        host, gate, log = self.gated()
        session, events = self.session(host)
        threads = set()
        session._on_event = lambda event: (events.append(event), threads.add(threading.get_ident()))
        self.assertTrue(session.feed(tone(8000, (100, 7))))
        self.assertTrue(session.feed(silence(8000)))
        until(lambda: log)
        for n in range(40):  # The engine never answers during these calls.
            self.assertTrue(session.feed(tone(1600, (0, 10 + n))))
        self.assertEqual([c for c in events if isinstance(c, Commit)], [])
        gate.release(100)
        report = session.finish()
        self.assertEqual((report.state, report.end_sample, report.confirmed_sample), ("completed", 80_000, 80_000))
        self.assertEqual(report.text.split(), ["7", *(str(10 + n) for n in range(40))])
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual(len(threads), 1)
        self.assertIsInstance(events[-1], End)

    def test_any_split_of_the_audio_gives_the_same_commits(self):
        rng = random.Random(1)
        audio = b"".join(
            tone(n, *((m, 2 + m % 900) for m in range(0, n, 700))) if rng.random() < 0.6 else silence(n)
            for n in (rng.randint(100, 30_000) for _ in range(20))
        )
        expected = None
        for _ in range(25):
            session, events = self.session()
            at = 0
            while at < len(audio):
                size = rng.choice((1, 3, 320, 641, 3200, 20_001))
                self.assertTrue(session.feed(bytearray(audio[at : at + size]), timeout=None))
                at += size
            report = session.finish()
            commits = [event for event in events if isinstance(event, Commit)]
            self.assert_tiles(commits, len(audio) // 2)
            expected = expected or (report, commits)
            self.assertEqual((report, commits), expected)

    def test_a_full_buffer_is_refused_or_becomes_a_named_gap(self):
        for overflow in ("reject", "gap"):
            with self.subTest(overflow):
                host, gate, log = self.gated()
                options = LiveOptions(partials=False, max_utterance_s=1, max_buffered_s=6, overflow=overflow)
                session, events = self.session(host, options=options)
                results = [session.feed(tone(16_000, (0, 2 + n))) for n in range(9)]
                self.assertEqual(results, [True] * 6 + [overflow == "gap"] * 3)
                self.assertEqual(session.next_sample, 144_000 if overflow == "gap" else 96_000)
                gate.release(100)
                if overflow == "reject":  # Waiting for room makes it lossless.
                    for n in range(6, 9):
                        self.assertTrue(session.feed(tone(16_000, (0, 2 + n)), timeout=None))
                report = session.finish()
                words = [str(2 + n) for n in range(9)]
                self.assertEqual(report.text.split(), words if overflow == "reject" else words[:6])
                gaps = [(c.start_sample, c.end_sample, c.reason) for c in events
                        if isinstance(c, Commit) and c.kind == "gap"]
                self.assertEqual(gaps, [(96_000, 144_000, "overrun")] if overflow == "gap" else [])
                self.assertEqual((report.state, report.confirmed_sample), ("completed", 144_000))
                self.assertEqual(session.stats()["overrun_samples"], 48_000 if overflow == "gap" else 0)

    def test_feed_waits_only_as_long_as_the_caller_allows(self):
        host, gate, log = self.gated()
        session, _ = self.session(host)
        self.assertTrue(session.feed(tone(96_000)))
        self.assertFalse(session.feed(tone(100), timeout=0.02))
        waiter = threading.Thread(target=session.feed, args=(tone(100),), kwargs={"timeout": None})
        waiter.start()
        session.cancel()  # Also frees a caller that waits for ever.
        waiter.join(WAIT)
        self.assertFalse(waiter.is_alive())

    def test_start_sample_records_holes_and_drops_repeats(self):
        session, events = self.session()
        session.feed(tone(5000, (10, 5)), start_sample=0)
        session.feed(tone(5000, (999, 6), (1000, 7)), start_sample=4000)
        self.assertEqual(session.next_sample, 9000)
        session.feed(tone(1000, (0, 8)), start_sample=2000)  # Known already.
        self.assertEqual(session.next_sample, 9000)
        session.feed(tone(4000, (0, 9)), start_sample=12_000)
        report = session.finish()
        self.assertEqual(report.text, "5 7 9")
        gaps = [c for c in events if isinstance(c, Commit) and c.kind == "gap"]
        self.assertEqual([(c.start_sample, c.end_sample, c.reason) for c in gaps], [(9000, 12_000, "discontinuity")])
        self.assertEqual((report.gaps, report.confirmed_sample), (1, 16_000))
        self.assertEqual(session.stats()["repeated_samples"], 2000)

    def test_skip_names_the_missing_audio_and_resets_the_detector(self):
        vad = SoundVad()
        session, events = self.session(vad=vad)
        session.feed(tone(3000, (0, 5)))
        session.skip(1000, "device-change")
        session.skip(500, "device-change")
        session.feed(tone(3000, (0, 6)))
        report = session.finish()
        self.assertEqual([(c.kind, c.start_sample, c.end_sample, c.text) for c in events[:-1]],
                         [("speech", 0, 3000, "5"), ("gap", 3000, 4500, ""), ("speech", 4500, 7500, "6")])
        self.assertEqual((report.text, report.gaps), ("5 6", 1))
        self.assertGreaterEqual(vad.resets, 1)

    def test_an_endless_timeout_waits_and_nan_does_not_hang(self):
        host, gate, log = self.gated()
        session, _ = self.session(host)
        self.assertTrue(session.feed(tone(96_000)))
        with self.assertRaises(ValueError):
            session.feed(tone(100), timeout=float("nan"))
        results = []
        waiter = threading.Thread(target=lambda: results.append(session.feed(tone(100), timeout=float("inf"))))
        waiter.start()
        gate.release(100)
        waiter.join(WAIT)
        self.assertEqual((results, session.finish(float("inf")).end_sample), ([True], 96_100))

    def test_silence_never_fills_the_buffer(self):
        for options in (LiveOptions(max_buffered_s=25), LiveOptions(max_utterance_s=1, max_buffered_s=6, endpoint_ms=10_000)):
            session, events = self.session(options=options)
            self.assertTrue(session.feed(tone(16_000, (0, 5)), timeout=WAIT))
            for _ in range(20):
                self.assertTrue(session.feed(silence(32_000), timeout=WAIT), session.stats())
            self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

    def test_a_chunk_that_can_never_fit_does_not_wait_for_ever(self):
        session, _ = self.session()
        self.assertTrue(session.feed(silence(96_000)))
        results = []
        waiter = threading.Thread(target=lambda: results.append(session.feed(silence(96_000), timeout=None)))
        waiter.start()
        waiter.join(WAIT)
        self.assertEqual(results, [False])
        self.assertTrue(session.feed(silence(32_000), timeout=None))
        self.assertEqual(session.finish().end_sample, 128_000)

    def test_a_known_position_never_shifts_the_audio_by_a_byte(self):
        def heard(*calls):
            host, gate, log = self.gated()
            gate.release(100)
            session, _ = self.session(host)
            for pcm, start in calls:
                self.assertTrue(session.feed(pcm, start_sample=start))
            self.assertEqual(session.finish().state, "completed")
            return b"".join(request.pcm for request in log)

        a, b = tone(1000, (0, 5)), tone(1000, (0, 6))
        self.assertEqual(heard((a, None), (b"\xaa\xbb\xcc", 500), (b, None)), a + b)  # Known already.
        self.assertEqual(heard((b"\xff", None), (a, 0)), a)  # Half a sample, then a new start.
        self.assertEqual(heard((a[:1001], None), (a[:1001], 0), (a[1001:], None)), a)  # The same call again.
        self.assertEqual(heard((a[:1001], None), (a[:301], 0), (a[1001:], None)), a)
        self.assertEqual(heard((a[:1001], None), (a[900:], 450)), a)

    def test_random_repeats_with_half_samples_keep_every_byte(self):
        rng = random.Random(6)
        host, gate, log = self.gated()
        gate.release(10_000)
        for _ in range(150):
            audio = array("h", [rng.randint(1, 30_000) for _ in range(rng.randint(600, 3000))]).tobytes()
            session, at = self.session(host)[0], 0
            log.clear()
            while at < len(audio):
                end = min(len(audio), at + rng.randint(1, 700))
                if rng.random() < 0.5:
                    self.assertTrue(session.feed(audio[at:end]))
                else:  # From a known whole sample at or before the position, sometimes all of it known.
                    start = rng.randint(max(0, at // 2 - 300), at // 2)
                    end = max(2 * start + 1, rng.choice((end, rng.randint(2 * start, at))))
                    self.assertTrue(session.feed(audio[2 * start : end], start_sample=start))
                at = max(at, end)
                self.assertEqual(session.next_sample, at // 2)
            self.assertEqual(session.finish().state, "completed")
            self.assertEqual(b"".join(request.pcm for request in log), audio)

    def test_half_a_sample_waits_for_the_next_call(self):
        session, _ = self.session()
        audio = tone(4000, (1500, 300))
        self.assertTrue(session.feed(audio[:3001]))
        self.assertEqual(session.next_sample, 1500)
        self.assertTrue(session.feed(memoryview(audio)[3001:]))
        self.assertTrue(session.feed(b"\1"))
        report = session.finish()
        self.assertEqual((report.text, report.end_sample), ("300", 4000))
        self.assertEqual(session.stats()["dropped_bytes"], 1)

    def test_invalid_input_changes_nothing(self):
        session, _ = self.session()
        with self.assertRaises(InvalidAudioError):
            session.feed("text")
        with self.assertRaises(InvalidAudioError):
            session.feed(memoryview(b"abcdefgh")[::2])
        for bad in (-1, 1.5, True):
            with self.assertRaises(ValueError):
                session.feed(b"\0\0", start_sample=bad)
        with self.assertRaises(ValueError):
            session.feed(silence(96_001))
        for bad in ((0, "x"), (1, ""), (1, "x" * 129), (True, "x"), (1, "\udc00"), (1, None)):
            with self.assertRaises(ValueError):
                session.skip(*bad)
        for call in (partial(session.feed, b"\0\0"), session.finish):
            with self.assertRaises(ValueError):
                call(timeout=float("nan"))
        self.assertEqual(session.stats()["state"] in ("loading", "recording"), True)
        self.assertEqual(session.finish(), session.cancel())
        self.assertEqual(session.next_sample, 0)
        self.assertFalse(session.feed(b"\0\0"))

    def test_the_ring_matches_a_plain_list(self):
        rng = random.Random(4)
        for _ in range(200):
            ring, kept, end = _Ring(rng.randint(50, 300)), {}, 0
            for _ in range(60):
                size = rng.randint(1, 80)
                if size <= ring.free:
                    end += rng.choice((0, 0, 7))
                    data = array("h", [rng.randint(-9, 9) for _ in range(size)])
                    ring.write(end, memoryview(data).cast("B"))
                    kept.update(zip(range(end, end + size), data))
                    end += size
                if kept and rng.random() < 0.6:
                    before = rng.randint(min(kept), end)
                    ring.release(before)
                    kept = {k: v for k, v in kept.items() if k >= before}
                self.assertEqual(ring.used, len(kept))
                if kept:
                    start = last = rng.choice(list(kept))
                    while last + 1 in kept:
                        last += 1
                    copy = array("h", ring.copy(ring.locate(start), last + 1 - start))
                    self.assertEqual(list(copy), [kept[k] for k in range(start, last + 1)])


class RepeatTests(SessionCase):
    def test_real_repeats_survive_1000_texts_with_forced_cuts_at_every_position(self):
        vocabulary = ["no", "yes", "stop", "等等", "，", "对", "go", "二十"]
        host = EngineHost(partial(Markers, vocabulary))
        self.addCleanup(host.close)
        forced = 0
        for seed in range(1000):
            rng = random.Random(seed)
            said = []
            while len(said) < 24:
                said += [rng.randrange(len(vocabulary))] * rng.choice((1, 1, 2, 3, 5))
            step = 1500 + seed  # The one-second limit falls on another sample of a word each time.
            audio = tone(step * len(said), *((seed % step + step * n, 2 + word) for n, word in enumerate(said)))
            events = []
            with LiveSession(host, vad=SoundVad(), options=FAST, on_event=events.append) as session:
                for at in range(0, len(audio), 32_000):
                    session.feed(audio[at : at + 32_000], timeout=None)
            forced += sum(e.forced for e in events if isinstance(e, Commit))
            self.assertEqual("".join(session.finish().text.split()), "".join(vocabulary[n] for n in said), seed)
        self.assertGreater(forced, 1000)


class RecoveryTests(SessionCase):
    def test_a_full_disk_stops_commits_until_resume(self):
        store = MemoryStore()
        store.failures = 1
        session, events = self.session(store=store)
        session.feed(tone(4000, (0, 5)))
        report = session.finish()
        self.assertEqual((report.state, report.confirmed_sample, report.commits), ("recoverable", 0, 0))
        self.assertEqual((report.problem.code, report.problem.detail), ("storage-failed", "OSError"))
        self.assertNotIn("private", repr(events))
        self.assertEqual(session.stats()["state"], "recoverable")
        store.failures = 1
        session.resume()
        self.assertEqual(session.finish().state, "recoverable")
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))
        self.assertEqual([type(e) for e in events], [Problem, Problem, Commit, End])
        self.assertEqual((len(store.records), store.end), (1, events[-1]))

    def test_the_end_record_can_fail_too(self):
        store = MemoryStore()
        session, events = self.session(store=store)
        session.feed(tone(4000, (0, 5)))
        until(lambda: session.stats()["engine_state"] == "ready")
        session._on_event = lambda e: (events.append(e), isinstance(e, Commit) and setattr(store, "failures", 1))
        self.assertEqual(session.finish().state, "recoverable")
        session.resume()
        self.assertEqual(session.finish().state, "completed")
        self.assertEqual([type(e) for e in events], [Commit, Problem, End])

    def test_a_spool_that_cannot_write_refuses_the_chunk(self):
        spool = MemorySpool()
        session, events = self.session(spool=spool)
        self.assertTrue(session.feed(tone(2000, (0, 5))))
        spool.failing = True
        self.assertFalse(session.feed(tone(2000, (0, 6))))
        self.assertFalse(session.feed(tone(2000, (0, 6))))
        self.assertEqual(session.next_sample, 2000)
        until(lambda: events)
        self.assertEqual(session.stats()["problem"], "storage-failed")
        spool.failing = False
        self.assertTrue(session.feed(tone(2000, (0, 6))))
        report = session.finish()
        self.assertEqual((report.state, report.text, report.problem), ("completed", "5 6", None))
        self.assertEqual([type(e) for e in events], [Problem, Commit, End])
        self.assertEqual(spool.parts, [])

    def test_a_chunk_on_its_way_into_the_spool_counts_when_the_session_ends(self):
        """feed answered False while the chunk stayed in the spool, so a new session decoded refused audio."""
        class SlowSpool(MemorySpool):
            def write(self, start_sample, pcm):
                super().write(start_sample, pcm)
                inside.set()
                release.wait(WAIT)

        for end in ("finish", "cancel", "leave"):
            with self.subTest(end):
                inside, release, results = threading.Event(), threading.Event(), []
                store, spool = MemoryStore(), SlowSpool()
                session, events = self.session(store=store, spool=spool)
                feeder = threading.Thread(target=lambda: results.append(session.feed(tone(4000, (0, 5)))))
                feeder.start()
                self.assertTrue(inside.wait(WAIT))
                self.assertEqual(session.finish(0.01).state, "recoverable")  # Its timeout still counts.
                timer = threading.Timer(0.05, release.set)
                timer.start()
                if end == "leave":
                    session.__exit__(KeyError)
                else:
                    getattr(session, end)()
                feeder.join(WAIT)
                report = session.finish()
                self.assertEqual((results, report.end_sample, events[-1].end_sample), ([True], 4000, 4000))
                self.assertFalse(session.feed(tone(10)))
                if end == "leave":  # The recording is open, so the accepted audio is there for the next session.
                    session, _ = self.session(store=store, spool=spool)
                    report = session.finish()
                self.assertEqual((report.state, report.text), ("cancelled", "") if end == "cancel" else ("completed", "5"))
                self.assertEqual(spool.parts, [])

    def test_a_small_spool_counts_only_audio_without_a_commit(self):
        """The open file kept 10 s of stored audio, so a spool of 5 s refused everything after 5 s."""
        phrase = tone(12_000, (0, 5)) + silence(9000)
        with tempfile.TemporaryDirectory() as folder, Spool(folder, "recording", max_seconds=5) as spool:
            session, events = self.session(store=MemoryStore(), spool=spool)
            for n in range(12):
                self.assertTrue(session.feed(phrase, timeout=None))
                until(lambda: session.stats()["confirmed_sample"] >= 21_000 * n)
            report = session.finish()
            self.assertEqual((report.state, report.confirmed_sample, len(events)), ("completed", 252_000, report.commits + 1))
            self.assertEqual(list(spool.pending()), [])

    def test_a_crash_between_a_commit_and_its_release_does_not_fill_the_spool_for_ever(self):
        with tempfile.TemporaryDirectory() as folder:
            with Journal.open(folder, "r", fsync=False) as store, Spool(folder, "r", max_seconds=5) as spool:
                spool.write(0, tone(80_000, (0, 5)))
                store.append(Commit(0, 80_000, 0, "speech", text="5"))  # And here the process died.
            with Journal.open(folder, "r", fsync=False) as store, Spool(folder, "r", max_seconds=5) as spool:
                session, _ = self.session(recording_id="r", store=store, spool=spool)
                self.assertTrue(session.feed(tone(4000, (0, 6))))
                report = session.finish()
        self.assertEqual((report.state, report.text, report.problem), ("completed", "5 6", None))

    def test_a_spool_problem_does_not_hide_the_one_that_needs_resume(self):
        store, spool = MemoryStore(), MemorySpool()
        store.failures, session_events = 1, []
        session, events = self.session(store=store, spool=spool, on_event=session_events.append)
        session.feed(tone(4000, (0, 5)) + silence(9000))
        until(lambda: events)
        spool.failing = True
        self.assertFalse(session.feed(tone(4000, (0, 6))))
        until(lambda: len(events) == 2)  # The host still hears why its chunk was refused.
        problem = session.finish(0.01).problem
        self.assertEqual((problem, problem.retry_from_sample), (events[0], 0))
        self.assertIn("resume()", problem.hint)
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

    def test_a_spool_that_still_fails_after_resume_is_named_again(self):
        store, spool = MemoryStore(), MemorySpool()
        store.failures = 1
        session, events = self.session(store=store, spool=spool)
        session.feed(tone(4000, (0, 5)) + silence(9000))
        until(lambda: events)
        spool.failing = True
        self.assertFalse(session.feed(tone(4000)))
        until(lambda: len(events) == 2)
        session.resume()
        self.assertFalse(session.feed(tone(4000)))
        until(lambda: sum(isinstance(event, Problem) for event in events) == 3)
        self.assertEqual(session.stats()["problem"], "storage-failed")

    def test_a_spool_that_raises_leaves_the_session_usable(self):
        spool = MemorySpool()
        session, _ = self.session(spool=spool)
        spool.write = lambda *_: 1 / 0
        with self.assertRaises(ZeroDivisionError):
            session.feed(tone(4000, (0, 4)))
        del spool.write
        self.assertTrue(session.feed(tone(4000, (0, 5))))
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

    def test_a_blocked_session_sends_no_waiting_final(self):
        entered, gate, log = threading.Event(), threading.Semaphore(0), []

        class FailsFirst(Markers):
            def run(self, request):
                log.append(request.start_sample)
                if request.start_sample == 0 and len(log) < 4:
                    entered.set()
                    gate.acquire()
                    raise RuntimeError
                return super().run(request)

        host = EngineHost(FailsFirst, max_queue=1, warmup=False)
        self.addCleanup(host.close)
        self.addCleanup(gate.release, 9)
        session, events = self.session(host)
        session.feed(tone(2000, (0, 5)) + silence(9000))
        self.assertTrue(entered.wait(WAIT))
        host.submit(RecognitionRequest(b"\0\0", 99, True), owner="other", done=lambda _: None)
        session.feed(tone(2000, (0, 6)) + silence(9000))
        until(lambda: session._waiting)  # The queue of the host is full.
        gate.release(2)
        until(lambda: any(isinstance(e, Problem) for e in events))
        time.sleep(0.05)  # Longer than two retries of a waiting final.
        self.assertEqual(sorted(log), [0, 0, 99])
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5 6"))

    def test_storage_problems_and_gaps_need_no_engine(self):
        store, host = MemoryStore(), EngineHost(Markers)
        session, events = self.session(host, store=store)
        session.feed(tone(4000, (0, 5)))
        until(lambda: session.stats()["engine_state"] == "ready")
        session._on_event = lambda e: (events.append(e), isinstance(e, Commit) and setattr(store, "failures", 1))
        self.assertEqual(session.finish().problem.code, "storage-failed")  # Only the end record is missing.
        host.close()
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

        class Broken(Markers):
            def run(self, request):
                raise RuntimeError

        host = EngineHost(Broken, warmup=False)
        session, events = self.session(host)
        session.feed(tone(4000, (0, 5)) + silence(9000) + tone(4000, (0, 6)))
        self.assertEqual(session.finish().problem.code, "engine-failed")
        host.close()
        session.resume(skip_utterance=True)
        report = session.finish()  # The next utterance needs the engine, and says so.
        self.assertEqual((report.gaps, report.problem.code), (1, "engine-unavailable"))
        session.resume()
        self.assertEqual(session.finish().problem.detail, "closed")
        session.resume(skip_utterance=True)
        report = session.finish()
        self.assertEqual((report.state, report.gaps, report.confirmed_sample), ("completed", 2, 17_000))

    def test_kill_at_random_points_loses_and_repeats_nothing(self):
        rng = random.Random(3)
        for _ in range(40):
            pieces, words = [], []
            for n in range(12):
                size = rng.randint(2000, 24_000)
                if rng.random() < 0.6:
                    pieces.append(tone(size, (size // 2, 100 + n)))
                    words.append(str(100 + n))
                else:
                    pieces.append(silence(size))
            audio = b"".join(pieces)
            store, spool, at = MemoryStore(), MemorySpool(), 0
            while True:
                session, _ = self.session(store=store, spool=spool, on_event=[].append)
                self.assertEqual(session.next_sample, at // 2)
                stop = rng.random() < 0.7
                while at < len(audio) and not (stop and rng.random() < 0.2):
                    self.assertTrue(session.feed(audio[at : at + 6400], timeout=None))
                    at += len(audio[at : at + 6400])
                if at == len(audio):
                    report = session.finish()
                    break
                # A crash: the store and the spool stay as they are, and the process is gone.
                store, spool = self.crash(session, store, spool)
            self.assert_tiles(store.records, len(audio) // 2)
            self.assertEqual((report.state, report.text.split()), ("completed", words))
            self.assertEqual((report.gaps, spool.parts), (0, []))

    def crash(self, session, store, spool):
        survivor, audio = MemoryStore(), MemorySpool()
        with session._lock:
            survivor.records = list(store.records)
            audio.parts = list(spool.parts)
        session.cancel()
        return survivor, audio

    def test_restart_continues_after_the_stored_commits_without_sending_them_again(self):
        store = MemoryStore()
        store.records = [Commit(0, 8000, 0, "speech", text="我们明天"), Commit(8000, 9000, 1, "gap", reason="sleep")]
        session, events = self.session(store=store)
        self.assertEqual(session.next_sample, 9000)
        session.feed(tone(4000, (0, 5)))
        report = session.finish()
        self.assertEqual([(c.index, c.start_sample) for c in events[:-1]], [(2, 9000)])
        self.assertEqual((report.text, report.commits, report.gaps), ("我们明天 5", 3, 1))
        self.assertEqual((events[-1].commits, events[-1].gaps), (3, 1))
        with self.assertRaises(ValueError):
            LiveSession(Markers, vad=SoundVad(), store=store)  # It has ended.
        with self.assertRaises(ValueError):
            LiveSession(Markers, vad=SoundVad(), store=MemoryStore("other"))

    def test_a_missing_engine_keeps_the_audio_until_it_is_there(self):
        ready = []

        def factory():
            if not ready:
                raise EngineError("engine-unavailable", "no model", "install it")
            return Markers()

        session, events = self.session(factory)
        self.assertTrue(session.feed(tone(4000, (0, 5))))
        until(lambda: events)
        self.assertEqual((events[0].code, events[0].hint, events[0].recoverable), ("engine-unavailable", "install it", True))
        self.assertEqual(session.finish().state, "recoverable")
        session.resume()
        self.assertEqual(session.finish().state, "recoverable")
        ready.append(1)
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

    def test_an_engine_failure_is_retried_then_resumed_or_skipped(self):
        for skip in (False, True):
            calls = []

            class Flaky(Markers):
                def run(self, request):
                    if not request.final:
                        return Recognition("")
                    calls.append(request.start_sample)
                    if len(calls) in (1, 3, 4):
                        raise RuntimeError("private text")
                    return super().run(request)

            session, events = self.session(Flaky)
            session.feed(tone(4000, (0, 5)))
            session.feed(silence(12_000))
            until(lambda: any(isinstance(e, Commit) and e.kind == "speech" for e in events))
            session.feed(tone(4000, (0, 6)))
            report = session.finish()
            self.assertEqual((report.state, report.problem.code, report.problem.detail),
                             ("recoverable", "engine-failed", "RuntimeError"))
            session.resume(skip_utterance=skip)
            report = session.finish()
            self.assertEqual((report.state, report.text, report.gaps), ("completed", "5" if skip else "5 6", int(skip)))
            self.assertEqual(report.confirmed_sample, 20_000)
            self.assertNotIn("private", repr(events) + repr(session.stats()))

    def test_a_callback_that_resumes_is_never_seen_as_a_stop(self):
        class Broken(Markers):
            def run(self, request):
                if request.final:  # The warm-up works.
                    raise RuntimeError

        def on_event(event):
            events.append(event)
            if isinstance(event, Problem):
                time.sleep(0.02)  # finish() and feed() wait at this moment.
                session.resume(skip_utterance=True)

        events = []
        session = LiveSession(Broken, vad=SoundVad(), options=FAST, on_event=on_event)
        for _ in range(8):
            self.assertTrue(session.feed(tone(8000), timeout=None))
            self.assertTrue(session.feed(silence(9000), timeout=None))
        report = session.finish()
        self.assertEqual((report.state, report.text, report.gaps), ("completed", "", 8))
        self.assertEqual(sum(isinstance(e, Problem) for e in events), 8)

    def test_an_engine_that_returns_after_the_deadline(self):
        host, gate, log = self.gated(timeout_s=1)  # The second try must fit on a busy machine.
        session, events = self.session(host)
        session.feed(tone(4000, (0, 5)))
        report = session.finish()
        self.assertEqual((report.state, report.problem.code), ("recoverable", "engine-stalled"))
        gate.release(100)
        until(lambda: host.stats()["state"] == "ready")
        session.resume()
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))
        self.assertEqual(sum(isinstance(e, Commit) for e in events), 1)


class EndTests(SessionCase):
    def test_a_callback_that_raises_ends_the_session_after_the_store_has_the_commit(self):
        store, calls = MemoryStore(), []

        def broken(event):
            calls.append(event)
            raise LookupError("host bug")

        session = LiveSession(Markers, vad=SoundVad(), options=FAST, on_event=broken, store=store)
        session.feed(tone(4000, (0, 5)))
        report = session.finish()
        self.assertEqual((report.state, report.confirmed_sample, len(store.records)), ("failed", 4000, 1))
        self.assertEqual((len(calls), store.end), (1, None))  # Open: a new session can continue it.
        self.assertIsInstance(session.error, LookupError)
        self.assertFalse(session.feed(b"\0\0"))

    def test_a_broken_detector_ends_the_session(self):
        class Broken(SoundVad):
            def probability(self, frame):
                raise RuntimeError("detector")

        session, events = self.session(vad=Broken())
        session.feed(tone(4000))
        self.assertEqual(session.finish().state, "failed")
        self.assertIsInstance(session.error, RuntimeError)
        self.assertEqual(events, [End("failed", 4000, 0, 0)])  # The callback did nothing wrong.

    def test_a_broken_store_ends_the_session_once_for_the_callback(self):
        store = MemoryStore()
        store.append = lambda commit: 1 / 0
        session, events = self.session(store=store)
        session.feed(tone(4000, (0, 5)))
        self.assertEqual((session.finish().state, store.end), ("failed", None))
        self.assertIsInstance(session.error, ZeroDivisionError)
        self.assertEqual(events, [End("failed", 4000, 0, 0)])

    def test_a_callback_that_raises_at_a_failed_end_still_leaves_no_thread(self):
        before = threading.active_count()

        class Broken(SoundVad):
            def probability(self, frame):
                raise RuntimeError("detector")

        def on_event(event):
            raise LookupError

        session = LiveSession(Markers, vad=Broken(), options=FAST, on_event=on_event)
        session.feed(tone(4000))
        self.assertEqual(session.finish().state, "failed")
        self.assertIsInstance(session.error, RuntimeError)  # The first error is the cause.
        until(lambda: threading.active_count() == before)

    def test_a_detector_without_a_scale_loses_no_audio(self):
        class Logits(SoundVad):
            def probability(self, frame):
                return 3.0

        for samples in (31 * FRAME, 31 * FRAME + 10):
            session, events = self.session(vad=Logits())
            session.feed(tone(samples, (0, 5)))
            report = session.finish()
            self.assertEqual((report.state, report.text, report.confirmed_sample), ("completed", "5", samples))
            self.assert_tiles([e for e in events if isinstance(e, Commit)], samples)
            self.assertGreater(session.stats()["detector_errors"], 30)

    def test_cancel_while_a_final_runs_ends_now_and_nothing_follows(self):
        host, gate, log = self.gated()
        store, spool = MemoryStore(), MemorySpool()
        session, events = self.session(host, store=store, spool=spool)
        session.feed(tone(4000, (0, 5)))
        session.feed(silence(9000))
        until(lambda: log)
        report = session.cancel()
        self.assertEqual((report.state, report.confirmed_sample, report.end_sample), ("cancelled", 0, 13_000))
        self.assertEqual((events, store.end, spool.parts), ([End("cancelled", 13_000, 0, 0)], events[0], []))
        self.assertTrue(log[0].cancelled())
        gate.release(9)
        until(lambda: host.stats()["late"] == 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(session.cancel(), report)
        self.assertEqual(session.finish(), report)

    def test_finish_with_a_timeout_can_be_repeated(self):
        host, gate, log = self.gated()
        session, _ = self.session(host)
        session.feed(tone(4000, (0, 5)))
        report = session.finish(0.01)
        self.assertEqual((report.state, report.problem), ("recoverable", None))
        self.assertFalse(session.feed(tone(10)))
        gate.release(9)
        self.assertEqual((session.finish().state, session.finish().text), ("completed", "5"))

    def test_calls_from_the_callback(self):
        seen = []

        def on_event(event):
            if isinstance(event, Commit):
                for call in (session.finish, partial(session.feed, b"\0\0"), partial(session.skip, 1, "x")):
                    try:
                        call()
                    except RuntimeError as error:
                        seen.append(str(error).split()[1])
                seen.append(session.cancel().state)
            else:
                seen.append(event)

        session = LiveSession(Markers, vad=SoundVad(), options=FAST, on_event=on_event)
        session.feed(tone(4000, (0, 5)))
        self.assertEqual(session.finish().state, "cancelled")
        self.assertEqual(seen, ["finish()", "feed()", "skip()", End("cancelled", 4000, 1, 0), "cancelled"])

    def test_context_manager(self):
        with LiveSession(Markers, vad=SoundVad(), options=FAST) as session:
            session.feed(tone(4000, (0, 5)))
        self.assertEqual(session.finish().state, "completed")
        store = MemoryStore()
        with self.assertRaises(KeyError):
            with LiveSession(Markers, vad=SoundVad(), options=FAST, store=store) as session:
                raise KeyError
        self.assertEqual((session.finish().state, store.end), ("cancelled", None))
        store.failures = 99
        with LiveSession(Markers, vad=SoundVad(), options=FAST, store=store) as session:
            session.feed(tone(4000, (0, 5)))
        report = session.finish()  # It does not wait for a resume that nobody can call.
        self.assertEqual((report.state, report.problem.code, store.end), ("failed", "storage-failed", None))

    def test_unsupported_options_end_as_failed(self):
        class English(Markers):
            info = EngineInfo("english", languages=("en",))

        for options in ({"phrases": ("a",)}, {"language": "zh"}):
            session, events = self.session(English, options=LiveOptions(**options))
            self.assertEqual(session.finish().state, "failed")
            self.assertEqual([(type(e), getattr(e, "recoverable", None)) for e in events], [(Problem, False), (End, None)])
        for language in ("en-US", "en_US", "EN", "English", " "):  # select_engine takes all of them.
            session, _ = self.session(English, options=LiveOptions(language=language))
            self.assertEqual(session.finish().state, "completed")
        for bad in ({"phrases": ("a",) * 65}, {"phrases": ("a" * 1025,)}):
            with self.assertRaises(ValueError):
                LiveSession(Markers, vad=SoundVad(), options=LiveOptions(**bad))
        for bad in ({"phrases": "word"}, {"phrases": (5,)}, {"language": 5}, {"max_utterance_s": True}):
            with self.assertRaises(ValueError):  # Before the model loads, and not once for each utterance.
                LiveOptions(**bad)
        for bad in ("", "x" * 129, 5, "\ud800"):
            with self.assertRaises(ValueError):
                LiveSession(Markers, vad=SoundVad(), recording_id=bad)

    def test_1000_start_and_cancel_cycles_leave_no_thread(self):
        before = threading.active_count()
        host = EngineHost(Markers)
        for n in range(1000):
            session = LiveSession(host if n % 2 else Markers, vad=SoundVad(), options=FAST)
            session.feed(tone(3000, (0, 5)))
            if n % 3 == 0:
                session.feed(silence(9000))
            self.assertEqual(session.cancel().state, "cancelled")
        host.close()
        until(lambda: threading.active_count() == before)


class DropTests(SessionCase):
    """A preview that no final confirmed is never a result, whatever ends the recording."""

    class Engine:
        info = EngineInfo("previews")

        def __init__(self, finals="heard"):
            self.finals = finals

        def run(self, request):
            if request.final and self.finals is None:
                raise RuntimeError
            return Recognition(self.finals if request.final else "preview only")

        def close(self):
            pass

    def preview(self, engine=None, **options):
        store = MemoryStore()
        session, events = self.session(engine or self.Engine, options=LiveOptions(), store=store, **options)
        session.feed(tone(9000))
        until(lambda: session.stats()["partials"])
        return session, events, store

    def assert_nothing_confirmed(self, report, events, store):
        self.assertTrue(any(isinstance(e, Partial) and "preview only" in e.stable + e.pending for e in events))
        self.assertEqual((report.text, report.commits, report.confirmed_sample), ("", 0, 0))
        self.assertEqual([e for e in events if isinstance(e, Commit)], [])
        self.assertEqual(store.records, [])
        self.assertNotEqual(report.state, "completed")

    def test_cancel_confirms_no_preview(self):
        session, events, store = self.preview()
        report = session.cancel()
        self.assert_nothing_confirmed(report, events, store)
        self.assertEqual((report.state, session.stats()["commits"]), ("cancelled", 0))

    def test_an_exception_in_the_host_confirms_no_preview(self):
        session, events, store = self.preview()
        with self.assertRaises(ConnectionError):
            with session:
                raise ConnectionError
        self.assert_nothing_confirmed(session.finish(), events, store)

    def test_a_final_that_fails_does_not_fall_back_to_the_preview(self):
        session, events, store = self.preview(partial(self.Engine, None))
        report = session.finish()
        self.assert_nothing_confirmed(report, events, store)
        self.assertEqual((report.state, report.problem.code), ("recoverable", "engine-failed"))
        session.resume(skip_utterance=True)
        report = session.finish()
        self.assertEqual((report.state, report.text, report.gaps), ("completed", "", 1))
        self.assertEqual([(c.kind, c.reason, c.text) for c in store.records], [("gap", "engine-failed", "")])

    def test_only_a_finish_confirms_and_it_uses_the_final(self):
        session, events, store = self.preview()
        report = session.finish()
        self.assertEqual((report.state, report.text), ("completed", "heard"))
        self.assertEqual([c.text for c in store.records if c.kind == "speech"], ["heard"])

    def test_a_dropped_decode_session_has_no_text(self):
        class Recognizer:
            def start_utt(self): pass
            def end_utt(self): pass
            def process_raw(self, data, no_search, full_utt): pass
            def hyp(self): return "preview only"

        for how in ("cancel", "abort", "revoke", "with", "error"):
            events = []
            session = DecodeSession(Recognizer(), on_event=events.append)
            session.feed(b"ab")
            session.drain()
            self.assertEqual([e["isFinal"] for e in events if e["type"] == "transcript"], [False])
            if how == "with":
                with session:
                    session.cancel()
            elif how == "error":
                with self.assertRaises(ConnectionError), session:
                    raise ConnectionError
            else:
                getattr(session, how)()
            with self.subTest(how=how):
                self.assertNotEqual(session.outcome.status, "completed")
                self.assertEqual(session.outcome.text, "")
                self.assertFalse(any(e.get("isFinal") or e["type"] == "end" for e in events))

    def test_a_replay_without_an_end_confirms_nothing(self):
        def transcript(revision, final):
            return {"type": "transcript", "segmentId": "a", "revision": revision, "text": "preview only", "isFinal": final}

        for ending in ([], [{"type": "error", "code": "unknown"}]):
            result = replay_voice_stream_events([{"type": "ready"}, transcript(1, False), *ending])
            self.assertEqual((result["confirmedText"], result["confirmedSegments"]), ("", []))
        result = replay_voice_stream_events([{"type": "ready"}, transcript(1, False), {"type": "end"}])
        self.assertEqual((result["confirmedText"], result["confirmedSegments"]), ("", []))


class SentAudioTests(SessionCase):
    class Host(EngineHost):
        """Notes what the session asks for. A withdrawn request counts too: the engine can have started it."""

        def __init__(self, *args, refuse=0, **options):
            super().__init__(*args, **options)
            self.asked, self.refuse = [], refuse

        def submit(self, request, *, owner, done):
            if request.final and self.refuse:
                self.refuse -= 1
                raise EngineError("engine-stalled", "queue-full")
            self.asked.append(request)
            return super().submit(request, owner=owner, done=done)

        def samples(self, final):
            return sum(len(request.pcm) // 2 for request in self.asked if request.final == final)

    def test_stats_count_the_audio_of_partials_and_of_finals(self):
        host = self.Host(Markers, warmup=False, refuse=3)
        self.addCleanup(host.close)
        session, _ = self.session(host, options=LiveOptions())
        before = session.stats()
        self.assertEqual((before["partial_samples"], before["final_samples"]), (0, 0))
        for n in range(20):
            session.feed(tone(1600, (0, n + 2)))
            until(lambda: session.stats()["partials"] * 3 >= n - 6)
        session.feed(silence(9000))
        self.assertEqual(session.finish().state, "completed")
        stats = session.stats()
        self.assertGreater(stats["partial_samples"], 32_000)
        self.assertGreaterEqual(stats["final_samples"], 32_000)
        self.assertEqual((stats["partial_samples"], stats["final_samples"]), (host.samples(False), host.samples(True)))

    def test_a_window_holds_the_audio_of_its_position_and_the_final_holds_everything(self):
        host = self.Host(Markers, warmup=False)
        self.addCleanup(host.close)
        session, events = self.session(host, options=LiveOptions(max_buffered_s=25))
        track = b""
        for n in range(100):  # 10 s, with one word for each 100 ms.
            track += tone(1600, (0, n + 2))
            session.feed(track[-3200:], timeout=None)
            until(lambda: session.stats()["partials"] * 3 >= n - 6)
        report = session.finish()
        words = [str(n + 2) for n in range(100)]
        self.assertEqual((report.state, report.text.split()), ("completed", words))
        windows = [r for r in host.asked if not r.final and r.start_sample]
        self.assertGreater(len(windows), 10)
        for request in host.asked:
            at = 2 * request.start_sample
            self.assertEqual(request.pcm, track[at : at + len(request.pcm)])
        for event in events:  # Every word of the preview, once and in order.
            if isinstance(event, Partial):
                shown = (event.stable + event.pending).split()
                self.assertEqual(shown, words[: len(shown)])
        self.assertFalse(any(e.revised for e in events if isinstance(e, Commit)))


class SharingTests(SessionCase):
    def test_many_sessions_on_one_host_with_a_short_queue(self):
        host = EngineHost(Markers, max_queue=2)
        self.addCleanup(host.close)
        options = LiveOptions(max_utterance_s=1, max_buffered_s=6, first_partial_ms=0, partial_interval_ms=0)
        sessions = [LiveSession(host, vad=SoundVad(), options=options) for _ in range(12)]
        for n in range(8):
            for owner, session in enumerate(sessions):
                audio = tone(3000, (0, 100 * owner + n + 2)) + silence(9000)
                self.assertTrue(session.feed(audio, timeout=None))
        for owner, session in enumerate(sessions):
            report = session.finish()
            self.assertEqual((report.state, report.text.split()),
                             ("completed", [str(100 * owner + n + 2) for n in range(8)]))
        self.assertEqual(host.stats()["state"], "ready")  # The sessions do not own it.

    def test_partials_reach_the_host_before_the_commit(self):
        session, events = self.session(options=LiveOptions())
        for n in range(30):
            session.feed(tone(1600, (0, 2 + n)))
            until(lambda: session.stats()["partials"] * 3 >= n - 6)
        session.finish()
        partials = [e for e in events if isinstance(e, Partial)]
        commit = next(e for e in events if isinstance(e, Commit))
        self.assertGreater(len(partials), 5)
        self.assertTrue(all(a.revision < b.revision and b.stable.startswith(a.stable)
                            for a, b in zip(partials, partials[1:])))
        self.assertTrue(commit.text.startswith(partials[-1].stable))
        self.assertFalse(commit.revised)


class ContractTests(unittest.TestCase):
    def test_commits_survive_the_wire(self):
        for commit in (
            Commit(0, 10, 0, "speech", 3, "等等，go", (TimedWord(1, 5, "等等"),), "zh", None, True, True),
            Commit(10, 20, 1, "silence", level_dbfs=-51.0),
            Commit(20, 30, 2, "gap", reason="overrun"),
        ):
            wire = json.loads(json.dumps(to_wire(commit, "r")))
            self.assertEqual(commit_from_wire(wire), commit)
            for key in ("startSample", "endSample", "segmentIndex"):
                with self.assertRaises(ValueError):
                    commit_from_wire({**wire, key: -1})
            for key, value in {
                "text": 123, "revision": "bad", "forced": 1, "revised": None, "language": 5, "levelDbfs": float("nan"),
                "reason": "", "words": [{"text": "a", "startSample": 1.5, "endSample": 2}],
            }.items():
                if key in wire or (commit.kind != "gap" and key in ("language", "levelDbfs", "words")):
                    with self.assertRaises((ValueError, TypeError), msg=key):
                        commit_from_wire({**wire, key: value})
        partial_event = to_wire(Partial(0, 10, 0, 1, "one", " two"), "r")
        self.assertEqual((partial_event["text"], partial_event["stableText"], partial_event["isFinal"]),
                         ("one two", "one", False))
        with self.assertRaises(ValueError):
            commit_from_wire(partial_event)

    def test_the_encoder_adds_what_a_receiver_needs(self):
        def kinds(lines):
            return [line["type"] for line in lines]

        encoder = WireEncoder("r")
        self.assertEqual(encoder.input(0), [])
        self.assertEqual(encoder.encode(Partial(0, 10, 0, 0, "", "one"))[0], {"type": "input", "recordingId": "r", "endSample": 10})
        self.assertEqual(kinds(encoder.encode(Partial(0, 9, 0, 1, "", "one"))), ["transcript"])
        self.assertEqual(kinds(encoder.encode(Problem("storage-failed", "OSError", True, 0, "wait"))), ["error"])
        self.assertEqual(kinds(encoder.input(20)), ["input"])  # A receiver takes that in a pause too.
        self.assertEqual(kinds(encoder.encode(Commit(0, 20, 0, "speech", 2, "one"))), ["resume", "transcript"])
        self.assertEqual(kinds(encoder.encode(Commit(20, 30, 1, "gap", reason="sleep"))), ["input", "gap"])
        self.assertEqual(kinds(encoder.encode(End("completed", 30, 2, 1))), ["end"])
        encoder.encode(Problem("engine-failed", "ValueError", True, 0, "wait"))
        self.assertEqual(kinds(encoder.encode(End("failed", 30, 2, 1))), ["end"])  # Nothing goes on here.
        self.assertEqual(kinds(WireEncoder("r", continued=True).encode(Commit(0, 20, 0, "silence"))),
                         ["resume", "input", "transcript"])

    def test_join_transcript(self):
        for parts, text in ((("我们", "明天"), "我们明天"), (("好", "ok", "好"), "好 ok 好"), (("a", "", "b"), "a b"),
                            (("안녕", "하세요"), "안녕 하세요"), ((), "")):
            self.assertEqual(join_transcript(parts), text)

    def test_the_runtime_imports_no_model_and_no_numpy(self):
        code = ("import sys, local_voice_runtime as r; r.LiveSession, r.EngineHost; "
                "print(sorted({'numpy', 'onnxruntime', 'mlx', 'pocketsphinx', 'faster_whisper'} & set(sys.modules)))")
        output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(output.strip(), "[]")

    def test_the_first_run_of_a_new_recording_starts_at_zero(self):
        with LiveSession(Markers, vad=SoundVad()) as session:
            self.assertEqual((session.next_sample, session.stats()["vad"]), (0, "SoundVad"))
        self.assertEqual(session.finish().end_sample, 0)


if __name__ == "__main__":
    unittest.main()
