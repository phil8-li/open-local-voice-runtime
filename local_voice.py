"""Offline transcription. One fresh decoder per utterance."""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, replace
from inspect import getattr_static
import json
import struct
from pathlib import Path
from threading import RLock
from typing import Any, BinaryIO, Callable, Iterable, Literal, Protocol, Sequence, TypeGuard
import wave

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
CHANNELS = 1
MAX_CLIP_SECONDS = 300
MAX_CLIP_FRAMES = SAMPLE_RATE * MAX_CLIP_SECONDS
MAX_CLIP_BYTES = MAX_CLIP_FRAMES * SAMPLE_WIDTH
DEFAULT_MAX_BUFFERED_CHUNKS = 64

TerminalStatus = Literal["completed", "cancelled", "revoked", "error"]


class InvalidAudioError(ValueError):
    """Raised when WAV metadata or raw PCM byte streams are invalid or exceed limits."""


class BackpressureError(RuntimeError):
    """Raised when a DecodeSession queue is full and raise_on_backpressure is enabled."""


@dataclass(frozen=True)
class SessionOutcome:
    """Single terminal outcome emitted once per DecodeSession."""

    status: TerminalStatus
    text: str = ""
    reason: str | None = None
    error: BaseException | None = None
    bytes_processed: int = 0


class Hypothesis(Protocol):
    hypstr: str


class Recognizer(Protocol):
    def start_utt(self) -> None: ...
    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None: ...
    def end_utt(self) -> None: ...
    def hyp(self) -> Hypothesis | None: ...


CapabilityStatus = Literal["available", "unavailable"]
DEFAULT_CAPABILITY_LANGUAGES = ("en", "en-US", "zh", "zh-CN", "zh-en")


@dataclass(frozen=True)
class CapabilityDetail:
    status: CapabilityStatus
    reason: str | None = None

    def to_dict(self) -> dict[str, str]:
        result: dict[str, str] = {"status": self.status}
        if self.reason:
            result["reason"] = self.reason
        elif self.status == "unavailable":
            result["reason"] = "Provider did not declare support"
        return result


@dataclass(frozen=True)
class ProviderCapabilities:
    provider: str
    languages: dict[str, CapabilityDetail]
    hotwords: CapabilityDetail
    timestamps: CapabilityDetail

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "languages": {key: detail.to_dict() for key, detail in self.languages.items()},
            "hotwords": self.hotwords.to_dict(),
            "timestamps": self.timestamps.to_dict(),
        }

    def supports_language(self, lang: str) -> bool:
        return lang in self.languages and self.languages[lang].status == "available"

    def supports_hotwords(self) -> bool:
        return self.hotwords.status == "available"

    def supports_timestamps(self) -> bool:
        return self.timestamps.status == "available"


_AVAILABLE = CapabilityDetail("available")
_UNDECLARED = CapabilityDetail("unavailable", "Provider did not declare support")


def _pocketsphinx(languages: Sequence[str]) -> ProviderCapabilities:
    english_only = CapabilityDetail("unavailable", "Default PocketSphinx model supports US English only")
    return ProviderCapabilities(
        "pocketsphinx-en-us",
        {lang: _AVAILABLE if lang in ("en", "en-US") else english_only for lang in languages},
        CapabilityDetail("unavailable", "Default PocketSphinx adapter does not support hotwords"),
        CapabilityDetail("unavailable", "Default PocketSphinx adapter does not provide timestamps"),
    )


def default_pocketsphinx_capabilities() -> ProviderCapabilities:
    """Describe the bundled model contract, without importing or initializing a decoder."""
    return _pocketsphinx(DEFAULT_CAPABILITY_LANGUAGES)


def _optional_method(recognizer: Recognizer, name: str) -> Callable[..., Any] | None:
    # Do not synthesize a method via __getattr__ (e.g. Mock) or evaluate properties.
    declared = getattr_static(recognizer, name, None)
    if declared is None or isinstance(declared, property):
        return None
    try:
        method = object.__getattribute__(recognizer, name)
    except AttributeError:
        return None
    return method if callable(method) else None


def _detail(value: object) -> CapabilityDetail:
    if isinstance(value, CapabilityDetail):
        value = value.to_dict()
    if type(value) is dict:
        status, reason = value.get("status"), value.get("reason")
        if type(reason) is str and reason.strip() and status in ("available", "unavailable"):
            return CapabilityDetail(status, reason)
        if status == "available":
            return _AVAILABLE
    return _UNDECLARED


def probe_capabilities(
    recognizer: Recognizer | None = None, *, languages: Sequence[str] = DEFAULT_CAPABILITY_LANGUAGES,
) -> ProviderCapabilities:
    """Snapshot an optional capabilities() declaration. Missing capabilities fail closed."""
    if recognizer is None or any(
        cls.__name__ == "Decoder" and cls.__module__.split(".")[0] == "pocketsphinx"
        for cls in type(recognizer).__mro__
    ):
        return _pocketsphinx(languages)
    provider = type(recognizer).__name__
    try:
        probe = _optional_method(recognizer, "capabilities")
        descriptor = probe() if probe is not None else None
        if isinstance(descriptor, ProviderCapabilities):
            descriptor = descriptor.to_dict()
        if type(descriptor) is not dict:
            descriptor = {}
        name = descriptor.get("provider", getattr_static(recognizer, "provider", None))
        if type(name) is str and name.strip():
            provider = name.strip()
        if provider.lower().replace("_", "-") in ("pocketsphinx", "pocketsphinx-en-us"):
            return _pocketsphinx(languages)
        declared = descriptor.get("languages")
        if type(declared) is not dict:
            declared = {}
        return ProviderCapabilities(
            provider, {lang: _detail(declared.get(lang)) for lang in languages},
            _detail(descriptor.get("hotwords")), _detail(descriptor.get("timestamps")),
        )
    except Exception:
        failed = CapabilityDetail("unavailable", "Provider capability probe failed")
        return ProviderCapabilities(provider, dict.fromkeys(languages, failed), failed, failed)


def apply_hotwords(recognizer: Recognizer, hotwords: Sequence[str]) -> CapabilityDetail:
    """Configure explicitly supported biasing before start_utt(), without requiring it."""
    try:
        setter = _optional_method(recognizer, "set_hotwords")
        if setter is None:
            return CapabilityDetail("unavailable", "Provider has no set_hotwords hook")
        if _optional_method(recognizer, "capabilities") is not None:
            detail = probe_capabilities(recognizer).hotwords
            if detail.status != "available":
                return detail
        if setter(list(hotwords)) is not False:
            return _AVAILABLE
    except Exception:
        pass
    return CapabilityDetail("unavailable", "Provider rejected hotwords")


def _reason(error: BaseException) -> str:
    try:
        return str(error) or type(error).__name__
    except BaseException:
        return "Unprintable error"


def _attach_secondary_note(primary: BaseException, label: str, secondary: BaseException) -> None:
    try:
        if hasattr(primary, "add_note"):
            primary.add_note(f"{label} also raised {type(secondary).__name__}: {_reason(secondary)}")
    except BaseException:
        pass  # Diagnostics must never interfere with teardown.


def _end_utt_safely(recognizer: Recognizer, primary_error: BaseException | None) -> None:
    try:
        recognizer.end_utt()
    except BaseException as cleanup_error:
        if primary_error is None:
            raise
        _attach_secondary_note(primary_error, "end_utt()", cleanup_error)


def _validate_non_negative_int(value: int | None, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidAudioError(f"Expected {name} to be a non-negative integer")


def _validate_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"Expected {name} to be a positive integer")


VOICE_STREAM_MAX_WIRE_BYTES = 65_536
VOICE_STREAM_MAX_TEXT_BYTES = 32_768
VOICE_STREAM_MAX_SEGMENT_ID_LENGTH = 128
VOICE_STREAM_MAX_RECORDING_ID_LENGTH = 128
VOICE_STREAM_MAX_LANGUAGE_LENGTH = 64
VOICE_STREAM_MAX_TIMESTAMP_WORDS = 2048
DEFAULT_MAX_SEGMENTS = 4096
DEFAULT_MAX_BUFFERED_EVENTS = 256
VOICE_ERROR_CODES = ("permission-denied", "unsupported", "no-speech", "network", "aborted", "unknown")


def _fits(value: object, limit: int) -> TypeGuard[str]:
    # TextEncoder counts an unpaired surrogate as a three-byte replacement character.
    return (type(value) is str and len(value) <= limit
            and len(value.encode("utf-8", "surrogatepass")) <= limit)


def _valid_recording_id(value: object) -> bool:
    return _fits(value, VOICE_STREAM_MAX_RECORDING_ID_LENGTH) and bool(value)


def _safe_uint(value: object) -> bool:
    return (type(value) is int or (type(value) is float and value.is_integer())) and 0 <= value < 2**53


def _interval(raw: object) -> dict[str, int] | None:
    if type(raw) is not dict:
        return None
    start, end = raw.get("startMs"), raw.get("endMs")
    if not _safe_uint(start) or not _safe_uint(end) or end < start:
        return None
    return {"startMs": int(start), "endMs": int(end)}


def _timestamps(raw: object) -> dict[str, Any] | None:
    times = _interval(raw)
    if times is None or type(raw) is not dict:
        return None
    if "words" not in raw:
        return times
    words = raw["words"]
    if type(words) is not list or len(words) > VOICE_STREAM_MAX_TIMESTAMP_WORDS:
        return None
    snapshot = []
    for item in words:
        span = _interval(item)
        if span is None or not _fits(item.get("word"), 256) or not item["word"]:
            return None
        snapshot.append({"word": item["word"], **span})
    return {**times, "words": snapshot}


def _event_snapshot(raw: object) -> dict[str, Any] | None:
    # Only read known fields from plain data, never attributes on arbitrary objects.
    if type(raw) is not dict or type(raw.get("type")) is not str:
        return None
    kind = raw["type"]
    event: dict[str, Any] = {"type": kind}
    if "recordingId" in raw:
        tag = raw["recordingId"]
        if not _valid_recording_id(tag):
            return None
        event["recordingId"] = tag
    if kind in ("ready", "end"):
        return event
    if kind == "error":
        code = raw.get("code")
        if type(code) is str and code in VOICE_ERROR_CODES:
            return {**event, "code": code}
        return None
    if kind != "transcript":
        return None
    segment, revision = raw.get("segmentId"), raw.get("revision")
    text, final = raw.get("text"), raw.get("isFinal")
    if (not _fits(segment, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) or not segment
            or not _safe_uint(revision) or not _fits(text, VOICE_STREAM_MAX_TEXT_BYTES)
            or type(final) is not bool):
        return None
    event.update(segmentId=segment, revision=int(revision), text=text, isFinal=final)
    if "detectedLanguage" in raw:
        if not _fits(raw["detectedLanguage"], VOICE_STREAM_MAX_LANGUAGE_LENGTH):
            return None
        event["detectedLanguage"] = raw["detectedLanguage"]
    if "timestamps" in raw:
        times = _timestamps(raw["timestamps"])
        if times is None:
            return None
        event["timestamps"] = times
    return event


def _reject_non_json_number(token: str) -> None:
    raise ValueError(token)


def parse_voice_stream_event(raw: object) -> dict[str, object] | None:
    """Parse one UTF-8-bounded JSON string, or return None for malformed input."""
    if not _fits(raw, VOICE_STREAM_MAX_WIRE_BYTES):
        return None
    try:
        return _event_snapshot(json.loads(raw, parse_constant=_reject_non_json_number))
    except (ValueError, RecursionError):
        return None


def validate_voice_stream_event(raw: object) -> dict[str, object] | None:
    """Snapshot known wire fields from a plain dictionary or serialized event."""
    return parse_voice_stream_event(raw) if type(raw) is str else _event_snapshot(raw)


class VoiceStreamTranscriptReducer:
    """Keep a bounded revision ledger; accepted finals permanently lock a segment."""

    def __init__(self, recording_id: str | None = None, max_segments: int = DEFAULT_MAX_SEGMENTS,
                 on_overflow: Literal["drop", "throw"] = "drop") -> None:
        if recording_id is not None and not _valid_recording_id(recording_id):
            raise ValueError("Invalid recording_id")
        if not _safe_uint(max_segments) or not max_segments:
            raise ValueError("Expected max_segments to be a positive safe integer")
        if on_overflow not in ("drop", "throw"):
            raise ValueError("Expected on_overflow to be drop or throw")
        self._recording_id = recording_id
        self._limit = max_segments
        self._overflow = on_overflow
        self._segments: dict[str, tuple[int, bool]] = {}

    def _admit(self, event: dict[str, Any]) -> str | None:
        segment, revision = event["segmentId"], event["revision"]
        previous = self._segments.get(segment)
        if previous is not None:
            if previous[1] or revision <= previous[0]:
                return "stale-or-duplicate"
        elif len(self._segments) >= self._limit:
            if self._overflow == "throw":
                raise ValueError("Too many voice transcript segments")
            return "segment-limit"
        self._segments[segment] = revision, event["isFinal"]
        return None

    def __call__(self, raw: object) -> dict[str, object] | None:
        event = _event_snapshot(raw)
        if event is None or event["type"] != "transcript":
            return None
        if self._recording_id is not None and event.get("recordingId") != self._recording_id:
            return None
        if self._admit(event):
            return None
        return {k: v for k, v in event.items() if k not in ("type", "segmentId", "revision")}


def replay_voice_stream_events(
    events: Iterable[object], *, recording_id: str | None = None,
    max_segments: int = DEFAULT_MAX_SEGMENTS, abort_after_event_index: int | None = None,
) -> dict[str, object]:
    """Replay a finite trace. Only a clean end commits the buffered finals."""
    if abort_after_event_index is not None and not _safe_uint(abort_after_event_index):
        raise ValueError("Expected a non-negative safe abort_after_event_index")
    reducer = VoiceStreamTranscriptReducer(recording_id, max_segments)
    rejections = {"invalid": 0, "terminal": 0, "recording-mismatch": 0,
                  "stale-or-duplicate": 0, "segment-limit": 0, "backpressure": 0}
    status, accepted = "idle", 0
    history = []
    finals: list[dict[str, Any]] = []
    for index, raw in enumerate(events):
        if status not in ("idle", "ready"):
            rejections["terminal"] += 1
            continue
        event = validate_voice_stream_event(raw)
        if event is None:
            rejections["invalid"] += 1
        elif recording_id is not None and event.get("recordingId") != recording_id:
            rejections["recording-mismatch"] += 1
        elif event["type"] == "transcript":
            reason = reducer._admit(event)
            if reason:
                rejections[reason] += 1
            else:
                accepted += 1
                if event["isFinal"]:
                    finals.append({k: v for k, v in event.items() if k not in ("type", "isFinal")})
                else:
                    history.append(event)
        else:
            accepted += 1
            status = str(event["type"])
        if index == abort_after_event_index and status in ("idle", "ready"):
            status = "cancelled"
    if status != "end":
        finals.clear()
    return {
        **({"recordingId": recording_id} if recording_id is not None else {}),
        "status": status, "acceptedEvents": accepted, "interimHistory": history,
        "confirmedSegments": finals, "confirmedText": " ".join(s["text"] for s in finals),
        "rejectedCounts": rejections,
    }


MAX_WAV_CHUNKS = 1024
_PCM_SUBTYPE = bytes.fromhex("0100000000001000800000aa00389b71")


def _read_wav(fp: BinaryIO) -> bytes:
    """Validate one bounded RIFF traversal, including chunks after the audio."""
    end = fp.seek(0, 2)
    fp.seek(0)
    header = fp.read(12)
    if (len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE"
            or struct.unpack_from("<I", header, 4)[0] + 8 != end):
        raise InvalidAudioError("Invalid RIFF/WAVE header or size")
    seen_fmt = False
    data = None
    chunks = 0
    while fp.tell() < end:
        chunks += 1
        if chunks > MAX_WAV_CHUNKS:
            raise InvalidAudioError("Too many WAV chunks")
        chunk_header = fp.read(8)
        if len(chunk_header) != 8:
            raise InvalidAudioError("Truncated WAV chunk header")
        kind, size = struct.unpack("<4sI", chunk_header)
        following = fp.tell() + size + (size & 1)
        if following > end:
            raise InvalidAudioError("Truncated WAV chunk or padding")
        if kind == b"fmt ":
            fmt = fp.read(min(size, 40))
            if seen_fmt or len(fmt) < 16:
                raise InvalidAudioError("Invalid WAV format chunk")
            tag, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
            if (channels, rate, byte_rate, align, bits) != (1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16):
                raise InvalidAudioError("Expected mono 16 kHz signed 16-bit PCM WAV")
            if tag == 0xfffe:  # WAVE_FORMAT_EXTENSIBLE, PCM subtype only
                if len(fmt) < 40 or fmt[24:] != _PCM_SUBTYPE:
                    raise InvalidAudioError("Invalid extensible PCM format")
                extra, valid_bits = struct.unpack_from("<HH", fmt, 16)
                if extra < 22 or extra + 18 > size or valid_bits != 16:
                    raise InvalidAudioError("Invalid extensible PCM sample width")
            elif tag != 1:
                raise InvalidAudioError("Expected uncompressed PCM")
            seen_fmt = True
        elif kind == b"data":
            if not seen_fmt or data is not None:
                raise InvalidAudioError("Missing format or duplicate audio data")
            if not 0 < size <= MAX_CLIP_BYTES or size % SAMPLE_WIDTH:
                raise InvalidAudioError("Expected complete PCM samples up to five minutes")
            data = fp.read(size)
            if len(data) != size:
                raise InvalidAudioError("Truncated recording")
        fp.seek(following)
    if data is None:
        raise InvalidAudioError("Missing WAV data")
    return data


def _pcm_buffer(chunk: bytes | bytearray | memoryview) -> bytes | memoryview:
    # Pin mutable buffers across admission and copying. A subclass can override
    # __len__ or __bytes__, so only trust exact immutable bytes directly.
    if type(chunk) is bytes:
        return chunk
    if isinstance(chunk, (bytes, bytearray, memoryview)):
        try:
            return memoryview(chunk)
        except (BufferError, TypeError, ValueError) as error:
            raise InvalidAudioError("Invalid PCM buffer") from error
    raise InvalidAudioError("Expected bytes-like PCM chunks")


def _view_sink(recognizer: Recognizer) -> Callable[[memoryview], None] | None:
    return _optional_method(recognizer, "process_view")


def _process(
    recognizer: Recognizer, data: bytes, process_view: Callable[[memoryview], None] | None,
) -> None:
    if process_view is None:
        recognizer.process_raw(data, False, False)
    else:
        with memoryview(data) as borrowed:
            process_view(borrowed)


def decode(
    chunks: Iterable[bytes | bytearray | memoryview],
    recognizer: Recognizer,
    *,
    max_bytes: int | None = None,
) -> str:
    """Decode an iterable of raw mono 16 kHz signed 16-bit little-endian PCM chunks.

    A trailing odd byte is carried across chunk boundaries so valid 16-bit samples
    split between chunks decode cleanly. Raises InvalidAudioError (a ValueError
    subclass) if an odd byte remains at EOF or if max_bytes is exceeded.
    Raw PCM has no header, so callers must verify the audio sample rate separately.
    """
    _validate_non_negative_int(max_bytes, "max_bytes")
    recognizer.start_utt()
    primary_error: BaseException | None = None
    pending = b""
    total_bytes = 0
    try:
        process_view = _view_sink(recognizer)
        for raw_chunk in chunks:
            buf = _pcm_buffer(raw_chunk)
            try:
                size = len(buf) if isinstance(buf, bytes) else buf.nbytes
                if not size:
                    continue
                total_bytes += size
                if max_bytes is not None and total_bytes > max_bytes:
                    raise InvalidAudioError(f"Audio stream exceeded max_bytes limit ({max_bytes})")
                chunk = buf if isinstance(buf, bytes) else buf.tobytes()
            finally:
                if isinstance(buf, memoryview):
                    buf.release()
            if pending:
                chunk = pending + chunk
                pending = b""
            if len(chunk) % SAMPLE_WIDTH:
                pending = chunk[-1:]
                chunk = chunk[:-1]
            if chunk:
                _process(recognizer, chunk, process_view)
        if pending:
            raise InvalidAudioError("Expected complete 16-bit PCM samples")
    except BaseException as error:
        primary_error = error
        raise
    finally:
        _end_utt_safely(recognizer, primary_error)
    result = recognizer.hyp()
    return result.hypstr if result else ""


class _SessionEvents:
    """Optional per-utterance event state, detached as a unit during teardown."""

    def __init__(self, on_event: Callable[[dict[str, object]], None], recording_id: str | None,
                 segment_id: str, language: str | None, emit_interim: bool | None) -> None:
        if recording_id is not None and not _valid_recording_id(recording_id):
            raise ValueError("Invalid recording_id")
        if not _fits(segment_id, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) or not segment_id:
            raise ValueError("Invalid segment_id")
        if language is not None and not _fits(language, VOICE_STREAM_MAX_LANGUAGE_LENGTH):
            raise ValueError("Invalid detected_language")
        self.send = on_event
        self.tag = {"recordingId": recording_id} if recording_id is not None else {}
        self.metadata = {"segmentId": segment_id, **self.tag}
        if language is not None:
            self.metadata["detectedLanguage"] = language
        self.emit_interim = emit_interim is not False
        self.revision = 0
        self.last_text = ""

    def transcript(self, recognizer: Recognizer, text: str, final: bool) -> dict[str, object] | None:
        if not _fits(text, VOICE_STREAM_MAX_TEXT_BYTES):
            raise ValueError("Invalid transcript text or UTF-8 byte limit exceeded")
        if final:
            if not text and not self.revision:
                return None
        elif not text or text == self.last_text:
            return None
        self.last_text = text
        self.revision += 1
        event: dict[str, object] = {
            "type": "transcript", **self.metadata, "revision": self.revision, "text": text, "isFinal": final,
        }
        try:
            hook = _optional_method(recognizer, "hyp_timestamps")
            if hook is not None:
                times = _timestamps(hook())
                if times is not None:
                    event["timestamps"] = times
        except Exception:
            pass  # Optional metadata must not suppress an otherwise valid transcript.
        return event

    def interim(self, recognizer: Recognizer) -> dict[str, object] | None:
        partial = _optional_method(recognizer, "partial_hyp")
        result = partial() if partial is not None else recognizer.hyp()
        text = result if isinstance(result, str) else (result.hypstr if result else "")
        return self.transcript(recognizer, text, False)

    def terminal(self, status: TerminalStatus) -> None:
        if status == "completed":
            self.send({"type": "end", **self.tag})
        else:
            code = {"cancelled": "aborted", "revoked": "permission-denied"}.get(status, "unknown")
            self.send({"type": "error", "code": code, **self.tag})


_NO_LOCK = nullcontext()


class DecodeSession:
    """Single-owner bounded PCM queue. Serialize all feeds, drains and stops.

    With on_event configured, cancellation can interrupt an in-flight final
    hypothesis. Treat transcripts as pending until the matching end event.

    A frame_bytes target batches small chunks within each drain; zero keeps the
    original one-call-per-chunk behavior. Queue caps exclude the one-byte carry.
    Callbacks are synchronous: nested feeds/drains/finish are ignored; cancellation
    during processing is committed immediately after the current engine call.
    """

    def __init__(
        self,
        recognizer: Recognizer,
        *,
        max_bytes: int | None = MAX_CLIP_BYTES,
        max_buffered_chunks: int = DEFAULT_MAX_BUFFERED_CHUNKS,
        raise_on_backpressure: bool = False,
        on_terminal: Callable[[SessionOutcome], None] | None = None,
        on_release: Callable[[], None] | None = None,
        frame_bytes: int = 0,
        max_buffered_bytes: int | None = None,
        high_water_bytes: int | None = None,
        low_water_bytes: int | None = None,
        on_high_water: Callable[[int], None] | None = None,
        on_low_water: Callable[[int], None] | None = None,
        recording_id: str | None = None,
        segment_id: str = "seg-0",
        detected_language: str | None = None,
        on_event: Callable[[dict[str, object]], None] | None = None,
        emit_interim: bool | None = None,
        hotwords: Sequence[str] | None = None,
    ) -> None:
        _validate_non_negative_int(max_bytes, "max_bytes")
        _validate_positive_int(max_buffered_chunks, "max_buffered_chunks")
        if max_buffered_bytes is not None:
            _validate_positive_int(max_buffered_bytes, "max_buffered_bytes")
        if not isinstance(frame_bytes, int) or isinstance(frame_bytes, bool) or frame_bytes < 0 or frame_bytes % 2:
            raise ValueError("Expected a non-negative even frame_bytes")
        if high_water_bytes is None:
            high_water_bytes = max_buffered_bytes
        if high_water_bytes is not None:
            _validate_positive_int(high_water_bytes, "high_water_bytes")
            if max_buffered_bytes is not None and high_water_bytes > max_buffered_bytes:
                raise ValueError("high_water_bytes exceeds queue capacity")
            if low_water_bytes is None:
                low_water_bytes = high_water_bytes // 2
            _validate_non_negative_int(low_water_bytes, "low_water_bytes")
            if low_water_bytes >= high_water_bytes:
                raise ValueError("low_water_bytes must be below high_water_bytes")
        elif low_water_bytes is not None or on_high_water is not None or on_low_water is not None:
            raise ValueError("Set high_water_bytes or max_buffered_bytes for water notifications")

        self._events = (None if on_event is None else
                        _SessionEvents(on_event, recording_id, segment_id, detected_language, emit_interim))
        self._terminal_lock = _NO_LOCK if on_event is None else RLock()
        self._recognizer: Recognizer | None = recognizer
        self._max_bytes = max_bytes
        self._max_buffered_bytes = max_buffered_bytes
        self._max_buffered_chunks = max_buffered_chunks
        self._frame_bytes = frame_bytes
        self._raise_on_backpressure = raise_on_backpressure
        self._on_terminal = on_terminal
        self._on_release = on_release
        self._on_high_water = on_high_water
        self._on_low_water = on_low_water
        self._high_water = high_water_bytes
        self._low_water = low_water_bytes
        self._paused = False
        self._release_status = "not-configured" if on_release is None else "pending"
        self._queue: deque[bytes] = deque()
        self._pending = b""
        self._bytes_received = self._bytes_processed = self._buffered_bytes = 0
        self._peak_bytes = self._peak_chunks = self._dropped_chunks = 0
        self._ignored_chunks = self._invalid_chunks = self._process_calls = 0
        self._started = self._processing = self._closing = False
        self._deferred: SessionOutcome | None = None
        self._pending_outcome: SessionOutcome | None = None
        self._outcome: SessionOutcome | None = None
        try:
            if hotwords is not None:
                apply_hotwords(recognizer, hotwords)
            recognizer.start_utt()
            self._started = True
            self._process_view = _view_sink(recognizer)
            if self._events is not None:
                self._events.send({"type": "ready", **self._events.tag})
        except BaseException as error:
            self._terminate("error", primary_error=error)
            raise

    @property
    def closed(self) -> bool:
        return self._closing or self._outcome is not None or self._deferred is not None

    @property
    def outcome(self) -> SessionOutcome | None:
        return self._outcome

    def discard_error(self) -> None:
        """Detach the original exception/traceback before retaining this session."""
        if self._outcome is not None and self._outcome.error is not None:
            self._outcome = replace(self._outcome, error=None)

    def stats(self) -> dict[str, int | str]:
        """Independent O(1) snapshot, with no transcripts, reasons or exceptions."""
        return {
            "status": self._outcome.status if self._outcome else ("closing" if self.closed else "open"),
            "release_status": self._release_status,
            "bytes_received": self._bytes_received, "bytes_processed": self._bytes_processed,
            "buffered_chunks": len(self._queue), "buffered_bytes": self._buffered_bytes,
            "peak_buffered_bytes": self._peak_bytes, "peak_buffered_chunks": self._peak_chunks,
            "dropped_chunks": self._dropped_chunks, "ignored_chunks": self._ignored_chunks,
            "invalid_chunks": self._invalid_chunks, "process_calls": self._process_calls,
        }

    @property
    def buffered_bytes(self) -> int:
        return self._buffered_bytes

    @property
    def max_buffered_bytes(self) -> int | None:
        return self._max_buffered_bytes

    @property
    def buffered_chunks(self) -> int:
        return len(self._queue)

    @property
    def bytes_received(self) -> int:
        return self._bytes_received

    @property
    def bytes_processed(self) -> int:
        return self._bytes_processed

    @property
    def dropped_chunks(self) -> int:
        return self._dropped_chunks

    @property
    def max_bytes(self) -> int | None:
        return self._max_bytes

    @property
    def max_buffered_chunks(self) -> int:
        return self._max_buffered_chunks

    def __enter__(self) -> DecodeSession:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> Literal[False]:
        if not self.closed:
            if exc_val is not None:
                self._terminate("error", primary_error=exc_val)
            else:
                self.close()
        return False

    def _terminate(
        self, status: TerminalStatus, *, reason: str | None = None,
        primary_error: BaseException | None = None,
    ) -> SessionOutcome:
        # Only lock state transitions, never a decoder or user callback. An abort
        # can withdraw a pending completion while the decoder computes its final.
        with self._terminal_lock:
            if self._outcome is not None:
                return self._outcome
            if self._pending_outcome is not None:
                if (self._events is not None and self._pending_outcome.status == "completed"
                        and status in ("cancelled", "revoked")):
                    self._pending_outcome = SessionOutcome(status, reason=reason, bytes_processed=self._bytes_processed)
                return self._pending_outcome
            if self._processing:
                if self._deferred is None:
                    self._deferred = SessionOutcome(status, reason=reason, bytes_processed=self._bytes_processed)
                return self._deferred
            self._closing = True
            self._deferred = None
            self._pending_outcome = SessionOutcome(status, reason=reason, bytes_processed=self._bytes_processed)
        final = None
        stream = self._events
        self._queue.clear()
        self._buffered_bytes = 0
        self._pending = b""
        self._on_high_water = self._on_low_water = None
        failure = primary_error
        text = ""
        try:
            if self._started:
                assert self._recognizer is not None
                self._recognizer.end_utt()
                if self._pending_outcome.status == "completed":
                    result = self._recognizer.hyp()
                    text = result.hypstr if result else ""
                    if stream is None:
                        self._pending_outcome = replace(self._pending_outcome, text=text)
                    elif self._pending_outcome.status == "completed":
                        final = stream.transcript(self._recognizer, text, True)
        except BaseException as error:
            if failure is None:
                failure = error
            else:
                _attach_secondary_note(failure, "end_utt()", error)
        finally:
            self._recognizer = None
            self._process_view = None
            try:
                if self._on_release is not None:
                    self._on_release()
                    self._release_status = "succeeded"
            except BaseException as error:
                self._release_status = "failed"
                if failure is None:
                    failure = error
                else:
                    _attach_secondary_note(failure, "on_release()", error)
            finally:
                self._on_release = None
        if (stream is not None and final is not None and failure is None
                and self._pending_outcome.status == "completed"):
            try:
                stream.send(final)
            except BaseException as error:
                failure = error
        if failure is not None and status in ("completed", "error"):
            status, text, reason = "error", "", _reason(failure)
        with self._terminal_lock:
            pending = self._pending_outcome
            if pending.status in ("cancelled", "revoked"):
                status, text, reason = pending.status, "", pending.reason
            outcome = SessionOutcome(status, text, reason, failure, self._bytes_processed)
            self._outcome = outcome
            self._pending_outcome = self._events = None
            self._closing = False
        if stream is not None:
            try:
                stream.terminal(status)
            except BaseException as error:
                if failure is None:
                    failure = error
                else:
                    _attach_secondary_note(failure, "on_event()", error)
        try:
            if self._on_terminal is not None:
                self._on_terminal(outcome)
        except BaseException as error:
            if failure is None:
                failure = error
            else:
                _attach_secondary_note(failure, "on_terminal()", error)
        finally:
            self._on_terminal = None
        if failure is not None and primary_error is None:
            raise failure
        return outcome

    def _unwind(self) -> None:
        self._processing = False
        request = self._deferred
        if request is not None:
            self._terminate(request.status, reason=request.reason)

    def _admit(self, size: int) -> bool:
        if not size:
            return True
        if (len(self._queue) >= self._max_buffered_chunks or
                (self._max_buffered_bytes is not None and self._buffered_bytes + size > self._max_buffered_bytes)):
            return False
        if self._max_bytes is not None and self._bytes_received + size > self._max_bytes:
            raise InvalidAudioError(f"Audio stream exceeded max_bytes limit ({self._max_bytes})")
        return True

    def _snapshot_input(self, chunk: bytes | bytearray | memoryview) -> bytes | None:
        # Acquiring and releasing a subclass's buffer can invoke arbitrary Python.
        # Release it before calling teardown code, including on admission failure.
        self._processing = True
        try:
            view = _pcm_buffer(chunk)
            assert isinstance(view, memoryview)
            with view:
                if self.closed or not self._admit(view.nbytes):
                    return None
                return view.tobytes()
        finally:
            self._processing = False

    def feed(self, chunk: bytes | bytearray | memoryview) -> bool:
        """Snapshot after admission. On pressure drain and retry (split oversized chunks)."""
        if self.closed or self._processing:
            self._ignored_chunks += 1
            return False
        try:
            if type(chunk) is bytes:
                data = chunk if self._admit(len(chunk)) else None
            else:
                data = self._snapshot_input(chunk)
                if self.closed:
                    self._ignored_chunks += 1
                    self._unwind()
                    return False
        except BaseException as error:
            self._invalid_chunks += 1
            self._terminate("error", primary_error=error)
            raise
        if data is None:
            self._dropped_chunks += 1
            if self._raise_on_backpressure:
                raise BackpressureError("DecodeSession buffer full")
            return False
        if not data:
            return True
        self._queue.append(data)
        queued = self._buffered_bytes + len(data)
        self._buffered_bytes = queued
        self._bytes_received += len(data)
        if queued > self._peak_bytes:
            self._peak_bytes = queued
        if len(self._queue) > self._peak_chunks:
            self._peak_chunks = len(self._queue)
        if not self._paused and self._high_water is not None and queued >= self._high_water:
            self._paused = True
            if self._on_high_water is not None:
                self._processing = True
                try:
                    self._on_high_water(queued)
                except BaseException as error:
                    self._processing = False
                    self._terminate("error", primary_error=error)
                    raise
                self._unwind()
        return True

    def _take_frame(self, remaining: int) -> tuple[bytes, int]:
        chunk = self._queue.popleft()
        size = len(chunk)
        count = 1
        if self._pending or (remaining > 1 and size < self._frame_bytes):
            parts = [self._pending, chunk]
            carry = len(self._pending)
            self._pending = b""
            while count < remaining and size + carry < self._frame_bytes:
                part = self._queue[0]
                if size + carry + len(part) > self._frame_bytes:
                    break
                parts.append(self._queue.popleft())
                size += len(part)
                count += 1
            chunk = b"".join(parts)
        self._buffered_bytes -= size
        if len(chunk) % SAMPLE_WIDTH:
            self._pending = chunk[-1:]
            chunk = chunk[:-1]
        return chunk, count

    def drain(self, max_chunks: int | None = None) -> int:
        """Decode up to max_chunks queued inputs; flush even partial frames here."""
        with self._terminal_lock:
            if self.closed or self._processing:
                return 0
            limit = len(self._queue)
            if max_chunks is not None:
                _validate_positive_int(max_chunks, "max_chunks")
                limit = min(limit, max_chunks)
            self._processing = True
        drained = 0
        before = self._bytes_processed
        try:
            while drained < limit and not self.closed:
                chunk, count = self._take_frame(limit - drained)
                drained += count
                if chunk:
                    assert self._recognizer is not None
                    self._process_calls += 1
                    _process(self._recognizer, chunk, self._process_view)
                    self._bytes_processed += len(chunk)
                if (self._paused and not self.closed and self._low_water is not None
                        and self._buffered_bytes <= self._low_water):
                    self._paused = False
                    if self._on_low_water is not None:
                        self._on_low_water(self._buffered_bytes)
            stream = self._events
            if (stream is not None and stream.emit_interim and self._bytes_processed > before
                    and not self.closed):
                assert self._recognizer is not None
                interim = stream.interim(self._recognizer)
                if interim is not None and not self.closed:
                    stream.send(interim)
        except BaseException as error:
            self._processing = False
            self._terminate("error", primary_error=error)
            raise
        self._unwind()
        return drained

    def finish(self) -> str:
        """Flush all complete samples; commit one end/hypothesis/release transition."""
        if self._outcome is not None:
            return self._outcome.text
        if self.closed or self._processing:
            return self._pending_outcome.text if self._pending_outcome else ""
        self.drain()
        if self._pending:
            error = InvalidAudioError("Expected complete 16-bit PCM samples")
            self._terminate("error", primary_error=error)
            raise error
        return self._terminate("completed").text

    def stop(self) -> SessionOutcome:
        """Flush pending audio and return the one terminal outcome."""
        self.finish()
        outcome = self._outcome or self._pending_outcome or self._deferred
        if outcome is None:
            raise RuntimeError("Cannot stop inside a processing callback")
        return outcome

    def abort(self, reason: str = "aborted") -> SessionOutcome:
        return self.cancel(reason)

    def cancel(self, reason: str | None = None) -> SessionOutcome:
        return self._terminate("cancelled", reason=reason)

    def revoke(self, reason: str = "permission-revoked") -> SessionOutcome:
        return self._terminate("revoked", reason=reason)

    def close(self) -> SessionOutcome:
        return self.cancel("closed")


def transcribe(path: str | Path, recognizer: Recognizer | None = None) -> str:
    """Transcribe a mono 16 kHz signed 16-bit PCM WAV file up to five minutes long."""
    with open(Path(path), "rb") as raw_file:
        data = _read_wav(raw_file)

    if recognizer is None:
        from pocketsphinx import Decoder

        recognizer = Decoder(samprate=SAMPLE_RATE)

    # The WAV size is bounded. Full-utterance normalization improves
    # recognition of short recordings compared with incremental decoding.
    recognizer.start_utt()
    primary_error: BaseException | None = None
    try:
        recognizer.process_raw(data, False, True)
    except BaseException as error:
        primary_error = error
        raise
    finally:
        _end_utt_safely(recognizer, primary_error)
    result = recognizer.hyp()
    return result.hypstr if result else ""


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("wav", nargs="?", type=Path)
    source.add_argument("--capabilities", action="store_true", help="Describe the default speech provider")
    args = parser.parse_args(argv)
    if args.capabilities:
        print(json.dumps(default_pocketsphinx_capabilities().to_dict(), ensure_ascii=False))
        return
    try:
        print(json.dumps({"text": transcribe(args.wav)}, ensure_ascii=False))
    except (ValueError, OSError, EOFError, wave.Error) as error:
        parser.error(str(error) or "Invalid WAV")
    except ImportError as error:
        parser.error(f"Speech recognizer dependency unavailable: {error}")
    except RuntimeError as error:
        parser.error(f"Speech recognizer failed: {error}")


if __name__ == "__main__":
    main()
