"""Voice activity detectors for 16 kHz mono PCM16 frames.

EnergyVad uses the standard library only. SileroVad loads the ONNX model lazily
without importing faster_whisper and shares one read-only session per process.
"""

from __future__ import annotations

from collections import deque
import importlib.util
import math
from pathlib import Path
import struct
import sys
import threading
from typing import Any, Literal

from .contracts import SAMPLE_RATE, Vad

_FRAME_SAMPLES = 512
_FRAME_BYTES = _FRAME_SAMPLES * 2
_CONTEXT_SAMPLES = 64
_FULL_SCALE_SQ = 32768.0 * 32768.0
_SILENCE_DBFS = -120.0
_STARTUP_FLOOR_CAP_DBFS = -50.0
_LOGISTIC_SCALE_DB = 3.0
_WINDOW_SECONDS = 3.0

_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[Path, Any] = {}


def _frame_dbfs(frame: bytes | bytearray | memoryview) -> float:
    view = memoryview(frame)
    if len(view) != _FRAME_BYTES:
        raise ValueError(f"Expected a {_FRAME_BYTES}-byte PCM16 frame")
    if sys.byteorder == "little":
        samples = view.cast("h")
        energy = sum(sample * sample for sample in samples)
    else:
        energy = sum(sample * sample for (sample,) in struct.iter_unpack("<h", view))
    mean_sq = energy / _FRAME_SAMPLES
    if mean_sq <= 0.0:
        return _SILENCE_DBFS
    return 10.0 * math.log10(mean_sq / _FULL_SCALE_SQ)


def _find_bundled_silero() -> Path:
    spec = importlib.util.find_spec("faster_whisper")
    if spec is None:
        raise FileNotFoundError(
            "Install faster-whisper or pass model_path for SileroVad"
        )
    roots: list[Path] = []
    if spec.submodule_search_locations:
        roots.extend(Path(loc) for loc in spec.submodule_search_locations)
    if spec.origin:
        roots.append(Path(spec.origin).parent)
    for root in roots:
        candidate = root / "assets" / "silero_vad_v6.onnx"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Bundled silero_vad_v6.onnx asset not found")


def _get_silero_session(model_path: Path) -> Any:
    resolved = model_path.resolve()
    with _SESSION_LOCK:
        cached = _SESSIONS.get(resolved)
        if cached is not None:
            return cached
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(resolved),
            providers=["CPUExecutionProvider"],
            sess_options=options,
        )
        _SESSIONS[resolved] = session
        return session


class EnergyVad:
    """Adaptive noise-floor energy detector using the standard library only.

    Tracks the minimum smoothed frame level over about 3 seconds (clamped at
    floor_dbfs) and maps level above floor + margin_db to a probability in
    (0, 1), returning 0.5 at floor + margin_db. Until a full 3-second window
    has been observed, the noise floor is capped at -50 dBFS (or floor_dbfs
    if higher) so recordings that begin with speech are not dropped as
    silence; this prefers extra audio over lost speech during startup. Steady
    fan or music noise can still fool an energy-only detector; prefer
    SileroVad when available.
    """

    frame_samples: int = _FRAME_SAMPLES
    name: str = "energy"

    def __init__(self, *, margin_db: float = 9, floor_dbfs: float = -72) -> None:
        if not math.isfinite(margin_db) or margin_db <= 0:
            raise ValueError("Expected margin_db to be a finite positive number")
        if not math.isfinite(floor_dbfs) or floor_dbfs > 0:
            raise ValueError("Expected floor_dbfs to be a finite number <= 0")
        self._margin_db = float(margin_db)
        self._floor_dbfs = float(floor_dbfs)
        self._window_frames = max(
            1, round(_WINDOW_SECONDS * SAMPLE_RATE / self.frame_samples)
        )
        self._window: deque[float] = deque(maxlen=self._window_frames)
        self._smoothed: float | None = None

    def probability(self, frame: bytes) -> float:
        level = _frame_dbfs(frame)
        clamped = max(level, self._floor_dbfs)
        if self._smoothed is None:
            self._smoothed = clamped
        else:
            alpha = 0.5 if clamped < self._smoothed else 0.15
            self._smoothed = (1.0 - alpha) * self._smoothed + alpha * clamped
        self._window.append(self._smoothed)
        raw_floor = min(self._window)
        if len(self._window) < self._window_frames:
            raw_floor = min(raw_floor, _STARTUP_FLOOR_CAP_DBFS)
        noise_floor = max(self._floor_dbfs, raw_floor)
        delta = level - (noise_floor + self._margin_db)
        scaled = max(-60.0, min(60.0, delta / _LOGISTIC_SCALE_DB))
        return 1.0 / (1.0 + math.exp(-scaled))

    def reset(self) -> None:
        self._window.clear()
        self._smoothed = None


class SileroVad:
    """Streaming Silero VAD v6 over ONNX Runtime (one read-only session per process)."""

    frame_samples: int = _FRAME_SAMPLES
    name: str = "silero"

    def __init__(self, model_path: str | Path | None = None) -> None:
        import onnxruntime as ort  # noqa: F401 - fail fast if onnxruntime is missing
        import numpy as np

        path = Path(model_path) if model_path is not None else _find_bundled_silero()
        if not path.is_file():
            raise FileNotFoundError("Silero VAD ONNX model file not found")
        self._np = np
        self._session = _get_silero_session(path)
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._ctx = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)

    def probability(self, frame: bytes) -> float:
        view = memoryview(frame)
        if len(view) != _FRAME_BYTES:
            raise ValueError(f"Expected a {_FRAME_BYTES}-byte PCM16 frame")
        np = self._np
        samples = np.frombuffer(view, dtype="<i2").astype(np.float32) / 32768.0
        model_input = np.concatenate((self._ctx, samples))[None, :]
        out, h_next, c_next = self._session.run(
            None,
            {"input": model_input, "h": self._h, "c": self._c},
        )
        self._h = h_next
        self._c = c_next
        self._ctx = samples[-_CONTEXT_SAMPLES:].copy()
        return float(np.ravel(out)[0])

    def reset(self) -> None:
        self._h.fill(0.0)
        self._c.fill(0.0)
        self._ctx.fill(0.0)


def select_vad(name: Literal["auto", "silero", "energy"] = "auto") -> Vad:
    """Select a voice activity detector.

    'auto' loads SileroVad when onnxruntime, numpy, and the ONNX file are
    available, and falls back to EnergyVad otherwise.
    """
    if name == "energy":
        return EnergyVad()
    if name == "silero":
        return SileroVad()
    if name == "auto":
        try:
            return SileroVad()
        except Exception:
            return EnergyVad()
    raise ValueError("Expected vad name to be auto, silero, or energy")


__all__ = ["EnergyVad", "SileroVad", "select_vad"]
