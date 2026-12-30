"""The live state machine against a model that sees the whole recording at once. No threads, no clock."""
from __future__ import annotations

from collections import Counter
import hashlib
from itertools import product
import random
import re
import unittest

from local_voice import VOICE_STREAM_MAX_TEXT_BYTES
from local_voice_runtime.contracts import (
    SAMPLE_RATE, Commit, End, EngineInfo, LiveOptions, Partial, Problem, Recognition, StoredRecording, TimedWord,
    join_transcript,
)
from local_voice_runtime.core import (
    MAX_FINALS, Emit, LiveCore, Release, Store, Submit, Withdraw, split_units,
)

FRAME = 512
MS = SAMPLE_RATE // 1000


def expected_ranges(track, options, max_seconds=30, start=0):
    """Reference: (kind, start, end, forced) for a finished recording, by search over the whole track.

    `track` holds (probability, peak, samples) for a frame and (samples, reason) for a gap.
    """
    limit = int(min(options.max_utterance_s, max_seconds) * SAMPLE_RATE)
    pre_roll = min(options.pre_roll_ms * MS, limit // 4)
    endpoint = options.endpoint_ms * MS
    speculate = options.speculate_ms * MS or endpoint
    hold = int((options.max_buffered_s - 2.5) * SAMPLE_RATE)
    idle = min(30 * SAMPLE_RATE, hold)
    out, position, blocks = [], start, [[]]
    for item in track:
        if len(item) == 2:
            blocks[-1].append(item)
            blocks.append([])
        else:
            blocks[-1].append(item)

    def silence(a, b):
        if b > a:
            out.append(("silence", a, b, False))

    for block in blocks:
        gap = block.pop() if block and len(block[-1]) == 2 else None
        p = [item[0] for item in block]
        t = [position]
        for item in block:
            t.append(t[-1] + item[2])
        n, floor, k = len(p), position, 0
        while k < n:
            # Idle: the first pair of loud frames that ends at or after k.
            j = next((i for i in range(max(k, 1), n) if p[i] > 0.5 and p[i - 1] > 0.5), n)
            for i in range(k, j):
                if p[i] <= 0.5 and t[i + 1] - floor >= idle:
                    silence(floor, t[i + 1] - pre_roll)
                    floor = t[i + 1] - pre_roll
            if j == n:
                break
            begin = max(floor, t[j - 1] - pre_roll)
            silence(floor, begin)
            quiet_from, k, closed = None, j, False  # quiet_from: first frame of the present silence.
            voiced = True

            def speak_again(i):
                """Speech at frame i after a forced cut. A pause that a cut could fall into is silence."""
                nonlocal begin, voiced
                voiced = True
                if t[i] - begin >= limit * 3 // 5:
                    silence(begin, t[i] - pre_roll)
                    begin = t[i] - pre_roll

            while not closed:
                if k > j and k < n:
                    if p[k] < 0.35:
                        quiet_from = k if quiet_from is None else quiet_from
                    else:
                        if not voiced:
                            speak_again(k)
                        quiet_from = None
                if k == n:  # The block ends inside speech.
                    if voiced:
                        out.append(("speech", begin, t[n], False))
                        begin = t[n]
                    floor, closed = begin, True
                    break
                quiet = t[k + 1] - t[quiet_from] if quiet_from is not None else 0
                if quiet_from is not None and t[quiet_from] < begin:
                    quiet = t[k + 1] - begin
                if quiet >= endpoint:
                    if voiced:
                        out.append(("speech", begin, t[k + 1], False))
                        begin = t[k + 1]
                    floor, k, closed = begin, k + 1, True
                    break
                if voiced and quiet >= speculate:
                    again = next((i for i in range(k + 2, n) if p[i] > 0.5 and p[i - 1] > 0.5), n)
                    over = next((i for i in range(k + 1, n)
                                 if t[i + 1] - t[k + 1] + quiet >= endpoint or t[i + 1] - begin >= hold), n)
                    if again <= over and again < n:
                        k, quiet_from = again, None
                    else:
                        out.append(("speech", begin, t[k + 1], False))
                        floor, k, closed = t[k + 1], over + 1, True
                        break
                while t[k + 1] + FRAME > begin + limit:
                    if not voiced:
                        floor, closed = begin, True
                        break
                    seen = [i for i in range(k + 1) if t[i + 1] > begin]
                    inside = [i for i in seen if begin + limit * 3 // 5 <= (t[i] + t[i + 1]) // 2 <= begin + limit]
                    score = {}
                    for i in inside:
                        near = [p[m] for m in (i - 1, i, i + 1) if m in seen]
                        score[i] = (sum(near) / len(near), p[i], -i)
                    cut = min(score, key=score.get)
                    middle = (t[cut] + t[cut + 1]) // 2
                    out.append(("speech", begin, middle, True))
                    begin = middle
                    voiced, loud = False, next((m for m in range(cut, k + 1) if p[m] >= 0.35), None)
                    if loud is not None:
                        speak_again(loud)
                k += 1
        silence(floor, t[n])
        position = t[n]
        if gap is not None:
            if out and out[-1][0] == gap[1] and out[-1][2] == position:
                out[-1] = (gap[1], out[-1][1], position + gap[0], False)
            else:
                out.append((gap[1], position, position + gap[0], False))
            position += gap[0]
    return out


def words_of(start, end):
    """Deterministic text: one word for each 100 ms of the timeline."""
    return [f"w{n}" for n in range(-(-start // 1600), end // 1600)]


class Driver:
    """Runs the actions of a core and asserts the invariants after each step."""

    def __init__(self, test, options=LiveOptions(), info=EngineInfo("fake"), start=StoredRecording("r"), rng=None):
        self.test, self.options, self.rng = test, options, rng or random.Random(0)
        self.core = LiveCore(options, info, FRAME, start)
        self.limit = int(min(options.max_utterance_s, info.max_seconds) * SAMPLE_RATE)
        self.now = self.confirmed = self.released = start.confirmed_sample
        self.next_index = start.next_index
        self.jobs, self.dead, self.finals = {}, [], Counter()
        self.stored, self.events, self.partials = [], [], {}
        self.heard = []  # Ranges of the frames that can hold speech.
        self.ended = self.finishing = False
        self.store_fails, self.asked = 0.0, None

    def run(self, actions):
        test = self.test
        todo = list(actions)
        while todo:
            action = todo.pop(0)
            test.assertFalse(self.ended, "an action follows End")
            if isinstance(action, Submit):
                test.assertNotIn(action.job, self.jobs)
                test.assertLess(action.start, action.end)
                test.assertLessEqual(action.end, self.now)
                test.assertLessEqual(action.end - action.start, self.limit)
                test.assertGreaterEqual(action.start, self.released)
                test.assertTrue(any(a < action.end and action.start < b for a, b in self.heard), "only silence")
                if action.final:
                    self.finals[action.start, action.end] += 1
                    test.assertLessEqual(sum(job.final for job in self.jobs.values()), MAX_FINALS)
                else:
                    test.assertEqual(self.jobs, {}, "a partial waits for nothing")
                    test.assertNotEqual((action.start, action.end), self.asked, "the same audio twice")
                    self.asked = action.start, action.end
                self.jobs[action.job] = action
            elif isinstance(action, Withdraw):
                self.dead.append(self.jobs.pop(action.job))
            elif isinstance(action, Store):
                commit = action.commit
                test.assertEqual((commit.start_sample, commit.index), (self.confirmed, self.next_index))
                test.assertLess(commit.start_sample, commit.end_sample)
                if self.rng.random() < self.store_fails:
                    todo[:0] = self.core.on_store_failed(commit.index, "OSError")
                else:
                    self.stored.append(commit)
                    self.confirmed, self.next_index = commit.end_sample, commit.index + 1
                    todo[:0] = self.core.on_stored(commit.index)
            elif isinstance(action, Release):
                test.assertLessEqual(action.before_sample, self.confirmed)
                self.released = action.before_sample
            else:
                test.assertIsInstance(action, Emit)
                self.event(action.event)

    def event(self, event):
        test = self.test
        if isinstance(event, Commit):
            test.assertIs(event, self.stored[-1])
            test.assertNotIn(event, self.events)
            last = self.partials.pop(event.index, None)
            if last is not None:
                test.assertGreater(event.revision, last.revision)
                test.assertEqual(event.start_sample, last.start_sample)
                if event.kind == "speech":
                    stable = re.findall(r"\w+", last.stable.lower())
                    test.assertEqual(event.revised, re.findall(r"\w+", event.text.lower())[: len(stable)] != stable)
        elif isinstance(event, Partial):
            last = self.partials.get(event.index)
            if last is not None:
                test.assertGreater(event.revision, last.revision)
                test.assertTrue(event.stable.startswith(last.stable))
            test.assertGreaterEqual(event.index, self.next_index)
            self.partials[event.index] = event
        elif isinstance(event, End):
            self.ended = True
            test.assertEqual((event.commits, event.gaps),
                             (self.next_index, sum(c.kind == "gap" for c in self.stored)))
            if event.state == "completed":
                test.assertEqual((event.end_sample, self.confirmed), (self.now, self.now))
                test.assertEqual(self.jobs, {})
        else:
            test.assertEqual(event.retry_from_sample, self.confirmed)
        self.events.append(event)

    def frame(self, probability, peak=0, samples=FRAME):
        self.now += samples
        if not probability < 0.35:
            self.heard.append((self.now - samples, self.now))
        self.run(self.core.on_frame(probability, peak, samples))
        if not self.jobs and self.core.problem is None and not self.ended:  # Else the buffer fills for ever.
            self.test.assertLessEqual(self.now - self.released, (self.options.max_buffered_s - 2.4) * SAMPLE_RATE)

    def loud(self, count):
        for _ in range(count):
            self.frame(1.0, 9000)

    def quiet(self, count):
        for _ in range(count):
            self.frame(0.0)

    def gap(self, samples, reason):
        self.now += samples
        self.run(self.core.on_gap(samples, reason))

    def answer(self, job, text=None):
        if job in self.jobs:
            action = self.jobs.pop(job)
        else:
            action = next(action for action in self.dead if action.job == job)
        words = words_of(action.start, action.end)
        if not action.final and self.rng.random() < 0.5:  # An unstable tail.
            words[-1:] = [self.rng.choice(("x", "y"))]
        self.run(self.core.on_result(job, Recognition(" ".join(words) if text is None else text)))

    def fail(self, job, code="engine-failed"):
        self.jobs.pop(job, None)
        self.run(self.core.on_failure(job, code, "RuntimeError"))

    def finish(self):
        """Answer, resume and finish until the end."""
        self.store_fails = 0
        if not self.finishing:
            self.finishing = True
            self.run(self.core.on_finish())
        for _ in range(10_000):
            if self.ended:
                return
            if self.jobs:
                self.answer(next(iter(self.jobs)))
            else:
                self.test.assertIsNotNone(self.core.problem, "the session waits for nothing")
                self.run(self.core.on_resume(False))
        self.test.fail("the session does not end")

    def ranges(self):
        out = []
        for commit in self.stored:
            kind = commit.reason or commit.kind
            if out and commit.kind == "gap" and out[-1][0] == kind != "engine-failed":
                out[-1] = (kind, out[-1][1], commit.end_sample, False)
            else:
                out.append((kind, commit.start_sample, commit.end_sample, commit.forced))
        return out


def random_track(rng):
    """Speech, silence, noise near both thresholds, and gaps."""
    track = []
    for _ in range(rng.randint(1, 9)):
        kind = rng.random()
        count = rng.randint(1, 45)
        if kind < 0.45:
            track += [(rng.uniform(0.5, 1), rng.randint(500, 32768), FRAME) for _ in range(count)]
        elif kind < 0.75:
            track += [(rng.uniform(0, 0.36), rng.randint(0, 300), FRAME) for _ in range(count)]
        elif kind < 0.9:
            track += [(rng.uniform(0.2, 0.7), rng.randint(0, 900), FRAME) for _ in range(count)]
        else:
            if track and len(track[-1]) == 3:
                track.append((rng.random(), 5, rng.randint(1, FRAME)))
            track.append((rng.randint(1, 50_000), rng.choice(("overrun", "sleep"))))
    return track


class ModelTests(unittest.TestCase):
    def test_10000_random_recordings_match_the_whole_track_model(self):
        self.play(range(10_000), (32, 100, 340))

    def test_an_endpoint_beyond_the_length_limit_matches_the_model_too(self):
        self.play(range(10_000, 13_000), (1000, 3000, 6000))

    def play(self, seeds, endpoints):
        seen = Counter()
        for seed in seeds:
            rng = random.Random(seed)
            speculate = rng.choice((0, 64, 160))
            limit = rng.choice((1, 1.5, 3))
            options = LiveOptions(
                max_buffered_s=60 if max(endpoints) < 1000 else rng.choice((limit + 5, 60)),
                partials=rng.random() < 0.8, pre_roll_ms=rng.choice((0, 100, 200)), speculate_ms=speculate,
                endpoint_ms=speculate + rng.choice(endpoints), max_utterance_s=limit,
                first_partial_ms=rng.choice((0, 100, 320)), partial_interval_ms=rng.choice((0, 60, 240)),
                stable_holdback=rng.randint(0, 3),
            )
            info = EngineInfo("fake", max_seconds=rng.choice((1, 2, 30)))
            start = rng.choice((StoredRecording("r"), StoredRecording("r", 12_345, 7)))
            driver = Driver(self, options, info, start, rng)
            driver.store_fails = rng.choice((0, 0, 0.1))
            failures = rng.choice((0, 0, 0.4))
            speed = rng.random()
            track = random_track(rng)
            cancel_at = rng.randrange(len(track)) if rng.random() < 0.1 else None
            with self.subTest(seed=seed):
                for position, item in enumerate(track):
                    if position == cancel_at:
                        driver.run(driver.core.on_cancel())
                        self.assertEqual(driver.events[-1].state, "cancelled")
                        for action in (*driver.jobs.values(), *driver.dead):  # Late answers change nothing.
                            self.assertEqual(driver.core.on_result(action.job, Recognition("late")), [])
                        self.assertEqual(driver.core.on_cancel(), [])
                        self.assertEqual(driver.core.on_frame(1, 9, FRAME), [])
                        break
                    driver.gap(*item) if len(item) == 2 else driver.frame(*item)
                    while driver.jobs and rng.random() < speed:
                        job = rng.choice(list(driver.jobs))
                        driver.fail(job) if rng.random() < failures else driver.answer(job)
                    if driver.dead and rng.random() < 0.1:
                        driver.answer(rng.choice(driver.dead).job)
                    if driver.core.problem is not None and rng.random() < 0.3:
                        driver.run(driver.core.on_resume(rng.random() < 0.5))
                else:
                    driver.finish()
                    skipped = {(c.start_sample, c.end_sample) for c in driver.stored if c.reason == "engine-failed"}
                    expected = [("engine-failed", *item[1:3], False) if item[1:3] in skipped else item for item in
                                expected_ranges(track, options, info.max_seconds, start.confirmed_sample)]
                    self.assertEqual(driver.ranges(), expected)
                self.assertEqual(driver.core.gaps, sum(c.kind == "gap" for c in driver.stored))
            seen.update(("problem" if isinstance(e, Problem) else e.state if isinstance(e, End)
                         else e.kind if isinstance(e, Commit) else "partial") for e in driver.events)
            seen["forced"] += sum(c.forced for c in driver.stored)
            seen["skipped"] += sum(c.reason == "engine-failed" for c in driver.stored)
            seen["revised"] += sum(c.revised for c in driver.stored)
        for kind in ("speech", "silence", "gap", "partial", "problem", "completed", "cancelled", "forced", "skipped",
                     "revised"):
            self.assertGreater(seen[kind], len(seeds) // 50, (kind, seen))

    def test_every_order_of_six_events_up_to_length_six(self):
        """P: partial result. T: 160 ms of silence. S: speech. F: final result. E: endpoint. C: cancel."""
        def play(order):
            driver = Driver(self)
            driver.loud(14)
            self.assertEqual(len(driver.jobs), 1)
            for step in order:
                if driver.ended:
                    break
                if step == "T":
                    driver.quiet(5)
                elif step == "S":
                    driver.loud(2)
                elif step == "E":
                    driver.quiet(16)
                elif step == "C":
                    driver.run(driver.core.on_cancel())
                else:
                    job = next((a.job for a in driver.jobs.values() if a.final == (step == "F")), None)
                    if job is not None:
                        driver.answer(job)
            if not driver.ended:
                driver.finish()
                track = [(1.0, 9000, FRAME)] * 14
                for step in order:
                    track += {"T": [(0.0, 0, FRAME)] * 5, "S": [(1.0, 9000, FRAME)] * 2,
                              "E": [(0.0, 0, FRAME)] * 16}.get(step, [])
                self.assertEqual(driver.ranges(), expected_ranges(track, LiveOptions()), order)
                self.assertTrue(all(count == 1 for count in driver.finals.values()), "a final was decoded twice")

        for length in range(1, 7):
            for order in product("PTSFEC", repeat=length):
                if "C" not in order[:-1]:  # Nothing happens after a cancel.
                    play(order)


class PolicyTests(unittest.TestCase):
    def driver(self, **options):
        return Driver(self, LiveOptions(**options))

    def test_speculative_final_is_ready_at_the_endpoint(self):
        driver = self.driver(partials=False)
        driver.quiet(10)
        driver.loud(20)
        driver.quiet(5)  # 160 ms.
        (final,) = driver.jobs.values()
        self.assertEqual((final.start, final.end, final.final), (10 * FRAME - 3200, 35 * FRAME, True))
        driver.answer(final.job)
        self.assertEqual([c.kind for c in driver.stored], ["silence"])
        driver.quiet(10)
        self.assertEqual(len(driver.stored), 1)
        driver.quiet(1)  # 512 ms: the first frame at or after the endpoint.
        self.assertEqual((driver.stored[-1].kind, driver.stored[-1].end_sample), ("speech", 35 * FRAME))
        self.assertEqual(driver.stored[-1].text.split(), words_of(final.start, final.end))

    def test_speech_again_withdraws_the_final_and_one_loud_frame_does_not(self):
        driver = self.driver(partials=False)
        driver.loud(20)
        driver.quiet(5)
        (first,) = driver.jobs
        driver.frame(0.9, 5000)
        driver.quiet(1)
        self.assertEqual(list(driver.jobs), [first])
        driver.loud(2)
        self.assertEqual((driver.jobs, len(driver.dead)), ({}, 1))
        self.assertEqual(driver.core.on_result(first, Recognition("late")), [])
        self.assertEqual(driver.core.late_results, 1)
        driver.quiet(16)
        driver.answer(*driver.jobs)
        self.assertEqual(driver.stored[-1].end_sample, (20 + 7 + 2 + 5) * FRAME)

    def test_partials_never_queue_and_stable_text_only_grows(self):
        driver = self.driver()
        driver.loud(100)
        self.assertEqual(len(driver.jobs), 1)  # A slow engine gets one request, not twelve.
        for text in ("one two three", "one two three four", "one too three four five", "one two three four five six"):
            driver.answer(*driver.jobs, text)
            driver.loud(8)
        partials = [e for e in driver.events if isinstance(e, Partial)]
        self.assertEqual([p.stable for p in partials], ["", "one", "one", "one"])
        self.assertEqual("".join((partials[2].stable, partials[2].pending)), "one too three four five")
        driver.quiet(16)
        driver.answer(*driver.jobs, "Won two.")
        self.assertTrue(driver.stored[-1].revised)

    def test_revised_ignores_case_and_punctuation(self):
        for text, revised in (("Hello, world and more", False), ("hello word and more", True), ("", True)):
            driver = self.driver(stable_holdback=0)
            driver.loud(12)
            driver.answer(*driver.jobs, "hello world")
            driver.loud(10)
            driver.answer(*driver.jobs, "hello world and")
            driver.quiet(16)
            driver.answer(*driver.jobs, text)
            self.assertEqual(driver.stored[-1].revised, revised, text)

    def test_mandarin_units_are_characters(self):
        self.assertEqual(split_units("等等，go on 等"), ["等", "等", "，", "go", " on", " ", "等"])
        driver = self.driver()
        driver.loud(12)
        for text in ("我们明天", "我们明天再讨论", "我们明天再讨论吧"):
            driver.answer(*driver.jobs, text)
            driver.loud(8)
        self.assertEqual([e.stable for e in driver.events], ["", "我们", "我们明天再"])

    def test_forced_cut_takes_the_quietest_frame_and_keeps_speaking(self):
        driver = Driver(self, LiveOptions(partials=False), EngineInfo("short", max_seconds=5))
        for n in range(400):
            driver.frame(0.55 if n % 50 == 40 else 1.0, 9000)
        driver.finish()
        speech = [c for c in driver.stored if c.kind == "speech"]
        self.assertEqual([c.end_sample for c in speech[:-1]], [140 * FRAME + 256, 290 * FRAME + 256])
        self.assertEqual([c.forced for c in speech], [True, True, False])
        self.assertEqual(driver.ranges()[0][1], 0)

    def test_silence_after_a_forced_cut_is_not_decoded(self):
        driver = Driver(self, LiveOptions(partials=False, endpoint_ms=2000, speculate_ms=0),
                        EngineInfo("short", max_seconds=1))
        driver.loud(20)
        driver.quiet(80)
        driver.finish()
        self.assertEqual([c.kind for c in driver.stored], ["speech", "silence"])

    def test_a_pause_longer_than_the_limit_is_silence_when_speech_comes_back(self):
        """A valid endpoint can be longer than an utterance. The pause was cut into pieces and decoded as speech."""
        for speculate in (160, 0):
            driver = self.driver(partials=False, max_utterance_s=1, speculate_ms=speculate, endpoint_ms=5000)
            driver.loud(25)
            driver.quiet(110)
            driver.loud(20)
            driver.finish()
            back = 135 * FRAME - 3200
            self.assertEqual([(c.kind, c.start_sample, c.end_sample) for c in driver.stored], [
                ("speech", 0, 30 * FRAME + 256), ("silence", 30 * FRAME + 256, back), ("speech", back, 155 * FRAME)])

    def test_values_that_are_not_probabilities_keep_the_ledger_exact(self):
        for value, meant in ((3.0, 1.0), (float("inf"), 1.0), (float("nan"), 1.0), (-7.0, 0.0), (float("-inf"), 0.0)):
            for tail in (0, 10):
                with self.subTest(value=value, tail=tail):
                    driver = self.driver(max_utterance_s=1)
                    track = [(1.0, 9000, FRAME)] * 15 + [(value, 9000, FRAME)] * 60 + [(value, 9000, tail)] * bool(tail)
                    for item in track:
                        driver.frame(*item)
                    driver.finish()
                    clean = [(meant if p == value or p != p else p, peak, n) for p, peak, n in track]
                    self.assertEqual(driver.ranges(), expected_ranges(clean, driver.options))
                    self.assertEqual(driver.core.detector_errors, 60 + bool(tail))

    def test_long_silence_moves_the_cursor_and_keeps_its_level(self):
        driver = self.driver()
        for n in range(3000):
            driver.frame(0.0, 92 if n == 100 else 10)
        self.assertEqual([c.level_dbfs for c in driver.stored], [-51.0, -70.3, -70.3])
        self.assertEqual(driver.now - driver.confirmed < 31 * SAMPLE_RATE, True)
        driver.loud(3)
        self.assertEqual(driver.stored[-1].end_sample, 3000 * FRAME - 3200)
        digital = self.driver()
        digital.quiet(5)
        digital.finish()
        self.assertEqual(digital.stored[0].level_dbfs, -96.3)

    def test_silence_never_fills_a_small_buffer(self):
        """The buffer must always free room without more audio: the driver checks it after each frame."""
        for options in (dict(max_buffered_s=25), dict(max_buffered_s=6, max_utterance_s=1, endpoint_ms=10_000),
                        dict(max_buffered_s=6, max_utterance_s=1, endpoint_ms=10_000, speculate_ms=0)):
            driver = self.driver(partials=False, **options)
            driver.quiet(1000)
            driver.loud(20)
            for _ in range(2000):
                driver.quiet(1)
                for job in list(driver.jobs):
                    driver.answer(job)
            driver.finish()
            self.assertEqual(sum(c.kind == "speech" for c in driver.stored), 1)

    def test_failed_final_is_tried_twice_then_waits_for_the_host(self):
        for skip in (False, True):
            driver = self.driver(partials=False)
            driver.loud(20)
            driver.quiet(20)
            driver.fail(*driver.jobs)
            self.assertEqual((driver.events, len(driver.jobs)), ([], 1))
            driver.fail(*driver.jobs, "engine-timeout")
            (problem,) = driver.events
            self.assertEqual((problem.code, problem.recoverable, problem.retry_from_sample),
                             ("engine-timeout", True, 0))
            driver.loud(20)
            driver.quiet(20)
            self.assertEqual(driver.jobs, {})
            driver.run(driver.core.on_resume(skip))
            driver.finish()
            kinds = [(c.kind, c.reason) for c in driver.stored]
            self.assertEqual(kinds[0], ("gap", "engine-failed") if skip else ("speech", None))
            self.assertEqual(kinds[2], ("speech", None))
            self.assertEqual(driver.events[-1].state, "completed")

    def test_a_failed_speculative_final_reports_only_if_the_utterance_ends(self):
        driver = self.driver(partials=False)
        driver.loud(20)
        driver.quiet(5)
        driver.fail(*driver.jobs)
        driver.fail(*driver.jobs)
        self.assertEqual(driver.events, [])
        driver.loud(2)
        driver.quiet(16)
        driver.finish()
        self.assertEqual([type(e) for e in driver.events], [Commit, Commit, End])

    def test_invalid_results_are_failures(self):
        for bad in (None, "text", Recognition(3), Recognition("x", (TimedWord(0, 10**9, "x"),)),
                    Recognition("x", (TimedWord(5, 5, "x"),)), Recognition("x", language=1),
                    Recognition("a\ud800b"), Recognition("字" * 11_000),  # No store or wire can hold these.
                    Recognition("x", (TimedWord(0, 1, "\udc00"),)), Recognition("x", language="\ud800"),
                    Recognition("x", None),
                    Recognition("x", tuple(TimedWord(n, n + 1, "x") for n in range(2049)))):
            driver = self.driver(partials=False)
            driver.loud(20)
            driver.quiet(16)
            for _ in range(2):
                (job,) = driver.jobs
                del driver.jobs[job]
                driver.run(driver.core.on_result(job, bad))
            self.assertEqual((driver.events[0].code, driver.events[0].detail), ("engine-failed", "invalid-result"))

    def test_word_positions_become_absolute(self):
        driver = self.driver(partials=False)
        driver.quiet(20)
        driver.loud(20)
        driver.quiet(16)
        (action,) = driver.jobs.values()
        driver.jobs.clear()
        driver.run(driver.core.on_result(action.job, Recognition(" hi", (TimedWord(10, 20, " hi", "e"),), "en")))
        commit = driver.stored[-1]
        self.assertEqual(commit.words, (TimedWord(action.start + 10, action.start + 20, " hi", "e"),))
        self.assertEqual((commit.text, commit.language), ("hi", "en"))

    def test_storage_failure_keeps_the_commit_and_the_end(self):
        core = LiveCore(LiveOptions(), EngineInfo("fake"), FRAME, StoredRecording("r"))
        core.on_frame(0, 0, FRAME)
        (store,) = core.on_finish()
        (problem,) = core.on_store_failed(0, "OSError")
        self.assertEqual(problem.event.code, "storage-failed")
        self.assertEqual(core.on_resume(False), [store])
        *_, end = core.on_stored(0)
        self.assertIsInstance(end.event, End)
        core.on_store_failed(1, "OSError")
        self.assertEqual(core.on_resume(False), [end])

    def test_adjacent_gaps_merge_and_stay_bounded(self):
        driver = self.driver(partials=False)
        driver.loud(20)
        for n in range(5000):  # The final before them never returns.
            driver.gap(10, "a" if n < 2500 else "ab"[n % 2])
        self.assertLess(len(driver.core._queue), 1030)
        driver.finish()
        self.assertEqual(driver.stored[-1].end_sample, 20 * FRAME + 50_000)

    def test_a_detector_frame_must_fit_the_engine_limit(self):
        with self.assertRaises(ValueError):
            LiveCore(LiveOptions(), EngineInfo("tiny", max_seconds=0.1), FRAME, StoredRecording("r"))


def long_track(rng):
    """Up to 40 s with long speech, pauses of every length, and a gap now and then. Uses rng.random() only."""
    track = []
    for _ in range(1 + int(rng.random() * 6)):
        track += [(1.0, 9000, FRAME)] * int(rng.random() * 420)
        track += [(0.0, 9, FRAME)] * int(rng.random() * rng.random() * 40)
        if rng.random() < 0.1:
            track.append((1 + int(rng.random() * 9000), "sleep"))
    return track


def play_actions(options, seed):
    """Every action of one recording, with an engine that answers late, never the same way twice, or not at all."""
    rng = random.Random(seed)
    core = LiveCore(options, EngineInfo("fake"), FRAME, StoredRecording("r"))
    jobs, actions, speed, failures = {}, [], 0.05 + rng.random(), rng.random() * 0.1

    def run(new):
        todo = list(new)
        while todo:
            action = todo.pop(0)
            actions.append(action)
            if isinstance(action, Submit):
                jobs[action.job] = action
            elif isinstance(action, Withdraw):
                del jobs[action.job]
            elif isinstance(action, Store):
                todo[:0] = core.on_stored(action.commit.index)

    def answer():
        job, action = next(iter(jobs.items()))
        del jobs[job]
        if not action.final and rng.random() < failures:
            run(core.on_failure(job, "engine-failed", "RuntimeError"))
            return
        words = words_of(action.start, action.end)
        if not action.final and rng.random() < 0.3:
            words[-1:] = ["x"]
        run(core.on_result(job, Recognition(" ".join(words))))

    for item in long_track(rng):
        run(core.on_gap(*item) if len(item) == 2 else core.on_frame(*item))
        while jobs and rng.random() < speed:
            answer()
    run(core.on_finish())
    while jobs:
        answer()
    return actions


def covered(ranges):
    """Samples that at least one range holds."""
    total = end = 0
    for start, stop in sorted(ranges):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


class DropTests(unittest.TestCase):
    def test_partial_text_never_reaches_a_commit(self):
        """4,000 recordings that stop anywhere and end in each way. Only a final can become a commit."""
        ends, shown = Counter(), 0
        for seed in range(4000):
            rng = random.Random(seed)
            driver = Driver(self, rng=rng)
            for _ in range(rng.randint(5, 220)):
                driver.frame(1.0 if rng.random() < 0.85 else 0.0, 900)
                while driver.jobs and rng.random() < 0.4:
                    job = rng.choice(list(driver.jobs))
                    driver.answer(job, "FINAL" if driver.jobs[job].final else "PARTIAL")
            open_partials = len(driver.partials)
            how = rng.choice(("finish", "cancelled", "failed"))
            if how == "finish":
                driver.finishing = True
                driver.run(driver.core.on_finish())
                while driver.jobs:
                    job = next(iter(driver.jobs))
                    driver.answer(job, "FINAL" if driver.jobs[job].final else "PARTIAL")
            else:
                driver.run(driver.core.on_cancel(how))
            with self.subTest(seed=seed, how=how):
                self.assertEqual({c.text for c in driver.stored if c.kind == "speech"} - {"FINAL"}, set())
                self.assertEqual(driver.events[-1].state, "completed" if how == "finish" else how)
                self.assertEqual(sum(isinstance(e, End) for e in driver.events), 1)
                if how != "finish":  # The open preview is neither a commit nor counted as one.
                    self.assertEqual(driver.events[-1].commits, len(driver.stored))
                    self.assertEqual(sum(isinstance(e, Commit) for e in driver.events), len(driver.stored))
                    shown += open_partials
            ends[how] += 1
        self.assertGreater(min(ends.values()), 1000)
        self.assertGreater(shown, 1000, "too few recordings ended with an open preview")


class WindowTests(unittest.TestCase):
    """After partial_full_s of one utterance a partial decodes about the last second. A final decodes everything."""

    BASELINE_REPEATED = 12_379_136  # Samples: 773.696 s at 0.2.1, for the same 20 s.

    def driver(self, **options):
        return Driver(self, LiveOptions(**options))

    def speak(self, driver, frames, text=None):
        """Loud frames for an engine that answers at once. Returns the partial requests."""
        asked = []
        for _ in range(frames):
            driver.frame(1.0, 9000)
            while driver.jobs:
                action = next(iter(driver.jobs.values()))
                if not action.final:
                    asked.append(action)
                words = " ".join(words_of(action.start, action.end))
                driver.answer(action.job, words if text is None else text(action))
        return asked

    def test_twenty_seconds_send_a_tenth_of_the_repeated_audio_in_as_many_partials(self):
        driver = self.driver()
        asked = self.speak(driver, 625)
        driver.finish()
        finals = [span for span, count in driver.finals.items() for _ in range(count)]
        ranges = [(a.start, a.end) for a in asked] + finals
        sent = sum(end - start for start, end in ranges)
        self.assertGreaterEqual(len(asked), 77)
        self.assertEqual(sum(isinstance(e, Partial) for e in driver.events), len(asked))
        self.assertEqual(covered(ranges), 320_000)
        self.assertLessEqual(10 * (sent - covered(ranges)), self.BASELINE_REPEATED)
        self.assertEqual(finals, [(c.start_sample, c.end_sample) for c in driver.stored])
        self.assertEqual((finals[0][0], finals[0][1], finals[1][1]), (0, finals[1][0], 320_000))

    def test_thirty_seconds_restores_the_actions_of_0_2_1(self):
        """The digest is of the actions that commit e6a71fa returned for the same 300 recordings."""
        digest = hashlib.sha256()
        for seed in range(300):
            for action in play_actions(LiveOptions(partial_full_s=30), seed):
                digest.update(repr(action).encode())
        self.assertEqual(digest.hexdigest(), "2f7c981900832721826a1959a838730d9e7a729b2b61df2dfae050a8138b823c")

    def test_finals_and_commits_do_not_depend_on_the_window(self):
        windowed = 0
        for seed in range(2000):
            runs = []
            for full in (4, 30):
                actions = play_actions(LiveOptions(partial_full_s=full), seed)
                commits = [a.commit for a in actions if isinstance(a, Store)]
                runs.append((
                    [(a.start, a.end) for a in actions if isinstance(a, Submit) and a.final],
                    [(c.start_sample, c.end_sample, c.index, c.kind, c.text, c.words, c.forced, c.reason, c.revision)
                     for c in commits],
                    [(a.event.start_sample, a.event.end_sample, a.event.index, a.event.revision) for a in actions
                     if isinstance(a, Emit) and isinstance(a.event, Partial)],
                ))
                starts = {commit.start_sample for commit in commits}
                moved = sum(isinstance(a, Submit) and not a.final and a.start not in starts for a in actions)
                if full == 30:
                    self.assertEqual(moved, 0, seed)
                windowed += moved
            self.assertEqual(*runs, seed)
        self.assertGreater(windowed, 10_000)

    def test_a_partial_starts_at_the_utterance_for_four_seconds_and_then_near_its_end(self):
        driver = self.driver()
        asked = self.speak(driver, 600)
        for action in asked:
            if action.end <= 4 * SAMPLE_RATE:
                self.assertEqual(action.start, 0)
            else:
                self.assertGreaterEqual(action.end - action.start, SAMPLE_RATE // 2)
                self.assertLessEqual(action.end - action.start, SAMPLE_RATE)
        later = [a for a in asked if a.end > 4 * SAMPLE_RATE]
        self.assertEqual(covered([(a.start, a.end) for a in later]), later[-1].end - later[0].start)  # No hole.
        partials = [e for e in driver.events if isinstance(e, Partial)]
        self.assertEqual({p.start_sample for p in partials}, {0})
        self.assertEqual([p.end_sample for p in partials], [a.end for a in asked])
        self.assertEqual([p.revision for p in partials], list(range(len(partials))))

    def test_stable_text_grows_only_from_a_decode_of_the_whole_utterance(self):
        driver = self.driver()
        asked = self.speak(driver, 600)
        partials = [e for e in driver.events if isinstance(e, Partial)]
        full = [p for p, a in zip(partials, asked) if a.start == 0]
        self.assertEqual({p.stable for p in partials[len(full):]}, {full[-1].stable})
        self.assertGreater(len(full[-1].stable.split()), 30)
        driver.finish()
        self.assertFalse(any(c.revised for c in driver.stored))

    def test_words_are_joined_and_never_removed(self):
        """The preview is the text of each window in order, with the join rule of the transcript."""
        for word, expected in (("very", " "), ("很", ""), ("very very", " "), ("好 ok", " "), ("ok 好", " ")):
            driver = self.driver()
            asked = self.speak(driver, 300, lambda action: word)
            last = [e for e in driver.events if isinstance(e, Partial)][-1]
            shown = last.stable + last.pending
            pieces = len({a.start for a in asked})
            self.assertGreater(pieces, 5)
            self.assertEqual(shown, expected.join([word] * pieces), word)
            self.assertEqual(shown, join_transcript([word] * pieces))

    def test_a_cut_between_an_empty_and_a_full_window_adds_no_space(self):
        for empty in range(3):
            driver = self.driver()
            starts = {}
            self.speak(driver, 230, lambda a: "" if starts.setdefault(a.start, len(starts)) == empty else "word")
            self.assertGreater(len(starts), 3)
            last = [e for e in driver.events if isinstance(e, Partial)][-1]
            self.assertEqual(last.stable + last.pending, " ".join(["word"] * (len(starts) - 1)))

    def test_a_failed_or_withdrawn_partial_loses_no_text_and_no_audio(self):
        driver = self.driver()
        self.speak(driver, 200)
        for lost in ("fail", "withdraw", "fail"):
            while not driver.jobs:
                driver.frame(1.0, 9000)
            if lost == "fail":
                driver.fail(next(iter(driver.jobs)))
                driver.loud(1)
            else:
                driver.quiet(5)  # The speculative final takes its place, and speech withdraws that.
                self.assertTrue(all(job.final for job in driver.jobs.values()))
                driver.loud(2)
        (action,) = self.speak(driver, 12)[:1]
        last = [e for e in driver.events if isinstance(e, Partial)][-1]
        heard = (last.stable + last.pending).split()
        self.assertEqual(heard, sorted(set(heard), key=lambda w: int(w[1:])))
        self.assertGreaterEqual(len(heard), len(words_of(0, last.end_sample)) - len({action.start}) - 12)

    def test_a_forced_cut_starts_with_the_whole_utterance_again(self):
        driver = self.driver()
        asked = self.speak(driver, 900)
        first, second = driver.stored[0], [a for a in asked if a.end > driver.stored[0].end_sample + 9000]
        self.assertTrue(first.forced)
        self.assertEqual({a.start for a in second if a.end - first.end_sample <= 4 * SAMPLE_RATE}, {first.end_sample})
        self.assertGreater(second[-1].start, first.end_sample + 4 * SAMPLE_RATE)
        partials = [e for e in driver.events if isinstance(e, Partial) and e.start_sample == first.end_sample]
        self.assertFalse(any("w0 " in p.stable + p.pending for p in partials))

    def test_a_preview_that_no_wire_can_hold_is_not_sent(self):
        """Each window fits, but together they do not. The final is untouched."""
        driver = self.driver()
        self.speak(driver, 400, lambda action: "字" * 4000)
        sizes = [len((e.stable + e.pending).encode()) for e in driver.events if isinstance(e, Partial)]
        self.assertGreater(max(sizes), 12_000)
        self.assertLessEqual(max(sizes), VOICE_STREAM_MAX_TEXT_BYTES)
        self.assertGreater(driver.core.partial_failures, 0)
        driver.finish()
        self.assertEqual([c.kind for c in driver.stored], ["speech"])

    def test_word_positions_are_checked_against_the_window(self):
        for size, failures in ((SAMPLE_RATE // 4, 0), (4 * SAMPLE_RATE, 1)):
            driver = self.driver()
            self.speak(driver, 160)
            while not driver.jobs:
                driver.frame(1.0, 9000)
            (action,) = driver.jobs.values()
            self.assertGreater(action.start, 0)
            del driver.jobs[action.job]
            driver.run(driver.core.on_result(action.job, Recognition("w", (TimedWord(0, size, "w"),))))
            self.assertEqual(driver.core.partial_failures, failures)

    def test_what_a_window_keeps_is_bounded(self):
        for full in (0, 4, 30):
            driver = self.driver(partial_full_s=full, partial_interval_ms=0, first_partial_ms=0)
            most = 0
            for _ in range(600):
                self.speak(driver, 1)
                if driver.core._open is not None:
                    most = max(most, len(driver.core._open.ends))
            self.assertGreater(most, 0)
            self.assertLessEqual(most, SAMPLE_RATE // 2 // FRAME + 2)

    def test_partial_full_s_is_a_number_from_0_to_30(self):
        for value in (0, 0.5, 4, 30):
            self.assertEqual(LiveOptions(partial_full_s=value).partial_full_s, value)
        for value in (-1, 30.1, float("nan"), float("inf"), True, "4", None):
            with self.assertRaises(ValueError):
                LiveOptions(partial_full_s=value)


if __name__ == "__main__":
    unittest.main()
