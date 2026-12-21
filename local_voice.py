"""Offline transcription. One fresh decoder per utterance."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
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


def _attach_secondary_note(primary: BaseException, label: str, secondary: BaseException) -> None:
    if hasattr(primary, "add_note"):
        primary.add_note(f"{label} also raised {type(secondary).__name__}: {secondary}")


def _end_utt_safely(recognizer: Recognizer, primary_error: BaseException | None) -> None:
    try:
        recognizer.end_utt()
    except Exception as cleanup_error:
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


def _find_wav_data_chunk_size(fp: BinaryIO) -> int | None:
    fp.seek(0)
    header = fp.read(12)
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return None
    while True:
        chunk_header = fp.read(8)
        if len(chunk_header) < 8:
            return None
        chunk_id, chunk_size = struct.unpack("<4sI", chunk_header)
        if chunk_id == b"data":
            return chunk_size
        fp.seek(chunk_size + (chunk_size & 1), 1)


def decode(
    chunks: Iterable[bytes],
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
        for raw_chunk in chunks:
            if not isinstance(raw_chunk, (bytes, bytearray, memoryview)):
                raise InvalidAudioError("Expected bytes-like PCM chunks")
            chunk = bytes(raw_chunk)
            if not chunk:
                continue
            total_bytes += len(chunk)
            if max_bytes is not None and total_bytes > max_bytes:
                raise InvalidAudioError(f"Audio stream exceeded max_bytes limit ({max_bytes})")
            if pending:
                chunk = pending + chunk
                pending = b""
            if len(chunk) % SAMPLE_WIDTH:
                pending = chunk[-1:]
                chunk = chunk[:-1]
            if chunk:
                recognizer.process_raw(chunk, False, False)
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
    """Bounded streaming PCM decode session with backpressure and single terminal teardown.

    Guarantees:
    - Bounded buffered chunk queue (max_buffered_chunks) and total byte limit (max_bytes).
    - Exactly one terminal notification callback (on_terminal) across finish, cancel,
      permission revocation, or engine/input error.
    - Exactly one device release callback (on_release) and recognizer.end_utt() call on
      session teardown without masking primary errors.
    - Late chunks or lifecycle calls after a terminal transition are ignored cleanly.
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
    ) -> None:
        _validate_non_negative_int(max_bytes, "max_bytes")
        _validate_positive_int(max_buffered_chunks, "max_buffered_chunks")
        self._recognizer = recognizer
        self._max_bytes = max_bytes
        self._max_buffered_chunks = max_buffered_chunks
        self._raise_on_backpressure = raise_on_backpressure
        self._on_terminal = on_terminal
        self._on_release = on_release

        self._queue: deque[bytes] = deque()
        self._pending = b""
        self._bytes_received = 0
        self._bytes_processed = 0
        self._dropped_chunks = 0
        self._started = False
        self._closing = False
        self._ended = False
        self._released = False
        self._notified = False
        self._pending_outcome: SessionOutcome | None = None
        self._outcome: SessionOutcome | None = None

        try:
            self._recognizer.start_utt()
            self._started = True
        except BaseException as error:
            self._terminate(
                "error",
                reason=str(error) or type(error).__name__,
                primary_error=error,
            )
            raise

    @property
    def closed(self) -> bool:
        return self._outcome is not None or self._closing

    @property
    def outcome(self) -> SessionOutcome | None:
        return self._outcome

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
                self._terminate(
                    "error",
                    reason=str(exc_val) or type(exc_val).__name__,
                    primary_error=exc_val,
                )
            else:
                self.close()
        return False

    def _release_once(self, primary_error: BaseException | None) -> BaseException | None:
        if self._released or self._on_release is None:
            return None
        self._released = True
        try:
            self._on_release()
        except Exception as release_error:
            if primary_error is not None:
                _attach_secondary_note(primary_error, "on_release()", release_error)
                return None
            return release_error
        return None

    def _end_utt_once(self, primary_error: BaseException | None) -> BaseException | None:
        if not self._started or self._ended:
            return None
        self._ended = True
        try:
            self._recognizer.end_utt()
        except Exception as cleanup_error:
            if primary_error is not None:
                _attach_secondary_note(primary_error, "end_utt()", cleanup_error)
                return None
            return cleanup_error
        return None

    def _notify_terminal_once(
        self,
        outcome: SessionOutcome,
        primary_error: BaseException | None,
    ) -> BaseException | None:
        if self._notified or self._on_terminal is None:
            return None
        self._notified = True
        try:
            self._on_terminal(outcome)
        except Exception as callback_error:
            if primary_error is not None:
                _attach_secondary_note(primary_error, "on_terminal()", callback_error)
                return None
            return callback_error
        return None

    def _complete_closing_error(self, primary_error: BaseException) -> None:
        """Finalize an already-claimed closing transition after a primary error."""
        self._queue.clear()
        self._pending = b""
        self._end_utt_once(primary_error)
        self._release_once(primary_error)
        outcome = SessionOutcome(
            status="error",
            text="",
            reason=str(primary_error) or type(primary_error).__name__,
            error=primary_error,
            bytes_processed=self._bytes_processed,
        )
        self._outcome = outcome
        self._pending_outcome = outcome
        self._notify_terminal_once(outcome, primary_error)

    def _terminate(
        self,
        status: TerminalStatus,
        *,
        text: str = "",
        reason: str | None = None,
        primary_error: BaseException | None = None,
    ) -> tuple[SessionOutcome, BaseException | None]:
        if self._outcome is not None:
            return self._outcome, None
        if self._closing:
            fallback = self._pending_outcome or SessionOutcome(
                status=status,
                reason=reason,
                bytes_processed=self._bytes_processed,
            )
            return fallback, None

        self._closing = True
        self._pending_outcome = SessionOutcome(
            status=status,
            text="",
            reason=reason,
            error=primary_error,
            bytes_processed=self._bytes_processed,
        )
        self._queue.clear()
        self._pending = b""

        deferred_error: BaseException | None = primary_error
        end_error = self._end_utt_once(deferred_error)
        if deferred_error is None and end_error is not None:
            deferred_error = end_error

        release_error = self._release_once(deferred_error)
        if deferred_error is None and release_error is not None:
            deferred_error = release_error

        outcome_error = primary_error if primary_error is not None else deferred_error
        outcome = SessionOutcome(
            status=status,
            text=text if outcome_error is None else "",
            reason=reason,
            error=outcome_error,
            bytes_processed=self._bytes_processed,
        )
        self._outcome = outcome
        self._pending_outcome = outcome

        callback_error = self._notify_terminal_once(outcome, deferred_error)
        if deferred_error is None and callback_error is not None:
            deferred_error = callback_error

        return outcome, (None if primary_error is not None else deferred_error)

    def feed(self, chunk: bytes) -> bool:
        """Enqueue a PCM chunk for decoding.

        Returns True when accepted, False when ignored after a terminal transition or
        when rejected under backpressure (unless raise_on_backpressure=True, in which
        case BackpressureError is raised while keeping the session open so the caller
        can drain() and retry).
        """
        if self.closed:
            return False
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            error = InvalidAudioError("Expected bytes-like PCM chunks")
            self._terminate("error", reason=str(error), primary_error=error)
            raise error
        data = bytes(chunk)
        if not data:
            return True
        if len(self._queue) >= self._max_buffered_chunks:
            self._dropped_chunks += 1
            if self._raise_on_backpressure:
                raise BackpressureError(
                    f"DecodeSession buffer full ({self._max_buffered_chunks} chunks)"
                )
            return False
        if self._max_bytes is not None and self._bytes_received + len(data) > self._max_bytes:
            error = InvalidAudioError(
                f"Audio stream exceeded max_bytes limit ({self._max_bytes})"
            )
            self._terminate("error", reason=str(error), primary_error=error)
            raise error
        self._queue.append(data)
        self._bytes_received += len(data)
        return True

    def drain(self, max_chunks: int | None = None) -> int:
        """Decode up to max_chunks buffered chunks (or all buffered chunks if None)."""
        if self.closed:
            return 0
        if max_chunks is not None:
            _validate_positive_int(max_chunks, "max_chunks")
        drained = 0
        while not self.closed and self._queue and (max_chunks is None or drained < max_chunks):
            chunk = self._queue.popleft()
            if self._pending:
                chunk = self._pending + chunk
                self._pending = b""
            if len(chunk) % SAMPLE_WIDTH:
                self._pending = chunk[-1:]
                chunk = chunk[:-1]
            if chunk:
                try:
                    self._recognizer.process_raw(chunk, False, False)
                except BaseException as error:
                    self._terminate(
                        "error",
                        reason=str(error) or type(error).__name__,
                        primary_error=error,
                    )
                    raise
                if not self.closed:
                    self._bytes_processed += len(chunk)
            drained += 1
        return drained

    def finish(self) -> str:
        """Drain buffered audio, end the utterance, release device, and return text."""
        if self._outcome is not None:
            return self._outcome.text
        if self._closing:
            return self._pending_outcome.text if self._pending_outcome is not None else ""
        self.drain()
        if self._outcome is not None:
            return self._outcome.text
        if self._closing:
            return self._pending_outcome.text if self._pending_outcome is not None else ""
        if self._pending:
            error = InvalidAudioError("Expected complete 16-bit PCM samples")
            self._terminate("error", reason=str(error), primary_error=error)
            raise error

        # Claim the terminal transition before any external teardown callbacks so
        # re-entrant close/cancel/revoke/feed/finish calls cannot emit a second terminal.
        self._closing = True
        self._pending_outcome = SessionOutcome(
            status="completed",
            text="",
            bytes_processed=self._bytes_processed,
        )

        end_error = self._end_utt_once(None)
        if end_error is not None:
            self._complete_closing_error(end_error)
            raise end_error

        try:
            result = self._recognizer.hyp()
            text = result.hypstr if result else ""
        except BaseException as error:
            self._complete_closing_error(error)
            raise

        self._pending_outcome = SessionOutcome(
            status="completed",
            text=text,
            bytes_processed=self._bytes_processed,
        )
        release_error = self._release_once(None)
        if release_error is not None:
            outcome = SessionOutcome(
                status="error",
                reason=str(release_error) or type(release_error).__name__,
                error=release_error,
                bytes_processed=self._bytes_processed,
            )
            self._outcome = outcome
            self._pending_outcome = outcome
            self._notify_terminal_once(outcome, release_error)
            raise release_error

        outcome = SessionOutcome(
            status="completed",
            text=text,
            bytes_processed=self._bytes_processed,
        )
        self._outcome = outcome
        self._pending_outcome = outcome
        callback_error = self._notify_terminal_once(outcome, None)
        if callback_error is not None:
            raise callback_error
        return text

    def cancel(self, reason: str | None = None) -> SessionOutcome:
        """Cancel the active session, releasing the device and ending the utterance once."""
        outcome, teardown_error = self._terminate("cancelled", reason=reason)
        if teardown_error is not None:
            raise teardown_error
        return outcome

    def revoke(self, reason: str = "permission-revoked") -> SessionOutcome:
        """Handle microphone/permission revocation with guaranteed single teardown."""
        outcome, teardown_error = self._terminate("revoked", reason=reason)
        if teardown_error is not None:
            raise teardown_error
        return outcome

    def close(self) -> SessionOutcome:
        """Close the session idempotently (cancels if not already terminal)."""
        if self._outcome is not None:
            return self._outcome
        if self._closing and self._pending_outcome is not None:
            return self._pending_outcome
        return self.cancel("closed")


def transcribe(path: str | Path, recognizer: Recognizer | None = None) -> str:
    """Transcribe a mono 16 kHz signed 16-bit PCM WAV file up to five minutes long."""
    with open(Path(path), "rb") as raw_file:
        try:
            with wave.open(raw_file, "rb") as audio:
                if (
                    audio.getnchannels(),
                    audio.getsampwidth(),
                    audio.getframerate(),
                ) != (CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE):
                    raise InvalidAudioError("Expected mono 16 kHz signed 16-bit PCM WAV")
                frames = audio.getnframes()
                if frames > MAX_CLIP_FRAMES:
                    raise InvalidAudioError("Expected a non-empty clip up to five minutes")
                data = audio.readframes(frames) if frames > 0 else b""
        except (wave.Error, EOFError, RuntimeError, struct.error) as error:
            raise InvalidAudioError(str(error) or "Invalid WAV") from error
        data_chunk_size = _find_wav_data_chunk_size(raw_file)

    if data_chunk_size is not None and data_chunk_size % SAMPLE_WIDTH:
        raise InvalidAudioError("Expected complete 16-bit PCM samples")
    if frames <= 0:
        raise InvalidAudioError("Expected a non-empty clip up to five minutes")
    if len(data) != frames * SAMPLE_WIDTH:
        raise InvalidAudioError("Truncated recording")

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
