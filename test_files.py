"""Tests for local_voice_runtime.files and local_voice_runtime.__main__ CLI."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import io
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import patch
import wave

from local_voice import InvalidAudioError
from local_voice_runtime.__main__ import (
    EXIT_BAD_INPUT,
    EXIT_INCOMPLETE,
    EXIT_INTERRUPTED,
    EXIT_OK,
    main,
    _Interrupt,
)
from local_voice_runtime.contracts import (
    Commit,
    End,
    EngineError,
    EngineInfo,
    LiveOptions,
    Partial,
    Problem,
    Recognition,
    RecognitionRequest,
    SAMPLE_RATE,
    join_transcript,
)
from local_voice_runtime.files import transcribe_file
from local_voice_runtime.journal import Journal, Spool
from local_voice_runtime.vad import EnergyVad


def _make_wav(
    rate: int,
    channels: int,
    payload: bytes,
    *,
    riff_size: int | None = None,
    data_size: int | None = None,
) -> bytes:
    align = channels * 2
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * align, align, 16)
    dsize = len(payload) if data_size is None else data_size
    body = (
        b"WAVEfmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"data"
        + struct.pack("<I", dsize)
        + payload
    )
    rsize = len(body) if riff_size is None else riff_size
    return b"RIFF" + struct.pack("<I", rsize) + body


def _tone(
    seconds: float, rate: int = SAMPLE_RATE, freq: float = 440.0, amp: int = 8000
) -> bytes:
    n = int(round(seconds * rate))
    return struct.pack(
        f"<{n}h",
        *(int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)),
    )


@dataclass(frozen=True)
class _FakeReport:
    state: str
    end_sample: int
    confirmed_sample: int
    commits: int
    gaps: int
    text: str
    problem: Problem | None


@dataclass(frozen=True)
class _FakeEngineStatus:
    name: str
    available: bool
    info: EngineInfo | None
    model: str | None
    memory_mb: int | None
    reason: str
    install: str


@contextmanager
def _installed(modules: dict[str, ModuleType]):
    """Replace runtime modules for one test. `from . import live` reads the package, which can hold the real one."""
    names = {name.rpartition(".")[2]: module for name, module in modules.items()}
    with patch.dict(sys.modules, modules), patch.multiple("local_voice_runtime", create=True, **names):
        yield


def _make_fake_modules(
    *,
    fail_on_segment: int | None = None,
    engine_unavailable: bool = False,
    transcripts: list[str] | None = None,
    emit_partials: bool = False,
) -> tuple[dict[str, ModuleType], dict[str, object]]:
    """Build lightweight fake live/host/engines/vad modules following the runtime contracts."""
    state: dict[str, object] = {
        "options": [],
        "isolations": [],
        "feeds": [],
        "closed_hosts": 0,
        "resumes": [],
    }
    words_seq = list(transcripts or ["hello world", "second clip", "third clip"])

    class FakeHost:
        def __init__(
            self,
            factory,
            *,
            isolation="thread",
            timeout_s=30,
            max_queue=64,
            warmup=True,
            max_restarts=3,
        ):
            self.factory = factory
            self.isolation = isolation
            state["isolations"].append(isolation)
            self.closed = False

        def close(self, timeout=5):
            if not self.closed:
                self.closed = True
                state["closed_hosts"] = int(state["closed_hosts"]) + 1

    class FakeLiveSession:
        def __init__(
            self,
            engine,
            *,
            vad=None,
            options=LiveOptions(),
            recording_id="recording",
            on_event=None,
            store=None,
            spool=None,
        ):
            self.engine = engine
            self.vad = vad
            self.options = options
            state["options"].append(options)
            self.recording_id = recording_id
            self.on_event = on_event
            self.store = store
            self.spool = spool
            self._confirmed = store.stored.confirmed_sample if store is not None else 0
            self._index = store.stored.next_index if store is not None else 0
            self._next = self._confirmed
            self._buf = bytearray()
            self._commits: list[Commit] = []
            self._problem: Problem | None = None
            self._blocked = False
            self._ended = False

        @property
        def next_sample(self) -> int:
            return self._next

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def _commit_chunk(self, start: int, end: int) -> None:
            if (
                fail_on_segment is not None
                and self._index == fail_on_segment
                and self._problem is None
            ):
                self._blocked = True
                self._problem = Problem(
                    "engine-failed",
                    "RuntimeError",
                    True,
                    start,
                    "Call resume() or resume(skip_utterance=True)",
                )
                if self.on_event is not None:
                    self.on_event(self._problem)
                if not self._blocked:
                    # resume() was invoked synchronously inside on_event
                    return
                return

            if emit_partials and self.on_event is not None:
                p = Partial(start, end, self._index, 1, "", "he", "en")
                self.on_event(p)

            text = words_seq[self._index % len(words_seq)]
            commit = Commit(
                start, end, self._index, "speech", revision=2, text=text, language="en"
            )
            if self.store is not None:
                self.store.append(commit)
            self._commits.append(commit)
            self._confirmed = end
            self._index += 1
            if self.on_event is not None:
                self.on_event(commit)

        def feed(self, pcm, *, start_sample=None, timeout=0) -> bool:
            if self._blocked or self._ended:
                return False
            state["feeds"].append((start_sample, len(pcm), timeout))
            self._buf.extend(pcm)
            self._next += len(pcm) // 2
            # Commit every 1 second (16000 samples = 32000 bytes)
            while len(self._buf) >= SAMPLE_RATE * 2 and not self._blocked:
                del self._buf[: SAMPLE_RATE * 2]
                self._commit_chunk(self._confirmed, self._confirmed + SAMPLE_RATE)
            return not self._blocked

        def resume(self, *, skip_utterance: bool = False) -> None:
            state["resumes"].append(skip_utterance)
            if not self._blocked:
                return
            self._blocked = False
            self._problem = None
            if skip_utterance:
                end = min(self._next, self._confirmed + SAMPLE_RATE)
                gap = Commit(
                    self._confirmed, end, self._index, "gap", reason="engine-failed"
                )
                if self.store is not None:
                    self.store.append(gap)
                self._commits.append(gap)
                self._confirmed = end
                self._index += 1
                if self.on_event is not None:
                    self.on_event(gap)

        def finish(self, timeout=None):
            if self._blocked:
                gaps = sum(1 for c in self._commits if c.kind == "gap")
                text = join_transcript(
                    c.text for c in self._commits if c.kind == "speech" and c.text
                )
                return _FakeReport(
                    "recoverable",
                    self._next,
                    self._confirmed,
                    len(self._commits),
                    gaps,
                    text,
                    self._problem,
                )
            if self._buf:
                rem_samples = len(self._buf) // 2
                self._buf.clear()
                self._commit_chunk(self._confirmed, self._confirmed + rem_samples)
            if self._blocked:
                gaps = sum(1 for c in self._commits if c.kind == "gap")
                text = join_transcript(
                    c.text for c in self._commits if c.kind == "speech" and c.text
                )
                return _FakeReport(
                    "recoverable",
                    self._next,
                    self._confirmed,
                    len(self._commits),
                    gaps,
                    text,
                    self._problem,
                )
            self._ended = True
            gaps = sum(1 for c in self._commits if c.kind == "gap")
            end = End("completed", self._confirmed, self._index, gaps)
            if self.store is not None:
                self.store.finish(end)
            if self.on_event is not None:
                self.on_event(end)
            text = join_transcript(
                c.text for c in self._commits if c.kind == "speech" and c.text
            )
            return _FakeReport(
                "completed",
                self._confirmed,
                self._confirmed,
                self._index,
                gaps,
                text,
                None,
            )

        def cancel(self):
            self._ended = True
            return _FakeReport(
                "cancelled", self._next, self._confirmed, self._index, 0, "", None
            )

    live_mod = ModuleType("local_voice_runtime.live")
    live_mod.LiveSession = FakeLiveSession  # type: ignore[attr-defined]
    live_mod.LiveReport = _FakeReport  # type: ignore[attr-defined]

    host_mod = ModuleType("local_voice_runtime.host")
    host_mod.EngineHost = FakeHost  # type: ignore[attr-defined]

    engines_mod = ModuleType("local_voice_runtime.engines")

    def probe_engines():
        return (
            _FakeEngineStatus(
                "qwen-mlx",
                not engine_unavailable,
                EngineInfo("qwen-mlx", word_times=False, phrases=True),
                "Qwen3-ASR-0.6B-8bit",
                1400,
                "" if not engine_unavailable else "mlx-audio not installed",
                "pip install '.[mlx]'",
            ),
            _FakeEngineStatus(
                "pocketsphinx",
                not engine_unavailable,
                EngineInfo(
                    "pocketsphinx", word_times=True, phrases=False, languages=("en",)
                ),
                "en-us",
                90,
                "",
                "pip install pocketsphinx",
            ),
        )

    def select_engine(
        name="auto", *, model=None, language=None, phrases=False, memory_mb=None
    ):
        if engine_unavailable:
            raise EngineError(
                "engine-unavailable",
                "no local engine available",
                "pip install '.[whisper]'",
            )
        return lambda: None

    engines_mod.EngineStatus = _FakeEngineStatus  # type: ignore[attr-defined]
    engines_mod.probe_engines = probe_engines  # type: ignore[attr-defined]
    engines_mod.select_engine = select_engine  # type: ignore[attr-defined]

    vad_mod = ModuleType("local_voice_runtime.vad")

    class EnergyVad:
        frame_samples = 512

    vad_mod.EnergyVad = EnergyVad  # type: ignore[attr-defined]
    vad_mod.select_vad = lambda name="auto": EnergyVad()  # type: ignore[attr-defined]

    mods = {
        "local_voice_runtime.live": live_mod,
        "local_voice_runtime.host": host_mod,
        "local_voice_runtime.engines": engines_mod,
        "local_voice_runtime.vad": vad_mod,
    }
    return mods, state


class FilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_transcribe_file_defaults_resume_and_error_modes(self) -> None:
        wav_path = self.dir / "clip.wav"
        wav_path.write_bytes(_make_wav(48000, 1, _tone(2.5, 48000)))

        # 1. Default options disable partials & speculation, feed uses timeout=None
        mods, state = _make_fake_modules(transcripts=["one", "two", "three"])
        with _installed(mods):
            report = transcribe_file(wav_path, lambda: None)
        self.assertEqual(report.state, "completed")
        self.assertEqual(report.text, "one two three")
        opts = state["options"][0]
        self.assertFalse(opts.partials)
        self.assertEqual(opts.speculate_ms, 0)
        self.assertTrue(all(t is None for _, _, t in state["feeds"]))

        # 2. on_engine_error='stop' stops on segment 1, journal keeps segment 0, then resumes cleanly
        jdir = self.dir / "j"
        mods_fail, _ = _make_fake_modules(
            fail_on_segment=1, transcripts=["one", "two", "three"]
        )
        with Journal.open(jdir, "rec-1", fsync=False) as store:
            with _installed(mods_fail):
                rep1 = transcribe_file(
                    wav_path, lambda: None, store=store, on_engine_error="stop"
                )
            self.assertEqual(rep1.state, "recoverable")
            self.assertEqual(store.stored.confirmed_sample, SAMPLE_RATE)
            self.assertEqual(store.stored.next_index, 1)
            self.assertFalse(store.stored.ended)

        # Resume from confirmed_sample (16000) -> feeds only the remaining 1.5 s
        mods_ok, state_ok = _make_fake_modules(transcripts=["one", "two", "three"])
        with Journal.open(jdir, "rec-1", fsync=False) as store:
            with _installed(mods_ok):
                rep2 = transcribe_file(wav_path, lambda: None, store=store)
            self.assertEqual(rep2.state, "completed")
            self.assertTrue(store.stored.ended)
            self.assertEqual(state_ok["feeds"][0][0], SAMPLE_RATE)
            all_commits = list(store.commits())
            self.assertEqual([c.text for c in all_commits], ["one", "two", "three"])

        # 3. on_engine_error='gap' calls resume(skip_utterance=True) and completes with a gap
        mods_gap, state_gap = _make_fake_modules(
            fail_on_segment=1, transcripts=["one", "two", "three"]
        )
        events: list[object] = []
        with _installed(mods_gap):
            rep_gap = transcribe_file(
                wav_path, lambda: None, on_event=events.append, on_engine_error="gap"
            )
        self.assertEqual(rep_gap.state, "completed")
        self.assertEqual(rep_gap.gaps, 1)
        self.assertEqual(state_gap["resumes"], [True])

    def test_transcribe_file_repair_flag_and_invalid_args(self) -> None:
        wav_path = self.dir / "unfinished.wav"
        wav_path.write_bytes(
            _make_wav(16000, 1, _tone(1.0, 16000), riff_size=0, data_size=0)
        )
        mods, _ = _make_fake_modules()
        with _installed(mods):
            with self.assertRaises(InvalidAudioError):
                transcribe_file(wav_path, lambda: None, repair=False)
            rep = transcribe_file(wav_path, lambda: None, repair=True)
            self.assertEqual(rep.state, "completed")
            with self.assertRaises(ValueError):
                transcribe_file(wav_path, lambda: None, on_engine_error="ignore")  # type: ignore[arg-type]


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_doctor_text_and_json(self) -> None:
        mods, _ = _make_fake_modules()
        with _installed(mods):
            out, err = io.StringIO(), io.StringIO()
            rc = main(["doctor", "--json"], stdout=out, stderr=err)
            self.assertEqual(rc, EXIT_OK)
            data = json.loads(out.getvalue())
            self.assertEqual(data["vad"], "EnergyVad")
            self.assertEqual(len(data["engines"]), 2)
            self.assertEqual(err.getvalue(), "")

            out2, err2 = io.StringIO(), io.StringIO()
            rc2 = main(["doctor"], stdout=out2, stderr=err2)
            self.assertEqual(rc2, EXIT_OK)
            self.assertIn("qwen-mlx: available", out2.getvalue())

    def test_transcribe_formats_exit_codes_and_no_text_in_stderr(self) -> None:
        wav_path = self.dir / "speech.wav"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(2.0, 16000)))
        mods, _ = _make_fake_modules(transcripts=["你好", "世界"])

        with _installed(mods):
            # text
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(
                    ["transcribe", str(wav_path), "--format", "text"],
                    stdout=out,
                    stderr=err,
                ),
                EXIT_OK,
            )
            self.assertEqual(out.getvalue().strip(), "你好世界")
            self.assertEqual(err.getvalue(), "")

            # srt
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(
                    ["transcribe", str(wav_path), "--format", "srt"],
                    stdout=out,
                    stderr=err,
                ),
                EXIT_OK,
            )
            self.assertIn("00:00:00,000 --> 00:00:01,000\n你好", out.getvalue())
            self.assertIn("00:00:01,000 --> 00:00:02,000\n世界", out.getvalue())

            # vtt
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(
                    ["transcribe", str(wav_path), "--format", "vtt"],
                    stdout=out,
                    stderr=err,
                ),
                EXIT_OK,
            )
            self.assertTrue(out.getvalue().startswith("WEBVTT\n"))
            self.assertIn("00:00:00.000 --> 00:00:01.000\n你好", out.getvalue())

            # json
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(
                    ["transcribe", str(wav_path), "--format", "json"],
                    stdout=out,
                    stderr=err,
                ),
                EXIT_OK,
            )
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["state"], "completed")
            self.assertEqual(payload["text"], "你好世界")
            self.assertEqual(len(payload["segments"]), 2)

        # A cached model above the default budget: the fix names an option that this command has
        needs_memory = EngineError("engine-unavailable", "too large", "increase memory_mb to at least 2160")
        with patch("local_voice_runtime.engines.select_engine", side_effect=needs_memory) as select:
            err = io.StringIO()
            rc = main(["transcribe", str(wav_path), "--memory-mb", "2000"], stdout=io.StringIO(), stderr=err)
            self.assertEqual((rc, select.call_args.kwargs["memory_mb"]), (EXIT_BAD_INPUT, 2000))
            self.assertIn("Fix: add --memory-mb 2160\n", err.getvalue())

        # No engine -> exit 2 with exact install command on stderr
        mods_unavail, _ = _make_fake_modules(engine_unavailable=True)
        with _installed(mods_unavail):
            out, err = io.StringIO(), io.StringIO()
            rc = main(["transcribe", str(wav_path)], stdout=out, stderr=err)
            self.assertEqual(rc, EXIT_BAD_INPUT)
            self.assertIn("pip install", err.getvalue())

        # Incomplete -> exit 3 with continue command on stderr, and NO transcript text on stderr
        jdir = self.dir / "jcli"
        mods_inc, _ = _make_fake_modules(
            fail_on_segment=1, transcripts=["SECRET_TRANSCRIPT_WORD", "two"]
        )
        with _installed(mods_inc):
            out, err = io.StringIO(), io.StringIO()
            rc = main(
                ["transcribe", str(wav_path), "--journal", str(jdir)],
                stdout=out,
                stderr=err,
            )
            self.assertEqual(rc, EXIT_INCOMPLETE)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("Continue:", err.getvalue())
            self.assertIn("--journal", err.getvalue())
            self.assertNotIn("SECRET_TRANSCRIPT_WORD", err.getvalue())

        # Re-running with the same --journal resumes and exits 0 with combined text
        mods_ok, _ = _make_fake_modules(transcripts=["SECRET_TRANSCRIPT_WORD", "two"])
        with _installed(mods_ok):
            out, err = io.StringIO(), io.StringIO()
            rc = main(
                ["transcribe", str(wav_path), "--journal", str(jdir)],
                stdout=out,
                stderr=err,
            )
            self.assertEqual(rc, EXIT_OK)
            self.assertEqual(out.getvalue().strip(), "SECRET_TRANSCRIPT_WORD two")

    def test_stream_writes_input_stored_commits_and_uses_process_isolation(
        self,
    ) -> None:
        jdir = self.dir / "stream_j"
        # Pre-seed journal with 1 stored commit [0, 16000)
        with Journal.open(jdir, "stream", fsync=False) as j:
            j.append(Commit(0, 16000, 0, "speech", revision=1, text="stored-first"))

        # Feed 1.0 s of 48 kHz mono s16 PCM on stdin (normalizes to 16000 samples)
        raw_stdin = io.BytesIO(_tone(1.0, 48000))
        out, err = io.StringIO(), io.StringIO()
        mods, state = _make_fake_modules(
            transcripts=["stored-first", "live-second"], emit_partials=True
        )

        with _installed(mods):
            rc = main(
                [
                    "stream",
                    "--rate",
                    "48000",
                    "--channels",
                    "1",
                    "--sample-format",
                    "s16",
                    "--journal",
                    str(jdir),
                ],
                stdin=raw_stdin,
                stdout=out,
                stderr=err,
            )
        self.assertEqual(rc, EXIT_OK)
        # Only where a second run goes on. A killed run could not say it.
        self.assertRegex(err.getvalue(), r"\AThe input goes on at sample 16000 .*--start-sample.*\n\Z")
        self.assertEqual(state["isolations"], ["process"])
        self.assertEqual(state["closed_hosts"], 1)

        events = [
            json.loads(line) for line in out.getvalue().splitlines() if line.strip()
        ]
        # A receiver can still have partials of the process before, so it hears first that a new one goes on.
        self.assertEqual(events.pop(0), {"type": "resume", "recordingId": "stream"})
        # The next two events must be input(16000) followed by stored commit 0
        self.assertEqual(
            events[0], {"type": "input", "recordingId": "stream", "endSample": 16000}
        )
        self.assertEqual(events[1]["type"], "transcript")
        self.assertEqual(events[1]["segmentIndex"], 0)
        self.assertEqual(events[1]["text"], "stored-first")
        # Every transcript/gap must be preceded by an input line with endSample >= event.endSample
        seen_input = 0
        for ev in events:
            if ev["type"] == "input":
                self.assertGreater(ev["endSample"], seen_input)
                seen_input = ev["endSample"]
            elif ev["type"] in ("transcript", "gap"):
                self.assertLessEqual(ev["endSample"], seen_input)
        self.assertEqual(events[-1]["type"], "end")
        self.assertEqual(events[-1]["state"], "completed")

        # Invalid sample rate -> exit 2 before touching engine
        out2, err2 = io.StringIO(), io.StringIO()
        with _installed(mods):
            rc2 = main(
                ["stream", "--rate", "100"],
                stdin=io.BytesIO(b""),
                stdout=out2,
                stderr=err2,
            )
        self.assertEqual(rc2, EXIT_BAD_INPUT)

    def test_stream_refuses_already_ended_journal_completed_and_cancelled(self) -> None:
        jdir = self.dir / "stream_rerun"
        mods1, _ = _make_fake_modules(transcripts=["monday one", "monday two"])
        with _installed(mods1):
            rc1 = main(
                ["stream", "--journal", str(jdir)],
                stdin=io.BytesIO(_tone(2.0)),
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
        self.assertEqual(rc1, EXIT_OK)

        # Second dictation with the same recording ID must be refused, not silently drop stdin
        mods2, _ = _make_fake_modules(transcripts=["tuesday one", "tuesday two"])
        stdin2, out2, err2 = io.BytesIO(_tone(2.0)), io.StringIO(), io.StringIO()
        with _installed(mods2):
            rc2 = main(
                ["stream", "--journal", str(jdir)],
                stdin=stdin2,
                stdout=out2,
                stderr=err2,
            )
        self.assertEqual(rc2, EXIT_BAD_INPUT)
        self.assertEqual(out2.getvalue(), "")
        self.assertIn("journal-ended", err2.getvalue())
        self.assertIn("--recording-id", err2.getvalue())

        # Stored cancelled end must also refuse with non-zero exit
        jdir_cancel = self.dir / "stream_cancelled"
        with Journal.open(jdir_cancel, "stream", fsync=False) as j:
            j.append(Commit(0, 16000, 0, "speech", text="first"))
            j.finish(End("cancelled", 80000, 1, 0))
        out3, err3 = io.StringIO(), io.StringIO()
        with _installed(mods2):
            rc3 = main(
                ["stream", "--journal", str(jdir_cancel)],
                stdin=io.BytesIO(_tone(1.0)),
                stdout=out3,
                stderr=err3,
            )
        self.assertEqual(rc3, EXIT_BAD_INPUT)
        self.assertIn("state=cancelled", err3.getvalue())

    def test_transcribe_replaced_file_at_same_path_uses_new_journal(self) -> None:
        wav_path = self.dir / "memo.wav"
        jdir = self.dir / "j_rep"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(2.0)))
        mods1, _ = _make_fake_modules(transcripts=["monday", "end"])
        out1, err1 = io.StringIO(), io.StringIO()
        with _installed(mods1):
            rc1 = main(
                ["transcribe", str(wav_path), "--journal", str(jdir)],
                stdout=out1,
                stderr=err1,
            )
        self.assertEqual(rc1, EXIT_OK)
        self.assertEqual(out1.getvalue().strip(), "monday end")

        # Replace file at the same path -> must transcribe the new content
        wav_path.write_bytes(_make_wav(16000, 1, _tone(3.0, freq=900)))
        mods2, state2 = _make_fake_modules(transcripts=["tuesday", "is", "new"])
        out2, err2 = io.StringIO(), io.StringIO()
        with _installed(mods2):
            rc2 = main(
                ["transcribe", str(wav_path), "--journal", str(jdir)],
                stdout=out2,
                stderr=err2,
            )
        self.assertEqual(rc2, EXIT_OK)
        self.assertEqual(out2.getvalue().strip(), "tuesday is new")
        self.assertGreater(len(state2["feeds"]), 0)

        # Partial run followed by replaced file must not mix transcripts
        jdir2 = self.dir / "j_rep_partial"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(2.0)))
        mods3, _ = _make_fake_modules(transcripts=["monday", "end"], fail_on_segment=1)
        with _installed(mods3):
            rc3 = main(
                ["transcribe", str(wav_path), "--journal", str(jdir2)],
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
        self.assertEqual(rc3, EXIT_INCOMPLETE)

        wav_path.write_bytes(_make_wav(16000, 1, _tone(3.0, freq=900)))
        mods4, _ = _make_fake_modules(transcripts=["tuesday", "is", "new"])
        out4, err4 = io.StringIO(), io.StringIO()
        with _installed(mods4):
            rc4 = main(
                ["transcribe", str(wav_path), "--journal", str(jdir2)],
                stdout=out4,
                stderr=err4,
            )
        self.assertEqual(rc4, EXIT_OK)
        self.assertEqual(out4.getvalue().strip(), "tuesday is new")

    def test_stream_drops_trailing_partial_frame_and_finishes_utterance(self) -> None:
        mods, _ = _make_fake_modules(transcripts=["first", "last"])
        out, err = io.StringIO(), io.StringIO()
        with _installed(mods):
            rc = main(
                ["stream"],
                stdin=io.BytesIO(_tone(1.5) + b"\x01"),
                stdout=out,
                stderr=err,
            )
        self.assertEqual(rc, EXIT_OK)
        texts = [
            e["text"]
            for e in map(json.loads, out.getvalue().splitlines())
            if e["type"] == "transcript"
        ]
        self.assertEqual(texts, ["first", "last"])
        self.assertIn("dropped 1 trailing incomplete PCM byte", err.getvalue())

    def test_transcribe_gap_mode_reports_missing_ranges_on_stderr(self) -> None:
        wav_path = self.dir / "gap.wav"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(3.0)))
        for fmt in ("text", "srt", "vtt"):
            with self.subTest(fmt=fmt):
                mods, _ = _make_fake_modules(
                    fail_on_segment=1, transcripts=["one", "two", "three"]
                )
                out, err = io.StringIO(), io.StringIO()
                with _installed(mods):
                    rc = main(
                        [
                            "transcribe",
                            str(wav_path),
                            "--on-engine-error",
                            "gap",
                            "--format",
                            fmt,
                        ],
                        stdout=out,
                        stderr=err,
                    )
                self.assertEqual(rc, EXIT_OK)
                self.assertIn("gap:", err.getvalue())
                self.assertIn("engine-failed", err.getvalue())

    def test_stream_uses_read1_for_low_latency_pipe_reads(self) -> None:
        r_fd, w_fd = os.pipe()
        mods, state = _make_fake_modules()
        out, err = io.StringIO(), io.StringIO()
        with _installed(mods):
            reader = os.fdopen(r_fd, "rb")
            t = threading.Thread(
                target=main,
                args=(["stream"],),
                kwargs={"stdin": reader, "stdout": out, "stderr": err},
            )
            t.start()
            try:
                os.write(w_fd, bytes(3840))
                deadline = time.monotonic() + 2.0
                fed = 0
                while time.monotonic() < deadline:
                    fed = sum(n for _, n, _ in state["feeds"])
                    if fed >= 3840:
                        break
                    time.sleep(0.02)
                self.assertEqual(fed, 3840)
            finally:
                os.close(w_fd)
                t.join(timeout=5)
                reader.close()

    def test_closed_stdin_and_narrow_stdout_encoding_no_traceback(self) -> None:
        wav_path = self.dir / "cjk.wav"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(1.0)))
        mods, _ = _make_fake_modules(transcripts=["你好"])
        with _installed(mods), patch.object(sys, "stdin", None):
            out_doc, err_doc = io.StringIO(), io.StringIO()
            self.assertEqual(main(["doctor"], stdout=out_doc, stderr=err_doc), EXIT_OK)
            out_tx, err_tx = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(["transcribe", str(wav_path)], stdout=out_tx, stderr=err_tx),
                EXIT_OK,
            )
            out_st, err_st = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(["stream"], stdout=out_st, stderr=err_st), EXIT_BAD_INPUT
            )
            self.assertIn("standard input is closed", err_st.getvalue())

        # Narrow cp1252 TextIOWrapper must write UTF-8 without UnicodeEncodeError
        raw_buf = io.BytesIO()
        cp1252_out = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
        err_buf = io.StringIO()
        with _installed(mods):
            rc = main(["transcribe", str(wav_path)], stdout=cp1252_out, stderr=err_buf)
        cp1252_out.flush()
        self.assertEqual(rc, EXIT_OK)
        self.assertEqual(raw_buf.getvalue().decode("utf-8").strip(), "你好")

    def test_continue_command_flags_no_journal_notice_stored_end_and_missing_file(
        self,
    ) -> None:
        wav_path = self.dir / "inc.wav"
        wav_path.write_bytes(_make_wav(16000, 1, _tone(2.0)))

        # 1. Incomplete without --journal explains progress was not saved
        mods_fail, _ = _make_fake_modules(fail_on_segment=1)
        out, err = io.StringIO(), io.StringIO()
        with _installed(mods_fail):
            rc = main(["transcribe", str(wav_path)], stdout=out, stderr=err)
        self.assertEqual(rc, EXIT_INCOMPLETE)
        self.assertIn("Progress was not saved", err.getvalue())

        # 2. _continue_transcribe_command preserves --on-engine-error gap
        from local_voice_runtime.__main__ import (
            _build_parser,
            _continue_transcribe_command,
        )

        parsed = _build_parser().parse_args(
            ["transcribe", str(wav_path), "--journal", "/j", "--on-engine-error", "gap"]
        )
        self.assertIn("--on-engine-error gap", _continue_transcribe_command(parsed))

        # 3. Stored non-completed end explains why it exited 3
        jdir = self.dir / "j_cancelled"
        with Journal.open(jdir, "fixed-id", fsync=False) as j:
            j.append(Commit(0, 16000, 0, "speech", text="one"))
            j.finish(End("cancelled", 32000, 1, 0))
        mods_ok, _ = _make_fake_modules()
        out3, err3 = io.StringIO(), io.StringIO()
        with _installed(mods_ok):
            rc3 = main(
                [
                    "transcribe",
                    str(wav_path),
                    "--journal",
                    str(jdir),
                    "--recording-id",
                    "fixed-id",
                ],
                stdout=out3,
                stderr=err3,
            )
        self.assertEqual(rc3, EXIT_INCOMPLETE)
        self.assertIn("state=cancelled", err3.getvalue())

        # 4. Missing file does not leak local file path in stderr
        secret_missing = self.dir / "secret_missing_name.wav"
        out4, err4 = io.StringIO(), io.StringIO()
        with _installed(mods_ok):
            rc4 = main(["transcribe", str(secret_missing)], stdout=out4, stderr=err4)
        self.assertEqual(rc4, EXIT_BAD_INPUT)
        self.assertNotIn("secret_missing_name", err4.getvalue())


class HeardEngine:
    """For a child process, so it lives at module level. It hears one word, or never answers."""

    info = EngineInfo("heard")

    def __init__(self, hangs: bool = False) -> None:
        self.hangs = hangs

    def run(self, request: RecognitionRequest) -> Recognition:
        if self.hangs and any(request.pcm):  # The warm-up request is silence.
            time.sleep(60)
        return Recognition("heard" if any(request.pcm) else "")

    def close(self) -> None:
        pass


class FailsOnce(HeardEngine):
    """It never understands the second of three utterances, the one at 2 s."""

    def run(self, request: RecognitionRequest) -> Recognition:
        if 24_000 < request.start_sample < 40_000:
            raise RuntimeError("model error")
        return super().run(request)


def no_engine() -> HeardEngine:
    raise EngineError("engine-unavailable", "no model", "install it")


class RealStreamTests(unittest.TestCase):
    """`stream` with the real session, journal, spool and engine process."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name

    def stream(self, pcm: bytes, *options: str, engine: object = HeardEngine) -> tuple[int, list[dict[str, object]], str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("local_voice_runtime.engines.select_engine", return_value=engine),
            patch("local_voice_runtime.vad.select_vad", EnergyVad),
        ):
            code = main(["stream", *options], stdin=io.BytesIO(pcm), stdout=out, stderr=err)
        return code, [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    def test_input_never_promises_audio_that_was_refused(self) -> None:
        code, events, _ = self.stream(_tone(65.0), engine=no_engine)
        self.assertEqual(code, EXIT_BAD_INPUT)
        self.assertEqual(events[-1]["type"], "end")
        inputs = [event["endSample"] for event in events if event["type"] == "input"]
        self.assertGreater(len(inputs), 100)
        self.assertEqual(max(inputs), events[-1]["endSample"])

    def test_one_bad_utterance_can_become_a_gap(self) -> None:
        pcm = (_tone(1.0) + bytes(32_000)) * 3
        code, events, _ = self.stream(pcm, "--on-engine-error", "gap", engine=FailsOnce)
        self.assertEqual((code, events[-1]["state"], events[-1]["gaps"]), (EXIT_OK, "completed", 1))
        self.assertEqual([event["text"] for event in events if event.get("isFinal") and event["text"]], ["heard"] * 2)
        kinds = [event["type"] for event in events]
        at = kinds.index("error")
        self.assertEqual(kinds[at + 1 : at + 3], ["resume", "gap"])
        code, events, _ = self.stream(pcm, engine=FailsOnce)  # The default is still to stop.
        self.assertEqual((code, events[-1]["state"]), (EXIT_INCOMPLETE, "failed"))

    def crashed(self) -> None:
        """What a killed process leaves: 1 s with text, and 2 s of speech without."""
        with Journal.open(self.folder, "stream", fsync=False) as store, Spool(self.folder, "stream") as spool:
            store.append(Commit(0, 16_000, 0, "speech", revision=1, text="stored"))
            spool.write(16_000, _tone(2.0))

    def test_a_spool_brings_back_the_audio_of_a_killed_process(self) -> None:
        self.crashed()
        code, events, _ = self.stream(bytes(32_000), "--journal", self.folder, "--spool")
        self.assertEqual((code, events[-1]["endSample"], events[-1]["gaps"]), (EXIT_OK, 64_000, 0))
        self.assertEqual([event["text"] for event in events if event.get("isFinal") and event["text"]], ["stored", "heard"])
        self.assertEqual(list(Path(self.folder).glob("*.audio/*.pcm")), [])

    def test_a_second_run_says_where_it_goes_on(self) -> None:
        """A killed run cannot name --start-sample, and the audio that it lost left no gap and no message."""
        pcm = bytes(32_000)
        self.assertEqual(self.stream(pcm)[2], "")  # No journal.
        self.assertEqual(self.stream(pcm, "--journal", self.folder, "--recording-id", "new")[2], "")
        for name, options, sample in (("a", (), 16_000), ("b", ("--spool",), 48_000)):
            self.folder = str(Path(self.folder, name))
            self.crashed()
            code, events, err = self.stream(pcm, "--journal", self.folder, *options)
            self.assertEqual((code, len(err.splitlines())), (EXIT_OK, 1))
            self.assertIn(f"sample {sample} ", err)
            self.assertIn("--start-sample", err)
            self.assertEqual(events[-1]["endSample"], sample + 16_000)
        Journal.open(self.folder, "killed before a commit").close()
        _, _, err = self.stream(pcm, "--journal", self.folder, "--recording-id", "killed before a commit")
        self.assertIn("sample 0 ", err)
        self.folder = str(Path(self.folder, "c"))
        self.crashed()
        self.assertEqual(self.stream(pcm, "--journal", self.folder, "--start-sample", "16000")[2], "")

    def test_a_message_that_nobody_reads_does_not_end_a_second_run(self) -> None:
        """The stream kept the line that failed, and wrote it again when the engine process started."""
        self.crashed()
        script = (
            "import sys; from test_files import HeardEngine;"
            "import local_voice_runtime.engines as engines, local_voice_runtime.__main__ as command;"
            "engines.select_engine = lambda *_, **__: HeardEngine;"
            "import local_voice_runtime.vad as vad; vad.select_vad = lambda *_: vad.EnergyVad();"
            f"sys.exit(command.main(['stream', '--spool', '--journal', {self.folder!r}]))"
        )
        reader, writer = os.pipe()
        os.close(reader)
        self.addCleanup(os.close, writer)
        done = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parent, input=bytes(32_001),
                              stdout=subprocess.PIPE, stderr=writer, timeout=60)
        end = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual((done.returncode, end["state"], end["endSample"]), (EXIT_OK, "completed", 64_000))

    def test_a_start_position_names_the_audio_that_nobody_kept(self) -> None:
        self.crashed()
        code, events, _ = self.stream(_tone(1.0) + bytes(32_000), "--journal", self.folder, "--start-sample", "128000")
        self.assertEqual((code, events[-1]["endSample"], events[-1]["gaps"]), (EXIT_OK, 160_000, 1))
        gap = next(event for event in events if event["type"] == "gap")
        self.assertEqual((gap["startSample"], gap["endSample"], gap["reason"]), (16_000, 128_000, "discontinuity"))

    def test_a_start_position_before_the_end_of_the_journal_repeats_nothing(self) -> None:
        self.crashed()
        code, events, _ = self.stream(bytes(16_000) + _tone(1.0), "--journal", self.folder, "--start-sample", "8000")
        self.assertEqual((code, events[-1]["endSample"], events[-1]["gaps"]), (EXIT_OK, 32_000, 0))

    def test_a_full_spool_ends_as_incomplete_and_can_continue(self) -> None:
        with patch("local_voice_runtime.__main__.Spool", partial(Spool, max_seconds=1)):
            code, events, err = self.stream(_tone(3.0), "--journal", self.folder, "--spool")
        self.assertEqual((code, events[-1]["type"], events[-1]["state"]), (EXIT_INCOMPLETE, "end", "failed"))
        self.assertIn("reason=storage-failed", err)
        self.assertIn("--spool", err)
        self.assertIn("--start-sample", err)
        with Journal.open(self.folder, "stream") as store:
            self.assertFalse(store.stored.ended)

    def test_wrong_options_are_refused_before_an_engine_loads(self) -> None:
        for options, word in (
            (("--spool",), "--journal"), (("--start-sample", "-1"), "start_sample"), (("--phrase", "a" * 1025), "invalid-options"),
        ):
            code, events, err = self.stream(b"", *options, engine=None)
            self.assertEqual((code, events), (EXIT_BAD_INPUT, []))
            self.assertIn(word, err)


@unittest.skipIf(sys.platform == "win32", "Windows cannot send Ctrl+C to one child process")
class InterruptTests(unittest.TestCase):
    """The usual way to stop `recorder | local-voice-live stream` lost all speech that had no final text yet."""

    @staticmethod
    def script(hangs: bool, command: list[str]) -> str:
        return (
            "import sys; from functools import partial; from test_files import HeardEngine;"
            "import local_voice_runtime.engines as engines, local_voice_runtime.__main__ as command;"
            f"engines.select_engine = lambda *_, **__: partial(HeardEngine, {hangs});"
            # A neural detector, where one is installed, rightly hears no speech in a tone.
            "import local_voice_runtime.vad as vad; vad.select_vad = lambda *_: vad.EnergyVad();"
            f"sys.exit(command.main({command!r}))"
        )

    def stream(self, hangs: bool, journal: str) -> subprocess.Popen[bytes]:
        process = subprocess.Popen(
            [sys.executable, "-c", self.script(hangs, ["stream", "--journal", journal])],
            cwd=Path(__file__).resolve().parent,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(process.kill)
        limit = threading.Timer(60, process.kill)  # Without an event, the loop below would wait for ever.
        limit.start()
        self.addCleanup(limit.cancel)
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(_tone(2.0, 16000, amp=8000))  # No pause, so no text is final. The pipe stays open.
        process.stdin.flush()
        for line in process.stdout:
            if json.loads(line).get("endSample", 0) >= 31_000:
                break
        return process

    def test_the_first_ctrl_c_writes_the_rest_of_the_text(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            process = self.stream(False, folder)
            time.sleep(0.2)  # Now it waits in the read.
            process.send_signal(signal.SIGINT)
            out, err = process.communicate(timeout=60)
        events = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(process.returncode, EXIT_OK, err)
        self.assertEqual([e["text"] for e in events if e.get("isFinal")], ["heard"])
        self.assertEqual((events[-1]["type"], events[-1]["state"]), ("end", "completed"))
        self.assertNotIn(b"Traceback", err)

    def test_a_press_never_raises_in_the_middle_of_a_call(self) -> None:
        """An exception between two steps of a lock left it closed. The command then waited forever, or ended with a RuntimeError."""
        begun, go_on = threading.Event(), threading.Event()

        def work() -> str:
            begun.set()
            go_on.wait(30)
            return "done"

        with _Interrupt(2) as interrupt:
            signal.raise_signal(signal.SIGINT)
            self.assertTrue(interrupt.stopped)
            self.assertEqual(interrupt.read(lambda size: b"more", 4), b"")
            self.assertEqual(interrupt.call(lambda: "the rest"), "the rest")

            def press() -> None:
                if begun.wait(30):
                    os.kill(os.getpid(), signal.SIGINT)

            thread = threading.Thread(target=press, daemon=True)
            thread.start()
            with self.assertRaises(KeyboardInterrupt):
                interrupt.call(work)
            thread.join(30)
            go_on.set()
            ran: list[int] = []
            with self.assertRaises(KeyboardInterrupt):  # Nothing begins after the press that stops.
                interrupt.call(ran.append, 1)
            self.assertEqual(ran, [])

        with _Interrupt(1) as interrupt:
            signal.raise_signal(signal.SIGINT)  # No exception here: this thread could hold a lock.
            with self.assertRaises(KeyboardInterrupt):
                interrupt.call(work)

    def test_a_blocked_read_ends_and_keeps_what_it_has(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("Only the main thread hears Ctrl+C")
        source, end = os.pipe()
        limit = threading.Timer(30, os.close, (end,))  # The read ends then, and the test fails and does not hang.
        self.addCleanup(lambda: limit.cancel() if limit.finished.is_set() else (limit.cancel(), os.close(end)))
        with open(source, "rb") as stream, _Interrupt(2) as interrupt:
            limit.start()
            os.write(end, b"abc")
            self.assertEqual(interrupt.read(stream.read1, 4096), b"abc")
            press = threading.Timer(0.2, os.kill, (os.getpid(), signal.SIGINT))
            press.start()
            self.assertEqual(interrupt.read(stream.read1, 4096), b"")
            press.join()
            self.assertTrue(interrupt.stopped)

    def test_all_calls_share_one_thread_and_an_error_arrives(self) -> None:
        """One thread for each chunk took more than twice the CPU time."""
        with _Interrupt(2) as interrupt:
            self.assertEqual(len({interrupt.call(threading.get_ident) for _ in range(100)}), 1)
            with self.assertRaises(BrokenPipeError):
                interrupt.call(self.fail_with, BrokenPipeError())
            self.assertEqual(interrupt.call(int, "7"), 7)

    @staticmethod
    def fail_with(error: Exception) -> None:
        raise error

    def test_a_press_ends_a_transcription_that_can_go_on(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            audio = Path(folder) / "a.wav"
            with wave.open(str(audio), "wb") as file:
                file.setparams((1, 2, 16000, 0, "NONE", ""))
                file.writeframes(_tone(2.0, 16000, amp=8000))
            command = ["transcribe", str(audio), "--journal", str(Path(folder) / "j"), "--recording-id", "r"]
            process = subprocess.Popen(
                [sys.executable, "-c", self.script(True, command)],
                cwd=Path(__file__).resolve().parent, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )  # fmt: skip
            self.addCleanup(process.kill)
            until = time.monotonic() + 60
            while time.monotonic() < until and not list(Path(folder).glob("j/**/*")):
                time.sleep(0.05)
            time.sleep(0.5)
            process.send_signal(signal.SIGINT)
            out, err = process.communicate(timeout=60)
            again = subprocess.run(
                [sys.executable, "-c", self.script(False, command)],
                cwd=Path(__file__).resolve().parent, capture_output=True, timeout=60,
            )  # fmt: skip
        self.assertEqual((process.returncode, out), (EXIT_INTERRUPTED, b""), err)
        self.assertIn(b"Continue: local-voice-live transcribe", err)
        self.assertNotIn(b"Traceback", err)
        self.assertEqual((again.returncode, again.stdout.split()), (EXIT_OK, [b"heard"]), again.stderr)

    def test_a_press_at_the_end_does_not_wait_for_the_engine(self) -> None:
        """After the last line the command closes the engine. Ctrl+C raised there, and left the journal open."""
        with tempfile.TemporaryDirectory() as folder:
            script = self.script(False, ["stream", "--journal", folder]).replace(
                "sys.exit(", "import local_voice_runtime.host as host, time; close = host.EngineHost.close;"
                "host.EngineHost.close = lambda self, timeout=5: (timeout and time.sleep(30), close(self, timeout));sys.exit("
            )  # fmt: skip
            process = subprocess.Popen(
                [sys.executable, "-c", script], cwd=Path(__file__).resolve().parent,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )  # fmt: skip
            self.addCleanup(process.kill)
            limit = threading.Timer(60, process.kill)
            limit.start()
            self.addCleanup(limit.cancel)
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(_tone(1.0, 16000, amp=8000))
            process.stdin.close()
            process.stdin = None  # communicate() would flush it.
            for line in process.stdout:
                if json.loads(line)["type"] == "end":
                    break
            time.sleep(0.5)
            begin = time.monotonic()
            process.send_signal(signal.SIGINT)
            time.sleep(0.2)
            process.send_signal(signal.SIGINT)
            _, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, EXIT_OK, err)
        self.assertLess(time.monotonic() - begin, 10)
        self.assertNotIn(b"Traceback", err)

    def test_the_second_ctrl_c_stops_at_once(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            process = self.stream(True, folder)
            time.sleep(0.2)
            process.send_signal(signal.SIGINT)
            assert process.stderr is not None
            self.assertIn(b"press Ctrl+C again", process.stderr.readline())
            time.sleep(0.5)  # The engine has the rest of the text now, and never answers.
            begin = time.monotonic()
            process.send_signal(signal.SIGINT)
            _, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, EXIT_INTERRUPTED, err)
        self.assertLess(time.monotonic() - begin, 4, "It waited for the request that hangs")
        self.assertIn(b"Continue: local-voice-live stream", err)
        self.assertNotIn(b"Traceback", err)


class RealLiveIntegrationTest(unittest.TestCase):
    """Runs transcribe_file against the real LiveSession when the live module is present."""

    def test_transcribe_file_with_real_live_session(self) -> None:
        try:
            from local_voice_runtime.live import LiveSession  # noqa: F401
        except ImportError:
            self.skipTest("local_voice_runtime.live is not present in this checkout")

        class DeterministicVad:
            frame_samples = 512

            def probability(self, frame: bytes) -> float:
                samples = struct.unpack(f"<{len(frame) // 2}h", frame)
                peak = max((abs(s) for s in samples), default=0)
                return 0.9 if peak > 1000 else 0.05

            def reset(self) -> None:
                pass

        class EchoEngine:
            info = EngineInfo("echo")

            def run(self, request: RecognitionRequest) -> Recognition:
                return Recognition("hello")

            def close(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "real.wav"
            pcm = _tone(1.0, 16000, amp=8000) + bytes(
                16000 * 2
            )  # 1 s speech + 1 s silence
            wav_path.write_bytes(_make_wav(16000, 1, pcm))
            with Journal.open(Path(tmp) / "j", "real-rec", fsync=False) as store:
                report = transcribe_file(
                    wav_path,
                    lambda: EchoEngine(),
                    vad=DeterministicVad(),
                    store=store,
                )
            self.assertEqual(report.state, "completed")
            self.assertEqual(report.confirmed_sample, 32000)
            self.assertIn("hello", report.text)


if __name__ == "__main__":
    unittest.main()
