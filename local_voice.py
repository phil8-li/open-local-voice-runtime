"""Offline transcription of short clips or bounded, overlapping long-audio windows."""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from inspect import getattr_static
from itertools import accumulate
import json
from pathlib import Path
import re
import struct
import sys
from threading import RLock
from typing import Any, BinaryIO, Callable, Iterable, Literal, Protocol, Sequence, TypeGuard
import unicodedata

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
_POCKETSPHINX_NAMES = ("pocketsphinx", "pocketsphinx-en-us")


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
        declared = descriptor.get("languages")
        if type(declared) is not dict:
            declared = {}
        names = (provider, getattr_static(recognizer, "provider", None),
                 descriptor.get("name"), getattr_static(recognizer, "name", None))
        if any(type(name) is str and name.strip().lower().replace("_", "-") in _POCKETSPHINX_NAMES
               for name in names):
            # A descriptor can take a language away from the bundled model, never add a claim.
            caps = _pocketsphinx(languages)
            withdrawn = {lang: _detail(declared[lang]) for lang in caps.languages
                         if type(declared.get(lang)) is dict and declared[lang].get("status") == "unavailable"
                         and caps.supports_language(lang)}
            return replace(caps, languages={**caps.languages, **withdrawn})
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


def _well_formed(value: Any) -> Any:
    """Replace a lone surrogate, which UTF-8 cannot store, by U+FFFD. Both take three bytes in a limit."""
    if type(value) is str and not value.isascii():
        try:
            value.encode()
        except UnicodeEncodeError:
            return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return value


def _text_of(result: Hypothesis | None) -> str:
    return _well_formed(result.hypstr) if result else ""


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
        if span is None:
            return None
        word = _well_formed(item.get("word"))
        if not _fits(word, 256) or not word:
            return None
        snapshot.append({"word": word, **span})
    return {**times, "words": snapshot}


def _event_snapshot(raw: object) -> dict[str, Any] | None:
    # Only read known fields from plain data, never attributes on arbitrary objects.
    if type(raw) is not dict or type(raw.get("type")) is not str:
        return None
    kind = raw["type"]
    event: dict[str, Any] = {"type": kind}
    if "recordingId" in raw:
        tag = _well_formed(raw["recordingId"])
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
    segment, revision = _well_formed(raw.get("segmentId")), raw.get("revision")
    text, final = _well_formed(raw.get("text")), raw.get("isFinal")
    if (not _fits(segment, VOICE_STREAM_MAX_SEGMENT_ID_LENGTH) or not segment
            or not _safe_uint(revision) or not _fits(text, VOICE_STREAM_MAX_TEXT_BYTES)
            or type(final) is not bool):
        return None
    event.update(segmentId=segment, revision=int(revision), text=text, isFinal=final)
    if "detectedLanguage" in raw:
        language = _well_formed(raw["detectedLanguage"])
        if not _fits(language, VOICE_STREAM_MAX_LANGUAGE_LENGTH):
            return None
        event["detectedLanguage"] = language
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
        self._recording_id = _well_formed(recording_id)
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
    on_overflow: Literal["drop", "throw"] = "drop", join: Literal["space", "script"] = "space",
) -> dict[str, object]:
    """Replay a finite trace. Only a clean end commits the buffered finals.

    droppedSegments counts the finals above max_segments. The key exists only
    when it is not zero, and then the text is incomplete, also after a clean end.
    join="script" puts no space between two CJK characters and skips empty finals.
    """
    if abort_after_event_index is not None and not _safe_uint(abort_after_event_index):
        raise ValueError("Expected a non-negative safe abort_after_event_index")
    if join not in ("space", "script"):
        raise ValueError("Expected join to be space or script")
    recording_id = _well_formed(recording_id)
    reducer = VoiceStreamTranscriptReducer(recording_id, max_segments, on_overflow)
    rejections = {"invalid": 0, "terminal": 0, "recording-mismatch": 0,
                  "stale-or-duplicate": 0, "segment-limit": 0, "backpressure": 0}
    status, accepted, dropped = "idle", 0, 0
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
                dropped += reason == "segment-limit" and event["isFinal"]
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
    texts = [segment["text"] for segment in finals]
    return {
        **({"recordingId": recording_id} if recording_id is not None else {}),
        "status": status, "acceptedEvents": accepted, "interimHistory": history,
        "confirmedSegments": finals,
        "confirmedText": _join_transcript(texts) if join == "script" else " ".join(texts),
        "rejectedCounts": rejections, **({"droppedSegments": dropped} if dropped else {}),
    }


MAX_WAV_CHUNKS = 1024
# With resample=True: at most 4 output samples for each input frame, and no unusual header.
MIN_RESAMPLE_RATE = 4000
MAX_RESAMPLE_RATE = 768_000
MAX_RESAMPLE_CHANNELS = 32
_PCM_SUBTYPE = bytes.fromhex("0100000000001000800000aa00389b71")


def _wav_info(fp: BinaryIO, *, resample: bool = False) -> tuple[int, int, int, int]:
    """Validate even trailing chunks without materializing payloads. Return offset, size, Hz, channels."""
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
            if (not channels or not rate or bits != 16 or align != channels * 2
                    or byte_rate != rate * align):
                raise InvalidAudioError("Expected aligned 16-bit PCM")
            if resample and not MIN_RESAMPLE_RATE <= rate <= MAX_RESAMPLE_RATE:
                raise InvalidAudioError(f"Unsupported sample rate {rate} Hz: expected "
                                        f"{MIN_RESAMPLE_RATE} to {MAX_RESAMPLE_RATE} Hz")
            if resample and channels > MAX_RESAMPLE_CHANNELS:
                raise InvalidAudioError(f"Unsupported channel count {channels}: expected "
                                        f"1 to {MAX_RESAMPLE_CHANNELS}")
            if not resample and (channels, rate) != (1, SAMPLE_RATE):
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
            if not size or size % align:
                raise InvalidAudioError("Expected complete PCM frames")
            data = fp.tell(), size, rate, channels
        fp.seek(following)
    if data is None:
        raise InvalidAudioError("Missing WAV data")
    return data


def _read_wav(fp: BinaryIO) -> bytes:
    offset, size, _, _ = _wav_info(fp)
    if size > MAX_CLIP_BYTES:
        raise InvalidAudioError("Expected complete PCM samples up to five minutes")
    fp.seek(offset)
    data = fp.read(size)
    if len(data) != size:
        raise InvalidAudioError("Truncated recording")
    return data


def _pcm_blocks(fp: BinaryIO, info: tuple[int, int, int, int], frames: int) -> Iterable[bytes]:
    offset, remaining, rate, channels = info
    fp.seek(offset)
    frame_bytes = channels * SAMPLE_WIDTH
    # Use integer phase across blocks; hold the last value to the right edge.
    position = index = 0
    previous = 0
    output = bytearray()
    while remaining:
        count = min(remaining, frame_bytes * min(frames, max(1, 65536 // frame_bytes)))
        block = fp.read(count)
        if len(block) != count:
            raise InvalidAudioError("Truncated recording")
        remaining -= count
        if (rate, channels) == (SAMPLE_RATE, 1):
            yield block
            continue
        for samples in struct.iter_unpack(f"<{channels}h", block):
            current = round(sum(samples) / channels)
            while position <= index * SAMPLE_RATE:
                distance = index * SAMPLE_RATE - position
                sample = current + round((previous - current) * distance / SAMPLE_RATE)
                output.extend(struct.pack("<h", sample))
                position += rate
                if len(output) == frames * 2:
                    yield bytes(output)
                    output.clear()
            previous = current
            index += 1
    while position < index * SAMPLE_RATE:
        output.extend(struct.pack("<h", previous))
        position += rate
        if len(output) == frames * 2:
            yield bytes(output)
            output.clear()
    if output:
        yield bytes(output)


def iter_wav_pcm(path: str | Path, *, chunk_frames: int = 1600,
                 resample: bool = False) -> Iterable[bytes]:
    """Stream seekable PCM16 RIFF; opt in to channel averaging and linear resampling."""
    _validate_positive_int(chunk_frames, "chunk_frames")
    with open(path, "rb") as fp:
        yield from _pcm_blocks(fp, _wav_info(fp, resample=resample), chunk_frames)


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
    return _text_of(result)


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
        self.tag = {"recordingId": _well_formed(recording_id)} if recording_id is not None else {}
        self.metadata = {"segmentId": _well_formed(segment_id), **self.tag}
        if language is not None:
            self.metadata["detectedLanguage"] = _well_formed(language)
        self.emit_interim = emit_interim is not False
        self.revision = 0
        self.last_text = ""

    def transcript(self, recognizer: Recognizer, text: str, final: bool) -> dict[str, object] | None:
        text = _well_formed(text)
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

    If on_release raises after the text is final, finish() raises that error and
    outcome keeps the text beside it. With on_event the final and the end event are
    sent and the status is "completed". Without it the status is "error", as in 0.1.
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
        release_error: BaseException | None = None
        text = ""
        try:
            if self._started:
                assert self._recognizer is not None
                self._recognizer.end_utt()
                if self._pending_outcome.status == "completed":
                    result = self._recognizer.hyp()
                    text = _text_of(result)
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
                    release_error = error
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
                if release_error is not None:
                    _attach_secondary_note(failure, "on_release()", release_error)
        if failure is not None and status in ("completed", "error"):
            status, text, reason = "error", "", _reason(failure)
        elif release_error is not None:
            # The text is final and the device is a separate problem: report the error, keep the text.
            failure = release_error
            if status == "completed":
                reason = _reason(failure)
                if stream is None:
                    status = "error"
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

    def partial(self) -> str:
        """Read a provisional hypothesis after drain, only for engines supporting mid-utterance hyp()."""
        with self._terminal_lock:
            if self.closed or self._processing or not self._bytes_processed:
                return ""
            self._processing = True
        try:
            assert self._recognizer is not None
            result = self._recognizer.hyp()
            text = _text_of(result)
        except BaseException as error:
            self._processing = False
            self._terminate("error", primary_error=error)
            raise
        self._unwind()
        return "" if self.closed else text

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
    return _text_of(result)


@dataclass(frozen=True)
class SampleRange:
    """Half-open interval on the normalized 16 kHz timeline."""
    start_sample: int
    end_sample: int


@dataclass(frozen=True)
class AudioGap(SampleRange):
    reason: str
    retry_hint: str


@dataclass(frozen=True)
class TimedWord(SampleRange):
    """Times relative to the analysis window on input; absolute on commit.

    Include any leading whitespace in text. An optional event_id identifies one
    acoustic occurrence across overlapping requests, not a lexical word type.
    """
    text: str
    event_id: str | None = None


class SegmentRecognizer(Protocol):
    def recognize(self, pcm: bytes, *, initial_prompt: str) -> Iterable[TimedWord]: ...


class PocketSphinxRecognizer:
    """Reuse a local English decoder; its default frame clock is 100 Hz."""

    def __init__(self, *, fast: bool = False) -> None:
        from pocketsphinx import Decoder
        # Narrower first-pass search only. Opt in: this can degrade accuracy.
        options = dict(fwdflat=False, bestpath=False, maxhmmpf=500, maxwpf=5) if fast else {}
        self.decoder = Decoder(samprate=SAMPLE_RATE, frate=100, **options)

    def recognize(self, pcm: bytes, *, initial_prompt: str) -> Iterable[TimedWord]:
        decoder = self.decoder
        decoder.start_utt()
        primary = None
        try:
            decoder.process_raw(pcm, False, True)
        except BaseException as error:
            primary = error
            raise
        finally:
            _end_utt_safely(decoder, primary)
        if decoder.hyp() is None:
            return
        for item in decoder.seg():
            if item.word.startswith(("<", "[")):
                continue
            start = item.start_frame * 160
            end = min(len(pcm) // 2, (item.end_frame + 1) * 160)
            if start < end:
                yield TimedWord(start, end, " " + item.word.split("(")[0])


class FasterWhisperRecognizer:
    """Optional CPU INT8 adapter. Only use already-installed models and tokenizers."""

    def __init__(self, model: str = "base", *, language: str | None = None,
                 cpu_threads: int = 4, use_prompt: bool = False) -> None:
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model
        _validate_positive_int(cpu_threads, "cpu_threads")
        path = Path(model)
        if not path.is_dir():
            path = Path(download_model(model, local_files_only=True))
        # Without this file some versions fall back to Tokenizer.from_pretrained.
        if not (path / "tokenizer.json").is_file():
            raise FileNotFoundError("Install the model's tokenizer.json locally")
        self.model = WhisperModel(str(path), device="cpu", compute_type="int8",
                                  cpu_threads=cpu_threads, local_files_only=True)
        self.language = language
        # Text feedback can amplify a hallucination across every later window.
        # Acoustic overlap is always available; text carry is a separate opt-in.
        self.use_prompt = use_prompt

    def recognize(self, pcm: bytes, *, initial_prompt: str) -> Iterable[TimedWord]:
        import numpy as np
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        segments, _ = self.model.transcribe(
            samples, language=self.language,
            initial_prompt=(initial_prompt or None) if self.use_prompt else None,
            vad_filter=True, no_speech_threshold=0.6, word_timestamps=True,
            condition_on_previous_text=False, beam_size=1, temperature=0.0,
        )
        for segment in segments:
            for word in segment.words or ():
                start = max(0, min(len(samples) - 1, round(word.start * SAMPLE_RATE)))
                end = min(len(samples), max(start + 1, round(word.end * SAMPLE_RATE)))
                yield TimedWord(start, end, word.word)


# The high byte that a quiet sample has beside each low byte. No quiet sample has a low byte marked 1.
_QUIET_HIGH = bytes(0 if low < 96 else 255 if low > 160 else 1 for low in range(256))


def _quiet(pcm: bytes | bytearray) -> bool:
    # A low peak gate on *new* audio, never on context reused from a prior turn.
    # Quiet is -95 to 95. Comparing whole byte strings avoids one object for each
    # sample, and speech ends the search in its first loud block.
    for start in range(0, len(pcm), 6400):
        block = pcm[start:start + 6400]
        high = block[::2].translate(_QUIET_HIGH)
        if high != block[1::2] or 1 in high:
            return False
    return True


class AudioSegmenter:
    """Choose a recent 200 ms pause, or rotate at the hard analysis limit."""

    def __init__(self, segment_seconds: float = 30, overlap_seconds: float = 1) -> None:
        for value in (segment_seconds, overlap_seconds):
            if (isinstance(value, bool) or not isinstance(value, (float, int))
                    or not 0 <= value <= MAX_CLIP_SECONDS):
                raise ValueError("Durations must be finite and between 0 and 300 seconds")
        self.limit = round(segment_seconds * SAMPLE_RATE)
        self.overlap = round(overlap_seconds * SAMPLE_RATE)
        if not self.limit or 2 * self.overlap > self.limit:
            raise ValueError("Use a positive segment and at most half a segment of overlap")

    def split(self, pcm: bytearray) -> int:
        """Return a non-overlapping commit size in samples; pcm excludes context."""
        end = min(self.limit, len(pcm) // 2)
        frame = SAMPLE_RATE // 50
        quiet = 0
        for pos in range(end, max(end * 3 // 4, end - 3 * SAMPLE_RATE), -frame):
            if pos < frame:
                break
            quiet = quiet + 1 if _quiet(pcm[2 * (pos - frame):2 * pos]) else 0
            if quiet == 10:
                return pos + 4 * frame
        return end


@dataclass(frozen=True)
class SegmentResult(SampleRange):
    segment_index: int
    text: str
    words: tuple[TimedWord, ...]


@dataclass(frozen=True)
class LongAudioProgress:
    state: Literal["recording", "completed", "recoverable", "failed", "cancelled"]
    input_range: SampleRange
    confirmed_range: SampleRange
    pending_tail_range: SampleRange
    segment_index: int
    gaps: tuple[AudioGap, ...]
    text: str
    retry_from_sample: int
    reason: str | None
    # Bytes after the last whole sample: 1 when the audio ended inside a sample.
    trailing_bytes: int = 0


_KEPT_BYTES = 60 * SAMPLE_RATE * SAMPLE_WIDTH  # Refused audio that a paused session compares.


def _is_cjk(char: str) -> bool:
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


def _join_transcript(parts: Iterable[str]) -> str:
    """Join finals. No space between two CJK characters; one space at every other border."""
    pieces: list[str] = []
    for part in parts:
        if part:
            if pieces and not (_is_cjk(pieces[-1][-1]) and _is_cjk(part[0])):
                pieces.append(" ")
            pieces.append(part)
    return "".join(pieces)


def _word_key(text: str) -> str:
    """What two readings of one word share: letters, marks and digits, without case and width."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in folded if unicodedata.category(char)[0] in "LMN") or folded.strip()


def _heard_again(committed: Sequence[TimedWord], held: Sequence[TimedWord],
                 heard: Sequence[TimedWord]) -> set[int]:
    """Find the heard words that are committed already. All lists are in time order.

    A pair needs equal text and common time. Pairs are one to one and in order, and
    the set of pairs with the most common time wins: in "no no no" each "no" finds
    itself, and one more "no" after them finds nothing. When two heard words can be
    the same committed one, the later is new: a repeat is visible, a lost word is not.
    A held word was heard behind the cut and is not committed. It takes part with any
    text, because it can be a piece, and what it pairs with is new.
    """
    first = (*committed, *held)
    old_keys = [_word_key(word.text) for word in committed]
    new_keys = [_word_key(word.text) for word in heard]

    def common(row: int, at: int, slack: int = 0) -> int:
        """Samples that both share. With slack, words that miss each other by less also count."""
        old, new = first[row], heard[at]
        if row < len(committed):
            both = old.event_id is not None and new.event_id is not None
            if old.event_id != new.event_id if both else old_keys[row] != new_keys[at]:
                return 0
        return max(0, min(old.end_sample, new.end_sample) + slack
                   - max(old.start_sample, new.start_sample))

    # Only words that share time are compared. The rest of a line repeats the best value so far.
    starts = [word.start_sample for word in heard]
    ends = list(accumulate((word.end_sample for word in heard), max))
    best = [[0] * (len(heard) + 1)]
    for row, old in enumerate(first):
        above, line = best[-1], best[-1][:]
        at = bisect_right(ends, old.start_sample)
        while at < len(heard) and starts[at] < old.end_sample:
            line[at + 1] = max(line[at], above[at + 1], above[at] + common(row, at))
            at += 1
        stop = bisect_left(above, line[at], at + 1)
        line[at + 1:stop] = [line[at]] * (stop - at - 1)
        best.append(line)
    partner = {}
    row, at = len(first), len(heard)
    while row and at:
        if best[row][at] == best[row - 1][at]:
            row -= 1
        elif best[row][at] == best[row][at - 1]:
            at -= 1
        else:
            row, at = row - 1, at - 1
            partner[at] = row
    again = set()
    for at in sorted(at for at, row in partner.items() if row < len(committed)):
        earlier = next((free for free in range(at) if free not in partner and free not in again
                        and common(partner[at], free, 2400)), at)  # 150 ms.
        again.add(earlier)
    return again


class _InvalidRecognition(ValueError):
    """An engine returned something else than words inside its audio."""


class LongAudioSession:
    """Single-owner synchronous PCM16 stream. No logging, disk spool or network.

    Check the byte count returned by feed. After a transient failure resume()
    retries buffered audio; re-offer only the unconsumed suffix. A new session
    instead needs source replay from retry_from_sample. Use collect_text=False
    with an on_segment sink to bound even transcript memory.

    Each window hears the end of the last one again. A word is left out only when
    its text and its time match a committed word, so a real repeat stays.
    """

    def __init__(self, recognizer: SegmentRecognizer | None = None, *,
                 segment_seconds: float = 30, overlap_seconds: float = 1,
                 on_segment: Callable[[SegmentResult], None] | None = None,
                 collect_text: bool = True) -> None:
        self.segmenter = AudioSegmenter(segment_seconds, overlap_seconds)
        self._recognizer = recognizer if recognizer is not None else PocketSphinxRecognizer()
        self._on_segment = on_segment
        self._parts = [] if collect_text else None
        self._text = ""  # The first _joined parts. progress() adds only the new ones.
        self._joined = 0
        self._pending = bytearray()
        self._context = b""
        self._prompt = ""
        self._ids: set[str] = set()
        self._recent: tuple[TimedWord, ...] = ()  # Committed words that the overlap can repeat.
        self._held: tuple[TimedWord, ...] = ()  # Words behind the last cut. The next window hears them again.
        # Audio that a pause refused, kept until the host has sent it again. See _offer().
        self._refused = bytearray()  # At most one minute.
        self._unheard: list[tuple[int, int, int]] = []  # Its chunks: start, end, and the place in _heard to look from.
        self._heard = bytearray()  # What was consumed since. At most two minutes and one window.
        self._sought = 0  # The first chunk does not begin before this place in _heard.
        self._base = self._tail = 0  # Where _refused begins and where the refused audio ends, in bytes.
        self._late: bytes | None = None  # The last chunk that did not fit in _refused. Such chunks are only counted.
        self._guess = self._counted = 0  # The highest _tail, and the highest one with a count in it.
        self._trailing = 0
        self._confirmed = self._offered = self._index = 0
        self._state = "recording"
        self._reason = None
        self._busy = False

    def progress(self) -> LongAudioProgress:
        end = (max(self._offered, self._guess) + self._trailing) // 2
        tail = SampleRange(self._confirmed, end)
        gaps = ()
        if self._reason is not None and self._confirmed < end:
            hint = ("Resume and resend unconsumed bytes, or replay from retry_from_sample"
                    if self._state == "recoverable"
                    else "Start a fresh session and replay from retry_from_sample")
            gaps = (AudioGap(self._confirmed, end, self._reason, hint),)
        if self._parts and self._joined < len(self._parts):
            self._text = _join_transcript([self._text, *self._parts[self._joined:]])
            self._joined = len(self._parts)
        return LongAudioProgress(self._state, SampleRange(0, end), SampleRange(0, self._confirmed),
                                 tail, self._index, gaps, self._text,
                                 self._confirmed, self._reason, self._trailing)

    def _end(self, state: str, reason: str | None = None) -> None:
        self._state, self._reason = state, reason
        self._pending.clear()
        self._context = b""
        self._prompt = ""
        self._ids.clear()
        self._recent = self._held = ()
        self._forget()
        self._recognizer = self._on_segment = None
        if state == "cancelled":
            self._parts, self._text = None, ""

    def interrupt(self, reason: str, *, recoverable: bool = True) -> LongAudioProgress:
        """Host signal. Pause the source during downtime; never invent missing samples."""
        if self._state in ("recording", "recoverable"):
            if recoverable:
                self._state, self._reason = "recoverable", reason
            else:
                self._end("failed", reason)
        return self.progress()

    def _words(self, pcm: bytes) -> tuple[TimedWord, ...]:
        origin = self._confirmed - len(self._context) // 2
        heard = []
        for word in self._recognizer.recognize(pcm, initial_prompt=self._prompt):
            if (not isinstance(word, TimedWord) or type(word.start_sample) is not int
                    or type(word.end_sample) is not int or not isinstance(word.text, str)
                    or not 0 <= word.start_sample < word.end_sample <= len(pcm) // 2
                    or (word.event_id is not None and not isinstance(word.event_id, str))):
                raise _InvalidRecognition("Invalid timed recognition result")
            heard.append(replace(word, text=_well_formed(word.text), start_sample=origin + word.start_sample,
                                 end_sample=origin + word.end_sample))
        # The word's right edge owns the commit. Never de-duplicate by text alone.
        words = [word for word in heard if word.end_sample > self._confirmed]
        known = max((word.end_sample for word in (*self._recent, *self._held)), default=0)
        if self._recent and any(word.start_sample < known for word in words):
            # Words before the cut take part, so that each one uses up its own first reading.
            near = sorted((word for word in heard if word.start_sample < known),
                          key=lambda word: word.start_sample)
            again = {id(near[at]) for at in _heard_again(self._recent, self._held, near)}
            words = [word for word in words if id(word) not in again]
        ids = set(self._ids)
        fresh = []
        for word in words:
            if word.event_id is not None:
                if word.event_id in ids:
                    continue
                ids.add(word.event_id)
            fresh.append(replace(word, start_sample=max(self._confirmed, word.start_sample)))
        return tuple(sorted(fresh, key=lambda word: word.start_sample))

    def _commit(self, size: int, *, final: bool = False) -> None:
        start = self._confirmed
        forced = not final and size * 2 == len(self._pending)
        new = bytes(self._pending[:size * 2])
        pcm = self._context + new
        self._busy = True
        try:
            try:
                words = () if _quiet(new) else self._words(pcm)
            except Exception as error:
                if self._state == "recording":
                    reason = ("invalid-engine-result" if isinstance(error, _InvalidRecognition)
                              else type(error).__name__)
                    self.interrupt(reason, recoverable=isinstance(error, (ConnectionError, TimeoutError)))
                return
            if self._state != "recording":  # Reentrant cancellation wins over late results.
                return
            missed = [held for held in self._held if not any(
                word.start_sample < held.end_sample and held.start_sample < word.end_sample for word in words)]
            held = tuple(word for word in missed if word.start_sample >= start + size)
            if missed:  # Heard once before the cut moved, and not by this window: keep the first reading.
                words = tuple(sorted((*words, *(
                    replace(word, end_sample=min(start + size, word.end_sample)) for word in missed
                    if word.start_sample < start + size)), key=lambda word: word.start_sample))
            if forced and words:
                # A word that touches a forced cut can be a piece. Cut before it, and hold this
                # reading until the next window hears the whole word. Times that move between
                # two passes can still leave a word out or, rarely, write it twice.
                cut = start + size
                last = max(words, key=lambda word: (word.end_sample, word.start_sample))
                if (cut - last.end_sample <= 320
                        and last.end_sample - last.start_sample >= 640
                        and last.start_sample > start + size // 2):
                    cut = last.start_sample
                    size = cut - start
                    held = (*held, *(word for word in words if word.start_sample >= cut))
                    words = tuple(replace(word, end_sample=min(cut, word.end_sample))
                                  for word in words if word.start_sample < cut)
                    pcm = pcm[:len(self._context) + size * 2]
            text = "".join(word.text for word in words).strip()
            result = SegmentResult(start, start + size, self._index, text, words)
            self._prompt = text[-160:]
            overlap = self.segmenter.overlap
            self._context = pcm[-2 * overlap:] if overlap else b""
            known = start + size - overlap
            self._recent = tuple(word for word in (*self._recent, *words) if word.end_sample > known)
            self._ids = {word.event_id for word in (*self._recent, *words) if word.event_id is not None}
            self._held = held
            del self._pending[:size * 2]
            # Stage before calling the sink: a synchronous pause must observe the
            # new cursor, and resume must not deliver this same segment again.
            if self._parts is not None and text:
                self._parts.append(text)
            self._confirmed += size
            self._index += 1
            if self._on_segment is not None:
                try:
                    self._on_segment(result)
                except BaseException:
                    # A sink may have had side effects. Roll back the reported
                    # prefix, but do not automatically retry an ambiguous write.
                    self._confirmed = start
                    self._index = result.segment_index
                    if self._parts is not None and text:
                        self._parts.pop()
                        self._text, self._joined = "", 0
                    raise
        except BaseException:
            if self._state in ("recording", "recoverable"):
                self._end("failed", "interrupted")
            raise
        finally:
            self._busy = False

    def _full(self) -> bool:
        return len(self._context) + len(self._pending) == self.segmenter.limit * 2

    def _next_byte(self) -> int:
        return 2 * self._confirmed + len(self._pending)

    def _forget(self) -> None:
        self._refused.clear()
        self._unheard.clear()
        self._heard.clear()
        self._sought = 0
        self._late = None

    def _place(self, data: bytes) -> int:
        """Where data begins in the refused audio. At its end when it looks new."""
        kept = self._refused
        first = self._unheard[0][0] if self._unheard else 0
        at = kept.find(data, first)
        if at >= 0:
            return at
        at = max(first, len(kept) - len(data))
        for _ in range(64):  # Silence begins alike everywhere, so do not try every place.
            at = kept.find(data[:16], at)
            if at < 0:
                break
            if data.startswith(kept[at:]):
                return at
            at += 1
        return len(kept)

    def _offer(self, data: bytes) -> None:
        """Remember refused audio. The host may offer it again in any order and in other pieces.

        How far the audio reaches is a guess: the bytes cannot tell a second of silence
        from a retry of the last one. So the guess is only for progress(). What finish()
        needs is certain: each refused chunk must be in the audio that was consumed later.
        """
        size = len(data)
        if not size:
            return
        if not self._unheard:
            self._base = self._tail = self._next_byte()
        kept = self._refused
        at = self._place(data)
        if self._late is None or at < len(kept):
            self._tail = max(self._tail, self._base + at + size)
        else:
            self._tail += size - (len(self._late) if data.startswith(self._late) else 0)
        self._guess = max(self._guess, self._tail)
        rest = data[len(kept) - at:]
        if len(kept) + len(rest) > _KEPT_BYTES and self._unheard:
            done = self._unheard[0][0]  # Consumed already.
            del kept[:done]
            self._unheard = [(start - done, end - done, since) for start, end, since in self._unheard]
            self._base, at = self._base + done, at - done
        room = _KEPT_BYTES - len(kept)
        kept += rest[:room]
        if len(rest) > room:
            self._late = data if size <= _KEPT_BYTES else b""
            self._counted = self._guess
        end = min(at + size, len(kept))
        # No chunk is inside another one, so starts and ends are both in order.
        chunks = self._unheard
        place = bisect_right(chunks, at, key=lambda chunk: chunk[0])
        if at < end and not (place and chunks[place - 1][1] >= end):
            before = place - (place > 0 and chunks[place - 1][0] == at)
            after = place
            while after < len(chunks) and chunks[after][1] <= end:
                after += 1
            chunks[before:after] = [(at, end, len(self._heard))]
            if not before:
                self._sought = len(self._heard)

    def _consumed(self, piece: bytes | memoryview) -> None:
        """Compare consumed audio with the refused chunks. A host that sends them in order needs no more."""
        heard, chunks = self._heard, self._unheard
        heard += piece
        done = 0
        for start, end, since in chunks:
            at = max(self._sought, since)
            if len(heard) - at < end - start:
                break
            found = heard.find(self._refused[start:end], at)
            if found < 0:
                self._sought = len(heard) - (end - start) + 1
                break
            self._sought = found
            done += 1
        del chunks[:done]
        if chunks and len(heard) > 2 * _KEPT_BYTES:
            self._search()
            # A chunk that comes later can begin in the end of what was consumed.
            old = max(0, len(heard) - max((end - start for start, end, _ in chunks), default=0))
            del heard[:old]
            self._sought = max(0, self._sought - old)
            self._unheard = [(start, end, max(0, since - old)) for start, end, since in chunks]
        self._settle()

    def _search(self) -> None:
        """Look for each refused chunk in all that was consumed after it."""
        left, last = [], 0
        for start, end, since in self._unheard:
            chunk = self._refused[start:end]
            found = self._heard.find(chunk, max(last, since))
            if found < 0:
                found = self._heard.find(chunk, since)
            if found < 0:
                left.append((start, end, since))
            else:
                last = found
        self._unheard[:] = left
        self._sought = 0

    def _settle(self) -> None:
        if not self._unheard:  # All of it came back. Nothing is left to guess, only what was counted.
            self._forget()
            self._guess = self._counted = self._counted if self._counted > self._next_byte() else 0

    def feed(self, pcm: bytes | bytearray | memoryview, *, start_sample: int | None = None) -> int:
        """Return bytes consumed. Stop on a short return, or on a non-recording state.

        While paused, or after a short return, the host must keep what was not
        consumed and offer it again. Pieces can have other sizes, and a paused session
        accepts them in any order. Audio that never comes back is a gap in finish():
        the session looks for the bytes of each refused chunk in what it consumed later.
        So a chunk that is equal to later audio, for example digital silence, is not
        missed. Only the first minute of refused audio is compared, which holds up to
        6 MB until it came back. Later chunks are counted, and there a repeat of an older
        one can count twice.

        start_sample is the exact answer: the position of pcm[0] in the recording.
        Audio that was already fed is dropped and counts as consumed, and half a sample
        at that position is replaced. Audio after a missing part is refused until the
        missing part arrives. finish(end_sample=) is the exact end.
        """
        if start_sample is not None and (type(start_sample) is not int or start_sample < 0):
            raise ValueError("Expected start_sample to be a non-negative integer")
        if self._busy or self._state not in ("recording", "recoverable"):
            return 0
        try:
            data = _pcm_buffer(pcm)
            if isinstance(data, memoryview):
                with data:
                    data = data.tobytes()
        except (ValueError, BufferError, TypeError) as error:
            self._end("failed", "invalid-pcm")
            raise InvalidAudioError("Expected bytes-like PCM chunks") from error
        source = memoryview(data)
        pos = 0
        if start_sample is not None:
            self._offered = max(self._offered, 2 * start_sample + len(source))
            ahead = start_sample - self._next_byte() // 2
            if self._state == "recoverable" or ahead > 0:
                return 0
            pos = min(-2 * ahead, len(source))
            if pos < len(source) and len(self._pending) % 2:
                self._pending.pop()  # Half a sample. It comes again as a whole one.
                del self._heard[-1:]
        elif self._state == "recoverable":
            self._offer(data)
            return 0
        else:
            self._offered = max(self._offered, self._next_byte() + len(source))
        while pos < len(source) and self._state == "recording":
            room = 2 * self.segmenter.limit - len(self._context) - len(self._pending)
            take = min(room, len(source) - pos)
            self._pending.extend(source[pos:pos + take])
            if self._unheard:
                self._consumed(source[pos:pos + take])
            pos += take
            if self._full():
                self._commit(self.segmenter.split(self._pending))
        if pos < len(source) and self._state == "recoverable" and start_sample is None:
            self._offer(bytes(source[pos:]))
        return pos

    def resume(self) -> LongAudioProgress:
        if self._state == "recoverable" and not self._busy:
            self._state, self._reason = "recording", None
            if self._full():
                self._commit(self.segmenter.split(self._pending))
        return self.progress()

    def finish(self, *, end_sample: int | None = None) -> LongAudioProgress:
        """Wait for the last commit. Never turn a failed/paused stream into success.

        "completed" means that the confirmed range reaches the end of the recording.
        end_sample is that end when the source knows it. It replaces the count of
        refused audio after the first minute. A session that got no audio cannot tell an
        empty recording from a source that never started: it stays recoverable, as in
        TypeScript, unless end_sample=0 confirms it.
        """
        if end_sample is not None and (type(end_sample) is not int or end_sample < 0):
            raise ValueError("Expected end_sample to be a non-negative integer")
        if self._state in ("recording", "recoverable"):
            self._offered = max(self._offered, 2 * (end_sample or 0))
        if self._state == "recording" and not self._busy:
            self._search()
            if end_sample is not None:
                self._counted = 0  # The exact end replaces a count.
            self._settle()
            missing = last = 0
            for start, end, _ in self._unheard:
                missing, last = missing + end - max(start, last), end
            if missing:
                self._guess = max(self._guess, self._next_byte() + missing)
            reach = max(self._offered, self._guess)
            if reach > self._next_byte() or (not reach and end_sample is None):
                return self.interrupt("missing-input")
            if len(self._pending) % 2:
                self._trailing = 1
                self._end("failed", "incomplete-sample")
            elif self._pending:
                self._commit(len(self._pending) // 2, final=True)
            if self._state == "recording":
                self._end("completed")
        return self.progress()

    def cancel(self) -> LongAudioProgress:
        if self._state in ("recording", "recoverable"):
            self._end("cancelled", "cancelled")
        return self.progress()

    def close(self) -> None:
        self.cancel()
        self._parts, self._text = None, ""


def transcribe_long_audio(path: str | Path, recognizer: SegmentRecognizer | None = None, *,
                          segment_seconds: float = 30, overlap_seconds: float = 1,
                          resample: bool = False, collect_text: bool = True,
                          on_segment: Callable[[SegmentResult], None] | None = None) -> LongAudioProgress:
    """Validate first. On engine failure report the entire unread file tail too.

    The session ends with this call. "recoverable" means that the same file can
    succeed later: call again, or feed a new LongAudioSession from retry_from_sample.
    """
    with open(path, "rb") as fp:
        info = _wav_info(fp, resample=resample)
        _, size, rate, channels = info
        frames = size // (2 * channels)
        session = LongAudioSession(recognizer, segment_seconds=segment_seconds,
                                   overlap_seconds=overlap_seconds, on_segment=on_segment,
                                   collect_text=collect_text)
        session._offered = 2 * ((frames * SAMPLE_RATE + rate - 1) // rate)
        try:
            blocks = iter(_pcm_blocks(fp, info, 1600))
            while session._state == "recording":
                try:
                    block = next(blocks, None)
                except (OSError, InvalidAudioError) as error:
                    return session.interrupt(type(error).__name__, recoverable=False)
                if block is None:
                    break
                session.feed(block)
            result = session.finish()
            if result.state == "recoverable":
                hint = ("Call transcribe_long_audio again, or replay the file from retry_from_sample "
                        "in a new LongAudioSession")
                result = replace(result, gaps=tuple(replace(gap, retry_hint=hint) for gap in result.gaps))
            return result
        finally:
            session.close()


# Folders of a path. A name has no slash and no quote, except an apostrophe inside a word, and does not end in a space.
_FOLDERS = r"(?:(?:[^\\/:*?\"'<>|\n]|(?<=\w)'(?=\w))+(?<!\s)[\\/]+)+"
_FOLDER_PATHS = re.compile("|".join((
    r"(?:[A-Za-z]:|~)?[\\/]+" + _FOLDERS,  # /a/b c/file, C:\a\file, ~/a/file
    # Relative: a/b/file, ../a/file, 'a b/file'. Not one plain word before another, as in "read/write" and "HTTP/1.1".
    r"(?![^\W\d_]+[\\/](?![^\s\\/]*\.[A-Za-z])[^\s\\/]*(?!\S))(?![\[{`])"
    r"(?:(?<=[\"'`])(?<!\w[\"'`])" + _FOLDERS + r"|(?:[^\s\\/:*?\"'<>|()=,;]+[\\/]+)+)",
)).join((r"(?<![^\s\"'`(\[{<=:,;|])(?:", ")")))  # A path begins a word.


def _without_folders(text: str) -> str:
    """Keep file names, not the folders before them: error lines end up in logs.

    Folder names can hold spaces, so words between a path and a later slash can go too.
    """
    return _FOLDER_PATHS.sub("", text)


class _CommandError(Exception):
    """One line for the user: what is wrong and what helps."""


def _load_whisper(model: str, language: str | None) -> FasterWhisperRecognizer:
    try:
        # Whisper knows languages, not regions: "en-US" is "en".
        return FasterWhisperRecognizer(model, language=re.split("[-_]", language)[0].lower() if language else None)
    except ImportError:
        raise _CommandError("Speech recognizer dependency unavailable. "
                            'Fix: pip install "faster-whisper>=1.2.1,<2"') from None
    except Exception:
        name = re.split(r"[\\/]", model.rstrip("\\/"))[-1]
        raise _CommandError(f"Cannot load the faster-whisper model {name!r}. Fix: download it first, with its "
                            "tokenizer.json, or give its folder with --model") from None


def _transcribe_command(args: argparse.Namespace) -> None:
    whisper = args.recognizer == "faster-whisper"
    if not whisper and (args.language or "en").lower().replace("_", "-") not in ("en", "en-us"):
        raise _CommandError("The bundled PocketSphinx model supports English only. "
                            "Fix: use --long --recognizer faster-whisper for other languages")
    if not args.long and (whisper or args.resample):
        raise _CommandError("Use --long for alternate models or formats")
    if args.long:
        try:
            AudioSegmenter(args.segment_seconds, args.overlap_seconds)
        except ValueError as error:
            raise _CommandError(f"{error}. Fix: change --segment-seconds or --overlap-seconds") from None
    try:
        if not args.long:
            print(json.dumps({"text": transcribe(args.wav)}, ensure_ascii=False))
            return
        engine = _load_whisper(args.model, args.language) if whisper else None
        result = transcribe_long_audio(args.wav, engine, segment_seconds=args.segment_seconds,
                                       overlap_seconds=args.overlap_seconds, resample=args.resample)
    except InvalidAudioError as error:
        fix = ("use --long --resample" if str(error).startswith("Expected mono 16 kHz") else
               "use --long" if "five minutes" in str(error) else "save it as a 16-bit PCM WAV file")
        raise _CommandError(f"{args.wav.name}: {error}. Fix: {fix}") from None
    except ImportError:
        raise _CommandError("Speech recognizer dependency unavailable. "
                            'Fix: pip install "pocketsphinx>=5.0.4,<6"') from None
    except OSError as error:
        raise _CommandError(f"Cannot read {args.wav.name}: {error.strerror or type(error).__name__}. "
                            "Fix: check the path and the permission") from None
    except RuntimeError as error:
        raise _CommandError(f"Speech recognizer failed: {_without_folders(str(error))}. "
                            "Fix: install its model again, or use another --recognizer") from None
    except ValueError:
        raise _CommandError("Speech recognizer failed: it refused the audio. Fix: use another --recognizer") from None
    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False))
    if result.state != "completed":
        raise _CommandError(f"Incomplete transcription: {result.reason}; retry at sample {result.retry_from_sample}. "
                            "Fix: run the command again; if it stops at the same place, use another --recognizer")
    if not args.json:
        print(result.text)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("wav", nargs="?", type=Path)
    source.add_argument("--capabilities", action="store_true", help="Describe the default speech provider")
    parser.add_argument("--long", action="store_true", help="enable bounded segment rotation")
    parser.add_argument("--segment-seconds", type=float, default=30)
    parser.add_argument("--overlap-seconds", type=float, default=1)
    parser.add_argument("--recognizer", choices=("pocketsphinx", "faster-whisper"), default="pocketsphinx")
    parser.add_argument("--model", default="base", help="local faster-whisper directory or cache name")
    parser.add_argument("--language", help="language code, e.g. en-US, or zh with faster-whisper (auto if omitted)")
    parser.add_argument("--resample", action="store_true", help="downmix and linearly resample PCM16")
    parser.add_argument("--json", action="store_true", help="include progress in long-mode output")
    args = parser.parse_args(argv)
    if args.capabilities:
        if args.long or args.resample or args.language is not None or args.recognizer != "pocketsphinx":
            parser.error("--capabilities cannot be combined with transcription flags")
        print(json.dumps(default_pocketsphinx_capabilities().to_dict(), ensure_ascii=False))
        return
    try:
        _transcribe_command(args)
    except _CommandError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
