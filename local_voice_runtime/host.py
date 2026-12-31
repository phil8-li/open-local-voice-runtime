"""One engine on one worker, shared by any number of sessions.

A dispatcher thread owns the queue and the deadline. It hands one request at a time to a worker, which is a
thread of this process or a child process. The factory, the warm-up and every run stay on that one worker
thread, because GPU streams and some decoders are bound to the thread that made them.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import replace
import multiprocessing
import os
from queue import Empty, SimpleQueue
import signal
import threading
from time import monotonic
from typing import Any, Literal, Union

from .contracts import (
    SAMPLE_RATE,
    EngineError,
    EngineFactory,
    EngineInfo,
    Recognition,
    RecognitionRequest,
    StreamingDecoder,
)

MAX_DECODERS = 4
_StreamKey = tuple[int, int]  # Owner serial and absolute start sample. The owner itself never crosses a pipe.
_Timing = Callable[[float, float], None]
RESTART_WINDOW_S = 600
QUEUE_FULL = "queue-full"

Loaded = Union[EngineInfo, EngineError]
Result = Union[Recognition, EngineError]


def _failure(error: BaseException) -> EngineError:
    """The type only: a message can hold a path or text."""
    return error if isinstance(error, EngineError) else EngineError("engine-failed", type(error).__name__)


def _load(factory: EngineFactory, warmup: bool) -> tuple[Any, Loaded]:
    try:
        engine = factory()
        info = engine.info
        if not isinstance(info, EngineInfo):
            raise EngineError("engine-unavailable", "invalid-info", "Set Engine.info to an EngineInfo")
        if warmup:
            engine.run(RecognitionRequest(bytes(SAMPLE_RATE), 0))  # Half a second. Its result means nothing.
        return engine, info
    except ImportError as error:
        hint = f"Install the Python module {error.name}" if error.name else ""
        return None, EngineError("engine-unavailable", type(error).__name__, hint)
    except EngineError as error:
        return None, error
    except BaseException as error:
        return None, EngineError("engine-unavailable", type(error).__name__)


class _Poll:
    """A decoder can keep its opening request. Make its poll follow the current job, not the first one."""

    def __init__(self, request: RecognitionRequest) -> None:
        self.stop = request.cancelled

    def __call__(self) -> bool:
        return self.stop()


class _Decoders:
    """Worker-only state. The dispatcher bounds the live keys and sends evictions in order."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.open: dict[_StreamKey, tuple[StreamingDecoder, _Poll, bytes]] = {}

    def discard(self, key: _StreamKey) -> None:
        entry = self.open.pop(key, None)
        if entry is not None:
            # An idle decoder closing after eviction must not poll the pipe for another job's messages.
            decoder, poll, _ = entry
            poll.stop = _never
            _close_engine(decoder)

    def close(self) -> None:
        for key in list(self.open):
            self.discard(key)
        _close_engine(self.engine)

    def run(self, key: _StreamKey | None, request: RecognitionRequest) -> Result:
        try:
            if key is None:
                return self.engine.run(request)
            entry = self.open.get(key)
            # A forced cut can end before the last partial. Never finish a decoder past the requested end.
            if entry is not None and not request.pcm.startswith(entry[2]):
                self.discard(key)
                entry = None
            if request.final and (entry is None or not self.engine.info.streaming_final or request.alternatives):
                # A decoder opened for partials has not been asked for alternative readings.
                self.discard(key)
                return self.engine.run(request)
            if entry is None:
                poll = _Poll(request)
                decoder = self.engine.open(replace(request, pcm=b"", cancelled=poll))
                previous = b""
            else:
                decoder, poll, previous = entry
                poll.stop = request.cancelled
            self.open[key] = decoder, poll, request.pcm
            delta = request.pcm[len(previous):]
            if not request.final:
                return decoder.push(delta)
            if delta:
                decoder.push(delta)
            return decoder.finish() if not poll() else EngineError("engine-failed", "preempted")
        except BaseException as error:
            if key is not None:
                self.discard(key)
            return _failure(error)
        finally:
            if key is not None:
                if request.final or request.cancelled():
                    self.discard(key)
                elif key in self.open:
                    self.open[key][1].stop = _never


def _close_engine(engine: Any) -> None:
    try:
        engine.close()
    except BaseException:
        pass  # A failing close must not block cleanup of other decoders.


class _Stop:
    """The cancel flag of one job. It does not point back to the job: a cycle would keep the audio in memory
    until the garbage collector runs."""

    __slots__ = ("withdrawn", "preempted")

    def __init__(self) -> None:
        self.withdrawn = self.preempted = False

    def __call__(self) -> bool:
        return self.withdrawn or self.preempted


class _Job:
    __slots__ = ("id", "request", "owner", "done", "stop", "key", "queued", "on_timing")

    def __init__(
        self, id: int, request: RecognitionRequest, owner: object, done: Callable[[Result], None],
        on_timing: _Timing | None,
    ) -> None:
        self.key: _StreamKey | None = None
        self.queued, self.on_timing = monotonic(), on_timing
        self.id, self.owner, self.done = id, owner, done
        self.stop = _Stop()
        self.request = replace(request, cancelled=self.stop)


class _Timeout(Exception):
    """The deadline passed."""


class _Died(Exception):
    """The child process is gone."""


class _ThreadWorker:
    def __init__(self, factory: EngineFactory, warmup: bool) -> None:
        self._inbox: SimpleQueue[tuple[_StreamKey | None, RecognitionRequest | None] | None] = SimpleQueue()
        self._results: SimpleQueue[Any] = SimpleQueue()
        self._thread = threading.Thread(
            target=self._main, args=(factory, warmup), name="local-voice-engine", daemon=True
        )
        self._thread.start()

    def _main(self, factory: EngineFactory, warmup: bool) -> None:
        engine, loaded = _load(factory, warmup)
        self._results.put(loaded)
        if engine is None:
            return
        streams = _Decoders(engine)
        while (message := self._inbox.get()) is not None:
            key, request = message
            if request is None:
                streams.discard(key)
            else:
                self._results.put(streams.run(key, request))
            del message, request
        streams.close()

    def load(self) -> Loaded:
        return self._results.get()

    def run(self, job: _Job, timeout: float) -> Result:
        self._inbox.put((job.key, job.request))
        try:
            return self._results.get(timeout=timeout)
        except Empty:
            raise _Timeout from None

    def discard(self, key: _StreamKey) -> None:
        self._inbox.put((key, None))

    def wait_stalled(self) -> None:
        """A Python thread cannot be killed. Its late value must not reach the next request."""
        self._results.get()

    def withdraw(self, job: _Job) -> None:
        pass  # request.cancelled already reads the flag.

    def alive(self) -> bool:
        return True

    def abort(self) -> None:
        pass

    def kill(self) -> None:
        self._inbox.put(None)

    def close(self, timeout: float) -> None:
        self._inbox.put(None)
        self._thread.join(timeout)


def _follow_parent() -> None:
    """A killed host must not leave a model in memory, even when a call hangs."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _child(connection: Any, factory: EngineFactory, warmup: bool) -> None:
    threading.Thread(target=_follow_parent, daemon=True).start()
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C reaches the whole group; the parent decides.
    if hasattr(signal, "pthread_sigmask"):
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})  # Blocked by the parent until this line.
    try:
        os.dup2(2, 1)  # A model that prints must not write into the output of the host.
    except OSError:
        pass  # A host without standard error.
    engine, loaded = _load(factory, warmup)
    connection.send(loaded)
    if engine is None:
        return
    streams = _Decoders(engine)
    withdrawn = -1

    def cancelled(job: int) -> bool:
        nonlocal withdrawn
        try:
            while connection.poll():
                # Finals can overtake older partials. Only cancellation of this exact job matters.
                if connection.recv() == job:
                    withdrawn = job
        except (EOFError, OSError):
            return True  # The parent is gone.
        return withdrawn == job

    try:
        while (message := connection.recv()) is not None:
            if isinstance(message, int):
                continue  # Withdrawn after it finished.
            job, request, *keys = message
            if job is None:
                streams.discard(request)
                continue
            request = replace(request, cancelled=lambda job=job: cancelled(job))
            result = streams.run(keys[0] if keys else None, request)
            try:
                connection.send(result)
            except (BrokenPipeError, EOFError):
                break
            except Exception as error:  # A result that cannot be pickled.
                connection.send(_failure(error))
            del request, message, result
    except (EOFError, OSError):
        pass
    streams.close()


class _ProcessWorker:
    def __init__(self, factory: EngineFactory, warmup: bool) -> None:
        context = multiprocessing.get_context("spawn")
        self._connection, child = context.Pipe()
        self._sending = threading.Lock()
        self._process = context.Process(
            target=_child, args=(child, factory, warmup), name="local-voice-engine", daemon=True
        )
        mask = None
        if hasattr(signal, "pthread_sigmask"):  # Not on Windows.
            # The child inherits the mask. Without it, a Ctrl-C while Python starts there would end the engine.
            from multiprocessing import resource_tracker

            resource_tracker.ensure_running()  # Its own start unblocks the signal again.
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            self._process.start()
        finally:
            if mask is not None:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            child.close()  # The only open copy is in the child, so its death ends the connection.

    def load(self) -> Loaded:
        try:
            return self._connection.recv()
        except (EOFError, OSError):
            return EngineError(
                "engine-unavailable",
                "process-died",
                "Guard the main module with if __name__ == '__main__', and check the memory of the machine",
            )

    def run(self, job: _Job, timeout: float) -> Result:
        late = threading.Event()

        def expire() -> None:
            late.set()
            self.abort()

        # The timer covers the send too: a stopped child would block it for ever.
        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            with self._sending:
                self._connection.send((job.id, replace(job.request, cancelled=_never), job.key))
            if job.request.cancelled():
                self.withdraw(job)
            return self._connection.recv()
        except (EOFError, OSError):
            raise (_Timeout if late.is_set() else _Died) from None
        finally:
            timer.cancel()

    def discard(self, key: _StreamKey) -> None:
        try:
            with self._sending:
                self._connection.send((None, key))
        except OSError:
            pass  # A dead child has no live decoders.

    def withdraw(self, job: _Job) -> None:
        # Never wait here. When the request itself is still on its way, run() repeats this after the send.
        if self._sending.acquire(blocking=False):
            try:
                self._connection.send(job.id)
            except OSError:
                pass
            finally:
                self._sending.release()

    def alive(self) -> bool:
        return self._process.is_alive()

    def abort(self) -> None:
        try:
            self._process.kill()
        except ValueError:
            pass  # Already closed.

    def kill(self) -> None:
        self._process.kill()
        self._process.join()
        self._connection.close()
        self._process.close()

    def close(self, timeout: float) -> None:
        try:
            with self._sending:
                self._connection.send(None)
        except OSError:
            pass
        self._process.join(timeout)
        self.kill()


def _never() -> bool:
    return False


def check_timeout(timeout: float | None) -> float | None:
    """A lock waits for ever on NaN and raises on a very long time."""
    if timeout is None:
        return None
    if timeout != timeout:
        raise ValueError("Expected timeout to be a number of seconds")
    return min(timeout, threading.TIMEOUT_MAX / 2)


class EngineHost:
    """Load an engine once and run requests from many sessions, finals first.

    isolation="thread" has the lowest cost, but a hung call cannot be stopped: new work fails with
    "engine-stalled" until it returns. isolation="process" kills a hung or crashed child and starts a new
    one. It needs a factory that pickle accepts, and a guarded main module.
    `timeout_s` is the limit of one request, not of the load.
    """

    def __init__(
        self,
        factory: EngineFactory,
        *,
        isolation: Literal["thread", "process"] = "thread",
        timeout_s: float = 30,
        max_queue: int = 64,
        warmup: bool = True,
        max_restarts: int = 3,
    ) -> None:
        if not callable(factory):
            raise ValueError("Expected factory to be callable")
        if isolation not in ("thread", "process"):
            raise ValueError("Expected isolation to be thread or process")
        if not 0 < timeout_s <= 3600:
            raise ValueError("Expected timeout_s to be above 0 and at most 3600")
        if type(max_queue) is not int or max_queue < 1:
            raise ValueError("Expected max_queue to be a positive integer")
        if type(max_restarts) is not int or max_restarts < 0:
            raise ValueError("Expected max_restarts to be 0 or a positive integer")
        self._factory, self._isolation, self._warmup = factory, isolation, warmup
        self._timeout, self._max_queue, self._max_restarts = timeout_s, max_queue, max_restarts
        self._lock = threading.Lock()
        self._work = threading.Condition(self._lock)
        self._state = "new"  # new, loading, ready, stalled, failed, closed
        self._loaded: Loaded | None = None
        self._waiting: list[Callable[[Loaded], None]] = []
        self._finals: deque[_Job] = deque()
        self._partials: deque[_Job] = deque()
        self._running: _Job | None = None
        self._active: OrderedDict[_StreamKey, object] = OrderedDict()
        self._discard: set[_StreamKey] = set()
        self._last = 0
        self._exhausted = False
        self._worker: _ThreadWorker | _ProcessWorker | None = None
        self._thread: threading.Thread | None = None
        self._restarts: deque[float] = deque()
        self._counts = dict.fromkeys(  # fmt: skip
            (
                "finals", "partials", "failed", "timeouts", "restarts", "late", "replaced", "preempted",
                "withdrawn", "callback_errors",
            ),
            0,
        )
        self._busy = self._load_time = 0.0

    def start(self, done: Callable[[Loaded], None]) -> None:
        """Load the engine once. Later callers share the result; after a failed load this tries again.

        `done` runs on the dispatcher thread, or at once when the answer is known.
        """
        with self._lock:
            if self._state in ("new", "loading") or (
                self._state == "failed" and (not self._exhausted or self._restarts_left())
            ):
                self._waiting.append(done)
                if self._state != "loading":
                    self._begin()
                return
            answer = self._loaded
        assert answer is not None
        done(answer)

    def submit(
        self, request: RecognitionRequest, *, owner: object, done: Callable[[Result], None],
        on_timing: _Timing | None = None,
    ) -> int:
        """Queue one request. `done` runs once, on a thread of the host or of another caller, and never for a
        job that was withdrawn or replaced. For jobs that run, on_timing receives the queue and worker
        durations in seconds before done runs.

        Finals go first, then first come, first served. A new partial replaces the queued partial of the
        same owner, and never a final. The host sets request.cancelled itself. Raises EngineError when it
        cannot take the job: "engine-stalled" with the detail "queue-full" is the bound of the queue.
        """
        evicted = None
        with self._lock:
            if self._state == "new":
                self._begin()
            if self._state in ("closed", "failed"):
                assert isinstance(self._loaded, EngineError)
                raise self._loaded.with_traceback(None)  # Else each raise adds its frames to the last one.
            if self._state == "stalled":
                raise EngineError("engine-stalled", "The last call still runs")
            if not request.final:
                self._drop((self._partials,), lambda job: job.owner is owner, "replaced")
            if len(self._finals) + len(self._partials) >= self._max_queue:
                if not request.final or not self._partials:
                    raise EngineError("engine-stalled", QUEUE_FULL)
                evicted = self._partials.pop()
                self._forget(evicted.owner, evicted.request.start_sample)
                self._counts["preempted"] += 1
            self._last += 1
            job = _Job(self._last, request, owner, done, on_timing)
            (self._finals if request.final else self._partials).append(job)
            running, worker = self._running, self._worker
            preempt = request.final and running is not None and not running.request.final
            if preempt:
                running.stop.preempted = True
            self._work.notify()
        if preempt:
            worker.withdraw(running)
        if evicted is not None:
            self._answer(evicted.done, EngineError("engine-failed", "preempted"))
        return job.id

    def withdraw(self, job: int) -> None:
        """Drop a job: `done` is not called, unless its answer is already on the way.

        An engine that polls request.cancelled stops early.
        """
        worker = None
        with self._lock:
            running = self._running
            if running is not None and running.id == job:
                if not running.stop.withdrawn:
                    running.stop.withdrawn = True
                    self._counts["withdrawn"] += 1
                    worker = self._worker
            else:
                self._drop((self._finals, self._partials), lambda queued: queued.id == job, "withdrawn")
        if worker is not None:
            worker.withdraw(running)

    def _release_owner(self, owner: object) -> None:
        """An ending session may have an idle partial, with no job left to withdraw."""
        with self._lock:
            self._forget(owner)

    def stats(self) -> dict[str, int | float | str]:
        with self._lock:
            loaded = self._loaded
            return {
                "state": self._state,
                "engine": loaded.name if isinstance(loaded, EngineInfo) else "",
                "isolation": self._isolation,
                "queued": len(self._finals) + len(self._partials),
                **self._counts,
                "busy_s": round(self._busy, 3),
                "load_s": round(self._load_time, 3),
            }

    def close(self, timeout: float = 5) -> None:
        """End the worker. Every open job fails with "engine-unavailable".

        A load or call that does not end in `timeout` seconds is killed in process mode. In thread mode its
        daemon thread stays until the call returns.
        """
        timeout = check_timeout(timeout)
        with self._lock:
            if self._state != "closed":
                self._state = "closed"
                self._loaded = EngineError("engine-unavailable", "closed", "Create a new EngineHost")
            running, worker, thread = self._running, self._worker, self._thread
            if running is not None:
                running.stop.preempted = True
            self._work.notify()
        if running is not None:
            worker.withdraw(running)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                with self._lock:
                    worker = self._worker  # It can have started after this close began.
                if worker is not None:
                    worker.abort()
                thread.join(1)

    # Under the lock

    def _begin(self) -> None:
        self._state, self._exhausted = "loading", False
        if self._thread is None:
            self._thread = threading.Thread(target=self._dispatch, name="local-voice-host", daemon=True)
            self._thread.start()
        self._work.notify()

    def _forget(self, owner: object, start: int | None = None) -> None:
        for key, current in self._active.items():
            if current is owner and (start is None or key[1] == start):
                self._discard.add(key)
                self._work.notify()

    def _stream(self, job: _Job) -> None:
        job.key = None  # A job requeued after worker death has no decoder in the replacement.
        if not isinstance(self._loaded, EngineInfo) or not self._loaded.streaming:
            return
        # Use the first job's unique serial, never id(owner): Python can reuse an address.
        serial = next((key[0] for key, owner in self._active.items() if owner is job.owner), job.id)
        key = serial, job.request.start_sample
        if job.request.final:
            if key in self._active:
                job.key = key
                del self._active[key]
            return
        job.key = key
        self._active[key] = job.owner
        self._active.move_to_end(key)
        if len(self._active) > MAX_DECODERS:
            oldest, _ = self._active.popitem(last=False)
            self._discard.add(oldest)

    def _drop(self, queues: tuple[deque[_Job], ...], match: Callable[[_Job], bool], count: str) -> None:
        for queue in queues:
            for job in [job for job in queue if match(job)]:
                queue.remove(job)
                if count == "withdrawn":
                    self._forget(job.owner, job.request.start_sample)
                self._counts[count] += 1

    def _drain(self) -> list[_Job]:
        jobs = [*self._finals, *self._partials]
        self._finals.clear()
        self._partials.clear()
        self._counts["failed"] += len(jobs)
        return jobs

    def _restarts_left(self) -> bool:
        while self._restarts and monotonic() - self._restarts[0] > RESTART_WINDOW_S:
            self._restarts.popleft()
        return len(self._restarts) < self._max_restarts

    # On the dispatcher thread, without the lock

    def _answer(self, done: Callable[[Any], None], value: Any) -> None:
        try:
            done(value)
        except Exception:  # One broken callback must not stop the other sessions.
            with self._lock:
                self._counts["callback_errors"] += 1

    def _dispatch(self) -> None:
        while True:
            job = None
            with self._lock:
                while self._state not in ("loading", "closed"):
                    if self._state == "ready" and (self._discard or self._finals or self._partials):
                        for key in self._discard:
                            self._active.pop(key, None)
                        if self._finals or self._partials:
                            job = (self._finals or self._partials).popleft()
                            self._running = job
                            self._stream(job)
                        break
                    self._work.wait()
                if self._state == "closed":
                    self._active.clear()
                    break
                discard, self._discard = self._discard, set()
            for key in discard:
                self._worker.discard(key)
            if job is None:
                if not discard:
                    self._load()
            elif self._worker.alive():
                self._run_job(job)
            else:  # Killed between two requests, for example by the system.
                with self._lock:
                    self._running = None
                    if not job.stop.withdrawn:
                        (self._finals if job.request.final else self._partials).appendleft(job)
                self._restart()
        with self._lock:
            jobs, waiting, closed = self._drain(), self._waiting, self._loaded
            self._waiting = []
        for done in (*waiting, *(job.done for job in jobs)):
            self._answer(done, closed)
        if self._worker is not None:
            self._worker.close(5)

    def _load(self) -> None:
        begin = monotonic()
        try:
            kind = _ProcessWorker if self._isolation == "process" else _ThreadWorker
            worker = kind(self._factory, self._warmup)
        except Exception as error:
            hint = "Use a factory that pickle accepts: a module-level function or functools.partial of one"
            worker, loaded = None, EngineError("engine-unavailable", type(error).__name__, hint)
        else:
            with self._lock:
                closed = self._state == "closed"
                self._worker = None if closed else worker
            if closed:  # Closed while the worker started: do not wait for a model that nobody wants.
                worker.kill()
                return
            loaded = worker.load()
        failed = isinstance(loaded, EngineError)
        if failed and worker is not None:
            worker.kill()
        with self._lock:
            self._load_time = monotonic() - begin
            if failed:
                self._worker = None
            if self._state == "closed":
                return  # The dispatcher answers everyone.
            self._loaded, self._state = loaded, "failed" if failed else "ready"
            waiting, self._waiting = self._waiting, []
            jobs = self._drain() if failed else []
        for done in (*waiting, *(job.done for job in jobs)):
            self._answer(done, loaded)

    def _run_job(self, job: _Job) -> None:
        begin = monotonic()
        stopped = None
        try:
            result = self._worker.run(job, self._timeout)
            if not isinstance(result, (Recognition, EngineError)):
                result = EngineError("engine-failed", "invalid-result")
        except (_Timeout, _Died) as error:
            stopped = type(error)  # The exception itself would hold this frame, and with it the audio.
            result = (
                EngineError("engine-timeout", f"No result after {self._timeout:g} s")
                if stopped is _Timeout
                else EngineError("engine-failed", "process-died")
            )
        stalled = stopped is _Timeout and self._isolation == "thread"
        jobs: list[_Job] = []
        with self._lock:
            self._running = None
            elapsed = monotonic() - begin
            self._busy += elapsed
            if job.key is not None and (job.stop() or isinstance(result, EngineError)):
                self._discard.add(job.key)
            self._counts["finals" if job.request.final else "partials"] += 1
            self._counts["timeouts"] += stopped is _Timeout
            if job.stop.withdrawn:
                self._counts["late"] += 1
            elif job.stop.preempted and stopped is None:
                # The engine may have stopped early, so its text can be cut.
                result = self._loaded if self._state == "closed" else EngineError("engine-failed", "preempted")
            self._counts["failed"] += not job.stop.withdrawn and isinstance(result, EngineError)
            if stalled:
                job.stop.preempted = True
                if self._state != "closed":
                    self._state = "stalled"
                    jobs = self._drain()
        if not job.stop.withdrawn:
            if job.on_timing is not None:
                try:
                    job.on_timing(begin - job.queued, elapsed)
                except Exception:
                    with self._lock:
                        self._counts["callback_errors"] += 1
            self._answer(job.done, result)
        for waiting in jobs:
            self._answer(waiting.done, EngineError("engine-stalled", "The last call still runs"))
        if stalled:
            self._worker.wait_stalled()
            with self._lock:
                self._counts["late"] += 1
                if self._state == "stalled":
                    self._state = "ready"
        elif stopped is not None:
            self._restart()

    def _restart(self) -> None:
        worker, self._worker = self._worker, None
        worker.kill()
        with self._lock:
            self._active.clear()
            self._discard.clear()
            if self._state == "closed":
                return
            if self._restarts_left():
                self._restarts.append(monotonic())
                self._counts["restarts"] += 1
                self._state = "loading"
                return
            self._state, self._exhausted = "failed", True
            self._loaded = EngineError(
                "engine-unavailable",
                "restart-limit",
                f"The engine process died {self._max_restarts + 1} times. Choose another engine or wait 10 minutes",
            )
            jobs, loaded = self._drain(), self._loaded
        for job in jobs:
            self._answer(job.done, loaded)
