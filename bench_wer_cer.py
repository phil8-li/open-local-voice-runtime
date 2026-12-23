"""Zero-dependency English WER, Chinese CER, mixed MER and runtime benchmarks.

Note: Real multi-device and multi-noise-level English WER / Chinese CER evaluations
require external licensed audio fixtures, physical capture devices, and language-specific
offline acoustic models (the default PocketSphinx package ships US English only).
This module provides the standard metric implementation and a synthetic runtime overhead
benchmark (throughput and memory) that runs offline with Python's standard library.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
from importlib import import_module
import json
import math
from pathlib import Path
import re
import resource
import runpy
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tracemalloc
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Iterator, Sequence
import unicodedata
import wave

from local_voice import DecodeSession, Recognizer, SAMPLE_RATE, SAMPLE_WIDTH, decode, transcribe

if TYPE_CHECKING:
    from local_voice import SegmentRecognizer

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


_MIXED_TOKEN_RE = re.compile(_ENGLISH_TOKEN_RE.pattern + r"|[^\W_]", re.UNICODE)
_ENTITY_TOKEN_RE = re.compile(r"[$¥€£%+-]|[0-9]+(?:[.,][0-9]+)+|" + _MIXED_TOKEN_RE.pattern)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower().replace("’", "'").replace("‘", "'")


def normalize_mixed_tokens(text: str) -> list[str]:
    """One token per Han character or ASCII word/digit run, preserving contractions.

    Fold width, case and curly apostrophes. Ignore punctuation/space; do not
    convert numeral spellings or map between traditional and simplified Chinese.
    Other non-ASCII letters and digits remain visible as individual tokens.
    """
    return _MIXED_TOKEN_RE.findall(_fold(text))


def entity_hits(expected: Sequence[str], hypothesis: str) -> tuple[int, int]:
    """Count exact labeled occurrences, never substring or fuzzy matches.

    The denominator is the number of reference annotations (recall, not
    precision). Currency, signs, percent and decimal/group separators count.
    Each repeated label needs a distinct, non-overlapping occurrence.
    """
    labels = Counter(tuple(_ENTITY_TOKEN_RE.findall(_fold(label))) for label in expected)
    if () in labels:
        raise ValueError("Empty entity label")
    tokens = _ENTITY_TOKEN_RE.findall(_fold(hypothesis))
    hits = 0
    for label, count in labels.items():
        i = 0
        while count and i + len(label) <= len(tokens):
            if tuple(tokens[i:i + len(label)]) == label:
                hits += 1
                count -= 1
                i += len(label)
            else:
                i += 1
    return hits, len(expected)


def align_edit_ops(ref: Sequence[str], hyp: Sequence[str]) -> tuple[int, int, int]:
    """Return (substitutions, deletions, insertions) for minimum Levenshtein distance."""
    # Equal borders can be matched for free. Inside the band, encode the
    # lexicographic cost (edits, substitutions) in one integer: at cell i,j,
    # D-I=i-j and D+I=edits-S, so no further tie-breaker is necessary.
    start, m, n = 0, len(ref), len(hyp)
    while start < min(m, n) and ref[start] == hyp[start]:
        start += 1
    while m > start and n > start and ref[m - 1] == hyp[n - 1]:
        m -= 1
        n -= 1
    m -= start
    n -= start
    if not m or not n:
        return 0, m, n
    unit = max(m, n) + 1
    unreachable = unit * unit
    prev = [unreachable] * (n + 1)
    curr = prev.copy()
    band = max(8, abs(m - n))
    while True:
        for j in range(min(n, band + 1) + 1):
            prev[j] = j * unit if j <= band else unreachable
        for i in range(1, m + 1):
            left, right = max(1, i - band), min(n, i + band)
            curr[left - 1] = i * unit if i <= band else unreachable
            if right < n:
                curr[right + 1] = unreachable
            token = ref[start + i - 1]
            for j in range(left, right + 1):
                if token == hyp[start + j - 1]:
                    curr[j] = prev[j - 1]
                else:
                    curr[j] = unit + min(prev[j - 1] + 1, prev[j], curr[j - 1])
            prev, curr = curr, prev
        edits, substitutions = divmod(prev[n], unit)
        # Paths outside the band require more than `band` insertions/deletions.
        if edits <= band:
            deletions = (edits - substitutions + m - n) // 2
            return substitutions, deletions, edits - substitutions - deletions
        band *= 2  # Includes the entire matrix in the quadratic worst case.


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


def mixed_error_rate(reference: str, hypothesis: str) -> ErrorRateResult:
    """Mixed-language error rate (S + D + I) / N over Han and word tokens."""
    ref = normalize_mixed_tokens(reference)
    hyp = normalize_mixed_tokens(hypothesis)
    return _make_error_rate(*align_edit_ops(ref, hyp), len(ref), len(hyp))


METRICS = {"en": ("wer", word_error_rate), "zh": ("cer", character_error_rate),
           "mixed": ("mer", mixed_error_rate)}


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


def _pcm_chunks(size: int, chunk_bytes: int) -> Iterator[bytes]:
    pattern = bytes.fromhex("1000f0ff")
    block = pattern * (min(size, chunk_bytes) // 4 + 2)
    for offset in range(0, size, chunk_bytes):
        phase = offset % len(pattern)
        yield block[phase:phase + min(chunk_bytes, size - offset)]


def _profile(run: Callable[[], int], expected: int) -> tuple[float, float]:
    start = time.perf_counter()
    processed = run()
    elapsed_ms = (time.perf_counter() - start) * 1000
    tracemalloc.start()
    try:
        measured = run()
        peak_kib = tracemalloc.get_traced_memory()[1] / 1024
    finally:
        tracemalloc.stop()
    if processed != expected or measured != expected:
        raise AssertionError("Incorrect PCM byte count")
    return elapsed_ms, peak_kib


def run_synthetic_benchmark(
    durations_seconds: Sequence[int] = (1, 10, 60),
    *,
    chunk_bytes: int = 3200,
) -> dict[str, object]:
    """Measure runtime and traced memory in separate runs with lazy PCM inputs."""
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be a positive integer")
    pcm_results: list[dict[str, object]] = []
    peak_kib = 0.0
    with TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "synthetic.wav"
        for seconds in durations_seconds:
            if seconds <= 0:
                raise ValueError("durations_seconds entries must be positive")
            byte_count = seconds * SAMPLE_RATE * SAMPLE_WIDTH
            with wave.open(str(wav_path), "wb") as audio:
                audio.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, byte_count // SAMPLE_WIDTH, "NONE", ""))
                for chunk in _pcm_chunks(byte_count, 32768):
                    audio.writeframesraw(chunk)

            def whole_wav() -> int:
                engine = _BenchmarkRecognizer()
                transcribe(wav_path, engine)
                return engine.total_bytes

            def raw_pcm() -> int:
                engine = _BenchmarkRecognizer()
                decode(_pcm_chunks(byte_count, chunk_bytes), engine)
                return engine.total_bytes

            def buffered() -> int:
                engine = _BenchmarkRecognizer()
                with DecodeSession(engine, max_bytes=byte_count) as session:
                    for chunk in _pcm_chunks(byte_count, chunk_bytes):
                        if not session.feed(chunk):
                            session.drain()
                            if not session.feed(chunk):
                                raise AssertionError("Cannot retry after drain")
                    session.finish()
                    if session.bytes_processed != engine.total_bytes:
                        raise AssertionError("Session accounting mismatch")
                return engine.total_bytes

            row = {"duration_seconds": seconds, "audio_bytes": byte_count}
            for name, run in [("transcribe", whole_wav), ("decode", raw_pcm), ("session", buffered)]:
                ms, kib = _profile(run, byte_count)
                peak_kib = max(peak_kib, kib)
                row[name + "_ms"] = round(ms, 3)
                row[name + "_peak_kib"] = round(kib, 1)
                row[name + "_throughput_mb_s"] = round(byte_count / 2**20 / max(ms / 1000, 1e-9), 1)
            pcm_results.append(row)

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

    valid = (en_validation == _make_error_rate(0, 1, 0, 9, 8)
             and zh_validation == _make_error_rate(1, 0, 0, 10, 10))
    if not valid:
        raise AssertionError("Unexpected WER/CER self-check counts")
    return {
        "synthetic_harness_validation": valid,
        "note": (
            "Measures Python runtime overhead on synthetic PCM/WAV fixtures plus "
            "metric-harness self-checks. Real multi-device/noise-level English WER "
            "and Chinese CER numbers require external licensed audio datasets, "
            "physical capture devices, and offline acoustic models."
        ),
        "sample_rate_hz": SAMPLE_RATE,
        "chunk_bytes": chunk_bytes,
        "tracemalloc_peak_kib": round(peak_kib, 1),
        "process_max_rss_kib": _max_rss_kib(),
        "runtime_benchmarks": pcm_results,
        "metric_self_check": {
            "english_wer": asdict(en_validation),
            "chinese_cer": asdict(zh_validation),
        },
    }


BASELINE = "f3bc3ce7e507650ae07c416dfa2cddaecc220c82"


def _timings(run: Callable[[], None], trials: int) -> dict[str, float]:
    samples = []
    for _ in range(trials):
        start = time.perf_counter()
        run()
        samples.append((time.perf_counter() - start) * 1000)
    return {"median_ms": statistics.median(samples), "p95_ms": sorted(samples)[math.ceil(.95 * trials) - 1]}


class _CountingEngine(_BenchmarkRecognizer):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.digest = hashlib.sha256()

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.total_bytes += len(data)
        self.calls += 1
        self.digest.update(data)


def run_stress(baseline: Path | None = None, trials: int = 3) -> dict[str, object]:
    """Compare the checked-out runtime with a trusted checkout or pinned Git tree."""
    if trials < 1:
        raise ValueError("Use at least one trial")
    with TemporaryDirectory() as tmp:
        root = baseline or Path(tmp)
        if baseline is None:
            for filename in ("local_voice.py", "bench_wer_cer.py"):
                (root / filename).write_bytes(subprocess.check_output(
                    ["git", "show", f"{BASELINE}:{filename}"], cwd=Path(__file__).parent))
        old_session = runpy.run_path(str(root / "local_voice.py"))["DecodeSession"]
        old_align = runpy.run_path(str(root / "bench_wer_cer.py"))["align_edit_ops"]
    ref = list(map(str, range(4096)))
    hyp = ref.copy()
    hyp[256::512] = ["changed"] * 8
    expected = hashlib.sha256()
    for block in _pcm_chunks(9_600_000, 65536):
        expected.update(block)
    runs = {}
    for name, align, session_type, frame in [("before", old_align, old_session, {}),
                                             ("after", align_edit_ops, DecodeSession, {"frame_bytes": 640})]:
        def alignment() -> None:
            if align(ref, hyp) != (8, 0, 0):
                raise AssertionError("Incorrect alignment")

        def stream() -> None:
            engine = _CountingEngine()
            with session_type(engine, **frame) as session:
                for i, chunk in enumerate(_pcm_chunks(9_600_000, 32), 1):
                    if not session.feed(chunk):
                        raise AssertionError("Unexpected pressure")
                    if i % 40 == 0:
                        session.drain()
                session.finish()
            if (session.bytes_processed != 9_600_000 or engine.total_bytes != 9_600_000
                    or engine.digest.digest() != expected.digest() or engine.calls != calls):
                raise AssertionError("Incorrect byte stream or decoder call count")

        for _ in range(3):
            align(ref[:512], hyp[:512])
        calls = 15000 if frame else 300000
        align_time = _timings(alignment, trials)
        pcm_time = _timings(stream, trials)
        runs[name] = {"alignment": align_time, "pcm": pcm_time, "decoder_calls": calls,
                      "tokens_per_second": round(4096000 / align_time["median_ms"]),
                      "pcm_mib_per_second": 9_600_000 / 2**20 * 1000 / pcm_time["median_ms"]}
    before, after = runs["before"], runs["after"]
    return {"baseline": str(baseline or BASELINE), "trials": trials, "tokens": len(ref),
            "pcm_bytes": 9_600_000, **runs,
            "alignment_speedup": before["alignment"]["median_ms"] / after["alignment"]["median_ms"],
            "pcm_speedup": before["pcm"]["median_ms"] / after["pcm"]["median_ms"],
            "decoder_call_reduction": before["decoder_calls"] / after["decoder_calls"],
            "process_max_rss_kib": _max_rss_kib()}


class _MeasuredRecognizer:
    """Collect actual validated WAV duration without a second metadata scan."""

    def __init__(self, engine: Recognizer):
        self.start_utt = engine.start_utt
        self.end_utt = engine.end_utt
        self.hyp = engine.hyp
        self._process = engine.process_raw
        self.samples = 0

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.samples += len(data) // SAMPLE_WIDTH
        self._process(data, no_search, full_utt)


def run_manifest(path: Path, factory: Callable[[str, str], Recognizer | SegmentRecognizer] | None = None,
                 *, long_audio: bool = False) -> dict[str, object]:
    """Score complete recordings only. Long mode requires a segment recognizer.

    Unlike the streaming runtime, whole-file edit distance retains text; use
    bench_long_audio.py for per-utterance measurements on multi-hour fixtures.
    """
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a non-empty manifest array")
    fields = ("language", "device", "noise", "model")
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in (*fields, "wav")) or not isinstance(row.get("reference"), str):
            raise ValueError("Each fixture needs language, device, noise, model, wav and reference strings")
        if row["language"] not in METRICS:
            raise ValueError("Supported languages: en, zh, mixed")
        if factory is None and (row["language"] != "en" or row["model"] != "pocketsphinx-en-us"):
            raise ValueError("Supply --recognizer module:factory for Mandarin or non-default models")
    groups = {}
    for row in rows:
        key = tuple(row[k] for k in fields)
        start = time.perf_counter()
        wav = path.parent / row["wav"]
        if long_audio:
            from local_voice import transcribe_long_audio
            recognizer = factory(row["language"], row["model"]) if factory is not None else None
            if factory is not None and not callable(getattr(recognizer, 'recognize', None)):
                raise ValueError('--long requires a segment recognizer')
            outcome = transcribe_long_audio(wav, recognizer)
            if outcome.state != 'completed' or outcome.gaps:
                raise ValueError('Incomplete recognition; refusing to score a partial transcript')
            samples = outcome.confirmed_range.end_sample
            hypothesis = outcome.text
        else:
            if factory is None:
                from pocketsphinx import Decoder
                recognizer = Decoder(samprate=SAMPLE_RATE)
            else:
                recognizer = factory(row["language"], row["model"])
            engine = _MeasuredRecognizer(recognizer)
            hypothesis = transcribe(wav, engine)
            samples = engine.samples
        elapsed = time.perf_counter() - start
        _, metric = METRICS[row["language"]]
        score = metric(row["reference"], hypothesis)
        totals = groups.setdefault(key, {"clips": 0, "samples": 0, "seconds": 0.0, "counts": [0] * 5})
        totals["clips"] += 1
        totals["samples"] += samples
        totals["seconds"] += elapsed
        for i, value in enumerate((score.substitutions, score.deletions, score.insertions,
                                   score.reference_length, score.hypothesis_length)):
            totals["counts"][i] += value
    results = []
    for key, group in groups.items():
        duration = group["samples"] / SAMPLE_RATE
        results.append({**dict(zip(fields, key)), "clips": group["clips"], "audio_seconds": duration,
                        "real_time_factor": group["seconds"] / duration,
                        "metric": METRICS[key[0]][0],
                        **asdict(_make_error_rate(*group["counts"]))})
    return {"groups": results, "process_max_rss_kib": _max_rss_kib()}


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run synthetic runtime throughput/memory benchmark and WER/CER metric self-check."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stress", action="store_true", help="Compare alignment and PCM to a pinned baseline")
    mode.add_argument("--manifest", type=Path, help="Local licensed JSON fixture list")
    parser.add_argument("--baseline", type=Path, help="Trusted baseline checkout for --stress")
    parser.add_argument("--trials", type=int, default=3, help="Number of stress trials")
    parser.add_argument("--recognizer", help="Trusted local module:factory(language, model) for --manifest")
    parser.add_argument('--long', action='store_true', help='Segment --manifest WAVs instead of one-shot decoding')
    args = parser.parse_args(argv)
    if args.long and not args.manifest:
        parser.error('--long requires --manifest')
    if args.recognizer and not args.manifest:
        parser.error("--recognizer requires --manifest")
    if args.baseline and not args.stress:
        parser.error("--baseline requires --stress")
    try:
        if args.manifest:
            factory = None
            if args.recognizer:
                module, name = args.recognizer.split(":", 1)
                factory = getattr(import_module(module), name)
                if not callable(factory):
                    parser.error("Expected callable module:factory")
            report = run_manifest(args.manifest, factory, long_audio=args.long)
        else:
            report = run_synthetic_benchmark()
            if args.stress:
                report["stress"] = run_stress(args.baseline, args.trials)
    except (ImportError, AttributeError, ValueError, OSError) as error:
        parser.error(str(error))
    if args.json or args.manifest or args.stress:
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
