"""Tests for EnergyVad, SileroVad, and select_vad."""

from __future__ import annotations

import importlib.util
import math
import random
import struct
import subprocess
import sys
import unittest
from unittest import mock

from local_voice_runtime.vad import EnergyVad, SileroVad, select_vad

FRAME_SAMPLES = 512
FRAME_BYTES = FRAME_SAMPLES * 2
SAMPLE_RATE = 16000


def _silence_frame() -> bytes:
    return b"\x00" * FRAME_BYTES


def _tone_pcm(seconds: float, amp: float, freq: float = 300.0) -> bytes:
    count = int(seconds * SAMPLE_RATE)
    samples = [
        max(
            -32768,
            min(32767, round(amp * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE))),
        )
        for i in range(count)
    ]
    return struct.pack(f"<{count}h", *samples)


def _noise_pcm(seconds: float, rms: float, seed: int = 1) -> bytes:
    rng = random.Random(seed)
    count = int(seconds * SAMPLE_RATE)
    samples = [
        max(-32768, min(32767, round(rng.gauss(0.0, rms)))) for _ in range(count)
    ]
    return struct.pack(f"<{count}h", *samples)


def _frames(pcm: bytes) -> list[bytes]:
    usable = (len(pcm) // FRAME_BYTES) * FRAME_BYTES
    return [pcm[i : i + FRAME_BYTES] for i in range(0, usable, FRAME_BYTES)]


def _silero_available() -> bool:
    if importlib.util.find_spec("onnxruntime") is None:
        return False
    if importlib.util.find_spec("numpy") is None:
        return False
    return importlib.util.find_spec("faster_whisper") is not None


class EnergyVadTests(unittest.TestCase):
    def test_exact_midpoint_at_floor_plus_margin(self) -> None:
        vad = EnergyVad(margin_db=9.0, floor_dbfs=-72.0)
        vad.probability(_silence_frame())
        # Target level = -72 + 9 = -63 dBFS -> constant amplitude = 32768 * 10^(-63/20) ≈ 23.197
        target_rms = 32768.0 * (10.0 ** (-63.0 / 20.0))
        # Exact constant-amplitude frame with RMS = 23 -> level ≈ -63.074 dBFS
        amp = round(target_rms)
        frame = struct.pack(f"<{FRAME_SAMPLES}h", *([amp] * FRAME_SAMPLES))
        prob = vad.probability(frame)
        actual_dbfs = 20.0 * math.log10(amp / 32768.0)
        expected = 1.0 / (1.0 + math.exp(-(actual_dbfs - (-63.0)) / 3.0))
        self.assertAlmostEqual(prob, expected, places=6)
        self.assertAlmostEqual(prob, 0.5, delta=0.02)

    def test_detects_quiet_speech_at_minus_51_dbfs(self) -> None:
        """Quiet speech at -51 dBFS must not be dropped as silence."""
        vad = EnergyVad()
        # Quiet room lead-in followed by -51 dBFS peak speech (amp=90, RMS=-54.2 dBFS).
        lead = _silence_frame() * 4
        quiet_speech = _tone_pcm(1.0, amp=90.0)
        for frame in _frames(lead):
            self.assertLess(vad.probability(frame), 0.1)
        speech_probs = [vad.probability(frame) for frame in _frames(quiet_speech)]
        self.assertGreater(min(speech_probs), 0.8)

    def test_finds_pause_under_minus_46_dbfs_noise(self) -> None:
        """A pause under -46 dBFS room noise must drop below 0.35."""
        vad = EnergyVad()
        # Room noise RMS = 160 -> 20*log10(160/32768) ≈ -46.2 dBFS.
        room_noise = _noise_pcm(1.0, rms=160.0, seed=11)
        speech = _tone_pcm(1.0, amp=8000.0)
        pause = _noise_pcm(1.0, rms=160.0, seed=22)
        resume = _tone_pcm(0.5, amp=8000.0)

        noise_probs = [vad.probability(frame) for frame in _frames(room_noise)]
        speech_probs = [vad.probability(frame) for frame in _frames(speech)]
        pause_probs = [vad.probability(frame) for frame in _frames(pause)]
        resume_probs = [vad.probability(frame) for frame in _frames(resume)]

        self.assertLess(max(noise_probs), 0.35)
        self.assertGreater(min(speech_probs), 0.9)
        self.assertLess(max(pause_probs[2:]), 0.35)
        self.assertGreater(min(resume_probs), 0.9)

    def test_state_carries_reset_and_isolation(self) -> None:
        vad_a = EnergyVad()
        vad_b = EnergyVad()
        noise = _frames(_noise_pcm(1.0, rms=160.0, seed=3))
        medium_tone = _frames(_tone_pcm(0.2, amp=300.0))[0]

        # Warm vad_a on -46 dBFS noise, vad_b on digital silence.
        for frame in noise:
            vad_a.probability(frame)
        vad_b.probability(_silence_frame())

        # Same probe frame scores much higher on vad_b (lower floor) than vad_a.
        p_a = vad_a.probability(medium_tone)
        p_b = vad_b.probability(medium_tone)
        self.assertGreater(p_b, p_a + 0.3)

        # Reset restores vad_a to match a fresh instance.
        vad_a.reset()
        vad_a.probability(_silence_frame())
        self.assertAlmostEqual(vad_a.probability(medium_tone), p_b, places=9)

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            EnergyVad(margin_db=0)
        with self.assertRaises(ValueError):
            EnergyVad(floor_dbfs=5)
        vad = EnergyVad()
        with self.assertRaises(ValueError):
            vad.probability(b"\x00" * 100)

    def test_recording_beginning_with_speech_is_not_dropped(self) -> None:
        """Speech at sample 0 with no silent lead-in must trigger onset immediately."""
        vad = EnergyVad()
        steady_vowel = _frames(_tone_pcm(3.0, amp=6000.0, freq=200.0))
        probs = [vad.probability(frame) for frame in steady_vowel]
        self.assertGreater(probs[0], 0.9)
        self.assertGreater(probs[1], 0.9)
        # During the 3 s startup window (93 frames before window fills), speech stays active.
        self.assertGreater(sum(p > 0.5 for p in probs[:93]), 90)
        # After 3 s of steady signal, the noise floor adapts to it.
        extra_probs = [vad.probability(frame) for frame in steady_vowel[:4]]
        self.assertLess(extra_probs[-1], 0.35)


class SelectVadTests(unittest.TestCase):
    def test_auto_falls_back_to_energy_without_onnxruntime(self) -> None:
        real_import = __import__

        def blocked_import(name: str, *args: object, **kwargs: object) -> object:
            if name == "onnxruntime" or name.startswith("onnxruntime."):
                raise ModuleNotFoundError("No module named 'onnxruntime'")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=blocked_import):
            vad = select_vad("auto")
            self.assertIsInstance(vad, EnergyVad)

    def test_auto_falls_back_to_energy_on_onnx_exception(self) -> None:
        class _FakeInvalidProtobuf(Exception):
            pass

        with mock.patch(
            "local_voice_runtime.vad.SileroVad",
            side_effect=_FakeInvalidProtobuf("corrupt model"),
        ):
            vad = select_vad("auto")
            self.assertIsInstance(vad, EnergyVad)

    def test_explicit_energy_and_invalid_name(self) -> None:
        self.assertIsInstance(select_vad("energy"), EnergyVad)
        with self.assertRaises(ValueError):
            select_vad("unknown")  # type: ignore[arg-type]


@unittest.skipUnless(
    _silero_available(), "onnxruntime, numpy, and silero asset required"
)
class SileroVadTests(unittest.TestCase):
    def test_loads_without_importing_faster_whisper(self) -> None:
        code = (
            "import sys; "
            "from local_voice_runtime.vad import SileroVad; "
            "v = SileroVad(); "
            "p = v.probability(bytes(1024)); "
            "assert 0.0 <= p <= 1.0; "
            "assert 'faster_whisper' not in sys.modules, 'faster_whisper was imported'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_state_carries_reset_and_instance_isolation(self) -> None:
        vad_a = SileroVad()
        vad_b = SileroVad()
        self.assertIs(vad_a._session, vad_b._session)

        frames = _frames(
            _tone_pcm(0.5, amp=6000.0, freq=220.0) + _noise_pcm(0.5, rms=200.0, seed=5)
        )
        seq_1 = [vad_a.probability(frame) for frame in frames]

        # Run vad_b on different noise first; verify it does not change vad_a's reset replay.
        for frame in _frames(_noise_pcm(0.5, rms=3000.0, seed=9)):
            vad_b.probability(frame)

        vad_a.reset()
        seq_2 = [vad_a.probability(frame) for frame in frames]
        for a, b in zip(seq_1, seq_2):
            self.assertAlmostEqual(a, b, places=7)

        # Verify state actually carries over across frames (resetting before a frame changes it).
        vad_fresh = SileroVad()
        probe = frames[-1]
        self.assertNotEqual(vad_a.probability(probe), vad_fresh.probability(probe))

    def test_matches_faster_whisper_batch_exactly(self) -> None:
        import numpy as np
        from faster_whisper.vad import get_vad_model

        rng = np.random.default_rng(7)
        count = (SAMPLE_RATE * 2 // FRAME_SAMPLES) * FRAME_SAMPLES
        t = np.arange(count, dtype=np.float32) / SAMPLE_RATE
        wave = (
            0.2 * np.sin(2 * np.pi * 180 * t) * (1.0 + 0.5 * np.sin(2 * np.pi * 4 * t))
        )
        wave += rng.normal(0.0, 0.01, size=len(t)).astype(np.float32)
        # faster_whisper's batch wrapper zeroes the trailing 64 samples in place via a view.
        wave[-64:] = 0.0
        pcm = (np.clip(wave, -1.0, 1.0) * 32767.0).astype("<i2")
        floats = pcm.astype(np.float32) / 32768.0

        batch_probs = np.asarray(get_vad_model()(floats.copy())).ravel()
        vad = SileroVad()
        stream_probs = np.array(
            [vad.probability(frame) for frame in _frames(pcm.tobytes())]
        )
        self.assertEqual(len(stream_probs), len(batch_probs))
        self.assertLess(float(np.max(np.abs(stream_probs - batch_probs))), 1e-6)

    def test_select_auto_uses_silero_when_available(self) -> None:
        self.assertIsInstance(select_vad("auto"), SileroVad)
        self.assertIsInstance(select_vad("silero"), SileroVad)

    def test_rejects_bad_frame_size(self) -> None:
        vad = SileroVad()
        with self.assertRaises(ValueError):
            vad.probability(b"\x00" * 512)


if __name__ == "__main__":
    unittest.main()
