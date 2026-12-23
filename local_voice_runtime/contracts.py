"""Types shared by the live runtime. Validation and wire encoding only: no I/O, no threads, no models.

Every position is an absolute, half-open sample offset on one 16 kHz mono timeline.
Commits tile that timeline from zero: each sample belongs to exactly one commit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol, Union

from local_voice import SAMPLE_RATE, SampleRange, TimedWord

MAX_UTTERANCE_SECONDS = 30
MAX_BUFFERED_SECONDS = 600
MAX_REASON_BYTES = 128

CommitKind = Literal["speech", "silence", "gap"]
EndState = Literal["completed", "cancelled", "failed"]
ErrorCode = Literal[
    "engine-unavailable",  # The factory could not load a model. Nothing was recognized.
    "engine-failed",  # The engine raised or its process died.
    "engine-timeout",  # One request passed the host deadline.
    "engine-stalled",  # A timed-out in-process call still runs, so no new work can start.
    "storage-failed",  # The store or the spool refused a write (for example a full disk).
    "journal-corrupt",  # A record before the last one does not verify.
    "journal-busy",  # Another live process owns this recording.
    "journal-version",  # Written by a newer format. This version must not append to it.
    "invalid-audio",  # Not whole PCM16 samples, or an unreadable file.
]


@dataclass(frozen=True)
class EngineInfo:
    """What an engine can do. The runtime asks for nothing that is not declared here."""

    name: str
    word_times: bool = False
    phrases: bool = False  # Uses RecognitionRequest.phrases. A session with phrases fails without it.
    languages: tuple[str, ...] | None = None  # None: not declared.
    max_seconds: float = MAX_UTTERANCE_SECONDS


@dataclass(frozen=True)
class RecognitionRequest:
    pcm: bytes  # Mono 16 kHz PCM16, little endian.
    start_sample: int  # Absolute position of pcm[0].
    final: bool = False
    language: str | None = None  # Host choice. None: the engine detects it.
    phrases: tuple[str, ...] = ()
    # Poll between tokens and return early: the runtime drops the result.
    cancelled: Callable[[], bool] = lambda: False


@dataclass(frozen=True)
class Recognition:
    """Word positions are relative to request.pcm."""

    text: str
    words: tuple[TimedWord, ...] = ()
    language: str | None = None


class EngineError(RuntimeError):
    """An engine or its host cannot serve a request. The message never holds transcript text."""

    def __init__(self, code: ErrorCode, detail: str, hint: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.hint = hint

    def __reduce__(self) -> tuple[type, tuple[str, str, str]]:
        return type(self), (self.code, self.detail, self.hint)


class Engine(Protocol):
    """Created, run and closed on one worker thread, one request at a time.

    Raise on failure; never return a guess.
    """

    info: EngineInfo

    def run(self, request: RecognitionRequest) -> Recognition: ...
    def close(self) -> None: ...


# Called on the worker thread. Picklable when the host uses process isolation.
EngineFactory = Callable[[], Engine]


class Vad(Protocol):
    """Speech probability of consecutive frames. Stateful: one instance per recording."""

    frame_samples: int

    def probability(self, frame: bytes) -> float: ...
    def reset(self) -> None: ...


@dataclass(frozen=True)
class Partial(SampleRange):
    index: int  # Index the next commit will use.
    revision: int  # Grows by one per event of this utterance.
    stable: str  # Only grows inside one utterance. The final may still differ: Commit.revised.
    pending: str  # May change or vanish.
    language: str | None = None


@dataclass(frozen=True)
class Commit(SampleRange):
    index: int
    kind: CommitKind
    revision: int = 0
    text: str = ""
    words: tuple[TimedWord, ...] = ()  # Absolute positions.
    language: str | None = None
    reason: str | None = None  # Gaps only, for example "overrun" or "device-change".
    forced: bool = False  # Cut at the length limit, not at a pause.
    revised: bool = False  # The final text does not start with the last stable text.
    level_dbfs: float | None = None  # Peak of a silence commit: skipped audio stays visible.


@dataclass(frozen=True)
class Problem:
    code: ErrorCode
    detail: str  # Exception type or limit. Never transcript text or a path.
    recoverable: bool
    retry_from_sample: int
    hint: str  # One action the host can take.


@dataclass(frozen=True)
class End:
    state: EndState
    end_sample: int
    commits: int
    gaps: int


Event = Union[Partial, Commit, Problem, End]


@dataclass(frozen=True)
class StoredRecording:
    """What a store knows after open. Feed audio again from confirmed_sample."""

    recording_id: str
    confirmed_sample: int = 0
    next_index: int = 0
    ended: bool = False
    dropped_bytes: int = 0  # Torn tail that recovery removed.


class CommitStore(Protocol):
    """append returns only when the commit survives a process kill; otherwise it raises OSError."""

    stored: StoredRecording

    def append(self, commit: Commit) -> None: ...
    def commits(self) -> Iterable[Commit]: ...
    def finish(self, end: End) -> None: ...
    def close(self) -> None: ...


class AudioSpool(Protocol):
    """Optional disk copy of audio that has no commit yet. Off by default: it stores speech."""

    def write(self, start_sample: int, pcm: bytes) -> None: ...
    def pending(self) -> Iterable[tuple[int, bytes]]: ...
    def discard_before(self, sample: int) -> None: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class LiveOptions:
    language: str | None = None
    phrases: tuple[str, ...] = ()
    partials: bool = True
    pre_roll_ms: int = 200
    first_partial_ms: int = 320
    partial_interval_ms: int = 240
    speculate_ms: int = 160  # Silence before the final decode starts. 0: only at the endpoint.
    endpoint_ms: int = 500  # Silence that ends an utterance.
    max_utterance_s: float = 20
    max_buffered_s: float = 60
    stable_holdback: int = 2  # Trailing units (a CJK character or a word) kept pending.
    overflow: Literal["reject", "gap"] = "reject"

    def __post_init__(self) -> None:
        for name in (
            "pre_roll_ms",
            "first_partial_ms",
            "partial_interval_ms",
            "speculate_ms",
            "endpoint_ms",
            "stable_holdback",
        ):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 10_000:
                raise ValueError(f"Expected {name} to be an integer from 0 to 10000")
        if self.speculate_ms >= self.endpoint_ms:
            raise ValueError("speculate_ms must be below endpoint_ms")
        if not 1 <= self.max_utterance_s <= MAX_UTTERANCE_SECONDS:
            raise ValueError(
                f"max_utterance_s must be from 1 to {MAX_UTTERANCE_SECONDS}"
            )
        if not self.max_utterance_s + 5 <= self.max_buffered_s <= MAX_BUFFERED_SECONDS:
            raise ValueError(
                f"max_buffered_s must be from max_utterance_s + 5 to {MAX_BUFFERED_SECONDS}"
            )
        if self.overflow not in ("reject", "gap"):
            raise ValueError("Expected overflow to be reject or gap")


def is_cjk(char: str) -> bool:
    """Scripts written without spaces between words. Hangul is excluded."""
    return (
        "\u3040" <= char <= "\u30ff"
        or "\u3400" <= char <= "\u4dbf"
        or "\u4e00" <= char <= "\u9fff"
        or "\uf900" <= char <= "\ufaff"
        or "\u3000" <= char <= "\u303f"
        or "\uff00" <= char <= "\uffef"
        or "\U00020000" <= char <= "\U0003ffff"
    )


def join_transcript(parts: Iterable[str]) -> str:
    """Join finals. No space between two CJK characters; one space at every other border."""
    text = ""
    for part in parts:
        if part and text and not (is_cjk(text[-1]) and is_cjk(part[0])):
            text += " "
        text += part
    return text


def to_wire(event: Event, recording_id: str) -> dict[str, object]:
    """Superset of the documented long-audio events: new keys and types are additive."""
    tag = {"recordingId": recording_id}
    if isinstance(event, Partial):
        text = event.stable + event.pending
        return {
            "type": "transcript",
            **tag,
            "segmentIndex": event.index,
            "revision": event.revision,
            "startSample": event.start_sample,
            "endSample": event.end_sample,
            "text": text,
            "isFinal": False,
            "stableText": event.stable,
            **({"language": event.language} if event.language else {}),
        }
    if isinstance(event, Commit):
        span = {
            "segmentIndex": event.index,
            "startSample": event.start_sample,
            "endSample": event.end_sample,
        }
        if event.kind == "gap":
            return {"type": "gap", **tag, **span, "reason": event.reason or "unknown"}
        return {
            "type": "transcript",
            **tag,
            **span,
            "revision": event.revision,
            "text": event.text,
            "isFinal": True,
            "kind": event.kind,
            "forced": event.forced,
            "revised": event.revised,
            **({"language": event.language} if event.language else {}),
            **({"levelDbfs": event.level_dbfs} if event.level_dbfs is not None else {}),
            **(
                {
                    "words": [
                        {
                            "text": w.text,
                            "startSample": w.start_sample,
                            "endSample": w.end_sample,
                        }
                        for w in event.words
                    ]
                }
                if event.words
                else {}
            ),
        }
    if isinstance(event, Problem):
        return {
            "type": "error",
            **tag,
            "reason": event.code,
            "detail": event.detail,
            "recoverable": event.recoverable,
            "retryFromSample": event.retry_from_sample,
            "retryHint": event.hint,
        }
    return {
        "type": "end",
        **tag,
        "state": event.state,
        "endSample": event.end_sample,
        "segments": event.commits,
        "gaps": event.gaps,
    }


def commit_from_wire(raw: dict[str, object]) -> Commit:
    """Inverse of to_wire for the two commit shapes. Raises KeyError, TypeError or ValueError when malformed."""
    start, end, index = raw["startSample"], raw["endSample"], raw["segmentIndex"]
    if not (
        type(start) is int
        and type(end) is int
        and type(index) is int
        and 0 <= start < end
        and index >= 0
    ):
        raise ValueError("Invalid commit range")
    if raw["type"] == "gap":
        return Commit(start, end, index, "gap", reason=str(raw["reason"]))
    if (
        raw["type"] != "transcript"
        or raw["isFinal"] is not True
        or raw["kind"] not in ("speech", "silence")
    ):
        raise ValueError("Not a commit")
    words = tuple(
        TimedWord(w["startSample"], w["endSample"], w["text"])
        for w in raw.get("words", ())
    )
    return Commit(
        start,
        end,
        index,
        raw["kind"],
        raw["revision"],
        raw["text"],
        words,
        raw.get("language"),
        None,
        bool(raw["forced"]),
        bool(raw["revised"]),
        raw.get("levelDbfs"),
    )


__all__ = [
    "AudioSpool",
    "Commit",
    "CommitKind",
    "CommitStore",
    "End",
    "EndState",
    "Engine",
    "EngineError",
    "EngineFactory",
    "EngineInfo",
    "ErrorCode",
    "Event",
    "LiveOptions",
    "MAX_BUFFERED_SECONDS",
    "MAX_REASON_BYTES",
    "MAX_UTTERANCE_SECONDS",
    "Partial",
    "Problem",
    "Recognition",
    "RecognitionRequest",
    "SAMPLE_RATE",
    "SampleRange",
    "StoredRecording",
    "TimedWord",
    "Vad",
    "commit_from_wire",
    "is_cjk",
    "join_transcript",
    "to_wire",
]
