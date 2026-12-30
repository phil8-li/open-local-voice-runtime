"""Streaming PCM normalizer and seekable WAV reader. Standard library only; numpy speeds up math."""

from __future__ import annotations

from array import array
from collections.abc import Iterator
from functools import lru_cache
import math
from operator import mul
from pathlib import Path
import struct
import sys
from typing import Any, BinaryIO, Literal, NamedTuple

from local_voice import InvalidAudioError, SAMPLE_RATE

try:
    import numpy as _np
except ImportError:  # pragma: no cover - tested in environments without numpy
    _np = None

_SUMPROD = getattr(math, "sumprod", None)

SampleFormat = Literal["s16", "s24", "s32", "f32"]
NormalizerMode = Literal["filter", "area"]

TARGET_RATE = SAMPLE_RATE
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 192000
MAX_CHANNELS = 32
MAX_WAV_CHUNKS = 1024

_ZEROS = 24
_BETA = 8.0
_ROLLOFF = 0.9375
_PUSH_BLOCK_FRAMES = 32768
_NP_MAX_BLOCK_FLOATS = 262144

_SAMPLE_WIDTHS: dict[str, int] = {"s16": 2, "s24": 3, "s32": 4, "f32": 4}
_PCM_SUBTYPE = bytes.fromhex("0100000000001000800000aa00389b71")
_FLOAT_SUBTYPE = bytes.fromhex("0300000000001000800000aa00389b71")
_IS_LITTLE_ENDIAN = sys.byteorder == "little"


class AudioChunk(NamedTuple):
    """Normalized mono 16 kHz PCM16 bytes positioned on the 16 kHz timeline."""

    start_sample: int
    pcm: bytes


def _bessel_i0(x: float) -> float:
    total = term = 1.0
    for k in range(1, 40):
        term *= (x / (2 * k)) ** 2
        total += term
    return total


class _FirSpec:
    """Lazy per-phase Q15 Kaiser-windowed FIR specification for one input rate."""

    __slots__ = (
        "rate",
        "up",
        "down",
        "cutoff",
        "half",
        "i0_beta",
        "_phases",
        "_trimmed",
        "_phases_np",
        "_poly_sub_np",
        "_cache_limit",
    )

    def __init__(self, rate: int) -> None:
        divisor = math.gcd(rate, TARGET_RATE)
        self.rate = rate
        self.up = TARGET_RATE // divisor
        self.down = rate // divisor
        self.cutoff = 0.5 * min(1.0, TARGET_RATE / rate) * _ROLLOFF
        self.half = math.ceil(_ZEROS / (2 * self.cutoff))
        self.i0_beta = _bessel_i0(_BETA)
        self._phases: dict[int, tuple[int, ...]] = {}
        self._trimmed: dict[int, tuple[int, int, tuple[int, ...]]] = {}
        self._phases_np: dict[int, Any] = {}
        self._poly_sub_np: tuple[Any, ...] | None = None
        self._cache_limit = 0 if self.up <= 1024 else 2048

    def phase_taps(self, phase: int) -> tuple[int, ...]:
        cached = self._phases.get(phase)
        if cached is not None:
            return cached
        half = self.half
        up = self.up
        cutoff = self.cutoff
        i0_beta = self.i0_beta
        taps: list[float] = []
        for n in range(1 - half, half + 1):
            t = n - phase / up
            window = (
                _bessel_i0(_BETA * math.sqrt(max(0.0, 1.0 - (t / half) ** 2))) / i0_beta
            )
            sinc = (
                2.0 * cutoff
                if t == 0.0
                else math.sin(2.0 * math.pi * cutoff * t) / (math.pi * t)
            )
            taps.append(window * sinc)
        scale = 32768.0 / sum(taps)
        quantized = [math.floor(value * scale + 0.5) for value in taps]
        quantized[quantized.index(max(quantized))] += 32768 - sum(quantized)
        result = tuple(quantized)
        if self._cache_limit and len(self._phases) >= self._cache_limit:
            self._phases.clear()
        self._phases[phase] = result
        return result

    def phase_trimmed(self, phase: int) -> tuple[int, int, tuple[int, ...]]:
        cached = self._trimmed.get(phase)
        if cached is not None:
            return cached
        taps = self.phase_taps(phase)
        lo = 0
        hi = len(taps)
        while lo < hi and taps[lo] == 0:
            lo += 1
        while hi > lo and taps[hi - 1] == 0:
            hi -= 1
        result = (lo, hi, taps[lo:hi])
        if self._cache_limit and len(self._trimmed) >= self._cache_limit:
            self._trimmed.clear()
        self._trimmed[phase] = result
        return result

    def phase_np(self, phase: int) -> Any:
        cached = self._phases_np.get(phase)
        if cached is not None:
            return cached
        assert _np is not None
        arr = _np.asarray(self.phase_taps(phase), dtype=_np.float64)
        if self._cache_limit and len(self._phases_np) >= self._cache_limit:
            self._phases_np.clear()
        self._phases_np[phase] = arr
        return arr

    def poly_sub_np(self) -> tuple[Any, ...]:
        if self._poly_sub_np is not None:
            return self._poly_sub_np
        assert _np is not None
        p0 = self.phase_np(0)
        down = self.down
        self._poly_sub_np = tuple(
            _np.ascontiguousarray(p0[r::down]) for r in range(down)
        )
        return self._poly_sub_np


@lru_cache(maxsize=32)
def _fir_spec(rate: int) -> _FirSpec:
    return _FirSpec(rate)


@lru_cache(maxsize=32)
def _fir_table(rate: int) -> tuple[int, int, int, tuple[tuple[int, ...], ...]]:
    """Return (up, down, half, phases) with Q15 integer taps summing to 32768 per phase."""
    spec = _fir_spec(rate)
    return (
        spec.up,
        spec.down,
        spec.half,
        tuple(spec.phase_taps(p) for p in range(spec.up)),
    )


def _validate_int(value: object, name: str, lo: int, hi: int | None = None) -> int:
    if type(value) is not int or value < lo or (hi is not None and value > hi):
        bound = f"{lo} to {hi}" if hi is not None else f">= {lo}"
        raise InvalidAudioError(f"Expected {name} to be an integer ({bound})")
    return value


def _pack_s16_le(samples: list[int]) -> bytes:
    if not samples:
        return b""
    out = array("h", samples)
    if not _IS_LITTLE_ENDIAN:
        out.byteswap()
    return out.tobytes()


def _decode_to_mono_py(
    data: bytes | memoryview, channels: int, sample_format: SampleFormat
) -> list[int]:
    if sample_format == "s16":
        if channels == 2:
            return [(a + b + 1) >> 1 for a, b in struct.iter_unpack("<hh", data)]
        arr = array("h")
        arr.frombytes(data)
        if not _IS_LITTLE_ENDIAN:
            arr.byteswap()
        if channels == 1:
            return list(arr)
        denom = 2 * channels
        return [
            (2 * sum(arr[i : i + channels]) + channels) // denom
            for i in range(0, len(arr), channels)
        ]

    if sample_format == "s24":
        raw = bytes(data) if isinstance(data, memoryview) else data
        samples: list[int] = []
        from_bytes = int.from_bytes
        for i in range(0, len(raw), 3):
            v = (from_bytes(raw[i : i + 3], "little", signed=True) + 128) >> 8
            if v > 32767:
                v = 32767
            elif v < -32768:
                v = -32768
            samples.append(v)
    elif sample_format == "s32":
        samples = []
        for (x,) in struct.iter_unpack("<i", data):
            v = (x + 32768) >> 16
            if v > 32767:
                v = 32767
            elif v < -32768:
                v = -32768
            samples.append(v)
    else:  # f32
        samples = []
        isnan = math.isnan
        floor = math.floor
        for (x,) in struct.iter_unpack("<f", data):
            if isnan(x):
                raise InvalidAudioError("Float32 audio contains NaN")
            if x >= 1.0:
                v = 32767
            elif x <= -1.0:
                v = -32768
            else:
                v = floor(x * 32768.0 + 0.5)
                if v > 32767:
                    v = 32767
                elif v < -32768:
                    v = -32768
            samples.append(v)

    if channels == 1:
        return samples
    if channels == 2:
        return [(a + b + 1) >> 1 for a, b in zip(samples[0::2], samples[1::2])]
    denom = 2 * channels
    return [
        (2 * sum(samples[i : i + channels]) + channels) // denom
        for i in range(0, len(samples), channels)
    ]


def _decode_to_mono_np(
    data: bytes | memoryview, channels: int, sample_format: SampleFormat
):
    np = _np
    assert np is not None
    if sample_format == "s16":
        arr = np.frombuffer(data, dtype="<i2").astype(np.int32)
    elif sample_format == "s24":
        raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
        v = (
            raw[:, 0].astype(np.int32)
            | (raw[:, 1].astype(np.int32) << 8)
            | (raw[:, 2].astype(np.int8).astype(np.int32) << 16)
        )
        arr = np.clip((v + 128) >> 8, -32768, 32767)
    elif sample_format == "s32":
        v = np.frombuffer(data, dtype="<i4").astype(np.int64)
        arr = np.clip((v + 32768) >> 16, -32768, 32767).astype(np.int32)
    else:  # f32
        f = np.frombuffer(data, dtype="<f4")
        if np.isnan(f).any():
            raise InvalidAudioError("Float32 audio contains NaN")
        f64 = np.clip(f.astype(np.float64), -2.0, 2.0)
        arr = np.clip(np.floor(f64 * 32768.0 + 0.5), -32768, 32767).astype(np.int32)

    if channels == 1:
        return arr
    frames = arr.reshape(-1, channels)
    if channels == 2:
        return (frames[:, 0] + frames[:, 1] + 1) >> 1
    return (2 * frames.sum(axis=1, dtype=np.int64) + channels) // (2 * channels)


def _decode_to_mono_area_py(
    data: bytes | memoryview, channels: int, sample_format: SampleFormat
) -> list[float]:
    if sample_format == "s16":
        arr = array("h")
        arr.frombytes(data)
        if not _IS_LITTLE_ENDIAN:
            arr.byteswap()
        levels = [float(v) for v in arr]
    elif sample_format == "s24":
        raw = bytes(data) if isinstance(data, memoryview) else data
        from_bytes = int.from_bytes
        levels = [
            from_bytes(raw[i : i + 3], "little", signed=True) / 256.0
            for i in range(0, len(raw), 3)
        ]
    elif sample_format == "s32":
        levels = [x / 65536.0 for (x,) in struct.iter_unpack("<i", data)]
    else:  # f32
        isfinite = math.isfinite
        levels = [
            x * 32768.0 if isfinite(x) else 0.0
            for (x,) in struct.iter_unpack("<f", data)
        ]

    if channels == 1:
        return levels
    out: list[float] = []
    append = out.append
    for i in range(0, len(levels), channels):
        total = 0.0
        for c in range(channels):
            total += levels[i + c]
        append(total / channels)
    return out


def _decode_to_mono_area_np(
    data: bytes | memoryview, channels: int, sample_format: SampleFormat
):
    np = _np
    assert np is not None
    if sample_format == "s16":
        levels = np.frombuffer(data, dtype="<i2").astype(np.float64)
    elif sample_format == "s24":
        raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
        v = (
            raw[:, 0].astype(np.int32)
            | (raw[:, 1].astype(np.int32) << 8)
            | (raw[:, 2].astype(np.int8).astype(np.int32) << 16)
        )
        levels = v.astype(np.float64) / 256.0
    elif sample_format == "s32":
        levels = np.frombuffer(data, dtype="<i4").astype(np.float64) / 65536.0
    else:  # f32
        f = np.frombuffer(data, dtype="<f4").astype(np.float64)
        finite = np.isfinite(f)
        levels = np.zeros_like(f)
        levels[finite] = f[finite] * 32768.0

    if channels == 1:
        return levels
    frames = levels.reshape(-1, channels)
    total = np.zeros(len(frames), dtype=np.float64)
    for c in range(channels):
        total += frames[:, c]
    return total / channels


def _as_bytes_view(data: bytes | bytearray | memoryview) -> memoryview:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise InvalidAudioError("Expected bytes-like PCM data")
    try:
        return memoryview(data).cast("B")
    except (BufferError, TypeError, ValueError) as error:
        raise InvalidAudioError("Expected contiguous PCM bytes") from error


class PcmNormalizer:
    """Convert interleaved PCM (s16/s24/s32/f32, 1..32 ch, 8..192 kHz) to mono 16 kHz PCM16.

    Output k always sits at input frame k * down / up, counted from the first frame of the stream. A flush or a
    jump starts a new filter history, never a new count, so many small jumps cannot add up to a drift.
    """

    def __init__(
        self,
        rate: int,
        channels: int = 1,
        sample_format: SampleFormat = "s16",
        *,
        start_sample: int = 0,
        mode: NormalizerMode = "filter",
    ) -> None:
        self.rate = _validate_int(rate, "rate", MIN_SAMPLE_RATE, MAX_SAMPLE_RATE)
        self.channels = _validate_int(channels, "channels", 1, MAX_CHANNELS)
        if sample_format not in _SAMPLE_WIDTHS:
            raise InvalidAudioError(f"Unsupported sample_format {sample_format!r}")
        if mode not in ("filter", "area"):
            raise InvalidAudioError(f"Unsupported mode {mode!r}")
        self.sample_format: SampleFormat = sample_format
        self.mode: NormalizerMode = mode
        self._origin_sample = _validate_int(start_sample, "start_sample", 0)
        self._frame_bytes = self.channels * _SAMPLE_WIDTHS[sample_format]
        self._byte_carry = b""
        self._frame_origin: int | None = None
        self._rel_frame = 0
        self._area_phases: dict[int, tuple[int, ...]] = {}

        if self.mode == "area":
            divisor = math.gcd(self.rate, TARGET_RATE)
            self._up = TARGET_RATE // divisor
            self._down = self.rate // divisor
            self._half = (self._down - 1 + self._up - 1) // self._up
            self._spec: _FirSpec | None = None
        elif self.rate == TARGET_RATE:
            self._up = self._down = 1
            self._half = 0
            self._spec = None
        else:
            spec = _fir_spec(self.rate)
            self._up = spec.up
            self._down = spec.down
            self._half = spec.half
            self._spec = spec

        self._restart(0)

    def _output_at(self, frame: int) -> int:
        """The first output at or after this input frame."""
        return (frame * self._up + self._down - 1) // self._down

    def _restart(self, frame: int) -> None:
        """Go on at this input frame, with silence before it."""
        self._rel_frame = frame
        self._reset_buffer(self._output_at(frame), buf_offset=frame)

    def _reset_buffer(
        self, start_k: int, *, buf_offset: int, leading_zeros: int | None = None
    ) -> None:
        self._out_k = start_k
        self._buf_offset = buf_offset
        if self.mode == "area":
            if _np is not None:
                self._buf_np = _np.empty(0, dtype=_np.float64)
                self._buf_py: list[Any] = []
            else:
                self._buf_py = []
                self._buf_np = None
        elif self._half == 0:
            self._buf_py = []
            self._buf_np = None
        else:
            zeros = (self._half - 1) if leading_zeros is None else leading_zeros
            if _np is not None:
                self._buf_np = _np.zeros(zeros, dtype=_np.float64)
                self._buf_py = []
            else:
                self._buf_py = [0] * zeros
                self._buf_np = None

    @property
    def next_sample(self) -> int:
        return self._origin_sample + self._out_k

    def _emit_ready_py(self, max_k: int) -> bytes:
        k = self._out_k
        if k >= max_k:
            return b""
        spec = self._spec
        assert spec is not None
        up = self._up
        down = self._down
        buf_offset = self._buf_offset
        buf = self._buf_py
        phase_trimmed = spec.phase_trimmed

        if _SUMPROD is not None:
            sumprod = _SUMPROD
            if up == 1:
                lo, hi, taps = phase_trimmed(0)
                span = hi - lo
                start_p = k * down - buf_offset + lo
                stop_p = max_k * down - buf_offset + lo
                out = [
                    -32768 if v < -32768 else 32767 if v > 32767 else v
                    for v in (
                        (sumprod(buf[p : p + span], taps) + 16384) >> 15
                        for p in range(start_p, stop_p, down)
                    )
                ]
            else:
                out = []
                append = out.append
                for cur_k in range(k, max_k):
                    index, phase = divmod(cur_k * down, up)
                    lo, hi, taps = phase_trimmed(phase)
                    pos = index - buf_offset + lo
                    val = (sumprod(buf[pos : pos + (hi - lo)], taps) + 16384) >> 15
                    append(-32768 if val < -32768 else 32767 if val > 32767 else val)
        else:
            if up == 1:
                lo, hi, taps = phase_trimmed(0)
                span = hi - lo
                start_p = k * down - buf_offset + lo
                stop_p = max_k * down - buf_offset + lo
                out = [
                    -32768 if v < -32768 else 32767 if v > 32767 else v
                    for v in (
                        (sum(map(mul, buf[p : p + span], taps)) + 16384) >> 15
                        for p in range(start_p, stop_p, down)
                    )
                ]
            else:
                out = []
                append = out.append
                for cur_k in range(k, max_k):
                    index, phase = divmod(cur_k * down, up)
                    lo, hi, taps = phase_trimmed(phase)
                    pos = index - buf_offset + lo
                    val = (
                        sum(map(mul, buf[pos : pos + (hi - lo)], taps)) + 16384
                    ) >> 15
                    append(-32768 if val < -32768 else 32767 if val > 32767 else val)

        self._out_k = max_k
        next_index = (max_k * down) // up
        drop = next_index - buf_offset
        if drop > 0:
            del buf[:drop]
            self._buf_offset += drop
        return _pack_s16_le(out)

    def _emit_ready_np(self, max_k: int) -> bytes:
        k = self._out_k
        if k >= max_k:
            return b""
        np = _np
        spec = self._spec
        assert np is not None and spec is not None
        up = self._up
        down = self._down
        half = self._half
        taps_len = 2 * half
        buf = self._buf_np
        assert buf is not None
        buf_offset = self._buf_offset
        n_out = max_k - k

        if up == 1 and n_out >= 16:
            poly_sub = spec.poly_sub_np()
            start_idx = k * down - buf_offset
            view = buf[start_idx : start_idx + (n_out - 1) * down + taps_len]
            acc_f = np.zeros(n_out, dtype=np.float64)
            for r in range(down):
                sub_taps = poly_sub[r]
                if len(sub_taps):
                    sub_buf = np.ascontiguousarray(view[r::down])[
                        : n_out + len(sub_taps) - 1
                    ]
                    acc_f += np.correlate(sub_buf, sub_taps, mode="valid")
            acc = acc_f.astype(np.int64)
            out = np.clip((acc + 16384) >> 15, -32768, 32767).astype("<i2")
        elif up == 1:
            ks = np.arange(k, max_k, dtype=np.int64)
            indices = ks * down - buf_offset
            windows = np.lib.stride_tricks.sliding_window_view(buf, taps_len)[indices]
            acc = (windows @ spec.phase_np(0)).astype(np.int64)
            out = np.clip((acc + 16384) >> 15, -32768, 32767).astype("<i2")
        else:
            out = np.empty(n_out, dtype="<i2")
            swv = np.lib.stride_tricks.sliding_window_view(buf, taps_len)
            block_out = max(256, min(4096, _NP_MAX_BLOCK_FLOATS // taps_len))
            for b0 in range(0, n_out, block_out):
                b1 = min(n_out, b0 + block_out)
                ks = np.arange(k + b0, k + b1, dtype=np.int64)
                kd = ks * down
                indices = (kd // up) - buf_offset
                phase_ids = kd % up
                windows = swv[indices]
                uniq, inv = np.unique(phase_ids, return_inverse=True)
                uniq_taps = np.vstack([spec.phase_np(int(p)) for p in uniq])
                acc = np.einsum("ij,ij->i", windows, uniq_taps[inv]).astype(np.int64)
                out[b0:b1] = np.clip((acc + 16384) >> 15, -32768, 32767)

        self._out_k = max_k
        next_index = (max_k * down) // up
        drop = next_index - buf_offset
        if drop > 0:
            self._buf_np = buf[drop:].copy()
            self._buf_offset += drop
        return out.tobytes()

    def _area_phase_taps(self, phase: int) -> tuple[int, ...]:
        cached = self._area_phases.get(phase)
        if cached is not None:
            return cached
        up = self._up
        down = self._down
        taps = tuple(
            max(0, min((i + 1) * up, phase + down) - max(i * up, phase))
            for i in range(self._half + 1)
        )
        if up > 1024 and len(self._area_phases) >= 2048:
            self._area_phases.clear()
        self._area_phases[phase] = taps
        return taps

    def _emit_area_py(self, max_k: int) -> bytes:
        k = self._out_k
        if k >= max_k:
            return b""
        up = self._up
        down = self._down
        half_down = down / 2.0
        taps_len = self._half + 1
        buf_offset = self._buf_offset
        buf = self._buf_py
        phase_taps = self._area_phase_taps
        floor = math.floor
        out: list[int] = []
        append = out.append
        for cur_k in range(k, max_k):
            index, phase = divmod(cur_k * down, up)
            taps = phase_taps(phase)
            pos = index - buf_offset
            total = half_down
            for i in range(taps_len):
                total += buf[pos + i] * taps[i]
            val = floor(total / down)
            append(-32768 if val < -32768 else 32767 if val > 32767 else val)
        self._out_k = max_k
        next_index = (max_k * down) // up
        drop = next_index - buf_offset
        if drop > 0:
            del buf[:drop]
            self._buf_offset += drop
        return _pack_s16_le(out)

    def _emit_area_np(self, max_k: int) -> bytes:
        k = self._out_k
        if k >= max_k:
            return b""
        np = _np
        assert np is not None
        up = self._up
        down = self._down
        taps_len = self._half + 1
        buf = self._buf_np
        assert buf is not None
        buf_offset = self._buf_offset
        n_out = max_k - k
        out = np.empty(n_out, dtype="<i2")
        block_out = max(256, min(4096, _NP_MAX_BLOCK_FLOATS // taps_len))
        for b0 in range(0, n_out, block_out):
            b1 = min(n_out, b0 + block_out)
            ks = np.arange(k + b0, k + b1, dtype=np.int64)
            kd = ks * down
            indices = (kd // up) - buf_offset
            phase_ids = kd % up
            uniq, inv = np.unique(phase_ids, return_inverse=True)
            uniq_taps = np.asarray(
                [self._area_phase_taps(int(p)) for p in uniq], dtype=np.float64
            )
            taps = uniq_taps[inv]
            acc = np.full(b1 - b0, down / 2.0, dtype=np.float64)
            for i in range(taps_len):
                acc += buf[indices + i] * taps[:, i]
            out[b0:b1] = np.clip(np.floor(acc / down), -32768, 32767)
        self._out_k = max_k
        next_index = (max_k * down) // up
        drop = next_index - buf_offset
        if drop > 0:
            self._buf_np = buf[drop:].copy()
            self._buf_offset += drop
        return out.tobytes()

    def _max_ready_k(self) -> int:
        buf_len = len(self._buf_np) if self._buf_np is not None else len(self._buf_py)
        max_padded_exclusive = self._buf_offset + buf_len
        taps_len = (self._half + 1) if self.mode == "area" else (2 * self._half)
        if max_padded_exclusive < taps_len:
            return self._out_k
        max_index = max_padded_exclusive - taps_len
        ready_exclusive = ((max_index + 1) * self._up + self._down - 1) // self._down
        return max(self._out_k, ready_exclusive)

    def _push_frames(self, raw: bytes | memoryview) -> AudioChunk | None:
        if not raw:
            return None
        num_frames = len(raw) // self._frame_bytes
        if not num_frames:
            return None

        start_out = self.next_sample
        if self.rate == TARGET_RATE and (
            self.mode == "filter"
            or (self.channels == 1 and self.sample_format == "s16")
        ):
            if self.channels == 1 and self.sample_format == "s16":
                pcm = bytes(raw) if isinstance(raw, memoryview) else raw
            elif _np is not None:
                mono = _decode_to_mono_np(raw, self.channels, self.sample_format)
                pcm = mono.astype("<i2").tobytes()
            else:
                mono = _decode_to_mono_py(raw, self.channels, self.sample_format)
                pcm = _pack_s16_le(mono)
            self._out_k += num_frames
            return AudioChunk(start_out, pcm)

        is_area = self.mode == "area"
        if num_frames > _PUSH_BLOCK_FRAMES:
            step_bytes = _PUSH_BLOCK_FRAMES * self._frame_bytes
            out_parts = bytearray()
            view = memoryview(raw)
            for pos in range(0, len(view), step_bytes):
                part = view[pos : pos + step_bytes]
                if _np is not None and self._buf_np is not None:
                    if is_area:
                        mono_np = _decode_to_mono_area_np(
                            part, self.channels, self.sample_format
                        )
                        self._buf_np = _np.concatenate((self._buf_np, mono_np))
                        part_pcm = self._emit_area_np(self._max_ready_k())
                    else:
                        mono_np = _decode_to_mono_np(
                            part, self.channels, self.sample_format
                        ).astype(_np.float64)
                        self._buf_np = _np.concatenate((self._buf_np, mono_np))
                        part_pcm = self._emit_ready_np(self._max_ready_k())
                else:
                    if is_area:
                        mono_py: list[Any] = _decode_to_mono_area_py(
                            part, self.channels, self.sample_format
                        )
                        self._buf_py.extend(mono_py)
                        part_pcm = self._emit_area_py(self._max_ready_k())
                    else:
                        mono_py = _decode_to_mono_py(
                            part, self.channels, self.sample_format
                        )
                        self._buf_py.extend(mono_py)
                        part_pcm = self._emit_ready_py(self._max_ready_k())
                if part_pcm:
                    out_parts.extend(part_pcm)
            return AudioChunk(start_out, bytes(out_parts)) if out_parts else None

        if _np is not None and self._buf_np is not None:
            if is_area:
                mono_np = _decode_to_mono_area_np(
                    raw, self.channels, self.sample_format
                )
                self._buf_np = _np.concatenate((self._buf_np, mono_np))
                pcm = self._emit_area_np(self._max_ready_k())
            else:
                mono_np = _decode_to_mono_np(
                    raw, self.channels, self.sample_format
                ).astype(_np.float64)
                self._buf_np = _np.concatenate((self._buf_np, mono_np))
                pcm = self._emit_ready_np(self._max_ready_k())
        else:
            if is_area:
                self._buf_py.extend(
                    _decode_to_mono_area_py(raw, self.channels, self.sample_format)
                )
                pcm = self._emit_area_py(self._max_ready_k())
            else:
                self._buf_py.extend(
                    _decode_to_mono_py(raw, self.channels, self.sample_format)
                )
                pcm = self._emit_ready_py(self._max_ready_k())

        return AudioChunk(start_out, pcm) if pcm else None

    def push(
        self,
        data: bytes | bytearray | memoryview,
        *,
        frame_index: int | None = None,
    ) -> list[AudioChunk]:
        if frame_index is not None:
            _validate_int(frame_index, "frame_index", 0)

        view = _as_bytes_view(data)
        try:
            raw_bytes = view.tobytes()
        finally:
            view.release()

        chunks: list[AudioChunk] = []

        if frame_index is not None:
            if self._byte_carry:
                raise InvalidAudioError("Incomplete PCM frame before positioned chunk")
            if len(raw_bytes) % self._frame_bytes:
                raise InvalidAudioError(
                    "Positioned chunk must contain complete PCM frames"
                )
            num_frames = len(raw_bytes) // self._frame_bytes
            if not num_frames:
                return []
            if self._frame_origin is None:
                self._frame_origin = frame_index - self._rel_frame
            rel_first = frame_index - self._frame_origin

            if rel_first < self._rel_frame:
                overlap_frames = self._rel_frame - rel_first
                if overlap_frames >= num_frames:
                    return []
                raw_bytes = raw_bytes[overlap_frames * self._frame_bytes :]
                num_frames -= overlap_frames
            elif rel_first > self._rel_frame:
                chunks.extend(self.flush())
                self._restart(rel_first)

            chunk = self._push_frames(raw_bytes)
            if chunk is not None:
                chunks.append(chunk)
            self._rel_frame += num_frames
            return chunks

        if not raw_bytes:
            return []
        if self._byte_carry:
            raw_bytes = self._byte_carry + raw_bytes
            self._byte_carry = b""
        rem = len(raw_bytes) % self._frame_bytes
        if rem:
            self._byte_carry = raw_bytes[-rem:]
            raw_bytes = raw_bytes[:-rem]
        if not raw_bytes:
            return []
        num_frames = len(raw_bytes) // self._frame_bytes
        chunk = self._push_frames(raw_bytes)
        if chunk is not None:
            chunks.append(chunk)
        self._rel_frame += num_frames
        return chunks

    def flush(self) -> list[AudioChunk]:
        if self._byte_carry:
            raise InvalidAudioError("Incomplete PCM frame at end of stream")
        if self.rate == TARGET_RATE:
            return []
        total_out = self._output_at(self._rel_frame)
        start_out = self.next_sample
        pcm = b""
        if self._out_k < total_out:
            if self.mode == "area":
                if _np is not None and self._buf_np is not None:
                    pad = _np.full(self._half, float(self._buf_np[-1]), dtype=_np.float64)
                    self._buf_np = _np.concatenate((self._buf_np, pad))
                    pcm = self._emit_area_np(total_out)
                else:
                    self._buf_py.extend([self._buf_py[-1]] * self._half)
                    pcm = self._emit_area_py(total_out)
            elif _np is not None and self._buf_np is not None:
                self._buf_np = _np.concatenate(
                    (self._buf_np, _np.zeros(self._half, dtype=_np.float64))
                )
                pcm = self._emit_ready_np(total_out)
            else:
                self._buf_py.extend([0] * self._half)
                pcm = self._emit_ready_py(total_out)
        self._restart(self._rel_frame)
        return [AudioChunk(start_out, pcm)] if pcm else []


class _WavMeta(NamedTuple):
    rate: int
    channels: int
    sample_format: SampleFormat
    data_offset: int
    data_size: int
    source_frames: int
    samples: int
    repaired: str | None


def _has_valid_trailing_chunks(
    fp: BinaryIO,
    start_pos: int,
    file_size: int,
    remaining_chunks: int,
    *,
    is_rf64: bool,
    ds64_table: dict[bytes, int],
) -> bool:
    """Return True iff bytes from start_pos to file_size form a valid trailing RIFF chunk list."""
    if start_pos >= file_size or remaining_chunks <= 0:
        return False
    saved = fp.tell()
    try:
        pos = start_pos
        count = 0
        fp.seek(pos)
        while pos < file_size:
            count += 1
            if count > remaining_chunks or file_size - pos < 8:
                return False
            hdr = fp.read(8)
            if len(hdr) != 8:
                return False
            kind, size32 = struct.unpack("<4sI", hdr)
            if (
                not all(0x20 <= b <= 0x7E for b in kind)
                or kind == b"    "
                or kind in (b"data", b"fmt ")
            ):
                return False
            csize = (
                ds64_table.get(kind, size32)
                if (is_rf64 and size32 == 0xFFFFFFFF)
                else size32
            )
            payload_end = pos + 8 + csize
            if payload_end > file_size:
                return False
            next_pos = payload_end + (csize & 1)
            if next_pos > file_size:
                next_pos = file_size
            pos = next_pos
            fp.seek(pos)
        return count > 0 and pos == file_size
    finally:
        fp.seek(saved)


def _parse_wav(fp: BinaryIO, *, repair: bool) -> _WavMeta:
    file_size = fp.seek(0, 2)
    fp.seek(0)
    header = fp.read(12)
    if (
        len(header) != 12
        or header[:4] not in (b"RIFF", b"RF64", b"BW64")
        or header[8:] != b"WAVE"
    ):
        raise InvalidAudioError("Invalid RIFF/RF64/BW64 WAVE header")

    container = header[:4]
    riff_size32 = struct.unpack_from("<I", header, 4)[0]
    is_rf64 = container in (b"RF64", b"BW64")
    repairs: list[str] = []

    ds64_riff: int | None = None
    ds64_data: int | None = None
    ds64_table: dict[bytes, int] = {}
    chunks = 0

    if is_rf64:
        chunk_header = fp.read(8)
        chunks += 1
        if len(chunk_header) != 8:
            raise InvalidAudioError("Truncated ds64 chunk header")
        kind, size32 = struct.unpack("<4sI", chunk_header)
        if kind != b"ds64" or size32 < 28:
            raise InvalidAudioError("Expected ds64 as first chunk of RF64/BW64 file")
        following = fp.tell() + size32 + (size32 & 1)
        if following > file_size:
            raise InvalidAudioError("Truncated ds64 chunk")
        ds64_fixed = fp.read(28)
        ds64_riff, ds64_data, _sample_count, table_len = struct.unpack(
            "<QQQI", ds64_fixed
        )
        if table_len > MAX_WAV_CHUNKS or 28 + table_len * 12 > size32:
            raise InvalidAudioError("Invalid ds64 chunk size table")
        for _ in range(table_len):
            entry = fp.read(12)
            cid, csize = struct.unpack("<4sQ", entry)
            ds64_table[cid] = csize
        fp.seek(following)

    effective_riff = (
        ds64_riff
        if (is_rf64 and riff_size32 == 0xFFFFFFFF and ds64_riff is not None)
        else riff_size32
    )
    stale_riff = False
    if effective_riff in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        if not repair:
            raise InvalidAudioError(
                "Unfinished or streamed WAV header size; pass repair=True to read to end of file"
            )
        repairs.append("unfinished RIFF size")
        stale_riff = True
        scan_end = file_size
    elif effective_riff + 8 != file_size:
        if not repair:
            raise InvalidAudioError(
                "WAV header size does not match file size; pass repair=True to read available data"
            )
        repairs.append("RIFF size mismatch")
        if effective_riff + 8 < file_size:
            stale_riff = True
        scan_end = file_size
    else:
        scan_end = file_size

    seen_fmt = False
    rate = channels = frame_bytes = 0
    sample_format: SampleFormat = "s16"
    data_offset: int | None = None
    data_size: int | None = None

    while fp.tell() < scan_end:
        chunks += 1
        if chunks > MAX_WAV_CHUNKS:
            raise InvalidAudioError("Too many WAV chunks")
        chunk_header = fp.read(8)
        if len(chunk_header) != 8:
            if repair and data_offset is not None:
                repairs.append("truncated trailing chunk header")
                break
            raise InvalidAudioError("Truncated WAV chunk header")
        kind, size32 = struct.unpack("<4sI", chunk_header)
        payload_start = fp.tell()

        if kind == b"data":
            if not seen_fmt or data_offset is not None:
                raise InvalidAudioError("Missing format or duplicate audio data")
            if size32 == 0xFFFFFFFF:
                if (
                    is_rf64
                    and ds64_data is not None
                    and ds64_data not in (0, 0xFFFFFFFFFFFFFFFF)
                ):
                    size = ds64_data
                elif repair:
                    size = file_size - payload_start
                    repairs.append("streamed data size (0xFFFFFFFF)")
                else:
                    raise InvalidAudioError(
                        "Streamed WAV data size 0xFFFFFFFF; pass repair=True to read to end of file"
                    )
            elif size32 == 0:
                if payload_start < file_size:
                    if repair:
                        size = file_size - payload_start
                        repairs.append("zero data size")
                    else:
                        raise InvalidAudioError(
                            "Unfinished WAV data size 0; pass repair=True to read to end of file"
                        )
                else:
                    raise InvalidAudioError("Empty WAV data chunk")
            else:
                size = size32

            read_to_eof = False
            if payload_start + size > file_size:
                if not repair:
                    raise InvalidAudioError(
                        "Truncated WAV data chunk; pass repair=True to read available data"
                    )
                size = file_size - payload_start
                repairs.append("truncated data chunk")
                read_to_eof = True
            elif repair and stale_riff:
                candidate_next = payload_start + size + (size & 1)
                if candidate_next < file_size and not _has_valid_trailing_chunks(
                    fp,
                    candidate_next,
                    file_size,
                    MAX_WAV_CHUNKS - chunks,
                    is_rf64=is_rf64,
                    ds64_table=ds64_table,
                ):
                    size = file_size - payload_start
                    repairs.append("stale data size read to end of file")
                    read_to_eof = True

            if size % frame_bytes:
                if not repair:
                    raise InvalidAudioError(
                        "Truncated last PCM frame; pass repair=True to drop partial frame"
                    )
                size -= size % frame_bytes
                repairs.append("cut last frame")
                read_to_eof = True

            if size <= 0:
                raise InvalidAudioError("No complete PCM frames in WAV data")

            data_offset = payload_start
            data_size = size
            if read_to_eof or payload_start + size >= file_size:
                if not repair and payload_start + size + (size & 1) > file_size:
                    raise InvalidAudioError(
                        "Truncated WAV data padding; pass repair=True to read available data"
                    )
                break
            following = payload_start + size + (size & 1)
            if following > file_size:
                if repair:
                    repairs.append("missing chunk padding byte")
                    break
                raise InvalidAudioError("Truncated WAV data padding")
            fp.seek(following)
            continue

        size = (
            ds64_table.get(kind, size32)
            if (is_rf64 and size32 == 0xFFFFFFFF)
            else size32
        )
        following = payload_start + size + (size & 1)
        if following > file_size:
            if repair and data_offset is not None:
                repairs.append("truncated trailing chunk")
                break
            raise InvalidAudioError("Truncated WAV chunk or padding")

        if kind == b"fmt ":
            if seen_fmt or size < 16:
                raise InvalidAudioError("Invalid WAV format chunk")
            fmt = fp.read(min(size, 40))
            tag, ch, sr, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
            if not (1 <= ch <= MAX_CHANNELS):
                raise InvalidAudioError(
                    f"Unsupported channel count {ch} (expected 1 to {MAX_CHANNELS})"
                )
            if not (MIN_SAMPLE_RATE <= sr <= MAX_SAMPLE_RATE):
                raise InvalidAudioError(
                    f"Unsupported sample rate {sr} (expected {MIN_SAMPLE_RATE} to {MAX_SAMPLE_RATE})"
                )

            if tag == 1:
                if bits == 16:
                    sfmt: SampleFormat = "s16"
                elif bits == 24:
                    sfmt = "s24"
                elif bits == 32:
                    sfmt = "s32"
                else:
                    raise InvalidAudioError(f"Unsupported PCM bit depth {bits}")
            elif tag == 3:
                if bits != 32:
                    raise InvalidAudioError(f"Unsupported IEEE float bit depth {bits}")
                sfmt = "f32"
            elif tag == 0xFFFE:
                if len(fmt) < 40:
                    raise InvalidAudioError("Invalid extensible WAV format chunk")
                extra, valid_bits = struct.unpack_from("<HH", fmt, 16)
                subtype = fmt[24:40]
                if extra < 22 or extra + 18 > size:
                    raise InvalidAudioError("Invalid extensible WAV extension size")
                if subtype == _PCM_SUBTYPE:
                    if bits == 16 and valid_bits == 16:
                        sfmt = "s16"
                    elif bits == 24 and valid_bits == 24:
                        sfmt = "s24"
                    elif bits == 32 and valid_bits == 32:
                        sfmt = "s32"
                    else:
                        raise InvalidAudioError(
                            "Unsupported extensible PCM sample width"
                        )
                elif subtype == _FLOAT_SUBTYPE:
                    if bits == 32 and valid_bits == 32:
                        sfmt = "f32"
                    else:
                        raise InvalidAudioError(
                            "Unsupported extensible float sample width"
                        )
                else:
                    raise InvalidAudioError("Unsupported extensible WAV subtype")
            else:
                raise InvalidAudioError(f"Unsupported WAV format tag {tag}")

            expected_align = ch * (bits // 8)
            if align != expected_align or byte_rate != sr * expected_align:
                raise InvalidAudioError("Misaligned WAV block alignment or byte rate")
            rate, channels, sample_format, frame_bytes = sr, ch, sfmt, expected_align
            seen_fmt = True

        fp.seek(following)

    if data_offset is None or data_size is None:
        raise InvalidAudioError("Missing WAV data chunk")

    source_frames = data_size // frame_bytes
    out_samples = (source_frames * TARGET_RATE + rate - 1) // rate
    repaired_str = "; ".join(repairs) if repairs else None
    return _WavMeta(
        rate,
        channels,
        sample_format,
        data_offset,
        data_size,
        source_frames,
        out_samples,
        repaired_str,
    )


class AudioReader:
    """Seekable WAV reader yielding normalized mono 16 kHz PCM16 chunks."""

    def __init__(self, fp: BinaryIO, meta: _WavMeta) -> None:
        self._fp: BinaryIO | None = fp
        self._data_offset = meta.data_offset
        self._source_frames = meta.source_frames
        self._frame_bytes = meta.channels * _SAMPLE_WIDTHS[meta.sample_format]
        self.rate: int = meta.rate
        self.channels: int = meta.channels
        self.sample_format: SampleFormat = meta.sample_format
        self.samples: int = meta.samples
        self.repaired: str | None = meta.repaired

    def __enter__(self) -> AudioReader:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def close(self) -> None:
        fp = self._fp
        if fp is not None:
            self._fp = None
            fp.close()

    def read(self, start_sample: int = 0, chunk_samples: int = 1600) -> Iterator[bytes]:
        if self._fp is None:
            raise ValueError("AudioReader is closed")
        start = _validate_int(start_sample, "start_sample", 0)
        chunk_out = _validate_int(chunk_samples, "chunk_samples", 1)
        if start >= self.samples:
            return

        fp = self._fp
        frame_bytes = self._frame_bytes
        chunk_bytes = chunk_out * 2
        read_frames = max(1, min(16384, max(chunk_out * 2, 65536 // frame_bytes)))

        if self.rate == TARGET_RATE:
            file_pos = self._data_offset + start * frame_bytes
            remaining = self._source_frames - start
            while remaining > 0:
                if self._fp is None:
                    raise ValueError("AudioReader is closed")
                take = min(remaining, chunk_out)
                fp.seek(file_pos)
                raw = fp.read(take * frame_bytes)
                if len(raw) != take * frame_bytes:
                    raise InvalidAudioError("Truncated WAV data during read")
                file_pos += len(raw)
                remaining -= take
                if self.channels == 1 and self.sample_format == "s16":
                    yield raw
                elif _np is not None:
                    yield (
                        _decode_to_mono_np(raw, self.channels, self.sample_format)
                        .astype("<i2")
                        .tobytes()
                    )
                else:
                    yield _pack_s16_le(
                        _decode_to_mono_py(raw, self.channels, self.sample_format)
                    )
            return

        spec = _fir_spec(self.rate)
        up, down, half = spec.up, spec.down, spec.half
        first_index = (start * down) // up
        if first_index < half - 1:
            leading_zeros = (half - 1) - first_index
            src_pos = 0
        else:
            leading_zeros = 0
            src_pos = first_index - (half - 1)

        file_pos = self._data_offset + src_pos * frame_bytes
        norm = PcmNormalizer(self.rate, self.channels, self.sample_format)
        norm._reset_buffer(start, buf_offset=first_index, leading_zeros=leading_zeros)

        out_buf = bytearray()
        remaining = self._source_frames - src_pos
        while remaining > 0:
            if self._fp is None:
                raise ValueError("AudioReader is closed")
            take = min(remaining, read_frames)
            fp.seek(file_pos)
            raw = fp.read(take * frame_bytes)
            if len(raw) != take * frame_bytes:
                raise InvalidAudioError("Truncated WAV data during read")
            file_pos += len(raw)
            remaining -= take
            if _np is not None and norm._buf_np is not None:
                mono_np = _decode_to_mono_np(
                    raw, self.channels, self.sample_format
                ).astype(_np.float64)
                norm._buf_np = _np.concatenate((norm._buf_np, mono_np))
                max_k = min(self.samples, norm._max_ready_k())
                pcm = norm._emit_ready_np(max_k)
            else:
                mono_py = _decode_to_mono_py(raw, self.channels, self.sample_format)
                norm._buf_py.extend(mono_py)
                max_k = min(self.samples, norm._max_ready_k())
                pcm = norm._emit_ready_py(max_k)
            if pcm:
                out_buf.extend(pcm)
                while len(out_buf) >= chunk_bytes:
                    yield bytes(out_buf[:chunk_bytes])
                    del out_buf[:chunk_bytes]

        if norm._out_k < self.samples:
            if _np is not None and norm._buf_np is not None:
                norm._buf_np = _np.concatenate(
                    (norm._buf_np, _np.zeros(half, dtype=_np.float64))
                )
                pcm = norm._emit_ready_np(self.samples)
            else:
                norm._buf_py.extend([0] * half)
                pcm = norm._emit_ready_py(self.samples)
            if pcm:
                out_buf.extend(pcm)

        while len(out_buf) >= chunk_bytes:
            yield bytes(out_buf[:chunk_bytes])
            del out_buf[:chunk_bytes]
        if out_buf:
            yield bytes(out_buf)


def open_audio(path: str | Path, *, repair: bool = False) -> AudioReader:
    """Open a RIFF, RF64 or BW64 WAV file (PCM 16/24/32, float32, extensible) for 16 kHz reading."""
    fp = open(path, "rb")
    try:
        meta = _parse_wav(fp, repair=repair)
    except BaseException:
        fp.close()
        raise
    return AudioReader(fp, meta)


__all__ = [
    "AudioChunk",
    "AudioReader",
    "PcmNormalizer",
    "SampleFormat",
    "open_audio",
]
