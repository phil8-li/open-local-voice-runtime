"""Command-line interface for local_voice_runtime (`local-voice-live` / `python -m local_voice_runtime`)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import replace
from functools import partial
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
from queue import SimpleQueue
import shlex
import signal
import sys
import threading
from time import monotonic
from typing import Any, BinaryIO, TextIO, TypeVar

from local_voice import InvalidAudioError

from .audio import PcmNormalizer
from .contracts import (
    Commit,
    EngineError,
    Event,
    LiveOptions,
    Problem,
    SAMPLE_RATE,
    WireEncoder,
    join_transcript,
    to_wire,
)
from .files import SKIPPABLE, _transcribe
from .journal import Journal, JournalError, Spool

EXIT_OK = 0
EXIT_BAD_INPUT = 2
EXIT_INCOMPLETE = 3
EXIT_INTERRUPTED = 130  # What a shell reports for a program that Ctrl+C ended.
_VAD_KINDS = {"SileroVad": "neural (SileroVad)", "EnergyVad": "loudness only (EnergyVad)"}
_T = TypeVar("_T")
_SAMPLE_WIDTHS: dict[str, int] = {"s16": 2, "s24": 3, "s32": 4, "f32": 4}


def _write_text(stream: TextIO, text: str) -> None:
    """Write UTF-8 text without raising UnicodeEncodeError on narrow console encodings."""
    try:
        stream.write(text)
    except UnicodeEncodeError:
        buf = getattr(stream, "buffer", None)
        if buf is not None:
            stream.flush()
            buf.write(text.encode("utf-8"))
            buf.flush()
        else:
            stream.write(text.encode("ascii", "backslashreplace").decode("ascii"))


def _notice(err: TextIO, text: str) -> None:
    """Say something that must not end the work, also when nobody reads the messages."""
    try:
        descriptor = err.fileno()
    except (AttributeError, OSError, ValueError):  # None without a standard error, or a stream in memory.
        descriptor = None
    try:
        if descriptor is not None:  # A stream keeps a line that failed, and the start of the engine process writes it again.
            os.write(descriptor, text.encode())
        elif err is not None:
            err.write(text)
    except (OSError, ValueError):
        pass


def _fix(hint: str) -> str:
    """The hint of select_engine, with the option of this command in place of its argument."""
    return hint.replace("increase memory_mb to at least", "add --memory-mb").replace("memory_mb", "--memory-mb")


def _report_gaps(commits: Iterable[Commit], *, err: TextIO) -> None:
    for commit in commits:
        if commit.kind == "gap":
            start_ts = _format_timestamp(commit.start_sample, sep=".")
            end_ts = _format_timestamp(commit.end_sample, sep=".")
            reason = commit.reason or "unknown"
            err.write(
                f"gap: missing audio {start_ts}..{end_ts} "
                f"(samples {commit.start_sample}..{commit.end_sample}, reason={reason})\n"
            )


def _format_timestamp(sample: int, *, sep: str) -> str:
    ms_total = (sample * 1000) // SAMPLE_RATE
    ms = ms_total % 1000
    s_total = ms_total // 1000
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _format_srt(commits: Iterable[Commit]) -> str:
    blocks: list[str] = []
    cue = 0
    for commit in commits:
        if commit.kind != "speech" or not commit.text.strip():
            continue
        cue += 1
        start = _format_timestamp(commit.start_sample, sep=",")
        end = _format_timestamp(commit.end_sample, sep=",")
        blocks.append(f"{cue}\n{start} --> {end}\n{commit.text.strip()}\n")
    return "\n".join(blocks)


def _format_vtt(commits: Iterable[Commit]) -> str:
    blocks: list[str] = ["WEBVTT\n"]
    for commit in commits:
        if commit.kind != "speech" or not commit.text.strip():
            continue
        start = _format_timestamp(commit.start_sample, sep=".")
        end = _format_timestamp(commit.end_sample, sep=".")
        blocks.append(f"{start} --> {end}\n{commit.text.strip()}\n")
    return "\n".join(blocks)


def _default_file_recording_id(file_path: str) -> str:
    path = Path(file_path).resolve()
    digest = hashlib.sha256()
    digest.update(str(path).encode("utf-8"))
    digest.update(b"\x00")
    with open(path, "rb") as fp:
        size = fp.seek(0, 2)
        digest.update(str(size).encode("ascii"))
        digest.update(b"\x00")
        block = 65536
        if size <= block * 3:
            fp.seek(0)
            digest.update(fp.read())
        else:
            fp.seek(0)
            digest.update(fp.read(block))
            fp.seek(size // 2 - block // 2)
            digest.update(fp.read(block))
            fp.seek(size - block)
            digest.update(fp.read(block))
    return "file:" + digest.hexdigest()[:24]


def _continue_transcribe_command(args: argparse.Namespace) -> str:
    parts = ["local-voice-live", "transcribe", args.file]
    if args.engine != "auto":
        parts.extend(["--engine", args.engine])
    if args.model is not None:
        parts.extend(["--model", args.model])
    if args.language is not None:
        parts.extend(["--language", args.language])
    for phrase in args.phrase:
        parts.extend(["--phrase", phrase])
    if args.memory_mb is not None:
        parts.extend(["--memory-mb", str(args.memory_mb)])
    journal_dir = args.journal if args.journal is not None else "JOURNAL_DIR"
    parts.extend(["--journal", journal_dir])
    if args.recording_id is not None:
        parts.extend(["--recording-id", args.recording_id])
    if args.repair:
        parts.append("--repair")
    if args.format != "text":
        parts.extend(["--format", args.format])
    if args.review_terms is not None:
        parts.extend(["--review-terms", args.review_terms])
    if args.on_engine_error != "stop":
        parts.extend(["--on-engine-error", args.on_engine_error])
    return " ".join(shlex.quote(p) for p in parts)


def _continue_stream_command(args: argparse.Namespace) -> str:
    parts = ["local-voice-live", "stream"]
    if args.rate != SAMPLE_RATE:
        parts.extend(["--rate", str(args.rate)])
    if args.channels != 1:
        parts.extend(["--channels", str(args.channels)])
    if args.sample_format != "s16":
        parts.extend(["--sample-format", args.sample_format])
    if args.engine != "auto":
        parts.extend(["--engine", args.engine])
    if args.model is not None:
        parts.extend(["--model", args.model])
    if args.language is not None:
        parts.extend(["--language", args.language])
    for phrase in args.phrase:
        parts.extend(["--phrase", phrase])
    if args.memory_mb is not None:
        parts.extend(["--memory-mb", str(args.memory_mb)])
    journal_dir = args.journal if args.journal is not None else "JOURNAL_DIR"
    parts.extend(["--journal", journal_dir])
    if args.recording_id != "stream":
        parts.extend(["--recording-id", args.recording_id])
    if args.spool:
        parts.append("--spool")
    if args.review_terms is not None:
        parts.extend(["--review-terms", args.review_terms])
    if args.on_engine_error != "stop":
        parts.extend(["--on-engine-error", args.on_engine_error])
    return " ".join(shlex.quote(p) for p in parts)


def _load_review(args: argparse.Namespace) -> Callable[[Commit], dict[str, object]] | None:
    """What --review-terms shows for one commit, or None without it. The commit keeps the recognized text."""
    if args.review_terms is None:
        return None
    from . import review

    reviewer = review.glossary_reviewer(review.load_review_terms(args.review_terms))
    keys = ("start", "end", "before", "after", "kind")

    def show(commit: Commit) -> dict[str, object]:
        state, _, outcome = review._judge(review.ReviewRequest(commit.text), reviewer, reviewer.pairs)
        return {
            "segmentIndex": commit.index,
            "state": state,
            "displayText": outcome.text,
            "edits": [{key: getattr(edit, key) for key in keys} for edit in outcome.edits],
            "rejected": len(outcome.rejected),
        }

    return show


class _Interrupt:
    """Ctrl+C for a command with a session. Press number `limit` stops at once, and `stopped` tells the earlier ones.

    The handler does not raise in the middle of a call: the exception can come between two steps of a lock. The lock
    then stays closed, and the end of the session waits for it forever. So `call` runs the call in another thread.
    """

    def __init__(self, limit: int) -> None:
        self._limit, self._presses, self._asked, self._reading = limit, 0, 0.0, False
        self._previous: Any = None
        self._thread: threading.Thread | None = None
        self._todo: SimpleQueue[Callable[[], Any] | None] = SimpleQueue()
        self._answer: tuple[Any, BaseException | None] = (None, None)
        self._answered = threading.Event()

    @property
    def stopped(self) -> bool:
        return self._presses > 0

    def __enter__(self) -> _Interrupt:
        if threading.current_thread() is threading.main_thread():  # Only this thread can set a handler.
            self._previous = signal.signal(signal.SIGINT, self._handle)
        return self

    def __exit__(self, *_: object) -> None:
        self._todo.put(None)
        if self._previous is not None:
            signal.signal(signal.SIGINT, self._previous)

    def _handle(self, *_: object) -> None:
        self._presses += 1
        if self._presses == self._limit:
            self._asked = monotonic()
        elif self._presses > self._limit and monotonic() - self._asked > 1:
            os._exit(EXIT_INTERRUPTED)  # The end itself waits for something. A journal survives this.
        if self._reading:  # Python repeats a read that a signal interrupted, unless the handler raises.
            raise KeyboardInterrupt

    def read(self, read_chunk: Any, size: int) -> bytes:
        """No bytes means the end, by the source or by Ctrl+C."""
        data = b""
        try:
            self._reading = True
            if not self._presses:
                data = read_chunk(size)
            self._reading = False
        except KeyboardInterrupt:
            self._reading = False
        return data

    def call(self, work: Callable[..., _T], *args: Any, **options: Any) -> _T:
        """The result of `work`. Raises KeyboardInterrupt here, in the thread that waits, when Ctrl+C stops at once."""
        self._check()
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="local-voice-calls", daemon=True)
            self._thread.start()
        self._todo.put(partial(work, *args, **options))
        # An event and not a queue: before Python 3.13, SimpleQueue.get(timeout) waits forever when a signal comes near its end.
        while not self._answered.wait(0.05):
            self._check()
        self._answered.clear()
        result, error = self._answer
        if error is not None:
            raise error
        return result

    def _run(self) -> None:
        for work in iter(self._todo.get, None):
            try:
                self._answer = (work(), None)
            except BaseException as error:
                self._answer = (None, error)
            self._answered.set()

    def _check(self) -> None:
        if self._presses >= self._limit:
            raise KeyboardInterrupt


_LIVE_SOURCE = "If the recorder went on, add --start-sample with its position, so that the missing audio becomes a gap."


def _report_interrupt(command: str, args: argparse.Namespace, *, err: TextIO) -> int:
    err.write("Stopped before the end.\n")
    if args.journal is not None:
        err.write(f"Continue: {command}\n")
        if args.command == "stream":
            err.write(f"{_LIVE_SOURCE}\n")
    return EXIT_INTERRUPTED


def _cmd_doctor(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    from . import engines

    statuses = engines.probe_engines()
    vad_name = "unavailable"
    try:
        from . import vad

        vad_name = type(vad.select_vad("auto")).__name__
    except Exception:
        vad_name = "unavailable"

    has_numpy = importlib.util.find_spec("numpy") is not None
    payload = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "numpy": has_numpy,
        "vad": vad_name,
        "engines": [
            {
                "name": s.name,
                "available": s.available,
                "model": s.model,
                "memoryMb": s.memory_mb,
                "reason": s.reason,
                "install": s.install,
                "info": (
                    {
                        "name": s.info.name,
                        "wordTimes": s.info.word_times,
                        "phrases": s.info.phrases,
                        "languages": list(s.info.languages)
                        if s.info.languages is not None
                        else None,
                        "maxSeconds": s.info.max_seconds,
                    }
                    if s.info is not None
                    else None
                ),
            }
            for s in statuses
        ],
    }

    if args.json:
        _write_text(out, json.dumps(payload, ensure_ascii=False) + "\n")
        return EXIT_OK

    _write_text(
        out,
        f"Python {payload['python']} ({payload['machine']}), numpy: {'yes' if has_numpy else 'no'}\n"
        f"Speech detector: {_VAD_KINDS.get(vad_name, vad_name)}\n",
    )
    for s in statuses:
        state = "available" if s.available else "unavailable"
        model = f" model={s.model}" if s.model else ""
        mem = f" mem={s.memory_mb}MB" if s.memory_mb is not None else ""
        line = f"  {s.name}: {state}{model}{mem}"
        if s.reason:
            line += f" ({s.reason})"
        _write_text(out, line + "\n")
        if not s.available and s.install:
            _write_text(out, f"    Fix: {_fix(s.install)}\n")
    return EXIT_OK


def _cmd_transcribe(args: argparse.Namespace, *, out: TextIO, err: TextIO, interrupt: _Interrupt) -> int:
    from . import engines

    try:
        review = _load_review(args)
    except ValueError:
        err.write("invalid-options: review terms\n")
        return EXIT_BAD_INPUT
    try:
        factory = engines.select_engine(
            args.engine,
            model=args.model,
            language=args.language,
            phrases=bool(args.phrase),
            memory_mb=args.memory_mb,
        )
        options = LiveOptions(
            language=args.language, phrases=tuple(args.phrase), partials=False, speculate_ms=0
        )
    except EngineError as error:
        err.write(f"{error.code}: {error.detail}\n")
        if error.hint:
            err.write(f"Fix: {_fix(error.hint)}\n")
        return EXIT_BAD_INPUT
    except ValueError as error:
        err.write(f"invalid-options: {error}\n")
        return EXIT_BAD_INPUT

    store: Journal | None = None
    all_commits: list[Commit] = []
    recording_id = args.recording_id

    try:
        if recording_id is None:
            recording_id = _default_file_recording_id(args.file)
        if args.journal is not None:
            store = Journal.open(args.journal, recording_id)
            all_commits.extend(store.commits())

        if store is not None and store.stored.ended:
            end_rec = store._end
            if end_rec is None:
                raise JournalError("journal-corrupt", "missing end record", offset=0)
            end_state = end_rec.state
            end_sample = end_rec.end_sample
            full_text = join_transcript(
                c.text for c in all_commits if c.kind == "speech" and c.text
            )
            gaps = sum(1 for c in all_commits if c.kind == "gap")
            _report_gaps(all_commits, err=err)
            if args.format == "json" or end_state == "completed":
                _write_transcribe_output(
                    args.format,
                    out=out,
                    commits=all_commits,
                    recording_id=recording_id,
                    state=end_state,
                    end_sample=end_sample,
                    confirmed_sample=store.stored.confirmed_sample,
                    gaps=gaps,
                    text=full_text,
                    problem=None,
                    review=review,
                )
            if end_state != "completed":
                err.write(
                    f"Stored recording ended incomplete (state={end_state}, "
                    f"confirmed_sample={store.stored.confirmed_sample}, "
                    f"end_sample={end_sample}). Pass a new --recording-id to transcribe again.\n"
                )
                return EXIT_INCOMPLETE
            return EXIT_OK

        def _on_event(event: Event) -> None:
            if isinstance(event, Commit):
                all_commits.append(event)

        report = _transcribe(
            args.file,
            factory,
            options=options,
            store=store,
            on_event=_on_event,
            repair=args.repair,
            on_engine_error=args.on_engine_error,
            call=interrupt.call,
        )
    except KeyboardInterrupt:
        return _report_interrupt(_continue_transcribe_command(args), args, err=err)
    except JournalError as error:
        err.write(f"{error.code}: offset={error.offset}\n")
        return EXIT_BAD_INPUT
    except (FileNotFoundError, IsADirectoryError):
        err.write("invalid-audio: file not found or not readable\n")
        return EXIT_BAD_INPUT
    except (InvalidAudioError, ValueError) as error:
        err.write(f"invalid-audio: {type(error).__name__}: {error}\n")
        return EXIT_BAD_INPUT
    except OSError as error:
        err.write(f"io-error: {type(error).__name__}\n")
        return EXIT_BAD_INPUT
    finally:
        if store is not None:
            store.close()

    _report_gaps(all_commits, err=err)
    full_text = (
        join_transcript(c.text for c in all_commits if c.kind == "speech" and c.text)
        or report.text
    )
    if args.format == "json" or report.state == "completed":
        _write_transcribe_output(
            args.format,
            out=out,
            commits=all_commits,
            recording_id=recording_id,
            state=report.state,
            end_sample=report.end_sample,
            confirmed_sample=report.confirmed_sample,
            gaps=report.gaps,
            text=full_text,
            problem=report.problem,
            review=review,
        )

    if report.state == "completed":
        return EXIT_OK

    if report.problem is not None and report.problem.code == "engine-unavailable":
        err.write(f"{report.problem.code}: {report.problem.detail}\n")
        if report.problem.hint:
            err.write(f"Fix: {_fix(report.problem.hint)}\n")
        return EXIT_BAD_INPUT

    reason = report.problem.code if report.problem is not None else report.state
    err.write(
        f"Incomplete transcription (state={report.state}, reason={reason}, "
        f"confirmed_sample={report.confirmed_sample}).\n"
    )
    if args.journal is not None:
        err.write(f"Continue: {_continue_transcribe_command(args)}\n")
    else:
        err.write(
            "Progress was not saved because --journal was not set. "
            f"Re-run from start with a journal: {_continue_transcribe_command(args)}\n"
        )
    return EXIT_INCOMPLETE


def _write_transcribe_output(
    fmt: str,
    *,
    out: TextIO,
    commits: list[Commit],
    recording_id: str,
    state: str,
    end_sample: int,
    confirmed_sample: int,
    gaps: int,
    text: str,
    problem: Problem | None,
    review: Callable[[Commit], dict[str, object]] | None = None,
) -> None:
    reviews = [] if review is None else [review(commit) for commit in commits if commit.kind == "speech"]
    if reviews and fmt != "json":  # Copies for the reader. The journal has the recognized text.
        shown = {item["segmentIndex"]: str(item["displayText"]) for item in reviews}
        commits = [replace(commit, text=shown.get(commit.index, commit.text)) for commit in commits]
        text = join_transcript(commit.text for commit in commits if commit.kind == "speech" and commit.text)
    if fmt == "text":
        _write_text(out, text + ("\n" if text else ""))
    elif fmt == "srt":
        _write_text(out, _format_srt(commits))
    elif fmt == "vtt":
        _write_text(out, _format_vtt(commits))
    else:
        payload: dict[str, object] = {
            "state": state,
            "endSample": end_sample,
            "confirmedSample": confirmed_sample,
            "commits": len(commits),
            "gaps": gaps,
            "text": text,
            "segments": [to_wire(c, recording_id) for c in commits],
        }
        if problem is not None:
            payload["problem"] = to_wire(problem, recording_id)
        if review is not None:
            payload["review"] = reviews
        _write_text(out, json.dumps(payload, ensure_ascii=False) + "\n")


def _cmd_stream(
    args: argparse.Namespace,
    *,
    stdin: BinaryIO,
    out: TextIO,
    err: TextIO,
    interrupt: _Interrupt,
) -> int:
    from . import engines, host, live

    # Validate normalizer arguments before loading any engine or opening a journal.
    try:
        PcmNormalizer(args.rate, args.channels, args.sample_format, start_sample=args.start_sample or 0)
    except (InvalidAudioError, ValueError) as error:
        err.write(f"invalid-audio: {error}\n")
        return EXIT_BAD_INPUT
    if args.spool and args.journal is None:
        err.write("invalid-options: --spool stores its audio in the folder of --journal, so it needs that option\n")
        return EXIT_BAD_INPUT
    try:
        review = _load_review(args)
    except ValueError:
        err.write("invalid-options: review terms\n")
        return EXIT_BAD_INPUT

    try:
        factory = engines.select_engine(
            args.engine,
            model=args.model,
            language=args.language,
            phrases=bool(args.phrase),
            memory_mb=args.memory_mb,
        )
        options = LiveOptions(language=args.language, phrases=tuple(args.phrase))
    except EngineError as error:
        err.write(f"{error.code}: {error.detail}\n")
        if error.hint:
            err.write(f"Fix: {_fix(error.hint)}\n")
        return EXIT_BAD_INPUT
    except ValueError as error:
        err.write(f"invalid-options: {error}\n")
        return EXIT_BAD_INPUT

    recording_id = args.recording_id
    store: Journal | None = None
    spool: Spool | None = None
    engine_host: Any = None
    emit_lock = threading.Lock()  # Two threads write: this one for `input`, the session for its events.
    # With a journal, a receiver may have heard an earlier process of this recording.
    encoder = WireEncoder(recording_id, continued=args.journal is not None)

    def _write_lines(lines: list[dict[str, object]]) -> None:
        for line in lines:
            _write_text(out, json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
            out.flush()

    def _lines(event: Event) -> list[dict[str, object]]:
        lines = encoder.encode(event)
        if review is not None and isinstance(event, Commit) and event.kind == "speech":
            lines.append({"type": "review", "recordingId": recording_id, **review(event)})
        return lines

    try:
        if args.journal is not None:
            store = Journal.open(args.journal, recording_id)
            if store.stored.ended:
                end_rec = store._end
                end_state = end_rec.state if end_rec is not None else "unknown"
                err.write(
                    f"journal-ended: recording already ended (state={end_state}); "
                    "pass a new --recording-id to start a new stream\n"
                )
                return EXIT_BAD_INPUT
            for stored_commit in store.commits():
                _write_lines(_lines(stored_commit))
            if args.spool:
                spool = Spool(args.journal, recording_id)
        stop_requested, started = threading.Event(), threading.Event()

        def _on_event(event: Event) -> None:
            with emit_lock:
                _write_lines(_lines(event))
            if not isinstance(event, Problem):
                return
            if args.on_engine_error == "gap" and event.recoverable and event.code in SKIPPABLE:
                started.wait()  # Audio from the spool can fail before the constructor below has returned.
                session.resume(skip_utterance=True)
            elif not event.recoverable:
                stop_requested.set()

        def _feed(chunk: Any) -> bool:
            if not session.feed(chunk.pcm, start_sample=chunk.start_sample, timeout=None):
                return False
            with emit_lock:  # Only now: the lines never promise audio that the session refused.
                _write_lines(encoder.input(chunk.start_sample + len(chunk.pcm) // 2))
            return True

        frame_bytes = args.channels * _SAMPLE_WIDTHS[args.sample_format]
        read_chunk = getattr(stdin, "read1", stdin.read)
        carry = b""

        engine_host = host.EngineHost(factory, isolation="process")
        with live.LiveSession(
            engine_host,
            options=options,
            recording_id=recording_id,
            on_event=_on_event,
            store=store,
            spool=spool,
        ) as session:
            started.set()
            start_sample = session.next_sample if args.start_sample is None else args.start_sample
            if start_sample > session.next_sample:
                session.skip(start_sample - session.next_sample, "discontinuity")
            with emit_lock:
                _write_lines(encoder.input(session.next_sample))
            if store is not None and store._reopened and args.start_sample is None:
                # A killed run could not say this, and a loss without a gap looks like a complete recording.
                _notice(err, f"The input goes on at sample {session.next_sample} (16 kHz). {_LIVE_SOURCE}\n")
            normalizer = PcmNormalizer(args.rate, args.channels, args.sample_format, start_sample=start_sample)
            refused = False
            while not stop_requested.is_set():
                raw = interrupt.read(read_chunk, 4096)
                if not raw:
                    break
                if carry:
                    raw = carry + raw
                    carry = b""
                rem = len(raw) % frame_bytes
                if rem:
                    carry = raw[-rem:]
                    raw = raw[:-rem]
                if not raw:
                    continue
                if not all(interrupt.call(_feed, chunk) for chunk in normalizer.push(raw)):
                    refused = True
                    stop_requested.set()
            if interrupt.stopped:
                _notice(err, "Stopped. Writing the rest of the text; press Ctrl+C again to drop it.\n")
            if carry:
                _notice(err, f"warning: dropped {len(carry)} trailing incomplete PCM byte(s) at end of stream\n")
            if not stop_requested.is_set():
                refused = not all(interrupt.call(_feed, chunk) for chunk in normalizer.flush())
            if refused and spool is not None and session.stats()["state"] in ("loading", "recording"):
                # The spool is full or broken. A completed end would hide the audio that it refused.
                session._abandon("failed", False)
            report = interrupt.call(session.finish)
    except KeyboardInterrupt:
        return _report_interrupt(_continue_stream_command(args), args, err=err)
    except JournalError as error:
        err.write(f"{error.code}: offset={error.offset}\n")
        return EXIT_BAD_INPUT
    except (FileNotFoundError, IsADirectoryError):
        err.write("invalid-audio: file not found or not readable\n")
        return EXIT_BAD_INPUT
    except (InvalidAudioError, ValueError) as error:
        err.write(f"invalid-audio: {error}\n")
        return EXIT_BAD_INPUT
    except OSError as error:
        err.write(f"io-error: {type(error).__name__}\n")
        return EXIT_BAD_INPUT
    finally:
        if engine_host is not None:
            try:
                interrupt.call(engine_host.close)
            except KeyboardInterrupt:
                engine_host.close(0)  # Nobody needs the answer that it waits for.
        if spool is not None:
            spool.close()
        if store is not None:
            store.close()

    if report.state == "completed":
        return EXIT_OK

    if report.problem is not None and report.problem.code == "engine-unavailable":
        err.write(f"{report.problem.code}: {report.problem.detail}\n")
        if report.problem.hint:
            err.write(f"Fix: {_fix(report.problem.hint)}\n")
        return EXIT_BAD_INPUT

    reason = report.problem.code if report.problem is not None else report.state
    err.write(
        f"Incomplete stream (state={report.state}, reason={reason}, "
        f"confirmed_sample={report.confirmed_sample}).\n"
    )
    if args.journal is not None:
        err.write(f"Continue: {_continue_stream_command(args)}\n{_LIVE_SOURCE}\n")
    else:
        err.write(
            "Progress was not saved because --journal was not set. "
            f"Re-run from start with a journal: {_continue_stream_command(args)}\n"
        )
    return EXIT_INCOMPLETE


def _add_engine_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--engine", default="auto", help="Engine name or auto")
    parser.add_argument("--model", default=None, help="Local model name or directory")
    parser.add_argument("--language", default=None, help="Language code, e.g. en or zh")
    parser.add_argument(
        "--phrase",
        action="append",
        default=[],
        help="Domain phrase hint (repeatable)",
    )
    parser.add_argument(
        "--memory-mb",
        type=int,
        default=None,
        help="Largest model to load, in MB (default: a quarter of the memory)",
    )
    parser.add_argument(
        "--on-engine-error",
        choices=("stop", "gap"),
        default="stop",
        help="Stop when the engine fails on an utterance, or record it as a named gap and go on",
    )
    parser.add_argument(
        "--review-terms",
        metavar="FILE",
        default=None,
        help="Also show the text with the fixes of this JSON glossary; the recognized text stays",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-voice-live",
        description="Local, crash-safe live and file speech transcription.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check local engines, VAD and environment")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output")

    p_tx = sub.add_parser("transcribe", help="Transcribe a WAV/RF64/BW64 audio file")
    p_tx.add_argument("file", help="Path to WAV file")
    _add_engine_flags(p_tx)
    p_tx.add_argument(
        "--journal", default=None, help="Directory for crash-safe journal"
    )
    p_tx.add_argument(
        "--recording-id", default=None, help="Explicit recording identifier"
    )
    p_tx.add_argument(
        "--repair", action="store_true", help="Repair unfinished or truncated WAV files"
    )
    p_tx.add_argument(
        "--format",
        choices=("text", "json", "srt", "vtt"),
        default="text",
        help="Output format",
    )

    p_st = sub.add_parser("stream", help="Transcribe raw PCM from stdin as JSON lines")
    p_st.add_argument(
        "--rate", type=int, default=SAMPLE_RATE, help="Input sample rate (8000..192000)"
    )
    p_st.add_argument("--channels", type=int, default=1, help="Input channels (1..32)")
    p_st.add_argument(
        "--sample-format",
        choices=("s16", "s24", "s32", "f32"),
        default="s16",
        help="Input PCM sample format",
    )
    p_st.add_argument(
        "--start-sample",
        type=int,
        default=None,
        help="Position of the first input sample in the recording, in 16 kHz samples (default: where the journal ends)",
    )
    _add_engine_flags(p_st)
    p_st.add_argument(
        "--journal", default=None, help="Directory for crash-safe journal"
    )
    p_st.add_argument("--recording-id", default="stream", help="Recording identifier")
    p_st.add_argument(
        "--spool", action="store_true", help="Also keep the audio without final text in the journal folder"
    )

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: BinaryIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    if stdout is None:
        reconfigure_out = getattr(out, "reconfigure", None)
        if callable(reconfigure_out):
            try:
                reconfigure_out(encoding="utf-8")
            except (AttributeError, OSError, ValueError):
                pass
    if stderr is None:
        reconfigure_err = getattr(err, "reconfigure", None)
        if callable(reconfigure_err):
            try:
                reconfigure_err(errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_BAD_INPUT

    if args.command == "doctor":
        return _cmd_doctor(args, out=out, err=err)
    if args.command == "transcribe":
        return _with_interrupt(1, partial(_cmd_transcribe, args, out=out, err=err), out)
    if args.command == "stream":
        if stdin is not None:
            in_bin = stdin
        elif sys.stdin is not None and hasattr(sys.stdin, "buffer"):
            in_bin = sys.stdin.buffer
        else:
            err.write("invalid-audio: standard input is closed or unavailable\n")
            return EXIT_BAD_INPUT
        return _with_interrupt(2, partial(_cmd_stream, args, stdin=in_bin, out=out, err=err), out)
    return EXIT_BAD_INPUT


def _with_interrupt(limit: int, command: Callable[..., int], out: TextIO) -> int:
    """To the last byte, because the end of the engine and a reader that takes nothing can wait too."""
    with _Interrupt(limit) as interrupt:
        code = command(interrupt=interrupt)
        with suppress(OSError, ValueError):  # Python flushes again when it ends, and reports it.
            out.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
