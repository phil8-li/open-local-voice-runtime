"""Crash-safe JSONL commit journal with CRC32 and optional bounded PCM audio spool."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Literal
import zlib

from .contracts import (
    Commit,
    End,
    SAMPLE_RATE,
    StoredRecording,
    commit_from_wire,
    to_wire,
)

if sys.platform == "win32":  # pragma: no cover - platform lock branch
    import msvcrt
else:
    import fcntl

JOURNAL_VERSION = 1
MAX_LINE_BYTES = 1024 * 1024  # 1 MiB
SPOOL_FILE_SECONDS = 10
SPOOL_FILE_SAMPLES = SPOOL_FILE_SECONDS * SAMPLE_RATE
SPOOL_FILE_BYTES = SPOOL_FILE_SAMPLES * 2
_WIN_LOCK_OFFSET = 0x7FFFFFF0

JournalErrorCode = Literal["journal-corrupt", "journal-busy", "journal-version"]


class JournalError(ValueError):
    """Non-recoverable journal open error. Never holds transcript text or file paths."""

    code: JournalErrorCode
    offset: int

    def __init__(self, code: JournalErrorCode, detail: str, offset: int = 0) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.offset = offset


def _recording_hash(recording_id: str) -> str:
    if type(recording_id) is not str or not recording_id:
        raise ValueError("Expected recording_id to be a non-empty string")
    return hashlib.sha256(recording_id.encode("utf-8")).hexdigest()[:32]


def _ensure_private_dir(directory: Path) -> None:
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if sys.platform != "win32":
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass


def _lock_fd(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows locking
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise JournalError(
                "journal-busy", "journal is locked by another writer", 0
            ) from error
        finally:
            os.lseek(fd, pos, os.SEEK_SET)
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise JournalError(
                    "journal-busy", "journal is locked by another writer", 0
                ) from error
            raise


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows locking
        try:
            pos = os.lseek(fd, 0, os.SEEK_CUR)
            os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.lseek(fd, pos, os.SEEK_SET)
        except OSError:
            pass
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _same_file(fd: int, path: Path) -> bool:
    if sys.platform == "win32":
        return True
    st_fd = os.fstat(fd)
    try:
        st_path = os.stat(path)
    except FileNotFoundError:
        return False
    return st_fd.st_dev == st_path.st_dev and st_fd.st_ino == st_path.st_ino


def _validate_end_fields(
    state: object,
    end_sample: object,
    segments: object,
    gaps: object,
    *,
    confirmed: int,
    next_index: int,
) -> bool:
    return (
        state in ("completed", "cancelled", "failed")
        and type(end_sample) is int
        and end_sample >= confirmed
        and type(segments) is int
        and segments == next_index
        and type(gaps) is int
        and gaps >= 0
    )


def _reject_non_json_constant(token: str) -> None:
    raise ValueError(f"Non-standard JSON constant: {token}")


_JSON_DECODE = json.JSONDecoder(parse_constant=_reject_non_json_constant).decode


def _encode_line(payload: dict[str, object]) -> bytes:
    body = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    prefix = body[:-1]
    crc = zlib.crc32(prefix) & 0xFFFFFFFF
    line = prefix + f',"crc32":"{crc:08x}"}}\n'.encode("ascii")
    if len(line) > MAX_LINE_BYTES:
        raise ValueError("Journal line exceeds 1 MiB limit")
    return line


def _parse_verified_line(raw: bytes) -> dict[str, object] | None:
    if not raw or len(raw) > MAX_LINE_BYTES or not raw.endswith(b"\n"):
        return None
    body = raw[:-1]
    # Fast-path CRC verification on standard compact encoding before JSON parsing
    if len(body) >= 22 and body[-20:-10] == b',"crc32":"' and body[-2:] == b'"}':
        crc_bytes = body[-10:-2]
        expected_bytes = f"{zlib.crc32(body[:-20]) & 0xFFFFFFFF:08x}".encode("ascii")
        if crc_bytes.lower() != expected_bytes:
            return None
        try:
            obj = _JSON_DECODE(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None
        if type(obj) is not dict or not obj:
            return None
        if next(reversed(obj)) != "crc32":
            return None
        return obj

    pos = body.rfind(b',"crc32"')
    if pos <= 0:
        return None
    try:
        obj = _JSON_DECODE(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if type(obj) is not dict or not obj:
        return None
    if next(reversed(obj)) != "crc32":
        return None
    crc_val = obj["crc32"]
    if type(crc_val) is not str or len(crc_val) != 8:
        return None
    expected = f"{zlib.crc32(body[:pos]) & 0xFFFFFFFF:08x}"
    if crc_val.lower() != expected:
        return None
    return obj


def _iter_bounded_lines(fd: int, file_size: int) -> Iterator[tuple[int, bytes, bool]]:
    """Yield (byte_offset, line_bytes, is_last) without quadratic shifts or unbounded lines."""
    os.lseek(fd, 0, os.SEEK_SET)
    buf = bytearray()
    pos = 0
    buf_offset = 0
    read_pos = 0
    chunk_size = 65536

    while True:
        nl = buf.find(b"\n", pos)
        if nl != -1:
            line = bytes(buf[pos : nl + 1])
            pos = nl + 1
            end_pos = buf_offset + len(line)
            is_last = end_pos == file_size
            yield buf_offset, line, is_last
            buf_offset = end_pos
            if pos >= len(buf):
                buf.clear()
                pos = 0
            continue

        unread = len(buf) - pos
        if unread > MAX_LINE_BYTES:
            remaining_to_eof = file_size - buf_offset
            has_later_nl = False
            while read_pos < file_size:
                more = os.read(fd, chunk_size)
                if not more:
                    break
                read_pos += len(more)
                idx = more.find(b"\n")
                if idx != -1:
                    nl_pos = (read_pos - len(more)) + idx + 1
                    has_later_nl = nl_pos < file_size
                    break
            yield (
                buf_offset,
                bytes(buf[pos : pos + MAX_LINE_BYTES + 1]),
                (not has_later_nl and remaining_to_eof > 0),
            )
            return

        if read_pos >= file_size:
            if unread:
                yield buf_offset, bytes(buf[pos:]), True
            return

        if pos > 0:
            del buf[:pos]
            pos = 0

        more = os.read(fd, min(chunk_size, file_size - read_pos))
        if not more:
            if buf:
                yield buf_offset, bytes(buf), True
            return
        read_pos += len(more)
        buf.extend(more)


def _fsync_dir_best_effort(directory: Path) -> None:
    if sys.platform == "win32":
        return
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


class Journal:
    """Append-only CRC32 JSONL CommitStore locked for a single writer."""

    def __init__(
        self,
        fd: int,
        path: Path,
        stored: StoredRecording,
        size: int,
        *,
        fsync: bool,
        end: End | None = None,
    ) -> None:
        self._fd: int | None = fd
        self._path = path
        self.stored = stored
        self._size = size
        self._fsync = fsync
        self._broken = False
        self._end: End | None = end
        self._reopened = False  # An earlier run wrote this file, perhaps without a commit.

    @classmethod
    def open(
        cls, directory: str | Path, recording_id: str, *, fsync: bool = True
    ) -> Journal:
        rec_hash = _recording_hash(recording_id)
        dir_path = Path(directory)
        _ensure_private_dir(dir_path)
        file_path = dir_path / f"{rec_hash}.jsonl"

        fd = -1
        for _ in range(64):
            existed = file_path.exists()
            fd = os.open(
                str(file_path),
                os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0),
                0o600,
            )
            if sys.platform != "win32" and not existed:
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
            try:
                _lock_fd(fd)
            except BaseException:
                os.close(fd)
                raise
            if _same_file(fd, file_path):
                break
            _unlock_fd(fd)
            os.close(fd)
            fd = -1
        if fd == -1:
            raise OSError(errno.EAGAIN, "Journal file changed repeatedly during open")

        try:
            file_size = os.fstat(fd).st_size
            header_line = _encode_line(
                {
                    "type": "journal",
                    "version": JOURNAL_VERSION,
                    "recordingId": recording_id,
                    "sampleRate": SAMPLE_RATE,
                }
            )

            if file_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                written = os.write(fd, header_line)
                if written != len(header_line):
                    os.ftruncate(fd, 0)
                    raise OSError(errno.ENOSPC, "Short write on journal header")
                if fsync:
                    os.fsync(fd)
                    _fsync_dir_best_effort(dir_path)
                stored = StoredRecording(recording_id=recording_id)
                return cls(fd, file_path, stored, len(header_line), fsync=fsync)

            confirmed = 0
            next_index = 0
            ended = False
            end_record: End | None = None
            dropped_bytes = 0
            good_size = 0
            line_num = 0

            for offset, raw_line, is_last in _iter_bounded_lines(fd, file_size):
                line_num += 1
                obj = _parse_verified_line(raw_line)
                if line_num == 1:
                    if obj is None:
                        if is_last:
                            # Torn write of line 1: truncate and initialize cleanly.
                            os.ftruncate(fd, 0)
                            os.lseek(fd, 0, os.SEEK_SET)
                            written = os.write(fd, header_line)
                            if written != len(header_line):
                                os.ftruncate(fd, 0)
                                raise OSError(
                                    errno.ENOSPC, "Short write on journal header"
                                )
                            if fsync:
                                os.fsync(fd)
                            dropped_bytes = file_size
                            good_size = len(header_line)
                            break
                        raise JournalError(
                            "journal-corrupt", "corrupt journal header", offset=0
                        )

                    if obj.get("type") != "journal":
                        raise JournalError(
                            "journal-corrupt", "invalid journal header", offset=0
                        )
                    version = obj.get("version")
                    if type(version) is not int or version != JOURNAL_VERSION:
                        raise JournalError(
                            "journal-version",
                            f"unsupported journal version {version!r}",
                            offset=0,
                        )
                    if (
                        obj.get("recordingId") != recording_id
                        or obj.get("sampleRate") != SAMPLE_RATE
                    ):
                        raise JournalError(
                            "journal-corrupt", "journal header mismatch", offset=0
                        )
                    good_size = offset + len(raw_line)
                    continue

                if obj is None:
                    if is_last:
                        os.ftruncate(fd, offset)
                        os.lseek(fd, offset, os.SEEK_SET)
                        if fsync:
                            os.fsync(fd)
                        dropped_bytes = file_size - offset
                        good_size = offset
                        break
                    raise JournalError(
                        "journal-corrupt",
                        f"corrupt journal line at offset {offset}",
                        offset=offset,
                    )

                if obj.get("recordingId") != recording_id:
                    raise JournalError(
                        "journal-corrupt",
                        f"recordingId mismatch at offset {offset}",
                        offset=offset,
                    )
                if ended:
                    raise JournalError(
                        "journal-corrupt",
                        f"record after end marker at offset {offset}",
                        offset=offset,
                    )

                kind = obj.get("type")
                if kind == "end":
                    state = obj.get("state")
                    end_sample = obj.get("endSample")
                    segments = obj.get("segments")
                    gaps = obj.get("gaps")
                    if not _validate_end_fields(
                        state,
                        end_sample,
                        segments,
                        gaps,
                        confirmed=confirmed,
                        next_index=next_index,
                    ):
                        raise JournalError(
                            "journal-corrupt",
                            f"invalid end record at offset {offset}",
                            offset=offset,
                        )
                    assert (
                        isinstance(state, str)
                        and type(end_sample) is int
                        and type(segments) is int
                        and type(gaps) is int
                    )
                    end_record = End(state, end_sample, segments, gaps)  # type: ignore[arg-type]
                    ended = True
                    good_size = offset + len(raw_line)
                    continue

                try:
                    commit = commit_from_wire(obj)
                except (KeyError, TypeError, ValueError) as error:
                    raise JournalError(
                        "journal-corrupt",
                        f"invalid commit record at offset {offset}",
                        offset=offset,
                    ) from error

                if commit.index != next_index or commit.start_sample != confirmed:
                    raise JournalError(
                        "journal-corrupt",
                        f"non-contiguous commit at offset {offset}",
                        offset=offset,
                    )
                confirmed = commit.end_sample
                next_index += 1
                good_size = offset + len(raw_line)

            os.lseek(fd, good_size, os.SEEK_SET)
            stored = StoredRecording(
                recording_id=recording_id,
                confirmed_sample=confirmed,
                next_index=next_index,
                ended=ended,
                dropped_bytes=dropped_bytes,
            )
            journal = cls(fd, file_path, stored, good_size, fsync=fsync, end=end_record)
            journal._reopened = True
            return journal
        except BaseException:
            _unlock_fd(fd)
            os.close(fd)
            raise

    @property
    def path(self) -> Path:
        return self._path

    def __enter__(self) -> Journal:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def _write_line(self, line: bytes) -> None:
        if self._fd is None:
            raise OSError(errno.EBADF, "Journal is closed")
        if self._broken:
            raise OSError(errno.EIO, "Journal is unusable after failed rollback")
        prev_size = self._size
        os.lseek(self._fd, prev_size, os.SEEK_SET)
        try:
            written = os.write(self._fd, line)
            if written != len(line):
                raise OSError(errno.ENOSPC, "Short write to journal")
            if self._fsync:
                os.fsync(self._fd)
        except OSError:
            try:
                os.ftruncate(self._fd, prev_size)
                os.lseek(self._fd, prev_size, os.SEEK_SET)
            except OSError:
                self._broken = True
            raise
        self._size = prev_size + len(line)

    def append(self, commit: Commit) -> None:
        if not isinstance(commit, Commit):
            raise TypeError("Expected a Commit")
        if self.stored.ended:
            raise ValueError("Cannot append after journal end")
        if (
            type(commit.index) is not int
            or type(commit.start_sample) is not int
            or type(commit.end_sample) is not int
        ):
            raise ValueError("Commit index and sample bounds must be integers")
        if commit.index != self.stored.next_index:
            raise ValueError(
                f"Expected commit index {self.stored.next_index}, got {commit.index}"
            )
        if commit.start_sample != self.stored.confirmed_sample:
            raise ValueError(
                f"Expected commit start_sample {self.stored.confirmed_sample}, got {commit.start_sample}"
            )
        if commit.end_sample <= commit.start_sample:
            raise ValueError("Commit end_sample must exceed start_sample")
        if commit.kind not in ("speech", "silence", "gap"):
            raise ValueError(f"Unsupported commit kind {commit.kind!r}")
        if type(commit.revision) is not int or commit.revision < 0:
            raise ValueError("Commit revision must be a non-negative integer")
        if type(commit.text) is not str:
            raise ValueError("Commit text must be a string")
        wire = to_wire(commit, self.stored.recording_id)
        try:
            parsed = commit_from_wire(wire)
        except KeyError as error:
            raise ValueError(f"Malformed commit field: {error}") from error
        if (
            parsed.index != self.stored.next_index
            or parsed.start_sample != self.stored.confirmed_sample
        ):
            raise ValueError("Commit does not continue journal timeline")
        line = _encode_line(wire)
        self._write_line(line)
        self.stored = StoredRecording(
            recording_id=self.stored.recording_id,
            confirmed_sample=commit.end_sample,
            next_index=self.stored.next_index + 1,
            ended=False,
            dropped_bytes=self.stored.dropped_bytes,
        )

    def finish(self, end: End) -> None:
        if not isinstance(end, End):
            raise TypeError("Expected an End")
        if self.stored.ended:
            raise ValueError("Journal already ended")
        if not _validate_end_fields(
            end.state,
            end.end_sample,
            end.commits,
            end.gaps,
            confirmed=self.stored.confirmed_sample,
            next_index=self.stored.next_index,
        ):
            raise ValueError("Invalid end record for current journal state")
        wire = to_wire(end, self.stored.recording_id)
        line = _encode_line(wire)
        self._write_line(line)
        self._end = end
        self.stored = StoredRecording(
            recording_id=self.stored.recording_id,
            confirmed_sample=self.stored.confirmed_sample,
            next_index=self.stored.next_index,
            ended=True,
            dropped_bytes=self.stored.dropped_bytes,
        )

    def commits(self) -> Iterable[Commit]:
        if self._fd is None:
            raise OSError(errno.EBADF, "Journal is closed")
        limit = self._size
        buf = bytearray()
        pos = 0
        read_pos = 0
        chunk_size = 65536
        header_seen = False

        while True:
            nl = buf.find(b"\n", pos)
            if nl != -1:
                raw = bytes(buf[pos : nl + 1])
                pos = nl + 1
                if pos >= len(buf):
                    buf.clear()
                    pos = 0
                if not header_seen:
                    header_seen = True
                    continue
                obj = _JSON_DECODE(raw.decode("utf-8"))
                if obj.get("type") == "end":
                    return
                yield commit_from_wire(obj)
                continue

            if read_pos >= limit:
                return
            if self._fd is None:
                raise OSError(errno.EBADF, "Journal is closed")
            if pos > 0:
                del buf[:pos]
                pos = 0
            os.lseek(self._fd, read_pos, os.SEEK_SET)
            more = os.read(self._fd, min(chunk_size, limit - read_pos))
            if not more:
                return
            read_pos += len(more)
            buf.extend(more)

    def close(self) -> None:
        fd = self._fd
        if fd is not None:
            self._fd = None
            try:
                _unlock_fd(fd)
            finally:
                os.close(fd)


class Spool:
    """Bounded disk copy of unconfirmed 16 kHz mono PCM16 audio.

    `max_seconds` counts audio without a commit. A file closes once it holds 10 s, one chunk is never split, and a file
    goes when all of it has a commit. So the disk holds up to one file more than `max_seconds`.
    """

    def __init__(
        self,
        directory: str | Path,
        recording_id: str,
        *,
        max_seconds: float = 600,
    ) -> None:
        if (
            isinstance(max_seconds, bool)
            or not isinstance(max_seconds, (int, float))
            or not math.isfinite(max_seconds)
            or max_seconds <= 0
        ):
            raise ValueError("Expected max_seconds to be a positive finite number")
        rec_hash = _recording_hash(recording_id)
        base_dir = Path(directory)
        _ensure_private_dir(base_dir)
        self._dir = base_dir / f"{rec_hash}.audio"
        _ensure_private_dir(self._dir)
        self._max_bytes = int(max_seconds * SAMPLE_RATE) * 2
        self._closed = False

        self._cur_fd: int | None = None
        self._cur_start: int = -1
        self._cur_bytes: int = 0
        self._cur_path: Path | None = None

        self._files: dict[int, tuple[Path, int]] = {}
        self._confirmed = 0  # Audio before this sample has a commit. It is still in a file, but it takes no room.
        self._scan_existing()

    def _scan_existing(self) -> None:
        if not self._dir.is_dir():
            return
        for entry in self._dir.iterdir():
            if not entry.is_file() or entry.suffix != ".pcm":
                continue
            stem = entry.stem
            if len(stem) >= 12 and stem.isdigit():
                start = int(stem)
                try:
                    size = entry.stat().st_size
                except OSError:
                    continue
                self._files[start] = (entry, size)

    @property
    def directory(self) -> Path:
        return self._dir

    def __enter__(self) -> Spool:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def _close_current(self) -> None:
        if self._cur_fd is not None:
            fd = self._cur_fd
            self._cur_fd = None
            self._cur_start = -1
            self._cur_bytes = 0
            self._cur_path = None
            os.close(fd)

    def _open_segment(self, start_sample: int) -> None:
        self._close_current()
        path = self._dir / f"{start_sample:012d}.pcm"
        prev = self._files.get(start_sample)
        if prev is not None:
            if prev[1] > 0:
                raise ValueError(
                    f"Spool segment at sample {start_sample} already holds data"
                )
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        fd = os.open(
            str(path),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o600,
        )
        if sys.platform != "win32":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        self._cur_fd = fd
        self._cur_start = start_sample
        self._cur_bytes = 0
        self._cur_path = path
        self._files[start_sample] = (path, 0)

    def write(self, start_sample: int, pcm: bytes) -> None:
        if self._closed:
            raise OSError(errno.EBADF, "Spool is closed")
        if type(start_sample) is not int or start_sample < 0:
            raise ValueError("Expected start_sample to be a non-negative integer")
        if not isinstance(pcm, (bytes, bytearray, memoryview)):
            raise TypeError("Expected bytes-like PCM data")
        data = bytes(pcm) if not isinstance(pcm, bytes) else pcm
        if len(data) % 2:
            raise ValueError("Expected complete 16-bit PCM samples")
        if not data:
            return
        end_sample = start_sample + len(data) // 2
        waiting = 0
        for f_start, (_, f_size) in self._files.items():
            if f_size > 0:
                f_end = f_start + (f_size // 2)
                if start_sample < f_end and f_start < end_sample:
                    raise ValueError(
                        f"Spool range [{start_sample}, {end_sample}) overlaps existing [{f_start}, {f_end})"
                    )
                waiting += 2 * max(0, f_end - max(f_start, self._confirmed))
        if waiting + len(data) > self._max_bytes:
            raise OSError(errno.ENOSPC, "Audio spool capacity exceeded")

        # One write for one chunk, so a refused chunk leaves nothing behind. A file can end after 10 s by one chunk.
        if self._cur_fd is None or start_sample != self._cur_start + self._cur_bytes // 2:
            self._open_segment(start_sample)
        assert self._cur_fd is not None and self._cur_path is not None
        prev_bytes = self._cur_bytes
        try:
            if os.write(self._cur_fd, data) != len(data):
                raise OSError(errno.ENOSPC, "Short write to audio spool")
        except OSError:
            try:
                os.ftruncate(self._cur_fd, prev_bytes)
                os.lseek(self._cur_fd, prev_bytes, os.SEEK_SET)
            except OSError:
                pass
            if prev_bytes == 0:
                bad_start, bad_path = self._cur_start, self._cur_path
                self._close_current()
                self._files.pop(bad_start, None)
                try:
                    bad_path.unlink()
                except OSError:
                    pass
            raise
        self._cur_bytes += len(data)
        self._files[self._cur_start] = (self._cur_path, self._cur_bytes)
        if self._cur_bytes >= SPOOL_FILE_BYTES:
            self._close_current()

    def pending(self) -> Iterable[tuple[int, bytes]]:
        if self._closed:
            raise OSError(errno.EBADF, "Spool is closed")
        self._files.clear()
        self._scan_existing()
        for start in sorted(self._files):
            path, _ = self._files[start]
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                continue
            usable = len(raw) - (len(raw) & 1)
            if usable:
                yield start, raw[:usable]

    def discard_before(self, sample: int) -> None:
        if self._closed:
            raise OSError(errno.EBADF, "Spool is closed")
        if type(sample) is not int or sample < 0:
            raise ValueError("Expected sample to be a non-negative integer")
        self._confirmed = max(self._confirmed, sample)
        to_remove = [
            start
            for start, (_, size) in self._files.items()
            if start + (size // 2) <= sample
        ]
        for start in to_remove:
            path, _ = self._files[start]
            if self._cur_start == start:
                self._close_current()
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            del self._files[start]  # Only now: a file that could not go is tried again with the next commit.

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._close_current()


def _newest_mtime(paths: list[Path]) -> float:
    newest = 0.0
    for path in paths:
        try:
            st = path.stat()
            if st.st_mtime > newest:
                newest = st.st_mtime
            if path.is_dir():
                for child in path.iterdir():
                    try:
                        cst = child.stat()
                        if cst.st_mtime > newest:
                            newest = cst.st_mtime
                    except OSError:
                        pass
        except OSError:
            pass
    return newest


def _delete(path: Path, removed: list[Path]) -> bool:
    """False: another process has it open, so it is in use and stays."""
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
        if path.exists():
            return False
        removed.append(path)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            return True
        except PermissionError:
            return False
        removed.append(path)
    return True


def purge(directory: str | Path, *, older_than_s: float) -> list[Path]:
    """Delete closed journals and spools older than older_than_s. Skips open recordings, and names what it deleted."""
    if (
        isinstance(older_than_s, bool)
        or not isinstance(older_than_s, (int, float))
        or not math.isfinite(older_than_s)
        or older_than_s < 0
    ):
        raise ValueError("Expected older_than_s to be a non-negative finite number")

    root = Path(directory)
    if not root.is_dir():
        return []

    cutoff = time.time() - older_than_s
    removed: list[Path] = []
    seen_audio_dirs: set[Path] = set()

    for entry in sorted(root.iterdir()):
        if not entry.is_file() or entry.suffix != ".jsonl":
            continue
        stem = entry.stem
        audio_dir = root / f"{stem}.audio"
        seen_audio_dirs.add(audio_dir)

        try:
            fd = os.open(str(entry), os.O_RDWR | getattr(os, "O_BINARY", 0))
        except OSError:
            continue
        locked = False
        try:
            try:
                _lock_fd(fd)
                locked = True
            except JournalError:
                continue  # Open by another writer; skip.

            if not _same_file(fd, entry):
                continue

            newest = os.fstat(fd).st_mtime
            if audio_dir.is_dir():
                newest = max(newest, _newest_mtime([audio_dir]))
            if newest > cutoff:
                continue

            if sys.platform == "win32":
                # Windows deletes no open file, not even one of this process. Without the lock another process can open
                # the journal now, so the journal goes first: when that fails, its audio must stay.
                _unlock_fd(fd)
                locked = False
                os.close(fd)
                fd = -1
                if _delete(entry, removed):
                    _delete(audio_dir, removed)
            else:
                _delete(audio_dir, removed)
                _delete(entry, removed)
        finally:
            if fd != -1:
                if locked:
                    _unlock_fd(fd)
                os.close(fd)

    # Also purge orphan .audio directories with no matching .jsonl file
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.suffix != ".audio" or entry in seen_audio_dirs:
            continue
        if _newest_mtime([entry]) <= cutoff:
            _delete(entry, removed)

    return sorted(removed)


__all__ = [
    "JOURNAL_VERSION",
    "Journal",
    "JournalError",
    "MAX_LINE_BYTES",
    "Spool",
    "purge",
]
