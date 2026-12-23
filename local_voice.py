"""Offline transcription of short clips or bounded, overlapping long-audio windows."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass, replace
from inspect import getattr_static
import json
from pathlib import Path
import struct
import sys
from typing import BinaryIO, Callable, Iterable, Literal, Protocol, Sequence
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


MAX_WAV_CHUNKS = 1024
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
    # Probe once per utterance, without synthesizing a method through __getattr__
    # (e.g. a forwarding adapter or Mock) or evaluating an unrelated property.
    declared = getattr_static(recognizer, "process_view", None)
    if declared is None or isinstance(declared, property):
        return None
    try:
        method = object.__getattribute__(recognizer, "process_view")
    except AttributeError:
        return None
    return method if callable(method) else None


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


class DecodeSession:
    """Single-owner bounded PCM queue. Never call concurrently from multiple threads.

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
            recognizer.start_utt()
            self._started = True
            self._process_view = _view_sink(recognizer)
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
        if self._outcome is not None:
            return self._outcome
        if self._pending_outcome is not None:
            return self._pending_outcome
        if self._processing:
            if self._deferred is None:
                self._deferred = SessionOutcome(status, reason=reason, bytes_processed=self._bytes_processed)
            return self._deferred

        # Claim teardown before touching any external code, including __str__.
        self._closing = True
        self._deferred = None
        self._pending_outcome = SessionOutcome(status, reason=reason, bytes_processed=self._bytes_processed)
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
                if status == "completed":
                    result = self._recognizer.hyp()
                    text = result.hypstr if result else ""
                    self._pending_outcome = replace(self._pending_outcome, text=text)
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
                if failure is not None and status in ("completed", "error"):
                    status, text, reason = "error", "", _reason(failure)
                outcome = SessionOutcome(status, text, reason, failure, self._bytes_processed)
                self._outcome = outcome
                self._pending_outcome = None
                self._closing = False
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
        if self.closed or self._processing:
            return 0
        limit = len(self._queue)
        if max_chunks is not None:
            _validate_positive_int(max_chunks, "max_chunks")
            limit = min(limit, max_chunks)
        drained = 0
        self._processing = True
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
        except BaseException as error:
            self._processing = False
            self._terminate("error", primary_error=error)
            raise
        self._unwind()
        return drained

    def partial(self) -> str:
        """Read a provisional hypothesis after drain, only for engines supporting mid-utterance hyp()."""
        if self.closed or self._processing or not self._bytes_processed:
            return ""
        self._processing = True
        try:
            assert self._recognizer is not None
            result = self._recognizer.hyp()
            text = result.hypstr if result else ""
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


def _quiet(pcm: bytes | bytearray) -> bool:
    # A low peak gate on *new* audio, never on context reused from a prior turn.
    if sys.byteorder == "little":
        samples = memoryview(pcm).cast("h")
        return max(samples, default=0) < 96 and min(samples, default=0) > -96
    return all(abs(value) < 96 for value, in struct.iter_unpack("<h", pcm))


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


class LongAudioSession:
    """Single-owner synchronous PCM16 stream. No logging, disk spool or network.

    Check the byte count returned by feed. After a transient failure resume()
    retries buffered audio; re-offer only the unconsumed suffix. A new session
    instead needs source replay from retry_from_sample. Use collect_text=False
    with an on_segment sink to bound even transcript memory.
    """

    def __init__(self, recognizer: SegmentRecognizer | None = None, *,
                 segment_seconds: float = 30, overlap_seconds: float = 1,
                 on_segment: Callable[[SegmentResult], None] | None = None,
                 collect_text: bool = True) -> None:
        self.segmenter = AudioSegmenter(segment_seconds, overlap_seconds)
        self._recognizer = recognizer if recognizer is not None else PocketSphinxRecognizer()
        self._on_segment = on_segment
        self._parts = [] if collect_text else None
        self._pending = bytearray()
        self._context = b""
        self._prompt = ""
        self._ids: set[str] = set()
        self._confirmed = self._offered = self._index = 0
        self._state = "recording"
        self._reason = None
        self._busy = False

    def progress(self) -> LongAudioProgress:
        end = self._offered // 2
        tail = SampleRange(self._confirmed, end)
        gaps = ()
        if self._reason is not None and self._confirmed < end:
            hint = ("Resume and resend unconsumed bytes, or replay from retry_from_sample"
                    if self._state == "recoverable"
                    else "Start a fresh session and replay from retry_from_sample")
            gaps = (AudioGap(self._confirmed, end, self._reason, hint),)
        return LongAudioProgress(self._state, SampleRange(0, end), SampleRange(0, self._confirmed),
                                 tail, self._index, gaps, " ".join(self._parts or ()),
                                 self._confirmed, self._reason)

    def _end(self, state: str, reason: str | None = None) -> None:
        self._state, self._reason = state, reason
        self._pending.clear()
        self._context = b""
        self._prompt = ""
        self._ids.clear()
        self._recognizer = self._on_segment = None
        if state == "cancelled":
            self._parts = None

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
        ids = set()
        words = []
        for word in self._recognizer.recognize(pcm, initial_prompt=self._prompt):
            if (not isinstance(word, TimedWord) or type(word.start_sample) is not int
                    or type(word.end_sample) is not int or not isinstance(word.text, str)
                    or not 0 <= word.start_sample < word.end_sample <= len(pcm) // 2
                    or (word.event_id is not None and not isinstance(word.event_id, str))):
                raise ValueError("Invalid timed recognition result")
            # The word's right edge owns the commit. Never de-duplicate by text.
            start, end = origin + word.start_sample, origin + word.end_sample
            if end <= self._confirmed:
                continue
            if word.event_id is not None:
                if word.event_id in self._ids or word.event_id in ids:
                    continue
                ids.add(word.event_id)
            words.append(replace(word, start_sample=max(self._confirmed, start), end_sample=end))
        return tuple(sorted(words, key=lambda word: word.start_sample))

    def _commit(self, size: int) -> None:
        start = self._confirmed
        new = bytes(self._pending[:size * 2])
        pcm = self._context + new
        self._busy = True
        try:
            try:
                words = () if _quiet(new) else self._words(pcm)
            except Exception as error:
                if self._state == "recording":
                    self.interrupt(type(error).__name__, recoverable=isinstance(
                        error, (ConnectionError, TimeoutError)))
                return
            if self._state != "recording":  # Reentrant cancellation wins over late results.
                return
            text = "".join(word.text for word in words).strip()
            result = SegmentResult(start, start + size, self._index, text, words)
            self._prompt = text[-160:]
            overlap = self.segmenter.overlap
            self._context = pcm[-2 * overlap:] if overlap else b""
            self._ids = {word.event_id for word in words if word.event_id is not None}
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
                    raise
        except BaseException:
            if self._state in ("recording", "recoverable"):
                self._end("failed", "interrupted")
            raise
        finally:
            self._busy = False

    def _full(self) -> bool:
        return len(self._context) + len(self._pending) == self.segmenter.limit * 2

    def feed(self, pcm: bytes | bytearray | memoryview) -> int:
        """Return bytes consumed. Stop on a short return, or on a non-recording state.

        While paused, at most one outstanding suffix may be offered: the host
        must retain it and any subsequent capture until ready to replay.
        """
        if self._busy or self._state not in ("recording", "recoverable"):
            return 0
        try:
            source = memoryview(_pcm_buffer(pcm)).cast("B")
        except (ValueError, BufferError, TypeError) as error:
            self._end("failed", "invalid-pcm")
            raise InvalidAudioError("Expected contiguous PCM bytes") from error
        self._offered = max(self._offered, 2 * self._confirmed + len(self._pending) + len(source))
        if self._state == "recoverable":
            return 0
        pos = 0
        while pos < len(source) and self._state == "recording":
            room = 2 * self.segmenter.limit - len(self._context) - len(self._pending)
            take = min(room, len(source) - pos)
            self._pending.extend(source[pos:pos + take])
            pos += take
            if self._full():
                self._commit(self.segmenter.split(self._pending))
        return pos

    def resume(self) -> LongAudioProgress:
        if self._state == "recoverable" and not self._busy:
            self._state, self._reason = "recording", None
            if self._full():
                self._commit(self.segmenter.split(self._pending))
        return self.progress()

    def finish(self) -> LongAudioProgress:
        """Wait for the last commit. Never turn a failed/paused stream into success."""
        if self._state == "recording" and not self._busy:
            if self._offered > self._confirmed * 2 + len(self._pending):
                return self.interrupt("missing-input")
            if len(self._pending) % 2:
                self._end("failed", "incomplete-sample")
            elif self._pending:
                self._commit(len(self._pending) // 2)
            if self._state == "recording":
                self._end("completed")
        return self.progress()

    def cancel(self) -> LongAudioProgress:
        if self._state in ("recording", "recoverable"):
            self._end("cancelled", "cancelled")
        return self.progress()

    def close(self) -> None:
        self.cancel()
        self._parts = None


def transcribe_long_audio(path: str | Path, recognizer: SegmentRecognizer | None = None, *,
                          segment_seconds: float = 30, overlap_seconds: float = 1,
                          resample: bool = False, collect_text: bool = True,
                          on_segment: Callable[[SegmentResult], None] | None = None) -> LongAudioProgress:
    """Validate first. On engine failure report the entire unread file tail too."""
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
            return session.finish()
        finally:
            session.close()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--long", action="store_true", help="enable bounded segment rotation")
    parser.add_argument("--segment-seconds", type=float, default=30)
    parser.add_argument("--overlap-seconds", type=float, default=1)
    parser.add_argument("--recognizer", choices=("pocketsphinx", "faster-whisper"), default="pocketsphinx")
    parser.add_argument("--model", default="base", help="local faster-whisper directory or cache name")
    parser.add_argument("--language", help="language code, e.g. zh or en (Whisper: auto if omitted)")
    parser.add_argument("--resample", action="store_true", help="downmix and linearly resample PCM16")
    parser.add_argument("--json", action="store_true", help="include progress in long-mode output")
    args = parser.parse_args(argv)
    try:
        if not args.long:
            if args.recognizer != "pocketsphinx" or args.resample or args.language not in (None, "en"):
                parser.error("Use --long for alternate models or formats")
            print(json.dumps({"text": transcribe(args.wav)}, ensure_ascii=False))
            return
        engine = None
        if args.recognizer == "faster-whisper":
            engine = FasterWhisperRecognizer(args.model, language=args.language)
        elif args.language not in (None, "en"):
            parser.error("The bundled PocketSphinx model supports English only")
        result = transcribe_long_audio(args.wav, engine, segment_seconds=args.segment_seconds,
                                       overlap_seconds=args.overlap_seconds, resample=args.resample)
        if args.json:
            print(json.dumps(asdict(result), ensure_ascii=False))
        if result.state != "completed":
            parser.error(f"Incomplete transcription: {result.reason}; retry at sample {result.retry_from_sample}")
        if not args.json:
            print(result.text)
    except (ValueError, OSError, EOFError, wave.Error) as error:
        parser.error(str(error) or "Invalid WAV")
    except ImportError as error:
        parser.error(f"Speech recognizer dependency unavailable: {error}")
    except RuntimeError as error:
        parser.error(f"Speech recognizer failed: {error}")


if __name__ == "__main__":
    main()
