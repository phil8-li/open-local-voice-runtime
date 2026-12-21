"""Offline transcription. One fresh decoder per utterance."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, replace
from inspect import getattr_static
import json
import struct
from pathlib import Path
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


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    args = parser.parse_args(argv)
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
