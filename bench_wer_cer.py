"""Zero-dependency English WER, Chinese CER, and synthetic runtime benchmark harness.

Note: Real multi-device and multi-noise-level English WER / Chinese CER evaluations
require external licensed audio fixtures, physical capture devices, and language-specific
offline acoustic models (the default PocketSphinx package ships US English only).
This module provides the standard metric implementation and a synthetic runtime overhead
benchmark (throughput and memory) that runs offline with Python's standard library.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import resource
import sys
from tempfile import TemporaryDirectory
import time
import tracemalloc
from types import SimpleNamespace
from typing import Sequence
import unicodedata
import wave

from local_voice import DecodeSession, SAMPLE_RATE, SAMPLE_WIDTH, decode, transcribe

_ENGLISH_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")


@dataclass(frozen=True)
class ErrorRateResult:
    """Standard Levenshtein alignment metrics for WER or CER."""

    rate: float
    substitutions: int
    deletions: int
    insertions: int
    reference_length: int
    hypothesis_length: int

    @property
    def edits(self) -> int:
        return self.substitutions + self.deletions + self.insertions


def normalize_english_words(text: str) -> list[str]:
    """Normalize English text into lowercase word tokens (preserving contractions)."""
    normalized = unicodedata.normalize("NFC", text).lower()
    normalized = normalized.replace("\u2019", "'").replace("\u2018", "'")
    return _ENGLISH_TOKEN_RE.findall(normalized)


def normalize_chinese_chars(text: str) -> list[str]:
    """Normalize Chinese (or mixed CJK/Latin) text into character tokens for CER."""
    normalized = unicodedata.normalize("NFC", text).lower()
    chars: list[str] = []
    for ch in normalized:
        if ch.isspace():
            continue
        category = unicodedata.category(ch)
        if category and category[0] in ("P", "Z", "C"):
            continue
        chars.append(ch)
    return chars


def align_edit_ops(ref: Sequence[str], hyp: Sequence[str]) -> tuple[int, int, int]:
    """Return (substitutions, deletions, insertions) for minimum Levenshtein distance."""
    m = len(ref)
    n = len(hyp)
    prev: list[tuple[int, int, int, int]] = [(j, 0, 0, j) for j in range(n + 1)]
    for i in range(1, m + 1):
        ref_tok = ref[i - 1]
        curr: list[tuple[int, int, int, int]] = [(i, 0, i, 0)]
        for j in range(1, n + 1):
            if ref_tok == hyp[j - 1]:
                curr.append(prev[j - 1])
            else:
                pe, ps, pd, pi = prev[j - 1]
                sub = (pe + 1, ps + 1, pd, pi)
                de, ds, dd, di = prev[j]
                delete = (de + 1, ds, dd + 1, di)
                ie, is_, id_, ii = curr[j - 1]
                insert = (ie + 1, is_, id_, ii + 1)
                curr.append(min(sub, delete, insert))
        prev = curr
    _, subs, dels, ins = prev[n]
    return subs, dels, ins


def _make_error_rate(
    subs: int,
    dels: int,
    ins: int,
    ref_len: int,
    hyp_len: int,
) -> ErrorRateResult:
    edits = subs + dels + ins
    if ref_len == 0:
        rate = 0.0 if hyp_len == 0 else 1.0
    else:
        rate = edits / ref_len
    return ErrorRateResult(
        rate=rate,
        substitutions=subs,
        deletions=dels,
        insertions=ins,
        reference_length=ref_len,
        hypothesis_length=hyp_len,
    )


def word_error_rate(reference: str, hypothesis: str) -> ErrorRateResult:
    """Compute standard English Word Error Rate: (S + D + I) / N."""
    ref_tokens = normalize_english_words(reference)
    hyp_tokens = normalize_english_words(hypothesis)
    subs, dels, ins = align_edit_ops(ref_tokens, hyp_tokens)
    return _make_error_rate(subs, dels, ins, len(ref_tokens), len(hyp_tokens))


def character_error_rate(reference: str, hypothesis: str) -> ErrorRateResult:
    """Compute standard Chinese character-level Error Rate: (S + D + I) / N."""
    ref_chars = normalize_chinese_chars(reference)
    hyp_chars = normalize_chinese_chars(hypothesis)
    subs, dels, ins = align_edit_ops(ref_chars, hyp_chars)
    return _make_error_rate(subs, dels, ins, len(ref_chars), len(hyp_chars))


def corpus_wer(pairs: Sequence[tuple[str, str]]) -> ErrorRateResult:
    """Compute micro-averaged corpus English WER across (reference, hypothesis) pairs."""
    total_s = total_d = total_i = total_ref = total_hyp = 0
    for reference, hypothesis in pairs:
        res = word_error_rate(reference, hypothesis)
        total_s += res.substitutions
        total_d += res.deletions
        total_i += res.insertions
        total_ref += res.reference_length
        total_hyp += res.hypothesis_length
    return _make_error_rate(total_s, total_d, total_i, total_ref, total_hyp)


def corpus_cer(pairs: Sequence[tuple[str, str]]) -> ErrorRateResult:
    """Compute micro-averaged corpus Chinese CER across (reference, hypothesis) pairs."""
    total_s = total_d = total_i = total_ref = total_hyp = 0
    for reference, hypothesis in pairs:
        res = character_error_rate(reference, hypothesis)
        total_s += res.substitutions
        total_d += res.deletions
        total_i += res.insertions
        total_ref += res.reference_length
        total_hyp += res.hypothesis_length
    return _make_error_rate(total_s, total_d, total_i, total_ref, total_hyp)


class _BenchmarkRecognizer:
    """Lightweight deterministic recognizer for measuring Python runtime overhead."""

    def __init__(self, hyp_text: str = "synthetic benchmark") -> None:
        self._hyp_text = hyp_text
        self.total_bytes = 0

    def start_utt(self) -> None:
        self.total_bytes = 0

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.total_bytes += len(data)

    def end_utt(self) -> None:
        pass

    def hyp(self) -> SimpleNamespace | None:
        return SimpleNamespace(hypstr=self._hyp_text) if self.total_bytes else None


def _max_rss_kib() -> int:
    # On Linux, /proc/self/status VmHWM reports the current process high-water RSS
    # without inheriting a parent process's ru_maxrss across fork+exec.
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        try:
            for line in status_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmHWM:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
        except OSError:
            pass
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux/BSD report KiB.
    if sys.platform == "darwin":
        return usage // 1024
    return int(usage)


def run_synthetic_benchmark(
    durations_seconds: Sequence[int] = (1, 10, 60),
    *,
    chunk_bytes: int = 3200,
) -> dict[str, object]:
    """Benchmark Python WAV/PCM/session runtime overhead on synthetic audio fixtures."""
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be a positive integer")

    pcm_results: list[dict[str, object]] = []
    tracemalloc.start()
    try:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for seconds in durations_seconds:
                if seconds <= 0:
                    raise ValueError("durations_seconds entries must be positive")
                byte_count = seconds * SAMPLE_RATE * SAMPLE_WIDTH
                # Synthetic 16-bit pattern (non-zero deterministic fixture).
                pcm = (b"\x10\x00\xf0\xff" * (byte_count // 4 + 1))[:byte_count]
                wav_path = root / f"synthetic_{seconds}s.wav"
                with wave.open(str(wav_path), "wb") as audio:
                    audio.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(pcm)

                # 1. Whole-WAV transcribe()
                t0 = time.perf_counter()
                transcribe(wav_path, _BenchmarkRecognizer())
                wav_ms = (time.perf_counter() - t0) * 1000.0

                # 2. Raw chunked decode()
                chunks = [pcm[i : i + chunk_bytes] for i in range(0, len(pcm), chunk_bytes)]
                t1 = time.perf_counter()
                decode(chunks, _BenchmarkRecognizer())
                decode_ms = (time.perf_counter() - t1) * 1000.0

                # 3. Bounded DecodeSession (drain periodically to avoid backpressure)
                t2 = time.perf_counter()
                with DecodeSession(
                    _BenchmarkRecognizer(),
                    max_bytes=byte_count,
                    max_buffered_chunks=64,
                ) as session:
                    for chunk in chunks:
                        if not session.feed(chunk):
                            session.drain()
                            session.feed(chunk)
                    session.finish()
                session_ms = (time.perf_counter() - t2) * 1000.0

                mb = byte_count / (1024 * 1024)
                pcm_results.append(
                    {
                        "duration_seconds": seconds,
                        "audio_bytes": byte_count,
                        "transcribe_ms": round(wav_ms, 3),
                        "decode_ms": round(decode_ms, 3),
                        "session_ms": round(session_ms, 3),
                        "decode_throughput_mb_s": round(mb / max(decode_ms / 1000.0, 1e-9), 1),
                        "session_throughput_mb_s": round(mb / max(session_ms / 1000.0, 1e-9), 1),
                    }
                )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    en_validation = corpus_wer(
        [
            ("Go forward ten meters.", "go forward ten meters"),
            ("Cancel dictation and start again", "cancel dictation start again"),
        ]
    )
    zh_validation = corpus_cer(
        [
            ("你好，世界！", "你好世界"),
            ("今天天气很好", "今天天晴很好"),
        ]
    )

    return {
        "synthetic_harness_validation": True,
        "note": (
            "Measures Python runtime overhead on synthetic PCM/WAV fixtures plus "
            "metric-harness self-checks. Real multi-device/noise-level English WER "
            "and Chinese CER numbers require external licensed audio datasets, "
            "physical capture devices, and offline acoustic models."
        ),
        "sample_rate_hz": SAMPLE_RATE,
        "chunk_bytes": chunk_bytes,
        "tracemalloc_peak_kib": round(peak_bytes / 1024.0, 1),
        "process_max_rss_kib": _max_rss_kib(),
        "runtime_benchmarks": pcm_results,
        "metric_self_check": {
            "english_wer": asdict(en_validation),
            "chinese_cer": asdict(zh_validation),
        },
    }


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run synthetic runtime throughput/memory benchmark and WER/CER metric self-check."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args(argv)
    report = run_synthetic_benchmark()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print("Open Local Voice Runtime — Synthetic Benchmark & WER/CER Harness")
    print(f"Peak Python allocation: {report['tracemalloc_peak_kib']} KiB | Process max RSS: {report['process_max_rss_kib']} KiB")
    print()
    print("| Clip (s) | Bytes | transcribe (ms) | decode (ms) | DecodeSession (ms) | decode MB/s |")
    print("| --- | --- | --- | --- | --- | --- |")
    for row in report["runtime_benchmarks"]:  # type: ignore[union-attr]
        print(
            f"| {row['duration_seconds']} | {row['audio_bytes']} | "
            f"{row['transcribe_ms']:.3f} | {row['decode_ms']:.3f} | "
            f"{row['session_ms']:.3f} | {row['decode_throughput_mb_s']} |"
        )
    print()
    en = report["metric_self_check"]["english_wer"]  # type: ignore[index]
    zh = report["metric_self_check"]["chinese_cer"]  # type: ignore[index]
    print(f"Synthetic English WER self-check: {en['rate']:.4f} (S={en['substitutions']}, D={en['deletions']}, I={en['insertions']}, N={en['reference_length']})")
    print(f"Synthetic Chinese CER self-check: {zh['rate']:.4f} (S={zh['substitutions']}, D={zh['deletions']}, I={zh['insertions']}, N={zh['reference_length']})")
    print()
    print(f"Note: {report['note']}")


if __name__ == "__main__":
    main()
