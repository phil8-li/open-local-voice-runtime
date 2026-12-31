"""Host-owned recording, independent views and one fixed destination.

A SessionHub is a deterministic projection of the ledger, with a bounded log for
catch-up. RecordingSession serializes changes to it and runs no host callbacks
under its lock or on the audio pump. The host decides when a recording ends.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import threading
from time import monotonic
from typing import Literal, Union, get_args

from .contracts import (
    AudioSpool, Commit, CommitStore, End, EngineFactory, Event, LiveOptions, Partial, Problem, Vad,
)
from .live import EngineHost, LiveReport, LiveSession
from .review import ReviewController, Reviewer, ReviewSnapshot, ReviewTerm

SessionState = Literal["loading", "recording", "suspended", "finishing", "recoverable", "completed", "cancelled", "failed"]
UpdateKind = Literal["snapshot", "partial", "commit", "review", "problem", "state", "delivery", "end"]
LockReason = Literal["edited", "sent", "left", "cancelled"]
_REASONS = ("edited", "sent", "left", "cancelled")
_LOG_SIZE = 4096


@dataclass(frozen=True, repr=False)
class SessionSnapshot:
    seq: int
    recording_id: str
    target: str
    state: SessionState
    commits: tuple[Commit, ...]
    reviews: tuple[ReviewSnapshot, ...]
    partial: Partial | None
    problem: Problem | None
    undelivered: tuple[int, ...]
    end: End | None

    def __repr__(self) -> str:
        return f"SessionSnapshot(seq={self.seq}, state={self.state}, commits={len(self.commits)})"


_Value = Union[SessionSnapshot, Partial, Commit, ReviewSnapshot, Problem, SessionState, tuple[int, ...], End]


@dataclass(frozen=True, repr=False)
class SessionUpdate:
    seq: int
    kind: UpdateKind
    target: str
    value: _Value

    def __repr__(self) -> str:
        return f"SessionUpdate(seq={self.seq}, kind={self.kind})"


@dataclass(frozen=True, repr=False)
class Delivery:
    recording_id: str
    target: str
    commit: Commit
    display_text: str

    def __repr__(self) -> str:
        return f"Delivery(index={self.commit.index}, chars={len(self.display_text)})"


@dataclass(frozen=True, repr=False)
class SessionStatus:
    state: SessionState
    level: float
    elapsed_ms: int
    target: str
    undelivered_count: int
    attached_views: int

    def __repr__(self) -> str:
        return f"SessionStatus(state={self.state}, elapsed_ms={self.elapsed_ms}, views={self.attached_views})"


class _Report(LiveReport):
    def __repr__(self) -> str:
        return f"LiveReport(state={self.state}, commits={self.commits}, gaps={self.gaps})"


def _report(report: LiveReport) -> LiveReport:
    return _Report(report.state, report.end_sample, report.confirmed_sample, report.commits, report.gaps,
                   report.text, report.problem)


class SessionHub:
    """Pure, single-writer state. Supply ordered events from one recording, beginning with any replay.

    A cursor at seq has observed the entire snapshot through that number. after(seq)
    returns its next change, a replacement snapshot if behind, or None if current.
    """

    def __init__(self, *, target: str, recording_id: str = "recording") -> None:
        try:
            valid = isinstance(target, str) and 1 <= len(target.encode("utf-8")) <= 512
        except UnicodeError:
            valid = False
        if not valid:
            raise ValueError("Expected a target of 1 to 512 UTF-8 bytes")
        self._target = target
        self.recording_id = recording_id
        self.seq = 0
        self.state: SessionState = "recording"
        self.commits: list[Commit] = []
        self.reviews: dict[int, ReviewSnapshot] = {}
        self.partial: Partial | None = None
        self.problem: Problem | None = None
        self.end: End | None = None
        self.undelivered: tuple[int, ...] = ()
        # Store only the sequence number for delivery updates; materialize the index tuple on read so
        # a long outage stays O(N) instead of O(N * log_size).
        self._log: deque[SessionUpdate | int] = deque(maxlen=_LOG_SIZE)

    @property
    def target(self) -> str:
        return self._target

    def snapshot(self) -> SessionSnapshot:
        return SessionSnapshot(self.seq, self.recording_id, self.target, self.state, tuple(self.commits),
                               tuple(self.reviews.values()), self.partial, self.problem, self.undelivered, self.end)

    def after(self, seq: int) -> SessionUpdate | None:
        if seq >= self.seq:
            return None
        if seq < self.seq - len(self._log):
            return SessionUpdate(self.seq, "snapshot", self.target, self.snapshot())
        entry = self._log[seq - self.seq]
        if type(entry) is int:
            return SessionUpdate(entry, "delivery", self.target, self.undelivered)
        return entry

    def _publish(self, kind: UpdateKind, value: _Value) -> SessionUpdate:
        self.seq += 1
        update = SessionUpdate(self.seq, kind, self.target, value)
        self._log.append(update)
        return update

    def transition(self, state: SessionState) -> None:
        if state not in get_args(SessionState):
            raise ValueError("Unknown session state")
        if self.end is None and self.state != state:
            was_recoverable = self.state == "recoverable"
            self.state = state
            if state == "recording" or (was_recoverable and state == "suspended"):
                self.problem = None
            self._publish("state", state)

    def push(self, event: Event) -> SessionUpdate | None:
        if self.end is not None:
            return None
        if isinstance(event, Partial):
            if event.index < len(self.commits) or (self.partial is not None and
                    (event.index, event.revision) <= (self.partial.index, self.partial.revision)):
                return None
            self.partial = event
            return self._publish("partial", event)
        if isinstance(event, Commit):
            if event.index < len(self.commits):
                return None
            if event.index != len(self.commits):
                raise ValueError("Expected commits in index order")
            self.commits.append(event)
            if self.partial is not None and self.partial.index <= event.index:
                self.partial = None
            return self._publish("commit", event)
        if isinstance(event, Problem):
            self.partial = None
            self.problem = event
            if event.recoverable:
                self.transition("recoverable")
            return self._publish("problem", self.problem)
        self.end, self.state, self.partial = event, event.state, None
        return self._publish("end", event)

    def review(self, index: int, snapshot: ReviewSnapshot) -> None:
        if self.reviews.get(index) != snapshot:
            self.reviews[index] = snapshot
            self._publish("review", snapshot)

    def mark_undelivered(self, indexes: tuple[int, ...]) -> None:
        if indexes != self.undelivered:
            self.undelivered = indexes
            self.seq += 1
            self._log.append(self.seq)

    def delivery(self, index: int, *, raw: bool = False) -> Delivery:
        commit = self.commits[index]
        review = self.reviews.get(index)
        shown = commit.text if raw or review is None else review.display_text
        return Delivery(self.recording_id, self.target, commit, shown)


@dataclass(repr=False)
class _View:
    listener: Callable[[SessionUpdate], None]
    seq: int
    first: SessionUpdate | None
    running: bool = False


def _worker(name: str, function: Callable, *args: object) -> threading.Thread:
    return threading.Thread(target=function, args=args, name=f"local-voice-{name}", daemon=True)


class RecordingSession:
    """One uninterrupted recording. Attachments never own input, lifecycle or destination.

    A delivery is acknowledged only by True. Use (recording_id, commit.index) as
    the idempotency key: a host crash or deadline can leave a call unacknowledged.
    Pass the first unacknowledged index as delivered_through when reopening a store.
    """

    def __init__(
        self, engine: EngineFactory | EngineHost, *, target: str,
        deliver: Callable[[Delivery], bool] | None = None,
        deliver_when: Literal["committed", "reviewed"] = "committed",
        revise: Callable[[Delivery], bool] | None = None,
        delivered_through: int = 0,
        on_status: Callable[[SessionStatus], None] | None = None,
        reviewer: Reviewer | None = None, review_timeout_ms: int = 1500,
        review_terms: Iterable[ReviewTerm] = (), vad: Vad | None = None,
        options: LiveOptions = LiveOptions(), recording_id: str = "recording",
        store: CommitStore | None = None, spool: AudioSpool | None = None,
    ) -> None:
        if type(delivered_through) is not int or delivered_through < 0:
            raise ValueError("Expected a non-negative delivered_through")
        if deliver_when not in ("committed", "reviewed"):
            raise ValueError("Expected deliver_when to be committed or reviewed")
        self._hub = SessionHub(target=target, recording_id=recording_id)
        self._input = threading.Lock()
        self._changed = threading.Condition()
        self._views: dict[str, _View] = {}
        self._next_view = 0
        self._deliver, self._revise = deliver, revise
        self._raw = deliver_when == "committed"
        self._through = delivered_through
        self._outstanding: OrderedDict[int, None] = OrderedDict()  # In index order, including any call in progress.
        self._sent: set[int] = set()
        self._revisions: deque[Delivery] = deque()
        self._blocked = self._retry = False
        self._busy: Literal["delivery", "revision"] | None = None
        self._generation = 0
        self._destination: threading.Thread | None = None
        self._pending_reviews: set[int] = set()
        self._locked: set[int] = set()
        self._lock_all = False
        self._review = None if reviewer is None else ReviewController(
            reviewer, terms=review_terms, timeout_ms=review_timeout_ms, on_change=self._on_review,
        )
        self._accepted = self._elapsed = 0
        self._suspended = False
        self._on_status = on_status
        self._statuses: deque[SessionStatus] = deque(maxlen=_LOG_SIZE)
        self._status_running = False
        self._counts = dict.fromkeys(("view_errors", "resyncs", "status_errors", "delivery_errors", "revise_errors",
                                      "delivered", "revised", *("lock_" + reason for reason in _REASONS)), 0)
        self._pending_end: End | None = None
        self._abandon = False
        if store is not None and store.stored.next_index:
            for commit in store.commits():
                self._hub.push(commit)
                if commit.kind != "gap":
                    self._accepted += commit.end_sample - commit.start_sample
        self._base = self._accepted
        self._elapsed = self._base // 16
        with self._changed:
            self._live = LiveSession(engine, vad=vad, options=options, recording_id=recording_id, store=store,
                                     spool=spool, on_event=self._on_event, on_level=self._on_level)
            for commit in self._hub.commits:
                self._schedule(commit, replay=True)
            if deliver is not None:
                self._start_destination()
            if on_status is not None:
                self._status_changed()

    @property
    def target(self) -> str:
        return self._hub.target

    def snapshot(self) -> SessionSnapshot:
        with self._changed:
            return self._hub.snapshot()

    def attach(self, listener: Callable[[SessionUpdate], None]) -> tuple[SessionSnapshot, str]:
        """Register and snapshot atomically. The first callback receives that same snapshot."""
        if not callable(listener):
            raise ValueError("Expected a listener")
        while True:
            # Even equality can be host code. Never call it under the pump's lock.
            with self._changed:
                generation, candidates = self._next_view, tuple(self._views.items())
            match = None
            for name, view in candidates:
                try:
                    if view.listener is listener or view.listener == listener:
                        match = name
                        break
                except Exception:
                    continue
            with self._changed:
                if match is not None and match in self._views:
                    return self._hub.snapshot(), match
                if generation != self._next_view or match is not None:
                    continue  # A concurrent attach or detach can change the answer.
                self._next_view += 1
                name = str(self._next_view)
                snap = self._hub.snapshot()
                first = SessionUpdate(snap.seq, "snapshot", self.target, snap)
                view = self._views[name] = _View(listener, snap.seq, first)
                self._start_view(name, view)
                return snap, name

    def detach(self, view_id: str) -> bool:
        """Stop the subscription, without waiting for a callback already in progress."""
        with self._changed:
            if type(view_id) is not str or self._views.pop(view_id, None) is None:
                return False
            self._changed.notify_all()
            return True

    def _start_view(self, name: str, view: _View) -> None:
        view.running = True
        _worker("view", self._view_loop, name, view).start()

    def _view_loop(self, name: str, view: _View) -> None:
        while True:
            with self._changed:
                if name not in self._views:
                    return
                update, view.first = view.first or self._hub.after(view.seq), None
                if update is None:
                    if self._hub.end is not None:
                        view.running = False
                        return
                    self._changed.wait()
                    continue
                if update.kind == "snapshot" and update.seq != view.seq:
                    self._counts["resyncs"] += 1
            try:
                view.listener(update)
            except BaseException:
                with self._changed:
                    self._counts["view_errors"] += 1
                    self._views.pop(name, None)
                    self._changed.notify_all()
                return
            with self._changed:
                view.seq = update.seq
                if view.seq == self._hub.seq:
                    self._changed.notify_all()

    def _wake(self) -> None:
        # The input ledger ends before the session: finish any review and acknowledge or retain each delivery.
        if self._pending_end is not None and not self._pending_reviews and (
            self._abandon or not (self._busy or self._work_ready())
        ):
            self._hub.push(self._pending_end)
            self._pending_end = None
            self._status_changed()
            if self._review is not None:
                self._review.close()
        # Idle workers exit after End, or an abandoned worker can be detached on stop timeout.
        # A later retry, undo or redo can still produce work or updates.
        if self._hub.end is not None:
            for name, view in self._views.items():
                if not view.running and view.seq < self._hub.seq:
                    self._start_view(name, view)
        if self._deliver is not None and self._destination is None and self._work_ready():
            self._start_destination()
        self._changed.notify_all()

    def status(self) -> SessionStatus:
        with self._changed:
            level = self._live.level if self._hub.state == "recording" else 0.0
            return SessionStatus(self._hub.state, level, self._elapsed, self.target,
                                 len(self._hub.undelivered), len(self._views))

    def _status_changed(self, *, meter: bool = False) -> None:
        if self._on_status is None:
            return
        current = self.status()
        if (
            meter
            and self._statuses
            and self._statuses[-1].state == current.state
            and self._statuses[-1].undelivered_count == current.undelivered_count
        ):
            self._statuses.pop()  # A slow status listener only needs the latest level.
        self._statuses.append(current)
        if not self._status_running:
            self._status_running = True
            _worker("status", self._status_loop).start()
        self._changed.notify_all()

    def _set_undelivered(self, indexes: tuple[int, ...]) -> None:
        before = len(self._hub.undelivered)
        self._hub.mark_undelivered(indexes)
        if len(self._hub.undelivered) != before:
            self._status_changed()

    def _status_loop(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._statuses or self._hub.end is not None)
                if not self._statuses:
                    self._status_running = False
                    return
                status = self._statuses.popleft()
            try:
                self._on_status(status)
            except BaseException:
                with self._changed:
                    self._on_status = None
                    self._statuses.clear()
                    self._status_running = False
                    self._counts["status_errors"] += 1
                return

    def _on_level(self, level: float, elapsed_ms: int) -> None:
        with self._changed:
            self._elapsed = max(self._elapsed, self._base // 16 + elapsed_ms)
            if self._hub.state == "recording":
                self._status_changed(meter=True)

    def feed(self, pcm: bytes | bytearray | memoryview, *, start_sample: int | None = None,
             timeout: float | None = 0) -> bool:
        with self._input:
            with self._changed:
                if self._suspended or self._hub.state in ("suspended", "finishing") or self._hub.end is not None:
                    return False
            before = self._live.next_sample
            if not self._live.feed(pcm, start_sample=start_sample, timeout=timeout):
                return False
            with self._changed:
                self._accepted += max(0, self._live.next_sample - max(before, start_sample or 0))
                self._elapsed = max(self._elapsed, self._accepted // 16)
            return True

    def skip(self, samples: int, reason: str) -> None:
        with self._input:
            self._live.skip(samples, reason)

    def _state(self, state: SessionState) -> None:
        if self._hub.end is None and self._hub.state != state:
            self._hub.transition(state)
            self._status_changed()
            self._wake()

    def suspend(self) -> None:
        with self._input:
            with self._changed:
                if self._hub.state == "recording":
                    self._suspended = True
                    self._state("suspended")
                elif self._hub.state in ("recoverable", "loading"):
                    self._suspended = True
                else:
                    return
            self._live.flush()

    def resume(self, *, skip_utterance: bool = False) -> None:
        with self._input:
            with self._changed:
                recover = self._hub.state == "recoverable"
                if recover:
                    self._state("suspended" if self._suspended else "recording")
                elif self._hub.state == "suspended":
                    self._suspended = False
                    self._state("recording")
                else:
                    return
            if recover:
                self._live.resume(skip_utterance=skip_utterance)

    def _on_event(self, event: Event) -> None:
        with self._changed:
            if isinstance(event, End):
                self._pending_end = event
                self._wake()
                return
            before = self._hub.state
            if self._hub.push(event) is None:
                return
            if isinstance(event, Commit):
                self._schedule(event)
            if before != self._hub.state:
                self._status_changed()
            self._wake()

    def _schedule(self, commit: Commit, *, replay: bool = False) -> None:
        if commit.kind != "speech" or not commit.text:
            return
        index = commit.index
        if self._deliver is not None and index >= self._through:
            self._outstanding[index] = None
            if self._abandon:
                self._blocked = True
            if self._blocked:
                self._set_undelivered(tuple(self._outstanding))
        if self._review is not None and not replay:
            self._pending_reviews.add(index)
            if self._is_locked(index):
                self._review.lock(str(index))
            self._review.commit(str(index), commit.text, alternatives=commit.alternatives)

    def _on_review(self, snapshot: ReviewSnapshot) -> None:
        index = int(snapshot.utterance_id)
        with self._changed:
            if self._is_locked(index):
                # A callback may have been queued just as the host locked this utterance.
                snapshot = self._review.snapshot(str(index))
            previous = self._hub.delivery(index).display_text
            self._hub.review(index, snapshot)
            if snapshot.state not in ("committed", "reviewing"):
                self._pending_reviews.discard(index)
            if index in self._sent and snapshot.display_text != previous:
                self._queue_revision(index)
            self._wake()

    def _is_locked(self, index: int) -> bool:
        return self._lock_all or index in self._locked

    def lock(self, index: int | None, reason: LockReason) -> None:
        """Prevent review changes, not delivery. None covers future utterances as well."""
        if reason not in _REASONS or (index is not None and (type(index) is not int or index < 0)):
            raise ValueError("Expected a lock reason and a non-negative index or None")
        with self._changed:
            self._counts["lock_" + reason] += 1
            if index is None:
                self._lock_all = True
            else:
                self._locked.add(index)
            if self._review is not None:
                for i in (self._hub.reviews.keys() | self._pending_reviews) if index is None else [index]:
                    current = self._review.lock(str(i))
                    if current.state != "listening":
                        self._on_review(current)

    def undo(self, index: int) -> ReviewSnapshot:
        return self._edit(index, True)

    def redo(self, index: int) -> ReviewSnapshot:
        return self._edit(index, False)

    def _edit(self, index: int, undo: bool) -> ReviewSnapshot:
        if type(index) is not int or index < 0:
            raise ValueError("Expected a non-negative index")
        with self._changed:
            if self._review is None:
                return ReviewSnapshot(str(index), "listening", "", "", (), None, False, False)
            if self._is_locked(index):
                return self._review.snapshot(str(index))
            return (self._review.undo if undo else self._review.redo)(str(index))

    def _queue_revision(self, index: int) -> None:
        if self._raw and self._revise is not None and not self._is_locked(index) and not self._abandon:
            self._revisions.append(self._hub.delivery(index))

    def _work_ready(self) -> bool:
        if self._revisions:
            return True
        if not self._outstanding or (self._blocked and not self._retry):
            return False
        return self._raw or next(iter(self._outstanding)) not in self._pending_reviews

    def _start_destination(self) -> None:
        self._destination = _worker("destination", self._destination_loop)
        self._destination.start()

    def _destination_loop(self) -> None:
        """One writer, including retries and in-place changes. Never hold the session lock across a call."""
        me = threading.current_thread()
        while True:
            with self._changed:
                if self._destination is not me:
                    return
                while not self._work_ready():
                    if self._destination is not me:
                        return
                    if self._hub.end is not None and not self._pending_reviews:
                        self._destination = None
                        return
                    self._changed.wait()
                revision = bool(self._revisions)
                if revision:
                    item = self._revisions.popleft()
                    index = item.commit.index
                    if self._is_locked(index):
                        self._wake()
                        continue
                    send = self._revise
                else:
                    index = next(iter(self._outstanding))
                    item = self._hub.delivery(index, raw=self._raw and not self._retry)
                    send = self._deliver
                self._busy = "revision" if revision else "delivery"
                generation = self._generation
            try:
                accepted = send(item) is True
            except BaseException:
                accepted = False
            with self._changed:
                if self._destination is not me or generation != self._generation:
                    # A stop deadline handed this item back to the host. Let this abandoned thread exit cleanly.
                    return
                self._busy = None
                if revision:
                    self._counts["revised" if accepted else "revise_errors"] += 1
                elif index in self._outstanding:
                    if accepted:
                        del self._outstanding[index]
                        if self._revise is not None and self._raw:
                            self._sent.add(index)
                        self._counts["delivered"] += 1
                        if item.display_text != self._hub.delivery(index).display_text:
                            self._queue_revision(index)  # Review finished during deliver().
                        if not self._outstanding:
                            self._retry = self._blocked = False
                    else:
                        self._counts["delivery_errors"] += 1
                        self._blocked, self._retry = True, False
                    self._set_undelivered(tuple(self._outstanding) if self._blocked else ())
                self._wake()

    def undelivered(self) -> tuple[Delivery, ...]:
        with self._changed:
            return tuple(self._hub.delivery(i) for i in self._hub.undelivered)

    def retry_undelivered(self) -> int:
        """Ask the same destination again, in order. Return how many remain unacknowledged."""
        with self._changed:
            if not self._blocked or threading.current_thread() is self._destination:
                return len(self._hub.undelivered)
            self._retry = True
            self._wake()
            self._changed.wait_for(lambda: not self._retry)
            return len(self._hub.undelivered)

    def take_undelivered(self) -> tuple[Delivery, ...]:
        """Move all unacknowledged deliveries to the host. The session will not retry these items."""
        with self._changed:
            result = self.undelivered()
            if result:
                self._outstanding.clear()
                self._retry = self._blocked = False
                self._set_undelivered(())
                self._wake()
            return result

    def stop(self, timeout: float | None = None) -> LiveReport:
        """Finish input, reviews and deliveries within one shared deadline. Never wait on a view."""
        if timeout is not None and timeout != timeout:
            raise ValueError("Expected timeout in seconds")
        deadline = None if timeout is None else monotonic() + min(timeout, threading.TIMEOUT_MAX / 2)

        def remaining() -> float | None:
            return None if deadline is None else max(0.0, deadline - monotonic())

        with self._changed:
            if self._hub.state != "recoverable":
                self._state("finishing")
        result = self._live.finish(remaining())
        if self._review is not None:
            self._review.wait(remaining())
            if result.state != "recoverable":
                self._review.close()
        with self._changed:
            if threading.current_thread() is not self._destination:
                self._changed.wait_for(lambda: not self._busy and not self._work_ready(), remaining())
            if self._busy or self._work_ready() or (result.state == "recoverable" and result.problem is None):
                self._hold_delivery()
        return _report(result)

    def _hold_delivery(self) -> None:
        self._generation += 1
        self._destination = None
        self._busy = None
        self._abandon = True
        self._retry = False
        self._revisions.clear()
        if self._outstanding:
            self._blocked = True
            self._set_undelivered(tuple(self._outstanding))
        self._wake()

    def cancel(self) -> LiveReport:
        """Discard uncommitted input. Keep already stored but unacknowledged text for the host."""
        with self._changed:
            self._hold_delivery()
        result = self._live.cancel()
        if self._review is not None:
            self._review.close()
        return _report(result)

    def stats(self) -> dict[str, int | float | str]:
        with self._changed:
            return {
                **self._counts,
                "state": self._hub.state,
                "commits": len(self._hub.commits),
                "attached_views": len(self._views),
                "undelivered_count": len(self._hub.undelivered),
                "pending_reviews": len(self._pending_reviews),
                "pending_deliveries": (0 if self._blocked and not self._retry else len(self._outstanding))
                                      + len(self._revisions) + int(self._busy == "revision"),
            }


__all__ = [
    "Delivery", "LockReason", "RecordingSession", "SessionHub", "SessionSnapshot", "SessionState", "SessionStatus",
    "SessionUpdate", "UpdateKind",
]
