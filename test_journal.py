"""Tests for local_voice_runtime.journal: CRC32 JSONL ledger, fault injection, spool, purge and downgrade."""

from __future__ import annotations

import base64
import builtins
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
import zlib

from local_voice_runtime.contracts import Commit, End, SAMPLE_RATE, TimedWord
import local_voice_runtime.journal as journal_mod
from local_voice_runtime.journal import (
    Journal,
    JournalError,
    SPOOL_FILE_BYTES,
    SPOOL_FILE_SAMPLES,
    Spool,
    _encode_line,
    purge,
)

REPO_ROOT = Path(__file__).resolve().parent


def _sample_commits() -> list[Commit]:
    return [
        Commit(0, 16000, 0, "silence", revision=0, text="", level_dbfs=-68.5),
        Commit(
            16000,
            48000,
            1,
            "speech",
            revision=3,
            text="hello world",
            words=(TimedWord(16000, 30000, "hello"), TimedWord(31000, 48000, " world")),
            language="en",
            forced=False,
            revised=False,
        ),
        Commit(48000, 64000, 2, "gap", reason="overrun"),
        Commit(
            64000,
            96000,
            3,
            "speech",
            revision=2,
            text="你好世界",
            language="zh",
            forced=True,
            revised=True,
        ),
    ]


class JournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_roundtrip_permissions_and_hash_filename(self) -> None:
        rec_id = "../../escape/recording:1"
        commits = _sample_commits()
        with Journal.open(self.dir / "sub", rec_id) as j:
            self.assertEqual(j.stored.confirmed_sample, 0)
            self.assertEqual(j.stored.next_index, 0)
            self.assertFalse(j.stored.ended)
            for c in commits:
                j.append(c)
            j.finish(End("completed", 96000, len(commits), 1))
            self.assertTrue(j.stored.ended)
            self.assertEqual(j.stored.confirmed_sample, 96000)
            self.assertEqual(j.stored.next_index, 4)
            self.assertEqual(list(j.commits()), commits)
            expected_name = (
                hashlib.sha256(rec_id.encode("utf-8")).hexdigest()[:32] + ".jsonl"
            )
            self.assertEqual(j.path.name, expected_name)
            self.assertEqual(j.path.parent, self.dir / "sub")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(j.path.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(j.path.stat().st_mode), 0o600)

        # Reopen verifies all lines and reads identical commits
        with Journal.open(self.dir / "sub", rec_id) as j2:
            self.assertEqual(j2.stored.confirmed_sample, 96000)
            self.assertEqual(j2.stored.next_index, 4)
            self.assertTrue(j2.stored.ended)
            self.assertEqual(j2.stored.dropped_bytes, 0)
            self.assertEqual(list(j2.commits()), commits)

    def test_cut_at_every_byte_recovers_exact_prefix(self) -> None:
        rec_id = "cut-every-byte"
        commits = _sample_commits()
        src_dir = self.dir / "src"
        with Journal.open(src_dir, rec_id, fsync=False) as j:
            for c in commits:
                j.append(c)
            j.finish(End("completed", 96000, len(commits), 1))
            journal_name = j.path.name
            full_bytes = j.path.read_bytes()

        lines = full_bytes.splitlines(keepends=True)
        self.assertEqual(len(lines), 6)  # header + 4 commits + end
        boundaries = [0]
        for line in lines:
            boundaries.append(boundaries[-1] + len(line))

        work_dir = self.dir / "work"
        work_dir.mkdir()
        target_path = work_dir / journal_name

        for cut in range(len(full_bytes)):
            target_path.write_bytes(full_bytes[:cut])
            # Count how many full lines are strictly <= cut
            full_lines = sum(1 for b in boundaries[1:] if b <= cut)
            expected_commits = commits[: max(0, min(len(commits), full_lines - 1))]
            expected_ended = full_lines == len(lines)
            if cut == 0:
                expected_dropped = 0
            elif full_lines == 0:
                expected_dropped = cut
            else:
                expected_dropped = cut - boundaries[full_lines]

            with Journal.open(work_dir, rec_id, fsync=False) as reopened:
                self.assertEqual(
                    reopened.stored.next_index, len(expected_commits), f"cut={cut}"
                )
                self.assertEqual(
                    reopened.stored.confirmed_sample,
                    expected_commits[-1].end_sample if expected_commits else 0,
                    f"cut={cut}",
                )
                self.assertEqual(reopened.stored.ended, expected_ended, f"cut={cut}")
                self.assertEqual(
                    reopened.stored.dropped_bytes, expected_dropped, f"cut={cut}"
                )
                self.assertEqual(
                    list(reopened.commits()), expected_commits, f"cut={cut}"
                )

    def test_corrupt_middle_byte_raises_and_leaves_file_unchanged(self) -> None:
        rec_id = "corrupt-middle"
        commits = _sample_commits()
        with Journal.open(self.dir, rec_id, fsync=False) as j:
            for c in commits:
                j.append(c)
            j.finish(End("completed", 96000, len(commits), 1))
            path = j.path
            full = path.read_bytes()

        lines = full.splitlines(keepends=True)
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))

        # Corrupt a byte in header and in each commit (all have at least one good line after them)
        for line_idx in range(len(lines) - 1):
            start = offsets[line_idx]
            end = offsets[line_idx + 1] - 1  # exclude '\n'
            for pos in (start + 2, (start + end) // 2, end - 3):
                mutated = bytearray(full)
                mutated[pos] ^= 0x01
                if mutated[pos] == ord("\n"):
                    mutated[pos] ^= 0x02
                path.write_bytes(bytes(mutated))
                with self.assertRaises(JournalError) as ctx:
                    Journal.open(self.dir, rec_id, fsync=False)
                self.assertEqual(ctx.exception.code, "journal-corrupt")
                self.assertEqual(ctx.exception.offset, start)
                self.assertEqual(path.read_bytes(), bytes(mutated))
                # I10: no transcript text or path in error message
                self.assertNotIn("hello", str(ctx.exception))
                self.assertNotIn(str(self.dir), str(ctx.exception))

    def test_version_2_header_raises_journal_version(self) -> None:
        rec_id = "v2-recording"
        name = hashlib.sha256(rec_id.encode("utf-8")).hexdigest()[:32] + ".jsonl"
        path = self.dir / name
        v2_header = _encode_line(
            {
                "type": "journal",
                "version": 2,
                "recordingId": rec_id,
                "sampleRate": SAMPLE_RATE,
            }
        )
        path.write_bytes(v2_header)
        with self.assertRaises(JournalError) as ctx:
            Journal.open(self.dir, rec_id, fsync=False)
        self.assertEqual(ctx.exception.code, "journal-version")
        self.assertEqual(ctx.exception.offset, 0)
        self.assertEqual(path.read_bytes(), v2_header)

    def test_faults_enospc_fsync_ftruncate(self) -> None:
        rec_id = "faults"
        c0 = Commit(0, 16000, 0, "speech", text="first")
        c1 = Commit(16000, 32000, 1, "speech", text="second")
        c2 = Commit(32000, 48000, 2, "speech", text="third")

        with Journal.open(self.dir, rec_id, fsync=True) as j:
            j.append(c0)
            size_after_c0 = j.path.stat().st_size

            # 1. Short write (ENOSPC after k bytes) rolls back and allows retry
            real_write = os.write

            def short_write(fd: int, data: bytes) -> int:
                return real_write(fd, data[:13])

            with patch("os.write", side_effect=short_write):
                with self.assertRaises(OSError) as ctx:
                    j.append(c1)
                self.assertEqual(ctx.exception.errno, errno.ENOSPC)
            self.assertEqual(j.path.stat().st_size, size_after_c0)
            self.assertEqual(j.stored.next_index, 1)
            self.assertEqual(j.stored.confirmed_sample, 16000)

            # Retry succeeds
            j.append(c1)
            size_after_c1 = j.path.stat().st_size
            self.assertEqual(j.stored.next_index, 2)

            # 2. Failed fsync rolls back cleanly and allows retry
            with patch("os.fsync", side_effect=OSError(errno.EIO, "fsync failed")):
                with self.assertRaises(OSError):
                    j.append(c2)
            self.assertEqual(j.path.stat().st_size, size_after_c1)
            self.assertEqual(j.stored.next_index, 2)

            # 3. Failed ftruncate marks journal unusable for all later appends
            with (
                patch("os.write", side_effect=OSError(errno.ENOSPC, "disk full")),
                patch(
                    "os.ftruncate", side_effect=OSError(errno.EIO, "truncate failed")
                ),
            ):
                with self.assertRaises(OSError):
                    j.append(c2)
            with self.assertRaises(OSError):
                j.append(c2)
            with self.assertRaises(OSError):
                j.finish(End("failed", 32000, 2, 0))

    def test_second_writer_rejected_and_released_after_kill(self) -> None:
        rec_id = "lock-test"
        # Same-process second writer
        with Journal.open(self.dir, rec_id, fsync=False):
            with self.assertRaises(JournalError) as ctx:
                Journal.open(self.dir, rec_id, fsync=False)
            self.assertEqual(ctx.exception.code, "journal-busy")

        # Separate process holds lock; its end releases it, however sudden that is
        script = (
            "import sys, time; "
            f"sys.path.insert(0, {str(REPO_ROOT)!r}); "
            "from local_voice_runtime.journal import Journal; "
            f"j = Journal.open({str(self.dir)!r}, {rec_id!r}, fsync=False); "
            "print('LOCKED', flush=True); "
            "time.sleep(60)"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            ready = proc.stdout.readline().strip()
            self.assertEqual(ready, "LOCKED")
            with self.assertRaises(JournalError) as ctx:
                Journal.open(self.dir, rec_id, fsync=False)
            self.assertEqual(ctx.exception.code, "journal-busy")
            proc.kill()  # SIGKILL, and TerminateProcess on Windows.
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()

        with Journal.open(self.dir, rec_id, fsync=False) as j:
            self.assertEqual(j.stored.next_index, 0)

    def test_a_commit_with_a_wrong_type_is_corrupt_although_its_checksum_fits(self) -> None:
        """It passed open, and the session then died with a TypeError."""
        good = {"type": "transcript", "recordingId": "types", "segmentIndex": 0, "startSample": 0, "endSample": 16000,
                "revision": 0, "text": "a", "isFinal": True, "kind": "speech", "forced": False, "revised": False}
        gap = {"type": "gap", "recordingId": "types", "segmentIndex": 0, "startSample": 0, "endSample": 16000, "reason": "sleep"}
        for number, (base, change) in enumerate((
            (good, {}), (gap, {}), (good, {"text": 123, "revision": "bad"}), (good, {"revision": -1}), (good, {"revision": True}),
            (good, {"forced": 1}), (good, {"language": 5}), (good, {"levelDbfs": "loud"}), (good, {"words": [{"text": "a"}]}),
            (good, {"words": [{"text": "a", "startSample": 2, "endSample": 1}]}), (good, {"words": 5}), (gap, {"reason": 5}),
        )):
            with self.subTest(change=change):
                folder = self.dir / str(number)
                with Journal.open(folder, "types", fsync=False) as journal:
                    path, header = journal.path, journal.path.read_bytes()
                path.write_bytes(header + _encode_line({**base, **change}))
                if not change:
                    Journal.open(folder, "types", fsync=False).close()
                    continue
                with self.assertRaises(JournalError) as caught:
                    Journal.open(folder, "types", fsync=False)
                self.assertEqual((caught.exception.code, caught.exception.offset), ("journal-corrupt", len(header)))

    def test_non_contiguous_append_rejected(self) -> None:
        with Journal.open(self.dir, "invariants", fsync=False) as j:
            with self.assertRaises(ValueError):
                j.append(Commit(100, 200, 0, "speech", text="hole"))
            with self.assertRaises(ValueError):
                j.append(Commit(0, 200, 1, "speech", text="bad index"))
            j.append(Commit(0, 16000, 0, "speech", text="ok"))
            with self.assertRaises(ValueError):
                j.append(Commit(15999, 32000, 1, "speech", text="overlap"))


class SpoolAndPurgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_spool_rotation_discard_and_capacity_limit(self) -> None:
        rec_id = "spool-rec"
        # 25 seconds capacity; 10 s per file -> max 2.5 files
        with Spool(self.dir, rec_id, max_seconds=25) as sp:
            ten_sec = b"\x01\x02" * SPOOL_FILE_SAMPLES
            five_sec = b"\x03\x04" * (5 * SAMPLE_RATE)
            sp.write(0, ten_sec)
            sp.write(SPOOL_FILE_SAMPLES, ten_sec)
            sp.write(2 * SPOOL_FILE_SAMPLES, five_sec)

            files = sorted(sp.directory.glob("*.pcm"))
            self.assertEqual(
                [f.name for f in files],
                [
                    "000000000000.pcm",
                    f"{SPOOL_FILE_SAMPLES:012d}.pcm",
                    f"{2 * SPOOL_FILE_SAMPLES:012d}.pcm",
                ],
            )
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(sp.directory.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(files[0].stat().st_mode), 0o600)

            # Exceeding max_seconds raises ENOSPC and drops nothing
            with self.assertRaises(OSError) as ctx:
                sp.write(2 * SPOOL_FILE_SAMPLES + 5 * SAMPLE_RATE, b"\x05\x06")
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)

            # Pending returns all 3 segments in order
            pending = list(sp.pending())
            self.assertEqual(
                [(s, len(p)) for s, p in pending],
                [
                    (0, SPOOL_FILE_BYTES),
                    (SPOOL_FILE_SAMPLES, SPOOL_FILE_BYTES),
                    (2 * SPOOL_FILE_SAMPLES, 5 * SAMPLE_RATE * 2),
                ],
            )

            # Discard before 15 s removes only file 0 (end=10s <= 15s), keeps file 1 (end=20s)
            sp.discard_before(15 * SAMPLE_RATE)
            self.assertEqual(
                [f.name for f in sorted(sp.directory.glob("*.pcm"))],
                [
                    f"{SPOOL_FILE_SAMPLES:012d}.pcm",
                    f"{2 * SPOOL_FILE_SAMPLES:012d}.pcm",
                ],
            )
            # Capacity freed -> can write again!
            sp.write(2 * SPOOL_FILE_SAMPLES + 5 * SAMPLE_RATE, five_sec)

    def test_the_limit_counts_audio_without_a_commit_also_inside_an_open_file(self) -> None:
        second = b"\x01\x02" * SAMPLE_RATE
        with Spool(self.dir, "small", max_seconds=2) as spool:
            for n in range(0, 30, 2):
                spool.write(n * SAMPLE_RATE, second)
                spool.write(n * SAMPLE_RATE + SAMPLE_RATE, second)
                with self.assertRaises(OSError):
                    spool.write((n + 2) * SAMPLE_RATE, b"\0\0")
                spool.discard_before((n + 2) * SAMPLE_RATE)
                self.assertEqual(list(spool.pending()), [])
        with Spool(self.dir, "open", max_seconds=2) as spool:
            for n in range(30):  # One second always waits, so a file never closes before it holds 10 s.
                spool.write(n * SAMPLE_RATE, second)
                spool.discard_before(n * SAMPLE_RATE)
                self.assertLessEqual(sum(len(pcm) for _, pcm in spool.pending()), SPOOL_FILE_BYTES + len(second))

    def test_a_position_with_more_than_12_digits_is_found_again(self) -> None:
        with Spool(self.dir, "years") as spool:
            spool.write(10**12, b"\1\2")
        with Spool(self.dir, "years") as spool:
            self.assertEqual(list(spool.pending()), [(10**12, b"\1\2")])

    def test_a_refused_chunk_that_crosses_a_file_can_be_written_again(self) -> None:
        """The first part stayed on disk, so the next try of the same chunk raised ValueError into the host."""
        first, chunk = b"\x01\x02" * (SPOOL_FILE_SAMPLES - 800), b"\x03\x04" * 1600
        real, room = os.write, 1600

        def nearly_full(fd: int, data: bytes) -> int:
            nonlocal room
            if len(data) > room:
                raise OSError(errno.ENOSPC, "full")
            room -= len(data)
            return real(fd, data)

        with Spool(self.dir, "full-disk") as spool:
            spool.write(0, first)
            with patch.object(journal_mod.os, "write", nearly_full):
                with self.assertRaises(OSError):
                    spool.write(len(first) // 2, chunk)
            self.assertEqual(list(spool.pending()), [(0, first)])
            spool.write(len(first) // 2, chunk)
            self.assertEqual(b"".join(pcm for _, pcm in spool.pending()), first + chunk)
            following = (len(first) + len(chunk)) // 2
            spool.write(following, b"\x05\x06")  # The file is over 10 s now, so the next chunk starts a new one.
            self.assertTrue((spool.directory / f"{following:012d}.pcm").exists())

    def test_purge_skips_open_and_fresh_recordings(self) -> None:
        old_closed = "old-closed"
        open_old = "open-old"
        fresh_closed = "fresh-closed"

        with (
            Journal.open(self.dir, old_closed, fsync=False) as j1,
            Spool(self.dir, old_closed) as s1,
        ):
            j1.append(Commit(0, 16000, 0, "speech", text="old"))
            s1.write(0, b"\x00\x00" * 100)
            p1, d1 = j1.path, s1.directory

        with Journal.open(self.dir, fresh_closed, fsync=False) as j2:
            j2.append(Commit(0, 16000, 0, "speech", text="fresh"))
            p2 = j2.path

        j_open = Journal.open(self.dir, open_old, fsync=False)
        self.addCleanup(j_open.close)
        j_open.append(Commit(0, 16000, 0, "speech", text="open"))
        s_open = Spool(self.dir, open_old)
        self.addCleanup(s_open.close)
        s_open.write(0, b"\x00\x00" * 100)

        # Backdate old_closed and open_old by 2 hours
        past = time.time() - 7200
        for path in (
            p1,
            d1,
            *(d1.iterdir()),
            j_open.path,
            s_open.directory,
            *(s_open.directory.iterdir()),
        ):
            os.utime(path, (past, past))

        removed = purge(self.dir, older_than_s=3600)
        self.assertIn(p1, removed)
        self.assertIn(d1, removed)
        self.assertFalse(p1.exists())
        self.assertFalse(d1.exists())
        # Open recording and fresh recording are untouched
        self.assertTrue(j_open.path.exists())
        self.assertTrue(s_open.directory.exists())
        self.assertTrue(p2.exists())

    def test_purge_leaves_a_recording_that_the_system_will_not_delete(self) -> None:
        """Windows raises PermissionError for a file that is open elsewhere. purge then stopped in the middle."""
        paths = {}
        for name in ("free", "used", "free too"):
            with Journal.open(self.dir, name, fsync=False) as journal, Spool(self.dir, name) as spool:
                journal.append(Commit(0, 16000, 0, "speech", text=name))
                spool.write(16000, b"\1\2" * 100)
                paths[name] = (journal.path, spool.directory)
        past = time.time() - 7200  # The clock of Windows moves in steps, so "just now" is no safe age.
        for journal_path, folder in paths.values():
            for path in (journal_path, *folder.iterdir(), folder):
                os.utime(path, (past, past))
        real = Path.unlink

        def unlink(path: Path, *args: object, **options: object) -> None:
            if path == paths["used"][0]:
                raise PermissionError(errno.EACCES, "in use", str(path))
            real(path, *args, **options)  # type: ignore[arg-type]

        with (
            patch.object(Path, "unlink", unlink),
            # The order of Windows, where the lock must go before the file. Then the audio must outlive a journal in use.
            patch.object(journal_mod.sys, "platform", "win32"),
            patch.object(journal_mod, "msvcrt", types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=lambda *_: None), create=True),
        ):
            removed = purge(self.dir, older_than_s=3600)
        self.assertEqual(removed, sorted((*paths["free"], *paths["free too"])))
        self.assertTrue(all(path.exists() for path in paths["used"]))

    @unittest.skipIf(sys.platform == "win32", "Windows does not delete a file that is open, so this race cannot happen")
    def test_open_retries_when_purge_unlinks_before_lock(self) -> None:
        with Journal.open(self.dir, "old-race", fsync=False) as j:
            j.append(Commit(0, 16000, 0, "speech", text="one"))
            path = j.path
        past = time.time() - 7200
        os.utime(path, (past, past))

        real_lock = journal_mod._lock_fd
        armed = [True]

        def racing_lock(fd: int) -> None:
            if armed[0]:
                armed[0] = False
                purge(self.dir, older_than_s=3600)
            real_lock(fd)

        with patch.object(journal_mod, "_lock_fd", side_effect=racing_lock):
            with Journal.open(self.dir, "old-race", fsync=False) as j:
                idx = j.stored.next_index
                start = j.stored.confirmed_sample
                j.append(Commit(start, start + 16000, idx, "speech", text="two"))
                with self.assertRaises(JournalError) as ctx:
                    Journal.open(self.dir, "old-race", fsync=False)
                self.assertEqual(ctx.exception.code, "journal-busy")

        with Journal.open(self.dir, "old-race", fsync=False) as again:
            self.assertEqual([c.text for c in again.commits()], ["two"])

    def test_append_and_finish_reject_invalid_records_without_poisoning(self) -> None:
        bad_actions = [
            lambda j: j.finish(End("completed", 48000, 1, 0)),
            lambda j: j.finish(End("cancelled", 47999, 3, 0)),
            lambda j: j.finish(End("recoverable", 48000, 3, 0)),  # type: ignore[arg-type]
            lambda j: j.append(Commit(48000, 64000.0, 3, "speech", text="x")),  # type: ignore[arg-type]
            lambda j: j.append(Commit(48000, 64000, 3, "music", text="x")),  # type: ignore[arg-type]
        ]
        for idx, act in enumerate(bad_actions):
            with self.subTest(case=idx):
                sub = self.dir / f"poison_{idx}"
                with Journal.open(sub, "r", fsync=False) as j:
                    for i in range(3):
                        j.append(
                            Commit(
                                i * 16000, (i + 1) * 16000, i, "speech", text=f"t{i}"
                            )
                        )
                    with self.assertRaises((ValueError, TypeError)):
                        act(j)
                with Journal.open(sub, "r", fsync=False) as reopened:
                    self.assertEqual(reopened.stored.next_index, 3)
                    self.assertEqual(
                        [c.text for c in reopened.commits()], ["t0", "t1", "t2"]
                    )

    def test_spool_rejects_overlapping_write_without_truncating(self) -> None:
        with Spool(self.dir, "no-trunc") as sp:
            sp.write(0, b"\x01\x02" * SPOOL_FILE_SAMPLES)
        with Spool(self.dir, "no-trunc") as sp:
            with self.assertRaises(ValueError):
                sp.write(0, b"\x03\x04" * 1600)
            with self.assertRaises(ValueError):
                sp.write(1000, b"\x03\x04" * 1600)
            end = max((s + len(p) // 2 for s, p in sp.pending()), default=0)
            self.assertEqual(end, SPOOL_FILE_SAMPLES)

    def test_windows_binary_mode_commits_via_locked_fd_and_high_lock_offset(
        self,
    ) -> None:
        # 1. Simulate Windows C runtime text-mode LF -> CRLF when O_BINARY is absent
        fake_o_binary = 0x8000 << 16
        text_fds: set[int] = set()
        real_open, real_write, real_read = os.open, os.write, os.read

        def w_open(path: str, flags: int, mode: int = 0o777, **kw: object) -> int:
            fd = real_open(path, flags & ~fake_o_binary, mode, **kw)  # type: ignore[arg-type]
            if flags & fake_o_binary:
                text_fds.discard(fd)
            else:
                text_fds.add(fd)
            return fd

        def w_write(fd: int, data: bytes) -> int:
            raw = bytes(data)
            if fd not in text_fds:
                return real_write(fd, raw)
            real_write(fd, raw.replace(b"\n", b"\r\n"))
            return len(raw)

        def w_read(fd: int, n: int) -> bytes:
            raw = real_read(fd, n)
            return raw.replace(b"\r\n", b"\n") if fd in text_fds else raw

        if sys.platform == "win32":  # The real thing. With the made-up flag the real one is lost, and files get CR LF.
            fake_o_binary, w_open, w_write, w_read = os.O_BINARY, real_open, real_write, real_read
        had_o_binary = hasattr(os, "O_BINARY")
        prev_o_binary = getattr(os, "O_BINARY", None)
        setattr(os, "O_BINARY", fake_o_binary)
        try:
            with (
                patch.object(os, "open", side_effect=w_open),
                patch.object(os, "write", side_effect=w_write),
                patch.object(os, "read", side_effect=w_read),
            ):
                sub = self.dir / "win_sim"
                with Journal.open(sub, "rec", fsync=False) as j:
                    for i in range(3):
                        j.append(
                            Commit(
                                i * 16000, (i + 1) * 16000, i, "speech", text=f"t{i}"
                            )
                        )
                self.assertNotIn(b"\r", j.path.read_bytes())
                with Journal.open(sub, "rec", fsync=False) as j:
                    self.assertEqual(j.stored.next_index, 3)
                    self.assertEqual(j.stored.dropped_bytes, 0)
                    # Commits must read through the locked fd without opening a second handle
                    real_bopen = builtins.open

                    def deny_path_open(file: object, *a: object, **kw: object):
                        if str(file) == str(j.path):
                            raise PermissionError("mandatory lock blocks second handle")
                        return real_bopen(file, *a, **kw)  # type: ignore[arg-type]

                    with patch.object(builtins, "open", side_effect=deny_path_open):
                        self.assertEqual(
                            [c.text for c in j.commits()], ["t0", "t1", "t2"]
                        )

                pcm = b"".join(int(v).to_bytes(2, "little") for v in range(8000))
                with Spool(sub, "rec") as sp:
                    sp.write(0, pcm)
                    back = b"".join(p for _, p in sp.pending())
                self.assertEqual(back, pcm)
        finally:
            if had_o_binary:
                setattr(os, "O_BINARY", prev_o_binary)
            else:
                delattr(os, "O_BINARY")

        # 2. Verify Windows locking seeks to _WIN_LOCK_OFFSET (far past data), not byte 0
        calls: list[tuple[int, int, int]] = []
        fake_msvcrt = types.SimpleNamespace(
            LK_NBLCK=2,
            LK_UNLCK=0,
            locking=lambda fd, mode, n: calls.append(
                (os.lseek(fd, 0, os.SEEK_CUR), mode, n)
            ),
        )
        probe = self.dir / "lock_probe.bin"
        probe.write_bytes(b"hello")
        fd = os.open(str(probe), os.O_RDWR)
        try:
            os.lseek(fd, 3, os.SEEK_SET)
            with (
                patch.object(sys, "platform", "win32"),
                patch.object(journal_mod, "msvcrt", fake_msvcrt, create=True),
            ):
                journal_mod._lock_fd(fd)
                self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 3)
                journal_mod._unlock_fd(fd)
                self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 3)
            self.assertEqual(
                calls,
                [
                    (journal_mod._WIN_LOCK_OFFSET, 2, 1),
                    (journal_mod._WIN_LOCK_OFFSET, 0, 1),
                ],
            )
        finally:
            os.close(fd)


_START_COMMIT = "63d456aac28a8795c0b2a7e34dbd5b881a942fc7"
_DIST_INDEX_0_1_0_SHA256 = (
    "de1f6a4fd41c5ae1138af1455fbe8c1bc1000cc784aa194a76829da2a8c1118b"
)
# Compressed byte-exact copy of 0.1.0 dist/index.js (used if git history is shallow).
_DIST_INDEX_0_1_0_ZLIB_B64 = (
    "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"
    "3Ffpy9KUDjXg7Rv+eplGxMkAXpYWgr/vq0yFZ3ya4Sb8KzH4UzF4JhBj8woWDZZXvMGzYUw9UcRegNBm4G6w/q+Xg1Evnmyr"
    "Zu33gifg0okq8NRviepTqAIG9O5heTEDBS7y9Hcb8N8ml2g/9wWG0QHo/19WrbiRPT2KNSPoxn4yKxYs5/IxqQB91Tk7LzLU"
    "8hpPjZu9Ae1fih3Hm0yU1Y+7HQJFcpE9wXJFX4tqsil/Hn2i5/M9B+MdXI3esuY9E7TBfo8HdeXmaijSUcq9UsqvTx9cUkfq"
    "qyv5bhh8GbV1Me8PRm31M5Y+xUOx7jVDqjYSIqJFkSiJGj0voURJgr5W8Cy76GvtG8dPf12PY5+gAKsL9czEF+kKNL8U7WUf"
    "dUJvsK7Ku1gVc4t9bxd66azwDisMwgcynmaL7LyYFfjYUwvCgBcHw/+8BBtZOIodWdkhqaJGtFR9HX7XIuWCsQbAONXUSwIy"
    "r34EWAvWJfJ84pzOVRd6y3t50LTrsurJOrgXtJYnEjqaOzrFDDzAzIeNCX5eCpGWcjygGxHzYGPFGHSeUunJD7Hte5Xu4jcI"
    "U16Ut45bZye6lckFIddd2ZfcZLGWFPKi24H7yb3wNOVFWJomoksUtTDZNTK5dm5o05XDihFeSMb+BJp08teHweKsQtE5OEhz"
    "jsUkfGNla1YkMpaHqltrSCVrvpJEKszobddoZws97BWiBbq96LlQUI3tBJMfU2RrrfSRsbXfINi3g3SfaF9+mW4RcmfPvPxS"
    "PQPkt6nrMze0kd5vb39+daOxWI3exzI9wZess0l7wv+xBPPJXvvbmJt+3MW5aND3dDWkrkkWJ1VE1hx9mMvqXnO8y9O/PUO4"
    "HgMjnzSMdmvp7EaqDBK2wo6by9/l1NL0A5X/YcOmOpOLlyol4ZS3ffpuFHkACgaKRBvEU1jt02s6h9WP34ntoSC1C7S5jOqJ"
    "R6CkcvcfRVB1MIsAMBXng1TZYF0vokGW56YBvSQGiSHDd+5XRzPKat6Nu1n+jE9meIWnZTNYBM2PoXHaXwZma65ahkkgONpg"
    "yTYwnbU78cSeqZx60Ct9jEYnQuJXkj9HhhR7hS/CCQqEt7CL0nBdTwXmNJHkJa+k7TCl+QfbBcl8/4RsIhyJ3QqTh/ZQ3gEi"
    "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"
    "75Vanst3kzTO9ip+YmT8P3LnyzY="
)


def _load_0_1_0_dist_index_js() -> bytes:
    """Return the exact 0.1.0 dist/index.js from git history, or the pinned fallback."""
    git = shutil.which("git")
    if git is not None:
        proc = subprocess.run(
            [git, "-C", str(REPO_ROOT), "show", f"{_START_COMMIT}:dist/index.js"],
            capture_output=True,
        )
        if (
            proc.returncode == 0
            and hashlib.sha256(proc.stdout).hexdigest() == _DIST_INDEX_0_1_0_SHA256
        ):
            return proc.stdout
    raw = zlib.decompress(base64.b64decode(_DIST_INDEX_0_1_0_ZLIB_B64))
    assert hashlib.sha256(raw).hexdigest() == _DIST_INDEX_0_1_0_SHA256
    return raw


class DowngradeCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _run_node_replay(
        self, journal_path: Path, recording_id: str
    ) -> dict[str, object]:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        dist_index = self.dir / "index-0.1.0.mjs"
        dist_index.write_bytes(_load_0_1_0_dist_index_js())

        script = """
import { readFileSync } from "node:fs";
import { createLongAudioSession } from %s;
const [journalPath, recordingId] = process.argv.slice(1);
const lines = readFileSync(journalPath, "utf8").trim().split("\\n").map((l) => JSON.parse(l));
const session = createLongAudioSession({ recordingId });
const committedRanges = [];
for (const line of lines) {
  if (line.type === "journal" || line.type === "end") continue;
  if (typeof line.endSample === "number") {
    session.push({ type: "input", recordingId, endSample: line.endSample });
  }
  const res = session.push(line);
  if (res.status === "accepted") {
    for (const c of res.commits) {
      committedRanges.push([c.segmentIndex, c.startSample, c.endSample, c.text]);
    }
  }
}
const finalState = session.finish();
console.log(JSON.stringify({ state: finalState.state, confirmed: finalState.confirmedRange, committedRanges, text: finalState.finalText }));
""" % json.dumps(dist_index.as_uri())

        proc = subprocess.run(
            [
                node,
                "--input-type=module",
                "-e",
                script,
                str(journal_path),
                recording_id,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_downgrade_to_0_1_0_dist_index_js(self) -> None:
        # 1. Without gaps: 0.1.0 reader completes with exact same ranges
        rec_ok = "downgrade-ok"
        commits_ok = [
            Commit(0, 16000, 0, "speech", revision=1, text="hello"),
            Commit(16000, 32000, 1, "silence", revision=0, text="", level_dbfs=-70.0),
            Commit(32000, 48000, 2, "speech", revision=2, text="world"),
        ]
        with Journal.open(self.dir, rec_ok, fsync=False) as j:
            for c in commits_ok:
                j.append(c)
            j.finish(End("completed", 48000, 3, 0))
            ok_path = j.path

        res_ok = self._run_node_replay(ok_path, rec_ok)
        self.assertEqual(res_ok["state"], "completed")
        self.assertEqual(res_ok["confirmed"], {"startSample": 0, "endSample": 48000})
        self.assertEqual(
            res_ok["committedRanges"],
            [[0, 0, 16000, "hello"], [1, 16000, 32000, ""], [2, 32000, 48000, "world"]],
        )

        # 2. With a gap: 0.1.0 reader ignores gap and NEVER reports completed
        rec_gap = "downgrade-gap"
        commits_gap = [
            Commit(0, 16000, 0, "speech", revision=1, text="before"),
            Commit(16000, 32000, 1, "gap", reason="overrun"),
            Commit(32000, 48000, 2, "speech", revision=1, text="after"),
        ]
        with Journal.open(self.dir, rec_gap, fsync=False) as j:
            for c in commits_gap:
                j.append(c)
            j.finish(End("completed", 48000, 3, 1))
            gap_path = j.path

        res_gap = self._run_node_replay(gap_path, rec_gap)
        self.assertNotEqual(res_gap["state"], "completed")
        self.assertEqual(res_gap["state"], "recoverable")


if __name__ == "__main__":
    unittest.main()
