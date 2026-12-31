"""Uninterrupted recording sessions: common wire fixtures and real threaded interleavings."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
import struct
import threading
import time
import tracemalloc
import unittest

from local_voice_runtime.contracts import Commit, EngineError, LiveOptions, Partial, Problem, commit_from_wire
from local_voice_runtime.review import ReviewTerm, glossary_reviewer
from local_voice_runtime.session import RecordingSession, SessionHub
from test_live_session import Markers, MemoryStore, SoundVad, tone

DATA = json.loads((Path(__file__).parent / "fixtures/session-parity.json").read_text(encoding="utf-8"))
GLOSSARY = glossary_reviewer([ReviewTerm("road map", "roadmap", "spacing")])


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("Condition did not become true")
        time.sleep(0.001)


def speech(index, text="road map"):
    return Commit(index * 16000, (index + 1) * 16000, index, "speech", text=text)


def key(item):
    return [item.commit.index, item.target, item.display_text]


class SessionTests(unittest.TestCase):
    def make(self, engine=Markers, **kwargs):
        kwargs.setdefault("target", "doc")
        session = RecordingSession(engine, vad=SoundVad(), **kwargs)
        self.addCleanup(session.cancel)
        return session

    def test_wire_parity(self):
        for case in DATA["cases"]:
            with self.subTest(case=case["id"]):
                self.run_case(case)

    def run_case(self, case):
        delivered, revised, views, listeners, ids = [], [], {}, {}, {}
        statuses = []
        detached = set()
        answer = "accept"

        def sink(item):
            if answer == "throw":
                raise RuntimeError("private")
            if answer == "accept":
                delivered.append(key(item))
                return True
            return False

        def record_status(item):
            pair = [item.state, item.undelivered_count]
            if not statuses or statuses[-1] != pair:
                statuses.append(pair)

        session = self.make(recording_id=case["recordingId"], target=case["target"], deliver=sink,
                            delivered_through=case["deliveredThrough"], deliver_when=case.get("deliverWhen", "committed"),
                            revise=lambda item: revised.append(key(item)) is None,
                            on_status=record_status if "statuses" in case else None,
                            reviewer=GLOSSARY if case.get("review") else None)
        for step in case["steps"]:
            op = step["do"]
            if op == "line":
                # Inject exactly the events of a producer, without relying on a model for the fixture text.
                line = step["line"]
                if line["type"] == "input":
                    session._on_level(0, line["endSample"] // 16)
                elif line["type"] == "error":
                    session._on_event(Problem(
                        line["reason"], line.get("detail", line["reason"]),
                        line["recoverable"], line.get("retryFromSample", 0), line.get("retryHint", ""),
                    ))
                elif line.get("isFinal") or line["type"] == "gap":
                    session._on_event(commit_from_wire(line))
                else:
                    stable = line["stableText"]
                    session._on_event(Partial(line["startSample"], line["endSample"], line["segmentIndex"],
                                              line["revision"], stable, line["text"][len(stable):]))
            elif op == "attach":
                name = step["view"]
                updates = views.setdefault(name, [])

                def listen(update, out=updates, throws=step.get("throws")):
                    out.append(update)
                    if throws:
                        raise RuntimeError("detached")

                first = name not in ids
                snapshot, view_id = session.attach(listeners.setdefault(name, listen))
                self.assertEqual(view_id, ids.setdefault(name, view_id))
                if not updates:
                    until(lambda: updates)
                if step.get("throws"):
                    until(lambda: session.stats()["view_errors"] == 1)
                elif first:
                    self.assertIs(updates[0].value, snapshot)
                else:
                    self.assertIsNot(updates[0].value, snapshot)
                    self.assertEqual(updates[0].value, snapshot)
            elif op == "detach":
                self.assertEqual(session.detach(ids[step["view"]]), step["expect"])
                detached.add(step["view"])
            elif op == "sink":
                answer = step["answer"]
            elif op == "retry":
                self.assertEqual(session.retry_undelivered(), 0)
            elif op == "lock":
                session.lock(step["index"], "edited")
            elif op in ("undo", "redo"):
                getattr(session, op)(step["index"])
            else:
                getattr(session, op)()
            until(lambda: not session.stats()["pending_deliveries"] and not session.stats()["pending_reviews"])
            for name in case.get("views", {}):
                if name in ids and name not in detached:
                    until(lambda: views[name] and views[name][-1].seq == session.snapshot().seq)
        self.assertEqual(delivered, case["delivered"])
        self.assertEqual(revised, case["revised"])
        self.assertEqual([item.commit.index for item in session.undelivered()], case["undelivered"])
        for name, expected in case.get("views", {}).items():
            self.assertEqual([[u.seq, u.kind] for u in views[name]], expected)
            self.assertTrue(all(u.target == case["target"] for u in views[name]))
        status = session.status()
        self.assertEqual(dict(state=status.state, elapsedMs=status.elapsed_ms, attachedViews=status.attached_views,
                              undeliveredCount=status.undelivered_count), case["status"])
        if "statuses" in case:
            until(lambda: not session._statuses and statuses == case["statuses"])
            self.assertEqual(statuses, case["statuses"])
        if "display" in case:
            self.assertEqual(session.snapshot().reviews[0].display_text, case["display"])
            if session.undelivered():
                self.assertEqual(session.undelivered()[0].display_text, case["display"])
        session.cancel()

    def test_level_vectors_headless_and_state_changes(self):
        statuses = []
        session = self.make(on_status=statuses.append)
        for item in DATA["levels"]:
            self.assertTrue(session.feed(struct.pack("<h", item["peak"]) * 800))
            self.assertAlmostEqual(session.status().level, item["level"], delta=1e-3)
        until(lambda: any(status.level for status in statuses))
        until(lambda: session.status().level == 0)
        session.suspend()
        self.assertEqual(session.status().level, 0)
        self.assertFalse(session.feed(tone(2000)))
        session.resume()
        self.assertEqual(session.status().elapsed_ms, 50 * len(DATA["levels"]))
        self.assertEqual(session.stop().state, "completed")
        until(lambda: statuses[-1].state == "completed")
        self.assertEqual([v.state for i, v in enumerate(statuses) if not i or v.state != statuses[i - 1].state],
                         ["recording", "suspended", "recording", "finishing", "completed"])
        self.assertTrue(all(v.attached_views == 0 for v in statuses))

    def test_suspend_flushes_prior_audio_without_pausing_on_detach(self):
        items, events = [], []
        session = self.make(deliver=lambda item: items.append(item) is None)
        snapshot, first = session.attach(events.append)
        self.assertEqual(session.attach(events.append)[1], first)
        self.assertTrue(session.detach(first))
        self.assertFalse(session.detach(first))
        self.assertFalse(session.detach([]))
        self.assertTrue(session.feed(tone(3200, (10, 2))))
        session.suspend()
        until(lambda: items)
        self.assertFalse(session.feed(tone(1000)))
        session.resume()
        self.assertTrue(session.feed(tone(3300, (10, 3))))
        report = session.stop(5)
        self.assertEqual((report.text, report.confirmed_sample, report.gaps), ("2 3", 6500, 0))
        self.assertEqual([key(item) for item in items], [[0, "doc", "2"], [1, "doc", "3"]])
        self.assertEqual(session.status().elapsed_ms, 406)
        self.assertEqual(snapshot.target, "doc")

    def test_delivery_order_take_and_fixed_target(self):
        seen = []
        def absent(item):
            seen.append(item.commit.index)
            return False
        session = self.make(deliver=absent)
        with self.assertRaises(AttributeError):
            session.target = "elsewhere"
        for i in range(4):
            session._on_event(speech(i))
        until(lambda: len(session.undelivered()) == 4)
        self.assertEqual(seen, [0])
        self.assertEqual(session.retry_undelivered(), 4)
        self.assertEqual(seen, [0, 0])
        self.assertEqual([item.commit.index for item in session.take_undelivered()], list(range(4)))
        self.assertEqual(session.take_undelivered(), ())
        self.assertFalse(session.status().undelivered_count)

    def test_restart_delivers_unacknowledged_only(self):
        store, items = MemoryStore(), []
        store.append(speech(0))
        store.append(speech(1))
        session = self.make(store=store, delivered_through=1, deliver=lambda item: items.append(item) is None)
        session.feed(tone(3000, (10, 4)))
        report = session.stop(5)
        self.assertEqual(report.commits, 3)
        self.assertEqual([item.commit.index for item in items], [1, 2])
        self.assertEqual(list(session.snapshot().commits), store.records)

    def test_failed_revision_and_global_lock(self):
        called = []
        def refuse(item):
            called.append(item)
            return False
        session = self.make(deliver=lambda _: True, revise=refuse, reviewer=GLOSSARY)
        session._on_event(speech(0))
        until(lambda: session.stats()["revise_errors"] == 1)
        session.lock(None, "sent")
        session._on_event(speech(1))
        session.undo(0)
        session.stop(5)
        self.assertEqual(len(called), 1)
        self.assertEqual(session.snapshot().reviews[-1].state, "skipped")
        self.assertEqual(session.stats()["lock_sent"], 1)
        self.assertEqual(session.undelivered(), ())

    def test_mid_review_stop_and_timeout(self):
        entered, release = threading.Event(), threading.Event()
        def hung(request):
            entered.set()
            release.wait(5)
            return GLOSSARY(request)
        delivered = []
        session = self.make(reviewer=hung, deliver_when="reviewed", deliver=lambda d: delivered.append(d) is None)
        self.addCleanup(release.set)
        session._on_event(speech(0))
        self.assertTrue(entered.wait(5))
        report = session.stop(0.1)
        self.assertEqual(report.state, "completed")
        self.assertEqual([v.commit.index for v in (*delivered, *session.undelivered())], [0])
        release.set()
        self.assertEqual(session.snapshot().reviews[0].display_text, "road map")

    def test_hanging_listener_and_destination_do_not_stop_commit_or_end(self):
        gate, sink_started, view_started = threading.Event(), threading.Event(), threading.Event()
        def sink(item):
            sink_started.set()
            gate.wait(5)
            return True
        def view(update):
            view_started.set()
            gate.wait(5)
        session = self.make(deliver=sink)
        self.addCleanup(gate.set)
        session.attach(view)
        self.assertTrue(view_started.wait(5))
        for i in range(4):
            session.feed(tone(2000, (4, i + 2)))
            session.suspend()
            session.resume()
        self.assertTrue(sink_started.wait(5))
        report = session.stop(0.2)
        self.assertEqual((report.state, report.confirmed_sample), ("completed", 8000))
        self.assertEqual([v.commit.index for v in session.undelivered()], [0, 1, 2, 3])
        gate.set()

    def test_late_acknowledgment_cannot_change_a_timed_out_snapshot(self):
        entered, release = threading.Event(), threading.Event()
        def late(item):
            entered.set()
            release.wait(5)
            return True

        session = self.make(deliver=late)
        self.addCleanup(release.set)
        session._on_event(speech(0))
        self.assertTrue(entered.wait(5))
        self.assertEqual(session.stats()["pending_deliveries"], 1)
        self.assertEqual(session.stop(0.1).state, "completed")
        final = session.snapshot()
        self.assertEqual(final.undelivered, (0,))
        self.assertEqual(final.state, "completed")
        release.set()
        until(lambda: session._destination is None)
        self.assertEqual(session.snapshot(), final)
        self.assertEqual(session.take_undelivered()[0].commit.index, 0)

    def test_retry_is_serialized_with_new_commits_and_take(self):
        entered, release, calls = threading.Event(), threading.Event(), []
        def destination(item):
            calls.append(item.commit.index)
            if len(calls) == 1:
                return False
            entered.set()
            release.wait(5)
            return True

        session = self.make(deliver=destination)
        self.addCleanup(release.set)
        session._on_event(speech(0))
        until(lambda: session.undelivered())
        with ThreadPoolExecutor(1) as pool:
            retry = pool.submit(session.retry_undelivered)
            self.assertTrue(entered.wait(5))
            session._on_event(speech(1))
            self.assertEqual([d.commit.index for d in session.undelivered()], [0, 1])
            release.set()
            self.assertEqual(retry.result(6), 0)
        self.assertEqual(calls, [0, 0, 1])

    def test_stop_times_out_before_decode_then_recovers_every_commit(self):
        entered, release = threading.Event(), threading.Event()
        class Slow(Markers):
            def run(self, request):
                if request.final:
                    entered.set()
                    release.wait(5)
                return super().run(request)

        session = self.make(Slow, deliver=lambda _: True)
        self.addCleanup(release.set)
        session.feed(tone(2200, (10, 4)))
        session.suspend()
        self.assertTrue(entered.wait(5))
        self.assertEqual(session.stop(0.01).state, "recoverable")
        self.assertFalse(session.feed(tone(2000)))
        release.set()
        until(lambda: session.status().state == "completed")
        self.assertEqual(session.snapshot().undelivered, (0,))
        self.assertEqual(session.retry_undelivered(), 0)
        self.assertEqual(session.stats()["delivered"], 1)

    def test_mid_commit_store_failure_and_resume(self):
        store, deliveries = MemoryStore(), []
        store.failures = 1
        session = self.make(store=store, deliver=lambda item: deliveries.append(item) is None)
        session.feed(tone(2000, (10, 3)))
        self.assertEqual(session.stop(5).state, "recoverable")
        self.assertEqual(session.status().state, "recoverable")
        self.assertEqual(deliveries, [])
        session.resume()
        self.assertEqual(session.stop(5).state, "completed")
        self.assertEqual(len(deliveries), 1)

    def test_stop_during_store_and_first_view_callback(self):
        writing, release, attached = threading.Event(), threading.Event(), threading.Event()
        delivered, updates = [], []

        class DelayedStore(MemoryStore):
            def append(self, commit):
                writing.set()
                release.wait(5)
                super().append(commit)

        store = DelayedStore()
        session = self.make(store=store, deliver=lambda item: delivered.append(item) is None)
        self.addCleanup(release.set)
        session.feed(tone(2000, (10, 3)))
        session.suspend()
        self.assertTrue(writing.wait(5))

        def view(update):
            updates.append(update)
            attached.set()
            release.wait(5)

        snap, _ = session.attach(view)
        self.assertTrue(attached.wait(5))
        self.assertEqual(snap.commits, ())
        with ThreadPoolExecutor(1) as worker:
            stopping = worker.submit(session.stop, 5)
            until(lambda: session.status().state == "finishing")
            self.assertFalse(delivered)
            release.set()
            self.assertEqual(stopping.result(6).confirmed_sample, 2000)
        until(lambda: updates[-1].kind == "end")
        self.assertEqual([u.kind for u in updates], ["snapshot", "state", "commit", "end"])
        self.assertEqual([d.commit for d in delivered], store.records)

    def test_stop_delivers_review_and_refusal_before_end(self):
        updates = []
        entered, release = threading.Event(), threading.Event()

        def review(request):
            entered.set()
            release.wait(5)
            return GLOSSARY(request)

        session = self.make(reviewer=review, deliver=lambda _: False, deliver_when="reviewed")
        self.addCleanup(release.set)
        session.attach(updates.append)
        session._on_event(speech(0))
        self.assertTrue(entered.wait(5))
        with ThreadPoolExecutor(1) as worker:
            stopping = worker.submit(session.stop, 5)
            until(lambda: session._live.stats()["state"] == "completed")
            release.set()
            self.assertEqual(stopping.result(6).state, "completed")
        until(lambda: updates[-1].seq == session.snapshot().seq)
        self.assertEqual([u.kind for u in updates[-3:]], ["review", "delivery", "end"])
        self.assertEqual(session.undelivered()[0].display_text, "roadmap")

    def test_engine_problem_preserves_actionable_hint_and_suspend_during_problem(self):
        fail = [True]

        class Broken(Markers):
            def run(self, request):
                if request.final and fail[0]:
                    raise EngineError("engine-failed", "RuntimeError", "Install the Python module demo")
                return super().run(request)

        session = self.make(Broken)
        self.assertTrue(session.feed(tone(3000, (10, 5))))
        session.suspend()
        until(lambda: session.status().state == "recoverable")
        self.assertEqual(session.snapshot().problem.detail, "RuntimeError")
        self.assertIn("resume(skip_utterance=True)", session.snapshot().problem.hint)
        # Already suspended before problem, or calling suspend() during recoverable, must refuse feed().
        session.suspend()
        self.assertEqual(session.status().state, "recoverable")
        self.assertFalse(session.feed(tone(1600)))
        fail[0] = False
        # First resume resolves the problem and returns to suspended (still refusing feed).
        session.resume()
        self.assertEqual(session.status().state, "suspended")
        self.assertFalse(session.feed(tone(1600)))
        # Second resume resumes recording.
        session.resume()
        self.assertEqual(session.status().state, "recording")
        self.assertTrue(session.feed(tone(2000, (10, 6))))
        report = session.stop(5)
        self.assertEqual((report.state, report.text), ("completed", "5 6"))
        self.assertFalse(session.feed(tone(1600)))

    def test_retry_after_stuck_destination_uses_new_worker(self):
        hang, entered = threading.Event(), threading.Event()
        mode, inserted = ["hang"], []

        def deliver(item):
            if mode[0] == "hang":
                entered.set()
                hang.wait(10)
                return True
            inserted.append(item.commit.index)
            return True

        session = self.make(deliver=deliver)
        self.addCleanup(hang.set)
        session._on_event(speech(0))
        self.assertTrue(entered.wait(5))
        self.assertEqual(session.stop(0.1).state, "completed")
        self.assertEqual([d.commit.index for d in session.undelivered()], [0])
        mode[0] = "ok"
        # Retry must not wait on the still-stuck old destination thread.
        with ThreadPoolExecutor(1) as pool:
            self.assertEqual(pool.submit(session.retry_undelivered).result(3), 0)
        self.assertEqual(inserted, [0])
        self.assertEqual(session.undelivered(), ())
        # Releasing the old stuck thread later must not corrupt state or duplicate delivery.
        hang.set()
        time.sleep(0.05)
        self.assertEqual(inserted, [0])
        self.assertEqual(session.stats()["delivered"], 1)

    def test_long_outage_hub_memory_stays_bounded(self):
        tracemalloc.start()
        try:
            hub = SessionHub(target="doc")
            undelivered: list[int] = []
            for i in range(10000):
                hub.push(Commit(i, i + 1, i, "speech", text="x"))
                undelivered.append(i)
                hub.mark_undelivered(tuple(undelivered))
            current_bytes, _ = tracemalloc.get_traced_memory()
            self.assertLess(current_bytes, 5 * 1024 * 1024)
            update = hub.after(hub.seq - 1)
            self.assertEqual((update.kind, len(update.value)), ("delivery", 10000))
        finally:
            tracemalloc.stop()

    def test_headless_status_reports_delivery_failure_and_post_stop_take(self):
        seen = []

        def on_status(item):
            pair = (item.state, item.undelivered_count)
            if not seen or seen[-1] != pair:
                seen.append(pair)

        session = self.make(deliver=lambda _: False, on_status=on_status)
        session.feed(tone(2000, (10, 2)))
        session.suspend()
        until(lambda: session.status().undelivered_count == 1)
        until(lambda: ("suspended", 1) in seen)
        self.assertEqual(session.stop(5).state, "completed")
        self.assertEqual(len(session.take_undelivered()), 1)
        until(lambda: seen[-1] == ("completed", 0))

    def test_journal_reopen_does_not_re_review_stored_commits(self):
        store, reviewed_texts = MemoryStore(), []

        def reviewer(request):
            reviewed_texts.append(request.text)
            return GLOSSARY(request)

        for i in range(25):
            store.append(speech(i, f"road map {i}"))
        session = self.make(store=store, delivered_through=25, reviewer=reviewer)
        self.assertEqual(session.snapshot().reviews, ())
        self.assertEqual(reviewed_texts, [])
        session._on_event(speech(25, "road map"))
        until(lambda: not session.stats()["pending_reviews"])
        self.assertEqual(reviewed_texts, ["road map"])
        self.assertEqual(len(session.snapshot().reviews), 1)
        self.assertEqual(session.snapshot().reviews[0].display_text, "roadmap")

    def test_privacy_and_validation(self):
        for target in (None, "", "界" * 171, "\ud800"):
            with self.assertRaises(ValueError):
                self.make(target=target)
        for kw in ({"delivered_through": True}, {"delivered_through": -1}, {"deliver_when": "bad"}):
            with self.assertRaises(ValueError):
                self.make(**kw)
        updates = []
        session = self.make(target="secret-target", recording_id="secret-id", deliver=lambda _: False)
        session.attach(updates.append)
        session._on_event(speech(0, "secret-text"))
        until(lambda: session.undelivered())
        report = session.stop(5)
        for item in (session, session.status(), session.snapshot(), updates, session.undelivered(), session.stats(), report):
            self.assertNotIn("secret", repr(item))

    def test_catch_up_by_snapshot_after_overflow(self):
        ready, release = threading.Event(), threading.Event()
        calls = []
        def view(update):
            calls.append(update)
            if len(calls) == 1:
                ready.set()
                release.wait(10)
        session = self.make()
        self.addCleanup(release.set)
        snap, _ = session.attach(view)
        self.assertTrue(ready.wait(5))
        for i in range(5000):
            session._on_event(Partial(0, i + 1, 0, i, "", "word"))
        release.set()
        until(lambda: len(calls) == 2)
        self.assertIs(calls[0].value, snap)
        self.assertEqual((calls[1].kind, calls[1].seq), ("snapshot", 5000))
        self.assertEqual(calls[1].value.partial.revision, 4999)
        self.assertEqual(session.stats()["resyncs"], 1)

    def test_ten_thousand_updates_and_eight_changing_views(self):
        session = self.make()
        barrier = threading.Barrier(9)
        def change_view(i):
            for _ in range(10):
                events = []
                snap, view_id = session.attach(events.append)
                self.assertEqual(view_id, session.attach(events.append)[1])
                barrier.wait(10)
                barrier.wait(10)
                until(lambda: len(events) >= 1001)
                self.assertTrue(session.detach(view_id))
                self.assertEqual([u.seq for u in events], list(range(snap.seq, snap.seq + 1001)))
                self.assertIs(events[0].value, snap)
        with ThreadPoolExecutor(8) as pool:
            jobs = [pool.submit(change_view, i) for i in range(8)]
            for block in range(10):
                barrier.wait(10)
                for offset in range(1000):
                    n = block * 1000 + offset
                    session._on_event(Partial(0, n + 1, 0, n, "", "word"))
                barrier.wait(10)
            for job in jobs:
                job.result()
        self.assertEqual(session.stats()["view_errors"], 0)
        self.assertEqual(session.status().attached_views, 0)

    def test_random_view_changes_during_live_speech_and_stop_mid_decode(self):
        gate, started = threading.Event(), threading.Event()
        class Delayed(Markers):
            def run(self, request):
                if request.final and request.start_sample == 119 * 2400:
                    started.set()
                    gate.wait(5)
                return super().run(request)
        delivered, refused, updates = [], [], []
        def destination(item):
            if item.commit.index == 4 and not refused:
                refused.append(True)
                return False
            delivered.append(item)
            return True
        store = MemoryStore()
        session = self.make(engine=Delayed, deliver=destination, store=store,
                            options=LiveOptions(max_buffered_s=60, max_utterance_s=2))
        self.addCleanup(gate.set)
        rng = random.Random(190)
        views = {}
        for n in range(1200):
            if n % 10 == 0:
                self.assertTrue(session.feed(tone(2400, (33, n // 10 + 2))))
                session.suspend()
                session.resume()
            name = rng.randrange(8)
            if name not in views:
                events = []
                snap, view_id = session.attach(events.append)
                views[name] = (snap, view_id, events)
                updates.append((snap, events))
            elif rng.randrange(3):
                self.assertTrue(session.detach(views.pop(name)[1]))
            else:
                _, current, events = views[name]
                self.assertEqual(session.attach(events.append)[1], current)
        self.assertTrue(started.wait(5))
        self.assertTrue(refused)  # Destination disappeared before stop, while views were still changing.
        with ThreadPoolExecutor(2) as pool:
            stop = pool.submit(session.stop, 10)
            snap, view_id = session.attach(lambda _: None)
            self.assertTrue(session.detach(view_id))
            gate.set()
            report = stop.result(12)
        self.assertEqual((report.state, report.gaps, report.confirmed_sample), ("completed", 0, 120 * 2400))
        self.assertEqual([c.index for c in store.records], list(range(120)))
        self.assertEqual([c.text for c in store.records], [str(i + 2) for i in range(120)])
        self.assertEqual([d.commit.index for d in session.undelivered()], list(range(4, 120)))
        self.assertEqual(session.retry_undelivered(), 0)
        self.assertEqual([item.commit.index for item in delivered], list(range(120)))
        self.assertEqual({item.target for item in delivered}, {"doc"})
        for snapshot, events in updates:
            recorded = list(events)
            self.assertEqual([u.seq for u in recorded], list(range(snapshot.seq, snapshot.seq + len(recorded))))
            if events:
                self.assertIs(events[0].value, snapshot)
                self.assertEqual(events[0].kind, "snapshot")

    def test_partial_cleared_when_input_becomes_recoverable(self):
        hub = SessionHub(target="doc")
        hub.push(Partial(0, 2000, 0, 0, "", "word"))
        problem = Problem("engine-failed", "RuntimeError", True, 0, "Install module")
        hub.push(problem)
        self.assertEqual(hub.snapshot().state, "recoverable")
        self.assertIsNone(hub.snapshot().partial)
        self.assertEqual(hub.snapshot().problem, problem)

    def test_session_hub_is_deterministic(self):
        hub = SessionHub(target="doc")
        self.assertEqual(hub.snapshot().seq, 0)
        self.assertEqual(hub.push(speech(0)).kind, "commit")
        self.assertIsNone(hub.push(speech(0)))
        self.assertEqual(hub.snapshot().seq, 1)
        self.assertEqual(hub.after(0).value, speech(0))
        self.assertIsNone(hub.after(1))
