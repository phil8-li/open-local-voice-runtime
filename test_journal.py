"""Tests for local_voice_runtime.journal: CRC32 JSONL ledger, fault injection, spool, purge and downgrade."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

from local_voice_runtime.contracts import Commit, End, SAMPLE_RATE, TimedWord, to_wire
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

        # Separate process holds lock; SIGKILL releases it immediately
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
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        with Journal.open(self.dir, rec_id, fsync=False) as j:
            self.assertEqual(j.stored.next_index, 0)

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
        dist_index = REPO_ROOT / "dist" / "index.js"
        if not dist_index.is_file():
            self.skipTest("dist/index.js not present")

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
