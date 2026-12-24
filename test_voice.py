import asyncio
import gc
import hashlib
import json
import random
import tracemalloc
import weakref
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import wave

import local_voice as voice
from local_voice import (
    BackpressureError,
    DecodeSession,
    InvalidAudioError,
    MAX_CLIP_FRAMES,
    SessionOutcome,
    decode,
    transcribe,
)

REPO_ROOT = Path(__file__).resolve().parent


class Fake:
    def __init__(
        self,
        *,
        silence_returns_empty: bool = False,
        hyp_text: str = "hello",
        fail_start: Exception | None = None,
        fail_process: Exception | None = None,
        fail_end: Exception | None = None,
        fail_hyp: Exception | None = None,
    ):
        self.silence_returns_empty = silence_returns_empty
        self.hyp_text = hyp_text
        self.fail_start = fail_start
        self.fail_process = fail_process
        self.fail_end = fail_end
        self.fail_hyp = fail_hyp
        self.start_calls = 0
        self.end_calls = 0
        self.process_calls: list[tuple[bytes, bool, bool]] = []

    def start_utt(self):
        self.start_calls += 1
        if self.fail_start is not None:
            raise self.fail_start
        self.data = bytearray()
        self.ended = False

    def process_raw(self, data, no_search, full_utt):
        self.process_calls.append((bytes(data), no_search, full_utt))
        if self.fail_process is not None:
            raise self.fail_process
        self.data.extend(data)

    def end_utt(self):
        self.end_calls += 1
        self.ended = True
        if self.fail_end is not None:
            raise self.fail_end

    def hyp(self):
        if self.fail_hyp is not None:
            raise self.fail_hyp
        if not self.data:
            return None
        if self.silence_returns_empty and not any(self.data):
            return None
        return SimpleNamespace(hypstr=self.hyp_text)


class Tests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.wav = self.folder / "clip.wav"
        self.engine = Fake()

    def write(self, rate=16000, *, channels=1, sampwidth=2, data=None):
        payload = bytes(5000) if data is None else data
        with wave.open(str(self.wav), "wb") as audio:
            audio.setparams((channels, sampwidth, rate, 0, "NONE", ""))
            audio.writeframes(payload)

    def write_raw_wav(self, pcm: bytes, *, declared_data_size: int | None = None, extra_chunk: bytes = b""):
        data_size = len(pcm) if declared_data_size is None else declared_data_size
        fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16)
        data_chunk = struct.pack("<4sI", b"data", data_size) + pcm
        body = b"WAVE" + extra_chunk + fmt_chunk + data_chunk
        header = struct.pack("<4sI", b"RIFF", len(body)) + body
        self.wav.write_bytes(header)

    def test_strict_riff_and_raw_fmt_fields_before_startup(self):
        self.write_raw_wav(b"ab")
        good = self.wav.read_bytes()
        for offset, code, value in [(4, "I", len(good) - 10), (20, "H", 3), (28, "I", 16000),
                                     (32, "H", 1), (34, "H", 12), (34, "H", 15)]:
            bad = bytearray(good)
            struct.pack_into("<" + code, bad, offset, value)
            self.wav.write_bytes(bad)
            with self.assertRaises(InvalidAudioError):
                transcribe(self.wav, self.engine)
        for extra in (b"JUNK" + struct.pack("<I", 3) + b"abc", b"JUNK" + bytes(4), b"data" + bytes(4)):
            if extra == b"JUNK" + bytes(4):
                extra *= 1024
            bad = bytearray(good + extra)
            struct.pack_into("<I", bad, 4, len(bad) - 8)
            self.wav.write_bytes(bad)
            with self.assertRaises(InvalidAudioError):
                transcribe(self.wav, self.engine)
        self.assertEqual(self.engine.start_calls, 0)

    def test_extensible_pcm_checks_valid_bits_and_subtype(self):
        for valid_bits, subtype in [(16, 1), (12, 1), (16, 3)]:
            fmt = struct.pack("<4sIHHIIHHHHII", b"fmt ", 40, 65534, 1, 16000, 32000, 2, 16,
                              22, valid_bits, 4, subtype) + bytes.fromhex("00001000800000aa00389b71")
            body = b"WAVE" + fmt + struct.pack("<4sI", b"data", 2) + b"ab"
            self.wav.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
            if valid_bits == 16 and subtype == 1:
                self.assertEqual(transcribe(self.wav, self.engine), "hello")
            else:
                with self.assertRaises(InvalidAudioError):
                    transcribe(self.wav, self.engine)

    # --- Existing backward-compatibility tests ---

    def test_chunks(self):
        self.write(16000)
        self.assertEqual(transcribe(self.wav, self.engine), "hello")
        self.assertEqual(len(self.engine.data), 5000)
        self.assertTrue(self.engine.ended)

    def test_raw(self):
        self.assertEqual(decode(iter([b"ab", b"cd"]), self.engine), "hello")
        self.assertEqual(self.engine.data, b"abcd")

    def test_invalid_format(self):
        self.write(8000)
        with self.assertRaises(ValueError):
            transcribe(self.wav, self.engine)

    def test_truncated(self):
        self.write(16000)
        self.wav.write_bytes(self.wav.read_bytes()[:-4])
        with self.assertRaises(ValueError):
            transcribe(self.wav, self.engine)
        self.assertFalse(hasattr(self.engine, "ended"))

    def test_empty_and_odd(self):
        self.assertEqual(decode(iter([]), self.engine), "")
        with self.assertRaises(ValueError):
            decode(iter([b"x"]), self.engine)
        self.assertTrue(self.engine.ended)

    # --- P0: Silence (whole WAV and PCM chunks separately) ---

    def test_silence_whole_wav(self):
        self.write(16000, data=bytes(3200))
        engine = Fake(silence_returns_empty=True)
        self.assertEqual(transcribe(self.wav, engine), "")
        self.assertEqual(engine.data, bytes(3200))
        self.assertEqual(engine.start_calls, 1)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(engine.process_calls[0][2], True)

    def test_silence_pcm_chunks(self):
        engine = Fake(silence_returns_empty=True)
        self.assertEqual(decode(iter([bytes(1600), bytes(1600)]), engine), "")
        self.assertEqual(engine.data, bytes(3200))
        self.assertEqual(engine.start_calls, 1)
        self.assertEqual(engine.end_calls, 1)
        self.assertTrue(all(full_utt is False for _, _, full_utt in engine.process_calls))

    def test_nonsilence_with_silence_aware_engine(self):
        pcm = b"\x01\x00" * 800
        self.write(16000, data=pcm)
        engine = Fake(silence_returns_empty=True, hyp_text="speech")
        self.assertEqual(transcribe(self.wav, engine), "speech")
        engine2 = Fake(silence_returns_empty=True, hyp_text="speech")
        self.assertEqual(decode(iter([pcm[:500], pcm[500:]]), engine2), "speech")

    # --- P0: Odd sample counts (whole WAV and PCM chunks separately) ---

    def test_odd_wav_data_chunk_rejected(self):
        for odd_len in (1, 101, 5001):
            with self.subTest(odd_len=odd_len):
                self.write_raw_wav(b"\x01" * odd_len)
                engine = Fake()
                with self.assertRaises(InvalidAudioError) as ctx:
                    transcribe(self.wav, engine)
                self.assertIsInstance(ctx.exception, ValueError)
                self.assertEqual(engine.start_calls, 0)
                self.assertEqual(engine.end_calls, 0)

    def test_decode_carries_split_16bit_samples_across_chunks(self):
        cases = [
            [b"a", b"bcd"],
            [b"abc", b"d"],
            [b"a", b"", b"b", b"c", b"d"],
            [b"a", b"b", b"c", b"d"],
            [bytearray(b"a"), memoryview(b"bcd")],
        ]
        for chunks in cases:
            with self.subTest(chunks=chunks):
                engine = Fake()
                self.assertEqual(decode(iter(chunks), engine), "hello")
                self.assertEqual(engine.data, b"abcd")
                self.assertEqual(engine.end_calls, 1)
                self.assertTrue(all(len(chunk) % 2 == 0 for chunk, _, _ in engine.process_calls))

    def test_decode_odd_trailing_byte_at_eof_raises_invalid_audio_error(self):
        for chunks in ([b"x"], [b"ab", b"c"], [b"a", b"bc"]):
            with self.subTest(chunks=chunks):
                engine = Fake()
                with self.assertRaises(InvalidAudioError) as ctx:
                    decode(iter(chunks), engine)
                self.assertIsInstance(ctx.exception, ValueError)
                self.assertEqual(engine.end_calls, 1)

    def test_decode_max_bytes_enforced(self):
        engine = Fake()
        self.assertEqual(decode(iter([b"ab", b"cd"]), engine, max_bytes=4), "hello")
        self.assertEqual(engine.data, b"abcd")

        engine2 = Fake()
        with self.assertRaises(InvalidAudioError):
            decode(iter([b"ab", b"cde"]), engine2, max_bytes=4)
        self.assertEqual(engine2.data, b"ab")
        self.assertEqual(engine2.end_calls, 1)

        for bad_limit in (-1, True, False):
            with self.subTest(bad_limit=bad_limit):
                with self.assertRaises(InvalidAudioError):
                    decode(iter([]), Fake(), max_bytes=bad_limit)

    # --- P0: Wrong sample rates, channels, bit depths, duration ---

    def test_wrong_sample_rates_channels_and_bit_depth(self):
        invalid_specs = [
            ("8kHz", dict(rate=8000, channels=1, sampwidth=2)),
            ("44.1kHz", dict(rate=44100, channels=1, sampwidth=2)),
            ("stereo", dict(rate=16000, channels=2, sampwidth=2)),
            ("8-bit", dict(rate=16000, channels=1, sampwidth=1)),
            ("24-bit", dict(rate=16000, channels=1, sampwidth=3)),
        ]
        for label, kwargs in invalid_specs:
            with self.subTest(label=label):
                self.write(**kwargs)
                engine = Fake()
                with self.assertRaises(InvalidAudioError) as ctx:
                    transcribe(self.wav, engine)
                self.assertIsInstance(ctx.exception, ValueError)
                self.assertEqual(engine.start_calls, 0)

    def test_empty_and_overlong_wav_rejected(self):
        self.write(16000, data=b"")
        with self.assertRaises(InvalidAudioError):
            transcribe(self.wav, Fake())

        # Header declaring > 5 minutes without allocating 10 MB on disk
        self.write_raw_wav(b"", declared_data_size=(MAX_CLIP_FRAMES + 1) * 2)
        with self.assertRaises(InvalidAudioError):
            transcribe(self.wav, Fake())

    def test_wav_with_extra_metadata_chunk_succeeds(self):
        junk = struct.pack("<4sI", b"JUNK", 5) + b"12345\x00"
        self.write_raw_wav(b"\x01\x02" * 100, extra_chunk=junk)
        engine = Fake()
        self.assertEqual(transcribe(self.wav, engine), "hello")
        self.assertEqual(len(engine.data), 200)

    # --- P0: Truncated headers and truncated data ---

    def test_truncated_wav_headers_normalized_to_invalid_audio_error(self):
        self.write(16000, data=b"\x01\x02" * 50)
        full_bytes = self.wav.read_bytes()
        for header_len in (0, 1, 12, 20, 43):
            with self.subTest(header_len=header_len):
                self.wav.write_bytes(full_bytes[:header_len])
                engine = Fake()
                with self.assertRaises(InvalidAudioError) as ctx:
                    transcribe(self.wav, engine)
                self.assertIsInstance(ctx.exception, ValueError)
                self.assertEqual(engine.start_calls, 0)

    def test_corrupt_riff_subchunk_oversize_normalized_to_invalid_audio_error(self):
        # Python's wave module raises bare RuntimeError when a subchunk exceeds RIFF size.
        corrupt = b"RIFF" + struct.pack("<I", 12) + b"WAVEJUNK" + struct.pack("<I", 200)
        self.wav.write_bytes(corrupt)
        engine = Fake()
        with self.assertRaises(InvalidAudioError) as ctx:
            transcribe(self.wav, engine)
        self.assertIsInstance(ctx.exception, ValueError)
        self.assertEqual(engine.start_calls, 0)

        # Ensure recognizer RuntimeError is NOT converted to InvalidAudioError.
        self.write(16000, data=b"\x01\x02" * 50)
        failing_engine = Fake(fail_process=RuntimeError("decoder engine crash"))
        with self.assertRaises(RuntimeError) as err_ctx:
            transcribe(self.wav, failing_engine)
        self.assertNotIsInstance(err_ctx.exception, InvalidAudioError)

    def test_truncated_wav_data_normalized_to_invalid_audio_error(self):
        self.write(16000, data=b"\x01\x02" * 50)
        full_bytes = self.wav.read_bytes()
        for cut in (44, len(full_bytes) - 1, len(full_bytes) - 4):
            with self.subTest(cut=cut):
                self.wav.write_bytes(full_bytes[:cut])
                engine = Fake()
                with self.assertRaises(InvalidAudioError):
                    transcribe(self.wav, engine)
                self.assertEqual(engine.start_calls, 0)

    # --- P0: Engine failures in process_raw and end_utt ---

    def test_engine_failure_does_not_mask_primary_error_in_decode(self):
        primary = RuntimeError("process failed")
        cleanup = RuntimeError("end_utt failed")
        engine = Fake(fail_process=primary, fail_end=cleanup)
        with self.assertRaises(RuntimeError) as ctx:
            decode(iter([b"ab"]), engine)
        self.assertIs(ctx.exception, primary)
        self.assertEqual(engine.end_calls, 1)

    def test_engine_failure_does_not_mask_primary_error_in_transcribe(self):
        self.write(16000, data=b"\x01\x02" * 20)
        primary = RuntimeError("transcribe process failed")
        cleanup = RuntimeError("transcribe end_utt failed")
        engine = Fake(fail_process=primary, fail_end=cleanup)
        with self.assertRaises(RuntimeError) as ctx:
            transcribe(self.wav, engine)
        self.assertIs(ctx.exception, primary)
        self.assertEqual(engine.end_calls, 1)

    def test_end_utt_failure_propagates_when_no_primary_error(self):
        cleanup = RuntimeError("end_utt failed alone")
        engine = Fake(fail_end=cleanup)
        with self.assertRaises(RuntimeError) as ctx:
            decode(iter([b"ab"]), engine)
        self.assertIs(ctx.exception, cleanup)
        self.assertEqual(engine.end_calls, 1)

        self.write(16000, data=b"\x01\x02" * 20)
        engine2 = Fake(fail_end=cleanup)
        with self.assertRaises(RuntimeError) as ctx2:
            transcribe(self.wav, engine2)
        self.assertIs(ctx2.exception, cleanup)
        self.assertEqual(engine2.end_calls, 1)

    # --- P0: CLI subprocess tests ---

    def _run_cli(self, args: list[str], extra_pythonpath: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        paths = [str(REPO_ROOT)]
        if extra_pythonpath is not None:
            paths.insert(0, str(extra_pythonpath))
        env["PYTHONPATH"] = os.pathsep.join(paths)
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "local_voice.py"), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_cli_capabilities_without_decoder(self):
        (self.folder / "pocketsphinx.py").write_text("raise AssertionError('unexpected import')\n")
        proc = self._run_cli(["--capabilities"], extra_pythonpath=self.folder)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), voice.default_pocketsphinx_capabilities().to_dict())
        self.assertEqual(self._run_cli([]).returncode, 2)
        self.assertEqual(self._run_cli(["--capabilities", str(self.wav)]).returncode, 2)

    def test_cli_help(self):
        proc = self._run_cli(["--help"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Offline transcription", proc.stdout)

    def test_cli_json_output_with_stub_pocketsphinx(self):
        self.write(16000, data=b"\x01\x02" * 100)
        stub_dir = self.folder / "stub_ok"
        stub_dir.mkdir()
        (stub_dir / "pocketsphinx.py").write_text(
            "from types import SimpleNamespace\n"
            "class Decoder:\n"
            "    def __init__(self, samprate=16000): self.buf = bytearray()\n"
            "    def start_utt(self): pass\n"
            "    def process_raw(self, data, no_search, full_utt): self.buf.extend(data)\n"
            "    def end_utt(self): pass\n"
            "    def hyp(self): return SimpleNamespace(hypstr='go forward ten meters')\n",
            encoding="utf-8",
        )
        proc = self._run_cli([str(self.wav)], extra_pythonpath=stub_dir)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"text": "go forward ten meters"})

    def test_cli_invalid_wav_exits_2_without_traceback(self):
        self.wav.write_bytes(b"RIFF")
        proc = self._run_cli([str(self.wav)])
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("error:", proc.stderr)

    def test_cli_import_error_exits_2_without_traceback(self):
        self.write(16000, data=b"\x01\x02" * 50)
        stub_dir = self.folder / "stub_import_err"
        stub_dir.mkdir()
        (stub_dir / "pocketsphinx.py").write_text(
            "raise ImportError('pocketsphinx not installed')\n",
            encoding="utf-8",
        )
        proc = self._run_cli([str(self.wav)], extra_pythonpath=stub_dir)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("dependency unavailable", proc.stderr)

    def test_cli_runtime_error_exits_2_without_traceback(self):
        self.write(16000, data=b"\x01\x02" * 50)
        stub_dir = self.folder / "stub_runtime_err"
        stub_dir.mkdir()
        (stub_dir / "pocketsphinx.py").write_text(
            "class Decoder:\n"
            "    def __init__(self, samprate=16000): raise RuntimeError('acoustic model missing')\n",
            encoding="utf-8",
        )
        proc = self._run_cli([str(self.wav)], extra_pythonpath=stub_dir)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("acoustic model missing", proc.stderr)


class DecodeSessionTests(unittest.TestCase):
    def test_opt_in_partial_never_commits_or_survives_cancel(self):
        engine = Fake(hyp_text="provisional")
        with DecodeSession(engine) as session:
            session.feed(b"ab")
            self.assertEqual(session.partial(), "")
            session.drain()
            self.assertEqual(session.partial(), "provisional")
            self.assertEqual(engine.end_calls, 0)
            self.assertIsNone(session.outcome)
            engine.hyp_text = "revised"
            self.assertEqual(session.finish(), "revised")
            self.assertEqual(session.partial(), "")

        class Cancel(Fake):
            def hyp(self):
                session.cancel()
                return super().hyp()

        with DecodeSession(Cancel()) as session:
            session.feed(b"ab")
            session.drain()
            self.assertEqual(session.partial(), "")
            self.assertEqual(session.outcome.status, "cancelled")

    def test_partial_failure_releases_engine_once(self):
        engine = Fake(fail_hyp=RuntimeError('no partial support'))
        with DecodeSession(engine) as session:
            session.feed(b"ab")
            session.drain()
            with self.assertRaisesRegex(RuntimeError, 'no partial support'):
                session.partial()
            self.assertEqual(session.outcome.status, 'error')
            self.assertEqual(session.finish(), '')
        self.assertEqual(engine.end_calls, 1)

    def test_session_happy_path_split_samples_and_single_callbacks(self):
        engine = Fake(hyp_text="dictated text")
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with DecodeSession(
            engine,
            max_bytes=16,
            max_buffered_chunks=4,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        ) as session:
            self.assertTrue(session.feed(b"a"))
            self.assertTrue(session.feed(b"bcd"))
            self.assertEqual(session.buffered_chunks, 2)
            self.assertEqual(session.drain(1), 1)
            self.assertEqual(session.bytes_processed, 0)
            self.assertEqual(session.drain(), 1)
            self.assertEqual(session.bytes_processed, 4)
            text = session.finish()
            self.assertEqual(text, "dictated text")
            # Late chunks and repeated lifecycle calls after finish are ignored cleanly.
            self.assertFalse(session.feed(b"ef"))
            self.assertEqual(session.drain(), 0)
            self.assertEqual(session.finish(), "dictated text")
            self.assertEqual(session.cancel("too-late").status, "completed")
            self.assertEqual(session.revoke().status, "completed")

        self.assertEqual(engine.data, b"abcd")
        self.assertEqual(engine.start_calls, 1)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "completed")
        self.assertEqual(terminals[0].text, "dictated text")
        self.assertEqual(terminals[0].bytes_processed, 4)

    def test_session_backpressure_return_false_and_recover(self):
        engine = Fake(hyp_text="ok")
        with DecodeSession(engine, max_buffered_chunks=2) as session:
            self.assertTrue(session.feed(b"ab"))
            self.assertTrue(session.feed(b"cd"))
            self.assertFalse(session.feed(b"ef"))
            self.assertEqual(session.dropped_chunks, 1)
            self.assertEqual(session.bytes_received, 4)
            self.assertEqual(session.drain(), 2)
            self.assertTrue(session.feed(b"ef"))
            self.assertEqual(session.finish(), "ok")
        self.assertEqual(engine.data, b"abcdef")

    def test_session_backpressure_raise_mode_stays_open(self):
        engine = Fake(hyp_text="recovered")
        terminals: list[SessionOutcome] = []
        with DecodeSession(
            engine,
            max_buffered_chunks=1,
            raise_on_backpressure=True,
            on_terminal=terminals.append,
        ) as session:
            self.assertTrue(session.feed(b"ab"))
            with self.assertRaises(BackpressureError):
                session.feed(b"cd")
            self.assertFalse(session.closed)
            self.assertEqual(len(terminals), 0)
            self.assertEqual(session.drain(), 1)
            self.assertTrue(session.feed(b"cd"))
            self.assertEqual(session.finish(), "recovered")
            # After terminal, late feed returns False instead of raising BackpressureError.
            self.assertFalse(session.feed(b"ef"))
        self.assertEqual(engine.data, b"abcd")
        self.assertEqual(len(terminals), 1)

    def test_session_cancel_releases_device_once_and_ignores_late_chunks(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        session = DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        )
        # Feed an odd byte then cancel — cancel drops incomplete buffered data cleanly.
        self.assertTrue(session.feed(b"a"))
        outcome = session.cancel("user-stopped")
        self.assertEqual(outcome.status, "cancelled")
        self.assertEqual(outcome.reason, "user-stopped")
        self.assertTrue(session.closed)
        self.assertEqual(session.buffered_chunks, 0)

        # Late chunks and repeated terminal calls are no-ops.
        self.assertFalse(session.feed(b"bc"))
        self.assertEqual(session.finish(), "")
        self.assertEqual(session.cancel("second"), outcome)
        self.assertEqual(session.revoke(), outcome)
        self.assertEqual(session.close(), outcome)

        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)

    def test_session_revoke_releases_device_once_and_ignores_late_chunks(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        ) as session:
            self.assertTrue(session.feed(b"ab"))
            outcome = session.revoke()
            self.assertEqual(outcome.status, "revoked")
            self.assertEqual(outcome.reason, "permission-revoked")
            self.assertFalse(session.feed(b"cd"))
            self.assertEqual(session.drain(), 0)

        self.assertEqual(engine.data, b"")
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "revoked")

    def test_session_max_bytes_exceeded_terminates_cleanly(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with DecodeSession(
            engine,
            max_bytes=4,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        ) as session:
            self.assertTrue(session.feed(b"ab"))
            with self.assertRaises(InvalidAudioError):
                session.feed(b"cdef")
            self.assertTrue(session.closed)
            self.assertFalse(session.feed(b"gh"))

        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")
        self.assertIsInstance(terminals[0].error, InvalidAudioError)

    def test_session_odd_eof_on_finish_terminates_once(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        ) as session:
            self.assertTrue(session.feed(b"abc"))
            with self.assertRaises(InvalidAudioError):
                session.finish()

        self.assertEqual(engine.data, b"ab")
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")

    def test_session_engine_failure_releases_device_and_preserves_primary_error(self):
        primary = RuntimeError("decoder crash")
        cleanup = RuntimeError("end_utt crash")
        release_err = RuntimeError("release crash")
        engine = Fake(fail_process=primary, fail_end=cleanup)
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        def flaky_release():
            releases.append(1)
            raise release_err

        with self.assertRaises(RuntimeError) as ctx:
            with DecodeSession(
                engine,
                on_terminal=terminals.append,
                on_release=flaky_release,
            ) as session:
                session.feed(b"ab")
                session.drain()

        self.assertIs(ctx.exception, primary)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")
        self.assertIs(terminals[0].error, primary)

    def test_session_start_utt_failure_releases_device_without_end_utt(self):
        start_err = RuntimeError("init failed")
        engine = Fake(fail_start=start_err)
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with self.assertRaises(RuntimeError) as ctx:
            DecodeSession(
                engine,
                on_terminal=terminals.append,
                on_release=lambda: releases.append(1),
            )

        self.assertIs(ctx.exception, start_err)
        self.assertEqual(engine.start_calls, 1)
        self.assertEqual(engine.end_calls, 0)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")

    def test_session_context_exit_without_finish_cancels_cleanly(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        ) as session:
            session.feed(b"ab")

        self.assertTrue(session.closed)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "cancelled")
        self.assertEqual(terminals[0].reason, "closed")

    def test_session_context_body_exception_not_masked_by_end_utt(self):
        body_err = ValueError("caller aborted")
        engine = Fake(fail_end=RuntimeError("end_utt error"))
        terminals: list[SessionOutcome] = []
        releases: list[int] = []

        with self.assertRaises(ValueError) as ctx:
            with DecodeSession(
                engine,
                on_terminal=terminals.append,
                on_release=lambda: releases.append(1),
            ):
                raise body_err

        self.assertIs(ctx.exception, body_err)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")
        self.assertIs(terminals[0].error, body_err)

    def test_session_reentrant_callback_never_double_fires(self):
        engine = Fake()
        terminals: list[SessionOutcome] = []
        releases: list[int] = []
        session_holder: list[DecodeSession] = []

        def on_terminal(outcome: SessionOutcome):
            terminals.append(outcome)
            session_holder[0].cancel("reentrant")
            session_holder[0].revoke()

        session = DecodeSession(
            engine,
            on_terminal=on_terminal,
            on_release=lambda: releases.append(1),
        )
        session_holder.append(session)
        session.cancel("first")

        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].reason, "first")

    def test_session_end_utt_failure_during_finish_and_cancel_still_releases(self):
        end_err = RuntimeError("end_utt fail on finish")
        engine = Fake(fail_end=end_err)
        terminals: list[SessionOutcome] = []
        releases: list[int] = []
        session = DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        )
        session.feed(b"ab")
        with self.assertRaises(RuntimeError) as ctx:
            session.finish()
        self.assertIs(ctx.exception, end_err)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")

        end_err2 = RuntimeError("end_utt fail on cancel")
        engine2 = Fake(fail_end=end_err2)
        terminals2: list[SessionOutcome] = []
        releases2: list[int] = []
        session2 = DecodeSession(
            engine2,
            on_terminal=terminals2.append,
            on_release=lambda: releases2.append(1),
        )
        with self.assertRaises(RuntimeError) as ctx2:
            session2.cancel("stop")
        self.assertIs(ctx2.exception, end_err2)
        self.assertEqual(engine2.end_calls, 1)
        self.assertEqual(len(releases2), 1)
        self.assertEqual(len(terminals2), 1)
        self.assertEqual(terminals2[0].status, "cancelled")

    def test_session_invalid_chunk_type_and_invalid_options(self):
        engine = Fake()
        with self.assertRaises(ValueError):
            DecodeSession(engine, max_buffered_chunks=0)
        with self.assertRaises(ValueError):
            DecodeSession(engine, max_buffered_chunks=True)
        with self.assertRaises(InvalidAudioError):
            DecodeSession(engine, max_bytes=-1)
        self.assertEqual(engine.start_calls, 0)

        terminals: list[SessionOutcome] = []
        releases: list[int] = []
        session = DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        )
        with self.assertRaises(InvalidAudioError):
            session.feed("not-bytes")  # type: ignore[arg-type]
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")

    def test_session_reentrant_on_release_close_feed_finish_emits_single_terminal(self):
        # Re-entrant close/cancel/revoke/feed/finish from on_release across normal & error paths.
        for mode in ("finish", "cancel", "revoke", "process_error", "end_utt_error"):
            with self.subTest(mode=mode):
                terminals: list[SessionOutcome] = []
                releases: list[int] = []
                holder: list[DecodeSession] = []
                reentrant_feed_results: list[bool] = []

                def on_release():
                    releases.append(1)
                    sess = holder[0]
                    sess.close()
                    sess.cancel("reentrant-cancel")
                    sess.revoke("reentrant-revoke")
                    reentrant_feed_results.append(sess.feed(b"zz"))
                    sess.finish()

                if mode == "process_error":
                    engine = Fake(fail_process=RuntimeError("boom"))
                elif mode == "end_utt_error":
                    engine = Fake(fail_end=RuntimeError("end boom"))
                else:
                    engine = Fake(hyp_text="clean")

                session = DecodeSession(
                    engine,
                    on_terminal=terminals.append,
                    on_release=on_release,
                )
                holder.append(session)
                session.feed(b"ab")

                if mode == "finish":
                    self.assertEqual(session.finish(), "clean")
                    expected_status = "completed"
                elif mode == "cancel":
                    self.assertEqual(session.cancel("user").status, "cancelled")
                    expected_status = "cancelled"
                elif mode == "revoke":
                    self.assertEqual(session.revoke().status, "revoked")
                    expected_status = "revoked"
                elif mode == "process_error":
                    with self.assertRaises(RuntimeError):
                        session.drain()
                    expected_status = "error"
                else:
                    with self.assertRaises(RuntimeError):
                        session.finish()
                    expected_status = "error"

                self.assertTrue(session.closed)
                self.assertEqual(reentrant_feed_results, [False])
                self.assertEqual(engine.end_calls, 1)
                self.assertEqual(len(releases), 1)
                self.assertEqual(len(terminals), 1)
                self.assertEqual(terminals[0].status, expected_status)

    def test_session_reentrant_end_utt_emits_single_terminal(self):
        terminals: list[SessionOutcome] = []
        releases: list[int] = []
        holder: list[DecodeSession] = []

        class ReentrantEndEngine(Fake):
            def end_utt(self):
                super().end_utt()
                holder[0].close()
                holder[0].feed(b"zz")
                holder[0].finish()

        engine = ReentrantEndEngine(hyp_text="done")
        session = DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        )
        holder.append(session)
        session.feed(b"ab")
        self.assertEqual(session.finish(), "done")
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "completed")

    def test_session_hypstr_property_raising_closes_releases_and_notifies(self):
        hyp_err = RuntimeError("hypstr failed")

        class BadHyp:
            @property
            def hypstr(self):
                raise hyp_err

        class BadHypEngine(Fake):
            def hyp(self):
                return BadHyp()

        terminals: list[SessionOutcome] = []
        releases: list[int] = []
        engine = BadHypEngine()
        session = DecodeSession(
            engine,
            on_terminal=terminals.append,
            on_release=lambda: releases.append(1),
        )
        session.feed(b"ab")
        with self.assertRaises(RuntimeError) as ctx:
            session.finish()

        self.assertIs(ctx.exception, hyp_err)
        self.assertTrue(session.closed)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].status, "error")
        self.assertIs(terminals[0].error, hyp_err)


class StreamingTests(unittest.TestCase):
    def test_baseexception_teardown_unprintable_and_primary_identity(self):
        class Unprintable(BaseException):
            def __str__(self):
                raise KeyboardInterrupt()

            def add_note(self, note):
                raise RuntimeError()

        for failure in [KeyboardInterrupt(), asyncio.CancelledError(), Unprintable()]:
            for mode in ("finish", "cancel", "revoke", "process"):
                releases, terminals = [], []

                def release():
                    releases.append(1)
                    raise SystemExit()

                def terminal(outcome):
                    terminals.append(outcome)
                    raise Unprintable()

                engine = (Fake(fail_process=failure, fail_end=KeyboardInterrupt()) if mode == "process"
                          else Fake(fail_end=failure))
                session = DecodeSession(engine, on_release=release, on_terminal=terminal)
                session.feed(b"ab")
                with self.assertRaises(type(failure)) as ctx:
                    (session.drain if mode == "process" else getattr(session, mode))()
                self.assertIs(ctx.exception, failure)
                self.assertIs(terminals[0].error, failure)
                self.assertEqual(session.stats()["release_status"], "failed")
                session.close()
                self.assertEqual((engine.end_calls, len(releases), len(terminals)), (1, 1, 1))
                session.discard_error()
                self.assertIsNone(session.outcome.error)
                self.assertIs(terminals[0].error, failure)

    def test_decode_preserves_primary_on_interrupt(self):
        primary = ValueError("engine")
        with self.assertRaises(ValueError) as ctx:
            decode([b"ab"], Fake(fail_process=primary, fail_end=KeyboardInterrupt()))
        self.assertIs(ctx.exception, primary)

    def test_validate_size_before_copy_and_released_memoryview(self):
        oversized = bytearray(4 * 1024 * 1024)
        view = memoryview(oversized).cast("I")
        session = DecodeSession(Fake(), max_buffered_bytes=len(view))
        tracemalloc.start()
        try:
            self.assertFalse(session.feed(view))
            with self.assertRaises(InvalidAudioError):
                decode([view], Fake(), max_bytes=len(view))
            self.assertLess(tracemalloc.get_traced_memory()[1], 100_000)
        finally:
            tracemalloc.stop()
        self.assertFalse(session.closed)
        view.release()
        with self.assertRaises(InvalidAudioError):
            session.feed(view)
        self.assertEqual(session.outcome.status, "error")
        self.assertEqual(session.stats()["invalid_chunks"], 1)
        with self.assertRaises(InvalidAudioError):
            decode([view], Fake())

    def test_mutable_input_reentry_and_release_before_teardown(self):
        buffer = bytearray(b"abcd")
        session = DecodeSession(Fake(), max_bytes=2, on_release=buffer.clear)
        with self.assertRaises(InvalidAudioError):
            session.feed(buffer)
        self.assertEqual(buffer, b"")
        if sys.version_info >= (3, 12):
            class RevokeOnBorrow(bytearray):
                def __buffer__(self, flags):
                    session.revoke()
                    return memoryview(b"ab")

            session = DecodeSession(Fake())
            self.assertFalse(session.feed(RevokeOnBorrow(b"ab")))
            self.assertEqual(session.outcome.status, "revoked")
            self.assertEqual(session.buffered_bytes, 0)

    def test_view_opt_in_requires_an_explicit_callable(self):
        class Legacy(Fake):
            process_view = False

        class UnrelatedProperty(Fake):
            @property
            def process_view(self):
                raise AssertionError("Not a recognizer extension")

        for streaming in (False, True):
            for engine in (Legacy(), UnrelatedProperty(), Mock()):
                if streaming:
                    session = DecodeSession(engine)
                    session.feed(b"ab")
                    session.finish()
                else:
                    decode([b"ab"], engine)
                if isinstance(engine, Mock):
                    engine.process_raw.assert_called_once_with(b"ab", False, False)
                    engine.process_view.assert_not_called()
                else:
                    self.assertEqual(engine.data, b"ab")

        engine = Fake()
        engine.process_view = lambda view: engine.data.extend(view)
        decode([b"xy"], engine)
        self.assertEqual(engine.data, b"xy")
        self.assertEqual(engine.process_calls, [])

    def test_view_protocol_zero_copy_and_queue_snapshot(self):
        views, originals = [], []

        class Borrower(Fake):
            def process_view(self, view):
                views.append(view)
                originals.append(view.obj)
                self.data.extend(view)

        engine = Borrower()
        original = bytes(range(20))
        mutable = bytearray(b"abcd")
        session = DecodeSession(engine)
        session.feed(original)
        session.feed(memoryview(mutable)[::2])
        mutable.clear()
        session.finish()
        self.assertIs(originals[0], original)
        self.assertEqual(engine.data, original + b"ac")
        decode([original], Borrower())
        self.assertIs(originals[-1], original)
        for view in views:
            with self.assertRaises(ValueError):
                view.tobytes()

    def test_watermark_cycles_byte_pressure_and_lifetime_limit(self):
        marks = []
        engine = Fake()
        session = DecodeSession(engine, max_buffered_bytes=6, high_water_bytes=4,
                                low_water_bytes=2, max_bytes=10,
                                on_high_water=lambda n: marks.append(("high", n)),
                                on_low_water=lambda n: marks.append(("low", n)))
        for part in [b"ab", b"cd", b"ef"]:
            self.assertTrue(session.feed(part))
        self.assertFalse(session.feed(b"g"))
        self.assertEqual(session.buffered_bytes, 6)
        session.drain(2)
        self.assertTrue(session.feed(b"gh"))
        session.drain()
        self.assertEqual(marks, [("high", 4), ("low", 2)] * 2)
        self.assertEqual(session.stats()["peak_buffered_bytes"], 6)
        self.assertEqual(session.stats()["dropped_chunks"], 1)
        with self.assertRaises(InvalidAudioError):
            session.feed(b"ijk")
        self.assertEqual(engine.data, b"abcdefgh")
        self.assertEqual(session.buffered_bytes, 0)
        self.assertEqual(session.outcome.status, "error")

    def test_invalid_options_and_watermark_failure(self):
        for kwargs in [dict(frame_bytes=1), dict(frame_bytes=True), dict(max_buffered_bytes=0),
                       dict(max_buffered_bytes=2, high_water_bytes=3), dict(low_water_bytes=1),
                       dict(high_water_bytes=2, low_water_bytes=2)]:
            with self.assertRaises(ValueError):
                DecodeSession(Fake(), **kwargs)

        def broken(n):
            session.revoke()
            raise KeyboardInterrupt()

        engine = Fake()
        session = DecodeSession(engine, max_buffered_bytes=2, on_low_water=broken)
        self.assertTrue(session.feed(b"ab"))
        with self.assertRaises(KeyboardInterrupt):
            session.drain()
        self.assertEqual(session.outcome.status, "error")
        self.assertEqual(engine.end_calls, 1)

    def test_framing_partial_drains_and_odd_carry(self):
        for frame_bytes in (0, 2, 10, 640):
            engine = Fake()
            session = DecodeSession(engine, frame_bytes=frame_bytes)
            chunks = [b"a", b"bc", b"defgh", b"ijk", b"l", b"m" * 640]
            for chunk in chunks:
                self.assertTrue(session.feed(chunk))
            self.assertEqual(session.drain(2), 2)
            self.assertEqual(engine.data, b"ab")
            self.assertEqual(session.drain(1), 1)
            self.assertEqual(engine.data, b"abcdefgh")
            self.assertEqual(session.finish(), "hello")
            self.assertEqual(engine.data, b"".join(chunks))
        session = DecodeSession(Fake(), frame_bytes=640)
        for _ in range(40):
            session.feed(bytes(32))
        session.finish()
        self.assertEqual(session.stats()["process_calls"], 2)

    def test_terminal_releases_references(self):
        class Callback:
            def __call__(self, *args): pass

        for fail in [False, True]:
            engine = Fake(fail_process=RuntimeError("secret") if fail else None, hyp_text="secret")
            callback = Callback()
            refs = [weakref.ref(engine), weakref.ref(callback)]
            session = DecodeSession(engine, on_terminal=callback, on_release=callback, on_event=callback,
                                    max_buffered_bytes=4, on_high_water=callback, on_low_water=callback)
            session.feed(b"ab")
            try:
                session.finish()
            except RuntimeError:
                session.discard_error()
            del engine, callback
            gc.collect()
            self.assertEqual([ref() for ref in refs], [None, None])
            self.assertNotIn("secret", str(session.stats()))

    def test_stream_odd_chunks_under_bounded_memory(self):
        actual, expected = hashlib.sha256(), hashlib.sha256()

        class Counter(Fake):
            def process_raw(self, data, no_search, full_utt):
                actual.update(data)

        session = DecodeSession(Counter(), max_bytes=None, max_buffered_bytes=65536, frame_bytes=640)
        chunks = (bytes(i % 251 for i in range(319)), bytes(i % 253 for i in range(321)))
        count = int(os.environ.get("VOICE_STRESS_PAIRS", "16384"))
        tracemalloc.start()
        try:
            for _ in range(count):
                for chunk in chunks:
                    expected.update(chunk)
                    if not session.feed(chunk):
                        session.drain()
                        self.assertTrue(session.feed(chunk))
            session.finish()
            self.assertLess(tracemalloc.get_traced_memory()[1], 2 * 1024 * 1024)
        finally:
            tracemalloc.stop()
        self.assertEqual(expected.digest(), actual.digest())
        self.assertEqual(session.bytes_processed, count * 640)
        self.assertLessEqual(session.stats()["peak_buffered_bytes"], 65536)

    def test_seeded_reentrancy_and_faults_10000_sessions(self):
        rng = random.Random(1234)
        test = self

        class Reentrant(Fake):
            def process_raw(self, data, no_search, full_utt):
                test.assertEqual(session.finish(), "")
                test.assertEqual(session.drain(), 0)
                test.assertFalse(session.feed(b"zz"))
                if mode == 1:
                    session.cancel()
                elif mode == 2:
                    session.revoke()
                test.assertFalse(self.ended)
                super().process_raw(data, no_search, full_utt)

        def release():
            released.append(1)
            session.close()
            if release_fault:
                raise RuntimeError("release")

        def notify(outcome):
            terminals.append(outcome)
            session.finish()
            if notify_fault:
                raise RuntimeError("notify")

        for _ in range(int(os.environ.get("VOICE_STRESS_SESSIONS", "10000"))):
            mode = rng.randrange(3)
            process_fault, release_fault, notify_fault = [rng.randrange(2) for _ in range(3)]
            engine = Reentrant(fail_process=RuntimeError("process") if process_fault else None)
            released, terminals = [], []
            session = DecodeSession(engine, on_release=release, on_terminal=notify)
            session.feed(b"ab")
            session.feed(b"cd")
            if process_fault or release_fault or notify_fault:
                with self.assertRaisesRegex(RuntimeError, "process" if process_fault else "release" if release_fault else "notify"):
                    session.finish()
            else:
                session.finish()
            session.cancel()
            self.assertEqual((engine.end_calls, len(released), len(terminals)), (1, 1, 1))
            self.assertEqual(session.outcome.bytes_processed, 0 if process_fault else 2 if mode else 4)
            self.assertEqual(session.outcome.status, "error" if process_fault or (release_fault and not mode)
                             else ("completed", "cancelled", "revoked")[mode])


class Bilingual(Fake):
    def capabilities(self):
        yes = voice.CapabilityDetail("available")
        return voice.ProviderCapabilities("bilingual", {key: yes for key in ("en", "zh", "zh-en")}, yes, yes)

    def set_hotwords(self, words):
        if self.start_calls:
            raise RuntimeError("too late")
        self.words = list(words)

    def partial_hyp(self):
        return SimpleNamespace(hypstr="请打开 Open Voice" if len(self.data) < 640 else "请打开 Open Local Voice")

    def hyp_timestamps(self):
        return {"startMs": 0, "endMs": len(self.data) // 32}


class CapabilityTests(unittest.TestCase):
    def test_default_never_advertises_chinese(self):
        class Decoder(Bilingual):
            __module__ = "pocketsphinx._pocketsphinx"

        class Overclaim(Bilingual):
            def capabilities(self):
                return {**super().capabilities().to_dict(), "provider": "pocketsphinx-en-us"}

        for recognizer in (None, Decoder(), Overclaim()):
            caps = voice.probe_capabilities(recognizer)
            self.assertEqual(caps.provider, "pocketsphinx-en-us")
            for lang in ("en", "en-US"):
                self.assertTrue(caps.supports_language(lang))
            for lang in ("zh", "zh-CN", "zh-en"):
                self.assertEqual(caps.languages[lang].status, "unavailable")
                self.assertTrue(caps.languages[lang].reason)
            self.assertFalse(caps.supports_hotwords())
            self.assertFalse(caps.supports_timestamps())

    def test_legacy_and_dynamic_methods_do_not_opt_in(self):
        touched = []

        class Dynamic(Fake):
            def __getattr__(self, name):
                touched.append(name)
                raise AttributeError(name)

        class Properties(Fake):
            @property
            def capabilities(self):
                touched.append("property")
                raise ValueError("unrelated")

            set_hotwords = hyp_timestamps = partial_hyp = capabilities

        mock = Mock()
        mock.hyp.return_value = SimpleNamespace(hypstr="hello")
        for engine in (Fake(), mock, Dynamic(), Properties()):
            caps = voice.probe_capabilities(engine)
            self.assertEqual(tuple(caps.languages), ("en", "en-US", "zh", "zh-CN", "zh-en"))
            for detail in (*caps.languages.values(), caps.hotwords, caps.timestamps,
                           voice.apply_hotwords(engine, ["name"])):
                self.assertEqual(detail.status, "unavailable")
                self.assertTrue(detail.reason)
            session = DecodeSession(engine, hotwords=["name"], on_event=lambda event: None)
            session.feed(b"ab")
            self.assertEqual(session.finish(), "hello")
        self.assertEqual(touched, [])
        for name in ("capabilities", "set_hotwords", "partial_hyp", "hyp_timestamps"):
            getattr(mock, name).assert_not_called()

    def test_capability_reasons_and_unsupported_hotwords(self):
        engine = Fake()
        engine.set_hotwords = Mock()
        self.assertEqual(voice.apply_hotwords(engine, ["bias"]).status, "available")
        engine.capabilities = lambda: {
            "languages": {"en": {"status": "available", "reason": "model installed"}},
            "hotwords": {"status": "unavailable", "reason": "no biasing"},
            "timestamps": {"status": "unavailable", "reason": ""},
        }
        caps = voice.probe_capabilities(engine)
        self.assertEqual(caps.languages["en"].reason, "model installed")
        self.assertTrue(caps.timestamps.reason)
        self.assertEqual(voice.apply_hotwords(engine, ["other"]).reason, "no biasing")
        engine.set_hotwords.assert_called_once_with(["bias"])

    def test_explicit_capabilities_and_optional_hooks(self):
        engine = Bilingual()
        caps = voice.probe_capabilities(engine, languages=["zh-en", "fr"])
        self.assertTrue(caps.supports_language("zh-en"))
        self.assertFalse(caps.supports_language("fr"))
        self.assertTrue(caps.languages["fr"].reason)
        self.assertTrue(caps.supports_hotwords())
        self.assertTrue(caps.supports_timestamps())
        self.assertEqual(caps.to_dict()["hotwords"], {"status": "available"})
        engine.capabilities = lambda: caps.to_dict()
        self.assertTrue(voice.probe_capabilities(engine).supports_language("zh-en"))
        self.assertEqual(voice.apply_hotwords(engine, ["name"]).status, "available")
        self.assertEqual(engine.words, ["name"])
        engine.set_hotwords = Mock(side_effect=RuntimeError("unsupported"))
        self.assertEqual(voice.apply_hotwords(engine, ["name"]).status, "unavailable")
        engine.capabilities = Mock(side_effect=RuntimeError("broken"))
        self.assertFalse(voice.probe_capabilities(engine).supports_hotwords())


class VoiceEventTests(unittest.TestCase):
    def test_code_switch_split_samples_revision_and_stop(self):
        engine = Bilingual(hyp_text="请打开 Open Local Voice v2")
        events = []
        session = DecodeSession(engine, recording_id="r", segment_id="s", detected_language="zh-en",
                                on_event=events.append, hotwords=["Open Local Voice"])
        self.assertEqual(engine.words, ["Open Local Voice"])
        self.assertEqual(events, [{"type": "ready", "recordingId": "r"}])
        audio = bytes(range(256)) * 3
        for chunk in (audio[:1], audio[1:319], audio[319:321], audio[321:640]):
            session.feed(chunk)
            session.drain()
        self.assertEqual([e["text"] for e in events[1:]], ["请打开 Open Voice", "请打开 Open Local Voice"])
        session.feed(audio[640:])
        outcome = session.stop()
        self.assertEqual((outcome.status, outcome.text), ("completed", engine.hyp_text))
        self.assertEqual(session.finish(), outcome.text)
        self.assertEqual(session.stop(), outcome)
        self.assertEqual(engine.data, audio)
        self.assertEqual(engine.end_calls, 1)
        self.assertEqual([(e["revision"], e["isFinal"]) for e in events[1:-1]], [(1, False), (2, False), (3, True)])
        final = events[-2]
        self.assertEqual(final, {"type": "transcript", "segmentId": "s", "recordingId": "r", "revision": 3,
                                 "detectedLanguage": "zh-en", "isFinal": True, "text": engine.hyp_text,
                                 "timestamps": {"startMs": 0, "endMs": 24}})
        self.assertEqual(events[-1], {"type": "end", "recordingId": "r"})
        replay = voice.replay_voice_stream_events([
            *events[:3], dict(final, revision=1), dict(final, recordingId="old"), final,
            dict(final, text="duplicate", revision=4), events[-1], final,
        ], recording_id="r")
        self.assertEqual(replay["confirmedText"], engine.hyp_text)
        self.assertEqual(replay["acceptedEvents"], 5)
        self.assertEqual(replay["rejectedCounts"], {"stale-or-duplicate": 2, "terminal": 1, "invalid": 0,
                                                    "recording-mismatch": 1, "segment-limit": 0, "backpressure": 0})

    def test_no_extra_hypothesis_calls_when_disabled(self):
        for opts in ({}, {"emit_interim": False, "on_event": Mock()}):
            engine = Fake()
            engine.hyp = Mock(wraps=engine.hyp)
            session = DecodeSession(engine, **opts)
            session.feed(b"ab")
            session.drain()
            engine.hyp.assert_not_called()
            self.assertEqual(session.finish(), "hello")
            engine.hyp.assert_called_once_with()

    def test_empty_final_closes_interim_only(self):
        for interim in (True, False):
            events = []
            engine = Fake()
            session = DecodeSession(engine, on_event=events.append, emit_interim=interim)
            session.feed(b"ab")
            session.drain()
            engine.hyp_text = ""
            session.stop()
            if interim:
                self.assertEqual(events[-2], {"type": "transcript", "segmentId": "seg-0", "revision": 2,
                                               "text": "", "isFinal": True})
            else:
                self.assertEqual(events, [{"type": "ready"}, {"type": "end"}])

    def test_reentrant_cancellation_on_interim(self):
        for action, code in (("abort", "aborted"), ("cancel", "aborted"), ("revoke", "permission-denied")):
            events = []
            release = Mock()

            def accept(event):
                events.append(event)
                if event["type"] == "transcript":
                    getattr(session, action)()

            session = DecodeSession(Fake(), on_event=accept, on_release=release)
            session.feed(b"ab")
            self.assertEqual(session.finish(), "")
            self.assertFalse(session.feed(b"cd"))
            self.assertEqual(session.stop().status, "revoked" if action == "revoke" else "cancelled")
            self.assertEqual(events[-1], {"type": "error", "code": code})
            self.assertFalse(any(e.get("isFinal") for e in events))
            release.assert_called_once_with()

    def test_abort_during_inflight_final(self):
        for action in ("abort", "cancel", "revoke"):
            entered, resume = Event(), Event()
            events = []
            engine = Fake()

            def final():
                entered.set()
                if not resume.wait(3):
                    raise RuntimeError("no cancellation")
                return SimpleNamespace(hypstr="late final")

            engine.hyp = final
            session = DecodeSession(engine, on_event=events.append, emit_interim=False)
            session.feed(b"ab")
            worker = Thread(target=session.stop)
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                getattr(session, action)()
            finally:
                resume.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(session.outcome.text, "")
            self.assertEqual(session.outcome.status, "revoked" if action == "revoke" else "cancelled")
            self.assertEqual([e["type"] for e in events], ["ready", "error"])
            self.assertEqual(engine.end_calls, 1)

    def test_final_callback_can_abort_before_commit(self):
        events = []

        def accept(event):
            events.append(event)
            if event.get("isFinal"):
                session.abort()

        session = DecodeSession(Fake(), on_event=accept)
        session.feed(b"ab")
        outcome = session.stop()
        self.assertEqual((outcome.status, outcome.reason, outcome.text), ("cancelled", "aborted", ""))
        self.assertEqual(events[-1], {"type": "error", "code": "aborted"})
        self.assertEqual(voice.replay_voice_stream_events(events)["confirmedSegments"], [])

    def test_invalid_timestamps_do_not_hide_a_valid_transcript(self):
        events = []
        engine = Fake()
        engine.hyp_timestamps = Mock(side_effect=[{"startMs": -1, "endMs": 5}, RuntimeError("metadata")])
        session = DecodeSession(engine, on_event=events.append)
        session.feed(b"ab")
        self.assertEqual(session.finish(), "hello")
        self.assertEqual(len(events), 4)
        self.assertTrue(all("timestamps" not in event for event in events))

    def test_failure_drops_final_and_reports_unknown(self):
        for engine, audio in ((Fake(), b"a"), (Fake(fail_hyp=RuntimeError("decoder")), b"ab")):
            events = []
            session = DecodeSession(engine, on_event=events.append)
            session.feed(audio)
            with self.assertRaises((InvalidAudioError, RuntimeError)):
                session.stop()
            self.assertEqual(events, [{"type": "ready"}, {"type": "error", "code": "unknown"}])


class WireTests(unittest.TestCase):
    def setUp(self):
        self.event = {"type": "transcript", "segmentId": "s", "revision": 1, "text": "中文", "isFinal": False}
        self.word = {"word": "中", "startMs": 2, "endMs": 3}
        self.times = {"startMs": 0, "endMs": 3, "words": [self.word]}

    def test_wire_and_utf8_limits(self):
        raw = json.dumps(self.event, ensure_ascii=False)
        raw += " " * (65536 - len(raw.encode()))
        self.assertEqual(voice.parse_voice_stream_event(raw), self.event)
        for invalid in (raw + " ", self.event, "{", "null", '{"type":"ready","x":NaN}', "[" * 4000):
            self.assertIsNone(voice.parse_voice_stream_event(invalid))
        for key, limit in (("recordingId", 128), ("segmentId", 128), ("detectedLanguage", 64), ("text", 32768)):
            value = "🚀" * (limit // 4)
            expected = {**self.event, key: value}
            self.assertEqual(voice.validate_voice_stream_event(dict(expected, junk=1)), expected)
            self.assertIsNone(voice.validate_voice_stream_event({**self.event, key: value + "x"}))
        for change in (dict(recordingId=""), dict(segmentId=""), dict(revision=True), dict(revision=2**53),
                       dict(revision=-1), dict(revision=1.5), dict(isFinal=1), dict(detectedLanguage=None),
                       dict(type="error", code="bogus")):
            self.assertIsNone(voice.validate_voice_stream_event({**self.event, **change}))

    def test_timestamp_snapshot_and_validation(self):
        raw = dict(self.event, timestamps=dict(self.times, junk=1, words=[dict(self.word, extra=True)]))
        result = voice.validate_voice_stream_event(raw)
        raw["timestamps"]["words"][0]["word"] = "changed"
        self.assertEqual(result, dict(self.event, timestamps=self.times))
        valid = dict(self.event, timestamps=dict(self.times, words=[self.word] * 2048))
        self.assertEqual(voice.validate_voice_stream_event(valid), valid)
        bad_words = [[dict(self.word, word="")], [dict(self.word, word="🚀" * 65)],
                     [dict(self.word, startMs=4)], [self.word] * 2049]
        for times in (None, {}, {"startMs": 1, "endMs": 0}, dict(self.times, startMs=False),
                      dict(self.times, endMs=2**53), dict(self.times, words=None),
                      *(dict(self.times, words=words) for words in bad_words)):
            self.assertIsNone(voice.validate_voice_stream_event(dict(self.event, timestamps=times)))

    def test_reducer_limits_and_final_lock(self):
        for limit in (True, 0, -1, 2**53):
            with self.assertRaises(ValueError):
                voice.VoiceStreamTranscriptReducer(max_segments=limit)
        reduce = voice.VoiceStreamTranscriptReducer(recording_id="r", max_segments=1, on_overflow="throw")
        self.assertIsNone(reduce(self.event))
        event = dict(self.event, recordingId="r", timestamps=self.times)
        self.assertEqual(reduce(event), {"text": "中文", "isFinal": False, "recordingId": "r", "timestamps": self.times})
        self.assertIsNone(reduce(dict(event, revision=0)))
        self.assertTrue(reduce(dict(event, revision=2, isFinal=True))["isFinal"])
        self.assertIsNone(reduce(dict(event, revision=3)))
        with self.assertRaisesRegex(ValueError, "Too many"):
            reduce(dict(event, segmentId="more"))

    def test_replay_commits_only_at_end(self):
        final = dict(self.event, revision=2, isFinal=True)
        other = dict(final, segmentId="t", text="English")
        events = [{"type": "ready"}, json.dumps(self.event), final, other]
        self.assertEqual(voice.replay_voice_stream_events(events)["confirmedText"], "")
        result = voice.replay_voice_stream_events([*events, {"type": "end"}])
        self.assertEqual(result["confirmedText"], "中文 English")
        self.assertEqual(result["interimHistory"], [self.event])
        self.assertEqual(result["acceptedEvents"], 5)
        self.assertEqual(result["status"], "end")
        self.assertEqual(result["confirmedSegments"][0], {"segmentId": "s", "revision": 2, "text": "中文"})
        self.assertNotIn("recordingId", result)
        for error in ("aborted", "permission-denied", "unknown"):
            result = voice.replay_voice_stream_events([*events, {"type": "error", "code": error}, final])
            self.assertEqual(result["confirmedSegments"], [])
            self.assertEqual(result["confirmedText"], "")
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["rejectedCounts"]["terminal"], 1)
        result = voice.replay_voice_stream_events([*events, {"type": "end"}], abort_after_event_index=2)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["confirmedSegments"], [])
        self.assertEqual(result["rejectedCounts"]["terminal"], 2)


    def test_standalone_module_never_imports_runtime_package(self):
        source = Path(voice.__file__).read_text("utf-8")
        self.assertNotIn("local_voice_runtime", source)
        # replay_voice_stream_events keeps its single-space join for host-defined segments
        cjk1 = dict(self.event, segmentId="c1", revision=1, text="你好", isFinal=True)
        cjk2 = dict(self.event, segmentId="c2", revision=1, text="世界", isFinal=True)
        res = voice.replay_voice_stream_events([{"type": "ready"}, cjk1, cjk2, {"type": "end"}])
        self.assertEqual(res["confirmedText"], "你好 世界")


if __name__ == "__main__":
    unittest.main()
