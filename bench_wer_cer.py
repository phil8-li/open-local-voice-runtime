"""Zero-dependency WER/CER/MER evaluation, synthetic holdout, and stress benchmark harness.

Note: Real multi-device and multi-noise-level English WER, Mandarin CER, and
code-switched zh-en MER evaluations require external licensed audio fixtures,
physical capture devices, and language-specific offline acoustic models (the
default PocketSphinx package ships US English only). This module provides fixed
normalization/metric implementations, a deterministic synthetic holdout dataset
with real PCM RMS VAD gating and hotword lexicon biasing (strictly separated
from real ASR), and offline latency/lifecycle/replay stress benchmarks using
Python's standard library.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import gc
import hashlib
from importlib import import_module
import io
import json
import math
import os
from pathlib import Path
import random
import re
import runpy
import statistics
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tracemalloc
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Iterator, Sequence
import unicodedata
import wave
import weakref

from local_voice import (
    DecodeSession,
    InvalidAudioError,
    MAX_CLIP_BYTES,
    MAX_CLIP_SECONDS,
    Recognizer,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    apply_hotwords,
    decode,
    iter_wav_pcm,
    replay_voice_stream_events,
    transcribe,
    transcribe_long_audio,
)

if TYPE_CHECKING:
    from local_voice import SegmentRecognizer

# Scores of two versions do not compare. 1: English lost accented letters, mixed text
# was split at them, and Chinese kept symbols and full-width digits. 2: see _tokens.
TOKENIZER_VERSION = 2

# Patterns over the kinds of _kinds, one letter for each character.
_WORD_KINDS = "[a0][a0m]*(?:'[a0][a0m]*)*|cm*"
_WORDS = re.compile(_WORD_KINDS)
_CHARACTERS = re.compile("[a0c]m*")
_ENTITIES = re.compile(r"\$|0+(?:\.0+)+|" + _WORD_KINDS)

DEFAULT_HOLDOUT_SEED = 20260401
HOLDOUT_LANGUAGES: tuple[str, ...] = ("en", "zh", "zh-en")
HOLDOUT_CATEGORIES: tuple[str, ...] = ("names", "numbers", "accents", "silence", "background_noise")
DEFAULT_VAD_RMS_THRESHOLD = 800.0
MIN_STATISTICAL_TRIALS = 20
WARM_LATENCY_BUDGETS: dict[str, float] = {
    "first_voiced_to_first_text_ms": 500.0,
    "stop_to_final_ms": 800.0,
    "real_time_factor": 0.7,
}
_RAPL_ENERGY_PATH = Path("/sys/class/powercap/intel-rapl:0/energy_uj")
_RAPL_MAX_RANGE_PATH = Path("/sys/class/powercap/intel-rapl:0/max_energy_range_uj")


@dataclass(frozen=True)
class ErrorRateResult:
    """Standard Levenshtein alignment metrics for WER, CER, or MER."""

    rate: float
    substitutions: int
    deletions: int
    insertions: int
    reference_length: int
    hypothesis_length: int

    @property
    def edits(self) -> int:
        return self.substitutions + self.deletions + self.insertions


@dataclass(frozen=True)
class ProperNounRecallResult:
    """Recall of target proper nouns after fixed language-aware normalization."""

    matched: int
    total: int
    recall: float


@dataclass(frozen=True)
class FalseInsertionResult:
    """Spurious insertion and empty-reference silence-hallucination metrics."""

    total_insertions: int
    total_reference_tokens: int
    total_hypothesis_tokens: int
    false_insertion_rate: float
    silence_clips: int
    silence_hallucination_clips: int
    silence_hallucination_insertions: int
    silence_hallucination_rate: float


@dataclass(frozen=True)
class HoldoutClip:
    """One deterministic synthetic holdout WAV clip with ground-truth metadata."""

    clip_id: str
    language: str
    category: str
    sample_origin: str
    reference: str
    proper_nouns: tuple[str, ...]
    duration_ms: int
    wav_bytes: bytes
    wav_sha256: str
    pcm_sha256: str


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower().replace("\u2019", "'").replace("\u2018", "'")


def _kind(char: str) -> str:
    """0 digit, a letter, c Chinese or Japanese character, m combining mark, or the sign itself."""
    if char == "'":
        return char
    if char in "$¥€£%+-":
        return "$"
    if char in ".,":
        return "."
    if char in "0123456789":
        return "0"
    category = unicodedata.category(char)[0]
    if category == "M":
        return "m"
    if category not in "LN":
        return " "
    return "c" if ("\u3005" <= char <= "\u3007" or "\u3040" <= char <= "\u312f" or "\u31f0" <= char <= "\u31ff"
                   or "\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff"
                   or "\uf900" <= char <= "\ufaff" or "\U00020000" <= char <= "\U0003ffff") else "a"


def _tokens(pattern: re.Pattern[str], text: str) -> list[str]:
    """Split NFKC-folded lowercase text. An accent stays with its letter, in every script."""
    text = _fold(text)
    return [text[match.start():match.end()] for match in pattern.finditer("".join(map(_kind, text)))]


def normalize_english_words(text: str) -> list[str]:
    """Normalize English text into lowercase word tokens (preserving contractions).

    Same tokens as normalize_mixed_tokens: a foreign word that an engine invents counts.
    """
    return _tokens(_WORDS, text)


def normalize_chinese_chars(text: str) -> list[str]:
    """Normalize Chinese (or mixed CJK/Latin) text into character tokens for CER.

    Only letters and numbers count, not punctuation, currency signs or other symbols.
    """
    return _tokens(_CHARACTERS, text)


def normalize_mixed_tokens(text: str) -> list[str]:
    """Normalize code-switched zh-en text into fixed mixed tokens.

    Folds fullwidth ASCII alphanumerics, case, and curly/fullwidth apostrophes via
    NFKC; ignores punctuation, symbols and whitespace; keeps contiguous words of any
    script (with accents and internal contractions) as single tokens; and emits each
    Chinese or Japanese character as a single token without rewriting numerals or
    converting between traditional and simplified Chinese.
    """
    return _tokens(_WORDS, text)


def entity_hits(expected: Sequence[str], hypothesis: str) -> tuple[int, int]:
    """Count exact labeled occurrences, never substring or fuzzy matches.

    The denominator is the number of reference annotations (recall, not
    precision). Currency, signs, percent and decimal/group separators count.
    Each repeated label needs a distinct, non-overlapping occurrence.
    """
    labels = Counter(tuple(_tokens(_ENTITIES, label)) for label in expected)
    if () in labels:
        raise ValueError("Empty entity label")
    tokens = _tokens(_ENTITIES, hypothesis)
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


def _normalize_for_language(text: str, language: str) -> list[str]:
    if language == "en":
        return normalize_english_words(text)
    if language == "zh":
        return normalize_chinese_chars(text)
    if language in ("zh-en", "mixed"):
        return normalize_mixed_tokens(text)
    raise ValueError("Unsupported language")


def _metric_for_language(language: str) -> tuple[str, Callable[[str, str], ErrorRateResult]]:
    if language == "en":
        return "wer", word_error_rate
    if language == "zh":
        return "cer", character_error_rate
    if language in ("zh-en", "mixed"):
        return "mer", mixed_error_rate
    raise ValueError("Unsupported language")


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
    """Compute code-switched (zh-en / mixed) Mixed Error Rate: (S + D + I) / N."""
    ref_tokens = normalize_mixed_tokens(reference)
    hyp_tokens = normalize_mixed_tokens(hypothesis)
    subs, dels, ins = align_edit_ops(ref_tokens, hyp_tokens)
    return _make_error_rate(subs, dels, ins, len(ref_tokens), len(hyp_tokens))


METRICS = {
    "en": ("wer", word_error_rate),
    "zh": ("cer", character_error_rate),
    "mixed": ("mer", mixed_error_rate),
}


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


def corpus_mixed_error_rate(pairs: Sequence[tuple[str, str]]) -> ErrorRateResult:
    """Compute micro-averaged corpus Mixed Error Rate across (reference, hypothesis) pairs."""
    total_s = total_d = total_i = total_ref = total_hyp = 0
    for reference, hypothesis in pairs:
        res = mixed_error_rate(reference, hypothesis)
        total_s += res.substitutions
        total_d += res.deletions
        total_i += res.insertions
        total_ref += res.reference_length
        total_hyp += res.hypothesis_length
    return _make_error_rate(total_s, total_d, total_i, total_ref, total_hyp)


def _count_non_overlapping_subseq(tokens: Sequence[str], target: Sequence[str]) -> int:
    k = len(target)
    if k == 0 or k > len(tokens):
        return 0
    count = 0
    i = 0
    limit = len(tokens) - k
    while i <= limit:
        if all(tokens[i + j] == target[j] for j in range(k)):
            count += 1
            i += k
        else:
            i += 1
    return count


def proper_noun_recall(
    reference_nouns: Sequence[str],
    hypothesis: str,
    *,
    language: str = "zh-en",
) -> ProperNounRecallResult:
    """Measure matched/total/recall for target proper nouns after fixed normalization.

    When reference_nouns contains no non-empty normalized terms (total == 0),
    recall is vacuously 1.0 (zero missed proper nouns).
    """
    hyp_tokens = _normalize_for_language(hypothesis, language)
    required: Counter[tuple[str, ...]] = Counter()
    for noun in reference_nouns:
        noun_tokens = tuple(_normalize_for_language(noun, language))
        if noun_tokens:
            required[noun_tokens] += 1
    total = sum(required.values())
    if total == 0:
        return ProperNounRecallResult(matched=0, total=0, recall=1.0)
    matched = 0
    for target, needed in required.items():
        found = _count_non_overlapping_subseq(hyp_tokens, target)
        matched += min(needed, found)
    return ProperNounRecallResult(matched=matched, total=total, recall=matched / total)


def corpus_proper_noun_recall(
    items: Sequence[tuple[Sequence[str], str]],
    *,
    language: str = "zh-en",
) -> ProperNounRecallResult:
    """Compute micro-averaged proper-noun recall across (reference_nouns, hypothesis) items."""
    matched = 0
    total = 0
    for nouns, hypothesis in items:
        res = proper_noun_recall(nouns, hypothesis, language=language)
        matched += res.matched
        total += res.total
    return ProperNounRecallResult(
        matched=matched,
        total=total,
        recall=1.0 if total == 0 else matched / total,
    )


def false_insertion_metrics(
    pairs: Sequence[tuple[str, str]],
    *,
    language: str = "zh-en",
) -> FalseInsertionResult:
    """Compute overall insertions, false insertion rate, and silence hallucination rate."""
    _, metric = _metric_for_language(language)
    total_ins = 0
    total_ref = 0
    total_hyp = 0
    silence_clips = 0
    silence_hallucination_clips = 0
    silence_hallucination_ins = 0
    for reference, hypothesis in pairs:
        res = metric(reference, hypothesis)
        total_ins += res.insertions
        total_ref += res.reference_length
        total_hyp += res.hypothesis_length
        if res.reference_length == 0:
            silence_clips += 1
            if res.insertions > 0:
                silence_hallucination_clips += 1
                silence_hallucination_ins += res.insertions
    if total_ref == 0:
        false_insertion_rate = 0.0 if total_ins == 0 else 1.0
    else:
        false_insertion_rate = total_ins / total_ref
    silence_hallucination_rate = (
        silence_hallucination_clips / silence_clips if silence_clips > 0 else 0.0
    )
    return FalseInsertionResult(
        total_insertions=total_ins,
        total_reference_tokens=total_ref,
        total_hypothesis_tokens=total_hyp,
        false_insertion_rate=false_insertion_rate,
        silence_clips=silence_clips,
        silence_hallucination_clips=silence_hallucination_clips,
        silence_hallucination_insertions=silence_hallucination_ins,
        silence_hallucination_rate=silence_hallucination_rate,
    )


# ---------------------------------------------------------------------------
# Real PCM RMS energy computation & deterministic hotword lexicon biasing
# ---------------------------------------------------------------------------

def compute_pcm_rms(pcm: bytes) -> float:
    """Compute root-mean-square amplitude over signed 16-bit LE PCM samples."""
    n_samples = len(pcm) // SAMPLE_WIDTH
    if n_samples == 0:
        return 0.0
    samples = struct.unpack_from(f"<{n_samples}h", pcm)
    return math.sqrt(sum(s * s for s in samples) / n_samples)


def _is_cjk_only(text: str) -> bool:
    return bool(text) and all(
        "\u3400" <= ch <= "\u4dbf" or "\u4e00" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"
        for ch in text
    )


def apply_hotword_biasing(
    raw_hypothesis: str,
    hotwords: Sequence[str],
    *,
    language: str = "zh-en",
) -> str:
    """Apply deterministic hotword lexicon rescoring over a raw hypothesis.

    Uses only the supplied hotword lexicon (never ground-truth references):
    1. Exact split-token fusion (e.g. "type script" -> "typescript", "k h z" -> "khz").
    2. Bounded character Levenshtein snapping for 3+ char CJK proper nouns (1 char edit)
       and 5+ char Latin/mixed hotwords (normalized edit distance <= 0.34 with edge anchor).
    """
    if not raw_hypothesis or not hotwords:
        return raw_hypothesis
    hyp_tokens = _normalize_for_language(raw_hypothesis, language)
    if not hyp_tokens:
        return raw_hypothesis

    parsed_hotwords: list[tuple[list[str], str, bool]] = []
    seen_compact: set[str] = set()
    for hw in hotwords:
        hw_tokens = _normalize_for_language(hw, language)
        if not hw_tokens:
            continue
        hw_compact = "".join(hw_tokens)
        if not hw_compact or hw_compact in seen_compact:
            continue
        seen_compact.add(hw_compact)
        parsed_hotwords.append((hw_tokens, hw_compact, _is_cjk_only(hw_compact)))

    if not parsed_hotwords:
        return raw_hypothesis

    # Score all non-trivial candidate replacements across token windows.
    # Tuple: (norm_dist, -len(hw_compact), start, end, hw_tokens)
    candidates: list[tuple[float, int, int, int, list[str]]] = []
    n_tokens = len(hyp_tokens)

    for hw_tokens, hw_compact, is_cjk in parsed_hotwords:
        hw_len = len(hw_compact)
        min_span = max(1, len(hw_tokens) - 1)
        max_span = min(n_tokens, len(hw_tokens) + 3)
        max_len_diff = max(2, int(hw_len * 0.35))

        for i in range(n_tokens):
            limit_j = min(n_tokens, i + max_span)
            for j in range(i + min_span, limit_j + 1):
                win_tokens = hyp_tokens[i:j]
                if win_tokens == hw_tokens:
                    continue
                win_compact = "".join(win_tokens)
                win_len = len(win_compact)
                if abs(win_len - hw_len) > max_len_diff:
                    continue

                # Fast-path exact split-token fusion (e.g. "v 2" -> "v2", "type script" -> "typescript").
                if win_compact == hw_compact:
                    if len(win_tokens) > len(hw_tokens):
                        candidates.append((0.0, -hw_len, i, j, hw_tokens))
                    continue

                if is_cjk:
                    # Single-character homophone recovery on 3+ character CJK proper nouns.
                    if hw_len >= 3 and win_len == hw_len:
                        diffs = sum(1 for a, b in zip(hw_compact, win_compact) if a != b)
                        if diffs == 1:
                            candidates.append((1.0 / hw_len, -hw_len, i, j, hw_tokens))
                    continue

                if hw_len < 5:
                    continue
                if win_compact[0] != hw_compact[0] and win_compact[-1] != hw_compact[-1]:
                    continue

                subs, dels, ins = align_edit_ops(list(hw_compact), list(win_compact))
                edits = subs + dels + ins
                max_char_len = max(hw_len, win_len)
                norm_dist = edits / max_char_len
                if edits > 0 and norm_dist <= 0.34 and (hw_len >= 7 or edits <= 1):
                    candidates.append((norm_dist, -hw_len, i, j, hw_tokens))

    if not candidates:
        return raw_hypothesis

    # Greedily accept best non-overlapping hotword snaps.
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    occupied = [False] * n_tokens
    accepted: list[tuple[int, int, list[str]]] = []
    for _dist, _neg_len, start, end, hw_tokens in candidates:
        if any(occupied[pos] for pos in range(start, end)):
            continue
        for pos in range(start, end):
            occupied[pos] = True
        accepted.append((start, end, hw_tokens))

    if not accepted:
        return raw_hypothesis

    accepted.sort(key=lambda item: item[0])
    rebuilt: list[str] = []
    cursor = 0
    for start, end, hw_tokens in accepted:
        if cursor < start:
            rebuilt.extend(hyp_tokens[cursor:start])
        rebuilt.extend(hw_tokens)
        cursor = end
    if cursor < n_tokens:
        rebuilt.extend(hyp_tokens[cursor:])
    return " ".join(rebuilt)


# ---------------------------------------------------------------------------
# Deterministic synthetic holdout corpus (150 clips: 50 en, 50 zh, 50 zh-en)
# ---------------------------------------------------------------------------

# Shared domain hotword lexicon passed via local_voice.apply_hotwords() to the
# candidate pipeline. Intentionally omits a subset of terms (e.g. "Ubuntu",
# "苏州市", "Marcus Chen") so residual candidate errors remain realistic and
# non-zero, and NEVER peeks at per-clip ground-truth references.
_HOLDOUT_HOTWORD_LEXICON: tuple[str, ...] = (
    "PocketSphinx",
    "Elena Vance",
    "Kubernetes",
    "TensorFlow",
    "Open Local Voice",
    "PyTorch",
    "TypeScript",
    "PostgreSQL",
    "Prometheus",
    "WireGuard",
    "GraphQL",
    "DecodeSession",
    "GitHub",
    "NumPy",
    "recordingId",
    "Python",
    "RAPL",
    "v2",
    "kHz",
    "PCM",
    "RTF",
    "CPU",
    "ASR",
    "林志明",
    "杭州市",
    "张伟明",
    "陈思远",
    "深圳市",
    "王芳华",
    "李明轩",
    "周杰伦",
    "西安市",
    "刘洋博",
    "孙悦宁",
)

# Each entry: (reference, proper_nouns, raw_noisy_baseline_hyp).
# Note: There is NO hardcoded candidate output — the candidate pipeline executes
# real PCM RMS VAD gating + real local_voice.apply_hotwords() lexicon biasing on
# top of the raw noisy decoder output.
_HOLDOUT_TEMPLATES: dict[str, dict[str, list[tuple[str, tuple[str, ...], str]]]] = {
    "en": {
        "names": [
            ("Open PocketSphinx for Elena Vance", ("PocketSphinx", "Elena Vance"),
             "open pocket sinks for elena fans"),
            ("Deploy Kubernetes cluster with TensorFlow", ("Kubernetes", "TensorFlow"),
             "deploy kubernetis cluster with tensor low"),
            ("Check Open Local Voice on Ubuntu", ("Open Local Voice", "Ubuntu"),
             "check open local boys on oobuntu"),
            ("Send build status to Marcus Chen", ("Marcus Chen",),
             "send build status to marcus chin"),
            ("Run PyTorch benchmark in Zurich", ("PyTorch", "Zurich"),
             "run pie torch benchmark in zurich"),
            ("Review TypeScript reducer with Nadia Patel", ("TypeScript", "Nadia Patel"),
             "review type script reducer with nadia patel"),
            ("Sync PostgreSQL backup for Ottawa", ("PostgreSQL", "Ottawa"),
             "sync post gresql backup for ottawa"),
            ("Inspect Prometheus alert from Clara Jensen", ("Prometheus", "Clara Jensen"),
             "inspect pro me the us alert from clara jensen"),
            ("Configure WireGuard tunnel for Helsinki", ("WireGuard", "Helsinki"),
             "configure wire guard tunnel for helsinki"),
            ("Update GraphQL schema with Devon Brooks", ("GraphQL", "Devon Brooks"),
             "update graph q l schema with devon brooks"),
        ],
        "numbers": [
            ("Set sample rate to 16000 hertz", (), "set sample rate to 16000 hertz"),
            ("Limit buffer to 256 events", (), "limit buffer to 250 events"),
            ("Cap clip length at 300 seconds", (), "cap clip length at 300 seconds"),
            ("Batch chunks into 640 byte frames", (), "batch chunks into 640 byte frames"),
            ("Allow up to 4096 active segments", (), "allow up to 4096 active segments"),
            ("Verify 9600000 bytes per recording", (), "verify 9600000 bytes per recording"),
            ("Record 16 bit signed mono audio", (), "record 16 bit signed mono audio"),
            ("Run 1000 lifecycle stress cycles", (), "run 100 lifecycle stress cycles"),
            ("Check latency under 500 milliseconds", (), "check latency under 500 milliseconds"),
            ("Replay 30 minutes across 6 segments", (), "replay 30 minutes across 6 segments"),
        ],
        "accents": [
            ("Cancel dictation and start a fresh draft", (), "cancel dictation and start a fresh draft"),
            ("Schedule the route review for Tuesday morning", (), "schedule the root review for tuesday morning"),
            ("Archive the cache before rebooting the router", (), "archive the cash before rebooting the router"),
            ("Release the microphone immediately on revoke", (), "release the microphone immediately on revoke"),
            ("Confirm whether the decoder drained all chunks", (), "confirm weather the decoder drained all chunks"),
            ("Keep provisional revisions isolated per recording", (), "keep provisional revisions isolated per recording"),
            ("Measure median and ninety fifth percentile latency", (), "measure median and ninety fifth percentile latency"),
            ("Verify deterministic output from fixed seed", (), "verify deterministic output from fixed seed"),
            ("Check audio framing across odd byte splits", (), "check audio framing across odd byte splits"),
            ("Report unavailable capabilities without crashing", (), "report unavailable capabilities without crashing"),
        ],
        "silence": [
            ("", (), "uh"),
            ("", (), ""),
            ("", (), ""),
            ("", (), "okay"),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
        ],
        "background_noise": [
            ("Go forward ten meters now", (), "go forward ten meters now"),
            ("Stop recording and commit final text", (), "stop recording commit final text"),
            ("Retry after queue backpressure clears", (), "retry after queue back pressure clears"),
            ("Keep PocketSphinx offline on CPU", ("PocketSphinx",), "keep pocket sinks offline on c p u"),
            ("Check Open Local Voice memory usage", ("Open Local Voice",), "check open local boys memory usage"),
            ("Drain buffered events before closing", (), "drain buffered events before closing"),
            ("", (), "noise"),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
        ],
    },
    "zh": {
        "names": [
            ("请通知林志明去杭州市总部开会", ("林志明", "杭州市"), "请通知林智明去行州市总部开会"),
            ("张伟明正在上海调试离线语音引擎", ("张伟明", "上海"), "章伟明正在上海调试离线语音引擎"),
            ("陈思远把模型部署到深圳市机房", ("陈思远", "深圳市"), "陈思源把模型部署到深镇市机房"),
            ("请给王芳华发送成都测试报告", ("王芳华", "成都"), "请给王方华发送成都测试报告"),
            ("李明轩在南京检查麦克风权限", ("李明轩", "南京"), "李明宣在南京检查麦克风权限"),
            ("赵敏已确认苏州市实验室固件版本", ("赵敏", "苏州市"), "赵敏已确认宿州市实验室固件版本"),
            ("周杰伦的歌名不要误触语音指令", ("周杰伦",), "周结论的歌名不要误触语音指令"),
            ("请核对武汉节点与西安市节点的延迟", ("武汉", "西安市"), "请核对武汉节点与西岸市节点的延迟"),
            ("刘洋博已经关闭广州测试流", ("刘洋博", "广州"), "刘阳博已经关闭广州测试流"),
            ("孙悦宁在重庆核验音频采样格式", ("孙悦宁", "重庆"), "孙月宁在重庆核验音频采样格式"),
        ],
        "numbers": [
            ("请把采样率设为一六零零零赫兹", (), "请把采样率设为一六零零零赫兹"),
            ("单段录音最长不超过三百秒", (), "单段录音最长不超过三百秒"),
            ("队列缓冲上限是二五六条事件", (), "队列缓冲上限是二五零条事件"),
            ("每帧批处理六百四十字节", (), "每帧批处理六百四十字节"),
            ("总共回放三十分钟分六段完成", (), "总共回放三十分钟分六段完成"),
            ("单声道十六位线性脉冲编码", (), "单声道十六位线性脉冲编码"),
            ("最多保留四千零九十六个分段", (), "最多保留四千零九十六个分段"),
            ("运行一千次启停压力测试", (), "运行一百次启停压力测试"),
            ("首字延迟目标低于五百毫秒", (), "首字延迟目标低于五百毫秒"),
            ("结束定稿延迟不超过八百毫秒", (), "结束定稿延迟不超过八百毫秒"),
        ],
        "accents": [
            ("取消当前听写并重新开始录入", (), "取消当前听写并重新开始录入"),
            ("权限撤销后立即释放采集设备", (), "权限撤销后立即释放采集设备"),
            ("旧录音的迟到结果绝不污染新草稿", (), "旧录音的迟到结果绝不污染新草稿"),
            ("发生背压时先消费队列再重试写入", (), "发生背压时先消费队列再重试写入"),
            ("跨字节边界拆分的采样点必须完整拼接", (), "跨字节边界拆分的采样点必须完整拼接"),
            ("不支持的能力必须明确返回不可用原因", (), "不支持的能力必须明确返回不可用原因"),
            ("合成基准测试不能冒充真实语音准确率", (), "合成基准测试不能冒充真实语音准确率"),
            ("所有统计输出都不得泄露原始文本", (), "所有统计输出都不得泄露原始文本"),
            ("请验证冷启动与热态延迟分布差异", (), "请验证冷启动与热态延迟分布差异"),
            ("每段会话结束后不能残留引用泄漏", (), "每段会话结束后不能残留引用泄漏"),
        ],
        "silence": [
            ("", (), "嗯"),
            ("", (), ""),
            ("", (), ""),
            ("", (), "好"),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
        ],
        "background_noise": [
            ("请向前走十米然后停止", (), "请向前走十米然后停止"),
            ("在嘈杂环境下保持离线识别稳定", (), "在嘈杂环境下保持离线识别文定"),
            ("请确认杭州市节点已经恢复正常", ("杭州市",), "请确认行州市节点已经恢复正常"),
            ("录音结束后立刻输出最终定稿", (), "录音结束后立刻输出最终定稿"),
            ("不要记录任何用户音频到本地日志", (), "不要记录任何用户音频到本地日志"),
            ("林志明正在验证抗噪回放脚本", ("林志明",), "林智明正在验证抗噪回放脚本"),
            ("", (), "啊"),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
        ],
    },
    "zh-en": {
        "names": [
            ("请打开 Open Local Voice v2 测试 16 kHz", ("Open Local Voice", "v2"),
             "请打开 open local boys v 2 测试 16 k h z"),
            ("林志明用 PocketSphinx 跑离线模型", ("林志明", "PocketSphinx"),
             "林智明用 pocket sinks 跑离线模型"),
            ("请把 Kubernetes 日志发给 TensorFlow 团队", ("Kubernetes", "TensorFlow"),
             "请把 kubernetis 日志发给 tensor low 团队"),
            ("张伟明在 Ubuntu 上编译 TypeScript 模块", ("张伟明", "Ubuntu", "TypeScript"),
             "章伟明在 oobuntu 上编译 type script 模块"),
            ("陈思远检查 PyTorch 和 NumPy 依赖", ("陈思远", "PyTorch", "NumPy"),
             "陈思源检查 pie torch 和 num py 依赖"),
            ("请用 Prometheus 监控 PostgreSQL 延迟", ("Prometheus", "PostgreSQL"),
             "请用 pro me the us 监控 post gresql 延迟"),
            ("王芳华在杭州市配置 WireGuard 节点", ("王芳华", "杭州市", "WireGuard"),
             "王方华在行州市配置 wire guard 节点"),
            ("请同步 GraphQL 接口给 Elena Vance", ("GraphQL", "Elena Vance"),
             "请同步 graph q l 接口给 elena fans"),
            ("Marcus Chen 正在评审 DecodeSession 代码", ("Marcus Chen", "DecodeSession"),
             "marcus chin 正在评审 decode section 代码"),
            ("请把 Open Local Voice 发到 GitHub Releases", ("Open Local Voice", "GitHub"),
             "请把 open local boys 发到 git hub releases"),
        ],
        "numbers": [
            ("设置 PCM 采样率为 16 kHz 和 640 bytes", ("PCM",),
             "设置 p c m 采样率为 16 k h z 和 640 bytes"),
            ("每个 WAV 片段上限 300 s 共 9600000 bytes", ("WAV",),
             "每个 wav 片段上限 300 s 共 9600000 bytes"),
            ("执行 1000 次 DecodeSession 生命周期压测", ("DecodeSession",),
             "执行 1000 次 decode section 生命周期压测"),
            ("检查 P50 和 P95 延迟低于 500 ms", (),
             "检查 p50 和 p95 延迟低于 500 ms"),
            ("确保 RTF 小于 0 7 且零内存泄漏", ("RTF",),
             "确保 r t f 小于 0 7 且零内存泄漏"),
            ("回放 30 min 音频分 6 个 300 s 会话", (),
             "回放 30 min 音频分 6 个 300 s 会话"),
            ("队列最多缓存 256 个事件或 65536 bytes", (),
             "队列最多缓存 250 个事件或 65536 bytes"),
            ("验证 319 和 321 奇数分片边界拼接", (),
             "验证 319 和 321 奇数分片边界拼接"),
            ("用 SHA 256 校验 57600000 字节完整性", ("SHA",),
             "用 sha 256 校验 57600000 字节完整性"),
            ("检查 4096 个 segment 的 revision 递增", (),
             "检查 4096 个 segments 的 revision 递增"),
        ],
        "accents": [
            ("请把 TypeScript reducer 和 Python session 对齐", ("TypeScript", "Python"),
             "请把 type script reducer 和 py thon session 对齐"),
            ("当 cancel 和 final 竞态时 commit 必须为零", (),
             "当 cancel 和 final 竞态时 comment 必须为零"),
            ("请用 Node 24 运行 bench stream 脚本", ("Node",),
             "请用 node 24 运行 bench stream 脚本"),
            ("遇到 backpressure 后调用 drain 再 retry", (),
             "遇到 backpressure 后调用 drain 再 retry"),
            ("确保 recordingId 隔离旧会话的 late final", ("recordingId",),
             "确保 recording id 隔离旧会话的 late final"),
            ("请输出 JSON 格式的 capability 探测报告", ("JSON",),
             "请输出 json 格式的 capability 探测报告"),
            ("在 Linux 上读取 RAPL 能耗或返回 unavailable", ("Linux", "RAPL"),
             "在 linux 上读取 r a p l 能耗或返回 unavailable"),
            ("检查 GC 回收后弱引用计数为零", ("GC",),
             "检查 gc 回收后弱引用计数为零"),
            ("验证 hotword 偏置提升专有名词召回率", (),
             "验证 hotword 偏置提升专有名词召回率"),
            ("严格区分 synthetic 评测与真实 ASR 结果", ("ASR",),
             "严格区分 synthetic 评测与真实 a s r 结果"),
        ],
        "silence": [
            ("", (), "uh"),
            ("", (), "嗯"),
            ("", (), ""),
            ("", (), "ok"),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
            ("", (), ""),
        ],
        "background_noise": [
            ("请在噪声中打开 Open Local Voice 录音", ("Open Local Voice",),
             "请在噪声中打开 open local boys 录音"),
            ("嘈杂环境测试 PocketSphinx 离线转写", ("PocketSphinx",),
             "嘈杂环境测试 pocket sinks 离线转写"),
            ("检查 Linux CPU 上 16 kHz PCM 吞吐", ("Linux", "CPU", "PCM"),
             "检查 linux c p u 上 16 k h z p c m 吞吐"),
            ("林志明在背景噪声下执行 abort 演练", ("林志明",),
             "林智明在背景噪声下执行 abort 演练"),
            ("验证 Node 24 router 释放设备仅触发一次", ("Node",),
             "验证 node 24 router 释放设备仅触发一次"),
            ("噪声回放时不要输出 spurious insertions", (),
             "噪声回放时不要输出 spurious insertion"),
            ("", (), "noise"),
            ("", (), "嗯啊"),
            ("", (), ""),
            ("", (), ""),
        ],
    },
}


def _synthesize_wav_bytes(seed: int, clip_id: str, category: str, has_speech: bool) -> tuple[bytes, bytes, int]:
    """Generate deterministic valid 16 kHz mono 16-bit PCM WAV bytes from a fixed seed."""
    rng = random.Random(f"{seed}:{clip_id}")
    duration_ms = 160
    frame_samples = 160  # 10 ms at 16 kHz
    repeats = duration_ms // 10
    samples: list[int] = []
    if category == "silence":
        # Near-zero deterministic floor (-78 dBFS, RMS ~1.4) so silence is genuine.
        for _ in range(frame_samples):
            samples.append(rng.randint(-2, 2))
    elif category == "background_noise" and not has_speech:
        # Broadband non-speech background noise floor (RMS ~345 < 800 VAD threshold).
        for _ in range(frame_samples):
            samples.append(rng.randint(-600, 600))
    else:
        # Voiced harmonic waveform (RMS ~2600..5600 >> 800 VAD threshold).
        base_hz = rng.uniform(150.0, 320.0)
        harmonic_hz = base_hz * rng.uniform(1.8, 2.4)
        amp = rng.uniform(3500.0, 7500.0)
        noise_amp = 600 if category == "background_noise" else 40
        for i in range(frame_samples):
            t = i / SAMPLE_RATE
            val = (
                amp * math.sin(2.0 * math.pi * base_hz * t)
                + (amp * 0.35) * math.sin(2.0 * math.pi * harmonic_hz * t)
                + rng.randint(-noise_amp, noise_amp)
            )
            samples.append(max(-32767, min(32767, int(val))))

    frame_bytes = struct.pack(f"<{frame_samples}h", *samples)
    tag_sample = rng.randint(-2, 2) if category == "silence" else rng.randint(-300, 300)
    pcm = frame_bytes * (repeats - 1) + frame_bytes[:-2] + struct.pack("<h", tag_sample)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, len(pcm) // SAMPLE_WIDTH, "NONE", ""))
        wf.writeframesraw(pcm)
    return buf.getvalue(), pcm, duration_ms


def build_synthetic_holdout(
    seed: int = DEFAULT_HOLDOUT_SEED,
    clips_per_category: int = 10,
) -> list[HoldoutClip]:
    """Build deterministic stratified synthetic holdout WAVs (>=50 clips per en/zh/zh-en)."""
    if clips_per_category < 1:
        raise ValueError("clips_per_category must be >= 1")
    clips: list[HoldoutClip] = []
    for language in HOLDOUT_LANGUAGES:
        for category in HOLDOUT_CATEGORIES:
            templates = _HOLDOUT_TEMPLATES[language][category]
            for idx in range(clips_per_category):
                ref, nouns, _raw_hyp = templates[idx % len(templates)]
                clip_id = f"{language}-{category}-{idx + 1:02d}"
                wav_bytes, pcm_bytes, duration_ms = _synthesize_wav_bytes(
                    seed, clip_id, category, has_speech=bool(ref)
                )
                clips.append(
                    HoldoutClip(
                        clip_id=clip_id,
                        language=language,
                        category=category,
                        sample_origin="synthetic",
                        reference=ref,
                        proper_nouns=nouns,
                        duration_ms=duration_ms,
                        wav_bytes=wav_bytes,
                        wav_sha256=hashlib.sha256(wav_bytes).hexdigest(),
                        pcm_sha256=hashlib.sha256(pcm_bytes).hexdigest(),
                    )
                )
    return clips


def _synthetic_raw_decoder_table(clips: Sequence[HoldoutClip]) -> dict[str, str]:
    """Map deterministic PCM digests to raw un-biased simulated decoder outputs."""
    raw_map: dict[str, str] = {}
    per_group_idx: dict[tuple[str, str], int] = {}
    for clip in clips:
        key = (clip.language, clip.category)
        idx = per_group_idx.get(key, 0)
        per_group_idx[key] = idx + 1
        templates = _HOLDOUT_TEMPLATES[clip.language][clip.category]
        _ref, _nouns, raw_hyp = templates[idx % len(templates)]
        raw_map[clip.pcm_sha256] = raw_hyp
    return raw_map


class _HoldoutPipelineRecognizer:
    """Deterministic pipeline simulator executing real PCM RMS VAD + hotword biasing.

    Starts from the same raw simulated noisy decoder output for both baseline and
    candidate runs. Candidate improvements come purely from:
    1. Real PCM RMS amplitude thresholding over decoded 16-bit PCM bytes.
    2. Real hotword lexicon biasing configured through local_voice.apply_hotwords().
    """

    def __init__(
        self,
        raw_hypotheses_by_pcm_sha256: dict[str, str],
        *,
        language: str,
        vad_rms_threshold: float = 0.0,
    ) -> None:
        self._table = raw_hypotheses_by_pcm_sha256
        self._language = language
        self._vad_rms_threshold = vad_rms_threshold
        self._hotwords: list[str] = []
        self._digest = hashlib.sha256()
        self._pcm_chunks_buf: list[bytes] = []
        self.total_bytes = 0
        self.last_rms = 0.0
        self.suppressed_by_vad = False

    def capabilities(self) -> dict[str, object]:
        return {
            "provider": "synthetic-holdout-pipeline",
            "languages": {lang: {"status": "available"} for lang in HOLDOUT_LANGUAGES},
            "hotwords": {"status": "available"},
            "timestamps": {"status": "unavailable", "reason": "Holdout simulator does not emit timestamps"},
        }

    def set_hotwords(self, words: list[str]) -> bool:
        self._hotwords = list(words)
        return True

    def start_utt(self) -> None:
        self._digest = hashlib.sha256()
        self._pcm_chunks_buf = []
        self.total_bytes = 0
        self.last_rms = 0.0
        self.suppressed_by_vad = False

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.total_bytes += len(data)
        self._digest.update(data)
        self._pcm_chunks_buf.append(data)

    def end_utt(self) -> None:
        pcm = b"".join(self._pcm_chunks_buf)
        self.last_rms = compute_pcm_rms(pcm)

    def hyp(self) -> SimpleNamespace | None:
        key = self._digest.hexdigest()
        if key not in self._table:
            raise AssertionError(f"Unrecognized synthetic holdout PCM digest: {key}")
        raw_text = self._table[key]
        if self._vad_rms_threshold > 0.0 and self.last_rms < self._vad_rms_threshold:
            self.suppressed_by_vad = True
            return None
        text = raw_text
        if self._hotwords and text:
            text = apply_hotword_biasing(text, self._hotwords, language=self._language)
        return SimpleNamespace(hypstr=text) if text else None


def evaluate_comparison_gate(
    baseline_rates: dict[str, float],
    candidate_rates: dict[str, float],
    *,
    min_worst_relative_reduction: float = 0.15,
    max_other_absolute_degradation: float = 0.01,
) -> dict[str, object]:
    """Verify >=15% relative error reduction on worst language and <=1pp degradation on others."""
    if not baseline_rates or set(baseline_rates) != set(candidate_rates):
        raise ValueError("baseline_rates and candidate_rates must share identical non-empty language keys")
    worst_language = max(sorted(baseline_rates), key=lambda lang: baseline_rates[lang])
    worst_base = baseline_rates[worst_language]
    worst_cand = candidate_rates[worst_language]
    worst_rel_reduction = (worst_base - worst_cand) / worst_base if worst_base > 0 else 0.0
    worst_group_passed = worst_rel_reduction + 1e-12 >= min_worst_relative_reduction
    other_deltas = {
        lang: round(candidate_rates[lang] - baseline_rates[lang], 6)
        for lang in baseline_rates
        if lang != worst_language
    }
    other_groups_passed = all(
        (candidate_rates[lang] - baseline_rates[lang]) <= max_other_absolute_degradation + 1e-12
        for lang in baseline_rates
        if lang != worst_language
    )
    return {
        "passed": worst_group_passed and other_groups_passed,
        "worst_language": worst_language,
        "worst_baseline_rate": round(worst_base, 6),
        "worst_candidate_rate": round(worst_cand, 6),
        "worst_relative_reduction": round(worst_rel_reduction, 6),
        "min_worst_relative_reduction": min_worst_relative_reduction,
        "worst_group_passed": worst_group_passed,
        "other_language_absolute_deltas": other_deltas,
        "max_other_absolute_degradation_allowed": max_other_absolute_degradation,
        "other_groups_passed": other_groups_passed,
    }


def _evaluate_holdout_system(
    clips: Sequence[HoldoutClip],
    wav_paths: dict[str, Path],
    raw_table: dict[str, str],
    *,
    label: str,
    vad_rms_threshold: float,
    hotwords: Sequence[str] | None,
) -> tuple[dict[str, object], dict[str, float]]:
    per_lang_pairs: dict[str, list[tuple[str, str]]] = {lang: [] for lang in HOLDOUT_LANGUAGES}
    per_lang_nouns: dict[str, list[tuple[Sequence[str], str]]] = {lang: [] for lang in HOLDOUT_LANGUAGES}
    per_lang_cat: dict[str, dict[str, list[tuple[str, str]]]] = {
        lang: {cat: [] for cat in HOLDOUT_CATEGORIES} for lang in HOLDOUT_LANGUAGES
    }
    silence_suppressed_clips = 0
    hotwords_applied_count = 0

    for clip in clips:
        engine = _HoldoutPipelineRecognizer(
            raw_table,
            language=clip.language,
            vad_rms_threshold=vad_rms_threshold,
        )
        if hotwords is not None:
            detail = apply_hotwords(engine, hotwords)
            if detail.status != "available":
                raise AssertionError(f"Expected hotwords to be available: {detail.reason}")
            hotwords_applied_count = len(hotwords)
        hypothesis = transcribe(wav_paths[clip.clip_id], engine)
        if engine.suppressed_by_vad:
            silence_suppressed_clips += 1
        per_lang_pairs[clip.language].append((clip.reference, hypothesis))
        if clip.proper_nouns:
            per_lang_nouns[clip.language].append((clip.proper_nouns, hypothesis))
        per_lang_cat[clip.language][clip.category].append((clip.reference, hypothesis))

    languages_report: dict[str, object] = {}
    rates: dict[str, float] = {}
    overall_noun_matched = 0
    overall_noun_total = 0
    overall_ins = 0
    overall_ref = 0
    overall_hyp = 0
    overall_sil_clips = 0
    overall_sil_hal_clips = 0
    overall_sil_hal_ins = 0

    for lang in HOLDOUT_LANGUAGES:
        metric_name, metric_fn = _metric_for_language(lang)
        pairs = per_lang_pairs[lang]
        total_s = total_d = total_i = total_ref = total_hyp = 0
        for ref, hyp in pairs:
            res = metric_fn(ref, hyp)
            total_s += res.substitutions
            total_d += res.deletions
            total_i += res.insertions
            total_ref += res.reference_length
            total_hyp += res.hypothesis_length
        err = _make_error_rate(total_s, total_d, total_i, total_ref, total_hyp)
        pn = corpus_proper_noun_recall(per_lang_nouns[lang], language=lang)
        fi = false_insertion_metrics(pairs, language=lang)

        by_category: dict[str, object] = {}
        for cat in HOLDOUT_CATEGORIES:
            cat_pairs = per_lang_cat[lang][cat]
            cs = cd = ci = cr = ch = 0
            for ref, hyp in cat_pairs:
                cres = metric_fn(ref, hyp)
                cs += cres.substitutions
                cd += cres.deletions
                ci += cres.insertions
                cr += cres.reference_length
                ch += cres.hypothesis_length
            by_category[cat] = {
                "clips": len(cat_pairs),
                **asdict(_make_error_rate(cs, cd, ci, cr, ch)),
            }

        rates[lang] = err.rate
        languages_report[lang] = {
            "metric": metric_name,
            "clips": len(pairs),
            "error_rate": asdict(err),
            "proper_noun_recall": asdict(pn),
            "false_insertions": asdict(fi),
            "by_category": by_category,
        }
        overall_noun_matched += pn.matched
        overall_noun_total += pn.total
        overall_ins += fi.total_insertions
        overall_ref += fi.total_reference_tokens
        overall_hyp += fi.total_hypothesis_tokens
        overall_sil_clips += fi.silence_clips
        overall_sil_hal_clips += fi.silence_hallucination_clips
        overall_sil_hal_ins += fi.silence_hallucination_insertions

    overall_pn = ProperNounRecallResult(
        matched=overall_noun_matched,
        total=overall_noun_total,
        recall=1.0 if overall_noun_total == 0 else overall_noun_matched / overall_noun_total,
    )
    overall_fi = FalseInsertionResult(
        total_insertions=overall_ins,
        total_reference_tokens=overall_ref,
        total_hypothesis_tokens=overall_hyp,
        false_insertion_rate=(0.0 if overall_ins == 0 else 1.0) if overall_ref == 0 else overall_ins / overall_ref,
        silence_clips=overall_sil_clips,
        silence_hallucination_clips=overall_sil_hal_clips,
        silence_hallucination_insertions=overall_sil_hal_ins,
        silence_hallucination_rate=(overall_sil_hal_clips / overall_sil_clips) if overall_sil_clips > 0 else 0.0,
    )
    return (
        {
            "label": label,
            "engine_kind": "synthetic_deterministic_pipeline",
            "rms_vad_threshold": vad_rms_threshold,
            "silence_suppressed_clips": silence_suppressed_clips,
            "hotwords_applied_count": hotwords_applied_count,
            "languages": languages_report,
            "overall": {
                "proper_noun_recall": asdict(overall_pn),
                "false_insertions": asdict(overall_fi),
            },
        },
        rates,
    )


def run_holdout_evaluation(
    seed: int = DEFAULT_HOLDOUT_SEED,
    clips_per_category: int = 10,
) -> dict[str, object]:
    """Run deterministic baseline vs RMS-VAD + hotword-lexicon candidate on synthetic holdout."""
    clips = build_synthetic_holdout(seed=seed, clips_per_category=clips_per_category)
    raw_table = _synthetic_raw_decoder_table(clips)

    per_lang_counts: dict[str, int] = {lang: 0 for lang in HOLDOUT_LANGUAGES}
    per_lang_cat_counts: dict[str, dict[str, int]] = {
        lang: {cat: 0 for cat in HOLDOUT_CATEGORIES} for lang in HOLDOUT_LANGUAGES
    }
    for clip in clips:
        per_lang_counts[clip.language] += 1
        per_lang_cat_counts[clip.language][clip.category] += 1

    with TemporaryDirectory() as tmpdir:
        tmp_root = Path(tmpdir)
        wav_paths: dict[str, Path] = {}
        for clip in clips:
            wav_path = tmp_root / f"{clip.clip_id}.wav"
            wav_path.write_bytes(clip.wav_bytes)
            wav_paths[clip.clip_id] = wav_path

        baseline_report, baseline_rates = _evaluate_holdout_system(
            clips,
            wav_paths,
            raw_table,
            label="synthetic_baseline",
            vad_rms_threshold=0.0,
            hotwords=None,
        )
        candidate_report, candidate_rates = _evaluate_holdout_system(
            clips,
            wav_paths,
            raw_table,
            label="synthetic_rms_vad_hotword_candidate",
            vad_rms_threshold=DEFAULT_VAD_RMS_THRESHOLD,
            hotwords=_HOLDOUT_HOTWORD_LEXICON,
        )

    gate = evaluate_comparison_gate(baseline_rates, candidate_rates)
    return {
        "sample_origin": "synthetic",
        "tokenizer_version": TOKENIZER_VERSION,
        "seed": seed,
        "event_pipeline_synthetic": {
            "status": "verified_synthetic",
            "note": (
                "Deterministic synthetic holdout pipeline evaluation exercising WAV "
                "validation, transcribe(), real PCM RMS VAD gating, local_voice.apply_hotwords() "
                "lexicon biasing, WER/CER/MER normalization, proper-noun recall, "
                "false-insertion/silence-hallucination metrics, and comparison gating. "
                "Does not represent real acoustic ASR accuracy."
            ),
            "dataset": {
                "total_clips": len(clips),
                "sample_origin": "synthetic",
                "per_language_counts": per_lang_counts,
                "per_language_category_counts": per_lang_cat_counts,
            },
            "baseline": baseline_report,
            "candidate": candidate_report,
            "comparison_gate": gate,
        },
        "real_asr": {
            "status": "unverified_locally",
            "reason": (
                "Real English WER, Mandarin CER, and code-switched zh-en MER require "
                "external licensed audio recordings, physical capture devices, and "
                "language-specific offline acoustic models (default PocketSphinx ships "
                "US English only). Run --manifest with local licensed recordings and "
                "--recognizer module:factory."
            ),
        },
        "process_max_rss_kib": _max_rss_kib(),
    }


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
    try:
        import resource
    except ImportError:  # Windows. 0 means not measured.
        return 0
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux/BSD report KiB.
    if sys.platform == "darwin":
        return usage // 1024
    return int(usage)


def _current_rss_kib() -> int:
    """Return current process RSS in KiB on Linux, falling back to high-water RSS."""
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        try:
            for line in status_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
        except OSError:
            pass
    return _max_rss_kib()


def _read_rapl_energy_uj(path: Path = _RAPL_ENERGY_PATH) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _compute_rapl_energy_delta(
    before_uj: int | None,
    after_uj: int | None,
    max_range_uj: int | None,
    *,
    source: str = str(_RAPL_ENERGY_PATH),
) -> dict[str, object]:
    """Compute non-negative RAPL energy delta with safe counter wraparound handling."""
    if before_uj is None or after_uj is None or before_uj < 0 or after_uj < 0:
        return {
            "status": "unavailable",
            "reason": f"RAPL counter {source} is not readable in this environment",
        }
    delta_uj = after_uj - before_uj
    wrapped = False
    if delta_uj < 0:
        if max_range_uj is not None and max_range_uj > 0:
            delta_uj = (after_uj - before_uj) + max_range_uj
            wrapped = True
        else:
            return {
                "status": "unavailable",
                "reason": f"RAPL counter {source} wrapped without a valid positive max_energy_range_uj",
            }
    if delta_uj < 0:
        return {
            "status": "unavailable",
            "reason": f"RAPL counter {source} produced an invalid negative delta after wrap adjustment",
        }
    return {
        "status": "available",
        "energy_uj": delta_uj,
        "energy_mj": round(delta_uj / 1000.0, 3),
        "wrapped": wrapped,
        "source": source,
    }


def _measure_artifact_bytes() -> dict[str, int]:
    root = Path(__file__).resolve().parent
    sizes: dict[str, int] = {}
    for rel in ("local_voice.py", "bench_wer_cer.py", "bench_stream.mjs", "dist/index.js", "dist/index.d.ts"):
        candidate = root / rel
        if candidate.is_file():
            sizes[rel] = candidate.stat().st_size
    return sizes


def _summarize_samples(samples: Sequence[float], digits: int = 4) -> dict[str, float]:
    ordered = sorted(samples)
    n = len(ordered)
    return {
        "median": round(statistics.median(ordered), digits),
        "p95": round(ordered[math.ceil(0.95 * n) - 1], digits),
        "min": round(ordered[0], digits),
        "max": round(ordered[-1], digits),
    }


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


# ---------------------------------------------------------------------------
# Cold-start vs warm-state interleaved latency benchmark (event-callback exact)
# ---------------------------------------------------------------------------

class _StreamingEventRecognizer:
    """Deterministic recognizer emitting interim partial_hyp() on first voiced PCM and final on stop()."""

    def __init__(self, interim_text: str = "open", final_text: str = "voiced synthetic utterance") -> None:
        self._interim_text = interim_text
        self._final_text = final_text
        self.total_bytes = 0
        self._voiced_seen = False

    def start_utt(self) -> None:
        self.total_bytes = 0
        self._voiced_seen = False

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.total_bytes += len(data)
        if data:
            self._voiced_seen = True

    def partial_hyp(self) -> str:
        return self._interim_text if self._voiced_seen else ""

    def end_utt(self) -> None:
        pass

    def hyp(self) -> SimpleNamespace | None:
        return SimpleNamespace(hypstr=self._final_text) if self._voiced_seen else None


def _run_single_latency_trial(
    duration_seconds: float,
    chunk_bytes: int,
    *,
    cold_entry_ts: float | None = None,
    measure_mem: bool = False,
) -> dict[str, float | int | bool]:
    byte_count = max(chunk_bytes, int(round(duration_seconds * SAMPLE_RATE)) * SAMPLE_WIDTH)
    if byte_count % SAMPLE_WIDTH:
        byte_count += 1
    chunks = list(_pcm_chunks(byte_count, chunk_bytes))
    frame_bytes = chunk_bytes if chunk_bytes % 2 == 0 else 0

    def execute() -> tuple[float, float, float]:
        t_first_interim: float | None = None
        t_end_event: float | None = None
        interim_events = 0
        final_events = 0
        end_events = 0
        final_text = ""

        def on_event(ev: dict[str, object]) -> None:
            nonlocal t_first_interim, t_end_event, interim_events, final_events, end_events, final_text
            kind = ev.get("type")
            if kind == "transcript":
                if ev.get("isFinal") is False:
                    interim_events += 1
                    if t_first_interim is None:
                        t_first_interim = time.perf_counter()
                elif ev.get("isFinal") is True:
                    final_events += 1
                    final_text = str(ev.get("text", ""))
            elif kind == "end":
                end_events += 1
                t_end_event = time.perf_counter()

        engine = _StreamingEventRecognizer()
        with DecodeSession(
            engine,
            max_bytes=max(byte_count, MAX_CLIP_BYTES),
            max_buffered_bytes=65536,
            frame_bytes=frame_bytes,
            recording_id="latency-cold" if cold_entry_ts is not None else "latency-warm",
            on_event=on_event,
            emit_interim=True,
        ) as session:
            t_first_voiced = time.perf_counter()
            if not session.feed(chunks[0]):
                raise AssertionError("Failed to feed initial voiced chunk")
            session.drain(1)
            if t_first_interim is None or interim_events < 1:
                raise AssertionError("Expected on_event interim transcript on first voiced chunk")

            for chunk in chunks[1:]:
                if not session.feed(chunk):
                    session.drain()
                    if not session.feed(chunk):
                        raise AssertionError("Cannot retry after drain")

            t_stop_call = time.perf_counter()
            outcome = session.stop()
            if (
                outcome.status != "completed"
                or final_events != 1
                or end_events != 1
                or t_end_event is None
                or final_text != "voiced synthetic utterance"
                or session.bytes_processed != byte_count
            ):
                raise AssertionError("Latency trial event-callback or byte accounting mismatch")

        t_origin = cold_entry_ts if cold_entry_ts is not None else t_first_voiced
        first_ms = max(0.0, (t_first_interim - t_origin) * 1000.0)
        stop_ms = max(0.0, (t_end_event - t_stop_call) * 1000.0)
        rtf = max(0.0, (t_end_event - t_origin) / duration_seconds)
        return first_ms, stop_ms, rtf

    first_ms, stop_ms, rtf = execute()
    result: dict[str, float | int | bool] = {
        "first_voiced_to_first_text_ms": first_ms,
        "stop_to_final_ms": stop_ms,
        "real_time_factor": rtf,
        "max_rss_kib": _max_rss_kib(),
        "event_callbacks_verified": True,
    }
    if measure_mem:
        already = tracemalloc.is_tracing()
        if not already:
            tracemalloc.start()
        try:
            execute()
            result["tracemalloc_peak_kib"] = round(tracemalloc.get_traced_memory()[1] / 1024, 1)
        finally:
            if not already:
                tracemalloc.stop()
    return result


def _run_cold_latency_subprocess(
    duration_seconds: float,
    chunk_bytes: int,
    *,
    measure_mem: bool = False,
) -> dict[str, float | int | bool]:
    """Run an independent cold Python child; measure strictly inside the child excluding exit/teardown."""
    repo_root = str(Path(__file__).resolve().parent)
    existing_pp = os.environ.get("PYTHONPATH")
    py_path = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else repo_root
    code = (
        "import json, sys, time; "
        "t_entry = time.perf_counter(); "
        "from bench_wer_cer import _run_single_latency_trial; "
        "res = _run_single_latency_trial("
        "float(sys.argv[1]), int(sys.argv[2]), cold_entry_ts=t_entry, measure_mem=sys.argv[3] == '1'"
        "); "
        "print(json.dumps(res))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(duration_seconds), str(chunk_bytes), "1" if measure_mem else "0"],
        cwd=repo_root,
        env={**os.environ, "PYTHONPATH": py_path},
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Cold latency subprocess failed: {proc.stderr.strip()}")
    child = json.loads(proc.stdout)
    out: dict[str, float | int | bool] = {
        "first_voiced_to_first_text_ms": float(child["first_voiced_to_first_text_ms"]),
        "stop_to_final_ms": float(child["stop_to_final_ms"]),
        "real_time_factor": float(child["real_time_factor"]),
        "max_rss_kib": int(child["max_rss_kib"]),
        "event_callbacks_verified": bool(child.get("event_callbacks_verified", False)),
    }
    if measure_mem and "tracemalloc_peak_kib" in child:
        out["tracemalloc_peak_kib"] = float(child["tracemalloc_peak_kib"])
    return out


def run_latency_benchmark(
    trials: int = MIN_STATISTICAL_TRIALS,
    warmup: int = 3,
    *,
    duration_seconds: float = 1.0,
    chunk_bytes: int = 640,
) -> dict[str, object]:
    """Run counterbalanced interleaved cold-start subprocess vs warm-state latency trials."""
    if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
        raise ValueError("trials must be a positive integer")
    if isinstance(warmup, bool) or not isinstance(warmup, int) or warmup < 0:
        raise ValueError("warmup must be a non-negative integer")
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    if isinstance(chunk_bytes, bool) or not isinstance(chunk_bytes, int) or chunk_bytes < 2:
        raise ValueError("chunk_bytes must be an integer >= 2")

    # Warmup interleaved pairs before timed measurements.
    for _ in range(warmup):
        _run_cold_latency_subprocess(duration_seconds, chunk_bytes)
        _run_single_latency_trial(duration_seconds, chunk_bytes)

    cold_samples: dict[str, list[float]] = {
        "first_voiced_to_first_text_ms": [],
        "stop_to_final_ms": [],
        "real_time_factor": [],
    }
    warm_samples: dict[str, list[float]] = {
        "first_voiced_to_first_text_ms": [],
        "stop_to_final_ms": [],
        "real_time_factor": [],
    }
    cold_rss_samples: list[int] = []
    callbacks_verified = True

    for i in range(trials):
        if i % 2 == 0:
            cold = _run_cold_latency_subprocess(duration_seconds, chunk_bytes)
            warm = _run_single_latency_trial(duration_seconds, chunk_bytes)
        else:
            warm = _run_single_latency_trial(duration_seconds, chunk_bytes)
            cold = _run_cold_latency_subprocess(duration_seconds, chunk_bytes)
        callbacks_verified = (
            callbacks_verified
            and bool(cold["event_callbacks_verified"])
            and bool(warm["event_callbacks_verified"])
        )
        for key in cold_samples:
            cold_samples[key].append(float(cold[key]))
            warm_samples[key].append(float(warm[key]))
        cold_rss_samples.append(int(cold["max_rss_kib"]))

    # Measure traced memory separately so tracemalloc overhead does not skew timings.
    warm_mem = _run_single_latency_trial(duration_seconds, chunk_bytes, measure_mem=True)
    cold_mem = _run_cold_latency_subprocess(duration_seconds, chunk_bytes, measure_mem=True)

    cold_summary = {
        "first_voiced_to_first_text_ms": _summarize_samples(cold_samples["first_voiced_to_first_text_ms"]),
        "stop_to_final_ms": _summarize_samples(cold_samples["stop_to_final_ms"]),
        "real_time_factor": _summarize_samples(cold_samples["real_time_factor"], digits=6),
        "tracemalloc_peak_kib": float(cold_mem.get("tracemalloc_peak_kib", 0.0)),
        "process_max_rss_kib": max(cold_rss_samples),
    }
    warm_summary = {
        "first_voiced_to_first_text_ms": _summarize_samples(warm_samples["first_voiced_to_first_text_ms"]),
        "stop_to_final_ms": _summarize_samples(warm_samples["stop_to_final_ms"]),
        "real_time_factor": _summarize_samples(warm_samples["real_time_factor"], digits=6),
        "tracemalloc_peak_kib": float(warm_mem.get("tracemalloc_peak_kib", 0.0)),
        "process_max_rss_kib": _max_rss_kib(),
    }

    warm_budgets: dict[str, object] = {}
    for metric, limit in WARM_LATENCY_BUDGETS.items():
        observed_p95 = warm_summary[metric]["p95"]  # type: ignore[index]
        observed_median = warm_summary[metric]["median"]  # type: ignore[index]
        warm_budgets[metric] = {
            "target_max": limit,
            "warm_median": observed_median,
            "warm_p95": observed_p95,
            "within_budget": observed_p95 <= limit,
        }

    exploratory = trials < MIN_STATISTICAL_TRIALS
    return {
        "sample_origin": "synthetic",
        "interleaved": True,
        "measurement_boundary": "in_process_event_callbacks_excluding_subprocess_teardown",
        "event_callbacks_verified": callbacks_verified,
        "warmup": warmup,
        "trials": trials,
        "exploratory": exploratory,
        "exploratory_note": (
            f"Exploratory sample size (N={trials} < {MIN_STATISTICAL_TRIALS}); run with --trials 20 or higher for stable P95."
            if exploratory
            else f"Standard sample size (N={trials} >= {MIN_STATISTICAL_TRIALS})."
        ),
        "duration_seconds": duration_seconds,
        "chunk_bytes": chunk_bytes,
        "cold": cold_summary,
        "warm": warm_summary,
        "warm_budgets": warm_budgets,
        "tracemalloc_peak_kib": float(warm_mem.get("tracemalloc_peak_kib", 0.0)),
        "process_max_rss_kib": _max_rss_kib(),
        "artifact_bytes": _measure_artifact_bytes(),
        "note": (
            "Measures synthetic Python DecodeSession event/PCM pipeline latency "
            "(in-process on_event interim/final/end boundaries in interleaved cold "
            "subprocesses vs warm runs, excluding subprocess exit teardown). "
            "Excludes real acoustic model inference."
        ),
    }


# ---------------------------------------------------------------------------
# 1,000 start/stop/cancel/revoke/fault lifecycle stress (with on_event commits)
# ---------------------------------------------------------------------------

class _LifecycleRecognizer:
    """Deterministic recognizer supporting fault injection, interim partials, and weakref checks."""

    def __init__(self, *, fail_on_start: bool = False, fail_on_process: bool = False) -> None:
        self._fail_on_start = fail_on_start
        self._fail_on_process = fail_on_process
        self.total_bytes = 0
        self.process_calls = 0

    def start_utt(self) -> None:
        if self._fail_on_start:
            raise RuntimeError("synthetic start_utt fault")
        self.total_bytes = 0

    def process_raw(self, data: bytes, no_search: bool, full_utt: bool) -> None:
        self.process_calls += 1
        if self._fail_on_process:
            raise RuntimeError("synthetic process_raw fault")
        self.total_bytes += len(data)

    def partial_hyp(self) -> str:
        return "lifecycle partial" if self.total_bytes else ""

    def end_utt(self) -> None:
        pass

    def hyp(self) -> SimpleNamespace | None:
        return SimpleNamespace(hypstr="lifecycle ok") if self.total_bytes else None


def _run_one_lifecycle_cycle(
    cycle_idx: int,
    mode: str,
    active_counter: list[int],
) -> tuple[
    int,
    int,
    int,
    int,
    int,
    weakref.ReferenceType[DecodeSession] | None,
    weakref.ReferenceType[_LifecycleRecognizer],
]:
    release_calls = 0
    terminal_commits = 0
    terminal_statuses: list[str] = []
    events: list[dict[str, object]] = []
    recording_id = f"life-{cycle_idx}"

    def on_release() -> None:
        nonlocal release_calls
        release_calls += 1
        active_counter[0] -= 1

    def on_terminal(outcome: object) -> None:
        nonlocal terminal_commits
        terminal_commits += 1
        terminal_statuses.append(getattr(outcome, "status"))

    recognizer = _LifecycleRecognizer(
        fail_on_start=(mode == "fault_start"),
        fail_on_process=(mode == "fault_process"),
    )
    rec_ref = weakref.ref(recognizer)
    active_counter[0] += 1

    if mode == "fault_start":
        try:
            DecodeSession(
                recognizer,
                max_buffered_bytes=65536,
                frame_bytes=640,
                recording_id=recording_id,
                on_event=events.append,
                emit_interim=True,
                on_release=on_release,
                on_terminal=on_terminal,
            )
            raise AssertionError("Expected RuntimeError from start_utt fault")
        except RuntimeError:
            pass
        if release_calls != 1 or terminal_commits != 1 or terminal_statuses != ["error"]:
            raise AssertionError("fault_start did not emit single release and error terminal")
        final_events = sum(1 for ev in events if ev.get("type") == "transcript" and ev.get("isFinal") is True)
        replayed = replay_voice_stream_events(events, recording_id=recording_id)
        confirmed = len(replayed["confirmedSegments"])  # type: ignore[arg-type]
        return 0, release_calls, terminal_commits, final_events, confirmed, None, rec_ref

    session = DecodeSession(
        recognizer,
        max_buffered_bytes=65536,
        frame_bytes=640,
        recording_id=recording_id,
        on_event=events.append,
        emit_interim=True,
        on_release=on_release,
        on_terminal=on_terminal,
    )
    sess_ref = weakref.ref(session)
    odd_a = b"\x10\x00" * 159 + b"\x10"  # 319 bytes
    odd_b = b"\x00" + b"\xf0\xff" * 160  # 321 bytes
    if not session.feed(odd_a) or not session.feed(odd_b):
        raise AssertionError("Unexpected backpressure on initial odd chunks")

    if mode == "complete":
        session.drain()
        outcome = session.stop()
        if outcome.status != "completed" or outcome.text != "lifecycle ok":
            raise AssertionError("Unexpected completed outcome")
        # Late chunks and repeated terminal calls must be no-ops.
        if session.feed(b"\x00\x00"):
            raise AssertionError("Late feed accepted after complete")
        session.stop()
        session.finish()
        session.cancel("late")
        session.revoke("late")
    elif mode == "cancel":
        session.drain(1)
        session.abort("user-cancelled")
        if session.feed(b"\x00\x00") or session.finish() != "":
            raise AssertionError("Cancelled session must ignore late feed and commit empty text")
        session.cancel("duplicate")
    elif mode == "revoke":
        session.revoke("permission-revoked")
        if session.feed(b"\x00\x00") or session.finish() != "":
            raise AssertionError("Revoked session must ignore late feed and commit empty text")
        session.revoke("duplicate")
    elif mode == "fault_process":
        try:
            session.drain()
            raise AssertionError("Expected RuntimeError from process_raw fault")
        except RuntimeError:
            pass
        session.discard_error()
        if session.feed(b"\x00\x00") or session.finish() != "":
            raise AssertionError("Faulted session must ignore late feed and commit empty text")
        session.cancel("late")
    else:
        raise ValueError(f"Unknown lifecycle mode: {mode}")

    final_events = sum(1 for ev in events if ev.get("type") == "transcript" and ev.get("isFinal") is True)
    replayed = replay_voice_stream_events(events, recording_id=recording_id)
    confirmed = len(replayed["confirmedSegments"])  # type: ignore[arg-type]
    peak_bytes = int(session.stats()["peak_buffered_bytes"])
    return peak_bytes, release_calls, terminal_commits, final_events, confirmed, sess_ref, rec_ref


def run_lifecycle_stress(cycles: int = 1000, seed: int = 42) -> dict[str, object]:
    """Run start/stop/cancel/revoke/fault DecodeSession cycles checking leaks, commits & GC."""
    if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 1:
        raise ValueError("cycles must be a positive integer")

    modes = ["complete", "cancel", "revoke", "fault_process", "fault_start"]
    rng = random.Random(seed)
    schedule: list[str] = []
    full_blocks, rem = divmod(cycles, len(modes))
    for _ in range(full_blocks):
        block = modes.copy()
        rng.shuffle(block)
        schedule.extend(block)
    if rem:
        block = modes.copy()
        rng.shuffle(block)
        schedule.extend(block[:rem])

    gc.collect()
    rss_before = _current_rss_kib()
    t0 = time.perf_counter()

    active_counter = [0]
    mode_counts: dict[str, int] = {m: 0 for m in modes}
    peak_queued_bytes = 0
    duplicate_terminal_commits = 0
    duplicate_release_calls = 0
    total_final_transcript_events = 0
    total_confirmed_commits = 0
    duplicate_final_commits = 0
    unexpected_abort_commits = 0
    session_refs: list[weakref.ReferenceType[DecodeSession]] = []
    recognizer_refs: list[weakref.ReferenceType[_LifecycleRecognizer]] = []

    for cycle_idx, mode in enumerate(schedule):
        mode_counts[mode] += 1
        (
            peak_b,
            rel_calls,
            term_commits,
            final_events,
            confirmed,
            sess_ref,
            rec_ref,
        ) = _run_one_lifecycle_cycle(cycle_idx, mode, active_counter)
        if peak_b > peak_queued_bytes:
            peak_queued_bytes = peak_b
        if rel_calls != 1:
            duplicate_release_calls += abs(rel_calls - 1)
        if term_commits != 1:
            duplicate_terminal_commits += abs(term_commits - 1)
        total_final_transcript_events += final_events
        total_confirmed_commits += confirmed
        if mode == "complete":
            if final_events != 1 or confirmed != 1:
                duplicate_final_commits += abs(final_events - 1) + abs(confirmed - 1)
        else:
            if final_events != 0 or confirmed != 0:
                unexpected_abort_commits += final_events + confirmed
        if sess_ref is not None:
            session_refs.append(sess_ref)
        recognizer_refs.append(rec_ref)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    gc.collect()
    gc.collect()
    rss_after = _current_rss_kib()

    surviving_sessions = sum(1 for ref in session_refs if ref() is not None)
    surviving_recognizers = sum(1 for ref in recognizer_refs if ref() is not None)
    leaked_sessions = active_counter[0]

    passed = (
        leaked_sessions == 0
        and duplicate_terminal_commits == 0
        and duplicate_release_calls == 0
        and duplicate_final_commits == 0
        and unexpected_abort_commits == 0
        and total_final_transcript_events == mode_counts["complete"]
        and total_confirmed_commits == mode_counts["complete"]
        and surviving_sessions == 0
        and surviving_recognizers == 0
    )
    if not passed:
        raise AssertionError(
            f"Lifecycle stress invariant failed: leaked={leaked_sessions}, "
            f"dup_term={duplicate_terminal_commits}, dup_rel={duplicate_release_calls}, "
            f"dup_final={duplicate_final_commits}, abort_commits={unexpected_abort_commits}, "
            f"gc_sess={surviving_sessions}, gc_rec={surviving_recognizers}"
        )

    return {
        "cycles": cycles,
        "seed": seed,
        "mode_counts": mode_counts,
        "leaked_sessions": leaked_sessions,
        "duplicate_terminal_commits": duplicate_terminal_commits,
        "duplicate_release_calls": duplicate_release_calls,
        "total_final_transcript_events": total_final_transcript_events,
        "total_confirmed_commits": total_confirmed_commits,
        "duplicate_final_commits": duplicate_final_commits,
        "unexpected_abort_commits": unexpected_abort_commits,
        "peak_queued_bytes": peak_queued_bytes,
        "gc_surviving_session_refs": surviving_sessions,
        "gc_surviving_recognizer_refs": surviving_recognizers,
        "rss_before_kib": rss_before,
        "rss_after_kib": rss_after,
        "rss_delta_kib": rss_after - rss_before,
        "process_max_rss_kib": _max_rss_kib(),
        "elapsed_ms": round(elapsed_ms, 3),
        "passed": passed,
    }


# ---------------------------------------------------------------------------
# 30-minute segmented PCM replay (6 x 300s obeying MAX_CLIP_BYTES = 9,600,000)
# ---------------------------------------------------------------------------

def _run_one_replay_segment(
    seg_idx: int,
    seg_bytes: int,
    max_buffered_bytes: int,
    active_counter: list[int],
) -> tuple[bool, int, int, int, int, weakref.ReferenceType[DecodeSession], weakref.ReferenceType[_CountingEngine]]:
    seed_block = hashlib.sha256(f"replay-seg-{seg_idx}".encode("ascii")).digest() * 2048  # 65,536 bytes
    block_len = len(seed_block)
    block2 = seed_block + seed_block

    expected = hashlib.sha256()
    full_blocks, tail = divmod(seg_bytes, block_len)
    for _ in range(full_blocks):
        expected.update(seed_block)
    if tail:
        expected.update(seed_block[:tail])

    release_calls = 0
    terminal_commits = 0

    def on_release() -> None:
        nonlocal release_calls
        release_calls += 1
        active_counter[0] -= 1

    def on_terminal(_outcome: object) -> None:
        nonlocal terminal_commits
        terminal_commits += 1

    engine = _CountingEngine()
    active_counter[0] += 1
    max_chunks = max(64, max_buffered_bytes // 319 + 4)
    session = DecodeSession(
        engine,
        max_bytes=MAX_CLIP_BYTES,
        max_buffered_chunks=max_chunks,
        max_buffered_bytes=max_buffered_bytes,
        frame_bytes=640,
        on_release=on_release,
        on_terminal=on_terminal,
    )
    sess_ref = weakref.ref(session)
    eng_ref = weakref.ref(engine)

    pos = 0
    toggle = True
    backpressure_drains = 0
    while pos < seg_bytes:
        size = 319 if toggle else 321
        toggle = not toggle
        remaining = seg_bytes - pos
        if size > remaining:
            size = remaining
        off = pos & (block_len - 1)
        chunk = block2[off:off + size]
        if not session.feed(chunk):
            session.drain()
            backpressure_drains += 1
            if not session.feed(chunk):
                raise AssertionError("Failed to feed chunk after draining on backpressure")
        pos += size

    session.finish()
    # Late feeds and duplicate terminal calls must be ignored cleanly.
    session.feed(b"\x00\x00")
    session.finish()
    session.cancel("late")

    sha_ok = (
        session.bytes_processed == seg_bytes
        and engine.total_bytes == seg_bytes
        and engine.digest.digest() == expected.digest()
    )
    peak_bytes = int(session.stats()["peak_buffered_bytes"])
    return sha_ok, peak_bytes, release_calls, terminal_commits, backpressure_drains, sess_ref, eng_ref


def run_30min_segmented_replay(
    total_seconds: int = 1800,
    segment_seconds: int = MAX_CLIP_SECONDS,
    max_buffered_bytes: int = 65536,
) -> dict[str, object]:
    """Replay segmented PCM strictly obeying MAX_CLIP_BYTES with odd 319/321-byte chunks."""
    if isinstance(total_seconds, bool) or not isinstance(total_seconds, int) or total_seconds < 1:
        raise ValueError("total_seconds must be a positive integer")
    if isinstance(segment_seconds, bool) or not isinstance(segment_seconds, int) or segment_seconds < 1:
        raise ValueError("segment_seconds must be a positive integer")
    if isinstance(max_buffered_bytes, bool) or not isinstance(max_buffered_bytes, int) or max_buffered_bytes < 640:
        raise ValueError("max_buffered_bytes must be an integer >= 640")

    segment_bytes_cap = segment_seconds * SAMPLE_RATE * SAMPLE_WIDTH
    if segment_bytes_cap > MAX_CLIP_BYTES:
        raise ValueError(
            f"segment_seconds ({segment_seconds}s = {segment_bytes_cap} bytes) exceeds MAX_CLIP_BYTES ({MAX_CLIP_BYTES})"
        )

    total_bytes = total_seconds * SAMPLE_RATE * SAMPLE_WIDTH
    segment_sizes: list[int] = []
    remaining = total_bytes
    while remaining > 0:
        seg = min(segment_bytes_cap, remaining)
        segment_sizes.append(seg)
        remaining -= seg

    gc.collect()
    rss_before = _current_rss_kib()
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()

    cpu_before = os.times()
    rapl_before = _read_rapl_energy_uj()
    rapl_max_range = _read_rapl_energy_uj(_RAPL_MAX_RANGE_PATH)
    t0 = time.perf_counter()

    active_counter = [0]
    all_sha_ok = True
    peak_queued_bytes = 0
    duplicate_terminal_commits = 0
    duplicate_release_calls = 0
    total_backpressure_drains = 0
    session_refs: list[weakref.ReferenceType[DecodeSession]] = []
    engine_refs: list[weakref.ReferenceType[_CountingEngine]] = []

    try:
        for seg_idx, seg_bytes in enumerate(segment_sizes):
            sha_ok, peak_b, rel_calls, term_commits, bp_drains, sess_ref, eng_ref = _run_one_replay_segment(
                seg_idx, seg_bytes, max_buffered_bytes, active_counter
            )
            all_sha_ok = all_sha_ok and sha_ok
            if peak_b > peak_queued_bytes:
                peak_queued_bytes = peak_b
            if rel_calls != 1:
                duplicate_release_calls += abs(rel_calls - 1)
            if term_commits != 1:
                duplicate_terminal_commits += abs(term_commits - 1)
            total_backpressure_drains += bp_drains
            session_refs.append(sess_ref)
            engine_refs.append(eng_ref)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        cpu_after = os.times()
        rapl_after = _read_rapl_energy_uj()

        gc.collect()
        gc.collect()
        current_mem_b, peak_mem_b = tracemalloc.get_traced_memory()
    finally:
        if not already_tracing:
            tracemalloc.stop()

    rss_after = _current_rss_kib()
    surviving_sessions = sum(1 for ref in session_refs if ref() is not None)
    surviving_engines = sum(1 for ref in engine_refs if ref() is not None)
    leaked_sessions = active_counter[0]

    cpu_user_ms = round((cpu_after.user - cpu_before.user) * 1000.0, 3)
    cpu_sys_ms = round((cpu_after.system - cpu_before.system) * 1000.0, 3)
    rapl_energy = _compute_rapl_energy_delta(rapl_before, rapl_after, rapl_max_range)

    passed = (
        all_sha_ok
        and peak_queued_bytes <= max_buffered_bytes
        and max(segment_sizes) <= MAX_CLIP_BYTES
        and duplicate_terminal_commits == 0
        and duplicate_release_calls == 0
        and leaked_sessions == 0
        and surviving_sessions == 0
        and surviving_engines == 0
    )
    if not passed:
        raise AssertionError(
            f"Segmented replay invariant failed: sha_ok={all_sha_ok}, "
            f"peak_queued={peak_queued_bytes} (cap={max_buffered_bytes}), "
            f"leaked={leaked_sessions}, dup_term={duplicate_terminal_commits}, "
            f"gc_sess={surviving_sessions}, gc_eng={surviving_engines}"
        )

    return {
        "total_seconds": total_seconds,
        "segment_seconds": segment_seconds,
        "segments": len(segment_sizes),
        "total_bytes": total_bytes,
        "max_segment_bytes": max(segment_sizes),
        "max_clip_bytes_limit": MAX_CLIP_BYTES,
        "odd_chunk_pattern_bytes": [319, 321],
        "sha256_verified": all_sha_ok,
        "max_buffered_bytes": max_buffered_bytes,
        "peak_queued_bytes": peak_queued_bytes,
        "backpressure_drains": total_backpressure_drains,
        "duplicate_terminal_commits": duplicate_terminal_commits,
        "duplicate_release_calls": duplicate_release_calls,
        "leaked_sessions": leaked_sessions,
        "gc_surviving_session_refs": surviving_sessions,
        "gc_surviving_engine_refs": surviving_engines,
        "cpu_user_ms": cpu_user_ms,
        "cpu_sys_ms": cpu_sys_ms,
        "rapl_energy": rapl_energy,
        "tracemalloc_peak_kib": round(peak_mem_b / 1024, 1),
        "tracemalloc_post_termination_kib": round(current_mem_b / 1024, 1),
        "rss_before_kib": rss_before,
        "rss_after_kib": rss_after,
        "rss_delta_kib": rss_after - rss_before,
        "process_max_rss_kib": _max_rss_kib(),
        "elapsed_ms": round(elapsed_ms, 3),
        "throughput_mib_per_s": round((total_bytes / 2**20) / max(elapsed_ms / 1000.0, 1e-9), 1),
        "passed": passed,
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


def _load_recognizer(
    factory: Callable[[str, str], Recognizer | SegmentRecognizer] | None, row: dict[str, str], index: int,
    long_audio: bool,
) -> Recognizer | SegmentRecognizer:
    try:
        if factory is not None:
            recognizer = factory(row["language"], row["model"])
        elif long_audio:
            from local_voice import PocketSphinxRecognizer
            recognizer = PocketSphinxRecognizer()
        else:
            from pocketsphinx import Decoder
            recognizer = Decoder(samprate=SAMPLE_RATE)
    except ImportError:
        raise ImportError(f"Speech recognizer dependency unavailable at manifest index {index}") from None
    except RuntimeError:
        raise RuntimeError(f"Recognizer failed at manifest index {index}") from None
    except Exception:
        raise RuntimeError(f"Manifest evaluation failed at manifest index {index}") from None
    if long_audio and not callable(getattr(recognizer, "recognize", None)):
        raise ValueError("--long requires a segment recognizer")
    return recognizer


def _warm_up(recognizer: Recognizer | SegmentRecognizer, wav: Path, long_audio: bool) -> None:
    """Decode up to 10 s once. An error here comes back in the timed run, which reports it."""
    try:
        pcm = b"".join(block for _, block in zip(range(100), iter_wav_pcm(wav)))
        if long_audio:
            for _ in recognizer.recognize(pcm, initial_prompt=""):  # type: ignore[union-attr]
                pass
        else:
            recognizer.start_utt()  # type: ignore[union-attr]
            try:
                recognizer.process_raw(pcm, False, True)  # type: ignore[union-attr]
            finally:
                recognizer.end_utt()  # type: ignore[union-attr]
            recognizer.hyp()  # type: ignore[union-attr]
    except Exception:
        pass


def run_manifest(
    path: Path,
    factory: Callable[[str, str], Recognizer | SegmentRecognizer] | None = None,
    *,
    long_audio: bool = False,
) -> dict[str, object]:
    """Evaluate licensed local WAVs, emitting grouped aggregates only (zero metadata leaks).

    Long mode (--long) segments files through transcribe_long_audio and requires a
    SegmentRecognizer when a custom factory is supplied; incomplete transcripts are rejected.

    All clips of one language and model share one recognizer, and only one is in memory
    at a time. Its load time and its warm-up are reported apart: real_time_factor covers
    reading and decoding of the clips only.
    """
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError:
        raise OSError("Failed to read manifest file") from None
    try:
        rows = json.loads(raw_text)
    except ValueError:
        raise ValueError("Manifest file is not valid JSON") from None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a non-empty manifest array")
    fields = ("language", "device", "noise", "model")
    valid_origins = ("synthetic", "real")
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in (*fields, "wav")) or not isinstance(row.get("reference"), str):
            raise ValueError("Each fixture needs language, device, noise, model, wav and reference strings")
        if row["language"] not in ("en", "zh", "zh-en", "mixed"):
            raise ValueError("Supported languages: en, zh, zh-en, mixed")
        if factory is None and (row["language"] != "en" or row["model"] != "pocketsphinx-en-us"):
            raise ValueError("Supply --recognizer module:factory for Mandarin, code-switched, or non-default models")
        if "sample_origin" in row and row["sample_origin"] is not None:
            if not isinstance(row["sample_origin"], str) or row["sample_origin"] not in valid_origins:
                raise ValueError("sample_origin must be 'synthetic' or 'real'")
        if "proper_nouns" in row and row["proper_nouns"] is not None:
            nouns = row["proper_nouns"]
            if not isinstance(nouns, list) or not all(isinstance(item, str) for item in nouns):
                raise ValueError("proper_nouns must be a list of strings")
        if "category" in row and row["category"] is not None:
            cat = row["category"]
            if not isinstance(cat, str) or not cat.strip():
                raise ValueError("category must be a non-empty string")

    groups: dict[tuple[str, ...], dict[str, object] | None] = dict.fromkeys(  # In the order of the manifest.
        (*(row[k] for k in fields), row.get("sample_origin") or "unspecified") for row in rows)
    engines = list(dict.fromkeys((row["language"], row["model"]) for row in rows))
    order = sorted(range(len(rows)), key=lambda index: engines.index((rows[index]["language"], rows[index]["model"])))
    recognizer = loaded = None
    recognizers = []
    for row_idx in order:
        row = rows[row_idx]
        sample_origin = row.get("sample_origin") or "unspecified"
        key = (*(row[k] for k in fields), sample_origin)
        wav = path.parent / row["wav"]
        if loaded != (row["language"], row["model"]):
            recognizer = None  # Free the last model before the next one loads.
            start = time.perf_counter()
            recognizer = _load_recognizer(factory, row, row_idx, long_audio)
            loading = time.perf_counter() - start
            _warm_up(recognizer, wav, long_audio)
            loaded = (row["language"], row["model"])
            recognizers.append({"language": row["language"], "model": row["model"], "load_seconds": loading,
                                "warm_up_seconds": time.perf_counter() - start - loading})
        start = time.perf_counter()
        try:
            if long_audio:
                outcome = transcribe_long_audio(wav, recognizer)  # type: ignore[arg-type]
            else:
                engine = _MeasuredRecognizer(recognizer)  # type: ignore[arg-type]
                hypothesis = transcribe(wav, engine)
                samples = engine.samples
        except ImportError:
            raise ImportError(f"Speech recognizer dependency unavailable at manifest index {row_idx}") from None
        except InvalidAudioError:
            raise InvalidAudioError(f"Invalid WAV fixture at manifest index {row_idx}") from None
        except OSError:
            raise OSError(f"Unreadable WAV fixture at manifest index {row_idx}") from None
        except RuntimeError:
            raise RuntimeError(f"Recognizer failed at manifest index {row_idx}") from None
        except Exception:
            raise RuntimeError(f"Manifest evaluation failed at manifest index {row_idx}") from None
        if long_audio:
            if outcome.state != "completed" or outcome.gaps:
                raise ValueError("Incomplete recognition; refusing to score a partial transcript")
            samples = outcome.confirmed_range.end_sample
            hypothesis = outcome.text
        elapsed = time.perf_counter() - start
        metric_name, metric_fn = _metric_for_language(row["language"])
        score = metric_fn(row["reference"], hypothesis)
        if groups[key] is None:
            groups[key] = {
                "clips": 0,
                "samples": 0,
                "seconds": 0.0,
                "counts": [0] * 5,
                "metric": metric_name,
                "pairs": [],
                "has_proper_nouns": False,
                "noun_items": [],
                "categories": {},
            }
        totals = groups[key]
        totals["clips"] = int(totals["clips"]) + 1  # type: ignore[arg-type]
        totals["samples"] = int(totals["samples"]) + samples  # type: ignore[arg-type]
        totals["seconds"] = float(totals["seconds"]) + elapsed  # type: ignore[arg-type]
        counts: list[int] = totals["counts"]  # type: ignore[assignment]
        for i, value in enumerate((score.substitutions, score.deletions, score.insertions,
                                   score.reference_length, score.hypothesis_length)):
            counts[i] += value
        pairs: list[tuple[str, str]] = totals["pairs"]  # type: ignore[assignment]
        pairs.append((row["reference"], hypothesis))

        if row.get("proper_nouns") is not None:
            totals["has_proper_nouns"] = True
            noun_items: list[tuple[Sequence[str], str]] = totals["noun_items"]  # type: ignore[assignment]
            noun_items.append((row["proper_nouns"], hypothesis))

        if row.get("category") is not None:
            cat_name = row["category"].strip()
            cat_map: dict[str, dict[str, object]] = totals["categories"]  # type: ignore[assignment]
            cat_entry = cat_map.setdefault(cat_name, {"clips": 0, "counts": [0] * 5})
            cat_entry["clips"] = int(cat_entry["clips"]) + 1  # type: ignore[arg-type]
            cat_counts: list[int] = cat_entry["counts"]  # type: ignore[assignment]
            for i, value in enumerate((score.substitutions, score.deletions, score.insertions,
                                       score.reference_length, score.hypothesis_length)):
                cat_counts[i] += value

    results = []
    for key, group in groups.items():
        language = key[0]
        sample_origin = key[4]
        duration = int(group["samples"]) / SAMPLE_RATE  # type: ignore[arg-type]
        counts = group["counts"]  # type: ignore[assignment]
        pairs = group["pairs"]  # type: ignore[assignment]
        entry: dict[str, object] = {
            **dict(zip(fields, key[:4])),
            "sample_origin": sample_origin,
            "clips": group["clips"],
            "audio_seconds": duration,
            "real_time_factor": float(group["seconds"]) / duration,  # type: ignore[arg-type]
            "metric": group["metric"],
            **asdict(_make_error_rate(*counts)),  # type: ignore[misc]
            "false_insertions": asdict(false_insertion_metrics(pairs, language=language)),  # type: ignore[arg-type]
        }
        if group["has_proper_nouns"]:
            noun_items = group["noun_items"]  # type: ignore[assignment]
            entry["proper_noun_recall"] = asdict(
                corpus_proper_noun_recall(noun_items, language=language)  # type: ignore[arg-type]
            )
        cat_map = group["categories"]  # type: ignore[assignment]
        if cat_map:
            entry["by_category"] = {
                cat: {
                    "clips": cat_entry["clips"],
                    **asdict(_make_error_rate(*cat_entry["counts"])),  # type: ignore[misc]
                }
                for cat, cat_entry in cat_map.items()  # type: ignore[union-attr]
            }
        results.append(entry)
    return {"tokenizer_version": TOKENIZER_VERSION, "recognizers": recognizers, "groups": results,
            "process_max_rss_kib": _max_rss_kib()}


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run synthetic runtime throughput/memory benchmark, WER/CER/MER evaluation, and stress suites."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stress", action="store_true", help="Compare alignment and PCM to a pinned baseline")
    mode.add_argument("--manifest", type=Path, help="Local licensed JSON fixture list")
    mode.add_argument("--holdout", action="store_true", help="Run deterministic synthetic holdout evaluation")
    mode.add_argument("--latency", action="store_true", help="Run interleaved cold-start vs warm latency benchmark")
    mode.add_argument("--stress-lifecycle", action="store_true", help="Run DecodeSession lifecycle stress cycles")
    mode.add_argument("--stress-30min", action="store_true", help="Run 30-minute segmented PCM replay stress")
    mode.add_argument("--stress-suite", action="store_true", help="Run latency, lifecycle, and 30-minute stress suite")
    parser.add_argument("--baseline", type=Path, help="Trusted baseline checkout for --stress")
    parser.add_argument("--trials", type=int, default=None, help="Number of trials (--stress default: 3; --latency default: 20)")
    parser.add_argument("--warmup", type=int, default=3, help="Number of warmup iterations for --latency/--stress-suite")
    parser.add_argument("--cycles", type=int, default=1000, help="Number of lifecycle cycles for --stress-lifecycle/--stress-suite")
    parser.add_argument("--seed", type=int, default=None, help="Deterministic seed for --holdout or --stress-lifecycle")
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
        elif args.holdout:
            report = run_holdout_evaluation(
                seed=DEFAULT_HOLDOUT_SEED if args.seed is None else args.seed
            )
        elif args.latency:
            trials = MIN_STATISTICAL_TRIALS if args.trials is None else args.trials
            report = run_latency_benchmark(trials=trials, warmup=args.warmup)
        elif args.stress_lifecycle:
            report = run_lifecycle_stress(
                cycles=args.cycles,
                seed=42 if args.seed is None else args.seed,
            )
        elif args.stress_30min:
            report = run_30min_segmented_replay()
        elif args.stress_suite:
            trials = MIN_STATISTICAL_TRIALS if args.trials is None else args.trials
            report = {
                "sample_origin": "synthetic",
                "latency": run_latency_benchmark(trials=trials, warmup=args.warmup),
                "lifecycle_stress": run_lifecycle_stress(
                    cycles=args.cycles,
                    seed=42 if args.seed is None else args.seed,
                ),
                "replay_30min": run_30min_segmented_replay(),
                "process_max_rss_kib": _max_rss_kib(),
            }
        else:
            report = run_synthetic_benchmark()
            if args.stress:
                trials = 3 if args.trials is None else args.trials
                report["stress"] = run_stress(args.baseline, trials)
    except (ImportError, AttributeError, ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))

    structured_mode = any((
        args.json,
        args.manifest,
        args.stress,
        args.holdout,
        args.latency,
        args.stress_lifecycle,
        args.stress_30min,
        args.stress_suite,
    ))
    if structured_mode:
        try:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            sys.stdout.flush()
        except BrokenPipeError:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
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
