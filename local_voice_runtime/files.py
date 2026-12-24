"""File transcription helper built on open_audio and LiveSession."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
from typing import Any, Literal

from local_voice import InvalidAudioError

from .audio import open_audio
from .contracts import (
    CommitStore,
    EngineFactory,
    Event,
    LiveOptions,
    Problem,
    Vad,
)

SKIPPABLE = ("engine-failed", "engine-timeout")  # Problems of one utterance, which can become a gap.


def transcribe_file(
    path: str | Path,
    engine: EngineFactory | Any,
    *,
    vad: Vad | None = None,
    options: LiveOptions | None = None,
    store: CommitStore | None = None,
    on_event: Callable[[Event], None] | None = None,
    repair: bool = False,
    on_engine_error: Literal["stop", "gap"] = "stop",
) -> Any:
    """Transcribe a seekable WAV file, resuming from store.stored.confirmed_sample when provided."""
    return _transcribe(
        path, engine, vad=vad, options=options, store=store, on_event=on_event, repair=repair,
        on_engine_error=on_engine_error, call=lambda work, *args, **given: work(*args, **given),
    )  # fmt: skip


def _transcribe(
    path: str | Path,
    engine: EngineFactory | Any,
    *,
    vad: Vad | None = None,
    options: LiveOptions | None,
    store: CommitStore | None,
    on_event: Callable[[Event], None] | None,
    repair: bool,
    on_engine_error: str,
    call: Callable[..., Any],
) -> Any:
    """`transcribe_file` for the command: `call` runs each call that waits for the engine, so that Ctrl+C can stop it."""
    if on_engine_error not in ("stop", "gap"):
        raise ValueError("Expected on_engine_error to be 'stop' or 'gap'")

    live_options = (
        options if options is not None else LiveOptions(partials=False, speculate_ms=0)
    )
    start_sample = store.stored.confirmed_sample if store is not None else 0
    recording_id = store.stored.recording_id if store is not None else "file"

    with open_audio(path, repair=repair) as reader:
        if start_sample > reader.samples:
            raise InvalidAudioError("Store confirmed_sample exceeds audio length")

        from . import live

        stop_requested = threading.Event()
        session_ref: list[Any] = []

        def _handle_event(event: Event) -> None:
            if on_event is not None:
                on_event(event)
            if isinstance(event, Problem):
                if (
                    on_engine_error == "gap"
                    and event.recoverable
                    and event.code in SKIPPABLE
                    and session_ref
                ):
                    session_ref[0].resume(skip_utterance=True)
                else:
                    stop_requested.set()

        with live.LiveSession(
            engine,
            vad=vad,
            options=live_options,
            recording_id=recording_id,
            on_event=_handle_event,
            store=store,
        ) as session:
            session_ref.append(session)
            pos = start_sample
            for chunk in reader.read(start_sample=start_sample):
                if stop_requested.is_set():
                    break
                if not call(session.feed, chunk, start_sample=pos, timeout=None):
                    break
                pos += len(chunk) // 2
            return call(session.finish)


__all__ = ["transcribe_file"]
