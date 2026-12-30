"""Tests for local_voice_runtime.audio: resampler, sample formats, WAV/RF64/BW64 reader and seeking."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch

from local_voice import InvalidAudioError, SAMPLE_RATE, iter_wav_pcm
import local_voice_runtime.audio as audio_mod
from local_voice_runtime.audio import (
    PcmNormalizer,
    _fir_table,
    open_audio,
)

VECTORS_PATH = Path(__file__).resolve().parent / "fixtures" / "resample-vectors.json"
_PCM_SUBTYPE = bytes.fromhex("0100000000001000800000aa00389b71")
_FLOAT_SUBTYPE = bytes.fromhex("0300000000001000800000aa00389b71")


def _lehmer_noise(count: int, seed: int) -> list[int]:
    values: list[int] = []
    for _ in range(count):
        seed = seed * 48271 % 2147483647
        values.append(seed % 65536 - 32768)
    return values


def _tone_pcm16(seconds: float, freq: float, rate: int, amp: int = 10000) -> bytes:
    n = int(round(seconds * rate))
    return struct.pack(
        f"<{n}h",
        *(
            int(round(amp * math.sin(2.0 * math.pi * freq * i / rate)))
            for i in range(n)
        ),
    )


def _rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if not n:
        return 0.0
    total = sum(x * x for (x,) in struct.iter_unpack("<h", pcm))
    return math.sqrt(total / n)


def _make_fmt(rate: int, channels: int, fmt: str, *, extensible: bool = False) -> bytes:
    widths = {"s16": 2, "s24": 3, "s32": 4, "f32": 4}
    bits = widths[fmt] * 8
    align = channels * widths[fmt]
    byte_rate = rate * align
    if not extensible:
        tag = 3 if fmt == "f32" else 1
        return struct.pack("<HHIIHH", tag, channels, rate, byte_rate, align, bits)
    subtype = _FLOAT_SUBTYPE if fmt == "f32" else _PCM_SUBTYPE
    return (
        struct.pack(
            "<HHIIHHHHI",
            0xFFFE,
            channels,
            rate,
            byte_rate,
            align,
            bits,
            22,
            bits,
            0,
        )
        + subtype
    )


def _make_wav(
    rate: int,
    channels: int,
    fmt: str,
    payload: bytes,
    *,
    container: bytes = b"RIFF",
    extensible: bool = False,
    riff_size: int | None = None,
    data_size: int | None = None,
    extra_chunks: bytes = b"",
) -> bytes:
    fmt_body = _make_fmt(rate, channels, fmt, extensible=extensible)
    fmt_chunk = b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body
    pad = b"\x00" if (len(payload) & 1) else b""
    dsize = len(payload) if data_size is None else data_size
    if container in (b"RF64", b"BW64"):
        ds64_body = struct.pack(
            "<QQQI",
            0,
            len(payload),
            len(payload) // (channels * {"s16": 2, "s24": 3, "s32": 4, "f32": 4}[fmt]),
            0,
        )
        ds64_chunk = b"ds64" + struct.pack("<I", len(ds64_body)) + ds64_body
        body_no_ds64 = (
            b"WAVE"
            + extra_chunks
            + fmt_chunk
            + b"data"
            + struct.pack("<I", 0xFFFFFFFF if data_size is None else data_size)
            + payload
            + pad
        )
        total_riff = len(ds64_chunk) + len(body_no_ds64)
        ds64_body = struct.pack(
            "<QQQI",
            total_riff,
            len(payload),
            len(payload) // (channels * {"s16": 2, "s24": 3, "s32": 4, "f32": 4}[fmt]),
            0,
        )
        ds64_chunk = b"ds64" + struct.pack("<I", len(ds64_body)) + ds64_body
        body = (
            b"WAVE"
            + ds64_chunk
            + extra_chunks
            + fmt_chunk
            + b"data"
            + struct.pack("<I", 0xFFFFFFFF if data_size is None else data_size)
            + payload
            + pad
        )
        rsize = 0xFFFFFFFF if riff_size is None else riff_size
        return container + struct.pack("<I", rsize) + body
    body = (
        b"WAVE"
        + extra_chunks
        + fmt_chunk
        + b"data"
        + struct.pack("<I", dsize)
        + payload
        + pad
    )
    rsize = len(body) if riff_size is None else riff_size
    return container + struct.pack("<I", rsize) + body


def _encode_samples(values: list[int], fmt: str) -> bytes:
    if fmt == "s16":
        return struct.pack(f"<{len(values)}h", *values)
    if fmt == "s24":
        return b"".join((v << 8).to_bytes(3, "little", signed=True) for v in values)
    if fmt == "s32":
        return struct.pack(f"<{len(values)}i", *(v << 16 for v in values))
    if fmt == "f32":
        return struct.pack(f"<{len(values)}f", *(v / 32768.0 for v in values))
    raise AssertionError(fmt)


class ResamplerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vectors = json.loads(VECTORS_PATH.read_text("utf-8"))

    def _run_normalizer(
        self,
        raw: bytes,
        rate: int,
        channels: int,
        fmt: str = "s16",
        splits: list[int] | None = None,
    ) -> bytes:
        norm = PcmNormalizer(rate, channels, fmt)
        out = bytearray()
        cursor = 0
        if splits is None:
            for chunk in norm.push(raw):
                self.assertEqual(chunk.start_sample, cursor)
                out.extend(chunk.pcm)
                cursor += len(chunk.pcm) // 2
        else:
            pos = 0
            for size in splits:
                part = raw[pos : pos + size]
                pos += size
                for chunk in norm.push(part):
                    self.assertEqual(chunk.start_sample, cursor)
                    out.extend(chunk.pcm)
                    cursor += len(chunk.pcm) // 2
            if pos < len(raw):
                for chunk in norm.push(raw[pos:]):
                    self.assertEqual(chunk.start_sample, cursor)
                    out.extend(chunk.pcm)
                    cursor += len(chunk.pcm) // 2
        for chunk in norm.flush():
            self.assertEqual(chunk.start_sample, cursor)
            out.extend(chunk.pcm)
            cursor += len(chunk.pcm) // 2
        self.assertEqual(norm.next_sample, cursor)
        self.assertEqual(norm.flush(), [])
        return bytes(out)

    def test_all_18_vectors_match_with_and_without_numpy(self) -> None:
        modes = [("py", None)]
        if audio_mod._np is not None:
            modes.append(("np", audio_mod._np))

        for mode_name, np_obj in modes:
            with patch.object(audio_mod, "_np", np_obj):
                for vec in self.vectors:
                    rate = vec["rate"]
                    channels = vec["channels"]
                    with self.subTest(mode=mode_name, rate=rate, channels=channels):
                        if vec["tableSha256"] is not None:
                            _, _, _, phases = _fir_table(rate)
                            table_json = json.dumps(
                                [list(p) for p in phases], separators=(",", ":")
                            ).encode()
                            self.assertEqual(
                                hashlib.sha256(table_json).hexdigest(),
                                vec["tableSha256"],
                            )
                        raw_vals = _lehmer_noise(vec["frames"] * channels, vec["seed"])
                        raw = struct.pack(f"<{len(raw_vals)}h", *raw_vals)
                        pcm = self._run_normalizer(raw, rate, channels)
                        self.assertEqual(len(pcm) // 2, vec["outputs"])
                        head = list(struct.unpack("<6h", pcm[:12]))
                        self.assertEqual(head, vec["head"])
                        self.assertEqual(hashlib.sha256(pcm).hexdigest(), vec["sha256"])

    def test_300_random_splits_per_rate_and_py_np_parity(self) -> None:
        rates = (8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 96000)
        rng = random.Random(2026)
        for rate in rates:
            channels = 2 if rate in (11025, 44100, 48000) else 1
            raw_vals = _lehmer_noise(601 * channels, 13 + rate)
            raw = struct.pack(f"<{len(raw_vals)}h", *raw_vals)
            with patch.object(audio_mod, "_np", None):
                ref_py = self._run_normalizer(raw, rate, channels)
            if audio_mod._np is not None:
                ref_np = self._run_normalizer(raw, rate, channels)
                self.assertEqual(ref_py, ref_np, f"py/np mismatch at {rate}")

            # 300 random byte splits per rate (including odd bytes across frames)
            for trial in range(300):
                splits = []
                remaining = len(raw)
                while remaining > 0:
                    step = rng.randint(1, max(1, min(remaining, 197)))
                    splits.append(step)
                    remaining -= step
                pcm = self._run_normalizer(raw, rate, channels, splits=splits)
                self.assertEqual(
                    pcm, ref_py, f"split mismatch at rate={rate}, trial={trial}"
                )

    def test_stopband_attenuation_and_passband_flatness(self) -> None:
        for freq in (8500, 9000, 12000, 15000):
            x = _tone_pcm16(1.0, freq, 48000, amp=10000)
            y = self._run_normalizer(x, 48000, 1)
            # Measure steady-state middle 0.8 s to exclude edge transients
            mid = y[1600 * 2 : -1600 * 2]
            ratio_db = 20.0 * math.log10(max(_rms(mid), 1e-9) / _rms(x))
            self.assertLessEqual(
                ratio_db, -60.0, f"{freq} Hz attenuated to {ratio_db:.2f} dB"
            )

        x_pass = _tone_pcm16(1.0, 6500, 48000, amp=10000)
        y_pass = self._run_normalizer(x_pass, 48000, 1)
        mid_pass = y_pass[1600 * 2 : -1600 * 2]
        pass_db = 20.0 * math.log10(_rms(mid_pass) / _rms(x_pass))
        self.assertLessEqual(
            abs(pass_db), 0.5, f"6.5 kHz passband drift {pass_db:.3f} dB"
        )

    def test_output_length_matches_iter_wav_pcm_for_200_random_cases(self) -> None:
        rng = random.Random(42)
        rates = (
            8000,
            11025,
            16000,
            22050,
            24000,
            32000,
            44100,
            48000,
            88200,
            96000,
            192000,
        )
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "len.wav"
            for _ in range(200):
                rate = rng.choice(rates)
                frames = rng.randint(1, 2500)
                channels = rng.choice((1, 2))
                raw = bytes(frames * channels * 2)
                wav_path.write_bytes(_make_wav(rate, channels, "s16", raw))
                legacy_len = (
                    sum(len(b) for b in iter_wav_pcm(wav_path, resample=True)) // 2
                )
                norm_len = len(self._run_normalizer(raw, rate, channels)) // 2
                with open_audio(wav_path) as reader:
                    reader_len = reader.samples
                self.assertEqual(norm_len, legacy_len)
                self.assertEqual(reader_len, legacy_len)

    def test_sample_formats_rounding_clamping_and_nan(self) -> None:
        modes = [("py", None)]
        if audio_mod._np is not None:
            modes.append(("np", audio_mod._np))

        # f32: floor(x * 32768 + 0.5), clamped
        f32_vals = [
            0.0,
            0.5 / 32768.0,
            -0.5 / 32768.0,
            -1.5 / 32768.0,
            1.0,
            -1.0,
            2.5,
            -2.5,
            float("inf"),
            float("-inf"),
        ]
        f32_expected = [0, 1, 0, -1, 32767, -32768, 32767, -32768, 32767, -32768]
        f32_raw = struct.pack(f"<{len(f32_vals)}f", *f32_vals)

        # s24: round half up to 16 bits
        s24_vals = [0, 127, 128, -128, -129, 0x7FFFFF, -0x800000]
        s24_expected = [0, 0, 1, 0, -1, 32767, -32768]
        s24_raw = b"".join(v.to_bytes(3, "little", signed=True) for v in s24_vals)

        # s32: round half up to 16 bits
        s32_vals = [0, 32767, 32768, -32768, -32769, 0x7FFFFFFF, -0x80000000]
        s32_expected = [0, 0, 1, 0, -1, 32767, -32768]
        s32_raw = struct.pack(f"<{len(s32_vals)}i", *s32_vals)

        nan_raw = struct.pack("<2f", 0.0, float("nan"))

        for mode_name, np_obj in modes:
            with patch.object(audio_mod, "_np", np_obj):
                for fmt, raw, expected in (
                    ("f32", f32_raw, f32_expected),
                    ("s24", s24_raw, s24_expected),
                    ("s32", s32_raw, s32_expected),
                ):
                    with self.subTest(mode=mode_name, fmt=fmt):
                        out = self._run_normalizer(raw, 16000, 1, fmt)
                        got = list(struct.unpack(f"<{len(expected)}h", out))
                        self.assertEqual(got, expected)
                with self.assertRaises(InvalidAudioError):
                    PcmNormalizer(16000, 1, "f32").push(nan_raw)

    def test_frame_index_jump_repeat_overlap_and_rate_change(self) -> None:
        norm = PcmNormalizer(48000, 1, "s16")
        a = _tone_pcm16(0.1, 440, 48000)  # 4800 frames -> 1600 out samples
        b = _tone_pcm16(0.1, 880, 48000)

        c1 = norm.push(a, frame_index=0)
        self.assertEqual(len(c1), 1)
        self.assertEqual(c1[0].start_sample, 0)

        # Repeated range is dropped completely
        self.assertEqual(norm.push(a[:960], frame_index=0), [])
        self.assertEqual(norm.push(a, frame_index=0), [])

        # Partially overlapping range drops only the repeated prefix
        overlap_chunk = a[-480:] + b[:480]  # 240 repeated frames + 240 new frames
        c_ov = norm.push(overlap_chunk, frame_index=4800 - 240)
        self.assertTrue(len(c_ov) <= 1)

        # Jump forward flushes previous segment and starts at ceil(frame * 16000 / rate)
        jump_frame = 96000  # 2.0 s -> 32000 out samples
        c_jump = norm.push(b, frame_index=jump_frame)
        self.assertEqual(len(c_jump), 2)
        flushed, jumped = c_jump
        # Flushed ends at ceil((4800 + 240) * 16000 / 48000) = 1680
        self.assertEqual(flushed.start_sample + len(flushed.pcm) // 2, 1680)
        self.assertEqual(jumped.start_sample, 32000)
        tail = norm.flush()
        self.assertEqual(tail[0].start_sample + len(tail[0].pcm) // 2, 33600)
        self.assertEqual(norm.next_sample, 33600)

        # Rate change: host starts a new normalizer at norm.next_sample
        norm2 = PcmNormalizer(24000, 1, "s16", start_sample=norm.next_sample)
        c2 = norm2.push(_tone_pcm16(0.05, 440, 24000)) + norm2.flush()
        self.assertEqual(c2[0].start_sample, 33600)
        total2 = sum(len(c.pcm) // 2 for c in c2)
        self.assertEqual(norm2.next_sample, 33600 + total2)

    def test_many_small_jumps_do_not_add_up_to_a_drift(self) -> None:
        """Each jump rounded up to a whole sample, so 300 lost frames hid a real gap of 6 ms after them."""
        for np_obj in {None, audio_mod._np}:
            with self.subTest(numpy=np_obj is not None), patch.object(audio_mod, "_np", np_obj):
                norm = PcmNormalizer(48000)
                chunks = [chunk for at in range(0, 600, 2) for chunk in norm.push(b"\1\2", frame_index=at)]
                chunks += norm.flush()
                self.assertEqual(norm.next_sample, 200)
                # Every second output sat in a lost frame. Each of these holes shows.
                self.assertEqual([chunk.start_sample for chunk in chunks if chunk.pcm], list(range(0, 200, 2)))
                self.assertEqual(norm.push(bytes(9600), frame_index=888)[0].start_sample, 296)
                # A flush is no jump: the count goes on, and no sample comes twice.
                norm = PcmNormalizer(44100)
                for _ in range(500):
                    norm.push(bytes(2))
                    norm.flush()
                self.assertEqual(norm.next_sample, math.ceil(500 * 16000 / 44100))

    def test_validation_limits(self) -> None:
        for bad_rate in (7999, 192001, 0, -16000, True):
            with self.assertRaises(InvalidAudioError):
                PcmNormalizer(bad_rate)
        for bad_ch in (0, 33, -1, False):
            with self.assertRaises(InvalidAudioError):
                PcmNormalizer(16000, bad_ch)
        with self.assertRaises(InvalidAudioError):
            PcmNormalizer(16000, 1, "u8")  # type: ignore[arg-type]
        with self.assertRaises(InvalidAudioError):
            PcmNormalizer(16000).push("not bytes")  # type: ignore[arg-type]
        # Trailing incomplete frame raises on flush
        norm = PcmNormalizer(16000, 1, "s16")
        self.assertEqual(norm.push(b"\x01"), [])
        with self.assertRaises(InvalidAudioError):
            norm.flush()

    def test_push_after_flush_starts_clean_segment_without_shift(self) -> None:
        rate = 48000
        frames = 4800
        tone = _tone_pcm16(2 * frames / rate, 500, rate, amp=9000)
        modes = [("py", None)]
        if audio_mod._np is not None:
            modes.append(("np", audio_mod._np))
        for mode_name, np_obj in modes:
            with patch.object(audio_mod, "_np", np_obj):
                for positioned in (False, True):
                    with self.subTest(mode=mode_name, positioned=positioned):
                        n = PcmNormalizer(rate)
                        kw1 = {"frame_index": 0} if positioned else {}
                        kw2 = {"frame_index": frames} if positioned else {}
                        chunks = n.push(tone[: 2 * frames], **kw1) + n.flush()
                        chunks += n.push(tone[2 * frames :], **kw2) + n.flush()
                        got = b"".join(c.pcm for c in chunks)
                        want = 2 * frames * SAMPLE_RATE // rate
                        self.assertEqual(len(got) // 2, want)
                        samples = struct.unpack(f"<{want}h", got)
                        second = samples[want // 2 + 100 : want // 2 + 1100]
                        ideal = [
                            9000
                            * math.sin(
                                2 * math.pi * 500 * (want // 2 + 100 + i) / SAMPLE_RATE
                            )
                            for i in range(1000)
                        ]
                        worst = max(abs(a - b) for a, b in zip(second, ideal))
                        self.assertLess(worst, 200)

    def test_first_frame_index_anchors_origin_to_start_sample(self) -> None:
        norm = PcmNormalizer(48000, 1, "s16", start_sample=16000)
        tone = _tone_pcm16(0.1, 440, 48000)  # 4800 frames -> 1600 samples
        c1 = norm.push(tone, frame_index=96000) + norm.flush()
        self.assertEqual(c1[0].start_sample, 16000)
        self.assertEqual(sum(len(c.pcm) // 2 for c in c1), 1600)
        self.assertEqual(norm.next_sample, 17600)

        # Jump ahead by 96000 frames (2 s) relative to the origin 96000
        c2 = norm.push(tone, frame_index=96000 + 4800 + 96000) + norm.flush()
        # Relative frame is 100800 -> ceil(100800 * 16000 / 48000) = 33600 -> 16000 + 33600 = 49600
        self.assertEqual(c2[0].start_sample, 49600)
        self.assertEqual(sum(len(c.pcm) // 2 for c in c2), 1600)

    def test_odd_sample_rates_build_phases_lazily(self) -> None:
        import time

        for rate in (44101, 191999):
            t0 = time.perf_counter()
            n = PcmNormalizer(rate)
            out = n.push(bytes(200)) + n.flush()
            elapsed = time.perf_counter() - t0
            self.assertGreater(sum(len(c.pcm) // 2 for c in out), 0)
            self.assertLess(elapsed, 2.0, f"{rate} Hz took {elapsed:.2f}s")

    def test_large_44100_push_matches_chunked_and_py(self) -> None:
        # 5 s of 44.1 kHz mono exercises multi-block numpy filtering
        raw = _tone_pcm16(5.0, 440, 44100, amp=8000)
        with patch.object(audio_mod, "_np", None):
            ref = self._run_normalizer(raw, 44100, 1)
        if audio_mod._np is not None:
            got = self._run_normalizer(raw, 44100, 1)
            self.assertEqual(got, ref)


class AudioReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_random_seek_read_matches_full_read_across_8_formats(self) -> None:
        rng = random.Random(99)
        vals_mono = _lehmer_noise(2400, 31)
        vals_stereo = _lehmer_noise(2400 * 2, 37)

        cases = [
            ("riff_s16", 48000, 1, "s16", b"RIFF", False, vals_mono, None, None, False),
            (
                "riff_s24",
                44100,
                2,
                "s24",
                b"RIFF",
                False,
                vals_stereo,
                None,
                None,
                False,
            ),
            ("riff_s32", 24000, 1, "s32", b"RIFF", False, vals_mono, None, None, False),
            (
                "riff_f32",
                32000,
                2,
                "f32",
                b"RIFF",
                False,
                vals_stereo,
                None,
                None,
                False,
            ),
            ("ext_s24", 16000, 2, "s24", b"RIFF", True, vals_stereo, None, None, False),
            ("ext_f32", 48000, 1, "f32", b"RIFF", True, vals_mono, None, None, False),
            (
                "rf64_s16",
                48000,
                2,
                "s16",
                b"RF64",
                False,
                vals_stereo,
                None,
                None,
                False,
            ),
            ("bw64_f32", 22050, 1, "f32", b"BW64", False, vals_mono, None, None, False),
            (
                "repaired_streamed",
                48000,
                1,
                "s16",
                b"RIFF",
                False,
                vals_mono,
                0xFFFFFFFF,
                0xFFFFFFFF,
                True,
            ),
        ]

        modes = [("py", None)]
        if audio_mod._np is not None:
            modes.append(("np", audio_mod._np))

        for (
            name,
            rate,
            ch,
            fmt,
            container,
            ext,
            vals,
            rsize,
            dsize,
            need_repair,
        ) in cases:
            payload = _encode_samples(vals, fmt)
            raw_wav = _make_wav(
                rate,
                ch,
                fmt,
                payload,
                container=container,
                extensible=ext,
                riff_size=rsize,
                data_size=dsize,
            )
            path = self.dir / f"{name}.wav"
            path.write_bytes(raw_wav)

            if need_repair:
                with self.assertRaises(InvalidAudioError) as ctx:
                    open_audio(path, repair=False)
                self.assertIn("repair=True", str(ctx.exception))

            for mode_name, np_obj in modes:
                with patch.object(audio_mod, "_np", np_obj):
                    with self.subTest(case=name, mode=mode_name):
                        with open_audio(path, repair=need_repair) as reader:
                            self.assertEqual(
                                (reader.rate, reader.channels, reader.sample_format),
                                (rate, ch, fmt),
                            )
                            if need_repair:
                                self.assertIsNotNone(reader.repaired)
                            else:
                                self.assertIsNone(reader.repaired)
                            full = b"".join(reader.read(0, chunk_samples=257))
                            self.assertEqual(len(full), reader.samples * 2)
                            starts = [
                                0,
                                1,
                                7,
                                reader.samples - 1,
                                reader.samples,
                                reader.samples + 50,
                            ]
                            starts.extend(
                                rng.randint(0, reader.samples - 1) for _ in range(10)
                            )
                            for start in starts:
                                sliced = b"".join(reader.read(start, chunk_samples=131))
                                self.assertEqual(
                                    sliced,
                                    full[start * 2 :],
                                    f"seek mismatch start={start}",
                                )

    def test_rf64_above_4gb_sparse_file_opens_and_seeks_instantly(self) -> None:
        # 4.2 GiB of 48 kHz mono s16 (~2.25 billion samples) in a sparse file -> zero disk blocks allocated
        data_size = (1 << 32) + 48000 * 2  # > 4 GiB
        tail_pcm = _tone_pcm16(0.05, 440, 48000)
        fmt_body = _make_fmt(48000, 1, "s16")
        fmt_chunk = b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body
        ds64_size = 28
        # header(12) + ds64(8+28) + fmt(8+16) + data_hdr(8) + data_size
        riff_size64 = 4 + (8 + ds64_size) + len(fmt_chunk) + 8 + data_size
        ds64_chunk = b"ds64" + struct.pack(
            "<IQQQI", ds64_size, riff_size64, data_size, data_size // 2, 0
        )
        prefix = (
            b"RF64"
            + struct.pack("<I", 0xFFFFFFFF)
            + b"WAVE"
            + ds64_chunk
            + fmt_chunk
            + b"data"
            + struct.pack("<I", 0xFFFFFFFF)
        )

        path = self.dir / "sparse_4gb.wav"
        with open(path, "wb") as fp:
            fp.write(prefix)
            # Write recognizable samples at the very end of the 4.2 GiB data chunk
            fp.seek(len(prefix) + data_size - len(tail_pcm))
            fp.write(tail_pcm)

        self.assertGreater(path.stat().st_size, 1 << 32)
        with open_audio(path) as reader:
            self.assertEqual(reader.rate, 48000)
            self.assertEqual(
                reader.samples, ((data_size // 2) * SAMPLE_RATE + 48000 - 1) // 48000
            )
            # Seek directly near the very end; if it decoded from zero this would take minutes
            start = reader.samples - 400
            tail_out = b"".join(reader.read(start, chunk_samples=200))
            self.assertEqual(len(tail_out), 400 * 2)
            # Verify the tone energy at the end is non-zero
            self.assertGreater(_rms(tail_out), 1000.0)

    def test_every_truncation_point_of_small_wav(self) -> None:
        payload = _tone_pcm16(0.02, 440, 16000)  # 320 samples, 640 bytes
        full_wav = _make_wav(16000, 1, "s16", payload)
        header_len = len(full_wav) - len(payload)  # 44 bytes

        path = self.dir / "trunc.wav"
        for cut in range(len(full_wav)):
            path.write_bytes(full_wav[:cut])
            with self.assertRaises(InvalidAudioError) as ctx:
                open_audio(path, repair=False)
            if cut >= header_len:
                self.assertIn("repair=True", str(ctx.exception))

            if cut < header_len + 2:
                with self.assertRaises(InvalidAudioError):
                    open_audio(path, repair=True)
            else:
                with open_audio(path, repair=True) as reader:
                    expected_samples = (cut - header_len) // 2
                    self.assertEqual(reader.samples, expected_samples)
                    self.assertIsNotNone(reader.repaired)
                    data = b"".join(reader.read())
                    self.assertEqual(data, payload[: expected_samples * 2])

    def test_repair_zero_size_mismatch_and_cut_last_frame(self) -> None:
        payload = _encode_samples(_lehmer_noise(200, 5), "s24")  # 200 * 3 = 600 bytes
        # Size 0 (unfinished crash-cut recording) + 1 stray byte at end
        raw = _make_wav(16000, 1, "s24", payload + b"\x99", riff_size=0, data_size=0)
        # Note: _make_wav adds a pad byte for odd length; trim pad byte to have exact 1 stray byte
        raw = raw[:-1]
        path = self.dir / "crash.wav"
        path.write_bytes(raw)

        with self.assertRaises(InvalidAudioError) as ctx:
            open_audio(path, repair=False)
        self.assertIn("repair=True", str(ctx.exception))

        with open_audio(path, repair=True) as reader:
            self.assertEqual(reader.samples, 200)
            self.assertIsNotNone(reader.repaired)
            self.assertIn("cut last frame", reader.repaired)
            got = b"".join(reader.read())
            self.assertEqual(len(got), 200 * 2)

    def test_chunk_cap_1024(self) -> None:
        junk = b"JUNK" + struct.pack("<I", 0)
        # 1023 junk + fmt + data = 1025 chunks -> rejected
        payload = _tone_pcm16(0.01, 440, 16000)
        over = _make_wav(16000, 1, "s16", payload, extra_chunks=junk * 1023)
        path = self.dir / "many.wav"
        path.write_bytes(over)
        with self.assertRaisesRegex(InvalidAudioError, "Too many WAV chunks"):
            open_audio(path)

        # 1022 junk + fmt + data = 1024 chunks -> accepted
        ok = _make_wav(16000, 1, "s16", payload, extra_chunks=junk * 1022)
        path.write_bytes(ok)
        with open_audio(path) as reader:
            self.assertEqual(reader.samples, 160)

    def test_repair_stale_header_sizes_and_preserve_valid_trailing_chunks(self) -> None:
        # 1. Stale header (10 s) followed by 50 s of speech
        speech = _tone_pcm16(6.0, 440, 16000)
        stale_bytes = 2 * 16000  # 1 s header
        p_speech = self.dir / "stale_speech.wav"
        p_speech.write_bytes(
            _make_wav(
                16000,
                1,
                "s16",
                speech,
                riff_size=36 + stale_bytes,
                data_size=stale_bytes,
            )
        )
        with open_audio(p_speech, repair=True) as reader:
            self.assertEqual(reader.samples, 6 * 16000)
            self.assertIsNotNone(reader.repaired)
            self.assertIn("stale data size", reader.repaired)

        # 2. Stale header followed by zeros (silence) must not trigger Too many WAV chunks
        silence = _tone_pcm16(1.0, 440, 16000) + bytes(5 * 2 * 16000)
        p_sil = self.dir / "stale_silence.wav"
        p_sil.write_bytes(
            _make_wav(
                16000,
                1,
                "s16",
                silence,
                riff_size=36 + stale_bytes,
                data_size=stale_bytes,
            )
        )
        with open_audio(p_sil, repair=True) as reader:
            self.assertEqual(reader.samples, 6 * 16000)
            self.assertIsNotNone(reader.repaired)
            self.assertIn("stale data size", reader.repaired)

        # 3. Valid trailing LIST chunk after data is not swallowed as PCM
        pcm = _tone_pcm16(1.0, 440, 16000)
        trailing = b"LIST" + struct.pack("<I", 4) + b"INFO"
        raw_meta = (
            _make_wav(
                16000,
                1,
                "s16",
                pcm,
                riff_size=36 + len(pcm),
                data_size=len(pcm),
            )
            + trailing
        )
        p_meta = self.dir / "stale_with_meta.wav"
        p_meta.write_bytes(raw_meta)
        with open_audio(p_meta, repair=True) as reader:
            self.assertEqual(reader.samples, 16000)
            self.assertEqual(b"".join(reader.read()), pcm)

    def test_concurrent_read_iterators_do_not_interfere(self) -> None:
        for rate in (16000, 48000):
            with self.subTest(rate=rate):
                raw = _tone_pcm16(2.0, 440, rate)
                path = self.dir / f"interleave_{rate}.wav"
                path.write_bytes(_make_wav(rate, 1, "s16", raw))
                with open_audio(path) as reader:
                    full = b"".join(reader.read())
                    it1 = reader.read(0, chunk_samples=1600)
                    got1 = [next(it1)]
                    it2 = reader.read(16000, chunk_samples=1600)
                    got2 = [next(it2)]
                    got1.extend(it1)
                    got2.extend(it2)
                    self.assertEqual(b"".join(got1), full)
                    self.assertEqual(b"".join(got2), full[16000 * 2 :])



class AreaModeTests(unittest.TestCase):
    def _convert(self, rate: int, channels: int, fmt: str, raw: bytes, *, use_np: bool) -> list[int]:
        with patch.object(audio_mod, "_np", audio_mod._np if use_np else None):
            norm = PcmNormalizer(rate, channels, fmt, mode="area")
            chunks = norm.push(raw) + norm.flush()
            pcm = b"".join(c.pcm for c in chunks)
            return list(struct.unpack(f"<{len(pcm) // 2}h", pcm))

    def test_required_vectors_mix_before_clamp(self) -> None:
        backends = [False, True] if audio_mod._np is not None else [False]
        for use_np in backends:
            with self.subTest(use_np=use_np):
                for rate, frames in ((44100, 882), (48000, 960), (16000, 320)):
                    raw = struct.pack(f"<{frames * 2}f", *([1.5, -0.5] * frames))
                    out = self._convert(rate, 2, "f32", raw, use_np=use_np)
                    expected_len = (frames * SAMPLE_RATE + rate - 1) // rate
                    self.assertEqual(len(out), expected_len)
                    self.assertTrue(all(v == 16384 for v in out), f"{rate} Hz")
                edge_raw = struct.pack("<5f", -2.0, 2.0, math.nan, math.inf, -math.inf)
                self.assertEqual(
                    self._convert(16000, 1, "f32", edge_raw, use_np=use_np),
                    [-32768, 32767, 0, 0, 0],
                )

    def test_invalid_mode_and_filter_nan_unchanged(self) -> None:
        with self.assertRaises(InvalidAudioError):
            PcmNormalizer(16000, 1, "f32", mode="box")  # type: ignore[arg-type]
        norm = PcmNormalizer(16000, 1, "f32", mode="filter")
        with self.assertRaises(InvalidAudioError):
            norm.push(struct.pack("<f", math.nan))

    def test_s24_and_s32_mix_without_early_rounding(self) -> None:
        backends = [False, True] if audio_mod._np is not None else [False]
        s24_raw = b"".join(v.to_bytes(3, "little", signed=True) for v in (128, 127, 200, 200))
        s32_raw = struct.pack("<4i", 32768, 32767, 50000, 50000)
        for use_np in backends:
            self.assertEqual(self._convert(16000, 2, "s24", s24_raw, use_np=use_np), [0, 1])
            self.assertEqual(self._convert(16000, 2, "s32", s32_raw, use_np=use_np), [0, 1])

    def test_py_and_np_parity_split_invariance_and_jumps(self) -> None:
        rng = random.Random(20261230)
        for rate in (8000, 11025, 16000, 22050, 44100, 48000, 96000):
            for channels in (1, 2, 3, 6):
                frames = 173
                vals = [rng.uniform(-1.8, 1.8) for _ in range(frames * channels)]
                if rate == 16000 and channels == 2:
                    vals[0] = math.nan
                    vals[1] = math.inf
                raw = struct.pack(f"<{len(vals)}f", *vals)
                py_out = self._convert(rate, channels, "f32", raw, use_np=False)
                if audio_mod._np is not None:
                    np_out = self._convert(rate, channels, "f32", raw, use_np=True)
                    self.assertEqual(py_out, np_out, f"py vs np {rate} Hz {channels} ch")
                norm = PcmNormalizer(rate, channels, "f32", mode="area")
                step_bytes = channels * 4
                got = bytearray()
                pos = 0
                while pos < len(raw):
                    take = min(len(raw) - pos, rng.randint(1, 13) * step_bytes)
                    for c in norm.push(raw[pos : pos + take]):
                        got.extend(c.pcm)
                    pos += take
                for c in norm.flush():
                    got.extend(c.pcm)
                self.assertEqual(list(struct.unpack(f"<{len(got) // 2}h", got)), py_out)
                self.assertEqual(norm.flush(), [])

        raw48 = struct.pack("<1200f", *(((i % 9) - 4) * 0.35 for i in range(1200)))
        norm = PcmNormalizer(48000, 1, "f32", mode="area")
        c1 = norm.push(raw48[: 300 * 4], frame_index=20)
        self.assertEqual(norm.push(raw48[100 * 4 : 250 * 4], frame_index=120), [])
        c2 = norm.push(raw48[600 * 4 :], frame_index=620) + norm.flush()
        self.assertEqual(c1[0].start_sample, 0)
        self.assertEqual(c2[-1].start_sample + len(c2[-1].pcm) // 2, 400)

        # Large push (> _PUSH_BLOCK_FRAMES) matches pure-Python and NumPy
        big_frames = audio_mod._PUSH_BLOCK_FRAMES + 513
        big_raw = struct.pack(f"<{big_frames * 2}f", *([1.5, -0.5] * big_frames))
        backends = [False, True] if audio_mod._np is not None else [False]
        for use_np in backends:
            out = self._convert(48000, 2, "f32", big_raw, use_np=use_np)
            self.assertEqual(len(out), (big_frames * SAMPLE_RATE + 48000 - 1) // 48000)
            self.assertTrue(all(v == 16384 for v in out))


if __name__ == "__main__":
    unittest.main()
