"""LiveSession: capture on one side, a slow local engine on the other, and an exact sample ledger between them.

The caller's thread copies audio into a ring and returns. One pump thread owns the state machine, the
detector, the store and every callback. The engine runs on the worker of an EngineHost.
"""

from __future__ import annotations

from array import array
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
import sys
import threading
from time import monotonic
from typing import Any, Literal

from local_voice import VOICE_STREAM_MAX_RECORDING_ID_LENGTH, InvalidAudioError

from .contracts import (
    MAX_REASON_BYTES,
    SAMPLE_RATE,
    AudioSpool,
    Commit,
    CommitStore,
    End,
    EndState,
    EngineError,
    EngineFactory,
    EngineInfo,
    Event,
    LiveOptions,
    Partial,
    Problem,
    RecognitionRequest,
    StoredRecording,
    Vad,
    join_transcript,
)
from .core import HINTS, Action, Emit, LiveCore, Release, Store, Submit, Withdraw, fits
from .host import QUEUE_FULL, EngineHost, check_timeout

MAX_RUNS = 1024  # Separate pieces of audio, or gaps, that wait at one time.
FRAMES_PER_TURN = 16  # The pump looks for results between two batches of frames.
QUEUE_RETRY_S = 0.02


@dataclass(frozen=True)
class LiveReport:
    """`recoverable` is not an end: resume() or finish() again, or start a new session from confirmed_sample."""

    state: EndState | Literal["recoverable"]
    end_sample: int
    confirmed_sample: int
    commits: int
    gaps: int
    text: str
    problem: Problem | None


class _Ring:
    """Preallocated PCM16. A run is one piece of the timeline without a gap: [start, position, samples]."""

    def __init__(self, samples: int) -> None:
        self.size = samples
        self._data = memoryview(bytearray(2 * samples))
        self._written = self._released = 0
        self._runs: deque[list[int]] = deque()

    @property
    def free(self) -> int:
        return self.size - (self._written - self._released) if len(self._runs) < MAX_RUNS else 0

    @property
    def used(self) -> int:
        return self._written - self._released

    def write(self, start: int, pcm: memoryview) -> None:
        samples = len(pcm) // 2
        first = min(samples, self.size - self._written % self.size)
        at = 2 * (self._written % self.size)
        self._data[at : at + 2 * first] = pcm[: 2 * first]
        self._data[: 2 * (samples - first)] = pcm[2 * first :]
        last = self._runs[-1] if self._runs else None
        if last is not None and last[0] + last[2] == start:
            last[2] += samples
        else:
            self._runs.append([start, self._written, samples])
        self._written += samples

    def locate(self, start: int) -> int:
        for begin, position, samples in reversed(self._runs):
            if begin <= start < begin + samples:
                return position + start - begin
        raise AssertionError("Released audio was requested")

    def copy(self, position: int, samples: int) -> bytes:
        at = position % self.size
        first = min(samples, self.size - at)
        return b"".join((self._data[2 * at : 2 * (at + first)], self._data[: 2 * (samples - first)]))

    def release(self, before: int) -> None:
        runs = self._runs
        while runs and runs[0][0] < before:
            run = runs[0]
            size = min(run[2], before - run[0])
            self._released = run[1] + size
            if size < run[2]:
                run[0], run[1], run[2] = run[0] + size, run[1] + size, run[2] - size
                break
            runs.popleft()


class LiveSession:
    """Feed 16 kHz mono PCM16; receive partial text, commits, problems and one end.

    One thread at a time feeds. Events arrive on the session's own thread, where resume(), cancel(), stats()
    and next_sample are allowed. The first one can arrive before the constructor returns. The callback must be
    quick, and it must not wait for a thread that calls finish() or cancel(). A context manager calls finish() on a clean exit. After an exception, or
    with a Problem that nobody resolved, it ends the session but leaves the stored recording open, so a new
    session can continue it.
    The caller closes its own store, spool and EngineHost.
    """

    def __init__(
        self,
        engine: EngineFactory | EngineHost,
        *,
        vad: Vad | None = None,
        options: LiveOptions = LiveOptions(),
        recording_id: str = "recording",
        on_event: Callable[[Event], None] | None = None,
        store: CommitStore | None = None,
        spool: AudioSpool | None = None,
    ) -> None:
        if not recording_id or not fits(recording_id, VOICE_STREAM_MAX_RECORDING_ID_LENGTH):
            raise ValueError(
                f"Expected a recording_id of 1 to {VOICE_STREAM_MAX_RECORDING_ID_LENGTH} bytes of UTF-8"
            )
        self._stored = store.stored if store is not None else StoredRecording(recording_id)
        if self._stored.ended:
            raise ValueError("This recording has ended. Use a new recording_id")
        if self._stored.recording_id != recording_id:
            raise ValueError("The store belongs to another recording_id")
        if vad is None:
            from .vad import select_vad

            vad = select_vad()
        self._options, self._on_event = options, on_event
        self._vad, self._store, self._spool = vad, store, spool
        self._confirmed, self._commits, self._gaps = self._stored.confirmed_sample, self._stored.next_index, 0
        self._text: list[str] = []
        if store is not None and self._commits:
            for commit in store.commits():
                self._gaps += commit.kind == "gap"
                if commit.text:
                    self._text.append(commit.text)

        self._feeding = threading.Lock()  # One producer at a time: its order is the order of the timeline.
        self._spooling = threading.Lock()
        self._lock = threading.Lock()
        self._work = threading.Condition(self._lock)  # The pump waits here.
        self._change = threading.Condition(self._lock)  # Callers of feed, finish and cancel wait here.
        self._idle = False
        self._next = self._cursor = self._confirmed  # Next to feed, next for the detector.
        self._marks: deque[list[Any]] = deque()  # Gaps that the pump has not reached: [start, samples, reason].
        self._carry = b""
        self._inbox: deque[tuple[Any, ...]] = deque()
        self._finishing = self._drained = self._over = self._ended = self._blocked = self._asking = False
        self._placing = False  # feed has room for a chunk and stores it now. The end waits for it.
        self._state: EndState | None = None
        self._problem: Problem | None = None
        self._spool_failed = False
        self.error: BaseException | None = None  # What on_event, the detector or the store raised.
        self._counts = dict.fromkeys(
            (
                "partials", "overrun_samples", "repeated_samples", "dropped_bytes", "spool_errors",
                "partial_samples", "final_samples",  # Audio sent to the engine, also for requests withdrawn later.
            ), 0
        )  # fmt: skip

        kept = list(spool.pending()) if spool is not None else []
        room = sum(len(pcm) // 2 for _, pcm in kept)
        self._ring = _Ring(int(options.max_buffered_s * SAMPLE_RATE) + room)
        for start, pcm in kept:
            self._place(start, memoryview(pcm).cast("B"), None)
        del kept
        # A crash between a commit and its release leaves audio that no later commit would remove.
        self._forget(self._confirmed)

        self._core: LiveCore | None = None
        self._skip_next = False
        self._jobs: dict[int, int] = {}  # Core job to host job.
        self._waiting: deque[Submit] = deque()  # Finals that a full host queue refused.
        self._own_host = not isinstance(engine, EngineHost)
        self._host = EngineHost(engine) if self._own_host else engine
        self._pump = threading.Thread(target=self._main, name="local-voice-live", daemon=True)
        self._pump.start()

    # The caller's side

    @property
    def next_sample(self) -> int:
        """Where the next feed starts."""
        return self._next

    def feed(
        self,
        pcm: bytes | bytearray | memoryview,
        *,
        start_sample: int | None = None,
        timeout: float | None = 0,
    ) -> bool:
        """Copy audio into the buffer and return. False: this chunk was not taken, so nothing changed.

        That happens when the buffer is full, the spool cannot write, or the session is over. `timeout` waits
        for room; None waits until there is room, a problem or the end. A chunk of up to 2 s always finds room
        when the engine keeps up. A longer one may never fit beside the open utterance: then None answers
        instead of waiting for ever. `start_sample` is the position of pcm[0] when the source knows it: a jump
        becomes a named gap, and audio that was already fed is dropped.
        """
        self._not_on_pump("feed")
        try:
            data = memoryview(pcm).cast("B")
        except TypeError as error:
            raise InvalidAudioError("Expected contiguous PCM16 bytes") from error
        if start_sample is not None and (type(start_sample) is not int or start_sample < 0):
            raise ValueError("Expected start_sample to be a non-negative integer")
        if len(data) > 2 * int(self._options.max_buffered_s * SAMPLE_RATE):
            raise ValueError("Feed at most max_buffered_s of audio in one call")
        timeout = check_timeout(timeout)
        with self._feeding:
            try:
                return self._place(start_sample, data, timeout, live=True)
            finally:
                with self._lock:
                    self._placing = False
                    self._wake()
                    if self._finishing:
                        self._change.notify_all()

    def _place(
        self, start: int | None, data: memoryview, timeout: float | None, live: bool = False
    ) -> bool:
        position, carry = self._next, self._carry
        jump = repeated = 0
        if start is not None:
            jump = max(0, start - position)
            past = min(2 * max(0, position - start), len(data))
            repeated, data = past // 2, data[past:]
            if jump or data:
                # A known position begins on a whole sample, so half a sample from before cannot belong to it.
                carry = b""
        if carry:
            data = memoryview(carry + data)
        samples = len(data) // 2
        audio, rest = data[: 2 * samples], bytes(data[2 * samples :])
        position += jump
        if live:
            taken = self._reserve(samples, timeout)
            if taken is None:
                return False
            if taken and samples and self._spool is not None and not self._write_spool(position, audio):
                return False
        else:
            taken = True
        with self._lock:  # finish and cancel wait for this chunk, because the spool has it already.
            if jump:
                self._mark(jump, "discontinuity")
            if not taken:
                self._mark(samples, "overrun")
                self._counts["overrun_samples"] += samples
            elif samples:
                self._ring.write(position, audio)
                self._next += samples
            self._counts["repeated_samples"] += repeated
            self._counts["dropped_bytes"] += len(self._carry) - len(carry)
            self._carry = rest
        return True

    def _reserve(self, samples: int, timeout: float | None) -> bool | None:
        """True: there is room. False: record an overrun. None: refuse. Only the pump frees room, so it stays."""
        until = None if timeout is None else monotonic() + timeout
        with self._lock:
            while not (self._over or self._finishing):
                if samples <= self._ring.free:
                    self._placing = True
                    return True
                left = None if until is None else until - monotonic()
                if (left is not None and left <= 0) or (left is None and (self._stuck() or self._at_rest())):
                    self._placing = self._options.overflow == "gap"
                    return False if self._placing else None
                self._change.wait(left)
            return None

    def _write_spool(self, start: int, audio: memoryview) -> bool:
        try:
            with self._spooling:
                self._spool.write(start, bytes(audio))
        except OSError as error:
            with self._lock:
                self._counts["spool_errors"] += 1
                if not self._spool_failed:
                    self._spool_failed = True
                    self._post("spool", type(error).__name__)
            return False
        if self._spool_failed:
            with self._lock:
                self._spool_failed = False
                self._post("spool", None)
        return True

    def skip(self, samples: int, reason: str) -> None:
        """Record audio that the source lost, for example after a device change, sleep or revoked access."""
        self._not_on_pump("skip")
        if type(samples) is not int or samples < 1:
            raise ValueError("Expected samples to be a positive integer")
        if not reason or not fits(reason, MAX_REASON_BYTES):
            raise ValueError(f"Expected a reason of 1 to {MAX_REASON_BYTES} bytes of UTF-8")
        with self._feeding, self._lock:
            if self._over or self._finishing:
                return
            self._counts["dropped_bytes"] += len(self._carry)
            self._carry = b""
            self._mark(samples, reason)
            self._wake()

    def resume(self, *, skip_utterance: bool = False) -> None:
        """Try again after a recoverable Problem. The audio is still buffered.

        skip_utterance records the failed utterance as a gap instead of a new attempt.
        """
        with self._lock:
            if self._over or not self._blocked:
                return
            self._blocked, self._problem = False, None
            self._spool_failed = False  # If the spool still fails, the host hears it again.
            self._post("resume", skip_utterance)

    def finish(self, timeout: float | None = None) -> LiveReport:
        """Decode what is left and end. Returns `recoverable` when a problem or the timeout stops it first."""
        self._not_on_pump("finish")
        timeout = check_timeout(timeout)
        with self._lock:
            if not self._finishing:
                self._finishing = True
                self._counts["dropped_bytes"] += len(self._carry)
                self._carry = b""
                self._wake(True)
                self._change.notify_all()
            self._change.wait_for(lambda: self._ended or self._stuck(), timeout)
            ended = self._ended
        if ended:
            self._pump.join(timeout)  # Its last step closes a host that this session made.
        return self._report()

    def cancel(self) -> LiveReport:
        """End now. Audio without a commit is dropped. No event follows after this returns."""
        return self._abandon("cancelled", True)

    def _abandon(self, state: EndState, end_store: bool) -> LiveReport:
        if threading.current_thread() is self._pump:
            self._stop(state, end_store)
            return self._report()
        with self._lock:
            if not self._over:
                self._post("stop", state, end_store)
            self._change.wait_for(lambda: self._ended)
        return self._report()

    def stats(self) -> dict[str, int | float | str]:
        """Counters and names. Never text, audio or a path."""
        host = self._host.stats()
        core = self._core
        with self._lock:
            state = self._state or (
                "recoverable" if self._blocked else "loading" if core is None
                else "finishing" if self._finishing else "recording"
            )  # fmt: skip
            return {
                "state": state,
                "engine": host["engine"],
                "engine_state": host["state"],
                "vad": type(self._vad).__name__,
                "problem": self._problem.code if self._problem is not None else "",
                "next_sample": self._next,
                "confirmed_sample": self._confirmed,
                "buffered_samples": self._ring.used,
                "commits": self._commits,
                "gaps": self._gaps,
                **self._counts,
                "late_results": core.late_results if core is not None else 0,
                "partial_failures": core.partial_failures if core is not None else 0,
                "retries": core.retries if core is not None else 0,
                "revised": core.revised if core is not None else 0,
                "detector_errors": core.detector_errors if core is not None else 0,
            }

    def __enter__(self) -> LiveSession:
        return self

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> None:
        if kind is not None:
            self._abandon("cancelled", False)
        elif self.finish().state == "recoverable":
            self._abandon("failed", False)  # Nobody can resume it after the block.

    def _not_on_pump(self, name: str) -> None:
        if threading.current_thread() is self._pump:
            raise RuntimeError(f"Call {name}() outside on_event: it waits for the thread that runs on_event")

    def _report(self) -> LiveReport:
        with self._lock:
            return LiveReport(
                self._state or "recoverable",
                self._next,
                self._confirmed,
                self._commits,
                self._gaps,
                join_transcript(self._text),
                self._problem,
            )

    # Under the lock

    def _stuck(self) -> bool:
        """Only the host can go on. While on_event has the problem, it can still call resume()."""
        return self._blocked and not self._asking

    def _at_rest(self) -> bool:
        """Everything is detected, decoded and stored. Without more audio nothing frees room."""
        return self._idle and self._core is not None and not (
            self._inbox or self._jobs or self._waiting or self._ready()
        )

    def _mark(self, samples: int, reason: str) -> None:
        marks = self._marks
        last = marks[-1] if marks else None
        if (
            last is not None
            and last[0] + last[1] == self._next
            and (last[2] == reason or len(marks) >= MAX_RUNS)
        ):
            last[1] += samples
        else:
            marks.append([self._next, samples, reason])
        self._next += samples

    def _post(self, *message: Any) -> None:
        self._inbox.append(message)
        self._work.notify()

    def _available(self) -> int:
        return (self._marks[0][0] if self._marks else self._next) - self._cursor

    def _ready(self) -> bool:
        """The detector can move: a whole frame, or anything at all before a gap or the end."""
        return self._core is not None and (
            self._available() >= self._vad.frame_samples
            or bool(self._marks)
            or (self._finishing and not self._placing and not self._drained)
        )

    def _wake(self, force: bool = False) -> None:
        if self._idle and (force or self._ready()):
            self._work.notify()

    # The pump thread

    def _main(self) -> None:
        try:
            self._host.start(partial(self._from_host, "engine"))
            while not self._over:
                self._turn()
        except BaseException as error:
            self._fail(error)
        if self._own_host:
            self._host.close()

    def _from_host(self, *message: Any) -> None:
        with self._lock:
            self._post(*message)

    def _turn(self) -> None:
        with self._lock:
            finished = False
            while not self._inbox and not self._ready():
                self._idle = True
                self._change.notify_all()  # A caller that waits for room must know when none will come.
                notified = self._work.wait(QUEUE_RETRY_S if self._waiting and not self._blocked else None)
                self._idle = False
                if not notified:
                    break
            messages = list(self._inbox)
            self._inbox.clear()
            chunk = position = 0
            gap = None
            if not messages and self._ready():
                size = self._vad.frame_samples
                chunk = min(self._available(), size * FRAMES_PER_TURN)
                if chunk >= size:
                    chunk -= chunk % size
                if chunk:
                    position = self._ring.locate(self._cursor)
                elif self._marks:
                    gap = self._marks.popleft()
                else:
                    finished = self._drained = True
        for message in messages:
            if self._over:
                return
            self._handle(*message)
        if self._over:
            return
        if self._waiting and not self._blocked:
            waiting, self._waiting = self._waiting, deque()
            self._run(waiting)
            if self._over:
                return
        if chunk:
            self._detect(self._ring.copy(position, chunk))
        elif gap is not None:
            self._vad.reset()
            with self._lock:
                self._cursor += gap[1]
            self._run(self._core.on_gap(gap[1], gap[2]))
        elif finished:
            self._run(self._core.on_finish())

    def _detect(self, pcm: bytes) -> None:
        size = 2 * self._vad.frame_samples
        for at in range(0, len(pcm), size):
            frame = pcm[at : at + size]
            samples = array("h", frame)
            if sys.byteorder == "big":
                samples.byteswap()
            probability = self._vad.probability(frame if len(frame) == size else frame.ljust(size, b"\0"))
            with self._lock:
                self._cursor += len(samples)
            self._run(self._core.on_frame(probability, max(max(samples), -min(samples)), len(samples)))
            if self._over:
                return

    def _handle(self, kind: str, *values: Any) -> None:
        if kind == "result":
            job, value = values
            self._jobs.pop(job, None)
            if isinstance(value, EngineError):
                self._run(self._core.on_failure(job, value.code, value.detail))
            else:
                self._run(self._core.on_result(job, value))
        elif kind == "engine":
            self._loaded(values[0])
        elif kind == "resume":
            self._skip_next = values[0]
            problem = self._core.problem if self._core is not None else None
            if problem is not None and problem.code == "storage-failed":
                self._go_on()  # The store was the problem. What waits for it needs no engine.
            else:
                self._host.start(partial(self._from_host, "engine"))
        elif kind == "stop":
            self._stop(*values)
        elif values[0] is None:
            with self._lock:
                if not self._blocked:
                    self._problem = None
        else:
            hint = "Free space, then feed again from next_sample"
            self._emit(Problem("storage-failed", values[0], True, self._next, hint))

    def _loaded(self, value: EngineInfo | EngineError) -> None:
        if isinstance(value, EngineError):
            if self._skip_next and self._core is not None and self._core.problem is not None:
                self._go_on()  # A gap needs no engine. The next utterance reports that there is none.
                return
            hint = value.hint or HINTS.get(value.code, "Call resume() to try again")
            self._emit(Problem(value.code, value.detail, True, self._confirmed, hint), blocked=True)
            return
        if self._core is None:
            refused = self._refusal(value)
            if refused is not None:
                hint = "Choose another engine, or a language that it declares, such as en or zh"
                self._emit(Problem("engine-unavailable", refused, False, self._confirmed, hint))
                self._stop("failed", False)
                return
            core = LiveCore(self._options, value, self._vad.frame_samples, self._stored)
            core.gaps = self._gaps
            with self._lock:
                self._core = core
        self._go_on()

    def _go_on(self) -> None:
        skip, self._skip_next = self._skip_next, False
        self._run(self._core.on_resume(skip))

    def _refusal(self, info: EngineInfo) -> str | None:
        if self._options.phrases and not info.phrases:
            return "The engine does not use phrases"
        if self._options.language is not None and info.languages is not None:
            from .engines import language_codes

            codes = language_codes(self._options.language)
            if codes and not codes & {language.lower() for language in info.languages}:
                return "The engine does not declare this language"
        return None

    def _run(self, actions: list[Action] | deque[Action]) -> None:
        todo = deque(actions)
        while todo and not self._over:
            action = todo.popleft()
            if isinstance(action, Emit):
                event = action.event
                if isinstance(event, End):
                    todo.extendleft(reversed(self._finish_store(event)))
                else:
                    self._emit(event, blocked=isinstance(event, Problem))
            elif isinstance(action, Store):
                commit = action.commit
                try:
                    if self._store is not None:
                        self._store.append(commit)
                except OSError as error:
                    result = self._core.on_store_failed(commit.index, type(error).__name__)
                else:
                    self._record(commit)
                    result = self._core.on_stored(commit.index)
                todo.extendleft(reversed(result))
            elif isinstance(action, Release):
                self._release(action.before_sample)
            elif isinstance(action, Submit):
                todo.extend(self._submit(action))
            elif isinstance(action, Withdraw):
                self._waiting = deque(item for item in self._waiting if item.job != action.job)
                job = self._jobs.pop(action.job, None)
                if job is not None:
                    self._host.withdraw(job)

    def _submit(self, action: Submit) -> list[Action]:
        with self._lock:
            position = self._ring.locate(action.start)
        request = RecognitionRequest(
            self._ring.copy(position, action.end - action.start),
            action.start,
            action.final,
            self._options.language,
            self._options.phrases,
        )
        try:
            self._jobs[action.job] = self._host.submit(
                request, owner=self, done=partial(self._from_host, "result", action.job)
            )
        except EngineError as error:
            if error.detail == QUEUE_FULL and action.final:
                self._waiting.append(action)  # Other sessions are ahead. The audio waits in the ring.
                return []
            return self._core.on_failure(action.job, error.code, error.detail)
        with self._lock:
            self._counts["final_samples" if action.final else "partial_samples"] += action.end - action.start
        return []

    def _record(self, commit: Commit) -> None:
        with self._lock:
            self._confirmed = commit.end_sample
            self._commits = commit.index + 1
            self._gaps += commit.kind == "gap"
            if commit.text:
                self._text.append(commit.text)

    def _release(self, before: int) -> None:
        with self._lock:
            self._ring.release(before)
            self._change.notify_all()
        self._forget(before)

    def _forget(self, before: int) -> None:
        if self._spool is None:
            return
        try:
            with self._spooling:
                self._spool.discard_before(before)
        except OSError:  # The next commit tries again.
            with self._lock:
                self._counts["spool_errors"] += 1

    def _emit(self, event: Event, blocked: bool = False) -> None:
        with self._lock:
            if isinstance(event, Problem):
                if blocked or not self._blocked:  # What blocks the session names the retry position and the way on.
                    self._problem, self._blocked = event, blocked
                self._asking = True
            elif isinstance(event, Partial):
                self._counts["partials"] += 1
        self._call(event)
        if isinstance(event, Problem):
            with self._lock:
                self._asking = False
                self._change.notify_all()

    def _call(self, event: Event) -> None:
        """A callback that raised is not called again. After any other fault it still hears the end."""
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except BaseException:
            self._on_event = None
            raise

    def _finish_store(self, end: End) -> list[Action]:
        """The end record is the last thing the store must accept before the host hears the end."""
        if self._store is not None:
            try:
                self._store.finish(end)
            except OSError as error:
                return self._core.on_store_failed(end.commits, type(error).__name__)
        self._end(end)
        return []

    def _stop(self, state: EndState, end_store: bool) -> None:
        """End without the rest of the audio. A failed recording stays open in the store."""
        if self._over:
            return
        with self._lock:
            self._finishing = True  # No new chunk. One that is on its way into the spool still counts.
            self._change.notify_all()
            self._change.wait_for(lambda: not self._placing)
        if self._core is not None:
            for action in self._core.on_cancel(state):
                if isinstance(action, Withdraw) and action.job in self._jobs:
                    self._host.withdraw(self._jobs.pop(action.job))
        self._waiting.clear()
        end = End(state, self._next, self._commits, self._gaps)
        if end_store:
            if self._store is not None:
                try:
                    self._store.finish(end)
                except OSError as error:
                    hint = "Free space, then open the store again: the recording is still open there"
                    self._problem = Problem("storage-failed", type(error).__name__, False, self._confirmed, hint)
            self._forget(self._next)
        self._end(end)

    def _end(self, end: End) -> None:
        with self._lock:
            self._over, self._state = True, end.state
            self._blocked = False
            self._ring = _Ring(1)
        try:
            self._call(end)
        finally:
            self._on_event = None
            with self._lock:
                self._ended = True
                self._change.notify_all()

    def _fail(self, error: BaseException) -> None:
        """A callback, the detector or the store broke its contract."""
        self.error = error
        if not self._over:
            try:
                self._stop("failed", False)
            except BaseException:  # The callback raised at the end too. The first error is the cause.
                pass
