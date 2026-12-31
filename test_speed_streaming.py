"""Contracts, sample accounting and latency with synthetic audio and stand-in engines."""
from collections import deque
from dataclasses import astuple, replace
import multiprocessing
import os
from queue import SimpleQueue
import random
import threading
import time
import unittest

from local_voice import VOICE_STREAM_MAX_TEXT_BYTES
from local_voice_runtime import (
    LOW_LATENCY, Commit, EngineError, EngineHost, EngineInfo, FinalTiming, LiveOptions, LiveSession, Partial,
    PartialTiming, Recognition, RecognitionRequest, StoredRecording, commit_from_wire, to_wire,
)
from local_voice_runtime.core import Emit, LiveCore, Store, Submit, Withdraw
from test_live_session import FRAME, MemoryStore, SoundVad, silence, tone


class CoreTests(unittest.TestCase):
    def core(self, options=LOW_LATENCY, streaming=False):
        return LiveCore(options, EngineInfo('test', streaming=streaming), FRAME, StoredRecording('r'))

    def test_defaults_and_validation(self):
        self.assertEqual(LOW_LATENCY, LiveOptions(first_partial_ms=200, partial_interval_ms=160,
                                                  speculate_ms=96, endpoint_ms=320))
        options = LiveOptions()
        self.assertEqual((options.first_partial_ms, options.partial_interval_ms, options.speculate_ms,
                          options.endpoint_ms, options.alternatives), (320, 240, 160, 500, 0))
        for value in (True, -1, 9, None, '1', 2.5):
            with self.assertRaises(ValueError):
                LiveOptions(alternatives=value)
        self.assertEqual(LiveOptions(alternatives=8).alternatives, 8)

    def test_flush_tiles_random_recordings(self):
        rng = random.Random(1204)
        for _ in range(1000):
            core = self.core(replace(LOW_LATENCY, max_utterance_s=1))
            cursor = end = index = 0
            pending = []

            def run(actions):
                nonlocal cursor, index
                todo = deque(actions)
                while todo:
                    action = todo.popleft()
                    if isinstance(action, Submit):
                        pending.append(action.job)
                    elif isinstance(action, Store):
                        todo.extend(core.on_stored(action.commit.index))
                    elif isinstance(action, Emit) and isinstance(action.event, Commit):
                        commit = action.event
                        self.assertEqual((commit.index, commit.start_sample), (index, cursor))
                        self.assertGreater(commit.end_sample, cursor)
                        index += 1
                        cursor = commit.end_sample

            for _ in range(rng.randrange(5, 100)):
                roll = rng.randrange(40)
                if roll < 3:
                    run(core.on_flush())
                elif roll == 3:
                    size = rng.randint(1, 2000)
                    end += size
                    run(core.on_gap(size, 'skip'))
                else:
                    end += FRAME
                    run(core.on_frame(rng.choice((0, 0.7, 1)), 10, FRAME))
                if pending and rng.randrange(3) == 0:
                    run(core.on_result(pending.pop(rng.randrange(len(pending))), Recognition('word')))
            run(core.on_flush())
            while pending:
                run(core.on_result(pending.pop(), Recognition('word')))
            self.assertEqual((cursor, core.confirmed), (end, end))
            self.assertEqual(core.on_flush(), [])
            run(core.on_finish())
            self.assertTrue(core.ended)
            self.assertEqual(core.on_flush(), [])

    def test_last_voiced_sample_and_flush_withdrawal(self):
        for operation in ('on_flush', 'on_finish'):
            core = self.core()
            for n in range(9):
                actions = core.on_frame(n >= 2, 1, FRAME)
            job = next(a.job for a in actions if isinstance(a, Submit))
            self.assertEqual(core.utterance_onset(job), 2 * FRAME)
            core.on_frame(1, 1, FRAME)
            self.assertEqual(core.voiced_end(job), 9 * FRAME)  # Position of the request, not the live head.
            core.on_frame(0, 0, FRAME)
            actions = getattr(core, operation)()
            self.assertIn(Withdraw(job), actions)
            final = next(a for a in actions if isinstance(a, Submit))
            self.assertTrue(final.final)
            self.assertEqual(core.voiced_end(final.job), 10 * FRAME)
            self.assertEqual(core.utterance_onset(final.job), 2 * FRAME)
            self.assertIsNone(core.voiced_end(job))
            self.assertEqual(core.on_result(job, Recognition('late')), [])

    def test_forced_cut_uses_last_voice_before_cut_not_after(self):
        core = self.core(replace(LOW_LATENCY, max_utterance_s=1, partials=False))
        for i in range(31):
            actions = core.on_frame(0 if 22 <= i < 24 else 1, 1, FRAME)
        final, = actions
        self.assertGreater(final.end, 22 * FRAME)
        self.assertEqual(core.voiced_end(final.job), 22 * FRAME)

    def test_stability_continues_past_window(self):
        core = self.core(replace(LOW_LATENCY, stable_holdback=1, partial_full_s=0), streaming=True)
        stable = ''
        for n in range(180):
            for action in core.on_frame(1, 1, FRAME):
                if isinstance(action, Submit):
                    self.assertEqual(action.start, 0)
                    result = Recognition(' '.join(str(i) for i in range(n)))
                    event = core.on_result(action.job, result)[0].event
                    self.assertTrue(event.stable.startswith(stable))
                    stable = event.stable
        self.assertGreater(len(stable.split()), 150)

    def test_invalid_alternatives_are_engine_failures(self):
        for choices in (['x'], (1,), ('a',) * 9, ('\ud800',), ('界' * (1 + VOICE_STREAM_MAX_TEXT_BYTES // 3),)):
            core = self.core()
            for _ in range(2):
                core.on_frame(1, 1, FRAME)
            job = core.on_flush()[0].job
            retry = core.on_result(job, Recognition('ok', alternatives=choices))[0]
            self.assertIsInstance(retry, Submit)
            self.assertTrue(retry.final)


class Decoder:
    def __init__(self, engine, request):
        assert not request.pcm
        self.engine, self.request, self.count = engine, request, 0
        engine.active += 1
        assert engine.active <= 4

    def push(self, pcm):
        if pcm == b'!!':
            raise ValueError('secret')
        if pcm == b'??':
            self.engine.entered.set()
            until = time.monotonic() + 5
            while not self.request.cancelled() and time.monotonic() < until:
                time.sleep(0.001)
            if self.request.cancelled():
                self.engine.stopped.set()
        if pcm == b'xx':
            os._exit(3)  # Child process test only.
        self.count += len(pcm)
        return Recognition(f'{len(pcm)} {self.count} {self.engine.closed}')

    def finish(self):
        return Recognition(f'finish {self.count}')

    def close(self):
        self.engine.active -= 1
        self.engine.closed += 1


class Stream:
    def __init__(self, entered=None, stopped=None, finish=True):
        self.info = EngineInfo('stand-in', streaming=True, streaming_final=finish)
        self.entered, self.stopped = entered, stopped
        self.active = self.closed = 0

    def open(self, request):
        return Decoder(self, request)

    def run(self, request):
        return Recognition(f'run {len(request.pcm)} {self.closed}')

    def close(self):
        assert self.active == 0


class HostTests(unittest.TestCase):
    def host(self, isolation, **kwargs):
        from functools import partial
        self.entered = multiprocessing.get_context('spawn').Event()
        self.stopped = multiprocessing.get_context('spawn').Event()
        host = EngineHost(partial(Stream, self.entered, self.stopped, **kwargs), isolation=isolation, warmup=False)
        self.addCleanup(host.close)
        return host

    def ask(self, host, pcm, start=0, owner='r', final=False):
        results = SimpleQueue()
        job = host.submit(RecognitionRequest(pcm, start, final), owner=owner, done=results.put)
        return job, results

    def result(self, *args, **kwargs):
        return self.ask(*args, **kwargs)[1].get(timeout=10)

    def test_deltas_lru_owner_isolation_and_finals(self):
        for mode in ('thread', 'process'):
            host = self.host(mode)
            for i in range(4):
                self.assertEqual(self.result(host, b'aa', start=i).text, '2 2 0')
            self.assertEqual(self.result(host, b'aabb').text, '2 4 0')
            self.assertEqual(self.result(host, b'ab', owner=[]).text, '2 2 1')
            self.assertEqual(self.result(host, b'aabbcc').text, '2 6 1')
            self.assertEqual(self.result(host, b'aabb', start=1).text, '4 4 2')
            self.assertEqual(self.result(host, b'aabbccdd', final=True).text, 'finish 8')
            self.assertEqual(self.result(host, b'aa', final=True).text, 'run 2 3')
            self.assertEqual(self.result(host, b'aa', start=1, final=True).text, 'run 2 4')
            host.close()
            host = self.host(mode, finish=False)
            self.result(host, b'aa')
            self.assertEqual(self.result(host, b'aabb', final=True).text, 'run 4 1')
            host.close()

    def test_exact_and_changed_prefix(self):
        for mode in ('thread', 'process'):
            host = self.host(mode)
            self.result(host, b'aa')
            self.assertEqual(self.result(host, b'aa', final=True).text, 'finish 2')
            self.result(host, b'bb')
            self.assertEqual(self.result(host, b'ccdd', final=True).text, 'run 4 2')
            host.close()

    def test_reopen_after_push_failure(self):
        for mode in ('thread', 'process'):
            host = self.host(mode)
            self.result(host, b'aa')
            failure = self.result(host, b'aa!!')
            self.assertIsInstance(failure, EngineError)
            self.assertNotIn('secret', str(failure))
            self.assertEqual(self.result(host, b'aa!!bb').text, '6 6 1')
            host.close()

    def test_cancel_and_preempt_second_push(self):
        for mode in ('thread', 'process'):
            for preempt in (True, False):
                host = self.host(mode)
                self.result(host, b'aa')
                job, answers = self.ask(host, b'aa??')
                self.assertTrue(self.entered.wait(5))
                if preempt:
                    self.assertEqual(self.result(host, b'ff', owner='other', final=True).text, 'run 2 1')
                    self.assertEqual(answers.get(timeout=5).detail, 'preempted')
                else:
                    host.withdraw(job)
                self.assertTrue(self.stopped.wait(5))
                self.assertEqual(self.result(host, b'aa??bb').text, '6 6 1')
                self.assertTrue(answers.empty())
                host.close()

    def test_cancel_idle_session_does_not_leak_decoder_to_next_recording(self):
        for mode in ('thread', 'process'):
            host = self.host(mode)
            for closed in (0, 1):
                events = SimpleQueue()
                session = LiveSession(host, vad=SoundVad(), options=LOW_LATENCY, on_event=events.put)
                self.addCleanup(session.cancel)
                session.feed(tone(7 * FRAME))
                partial = events.get(timeout=10)
                self.assertEqual(partial.pending, f'{14 * FRAME} {14 * FRAME} {closed}')
                self.assertEqual(session.cancel().state, 'cancelled')
            host.close()

    def test_queue_timing_and_broken_observers(self):
        entered, gate, results = threading.Event(), threading.Event(), SimpleQueue()

        class Slow(Clips):
            def run(self, request):
                entered.set()
                gate.wait(5)
                time.sleep(0.01)
                return super().run(request)

        host = EngineHost(Slow, warmup=False)
        self.addCleanup(host.close)
        request = RecognitionRequest(b'aa', 0, True)
        host.submit(request, owner=1, done=results.put, on_timing=lambda *args: 1 / 0)
        self.assertTrue(entered.wait(5))
        host.submit(request, owner=2, done=results.put, on_timing=lambda *args: results.put(args))
        time.sleep(0.02)
        gate.set()
        self.assertIsInstance(results.get(timeout=5), Recognition)
        queued, running = results.get(timeout=5)
        self.assertGreaterEqual(queued, 0.02)
        self.assertGreaterEqual(running, 0.008)
        self.assertIsInstance(results.get(timeout=5), Recognition)
        self.assertEqual(host.stats()['callback_errors'], 1)

    def test_process_restarts_with_full_audio(self):
        host = self.host('process')
        self.result(host, b'aa')
        self.assertIsInstance(self.result(host, b'aaxx'), EngineError)
        self.assertEqual(self.result(host, b'aaxxbb').text, '6 6 0')


class Clips:
    info = EngineInfo('test', alternatives=True)

    def __init__(self):
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        return Recognition('word', alternatives=('other',) if request.alternatives else ())

    def close(self):
        pass


class SessionTests(unittest.TestCase):
    def session(self, engine, **kwargs):
        host = EngineHost(lambda: engine, warmup=False)
        self.addCleanup(host.close)
        session = LiveSession(host, vad=SoundVad(), **kwargs)
        self.addCleanup(session.cancel)
        return session

    def test_flush_boundary_before_more_audio_and_alternatives(self):
        for enabled in (True, False):
            first, partial, commits = threading.Event(), threading.Event(), []

            def event(value):
                if isinstance(value, Commit):
                    commits.append(value)
                    first.set()
                elif isinstance(value, Partial):
                    partial.set()

            engine = Clips()
            engine.info = replace(engine.info, alternatives=enabled)
            options = LiveOptions(alternatives=3, endpoint_ms=10000)
            session = self.session(engine, options=options, on_event=event)
            session.feed(tone(8003))
            self.assertTrue(partial.wait(5))
            session.flush()
            self.assertTrue(first.wait(3))  # No silence or more audio needed.
            session.feed(tone(6012))
            session.flush()
            session.feed(tone(4003))
            report = session.finish(5)
            self.assertEqual((report.confirmed_sample, report.gaps), (18018, 0))
            self.assertEqual([c.end_sample for c in commits], [8003, 14015, 18018])
            for request in engine.requests:
                self.assertEqual(request.alternatives, 3 if enabled and request.final else 0)
            for commit in commits:
                self.assertEqual(commit.alternatives, ('other',) if enabled else ())
                wire = to_wire(commit, 'r')
                self.assertNotIn('other', repr(wire) + repr(commit))
                self.assertEqual(commit_from_wire(wire), commit)
            self.assertNotIn('other', repr(Recognition('word', alternatives=('other',))))

    def test_flush_preserves_split_sample_and_never_names_a_gap(self):
        events, vad, engine = [], SoundVad(), Clips()
        audio = tone(1300) + tone(1100, (0, 1499), (500, 327))
        with LiveSession(lambda: engine, vad=vad, on_event=events.append) as session:
            session.feed(audio[:2601])  # First byte of the next sample is already here.
            session.flush()
            session.flush()
            session.feed(audio[2601:])
            session.skip(9, 'missing')
            session.flush()
            session.feed(tone(1100))
        self.assertEqual([c.kind for c in events if isinstance(c, Commit)], ['speech', 'speech', 'gap', 'speech'])
        self.assertEqual(session.stats()['dropped_bytes'], 0)
        self.assertEqual([r.pcm for r in engine.requests if r.final], [audio[:2600], audio[2600:], tone(1100)])
        self.assertEqual(session.next_sample, 3509)
        self.assertGreaterEqual(vad.resets, 2)
        self.assertTrue(all(t.store_ms == 0 for t in session.timings()))

    def test_slow_partial_drops_work_not_finals(self):
        started = threading.Event()

        class Slow(Clips):
            def run(self, request):
                if not request.final:
                    started.set()
                    until = time.monotonic() + 5
                    while not request.cancelled() and time.monotonic() < until:
                        time.sleep(0.001)
                return super().run(request)

        engine = Slow()
        session = self.session(engine, options=LOW_LATENCY)
        session.feed(tone(5000))
        self.assertTrue(started.wait(5))
        for n in range(20):
            session.feed(tone(2000))
        session.flush()
        for n in range(20):
            session.feed(tone(2000))
            session.flush()
        report = session.finish(5)
        self.assertEqual((report.gaps, report.confirmed_sample, report.commits), (0, 85000, 21))
        self.assertEqual(session.stats()['partials'], 0)
        self.assertEqual(sum(len(r.pcm) for r in engine.requests if r.final), 170000)
        self.assertLess(len(engine.requests), 24)

    def test_timing_splits_include_detector_retry_and_store(self):
        class Retry(Clips):
            failed = False

            def run(self, request):
                time.sleep(0.01)
                if request.final and not self.failed:
                    self.failed = True
                    raise ValueError('secret')
                return super().run(request)

        class Store(MemoryStore):
            def append(self, commit):
                time.sleep(0.01)
                super().append(commit)

        ready = threading.Event()
        session = self.session(Retry(), store=Store(), options=LOW_LATENCY,
                               on_event=lambda event: ready.set() if isinstance(event, Partial) else None)
        session.feed(tone(2048))
        time.sleep(0.02)
        session.feed(tone(2048))
        self.assertTrue(ready.wait(5))
        session.feed(silence(2048))
        self.assertEqual(session.finish(5).state, 'completed')
        preview, = session.partial_timings()
        final, = session.timings()
        self.assertIsInstance(preview, PartialTiming)
        self.assertIsInstance(final, FinalTiming)
        self.assertEqual((preview.index, preview.revision, final.index, final.attempts), (0, 0, 0, 2))
        self.assertEqual(final.audio_ms, 352)
        self.assertGreaterEqual(preview.detector_wait_ms, 15)
        self.assertGreaterEqual(final.detector_wait_ms, 8)
        self.assertGreaterEqual(final.store_ms, 8)
        self.assertGreaterEqual(final.engine_time_ms, 16)
        for item in (preview, final):
            self.assertTrue(all(type(n) in (int, float) and n >= 0 for n in astuple(item)))
            self.assertGreaterEqual(item.engine_time_ms, 8)
            self.assertGreaterEqual(item.total_ms, item.detector_wait_ms + item.queue_wait_ms + item.engine_time_ms)

    def test_history_is_bounded(self):
        session = self.session(Clips(), options=LiveOptions(partials=False))
        for _ in range(300):
            self.assertTrue(session.feed(tone(1100)))
            session.flush()
        self.assertEqual(session.finish(15).commits, 300)
        self.assertEqual([item.index for item in session.timings()], list(range(44, 300)))

    def test_partial_history_is_bounded(self):
        events = SimpleQueue()
        options = LiveOptions(first_partial_ms=0, partial_interval_ms=0)
        session = self.session(Clips(), options=options, on_event=events.put)
        session.feed(tone(FRAME))
        for i in range(260):
            session.feed(tone(FRAME))
            self.assertEqual(events.get(timeout=5).revision, i)
        self.assertEqual(session.finish(5).state, 'completed')
        self.assertEqual([t.revision for t in session.partial_timings()], list(range(4, 260)))

    def test_level_window_and_idle_callback(self):
        levels = SimpleQueue()
        session = self.session(Clips(), on_level=lambda *event: levels.put(event))
        session.feed(b'\x48\x01' * 400)
        level, elapsed = levels.get(timeout=5)
        self.assertEqual(elapsed, 25)
        self.assertAlmostEqual(level, 1 / 3, places=3)
        self.assertEqual(levels.get(timeout=1), (0, 25))
        session.skip(800, 'missing')
        session.feed(b'\x00\x80' * 10 + silence(800))
        self.assertEqual(session.level, 0)
        self.assertEqual(session.finish(5).state, 'completed')

    def test_broken_meter_cannot_block_feed_or_end_recording(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        def meter(*args):
            calls.append(args)
            entered.set()
            release.wait(5)
            raise RuntimeError('private')

        session = self.session(Clips(), on_level=meter)
        self.assertTrue(session.feed(tone(1600)))
        self.assertTrue(entered.wait(5))
        # The observer is blocked on the pump. Feed must still complete independently.
        try:
            for _ in range(500):
                self.assertTrue(session.feed(tone(320)))
        finally:
            release.set()
        report = session.finish(10)
        self.assertEqual((report.state, report.confirmed_sample), ('completed', 161600))
        self.assertEqual(session.stats()['level_errors'], 1)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(session.error)

    def test_level_and_throttle(self):
        levels = []
        session = self.session(Clips(), on_level=lambda value, elapsed: levels.append((time.monotonic(), value, elapsed)))
        self.assertEqual(session.level, 0)
        frame = b'\x00\x80' * 320
        for _ in range(6):
            session.feed(frame)
            time.sleep(0.022)
        self.assertEqual(session.level, 1)
        self.assertTrue(levels)
        self.assertTrue(all(b[0] - a[0] >= 0.045 for a, b in zip(levels, levels[1:])))
        self.assertTrue(all(0 <= level <= 1 and 0 <= elapsed <= 120 for _, level, elapsed in levels))
        time.sleep(0.26)
        self.assertEqual(session.level, 0)
        self.assertEqual(session.finish(5).state, 'completed')
        self.assertEqual(session.level, 0)
